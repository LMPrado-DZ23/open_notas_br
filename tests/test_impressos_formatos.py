"""Número fora do leiaute, texto sem espaço e XML de outro documento em todos os impressos.

`POST /v1/representacoes` recebe XML de fora, que não passou pelo XSD. O custo de desenhar tem de seguir o tamanho do
arquivo, e não o expoente que alguém escreveu nele.
"""

from __future__ import annotations

import itertools
import random
import re
import threading
from collections.abc import Callable
from decimal import Decimal
from io import BytesIO

import pytest
from app.danfe import ErroRepresentacao, base, formatos
from app.danfe.cte import extrair_dacte, gerar_dacte
from app.danfe.dce import numero_com_mascara
from app.danfe.etiquetas import LIMITE_ETIQUETAS, extrair_etiquetas
from app.danfe.formatos import decimal_do_xml, exigir_decimal, mesmo_valor, moeda, quebrar
from app.danfe.nfe import DanfeSimplificado
from pypdf import PdfReader
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase.pdfmetrics import stringWidth

from tests import golden_documentos
from tests.impressos_comum import VARIANTES, XML_POR_REPRESENTACAO, ler_paginas

CASOS = [
    *[(*r, "", f) for r, f in sorted(XML_POR_REPRESENTACAO.items())],
    *[(*r, "variante", f) for r, f in sorted(VARIANTES.items())],
]
DECIMAL_NO_XML = re.compile(rb"<(\w+)>[0-9]+\.[0-9]+</\1>")


def _sem_prefixo(xml: bytes) -> bytes:
    """O mesmo XML com o namespace padrão, como os emissores escrevem (as fixtures saem com `ns0:`)."""
    return xml.replace(b"xmlns:ns0=", b"xmlns=").replace(b"ns0:", b"")


def _nfe() -> bytes:
    return _sem_prefixo(golden_documentos.nfe_danfe())


def _texto(pdf: bytes) -> str:
    return " ".join(t.texto for pagina in ler_paginas(pdf) for t in pagina.textos)


# --------------------------------------------------------------------------- números


@pytest.mark.parametrize(
    ("valor", "esperado"),
    [
        ("0", Decimal(0)),
        ("-12.50", Decimal("-12.50")),
        ("9" * 15 + "." + "9" * 10, Decimal("9" * 15 + "." + "9" * 10)),
        ("9" * 16, None),
        ("1." + "9" * 11, None),
        ("1E3", None),
        ("1e-4000", None),
        ("+1", None),
        ("1.", None),
        (".5", None),
        ("1_000", None),
        ("NaN", None),
        ("Infinity", None),
        (" 1", None),
        ("1\n", None),
        ("\u0661", None),
        ("", None),
    ],
)
def test_so_o_decimal_do_leiaute_vira_numero(valor, esperado) -> None:
    assert decimal_do_xml(valor) == esperado


@pytest.mark.parametrize(
    ("valor", "sinal", "esperado"),
    [
        ("1234567.8", 1, "1.234.567,80"),
        ("1234.5", -1, "-1.234,50"),
        ("0.00", -1, "0,00"),
        (Decimal("1E+3"), 1, "1.000,00"),
        ("", 1, ""),
        ("abc", 1, "abc"),
        ("1E+1000", 1, "1E+1000"),
        ("1" * 30, 1, "1" * 30),
        ("1" * 31, 1, "1" * 30 + "..."),
    ],
)
def test_moeda(valor, sinal, esperado) -> None:
    assert moeda(valor, sinal=sinal) == esperado


def test_parcela_de_soma_ilegivel_recusa_com_o_campo_e_o_valor_cortado() -> None:
    assert exigir_decimal("1.50", "vProd") == Decimal("1.50")
    with pytest.raises(
        ErroRepresentacao, match=r"^vProd ausente ou inválido no XML: '9{30}\.\.\.'$"
    ):
        exigir_decimal("9" * 5000, "vProd")


