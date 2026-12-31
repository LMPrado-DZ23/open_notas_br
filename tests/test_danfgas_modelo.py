"""DANFGas pelo modelo (MOC NFGas, Anexo II v1.00a): cada campo pelo rótulo ou pela coluna da figura.

Os esperados saem do XML e do anexo, não da saída do gerador.
"""

from __future__ import annotations

import re
from copy import deepcopy

import pytest
from app.danfe import gerar
from app.danfe.marca_dagua import SituacaoImpressa
from app.danfe.nfgas import extrair_danfgas
from lxml import etree

from tests import nfgas_comum as c
from tests.impressos_comum import Pagina, marcas, marcas_encobertas
from tests.test_dace_modelo import _conferir_folhas, _linhas
from tests.test_danfgas import _xml


def _completo() -> dict:
    documento = c.documento()
    documento["det"][0]["prod"].update({"fatorPCS_dec": "1.0000", "fatorPTZ_dec": "1.0000"})
    documento["det"][0]["imposto"]["retTrib"] = {
        "vRetPIS_cents": 10,
        "vRetCofins_cents": 20,
        "vRetCSLL_cents": 30,
        "vIRRF_cents": 40,
    }
    documento["total"].update(
        {
            "vRetTribTot": {
                "vRetPIS_cents": 10,
                "vRetCofins_cents": 20,
                "vRetCSLL_cents": 30,
                "vIRRF_cents": 40,
            },
            "vNF_cents": 24900,
        }
    )
    documento["gFat"].update(
        {
            "nFat": "99",
            "dApresFat": "2026-12-11",
            "infAdFat": "Recado da fatura",
            "gPIX": {"urlQRCodePIX": "https://pix.example.test/qr/1"},
        }
    )
    documento["gAgencia"]["infAdReg"] = "Recado da regulação"
    documento["infAdic"] = {
        "infAdFisco": "Informação ao Fisco",
        "infCpl": ["Primeiro texto da distribuidora", "Segundo texto"],
    }
    return documento


def _pdf(xml: bytes, **opcoes) -> bytes:
    return gerar("nfgas", xml, formato="danfgas", **opcoes)


def _textos(pagina: Pagina) -> list[str]:
    return [t.texto for t in pagina.textos]


def _linhas_limpas(pagina: Pagina) -> list[tuple[str, ...]]:
    return [tuple(" ".join(celula.split()) for celula in linha) for linha in _linhas(pagina)]


def _no_xml(xml: bytes, tag: str) -> str:
    return re.search(rf"<{tag}>([^<]*)</{tag}>".encode(), xml).group(1).decode()


def _br(valor: str) -> str:
    """Ponto no milhar e vírgula no decimal (§2.6), com as casas do XML."""
    casas = len(valor.partition(".")[2])
    return f"{float(valor):,.{casas}f}".translate(str.maketrans(",.", ".,"))


def test_emitente_destinatario_e_dados_da_nota() -> None:
    xml = _xml(_completo(), protocolo=True)
    (pagina,) = _conferir_folhas(_pdf(xml))
    textos = _textos(pagina)
    chave = re.search(rb'Id="NFGas(\d{44})"', xml).group(1).decode()
    for esperado in (
        "DOCUMENTO AUXILIAR DA NOTA FISCAL ELETRÔNICA DO GÁS",
        "CNPJ: 11.222.333/0001-81",
        "Insc. Estadual: 0960012345",
        "Finalidade da emissão: Normal",
        "CONSUMIDOR DE TESTE",
        "CPF/CNPJ: 123.456.789-09",
        "CÓDIGO USUÁRIO: CLI-0001",
        "INSTALAÇÃO: INS-0001",
        "MODELO DANFGAS 76",
        "NÚMERO DE SÉRIE: 001 NÚMERO DA NOTA FISCAL: 000000007",
        "Data e hora da emissão: 11/12/2026",
        f"Protocolo de autorização: {c.PROTOCOLO} - 13/12/2026 10:00:05",
        "Tipo de faturamento: Normal",
        "Tipo da instalação: Cativo",
        "Segmento: Comercial",
        "Data da apresentação: 11/12/2026",
        "Data da leitura anterior: 10/11/2026",
        "Data da leitura atual: 10/12/2026",
        "Dias de consumo: 30",
        "Data da leitura prevista: 10/01/2027",
        _no_xml(xml, "qrCodNFGas").split("?")[0],
    ):
        assert any(esperado in " ".join(t.split()) for t in textos), esperado
    assert " ".join(chave[i : i + 4] for i in range(0, 44, 4)) in textos
    linhas = _linhas_limpas(pagina)
    total = _br(_no_xml(xml, "vTotDFe"))
    assert any(f"VALOR TOTAL (R$) {total}" in linha for linha in linhas)
    assert any("VENCIMENTO 28/12/2026" in linha for linha in linhas)
    assert any("MÊS REF. DEZ/2026" in linha for linha in linhas)


