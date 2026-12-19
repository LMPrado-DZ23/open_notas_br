"""Tabela NCM oficial (Siscomex) carregada do pacote.

Dado de referência, não cálculo: o arquivo `data/ncm.json.gz` é gerado por `scripts/extrair_ncm.py` a
partir do JSON público do Portal Único do Comércio Exterior, e o JSON guarda o `sha256` do arquivo de
origem (que fica em `sources/`, fora do pacote).

Duas regras que a tabela impõe e o código respeita:

1. **Código existe ≠ código vigente.** A NCM é versionada; cada entrada traz início e fim de vigência
   (`31/12/9999` significa sem fim declarado). Validar uma operação de 2026 contra a redação de 2027 seria
   erro silencioso — por isso `existe()` aceita a data e `vigente_em()` é explícito sobre ela.
2. **Nem todo código é de 8 dígitos.** A nomenclatura tem níveis (2, 4, 6 e 8). A validação de nota exige
   o de 8; a consulta de descrição aceita qualquer nível.
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core.fiscal import hoje_em_brasilia

CAMINHO_DADOS = Path(__file__).parent / "data" / "ncm.json.gz"

#: Sentinela de "sem fim de vigência" usada pelo arquivo oficial.
SEM_FIM = "31/12/9999"


@dataclass(frozen=True, slots=True)
class Ncm:
    """Uma linha da nomenclatura."""

    codigo: str
    descricao: str
    inicio: str
    fim: str

    def vigente_em(self, quando: date) -> bool:
        momento = quando.strftime("%d/%m/%Y")
        if self.inicio and _para_data(momento) < _para_data(self.inicio):
            return False
        return not (self.fim and self.fim != SEM_FIM and _para_data(momento) > _para_data(self.fim))


def _para_data(texto: str) -> date:
    return datetime.strptime(texto, "%d/%m/%Y").date()


@lru_cache(maxsize=1)
def _tabela() -> tuple[dict[str, Any], dict[str, Ncm]]:
    if not CAMINHO_DADOS.is_file():  # pragma: no cover - arquivo versionado
        raise RuntimeError(f"tabela NCM ausente: {CAMINHO_DADOS.name}")
    dados: dict[str, Any] = json.loads(gzip.decompress(CAMINHO_DADOS.read_bytes()).decode("utf-8"))
    indice = {
        linha["codigo"]: Ncm(
            codigo=linha["codigo"],
            descricao=linha["descricao"],
            inicio=linha["inicio"],
            fim=linha["fim"],
        )
        for linha in dados["ncm"]
    }
    if not indice:  # pragma: no cover - arquivo versionado
        raise RuntimeError("tabela NCM vazia")
    return dados, indice


def metadados() -> dict[str, Any]:
    """Procedência da tabela: fonte, URL, hash do arquivo de origem e data de extração."""
    dados, _ = _tabela()
    return {chave: valor for chave, valor in dados.items() if chave != "ncm"}


def total() -> int:
    """Quantidade de códigos na tabela (inclui os níveis de 2, 4, 6 e 8 dígitos)."""
    _, indice = _tabela()
    return len(indice)


def normalizar(codigo: str | None) -> str:
    """Devolve só os dígitos. `0101.21.00`, `01012100` e ` 01012100 ` viram o mesmo código."""
    return "".join(ch for ch in (codigo or "") if (ch.isascii() and ch.isdigit()))


def buscar(codigo: str | None) -> Ncm | None:
    """Entrada da tabela, sem julgar vigência. `None` quando o código não existe."""
    _, indice = _tabela()
    return indice.get(normalizar(codigo))


def descricao(codigo: str | None) -> str | None:
    entrada = buscar(codigo)
    return entrada.descricao if entrada else None


def existe(codigo: str | None, quando: date | None = None) -> bool:
    """Se o código existe — e, com `quando`, se estava vigente naquela data."""
    entrada = buscar(codigo)
    if entrada is None:
        return False
    return entrada.vigente_em(quando or hoje_em_brasilia())


def vigente_em(codigo: str | None, quando: date) -> bool:
    """Igual a `existe(codigo, quando)`, com o argumento de data obrigatório."""
    entrada = buscar(codigo)
    return entrada is not None and entrada.vigente_em(quando)


def buscar_texto(termo: str, *, limite: int = 20) -> tuple[Ncm, ...]:
    """Busca por código ou descrição, sem acento e sem diferenciar maiúsculas.

    Ordena por relevância (`app/tax/busca.py`): código exato, prefixo, trecho do código, descrição.
    """
    from app.tax.busca import normalizar_limite, posicao_na_descricao, ranquear, sem_acento

    alvo = sem_acento(termo)
    if not alvo:
        return ()
    _, indice = _tabela()
    achados: list[tuple[int, int, str, Ncm]] = []
    for entrada in indice.values():
        posicao = ranquear(entrada.codigo, entrada.descricao, alvo)
        if posicao is not None:
            achados.append(
                (posicao, posicao_na_descricao(entrada.descricao, alvo), entrada.codigo, entrada)
            )
    achados.sort(key=lambda item: (item[0], item[1], len(item[2]), item[2]))
    return tuple(item[3] for item in achados[: normalizar_limite(limite)])