@pytest.mark.parametrize(
    ("um", "outro", "iguais"),
    [
        ("1.0", "1.00", True),
        ("1", "2", False),
        ("1E1", "1E1", True),
        ("1E1", "10", False),
        ("10", "1E1", False),
    ],
)
def test_mesmo_valor(um, outro, iguais) -> None:
    assert mesmo_valor(um, outro) is iguais


@pytest.mark.parametrize(
    ("numero", "esperado"),
    [
        ("1234", "000.001.234"),
        ("123456789", "123.456.789"),
        ("9" * 5000, "9" * 30 + "..."),
        ("x", "x"),
    ],
)
def test_numero_da_dce(numero, esperado) -> None:
    assert numero_com_mascara(numero) == esperado


@pytest.mark.parametrize(
    ("chave", "esperado"),
    [
        ("0" * 25 + "000000042" + "0" * 10, "42"),
        ("curta", ""),
        ("0" * 25 + "00000004X", "00000004X"),
    ],
)
def test_numero_da_chave(chave, esperado) -> None:
    assert formatos.numero_da_chave(chave) == esperado


@pytest.mark.parametrize("ruim", [b"1E+1000", b"1E-4000", b"-1E+999999"])
@pytest.mark.parametrize(("documento", "formato", "variante", "xml"), CASOS)
def test_expoente_em_qualquer_campo_nao_vira_milhares_de_digitos(
    documento, formato, variante, xml: Callable[[], bytes], ruim
) -> None:
    """Um campo por vez, em todos os impressos: sai como veio ou, se for parcela de soma, recusa com o motivo."""
    original = _sem_prefixo(xml())
    campos = {m[1] for m in DECIMAL_NO_XML.finditer(original)}
    assert campos
    como_veio = 0
    for campo in sorted(campos):
        trocado = re.sub(
            rb"<%s>[0-9]+\.[0-9]+</%s>" % (campo, campo),
            b"<%s>%s</%s>" % (campo, ruim, campo),
            original,
        )
        try:
            texto = _texto(base.gerar(documento, trocado, formato=formato))
        except ErroRepresentacao as exc:
            assert "ausente ou inválido no XML" in str(exc) and len(str(exc)) < 200
            continue
        assert not re.search(r"0{40}|(?:000\.){10}", texto), campo
        como_veio += ruim.decode() in texto
    # A DACE resumida não imprime valor nem quantidade.
    assert bool(como_veio) is (formato != "dace_resumida")


# --------------------------------------------------------------------------- quebra de linha

FONTE = ("Helvetica-Bold", 6.8)


def test_quebra_igual_a_do_reportlab_quando_toda_palavra_cabe() -> None:
    sorteio = random.Random(7)
    alfabeto = "abcdefghijMWil.,çãÉ-0123456789"
    for _ in range(300):
        texto = " ".join(
            "".join(sorteio.choices(alfabeto, k=sorteio.randint(1, 9)))
            for _ in range(sorteio.randint(0, 60))
        ).replace(" a", "\n")
        largura = sorteio.uniform(70, 400)
        assert quebrar(texto, *FONTE, largura) == simpleSplit(texto, *FONTE, largura)


def test_palavra_longa_quebra_dentro_da_largura_sem_perder_nada() -> None:
    linhas = quebrar("item " + "WMi" * 700 + " fim", *FONTE, 90)
    assert linhas[0] == "item"
    assert "".join(linhas[1:]) == "WMi" * 700 + " fim"
    assert all(stringWidth(linha, *FONTE) <= 90.001 for linha in linhas)
    # Cada linha vai até onde cabe.
    assert all(stringWidth(a + b[0], *FONTE) > 90 for a, b in itertools.pairwise(linhas[1:]))


def test_coluna_mais_estreita_que_a_letra_anda_um_caractere_por_linha() -> None:
    assert quebrar("WWW", *FONTE, 0.1) == ["W", "W", "W"]