def test_itens_tributos_retencoes_historico_consumo_e_pagamento() -> None:
    xml = _xml(_completo(), protocolo=True)
    (pagina,) = _conferir_folhas(_pdf(xml))
    linhas = _linhas_limpas(pagina)
    item = next(
        linha
        for linha in linhas
        if linha[0] == "FORNECIMENTO DE GAS CANALIZADO" and len(linha) == 12
    )
    assert item[1:5] == (
        f"{_br(_no_xml(xml, 'qFaturada'))} m³",
        _br(_no_xml(xml, "vTarifAplic")),
        "250,00",
        "5352",
    )
    assert item[5:] == ("0,25", "0,00", "2,25", "42,50", "250,00", "", "")
    assert ("TOTAL", "", "", "250,00", "", "0,25", "0,00", "2,25", "42,50", "", "", "") in linhas
    titulos = next(linha for linha in linhas if linha[0] == "DESCRIÇÃO" and len(linha) == 12)
    for titulo, tag in zip(titulos[5:9], ("pIBSUF", "pIBSMun", "pCBS", "pICMS"), strict=True):
        assert titulo.endswith(f"{_br(_no_xml(xml, tag))}%"), titulo
    # §2.7: totais por esfera (somas do XML), taxa regulatória e retenções.
    assert ("0,00", "42,75", "11,37", "42,50", "1,62", "7,50", "1,25") in linhas
    assert ("0,40", "0,30", "0,10", "0,20") in linhas
    assert (
        "CONSUMO DE GAS",
        "NOV/2026",
        "",
        "30",
        "90,00",
        _br(_no_xml(xml, "medMensal")),
    ) in linhas
    leitura = next(linha for linha in linhas if linha[0] == "MED-0001")
    assert leitura[1:3] == ("Medidor", "Turbina")
    assert leitura[3] == f"10/11/2026 {_br(_no_xml(xml, 'vMedAnt'))}"
    assert leitura[4] == f"10/12/2026 {_br(_no_xml(xml, 'vMedAtu'))}"
    assert leitura[5:] == (f"{_br(_no_xml(xml, 'vMed'))} m³", "30", "Média")
    fatores = (
        "FORNECIMENTO DE GAS CANALIZADO",
        _br(_no_xml(xml, "fatorPCS")),
        _br(_no_xml(xml, "fatorPTZ")),
        "",
        "",
    )
    assert fatores in linhas
    assert ("DEZ/2026", "28/12/2026", "249,00", "99", "123456") in linhas
    texto = " ".join(_textos(pagina))
    for esperado in (
        "Recado da fatura",
        "Recado da regulação",
        "Primeiro texto da distribuidora Segundo texto",
        "Informação ao Fisco",
        "RESERVADO AO FISCO",
        "https://pix.example.test/qr/1",
        _no_xml(xml, "codBarras"),
    ):
        assert esperado in texto, esperado
    assert "open_notas" not in texto and "Gerado" not in texto


