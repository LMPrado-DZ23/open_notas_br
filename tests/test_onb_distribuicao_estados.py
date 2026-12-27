"""ONB-221: a distribuição DF-e por entrada e por estado (quinta e sexta revisões independentes).

Cada linha da tabela é uma resposta do Ambiente Nacional sobre um controle com NSU inicial **declarado**; o que se
confere é o estado que sobra (`ultimo_nsu`, `nsu_informado`, `completo`, espera, intervalos, `barrado_*`), para NF-e,
CT-e e MDF-e pelo mesmo motor do `/v2`. Depois vêm os casos vizinhos: `/v1`, dois ambientes, outro tenant e
cancelamento. Nada fala com a SEFAZ: o transporte é dublê.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from app.api.v1 import nfe_dfe
from app.api.v1 import transportes_mdfe_dfe as rota_mdfe
from app.api.v2 import recebidos as rota
from app.db.models.distribuicao_dfe import DistribuicaoDfeControle, DistribuicaoDfeInteressado
from app.db.models.invoice import DfeControle
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.mdfe import dfe_servico as mdfe_dfe_servico
from app.nfe import dfe as nfe_dfe_motor
from app.nfe import dfe_repositorio, dfe_servico
from app.nfe import dfe_servico as dfe_servico_nfe
from app.nfe.transporte import ClienteSefaz
from app.recebidos import distribuicao as servico
from app.recebidos import distribuicao_mdfe, distribuicao_nfe, uso_do_an
from app.recebidos.distribuicao_cte import com_uf
from app.recebidos.repositorio import Escopo
from sqlalchemy import select, update

from tests import distribuicao_modelo as _md
from tests import recebidos_comum, recebidos_cte_comum, recebidos_mdfe_comum
from tests.nfe_comum import tenant_com_escopo
from tests.recebidos_comum import CNPJ_INTERESSADO, chave, res_nfe, ret_dist
from tests.test_mdfe_dfe import ROTA as ROTA_MDFE
from tests.test_mdfe_dfe import _Duble as DubleMdfe
from tests.test_mdfe_dfe import catalogo_mdfe
from tests.test_mdfe_dfe import ret_dist as ret_mdfe
from tests.test_onb_plataforma import (
    HORA_E_POUCO,
    _configurar,
    _consultar_v1,
    _controle_v2,
    _envelhecer_v1,
    _enviar_a1,
    _ilegivel,
    _outro_tenant_do_mesmo_cnpj,
    _passar_as_esperas,
    _Preso,
    _registro_do_an,
    _sem_documento,
)
from tests.test_produtor_rural_rotas import CPF
from tests.test_recebidos_rotas import _sincronizar, an, endpoints_an

__all__ = ["an", "catalogo_mdfe", "endpoints_an"]

AGORA = datetime(2026, 12, 12, 15, 0, tzinfo=UTC)
DECLARADO = 5000
ESPERA = timedelta(hours=1, minutes=2)


def _n(numero: int) -> str:
    return f"{numero:015d}"


class _Modelo:
    def __init__(self, motor, modulo, documento, consumo: str) -> None:
        self.motor, self.modulo, self.documento, self.consumo = motor, modulo, documento, consumo

    def resposta(self, cstat: str, ult: int, maximo: int, docs: tuple = ()) -> bytes:
        return self.modulo.ret_dist(cstat, ult=ult, maximo=maximo, docs=docs, motivo="x")


def _modelo(nome: str) -> _Modelo:
    if nome == "nfe":
        return _Modelo(distribuicao_nfe.MOTOR, recebidos_comum, lambda n: res_nfe(chave(n)), "656")
    if nome == "cte":
        return _Modelo(
            com_uf("GO"), recebidos_cte_comum, lambda n: recebidos_cte_comum.cte_proc(n)[1], "656"
        )
    return _Modelo(
        distribuicao_mdfe.MOTOR,
        recebidos_mdfe_comum,
        lambda n: recebidos_mdfe_comum.mdfe_proc(n)[1],
        "678",
    )


class _Fila:
    def __init__(self, *respostas: bytes) -> None:
        self.respostas = list(respostas)

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return self.respostas.pop(0)


async def _consultar(sessao, escopo, modelo, resposta: bytes, *, nsu=None, agora=AGORA):
    resumo = await servico.sincronizar(
        sessao,
        escopo,
        motor=modelo.motor,
        url="https://an.exemplo.test",
        cliente=ClienteSefaz(_Fila(resposta)),
        agora=agora,
        nsu=nsu,
    )
    await sessao.commit()
    return resumo


async def _declarar(sessao, tenant_id, nome: str) -> Escopo:
    escopo = Escopo(tenant_id=tenant_id, cnpj=CNPJ_INTERESSADO, ambiente="2", modelo=nome)
    estado = await servico.controle_ou_novo(sessao, escopo)
    servico.declarar(estado, _n(DECLARADO))
    await sessao.commit()
    return escopo


async def _estado(sessao, escopo) -> dict:
    estado = await sessao.scalar(
        select(DistribuicaoDfeControle)
        .where(DistribuicaoDfeControle.tenant_id == escopo.tenant_id)
        .execution_options(populate_existing=True)
    )
    return {
        "ultimo": int(estado.ultimo_nsu),
        "max": int(estado.max_nsu),
        "informado": None if estado.nsu_informado is None else int(estado.nsu_informado),
        "completo": await rota._completo(sessao, estado),
        "espera": estado.motivo_espera,
        "intervalos": [(int(i["de"]), int(i["ate"])) for i in estado.intervalos_pulados],
        "barrado": estado.barrado_motivo,
        "negado": None if estado.nsu_negado_em is None else estado.nsu_negado_cstat,
    }


def _declarado_intacto(**muda) -> dict:
    return {
        "ultimo": DECLARADO,
        "max": DECLARADO,
        "informado": DECLARADO,
        "completo": False,
        "espera": None,
        "intervalos": [],
        "barrado": None,
        "negado": None,
    } | muda


#: entrada -> (NSU do `consNSU` ou `None` para `distNSU`, resposta, estado esperado)
def _linhas(m: _Modelo) -> dict:
    nfe = m.consumo == "656" and m.motor.retoma_do_656
    sem = "sem_documentos"
    consumo = "consumo_indevido"
    doc = m.documento
    return {
        "137-no-declarado": (
            None,
            m.resposta("137", DECLARADO, DECLARADO),
            _declarado_intacto(completo=True, espera=sem),
        ),
        "137-abaixo-do-declarado": (
            None,
            m.resposta("137", 600, 600),
            _declarado_intacto(espera=sem, negado="137"),
        ),
        "137-zerado": (None, m.resposta("137", 0, 0), _declarado_intacto(espera=sem)),
        "138-da-fila": (
            None,
            m.resposta("138", 5001, 5001, ((5001, doc(1)),)),
            _declarado_intacto(ultimo=5001, max=5001, informado=None, completo=True, espera=sem),
        ),
        "138-pontual": ("10", m.resposta("138", 10, 600, ((10, doc(2)),)), _declarado_intacto()),
        "137-pontual": ("10", m.resposta("137", 10, 600), _declarado_intacto()),
        "pontual-fora-do-xsd": (
            "10",
            m.resposta("138", 10, 600, ((10, doc(2)),)).replace(b"<docZip", b"<docZip", 1),
            _declarado_intacto(),
        ),
        "589-recusa": (None, m.resposta("589", 0, 0), _declarado_intacto(negado="589")),
        "consumo-atras": (
            None,
            m.resposta(m.consumo, 500, 900),
            _declarado_intacto(ultimo=500, max=900, informado=None, espera=consumo)
            if nfe
            else _declarado_intacto(espera=consumo),
        ),
        "consumo-adiante": (
            None,
            m.resposta(m.consumo, 6000, 6000),
            _declarado_intacto(
                ultimo=6000, max=6000, informado=None, intervalos=[(5001, 6000)], espera=consumo
            )
            if nfe
            else _declarado_intacto(espera=consumo),
        ),
        "consumo-sem-numero": (
            None,
            m.resposta(m.consumo, 0, 0),
            _declarado_intacto(espera=consumo),
        ),
        "consumo-pontual": (
            "10",
            m.resposta(m.consumo, 500, 900),
            _declarado_intacto(espera=consumo),
        ),
    }


ENTRADAS = [
    "137-no-declarado",
    "137-abaixo-do-declarado",
    "137-zerado",
    "138-da-fila",
    "138-pontual",
    "137-pontual",
    "pontual-fora-do-xsd",
    "589-recusa",
    "consumo-atras",
    "consumo-adiante",
    "consumo-sem-numero",
    "consumo-pontual",
]


@pytest.mark.parametrize("entrada", ENTRADAS)
@pytest.mark.parametrize("nome", ["nfe", "cte", "mdfe"])
async def test_onb_221_tabela_entrada_x_estado(sessao_db, tenant_id, nome, entrada) -> None:
    modelo = _modelo(nome)
    nsu, resposta, esperado = _linhas(modelo)[entrada]
    escopo = await _declarar(sessao_db, tenant_id, nome)
    if entrada == "pontual-fora-do-xsd":
        resposta = _ilegivel(resposta)
    await _consultar(sessao_db, escopo, modelo, resposta, nsu=nsu)
    assert await _estado(sessao_db, escopo) == esperado


@pytest.mark.parametrize("nome", ["nfe", "cte", "mdfe"])
async def test_onb_221_documento_pontual_nao_encerra_a_declaracao(
    sessao_db, tenant_id, nome
) -> None:
    """A1: `consNSU` com documento não confirma o cursor; o 656/678 seguinte ainda tem saída."""
    modelo = _modelo(nome)
    escopo = await _declarar(sessao_db, tenant_id, nome)
    await _consultar(
        sessao_db,
        escopo,
        modelo,
        modelo.resposta("138", 10, 600, ((10, modelo.documento(2)),)),
        nsu="10",
    )
    await _consultar(
        sessao_db,
        escopo,
        modelo,
        modelo.resposta(modelo.consumo, 500, 600),
        agora=AGORA + ESPERA,
    )
    estado = await _estado(sessao_db, escopo)
    linha = await servico.controle_ou_novo(sessao_db, escopo)
    assert servico.pode_declarar(linha), "o dono ainda pode corrigir"
    assert estado["ultimo"] == (500 if nome == "nfe" else DECLARADO)


@pytest.mark.parametrize("defeito", ["ilegivel", "fora-do-xsd"])
async def test_onb_221_lote_da_fila_todo_recusado_nao_encerra_a_declaracao(
    sessao_db, tenant_id, defeito
) -> None:
    modelo = _modelo("nfe")
    escopo = await _declarar(sessao_db, tenant_id, "nfe")
    documento = b"<resNFe/>" if defeito == "fora-do-xsd" else modelo.documento(1)
    lote = modelo.resposta("138", 5001, 5001, ((5001, documento),))
    if defeito == "ilegivel":
        lote = _ilegivel(lote)
    await _consultar(sessao_db, escopo, modelo, lote)
    # O cursor andou, e a declaração acabou com ele; sem documento gravado, o dono ainda declara outro.
    assert (await _estado(sessao_db, escopo))["completo"] is False
    assert servico.pode_declarar(await servico.controle_ou_novo(sessao_db, escopo))


async def test_onb_221_137_que_nao_comprova_tira_o_completo_ja_dado(sessao_db, tenant_id) -> None:
    modelo = _modelo("nfe")
    escopo = await _declarar(sessao_db, tenant_id, "nfe")
    await _consultar(sessao_db, escopo, modelo, modelo.resposta("137", DECLARADO, DECLARADO))
    assert (await _estado(sessao_db, escopo))["completo"] is True
    await _consultar(
        sessao_db, escopo, modelo, modelo.resposta("137", 600, 600), agora=AGORA + ESPERA
    )
    assert (await _estado(sessao_db, escopo))["completo"] is False


async def test_onb_221_cursor_sem_declaracao_segue_completo_com_o_137_zerado(
    sessao_db, tenant_id
) -> None:
    modelo = _modelo("nfe")
    escopo = Escopo(tenant_id=tenant_id, cnpj=CNPJ_INTERESSADO, ambiente="2", modelo="nfe")
    lote = modelo.resposta("138", 1, 1, ((1, modelo.documento(1)),))
    await _consultar(sessao_db, escopo, modelo, lote)
    await _consultar(sessao_db, escopo, modelo, modelo.resposta("137", 0, 0), agora=AGORA + ESPERA)
    estado = await _estado(sessao_db, escopo)
    assert (estado["ultimo"], estado["completo"]) == (1, True)


async def test_onb_221_o_aviso_de_correcao_se_repete_a_cada_recuo(sessao_db, tenant_id) -> None:
    modelo = _modelo("nfe")
    await sessao_db.execute(update(Tenant).values(webhook_url="https://erp.exemplo.test/h"))
    for volta in range(2):
        escopo = await _declarar(sessao_db, tenant_id, "nfe")
        await _consultar(
            sessao_db,
            escopo,
            modelo,
            modelo.resposta("656", 500, 500),
            agora=AGORA + ESPERA * volta,
        )
    avisos = await sessao_db.scalars(
        select(WebhookDelivery).where(WebhookDelivery.tipo_evento == "recebido.nsu_corrigido")
    )
    assert len(avisos.all()) == 2


async def test_onb_221_recusa_do_proprio_tenant_e_limpa_pela_consulta_em_curso(
    cliente, tenant_pronto, endpoints_an, an, app_teste, monkeypatch
) -> None:
    """A segunda chamada do mesmo tenant leva 429 enquanto a primeira está no AN: o sucesso da primeira limpa."""
    cab = tenant_pronto["cabecalho"]
    monkeypatch.setattr(uso_do_an, "ESPERA_PELA_VEZ_S", 0.3)
    preso = _Preso()

    async def enviar(**_) -> bytes:
        preso.chamadas_feitas += 1
        await preso.liberar.wait()
        return _sem_documento(0)

    preso.enviar = enviar
    # O controle já existe: é o caso em que a linha foi lida antes de a recusa anotar.
    an.distribuicao.append(_sem_documento(0))
    assert (await _sincronizar(cliente, cab)).status_code == 200
    an.relogio["agora"] += HORA_E_POUCO
    app_teste.dependency_overrides[rota.obter_transporte] = lambda: preso
    primeira = asyncio.create_task(_sincronizar(cliente, cab))
    while not preso.chamadas_feitas:
        await asyncio.sleep(0.01)
    assert (await _sincronizar(cliente, cab)).status_code == 429
    preso.liberar.set()
    assert (await primeira).status_code == 200
    (controle,) = await _controle_v2(cliente, cab, ambiente="homologacao")
    assert (controle["barrado_desde"], controle["completo"]) == (None, True)


# ------------------------------------------------------------------------------------------ `/v1` da NF-e


@pytest.fixture
def v1_nos_dois_ambientes(app_teste, an, monkeypatch):
    """Só a habilitação de produção e a URL são dubladas; nada sai da máquina."""
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: an
    url_de_homologacao = nfe_dfe._url_distribuicao

    async def url(db, *, ambiente: str) -> str:
        return await url_de_homologacao(db, ambiente="2")

    monkeypatch.setattr(nfe_dfe, "exigir_producao_habilitada", lambda *a, **k: None)
    monkeypatch.setattr(nfe_dfe, "_url_distribuicao", url)
    return an


def _producao(ret: bytes) -> bytes:
    return ret.replace(b"<tpAmb>2<", b"<tpAmb>1<")


async def _linhas_v1(sessao_db) -> dict[str, DfeControle]:
    """Os controles do `/v1`, um por ambiente."""
    consulta = select(DfeControle).execution_options(populate_existing=True)
    return {linha.ambiente: linha for linha in (await sessao_db.scalars(consulta)).all()}


async def _linha_v1(sessao_db) -> DfeControle:
    return await sessao_db.scalar(select(DfeControle).execution_options(populate_existing=True))


async def test_onb_221_controle_do_v1_nao_afirma_completo(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes
) -> None:
    """O controle do `/v1` é um só para os dois ambientes e não guarda o que faltou no lote: não há prova."""
    cab = tenant_pronto["cabecalho"]
    lote = ret_dist("138", ult=3, maximo=3, docs=tuple((n, res_nfe(chave(n))) for n in (1, 2, 3)))
    v1_nos_dois_ambientes.distribuicao.append(_ilegivel(lote))
    assert (await _consultar_v1(cliente, cab, ult_nsu="0")).status_code == 200
    controle = (await cliente.get("/v1/nfe/dfe/controle", headers=cab)).json()
    assert "completo" not in controle
    assert controle["ultima_consulta_em"] is not None


@pytest.mark.parametrize(
    ("primeira", "espera"),
    [("137", "sem_documentos"), ("656", "consumo_indevido"), ("138", "sem_documentos")],
)
async def test_onb_221_a_propria_espera_do_v1_nunca_vira_recusa_alheia(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db, primeira, espera
) -> None:
    cab = tenant_pronto["cabecalho"]
    docs = ((1, res_nfe(chave(1))),) if primeira == "138" else ()
    ult = 1 if primeira == "138" else 0
    v1_nos_dois_ambientes.distribuicao.append(
        ret_dist(primeira, ult=ult, maximo=ult, docs=docs, motivo="x")
    )
    assert (await _consultar_v1(cliente, cab, ult_nsu="0")).status_code == 200
    await _envelhecer_v1(sessao_db)
    barrada = await _consultar_v1(cliente, cab, ult_nsu="0")
    assert barrada.status_code == 429 and barrada.json()["motivo_espera"] == espera
    linha = await _linha_v1(sessao_db)
    assert (linha.barrado_desde, linha.barrado_motivo) == (None, None)
    assert linha.cursores[f"2:{CNPJ_INTERESSADO}"]["espera_ate"]


@pytest.mark.parametrize("homologacao", ["656", "138"])
async def test_onb_221_consultas_simultaneas_do_v1_nos_dois_ambientes_nao_se_apagam(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, app_teste, sessao_db, homologacao
) -> None:
    cab = tenant_pronto["cabecalho"]
    an = v1_nos_dois_ambientes
    an.distribuicao.append(_sem_documento(0))
    await _consultar_v1(cliente, cab, ult_nsu="0")
    await _passar_as_esperas(sessao_db)

    class Segurado:
        dentro, liberar = asyncio.Event(), asyncio.Event()

        async def enviar(self, **_):
            self.dentro.set()
            await self.liberar.wait()
            if homologacao == "656":
                return ret_dist("656", ult=500, maximo=500, motivo="x")
            return ret_dist("138", ult=4, maximo=4, docs=((4, res_nfe(chave(4))),))

    segurado = Segurado()
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: segurado
    primeira = asyncio.create_task(_consultar_v1(cliente, cab, ambiente="2", ult_nsu="0"))
    await segurado.dentro.wait()
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: an
    an.distribuicao.append(_producao(ret_dist("656", ult=300, maximo=300, motivo="x")))
    assert (await _consultar_v1(cliente, cab, ambiente="1", ult_nsu="0")).status_code == 200
    segurado.liberar.set()
    assert (await primeira).status_code == 200

    linhas = await _linhas_v1(sessao_db)
    assert {
        a: [int(i["ate"]) for i in linha.intervalos_pulados] for a, linha in linhas.items()
    } == {
        "1": [300],
        "2": [500] if homologacao == "656" else [],
    }
    assert {a: set(linha.cursores) for a, linha in linhas.items()} == {
        a: {f"{a}:{CNPJ_INTERESSADO}"} for a in ("1", "2")
    }
    assert {a: int(linha.ultimo_nsu) for a, linha in linhas.items()} == {
        "1": 300,
        "2": 500 if homologacao == "656" else 4,
    }


async def test_onb_221_o_cursor_do_v1_e_o_do_par_nao_regridem(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db
) -> None:
    cab = tenant_pronto["cabecalho"]
    an = v1_nos_dois_ambientes

    async def pedir(resposta: bytes, **pedido) -> None:
        await _passar_as_esperas(sessao_db)
        an.distribuicao.append(resposta)
        assert (await _consultar_v1(cliente, cab, **pedido)).status_code == 200

    def consumo(ult: int) -> bytes:
        return ret_dist("656", ult=ult, maximo=ult, motivo="x")

    await pedir(_sem_documento(500), ult_nsu="500")
    await pedir(_sem_documento(100), ult_nsu="100")
    await pedir(consumo(400), ult_nsu="0")
    linha = await _linha_v1(sessao_db)
    assert linha.intervalos_pulados == [], "o par já tinha chegado ao 500"
    assert int(linha.cursores[f"2:{CNPJ_INTERESSADO}"]["nsu"]) == 500
    await pedir(_producao(consumo(300)), ambiente="1", ult_nsu="0")
    linha = await _linha_v1(sessao_db)
    assert int(linha.ultimo_nsu) == 500, "a produção atrás não faz o controle voltar"


# ------------------------------------------------------------------------------------------ MDF-e e outro tenant


async def test_onb_221_documento_da_fila_no_mdfe_do_v1_encerra_a_declaracao(
    cliente, catalogo_mdfe, app_teste
) -> None:
    cab = (await tenant_com_escopo(cliente))["cabecalho"]
    await _enviar_a1(cliente, cab)
    assert (await _configurar(cliente, cab, modelo="mdfe", nsu_inicial="3")).status_code == 200
    duble = DubleMdfe()
    duble.respostas.append(ret_mdfe("138", ult=5, maximo=5, nsus=(4, 5)))
    app_teste.dependency_overrides[rota_mdfe.obter_transporte] = lambda: duble
    enviado = await cliente.post(f"{ROTA_MDFE}/consultar", json={"uf": "GO"}, headers=cab)
    assert enviado.status_code == 200, enviado.text
    tarde = await _configurar(cliente, cab, modelo="mdfe", nsu_inicial="9000")
    assert tarde.status_code == 409, tarde.text


@pytest.mark.parametrize("resposta", ["137-atras", "137-no-declarado", "138-pontual"])
async def test_onb_221_mdfe_do_v1_segue_a_mesma_regra_de_prova_e_declaracao(
    cliente, catalogo_mdfe, app_teste, sessao_db, resposta
) -> None:
    cab = (await tenant_com_escopo(cliente))["cabecalho"]
    await _enviar_a1(cliente, cab)
    assert (await _configurar(cliente, cab, modelo="mdfe", nsu_inicial="50")).status_code == 200
    duble = DubleMdfe()
    pedido = {"uf": "GO"}
    if resposta == "138-pontual":
        pedido["nsu"] = "10"
        duble.respostas.append(ret_mdfe("138", ult=10, maximo=60, nsus=(10,)))
    else:
        ult = 6 if resposta == "137-atras" else 50
        duble.respostas.append(ret_mdfe("137", ult=ult, maximo=ult))
    app_teste.dependency_overrides[rota_mdfe.obter_transporte] = lambda: duble
    enviado = await cliente.post(f"{ROTA_MDFE}/consultar", json=pedido, headers=cab)
    assert enviado.status_code == 200, enviado.text
    linha = await sessao_db.scalar(select(DistribuicaoDfeControle))
    assert (int(linha.nsu_informado), int(linha.ultimo_nsu)) == (50, 50)
    assert (linha.consultado_em is not None) is (resposta == "137-no-declarado")


@pytest.mark.parametrize("via", ["v1", "v2"])
async def test_onb_221_mdfe_limpa_a_recusa_quando_consulta(
    cliente, catalogo_mdfe, endpoints_an, an, app_teste, sessao_db, via
) -> None:
    cab = (await tenant_com_escopo(cliente))["cabecalho"]
    await _enviar_a1(cliente, cab)
    dono = await sessao_db.scalar(select(Tenant.id).order_by(Tenant.created_at.desc()).limit(1))
    agora = datetime.now(UTC)
    sessao_db.add(
        DistribuicaoDfeControle(
            tenant_id=dono,
            documento="mdfe",
            cnpj=CNPJ_INTERESSADO,
            ambiente="2",
            lacunas=[],
            intervalos_pulados=[],
            barrado_desde=agora,
            barrado_motivo="sem_documentos",
        )
    )
    await sessao_db.commit()
    if via == "v1":
        duble = DubleMdfe()
        duble.respostas.append(ret_mdfe("137", ult=0, maximo=0))
        app_teste.dependency_overrides[rota_mdfe.obter_transporte] = lambda: duble
        enviado = await cliente.post(f"{ROTA_MDFE}/consultar", json={"uf": "GO"}, headers=cab)
    else:
        an.relogio["agora"] = agora
        duble = _Fila(recebidos_mdfe_comum.ret_dist("137", ult=0, maximo=0, motivo="x"))
        app_teste.dependency_overrides[rota.obter_transporte] = lambda: duble
        enviado = await _sincronizar(cliente, cab, modelo="mdfe")
    assert enviado.status_code == 200, enviado.text
    linha = await sessao_db.scalar(
        select(DistribuicaoDfeControle).execution_options(populate_existing=True)
    )
    assert (linha.barrado_desde, linha.barrado_motivo) == (None, None)


async def test_onb_221_configurar_depois_de_uma_resposta_zera_o_ultimo_cstat(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    cab = tenant_pronto["cabecalho"]
    an.distribuicao.append(ret_dist("589", ult=0, maximo=0, motivo="x"))
    assert (await _configurar(cliente, cab, nsu_inicial="5")).status_code == 200
    await _sincronizar(cliente, cab)
    assert (await _configurar(cliente, cab, nsu_inicial="6")).json()["ultimo_cstat"] is None


async def test_onb_221_o_656_atras_do_declarado_leva_o_maxnsu_do_an(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    cab = tenant_pronto["cabecalho"]
    await _configurar(cliente, cab, nsu_inicial="5000")
    an.distribuicao.append(ret_dist("656", ult=500, maximo=900, motivo="x"))
    corpo = (await _sincronizar(cliente, cab)).json()
    assert (corpo["max_nsu"], corpo["deve_continuar"]) == (_n(900), False)
    (controle,) = await _controle_v2(cliente, cab)
    assert (controle["max_nsu"], controle["completo"]) == (_n(900), False)


async def test_onb_221_a_vez_de_quem_falha_tarde_nao_e_tirada_da_seguinte(banco_limpo) -> None:
    quem = uso_do_an.Interessado("nfe", CNPJ_INTERESSADO, "2")
    agora = datetime.now(UTC)
    async with obter_sessionmaker()() as sessao_a, obter_sessionmaker()() as sessao_b:
        vencida = uso_do_an.vez_no_an(sessao_a, quem, agora=agora, distribuicao=True)
        await vencida.__aenter__()
        depois = agora + timedelta(seconds=91)
        seguinte = uso_do_an.vez_no_an(sessao_b, quem, agora=depois, distribuicao=True)
        await seguinte.__aenter__()
        erro = RuntimeError("a primeira falhou depois de a marca vencer")
        assert await vencida.__aexit__(RuntimeError, erro, None) is False, "o erro segue adiante"
        async with obter_sessionmaker()() as outra:
            marca = await outra.scalar(select(DistribuicaoDfeInteressado.transmitindo_ate))
        assert marca == depois + timedelta(seconds=90)
        await seguinte.__aexit__(None, None, None)


async def test_onb_221_o_instante_da_ultima_resposta_nao_volta(sessao_db) -> None:
    quem = uso_do_an.Interessado("nfe", CNPJ_INTERESSADO, "2")
    agora = datetime.now(UTC)
    for instante in (agora, agora - timedelta(minutes=5)):
        async with uso_do_an.vez_no_an(sessao_db, quem, agora=agora, distribuicao=True) as vez:
            await vez.distribuiu(instante)
    assert (await _registro_do_an(sessao_db)).respondida_em == agora


async def test_onb_221_656_de_consulta_pontual_no_v1_tambem_e_espera_propria(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db
) -> None:
    cab = tenant_pronto["cabecalho"]
    v1_nos_dois_ambientes.distribuicao.append(ret_dist("656", ult=0, maximo=0, motivo="x"))
    assert (await _consultar_v1(cliente, cab, nsu="7")).status_code == 200
    await _envelhecer_v1(sessao_db)
    assert (await _consultar_v1(cliente, cab, nsu="8")).status_code == 429
    linha = await _linha_v1(sessao_db)
    assert (linha.barrado_desde, linha.barrado_motivo) == (None, None)


async def test_onb_221_duas_respostas_do_v1_gravadas_ao_mesmo_tempo_nao_se_apagam(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db, monkeypatch
) -> None:
    """A homologação para no meio da gravação e a produção chega: a segunda espera e relê."""
    cab = tenant_pronto["cabecalho"]
    an = v1_nos_dois_ambientes
    an.distribuicao.append(_sem_documento(0))
    await _consultar_v1(cliente, cab, ult_nsu="0")
    await _passar_as_esperas(sessao_db)
    gravando, seguir = asyncio.Event(), asyncio.Event()
    original = dfe_servico.retomar_do_an

    async def devagar(*args, **kwargs):
        if not gravando.is_set():
            gravando.set()
            await seguir.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(dfe_servico, "retomar_do_an", devagar)
    an.distribuicao.append(ret_dist("656", ult=500, maximo=500, motivo="x"))
    primeira = asyncio.create_task(_consultar_v1(cliente, cab, ambiente="2", ult_nsu="0"))
    await gravando.wait()
    an.distribuicao.append(_producao(ret_dist("656", ult=300, maximo=300, motivo="x")))
    segunda = asyncio.create_task(_consultar_v1(cliente, cab, ambiente="1", ult_nsu="0"))
    await asyncio.wait({segunda}, timeout=3)
    seguir.set()
    assert [(await t).status_code for t in (primeira, segunda)] == [200, 200]
    linhas = await _linhas_v1(sessao_db)
    assert sorted(
        (i["ambiente"], int(i["ate"])) for x in linhas.values() for i in x.intervalos_pulados
    ) == [("1", 300), ("2", 500)]


async def test_onb_221_consulta_pelo_v1_tira_o_completo_de_quem_usa_o_v2(
    cliente, tenant_pronto, endpoints_an, an, app_teste
) -> None:
    cab_a = tenant_pronto["cabecalho"]
    cab_b = await _outro_tenant_do_mesmo_cnpj(cliente)
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: an
    an.relogio["agora"] = datetime.now(UTC) - timedelta(hours=2)
    an.distribuicao.append(_sem_documento(0))
    await _sincronizar(cliente, cab_a)
    (a,) = await _controle_v2(cliente, cab_a, ambiente="homologacao")
    assert a["completo"] is True
    an.distribuicao.append(_sem_documento(0))
    assert (await _consultar_v1(cliente, cab_b, ult_nsu="0")).status_code == 200
    (a,) = await _controle_v2(cliente, cab_a, ambiente="homologacao")
    assert a["completo"] is False


# ------------------------------------------------------------------------------------------ sétima rodada: sequências


async def _em_sequencia(sessao, escopo, modelo, *respostas: bytes) -> dict:
    """Cada resposta uma hora depois da anterior."""
    feitas = getattr(sessao, "_onb_feitas", 0)
    for passo, resposta in enumerate(respostas, start=feitas):
        await _consultar(sessao, escopo, modelo, resposta, agora=AGORA + ESPERA * passo)
    sessao._onb_feitas = feitas + len(respostas)
    return await _estado(sessao, escopo)


async def _avisos_de(sessao, tipo: str) -> list:
    consulta = select(WebhookDelivery).where(WebhookDelivery.tipo_evento == tipo)
    return [a.payload for a in await sessao.scalars(consulta)]


def _fila(modelo: _Modelo, nsu: int) -> bytes:
    return modelo.resposta("138", nsu, nsu, ((nsu, modelo.documento(1)),))


def _final_com_intervalo(**muda) -> dict:
    return (
        _declarado_intacto(
            ultimo=5001, max=5001, informado=None, espera="sem_documentos", intervalos=[(1, 5000)]
        )
        | muda
    )


@pytest.mark.parametrize("nega", ["589", "137"])
@pytest.mark.parametrize("nome", ["nfe", "cte", "mdfe"])
async def test_onb_221_declarado_negado_vira_intervalo_quando_a_fila_passa(
    sessao_db, tenant_id, nome, nega
) -> None:
    await sessao_db.execute(update(Tenant).values(webhook_url="https://erp.exemplo.test/h"))
    modelo = _modelo(nome)
    escopo = await _declarar(sessao_db, tenant_id, nome)
    negativas = (
        [modelo.resposta("589", 0, 0)] * 2
        if nega == "589"
        else [modelo.resposta("137", 600, 600), modelo.resposta("137", 900, 900)]
    )
    estado = await _em_sequencia(sessao_db, escopo, modelo, *negativas)
    assert (estado["negado"], estado["completo"], estado["intervalos"]) == (nega, False, [])
    assert len(await _avisos_de(sessao_db, "recebido.nsu_negado")) == 1, "avisa uma vez"

    estado = await _em_sequencia(sessao_db, escopo, modelo, _fila(modelo, 5001))
    assert estado == _final_com_intervalo()
    (pulado,) = await _avisos_de(sessao_db, "recebido.nsu_pulado")
    assert (pulado["de"], pulado["ate"]) == (_n(1), _n(5000))


@pytest.mark.parametrize("nome", ["nfe", "cte", "mdfe"])
async def test_onb_221_fila_que_alcanca_o_declarado_sem_documento_tambem_registra(
    sessao_db, tenant_id, nome
) -> None:
    modelo = _modelo(nome)
    escopo = await _declarar(sessao_db, tenant_id, nome)
    estado = await _em_sequencia(
        sessao_db,
        escopo,
        modelo,
        modelo.resposta("589", 0, 0),
        modelo.resposta("137", DECLARADO, DECLARADO),
    )
    assert estado == _declarado_intacto(espera="sem_documentos", intervalos=[(1, 5000)])
    # Sem documento da fila, o dono ainda pode declarar de novo; o intervalo registrado fica.
    assert estado["informado"] == DECLARADO


@pytest.mark.parametrize("nome", ["nfe", "cte", "mdfe"])
async def test_onb_221_reconfigurar_no_meio_desfaz_a_negativa(sessao_db, tenant_id, nome) -> None:
    modelo = _modelo(nome)
    escopo = await _declarar(sessao_db, tenant_id, nome)
    await _em_sequencia(sessao_db, escopo, modelo, modelo.resposta("589", 0, 0))
    linha = await servico.controle_ou_novo(sessao_db, escopo)
    servico.declarar(linha, _n(600))
    await sessao_db.commit()
    assert (await _estado(sessao_db, escopo))["negado"] is None
    estado = await _em_sequencia(sessao_db, escopo, modelo, _fila(modelo, 601))
    assert (estado["completo"], estado["intervalos"], estado["negado"]) == (True, [], None)


@pytest.mark.parametrize("nome", ["nfe", "cte", "mdfe"])
async def test_onb_221_137_zerado_nao_nega_e_589_tira_o_completo_ja_dado(
    sessao_db, tenant_id, nome
) -> None:
    modelo = _modelo(nome)
    escopo = await _declarar(sessao_db, tenant_id, nome)
    estado = await _em_sequencia(sessao_db, escopo, modelo, modelo.resposta("137", 0, 0))
    assert (estado["negado"], estado["completo"]) == (None, False)
    estado = await _em_sequencia(
        sessao_db, escopo, modelo, modelo.resposta("137", DECLARADO, DECLARADO)
    )
    assert estado["completo"] is True
    estado = await _em_sequencia(sessao_db, escopo, modelo, modelo.resposta("589", 0, 0))
    assert (estado["negado"], estado["completo"]) == ("589", False)


async def test_onb_221_negado_e_depois_corrigido_pelo_656_nao_gera_intervalo(
    sessao_db, tenant_id
) -> None:
    modelo = _modelo("nfe")
    escopo = await _declarar(sessao_db, tenant_id, "nfe")
    estado = await _em_sequencia(
        sessao_db,
        escopo,
        modelo,
        modelo.resposta("589", 0, 0),
        modelo.resposta("656", 500, 500),
    )
    assert (estado["ultimo"], estado["negado"]) == (500, None)
    estado = await _em_sequencia(sessao_db, escopo, modelo, _fila(modelo, 501))
    assert (estado["completo"], estado["intervalos"]) == (True, [])


async def test_onb_221_cursor_corrigido_pelo_an_volta_a_completo_com_137_zerado(
    sessao_db, tenant_id
) -> None:
    modelo = _modelo("nfe")
    escopo = await _declarar(sessao_db, tenant_id, "nfe")
    estado = await _em_sequencia(
        sessao_db,
        escopo,
        modelo,
        modelo.resposta("656", 500, 500),
        modelo.resposta("137", 0, 0),
    )
    assert (estado["ultimo"], estado["completo"]) == (500, True)


async def test_onb_221_o_controle_mostra_a_negativa_e_o_dono_corrige(
    cliente, tenant_pronto, endpoints_an, an, sessao_db
) -> None:
    cab = tenant_pronto["cabecalho"]
    await sessao_db.execute(update(Tenant).values(webhook_url="https://erp.exemplo.test/h"))
    await sessao_db.commit()
    await _configurar(cliente, cab, nsu_inicial="5000")
    for real in (600, 900):
        an.distribuicao.append(ret_dist("137", ult=real, maximo=real, motivo="Nada"))
        await _sincronizar(cliente, cab)
        an.relogio["agora"] += HORA_E_POUCO
    (controle,) = await _controle_v2(cliente, cab)
    negado = controle["nsu_inicial_negado"]
    assert (negado["nsu_declarado"], negado["cstat"], negado["max_nsu_do_an"]) == (
        _n(5000),
        "137",
        _n(900),
    )
    assert negado["motivo"] == "Nada" and negado["desde"]
    assert controle["completo"] is False
    assert controle["ultima_consulta_em"] is not None, "o AN respondeu, mesmo sem comprovar"
    (aviso,) = await _avisos_de(sessao_db, "recebido.nsu_negado")
    assert (aviso["nsu_declarado"], aviso["cstat"]) == (_n(5000), "137")

    corrigido = await _configurar(cliente, cab, nsu_inicial="900")
    assert corrigido.status_code == 200, corrigido.text
    assert corrigido.json()["nsu_inicial_negado"] is None
    an.distribuicao.append(ret_dist("138", ult=901, maximo=901, docs=((901, res_nfe(chave(1))),)))
    await _sincronizar(cliente, cab)
    (controle,) = await _controle_v2(cliente, cab)
    assert (controle["completo"], controle["intervalos_pulados"]) == (True, [])
    assert (await _configurar(cliente, cab, nsu_inicial="5")).status_code == 409


async def test_onb_221_mdfe_do_v1_negado_vira_intervalo(
    cliente, catalogo_mdfe, app_teste, sessao_db
) -> None:
    cab = (await tenant_com_escopo(cliente))["cabecalho"]
    await _enviar_a1(cliente, cab)
    assert (await _configurar(cliente, cab, modelo="mdfe", nsu_inicial="50")).status_code == 200
    duble = DubleMdfe()
    duble.respostas.extend(
        [ret_mdfe("589", ult=0, maximo=0), ret_mdfe("138", ult=51, maximo=51, nsus=(51,))]
    )
    app_teste.dependency_overrides[rota_mdfe.obter_transporte] = lambda: duble
    for _ in range(2):
        enviado = await cliente.post(f"{ROTA_MDFE}/consultar", json={"uf": "GO"}, headers=cab)
        assert enviado.status_code == 200, enviado.text
    (controle,) = await _controle_v2(cliente, cab, modelo="mdfe")
    assert [(int(i["de"]), int(i["ate"]), i["motivo"]) for i in controle["intervalos_pulados"]] == [
        (1, 50, "nsu_inicial_negado")
    ]
    assert controle["completo"] is False


# ------------------------------------------------------------------------------------------ sétima rodada: baixos


@pytest.mark.parametrize("via", ["v1", "v2", "mdfe"])
async def test_onb_221_lote_recusado_do_137_nao_faz_da_propria_espera_recusa_alheia(
    cliente, tenant_pronto, endpoints_an, an, app_teste, sessao_db, catalogo_mdfe, via
) -> None:
    cab = tenant_pronto["cabecalho"]
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: an
    if via == "mdfe":
        await _enviar_a1(cliente, cab)
        duble = DubleMdfe()
        # No MDF-e o lote do 137 só é recusado com o `maxNSU` atrás do `ultNSU`.
        duble.respostas.append(ret_mdfe("137", ult=500, maximo=400))
        app_teste.dependency_overrides[rota_mdfe.obter_transporte] = lambda: duble

        async def pedir():
            return await cliente.post(f"{ROTA_MDFE}/consultar", json={"uf": "GO"}, headers=cab)

    else:
        an.distribuicao.append(ret_dist("137", ult=500, maximo=500, motivo="x"))

        async def pedir():
            if via == "v1":
                await _envelhecer_v1(sessao_db)
                return await _consultar_v1(cliente, cab, ult_nsu="0")
            return await _sincronizar(cliente, cab)

    recusado = await pedir()
    assert recusado.status_code >= 400 and recusado.status_code != 429, recusado.text
    barrada = await pedir()
    assert barrada.status_code == 429, barrada.text
    tabela = DfeControle if via == "v1" else DistribuicaoDfeControle
    linha = await sessao_db.scalar(select(tabela).execution_options(populate_existing=True))
    assert (linha.barrado_desde, linha.barrado_motivo) == (None, None)


def test_onb_221_o_resumo_do_controle_do_v1_nao_sugere_lista_completa(app_teste) -> None:
    rota_v1 = app_teste.openapi()["paths"]["/v1/nfe/dfe/controle"]["get"]
    assert "completa" not in rota_v1["summary"]
    assert "não prova" in rota_v1["summary"]


# ------------------------------------------------------------------------------ sétima rodada: provas que faltavam


async def test_onb_221_mdfe_fila_so_com_repetidos_tambem_encerra_a_declaracao(
    cliente, catalogo_mdfe, app_teste
) -> None:
    cab = (await tenant_com_escopo(cliente))["cabecalho"]
    await _enviar_a1(cliente, cab)
    assert (await _configurar(cliente, cab, modelo="mdfe", nsu_inicial="3")).status_code == 200
    duble = DubleMdfe()
    duble.respostas.extend(
        [
            ret_mdfe("138", ult=4, maximo=9, nsus=(4,)),
            ret_mdfe("138", ult=4, maximo=4, nsus=(4,)),
        ]
    )
    app_teste.dependency_overrides[rota_mdfe.obter_transporte] = lambda: duble
    for pedido in ({"uf": "GO", "nsu": "4"}, {"uf": "GO"}):
        enviado = await cliente.post(f"{ROTA_MDFE}/consultar", json=pedido, headers=cab)
        assert enviado.status_code == 200, enviado.text
    assert enviado.json()["documentos_repetidos"] == 1 and not enviado.json()["documentos_gravados"]
    tarde = await _configurar(cliente, cab, modelo="mdfe", nsu_inicial="9000")
    assert tarde.status_code == 409, tarde.text


async def test_onb_221_mdfe_do_v1_rele_o_controle_anotado_durante_a_rede(
    cliente, catalogo_mdfe, app_teste, sessao_db, monkeypatch
) -> None:
    cab = (await tenant_com_escopo(cliente))["cabecalho"]
    await _enviar_a1(cliente, cab)
    monkeypatch.setattr(uso_do_an, "ESPERA_PELA_VEZ_S", 0.3)
    dentro, liberar = asyncio.Event(), asyncio.Event()

    class Segurado(DubleMdfe):
        async def enviar(self, *, url, corpo, timeout_s):
            if self.pedidos:
                dentro.set()
                await liberar.wait()
            return await super().enviar(url=url, corpo=corpo, timeout_s=timeout_s)

    duble = Segurado()
    duble.respostas.extend([ret_mdfe("138", ult=4, maximo=9, nsus=(4,))] * 1)
    duble.respostas.append(ret_mdfe("137", ult=9, maximo=9))
    app_teste.dependency_overrides[rota_mdfe.obter_transporte] = lambda: duble

    async def pedir():
        return await cliente.post(f"{ROTA_MDFE}/consultar", json={"uf": "GO"}, headers=cab)

    assert (await pedir()).status_code == 200
    primeira = asyncio.create_task(pedir())
    await dentro.wait()
    assert (await pedir()).status_code == 429
    liberar.set()
    assert (await primeira).status_code == 200
    linha = await sessao_db.scalar(
        select(DistribuicaoDfeControle).execution_options(populate_existing=True)
    )
    assert (linha.barrado_desde, linha.barrado_motivo) == (None, None)


async def test_onb_221_a_espera_do_v1_e_gravada_sobre_o_controle_relido(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db, monkeypatch
) -> None:
    """Entre o commit do 656 e a anotação da espera, o outro ambiente grava o cursor dele."""
    cab = tenant_pronto["cabecalho"]
    an = v1_nos_dois_ambientes
    parado, seguir = asyncio.Event(), asyncio.Event()
    original = nfe_dfe._anotar_espera

    async def anotar(*args, **kwargs):
        if not parado.is_set():
            parado.set()
            await seguir.wait()
        return await original(*args, **kwargs)

    # O controle já existe: a rota o leu antes da rede e ainda o tem na sessão.
    an.distribuicao.append(_sem_documento(0))
    assert (await _consultar_v1(cliente, cab, ult_nsu="0")).status_code == 200
    await _passar_as_esperas(sessao_db)
    monkeypatch.setattr(nfe_dfe, "_anotar_espera", anotar)
    an.distribuicao.append(ret_dist("656", ult=500, maximo=500, motivo="x"))
    primeira = asyncio.create_task(_consultar_v1(cliente, cab, ambiente="2", ult_nsu="0"))
    await parado.wait()
    await _envelhecer_v1(sessao_db)
    an.distribuicao.append(_producao(ret_dist("656", ult=300, maximo=300, motivo="x")))
    assert (await _consultar_v1(cliente, cab, ambiente="1", ult_nsu="0")).status_code == 200
    seguir.set()
    assert (await primeira).status_code == 200
    linhas = await _linhas_v1(sessao_db)
    cursores = {k: v for linha in linhas.values() for k, v in linha.cursores.items()}
    assert {k[0]: (int(v["nsu"]), bool(v.get("espera_ate"))) for k, v in cursores.items()} == {
        "1": (300, True),
        "2": (500, True),
    }


async def test_onb_221_cons_nsu_pelo_v1_nao_tira_o_completo_de_quem_usa_o_v2(
    cliente, tenant_pronto, endpoints_an, an, app_teste
) -> None:
    cab_a = tenant_pronto["cabecalho"]
    cab_b = await _outro_tenant_do_mesmo_cnpj(cliente)
    app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: an
    an.relogio["agora"] = datetime.now(UTC) - timedelta(hours=2)
    an.distribuicao.append(_sem_documento(0))
    await _sincronizar(cliente, cab_a)
    an.distribuicao.append(_sem_documento(7))
    assert (await _consultar_v1(cliente, cab_b, nsu="7")).status_code == 200
    (a,) = await _controle_v2(cliente, cab_a, ambiente="homologacao")
    assert a["completo"] is True


# ------------------------------------------------------------------------------------------ oitava rodada


@pytest.mark.parametrize("nega", ["589", "137"])
async def test_onb_221_negado_e_656_adiante_fecha_a_negativa_e_o_controle_segue_de_pe(
    cliente, tenant_pronto, endpoints_an, an, sessao_db, nega
) -> None:
    cab = tenant_pronto["cabecalho"]
    await _configurar(cliente, cab, nsu_inicial="5000")
    real = 0 if nega == "589" else 600
    for resposta in (
        ret_dist(nega, ult=real, maximo=real, motivo="x"),
        ret_dist("656", ult=5200, maximo=5200, motivo="x"),
    ):
        an.distribuicao.append(resposta)
        assert (await _sincronizar(cliente, cab)).status_code == 200
        an.relogio["agora"] += HORA_E_POUCO
    (controle,) = await _controle_v2(cliente, cab)
    assert controle["nsu_inicial_negado"] is None
    assert sorted((int(i["de"]), int(i["ate"])) for i in controle["intervalos_pulados"]) == [
        (1, 5000),
        (5001, 5200),
    ]
    an.distribuicao.append(
        ret_dist("138", ult=5201, maximo=5201, docs=((5201, res_nfe(chave(1))),))
    )
    assert (await _sincronizar(cliente, cab)).status_code == 200
    (controle,) = await _controle_v2(cliente, cab)
    assert controle["completo"] is False
    assert (await cliente.get("/v2/recebidos", headers=cab)).status_code == 200
    assert (await _configurar(cliente, cab, nsu_inicial="600")).status_code == 409


@pytest.mark.parametrize("nome", ["nfe", "cte", "mdfe"])
async def test_onb_221_o_656_nunca_aparece_como_negativa(sessao_db, tenant_id, nome) -> None:
    await sessao_db.execute(update(Tenant).values(webhook_url="https://erp.exemplo.test/h"))
    modelo = _modelo(nome)
    escopo = await _declarar(sessao_db, tenant_id, nome)
    estado = await _em_sequencia(
        sessao_db, escopo, modelo, modelo.resposta(modelo.consumo, 600, 600)
    )
    assert estado["negado"] is None
    assert await _avisos_de(sessao_db, "recebido.nsu_negado") == []


@pytest.mark.parametrize("ult", [1000, 600])
async def test_onb_221_resposta_de_pedido_superado_por_nova_declaracao_nao_vale(
    cliente, tenant_pronto, endpoints_an, an, monkeypatch, ult
) -> None:
    """`configurar` entra depois de a resposta confirmar a espera e antes de ela ser aplicada."""
    cab = tenant_pronto["cabecalho"]
    await _configurar(cliente, cab, nsu_inicial="5000")
    original = uso_do_an.Vez.respondida

    async def respondida(self, **kwargs):
        ate = await original(self, **kwargs)
        assert (await _configurar(cliente, cab, nsu_inicial="900")).status_code == 200
        return ate

    monkeypatch.setattr(uso_do_an.Vez, "respondida", respondida)
    an.distribuicao.append(ret_dist("137", ult=ult, maximo=ult, motivo="x"))
    resposta = await _sincronizar(cliente, cab)
    assert resposta.status_code == 200 and "descartada" in resposta.json()["motivo"]
    (controle,) = await _controle_v2(cliente, cab)
    assert (controle["ultimo_nsu"], controle["completo"]) == (_n(900), False)


async def test_onb_221_mdfe_do_v1_tambem_descarta_resposta_de_pedido_superado(
    cliente, catalogo_mdfe, app_teste, sessao_db, monkeypatch
) -> None:
    cab = (await tenant_com_escopo(cliente))["cabecalho"]
    await _enviar_a1(cliente, cab)
    await _configurar(cliente, cab, modelo="mdfe", nsu_inicial="50")
    original = uso_do_an.Vez.respondida

    async def respondida(self, **kwargs):
        ate = await original(self, **kwargs)
        await _configurar(cliente, cab, modelo="mdfe", nsu_inicial="9")
        return ate

    monkeypatch.setattr(uso_do_an.Vez, "respondida", respondida)
    duble = DubleMdfe()
    duble.respostas.append(ret_mdfe("137", ult=60, maximo=60))
    app_teste.dependency_overrides[rota_mdfe.obter_transporte] = lambda: duble
    enviado = await cliente.post(f"{ROTA_MDFE}/consultar", json={"uf": "GO"}, headers=cab)
    assert enviado.status_code == 200, enviado.text
    assert enviado.json()["ultimo_nsu"] == _n(9)


async def test_onb_221_a_negativa_sozinha_tira_o_completo(sessao_db, tenant_id) -> None:
    """Tudo o mais comprova: é a negativa que segura."""
    escopo = await _declarar(sessao_db, tenant_id, "nfe")
    linha = await servico.controle_ou_novo(sessao_db, escopo)
    linha.consultado_em = datetime.now(UTC)
    assert await rota._completo(sessao_db, linha) is True
    linha.nsu_negado_cstat, linha.nsu_negado_em = "589", datetime.now(UTC)
    assert await rota._completo(sessao_db, linha) is False


async def test_onb_221_656_que_alcanca_sem_passar_nao_fecha_a_negativa(
    sessao_db, tenant_id
) -> None:
    modelo = _modelo("cte")
    escopo = await _declarar(sessao_db, tenant_id, "cte")
    estado = await _em_sequencia(
        sessao_db,
        escopo,
        modelo,
        modelo.resposta("589", 0, 0),
        modelo.resposta("656", 6000, 6000),
    )
    assert (estado["negado"], estado["intervalos"]) == ("589", [])


@pytest.mark.parametrize(("ult", "maximo"), [(DECLARADO, 600), (600, DECLARADO)])
async def test_onb_221_o_an_alcanca_o_negado_pelo_ult_ou_pelo_max(
    sessao_db, tenant_id, ult, maximo
) -> None:
    modelo = _modelo("nfe")
    escopo = await _declarar(sessao_db, tenant_id, "nfe")
    estado = await _em_sequencia(
        sessao_db,
        escopo,
        modelo,
        modelo.resposta("589", 0, 0),
        modelo.resposta("137", ult, maximo),
    )
    assert (estado["negado"], estado["intervalos"]) == (None, [(1, DECLARADO)])


async def test_onb_221_o_intervalo_do_negado_nao_apaga_os_anteriores(sessao_db, tenant_id) -> None:
    modelo = _modelo("nfe")
    escopo = await _declarar(sessao_db, tenant_id, "nfe")
    linha = await servico.controle_ou_novo(sessao_db, escopo)
    linha.intervalos_pulados = [{"de": _n(9000), "ate": _n(9001)}]
    await sessao_db.commit()
    estado = await _em_sequencia(
        sessao_db, escopo, modelo, modelo.resposta("589", 0, 0), _fila(modelo, 5001)
    )
    assert estado["intervalos"] == [(9000, 9001), (1, DECLARADO)]


async def test_onb_221_guarda_o_maior_numero_que_o_an_informou(sessao_db, tenant_id) -> None:
    modelo = _modelo("nfe")
    escopo = await _declarar(sessao_db, tenant_id, "nfe")
    await _em_sequencia(
        sessao_db,
        escopo,
        modelo,
        modelo.resposta("137", 900, 900),
        modelo.resposta("137", 600, 600),
    )
    linha = await servico.controle_ou_novo(sessao_db, escopo)
    assert linha.nsu_negado_max == _n(900)


async def test_onb_221_aviso_da_negativa_mascara_o_cpf(sessao_db, tenant_id) -> None:
    await sessao_db.execute(update(Tenant).values(webhook_url="https://erp.exemplo.test/h"))
    modelo = _modelo("nfe")
    escopo = Escopo(tenant_id=tenant_id, cnpj=CPF, ambiente="2", modelo="nfe")
    linha = await servico.controle_ou_novo(sessao_db, escopo)
    servico.declarar(linha, _n(DECLARADO))
    await sessao_db.commit()
    await _consultar(sessao_db, escopo, modelo, modelo.resposta("589", 0, 0))
    (aviso,) = await _avisos_de(sessao_db, "recebido.nsu_negado")
    assert CPF not in aviso["interessado"] and "*" in aviso["interessado"]


async def test_onb_221_lote_recusado_atualiza_a_espera_e_nada_mais(sessao_db, tenant_id) -> None:
    escopo = await _declarar(sessao_db, tenant_id, "nfe")
    linha = await servico.controle_ou_novo(sessao_db, escopo)
    linha.motivo_espera = "consumo_indevido"
    await sessao_db.commit()
    linha = await servico.controle_ou_novo(sessao_db, escopo)
    linha.ultimo_cstat = "137"
    ate = datetime.now(UTC) + timedelta(hours=1)
    await servico.anotar_espera_propria(sessao_db, escopo, ate)
    relida = await servico.ler_controle(sessao_db, escopo)
    assert (relida.motivo_espera, relida.proxima_consulta_em) == ("sem_documentos", ate)
    assert relida.ultimo_cstat is None, "o que a resposta recusada escreveu foi desfeito"


async def test_onb_221_mdfe_do_v1_nao_julga_no_cons_nsu_e_marca_a_resposta_so_no_dist_nsu(
    cliente, catalogo_mdfe, app_teste, sessao_db
) -> None:
    cab = (await tenant_com_escopo(cliente))["cabecalho"]
    await _enviar_a1(cliente, cab)
    await _configurar(cliente, cab, modelo="mdfe", nsu_inicial="50")
    duble = DubleMdfe()
    duble.respostas.extend([ret_mdfe("589", ult=0, maximo=0), ret_mdfe("137", ult=50, maximo=50)])
    app_teste.dependency_overrides[rota_mdfe.obter_transporte] = lambda: duble

    async def linha():
        consulta = select(DistribuicaoDfeControle).execution_options(populate_existing=True)
        return await sessao_db.scalar(consulta)

    pontual = await cliente.post(
        f"{ROTA_MDFE}/consultar", json={"uf": "GO", "nsu": "7"}, headers=cab
    )
    assert pontual.status_code == 200, pontual.text
    atual = await linha()
    assert (atual.nsu_negado_cstat, atual.an_respondeu_em) == (None, None)
    continua = await cliente.post(f"{ROTA_MDFE}/consultar", json={"uf": "GO"}, headers=cab)
    assert continua.status_code == 200, continua.text
    assert (await linha()).an_respondeu_em is not None


async def test_onb_221_cons_nsu_do_v2_nao_conta_como_resposta_da_fila(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    cab = tenant_pronto["cabecalho"]
    an.distribuicao.append(_sem_documento(7))
    assert (await _sincronizar(cliente, cab, nsu="7")).status_code == 200
    (controle,) = await _controle_v2(cliente, cab, ambiente="homologacao")
    assert controle["ultima_consulta_em"] is None


async def test_onb_221_cons_nsu_do_v1_nao_anda_o_cursor(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db
) -> None:
    cab = tenant_pronto["cabecalho"]
    an = v1_nos_dois_ambientes
    an.distribuicao.append(_sem_documento(3))
    assert (await _consultar_v1(cliente, cab, ult_nsu="3")).status_code == 200
    await _envelhecer_v1(sessao_db)
    an.distribuicao.append(ret_dist("138", ult=900, maximo=900, docs=((900, res_nfe(chave(1))),)))
    pontual = await _consultar_v1(cliente, cab, nsu="900")
    assert pontual.status_code == 200, pontual.text
    assert pontual.json()["ultimo_nsu"] == _n(3), "o NSU 4 a 899 não pode ficar para trás"


def test_onb_221_o_contrato_diz_o_limite_do_nsu_inicial(app_teste) -> None:
    esquema = app_teste.openapi()["components"]["schemas"]["ConfigurarDistribuicaoIn"]
    assert "não é detectável" in esquema["properties"]["nsu_inicial"]["description"]
    pagina = Path("docs/integrations/contrato-v2.md").read_text(encoding="utf-8")
    assert "não é detectável" in pagina


async def test_onb_221_declarar_enquanto_a_resposta_e_aplicada_espera_o_commit(
    cliente, tenant_pronto, endpoints_an, an, monkeypatch
) -> None:
    """A trava do tenant é retomada depois da rede: o `configurar` entra depois, e é o que fica."""
    cab = tenant_pronto["cabecalho"]
    await _configurar(cliente, cab, nsu_inicial="500")
    original = servico.acertar_declaracao
    tarefas: list = []

    async def acertar(*args, **kwargs):
        tarefas.append(asyncio.create_task(_configurar(cliente, cab, nsu_inicial="900")))
        await asyncio.wait(tarefas, timeout=1.5)
        return await original(*args, **kwargs)

    monkeypatch.setattr(servico, "acertar_declaracao", acertar)
    an.distribuicao.append(ret_dist("137", ult=540, maximo=540, motivo="x"))
    assert (await _sincronizar(cliente, cab)).status_code == 200
    assert (await tarefas[0]).status_code == 200
    (controle,) = await _controle_v2(cliente, cab)
    assert controle["ultimo_nsu"] == _n(900)


async def test_onb_221_negado_ja_todo_registrado_fecha_sem_intervalo_nem_aviso_novo(
    sessao_db, tenant_id
) -> None:
    await sessao_db.execute(update(Tenant).values(webhook_url="https://erp.exemplo.test/h"))
    modelo = _modelo("nfe")
    escopo = await _declarar(sessao_db, tenant_id, "nfe")
    linha = await servico.controle_ou_novo(sessao_db, escopo)
    linha.intervalos_pulados = [{"de": _n(1), "ate": _n(DECLARADO)}]
    await sessao_db.commit()
    estado = await _em_sequencia(
        sessao_db, escopo, modelo, modelo.resposta("589", 0, 0), _fila(modelo, 5001)
    )
    assert (estado["negado"], estado["intervalos"]) == (None, [(1, DECLARADO)])
    assert await _avisos_de(sessao_db, "recebido.nsu_pulado") == []


# ------------------------------------------------------------------------------------------ nona rodada


def _estragar(resposta: bytes, *posicoes: int, defeito: str = "ileg") -> bytes:
    """Os `docZip` nas posições dadas (de 1 em diante) com o conteúdo ilegível, vazio, ou sem o atributo `NSU`."""
    return _md._estragar(resposta, tuple(defeito if i in posicoes else "" for i in range(1, 4)))


def _lote_de_tres() -> bytes:
    docs = tuple((n, res_nfe(chave(n))) for n in (1, 2, 3))
    return ret_dist("138", ult=3, maximo=3, docs=docs)


@pytest.mark.parametrize(
    ("posicoes", "defeito"),
    [((1,), "ileg"), ((1,), "vazio"), ((2,), "ileg"), ((3,), "ileg"), ((1, 2, 3), "ileg")],
)
async def test_onb_221_doczip_que_nao_se_le_vira_lacuna_em_qualquer_posicao(
    cliente, tenant_pronto, endpoints_an, an, posicoes, defeito
) -> None:
    cab = tenant_pronto["cabecalho"]
    an.distribuicao.append(_estragar(_lote_de_tres(), *posicoes, defeito=defeito))
    enviado = await _sincronizar(cliente, cab)
    assert enviado.status_code == 200, enviado.text
    (controle,) = await _controle_v2(cliente, cab)
    assert controle["lacunas"] == [_n(i) for i in posicoes]
    assert (controle["completo"], controle["ultimo_nsu"]) == (False, _n(3))


@pytest.mark.parametrize("nome", ["nfe", "cte", "mdfe"])
async def test_onb_221_primeiro_doczip_ilegivel_nos_tres_modelos(
    sessao_db, tenant_id, nome
) -> None:
    modelo = _modelo(nome)
    escopo = Escopo(tenant_id=tenant_id, cnpj=CNPJ_INTERESSADO, ambiente="2", modelo=nome)
    documento = modelo.documento(1)
    lote = modelo.resposta("138", 2, 2, ((1, documento), (2, documento)))
    await _consultar(sessao_db, escopo, modelo, _md._estragar(lote, ("ileg", "")))
    linha = await servico.ler_controle(sessao_db, escopo)
    assert (linha.ultimo_nsu, linha.lacunas) == (_n(2), [_n(1)])


async def test_onb_221_doczip_sem_nsu_nao_anda_o_cursor_nem_deixa_o_controle_em_dia(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    cab = tenant_pronto["cabecalho"]
    an.distribuicao.append(ret_dist("137", ult=0, maximo=0, motivo="x"))
    assert (await _sincronizar(cliente, cab)).status_code == 200
    (antes,) = await _controle_v2(cliente, cab)
    assert antes["completo"] is True
    an.relogio["agora"] += HORA_E_POUCO
    an.distribuicao.append(_estragar(_lote_de_tres(), 2, defeito="semnsu_ileg"))
    recusado = await _sincronizar(cliente, cab)
    assert recusado.status_code == 422, recusado.text
    (depois,) = await _controle_v2(cliente, cab)
    assert (depois["ultimo_nsu"], depois["completo"]) == (antes["ultimo_nsu"], False)


@pytest.mark.parametrize("posicoes", [(1,), (3,), (1, 2, 3)])
async def test_onb_221_v1_da_nfe_guarda_o_doczip_ilegivel(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, posicoes
) -> None:
    cab = tenant_pronto["cabecalho"]
    v1_nos_dois_ambientes.distribuicao.append(_estragar(_lote_de_tres(), *posicoes))
    enviado = await _consultar_v1(cliente, cab, ult_nsu="0")
    assert enviado.status_code == 200, enviado.text
    corpo = enviado.json()
    assert corpo["lacunas"] == [str(i) for i in posicoes]
    assert [(int(i["de"]), i["motivo"]) for i in corpo["intervalos_pulados"]] == [
        (i, "documento_ilegivel") for i in posicoes
    ]


async def test_onb_221_v1_da_nfe_recusa_doczip_sem_nsu(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes
) -> None:
    cab = tenant_pronto["cabecalho"]
    v1_nos_dois_ambientes.distribuicao.append(_estragar(_lote_de_tres(), 2, defeito="semnsu"))
    recusado = await _consultar_v1(cliente, cab, ult_nsu="0")
    assert recusado.status_code == 422, recusado.text


async def test_onb_221_declarar_o_mesmo_numero_negado_nao_apaga_a_negativa(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    cab = tenant_pronto["cabecalho"]
    await _configurar(cliente, cab, nsu_inicial="605")
    an.distribuicao.append(ret_dist("137", ult=600, maximo=600, motivo="x"))
    assert (await _sincronizar(cliente, cab)).status_code == 200
    assert (await _configurar(cliente, cab, nsu_inicial="605")).status_code == 200
    (controle,) = await _controle_v2(cliente, cab)
    assert controle["nsu_inicial_negado"]["nsu_declarado"] == _n(605)
    an.relogio["agora"] += HORA_E_POUCO
    an.distribuicao.append(ret_dist("137", ult=605, maximo=605, motivo="x"))
    assert (await _sincronizar(cliente, cab)).status_code == 200
    (controle,) = await _controle_v2(cliente, cab)
    assert [(int(i["de"]), int(i["ate"])) for i in controle["intervalos_pulados"]] == [(1, 605)]
    assert controle["completo"] is False


@pytest.mark.parametrize(
    ("novo", "segue_negado"), [(590, False), (600, False), (604, True), (700, True)]
)
async def test_onb_221_outro_numero_so_apaga_a_negativa_se_couber_no_que_o_an_informou(
    sessao_db, tenant_id, novo, segue_negado
) -> None:
    modelo = _modelo("nfe")
    escopo = await _declarar(sessao_db, tenant_id, "nfe")
    linha = await servico.controle_ou_novo(sessao_db, escopo)
    servico.declarar(linha, _n(605))
    await sessao_db.commit()
    await _consultar(sessao_db, escopo, modelo, modelo.resposta("137", 600, 600))
    linha = await servico.controle_ou_novo(sessao_db, escopo)
    servico.declarar(linha, _n(novo))
    negativa = rota._negativa(linha)
    assert (negativa and negativa.nsu_declarado) == (_n(novo) if segue_negado else None)
    assert linha.ultimo_nsu == _n(novo)


@pytest.mark.parametrize(
    ("cstat", "motivo"), [("137", "sem_documentos"), ("656", "consumo_indevido")]
)
async def test_onb_221_espera_da_resposta_superada_continua_sendo_do_tenant(
    cliente, tenant_pronto, endpoints_an, an, monkeypatch, cstat, motivo
) -> None:
    cab = tenant_pronto["cabecalho"]
    await _configurar(cliente, cab, nsu_inicial="500")
    original = uso_do_an.Vez.respondida

    async def respondida(self, **kwargs):
        ate = await original(self, **kwargs)
        await _configurar(cliente, cab, nsu_inicial="90")
        return ate

    with monkeypatch.context() as troca:
        troca.setattr(uso_do_an.Vez, "respondida", respondida)
        an.distribuicao.append(ret_dist(cstat, ult=500, maximo=500, motivo="x"))
        assert (await _sincronizar(cliente, cab)).status_code == 200
    seguinte = await _sincronizar(cliente, cab)
    assert seguinte.status_code == 429, seguinte.text
    (controle,) = await _controle_v2(cliente, cab)
    assert (controle["motivo_espera"], controle["barrado_desde"]) == (motivo, None)


async def test_onb_221_espera_da_resposta_superada_no_mdfe_do_v1(
    cliente, catalogo_mdfe, app_teste, sessao_db, monkeypatch
) -> None:
    cab = (await tenant_com_escopo(cliente))["cabecalho"]
    await _enviar_a1(cliente, cab)
    await _configurar(cliente, cab, modelo="mdfe", nsu_inicial="50")
    original = uso_do_an.Vez.respondida

    async def respondida(self, **kwargs):
        ate = await original(self, **kwargs)
        await _configurar(cliente, cab, modelo="mdfe", nsu_inicial="9")
        return ate

    monkeypatch.setattr(uso_do_an.Vez, "respondida", respondida)
    duble = DubleMdfe()
    duble.respostas.append(ret_mdfe("137", ult=60, maximo=60))
    app_teste.dependency_overrides[rota_mdfe.obter_transporte] = lambda: duble
    enviado = await cliente.post(f"{ROTA_MDFE}/consultar", json={"uf": "GO"}, headers=cab)
    assert enviado.status_code == 200, enviado.text
    assert enviado.json()["motivo_espera"] == "sem_documentos"


async def test_onb_221_lacuna_nao_lista_o_que_ja_esta_gravado(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    cab = tenant_pronto["cabecalho"]
    await _configurar(cliente, cab, nsu_inicial="5")
    docs = tuple((n, res_nfe(chave(n))) for n in (4, 5, 6, 7))
    an.distribuicao.append(
        ret_dist("138", ult=6, maximo=6, brutos=((6, "resNFe_v1.01.xsd", "AAAA"),))
    )
    assert (await _sincronizar(cliente, cab)).status_code == 200
    (antes,) = await _controle_v2(cliente, cab)
    assert antes["lacunas"] == [_n(6)]
    assert (await _configurar(cliente, cab, nsu_inicial="3")).status_code == 200
    an.relogio["agora"] += HORA_E_POUCO
    an.distribuicao.append(ret_dist("138", ult=7, maximo=7, docs=docs))
    assert (await _sincronizar(cliente, cab)).status_code == 200
    (controle,) = await _controle_v2(cliente, cab)
    assert controle["lacunas"] == []


async def test_onb_221_o_v1_guarda_um_numero_limitado_de_avulsos(sessao_db, tenant_id) -> None:
    controle = await dfe_repositorio.controle_do_par(
        sessao_db, tenant_id, cnpj=CNPJ_INTERESSADO, ambiente="2"
    )
    controle.cursores = {f"2:{CNPJ_INTERESSADO}": {"avulsos": list(range(1, 1001))}}
    await sessao_db.commit()
    resposta = ret_dist("138", ult=5000, maximo=5000, docs=((5000, res_nfe(chave(1))),))

    class Transporte:
        async def enviar(self, **_) -> bytes:
            return resposta

    await dfe_servico_nfe.consultar(
        sessao_db,
        tenant_id=tenant_id,
        cnpj=CNPJ_INTERESSADO,
        pedido=dfe_servico_nfe.PedidoDFe(nsu=_n(5000)),
        url="https://an.exemplo.test",
        ambiente="2",
        transporte=Transporte(),
    )
    controle = await dfe_repositorio.controle_do_par(
        sessao_db, tenant_id, cnpj=CNPJ_INTERESSADO, ambiente="2"
    )
    avulsos = controle.cursores[f"2:{CNPJ_INTERESSADO}"]["avulsos"]
    assert (len(avulsos), avulsos[-1], avulsos[0]) == (1000, 5000, 2)


@pytest.mark.parametrize(
    ("antes", "esperado"),
    [
        ("obtido_por_consulta", []),
        ("num_intervalo_pulado", [(1, 1, None), (2, 2, "documento_ilegivel"), (3, 3, None)]),
    ],
)
async def test_onb_221_o_ilegivel_da_fila_do_v1_respeita_o_que_ja_se_sabe_do_nsu(
    sessao_db, tenant_id, antes, esperado
) -> None:
    """Já obtido por `consNSU`, não vira pendência; dentro de um intervalo, fica sozinho e com o motivo."""
    marca = {"ambiente": "2", "interessado": CNPJ_INTERESSADO}
    controle = await dfe_repositorio.controle_do_par(
        sessao_db, tenant_id, cnpj=CNPJ_INTERESSADO, ambiente="2"
    )
    if antes == "obtido_por_consulta":
        controle.cursores = {f"2:{CNPJ_INTERESSADO}": {"avulsos": [2]}}
    else:
        controle.intervalos_pulados = [{"de": _n(1), "ate": _n(3), **marca}]
    await sessao_db.commit()
    resposta = _md._estragar(
        ret_dist("138", ult=2, maximo=2, docs=((2, res_nfe(chave(1))),)), ("ileg",)
    )

    class Transporte:
        async def enviar(self, **_) -> bytes:
            return resposta

    await dfe_servico_nfe.consultar(
        sessao_db,
        tenant_id=tenant_id,
        cnpj=CNPJ_INTERESSADO,
        pedido=dfe_servico_nfe.PedidoDFe(ult_nsu=_n(1)),
        url="https://an.exemplo.test",
        ambiente="2",
        transporte=Transporte(),
    )
    controle = await dfe_repositorio.controle_do_par(
        sessao_db, tenant_id, cnpj=CNPJ_INTERESSADO, ambiente="2"
    )
    assert [
        (int(i["de"]), int(i["ate"]), i.get("motivo")) for i in controle.intervalos_pulados
    ] == esperado


@pytest.mark.parametrize("nome", ["nfe", "cte", "mdfe"])
async def test_onb_221_buraco_no_lote_nao_lista_o_obtido_por_consulta(
    sessao_db, tenant_id, nome
) -> None:
    modelo = _modelo(nome)
    escopo = Escopo(tenant_id=tenant_id, cnpj=CNPJ_INTERESSADO, ambiente="2", modelo=nome)
    documento = modelo.documento(1)
    pontual = modelo.resposta("138", 6, 7, ((6, documento),))
    await _consultar(sessao_db, escopo, modelo, pontual, nsu="6")
    fila = modelo.resposta("138", 7, 7, ((5, documento), (7, documento)))
    await _consultar(sessao_db, escopo, modelo, fila)
    linha = await servico.ler_controle(sessao_db, escopo)
    assert (linha.ultimo_nsu, linha.lacunas) == (_n(7), [])


async def test_onb_221_mdfe_do_v1_nao_lista_como_lacuna_o_que_ja_esta_gravado(
    cliente, catalogo_mdfe, app_teste
) -> None:
    cab = (await tenant_com_escopo(cliente))["cabecalho"]
    await _enviar_a1(cliente, cab)
    duble = DubleMdfe()
    duble.respostas.extend(
        [
            ret_mdfe("138", ult=6, maximo=7, nsus=(6,)),
            ret_mdfe("138", ult=7, maximo=7, nsus=(5, 7)),
        ]
    )
    app_teste.dependency_overrides[rota_mdfe.obter_transporte] = lambda: duble
    for corpo in ({"uf": "GO", "nsu": "6"}, {"uf": "GO"}):
        enviado = await cliente.post(f"{ROTA_MDFE}/consultar", json=corpo, headers=cab)
        assert enviado.status_code == 200, enviado.text
    assert enviado.json()["lacunas"] == []


async def test_onb_221_mdfe_do_v1_tira_das_lacunas_o_que_a_fila_entrega_depois(
    sessao_db, tenant_id
) -> None:
    """A lacuna já listada e entregue pela própria fila (o cursor foi declarado mais atrás) sai da lista."""
    escopo = Escopo(tenant_id=tenant_id, cnpj=CNPJ_INTERESSADO, ambiente="2", modelo="mdfe")
    controle = await servico.controle_ou_novo(sessao_db, escopo)
    controle.ultimo_nsu, controle.max_nsu, controle.lacunas = _n(3), _n(3), [_n(5)]
    await sessao_db.commit()
    resposta = _md._resposta("mdfe", "138", 5, 5, (4, 5), ("", ""))
    await mdfe_dfe_servico.consultar(
        sessao_db,
        tenant_id=tenant_id,
        cnpj=CNPJ_INTERESSADO,
        ambiente="2",
        url="https://an.exemplo.test",
        cliente=ClienteSefaz(_md._Transporte(resposta)),
        agora=AGORA,
    )
    await sessao_db.commit()
    linha = await servico.ler_controle(sessao_db, escopo)
    assert (linha.ultimo_nsu, linha.lacunas) == (_n(5), [])


@pytest.mark.parametrize("defeito", ["doczip_sem_nsu", "fora_do_xsd"])
@pytest.mark.parametrize("nome", ["nfe", "cte", "mdfe"])
async def test_onb_221_lote_recusado_pela_rota_derruba_a_prova(
    cliente, tenant_pronto, endpoints_an, catalogo_mdfe, app_teste, an, nome, defeito
) -> None:
    cab = tenant_pronto["cabecalho"]
    modelo = _modelo(nome)
    em_dia = modelo.resposta("137", 0, 0)
    if defeito == "fora_do_xsd":
        ruim = em_dia.replace(b"</cStat>", b"</cStat><campoNovo/>", 1)
    else:
        docs = tuple((n, modelo.documento(n)) for n in (1, 2, 3))
        ruim = _md._estragar(modelo.resposta("138", 3, 3, docs), ("", "semnsu", ""))
    fila = _Fila(em_dia, ruim)
    app_teste.dependency_overrides[rota.obter_transporte] = lambda: fila
    pedido = {"modelo": nome, **({"uf_autor": "GO"} if nome == "cte" else {})}
    primeira = await _sincronizar(cliente, cab, **pedido)
    assert primeira.status_code == 200, primeira.text
    (antes,) = await _controle_v2(cliente, cab, modelo=nome)
    assert antes["completo"] is True
    an.relogio["agora"] += HORA_E_POUCO
    recusado = await _sincronizar(cliente, cab, **pedido)
    assert recusado.status_code in (422, 504), recusado.text
    assert "espere uma hora" in recusado.text
    if recusado.status_code == 504:
        assert recusado.json()["retryable"] is True
        assert recusado.headers["Retry-After"] == "3600"
    (depois,) = await _controle_v2(cliente, cab, modelo=nome)
    assert (depois["ultimo_nsu"], depois["completo"]) == (antes["ultimo_nsu"], False)


async def test_onb_221_lote_recusado_no_mdfe_do_v1_derruba_o_completo(
    cliente, tenant_pronto, endpoints_an, catalogo_mdfe, app_teste, an
) -> None:
    cab = tenant_pronto["cabecalho"]
    modelo = _modelo("mdfe")
    fila = _Fila(modelo.resposta("137", 0, 0))
    app_teste.dependency_overrides[rota.obter_transporte] = lambda: fila
    assert (await _sincronizar(cliente, cab, modelo="mdfe")).status_code == 200
    (antes,) = await _controle_v2(cliente, cab, modelo="mdfe")
    assert antes["completo"] is True

    depois_da_espera = an.relogio["agora"] + HORA_E_POUCO
    app_teste.dependency_overrides[rota_mdfe.agora] = lambda: depois_da_espera
    app_teste.dependency_overrides[rota_mdfe.relogio_da_resposta] = lambda: lambda: depois_da_espera
    duble = DubleMdfe()
    duble.respostas.append(ret_mdfe("138", ult=4, maximo=4, nsus=(4, 4)))
    app_teste.dependency_overrides[rota_mdfe.obter_transporte] = lambda: duble
    recusado = await cliente.post(f"{ROTA_MDFE}/consultar", json={"uf": "GO"}, headers=cab)
    assert recusado.status_code == 504, recusado.text
    (depois,) = await _controle_v2(cliente, cab, modelo="mdfe")
    assert (depois["ultimo_nsu"], depois["completo"]) == (antes["ultimo_nsu"], False)


@pytest.mark.parametrize(
    ("por", "defeito"),
    [
        *(
            (nome, defeito)
            for nome in ("nfe", "cte", "mdfe")
            for defeito in ("incoerente", "fora_do_leiaute")
        ),
        # A `/v1` não confere o retorno no XSD.
        ("nfe_v1", "incoerente"),
        ("mdfe_v1", "incoerente"),
    ],
)
async def test_onb_221_lote_recusado_de_um_tenant_derruba_a_prova_do_outro(
    cliente,
    tenant_pronto,
    endpoints_an,
    catalogo_mdfe,
    app_teste,
    an,
    v1_nos_dois_ambientes,
    sessao_db,
    por,
    defeito,
) -> None:
    """O AN entregou documentos ao interessado: `completo` cai para todo tenant do mesmo CNPJ, com o lote aceito ou não."""
    cab_a = tenant_pronto["cabecalho"]
    cab_b = await _outro_tenant_do_mesmo_cnpj(cliente)
    nome = por.removesuffix("_v1")
    modelo = _modelo(nome)
    em_dia = modelo.resposta("137", 0, 0)
    ruim = em_dia.replace(b"</cStat>", b"</cStat><campoNovo/>", 1)
    if defeito == "incoerente":
        docs = tuple((n, modelo.documento(n)) for n in (1, 2, 3))
        ruim = _md._estragar(modelo.resposta("138", 3, 3, docs), ("", "semnsu", ""))
    fila = _Fila(em_dia, ruim)
    app_teste.dependency_overrides[rota.obter_transporte] = lambda: fila
    pedido = {"modelo": nome, **({"uf_autor": "GO"} if nome == "cte" else {})}
    assert (await _sincronizar(cliente, cab_a, **pedido)).status_code == 200
    (antes,) = await _controle_v2(cliente, cab_a, modelo=nome)
    assert antes["completo"] is True

    an.relogio["agora"] += HORA_E_POUCO
    if por == "nfe_v1":
        await _passar_as_esperas(sessao_db)
        await sessao_db.commit()
        app_teste.dependency_overrides[nfe_dfe.obter_transporte] = lambda: fila
        recusado = await _consultar_v1(cliente, cab_b, ult_nsu="0")
    elif por == "mdfe_v1":
        momento = an.relogio["agora"]
        app_teste.dependency_overrides[rota_mdfe.agora] = lambda: momento
        app_teste.dependency_overrides[rota_mdfe.relogio_da_resposta] = lambda: lambda: momento
        app_teste.dependency_overrides[rota_mdfe.obter_transporte] = lambda: fila
        recusado = await cliente.post(f"{ROTA_MDFE}/consultar", json={"uf": "GO"}, headers=cab_b)
    else:
        recusado = await _sincronizar(cliente, cab_b, **pedido)
    assert recusado.status_code in (422, 504), recusado.text
    (depois,) = await _controle_v2(cliente, cab_a, modelo=nome)
    assert (depois["ultimo_nsu"], depois["completo"]) == (antes["ultimo_nsu"], False)


async def _negar_605(sessao, tenant_id, cstat: str, maximo: int):
    modelo = _modelo("nfe")
    escopo = await _declarar(sessao, tenant_id, "nfe")
    await _redeclarar(sessao, escopo, 605)
    await _consultar(sessao, escopo, modelo, modelo.resposta(cstat, maximo, maximo))
    return modelo, escopo


async def _redeclarar(sessao, escopo, numero: int):
    linha = await servico.controle_ou_novo(sessao, escopo)
    servico.declarar(linha, _n(numero))
    await sessao.commit()
    negativa = rota._negativa(linha)
    return None if negativa is None else int(negativa.nsu_declarado)


async def test_onb_221_declarar_menor_e_voltar_nao_apaga_a_negativa(sessao_db, tenant_id) -> None:
    modelo, escopo = await _negar_605(sessao_db, tenant_id, "137", 600)
    # Abaixo do que o AN tem, a negativa não vale; acima, volta a valer, com o `maxNSU` que ele informou.
    assert await _redeclarar(sessao_db, escopo, 590) is None
    assert await _redeclarar(sessao_db, escopo, 605) == 605
    await _consultar(
        sessao_db,
        escopo,
        modelo,
        modelo.resposta("137", 605, 605),
        agora=AGORA + ESPERA,
    )
    estado = await _estado(sessao_db, escopo)
    assert (estado["intervalos"], estado["completo"]) == ([(1, 605)], False)


async def test_onb_221_589_sem_maxnsu_segue_negando_do_numero_negado_para_cima(
    sessao_db, tenant_id
) -> None:
    _, escopo = await _negar_605(sessao_db, tenant_id, "589", 0)
    assert await _redeclarar(sessao_db, escopo, 700) == 700
    assert await _redeclarar(sessao_db, escopo, 590) is None
    assert await _redeclarar(sessao_db, escopo, 701) == 701


@pytest.mark.parametrize(
    ("nome", "cstat"),
    [
        *((nome, cstat) for nome in ("nfe", "cte", "mdfe") for cstat in ("137", "589")),
        # Na NF-e o consumo indevido faz o cursor recuar, e a negativa se encerra aí.
        ("cte", "656"),
        ("mdfe", "678"),
    ],
)
async def test_onb_221_o_maxnsu_informado_substitui_o_estimado_do_589_sem_ele(
    sessao_db, tenant_id, nome, cstat
) -> None:
    modelo = _modelo(nome)
    escopo = await _declarar(sessao_db, tenant_id, nome)
    await _redeclarar(sessao_db, escopo, 700)
    respostas = [(700, "589", 0), (700, cstat, 600), (650, "137", 650)]
    for i, (declarado, codigo, maximo) in enumerate(respostas):
        await _redeclarar(sessao_db, escopo, declarado)
        await _consultar(
            sessao_db,
            escopo,
            modelo,
            modelo.resposta(codigo, maximo, maximo),
            agora=AGORA + i * ESPERA,
        )
    # 650 estava acima dos 600 que o AN disse ter: nada até ele veio pela distribuição.
    estado = await _estado(sessao_db, escopo)
    assert (estado["intervalos"], estado["completo"]) == ([(1, 650)], False)


@pytest.mark.parametrize("nsu", ["abc", "²", ""])
async def test_onb_221_v1_da_nfe_recusa_doczip_ilegivel_sem_numero(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, nsu
) -> None:
    cab = tenant_pronto["cabecalho"]
    lote = _estragar(_lote_de_tres(), 2).replace(f'NSU="{_n(2)}"'.encode(), f'NSU="{nsu}"'.encode())
    v1_nos_dois_ambientes.distribuicao.append(lote)
    recusado = await _consultar_v1(cliente, cab, ult_nsu="0")
    assert recusado.status_code == 422, recusado.text


@pytest.mark.parametrize(
    "nsus", [(1, 2, 2), (1, 3, 2)], ids=["ilegivel_repetido", "ilegivel_fora_de_ordem"]
)
@pytest.mark.parametrize("nome", ["nfe", "cte", "mdfe"])
async def test_onb_221_a_ordem_conta_o_ilegivel(sessao_db, tenant_id, nome, nsus) -> None:
    modelo = _modelo(nome)
    escopo = Escopo(tenant_id=tenant_id, cnpj=CNPJ_INTERESSADO, ambiente="2", modelo=nome)
    docs = tuple((n, modelo.documento(1)) for n in nsus)
    ruim = _md._estragar(modelo.resposta("138", 3, 3, docs), ("", "", "ileg"))
    if nsus == (1, 3, 2):
        ruim = _md._estragar(modelo.resposta("138", 3, 3, docs), ("", "ileg", ""))
    with pytest.raises(servico.LoteIncoerente, match="repetido ou fora da ordem"):
        await _consultar(sessao_db, escopo, modelo, ruim)


@pytest.mark.parametrize("nome", ["nfe", "cte", "mdfe"])
async def test_onb_221_o_ilegivel_aparece_entre_os_recusados(sessao_db, tenant_id, nome) -> None:
    modelo = _modelo(nome)
    escopo = await _declarar(sessao_db, tenant_id, nome)
    pontual = modelo.resposta("138", 6, 7, ((6, modelo.documento(6)),))
    resumo = await _consultar(sessao_db, escopo, modelo, _md._estragar(pontual, ("ileg",)), nsu="6")
    assert (resumo.gravados, resumo.recusados) == (0, (_n(6),))


@pytest.mark.parametrize("nome", ["nfe", "cte", "mdfe"])
async def test_onb_221_gravado_de_outro_ambiente_nao_tira_lacuna(
    sessao_db, tenant_id, nome
) -> None:
    modelo = _modelo(nome)
    homologacao = Escopo(tenant_id=tenant_id, cnpj=CNPJ_INTERESSADO, ambiente="2", modelo=nome)
    pontual = modelo.resposta("138", 5, 5, ((5, modelo.documento(5)),))
    await _consultar(sessao_db, homologacao, modelo, pontual, nsu="5")
    producao = Escopo(tenant_id=tenant_id, cnpj=CNPJ_INTERESSADO, ambiente="1", modelo=nome)
    assert await servico.gravados_entre_as(sessao_db, homologacao, {_n(5)}) == {_n(5)}
    assert await servico.gravados_entre_as(sessao_db, producao, {_n(5)}) == set()
    outro_cnpj = Escopo(tenant_id=tenant_id, cnpj="11444777000161", ambiente="2", modelo=nome)
    assert await servico.gravados_entre_as(sessao_db, outro_cnpj, {_n(5)}) == set()
    assert await servico.nsus_gravados(sessao_db, producao, _n(1), _n(9)) == []


async def test_onb_221_v1_ilegivel_fica_pendente_mesmo_com_o_nsu_gravado_no_outro_ambiente(
    cliente, tenant_pronto, endpoints_an, v1_nos_dois_ambientes, sessao_db
) -> None:
    """O NSU é por interessado e ambiente: o documento de homologação não prova que o de produção chegou."""
    cab = tenant_pronto["cabecalho"]
    v1_nos_dois_ambientes.distribuicao += [
        _lote_de_tres(),
        _producao(_estragar(_lote_de_tres(), 2)),
    ]
    assert (await _consultar_v1(cliente, cab, ult_nsu="0")).status_code == 200
    await _envelhecer_v1(sessao_db)
    await _passar_as_esperas(sessao_db)
    producao = await _consultar_v1(cliente, cab, ambiente="1", ult_nsu="0")
    assert producao.status_code == 200, producao.text
    pendentes = producao.json()["intervalos_pulados"]
    assert [(int(p["de"]), int(p["ate"])) for p in pendentes] == [(2, 2)], pendentes


def test_onb_221_o_ilegivel_nao_gasta_o_teto_da_lista_de_lacunas() -> None:
    faltam = nfe_dfe_motor.lacunas_do_lote(
        recebidos=("53",), nsu_pedido="0", ultimo_nsu="53", ilegiveis=("1", "2")
    )
    assert faltam == tuple(str(n) for n in range(1, 53))


# ---------------------------------------------------------------- dfe6: só o distNSU marca a resposta da fila


async def test_onb_221_cons_nsu_pelo_v2_nao_tira_o_completo_de_outro_tenant(
    cliente, tenant_pronto, endpoints_an, an
) -> None:
    """O `consNSU` de outro tenant do mesmo CNPJ, pelo `/v2`, não é resposta da fila (`distribuiu` só no `distNSU`): o
    `completo` de quem está em dia continua."""
    cab_a = tenant_pronto["cabecalho"]
    cab_b = await _outro_tenant_do_mesmo_cnpj(cliente)
    an.relogio["agora"] = datetime.now(UTC) - timedelta(hours=2)
    an.distribuicao.append(_sem_documento(0))
    await _sincronizar(cliente, cab_a)
    (antes,) = await _controle_v2(cliente, cab_a, ambiente="homologacao")
    assert antes["completo"] is True
    # Duas horas depois: se o `consNSU` contasse como resposta da fila, ela seria mais nova que a consulta de A.
    an.relogio["agora"] = datetime.now(UTC)
    an.distribuicao.append(_sem_documento(7))
    assert (await _sincronizar(cliente, cab_b, nsu="7")).status_code == 200
    (a,) = await _controle_v2(cliente, cab_a, ambiente="homologacao")
    assert a["completo"] is True


async def test_onb_221_cons_nsu_do_mdfe_pelo_v1_nao_tira_o_completo_de_outro_tenant(
    cliente, catalogo_mdfe, app_teste
) -> None:
    """O mesmo no MDF-e da v1: o `consNSU` de outro tenant do mesmo CNPJ não tira o `completo` de quem está em dia."""
    cab_a = (await tenant_com_escopo(cliente))["cabecalho"]
    await _enviar_a1(cliente, cab_a)
    duble = DubleMdfe()
    duble.respostas.extend([ret_mdfe("137", ult=0, maximo=0), ret_mdfe("137", ult=7, maximo=7)])
    app_teste.dependency_overrides[rota_mdfe.obter_transporte] = lambda: duble
    continua = await cliente.post(f"{ROTA_MDFE}/consultar", json={"uf": "GO"}, headers=cab_a)
    assert continua.status_code == 200, continua.text
    (antes,) = await _controle_v2(cliente, cab_a, modelo="mdfe")
    assert antes["completo"] is True
    cab_b = await _outro_tenant_do_mesmo_cnpj(cliente)
    pontual = await cliente.post(
        f"{ROTA_MDFE}/consultar", json={"uf": "GO", "nsu": "7"}, headers=cab_b
    )
    assert pontual.status_code == 200, pontual.text
    (a,) = await _controle_v2(cliente, cab_a, modelo="mdfe")
    assert a["completo"] is True
