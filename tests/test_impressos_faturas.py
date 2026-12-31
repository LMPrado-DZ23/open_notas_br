"""As quatro faturas: sinal da dedução e da devolução, ICMS ST, preço unitário, folhas, QR e Pix.

Os esperados saem do XML e dos anexos. O XML do gerador é alterado no lugar; o impresso não confere assinatura.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from decimal import Decimal

import pytest
from app.danfe import gerar
from app.danfe.marca_dagua import SituacaoImpressa
from lxml import etree

from tests import test_danfag, test_danfecom, test_danfgas, test_nf3e_danf3e
from tests.impressos_comum import (
    MM,
    certificado,
    ler_paginas,
    marcas,
    marcas_encobertas,
)
from tests.test_dace_modelo import _conferir_folhas, _linhas

PIX = "https://pix.exemplo.invalid/qr/v2/0123456789abcdef"

XML: dict[str, Callable[[], bytes]] = {
    "nfcom": test_danfecom._xml,
    "nf3e": lambda: test_nf3e_danf3e._proc(certificado())[1],
    "nfag": lambda: test_danfag._xml(protocolo=True),
    "nfgas": lambda: test_danfgas._xml(protocolo=True),
}
FORMATO = {"nfcom": "danfecom", "nf3e": "danf3e", "nfag": "danfag", "nfgas": "danfgas"}


def _pdf(documento: str, raiz: etree._Element, **opcoes) -> bytes:
    return gerar(documento, etree.tostring(raiz), formato=FORMATO[documento], **opcoes)


def _um(de: etree._Element, caminho: str) -> etree._Element | None:
    return de.find("/".join(f"{{*}}{parte}" for parte in caminho.split("/")))


def _grupo(de: etree._Element, caminho: str) -> etree._Element:
    """O elemento no caminho, criando o que faltar."""
    for parte in caminho.split("/"):
        filho = de.find(f"{{*}}{parte}")
        if filho is None:
            filho = etree.SubElement(de, f"{{{etree.QName(de).namespace}}}{parte}")
        de = filho
    return de


def _itens(raiz: etree._Element) -> list[etree._Element]:
    return list(raiz.iter("{*}det"))


def _raiz_do_item(documento: str, det: etree._Element) -> etree._Element:
    base = {"nf3e": "detItem", "nfgas": "gNormal"}.get(documento)
    return det if base is None else _um(det, base)


def _item(documento: str, det, *, descricao: str, valor: str, cclass="0600101", devolucao=False):
    base = _raiz_do_item(documento, det)
    prod, imposto = _um(base, "prod"), _um(base, "imposto")
    for tag, texto in (("xProd", descricao), ("cClass", cclass), ("vProd", valor)):
        _grupo(prod, tag).text = texto
    if devolucao:
        _grupo(prod, "indDevolucao").text = "1"
    for filho in list(imposto):
        imposto.remove(filho)
    icms = f"{Decimal(valor) * Decimal('0.18'):.2f}"
    pis = f"{Decimal(valor) * Decimal('0.01'):.2f}"
    for caminho, texto in (
        ("ICMS00/vBC", valor),
        ("ICMS00/pICMS", "18.00"),
        ("ICMS00/vICMS", icms),
        ("PIS/vBC", valor),
        ("PIS/pPIS", "1.00"),
        ("PIS/vPIS", pis),
        ("COFINS/vBC", valor),
        ("COFINS/pCOFINS", "1.00"),
        ("COFINS/vCOFINS", pis),
    ):
        _grupo(imposto, caminho).text = texto


def _misto(documento: str) -> etree._Element:
    """Item normal de 300,00, dedução de 10,00 e devolução de 40,00: o total do XML é 250,00."""
    raiz = etree.fromstring(XML[documento]())
    primeiro, *outros = _itens(raiz)
    pai = primeiro.getparent()
    for outro in outros:
        pai.remove(outro)
    deducao, devolucao = deepcopy(primeiro), deepcopy(primeiro)
    primeiro.addnext(deducao)
    deducao.addnext(devolucao)
    _item(documento, primeiro, descricao="ITEM NORMAL", valor="300.00")
    _item(documento, deducao, descricao="ITEM DEDUCAO", valor="10.00", cclass="5900501")
    _item(documento, devolucao, descricao="ITEM DEVOLVIDO", valor="40.00", devolucao=True)
    total = next(raiz.iter("{*}total"))
    # Os totais de IBS e CBS do XML do gerador eram de outros itens.
    for antigo in total.findall("{*}IBSCBSTot") + total.findall("{*}vTotDFe"):
        total.remove(antigo)
    for tag in ("vProd", "vNF"):
        _grupo(total, tag).text = "250.00"
    for tag in ("vPIS", "vCOFINS"):
        _grupo(total, tag).text = "2.50"
    for tag, texto in (("vBC", "250.00"), ("vICMS", "45.00")):
        _grupo(total, f"ICMSTot/{tag}").text = texto
    return raiz


def _linha(linhas: list[tuple[str, ...]], primeira: str) -> list[str]:
    (linha,) = [linha for linha in linhas if linha[0].startswith(primeira)]
    return [" ".join(celula.split()) for celula in linha]


@pytest.mark.parametrize("documento", sorted(XML))
def test_soma_dos_itens_e_o_total_impresso_e_o_do_xml(documento: str) -> None:
    (pagina,) = _conferir_folhas(_pdf(documento, _misto(documento)))
    linhas = _linhas(pagina)
    itens = [_linha(linhas, nome) for nome in ("ITEM NORMAL", "ITEM DEDUCAO", "ITEM DEVOLVIDO")]
    total = (
        _linha(linhas, "TOTAL")
        if documento != "nfcom"
        else _linha([linha for linha in linhas if linha[0] == "TOTAL"], "TOTAL")
    )
    for esperado in ("300,00", "-10,00", "-40,00"):
        coluna = itens[0].index("300,00")
        assert esperado in {item[coluna] for item in itens}, esperado
    valores = [Decimal(item[coluna].replace(".", "").replace(",", ".")) for item in itens]
    assert sum(valores) == Decimal("250.00")
    # Anexos: o item devolvido diz que é devolução na descrição.
    assert "(devolução)" in itens[2][0].lower()
    assert "(devolução)" not in itens[0][0].lower() + itens[1][0].lower()
    assert "250,00" in total
    if documento in ("nfcom", "nf3e"):
        for nome in ("PIS", "COFINS"):
            quadro = [linha for linha in linhas if linha[0] == nome]
            assert "2,50" in quadro[0] and "250,00" in quadro[0], quadro


@pytest.mark.parametrize(
    ("tag", "valores"), [("ICMS10", ("160.00", "18.00", "28.80", "2.00", "3.20"))]
)
def test_nf3e_icms_st_com_fcp_no_item_e_no_total(tag: str, valores: tuple[str, ...]) -> None:
    """Anexo II, p. 9: base vBCST, alíquota pICMSST + pFCPST e ICMS vICMSST + vFCPST."""
    raiz = etree.fromstring(XML["nf3e"]())
    imposto = _um(_itens(raiz)[0], "detItem/imposto")
    for filho in list(imposto):
        if etree.QName(filho).localname.startswith("ICMS"):
            imposto.remove(filho)
    for campo, texto in zip(
        ("vBCST", "pICMSST", "vICMSST", "pFCPST", "vFCPST"), valores, strict=True
    ):
        _grupo(imposto, f"{tag}/{campo}").text = texto
    (pagina,) = _conferir_folhas(_pdf("nf3e", raiz))
    for linha in (
        _linha(_linhas(pagina), "CONSUMO DE ENERGIA"),
        _linha([linha for linha in _linhas(pagina) if linha[0] == "TOTAL"], "TOTAL"),
    ):
        assert "160,00" in linha and "32,00" in linha, linha
    assert "20,00" in _linha(_linhas(pagina), "CONSUMO DE ENERGIA")


def test_nfcom_preco_com_as_casas_do_xml_quantidade_com_milhar_e_fcp() -> None:
    raiz = etree.fromstring(XML["nfcom"]())
    det = _itens(raiz)[0]
    for campo, texto in (("qFaturada", "4000.0000"), ("vItem", "0.0035"), ("vProd", "14.00")):
        _grupo(det, f"prod/{campo}").text = texto
    (pagina,) = _conferir_folhas(_pdf("nfcom", raiz))
    linha = _linha(_linhas(pagina), "ASSINATURA")
    assert linha[2:5] == ["4.000,0000", "0,0035", "14,00"]
    assert not any("VALOR FCP" in linha[0] for linha in _linhas(pagina))
    icms = next(g for g in _um(det, "imposto") if etree.QName(g).localname.startswith("ICMS"))
    for campo, texto in (("pFCP", "2.00"), ("vFCP", "2.00")):
        _grupo(icms, campo).text = texto
    total = next(raiz.iter("{*}ICMSTot"))
    _grupo(total, "vFCP").text = "2.00"
    (pagina,) = _conferir_folhas(_pdf("nfcom", raiz))
    linhas = _linhas(pagina)
    assert _linha(linhas, "VALOR ICMS")[1] == "18,00"
    assert _linha(linhas, "VALOR FCP")[1] == "2,00"
    assert _linha(linhas, "ASSINATURA")[-1] == "20,00"


@pytest.mark.parametrize("itens", [1, 60])
def test_danfgas_numera_as_folhas(itens: int) -> None:
    raiz = etree.fromstring(XML["nfgas"]())
    primeiro = _itens(raiz)[0]
    for _ in range(itens - 1):
        primeiro.addnext(deepcopy(primeiro))
    paginas = ler_paginas(_pdf("nfgas", raiz))
    assert (len(paginas) > 1) == (itens > 1)
    for numero, pagina in enumerate(paginas, 1):
        assert f"FOLHA {numero}/{len(paginas)}" in [t.texto for t in pagina.textos]


def _com_pix(documento: str) -> etree._Element:
    raiz = etree.fromstring(XML[documento]())
    fatura = next(raiz.iter("{*}gFat"))
    _grupo(fatura, "gPIX/urlQRCodePIX").text = PIX
    return raiz


@pytest.mark.parametrize("documento", sorted(XML))
def test_qr_fiscal_com_25_mm_e_qr_do_pix_rotulado_e_longe_dele(
    documento: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    conteudos: list[str] = []
    from app.danfe import comum

    original = comum.segno.make

    def anotar(conteudo, **opcoes):
        conteudos.append(conteudo)
        return original(conteudo, **opcoes)

    monkeypatch.setattr(comum.segno, "make", anotar)
    (sem,) = _conferir_folhas(_pdf(documento, etree.fromstring(XML[documento]())))
    assert len(sem.imagens) == 1 and PIX not in conteudos
    assert not any("PIX" in t.texto.upper() for t in sem.textos)
    conteudos.clear()
    (pagina,) = _conferir_folhas(_pdf(documento, _com_pix(documento)))
    assert PIX in conteudos and len(pagina.imagens) == 2
    fiscal, pix = sorted(pagina.imagens, key=lambda i: -i.y)
    # Manuais: 25 mm, com pelo menos 22 mm de conteúdo sem a margem.
    assert fiscal.largura >= 25 * MM
    assert fiscal.y - (pix.y + pix.altura) >= 40 * MM
    textos = {t.texto: t for t in pagina.textos}
    for rotulo in ("PAGUE COM PIX", f"PIX: {PIX}"):
        texto = textos[rotulo]
        assert (
            texto.x >= pix.x + pix.largura
            and pix.y - 2 * MM <= texto.y <= pix.y + pix.altura + 2 * MM
        )


@pytest.mark.parametrize("documento", sorted(XML))
def test_marca_inteira_com_os_dois_qr(documento: str) -> None:
    for situacao in (SituacaoImpressa.VIGENTE, SituacaoImpressa.CANCELADA):
        pdf = _pdf(documento, _com_pix(documento), simulacao=True, situacao=situacao)
        for pagina in ler_paginas(pdf):
            assert marcas(pagina) and marcas_encobertas(pagina) == []


def _paginado(documento: str, raiz: etree._Element) -> list[tuple[str, ...]]:
    (pagina,) = _conferir_folhas(_pdf(documento, raiz))
    return _linhas(pagina)


def test_nfcom_outros_e_totais_do_ibs_e_da_cbs_cada_um_do_seu_campo() -> None:
    raiz = etree.fromstring(XML["nfcom"]())
    total = next(raiz.iter("{*}total"))
    for caminho, texto in (
        ("vOutro", "7.77"),
        ("vDesc", "3.33"),
        ("vTotDFe", "103.33"),
        ("IBSCBSTot/gIBS/vIBS", "1.11"),
        ("IBSCBSTot/gCBS/vCBS", "2.22"),
    ):
        _grupo(total, caminho).text = texto
    linhas = _paginado("nfcom", raiz)
    assert _linha(linhas, "VALOR OUTROS")[1] == "7,77"
    assert _linha(linhas, "IBS (TOTAL)")[1] == "1,11"
    assert _linha(linhas, "CBS (TOTAL)")[1] == "2,22"


def test_nf3e_icms_do_item_soma_o_fcp() -> None:
    raiz = etree.fromstring(XML["nf3e"]())
    imposto = _um(_itens(raiz)[0], "detItem/imposto")
    for campo, texto in (("vBC", "120.00"), ("pICMS", "17.00"), ("vICMS", "20.40")):
        _grupo(imposto, f"ICMS00/{campo}").text = texto
    for campo, texto in (("pFCP", "2.00"), ("vFCP", "2.40")):
        _grupo(imposto, f"ICMS00/{campo}").text = texto
    linha = _linha(_paginado("nf3e", raiz), "CONSUMO DE ENERGIA")
    assert "19,00" in linha and "22,80" in linha


def test_nfag_taxas_e_consumo_medido_diferente_do_faturado() -> None:
    raiz = etree.fromstring(XML["nfag"]())
    total = next(raiz.iter("{*}total"))
    _grupo(total, "vTFS").text = "3.30"
    _grupo(total, "vTFU").text = "4.40"
    _grupo(_itens(raiz)[0], "prod/qFaturada").text = "12.00"
    linhas = _paginado("nfag", raiz)
    titulos = next(i for i, linha in enumerate(linhas) if "TFS" in linha)
    taxas = dict(zip(linhas[titulos], linhas[titulos + 1], strict=True))
    assert (taxas["TFS"], taxas["TFU"]) == ("3,30", "4,40")
    leitura = _linha(linhas, "HID-0001")
    assert leitura[-2:] == ["10,00 m³", "12,00 m³"]


def test_nfgas_icms_st_e_dias_do_historico_saem_dos_campos_deles() -> None:
    raiz = etree.fromstring(XML["nfgas"]())
    imposto = _um(_itens(raiz)[0], "gNormal/imposto")
    imposto.remove(_um(imposto, "ICMS00"))
    for campo, texto in (
        ("vBCSTRet", "500.00"),
        ("pICMSSTRet", "18.00"),
        ("vICMSSubstituto", "90.00"),
    ):
        _grupo(imposto, f"ICMS60/{campo}").text = texto
    for dias, consumo in zip(("17", "19"), raiz.iter("{*}gCons"), strict=True):
        _grupo(consumo, "qtdDias").text = dias
    linhas = _paginado("nfgas", raiz)
    item = _linha([linha for linha in linhas if len(linha) == 12], "FORNECIMENTO")
    assert "500,00" in item[-2:] and item[-1] == "18,00% 90,00"
    historico = [linha for linha in linhas if linha[0] == "CONSUMO DE GAS"]
    assert [linha[3] for linha in historico] == ["17", "19"]


def test_dado_de_cobranca_longo_nao_estoura_o_quadro_do_pix() -> None:
    raiz = _com_pix("nfcom")
    _grupo(next(raiz.iter("{*}gFat")), "codBarras").text = "9" * 1500
    paginas = _conferir_folhas(_pdf("nfcom", raiz))
    junto = "".join(t.texto for p in paginas for t in p.textos)
    assert junto.count("9" * 20) >= 1 and junto.count("9") >= 1500
    assert f"PIX: {PIX}" in [t.texto for p in paginas for t in p.textos]
