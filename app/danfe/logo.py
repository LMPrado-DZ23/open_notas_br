"""Logotipo do emitente no impresso: a imagem recebida é conferida, decodificada e regravada antes de entrar no PDF.

O MOC 7.0 (Anexo II, item 3.1.3) deixa o quadro do emitente ter logotipo "desde que sua inclusão não prejudique a exibição
das informações obrigatórias". A imagem vem de fora: só PNG e JPEG, com teto de bytes e de pixels lido antes de decodificar,
e o que vai para o PDF é uma cópia feita aqui, sem metadado nem trecho do arquivo original. Roda com os geradores, no
processo filho de `app.danfe.fora_do_laco`.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from io import BytesIO

from PIL import Image
from reportlab.lib.utils import ImageReader

from app.danfe.base import ErroRepresentacao

FORMATOS = ("PNG", "JPEG")
LIMITE_BYTES = 1024 * 1024
LIMITE_PIXELS = 4_000_000
#: O quadro tem cerca de 2 cm: acima disto a imagem só engorda o PDF.
LADO_IMPRESSO = 600

_LOGO: ContextVar[Image.Image | None] = ContextVar("logo_do_emitente", default=None)


def abrir_logo(conteudo: bytes) -> Image.Image:
    """Cópia da imagem em RGB sobre branco, reduzida ao tamanho de impressão. Recusa o que não for PNG ou JPEG inteiro."""
    if len(conteudo) > LIMITE_BYTES:
        raise ErroRepresentacao(f"o logotipo passa de {LIMITE_BYTES // 1024} KB")
    try:
        with Image.open(BytesIO(conteudo), formats=FORMATOS) as original:
            if original.width * original.height > LIMITE_PIXELS:
                raise ErroRepresentacao(f"o logotipo passa de {LIMITE_PIXELS:,} pixels")
            colorida = original.convert("RGBA")
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raise ErroRepresentacao("o logotipo não é uma imagem PNG ou JPEG legível") from exc
    fundo = Image.new("RGB", colorida.size, "white")
    fundo.paste(colorida, mask=colorida.getchannel("A"))
    fundo.thumbnail((LADO_IMPRESSO, LADO_IMPRESSO))
    return fundo


@contextmanager
def com_logo(conteudo: bytes | None) -> Iterator[None]:
    """O logotipo que os impressos gerados neste bloco levam no quadro do emitente."""
    marca = _LOGO.set(abrir_logo(conteudo) if conteudo else None)
    try:
        yield
    finally:
        _LOGO.reset(marca)


def logo_atual() -> ImageReader | None:
    imagem = _LOGO.get()
    return ImageReader(imagem) if imagem else None


__all__ = ["abrir_logo", "com_logo", "logo_atual"]
