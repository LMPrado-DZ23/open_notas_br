"""DANFE-COM (`app.danfe.nfcom`): o que o MOC NFCom Anexo II v1.00 manda imprimir, divisão por divisão.

O golden compara o texto extraído do PDF (não os bytes) com `tests/fixtures/golden/danfecom.txt`; os testes de
conteúdo existem porque um golden regravado às cegas aceitaria qualquer coisa. O XML é o do gerador (sem
assinatura, que o DANFE-COM não imprime) com um `protNFCom` de 16 dígitos.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from app.danfe import ErroRepresentacao, gerar
from app.danfe.nfcom import extrair_danfecom, moeda
from app.nfcom import NS, gerador
from app.nfcom.pedido import DocumentoNFComIn, EmitenteNFComIn, conferir
from lxml import etree

from tests import nfcom_comum as c
from tests.golden_pdf import conferir_golden, texto_normalizado

MOMENTO = datetime(2026, 12, 13, 13, 0, tzinfo=UTC)


def _xml(
    documento: dict | None = None, emitente: dict | None = None, *, protocolo: bool = True
) -> bytes:
    emit = EmitenteNFComIn.model_validate(emitente or c.emitente())
    doc = DocumentoNFComIn.model_validate(documento or c.documento())
    totais = conferir(emit, doc, dh_emissao=MOMENTO, ambiente="homologacao")
    identificacao = gerador.Identificacao(
        serie=1, numero=321, cnf="1234567", ambiente="2", dh_emissao=MOMENTO
    )
    chave, nfcom = gerador.gerar(emit, doc, identificacao, totais, cuf="43")
    if not protocolo:
        return etree.tostring(nfcom)
    proc = etree.Element(f"{{{NS}}}nfcomProc", nsmap={None: NS}, versao="1.00")
    proc.append(nfcom)
    proc.append(
        etree.fromstring(c.prot_nfcom(chave).replace("<protNFCom ", f'<protNFCom xmlns="{NS}" '))
    )
    return etree.tostring(proc)


def _documento_com_deducao() -> dict:
    documento = c.documento()
    documento["det"][0]["imposto"]["FUST"] = {
        "vBC_cents": 10000,
        "pFUST_ppm": 10000,
        "vFUST_cents": 100,
    }
    desconto = c.item()
    desconto["prod"].update(
        {"cProd": "DESC", "xProd": "DESCONTO FIDELIDADE", "cClass": "5900501", "CFOP": None}
    )
    desconto["prod"].update({"vItem_cents": 1000, "vProd_cents": 1000})
    desconto["imposto"] = {"indSemCST": "1"}
    documento["det"].append(desconto)
    documento["total"].update({"vProd_cents": 9000, "vNF_cents": 9000, "vFUST_cents": 100})
    documento["assinante"].update({"NroTermPrinc": "5133334444", "cUFPrinc": "43"})
    documento["infAdic"] = {
        "infAdFisco": "Mensagem do fisco",
        "infCpl": ["Obrigado por ser cliente"],
    }
    return documento


def test_golden_do_danfecom() -> None:
    conferir_golden("danfecom", gerar("nfcom", _xml(_documento_com_deducao()), formato="danfecom"))


def test_divisoes_do_anexo_ii() -> None:
    dados = extrair_danfecom(_xml(_documento_com_deducao()))
    texto = texto_normalizado(gerar("nfcom", _xml(_documento_com_deducao()), formato="danfecom"))

    # Divisão I: razão social, CNPJ com máscara, IE e o texto do documento auxiliar.
    assert dados.emitente_cnpj == "11.222.333/0001-81" and "TELECOM TESTE LTDA" in texto
    assert "DOCUMENTO AUXILIAR DA NOTA FISCAL DE FATURA DE SERVIÇOS DE COMUNICAÇÃO" in texto
    # Divisão II: assinante, vencimento, total, referência e telefone principal.
    assert dados.codigo_assinante == "ASS-0001" and dados.vencimento == "28/12/2026"
    assert (
        dados.total == "90,00"
        and dados.referencia == "202612"
        and dados.telefone_principal == "5133334444"
    )
    assert dados.destinatario_documento == "123.456.789-09"
    # Divisão III: número, série, emissão dd/mm/aaaa, protocolo com data e chave em 11 blocos.
    assert dados.emissao == "13/12/2026" and dados.protocolo == c.PROTOCOLO
    assert "Protocolo de Autorização: 3432600000000123 - 13/12/2026 10:00:05" in texto
    assert (
        len(dados.chave.split()) == 1
        and " ".join(dados.chave[i : i + 4] for i in range(0, 44, 4)) in texto
    )
    # Divisão IV: item de dedução com sinal negativo e a linha TOTAL.
    assert [i.valor for i in dados.itens] == ["100,00", "-10,00", "90,00"]
    assert dados.itens[0].aliquota == "18,00" and dados.itens[0].icms == "18,00"
    assert dados.itens[0].pis_cofins == "3,65" and dados.itens[-1].descricao == "TOTAL"
    # Divisão V: PIS, COFINS e FUST com base, alíquota e valor.
    assert [nome for nome, *_ in dados.impostos] == ["PIS", "COFINS", "FUST", "FUNTTEL"]
    assert dados.impostos[2] == ("FUST", "100,00", "1,00", "1,00")
    # Divisões VI e VII: mensagem fiscal com a marca de homologação e mensagem do contribuinte.
    assert "Mensagem do fisco" in texto and "Obrigado por ser cliente" in texto
    assert "EMITIDO EM AMBIENTE DE HOMOLOGAÇÃO" in texto


def test_sem_protocolo_imprime_a_marca_e_destinatario_estrangeiro() -> None:
    documento = c.documento()
    # 11 caracteres: o tamanho de um CPF; documento estrangeiro sai como veio, sem máscara de CPF.
    documento["dest"].update({"CPF": None, "idOutros": "PASSAPORTE1"})
    documento["det"][0]["prod"]["xProd"] = "PLANO"
    xml = _xml(documento, protocolo=False).replace(
        b"</vProd></prod>", b"</vProd><indDevolucao>1</indDevolucao></prod>"
    )

    dados = extrair_danfecom(xml)
    texto = texto_normalizado(gerar("nfcom", xml, formato="danfecom"))

    assert dados.destinatario_documento == "PASSAPORTE1"
    assert dados.itens[0].descricao == "PLANO (Devolução)"
    assert "DOCUMENTO SEM PROTOCOLO DE AUTORIZAÇÃO DE USO" in texto and "no XML" not in texto


def test_sem_qrcode_nem_tributos_e_xml_que_nao_e_nfcom() -> None:
    documento = c.documento()
    documento["det"][0]["imposto"] = {"indSemCST": "1"}
    documento["det"][0]["prod"]["CFOP"] = None
    documento["total"]["ICMSTot"].update({"vBC_cents": 0, "vICMS_cents": 0})
    documento["total"].update({"vPIS_cents": 0, "vCOFINS_cents": 0})
    xml = etree.fromstring(_xml(documento))
    supl = xml.find(f".//{{{NS}}}infNFComSupl")
    supl.getparent().remove(supl)

    dados = extrair_danfecom(etree.tostring(xml))
    texto = texto_normalizado(gerar("nfcom", etree.tostring(xml), formato="danfecom"))

    # A tabela da figura continua com os quatro tributos, em branco, sem frase do motor.
    assert dados.impostos == [(n, "", "", "") for n in ("PIS", "COFINS", "FUST", "FUNTTEL")]
    assert "nenhum grupo" not in texto
    with pytest.raises(ErroRepresentacao, match="não é uma NFCom"):
        extrair_danfecom(b"<outro/>")
    assert moeda("") == ""


@pytest.mark.parametrize(
    ("cclass", "esperado"), [("0100101", "-100,00"), ("5900501", "100,00")], ids=["soma", "deducao"]
)
def test_devolucao_inverte_o_sinal_do_item_e_do_total(cclass: str, esperado: str) -> None:
    """MOC NFCom Anexo I, observação geral do grupo de totais: `indDevolucao` multiplica o valor do item por -1,
    além do sinal do `cClass` (test_nfcom_fontes confere a frase no PDF)."""
    xml = _xml(protocolo=False).replace(
        b"<cClass>0100101</cClass>", f"<cClass>{cclass}</cClass>".encode()
    )
    xml = xml.replace(b"</vProd></prod>", b"</vProd><indDevolucao>1</indDevolucao></prod>")

    dados = extrair_danfecom(xml)

    assert dados.itens[0].descricao.endswith("(Devolução)")
    assert dados.itens[0].valor == esperado and dados.itens[-1].valor == esperado


def test_item_so_com_os_campos_obrigatorios_do_xsd_nao_quebra() -> None:
    """Ponto 8 da contraprova: `vProd` e os `vBC`/`v<tributo>` dos grupos PIS, COFINS, FUST e FUNTTEL são
    obrigatórios no `nfcomTiposBasico_v1.00.xsd`; o que é opcional (ICMS sem base, como o ICMS40, e os grupos de
    tributo inteiros) sai vazio ou zero, nunca `Decimal("")`."""
    xml = _xml(protocolo=False)
    inicio, fim = xml.index(b"<imposto>"), xml.index(b"</imposto>") + len(b"</imposto>")
    xml = xml[:inicio] + b"<imposto><ICMS40><CST>40</CST></ICMS40></imposto>" + xml[fim:]

    item = extrair_danfecom(xml).itens[0]

    assert (item.base_icms, item.aliquota, item.icms, item.pis_cofins) == (
        "",
        "0,00",
        "0,00",
        "0,00",
    )
