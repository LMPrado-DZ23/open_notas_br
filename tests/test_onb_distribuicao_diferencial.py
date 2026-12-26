"""ONB-221: as sequências geradas, repetidas no banco **real**, com três tenants.

A busca exaustiva de `test_onb_distribuicao_sequencias.py` troca banco, travas e avisos por memória. Aqui um conjunto
fixo, sorteado com semente, roda as duas vias e compara passo a passo: o controle, os NSU gravados, os avisos e o
`completo`. Um segundo tenant do **mesmo CNPJ** (que já recebeu os NSU 1 a 12) e um de outro CNPJ estão no banco: nada
deles pode aparecer no controle, nos documentos, nos avisos ou nas lacunas do tenant observado, e vice-versa.
"""

from __future__ import annotations

import collections
import random
import uuid
from datetime import datetime, timedelta

import pytest
from app.api.v2 import recebidos as rota
from app.db.models.distribuicao_dfe import DistribuicaoDfeControle, DistribuicaoDfeDocumento
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant
from app.mdfe import dfe as mdfe_dfe
from app.mdfe import dfe_servico
from app.nfe.transporte import ClienteSefaz, ErroTransporte
from app.recebidos import distribuicao as servico
from app.recebidos.repositorio import Escopo
from sqlalchemy import delete, select, text, update

from tests import distribuicao_modelo as md
from tests.recebidos_comum import CNPJ_INTERESSADO

OUTRO_CNPJ = "11444777000161"
CAMPOS = (
    "ultimo_nsu",
    "max_nsu",
    "lacunas",
    "intervalos_pulados",
    "nsu_informado",
    "recebeu_da_fila",
    "nsu_negado_declarado",
    "nsu_negado_cstat",
    "nsu_negado_max",
    "nsu_negado_teto",
    "ultimo_cstat",
    "motivo_espera",
    "proxima_consulta_em",
    "consultado_em",
    "an_respondeu_em",
)
TABELAS = (
    "dfe_distribuicao_controle",
    "dfe_distribuicao_documentos",
    "documentos_recebidos",
    "dfe_uso_por_interessado",
    "webhook_deliveries",
)
TIPOS = {
    "negado": "recebido.nsu_negado",
    "pulado": "recebido.nsu_pulado",
    "corrigido": "recebido.nsu_corrigido",
}
#: Recusa alheia é de outro tenant, e a corrida precisa de um ponto de interrupção: os dois têm testes próprios.
EVENTOS = tuple(e for e in md.EVENTOS if e not in md.CORRIDA + md.RECUSA)
PLANOS, PASSOS = 30, 7


async def _planejar(monkeypatch, maquina: str) -> list:
    """Roda as sequências em memória, guardando o que foi feito e o que o modelo viu depois de cada passo."""
    sorteio = random.Random(221)
    fatos: list = []
    consultar, configurar = md._consultar, md._configurar

    async def consultar_anotando(mundo, pedido, agora):
        fatos.append(("consulta", pedido, agora))
        await consultar(mundo, pedido, agora)

    def configurar_anotando(estado, numero):
        aceito = configurar(estado, numero)
        fatos.append(("declara", numero, aceito))
        return aceito

    planos = []
    with monkeypatch.context() as troca:
        md.instalar(troca)
        troca.setattr(md, "_consultar", consultar_anotando)
        troca.setattr(md, "_configurar", configurar_anotando)
        for _ in range(PLANOS):
            mundo, passos = md.Mundo(maquina, m=sorteio.choice((0, 3))), []
            while len(passos) < PASSOS:
                fatos.clear()
                evento = sorteio.choice(EVENTOS)
                novo = await md.passo(mundo, evento)
                if novo is not None:
                    mundo = novo
                    passos.append((evento, list(fatos), mundo))
            planos.append(passos)
    return planos


async def _executar(sessao, escopo: Escopo, tipo: str, v1: bool, pedido, agora: datetime) -> None:
    resposta = (
        None
        if pedido.rede
        else md._resposta(
            tipo, pedido.cstat, pedido.ult, pedido.maximo, pedido.nsus, pedido.defeitos
        )
    )
    cliente = ClienteSefaz(md._Transporte(resposta))
    nsu = None if pedido.nsu is None else str(pedido.nsu)
    try:
        if v1:
            await dfe_servico.consultar(
                sessao,
                tenant_id=escopo.tenant_id,
                cnpj=escopo.cnpj,
                ambiente="2",
                url="https://an.exemplo.test",
                cliente=cliente,
                agora=agora,
                nsu=nsu,
                relogio=lambda: agora,
            )
        else:
            await servico.sincronizar(
                sessao,
                escopo,
                motor=md._motor(tipo),
                url="https://an.exemplo.test",
                cliente=cliente,
                agora=agora,
                nsu=nsu,
                relogio=lambda: agora,
            )
        await sessao.commit()
    except ErroTransporte:
        await sessao.rollback()
    except (servico.LoteIncoerente, servico.RetornoForaDoLeiaute, mdfe_dfe.ErroDistribuicao):
        # O que fazer com o lote recusado é do serviço: aqui não se imita nada.
        pass


