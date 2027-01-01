"""Marca d'água do impresso: a situação do documento e a faixa "SEM VALOR FISCAL" da simulação.

A situação é "CANCELADA", "SUBSTITUÍDA" ou "SITUAÇÃO A CONFIRMAR". A faixa é o único aviso do documento do ambiente de
simulação do motor, que nenhum autorizador recebeu. Com as duas, saem em linhas paralelas, sem se cruzar.

NFS-e: NT 008 v1.03.01, itens 2.5.1 e 2.5.2: marca "na diagonal, impressa em formato normal, com tamanho mínimo de
cinquenta (50) pontos, fonte Arial e em cinza (K35)". Nenhum manual dos demais modelos pede marca de cancelamento; o
MOC 7.0 (Anexo II, 3.10.1) e o MOC CT-e 4.00 (Anexo II, 2.21.1) só admitem marca d'água que "não prejudique a
legibilidade dos dados impressos". Neles a mesma marca é regra do produto (`docs/DECISOES.md`).

As marcas são desenhadas **por baixo** do conteúdo, em toda folha: não cobrem campo, chave nem código. Quem desenha código de
barras ou QR Code põe antes um fundo branco com a margem de silêncio (`app.danfe.comum`).
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from reportlab.lib.colors import Color
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from notasbr.xml_util import XmlInvalido, local, namespace, parse_seguro


class SituacaoImpressa(StrEnum):
    """O que se pode provar da situação do documento na hora de imprimir. O valor é o texto da marca."""

    #: Nada gravado contra o documento: sem marca.
    VIGENTE = ""
    CANCELADA = "CANCELADA"
    SUBSTITUIDA = "SUBSTITUÍDA"
    #: Há sinal de cancelamento ou substituição sem a prova: nem cancelada, nem válida.
    A_CONFIRMAR = "SITUAÇÃO A CONFIRMAR"


#: O que o motor grava em `verAplic` na resposta dos simuladores.
APLICATIVO_SIMULADOR = "SIMULADOR-ONB"
_PORTAL_FISCAL = "http://www.portalfiscal.inf.br/"
TEXTO_DA_FAIXA = "SEM VALOR FISCAL"
#: A faixa da simulação é cinza mais claro que a situação (K35) e em negrito: aparece em preto e branco e deixa ler o
#: texto por cima.
FONTE_DA_FAIXA = "Helvetica-Bold"
CINZA_DA_FAIXA = 0.17
CINZA_DA_SITUACAO = 0.35
#: Menor lado da folha A4: nela a faixa sozinha vai a 45 graus.
_LARGURA_A4 = 210 * mm

#: Helvetica é a fonte-base do PDF com as medidas da Arial (não precisa de arquivo de fonte).
FONTE = "Helvetica"
TAMANHO_MAXIMO = 72.0
#: Folga entre a marca e a borda da área.
FOLGA = 3 * mm
#: Altura da maiúscula acentuada da Helvetica, em fração do corpo.
_ALTURA_DO_TEXTO = 0.93
#: Altura das letras da faixa que se confere contra um fundo opaco, em fração do corpo.
_ALTURA_DA_MAIUSCULA = 0.7
#: Proporção da folha A4 em pé: acima dela a área é alta e estreita (bobina), e a marca se repete.
_PROPORCAO_A4 = math.sqrt(2)
_INCLINACAO_EM_PE = 60.0
#: Deslocamentos tentados para a marca sair de um fundo opaco, do mais perto ao mais longe, de 5 em 5 mm.
_DESVIOS = sorted(
    ((i * 5 * mm, j * 5 * mm) for i in range(-8, 9) for j in range(-16, 17)),
    key=lambda desvio: (math.hypot(*desvio), desvio),
)
#: Distância entre os eixos da situação e da faixa, em fração do corpo.
_ENTRELINHA = 1.15

#: x, y, largura e altura.
Area = tuple[float, float, float, float]

_SITUACAO: ContextVar[SituacaoImpressa] = ContextVar(
    "situacao_impressa", default=SituacaoImpressa.VIGENTE
)


_SIMULACAO: ContextVar[bool] = ContextVar("representacao_de_simulacao", default=False)


@contextmanager
def marca_de_simulacao(ativa: bool) -> Iterator[None]:
    """`ativa=True` põe a faixa "SEM VALOR FISCAL" em cada folha dos PDFs gerados neste bloco.

    Só soma: `ativa=False` não tira a faixa que um bloco de fora pediu.
    """
    marca = _SIMULACAO.set(ativa or _SIMULACAO.get())
    try:
        yield
    finally:
        _SIMULACAO.reset(marca)


def em_simulacao() -> bool:
    return _SIMULACAO.get()


_previa: ContextVar[bool] = ContextVar("impresso_de_previa", default=False)


@contextmanager
def marca_de_previa(ativa: bool) -> Iterator[None]:
    """Papel de treino (`/v2/{modelo}/previa`): o impresso é o do documento vigente, com o protocolo vazio e só a faixa."""
    token = _previa.set(ativa)
    try:
        yield
    finally:
        _previa.reset(token)


def em_previa() -> bool:
    return _previa.get()


def campos_ausentes(obrigatorios: Mapping[str, object]) -> list[str]:
    """O que não foi achado no XML e vai na resposta da rota. Na prévia o protocolo não falta: não existe, e o quadro sai vazio."""
    return [
        campo
        for campo, valor in obrigatorios.items()
        if not valor and not (campo == "protocolo" and em_previa())
    ]


def xml_do_simulador(xml: bytes) -> bool:
    """Só para o XML sem registro aqui: o `verAplic` do **protocolo** é o de um simulador do motor.

    Lido pela árvore e com o namespace (`<raiz ou filho prot*>/infProt/verAplic`): o mesmo texto em campo que o cliente
    escreve não conta. Documento com `tpAmb` 1 nunca leva a faixa.
    """
    try:
        raiz = parse_seguro(xml)
    except XmlInvalido:
        return False  # o gerador recusa o mesmo XML com o motivo
    if any(
        (namespace(e.tag) or "").startswith(_PORTAL_FISCAL)
        and local(e.tag) == "tpAmb"
        and (e.text or "").strip() == "1"
        for e in raiz.iter()
    ):
        return False
    for elemento in (raiz, *raiz):
        ns = namespace(elemento.tag) or ""
        if (
            ns.startswith(_PORTAL_FISCAL)
            and local(elemento.tag).startswith("prot")
            and (elemento.findtext(f"{{{ns}}}infProt/{{{ns}}}verAplic") or "").strip()
            == APLICATIVO_SIMULADOR
        ):
            return True
    return False


@contextmanager
def com_situacao(situacao: SituacaoImpressa) -> Iterator[None]:
    """A situação que os PDFs gerados neste bloco levam."""
    marca = _SITUACAO.set(situacao)
    try:
        yield
    finally:
        _SITUACAO.reset(marca)


def _corpo(
    texto: str, fonte: str, graus: float, largura: float, altura: float, *, linhas: float = 1
) -> float:
    """O maior corpo, até `TAMANHO_MAXIMO`, em que `linhas` linhas paralelas cabem na área."""
    cosseno, seno = math.cos(math.radians(graus)), math.sin(math.radians(graus))
    comprimento = stringWidth(texto, fonte, 1)
    espessura = _ALTURA_DO_TEXTO + (linhas - 1) * _ENTRELINHA
    na_largura = (largura - 2 * FOLGA) / (comprimento * cosseno + espessura * seno)
    na_altura = (altura - 2 * FOLGA) / (comprimento * seno + espessura * cosseno)
    return min(TAMANHO_MAXIMO, na_largura, na_altura)


def _inclinacao(largura: float, altura: float) -> float:
    em_pe = altura >= largura * (_PROPORCAO_A4 - 0.01)
    return _INCLINACAO_EM_PE if em_pe else math.degrees(math.atan2(altura, largura))


def medida(texto: str, largura: float, altura: float) -> tuple[float, float]:
    """Inclinação (graus) e corpo (pontos) da marca da situação: o maior que cabe na área, até `TAMANHO_MAXIMO`."""
    graus = _inclinacao(largura, altura)
    return graus, _corpo(texto, FONTE, graus, largura, altura)


def _areas_da_folha(largura: float, altura: float) -> list[Area]:
    """A folha inteira; na bobina, faixas empilhadas, para nenhum trecho do cupom ficar sem a marca."""
    partes = max(1, int(altura / (largura * _PROPORCAO_A4)))
    faixa = altura / partes
    return [(0, indice * faixa, largura, faixa) for indice in range(partes)]


class CanvasComMarca(canvas.Canvas):
    """`Canvas` que põe no fundo de cada folha a marca da situação e a faixa da simulação em curso.

    `areas_da_marca`, quando preenchida, troca a folha inteira pelas áreas dadas (uma por etiqueta) e vale só para a
    folha em curso. `zonas_opacas` são os fundos brancos pintados por cima da folha (os do QR Code e do código de
    barras): a marca sai do caminho deles, e também só vale para a folha em curso.
    """

    def __init__(self, *args: Any, **opcoes: Any) -> None:
        super().__init__(*args, **opcoes)
        self.areas_da_marca: list[Area] = []
        self.zonas_opacas: list[Area] = []

    def fundo_cinza(self, x: float, y: float, largura: float, altura: float, cor: Color) -> None:
        """Retângulo cinza de quadro. Com marca na folha ele só escurece o que está embaixo (`Darken`): a marca continua
        inteira por dentro dele e o texto, que vem por cima, não muda."""
        self.saveState()
        if _SIMULACAO.get() or _SITUACAO.get() is not SituacaoImpressa.VIGENTE:
            self.setBlendMode("Darken")
        self.setFillColor(cor)
        self.rect(x, y, largura, altura, fill=1, stroke=0)
        self.restoreState()

    def showPage(self) -> None:
        situacao, simulacao = _SITUACAO.get(), _SIMULACAO.get()
        if simulacao or situacao is not SituacaoImpressa.VIGENTE:
            inicio = len(self._code)
            for area in self.areas_da_marca or _areas_da_folha(*self._pagesize):
                if self.zonas_opacas and not self.areas_da_marca:
                    marcas = _marcas(situacao, simulacao, area)
                    area = _desviada(area, marcas, self._pagesize, self.zonas_opacas)
                self._marcar_area(situacao, simulacao, area)
            # O que foi escrito por último vai para o começo do conteúdo da folha: fica por baixo de tudo.
            self._code[:] = [*self._code[inicio:], *self._code[:inicio]]
        self.areas_da_marca = []
        self.zonas_opacas = []
        super().showPage()

    def _marcar_area(self, situacao: SituacaoImpressa, simulacao: bool, area: Area) -> None:
        for marca in _marcas(situacao, simulacao, area):
            self._marcar(area, marca)

    def _marcar(self, area: Area, marca: _Marca) -> None:
        x, y, largura, altura = area
        self.saveState()
        self.translate(x + largura / 2, y + altura / 2)
        self.rotate(marca.graus)
        self.setFillColorCMYK(0, 0, 0, marca.cinza)
        self.setFont(marca.fonte, marca.corpo)
        self.drawCentredString(0, marca.base, marca.texto)
        self.restoreState()


@dataclass(frozen=True, slots=True)
class _Marca:
    texto: str
    fonte: str
    cinza: float
    graus: float
    corpo: float
    #: Distância do centro da área ao eixo da linha, perpendicular a ela.
    desvio: float = 0

    @property
    def base(self) -> float:
        return self.desvio - 0.36 * self.corpo


def _marcas(situacao: SituacaoImpressa, simulacao: bool, area: Area) -> list[_Marca]:
    """As linhas da marca numa área: a faixa, a situação, ou as duas em paralelo."""
    _, _, largura, altura = area
    if situacao is SituacaoImpressa.VIGENTE:
        graus = 45.0 if min(largura, altura) >= _LARGURA_A4 - 1 else _inclinacao(largura, altura)
        corpo = _corpo(TEXTO_DA_FAIXA, FONTE_DA_FAIXA, graus, largura, altura)
        return [_Marca(TEXTO_DA_FAIXA, FONTE_DA_FAIXA, CINZA_DA_FAIXA, graus, corpo)]
    if simulacao:
        graus = _inclinacao(largura, altura)
        corpo = min(
            _corpo(situacao.value, FONTE, graus, largura, altura, linhas=2),
            _corpo(TEXTO_DA_FAIXA, FONTE_DA_FAIXA, graus, largura, altura, linhas=2),
        )
        desvio = _ENTRELINHA / 2 * corpo
        return [
            _Marca(situacao.value, FONTE, CINZA_DA_SITUACAO, graus, corpo, desvio),
            _Marca(TEXTO_DA_FAIXA, FONTE_DA_FAIXA, CINZA_DA_FAIXA, graus, corpo, -desvio),
        ]
    graus, corpo = medida(situacao.value, largura, altura)
    return [_Marca(situacao.value, FONTE, CINZA_DA_SITUACAO, graus, corpo)]


def _cantos(area: Area, marca: _Marca) -> list[tuple[float, float]]:
    """Os quatro cantos do retângulo inclinado que as letras ocupam na folha."""
    x, y, largura, altura = area
    centro = (x + largura / 2, y + altura / 2)
    cosseno, seno = math.cos(math.radians(marca.graus)), math.sin(math.radians(marca.graus))
    meio = stringWidth(marca.texto, marca.fonte, marca.corpo) / 2
    return [
        (centro[0] + u * cosseno - v * seno, centro[1] + u * seno + v * cosseno)
        for u in (-meio, meio)
        for v in (marca.base, marca.base + _ALTURA_DA_MAIUSCULA * marca.corpo)
    ]


def _cruza(letras: list[tuple[float, float]], graus: float, zona: Area) -> bool:
    """Se o retângulo inclinado das letras e a zona (retângulo em pé) se sobrepõem: eixos separadores."""
    cosseno, seno = math.cos(math.radians(graus)), math.sin(math.radians(graus))
    zx, zy, zl, za = zona
    cantos = [(cx, cy) for cx in (zx, zx + zl) for cy in (zy, zy + za)]
    for ex, ey in ((1.0, 0.0), (0.0, 1.0), (cosseno, seno), (-seno, cosseno)):
        a = [px * ex + py * ey for px, py in letras]
        b = [px * ex + py * ey for px, py in cantos]
        if max(a) <= min(b) or max(b) <= min(a):
            return False
    return True


def _desviada(
    area: Area, marcas: list[_Marca], folha: tuple[float, float], zonas: list[Area]
) -> Area:
    """A área no lugar ou, se a marca passaria por baixo de um fundo opaco, deslocada o mínimo para as letras saírem
    do caminho sem deixar a folha. Sem lugar que sirva, fica onde estava."""
    x, y, largura, altura = area
    for dx, dy in _DESVIOS:
        nova = (x + dx, y + dy, largura, altura)
        cantos = [(marca, _cantos(nova, marca)) for marca in marcas]
        if not any(
            _cruza(letras, marca.graus, zona) for marca, letras in cantos for zona in zonas
        ) and all(
            0 < px < folha[0] and 0 < py < folha[1] for _, letras in cantos for px, py in letras
        ):
            return nova
    return area


__all__ = [
    "Area",
    "CanvasComMarca",
    "SituacaoImpressa",
    "com_situacao",
    "em_simulacao",
    "marca_de_simulacao",
    "medida",
    "xml_do_simulador",
]
