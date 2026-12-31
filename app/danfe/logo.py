"""Logotipo do emitente no impresso: a imagem recebida é conferida, decodificada e regravada antes de entrar no PDF.

O MOC 7.0 (Anexo II, item 3.1.3) deixa o quadro do emitente ter logotipo "desde que sua inclusão não prejudique a exibição
das informações obrigatórias". A imagem vem de fora: só PNG e JPEG, com teto de bytes e de pixels lido antes de decodificar,
e o que vai para o PDF é uma cópia feita aqui, sem metadado nem trecho do arquivo original. Roda com os geradores, no
processo filho de `app.danfe.fora_do_laco`.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from io import BytesIO

from PIL import Image, ImageOps
from reportlab.lib.utils import ImageReader

from app.danfe.base import ErroRepresentacao

#: Formato aceito e os primeiros bytes de um arquivo dele: o nome e a extensão que o cliente deu não contam.
ASSINATURAS = {"PNG": b"\x89PNG\r\n\x1a\n", "JPEG": b"\xff\xd8\xff"}
LIMITE_BYTES = 1024 * 1024
LIMITE_PIXELS = 4_000_000
#: Varreduras de um JPEG. Cada uma percorre a imagem inteira e uma vazia ocupa poucos bytes: sem teto, 1 MB prende o
#: decodificador por minutos. O progressivo do libjpeg usa 6 (cinza), 10 (cor) ou 18 (CMYK).
LIMITE_VARREDURAS = 32
#: O próximo marcador: `FF` seguido do código. `FF 00` é dado, `FF D0` a `FF D7` são reinícios e `FF FF` é enchimento.
_MARCADOR = re.compile(rb"\xff[^\x00\xd0-\xd7\xff]")
#: O quadro tem cerca de 2 cm: acima disto a imagem só engorda o PDF.
LADO_IMPRESSO = 600

logger = logging.getLogger(__name__)

_LOGO: ContextVar[Image.Image | None] = ContextVar("logo_do_emitente", default=None)


class MotivoRecusa(StrEnum):
    FORMATO = "formato"
    TAMANHO = "tamanho"
    PIXELS = "pixels"
    ILEGIVEL = "ilegivel"


class LogoRecusada(ErroRepresentacao):
    def __init__(self, motivo: MotivoRecusa, mensagem: str) -> None:
        super().__init__(mensagem)
        self.motivo = motivo


@dataclass(frozen=True, slots=True)
class LogoRegravada:
    """O que se guarda de um logotipo recebido: a cópia feita aqui e o que o arquivo original era."""

    imagem: bytes
    formato: str
    largura: int
    altura: int


_ILEGIVEL = "o logotipo não é uma imagem PNG ou JPEG legível"


def _em_rgba(imagem: Image.Image) -> Image.Image:
    # PNG cinza de 16 bits: o `convert` corta em 255 (quase tudo vira branco) em vez de reduzir a escala.
    if imagem.mode.startswith("I"):
        imagem = imagem.convert("I").point(lambda valor: valor * (1 / 256)).convert("L")
    return imagem.convert("RGBA")


def _varreduras(jpeg: bytes) -> int:
    """Varreduras (`SOS`) que o decodificador vai percorrer, lidas segmento a segmento até o fim da primeira imagem.

    O conteúdo de cada segmento é pulado pelo tamanho dele (a miniatura do EXIF não conta), e o que houver entre
    segmentos, como os dados comprimidos, é atravessado até o marcador seguinte, como o libjpeg faz.
    """
    total, posicao = 0, 2
    while total <= LIMITE_VARREDURAS and (marcador := _MARCADOR.search(jpeg, posicao)):
        codigo, posicao = jpeg[marcador.end() - 1], marcador.end()
        if codigo == 0xD9:  # fim da imagem
            break
        # Os demais marcadores têm segmento, com o tamanho nos dois primeiros bytes.
        if codigo not in (0x01, 0xD8):
            total += codigo == 0xDA
            posicao += max(int.from_bytes(jpeg[posicao : posicao + 2]), 2)
    return total


def _decodificar(conteudo: bytes) -> tuple[str, tuple[int, int], Image.Image]:
    if len(conteudo) > LIMITE_BYTES:
        raise LogoRecusada(MotivoRecusa.TAMANHO, f"o logotipo passa de {LIMITE_BYTES // 1024} KB")
    formato = next((f for f, inicio in ASSINATURAS.items() if conteudo.startswith(inicio)), None)
    if formato is None:
        raise LogoRecusada(MotivoRecusa.FORMATO, _ILEGIVEL)
    if formato == "JPEG" and _varreduras(conteudo) > LIMITE_VARREDURAS:
        raise LogoRecusada(
            MotivoRecusa.ILEGIVEL, f"o JPEG tem mais de {LIMITE_VARREDURAS} varreduras"
        )
    try:
        with Image.open(BytesIO(conteudo), formats=tuple(ASSINATURAS)) as original:
            medidas = original.size
            if original.width * original.height > LIMITE_PIXELS:
                raise LogoRecusada(
                    MotivoRecusa.PIXELS, f"o logotipo passa de {LIMITE_PIXELS:,} pixels"
                )
            colorida = _em_rgba(ImageOps.exif_transpose(original))
    except LogoRecusada:
        raise
    except Image.DecompressionBombError as exc:
        raise LogoRecusada(MotivoRecusa.PIXELS, f"{_ILEGIVEL}: pixels demais") from exc
    except Exception as exc:  # arquivo de fora: qualquer falha do decodificador é recusa
        raise LogoRecusada(MotivoRecusa.ILEGIVEL, _ILEGIVEL) from exc
    fundo = Image.new("RGB", colorida.size, "white")
    fundo.paste(colorida, mask=colorida.getchannel("A"))
    fundo.thumbnail((LADO_IMPRESSO, LADO_IMPRESSO))
    return formato, medidas, fundo


def abrir_logo(conteudo: bytes) -> Image.Image:
    """Cópia da imagem em RGB sobre branco, reduzida ao tamanho de impressão. Recusa o que não for PNG ou JPEG inteiro."""
    return _decodificar(conteudo)[2]


def regravar_logo(conteudo: bytes) -> LogoRegravada:
    """A cópia de `abrir_logo` em PNG; a que passaria do teto de bytes (foto ou ruído) sai em JPEG, para reabrir."""
    formato, (largura, altura), imagem = _decodificar(conteudo)
    saida = BytesIO()
    imagem.save(saida, "PNG")
    if saida.tell() > LIMITE_BYTES:
        saida = BytesIO()
        imagem.save(saida, "JPEG", quality=90)
    return LogoRegravada(saida.getvalue(), formato, largura, altura)


@contextmanager
def com_logo(conteudo: bytes | None) -> Iterator[None]:
    """O logotipo que os impressos gerados neste bloco levam no quadro do emitente.

    Logotipo que não abre não impede o impresso: ele sai sem, com o motivo no log.
    """
    imagem = None
    if conteudo:
        try:
            imagem = abrir_logo(conteudo)
        except Exception as exc:
            logger.warning("logo_do_emitente_ilegivel: %s", type(exc).__name__)
    marca = _LOGO.set(imagem)
    try:
        yield
    finally:
        _LOGO.reset(marca)


def logo_atual() -> ImageReader | None:
    imagem = _LOGO.get()
    return ImageReader(imagem) if imagem else None


__all__ = [
    "LIMITE_BYTES",
    "LIMITE_VARREDURAS",
    "LogoRecusada",
    "LogoRegravada",
    "MotivoRecusa",
    "abrir_logo",
    "com_logo",
    "logo_atual",
    "regravar_logo",
]
