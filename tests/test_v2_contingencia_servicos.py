"""Contingência off-line da DC-e, da NFCom, da NFAg e da NFGás pelo `/v2` (ONB-043, 050, 051, 060, 180, 191 e 201).

Os mesmos casos nos quatro documentos, porque o fluxo é um só: rota real, PostgreSQL real e autorizador dublê. Regra: MOC
NFCom 1.00a, NFAg 1.00l e NFGas 1.00g, §11; Manual DC-e, Visão Geral §7.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from app.contrato_v2 import venda
from app.contrato_v2.contingencia import sem_campos_de_contingencia
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.dce import xsd as dce_xsd
from app.dfe_servicos import xsd as nucleo_xsd
from lxml import etree
from sqlalchemy import func, select

from tests import dce_comum
from tests.contingencia_v2_comum import (
    ENTRADA,
    avisos,
    cai,
    com_webhook,
    emitir,
    retransmissao_no_meio,
    rota,
)
from tests.dfe_servicos_comum import DOCUMENTOS, Doc
from tests.golden_pdf import colapsar, faixa_em_toda_folha, texto_normalizado
from tests.venda_comum import PROVA, barrada, gravar_no_documento, referencias_gravadas


@dataclass(frozen=True, slots=True)
class Caso:
    slug: str
    tenant: Callable[..., Any]
    pedido: Callable[..., dict]
    #: Campos da entrada em contingência: a DC-e não tem dhCont nem xJust.
    entrada: dict
    texto: str
    comum: Any
    ret: Callable[..., bytes]
    validar: Callable[[bytes], None]

    def corpo(self, tp_emis: str = "2", **extra: Any) -> dict:
        contingencia = {"tpEmis": tp_emis, **self.entrada} if tp_emis != "1" else {}
        return self.pedido(**{"ambiente": "homologacao", **contingencia, **extra})


def _pedido_dce(**extra: Any) -> dict:
    corpo = {
        "referencia": uuid.uuid4().hex,
        "calculo": {
            "id": str(uuid.uuid4()),
            "motor": "fiscal-engine:v1",
            "arredondamento": "nbr5891-half-even-v1",
        },
        "emissor": dce_comum.emissor(),
        "documento": dce_comum.documento(),
    }
    corpo.update(extra)
    return corpo


def _do_nucleo(doc: Doc) -> Caso:
    return Caso(
        slug=doc.slug,
        tenant=doc.tenant,
        pedido=doc.pedido_v2,
        entrada=ENTRADA,
        texto="EMITIDO EM CONTINGÊNCIA" if doc.slug == "nfcom" else "EMITIDA EM CONTINGÊNCIA",
        comum=doc.comum,
        ret=doc.ret_autorizacao,
        validar=lambda xml: nucleo_xsd.validar(
            doc.perfil, etree.fromstring(xml), doc.perfil.xsd(doc.slug)
        ),
    )


CASOS = [
    *map(_do_nucleo, DOCUMENTOS),
    Caso(
        slug="dce",
        tenant=dce_comum.tenant_dce,
        pedido=_pedido_dce,
        entrada={},
        texto="EMITIDA EM CONTINGÊNCIA",
        comum=dce_comum,
        ret=dce_comum.ret_dce,
        validar=lambda xml: dce_xsd.validar(xml, "dce_v1.00.xsd"),
    ),
]


class Autoridade:
    """Recepção e consulta do documento, pelo corpo do envelope."""

    def __init__(self, caso: Caso) -> None:
        self.caso = caso
        self.chamadas: list[str] = []
        self.envio: Callable[[bytes], bytes] = self.autoriza
        self.consulta: Callable[[bytes], bytes] = self.nao_consta
        self.chave = ""

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        servico = "consulta" if b"consSit" in corpo else "envio"
        self.chamadas.append(servico)
        return getattr(self, servico)(corpo)

    def autoriza(self, corpo: bytes) -> bytes:
        self.chave = self.caso.comum.chave_do_envio(corpo)
        return self.caso.ret(self.chave)

    def recusa(self, corpo: bytes) -> bytes:
        return self.caso.ret(
            self.caso.comum.chave_do_envio(corpo), cstat="610", com_protocolo=False
        )

    def recebe_e_cai(self, corpo: bytes) -> bytes:
        self.autoriza(corpo)
        raise TimeoutError("a resposta se perdeu")

    def nao_consta(self, _corpo: bytes) -> bytes:
        return self.caso.comum.ret_cons_sit(self.chave, cstat="217", com_protocolo=False)

    def quantas(self, servico: str) -> int:
        return self.chamadas.count(servico)


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture(params=CASOS, ids=[caso.slug for caso in CASOS])
def caso(request) -> Caso:
    return request.param


@pytest.fixture
async def tenant(caso, cliente, sessao_db, transporte_falso) -> dict:
    return await caso.tenant(cliente, sessao_db)


@pytest.fixture
def autoridade(caso, tenant, transporte_falso) -> Autoridade:
    dublê = Autoridade(caso)
    transporte_falso["impl"] = dublê
    return dublê


async def _em_contingencia(cliente, tenant, caso: Caso, **extra: Any) -> dict:
    resposta = await emitir(cliente, tenant, caso.slug, caso.corpo(**extra))
    assert resposta.status_code == 201, resposta.text
    doc = resposta.json()
    assert doc["estado"] == "em_contingencia", doc
    return doc


async def test_onb_043_onb_050_onb_060_onb_180_onb_191_onb_201_offline_nasce_em_contingencia_e_e_regularizado(
    caso, cliente, tenant, autoridade, sessao_db
) -> None:
    await com_webhook(cliente, tenant)
    doc = await _em_contingencia(cliente, tenant, caso)
    ref, chave = doc["referencia"], doc["chave"]
    autoridade.chave = chave
    assert chave[34] == "2" and autoridade.chamadas == []
    bloco = doc["contingencia"]
    assert (bloco["modalidade"], bloco["situacao"]) == ("offline", "pendente")
    assert bloco["prazo_transmissao"] and bloco["xJust"] == caso.entrada.get("xJust")
    entrada = [
        ("documento.estado_alterado", "em_contingencia"),
        ("contingencia.entrou", "em_contingencia"),
    ]
    assert await avisos(sessao_db, ref) == entrada

    xml = await rota(cliente, tenant, caso.slug, ref, "/xml")
    assert xml.status_code == 200 and xml.headers["x-sha256"] in xml.headers["etag"], xml.text
    caso.validar(xml.content)
    assert etree.fromstring(xml.content).findtext(".//{*}ide/{*}tpEmis") == "2"
    pdf = await rota(cliente, tenant, caso.slug, ref, "/pdf")
    assert caso.texto in colapsar(texto_normalizado(pdf.content))

    cancelar = {
        "tipo": "cancelamento",
        "idempotencia": "cancelar-0001",
        "dados": {"justificativa": "venda desfeita no balcao"},
    }
    cedo = await rota(cliente, tenant, caso.slug, ref, "/eventos", json=cancelar)
    assert cedo.status_code == 409 and cedo.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    substituta = caso.corpo("1", substitui_referencia=ref)
    recusada = await emitir(cliente, tenant, caso.slug, substituta)
    assert recusada.status_code == 409
    assert recusada.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
    igual = (await rota(cliente, tenant, caso.slug, ref, "/reconsultar")).json()
    assert igual["estado"] == "em_contingencia" and autoridade.chamadas == []

    final = await rota(cliente, tenant, caso.slug, ref, "/regularizar")
    assert final.status_code == 200, final.text
    assert final.json()["estado"] == "autorizado" and final.json()["chave"] == chave
    assert final.json()["prova"]["nProt"] and autoridade.chave == chave
    assert await avisos(sessao_db, ref) == [
        *entrada,
        ("documento.estado_alterado", "autorizado"),
        ("contingencia.saiu", "autorizado"),
    ]
    processado = await rota(cliente, tenant, caso.slug, ref, "/xml")
    assert etree.fromstring(processado.content).findtext(".//{*}infProt/{*}nProt")
    repetida = await rota(cliente, tenant, caso.slug, ref, "/regularizar")
    assert repetida.json()["estado"] == "autorizado" and autoridade.quantas("envio") == 1


async def test_onb_020_043_mesma_referencia_offline_nao_gera_outro_documento(
    caso, cliente, tenant, autoridade, sessao_db
) -> None:
    corpo = caso.corpo()
    primeira = (await emitir(cliente, tenant, caso.slug, corpo)).json()
    segunda = await emitir(cliente, tenant, caso.slug, corpo)
    assert segunda.status_code == 200 and segunda.json()["chave"] == primeira["chave"]
    normal = {k: v for k, v in corpo.items() if k not in ("tpEmis", "dhCont", "xJust")}
    conflito = await emitir(cliente, tenant, caso.slug, normal)
    assert conflito.status_code == 409 and conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert await sessao_db.scalar(select(func.count()).select_from(FiscalDocument)) == 1


async def test_onb_021_043_queda_na_normal_so_da_contingencia_depois_do_217(
    caso, cliente, tenant, autoridade, sessao_db
) -> None:
    autoridade.envio = autoridade.recebe_e_cai
    normal = caso.corpo("1")
    assert (await emitir(cliente, tenant, caso.slug, normal)).status_code == 504
    ref = normal["referencia"]
    offline = caso.corpo(substitui_referencia=ref)
    cedo = await emitir(cliente, tenant, caso.slug, offline)
    assert cedo.status_code == 409 and cedo.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"

    consultada = (await rota(cliente, tenant, caso.slug, ref, "/reconsultar")).json()
    assert consultada["estado"] == "erro_envio", consultada
    doc = (await emitir(cliente, tenant, caso.slug, offline)).json()
    # O número da normal foi transmitido: a contingência leva outro.
    assert doc["estado"] == "em_contingencia" and doc["numero"] == consultada["numero"] + 1
    autoridade.envio = autoridade.autoriza
    await rota(cliente, tenant, caso.slug, doc["referencia"], "/regularizar")
    autorizados = select(func.count()).where(FiscalDocument.xml_autorizado.is_not(None))
    assert await sessao_db.scalar(autorizados) == 1


async def test_onb_043_queda_e_217_na_regularizacao_mantem_a_contingencia(
    caso, cliente, tenant, autoridade, sessao_db
) -> None:
    doc = await _em_contingencia(cliente, tenant, caso)
    ref = doc["referencia"]
    autoridade.envio = autoridade.recebe_e_cai
    caiu = await rota(cliente, tenant, caso.slug, ref, "/regularizar")
    assert caiu.status_code == 504, caiu.text
    consultada = (await rota(cliente, tenant, caso.slug, ref, "/reconsultar")).json()
    assert consultada["estado"] == "em_contingencia"
    assert consultada["contingencia"]["situacao"] == "sem_confirmacao"
    assert autoridade.chamadas == ["envio", "consulta"]
    atores = await sessao_db.scalars(
        select(AuditoriaEvento.ator).where(
            AuditoriaEvento.acao == f"v2.{caso.slug}.reconsultar",
            AuditoriaEvento.recurso_id == doc["chave"],
        )
    )
    assert list(atores) == [await sessao_db.scalar(select(Tenant.api_key_prefix))]
    autoridade.consulta = cai
    assert (await rota(cliente, tenant, caso.slug, ref, "/reconsultar")).status_code == 504
    autoridade.consulta, autoridade.envio = autoridade.nao_consta, autoridade.autoriza
    final = (await rota(cliente, tenant, caso.slug, ref, "/regularizar")).json()
    assert final["estado"] == "autorizado" and autoridade.chamadas[-2:] == ["consulta", "envio"]


async def test_onb_022_043_rejeitada_na_regularizacao_e_refeita_com_o_mesmo_numero(
    caso, cliente, tenant, autoridade, sessao_db
) -> None:
    doc = await _em_contingencia(cliente, tenant, caso)
    ref = doc["referencia"]
    autoridade.envio = autoridade.recusa
    rejeitada = (await rota(cliente, tenant, caso.slug, ref, "/regularizar")).json()
    assert rejeitada["estado"] == "rejeitado" and rejeitada["rejeicao"]["cStat"] == "610"
    autoridade.envio = autoridade.autoriza
    nova = await _em_contingencia(cliente, tenant, caso, substitui_referencia=ref)
    assert nova["numero"] == doc["numero"] and nova["chave"] != doc["chave"]
    # A antiga foi substituída: transmiti-la daria dois documentos à mesma operação.
    antiga = await rota(cliente, tenant, caso.slug, ref, "/regularizar")
    assert antiga.status_code == 409, antiga.text
    final = await rota(cliente, tenant, caso.slug, nova["referencia"], "/regularizar")
    assert final.json()["estado"] == "autorizado"
    situacoes = (await sessao_db.scalars(select(DocumentoContingencia.status))).all()
    assert sorted(situacoes) == ["autorizada", "rejeitada"]


async def test_onb_021_a_venda_e_conferida_antes_de_gravar_a_offline(
    caso, cliente, tenant, autoridade, monkeypatch
) -> None:
    """A prova da anterior chega depois da conferência da entrada: a off-line não é gravada nem entregue ao cliente."""
    normal = caso.corpo("1")
    autoridade.envio = autoridade.recusa
    await emitir(cliente, tenant, caso.slug, normal)
    ref = normal["referencia"]
    original = venda.conferir_venda

    async def depois_da_prova(*args, **kwargs):
        await gravar_no_documento(ref, **PROVA)
        return await original(*args, **kwargs)

    monkeypatch.setattr(venda, "conferir_venda", depois_da_prova)
    recusada = await emitir(cliente, tenant, caso.slug, caso.corpo(substitui_referencia=ref))
    barrada(recusada, ref)
    assert await referencias_gravadas() == {ref}
    assert autoridade.chamadas == ["envio"]


async def test_onb_021_retransmissao_que_comecou_antes_da_trava_impede_a_substituicao(
    caso, cliente, tenant, autoridade, sessao_db, monkeypatch
) -> None:
    doc = await _em_contingencia(cliente, tenant, caso)
    autoridade.envio = autoridade.recusa
    await rota(cliente, tenant, caso.slug, doc["referencia"], "/regularizar")
    retransmissao_no_meio(monkeypatch)
    nova = caso.corpo("1", substitui_referencia=doc["referencia"])
    recusada = await emitir(cliente, tenant, caso.slug, nova)
    assert recusada.status_code == 409, recusada.text
    assert recusada.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
    assert await sessao_db.scalar(select(func.count()).select_from(FiscalDocument)) == 1


async def test_onb_043_dados_da_contingencia_na_emissao_normal_sao_recusados(
    caso, cliente, tenant, autoridade
) -> None:
    resposta = await emitir(cliente, tenant, caso.slug, {**caso.corpo("1"), **ENTRADA})
    assert resposta.status_code == 422, resposta.text
    assert autoridade.chamadas == []


async def test_onb_070_051_offline_simulado_nao_fala_com_o_autorizador(
    caso, cliente, tenant, autoridade
) -> None:
    doc = await _em_contingencia(cliente, tenant, caso, ambiente="simulacao")
    pdf = await rota(cliente, tenant, caso.slug, doc["referencia"], "/pdf")
    texto = colapsar(texto_normalizado(pdf.content))
    assert caso.texto in texto and faixa_em_toda_folha(pdf.content)
    final = await rota(cliente, tenant, caso.slug, doc["referencia"], "/regularizar")
    assert final.json()["estado"] == "autorizado", final.text
    assert final.json()["autoridade"] == "simulador" and autoridade.chamadas == []


async def test_onb_043_entrada_posterior_a_emissao_e_recusada(
    caso, cliente, tenant, autoridade, sessao_db
) -> None:
    if caso.slug == "dce":
        invalido = {**caso.corpo(), "dhCont": ENTRADA["dhCont"]}  # o leiaute da DC-e não o tem
    else:
        invalido = caso.corpo(dhCont="2099-01-01T00:00:00-03:00")
    resposta = await emitir(cliente, tenant, caso.slug, invalido)
    assert resposta.status_code == 422, resposta.text
    assert await sessao_db.scalar(select(func.count()).select_from(FiscalDocument)) == 0


def test_onb_021_o_hash_da_emissao_normal_nao_muda() -> None:
    antigo = {"referencia": "a" * 32, "serie": 1}
    assert sem_campos_de_contingencia({**antigo, "tpEmis": "1"}) == antigo
    assert sem_campos_de_contingencia(antigo) == antigo
    offline = {**antigo, "tpEmis": "2"}
    assert sem_campos_de_contingencia(offline) == offline
