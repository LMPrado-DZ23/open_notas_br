"""Credenciamento por UF: o passo a passo que o onboarding mostra ao cliente.

O procedimento **muda por UF** e não existe regra única nacional. Então o dado tem estado explícito:

- `CONFERIDO`: roteiro lido nas páginas oficiais da UF, com URLs registradas no próprio arquivo;
- `A_CONFIRMAR`: mostramos o passo genérico e dizemos que é genérico. Fingir que sabemos seria pior que
  admitir — o cliente executaria o passo errado e culparia a plataforma.

Cada documento tem pré-requisitos e passos separados porque a ordem importa: CSC de NFC-e só existe depois do
credenciamento de NF-e, e CT-e exige CNAE de transporte no cadastro estadual.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Final

RAIZ = Path(__file__).resolve().parent.parent.parent
ARQUIVO: Final = RAIZ / "data" / "ufs-credenciamento.json"
DOCUMENTOS: Final = ("55", "65", "57", "58")


class UfSemRoteiro(ValueError):
    """UF fora das 27 ou documento não aplicável."""


@dataclass(frozen=True, slots=True)
class Passo:
    titulo: str
    detalhe: str | None = None


@dataclass(frozen=True, slots=True)
class RoteiroUf:
    uf: str
    status: str
    credenciamento: str | None
    homologacao_separada: bool | None
    onde_gerar_csc: str | None
    exige_cadastro_software: bool | None
    passos: tuple[Passo, ...]
    observacoes: tuple[str, ...] = ()

    @property
    def conferido(self) -> bool:
        """`False` quando o roteiro é genérico ou não confirmado: a interface precisa avisar."""
        return self.status == "CONFERIDO"

    @property
    def exige_acao_da_software_house(self) -> bool:
        """PR, SC e PA exigem cadastro do sistema/desenvolvedor — ação da DZ23, não do cliente."""
        return bool(self.exige_cadastro_software)


@lru_cache(maxsize=1)
def _dados() -> dict[str, Any]:
    return json.loads(ARQUIVO.read_text(encoding="utf-8"))


def _passos_de_documento(dados: dict[str, Any], documento: str) -> tuple[Passo, ...]:
    passos: list[Passo] = []
    for pre_requisito in dados.get("pre_requisitos", []):
        passos.append(Passo(titulo="Pré-requisito", detalhe=str(pre_requisito)))
    for ordem, texto in enumerate(dados.get("passos", []), start=1):
        passos.append(Passo(titulo=f"Passo {ordem}", detalhe=str(texto)))
    return tuple(passos)


def ufs_conferidas() -> tuple[str, ...]:
    """UFs cujo roteiro foi **conferido** na fonte oficial.

    `ufs` do arquivo inclui UFs com requisito conhecido mas credenciamento ainda não confirmado (PR, SC e PA,
    que dependem de ação da DZ23 como software house). Contar todas como "conferidas" faria o onboarding
    prometer precisão que não temos.
    """
    return tuple(
        sorted(uf for uf, dados in _dados()["ufs"].items() if dados.get("status") == "CONFERIDO")
    )


def ufs_com_roteiro() -> tuple[str, ...]:
    """UFs que aparecem no arquivo, conferidas ou não — é a lista que o onboarding mostra."""
    return tuple(sorted(_dados()["ufs"]))


def roteiro(uf: str, documento: str = "55") -> RoteiroUf:
    """Roteiro da UF para um documento (`55`, `65`, `57`, `58`)."""
    if documento not in DOCUMENTOS:
        raise UfSemRoteiro(f"documento inválido: {documento!r} (aceitos {list(DOCUMENTOS)})")

    dados = _dados()
    alvo = dados["ufs"].get(uf.upper())
    if alvo is None:
        generico = dados["demais_ufs"]
        return RoteiroUf(
            uf=uf.upper(),
            status=str(generico["status"]),
            credenciamento=None,
            homologacao_separada=None,
            onde_gerar_csc=None,
            exige_cadastro_software=None,
            passos=tuple(
                Passo(titulo=f"Passo {ordem}", detalhe=str(texto))
                for ordem, texto in enumerate(generico["passos_genericos"], start=1)
            ),
            observacoes=(str(generico["motivo"]),),
        )

    documento_dados = alvo.get("documentos", {}).get(documento)
    if documento_dados is None:
        raise UfSemRoteiro(
            f"{uf.upper()} não tem roteiro para o documento {documento}: a fonte não foi conferida para ele"
        )

    return RoteiroUf(
        uf=uf.upper(),
        status=str(alvo["status"]),
        credenciamento=str(alvo["credenciamento"]),
        homologacao_separada=bool(alvo["homologacao_separada"]),
        onde_gerar_csc=alvo.get("onde_gerar_csc"),
        exige_cadastro_software=bool(alvo["exige_cadastro_software"]),
        passos=_passos_de_documento(documento_dados, documento),
        observacoes=tuple(str(item) for item in alvo.get("observacoes", [])),
    )


def documentos_da_uf(uf: str) -> tuple[str, ...]:
    """Documentos com roteiro próprio nesta UF (vazio quando a UF nem aparece no arquivo)."""
    alvo = _dados()["ufs"].get(uf.upper())
    if alvo is None:
        return ()
    return tuple(documento for documento in DOCUMENTOS if documento in alvo.get("documentos", {}))


__all__ = [
    "DOCUMENTOS",
    "Passo",
    "RoteiroUf",
    "UfSemRoteiro",
    "documentos_da_uf",
    "roteiro",
    "ufs_com_roteiro",
    "ufs_conferidas",
]
