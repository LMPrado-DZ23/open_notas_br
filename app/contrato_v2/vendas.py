"""Venda/pedido → documento (V7 §10.2): o corpo da venda e as regras gatilho → condição → ação da empresa.

Nada aqui conhece consumidor: a decisão de NF-e, NFC-e ou NFS-e sai **só** das regras que o tenant gravou, na
ordem em que gravou (a primeira que casa decide). Sem regra que case, a venda espera; o motor não escolhe modelo
por conta própria.

Uma condição compara um atributo da venda com um valor: `natureza`, `consumidor_final`, `presencial`,
`uf_destino` e `valor_total_cents`. O tipo do valor é conferido ao gravar a regra (nunca na hora de vender) e só o
valor em centavos aceita comparação de ordem.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, model_validator

from app.contrato_v2.grupos import Centavos, Estrito
from app.contrato_v2.pedido import REFERENCIA, NfceV2In
from app.core.ufs import siglas
from app.nfse.competencia import DataCompetencia

Gatilho = Literal["venda_registrada", "pagamento_confirmado"]
Acao = Literal["emitir_nfe", "emitir_nfce", "emitir_nfse"]
Campo = Literal["natureza", "consumidor_final", "presencial", "uf_destino", "valor_total_cents"]
Operador = Literal["igual", "diferente", "maior_ou_igual", "menor_que"]
NATUREZAS = ("mercadoria", "servico")
#: Modelo que cada ação emite, pelo caminho de emissão que já existe.
MODELO_DA_ACAO: dict[str, str] = {"emitir_nfe": "nfe", "emitir_nfce": "nfce", "emitir_nfse": "nfse"}
#: Campo da venda que carrega o corpo do documento de cada modelo.
CORPO_DO_MODELO = {"nfe": "mercadoria", "nfce": "mercadoria", "nfse": "servico"}


def _valor_aceito(campo: str, valor: object) -> bool:
    if campo == "natureza":
        return valor in NATUREZAS
    if campo in ("consumidor_final", "presencial"):
        return type(valor) is bool
    if campo == "uf_destino":
        return valor in siglas()
    return type(valor) is int and valor >= 0


class CondicaoIn(Estrito):
    campo: Campo
    operador: Operador
    valor: bool | int | str

    @model_validator(mode="after")
    def _coerente(self) -> CondicaoIn:
        if not _valor_aceito(self.campo, self.valor):
            raise ValueError(f"valor {self.valor!r} não serve para o campo {self.campo}")
        if self.operador in ("maior_ou_igual", "menor_que") and self.campo != "valor_total_cents":
            raise ValueError(f"o operador {self.operador} só compara valor_total_cents")
        return self


class RegraIn(Estrito):
    nome: str = Field(min_length=1, max_length=80)
    gatilho: Gatilho
    condicoes: list[CondicaoIn] = Field(default_factory=list, max_length=10)
    acao: Acao


class RegrasIn(Estrito):
    regras: list[RegraIn] = Field(max_length=50, description="em ordem: a primeira que casa decide")


class PagamentoConfirmadoIn(Estrito):
    """Corpo opcional da confirmação de pagamento."""

    data_competencia: DataCompetencia | None = Field(
        default=None,
        description=(
            "AAAA-MM-DD, a data da prestação do serviço. Só para venda de serviço gravada sem `data_competencia`: "
            "obrigatória quando a `competencia` gravada não é mais o mês corrente (venda registrada antes da regra "
            "que exige a data); tem de ser do mesmo mês. Venda que já tem a data não a troca."
        ),
        examples=["2026-12-31"],
    )


class VendaIn(Estrito):
    """A venda/pedido. Os corpos dos documentos vão como no contrato do modelo, sem a referência."""

    referencia: str = Field(
        pattern=REFERENCIA,
        description="32 caracteres [A-Za-z0-9]; é também a referência do documento (v2) ou a base da chave "
        "de idempotência da NFS-e (`venda:<referencia>`)",
    )
    natureza: Literal["mercadoria", "servico"]
    consumidor_final: bool
    presencial: bool
    uf_destino: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    valor_total_cents: Centavos
    mercadoria: dict[str, Any] | None = Field(
        default=None,
        description="natureza mercadoria (e só nela): corpo do POST /v2/{nfe|nfce}/documentos sem "
        "`referencia`, `substitui_referencia` e `nfce`",
    )
    nfce: NfceV2In | None = Field(
        default=None, description="dados da NFC-e, usados se a regra decidir nfce"
    )
    servico: dict[str, Any] | None = Field(
        default=None,
        description="natureza servico (e só nela): corpo do POST /v1/emissoes sem `idempotency_key`",
    )

    def atributos(self) -> dict[str, object]:
        return {
            "natureza": self.natureza,
            "consumidor_final": self.consumidor_final,
            "presencial": self.presencial,
            "uf_destino": self.uf_destino,
            "valor_total_cents": self.valor_total_cents,
        }


def _casa(condicao: dict[str, Any], atributos: dict[str, Any]) -> bool:
    atual, alvo = atributos[condicao["campo"]], condicao["valor"]
    if condicao["operador"] == "igual":
        return bool(atual == alvo)
    if condicao["operador"] == "diferente":
        return bool(atual != alvo)
    if condicao["operador"] == "maior_ou_igual":
        return bool(atual >= alvo)
    return bool(atual < alvo)


def decidir(
    regras: list[dict[str, Any]], gatilho: str, atributos: dict[str, Any]
) -> tuple[int, dict[str, Any]] | None:
    """`(posição 1-based, regra)` da primeira regra do gatilho cujas condições casam todas; `None` sem regra."""
    for posicao, regra in enumerate(regras, start=1):
        if regra["gatilho"] == gatilho and all(_casa(c, atributos) for c in regra["condicoes"]):
            return posicao, regra
    return None


__all__ = [
    "CORPO_DO_MODELO",
    "MODELO_DA_ACAO",
    "CondicaoIn",
    "RegraIn",
    "RegrasIn",
    "VendaIn",
    "decidir",
]