def test_substituta_deducao_devolucao_sem_leitura_e_sem_grupos() -> None:
    raiz = etree.fromstring(_xml())
    for tag in ("gFat", "gMed", "gAgencia", "infNFGasSupl"):
        for no in raiz.iter(f"{{{c.NS}}}{tag}"):
            no.getparent().remove(no)
    normal = next(raiz.iter(f"{{{c.NS}}}det"))
    for posicao, (nome, cclass, devolvido) in enumerate(
        (("ITEM DEDUZIDO", "5900501", ""), ("ITEM DEVOLVIDO", "0100101", "1")), 1
    ):
        det = deepcopy(normal)
        prod = next(det.iter(f"{{{c.NS}}}prod"))
        prod.find(f"{{{c.NS}}}xProd").text = nome
        prod.find(f"{{{c.NS}}}cClass").text = cclass
        if devolvido:
            etree.SubElement(prod, f"{{{c.NS}}}indDevolucao").text = devolvido
        normal.getparent().insert(normal.getparent().index(normal) + posicao, det)
    anterior = "43261111222333000181760010000000061765432107"
    substituta = etree.SubElement(next(raiz.iter(f"{{{c.NS}}}infNFGas")), f"{{{c.NS}}}gSub")
    etree.SubElement(substituta, f"{{{c.NS}}}chNFGas").text = anterior
    etree.SubElement(substituta, f"{{{c.NS}}}motSub").text = "01"
    (pagina,) = _conferir_folhas(_pdf(etree.tostring(raiz)))
    texto = " ".join(" ".join(_textos(pagina)).split())
    for presente in (
        f"Chave da NF substituída: {anterior}",
        "Nº nota fiscal substituída: 6",
        "Motivo da substituição: 01",
    ):
        assert presente in texto, presente
    linhas = [linha for linha in _linhas_limpas(pagina) if len(linha) == 12]
    valores = {linha[0]: linha[3] for linha in linhas}
    assert valores["ITEM DEDUZIDO"] == "-250,00"
    assert valores["ITEM DEVOLVIDO (devolução)"] == "-250,00"
    assert valores["FORNECIMENTO DE GAS CANALIZADO"] == "250,00"
    assert valores["TOTAL"] == "-250,00"
    for ausente in (
        "SEU HISTÓRICO",
        "INFORMAÇÕES DE PAGAMENTO",
        "DETALHAMENTO DO CONSUMO",
        "RESERVADO AO FISCO",
    ):
        assert ausente not in texto, ausente


def test_homologacao_faixa_e_cancelada() -> None:
    (autorizada,) = _conferir_folhas(_pdf(_xml(protocolo=True)))
    assert marcas(autorizada) == []
    (simulada,) = _conferir_folhas(_pdf(_xml(protocolo=True), simulacao=True))
    assert marcas(simulada) and marcas_encobertas(simulada) == []
    (cancelada,) = _conferir_folhas(_pdf(_xml(protocolo=True), situacao=SituacaoImpressa.CANCELADA))
    assert marcas(cancelada) and marcas_encobertas(cancelada) == []


def test_muitos_itens_e_textos_longos_continuam_em_folhas() -> None:
    documento = c.documento()
    documento["det"] = [c.item() for _ in range(70)]
    total = documento["total"]
    for grupo in (total, total["ICMSTot"], total["IBSCBSTot"]):
        for campo, valor in list(grupo.items()):
            if campo.endswith("_cents"):
                grupo[campo] = valor * 70
    documento["infAdic"] = {"infCpl": ["palavra " * 60]}
    paginas = _conferir_folhas(_pdf(_xml(documento, protocolo=True)))
    assert len(paginas) > 1
    for pagina in paginas:
        assert "MODELO DANFGAS 76" in _textos(pagina)


def test_sem_boleto_nem_data_legivel() -> None:
    """Sem código de barras, PIX e endereço de entrega o quadro não sai; a data ilegível deixa os dias em branco."""
    xml = re.sub(rb"<(codBarras|qtdDias)>[^<]*</\1>", b"", _xml(protocolo=True))
    xml = re.sub(rb"<dMedAnt>[^<]*</dMedAnt>", b"<dMedAnt>x</dMedAnt>", xml)
    (pagina,) = _conferir_folhas(_pdf(xml))
    assert not any("CÓDIGO DE BARRAS:" in t for t in _textos(pagina))
    assert any(t.strip() == "Dias de consumo:" for t in _textos(pagina))


@pytest.mark.parametrize("hostil", ["<b>x</b> & \\ ( )", "A" * 60, "ÇÃO ñ € " * 6])
def test_texto_hostil_nao_quebra(hostil: str) -> None:
    documento = c.documento()
    documento["dest"]["xNome"] = hostil[:60].strip()
    documento["det"][0]["prod"]["xProd"] = hostil[:100].strip()
    _conferir_folhas(_pdf(_xml(documento)))


def test_sem_o_total_do_ibs_e_cbs_o_tributo_municipal_fica_em_branco() -> None:
    xml = re.sub(rb"<IBSCBSTot>.*</IBSCBSTot>", b"", _xml(protocolo=True))
    assert dict(extrair_danfgas(xml).tributos_e_taxas)["TRIBUTOS MUNICIPAIS"] == ""
    _conferir_folhas(_pdf(xml))
