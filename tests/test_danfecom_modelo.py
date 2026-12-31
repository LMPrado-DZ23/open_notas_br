"""DANFE-COM pelo modelo (MOC NFCom, Anexo II v1.00): cada campo pelo rótulo ou pela coluna da figura "Modelo I".

Os esperados saem do XML do pedido de teste e do anexo, não do que o gerador imprime.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from app.danfe import gerar
from app.danfe.marca_dagua import SituacaoImpressa
from app.nfcom import NS
from lxml import etree

from tests import nfcom_comum as c
from tests.impressos_comum import (
    MM,
    Pagina,
    ler_paginas,
    marcas,
    marcas_encobertas,
)
from tests.test_dace_modelo import _conferir_folhas, _linhas
from tests.test_danfecom import _documento_com_deducao, _xml


def _completo() -> dict:
    documento = _documento_com_deducao()
    documento["dest"]["enderDest"]["xCpl"] = "SALA 7"
    documento["gFat"].update(
        {
            "dPerUsoIni": "2026-11-01",
            "dPerUsoFim": "2026-11-30",
            "codDebAuto": "778899",
            "gPIX": {"urlQRCodePIX": "pix.exemplo.invalid/qr/abc123"},
        }
    )
    return documento


def _producao(xml: bytes) -> bytes:
    return xml.replace(b"<tpAmb>2</tpAmb>", b"<tpAmb>1</tpAmb>")


def _textos(pagina: Pagina) -> list[str]:
    return [t.texto for t in pagina.textos]


def _pdf(xml: bytes, **opcoes: Any) -> bytes:
    return gerar("nfcom", xml, formato="danfecom", **opcoes)


def test_emitente_destinatario_e_identificacao_pelos_rotulos() -> None:
    xml = _producao(_xml(_completo()))
    (pagina,) = _conferir_folhas(_pdf(xml))
    textos = _textos(pagina)
    junto = " ".join(textos)
    chave = etree.fromstring(xml).find(f".//{{{NS}}}infNFCom").get("Id")[5:]
    esperados = [
        "TELECOM TESTE LTDA",
        "CNPJ: 11.222.333/0001-81",
        "INSCRIÇÃO ESTADUAL: 0960012345",
        "ASSINANTE DE TESTE",
        "CNPJ/CPF: 123.456.789-09",
        "CÓDIGO DO CLIENTE: ASS-0001",
        "N° TELEFONE: 5133334444",
        "PERÍODO: 01/11/2026 a 30/11/2026",
        "NOTA FISCAL FATURA No. 000000321",
        "SÉRIE: 1",
        "DATA DE EMISSÃO: 13/12/2026",
        "CONSULTE PELA CHAVE DE ACESSO EM:",
        "CHAVE DE ACESSO:",
        " ".join(chave[i : i + 4] for i in range(0, 44, 4)),
        "REFERÊNCIA (ANO/MÊS): 2026/12",
        "VENCIMENTO: 28/12/2026",
        "TOTAL A PAGAR: R$ 90,00",
        "N° IDENTIFICADOR DE DÉBITO AUTOMÁTICO: 778899",
        f"CÓDIGO DE BARRAS: {_completo()['gFat']['codBarras']}",
        "PIX: pix.exemplo.invalid/qr/abc123",
    ]
    for esperado in esperados:
        assert esperado in textos, esperado
    assert "RUA DOS ANDRADAS, 50, SALA 7, CENTRO, Porto Alegre / RS," in junto
    assert "AVENIDA BORGES DE MEDEIROS, 1000, CENTRO" in junto
    assert f"Protocolo de Autorização: {c.PROTOCOLO} - 13/12/2026 10:00:05" in textos
    assert "DOCUMENTO AUXILIAR DA NOTA FISCAL DE FATURA DE SERVIÇOS DE COMUNICAÇÃO" in junto
    assert "open_notas" not in junto and "no XML" not in junto
    qr, pix = sorted(pagina.imagens, key=lambda i: -i.y)  # o fiscal no alto, o do Pix no pé
    assert qr.largura >= 25 * MM and pix.y < qr.y


def test_itens_totais_e_tributos_pelas_colunas() -> None:
    (pagina,) = _conferir_folhas(_pdf(_producao(_xml(_completo()))))
    linhas = _linhas(pagina)
    for esperada in (
        (
            "ITENS DA FATURA",
            "UN",
            "QUANT",
            "PREÇO UNIT",
            "VALOR TOTAL",
            "PIS/COFINS",
            "BC ICMS",
            "ALÍQ",
            "VALOR ICMS",
        ),
        (
            "ASSINATURA BANDA LARGA 100 MEGA",
            "UN",
            "1,00",
            "100,00",
            "100,00",
            "3,65",
            "100,00",
            "18,00",
            "18,00",
        ),
        ("VALOR TOTAL NFF", "90,00"),
        ("TOTAL BASE DE CÁLCULO", "100,00"),
        ("VALOR ICMS", "18,00"),
        ("VALOR ISENTO", ""),
        ("VALOR OUTROS", "0,00"),
        ("TRIBUTO", "BASE DE CÁLCULO", "ALÍQUOTA (%)", "VALOR"),
        ("PIS", "100,00", "0,65", "0,65"),
        ("COFINS", "100,00", "3,00", "3,00"),
        ("FUST", "100,00", "1,00", "1,00"),
        ("FUNTTEL", "", "", ""),
    ):
        assert esperada in linhas, esperada
    total = [linha for linha in linhas if linha[0] == "TOTAL"]
    assert total == [("TOTAL", "", "", "", "90,00", "3,65", "", "", "18,00")]
    desconto = [linha for linha in linhas if linha[0] == "DESCONTO FIDELIDADE"]
    assert desconto[0][4] == "-10,00"


def test_ordem_das_divisoes_da_figura() -> None:
    (pagina,) = ler_paginas(_pdf(_xml(_completo())))
    textos = _textos(pagina)
    ordem = [
        "TELECOM TESTE LTDA",
        "ASSINANTE DE TESTE",
        "REFERÊNCIA (ANO/MÊS): 2026/12",
        "ITENS DA FATURA",
        "VALOR TOTAL NFF",
        "INFORMAÇÕES DOS TRIBUTOS",
        "TRIBUTO",
        "RESERVADO AO FISCO",
        "INFORMAÇÕES COMPLEMENTARES",
    ]
    assert [textos.index(t) for t in ordem] == sorted(textos.index(t) for t in ordem)
    assert textos.index("Mensagem do fisco") < textos.index("INFORMAÇÕES COMPLEMENTARES")
    assert textos.index("Obrigado por ser cliente") > textos.index("INFORMAÇÕES COMPLEMENTARES")


def test_homologacao_contingencia_e_sem_protocolo() -> None:
    (pagina,) = _conferir_folhas(_pdf(_xml(_completo())))
    textos = _textos(pagina)
    aviso = [t for t in textos if "HOMOLOGAÇÃO" in t]
    assert aviso and textos.index(aviso[0]) > textos.index("RESERVADO AO FISCO")
    contingencia = _xml(_completo(), protocolo=False).replace(
        b"<tpEmis>1</tpEmis>", b"<tpEmis>2</tpEmis>"
    )
    (pagina,) = _conferir_folhas(_pdf(contingencia))
    textos = _textos(pagina)
    assert "EMITIDO EM CONTINGÊNCIA" in textos and "Pendente de autorização" in textos
    assert not any(t.startswith("Protocolo de Autorização") for t in textos)
    (pagina,) = _conferir_folhas(_pdf(_xml(_completo(), protocolo=False)))
    assert any(t.strip() == "Protocolo de Autorização:" for t in _textos(pagina))


def test_muitos_itens_e_textos_longos_repetem_cabecalho_e_colunas() -> None:
    documento = _completo()
    documento["det"] = [c.item() for _ in range(70)]
    for numero, item in enumerate(documento["det"], start=1):
        item["prod"]["xProd"] = f"SERVICO {numero:03d} " + "COM DESCRICAO LONGA " * 4
    documento["total"].update({"vProd_cents": 700000, "vNF_cents": 700000, "vFUST_cents": 0})
    documento["total"].update({"vPIS_cents": 4550, "vCOFINS_cents": 21000})
    documento["total"]["ICMSTot"].update({"vBC_cents": 700000, "vICMS_cents": 126000})
    documento["infAdic"] = {"infCpl": ["TEXTO " * 80] * 5, "infAdFisco": "FISCO " * 300}
    paginas = _conferir_folhas(_pdf(_xml(documento)))
    assert len(paginas) >= 2
    achados = []
    for numero, pagina in enumerate(paginas, start=1):
        textos = _textos(pagina)
        assert f"FOLHA {numero}/{len(paginas)}" in textos and "TELECOM TESTE LTDA" in textos
        novos = [t for t in textos if t.startswith("SERVICO ")]
        assert not novos or "ITENS DA FATURA" in textos
        achados += [int(t.split()[1]) for t in novos]
    assert achados == list(range(1, 71))
    palavras = " ".join(t for p in paginas for t in _textos(p)).split()
    assert palavras.count("TEXTO") == 400 and palavras.count("FISCO") >= 300


def test_faixa_so_na_simulacao_e_marca_na_cancelada() -> None:
    xml = _xml(_completo())
    (pagina,) = ler_paginas(_pdf(xml, simulacao=True))
    assert [m.texto for m in marcas(pagina)] == ["SEM VALOR FISCAL"]
    assert marcas_encobertas(pagina) == []
    assert not any("HOMOLOGAÇÃO" in t for t in _textos(pagina) if t != "SEM VALOR FISCAL")
    for pdf in (_pdf(xml), _pdf(_producao(xml))):
        assert marcas(ler_paginas(pdf)[0]) == []
    (pagina,) = ler_paginas(_pdf(_producao(xml), situacao=SituacaoImpressa.CANCELADA))
    assert marcas(pagina) and marcas_encobertas(pagina) == []


@pytest.mark.parametrize("hostil", ["<b>&amp;</b>", "W" * 60])
def test_texto_hostil_nao_quebra(hostil: str) -> None:
    documento = _completo()
    documento["dest"]["xNome"] = hostil
    documento["det"][0]["prod"]["xProd"] = hostil * 2
    _conferir_folhas(_pdf(_xml(documento)))


@pytest.mark.parametrize("itens", [30, 36, 42])
def test_quadros_de_baixo_passam_de_folha_sem_se_sobrepor(itens: int) -> None:
    documento = _completo()
    documento["det"] = [c.item() for _ in range(itens)]
    documento["total"].update(
        {"vProd_cents": itens * 10000, "vNF_cents": itens * 10000, "vFUST_cents": 0}
    )
    documento["total"].update({"vPIS_cents": itens * 65, "vCOFINS_cents": itens * 300})
    documento["total"]["ICMSTot"].update({"vBC_cents": itens * 10000, "vICMS_cents": itens * 1800})
    paginas = _conferir_folhas(_pdf(_xml(documento)))
    textos = [t for p in paginas for t in _textos(p)]
    assert textos.count("RESERVADO AO FISCO") >= 1 and "TRIBUTO" in textos


def test_referencia_a_outro_documento_sem_dados_de_cobranca() -> None:
    from app.danfe.nfcom import DadosDanfeCom, gerar_danfecom

    dados = DadosDanfeCom(chave="4" * 44, referencias=[("NFCOM SUBSTITUÍDA", "1111 2222")])
    (pagina,) = _conferir_folhas(gerar_danfecom(dados))
    textos = _textos(pagina)
    assert "REFERÊNCIA A OUTRO DOCUMENTO" in textos
    assert "NFCOM SUBSTITUÍDA: 1111 2222" in textos
    assert not any("DÉBITO AUTOMÁTICO" in t for t in textos) and not pagina.imagens


def test_totais_tributos_e_fisco_lado_a_lado_como_na_figura() -> None:
    (pagina,) = _conferir_folhas(_pdf(_producao(_xml(_completo()))))
    posicao = {t.texto: t for t in pagina.textos}
    totais, tributos, fisco = (
        posicao[r] for r in ("VALOR TOTAL NFF", "INFORMAÇÕES DOS TRIBUTOS", "RESERVADO AO FISCO")
    )
    assert totais.x < tributos.x < fisco.x
    assert abs(tributos.y - fisco.y) < 1 * MM and abs(totais.y - fisco.y) < 12 * MM
    longo = _completo()
    longo["infAdic"] = {"infAdFisco": "FISCO " * 300}
    (pagina,) = _conferir_folhas(_pdf(_producao(_xml(longo))))
    posicao = {t.texto: t for t in pagina.textos}
    assert posicao["RESERVADO AO FISCO"].y < posicao["VALOR OUTROS"].y
    assert " ".join(_textos(pagina)).split().count("FISCO") >= 300


def test_qr_code_sai_do_valor_inteiro_mesmo_longo() -> None:
    """O que se repete em cada folha é limitado; o QR Code não pode sair do valor cortado."""

    def pdf(fim: str) -> bytes:
        url = f"<qrCodNFCom>https://exemplo.invalido/?p={'x' * 900}{fim}<".encode()
        return _pdf(re.sub(rb"<qrCodNFCom>[^<]*<", url, _xml(_completo())))

    assert pdf("a") != pdf("b")