@pytest.mark.parametrize("texto", ["x" * 20_000, "ab " * 20_000])
def test_quebra_mede_cada_caractere_uma_vez(monkeypatch, texto) -> None:
    medidas = 0
    original = formatos._largura_do_caractere

    def contar(caractere: str, fonte: str) -> float:
        nonlocal medidas
        medidas += 1
        return original(caractere, fonte)

    monkeypatch.setattr(formatos, "_largura_do_caractere", contar)
    quebrar(texto, *FONTE, 100)
    assert medidas <= len(texto) + 1


LONGA = "SEMESPACO" * 25


@pytest.mark.parametrize(
    ("formato", "campo", "xml"),
    [
        ("danfe", "xProd", golden_documentos.nfe_danfe),
        ("danfe", "infCpl", golden_documentos.nfe_danfe),
        ("danfe", "xNome", golden_documentos.nfe_danfe),
        ("danfe_simplificado", "xLgr", golden_documentos.nfe_danfe),
        ("etiquetas", "xLgr", golden_documentos.nfe_danfe),
        ("cupom", "xProd", golden_documentos.nfce_cupom),
        ("dacte", "xObs", golden_documentos.cte_dacte),
    ],
)
def test_palavra_longa_fica_dentro_da_folha(formato, campo, xml) -> None:
    documento = {"cupom": "nfce", "dacte": "cte"}.get(formato, "nfe")
    trocado = re.sub(
        rf"<{campo}>[^<]*</{campo}>".encode(),
        f"<{campo}>{LONGA}</{campo}>".encode(),
        _sem_prefixo(xml()),
    )
    assert LONGA.encode() in trocado
    paginas = ler_paginas(base.gerar(documento, trocado, formato=formato))
    for pagina in paginas:
        for t in pagina.textos:
            if "SEMESPACO"[:4] in t.texto:
                assert t.x + stringWidth(t.texto, t.fonte, t.corpo) <= pagina.largura, t.texto


def test_descricao_sem_espaco_nao_invade_a_coluna_vizinha() -> None:
    xml = re.sub(rb"<xProd>[^<]*</xProd>", f"<xProd>{LONGA}</xProd>".encode(), _nfe())
    textos = [t for p in ler_paginas(base.gerar("nfe", xml, formato="danfe")) for t in p.textos]
    rotulos = {t.texto: t.x for t in textos}
    vizinha = rotulos["NCM"]
    partes = [t for t in textos if t.x == rotulos["DESCRIÇÃO"] and t.texto in LONGA]
    assert "".join(t.texto for t in partes) == LONGA * xml.count(b"<xProd>")
    assert all(t.x + stringWidth(t.texto, t.fonte, t.corpo) <= vizinha for t in partes)


# --------------------------------------------------------------------------- etiquetas


def _com_volumes(quantidade: str) -> bytes:
    xml, trocas = re.subn(rb"<qVol>[^<]*</qVol>", f"<qVol>{quantidade}</qVol>".encode(), _nfe())
    assert trocas == 1
    return xml


def test_quantidade_de_volumes_tem_teto() -> None:
    assert len(extrair_etiquetas(_com_volumes(str(LIMITE_ETIQUETAS))).volumes) == LIMITE_ETIQUETAS
    with pytest.raises(ErroRepresentacao, match="informe a quantidade de etiquetas em `volumes`"):
        extrair_etiquetas(_com_volumes(str(LIMITE_ETIQUETAS + 1)))


def test_quantidade_informada_vale_sobre_a_do_xml() -> None:
    dados = extrair_etiquetas(_com_volumes("999999999999999"), quantidade_volumes=3)
    assert [(v.indice, v.total) for v in dados.volumes] == [(1, 3), (2, 3), (3, 3)]


# --------------------------------------------------------------------------- pela rota


