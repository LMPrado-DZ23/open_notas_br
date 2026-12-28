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
from tests.golden_pdf import faixa_em_toda_folha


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
    texto = " ".join(_texto(resposta.content).split())
    assert "DANFE" in texto
    # Ambiente `simulacao`: a faixa própria, não o texto de homologação.
    assert faixa_em_toda_folha(resposta.content)
    assert "AMBIENTE DE HOMOLOGAÇÃO" not in texto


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


async def test_pdf_estavel_e_if_none_match_devolve_304(cliente, tenant_pronto):
    corpo = pedido()
    await _emitido(cliente, tenant_pronto, corpo)
    rota = f"/v2/nfe/documentos/{corpo['referencia']}/pdf"
    cab = tenant_pronto["cabecalho"]

    primeira = await cliente.get(rota, headers=cab)
    segunda = await cliente.get(rota, headers=cab)

    assert primeira.content == segunda.content
    assert primeira.headers["ETag"] == segunda.headers["ETag"]
    nao_mudou = await cliente.get(rota, headers={**cab, "If-None-Match": primeira.headers["ETag"]})
    assert nao_mudou.status_code == 304 and nao_mudou.content == b""
    assert nao_mudou.headers["X-Sha256"] == primeira.headers["X-Sha256"]
    mudou = await cliente.get(rota, headers={**cab, "If-None-Match": '"outro"'})
    assert mudou.status_code == 200


async def test_pdf_de_homologacao_tem_a_marca_de_homologacao_e_nao_a_de_simulacao(
    cliente, tenant_pronto, transporte_falso
):
    from tests.contrato_v2_comum import resposta_homologacao

    async def autorizar(*, url, corpo, timeout_s):
        return resposta_homologacao(corpo)

    transporte_falso["impl"] = autorizar
    corpo = pedido(ambiente="homologacao")
    assert (await _emitido(cliente, tenant_pronto, corpo)).status_code == 201
    resposta = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}/pdf", headers=tenant_pronto["cabecalho"]
    )
    texto = " ".join(_texto(resposta.content).split())
    assert "EMITIDA EM AMBIENTE DE HOMOLOGAÇÃO" in texto
    assert not faixa_em_toda_folha(resposta.content)


@pytest.mark.parametrize(
    ("parametros", "largura_mm"), [({}, 80), ({"largura": "80"}, 80), ({"largura": "58"}, 58)]
)
async def test_pdf_do_cupom_na_largura_pedida(cliente, tenant_pronto, parametros, largura_mm):
    corpo = pedido_nfce()
    await _emitido(cliente, tenant_pronto, corpo, modelo="nfce")
    resposta = await cliente.get(
        f"/v2/nfce/documentos/{corpo['referencia']}/pdf",
        params=parametros,
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 200, resposta.text
    pagina = PdfReader(io.BytesIO(resposta.content)).pages[0]
    assert float(pagina.mediabox.width) == pytest.approx(largura_mm * 72 / 25.4)
    assert faixa_em_toda_folha(resposta.content)


@pytest.mark.parametrize(("modelo", "largura"), [("nfe", "58"), ("nfce", "57")])
async def test_largura_fora_do_cupom_ou_inexistente_e_recusada(
    cliente, tenant_pronto, modelo, largura
):
    resposta = await cliente.get(
        f"/v2/{modelo}/documentos/qualquer/pdf",
        params={"largura": largura},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422, resposta.text
