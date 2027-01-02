"""Apoio dos testes dos impressos: um XML por representação do catálogo e a leitura do que o PDF desenha.

A medição lê o conteúdo da página (matriz, cor, retângulos e textos na ordem em que saem), não as constantes do
gerador. O leitor de CODE-128 decodifica as barras medidas com a tabela da ISO/IEC 15417, escrita aqui à parte da que
o ReportLab usa para desenhar.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cache
from io import BytesIO
from pathlib import Path

from app.certificates.cofre import CertificadoA1
from app.ctesimp.gerador import gerar_assinado as gerar_ctesimp
from app.ctesimp.schemas import CTeSimplificadoIn
from lxml import etree
from pypdf import PdfReader
from reportlab.pdfbase.pdfmetrics import stringWidth

from tests import (
    golden_documentos,
    test_bpe_dabpe,
    test_bpe_variantes_dabpe,
    test_dace,
    test_danfag,
    test_danfecom,
    test_danfgas,
    test_nf3e_danf3e,
)
from tests.ctesimp_comum import pedido as pedido_ctesimp
from tests.test_fase2_certificado import SENHA, gerar_pfx

MM = 72 / 25.4
FIXTURES = Path(__file__).with_name("fixtures")


@cache
def certificado() -> CertificadoA1:
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def _bpe() -> bytes:
    return test_bpe_dabpe._com_protocolo(test_bpe_dabpe._xml(certificado()))


def _bpe_ta() -> bytes:
    return test_bpe_variantes_dabpe._ta(certificado())


def _cte_simplificado() -> bytes:
    modelo = CTeSimplificadoIn(**pedido_ctesimp())
    return gerar_ctesimp(modelo.para_dominio(ambiente="2"), certificado())


#: Toda representação do catálogo e o XML que a exercita. `test_impressos_situacao.py` exige que o conjunto seja o de
#: `app.danfe.disponiveis()`: modelo novo só passa depois de entrar aqui.
XML_POR_REPRESENTACAO: dict[tuple[str, str], Callable[[], bytes]] = {
    ("nfe", "danfe"): golden_documentos.nfe_danfe,
    ("nfe", "danfe_simplificado"): golden_documentos.nfe_danfe,
    ("nfe", "etiquetas"): golden_documentos.nfe_danfe,
    ("nfce", "cupom"): golden_documentos.nfce_cupom,
    ("cte", "dacte"): golden_documentos.cte_dacte,
    ("cteos", "dacte_os"): golden_documentos.cteos_dacte_os,
    ("mdfe", "damdfe"): golden_documentos.mdfe_damdfe,
    ("nfse", "danfse"): (FIXTURES / "danfse_oracle.xml").read_bytes,
    ("bpe", "dabpe"): _bpe,
    ("nfcom", "danfecom"): test_danfecom._xml,
    ("nfag", "danfag"): lambda: test_danfag._xml(protocolo=True),
    ("nfgas", "danfgas"): lambda: test_danfgas._xml(protocolo=True),
    ("dce", "dace"): lambda: test_dace._xml(certificado())[1],
    ("dce", "dace_resumida"): lambda: test_dace._xml(certificado())[1],
    ("nf3e", "danf3e"): lambda: test_nf3e_danf3e._proc(certificado())[1],
}
#: Leiautes que dividem a representação com outro modelo.
VARIANTES: dict[tuple[str, str], Callable[[], bytes]] = {
    ("cte", "dacte"): _cte_simplificado,
    ("bpe", "dabpe"): _bpe_ta,
}


def chave_do_xml(xml: bytes) -> str:
    """A chave do `Id` do grupo autorizado (44 posições; 50 na NFS-e)."""
    for elemento in etree.fromstring(xml).iter():
        identificador = elemento.get("Id") or ""
        for tamanho in (50, 44):
            if len(identificador) > tamanho and identificador[-tamanho:-1].isalnum():
                chave = identificador[-tamanho:]
                if chave[:2].isdigit() and identificador[:-tamanho].isalnum():
                    return chave
    raise AssertionError("XML sem chave")


# --------------------------------------------------------------------------- leitura do PDF


@dataclass(frozen=True)
class Retangulo:
    ordem: int
    x: float
    y: float
    largura: float
    altura: float
    #: Cor de preenchimento como o PDF a escreve (`("rg", (r, g, b))`, `("k", (c, m, y, k))`); `None` só com traço.
    cor: tuple[str, tuple[float, ...]] | None
    #: Pintado em `Darken`: só escurece o que está embaixo, não encobre.
    escurece: bool = False

    @property
    def topo(self) -> float:
        return self.y + self.altura

    @property
    def direita(self) -> float:
        return self.x + self.largura


@dataclass(frozen=True)
class Texto:
    ordem: int
    x: float
    y: float
    texto: str
    fonte: str
    #: Corpo em pontos, já com a escala da matriz.
    corpo: float
    #: Seno e cosseno da inclinação.
    seno: float
    cosseno: float
    cor: tuple[str, tuple[float, ...]] | None


@dataclass(frozen=True)
class Pagina:
    largura: float
    altura: float
    retangulos: list[Retangulo]
    textos: list[Texto]
    #: Área das imagens (o QR Code), sem cor.
    imagens: list[Retangulo]
    #: Linhas traçadas, como retângulos sem altura ou sem largura.
    linhas: list[Retangulo] = field(default_factory=list)


def _vezes(a: list[float], b: list[float]) -> list[float]:
    return [
        a[0] * b[0] + a[1] * b[2],
        a[0] * b[1] + a[1] * b[3],
        a[2] * b[0] + a[3] * b[2],
        a[2] * b[1] + a[3] * b[3],
        a[4] * b[0] + a[5] * b[2] + b[4],
        a[4] * b[1] + a[5] * b[3] + b[5],
    ]


def ler_paginas(pdf: bytes) -> list[Pagina]:
    return [_ler(pagina) for pagina in PdfReader(BytesIO(pdf)).pages]


def _ler(pagina) -> Pagina:
    """Interpreta só o que o ReportLab escreve: `q Q cm re m l f S rg k g Tf Tm Td Tj Do`."""
    fontes = {
        nome: str(fonte.get_object()["/BaseFont"]).lstrip("/")
        for nome, fonte in pagina["/Resources"]["/Font"].items()
    }
    matriz, cor, escurece = [1.0, 0, 0, 1, 0, 0], None, False
    estados = pagina["/Resources"].get("/ExtGState", {})
    pilha: list[tuple[list[float], object, bool]] = []
    pendentes: list[tuple[float, float, float, float]] = []
    texto = [1.0, 0, 0, 1, 0, 0]
    fonte, corpo = "", 0.0
    retangulos: list[Retangulo] = []
    textos: list[Texto] = []
    imagens: list[Retangulo] = []
    linhas: list[Retangulo] = []
    ponta = (0.0, 0.0)
    for ordem, (operandos, operador) in enumerate(pagina.get_contents().operations):
        op = operador.decode()
        if op == "q":
            pilha.append((matriz, cor, escurece))
        elif op == "Q":
            matriz, cor, escurece = pilha.pop()
        elif op == "gs":
            modo = estados[operandos[0]].get("/BM")
            escurece = escurece if modo is None else modo == "/Darken"
        elif op == "cm":
            matriz = _vezes([float(v) for v in operandos], matriz)
        elif op in ("rg", "k", "g"):
            cor = (op, tuple(float(v) for v in operandos))
        elif op == "re":
            pendentes.append(tuple(float(v) for v in operandos))
        elif op == "m":
            ponta = _ponto(matriz, *(float(v) for v in operandos))
        elif op == "l":
            x, y = _ponto(matriz, *(float(v) for v in operandos))
            linhas.append(
                Retangulo(
                    ordem,
                    min(x, ponta[0]),
                    min(y, ponta[1]),
                    abs(x - ponta[0]),
                    abs(y - ponta[1]),
                    None,
                )
            )
            ponta = (x, y)
        elif op in ("f", "f*", "S", "s", "B", "B*", "b", "b*", "n"):
            preenche = op[0] in "fBb"
            for x, y, w, h in pendentes:
                x0, y0 = _ponto(matriz, x, y)
                x1, y1 = _ponto(matriz, x + w, y + h)
                retangulos.append(
                    Retangulo(
                        ordem,
                        min(x0, x1),
                        min(y0, y1),
                        abs(x1 - x0),
                        abs(y1 - y0),
                        cor if preenche else None,
                        escurece,
                    )
                )
            pendentes = []
        elif op == "Do":
            x0, y0 = _ponto(matriz, 0, 0)
            x1, y1 = _ponto(matriz, 1, 1)
            imagens.append(Retangulo(ordem, x0, y0, x1 - x0, y1 - y0, None))
        elif op == "BT":
            texto = [1.0, 0, 0, 1, 0, 0]
        elif op == "Tf":
            fonte, corpo = fontes[operandos[0]], float(operandos[1])
        elif op == "Tm":
            texto = [float(v) for v in operandos]
        elif op == "Td":
            texto = _vezes([1, 0, 0, 1, float(operandos[0]), float(operandos[1])], texto)
        elif op == "Tj":
            final = _vezes(texto, matriz)
            escala = (final[0] ** 2 + final[1] ** 2) ** 0.5
            bruto = operandos[0]
            escrito = getattr(bruto, "original_bytes", None) or bytes(bruto)
            textos.append(
                Texto(
                    ordem,
                    final[4],
                    final[5],
                    escrito.decode("cp1252", "replace"),
                    fonte,
                    corpo * escala,
                    final[1] / escala,
                    final[0] / escala,
                    cor,
                )
            )
    return Pagina(
        float(pagina.mediabox.width),
        float(pagina.mediabox.height),
        retangulos,
        textos,
        imagens,
        linhas,
    )


def _ponto(m: list[float], x: float, y: float) -> tuple[float, float]:
    return x * m[0] + y * m[2] + m[4], x * m[1] + y * m[3] + m[5]


# --------------------------------------------------------------------------- CODE-128

#: Larguras de barra e espaço dos símbolos 0 a 105 (ISO/IEC 15417, tabela 1). O STOP (106) é tratado à parte.
_PADROES = [
    "212222",
    "222122",
    "222221",
    "121223",
    "121322",
    "131222",
    "122213",
    "122312",
    "132212",
    "221213",
    "221312",
    "231212",
    "112232",
    "122132",
    "122231",
    "113222",
    "123122",
    "123221",
    "223211",
    "221132",
    "221231",
    "213212",
    "223112",
    "312131",
    "311222",
    "321122",
    "321221",
    "312212",
    "322112",
    "322211",
    "212123",
    "212321",
    "232121",
    "111323",
    "131123",
    "131321",
    "112313",
    "132113",
    "132311",
    "211313",
    "231113",
    "231311",
    "112133",
    "112331",
    "132131",
    "113123",
    "113321",
    "133121",
    "313121",
    "211331",
    "231131",
    "213113",
    "213311",
    "213131",
    "311123",
    "311321",
    "331121",
    "312113",
    "312311",
    "332111",
    "314111",
    "221411",
    "431111",
    "111224",
    "111422",
    "121124",
    "121421",
    "141122",
    "141221",
    "112214",
    "112412",
    "122114",
    "122411",
    "142112",
    "142211",
    "241211",
    "221114",
    "413111",
    "241112",
    "134111",
    "111242",
    "121142",
    "121241",
    "114212",
    "124112",
    "124211",
    "411212",
    "421112",
    "421211",
    "212141",
    "214121",
    "412121",
    "111143",
    "111341",
    "131141",
    "114113",
    "114311",
    "411113",
    "411311",
    "113141",
    "114131",
    "311141",
    "411131",
    "211412",
    "211214",
    "211232",
]
_VALOR = {padrao: valor for valor, padrao in enumerate(_PADROES)}
_PARADA = "2331112"
_INICIO = {103: "A", 104: "B", 105: "C"}


@dataclass(frozen=True)
class CodigoLido:
    texto: str
    #: Medidas em milímetros: das barras, da área em branco em volta e do módulo (barra mais fina).
    largura: float
    altura: float
    modulo: float
    silencio_esquerda: float
    silencio_direita: float
    caixa: tuple[float, float, float, float]


def ler_codigos_de_barras(pagina: Pagina) -> list[CodigoLido]:
    """Decodifica todo grupo de barras pretas da folha e mede a área branca desenhada por baixo dele."""
    grupos: dict[tuple[float, float], list[Retangulo]] = {}
    for r in pagina.retangulos:
        if r.cor == ("rg", (0.0, 0.0, 0.0)) and r.altura > 5 * MM:
            grupos.setdefault((round(r.y, 2), round(r.altura, 2)), []).append(r)
    lidos = []
    for barras in grupos.values():
        barras.sort(key=lambda r: r.x)
        for simbolo in _separar(barras):
            lidos.append(_ler_codigo(pagina, simbolo))
    return lidos


def _separar(barras: list[Retangulo]) -> list[list[Retangulo]]:
    """Dois códigos na mesma altura: o intervalo entre eles é maior que dez módulos."""
    simbolos = [[barras[0]]]
    modulo = min(b.largura for b in barras)
    for anterior, barra in itertools.pairwise(barras):
        if barra.x - anterior.direita > 9.5 * modulo:
            simbolos.append([])
        simbolos[-1].append(barra)
    return simbolos


def _ler_codigo(pagina: Pagina, barras: list[Retangulo]) -> CodigoLido:
    modulo = min(b.largura for b in barras)
    larguras = []
    for i, barra in enumerate(barras):
        larguras.append(barra.largura)
        if i + 1 < len(barras):
            larguras.append(barras[i + 1].x - barra.direita)
    digitos = "".join(str(round(valor / modulo)) for valor in larguras)
    inicio, fim = barras[0].x, barras[-1].direita
    fundo = max(
        (
            r
            for r in pagina.retangulos
            if r.cor == ("rg", (1.0, 1.0, 1.0))
            and r.ordem < barras[0].ordem
            and r.x <= inicio
            and r.direita >= fim
            and r.y <= barras[0].y + 0.01
            and r.topo >= barras[0].topo - 0.01
        ),
        key=lambda r: r.ordem,
    )
    return CodigoLido(
        decodificar(digitos),
        (fim - inicio) / MM,
        barras[0].altura / MM,
        modulo / MM,
        (inicio - fundo.x) / MM,
        (fundo.direita - fim) / MM,
        (fundo.x, fundo.y, fundo.direita, fundo.topo),
    )


def decodificar(digitos: str) -> str:
    """Do START ao STOP, com a conferência do dígito verificador."""
    assert digitos.endswith(_PARADA), digitos
    corpo = digitos[: -len(_PARADA)]
    assert len(corpo) % 6 == 0, digitos
    valores = [_VALOR[corpo[i : i + 6]] for i in range(0, len(corpo), 6)]
    *simbolos, dv = valores
    soma = simbolos[0] + sum(i * valor for i, valor in enumerate(simbolos[1:], start=1))
    assert soma % 103 == dv, (soma % 103, dv)
    conjunto, texto = _INICIO[simbolos[0]], ""
    for valor in simbolos[1:]:
        if conjunto == "C" and valor < 100:
            texto += f"{valor:02d}"
        elif valor in (99, 100, 101):
            conjunto = {99: "C", 100: "B", 101: "A"}[valor]
        else:
            assert valor < 96, valor
            texto += chr(valor + 32) if conjunto == "B" or valor < 64 else chr(valor - 64)
    return texto


def marcas(pagina: Pagina) -> list[Texto]:
    """Os textos inclinados da folha: só a marca d'água é."""
    return [t for t in pagina.textos if abs(t.seno) > 0.01]


