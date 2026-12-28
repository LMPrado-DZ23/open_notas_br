"""Paginação das representações em A4 paisagem (DACTE e DAMDFE).

Os manuais admitem mais de uma folha e exigem que cada folha repita a identificação e traga o
número de ordem e o total ("FOLHA n/N"): MOC CT-e 4.00 Anexo II, itens 2.12 e 2.21.2. O texto que não cabe numa folha
continua na seguinte, sob o mesmo cabeçalho.

O total de folhas só se sabe depois de desenhar, então o PDF é desenhado duas vezes: a primeira só
para contar, a segunda com o total já conhecido.
"""

from __future__ import annotations

from collections.abc import Callable
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from app.danfe.comum import MARGEM_QR, desenhar_qr
from app.danfe.deterministico import novo_canvas
from app.danfe.formatos import quebrar

ESCURO = colors.HexColor("#111111")
CINZA = colors.HexColor("#e6e6e6")
LINHA = colors.HexColor("#888888")
ROTULO = colors.HexColor("#555555")

FONTE = "Helvetica"
FONTE_NEGRITO = "Helvetica-Bold"
TAMANHO_ROTULO = 6
TAMANHO_VALOR = 7.2
#: Altura de uma linha de texto: 0,45 mm por ponto de corpo.
ALTURA_LINHA = TAMANHO_VALOR * (0.45 * mm)
#: Onde fica a linha de base dentro da altura da linha: acima dela cabe a maiúscula acentuada, abaixo o descendente.
LINHA_DE_BASE = 0.78
ALTURA_BARRA = 4.8 * mm
#: Folga entre o texto e a borda do quadro.
RESPIRO = 0.5 * mm
ENTRE_QUADROS = 1.6 * mm


class Folhas:
    """Cursor vertical sobre uma sequência de folhas A4 paisagem."""

    def __init__(
        self,
        pdf: canvas.Canvas,
        *,
        total: int,
        cabecalho: Callable[[Folhas], float],
        rodape: Callable[[Folhas], None],
        margem: float = 8 * mm,
        limite_inferior: float = 12 * mm,
    ) -> None:
        self.pdf = pdf
        self.largura, self.altura = landscape(A4)
        self.margem = margem
        self.util = self.largura - 2 * margem
        self.limite_inferior = limite_inferior
        self.total = total
        self.folha = 1
        self._cabecalho = cabecalho
        self._rodape = rodape
        self.y = cabecalho(self)

    def nova_folha(self) -> None:
        self._rodape(self)
        self.pdf.showPage()
        self.folha += 1
        self.y = self._cabecalho(self)

    def garantir(self, altura: float) -> None:
        """Abre nova folha se `altura` não couber abaixo do cursor."""
        if self.y - altura < self.limite_inferior:
            self.nova_folha()

    def fechar(self) -> int:
        self._rodape(self)
        self.pdf.showPage()
        self.pdf.save()
        return self.folha

    # ------------------------------------------------------------------
    def _barra_titulo(self, titulo: str) -> None:
        """Barra cinza do quadro; o cursor fica na borda de baixo dela."""
        self.pdf.setFillColor(CINZA)
        self.pdf.rect(self.margem, self.y - 4.4 * mm, self.util, ALTURA_BARRA, fill=1, stroke=0)
        self.pdf.setFillColor(ESCURO)
        self.pdf.setFont(FONTE_NEGRITO, 7)
        self.pdf.drawString(self.margem + 1.5 * mm, self.y - 3.2 * mm, titulo)
        self.y -= 4.4 * mm

    def _fechar_caixa(self, topo: float) -> None:
        self.pdf.setStrokeColor(LINHA)
        self.pdf.rect(self.margem, self.y, self.util, topo - self.y, fill=0, stroke=1)
        self.y -= ENTRE_QUADROS

    def bloco(self, titulo: str, linhas: list[tuple[str, str]], recuo: float = 30) -> None:
        """Quadro com título e pares rótulo/valor, um por linha.

        O valor que não cabe na linha quebra. O quadro de até meia folha não se divide: vai inteiro para a seguinte. O
        maior continua nela, com o título repetido.
        """
        # Quadro sem nenhum campo preenchido ainda ocupa uma linha, para a caixa não colapsar.
        x_valor, escritas = self._em_lista(linhas, recuo)
        escritas = escritas or [("", "")]
        altura = ALTURA_BARRA + 2 * RESPIRO + sum(ALTURA_LINHA for _ in escritas)
        minima = ALTURA_BARRA + 2 * RESPIRO + sum(ALTURA_LINHA for _ in escritas[:2])
        self.garantir(altura if altura <= self.altura / 2 else minima)
        self._barra_titulo(titulo)
        topo = self.y
        self.y -= RESPIRO
        for rotulo, valor in escritas:
            if self.y - ALTURA_LINHA - RESPIRO < self.limite_inferior:
                self.y -= RESPIRO
                self._fechar_caixa(topo)
                self.nova_folha()
                self._barra_titulo(f"{titulo} (continuação)")
                topo = self.y
                self.y -= RESPIRO
            self._escrever(rotulo, x_valor, valor)
        self.y -= RESPIRO
        self._fechar_caixa(topo)

    def _escrever(self, rotulo: str, x_valor: float, valor: str) -> None:
        """Uma linha de texto: a altura da maiúscula fica dentro da altura da linha, abaixo do cursor."""
        base = self.y - ALTURA_LINHA * LINHA_DE_BASE
        self.pdf.setFont(FONTE, TAMANHO_ROTULO)
        self.pdf.setFillColor(ROTULO)
        self.pdf.drawString(self.margem + 1.5 * mm, base, rotulo)
        self.pdf.setFont(FONTE_NEGRITO, TAMANHO_VALOR)
        self.pdf.setFillColor(ESCURO)
        self.pdf.drawString(x_valor, base, valor)
        self.y -= ALTURA_LINHA

    def _em_lista(
        self, linhas: list[tuple[str, str]], recuo: float
    ) -> tuple[float, list[tuple[str, str]]]:
        """Onde começam os valores, depois do maior rótulo, e as linhas escritas: a continuação do valor vai sem rótulo."""
        x_valor = self.margem + max(
            recuo * mm,
            *(stringWidth(rotulo, FONTE, TAMANHO_ROTULO) + 4 * mm for rotulo, _ in linhas),
            0,
        )
        largura = self.margem + self.util - 3 * mm - x_valor
        return x_valor, [
            (rotulo if i == 0 else "", parte)
            for rotulo, valor in linhas
            if valor
            for i, parte in enumerate(quebrar(valor, FONTE_NEGRITO, TAMANHO_VALOR, largura))
        ]

    def imagem(self, titulo: str, leitor: ImageReader, lado: float = 26 * mm) -> None:
        """Quadro com uma imagem quadrada (QR Code) de `lado`."""
        altura = lado + 2 * MARGEM_QR
        self.garantir(ALTURA_BARRA + altura)
        self._barra_titulo(titulo)
        topo = self.y
        self.y -= altura
        desenhar_qr(self.pdf, leitor, self.margem + MARGEM_QR, self.y + MARGEM_QR, lado)
        self._fechar_caixa(topo)


def duas_passadas(desenhar: Callable[[canvas.Canvas, int], int]) -> bytes:
    """Desenha uma vez para contar as folhas e outra com o total conhecido."""
    total = desenhar(novo_canvas(BytesIO(), pagesize=landscape(A4)), 1)
    buffer = BytesIO()
    desenhar(novo_canvas(buffer, pagesize=landscape(A4)), total)
    return buffer.getvalue()
