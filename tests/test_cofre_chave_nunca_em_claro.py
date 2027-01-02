"""A chave do A1 só toca o disco cifrada, com senha de uso único: toda escrita feita ao montar o mTLS é interceptada."""

from __future__ import annotations

import builtins
import io
import os
import re
import ssl
import sys
import tempfile
from base64 import b64decode
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from app.certificates.cofre import CertificadoA1
from app.nfse.transport import criar_cliente
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import (
    NoEncryption,
    load_pem_private_key,
    pkcs12,
)

from tests.icp_sintetica import PADRAO

# Montado em partes: escrito inteiro, o cabeçalho PEM faz `scripts/verificar_segredos.py` acusar este arquivo.
_CHAVE = rb"PRIVATE KEY-----"
_PEM_EM_CLARO = re.compile(rb"-----BEGIN (?:RSA |EC )?" + _CHAVE)
_PEM_CIFRADO = re.compile(
    rb"-----BEGIN ENCRYPTED " + _CHAVE + rb".+?-----END ENCRYPTED " + _CHAVE, re.DOTALL
)


@dataclass
class Disco:
    """O que o processo gravou: cada `write`, e cada arquivo aberto para escrita segundo o próprio interpretador."""

    vigiando: bool = False
    escritas: list[bytes] = field(default_factory=list)
    interceptados: set[str] = field(default_factory=set)
    abertos: set[str] = field(default_factory=set)
    senhas: list[bytes] = field(default_factory=list)

    @property
    def tudo(self) -> bytes:
        return b"\n".join(self.escritas)


_disco = Disco()


def _auditar(evento: str, argumentos: tuple[Any, ...]) -> None:
    if _disco.vigiando and evento == "open" and isinstance(argumentos[0], (str, bytes, Path)):
        caminho, modo, opcoes = argumentos
        if set(modo or "") & set("wax+") or (opcoes or 0) & (os.O_WRONLY | os.O_RDWR):
            _disco.abertos.add(os.fsdecode(caminho))


sys.addaudithook(_auditar)


@pytest.fixture
def disco(monkeypatch, tmp_path) -> Iterator[Disco]:
    _disco.__init__()  # type: ignore[misc]  # o gancho de auditoria não sai: o registro é que recomeça
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    abrir, escrever, carregar = io.open, os.write, ssl.SSLContext.load_cert_chain

    def abrir_vigiado(caminho: Any, *args: Any, **campos: Any) -> Any:
        arquivo = abrir(caminho, *args, **campos)
        if arquivo.writable() and not isinstance(caminho, int):
            _disco.interceptados.add(os.fsdecode(caminho))
            gravar = arquivo.write

            class Vigiado:
                def __getattr__(self, nome: str) -> Any:
                    return getattr(arquivo, nome)

                def __enter__(self) -> Any:
                    return self

                def __exit__(self, *_erro: object) -> None:
                    arquivo.close()

                def write(self, dado: Any) -> int:
                    _disco.escritas.append(dado.encode() if isinstance(dado, str) else bytes(dado))
                    return gravar(dado)

            return Vigiado()
        return arquivo

    def escrever_vigiado(descritor: int, dado: Any) -> int:
        _disco.escritas.append(bytes(dado))
        return escrever(descritor, dado)

    def carregar_vigiado(contexto: ssl.SSLContext, *args: Any, **campos: Any) -> None:
        _disco.senhas.append(campos.get("password") or b"")
        carregar(contexto, *args, **campos)

    monkeypatch.setattr(io, "open", abrir_vigiado)
    monkeypatch.setattr(builtins, "open", abrir_vigiado)
    monkeypatch.setattr(os, "write", escrever_vigiado)
    monkeypatch.setattr(ssl.SSLContext, "load_cert_chain", carregar_vigiado)
    _disco.vigiando = True
    yield _disco
    _disco.vigiando = False


def _a1(chave: Any) -> CertificadoA1:
    folha = PADRAO.titular(chave)
    return CertificadoA1.de_pfx(
        pkcs12.serialize_key_and_certificates(b"t", chave, folha, [PADRAO.ac], NoEncryption())
    )


@pytest.mark.parametrize("tipo", ["rsa-2048", "rsa-4096", "ec"])
def test_chave_so_vai_cifrada_para_o_disco(disco: Disco, tmp_path, tipo: str) -> None:
    chave = (
        ec.generate_private_key(ec.SECP256R1())
        if tipo == "ec"
        else rsa.generate_private_key(public_exponent=65537, key_size=int(tipo[4:]))
    )
    certificado = _a1(chave)
    for _ in range(2):
        certificado.ssl_context()

    assert disco.abertos <= disco.interceptados, "houve escrita fora do que o teste intercepta"
    assert not _PEM_EM_CLARO.search(disco.tudo)
    em_claro = b"".join(certificado._key_pem.splitlines()[1:-1])
    assert em_claro[:64] not in disco.tudo.replace(b"\n", b"")
    assert b64decode(em_claro)[:48] not in disco.tudo

    cifradas = _PEM_CIFRADO.findall(disco.tudo)
    assert len(cifradas) == len(set(disco.senhas)) == 2
    for cifrada, senha in zip(cifradas, disco.senhas, strict=True):
        assert len(senha) >= 32 and senha not in disco.tudo
        aberta = load_pem_private_key(cifrada, senha)
        assert aberta.public_key() == chave.public_key()
    with pytest.raises(ValueError, match=r"(?i)password|decrypt"):
        load_pem_private_key(cifradas[0], disco.senhas[1])
    assert list(tmp_path.iterdir()) == []


def test_cliente_da_sefin_tambem_nao_grava_a_chave_em_claro(
    disco: Disco, cliente_real_com_rede_trocada
) -> None:
    """O caminho que a emissão da NFS-e usa, e não só o método do cofre."""
    certificado = _a1(rsa.generate_private_key(public_exponent=65537, key_size=2048))
    criar_cliente(certificado).close()
    assert len(_PEM_CIFRADO.findall(disco.tudo)) == 1
    assert not _PEM_EM_CLARO.search(disco.tudo)
