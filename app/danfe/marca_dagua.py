"""Marca d'água da situação do documento no impresso: "CANCELADA", "SUBSTITUÍDA" ou "SITUAÇÃO A CONFIRMAR".

NFS-e: NT 008 v1.03.01, itens 2.5.1 e 2.5.2: marca "na diagonal, impressa em formato normal, com tamanho mínimo de
cinquenta (50) pontos, fonte Arial e em cinza (K35)". Nenhum manual dos demais modelos pede marca de cancelamento; o
MOC 7.0 (Anexo II, 3.10.1) e o MOC CT-e 4.00 (Anexo II, 2.21.1) só admitem marca d'água que "não prejudique a
legibilidade dos dados impressos". Neles a mesma marca é regra do produto (`docs/DECISOES.md`).

A marca é desenhada **por baixo** do conteúdo, em toda folha: não cobre campo, chave nem código. Quem desenha código de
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


class SituacaoImpressa(StrEnum):
    """O que se pode provar da situação do documento na hora de imprimir. O valor é o texto da marca."""

    #: Nada gravado contra o documento: sem marca.
    VIGENTE = ""
    CANCELADA = "CANCELADA"
    SUBSTITUIDA = "SUBSTITUÍDA"
    #: Há sinal de cancelamento ou substituição sem a prova: nem cancelada, nem válida.
    A_CONFIRMAR = "SITUAÇÃO A CONFIRMAR"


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

#: x, y, largura e altura.
Area = tuple[float, float, float, float]

_SITUACAO: ContextVar[SituacaoImpressa] = ContextVar(
    "situacao_impressa", default=SituacaoImpressa.VIGENTE
)


@contextmanager
def com_situacao(situacao: SituacaoImpressa) -> Iterator[None]:
    """A situação que os PDFs gerados neste bloco levam."""
    marca = _SITUACAO.set(situacao)
    try:
        yield
    finally:
        _SITUACAO.reset(marca)


def medida(texto: str, largura: float, altura: float) -> tuple[float, float]:
    """Inclinação (graus) e corpo (pontos) da marca: o maior que cabe na área, até `TAMANHO_MAXIMO`."""
    em_pe = altura >= largura * (_PROPORCAO_A4 - 0.01)
    graus = _INCLINACAO_EM_PE if em_pe else math.degrees(math.atan2(altura, largura))
    cosseno, seno = math.cos(math.radians(graus)), math.sin(math.radians(graus))
    comprimento = stringWidth(texto, FONTE, 1)
    na_largura = (largura - 2 * FOLGA) / (comprimento * cosseno + _ALTURA_DO_TEXTO * seno)
    na_altura = (altura - 2 * FOLGA) / (comprimento * seno + _ALTURA_DO_TEXTO * cosseno)
    return graus, min(TAMANHO_MAXIMO, na_largura, na_altura)


def _areas_da_folha(largura: float, altura: float) -> list[Area]:
    """A folha inteira; na bobina, faixas empilhadas, para nenhum trecho do cupom ficar sem a marca."""
    partes = max(1, int(altura / (largura * _PROPORCAO_A4)))
    faixa = altura / partes
    return [(0, indice * faixa, largura, faixa) for indice in range(partes)]


class CanvasComMarca(canvas.Canvas):
    """`Canvas` que põe a marca da situação em curso no fundo de cada folha.

    `areas_da_marca`, quando preenchida, troca a folha inteira pelas áreas dadas (uma por etiqueta) e vale só para a
    folha em curso.
    """

    def __init__(self, *args: Any, **opcoes: Any) -> None:
        super().__init__(*args, **opcoes)
        self.areas_da_marca: list[Area] = []

    def showPage(self) -> None:
        situacao = _SITUACAO.get()
        if situacao is not SituacaoImpressa.VIGENTE:
            inicio = len(self._code)
            for area in self.areas_da_marca or _areas_da_folha(*self._pagesize):
                self._marcar(situacao.value, area)
            # O que foi escrito por último vai para o começo do conteúdo da folha: fica por baixo de tudo.
            self._code[:] = [*self._code[inicio:], *self._code[:inicio]]
        self.areas_da_marca = []
        super().showPage()

    def _marcar(self, texto: str, area: Area) -> None:
        x, y, largura, altura = area
        graus, corpo = medida(texto, largura, altura)
        self.saveState()
        self.translate(x + largura / 2, y + altura / 2)
        self.rotate(graus)
        self.setFillColorCMYK(0, 0, 0, 0.35)
        self.setFont(FONTE, corpo)
        self.drawCentredString(0, -0.36 * corpo, texto)
        self.restoreState()


__all__ = ["Area", "CanvasComMarca", "SituacaoImpressa", "com_situacao", "medida"]
