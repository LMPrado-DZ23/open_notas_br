"""DANFGas pelo MOC NFGas Anexo II v1.00a: o conteúdo de cada seção sai do XML, e só dele (§2.1).

O XML é o do gerador (`app.nfgas.gerador`) com o pedido de `tests.nfgas_comum`, mais um protocolo sintético quando o
teste precisa da Divisão III autorizada.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from app.danfe import gerar as gerar_representacao
from app.danfe.base import ErroRepresentacao
from app.danfe.comum import TEXTO_HOMOLOGACAO, TEXTO_SEM_PROTOCOLO
from app.danfe.nfgas import extrair_danfgas
from app.dfe_servicos.leiaute import Identificacao
from app.nfgas import gerador
from app.nfgas.pedido import DocumentoNFGasIn, EmitenteNFGasIn, conferir
from lxml import etree

from tests import nfgas_comum as c
from tests.golden_pdf import texto_normalizado

MOMENTO = datetime.fromisoformat("2026-12-11T10:00:00-03:00")


def _xml(documento: dict | None = None, *, protocolo: bool = False) -> bytes:
    emitente = EmitenteNFGasIn.model_validate(c.emitente())
    corpo = DocumentoNFGasIn.model_validate(documento or c.documento())
    totais = conferir(emitente, corpo, dh_emissao=MOMENTO, ambiente="homologacao")
    identificacao = Identificacao(
        serie=1, numero=7, cnf="1234567", ambiente="2", dh_emissao=MOMENTO
    )
    chave, raiz = gerador.gerar(emitente, corpo, identificacao, totais, cuf="43")
    nfgas = etree.tostring(raiz)
    if not protocolo:
        return nfgas
    return (
        f'<nfgasProc xmlns="{c.NS}" versao="1.00">'.encode()
        + nfgas.replace(b'<NFGas xmlns="http://www.portalfiscal.inf.br/nfgas">', b"<NFGas>")
        + c.prot_nfgas(chave).encode()
        + b"</nfgasProc>"
    )


def test_secoes_do_anexo_ii_a_partir_do_xml() -> None:
    dados = extrair_danfgas(_xml(protocolo=True))

    assert dados.numero == "7" and dados.serie == "1" and dados.emissao == "11/12/2026"
    assert dados.protocolo == c.PROTOCOLO and dados.data_autorizacao == "13/12/2026 10:00:05"
    assert dict(dados.emitente)["INSCRIÇÃO ESTADUAL"] == "0960012345"
    destinatario = dict(dados.destinatario)
    assert destinatario["CNPJ / CPF / OUTROS"] == "123.456.789-09"
    assert destinatario["INSTALAÇÃO"] == "INS-0001"
    assert destinatario["CLASSE DE CONSUMO"] == "Comercial"
    assert dict(dados.identificacao) == {
        "MODELO": "76",
        "FINALIDADE": "Normal",
        "TIPO DE FATURAMENTO": "Normal",
    }
    item = dados.itens[0]
    assert (item.descricao, item.consumo, item.cfop) == (
        "FORNECIMENTO DE GAS CANALIZADO",
        "100,00 m³",
        "5352",
    )
    assert item.valor == Decimal("250.00") and item.base_icms == "250,00"
    assert [valor for _, valor in item.tributos] == [
        Decimal("0.25"),
        Decimal("0.00"),
        Decimal("2.25"),
        Decimal("42.50"),
    ]
    assert dict(dados.tributos_e_taxas) == {
        "TRIBUTOS MUNICIPAIS": "0,00",
        "TRIBUTOS ESTADUAIS": "42,75",
        "TRIBUTOS FEDERAIS": "11,37",
        "ICMS": "42,50",
        "PIS": "1,62",
        "COFINS": "7,50",
        "TAXA REGULATÓRIA": "1,25",
    }
    assert set(dict(dados.retencoes).values()) == {"0,00"}
    assert dados.leituras[0][0] == "MED-0001"
    assert dados.leituras[0][5:] == ("100,00 m³", "30", "Média")
    assert dados.proxima_leitura == "10/01/2027"
    assert dados.historico[0][:5] == ("CONSUMO DE GAS", "NOV/2026", "", "30", "90,00")
    assert dict(dados.pagamento)["DÉBITO AUTOMÁTICO"] == "123456"
    assert dict(dados.pagamento)["VALOR TOTAL DA FATURA"] == "250,00"


def test_deducao_negativa_banco_mensagens_e_medicao_sem_leitura() -> None:
    documento = c.documento()
    deducao = c.item()
    deducao["gTarif"] = None
    deducao["prod"].update(
        {
            "cClass": "5001001",
            "xProd": "DESCONTO",
            "qFaturada_dec": "1",
            "vItem_dec": "10",
            "vProd_cents": 1000,
            "gMedicao": {"nMed": "01", "tpMotNaoLeitura": "1"},
        }
    )
    deducao.pop("gTarif")
    deducao["imposto"] = {"indSemCST": "1", "IBSCBS": {"CST": "410", "cClassTrib": "410999"}}
    deducao["prod"].pop("CFOP")
    documento["det"].append(deducao)
    documento["total"].update({"vProd_cents": 24000, "vNF_cents": 24000})
    documento["gFat"].pop("codDebAuto")
    documento["gFat"].update(
        {"codBanco": "001", "codAgencia": "1234", "infAdFat": "Fatura de teste"}
    )
    documento["gAgencia"]["infAdReg"] = "Informação da regulação"
    documento["infAdic"] = {"infAdFisco": "Fisco", "infCpl": ["Texto da distribuidora"]}
    documento["gMed"][0].pop("tpMedidor")

    dados = extrair_danfgas(_xml(documento))

    desconto = dados.itens[1]
    assert (desconto.descricao, desconto.valor, desconto.cfop) == (
        "DESCONTO",
        Decimal("-10.00"),
        "",
    )
    assert desconto.tributos == (("", None),) * 4
    assert sum(item.valor for item in dados.itens) == Decimal("240.00")
    assert dict(dados.pagamento)["DÉBITO AUTOMÁTICO"] == "001 / 1234"
    assert dados.leituras[0][1:3] == ("Medidor", "")
    assert dict(dados.mensagens) == {
        "INFORMAÇÕES DA FATURA": "Fatura de teste",
        "INFORMAÇÕES DA REGULAÇÃO": "Informação da regulação",
        "INFORMAÇÕES COMPLEMENTARES": "Texto da distribuidora",
    }
    assert dados.mensagem_fiscal == "Fisco"


def test_pdf_com_marca_de_homologacao_e_sem_protocolo() -> None:
    sem = texto_normalizado(gerar_representacao("nfgas", _xml(), formato="danfgas"))
    com = texto_normalizado(gerar_representacao("nfgas", _xml(protocolo=True), formato="danfgas"))

    assert TEXTO_HOMOLOGACAO["nfgas"] in sem and TEXTO_SEM_PROTOCOLO in sem
    assert TEXTO_SEM_PROTOCOLO not in com and c.PROTOCOLO in com
    assert "DOCUMENTO AUXILIAR DA NOTA FISCAL ELETRÔNICA DO GÁS" in com
    assert "AVISOS IMPORTANTES PARA VOCÊ" in com and "SEU HISTÓRICO" in com


def test_pdf_de_xml_sem_fatura_leituras_historico_nem_qr_code() -> None:
    """O DANFGas sai de qualquer NFGás válida (o XSD admite `gFat`, `gMed` e `gAgencia` ausentes em outros `tpFat`)."""
    raiz = etree.fromstring(_xml())
    for tag in ("gFat", "gMed", "gAgencia", "infNFGasSupl"):
        for no in raiz.iter(f"{{{c.NS}}}{tag}"):
            no.getparent().remove(no)

    dados = extrair_danfgas(etree.tostring(raiz))
    texto = texto_normalizado(gerar_representacao("nfgas", etree.tostring(raiz), formato="danfgas"))

    assert dados.pagamento == [] and dados.historico == [] and dados.qr_code == ""
    assert dados.proxima_leitura == "" and dados.leituras == []
    assert "INFORMAÇÕES DE PAGAMENTO" not in texto and "SEU HISTÓRICO" not in texto
    assert "MODELO DANFGAS 76" in texto


def test_xml_que_nao_e_nfgas_e_recusado() -> None:
    with pytest.raises(ErroRepresentacao, match="não é uma NFGás"):
        extrair_danfgas(b'<NFGas xmlns="http://www.portalfiscal.inf.br/nfgas"/>')
