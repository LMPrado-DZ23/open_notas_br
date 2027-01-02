"""Leitura do repositório de certificados do usuário do Windows, só para este roteiro.

Só lê: o repositório "MY" do usuário abre com `CERT_STORE_READONLY_FLAG`, e o certificado escolhido é ligado a um
repositório de memória, de onde sai como PKCS#12 também em memória, com a senha que o chamador gerar. Nada vai para
disco, linha de comando ou log, e a proteção da chave não muda: se ela não pode ser exportada, a exportação falha.

Fonte das chamadas e constantes: `wincrypt.h` (CertOpenStore, CertEnumCertificatesInStore, PFXExportCertStoreEx).
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from ctypes import POINTER, byref, c_int, c_ubyte, c_uint32, c_void_p, c_wchar_p
from typing import Any, Protocol

_PROV_MEMORIA = 2
_PROV_SISTEMA = 10
_DO_USUARIO = 0x00010000
_SO_LEITURA = 0x00008000
_SO_EXISTENTE = 0x00004000
_SEMPRE_ADICIONA = 4
#: CERT_KEY_CONTEXT, CERT_KEY_PROV_INFO e CERT_NCRYPT_KEY_HANDLE: qualquer uma diz que há chave privada.
_PROPRIEDADES_DE_CHAVE = (5, 2, 78)
#: REPORT_NO_PRIVATE_KEY | REPORT_NOT_ABLE_TO_EXPORT_PRIVATE_KEY | EXPORT_PRIVATE_KEYS
_EXPORTA_COM_CHAVE = 0x1 | 0x2 | 0x4


class ChaveNaoExportavel(Exception):
    """O Windows não deixa a chave privada sair do repositório."""


class RepositorioIndisponivel(Exception):
    """Não há repositório de certificados do Windows para ler."""


class Repositorio(Protocol):
    def listar(self) -> list[bytes]:
        """O DER de cada certificado com chave privada."""

    def exportar(self, der: bytes, senha: str) -> bytes:
        """O PKCS#12, em memória, do certificado de `der`."""


class _Blob(ctypes.Structure):
    _fields_ = [("tamanho", c_uint32), ("dados", POINTER(c_ubyte))]


class _Contexto(ctypes.Structure):
    _fields_ = [
        ("codificacao", c_uint32),
        ("dados", POINTER(c_ubyte)),
        ("tamanho", c_uint32),
        ("info", c_void_p),
        ("repositorio", c_void_p),
    ]


def _crypt32() -> Any:
    if sys.platform != "win32":
        raise RepositorioIndisponivel("o certificado instalado só existe no Windows")
    dll = ctypes.WinDLL("crypt32", use_last_error=True)
    contexto = POINTER(_Contexto)
    for nome, retorno, argumentos in (
        ("CertOpenStore", c_void_p, [c_void_p, c_uint32, c_void_p, c_uint32, c_wchar_p]),
        ("CertCloseStore", c_int, [c_void_p, c_uint32]),
        ("CertEnumCertificatesInStore", contexto, [c_void_p, contexto]),
        ("CertFreeCertificateContext", c_int, [contexto]),
        (
            "CertGetCertificateContextProperty",
            c_int,
            [contexto, c_uint32, c_void_p, POINTER(c_uint32)],
        ),
        ("CertAddCertificateLinkToStore", c_int, [c_void_p, contexto, c_uint32, c_void_p]),
        ("PFXExportCertStoreEx", c_int, [c_void_p, POINTER(_Blob), c_wchar_p, c_void_p, c_uint32]),
    ):
        funcao = getattr(dll, nome)
        funcao.restype, funcao.argtypes = retorno, argumentos
    return dll


def _do_usuario(dll: Any) -> int | None:
    opcoes = _DO_USUARIO | _SO_LEITURA | _SO_EXISTENTE
    return dll.CertOpenStore(_PROV_SISTEMA, 0, None, opcoes, "MY")  # type: ignore[no-any-return]


class RepositorioDoUsuario:
    """O repositório "MY" do usuário conectado. `abrir` só muda no teste, que usa um repositório de memória."""

    def __init__(self, abrir: Callable[[Any], int | None] = _do_usuario) -> None:
        self._dll = _crypt32()
        self._abrir = abrir

    def listar(self) -> list[bytes]:
        with self._aberto(self._abrir) as repositorio:
            return [
                ctypes.string_at(contexto.contents.dados, contexto.contents.tamanho)
                for contexto in self._certificados(repositorio)
                if self._tem_chave(contexto)
            ]

    def exportar(self, der: bytes, senha: str) -> bytes:
        with self._aberto(self._abrir) as origem, self._aberto(self._memoria) as destino:
            for contexto in self._certificados(origem):
                bruto = ctypes.string_at(contexto.contents.dados, contexto.contents.tamanho)
                if bruto == der and self._tem_chave(contexto):
                    if not self._dll.CertAddCertificateLinkToStore(
                        destino, contexto, _SEMPRE_ADICIONA, None
                    ):
                        raise RepositorioIndisponivel("o Windows não separou o certificado")
                    return self._pkcs12(destino, senha)
        raise RepositorioIndisponivel("o certificado escolhido não está mais no repositório")

    def _pkcs12(self, repositorio: int, senha: str) -> bytes:
        blob = _Blob(0, None)
        exportar = self._dll.PFXExportCertStoreEx
        if not exportar(repositorio, byref(blob), senha, None, _EXPORTA_COM_CHAVE):
            raise ChaveNaoExportavel(f"código {ctypes.get_last_error() & 0xFFFFFFFF:#010x}")
        area = (c_ubyte * blob.tamanho)()
        blob.dados = ctypes.cast(area, POINTER(c_ubyte))
        try:
            if not exportar(repositorio, byref(blob), senha, None, _EXPORTA_COM_CHAVE):
                raise ChaveNaoExportavel(f"código {ctypes.get_last_error() & 0xFFFFFFFF:#010x}")
            return bytes(area[: blob.tamanho])
        finally:
            ctypes.memset(area, 0, ctypes.sizeof(area))

    def _tem_chave(self, contexto: Any) -> bool:
        return any(
            self._dll.CertGetCertificateContextProperty(
                contexto, propriedade, None, byref(c_uint32())
            )
            for propriedade in _PROPRIEDADES_DE_CHAVE
        )

    def _certificados(self, repositorio: int) -> Iterator[Any]:
        """Cada chamada libera o contexto anterior; quem para no meio libera o último no `finally`."""
        contexto = None
        try:
            while contexto := self._dll.CertEnumCertificatesInStore(repositorio, contexto):
                yield contexto
        finally:
            if contexto:
                self._dll.CertFreeCertificateContext(contexto)

    @staticmethod
    def _memoria(dll: Any) -> int | None:
        return dll.CertOpenStore(_PROV_MEMORIA, 0, None, 0, None)  # type: ignore[no-any-return]

    @contextmanager
    def _aberto(self, abrir: Callable[[Any], int | None]) -> Iterator[int]:
        repositorio = abrir(self._dll)
        if not repositorio:
            raise RepositorioIndisponivel("o Windows não abriu o repositório de certificados")
        try:
            yield repositorio
        finally:
            self._dll.CertCloseStore(repositorio, 0)


__all__ = [
    "ChaveNaoExportavel",
    "Repositorio",
    "RepositorioDoUsuario",
    "RepositorioIndisponivel",
]
