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
from dataclasses import replace
from decimal import Decimal
from io import BytesIO
from typing import Any

import pytest
from app.danfe import ErroRepresentacao, base, comum, formatos
from app.danfe import pagina as modulo_pagina
from app.danfe.cte import extrair_dacte, gerar_dacte
from app.danfe.dce import numero_com_mascara
from app.danfe.etiquetas import LIMITE_ETIQUETAS, extrair_etiquetas
from app.danfe.formatos import decimal_do_xml, exigir_decimal, mesmo_valor, moeda, quebrar
from app.danfe.nfe import DanfeSimplificado
from app.danfse import render
from pypdf import PdfReader
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.textobject import PDFTextObject

from tests import golden_documentos
from tests.impressos_comum import VARIANTES, XML_POR_REPRESENTACAO, defeitos_de_desenho, ler_paginas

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


@pytest.mark.parametrize("tag", [b"prod", b"imposto"])
def test_nf3e_com_o_grupo_do_item_ausente_recusa_e_repetido_nao_quebra(tag) -> None:
    original = _sem_prefixo(XML_POR_REPRESENTACAO["nf3e", "danf3e"]())
    grupo = re.search(rb"<%s>.*?</%s>" % (tag, tag), original, re.DOTALL)
    assert grupo
    with pytest.raises(ErroRepresentacao, match="sem detItem/prod ou detItem/imposto"):
        base.gerar("nf3e", original.replace(grupo[0], b""), formato="danf3e")
    repetido = original.replace(grupo[0], grupo[0] * 2)
    assert _texto(base.gerar("nf3e", repetido, formato="danf3e"))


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


#: Os textos e números que algum cabeçalho ou rodapé repete em cada folha ou etiqueta.
REPETIDOS = re.compile(
    rb"<(xNome|xFant|natOp|xLgr|xBairro|xMun|nro|IE|IEST|CNPJ|nProt|serie|nNF|nCT|nMDF|nBP|nDC|nNFSe|chNFe|chCTe"
    rb"|dhEmi|dhRecbto|UF|CEP|fone|cMun|modal|mod|esp|marca|CFOP)>([^<]*)</\1>"
)


@pytest.fixture
def caracteres(monkeypatch) -> list[int]:
    """Um item por medida ou escrita de texto, com quantos caracteres ela percorreu."""
    contados: list[int] = []

    def contar(alvo: Any, nome: str, posicao: int) -> None:
        original = getattr(alvo, nome)

        def contada(*args: Any, **kwargs: Any) -> Any:
            contados.append(len(args[posicao]))
            return original(*args, **kwargs)

        monkeypatch.setattr(alvo, nome, contada)

    for modulo in (comum, formatos, modulo_pagina, render):
        contar(modulo, "stringWidth", 0)
    contar(formatos, "_largura_do_caractere", 0)
    contar(PDFTextObject, "_formatText", 1)
    return contados


@pytest.mark.parametrize(("documento", "formato", "variante", "xml"), CASOS)
def test_texto_repetido_em_cada_folha_tem_limite(
    caracteres, documento, formato, variante, xml: Callable[[], bytes]
) -> None:
    """Com o dobro do texto, o dobro de caracteres percorridos: repetido inteiro em cada folha, seriam quatro vezes."""
    original = _sem_prefixo(xml())
    tags = []
    for tag in sorted({m[1] for m in REPETIDOS.finditer(original)}):
        try:
            base.gerar(documento, _com_texto(original, [tag], 1), formato=formato)
        except ErroRepresentacao:  # o impresso confere o campo (`mod`, por exemplo)
            continue
        tags.append(tag)
    assert len(tags) >= 5
    custos = []
    for palavras in (1_500, 3_000):
        caracteres.clear()
        base.gerar(documento, _com_texto(original, tags, palavras), formato=formato)
        custos.append(sum(caracteres))
    assert custos[1] <= 2.15 * custos[0], custos


def _com_texto(xml: bytes, tags: list[bytes], palavras: int) -> bytes:
    return re.sub(
        rb"<(%s)>[^<]*</\1>" % b"|".join(tags), rb"<\1>%s</\1>" % (b"nome " * palavras), xml
    )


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
    paginas = ler_paginas(base.gerar("nfe", xml, formato="danfe"))
    partes = [t for p in paginas for t in p.textos if len(t.texto) > 4 and t.texto in LONGA]
    assert "".join(t.texto for t in partes) == LONGA * xml.count(b"<xProd>")
    assert len({t.x for t in partes}) == 1
    # Sem cruzar a linha que separa as colunas.
    assert [defeitos_de_desenho(p, margem=2) for p in paginas] == [[] for _ in paginas]


# --------------------------------------------------------------------------- etiquetas


def _com_volumes(quantidade: str) -> bytes:
    xml, trocas = re.subn(rb"<qVol>[^<]*</qVol>", f"<qVol>{quantidade}</qVol>".encode(), _nfe())
    assert trocas == 1
    return xml


