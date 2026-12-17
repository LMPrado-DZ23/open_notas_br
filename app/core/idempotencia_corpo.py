"""Idempotência que confere **o corpo** e **o tipo de documento**, não só a chave.

A `Idempotency-Key` identifica o pedido do cliente. Repetida com o mesmo corpo, devolve o que já foi feito. Repetida
com **outro** corpo (ou usada para outro tipo de documento), o cliente está mandando uma segunda venda com a chave da
primeira: devolver o documento antigo deixa a segunda venda sem nota enquanto o cliente acha que foi emitida. É
`409 IDEMPOTENCIA_CONFLITO`, sem gravar nem enviar nada.

O que fica na fatura (`Invoice.payload`, sem migração): `{"hash": <impressão>, "rota": <rota>}`.

- **Impressão** (`impressao`): SHA-256 da rota e do corpo canônico do **pedido recebido** (campos omitidos, nulos ou
  iguais ao padrão não mudam o resultado; chaves ordenadas). Campo que o servidor preenche depois (URLs do QR Code,
  CSC, data de emissão) não entra: calcule-a **antes** de qualquer enriquecimento.
- **Fatura antiga**, sem impressão: não há como comparar o corpo e o comportamento é o de antes; o tipo diferente
  continua recusado.
- A mensagem do conflito é fixa: não expõe chave de acesso, número, valor ou qualquer dado do documento já emitido.

Uso: `await travar(...)`; achar a fatura; `conferir(fatura, tipo=..., impressao=...)` antes de devolver o documento
ou de retomar; ao criar a fatura, `payload=marca(rota, impressao)`.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import Invoice

CAMPO_IMPRESSAO = "hash"
CAMPO_ROTA = "rota"


def impressao(rota: str, corpo: BaseModel | Mapping[str, Any], *, fora: Iterable[str] = ()) -> str:
    """SHA-256 da rota e do corpo canônico do pedido como foi recebido.

    `fora`: campos do primeiro nível que dizem **como** emitir e não **o que** (por exemplo `tipo_emissao` e
    `contingencia`): a mesma venda refeita em contingência continua sendo a mesma venda.
    """
    bruto = (
        corpo.model_dump(mode="json", exclude_defaults=True, exclude_none=True)
        if isinstance(corpo, BaseModel)
        else {k: v for k, v in corpo.items() if v is not None}
    )
    bruto = {k: v for k, v in bruto.items() if k not in set(fora)}
    canonico = json.dumps(
        bruto, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
    )
    return hashlib.sha256(f"{rota}\n{canonico}".encode()).hexdigest()


def marca(rota: str, assinatura: str) -> dict[str, Any]:
    """`payload` da fatura nova: a impressão do corpo e a rota que a criou."""
    return {CAMPO_IMPRESSAO: assinatura, CAMPO_ROTA: rota}


def conflito() -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.IDEMPOTENCIA_CONFLITO,
        detalhe="a mesma Idempotency-Key já foi usada com outro pedido; nada foi alterado",
        proxima_acao="use uma Idempotency-Key nova para um pedido diferente",
    )


def conferir(fatura: Invoice, *, tipo: TipoDocumento, assinatura: str) -> bool:
    """Recusa o tipo diferente e o corpo diferente; devolve se o corpo pôde ser comparado.

    `False` é a fatura antiga, sem impressão: segue como antes (só o tipo foi conferido).
    """
    if fatura.tipo_documento != tipo:
        raise conflito()
    guardada = (fatura.payload or {}).get(CAMPO_IMPRESSAO)
    if guardada is None:
        return False
    if guardada != assinatura:
        raise conflito()
    return True


def conferir_campos(fatura: Invoice, *, tipo: TipoDocumento, campos: Mapping[str, Any]) -> None:
    """Para a rota que grava o pedido nas colunas da fatura (sem impressão): tipo e cada coluna têm de coincidir."""
    if fatura.tipo_documento != tipo or not all(
        _igual(getattr(fatura, nome), valor) for nome, valor in campos.items()
    ):
        raise conflito()


def _igual(gravado: Any, recebido: Any) -> bool:
    """Igualdade de coluna; valor monetário em texto compara como número (`10` e `10.00` são o mesmo valor)."""
    if gravado == recebido:
        return True
    try:
        return Decimal(str(gravado)) == Decimal(str(recebido))
    except (InvalidOperation, ValueError):
        return False


__all__ = [
    "CAMPO_IMPRESSAO",
    "CAMPO_ROTA",
    "conferir",
    "conferir_campos",
    "conflito",
    "impressao",
    "marca",
]