# --------------------------------------------------------------------------- desenho


def caixa_do_texto(texto: Texto) -> tuple[float, float, float, float]:
    """Esquerda, base, direita e topo das letras: maiúscula com 0,68 do corpo e descendente com 0,2 (Times e Helvetica)."""
    return (
        texto.x,
        texto.y - 0.2 * texto.corpo,
        texto.x + stringWidth(texto.texto, texto.fonte, texto.corpo),
        texto.y + 0.68 * texto.corpo,
    )


def _tracos(pagina: Pagina) -> list[tuple[float, float, float, float]]:
    """Toda linha visível: as traçadas e as quatro bordas de cada retângulo só com traço."""
    tracos = [(r.x, r.y, r.direita, r.topo) for r in pagina.linhas]
    for r in pagina.retangulos:
        if r.cor is None:
            tracos += [
                (r.x, r.y, r.direita, r.y),
                (r.x, r.topo, r.direita, r.topo),
                (r.x, r.y, r.x, r.topo),
                (r.direita, r.y, r.direita, r.topo),
            ]
    return tracos


def _cruzam(a: tuple[float, ...], b: tuple[float, ...], folga: float) -> bool:
    return min(a[2], b[2]) - max(a[0], b[0]) > folga and min(a[3], b[3]) - max(a[1], b[1]) > folga


