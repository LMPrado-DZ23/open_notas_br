"""Peças comuns dos impressos feitos de quadros: folha, campo com rótulo, linha de campos e quadro com título.

O impresso declara os campos com a largura em milímetros; `Ajuste` quebra cada valor na largura do campo, calcula a altura
da linha e guarda o que não coube, para que saia inteiro nas observações do documento: nada é cortado em silêncio. A letra
não encolhe. Os corpos e as medidas de cada modelo ficam no `Estilo`, porque cada manual fixa os seus.

As medidas são em milímetros, a partir do canto de cima da folha; os corpos, em pontos.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from app.danfe.formatos import quebrar


@dataclass(frozen=True, slots=True)
class Estilo:
    """Letras e medidas de um modelo de impresso."""

    altura_da_folha: float
    margem: float
    normal: str
    negrito: str
    corpo_titulo: float
    corpo_rotulo: float
    corpo_valor: float
    altura_titulo: float = 4.0
    altura_campo: float = 8.0
    altura_sem_rotulo: float = 6.5
    recuo: float = 1.0
    #: Linhas de base, a partir do alto do campo: do rótulo, do valor e do valor de campo sem rótulo.
    base_titulo: float = 3.1
    base_rotulo: float = 2.3
    base_valor: float = 6.3
    base_sem_rotulo: float = 4.4
    passo_valor: float = 3.9


@dataclass(slots=True)
class Campo:
    """Um campo do modelo: o rótulo sai mesmo sem valor. `alinhar`: "e", "c" ou "d"."""

    rotulo: str
    valor: str
    largura: float
    alinhar: str = "e"
    linhas: list[str] = field(default_factory=list)


#: Uma linha de campos lado a lado e a altura dela.
Fila = tuple[list[Campo], float]
#: Título do quadro e as linhas de campos dele.
Quadro = tuple[str, list[Fila]]


class Ajuste:
    """Quebra os valores na largura dos campos e guarda em `sobras` o que não coube em `limite` linhas."""

    def __init__(self, estilo: Estilo, limite: int) -> None:
        self.estilo = estilo
        self.limite = limite
        self.sobras: list[str] = []

    def linhas(
        self,
        rotulo: str,
        valor: str,
        largura: float,
        *,
        fonte: str = "",
        corpo: float = 0.0,
        limite: int = 0,
    ) -> list[str]:
        """As linhas do valor; o que passa do limite termina em "..." e vai inteiro, com o rótulo, para `sobras`."""
        fonte = fonte or self.estilo.normal
        corpo = corpo or self.estilo.corpo_valor
        maximo = limite or self.limite
        todas = quebrar(valor, fonte, corpo, largura * mm)
        if len(todas) <= maximo:
            return todas
        self.sobras.append(f"{rotulo}: {' '.join(valor.split())}")
        ultima = todas[maximo - 1]
        while stringWidth(f"{ultima}...", fonte, corpo) > largura * mm:
            ultima = ultima[:-1]
        return [*todas[: maximo - 1], f"{ultima}..."]

    def fila(self, quadro: str, campos: list[Campo]) -> Fila:
        """A linha de campos, com a altura do valor que ocupa mais linhas."""
        estilo = self.estilo
        for campo in campos:
            # O nome com que o resto do valor continua nas observações; sem `quadro`, o rótulo basta.
            nome = f"{quadro}, {campo.rotulo}" if quadro else campo.rotulo
            campo.linhas = self.linhas(nome, campo.valor, campo.largura - 2 * estilo.recuo)
        mais = max(len(campo.linhas) for campo in campos)
        return campos, estilo.altura_campo + max(0, mais - 1) * estilo.passo_valor

    def fila_sem_rotulo(self, quadro: str, valor: str, largura: float) -> Fila:
        """Um campo só, sem rótulo próprio: o título do quadro já diz o que é."""
        estilo = self.estilo
        linhas = self.linhas(quadro, valor, largura - 2 * estilo.recuo)
        altura = estilo.altura_sem_rotulo + max(0, len(linhas) - 1) * estilo.passo_valor
        return [Campo("", valor, largura, linhas=linhas)], altura


class Folha:
    """O canvas com a origem no alto da folha, em milímetros."""

    def __init__(self, pdf: canvas.Canvas, estilo: Estilo) -> None:
        self.pdf = pdf
        self.estilo = estilo

    def y(self, y: float) -> float:
        return (self.estilo.altura_da_folha - y) * mm

    def texto(
        self,
        x: float,
        y: float,
        texto: str,
        *,
        fonte: str = "",
        corpo: float = 0.0,
        alinhar: str = "e",
    ) -> None:
        self.pdf.setFont(fonte or self.estilo.normal, corpo or self.estilo.corpo_valor)
        desenhar = {
            "e": self.pdf.drawString,
            "c": self.pdf.drawCentredString,
            "d": self.pdf.drawRightString,
        }[alinhar]
        desenhar(x * mm, self.y(y), texto)

    def caixa(self, x: float, y: float, largura: float, altura: float) -> None:
        self.pdf.rect(x * mm, self.y(y + altura), largura * mm, altura * mm)

    def campo(self, x: float, y: float, altura: float, campo: Campo) -> None:
        estilo = self.estilo
        self.caixa(x, y, campo.largura, altura)
        if campo.rotulo:
            self.texto(
                x + estilo.recuo, y + estilo.base_rotulo, campo.rotulo, corpo=estilo.corpo_rotulo
            )
        base = estilo.base_valor if campo.rotulo else estilo.base_sem_rotulo
        ancora = {
            "e": x + estilo.recuo,
            "c": x + campo.largura / 2,
            "d": x + campo.largura - estilo.recuo,
        }[campo.alinhar]
        for indice, linha in enumerate(campo.linhas):
            self.texto(ancora, y + base + indice * estilo.passo_valor, linha, alinhar=campo.alinhar)

    def fila(self, y: float, fila: Fila) -> float:
        """Desenha a linha de campos a partir da margem e devolve o `y` seguinte."""
        campos, altura = fila
        x = self.estilo.margem
        for campo in campos:
            self.campo(x, y, altura, campo)
            x += campo.largura
        return y + altura

    def titulo(self, y: float, texto: str) -> float:
        estilo = self.estilo
        self.texto(
            estilo.margem,
            y + estilo.base_titulo,
            texto,
            fonte=estilo.negrito,
            corpo=estilo.corpo_titulo,
        )
        return y + estilo.altura_titulo

    def quadro(self, y: float, quadro: Quadro) -> float:
        """Desenha o título e as linhas de campos e devolve o `y` seguinte."""
        y = self.titulo(y, quadro[0])
        for fila in quadro[1]:
            y = self.fila(y, fila)
        return y


def altura_do_quadro(estilo: Estilo, quadro: Quadro) -> float:
    return estilo.altura_titulo + sum(altura for _, altura in quadro[1])


__all__ = ["Ajuste", "Campo", "Estilo", "Fila", "Folha", "Quadro", "altura_do_quadro"]
