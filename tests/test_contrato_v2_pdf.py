"""ONB-051: PDF pelo `/v2`, gerado do XML (DANFE para 55, DANFCe para 65), com `ETag` e `X-Sha256`.

Sem prova, o gerador recebe o XML assinado e estampa a marca de sem valor fiscal. Os textos são conferidos
no próprio PDF (extração de texto do `pypdf`).
"""

from __future__ import annotations

import hashlib
import io

import pytest
from app.core.resiliencia import registro_padrao
from pypdf import PdfReader

from tests.contrato_v2_comum import cabecalho, pedido, pedido_nfce


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


async def _emitido(cliente, tenant, corpo, modelo="nfe"):
    resposta = await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )
    return resposta


def _texto(pdf: bytes) -> str:
    return " ".join(pagina.extract_text() for pagina in PdfReader(io.BytesIO(pdf)).pages)


async def test_pdf_da_nfe_autorizada_e_danfe_com_etag(cliente, tenant_pronto):
    corpo = pedido()
    await _emitido(cliente, tenant_pronto, corpo)

    resposta = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}/pdf", headers=tenant_pronto["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    assert resposta.headers["content-type"] == "application/pdf"
    resumo = hashlib.sha256(resposta.content).hexdigest()
    assert resposta.headers["X-Sha256"] == resumo and resposta.headers["ETag"] == f'"{resumo}"'
    texto = _texto(resposta.content)
    assert "DANFE" in texto
    # Simulação usa tpAmb 2: o gerador estampa a marca de homologação, sem valor fiscal.
    assert "SEM VALOR FISCAL" in texto.upper()


async def test_pdf_simplificado(cliente, tenant_pronto):
    corpo = pedido()
    await _emitido(cliente, tenant_pronto, corpo)
    resposta = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}/pdf",
        params={"formato": "simplificado"},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 200 and resposta.content.startswith(b"%PDF")


async def test_pdf_da_nfce_e_o_cupom(cliente, tenant_pronto):
    corpo = pedido_nfce()
    await _emitido(cliente, tenant_pronto, corpo, modelo="nfce")
    resposta = await cliente.get(
        f"/v2/nfce/documentos/{corpo['referencia']}/pdf", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    assert "NFC-e" in _texto(resposta.content)


async def test_pdf_sem_prova_sai_com_a_marca_de_sem_valor_fiscal(cliente, tenant_pronto):
    corpo = pedido(cenario_simulacao="rejeitar")
    assert (await _emitido(cliente, tenant_pronto, corpo)).json()["estado"] == "rejeitado"

    resposta = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}/pdf", headers=tenant_pronto["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    texto = _texto(resposta.content).upper()
    assert "SEM VALOR FISCAL" in texto


async def test_pdf_sem_xml_nenhum_e_409(cliente, tenant_pronto):
    circuito = registro_padrao.obter("simulador:autorizacao")
    for _ in range(circuito.limite_falhas):
        circuito.registrar_falha()
    corpo = pedido()
    assert (await _emitido(cliente, tenant_pronto, corpo)).status_code == 504

    resposta = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}/pdf", headers=tenant_pronto["cabecalho"]
    )

    assert resposta.status_code == 409
    assert resposta.json()["codigo"] == "DOCUMENTO_SEM_XML_AUTORIZADO"


@pytest.mark.parametrize(("modelo", "formato"), [("nfe", "cupom"), ("nfce", "a4")])
async def test_formato_que_o_modelo_nao_tem(cliente, tenant_pronto, modelo, formato):
    resposta = await cliente.get(
        f"/v2/{modelo}/documentos/qualquer/pdf",
        params={"formato": formato},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422 and resposta.json()["codigo"] == "PEDIDO_INVALIDO"


async def test_pdf_de_referencia_inexistente_e_404(cliente, tenant_pronto):
    resposta = await cliente.get(
        "/v2/nfe/documentos/naoexiste/pdf", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 404


async def test_gerador_que_recusa_o_xml_vira_erro_estavel(cliente, tenant_pronto, monkeypatch):
    from app.api.v2 import representacao
    from app.danfe import ErroRepresentacao

    corpo = pedido()
    await _emitido(cliente, tenant_pronto, corpo)

    def recusa(*args, **kwargs):
        raise ErroRepresentacao("campo obrigatório ausente")

    monkeypatch.setattr(representacao, "gerar_representacao", recusa)
    resposta = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}/pdf", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 409
    assert resposta.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"
