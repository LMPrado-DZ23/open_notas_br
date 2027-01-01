"""DANFAG pelo modelo (MOC NFAg, Anexo II v1.02): cada campo pelo rótulo ou pela coluna da figura.

Os esperados saem do XML e do anexo, não da saída do gerador.
"""

from __future__ import annotations

import re

import pytest
from app.danfe import gerar
from app.danfe.marca_dagua import SituacaoImpressa
from lxml import etree

from tests import nfag_comum as c
from tests.impressos_comum import MM, Pagina, marcas, marcas_encobertas
from tests.test_dace_modelo import _conferir_folhas, _linhas
from tests.test_danfag import _xml


def _completo() -> dict:
    documento = c.documento()
    documento["dest"]["xNomeAdicional"] = "SEGUNDO DESTINATARIO"
    documento["det"][0]["prod"].update({"tpCategoria": "06", "qEconomias": "2"})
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
            "vNF_cents": 4900,
        }
    )
    documento["gFat"].update(
        {"nFat": "99", "gPIX": {"urlQRCodePIX": "https://pix.example.test/qr/1"}}
    )
    documento["gQualiAgua"] = {
        "CompetAnalise": "202611",
        "gAnalise": [
            {
                "xItemAnalisado": "CLORO",
                "nAmostraMinima": "0010",
                "nAmostraAnalisada": "0012",
                "nAmostraFPadrao": "0001",
                "nAmostraDPadrao": "0011",
            },
            {"xItemAnalisado": "TURBIDEZ", "nAmostraMinima": "0020"},
        ],
        "Conclusao": "AGUA DENTRO DO PADRAO",
        "SistemaAbast": "SISTEMA NORTE",
    }
    documento["infAdic"] = {
        "infAdFisco": "Informação ao Fisco",
        "infCpl": ["Primeiro texto da concessionária", "Segundo texto"],
    }
    return documento


def _pdf(xml: bytes, **opcoes) -> bytes:
    return gerar("nfag", xml, formato="danfag", **opcoes)


def _textos(pagina: Pagina) -> list[str]:
    return [t.texto for t in pagina.textos]


def test_cabecalho_destinatario_e_dados_da_nota() -> None:
    xml = _xml(_completo(), protocolo=True)
    (pagina,) = _conferir_folhas(_pdf(xml))
    textos = _textos(pagina)
    chave = re.search(rb'Id="NFAG(\d{44})"', xml).group(1).decode()
    assert "DOCUMENTO AUXILIAR DA NOTA FISCAL DA ÁGUA E SANEAMENTO ELETRÔNICA" in textos
    linhas = _linhas(pagina)
    for esperada in (
        (
            "Nº DE MATRÍCULA LIG-0001",
            "MÊS DE REFERÊNCIA DEZ/2026",
            "DATA DE EMISSÃO 11/12/2026",
            "TOTAL A PAGAR R$ 49,00",
        ),
        (
            "Nº DE FATURA 99",
            "NRO. DO CLIENTE CLI-0001",
            "TIPO DE LIGAÇÃO Água",
            "VENCIMENTO 28/12/2026",
        ),
    ):
        assert esperada in linhas, (esperada, linhas)
    for esperado in (
        "CONSUMIDOR DE TESTE",
        "SEGUNDO DESTINATARIO",
        "CPF/CNPJ: 123.456.789-09",
        "DADOS DA NOTA FISCAL",
        "NOTA FISCAL Nº 000000007 - SÉRIE 001 - DATA DE EMISSÃO: 11/12/2026",
        "Consulte pela Chave de Acesso em:",
        "CHAVE DE ACESSO:",
        " ".join(chave[i : i + 4] for i in range(0, 44, 4)),
        f"PROTOCOLO DE AUTORIZAÇÃO: {c.PROTOCOLO} - 13/12/2026 10:00:05",
        "AVISO",
        "INFORMAÇÕES COMPLEMENTARES",
        "Primeiro texto da concessionária",
        "Segundo texto",
        "RESERVADO AO FISCO",
        "Informação ao Fisco",
    ):
        assert esperado in textos, esperado
    junto = " ".join(textos)
    assert "open_notas" not in junto and "no XML" not in junto and "DANFAG" not in junto
    qr, pix = sorted(pagina.imagens, key=lambda i: -i.y)  # o fiscal no alto, o do Pix no pé
    assert qr.largura >= 25 * MM and pix.y < qr.y
    (caixa,) = [
        r
        for r in pagina.retangulos
        if r.cor is None and r.x < qr.x < r.direita and r.y < qr.y < r.topo
    ]
    assert qr.x - caixa.x >= 3 * MM and caixa.topo - (qr.y + qr.altura) >= 3 * MM
    assert qr.y - caixa.y >= 3 * MM


