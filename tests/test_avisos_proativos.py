"""ML-4: avisos proativos — prazo de contingência próximo, lacuna de numeração, serviço degradado em todos os
motores e as métricas de estado. PostgreSQL real; o relógio entra por parâmetro."""

from __future__ import annotations

import asyncio
import random
import subprocess
import sys
import time
import tracemalloc
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.consumidores import contexto
from app.core.resiliencia import executar, registro_padrao
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2, InutilizacaoV2
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeInutilizacao
from app.db.models.numeracao import NumeracaoIdentidade
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant, TenantCertificate
from app.db.session import obter_engine, obter_sessionmaker
from app.nfe.identidade import mascarar
from app.webhooks import avisos, proativos
from app.worker import main as worker
from sqlalchemy import select, text

from tests import contrato_v2_transportes_comum as transportes
from tests.contingencia_v2_comum import (
    cadastrar_endpoints,
    com_webhook,
    corpo_em_contingencia,
    emitir,
)
from tests.test_contingencia_nfce import endpoints_nfce

__all__ = ["endpoints_nfce"]

AGORA = datetime(2027, 1, 10, 12, 0, tzinfo=UTC)
PROXIMO = "contingencia.prazo_proximo"
LACUNA = "numeracao.lacuna"
DEGRADADO = "servico.degradado"
CNPJ = "11222333000181"
_TP_AMB = {"producao": "1", "homologacao": "2"}
_MODELO = {TipoDocumento.NFE: 55, TipoDocumento.NFCE: 65, TipoDocumento.CTE: 57}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture(autouse=True)
def _sessao_do_worker(monkeypatch):
    monkeypatch.setattr("app.db.session.obter_sessionmaker_worker", obter_sessionmaker)


async def _tenant(sessao_db, *, webhook: bool = True) -> Tenant:
    tenant = Tenant(
        slug=f"proativo-{uuid.uuid4().hex[:10]}",
        nome="Tenant proativo",
        api_key_hash=uuid.uuid4().hex,
        api_key_prefix=uuid.uuid4().hex[:8],
        webhook_url="https://erp.example.com/hook" if webhook else None,
    )
    sessao_db.add(tenant)
    await sessao_db.commit()
    return tenant


async def _documento(
    sessao_db,
    tenant: Tenant,
    *,
    numero: int | None = None,
    serie: int = 1,
    tipo: TipoDocumento = TipoDocumento.NFE,
    criado_em: datetime = AGORA - timedelta(days=3),
    protocolo: str | None = None,
    codigo_status: str | None = None,
    v2: str | None = None,
    consumidor_id: uuid.UUID | None = None,
    cnpj: str = CNPJ,
    ambiente: str = "homologacao",
    cuf: str = "52",
) -> FiscalDocument:
    meio = f"{_MODELO[tipo]:02d}{serie:03d}{numero or 0:09d}"
    documento = FiscalDocument(
        tenant_id=tenant.id,
        tipo_documento=tipo,
        chave=f"{cuf}2701{cnpj}{meio}{uuid.uuid4().int % 10**10:010d}",
        ambiente=AmbienteFiscal(ambiente),
        updated_at=criado_em,
        numero=None if numero is None else str(numero),
        serie=str(serie),
        protocolo=protocolo,
        codigo_status=codigo_status,
        created_at=criado_em,
    )
    sessao_db.add(documento)
    await sessao_db.flush()
    if v2 is not None:
        sessao_db.add(
            DocumentoV2(
                tenant_id=tenant.id,
                consumidor_id=consumidor_id,
                modelo="nfe",
                referencia=uuid.uuid4().hex,
                hash_pedido="0" * 64,
                ambiente=v2,
                estado="em_contingencia",
                fiscal_document_id=documento.id,
                calculo={},
            )
        )
    await sessao_db.commit()
    return documento


async def _contingencia(
    sessao_db,
    tenant: Tenant,
    *,
    prazo: datetime | None,
    status: str = "pendente",
    modelo: str = "65",
    v2: str | None = None,
    protocolo: str | None = None,
    consumidor_id: uuid.UUID | None = None,
) -> DocumentoContingencia:
    documento = await _documento(
        sessao_db, tenant, v2=v2, protocolo=protocolo, consumidor_id=consumidor_id
    )
    linha = DocumentoContingencia(
        tenant_id=tenant.id,
        fiscal_document_id=documento.id,
        modelo=modelo,
        chave=documento.chave,
        tp_emis="9" if modelo == "65" else "2",
        uf="GO",
        ambiente="2",
        autorizador="normal",
        status=status,
        emitido_em=AGORA - timedelta(hours=20),
        prazo_transmissao=prazo,
        dh_cont=AGORA - timedelta(hours=20),
        justificativa="SEFAZ de origem fora do ar",
    )
    sessao_db.add(linha)
    await sessao_db.commit()
    return linha


async def _avisos(sessao_db, tipo: str, tenant: Tenant | None = None) -> list[WebhookDelivery]:
    await avisos.esperar_avisos()
    consulta = select(WebhookDelivery).where(WebhookDelivery.tipo_evento == tipo)
    if tenant is not None:
        consulta = consulta.where(WebhookDelivery.tenant_id == tenant.id)
    consulta = consulta.execution_options(populate_existing=True)
    return list((await sessao_db.scalars(consulta.order_by(WebhookDelivery.created_at))).all())


# ------------------------------------------------------------------ contingencia.prazo_proximo


async def _prazo(agora: datetime = AGORA) -> int:
    async with obter_sessionmaker()() as sessao:
        return await proativos.avisar_prazos_proximos(sessao, agora=agora)


@pytest.mark.parametrize(
    ("falta", "avisa"),
    [
        (timedelta(hours=6, seconds=1), False),
        (timedelta(hours=6), True),
        (timedelta(0), True),
        (timedelta(seconds=-1), False),
    ],
)
async def test_prazo_proximo_nos_limites_do_relogio(sessao_db, falta, avisa) -> None:
    tenant = await _tenant(sessao_db)
    await _contingencia(sessao_db, tenant, prazo=AGORA + falta)
    assert await _prazo() == int(avisa)
    assert len(await _avisos(sessao_db, PROXIMO)) == int(avisa)


