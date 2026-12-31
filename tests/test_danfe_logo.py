"""Logotipo do emitente: o que é aceito, o que é recusado e o que vai para o PDF."""

from __future__ import annotations

import subprocess
import sys
from io import BytesIO

import pytest
from app.danfe import base
from app.danfe.base import ErroRepresentacao
from app.danfe.logo import LIMITE_BYTES, abrir_logo, com_logo, logo_atual
from PIL import Image, PngImagePlugin

from tests.danfe_casos import logo_de_exemplo, simples


def _imagem(formato: str, modo: str = "RGB", tamanho=(40, 30), cor=None, **opcoes) -> bytes:
    buffer = BytesIO()
    Image.new(modo, tamanho, cor).save(buffer, formato, **opcoes)
    return buffer.getvalue()


@pytest.mark.parametrize("formato", ["PNG", "JPEG"])
def test_png_e_jpeg_sao_aceitos_e_reduzidos_ao_tamanho_de_impressao(formato) -> None:
    aberta = abrir_logo(logo_de_exemplo(formato, (1600, 1200)))
    assert (aberta.mode, aberta.size) == ("RGB", (600, 450))


def test_transparencia_vira_branco() -> None:
    aberta = abrir_logo(_imagem("PNG", "RGBA", cor=(10, 20, 30, 0)))
    assert aberta.getpixel((0, 0)) == (255, 255, 255)


def test_logotipo_no_limite_de_pixels_passa_e_acima_dele_nao() -> None:
    assert abrir_logo(_imagem("PNG", "1", (2000, 2000))).size == (600, 600)
    with pytest.raises(ErroRepresentacao, match="pixels"):
        abrir_logo(_imagem("PNG", "1", (2000, 2001)))


def test_o_tamanho_e_conferido_antes_de_decodificar(monkeypatch) -> None:
    grande = _imagem("PNG", "1", (3000, 3000))
    monkeypatch.setattr(Image.Image, "convert", lambda *_: pytest.fail("decodificou"))
    with pytest.raises(ErroRepresentacao, match="pixels"):
        abrir_logo(grande)


def test_arquivo_no_limite_de_bytes_passa_e_acima_dele_nao() -> None:
    valido = _imagem("PNG")
    assert abrir_logo(valido.ljust(LIMITE_BYTES, b"\0")).size == (40, 30)
    with pytest.raises(ErroRepresentacao, match="1024 KB"):
        abrir_logo(valido.ljust(LIMITE_BYTES + 1, b"\0"))


@pytest.mark.parametrize(
    "conteudo",
    [
        b"nao e imagem",
        b"%PDF-1.4",
        b"<svg xmlns='http://www.w3.org/2000/svg'/>",
        _imagem("GIF"),
        _imagem("BMP"),
        _imagem("TIFF"),
        logo_de_exemplo()[:200],
        logo_de_exemplo("JPEG")[:900],
    ],
    ids=["texto", "pdf", "svg", "gif", "bmp", "tiff", "png-cortado", "jpeg-cortado"],
)
def test_o_que_nao_e_png_ou_jpeg_inteiro_e_recusado(conteudo) -> None:
    with pytest.raises(ErroRepresentacao, match="não é uma imagem PNG ou JPEG legível"):
        abrir_logo(conteudo)


def test_imagem_que_a_biblioteca_julga_bomba_e_recusada(monkeypatch) -> None:
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    with pytest.raises(ErroRepresentacao, match="legível"):
        abrir_logo(_imagem("PNG"))


def test_metadado_do_arquivo_nao_chega_ao_pdf() -> None:
    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", "SEGREDO-NO-METADADO")
    logo = _imagem("PNG", pnginfo=info)
    assert b"SEGREDO-NO-METADADO" in logo
    pdf = base.gerar("nfe", simples(1), formato="danfe", logo=logo)
    assert b"SEGREDO-NO-METADADO" not in pdf and abrir_logo(logo).info == {}


def test_logotipo_vale_so_dentro_do_bloco() -> None:
    with com_logo(logo_de_exemplo()):
        assert logo_atual() is not None
        with com_logo(None):
            assert logo_atual() is None
    assert logo_atual() is None


def test_abrir_o_logotipo_nao_carrega_o_modulo_vulneravel_do_pillow() -> None:
    """CVE-2026-137940 é do `ImageMath`: nem abrir a imagem nem gerar o DANFE com ela o importa."""
    codigo = (
        "import sys\n"
        "from tests.danfe_casos import logo_de_exemplo, simples\n"
        "from app.danfe import base\n"
        "for formato in ('PNG', 'JPEG'):\n"
        "    base.gerar('nfe', simples(1), formato='danfe', logo=logo_de_exemplo(formato))\n"
        "print('PIL.ImageMath' in sys.modules)\n"
    )
    saida = subprocess.run(
        [sys.executable, "-c", codigo], capture_output=True, text=True, check=True, timeout=120
    )
    assert saida.stdout.strip() == "False"