def _volumes(xml: bytes, **pedido: int) -> list[tuple[int, int]]:
    return [(v.indice, v.total) for v in extrair_etiquetas(xml, **pedido).volumes]


def test_quantidade_de_volumes_tem_teto() -> None:
    assert len(_volumes(_com_volumes(str(LIMITE_ETIQUETAS)))) == LIMITE_ETIQUETAS
    with pytest.raises(ErroRepresentacao, match="o pedido é de 2001 etiquetas"):
        _volumes(_com_volumes(str(LIMITE_ETIQUETAS + 1)))


@pytest.mark.parametrize(
    ("declarado", "pedido", "esperado"),
    [
        # Até o teto, `volumes` vale sobre o XML, como sempre valeu.
        ("5", {"quantidade_volumes": 3}, [(1, 3), (2, 3), (3, 3)]),
        ("2000", {"quantidade_volumes": 1}, [(1, 1)]),
        ("1", {"quantidade_volumes": 2}, [(1, 2), (2, 2)]),
        # Acima dele, é só quantas etiquetas sair: o total é o do documento.
        ("2001", {"quantidade_volumes": 1}, [(1, 2001)]),
        ("9" * 15, {"quantidade_volumes": 2}, [(1, 10**15 - 1), (2, 10**15 - 1)]),
        (
            "2001",
            {"quantidade_volumes": 2002, "volume_inicial": 2001},
            [(2001, 2002), (2002, 2002)],
        ),
        ("2001", {"quantidade_volumes": 5, "quantidade": 1}, [(1, 2001)]),
        ("2001", {"quantidade_volumes": 1, "quantidade": 5}, [(1, 2001)]),
        ("2500", {"volume_inicial": 2499}, [(2499, 2500), (2500, 2500)]),
        ("2500", {"volume_inicial": 201, "quantidade": 1}, [(201, 2500)]),
        ("2500", {"volume_inicial": 2500, "quantidade": 2000}, [(2500, 2500)]),
        ("3", {"volume_inicial": 2, "quantidade": 1}, [(2, 3)]),
    ],
)
def test_intervalo_de_etiquetas(declarado, pedido, esperado) -> None:
    assert _volumes(_com_volumes(declarado), **pedido) == esperado


def test_intervalo_atravessa_os_grupos_de_volume_com_o_peso_de_cada_um() -> None:
    grupo = "<vol><qVol>{}</qVol><esp>{}</esp><pesoB>{}.000</pesoB></vol>"
    xml = re.sub(
        rb"<vol>.*</vol>",
        (
            grupo.format(2, "CAIXA", 7) + grupo.format("x", "SACO", 8) + grupo.format(2, "FARDO", 9)
        ).encode(),
        _nfe(),
        flags=re.S,
    )
    dados = extrair_etiquetas(xml, quantidade_volumes=6, volume_inicial=2)
    assert [(v.indice, v.especie, v.peso_bruto) for v in dados.volumes] == [
        (2, "CAIXA", "7,000"),
        (3, "SACO", "8,000"),
        (4, "FARDO", "9,000"),
        (5, "FARDO", "9,000"),
        (6, "", ""),
    ]
    assert dados.ausentes == ["transp/vol/qVol ilegível ('x'): 1 etiqueta por grupo"]


def test_grupo_de_quantidade_zero_tem_uma_etiqueta_com_o_que_ele_declara() -> None:
    dados = extrair_etiquetas(_com_volumes("0"))
    declarada = extrair_etiquetas(_com_volumes("1"))
    assert [replace(v, quantidade="1") for v in dados.volumes] == declarada.volumes
    assert declarada.volumes[0].peso_bruto


def test_texto_repetido_em_cada_etiqueta_tem_limite() -> None:
    longo = "CAIXA " * 1_000
    volume = f"<vol><qVol>3</qVol><esp>{longo}</esp><marca>{longo}</marca></vol>"
    xml = re.sub(rb"<vol>.*</vol>", volume.encode(), _nfe(), flags=re.S)
    dados = extrair_etiquetas(re.sub(rb"<xNome>[^<]*", f"<xNome>{longo}".encode(), xml))
    limite = formatos.LIMITE_REPETIDO
    assert [(len(v.especie), len(v.marca)) for v in dados.volumes] == [(limite, limite)] * 3
    assert (len(dados.emitente_nome), len(dados.destinatario_nome)) == (limite, limite)


def test_volume_que_o_documento_nao_tem_e_recusado() -> None:
    with pytest.raises(ErroRepresentacao, match=r"`volume_inicial` é 4, e o documento tem 3 vol"):
        _volumes(_com_volumes("3"), volume_inicial=4)


# --------------------------------------------------------------------------- pela rota


