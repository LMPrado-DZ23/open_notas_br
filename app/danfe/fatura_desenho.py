"""Peças dos impressos de fatura de serviço (NFCom, NF3e, NFAg e NFGás) em A4 retrato.

Os anexos não fixam posições; dão o conteúdo de cada divisão e figuras de sugestão. Aqui ficam o fluxo das folhas, a
tabela com o título repetido, o quadro de texto e a tabela de pares. Nada é cortado: o texto quebra na largura, a
linha cresce e o que passa do fim da folha continua na seguinte, sob o mesmo cabeçalho. Nenhum fundo é preenchido,
para não encobrir a marca d'água.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from app.danfe.comum import (
    TEXTOS_CONTINGENCIA_FATURA,
    VERMELHO,
    desenhar_qr,
    fatura_em_contingencia,
    protocolo_com_data,
    qr_para_imagem,
)
from app.danfe.deterministico import novo_canvas
from app.danfe.formatos import quebrar
from app.danfe.quadros import Estilo, Folha

ESTILO = Estilo(
    altura_da_folha=297,
    margem=8,
    normal="Helvetica",
    negrito="Helvetica-Bold",
    corpo_titulo=7,
    corpo_rotulo=6,
    corpo_valor=8,
)
UTIL = 194.0
FIM = 289.0
#: Linhas de um parágrafo do cabeçalho: comporta o maior valor do leiaute; um texto hostil não toma a folha, que o
#: cabeçalho repetido deixaria sem lugar para o corpo.
LINHAS_NO_CABECALHO = 6
#: Imagem do QR Code fiscal das faturas que a figura deixa estreita: 25 mm, com 22 mm de conteúdo sem a margem.
LADO_DO_QR_FISCAL = 26.0
LADO_DO_QR_DO_PIX = 26.0


def passo(corpo: float) -> float:
    """Entrelinha, em milímetros, de um corpo em pontos."""
    return corpo * 0.43


@dataclass(frozen=True, slots=True)
class Texto:
    """Um parágrafo: os avisos saem em vermelho e negrito."""

    conteudo: str
    negrito: bool = False
    corpo: float = 8
    alinhar: str = "e"
    aviso: bool = False


@dataclass(frozen=True, slots=True)
class Coluna:
    titulo: str
    largura: float
    alinhar: str = "d"


def quebrado(texto: Texto, largura: float) -> list[str]:
    fonte = ESTILO.negrito if texto.negrito or texto.aviso else ESTILO.normal
    return quebrar(texto.conteudo, fonte, texto.corpo, (largura - 2 * ESTILO.recuo) * mm)


def protocolo_da_fatura(
    documento: str,
    tipo_emissao: str,
    protocolo: str,
    data: str,
    rotulo: str,
    *,
    corpo: float = 7,
) -> list[Texto]:
    """Protocolo com data e hora; em contingência sem ele, as duas linhas do anexo no lugar (Divisão III)."""
    if fatura_em_contingencia(documento, tipo_emissao, protocolo):
        return [Texto(linha, aviso=True) for linha in TEXTOS_CONTINGENCIA_FATURA[documento]]
    numero = protocolo_com_data(protocolo, "")
    if numero and data:
        numero = f"{numero} - {data}"
    return [Texto(f"{rotulo} {numero}", corpo=corpo)]


class Fatura:
    """Cursor vertical sobre folhas A4 retrato que repetem o cabeçalho."""

    def __init__(
        self, pdf: canvas.Canvas, cabecalho: Callable[[Fatura], None], *, total: int
    ) -> None:
        self.pdf = pdf
        self.folha = Folha(pdf, ESTILO)
        self.total = total
        self.paginas = 1
        self.y = ESTILO.margem
        self._cabecalho = cabecalho
        self._no_cabecalho = False
        self._abrir_folha()

    def _abrir_folha(self) -> None:
        self._no_cabecalho = True
        self._cabecalho(self)
        self._no_cabecalho = False

    def _partes(self, texto: Texto, largura: float) -> list[str]:
        partes = quebrado(texto, largura)
        return partes[:LINHAS_NO_CABECALHO] if self._no_cabecalho else partes

    def nova_pagina(self) -> None:
        self.pdf.showPage()
        self.paginas += 1
        self.pdf.setLineWidth(0.5)
        self.y = ESTILO.margem
        self._abrir_folha()

    def garantir(self, altura: float) -> None:
        if self.y + altura > FIM:
            self.nova_pagina()

    def linha(self, x: float, y: float, largura: float, texto: str, estilo: Texto) -> None:
        """Uma linha já quebrada, com a base em `y`."""
        ancora = {"e": x + ESTILO.recuo, "c": x + largura / 2, "d": x + largura - ESTILO.recuo}
        self.pdf.setFillColor(VERMELHO if estilo.aviso else colors.black)
        self.folha.texto(
            ancora[estilo.alinhar],
            y,
            texto,
            fonte=ESTILO.negrito if estilo.negrito or estilo.aviso else ESTILO.normal,
            corpo=estilo.corpo,
            alinhar=estilo.alinhar,
        )
        self.pdf.setFillColor(colors.black)

    def pilha(self, x: float, y: float, largura: float, textos: Sequence[Texto]) -> float:
        """Parágrafos um abaixo do outro a partir de `y`; devolve o `y` depois do último."""
        for texto in textos:
            for parte in self._partes(texto, largura):
                y += passo(texto.corpo)
                self.linha(x, y, largura, parte, texto)
        return y

    def altura_da_pilha(self, largura: float, textos: Sequence[Texto]) -> float:
        return sum(passo(t.corpo) * len(self._partes(t, largura)) for t in textos)

    def campo(self, x: float, y: float, largura: float, rotulo: str, valor: str) -> float:
        """Quadro com o rótulo em cima e o valor embaixo; devolve o `y` da base."""
        textos = [Texto(rotulo, negrito=True, corpo=6), Texto(valor)]
        altura = self.altura_da_pilha(largura, textos) + 1.8
        self.folha.caixa(x, y, largura, altura)
        self.pilha(x, y, largura, textos)
        return y + altura

    # ------------------------------------------------------------------ tabela
    def _titulos(self, colunas: Sequence[Coluna], titulo: str, x: float) -> None:
        if titulo:
            largura = sum(c.largura for c in colunas)
            self.folha.caixa(x, self.y, largura, 4.5)
            self.linha(
                x,
                self.y + 3.2,
                largura,
                titulo,
                Texto(titulo, negrito=True, corpo=ESTILO.corpo_titulo, alinhar="c"),
            )
            self.y += 4.5
        if not any(c.titulo for c in colunas):
            return
        linhas = [quebrado(Texto(c.titulo, negrito=True, corpo=6), c.largura) for c in colunas]
        altura = 2 + passo(6) * max(len(parte) for parte in linhas)
        for coluna, partes in zip(colunas, linhas, strict=True):
            self.folha.caixa(x, self.y, coluna.largura, altura)
            for indice, parte in enumerate(partes):
                self.linha(
                    x,
                    self.y + passo(6) * (indice + 1) + 0.3,
                    coluna.largura,
                    parte,
                    Texto(parte, negrito=True, corpo=6, alinhar="c"),
                )
            x += coluna.largura
        self.y += altura

    def _linha_da_tabela(
        self, colunas: Sequence[Coluna], celulas: list[list[str]], corpo: float, x: float
    ) -> None:
        altura = 1.6 + passo(corpo) * max(map(len, celulas))
        for coluna, partes in zip(colunas, celulas, strict=True):
            self.folha.caixa(x, self.y, coluna.largura, altura)
            for indice, parte in enumerate(partes):
                self.linha(
                    x,
                    self.y + passo(corpo) * (indice + 1) + 0.2,
                    coluna.largura,
                    parte,
                    Texto(parte, corpo=corpo, alinhar=coluna.alinhar),
                )
            x += coluna.largura
        self.y += altura

    def tabela(
        self,
        colunas: Sequence[Coluna],
        linhas: Sequence[Sequence[str]],
        *,
        titulo: str = "",
        corpo: float = 7,
        x: float = ESTILO.margem,
    ) -> None:
        """Tabela com o título e os nomes das colunas repetidos em cada folha; coluna sem nome não tem a linha deles."""
        self.garantir(18)
        self._titulos(colunas, titulo, x)
        for valores in linhas:
            celulas = [
                quebrado(Texto(valor, corpo=corpo), coluna.largura) or [""]
                for coluna, valor in zip(colunas, valores, strict=True)
            ]
            if self.y + 1.6 + passo(corpo) * max(map(len, celulas)) > FIM:
                self.nova_pagina()
                self._titulos(colunas, titulo, x)
            # A linha mais alta que a folha inteira continua na seguinte, sob os mesmos títulos.
            while self.y + 1.6 + passo(corpo) * max(map(len, celulas)) > FIM:
                cabem = max(1, int((FIM - self.y - 1.6) / passo(corpo)))
                self._linha_da_tabela(colunas, [p[:cabem] for p in celulas], corpo, x)
                celulas = [p[cabem:] for p in celulas]
                self.nova_pagina()
                self._titulos(colunas, titulo, x)
            self._linha_da_tabela(colunas, celulas, corpo, x)
        self.y += 1.6

    # ------------------------------------------------------------------ quadro
    def quadro(self, titulo: str, textos: Sequence[Texto], *, minimo: float = 8) -> None:
        """Quadro da largura da folha; o texto que não cabe continua na folha seguinte, com o título repetido."""
        linhas = [(parte, texto) for texto in textos for parte in quebrado(texto, UTIL)]
        posicao = 0
        while True:
            barra = 4.5 if titulo else 0.0
            self.garantir(barra + max(minimo, passo(8) * min(len(linhas), 3) + 2))
            topo = self.y
            if titulo:
                self.folha.caixa(ESTILO.margem, topo, UTIL, barra)
                self.folha.texto(
                    ESTILO.margem + UTIL / 2,
                    topo + 3.2,
                    titulo,
                    fonte=ESTILO.negrito,
                    corpo=ESTILO.corpo_titulo,
                    alinhar="c",
                )
            y = topo + barra
            # A primeira linha de cada folha sai sempre: sem isso, um cabeçalho alto demais abriria folhas sem fim.
            while posicao < len(linhas) and (
                y == topo + barra or y + passo(linhas[posicao][1].corpo) + 1.5 <= FIM
            ):
                parte, texto = linhas[posicao]
                y += passo(texto.corpo)
                self.linha(ESTILO.margem, y, UTIL, parte, texto)
                posicao += 1
            fim = max(y + 1.5, topo + barra + minimo)
            self.folha.caixa(ESTILO.margem, topo + barra, UTIL, fim - topo - barra)
            self.y = fim
            if posicao >= len(linhas):
                break
            self.nova_pagina()
        self.y += 1.6


def pagamento(f: Fatura, textos: Sequence[Texto], pix: str) -> None:
    """Os dados de cobrança. Com o endereço do Pix (`gPIX/urlQRCodePIX`), o QR Code dele, rotulado, no pé da folha: longe
    do QR Code fiscal do cabeçalho, para um não ser lido no lugar do outro."""
    imagem = qr_para_imagem(pix)
    if imagem is None:
        if textos:
            f.quadro("", textos)
        return
    recuo = LADO_DO_QR_DO_PIX + 8
    largura = UTIL - recuo
    do_pix = [Texto("PAGUE COM PIX", negrito=True, corpo=10), Texto(f"PIX: {pix}", corpo=7)]
    ao_lado = [*do_pix, *textos]
    # Os outros dados vão ao lado do código quando cabem na altura dele; senão, num quadro antes.
    if textos and f.altura_da_pilha(largura, ao_lado) + 3 > recuo:
        f.quadro("", textos)
        ao_lado = do_pix
    altura = max(f.altura_da_pilha(largura, ao_lado) + 3, recuo)
    f.garantir(altura)
    f.y = max(f.y, FIM - altura)
    f.folha.caixa(ESTILO.margem, f.y, UTIL, altura)
    desenhar_qr(
        f.pdf,
        imagem,
        (ESTILO.margem + 4) * mm,
        f.folha.y(f.y + 4 + LADO_DO_QR_DO_PIX),
        LADO_DO_QR_DO_PIX * mm,
    )
    f.pilha(ESTILO.margem + recuo, f.y + 1, largura, ao_lado)
    f.y += altura + 1.6


def desenhar(
    titulo_do_pdf: str,
    cabecalho: Callable[[Fatura], None],
    corpo: Callable[[Fatura], None],
) -> bytes:
    """Desenha duas vezes: a primeira conta as folhas, para o "FOLHA n/N" sair certo."""

    def passada(total: int) -> tuple[bytes, int]:
        buffer = BytesIO()
        pdf = novo_canvas(buffer, pagesize=A4)
        pdf.setTitle(titulo_do_pdf)
        pdf.setLineWidth(0.5)
        fatura = Fatura(pdf, cabecalho, total=total)
        corpo(fatura)
        pdf.showPage()
        pdf.save()
        return buffer.getvalue(), fatura.paginas

    return passada(passada(1)[1])[0]


__all__ = [
    "ESTILO",
    "FIM",
    "LADO_DO_QR_FISCAL",
    "UTIL",
    "Coluna",
    "Fatura",
    "Texto",
    "desenhar",
    "pagamento",
    "passo",
    "protocolo_da_fatura",
    "quebrado",
]