def test_itens_retencoes_leituras_historico_qualidade_e_pagamento() -> None:
    (pagina,) = _conferir_folhas(_pdf(_xml(_completo(), protocolo=True)))
    linhas = _linhas(pagina)
    for esperada in (
        (
            "DESCRIÇÃO",
            "UNID.",
            "QUANT.",
            "PREÇO UNIT. R$",
            "VALOR R$",
            "IBS ESTADUAL 0,10%",
            "IBS MUNICIPAL 0,00%",
            "CBS 0,90%",
        ),
        ("FORNECIMENTO DE AGUA TRATADA", "m³", "10,00", "5,00", "50,00", "0,05", "0,00", "0,45"),
        ("TOTAL", "", "", "", "50,00", "0,05", "0,00", "0,45"),
        ("PIS", "COFINS", "IRPJ", "CSLL", "TFS", "TFU"),
        ("0,10", "0,20", "0,40", "0,30", "0,00", "0,00"),
        ("HID-0001", "10/11/2026 100,00", "10/12/2026 110,00", "30", "10,00 m³", "10,00 m³"),
        ("TIPO MEDIÇÃO", "DEZ/2026", "NOV/2026", "MÉDIA MENSAL"),
        ("CONSUMO DE AGUA", "10,00 m³", "9,00 m³", "9,50"),
        ("DESCRIÇÃO", "CLORO", "TURBIDEZ"),
        ("Nº MÍNIMO DE ANÁLISES EXIGIDAS", "0010", "0020"),
        ("Nº DE ANÁLISES REALIZADAS", "0012", ""),
        ("Nº DE ANÁLISES FORA DO PADRÃO", "0001", ""),
        ("Nº DE ANÁLISES QUE ATENDERAM À LEGISLAÇÃO", "0011", ""),
        ("DEZ/2026", "28/12/2026", "49,00", "123456", "99"),
    ):
        assert esperada in linhas, (esperada, linhas)
    textos = _textos(pagina)
    for esperado in (
        "Tipo de consumo faturado: Média",
        "Próxima leitura: 10/01/2027",
        "Unidades atendidas: Residencial: 2",
        "SISTEMA DE ABASTECIMENTO DE ÁGUA: SISTEMA NORTE",
        "COMPETÊNCIA DA ANÁLISE: NOV/2026",
        "CONCLUSÃO: AGUA DENTRO DO PADRAO",
        "CÓDIGO DE BARRAS: 83620000000500000000000000000000000000000000",
        "PIX: https://pix.example.test/qr/1",
    ):
        assert esperado in textos, esperado


def test_sem_os_grupos_opcionais_os_quadros_nao_saem() -> None:
    documento = c.documento()
    documento["det"][0]["prod"].pop("gMedicao")
    documento["total"].update({"vPIS_cents": 0, "vCOFINS_cents": 0})
    documento["det"][0]["imposto"] = {"IBSCBS": {"CST": "410", "cClassTrib": "410999"}}
    documento["total"]["IBSCBSTot"] = {
        "vBCIBSCBS_cents": 0,
        "vIBSUF_cents": 0,
        "vIBSMun_cents": 0,
        "vIBS_cents": 0,
        "vCBS_cents": 0,
    }
    # O XSD admite `gFat` e `gAgencia` ausentes; o pedido da API os exige no `tpFat` 1.
    raiz = etree.fromstring(_xml(documento))
    for tag in ("gFat", "gAgencia"):
        for no in raiz.iter(f"{{{c.NS}}}{tag}"):
            no.getparent().remove(no)
    (pagina,) = _conferir_folhas(_pdf(etree.tostring(raiz)))
    junto = " ".join(_textos(pagina))
    for ausente in (
        "HISTÓRICO DE CONSUMO",
        "INFORMAÇÕES DE PAGAMENTO",
        "QUALIDADE DA ÁGUA",
        "RESERVADO AO FISCO",
    ):
        assert ausente not in junto, ausente
    assert _linhas(pagina)[
        next(i for i, linha in enumerate(_linhas(pagina)) if "DESCRIÇÃO" in linha)
    ][-3:] == ("IBS ESTADUAL", "IBS MUNICIPAL", "CBS")
    # Medidor sem medição nos itens: só a identificação e as datas.
    assert ("HID-0001", "10/11/2026", "10/12/2026", "30", "", "") in _linhas(pagina)


