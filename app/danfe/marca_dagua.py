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
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from enum import StrEnum
from typing import Any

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
#: Proporção da folha A4 em pé: acima dela a área é alta e estreita (bobina), e a marca se repete.
_PROPORCAO_A4 = math.sqrt(2)
_INCLINACAO_EM_PE = 60.0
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
    folha em curso.
    """

    def __init__(self, *args: Any, **opcoes: Any) -> None:
        super().__init__(*args, **opcoes)
        self.areas_da_marca: list[Area] = []

    def showPage(self) -> None:
        situacao, simulacao = _SITUACAO.get(), _SIMULACAO.get()
        if simulacao or situacao is not SituacaoImpressa.VIGENTE:
            inicio = len(self._code)
            for area in self.areas_da_marca or _areas_da_folha(*self._pagesize):
                self._marcar_area(situacao, simulacao, area)
            # O que foi escrito por último vai para o começo do conteúdo da folha: fica por baixo de tudo.
            self._code[:] = [*self._code[inicio:], *self._code[:inicio]]
        self.areas_da_marca = []
        super().showPage()

    def _marcar_area(self, situacao: SituacaoImpressa, simulacao: bool, area: Area) -> None:
        _, _, largura, altura = area
        if situacao is SituacaoImpressa.VIGENTE:
            graus = (
                45.0 if min(largura, altura) >= _LARGURA_A4 - 1 else _inclinacao(largura, altura)
            )
            corpo = _corpo(TEXTO_DA_FAIXA, FONTE_DA_FAIXA, graus, largura, altura)
            self._marcar(TEXTO_DA_FAIXA, FONTE_DA_FAIXA, CINZA_DA_FAIXA, area, graus, corpo)
        elif simulacao:
            graus = _inclinacao(largura, altura)
            corpo = min(
                _corpo(situacao.value, FONTE, graus, largura, altura, linhas=2),
                _corpo(TEXTO_DA_FAIXA, FONTE_DA_FAIXA, graus, largura, altura, linhas=2),
            )
            desvio = _ENTRELINHA / 2 * corpo
            self._marcar(situacao.value, FONTE, CINZA_DA_SITUACAO, area, graus, corpo, desvio)
            self._marcar(
                TEXTO_DA_FAIXA, FONTE_DA_FAIXA, CINZA_DA_FAIXA, area, graus, corpo, -desvio
            )
        else:
            graus, corpo = medida(situacao.value, largura, altura)
            self._marcar(situacao.value, FONTE, CINZA_DA_SITUACAO, area, graus, corpo)

    def _marcar(
        self,
        texto: str,
        fonte: str,
        cinza: float,
        area: Area,
        graus: float,
        corpo: float,
        desvio: float = 0,
    ) -> None:
        x, y, largura, altura = area
        self.saveState()
        self.translate(x + largura / 2, y + altura / 2)
        self.rotate(graus)
        self.setFillColorCMYK(0, 0, 0, cinza)
        self.setFont(fonte, corpo)
        self.drawCentredString(0, desvio - 0.36 * corpo, texto)
        self.restoreState()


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
