"""Paginação das representações em A4 paisagem (DANFE, DACTE e DAMDFE).

Os manuais admitem mais de uma folha e exigem que cada folha repita a identificação e traga o
número de ordem e o total ("FOLHA n/N"): MOC 7.0 Anexo II itens 3.5 e 3.10.2, MOC CT-e 4.00 Anexo II
item 2.12. Em vez de cortar o conteúdo que não cabe (o que fazia item e chave sumirem do impresso),
o texto que não cabe numa folha continua na seguinte, sob o mesmo cabeçalho.

O total de folhas só se sabe depois de desenhar, então o PDF é desenhado duas vezes: a primeira só
para contar, a segunda com o total já conhecido.
"""

from __future__ import annotations

from collections.abc import Callable
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from app.danfe.deterministico import novo_canvas

ESCURO = colors.HexColor("#111111")
CINZA = colors.HexColor("#e6e6e6")
LINHA = colors.HexColor("#888888")
ROTULO = colors.HexColor("#555555")

TAMANHO_ROTULO = 6
#: Altura de uma linha de texto: meio milímetro por ponto de corpo (7,2 pt dão os 3,6 mm de sempre).
ENTRELINHA_POR_PONTO = 0.5 * mm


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
        fonte: str = "Helvetica",
        fonte_negrito: str = "Helvetica-Bold",
        tamanho_valor: float = 7.2,
    ) -> None:
        self.pdf = pdf
        self.fonte = fonte
        self.fonte_negrito = fonte_negrito
        self.tamanho_valor = tamanho_valor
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
        self.pdf.setFillColor(CINZA)
        self.pdf.rect(self.margem, self.y - 4.4 * mm, self.util, 4.8 * mm, fill=1, stroke=0)
        self.pdf.setFillColor(ESCURO)
        self.pdf.setFont(self.fonte_negrito, 7)
        self.pdf.drawString(self.margem + 1.5 * mm, self.y - 3.2 * mm, titulo)
        self.y -= 6 * mm

    def _caixa(self, topo: float) -> None:
        self.pdf.setStrokeColor(LINHA)
        base = self.y + 1.2 * mm
        self.pdf.rect(self.margem, base, self.util, topo - base, fill=0, stroke=1)

    def bloco(
        self,
        titulo: str,
        linhas: list[tuple[str, str]],
        recuo: float = 30,
        tamanho_valor: float | None = None,
    ) -> None:
        """Quadro com título e pares rótulo/valor; o valor longo quebra de linha, e o quadro que não
        cabe na folha continua na seguinte com o título repetido."""
        tamanho = tamanho_valor or self.tamanho_valor
        altura_linha = tamanho * ENTRELINHA_POR_PONTO
        # O valor começa depois do maior rótulo: rótulo comprido não pode encostar no valor.
        recuo = max(
            [
                recuo,
                *(stringWidth(rotulo, self.fonte, TAMANHO_ROTULO) / mm + 4 for rotulo, _ in linhas),
            ]
        )
        largura_valor = self.util - (recuo + 3) * mm
        preparadas = [
            (rotulo, simpleSplit(valor, self.fonte_negrito, tamanho, largura_valor))
            for rotulo, valor in linhas
            if valor
        ]
        self.garantir(6 * mm + 2 * altura_linha)
        self._barra_titulo(titulo)
        topo = self.y + 2 * mm
        for rotulo, partes in preparadas:
            for indice, parte in enumerate(partes):
                if self.y - altura_linha < self.limite_inferior:
                    self.y -= altura_linha
                    self._caixa(topo)
                    self.nova_folha()
                    self._barra_titulo(f"{titulo} (continuação)")
                    topo = self.y + 2 * mm
                if indice == 0:
                    self.pdf.setFont(self.fonte, TAMANHO_ROTULO)
                    self.pdf.setFillColor(ROTULO)
                    self.pdf.drawString(self.margem + 1.5 * mm, self.y, rotulo)
                self.pdf.setFont(self.fonte_negrito, tamanho)
                self.pdf.setFillColor(ESCURO)
                self.pdf.drawString(self.margem + recuo * mm, self.y, parte)
                self.y -= altura_linha
        # Quadro sem nenhum campo preenchido ainda ocupa uma linha, para a caixa não colapsar.
        self.y = min(self.y, topo - 2 * mm - altura_linha)
        self._caixa(topo)
        self.y -= 3 * mm

    def imagem(self, titulo: str, leitor, lado: float = 26 * mm) -> None:
        """Quadro com uma imagem quadrada (QR Code) de `lado`."""
        self.garantir(6 * mm + lado + 3 * mm)
        self._barra_titulo(titulo)
        topo = self.y + 2 * mm
        self.pdf.drawImage(
            leitor,
            self.margem + 2 * mm,
            self.y - lado + 2 * mm,
            width=lado,
            height=lado,
            mask="auto",
        )
        self.y -= lado + 1 * mm
        self._caixa(topo)
        self.y -= 3 * mm


def duas_passadas(desenhar: Callable[[canvas.Canvas, int], int]) -> bytes:
    """Desenha uma vez para contar as folhas e outra com o total conhecido."""
    total = desenhar(novo_canvas(BytesIO(), pagesize=landscape(A4)), 1)
    buffer = BytesIO()
    desenhar(novo_canvas(buffer, pagesize=landscape(A4)), total)
    return buffer.getvalue()
