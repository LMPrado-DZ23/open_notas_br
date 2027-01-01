"""DANFAG pelo MOC NFAg Anexo II v1.02: o conteúdo de cada seção sai do XML, e só dele (§2.1).

O XML é o do gerador (`app.nfag.gerador`) com o pedido de `tests.nfag_comum`, mais um protocolo sintético quando o
teste precisa da Divisão III autorizada.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from app.danfe import gerar as gerar_representacao
from app.danfe.base import ErroRepresentacao
from app.danfe.comum import TEXTO_HOMOLOGACAO, TEXTO_SEM_PROTOCOLO
from app.danfe.nfag import extrair_danfag
from app.dfe_servicos.leiaute import Identificacao
from app.nfag import gerador
from app.nfag.pedido import DocumentoNFAgIn, EmitenteNFAgIn, conferir
from lxml import etree

from tests import nfag_comum as c
from tests.golden_pdf import texto_normalizado

MOMENTO = datetime.fromisoformat("2026-12-11T10:00:00-03:00")


def _xml(documento: dict | None = None, *, protocolo: bool = False) -> bytes:
    emitente = EmitenteNFAgIn.model_validate(c.emitente())
    corpo = DocumentoNFAgIn.model_validate(documento or c.documento())
    totais = conferir(emitente, corpo, dh_emissao=MOMENTO, ambiente="homologacao")
    identificacao = Identificacao(
        serie=1, numero=7, cnf="1234567", ambiente="2", dh_emissao=MOMENTO
    )
    chave, raiz = gerador.gerar(emitente, corpo, identificacao, totais, cuf="43")
    nfag = etree.tostring(raiz)
    if not protocolo:
        return nfag
    return (
        f'<nfagProc xmlns="{c.NS}" versao="1.00">'.encode()
        + nfag.replace(b'<NFAg xmlns="http://www.portalfiscal.inf.br/nfag">', b"<NFAg>")
        + c.prot_nfag(chave).encode()
        + b"</nfagProc>"
    )


def test_secoes_do_anexo_ii_a_partir_do_xml() -> None:
    dados = extrair_danfag(_xml(protocolo=True))

    assert dados.numero == "7" and dados.serie == "1" and dados.emissao == "11/12/2026"
    assert dados.protocolo == c.PROTOCOLO and dados.data_autorizacao == "13/12/2026 10:00:05"
    destinatario = dict(dados.destinatario)
    assert destinatario["CNPJ / CPF / OUTROS"] == "123.456.789-09"
    assert destinatario["MATRÍCULA / FORNECIMENTO"] == "LIG-0001"
    assert (
        destinatario["TOTAL A PAGAR"] == "50,00" and destinatario["MÊS DE REFERÊNCIA"] == "DEZ/2026"
    )
    item = dados.itens[0]
    assert (item.descricao, item.unidade, item.quantidade, item.preco) == (
        "FORNECIMENTO DE AGUA TRATADA",
        "m³",
        "10,00",
        "5,00",
    )
    assert item.valor == 50 and item.tributos == (
        ("0,10%", Decimal("0.05")),
        ("0,00%", Decimal("0.00")),
        ("0,90%", Decimal("0.45")),
    )
    assert dict(dados.retencoes_e_taxas) == {
        "PIS": "0,00",
        "COFINS": "0,00",
        "IRPJ": "0,00",
        "CSLL": "0,00",
        "TFS": "0,00",
        "TFU": "0,00",
    }
    assert dados.leituras == [
        ("HID-0001", "10/11/2026  100,00", "10/12/2026  110,00", "30", "10,00 m³", "10,00 m³")
    ]
    assert dados.historico == [
        ("CONSUMO DE AGUA", {"202611": "9,00 m³", "202612": "10,00 m³"}, "9,50")
    ]
    assert dict(dados.pagamento)["DÉBITO AUTOMÁTICO"] == "123456"


def test_deducao_negativa_qualidade_e_banco() -> None:
    documento = c.documento()
    deducao = c.item()
    deducao["prod"].update(
        {
            "cClass": "5901001",
            "xProd": "DESCONTO",
            "qFaturada_dec": "1",
            "vItem_dec": "10",
            "vProd_cents": 1000,
        }
    )
    deducao["prod"].pop("gMedicao")
    deducao["imposto"] = {"IBSCBS": {"CST": "410", "cClassTrib": "410999"}}
    documento["det"].append(deducao)
    documento["total"].update({"vProd_cents": 4000, "vNF_cents": 4000})
    documento["gFat"].pop("codDebAuto")
    documento["gFat"].update({"codBanco": "001", "codAgencia": "1234"})
    documento["gQualiAgua"] = {
        "CompetAnalise": "202611",
        "gAnalise": [{"xItemAnalisado": "CLORO", "nAmostraMinima": "0010"}],
        "Conclusao": "OK",
    }

    dados = extrair_danfag(_xml(documento))

    desconto = dados.itens[1]
    assert (desconto.descricao, desconto.valor, desconto.tributos) == ("DESCONTO", -10, ())
    assert dict(dados.pagamento)["DÉBITO AUTOMÁTICO"] == "001 / 1234"
    assert dados.analises[0][0] == "CLORO" and dados.conclusao == "OK"


def test_pdf_com_marca_de_homologacao_e_sem_protocolo() -> None:
    sem = texto_normalizado(gerar_representacao("nfag", _xml(), formato="danfag"))
    com = texto_normalizado(gerar_representacao("nfag", _xml(protocolo=True), formato="danfag"))

    assert TEXTO_HOMOLOGACAO["nfag"] in sem and TEXTO_SEM_PROTOCOLO in sem
    assert TEXTO_SEM_PROTOCOLO not in com and c.PROTOCOLO in com
    assert "DOCUMENTO AUXILIAR DA NOTA FISCAL DA ÁGUA E SANEAMENTO ELETRÔNICA" in com


def test_xml_que_nao_e_nfag_e_recusado() -> None:
    with pytest.raises(ErroRepresentacao, match="não é uma NFAg"):
        extrair_danfag(b'<NFAg xmlns="http://www.portalfiscal.inf.br/nfag"/>')


def test_pdf_traz_qualidade_da_agua_e_informacoes_complementares() -> None:
    documento = c.documento()
    documento["gQualiAgua"] = {
        "CompetAnalise": "202611",
        "gAnalise": [{"xItemAnalisado": "CLORO", "nAmostraMinima": "0010"}],
        "Conclusao": "OK",
    }
    documento["infAdic"] = {
        "infAdFisco": "Informação ao Fisco",
        "infCpl": ["Texto da concessionária"],
    }

    texto = texto_normalizado(gerar_representacao("nfag", _xml(documento), formato="danfag"))

    assert "QUALIDADE DA ÁGUA" in texto and "CLORO" in texto
    assert "INFORMAÇÕES COMPLEMENTARES" in texto and "Texto da concessionária" in texto
    assert "Informação ao Fisco" in texto


def test_pdf_de_xml_sem_fatura_leituras_historico_nem_qr_code() -> None:
    """O DANFAG sai de qualquer NFAg válida (o XSD admite `gFat`, `gMed` e `gAgencia` ausentes em outros `tpFat`)."""
    raiz = etree.fromstring(_xml())
    for tag in ("gFat", "gMed", "gAgencia", "infNFAgSupl"):
        for no in raiz.iter(f"{{{c.NS}}}{tag}"):
            no.getparent().remove(no)

    dados = extrair_danfag(etree.tostring(raiz))
    texto = texto_normalizado(gerar_representacao("nfag", etree.tostring(raiz), formato="danfag"))

    assert dados.pagamento == [] and dados.leituras == [] and dados.historico == []
    assert dados.qr_code == ""
    assert "INFORMAÇÕES DE PAGAMENTO" not in texto and "HISTÓRICO DE CONSUMO" not in texto
    assert "DADOS DA NOTA FISCAL" in texto