async def _retrato(sessao, tenant_id: uuid.UUID) -> tuple:
    """Tudo o que é de um tenant: controle, NSU gravados e avisos."""
    sessao.expunge_all()
    controles = [
        tuple(str(getattr(linha, campo)) for campo in ("cnpj", "documento", *CAMPOS))
        for linha in await sessao.scalars(
            select(DistribuicaoDfeControle).where(DistribuicaoDfeControle.tenant_id == tenant_id)
        )
    ]
    gravados = sorted(
        await sessao.scalars(
            select(DistribuicaoDfeDocumento.nsu).where(
                DistribuicaoDfeDocumento.tenant_id == tenant_id
            )
        )
    )
    avisos = collections.Counter(
        await sessao.scalars(
            select(WebhookDelivery.tipo_evento).where(WebhookDelivery.tenant_id == tenant_id)
        )
    )
    return sorted(controles), gravados, avisos


async def _vizinho(sessao, nome: str, cnpj: str, tipo: str, v1: bool) -> Escopo:
    """Um tenant que, um dia antes, recebeu os NSU 1 a 12 e declarou nada."""
    tenant = Tenant(
        slug=f"{nome}-{uuid.uuid4().hex[:8]}",
        nome=nome,
        api_key_hash=nome,
        api_key_prefix=nome,
        webhook_url="https://erp.exemplo.test/h",
    )
    sessao.add(tenant)
    await sessao.commit()
    escopo = Escopo(tenant_id=tenant.id, cnpj=cnpj, ambiente="2", modelo=tipo)
    nsus = tuple(range(1, 13))
    pedido = md.Pedido(None, "138", 12, 12, nsus)
    await _executar(sessao, escopo, tipo, v1, pedido, md.T0 - timedelta(days=1))
    return escopo


@pytest.mark.parametrize("maquina", md.MAQUINAS)
async def test_onb_221_memoria_e_banco_real_concordam_e_os_tenants_nao_se_veem(
    monkeypatch, sessao_db, tenant_id, maquina
) -> None:
    planos = await _planejar(monkeypatch, maquina)
    tipo, v1 = maquina.split("-")[0], maquina.endswith("-v1")
    escopo = Escopo(tenant_id=tenant_id, cnpj=CNPJ_INTERESSADO, ambiente="2", modelo=tipo)
    await sessao_db.execute(update(Tenant).values(webhook_url="https://erp.exemplo.test/h"))
    await sessao_db.commit()
    passos_feitos = 0
    for plano in planos:
        for tabela in TABELAS:
            await sessao_db.execute(text(f"delete from {tabela}"))
        await sessao_db.execute(delete(Tenant).where(Tenant.id != tenant_id))
        await sessao_db.commit()
        sessao_db.expunge_all()
        vizinhos = [
            await _vizinho(sessao_db, "mesmo-cnpj", CNPJ_INTERESSADO, tipo, v1),
            await _vizinho(sessao_db, "outro-cnpj", OUTRO_CNPJ, tipo, v1),
        ]
        alheio = [await _retrato(sessao_db, v.tenant_id) for v in vizinhos]
        assert all(gravados for _, gravados, _ in alheio), "os vizinhos precisam ter documentos"
        agora = md.T0
        for indice, (_, fatos, mundo) in enumerate(plano):
            trilha = [p[0] for p in plano[: indice + 1]]
            passos_feitos += 1
            for fato in fatos:
                if fato[0] == "declara":
                    estado = await servico.controle_ou_novo(sessao_db, escopo)
                    assert servico.pode_declarar(estado) == fato[2], trilha
                    if fato[2]:
                        servico.declarar(estado, md._n(fato[1]), instante=agora)
                    await sessao_db.commit()
                    continue
                agora = fato[2]
                await _executar(sessao_db, escopo, tipo, v1, fato[1], agora)

            _, gravados, avisos = await _retrato(sessao_db, tenant_id)
            sessao_db.expunge_all()
            estado = await servico.ler_controle(sessao_db, escopo)
            assert (mundo.linha is None) == (estado is None), trilha
            assert {int(n) for n in gravados} == set(mundo.gravados), trilha
            assert avisos.keys() <= {*TIPOS.values(), "recebido.novo"}, trilha
            for curto, completo in TIPOS.items():
                assert avisos[completo] == mundo.avisos.count(curto), (curto, trilha)
            if estado is not None:
                for campo in CAMPOS:
                    assert getattr(estado, campo) == mundo.linha[campo], (campo, trilha)
                saida = await rota._controle_out(
                    sessao_db, estado, relogio=mundo.relogio, pode_ver_esperas=True
                )
                assert saida.completo == mundo.completo, trilha
            # O que este tenant fez não mudou nada do que é dos outros.
            assert [await _retrato(sessao_db, v.tenant_id) for v in vizinhos] == alheio, trilha

        # O vizinho do mesmo CNPJ consulta depois: o controle deste deixa de se afirmar em dia.
        if await servico.ler_controle(sessao_db, escopo) is not None:
            depois = agora + timedelta(hours=3)
            await _executar(
                sessao_db, vizinhos[0], tipo, v1, md.Pedido(None, "137", 12, 12), depois
            )
            sessao_db.expunge_all()
            estado = await servico.ler_controle(sessao_db, escopo)
            saida = await rota._controle_out(
                sessao_db, estado, relogio=depois, pode_ver_esperas=True
            )
            assert saida.completo is False, [p[0] for p in plano]
    assert passos_feitos == PLANOS * PASSOS
