"""Contingência off-line da DC-e (`tpEmis` 2, Manual DC-e, Visão Geral §7 e §7.1; ADR 0030, item 6), pela rota real.

A DC-e nasce em `POST /v1/dce/emitir` com `contingencia_offline`, sem ir ao autorizador, com o `sign` no QR Code e a
linha de `documentos_contingencia` (prazo até o fim do primeiro dia útil seguinte). A transmissão posterior é a comum
(`/v1/contingencia/{chave}/transmitir`), com a mesma chave e o mesmo XML, para o endereço da página oficial; a
duplicidade 452 manda consultar a chave em vez de rejeitar. A DACE sai com "EMITIDA EM CONTINGÊNCIA".
"""

from __future__ import annotations

import io
from datetime import UTC, datetime

import pytest
from app.contingencia import regras
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.invoice import FiscalDocument
from lxml import etree
from pypdf import PdfReader
from sqlalchemy import select

from tests import dce_comum as c

NS = f"{{{c.NS}}}"


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    return await c.tenant_dce(cliente, sessao_db)


async def _offline(cliente, tenant, transporte_falso) -> dict:
    enviados: list[bytes] = []

    async def registrar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append(corpo)
        return b""

    transporte_falso["impl"] = registrar
    resposta = await cliente.post(
        "/v1/dce/emitir",
        json={
            "serie": 1,
            "emissor": c.emissor(),
            "documento": c.documento(),
            "contingencia_offline": True,
        },
        headers=c.com_idempotencia(tenant["cabecalho"]),
    )
    assert resposta.status_code == 200, resposta.text
    assert enviados == [], "a contingência off-line não vai ao autorizador na emissão"
    transporte_falso["impl"] = None
    return resposta.json()


async def test_emissao_off_line_gera_o_sign_e_a_linha_com_o_prazo(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    saida = await _offline(cliente, tenant, transporte_falso)
    chave = saida["chave"]
    assert saida["tp_emis"] == "2" and chave[34] == "2" and saida["autorizado"] is False
    assert saida["proxima_acao"] == f"POST /v1/contingencia/{chave}/transmitir"
    documento = (
        await sessao_db.scalars(select(FiscalDocument).where(FiscalDocument.chave == chave))
    ).one()
    qr = etree.fromstring(documento.xml_assinado.encode()).findtext(f"{NS}infDCeSupl/{NS}qrCodDCe")
    assert "&sign=" in qr
    linha = (await sessao_db.scalars(select(DocumentoContingencia))).one()
    assert (linha.modelo, linha.tp_emis, linha.uf, linha.status) == ("99", "2", "PR", "pendente")
    assert linha.prazo_transmissao == regras.fim_do_primeiro_dia_util_seguinte(linha.emitido_em)
    listada = await cliente.get("/v1/contingencia?modelo=99", headers=tenant["cabecalho"])
    assert [item["chave"] for item in listada.json()] == [chave]
    assert listada.json()[0]["modalidade"] == "off-line"
    assert "Visão Geral §7" in listada.json()[0]["fonte"]


async def test_transmissao_posterior_autoriza_com_a_mesma_chave(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    chave = (await _offline(cliente, tenant, transporte_falso))["chave"]
    enviados: list[dict] = []

    async def autorizar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        enviados.append({"url": url, "corpo": corpo})
        return c.ret_dce(c.chave_do_envio(corpo))

    transporte_falso["impl"] = autorizar
    resposta = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["autorizado"] is True and resposta.json()["protocolo"] == c.PROTOCOLO
    (envio,) = enviados
    assert envio["url"] == "https://homologacao.dce.fazenda.pr.gov.br/dce/DCeAutorizacao"
    assert c.chave_do_envio(envio["corpo"]) == chave
    assert b"<![CDATA[" in envio["corpo"] and b"&amp;sign" not in envio["corpo"]
    situacao = await cliente.get(f"/v1/dce/{chave}", headers=tenant["cabecalho"])
    assert situacao.json()["autorizado"] is True
    assert (await sessao_db.scalars(select(DocumentoContingencia))).one().status == "autorizada"


async def test_duplicidade_452_manda_consultar_a_dce(cliente, tenant, transporte_falso) -> None:
    chave = (await _offline(cliente, tenant, transporte_falso))["chave"]

    async def duplicada(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return c.ret_dce(chave, cstat="452", com_protocolo=False)

    transporte_falso["impl"] = duplicada
    resposta = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"]
    )
    assert resposta.json()["autorizado"] is False
    assert resposta.json()["proxima_acao"].endswith(f"POST /v1/dce/{chave}/consultar")
    assert resposta.json()["contingencia"]["status"] != "rejeitada"


@pytest.mark.parametrize(
    "retorno",
    [
        pytest.param(lambda chave: c.ret_dce(chave, tp_amb="1"), id="outro-ambiente"),
        pytest.param(lambda chave: c.ret_dce(chave, protocolo=None), id="sem-nProt"),
        pytest.param(lambda chave: c.ret_dce(c.outra_chave(chave)), id="outra-chave"),
    ],
)
async def test_retorno_que_nao_e_desta_dce_nao_rejeita(
    cliente, tenant, transporte_falso, sessao_db, retorno
) -> None:
    """Autorização que não prova esta DC-e (outro ambiente, sem `nProt` ou de outra chave): o retorno não diz nada, a
    transmissão pode ser repetida e nada é rejeitado (conferido na revisão do PR #233)."""
    chave = (await _offline(cliente, tenant, transporte_falso))["chave"]

    async def autorizar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return retorno(chave)

    transporte_falso["impl"] = autorizar
    resposta = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"]
    )

    assert resposta.status_code == 504 and resposta.json()["retryable"] is True, resposta.text
    sessao_db.expire_all()
    assert (await sessao_db.scalars(select(DocumentoContingencia))).one().status != "rejeitada"


async def test_dace_da_contingencia_diz_emitida_em_contingencia(
    cliente, tenant, transporte_falso
) -> None:
    chave = (await _offline(cliente, tenant, transporte_falso))["chave"]
    for rota in (f"/v1/contingencia/{chave}/representacao", f"/v1/dce/{chave}/dace"):
        pdf = await cliente.get(rota, headers=tenant["cabecalho"])
        assert pdf.status_code == 200, pdf.text
        texto = "".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf.content)).pages)
        assert "EMITIDA EM CONTINGÊNCIA" in texto
        assert "SEM PROTOCOLO" not in texto.upper()


def test_prazo_e_o_fim_do_primeiro_dia_util_seguinte() -> None:
    # Sexta-feira, 18/12/2026: o primeiro dia útil seguinte é segunda, 21/12/2026.
    sexta = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
    prazo = regras.prazo_de("99", "2", sexta)
    assert prazo is not None and prazo.date().isoformat() == "2026-12-21"
    assert regras.modalidade("99", "2").exige_justificativa is False
