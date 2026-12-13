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


#: Tipos de credenciamento da NF-e na ordem do arquivo; o último é o das UFs que a fonte não confirmou.
TIPOS_CREDENCIAMENTO: Final = (
    "automatico",
    "autoatendimento",
    "requerimento",
    "pendente_confirmacao_oficial",
)


def credenciamento_nfe(uf: str) -> tuple[str, str | None]:
    """`(tipo, nota)` do credenciamento da NF-e na UF, pela seção `credenciamento_nfe` do arquivo.

    Toda UF das 27 está em exatamente um tipo (conferido no teste). Sigla fora delas é `UfSemRoteiro`.
    """
    dados = _dados()["credenciamento_nfe"]
    sigla = uf.upper()
    tipo = next((t for t in TIPOS_CREDENCIAMENTO if sigla in dados[t]), None)
    if tipo is None:
        raise UfSemRoteiro(f"UF desconhecida: {uf!r}")
    return tipo, dados["notas"].get(sigla)


def fonte_credenciamento_nfe() -> str:
    return str(_dados()["credenciamento_nfe"]["fonte"])


def fonte_responsavel_tecnico() -> str:
    """Caminho da NT 2018.005 no repositório: citado na resposta, nunca aberto em tempo de execução."""
    return str(_dados()["responsavel_tecnico"]["fonte_nt"])


def fonte_acoes_da_software_house() -> str:
    return str(_dados()["acoes_da_software_house"]["fonte"])


def responsavel_tecnico_exigido(uf: str) -> bool:
    """O grupo `infRespTec` é validado na UF (regras ZD01-10/ZD02-10, NT 2018.005 §1.5)?"""
    return uf.upper() in _dados()["responsavel_tecnico"]["grupo_exigido_em"]["ufs"]


def csrt_exigido(uf: str, modelo: str) -> str | None:
    """Fonte da exigência de CSRT na UF para o modelo (`55`/`65`); `None` quando a UF não exige."""
    regra = _dados()["responsavel_tecnico"]["csrt_exigido_em"].get(uf.upper())
    if regra is None or modelo not in regra["modelos"]:
        return None
    return str(regra["fonte"])


def acao_da_software_house(uf: str, modelo: str) -> str | None:
    """Pendência do dono como software house para o modelo na UF (D25, D26); `None` sem pendência."""
    return _dados()["acoes_da_software_house"].get(uf.upper(), {}).get(modelo)


def documentos_da_uf(uf: str) -> tuple[str, ...]:
    """Documentos com roteiro próprio nesta UF (vazio quando a UF nem aparece no arquivo)."""
    alvo = _dados()["ufs"].get(uf.upper())
    if alvo is None:
        return ()
    return tuple(documento for documento in DOCUMENTOS if documento in alvo.get("documentos", {}))


__all__ = [
    "DOCUMENTOS",
    "TIPOS_CREDENCIAMENTO",
    "Passo",
    "RoteiroUf",
    "UfSemRoteiro",
    "acao_da_software_house",
    "credenciamento_nfe",
    "csrt_exigido",
    "documentos_da_uf",
    "fonte_acoes_da_software_house",
    "fonte_credenciamento_nfe",
    "fonte_responsavel_tecnico",
    "responsavel_tecnico_exigido",
    "roteiro",
    "ufs_com_roteiro",
    "ufs_conferidas",
]