def test_homologacao_faixa_e_cancelada() -> None:
    (homologacao,) = _conferir_folhas(_pdf(_xml()))
    assert not marcas(homologacao)
    assert any("HOMOLOGAÇÃO" in t for t in _textos(homologacao))
    (simulacao,) = _conferir_folhas(_pdf(_xml(), simulacao=True))
    assert marcas(simulacao) and not marcas_encobertas(simulacao)
    assert [t.texto for t in simulacao.textos if t.cor == (0.69, 0.0, 0.125)] == []
    (cancelada,) = _conferir_folhas(_pdf(_xml(protocolo=True), situacao=SituacaoImpressa.CANCELADA))
    assert marcas(cancelada)


def test_muitos_itens_textos_longos_analises_e_historicos() -> None:
    documento = _completo()
    base = documento["det"][0]
    documento["det"] = [base] + [
        {**c.item(), "prod": {**c.item()["prod"], "xProd": f"SERVICO {i} " + "X" * 90}}
        for i in range(60)
    ]
    documento["det"][0] = c.item()
    documento["total"] = c.documento()["total"]
    documento["total"].update({"vProd_cents": 305000, "vNF_cents": 305000})
    documento["total"]["vPIS_cents"] = 32 * 61
    documento["total"]["vCOFINS_cents"] = 150 * 61
    documento["total"]["IBSCBSTot"] = {
        "vBCIBSCBS_cents": 305000,
        "vIBSUF_cents": 305,
        "vIBSMun_cents": 0,
        "vIBS_cents": 305,
        "vCBS_cents": 2745,
    }
    historico = documento["gAgencia"]["gHistCons"][0]
    historico["gCons"] = [
        {"CompetFat": f"2026{m:02d}", "uMed": "1", "qtdDias": "00030", "volFat_cents": 100 * m}
        for m in range(1, 13)
    ]
    documento["gQualiAgua"]["gAnalise"] = [
        {"xItemAnalisado": f"ITEM ANALISADO {i}", "nAmostraMinima": "0010"} for i in range(10)
    ]
    documento["infAdic"]["infCpl"] = ["Texto longo da concessionária. " * 60] * 5
    paginas = _conferir_folhas(_pdf(_xml(documento)))
    assert len(paginas) > 1
    total = len(paginas)
    # A mesma medição citada por 61 itens é uma linha só.
    assert [ln[0] for p in paginas for ln in _linhas(p)].count("HID-0001") == 1
    for numero, pagina in enumerate(paginas, 1):
        assert f"FOLHA {numero}/{total}" in _textos(pagina)
        assert "DADOS DA NOTA FISCAL" in _textos(pagina)
    junto = " ".join(t for p in paginas for t in _textos(p))
    assert "SERVICO 59" in junto and "ITEM ANALISADO 9" in junto and "JAN/2026" in junto


@pytest.mark.parametrize("hostil", ["<b>x</b> & \\ ( )", "A" * 60, "ÇÃO ñ € " * 6])
def test_texto_hostil_nao_quebra(hostil: str) -> None:
    documento = c.documento()
    documento["dest"]["xNome"] = hostil[:60].strip()
    documento["det"][0]["prod"]["xProd"] = hostil[:100].strip()
    _conferir_folhas(_pdf(_xml(documento)))


def test_cabecalho_hostil_nao_toma_a_folha() -> None:
    """Todos os textos repetidos gigantes: o cabeçalho tem teto e as folhas terminam, com tudo dentro da margem."""
    xml = re.sub(
        rb"<(xNome|xNomeAdicional|xLgr|nro|xBairro|xMun|UF|IE|serie|nNF|CNPJ|idLigacao|idCodCliente|nFat)>[^<]*</\1>",
        rb"<\1>" + b"nome " * 3_000 + rb"</\1>",
        _xml(_completo(), protocolo=True),
    )
    paginas = _conferir_folhas(_pdf(xml))
    assert len(paginas) < 40


def test_sem_origem_proxima_leitura_codigo_de_barras_e_com_data_ilegivel() -> None:
    """O quadro de texto sem conteúdo não sai, e a data ilegível deixa os dias em branco."""
    xml = re.sub(
        rb"<(indOrigemQtd|dProxLeitura|tpCategoria|qEconomias|codBarras)>[^<]*</\1>", b"", _xml()
    )
    xml = re.sub(rb"<dMedAnt>[^<]*</dMedAnt>", b"<dMedAnt>x</dMedAnt>", xml)
    (pagina,) = _conferir_folhas(_pdf(xml))
    texto = " ".join(_textos(pagina))
    for ausente in ("Próxima leitura", "Tipo de consumo faturado", "CÓDIGO DE BARRAS:"):
        assert ausente not in texto, ausente
    leitura = next(
        linha
        for linha in _linhas(pagina)
        if len(linha) == 6 and linha[2].strip() and linha[0].startswith("HID")
    )
    assert leitura[3] == ""
