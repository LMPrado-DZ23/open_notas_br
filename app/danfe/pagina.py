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
from dataclasses import dataclass
from io import BytesIO
from math import ceil

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from app.danfe.comum import MARGEM_QR, desenhar_qr
from app.danfe.deterministico import novo_canvas

ESCURO = colors.HexColor("#111111")
CINZA = colors.HexColor("#e6e6e6")
LINHA = colors.HexColor("#888888")
ROTULO = colors.HexColor("#555555")

TAMANHO_ROTULO = 6
#: Altura de uma linha de texto por ponto de corpo.
ENTRELINHA_POR_PONTO = 0.45 * mm
#: Onde fica a linha de base dentro da altura da linha: acima dela cabe a maiúscula acentuada, abaixo o descendente.
LINHA_DE_BASE = 0.78
ALTURA_BARRA = 4.8 * mm
#: Folga entre o texto e a borda do quadro.
RESPIRO = 0.5 * mm
ENTRE_QUADROS = 1.6 * mm


@dataclass(frozen=True, slots=True)
class Trecho:
    """Um campo (ou a continuação dele, sem rótulo) numa linha do quadro."""

    x: float
    rotulo: str
    x_valor: float
    valor: str
    tamanho: float


Fileira = list[Trecho]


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
        """Barra cinza do quadro; o cursor fica na borda de baixo dela."""
        self.pdf.setFillColor(CINZA)
        self.pdf.rect(self.margem, self.y - 4.4 * mm, self.util, ALTURA_BARRA, fill=1, stroke=0)
        self.pdf.setFillColor(ESCURO)
        self.pdf.setFont(self.fonte_negrito, 7)
        self.pdf.drawString(self.margem + 1.5 * mm, self.y - 3.2 * mm, titulo)
        self.y -= 4.4 * mm

    def _fechar_caixa(self, topo: float) -> None:
        self.pdf.setStrokeColor(LINHA)
        self.pdf.rect(self.margem, self.y, self.util, topo - self.y, fill=0, stroke=1)
        self.y -= ENTRE_QUADROS

    def bloco(
        self,
        titulo: str,
        linhas: list[tuple[str, str]],
        recuo: float = 30,
        *,
        colunas: int = 1,
        tamanho_do_primeiro: float | None = None,
    ) -> None:
        """Quadro com título e pares rótulo/valor.

        Com `colunas`, os campos curtos dividem a linha e o comprido ocupa quantas colunas precisar. O valor que não
        cabe na linha quebra. O quadro de até meia folha não se divide: vai inteiro para a seguinte. O maior continua
        nela, com o título repetido. `tamanho_do_primeiro` é o corpo do primeiro campo, quando ele é maior.
        """
        campos = [
            (
                rotulo,
                valor,
                tamanho_do_primeiro or self.tamanho_valor if i == 0 else self.tamanho_valor,
            )
            for i, (rotulo, valor) in enumerate(linhas)
            if valor
        ]
        fileiras = (
            self._em_colunas(campos, colunas)
            if colunas > 1
            else self._em_lista(campos, recuo, [rotulo for rotulo, _ in linhas])
        )
        # Quadro sem nenhum campo preenchido ainda ocupa uma linha, para a caixa não colapsar.
        fileiras = fileiras or [[]]
        altura = ALTURA_BARRA + 2 * RESPIRO + sum(self._altura(fileira) for fileira in fileiras)
        minima = ALTURA_BARRA + 2 * RESPIRO + sum(self._altura(f) for f in fileiras[:2])
        self.garantir(altura if altura <= self.altura / 2 else minima)
        self._barra_titulo(titulo)
        topo = self.y
        self.y -= RESPIRO
        for fileira in fileiras:
            if self.y - self._altura(fileira) - RESPIRO < self.limite_inferior:
                self.y -= RESPIRO
                self._fechar_caixa(topo)
                self.nova_folha()
                self._barra_titulo(f"{titulo} (continuação)")
                topo = self.y
                self.y -= RESPIRO
            self._escrever(fileira)
        self.y -= RESPIRO
        self._fechar_caixa(topo)

    def _altura(self, fileira: Fileira) -> float:
        return max((trecho.tamanho for trecho in fileira), default=self.tamanho_valor) * (
            ENTRELINHA_POR_PONTO
        )

    def _escrever(self, fileira: Fileira) -> None:
        """Uma linha de texto: a altura da maiúscula fica dentro da altura da linha, abaixo do cursor."""
        altura = self._altura(fileira)
        base = self.y - altura * LINHA_DE_BASE
        for trecho in fileira:
            self.pdf.setFont(self.fonte, TAMANHO_ROTULO)
            self.pdf.setFillColor(ROTULO)
            self.pdf.drawString(trecho.x, base, trecho.rotulo)
            self.pdf.setFont(self.fonte_negrito, trecho.tamanho)
            self.pdf.setFillColor(ESCURO)
            self.pdf.drawString(trecho.x_valor, base, trecho.valor)
        self.y -= altura

    def _em_lista(
        self, campos: list[tuple[str, str, float]], recuo: float, rotulos: list[str]
    ) -> list[Fileira]:
        """Um campo por linha, com os valores alinhados depois do maior rótulo."""
        x = self.margem + 1.5 * mm
        x_valor = self.margem + max(
            recuo * mm, *(self._largura_do_rotulo(rotulo) + 4 * mm for rotulo in rotulos), 0
        )
        largura = self.margem + self.util - 3 * mm - x_valor
        return [
            [Trecho(x, rotulo if i == 0 else "", x_valor, parte, tamanho)]
            for rotulo, valor, tamanho in campos
            for i, parte in enumerate(simpleSplit(valor, self.fonte_negrito, tamanho, largura))
        ]

    def _em_colunas(self, campos: list[tuple[str, str, float]], colunas: int) -> list[Fileira]:
        """Campos lado a lado, na ordem dada; o que não cabe nas colunas que restam abre outra linha."""
        coluna = self.util / colunas
        fileiras: list[Fileira] = []
        ocupadas = colunas
        for rotulo, valor, tamanho in campos:
            antes = 1.5 * mm + self._largura_do_rotulo(rotulo) + 1.5 * mm
            precisa = antes + stringWidth(valor, self.fonte_negrito, tamanho) + 1.5 * mm
            largas = min(colunas, ceil(precisa / coluna))
            if ocupadas + largas > colunas:
                fileiras.append([])
                ocupadas = 0
            x = self.margem + ocupadas * coluna
            ocupadas += largas
            partes = simpleSplit(
                valor, self.fonte_negrito, tamanho, largas * coluna - antes - 1.5 * mm
            )
            for i, parte in enumerate(partes):
                if i:
                    fileiras.append([])
                fileiras[-1].append(
                    Trecho(x + 1.5 * mm, "" if i else rotulo, x + antes, parte, tamanho)
                )
        return fileiras

    def _largura_do_rotulo(self, rotulo: str) -> float:
        return stringWidth(rotulo, self.fonte, TAMANHO_ROTULO)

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