def defeitos_de_desenho(pagina: Pagina, *, margem: float) -> list[str]:
    """O que se vê errado numa folha: texto cruzando linha, outro texto ou imagem, ou fora da margem (em mm).

    Sem cruzar linha nenhuma, o texto está inteiro dentro do quadro em que começa. A marca d'água, inclinada, fica fora.
    """
    textos = [t for t in pagina.textos if t.texto.strip() and abs(t.seno) < 0.001]
    caixas = [caixa_do_texto(t) for t in textos]
    tracos = _tracos(pagina)
    barras = [
        (r.x, r.y, r.direita, r.topo) for r in pagina.retangulos if r.cor == ("rg", (0.0, 0.0, 0.0))
    ] + [(r.x, r.y, r.direita, r.topo) for r in pagina.imagens]
    borda = margem * MM - 0.01
    defeitos = []
    for texto, caixa in zip(textos, caixas, strict=True):
        if (
            caixa[0] < borda
            or caixa[1] < borda
            or caixa[2] > pagina.largura - borda
            or caixa[3] > pagina.altura - borda
        ):
            defeitos.append(f"fora da margem: {texto.texto!r}")
        for x0, y0, x1, y1 in tracos:
            # A linha tem espessura zero: cruza quando passa por dentro da caixa.
            if _cruzam(caixa, (x0 - 0.1, y0 - 0.1, x1 + 0.1, y1 + 0.1), 0.15):
                defeitos.append(f"linha sobre o texto: {texto.texto!r}")
                break
        if any(_cruzam(caixa, barra, 0.15) for barra in barras):
            defeitos.append(f"código ou imagem sobre o texto: {texto.texto!r}")
    for (um, a), (outro, b) in itertools.combinations(zip(textos, caixas, strict=True), 2):
        if _cruzam(a, b, 0.15):
            defeitos.append(f"texto sobre texto: {um.texto!r} e {outro.texto!r}")
    return defeitos