async def test_prazo_proximo_um_aviso_por_chave_com_o_documento_do_v1(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    linha = await _contingencia(sessao_db, tenant, prazo=AGORA + timedelta(hours=2))
    prazo = linha.prazo_transmissao
    assert await _prazo() == 1
    assert await _prazo(AGORA + timedelta(minutes=15)) == 0
    [aviso] = await _avisos(sessao_db, PROXIMO)
    assert aviso.payload == {
        "chave": linha.chave,
        "modelo": "65",
        "prazo_transmissao": prazo.isoformat(),
        "prazo_regra": aviso.payload["prazo_regra"],
    }
    assert aviso.payload["prazo_regra"]
    assert aviso.consumidor_id is None


@pytest.mark.parametrize(
    "extra",
    [
        {"status": "autorizada"},
        {"status": "rejeitada"},
        {"prazo": None},
        {"v2": "simulacao"},
        {"protocolo": "152270000000001"},
    ],
    ids=["autorizada", "rejeitada", "sem-prazo", "simulada", "documento-ja-autorizado"],
)
async def test_prazo_proximo_nao_avisa(sessao_db, extra) -> None:
    tenant = await _tenant(sessao_db)
    await _contingencia(sessao_db, tenant, **{"prazo": AGORA + timedelta(hours=1), **extra})
    assert await _prazo() == 0
    assert await _avisos(sessao_db, PROXIMO) == []


async def test_prazo_proximo_nao_avisa_a_substituida(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    linha = await _contingencia(
        sessao_db, tenant, prazo=AGORA + timedelta(hours=1), v2="homologacao"
    )
    anterior = await sessao_db.scalar(
        select(DocumentoV2).where(DocumentoV2.fiscal_document_id == linha.fiscal_document_id)
    )
    sessao_db.add(
        DocumentoV2(
            tenant_id=tenant.id,
            modelo="nfe",
            referencia=uuid.uuid4().hex,
            substitui_referencia=anterior.referencia,
            hash_pedido="0" * 64,
            ambiente="homologacao",
            estado="autorizado",
            calculo={},
        )
    )
    await sessao_db.commit()
    assert await _prazo() == 0


async def test_prazo_proximo_em_paralelo_da_um_so_aviso(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    for _ in range(3):
        await _contingencia(sessao_db, tenant, prazo=AGORA + timedelta(hours=1))
    await asyncio.gather(_prazo(), _prazo())
    assert len(await _avisos(sessao_db, PROXIMO)) == 3


async def test_queda_antes_do_commit_nao_perde_nem_duplica(sessao_db, monkeypatch) -> None:
    """A marca de "já avisado" é a própria entrega: ou as duas coisas vão ao banco, ou nenhuma."""
    tenant = await _tenant(sessao_db)
    await _contingencia(sessao_db, tenant, prazo=AGORA + timedelta(hours=1))
    async with obter_sessionmaker()() as sessao:

        async def cai() -> None:
            raise ConnectionError("o worker morreu antes do commit")

        monkeypatch.setattr(sessao, "commit", cai)
        with pytest.raises(ConnectionError):
            await proativos.avisar_prazos_proximos(sessao, agora=AGORA)
    assert await _avisos(sessao_db, PROXIMO) == []
    assert await _prazo() == 1
    assert await _prazo() == 0
    assert len(await _avisos(sessao_db, PROXIMO)) == 1


async def test_tenant_sem_webhook_recebe_o_aviso_quando_configurar(sessao_db) -> None:
    tenant = await _tenant(sessao_db, webhook=False)
    await _contingencia(sessao_db, tenant, prazo=AGORA + timedelta(hours=1))
    assert await _prazo() == 0
    tenant.webhook_url = "https://erp.example.com/hook"
    await sessao_db.commit()
    assert await _prazo() == 1


async def test_prazo_proximo_fica_no_tenant_dono(sessao_db) -> None:
    um, outro = await _tenant(sessao_db), await _tenant(sessao_db)
    linha = await _contingencia(sessao_db, um, prazo=AGORA + timedelta(hours=1))
    await _contingencia(sessao_db, outro, prazo=AGORA + timedelta(days=2))
    assert await _prazo() == 1
    assert [a.payload["chave"] for a in await _avisos(sessao_db, PROXIMO, um)] == [linha.chave]
    assert await _avisos(sessao_db, PROXIMO, outro) == []


async def test_prazo_proximo_de_documento_emitido_pela_rota(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    await cadastrar_endpoints(sessao_db)
    await com_webhook(cliente, tenant_pronto)
    resposta = await emitir(cliente, tenant_pronto, "nfce", corpo_em_contingencia("nfce", "9"))
    assert resposta.status_code == 201, resposta.text
    linha = await sessao_db.scalar(select(DocumentoContingencia))
    agora = linha.prazo_transmissao - timedelta(hours=1)
    assert await worker.avisar_prazos_de_contingencia({"agora": agora}) == {"enfileirados": 1}
    [aviso] = await _avisos(sessao_db, PROXIMO)
    assert aviso.payload["chave"] == resposta.json()["chave"]
    nomes = {getattr(c.coroutine, "__name__", "") for c in worker.WorkerSettings.cron_jobs}
    assert {"avisar_prazos_de_contingencia", "avisar_lacunas_de_numeracao"} <= nomes


# ------------------------------------------------------------------ numeracao.lacuna


async def _lacunas(agora: datetime = AGORA) -> tuple[int, int]:
    """(avisos enfileirados, faixas abertas)."""
    async with obter_sessionmaker()() as sessao:
        enfileirados, abertas, com_erro = await proativos.avisar_lacunas(sessao, agora=agora)
    assert com_erro == 0
    return enfileirados, abertas


async def _serie(
    sessao_db,
    tenant: Tenant,
    *,
    serie: int = 1,
    modelo: int = 55,
    cnpj: str = CNPJ,
    ambiente: str = "homologacao",
    proximo: int = 100_000,
) -> None:
    sessao_db.add(
        NumeracaoIdentidade(
            tenant_id=tenant.id,
            cnpj_emitente=cnpj,
            modelo=modelo,
            serie=serie,
            ambiente=_TP_AMB[ambiente],
            proximo_numero=proximo,
        )
    )
    await sessao_db.commit()


async def _autorizada(sessao_db, tenant: Tenant, numero: int, **extra) -> FiscalDocument:
    return await _documento(sessao_db, tenant, numero=numero, protocolo="152270000000001", **extra)


async def _faixas_avisadas(sessao_db, tenant: Tenant | None = None) -> list[tuple[int, int]]:
    return sorted(
        (a.payload["inicio"], a.payload["fim"]) for a in await _avisos(sessao_db, LACUNA, tenant)
    )


async def test_lacuna_avisa_uma_vez_por_faixa(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1)
    await _documento(sessao_db, tenant, numero=3, codigo_status="225")  # rejeitada: não ocupa
    await _autorizada(sessao_db, tenant, 5)
    assert await _lacunas() == (1, 1)
    assert await _lacunas(AGORA + timedelta(days=1)) == (0, 1)
    [aviso] = await _avisos(sessao_db, LACUNA)
    assert aviso.payload == {
        "modelo": "55",
        "serie": 1,
        "cnpj": CNPJ,
        "ambiente": "homologacao",
        "inicio": 2,
        "fim": 4,
        "inutilizacao_disponivel": True,
        "orientacao": proativos.ORIENTACAO_COM_INUTILIZACAO,
        "ocorrido_em": AGORA.isoformat(timespec="seconds"),
    }
    assert aviso.consumidor_id is None


async def test_lacuna_em_paralelo_da_um_so_aviso(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1)
    await _autorizada(sessao_db, tenant, 3)
    await asyncio.gather(_lacunas(), _lacunas())
    assert await _faixas_avisadas(sessao_db) == [(2, 2)]


async def test_serie_migrada_conta_do_primeiro_numero_conhecido(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 5000, criado_em=AGORA - timedelta(days=5))
    await _autorizada(sessao_db, tenant, 5001, criado_em=AGORA - timedelta(days=4))
    assert await _lacunas() == (0, 0)
    # Regularização posterior de um número antigo não transforma o passado da migração em lacuna.
    await _autorizada(sessao_db, tenant, 100, criado_em=AGORA - timedelta(days=2))
    assert await _lacunas() == (0, 0)
    assert await _avisos(sessao_db, LACUNA) == []


@pytest.mark.parametrize(
    ("idade", "avisa"), [(timedelta(hours=24), False), (timedelta(hours=24, seconds=1), True)]
)
async def test_lacuna_so_com_mais_de_24_horas(sessao_db, idade, avisa) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1)
    await _autorizada(sessao_db, tenant, 3, criado_em=AGORA - idade)
    await _autorizada(sessao_db, tenant, 9, criado_em=AGORA - timedelta(minutes=1))
    assert await _lacunas() == ((1, 1) if avisa else (0, 0))


@pytest.mark.parametrize(
    "extra",
    [
        {"codigo_status": None},
        {"codigo_status": "SEM_CONF"},
        {"codigo_status": "110"},
        {"codigo_status": "218"},
        {"codigo_status": "100"},
        {"codigo_status": "104"},
        {"codigo_status": "150"},
    ],
    ids=[
        "sem-veredito",
        "sem-confirmacao",
        "denegada",
        "numero-preso",
        "autorizada-sem-protocolo",
        "lote-processado",
        "fora-de-prazo-sem-protocolo",
    ],
)
async def test_numero_ocupado_nao_e_lacuna(sessao_db, extra) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1)
    await _documento(sessao_db, tenant, numero=2, **extra)
    await _autorizada(sessao_db, tenant, 3)
    assert await _lacunas() == (0, 0)


async def test_serie_so_de_simulacao_nao_avisa(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1, v2="simulacao")
    await _autorizada(sessao_db, tenant, 7, v2="simulacao")
    assert await _lacunas() == (0, 0)


async def _inutilizada(
    sessao_db,
    tenant: Tenant,
    inicio: int,
    fim: int,
    *,
    cstat: str = "102",
    v2: str | None = None,
    serie: int = 1,
    modelo: int = 55,
    cnpj: str = CNPJ,
    ambiente: str = "homologacao",
    criado_em: datetime = AGORA - timedelta(days=2),
) -> None:
    linha = NfeInutilizacao(
        tenant_id=tenant.id,
        cuf="52",
        ano="27",
        cnpj=cnpj,
        modelo=str(modelo),
        serie=str(serie),
        xml_pedido=f"<inutNFe><tpAmb>{_TP_AMB[ambiente]}</tpAmb></inutNFe>",
        numero_inicial=str(inicio),
        numero_final=str(fim),
        justificativa="falha no sistema do emissor",
        cstat=cstat,
        created_at=criado_em,
    )
    sessao_db.add(linha)
    await sessao_db.flush()
    if v2 is not None:
        sessao_db.add(
            InutilizacaoV2(
                tenant_id=tenant.id,
                modelo="nfe",
                referencia=uuid.uuid4().hex,
                hash_pedido="0" * 64,
                ambiente=v2,
                estado="homologada",
                nfe_inutilizacao_id=linha.id,
            )
        )
    await sessao_db.commit()


async def test_faixa_inutilizada_sai_da_lacuna_e_o_resto_nao_repete(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1)
    await _autorizada(sessao_db, tenant, 10)
    assert await _lacunas() == (1, 1)
    await _inutilizada(sessao_db, tenant, 2, 4)
    # O que sobrou (5 a 9) já foi avisado dentro de 2 a 9.
    assert await _lacunas() == (0, 1)
    await _inutilizada(sessao_db, tenant, 5, 9)
    assert await _lacunas() == (0, 0)


async def test_inutilizacao_recusada_nao_ocupa(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1)
    await _inutilizada(sessao_db, tenant, 2, 2, cstat="241")
    await _autorizada(sessao_db, tenant, 3)
    assert await _lacunas() == (1, 1)


async def test_modelo_sem_inutilizacao_nao_a_sugere(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant, serie=2, modelo=57)
    await _autorizada(sessao_db, tenant, 1, serie=2, tipo=TipoDocumento.CTE)
    await _autorizada(sessao_db, tenant, 3, serie=2, tipo=TipoDocumento.CTE)
    assert await _lacunas() == (1, 1)
    [aviso] = await _avisos(sessao_db, LACUNA)
    assert aviso.payload["modelo"] == "57" and aviso.payload["inutilizacao_disponivel"] is False
    assert aviso.payload["orientacao"] == proativos.ORIENTACAO_SEM_INUTILIZACAO
    assert "inutilize" not in aviso.payload["orientacao"]


async def test_lacuna_fica_no_tenant_dono_e_sem_webhook_so_conta(sessao_db) -> None:
    um, outro = await _tenant(sessao_db), await _tenant(sessao_db, webhook=False)
    for tenant, ultimo in ((um, 3), (outro, 5)):
        await _serie(sessao_db, tenant)
        await _autorizada(sessao_db, tenant, 1)
        await _autorizada(sessao_db, tenant, ultimo)
    assert await _lacunas() == (1, 2)
    assert await _faixas_avisadas(sessao_db, um) == [(2, 2)]
    assert await _faixas_avisadas(sessao_db, outro) == []


# ------------------------------------------------------------------ servico.degradado


def _quase_aberto(chave: str) -> None:
    circuito = registro_padrao.obter(chave)
    for _ in range(circuito.limite_falhas - 1):
        circuito.registrar_falha()


async def _falha(chave: str) -> None:
    async def cai() -> None:
        raise TimeoutError

    with pytest.raises(TimeoutError):
        await executar(registro_padrao, chave, cai)


async def test_consulta_de_status_que_abre_o_circuito_avisa(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    await com_webhook(cliente, tenant_pronto)

    async def cai(**_extra: object) -> bytes:
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    chave = "sefaz:GO:homologacao:55:status"
    _quase_aberto(chave)
    await cliente.get(
        "/v2/nfe/status-servico",
        params={"uf": "GO", "ambiente": "homologacao"},
        headers=tenant_pronto["cabecalho"],
    )
    [aviso] = await _avisos(sessao_db, DEGRADADO)
    assert aviso.payload["servico"] == chave and aviso.payload["estado"] == "degradado"
    assert str(aviso.tenant_id) == tenant_pronto["tenant"]["id"]


@pytest.mark.parametrize("modelo", ["mdfe", "cte"])
async def test_onb_060_servico_degradado_na_emissao_dos_outros_motores(
    modelo, cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    sefaz = await transportes.preparar(sessao_db, transporte_falso)
    await com_webhook(cliente, tenant_pronto)
    sefaz.cai = True
    codigo = transportes.CODIGO[modelo]
    chave = f"sefaz:GO:homologacao:{codigo}:{modelo}"
    _quase_aberto(chave)
    corpo = transportes.pedido(modelo)
    resposta = await transportes.emitir(cliente, tenant_pronto, modelo, corpo)
    assert resposta.status_code == 504, resposta.text
    [aviso] = await _avisos(sessao_db, DEGRADADO)
    assert aviso.payload["estado"] == "degradado" and f":{codigo}:" in aviso.payload["servico"]


async def test_servico_degradado_nao_repete_o_mesmo_estado_na_janela(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    chave = "sefaz:GO:homologacao:58:autorizacao"

    async def avisar(minutos: float, estado: str = "degradado") -> None:
        async with obter_sessionmaker()() as sessao:
            await avisos.avisar_circuito(
                sessao,
                tenant,
                chave_circuito=chave,
                estado=estado,
                agora=AGORA + timedelta(minutes=minutos),
            )
            await sessao.commit()

    await avisar(0)
    await avisar(14.98)
    assert len(await _avisos(sessao_db, DEGRADADO)) == 1
    await avisar(14.99, "normalizado")
    await avisar(14.99)
    await avisar(29.99)
    recebidos = sorted(
        (a.payload["sequencia_aviso"], a.payload["estado"])
        for a in await _avisos(sessao_db, DEGRADADO)
    )
    assert recebidos == [(1, "degradado"), (2, "normalizado"), (3, "degradado"), (4, "degradado")]


async def test_circuito_sem_tenant_no_contexto_nao_avisa(sessao_db) -> None:
    await _tenant(sessao_db)
    _quase_aberto("sefaz:GO:homologacao:57:autorizacao")
    await _falha("sefaz:GO:homologacao:57:autorizacao")
    assert await _avisos(sessao_db, DEGRADADO) == []


async def test_circuito_avisa_so_o_tenant_da_chamada_e_o_outro_motor(sessao_db) -> None:
    um, outro = await _tenant(sessao_db), await _tenant(sessao_db)
    chave = "municipio:5200258:homologacao:emitir"
    _quase_aberto(chave)
    with contexto.usando(None, um.id):
        await _falha(chave)
    assert [a.payload["servico"] for a in await _avisos(sessao_db, DEGRADADO, um)] == [chave]
    assert await _avisos(sessao_db, DEGRADADO, outro) == []


async def test_falha_ao_avisar_nao_troca_o_erro_da_chamada(sessao_db, monkeypatch) -> None:
    tenant = await _tenant(sessao_db)

    async def quebra(*_args: object, **_extra: object) -> None:
        raise RuntimeError("banco fora")

    monkeypatch.setattr(avisos, "avisar_circuito", quebra)
    chave = "sefaz:GO:homologacao:62:autorizacao"
    _quase_aberto(chave)
    with contexto.usando(None, tenant.id):
        await _falha(chave)
    assert str(registro_padrao.obter(chave).estado) == "aberto"


async def test_worker_de_contingencia_avisa_o_dono(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    from tests.contingencia_v2_comum import Autoridade, cai, epec, rodar_worker

    await cadastrar_endpoints(sessao_db)
    autoridade = Autoridade()
    autoridade.evento = epec()
    transporte_falso["impl"] = autoridade
    await com_webhook(cliente, tenant_pronto)
    resposta = await emitir(cliente, tenant_pronto, "nfe", corpo_em_contingencia("nfe", "5"))
    assert resposta.status_code == 201, resposta.text
    autoridade.envio = cai
    _quase_aberto("sefaz:GO:homologacao:55:autorizacao")
    await rodar_worker(autoridade)
    [aviso] = await _avisos(sessao_db, DEGRADADO)
    assert str(aviso.tenant_id) == tenant_pronto["tenant"]["id"]


async def test_avisos_proativos_nao_vao_ao_consumidor_vinculado(sessao_db) -> None:
    from app.db.models.consumidor import Consumidor, VinculoConsumidor

    tenant = await _tenant(sessao_db)
    vinculado = Consumidor(
        slug=f"vinc-{uuid.uuid4().hex[:8]}",
        nome="Parceiro",
        webhook_url="https://parceiro.example.com/hook",
    )
    sessao_db.add(vinculado)
    await sessao_db.flush()
    sessao_db.add(
        VinculoConsumidor(
            tenant_id=tenant.id,
            consumidor_id=vinculado.id,
            escopos=["leitura"],
            autorizado_por="dono",
        )
    )
    await sessao_db.commit()
    await _contingencia(
        sessao_db,
        tenant,
        prazo=AGORA + timedelta(hours=1),
        v2="homologacao",
        consumidor_id=vinculado.id,
    )
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1)
    await _autorizada(sessao_db, tenant, 3)
    chave = "sefaz:GO:homologacao:66:autorizacao"
    _quase_aberto(chave)
    with contexto.usando(vinculado.id, tenant.id):
        await _falha(chave)
    assert await _prazo() == 1
    assert (await _lacunas())[0] == 1
    for tipo in (PROXIMO, LACUNA, DEGRADADO):
        assert [a.consumidor_id for a in await _avisos(sessao_db, tipo)] == [None], tipo


# ------------------------------------------------------------------ métricas


async def test_metricas_de_estado_sem_identificacao_de_cliente(
    cliente, tenant_pronto, sessao_db
) -> None:
    tenant = await _tenant(sessao_db)
    agora = datetime.now(UTC)
    linha = await _contingencia(sessao_db, tenant, prazo=agora + timedelta(days=1))
    await _contingencia(sessao_db, tenant, prazo=agora, status="sem_confirmacao", modelo="57")
    await _contingencia(sessao_db, tenant, prazo=agora, v2="simulacao")
    await _contingencia(sessao_db, tenant, prazo=agora, status="autorizada")
    certificado = await sessao_db.scalar(select(TenantCertificate))
    certificado.valido_ate = agora + timedelta(days=10)
    await sessao_db.commit()
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1, criado_em=agora - timedelta(days=3))
    await _autorizada(sessao_db, tenant, 3, criado_em=agora - timedelta(days=3))
    assert await worker.avisar_lacunas_de_numeracao({}) == {
        "enfileirados": 1,
        "abertas": 1,
        "series_com_erro": 0,
    }

    texto = (await cliente.get("/metrics")).text

    for amostra in (
        'opennotas_certificados_vencendo{limiar="30"} 0',
        'opennotas_certificados_vencendo{limiar="15"} 1',
        'opennotas_certificados_vencendo{limiar="7"} 0',
        'opennotas_certificados_vencendo{limiar="1"} 0',
        'opennotas_contingencia_pendentes{modelo="65",situacao="pendente"} 1',
        'opennotas_contingencia_pendentes{modelo="57",situacao="sem_confirmacao"} 1',
        "opennotas_numeracao_lacunas 1",
        "opennotas_numeracao_series_com_erro 0",
    ):
        assert amostra in texto.splitlines(), amostra
    for segredo in (
        str(tenant.id),
        tenant.slug,
        linha.chave,
        tenant_pronto["tenant"]["id"],
        str(certificado.id),
    ):
        assert segredo not in texto


async def test_lacunas_sem_contagem_do_worker_nao_viram_zero(cliente) -> None:
    from app.core.redis import obter_redis

    await obter_redis().delete(proativos.CHAVE_LACUNAS, proativos.CHAVE_SERIES_COM_ERRO)
    texto = (await cliente.get("/metrics")).text
    assert "# TYPE opennotas_numeracao_lacunas gauge" in texto
    assert not [linha for linha in texto.splitlines() if linha.startswith("opennotas_numeracao")]


async def test_metricas_seguem_respondendo_quando_a_contagem_falha(cliente, monkeypatch) -> None:
    from app.core.redis import obter_redis

    async def quebra(*_args: object, **_extra: object) -> None:
        raise RuntimeError("banco fora")

    monkeypatch.setattr(proativos, "contar_estado", quebra)
    await obter_redis().delete(proativos.CHAVE_SERIES_COM_ERRO)
    await obter_redis().set(proativos.CHAVE_LACUNAS, "ilegivel")
    resposta = await cliente.get("/metrics")
    assert resposta.status_code == 200
    assert not [
        linha
        for linha in resposta.text.splitlines()
        if linha.startswith(("opennotas_certificados", "opennotas_contingencia", "opennotas_numer"))
    ]
    await obter_redis().delete(proativos.CHAVE_LACUNAS)


async def test_circuito_de_tenant_que_nao_existe_mais_nao_avisa(sessao_db) -> None:
    await _tenant(sessao_db)
    chave = "sefaz:GO:homologacao:67:autorizacao"
    _quase_aberto(chave)
    with contexto.usando(None, uuid.uuid4()):
        await _falha(chave)
    assert await _avisos(sessao_db, DEGRADADO) == []


async def test_worker_da_nfce_off_line_avisa_o_dono(
    cliente, tenant_pronto, endpoints_nfce, sessao_db
) -> None:
    from tests.test_nfce_regularizacao_worker import Sefaz, _agora, _emitir, _rodar

    await com_webhook(cliente, tenant_pronto)
    falhas = registro_padrao.obter("sonda").limite_falhas
    chaves = await _emitir(cliente, tenant_pronto["cabecalho"], falhas)
    sefaz = Sefaz()
    sefaz.modo = "cair"
    await _rodar(sefaz, await _agora(chaves[-1]))
    [aviso] = await _avisos(sessao_db, DEGRADADO)
    assert str(aviso.tenant_id) == tenant_pronto["tenant"]["id"]


# ------------------------------------------------------------------ lacuna: identidade, a mesma regra da rota


async def _payloads(sessao_db, tenant: Tenant | None = None) -> list[dict]:
    return [a.payload for a in await _avisos(sessao_db, LACUNA, tenant)]


async def test_numero_de_teste_em_homologacao_nao_vira_lacuna_de_producao(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _serie(sessao_db, tenant, ambiente="producao")
    for numero in (1, 2, 3):
        await _autorizada(sessao_db, tenant, numero)
    for numero in (5000, 5001):
        await _autorizada(sessao_db, tenant, numero, ambiente="producao")
    assert await _lacunas() == (0, 0)


async def test_homologacao_e_simulacao_nao_escondem_lacuna_de_producao(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _serie(sessao_db, tenant, ambiente="producao")
    await _autorizada(sessao_db, tenant, 1, ambiente="producao")
    await _autorizada(sessao_db, tenant, 3, ambiente="producao")
    await _autorizada(sessao_db, tenant, 2)
    await _autorizada(sessao_db, tenant, 2, v2="simulacao")
    await _inutilizada(sessao_db, tenant, 2, 2, v2="simulacao")
    assert await _lacunas() == (1, 1)
    [corpo] = await _payloads(sessao_db)
    assert (corpo["ambiente"], corpo["inicio"], corpo["fim"]) == ("producao", 2, 2)


async def test_inutilizacao_simulada_nao_abre_a_serie(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _inutilizada(sessao_db, tenant, 1, 1, v2="simulacao", criado_em=AGORA - timedelta(days=5))
    await _autorizada(sessao_db, tenant, 5)
    assert await _lacunas() == (0, 0)


async def test_inutilizacao_real_abre_a_serie(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _inutilizada(sessao_db, tenant, 1, 2)
    await _autorizada(sessao_db, tenant, 4, criado_em=AGORA - timedelta(days=1, hours=12))
    assert await _lacunas() == (1, 1)
    assert await _faixas_avisadas(sessao_db) == [(3, 3)]
    # A que fecha o fim da série também é fato: a faixa abaixo dela já passou.
    await _inutilizada(sessao_db, tenant, 8, 9)
    assert await _faixas_avisadas(sessao_db) == [(3, 3)]
    assert await _lacunas() == (1, 2)
    assert await _faixas_avisadas(sessao_db) == [(3, 3), (5, 7)]


async def test_so_o_que_e_da_sequencia_ocupa_e_so_o_aviso_dela_cala(sessao_db) -> None:
    tenant, outro = await _tenant(sessao_db), await _tenant(sessao_db)
    filial = "11222333000262"
    for dono, extra in (
        (tenant, {}),
        (tenant, {"serie": 2}),
        (tenant, {"modelo": 65}),
        (tenant, {"cnpj": filial}),
        (outro, {}),
    ):
        await _serie(sessao_db, dono, **extra)
    # Os números de uma sequência tapariam o buraco da outra se os filtros as misturassem.
    for numeros, extra in (
        ((1, 3), {}),
        ((2, 4), {"serie": 2}),
        ((2, 4), {"tipo": TipoDocumento.NFCE}),
        ((1, 3), {"cnpj": filial}),
    ):
        for numero in numeros:
            await _autorizada(sessao_db, tenant, numero, **extra)
    await _autorizada(sessao_db, outro, 1)
    await _autorizada(sessao_db, outro, 3)
    await _inutilizada(sessao_db, outro, 2, 2)
    assert await _lacunas() == (4, 4)
    ditas = {
        (c["cnpj"], c["modelo"], c["serie"], c["inicio"], c["fim"])
        for c in await _payloads(sessao_db, tenant)
    }
    assert ditas == {
        (CNPJ, "55", 1, 2, 2),
        (CNPJ, "55", 2, 3, 3),
        (CNPJ, "65", 1, 3, 3),
        (filial, "55", 1, 2, 2),
    }
    assert await _payloads(sessao_db, outro) == []


@pytest.mark.parametrize("outra", [{"serie": 2}, {"modelo": 65}, {"cnpj": "11222333000262"}])
async def test_inutilizacao_de_outra_sequencia_nao_ocupa(sessao_db, outra) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1)
    await _autorizada(sessao_db, tenant, 3)
    await _inutilizada(sessao_db, tenant, 2, 2, **outra)
    assert await _lacunas() == (1, 1)


async def test_cpf_do_produtor_vai_mascarado(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    cpf = "00052998224725"
    await _serie(sessao_db, tenant, serie=920, cnpj=cpf)
    await _autorizada(sessao_db, tenant, 1, serie=920, cnpj=cpf)
    await _autorizada(sessao_db, tenant, 3, serie=920, cnpj=cpf)
    assert await _lacunas() == (1, 1)
    [aviso] = await _avisos(sessao_db, LACUNA)
    assert cpf[3:] not in str(aviso.payload) and cpf[3:] not in (aviso.chave_evento or "")
    assert aviso.payload["cnpj"] == mascarar(cpf[3:])


async def test_uf_sem_o_servico_nao_recebe_sugestao_de_inutilizar(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1, cuf="35")
    await _autorizada(sessao_db, tenant, 3, cuf="35")
    assert await _lacunas() == (1, 1)
    [corpo] = await _payloads(sessao_db)
    assert corpo["inutilizacao_disponivel"] is False
    assert "inutilize" not in corpo["orientacao"]


async def test_a_idade_e_a_da_lacuna_e_nao_a_do_vizinho(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1)
    liberado = await _documento(sessao_db, tenant, numero=2, codigo_status="225")
    await _autorizada(sessao_db, tenant, 3)
    liberado.updated_at = AGORA - timedelta(hours=1)
    await sessao_db.commit()
    assert await _lacunas() == (0, 0)
    assert await _lacunas(AGORA + timedelta(hours=23, seconds=1)) == (1, 1)


async def test_faixa_do_fim_que_cresce_so_volta_quando_fecha(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1)
    for dia, numero in enumerate((2, 3, 4)):
        momento = AGORA + timedelta(days=dia)
        await _documento(
            sessao_db,
            tenant,
            numero=numero,
            codigo_status="225",
            criado_em=momento - timedelta(days=2),
        )
        assert await _lacunas(momento) == ((1, 1) if dia == 0 else (0, 1))
    assert await _faixas_avisadas(sessao_db) == [(2, 2)]
    await _autorizada(sessao_db, tenant, 5)
    assert await _lacunas(AGORA + timedelta(days=3)) == (1, 1)
    assert await _faixas_avisadas(sessao_db) == [(2, 2), (2, 4)]


async def test_erro_numa_serie_nao_para_as_seguintes(sessao_db, cliente) -> None:
    tenants = sorted([await _tenant(sessao_db), await _tenant(sessao_db)], key=lambda t: str(t.id))
    for tenant in tenants:
        await _serie(sessao_db, tenant)
        await _autorizada(sessao_db, tenant, 1)
        await _autorizada(sessao_db, tenant, 3)
    ruim = await _autorizada(sessao_db, tenants[0], 7)
    ruim.numero = "x7"
    await sessao_db.commit()
    assert await worker.avisar_lacunas_de_numeracao({"agora": AGORA}) == {
        "enfileirados": 1,
        "abertas": 1,
        "series_com_erro": 1,
    }
    assert await _faixas_avisadas(sessao_db, tenants[1]) == [(2, 2)]
    texto = (await cliente.get("/metrics")).text
    assert "opennotas_numeracao_series_com_erro 1" in texto.splitlines()


async def test_serie_grande_e_agregada_no_banco(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1)
    await sessao_db.execute(
        text(
            "insert into fiscal_documents (id, tenant_id, tipo_documento, ambiente, chave, numero, serie,"
            " protocolo, created_at, updated_at) select gen_random_uuid(), tenant_id, tipo_documento, ambiente,"
            " substr(chave, 1, 25) || lpad(g::text, 9, '0') || substr(chave, 35), g::text, serie, protocolo,"
            " created_at, updated_at from fiscal_documents, generate_series(3, 60000) g where tenant_id = :t"
        ),
        {"t": tenant.id},
    )
    await sessao_db.commit()
    tracemalloc.start()
    try:
        assert await _lacunas() == (1, 1)
        pico = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert pico < 8 * 2**20, pico
    assert await _faixas_avisadas(sessao_db) == [(2, 2)]


async def test_o_aviso_nunca_diz_o_que_a_rota_de_serie_nao_diz(
    cliente, tenant_pronto, sessao_db
) -> None:
    tenant = await sessao_db.get(Tenant, uuid.UUID(tenant_pronto["tenant"]["id"]))
    tenant.webhook_url = "https://erp.example.com/hook"
    await sessao_db.commit()
    sorteio = random.Random(4)
    for serie in range(1, 7):
        await _serie(sessao_db, tenant, serie=serie, proximo=31)
        for numero in range(1, 31):
            caso = sorteio.choice(
                ["autorizada", "pulado", "225", "110", "218", "100", "sem", "inutilizado"]
            )
            if caso == "pulado":
                continue
            if caso == "inutilizado":
                await _inutilizada(sessao_db, tenant, numero, numero, serie=serie)
            elif caso == "autorizada":
                await _autorizada(sessao_db, tenant, numero, serie=serie)
            else:
                await _documento(
                    sessao_db,
                    tenant,
                    serie=serie,
                    numero=numero,
                    codigo_status=None if caso == "sem" else caso,
                )
    await _lacunas()
    avisadas = await _payloads(sessao_db, tenant)
    assert avisadas
    for serie in range(1, 7):
        rota = (
            await cliente.get(f"/v2/nfe/series/{serie}", headers=tenant_pronto["cabecalho"])
        ).json()
        abertas = {n for f in rota["lacunas"] for n in range(f["inicio"], f["fim"] + 1)}
        ditas = {
            n for c in avisadas if c["serie"] == serie for n in range(c["inicio"], c["fim"] + 1)
        }
        # O aviso é a rota recortada no primeiro e no último fato conhecidos.
        assert ditas <= abertas
        assert ditas == {n for n in abertas if min(ditas, default=31) <= n <= max(ditas, default=0)}


# ------------------------------------------------------------------ prazo, métricas e ligação


async def test_nota_refeita_com_prazo_novo_recebe_outro_aviso(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    linha = await _contingencia(sessao_db, tenant, prazo=AGORA + timedelta(hours=1, seconds=0.7))
    assert await _prazo() == 1
    assert await _prazo() == 0
    linha.prazo_transmissao = AGORA + timedelta(days=3)
    await sessao_db.commit()
    assert await _prazo(AGORA + timedelta(days=3, hours=-1)) == 1
    assert len(await _avisos(sessao_db, PROXIMO)) == 2


async def test_entrega_de_consumidor_nao_marca_o_tenant_como_avisado(sessao_db) -> None:
    from app.db.models.consumidor import Consumidor

    tenant = await _tenant(sessao_db)
    linha = await _contingencia(sessao_db, tenant, prazo=AGORA + timedelta(hours=1))
    consumidor = Consumidor(slug=f"c-{uuid.uuid4().hex[:8]}", nome="C")
    sessao_db.add(consumidor)
    await sessao_db.flush()
    sessao_db.add(
        WebhookDelivery(
            tenant_id=tenant.id,
            consumidor_id=consumidor.id,
            tipo_evento=PROXIMO,
            chave_evento=proativos._chave_do_prazo(linha.chave, linha.prazo_transmissao),
            url_destino="https://parceiro.example.com/hook",
            payload={},
        )
    )
    await sessao_db.commit()
    assert await _prazo() == 1


async def test_certificado_inativo_fora_da_metrica_e_contagem_vence(
    cliente, tenant_pronto, sessao_db
) -> None:
    from app.core.redis import obter_redis

    certificado = await sessao_db.scalar(select(TenantCertificate))
    certificado.valido_ate = datetime.now(UTC) + timedelta(days=10)
    certificado.ativo = False
    await sessao_db.commit()
    await worker.avisar_lacunas_de_numeracao({})
    texto = (await cliente.get("/metrics")).text
    assert 'opennotas_certificados_vencendo{limiar="15"} 0' in texto.splitlines()
    for chave in (proativos.CHAVE_LACUNAS, proativos.CHAVE_SERIES_COM_ERRO):
        assert 47 * 3600 < await obter_redis().ttl(chave) <= 48 * 3600


@pytest.mark.parametrize("processo", ["app.main", "app.worker.main"])
def test_o_processo_liga_o_aviso_ao_circuito(processo) -> None:
    programa = (
        f"import {processo}\n"
        "from app.core.resiliencia import registro_padrao\n"
        "assert registro_padrao.observador is not None\n"
    )
    subprocess.run([sys.executable, "-c", programa], check=True, timeout=120)


# ------------------------------------------------------------------ servico.degradado: o último aviso diz a verdade


def _passou_a_espera(chave: str) -> None:
    circuito = registro_padrao.obter(chave)
    circuito._aberto_em -= circuito.espera_s


async def _sucesso(chave: str) -> None:
    async def ok() -> None:
        return None

    await executar(registro_padrao, chave, ok)


async def _ultimo_estado(sessao_db, tenant: Tenant) -> str | None:
    avisos_do_tenant = await _avisos(sessao_db, DEGRADADO, tenant)
    if not avisos_do_tenant:
        return None
    return max(avisos_do_tenant, key=lambda a: a.payload["sequencia_aviso"]).payload["estado"]


@pytest.mark.parametrize("semente", range(12))
async def test_ultimo_aviso_diz_a_verdade_em_qualquer_sequencia(
    sessao_db, monkeypatch, semente
) -> None:
    tenants = [await _tenant(sessao_db), await _tenant(sessao_db)]
    sorteio = random.Random(semente)
    chave = f"sefaz:GO:homologacao:{semente}:autorizacao"
    circuito = registro_padrao.obter(chave)
    relogio = [AGORA]

    class Relogio(datetime):
        @classmethod
        def now(cls, tz=None):
            return relogio[0]

    monkeypatch.setattr(avisos, "datetime", Relogio)
    historia = []
    for _ in range(10):
        passo = sorteio.choice(["abre", "fecha", "falha_aberto"])
        quem = sorteio.choice(tenants)
        relogio[0] += timedelta(minutes=sorteio.choice([0, 1, 16]))
        historia.append((passo, tenants.index(quem)))
        with contexto.usando(None, quem.id):
            if str(circuito.estado) != "fechado":
                _passou_a_espera(chave)
                await (_sucesso(chave) if passo == "fecha" else _falha(chave))
            elif passo == "fecha":
                await _sucesso(chave)
            else:
                _quase_aberto(chave)
                await _falha(chave)
        atual = "normalizado" if str(circuito.estado) == "fechado" else "degradado"
        for tenant in tenants:
            ultimo = await _ultimo_estado(sessao_db, tenant)
            assert ultimo in (None, atual), (historia, tenants.index(tenant))
        if passo != "fecha":
            assert await _ultimo_estado(sessao_db, quem) == "degradado", historia


async def test_quem_ouviu_degradado_sabe_que_outro_tenant_fechou(sessao_db) -> None:
    um, outro, alheio = [await _tenant(sessao_db) for _ in range(3)]
    chave = "sefaz:GO:homologacao:55:autorizacao"
    _quase_aberto(chave)
    with contexto.usando(None, um.id):
        await _falha(chave)
    assert await _ultimo_estado(sessao_db, um) == "degradado"
    _passou_a_espera(chave)
    with contexto.usando(None, outro.id):
        await _sucesso(chave)
    assert await _ultimo_estado(sessao_db, um) == "normalizado"
    assert await _ultimo_estado(sessao_db, outro) == "normalizado"
    assert await _ultimo_estado(sessao_db, alheio) is None


async def test_normalizado_antigo_nao_recebe_a_queda_alheia(sessao_db) -> None:
    antigo, atual = await _tenant(sessao_db), await _tenant(sessao_db)
    chave = "sefaz:GO:homologacao:57:autorizacao"
    async with obter_sessionmaker()() as sessao:
        await avisos.avisar_circuito(
            sessao,
            antigo,
            chave_circuito=chave,
            estado="normalizado",
            agora=datetime.now(UTC) - timedelta(hours=25),
        )
        await sessao.commit()
    _quase_aberto(chave)
    with contexto.usando(None, atual.id):
        await _falha(chave)
    assert len(await _avisos(sessao_db, DEGRADADO, antigo)) == 1


async def test_circuito_do_simulador_nao_vai_a_outro_tenant(sessao_db) -> None:
    um, outro = await _tenant(sessao_db), await _tenant(sessao_db)
    chave = "simulador:autorizacao"
    _quase_aberto(chave)
    with contexto.usando(None, um.id):
        await _falha(chave)
    await avisos.esperar_avisos()
    _passou_a_espera(chave)
    with contexto.usando(None, outro.id):
        await _sucesso(chave)
    assert await _ultimo_estado(sessao_db, um) == "degradado"


async def test_sucesso_lento_que_fecha_o_circuito_avisa(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    chave = "sefaz:GO:homologacao:55:autorizacao"
    solta = asyncio.Event()

    async def lenta() -> None:
        await solta.wait()

    _quase_aberto(chave)
    with contexto.usando(None, tenant.id):
        tarefa = asyncio.create_task(executar(registro_padrao, chave, lenta))
        await asyncio.sleep(0)
        await _falha(chave)
        assert await _ultimo_estado(sessao_db, tenant) == "degradado"
        solta.set()
        await tarefa
    assert await _ultimo_estado(sessao_db, tenant) == "normalizado"


async def test_retomada_com_o_pool_cheio_nao_prende_as_chamadas(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    chave = "sefaz:GO:homologacao:55:autorizacao"
    _quase_aberto(chave)
    with contexto.usando(None, tenant.id):
        await _falha(chave)
    await avisos.esperar_avisos()
    _passou_a_espera(chave)
    motor = obter_engine()
    livres = motor.pool.size() + motor.pool._max_overflow - motor.pool.checkedout()
    conexoes = [await motor.connect() for _ in range(livres)]
    try:
        inicio = time.monotonic()
        with contexto.usando(None, tenant.id):
            await asyncio.gather(*(_sucesso(chave) for _ in range(30)))
        assert time.monotonic() - inicio < 1
        # O aviso tem pool próprio: sai mesmo com o da aplicação esgotado.
        await asyncio.wait_for(avisos.esperar_avisos(), 5)
    finally:
        for conexao in conexoes:
            await conexao.close()
    assert await _ultimo_estado(sessao_db, tenant) == "normalizado"


async def test_banco_travado_nao_atrasa_a_chamada_e_o_aviso_perdido_e_contado(
    sessao_db, cliente
) -> None:
    tenant = await _tenant(sessao_db)
    chave = "sefaz:GO:homologacao:55:autorizacao"
    _quase_aberto(chave)
    antes = avisos.perdidos()
    async with obter_sessionmaker()() as trava:
        await trava.execute(text("lock table webhook_deliveries in access exclusive mode"))
        inicio = time.monotonic()
        with contexto.usando(None, tenant.id):
            await _falha(chave)
        assert time.monotonic() - inicio < 0.5
        await asyncio.wait_for(avisos.esperar_avisos(), avisos.TETO_DO_AVISO_S + 1)
    assert avisos.perdidos() == antes + 1
    texto = (await cliente.get("/metrics")).text
    assert f"opennotas_avisos_de_servico_perdidos_total {antes + 1}" in texto.splitlines()


async def test_serie_sem_buraco_nem_abaixo_do_contador_nao_avisa(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant, proximo=3)
    await _autorizada(sessao_db, tenant, 1)
    await _autorizada(sessao_db, tenant, 2)
    assert await _lacunas() == (0, 0)


async def test_mudancas_seguidas_antes_da_gravacao_viram_um_so_aviso(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    chave = "sefaz:GO:homologacao:55:autorizacao"
    with contexto.usando(None, tenant.id):
        for _ in range(3):
            await avisos.ao_mudar_de_circuito(chave, "fechado", "aberto")
        assert len(avisos._em_curso) == 1
    assert len(await _avisos(sessao_db, DEGRADADO, tenant)) == 1


async def test_o_fato_mais_antigo_e_o_que_abre_a_serie_mesmo_com_numero_maior(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 5000, criado_em=AGORA - timedelta(days=5))
    await _inutilizada(sessao_db, tenant, 100, 101)
    assert await _lacunas() == (0, 0)


async def test_falha_que_volta_com_o_circuito_ja_aberto_avisa_o_tenant_dela(sessao_db) -> None:
    um, outro = await _tenant(sessao_db), await _tenant(sessao_db)
    chave = "sefaz:GO:homologacao:55:autorizacao"
    solta = asyncio.Event()

    async def cai_depois() -> None:
        await solta.wait()
        raise TimeoutError

    _quase_aberto(chave)
    with contexto.usando(None, outro.id):
        tarefa = asyncio.create_task(executar(registro_padrao, chave, cai_depois))
        await asyncio.sleep(0)
    with contexto.usando(None, um.id):
        await _falha(chave)
    await avisos.esperar_avisos()
    solta.set()
    with pytest.raises(TimeoutError):
        await tarefa
    assert await _ultimo_estado(sessao_db, outro) == "degradado"


async def test_gravacao_lenta_para_no_teto(sessao_db, monkeypatch) -> None:
    async def lenta(*_args: object) -> None:
        await asyncio.sleep(20)

    monkeypatch.setattr(avisos, "_gravar_aviso", lenta)
    antes = avisos.perdidos()
    inicio = time.monotonic()
    with contexto.usando(None, uuid.uuid4()):
        await avisos.ao_mudar_de_circuito("sefaz:x", "fechado", "aberto")
    await avisos.esperar_avisos()
    assert time.monotonic() - inicio < 5
    assert avisos.perdidos() == antes + 1
