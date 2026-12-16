"""ZIP escrito em fluxo, sem carregar o lote na memória (ADR 0025).

O `zipfile` da biblioteca padrão escreve num destino sem `seek` (usa descritor de dados e ZIP64 quando precisa).
O destino aqui é um buffer que o processamento esvazia em partes de tamanho fixo depois de cada entrada: na memória
ficam só a entrada em curso, o resto de uma parte e os metadados das entradas (o diretório central do ZIP).
O SHA-256 e o tamanho do arquivo inteiro são calculados enquanto as partes saem.
"""

from __future__ import annotations

import hashlib
import re
import zipfile
from datetime import datetime
from typing import IO

_NAO_SEGURO = re.compile(r"[^0-9A-Za-z]+")
_TAMANHO_MAXIMO_SEGMENTO = 60


def segmento_seguro(valor: str | None, *, vazio: str) -> str:
    """Trecho de nome de arquivo só com letras e dígitos ASCII: sem `/`, `\\`, `..`, caractere de controle nem
    acento. O identificador vem do banco (chave, tipo de evento) e pode ter sido gravado por terceiro (documento
    recebido): nunca vira caminho como veio."""
    limpo = _NAO_SEGURO.sub("_", valor or "").strip("_")[:_TAMANHO_MAXIMO_SEGMENTO]
    return limpo or vazio


class FluxoZip:
    """Destino do `zipfile` que só acumula; quem processa retira as partes prontas com `retirar`."""

    def __init__(self, tamanho_parte: int, data: datetime) -> None:
        if tamanho_parte < 1:
            raise ValueError("tamanho_parte deve ser >= 1")
        self._tamanho_parte = tamanho_parte
        self._buffer = bytearray()
        self._hash = hashlib.sha256()
        self.bytes_emitidos = 0
        # Data fixa das entradas (a do corte do pedido): o mesmo conteúdo gera os mesmos bytes.
        self._data = (max(data.year, 1980), data.month, data.day, data.hour, data.minute, 0)
        self.zip = zipfile.ZipFile(
            self, mode="w", compression=zipfile.ZIP_DEFLATED, allowZip64=True
        )

    # Interface de arquivo que o `zipfile` usa. Sem `tell`/`seek`: ele cai no modo de fluxo.
    def write(self, dados: bytes) -> int:
        self._buffer += dados
        return len(dados)

    def flush(self) -> None:
        """Nada a fazer: as partes saem por `retirar`."""

    def close(self) -> None:
        """Nada a fazer: o buffer é de quem processa, e as partes já retiradas estão no banco."""

    def escrever(self, nome: str, conteudo: bytes) -> None:
        info = zipfile.ZipInfo(nome, date_time=self._data)
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = 0o644 << 16
        self.zip.writestr(info, conteudo)

    def abrir(self, nome: str) -> IO[bytes]:
        info = zipfile.ZipInfo(nome, date_time=self._data)
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = 0o644 << 16
        return self.zip.open(info, mode="w", force_zip64=True)

    def fechar(self) -> None:
        """Escreve o diretório central. Depois disto, `retirar(final=True)` devolve o fim do arquivo."""
        self.zip.close()

    def retirar(self, *, final: bool = False) -> list[bytes]:
        """Partes completas acumuladas (e o resto, se `final`), já somadas ao SHA-256 e ao tamanho."""
        partes: list[bytes] = []
        while len(self._buffer) >= self._tamanho_parte or (final and self._buffer):
            parte = bytes(self._buffer[: self._tamanho_parte])
            del self._buffer[: self._tamanho_parte]
            self._hash.update(parte)
            self.bytes_emitidos += len(parte)
            partes.append(parte)
        return partes

    @property
    def sha256(self) -> str:
        return self._hash.hexdigest()


__all__ = ["FluxoZip", "segmento_seguro"]