@pytest.fixture
async def chave_api(cliente) -> dict[str, str]:
    resposta = await cliente.post("/v1/tenants", json={"slug": "formatos", "nome": "Formatos LTDA"})
    return {"X-API-Key": resposta.json()["api_key"]}


async def _pedir(cliente, chave_api, formato: str, xml: bytes, **parametros: Any):
    return await cliente.post(
        "/v1/representacoes",
        params={"formato": formato, **parametros},
        files={"arquivo": ("doc.xml", xml, "application/xml")},
        headers=chave_api,
    )


def _numeros(pdf: bytes) -> list[str]:
    return [
        t.texto
        for pagina in ler_paginas(pdf)
        for t in pagina.textos
        if t.texto.startswith("Volume ")
    ]


async def test_todas_as_etiquetas_de_um_documento_grande_saem_em_partes(cliente, chave_api) -> None:
    """O 422 diz o pedido de cada parte, e seguir o que ele diz cobre do primeiro ao último volume."""
    xml = _com_volumes("2500")
    recusa = await _pedir(cliente, chave_api, "etiquetas", xml)
    assert recusa.status_code == 422
    detalhe = recusa.json()["detail"]
    partes = re.findall(r"`volume_inicial=(\d+)&quantidade=(\d+)`", detalhe)
    assert partes == [("1", "2000"), ("2001", "500")], detalhe
    numeros = []
    for inicial, quantidade in partes:
        resposta = await _pedir(
            cliente, chave_api, "etiquetas", xml, volume_inicial=inicial, quantidade=quantidade
        )
        assert resposta.status_code == 200, resposta.text
        numeros += _numeros(resposta.content)
    assert numeros == [f"Volume {i}/2500" for i in range(1, 2501)]


async def test_as_partes_do_422_levam_o_total_que_o_pedido_informou(cliente, chave_api) -> None:
    """Nota sem `transp/vol`: o total só existe no pedido."""
    xml = re.sub(rb"<vol>.*</vol>", b"", _nfe(), flags=re.S)
    recusa = await _pedir(cliente, chave_api, "etiquetas", xml, volumes=2001)
    partes = re.findall(r"`(\S+)`", recusa.json()["detail"])
    assert partes == [
        "volumes=2001&volume_inicial=1&quantidade=2000",
        "volumes=2001&volume_inicial=2001&quantidade=1",
    ]
    parametros = dict(p.split("=") for p in partes[1].split("&"))
    ultima = await _pedir(cliente, chave_api, "etiquetas", xml, **parametros)
    assert _numeros(ultima.content) == ["Volume 2001/2001"]


@pytest.mark.parametrize("qvol", ["-1", "1.5", "9" * 16, "\u0665"])
def test_qvol_fora_do_leiaute_vira_uma_etiqueta_com_aviso(qvol) -> None:
    dados = extrair_etiquetas(_com_volumes(qvol))
    assert [(v.indice, v.total) for v in dados.volumes] == [(1, 1)]
    assert len(dados.ausentes) == 1 and "qVol ilegível" in dados.ausentes[0]


@pytest.mark.parametrize(
    ("parametros", "numeros"),
    [
        ({"volumes": 200}, [f"Volume {i}/2500" for i in range(1, 201)]),
        ({"volume_inicial": 201, "quantidade": 1}, ["Volume 201/2500"]),
    ],
    ids=["volumes, como antes", "intervalo"],
)
async def test_parte_das_etiquetas_pela_rota(cliente, chave_api, parametros, numeros) -> None:
    resposta = await _pedir(cliente, chave_api, "etiquetas", _com_volumes("2500"), **parametros)
    assert _numeros(resposta.content) == numeros


QR_CODE = re.compile(rb"<(qrCod\w*)>[^<]*</\1>")


@pytest.mark.parametrize(
    ("documento", "formato", "variante", "xml"), [c for c in CASOS if QR_CODE.search(c[3]())]
)
async def test_qr_code_que_nao_cabe_e_recusado_pela_rota(
    cliente, chave_api, documento, formato, variante, xml
) -> None:
    grande = QR_CODE.sub(rb"<\1>https://exemplo.invalido/?p=%s</\1>" % (b"x" * 5000), xml())
    resposta = await _pedir(cliente, chave_api, formato, grande)
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["detail"] == "o conteúdo do QR Code no XML não cabe num QR Code"


async def test_chave_da_nfse_que_nao_cabe_no_qr_code_e_recusada_pela_rota(
    cliente, chave_api
) -> None:
    xml = re.sub(
        rb'(<infNFSe [^>]*Id=")[^"]*',
        rb"\g<1>" + b"9" * 9000,
        XML_POR_REPRESENTACAO["nfse", "danfse"](),
    )
    resposta = await _pedir(cliente, chave_api, "danfse", xml)
    assert resposta.status_code == 422, resposta.text
    assert "longa demais para o QR Code" in resposta.json()["detail"]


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
