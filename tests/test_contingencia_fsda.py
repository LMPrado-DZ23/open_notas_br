"""Contingência em FS-DA da NF-e (tpEmis 5), pela rota v1: MOC 7.0 Anexo III §2.1.2 e Anexo II §3.9.2 e §3.11."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from app.api.v1.contingencia import _embrulhar
from app.danfe import ErroRepresentacao
from app.danfe import gerar as gerar_representacao
from app.danfe.a4 import extrair_danfe_a4
from app.danfe.comum import TEXTO_FSDA
from app.danfe.nfe import registrar_todas
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.invoice import FiscalDocument
from app.nfe.validacao import validar_xsd
from lxml import etree
from sqlalchemy import select

from notasbr.chave import dv_modulo11
from tests.golden_pdf import colapsar, texto_normalizado
from tests.nfe_comum import NS
from tests.test_contingencia_nfce import autorizar_com_protocolo_completo
from tests.test_contingencia_nfe import (
    URL_NORMAL,
    _cab,
    _circuitos_limpos,
    _pedido,
    endpoints,
    roteador,
)

__all__ = ["_circuitos_limpos", "endpoints", "roteador"]


def _dados_da_nfe(xml: bytes) -> str:
    return extrair_danfe_a4(_embrulhar(xml, "nfeProc", NS, "4.00")).dados_da_nfe


async def _emitida(cliente, tenant_pronto, chave: str = "fsda") -> dict:
    resposta = await cliente.post(
        "/v1/nfe/emitir", json=_pedido("5"), headers=_cab(tenant_pronto, chave)
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


async def test_fsda_nao_transmite_e_vai_a_sefaz_de_origem_com_a_mesma_chave(
    cliente, tenant_pronto, endpoints, roteador, sessao_db
) -> None:
    corpo = await _emitida(cliente, tenant_pronto)
    assert roteador.enviados == [] and corpo["autorizada"] is False
    assert corpo["chave"][34] == "5" and "/transmitir" in corpo["proxima_acao"]
    cont = corpo["contingencia"]
    assert (cont["modalidade"], cont["status"]) == ("FS-DA", "pendente")
    # O MOC manda observar o prazo da legislação: 168 horas (Ajuste SINIEF 07/05, cláusula décima primeira, § 7º).
    emitido, prazo = (
        datetime.fromisoformat(cont[campo]) for campo in ("emitido_em", "prazo_transmissao")
    )
    assert prazo - emitido == timedelta(hours=168) and cont["fora_do_prazo"] is False
    assert "Ajuste SINIEF 07/05" in cont["prazo_regra"]
    documento = await sessao_db.scalar(select(FiscalDocument))
    validar_xsd(documento.xml_assinado.encode())
    ide = etree.fromstring(documento.xml_assinado.encode()).find(f".//{{{NS}}}ide")
    assert ide.findtext(f"{{{NS}}}dhCont") and ide.findtext(f"{{{NS}}}xJust")

    repetida = await _emitida(cliente, tenant_pronto)
    assert repetida["ja_existia"] is True and repetida["chave"] == corpo["chave"]

    roteador.respostas[URL_NORMAL] = autorizar_com_protocolo_completo
    enviada = await cliente.post(
        f"/v1/contingencia/{corpo['chave']}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert enviada.status_code == 200 and enviada.json()["autorizado"] is True, enviada.text
    assert corpo["chave"].encode() in roteador.enviados[0][1]
    linha = await sessao_db.scalar(select(DocumentoContingencia))
    assert linha.status == "autorizada"
    depois = await _emitida(cliente, tenant_pronto)
    assert depois["autorizada"] is True and len(roteador.enviados) == 1


async def test_fsda_imprime_a_expressao_e_os_dados_da_nfe(
    cliente, tenant_pronto, endpoints, roteador, sessao_db
) -> None:
    corpo = await _emitida(cliente, tenant_pronto)
    pdf = await cliente.get(
        f"/v1/contingencia/{corpo['chave']}/representacao", headers=tenant_pronto["cabecalho"]
    )
    assert pdf.status_code == 200, pdf.text
    texto = colapsar(texto_normalizado(pdf.content))
    assert TEXTO_FSDA in texto and "Emitida em contingência FS-DA desde" in texto
    assert "DADOS DA NF-E" in texto and "PROTOCOLO DE AUTORIZAÇÃO DE USO" not in texto
    assert "Consulta de autenticidade" not in texto

    xml = (await sessao_db.scalar(select(FiscalDocument.xml_assinado))).encode()
    raiz = etree.fromstring(xml)
    dia = raiz.findtext(f".//{{{NS}}}dhEmi")[8:10]
    centavos = round(float(raiz.findtext(f".//{{{NS}}}vNF")) * 100)
    icms = "1" if float(raiz.findtext(f".//{{{NS}}}vICMS")) else "2"
    destinatario = raiz.find(f"{{{NS}}}infNFe/{{{NS}}}dest")
    documento = destinatario.findtext(f"{{{NS}}}CNPJ") or destinatario.findtext(f"{{{NS}}}CPF")
    esperado = f"525{documento:0>14}{centavos:014d}{icms}2{dia}"
    esperado += dv_modulo11(esperado)
    dados = _dados_da_nfe(xml)
    assert dados == esperado and len(dados) == 36
    assert " ".join(dados[i : i + 4] for i in range(0, 36, 4)) in texto


@pytest.mark.parametrize(
    ("trocas", "inicio", "icms"),
    [
        (((b"<UF>GO</UF><CEP>", b"<UF>EX</UF><CEP>"),), "995" + "0" * 14, None),
        (((b"<vST>0.00</vST>", b"<vST>1.00</vST>"), (b"<vICMS>", b"<vICMS>1")), "525", "11"),
    ],
    ids=["exterior", "com-icms-e-st"],
)
async def test_fsda_dados_da_nfe_por_operacao(
    trocas, inicio, icms, cliente, tenant_pronto, endpoints, roteador, sessao_db
) -> None:
    await _emitida(cliente, tenant_pronto)
    xml = (await sessao_db.scalar(select(FiscalDocument.xml_assinado))).encode()
    for de, para in trocas:
        assert de in xml
        xml = xml.replace(de, para)
    dados = _dados_da_nfe(xml)
    assert dados.startswith(inicio) and dados[-1] == dv_modulo11(dados[:-1])
    if icms is not None:
        assert dados[31:33] == icms


@pytest.mark.parametrize("tipo", ["4", "5"])
def test_danfe_simplificado_nao_serve_a_epec_nem_a_fsda(tipo) -> None:
    """MOC 7.0 Anexo II §3.11; depois da autorização, a restrição não vale."""
    registrar_todas()
    base = (
        f'<nfeProc xmlns="{NS}"><NFe><infNFe Id="NFe{"5" * 44}"><ide><tpEmis>{tipo}</tpEmis><tpAmb>2</tpAmb></ide>'
        "</infNFe></NFe>{prot}</nfeProc>"
    )
    with pytest.raises(ErroRepresentacao, match=r"§3\.11"):
        gerar_representacao(
            "nfe", base.replace("{prot}", "").encode(), formato="danfe_simplificado"
        )
    prot = "<protNFe><infProt><nProt>152260000000001</nProt><cStat>100</cStat></infProt></protNFe>"
    pdf = gerar_representacao(
        "nfe", base.replace("{prot}", prot).encode(), formato="danfe_simplificado"
    )
    assert pdf.startswith(b"%PDF")


def test_fsda_com_valor_ilegivel_nao_inventa_os_dados() -> None:
    xml = (
        f'<NFe xmlns="{NS}"><infNFe><ide><tpEmis>5</tpEmis></ide><dest><enderDest><UF>ZZ</UF></enderDest></dest>'
        "</infNFe></NFe>"
    )
    dados = extrair_danfe_a4(_embrulhar(xml.encode(), "nfeProc", NS, "4.00"))
    assert dados.dados_da_nfe == "" and "protocolo" in dados.ausentes