def descricao_impressa(texto: str, descricao: str) -> bool:
    """A descrição inteira, ou o começo dela em reticências, quando não cabe na célula (NT 008 do DANFSe, 2.4.5)."""
    cortadas = [linha for linha in re.findall(r"([^\n]*?)\.\.\.", texto) if linha]
    return descricao in texto or any(
        descricao[:tamanho].rstrip() in linha
        for linha in cortadas
        for tamanho in range(len(descricao), 29, -1)
    )


def pontos_da_marca(marca: Texto) -> list[tuple[float, float]]:
    """Pontos espalhados pelo retângulo inclinado que as letras da marca d'água ocupam."""
    comprimento = stringWidth(marca.texto, marca.fonte, marca.corpo)
    return [
        (
            marca.x + ao_longo * marca.cosseno - acima * marca.seno,
            marca.y + ao_longo * marca.seno + acima * marca.cosseno,
        )
        for ao_longo in (comprimento * (n + 0.5) / 200 for n in range(200))
        for acima in (marca.corpo * fracao for fracao in (0.05, 0.25, 0.45, 0.7))
    ]


def marcas_encobertas(pagina: Pagina) -> list[str]:
    """As marcas que alguma forma opaca ou imagem pintada depois delas encobre, mesmo num ponto só."""
    return [
        marca.texto
        for marca in marcas(pagina)
        if any(
            r.x <= x <= r.direita and r.y <= y <= r.topo
            for x, y in pontos_da_marca(marca)
            for r in (*(r for r in pagina.retangulos if r.cor and not r.escurece), *pagina.imagens)
            if r.ordem > marca.ordem
        )
    ]
