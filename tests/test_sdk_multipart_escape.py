"""`_multipart` do SDK Python: nome de campo, nome de arquivo e tipo não quebram o corpo nem injetam cabeçalho.

RFC 7578, seção 4.2: aspas no valor do parâmetro vão como `%22` (e CR/LF como `%0D`/`%0A`, que aqui são recusados antes,
porque um nome com quebra de linha nunca é legítimo e é o caminho da injeção de cabeçalho).
"""

from __future__ import annotations

from email import message_from_bytes
from email.message import Message
from typing import Any

import pytest

from notasbr.cliente import _multipart


def _partes(corpo: bytes, tipo: str) -> list[Message]:
    cabecalho = f"Content-Type: {tipo}\r\nMIME-Version: 1.0\r\n\r\n".encode()
    mensagem = message_from_bytes(cabecalho + corpo)
    carga = mensagem.get_payload()
    assert isinstance(carga, list)
    return [p for p in carga if isinstance(p, Message)]


def test_aspas_no_nome_do_campo_e_do_arquivo_viram_percent_22() -> None:
    corpo, tipo = _multipart({'a"b': ('c".pfx', b"x", "application/x-pkcs12")})
    assert b'name="a%22b"; filename="c%22.pfx"' in corpo
    (parte,) = _partes(corpo, tipo)
    assert parte.get_param("name", header="content-disposition") == "a%22b"
    assert parte.get_filename() == "c%22.pfx"
    assert parte.get_payload(decode=True) == b"x"


def test_aspas_no_nome_nao_criam_parametro_extra() -> None:
    corpo, tipo = _multipart({'x"; filename="/etc/passwd': "v"})
    (parte,) = _partes(corpo, tipo)
    assert parte.get_filename() is None
    assert len(_partes(corpo, tipo)) == 1


@pytest.mark.parametrize("quebra", ["\r", "\n", "\r\n"])
@pytest.mark.parametrize("onde", ["campo", "arquivo", "tipo", "campo_de_arquivo"])
def test_cr_e_lf_sao_recusados_em_qualquer_cabecalho(quebra: str, onde: str) -> None:
    ruim = f"a{quebra}X-Injetado: 1"
    formulario: dict[str, Any]
    if onde == "campo":
        formulario = {ruim: "v"}
    elif onde == "campo_de_arquivo":
        formulario = {ruim: ("f.txt", b"x", "text/plain")}
    elif onde == "arquivo":
        formulario = {"a": (ruim, b"x", "text/plain")}
    else:
        formulario = {"a": ("f.txt", b"x", ruim)}
    with pytest.raises(ValueError, match="CR ou LF"):
        _multipart(formulario)


def test_nome_comum_continua_igual() -> None:
    corpo, _ = _multipart({"arquivo": ("c.pfx", b"\x00", "application/x-pkcs12")})
    assert (
        b'name="arquivo"; filename="c.pfx"\r\nContent-Type: application/x-pkcs12\r\n\r\n' in corpo
    )