@pytest.fixture
async def chave_api(cliente) -> dict[str, str]:
    resposta = await cliente.post("/v1/tenants", json={"slug": "formatos", "nome": "Formatos LTDA"})
    return {"X-API-Key": resposta.json()["api_key"]}


async def _pedir(cliente, chave_api, formato: str, xml: bytes):
    return await cliente.post(
        f"/v1/representacoes?formato={formato}",
        files={"arquivo": ("doc.xml", xml, "application/xml")},
        headers=chave_api,
    )


async def test_rota_devolve_o_numero_com_expoente_como_veio(cliente, chave_api) -> None:
    xml = XML_POR_REPRESENTACAO["nfse", "danfse"]()
    for campo in (b"pAliqAplic", b"vLiq"):
        xml, trocas = re.subn(
            rb"<%s>[^<]*</%s>" % (campo, campo), b"<%s>1E-4000</%s>" % (campo, campo), xml
        )
        assert trocas
    resposta = await _pedir(cliente, chave_api, "danfse", xml)
    assert resposta.status_code == 200
    assert _texto(resposta.content).count("1E-4000") == 2


@pytest.mark.parametrize("formato", sorted(f for _, f in XML_POR_REPRESENTACAO))
async def test_rota_recusa_xml_de_outro_documento(cliente, chave_api, formato) -> None:
    outro = "damdfe" if formato != "damdfe" else "dacte"
    alheio = next(f for (_, nome), f in XML_POR_REPRESENTACAO.items() if nome == outro)()
    for xml in (b"<nada/>", alheio):
        resposta = await _pedir(cliente, chave_api, formato, xml)
        assert resposta.status_code == 422, (formato, xml[:60])
        assert "o XML não é " in resposta.json()["detail"]


@pytest.mark.parametrize(
    ("formato", "xml", "detalhe"),
    [
        ("danfe", golden_documentos.nfce_cupom, "o XML não é uma NF-e (modelo 65)"),
        ("danfe_simplificado", golden_documentos.nfce_cupom, "o XML não é uma NF-e (modelo 65)"),
        ("etiquetas", golden_documentos.nfce_cupom, "o XML não é uma NF-e (modelo 65)"),
        ("cupom", golden_documentos.nfe_danfe, "o XML não é uma NFC-e (modelo 55)"),
        ("dacte", golden_documentos.cteos_dacte_os, "o XML não é um CT-e (sem CTe/infCte)"),
        ("danfe", lambda: b"<NFe><outro/></NFe>", "o XML não é uma NF-e (sem NFe/infNFe)"),
    ],
)
async def test_rota_separa_os_documentos_que_dividem_o_leiaute(
    cliente, chave_api, formato, xml, detalhe
) -> None:
    resposta = await _pedir(cliente, chave_api, formato, xml())
    assert (resposta.status_code, resposta.json()["detail"]) == (422, detalhe)


async def test_rota_gera_fora_do_laco_de_eventos(cliente, chave_api, monkeypatch) -> None:
    threads = []
    original = DanfeSimplificado.gerar

    def gerar(self, xml: bytes) -> bytes:
        threads.append(threading.get_ident())
        return original(self, xml)

    monkeypatch.setattr(DanfeSimplificado, "gerar", gerar)
    resposta = await _pedir(cliente, chave_api, "danfe_simplificado", _nfe())
    assert resposta.status_code == 200
    assert len(threads) == 1 and threads[0] != threading.get_ident()


def test_dacte_imprime_o_icms_desonerado_com_o_beneficio() -> None:
    from tests.test_impressos_situacao import PDF_V2

    xml = PDF_V2["cte"][1]().replace(
        b"</ICMS00>", b"<vICMSDeson>1234.50</vICMSDeson><cBenef>GO123456</cBenef></ICMS00>"
    )
    pdf = gerar_dacte(extrair_dacte(xml))
    texto = " ".join(p.extract_text() for p in PdfReader(BytesIO(pdf)).pages)
    assert "1.234,50 (cBenef GO123456)" in " ".join(texto.split())
