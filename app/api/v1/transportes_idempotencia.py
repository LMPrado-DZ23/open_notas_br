"""`Idempotency-Key` das rotas de transporte (CT-e, CT-e OS, CT-e Simplificado e MDF-e).

O mesmo mecanismo da NF-e (`app/api/v1/nfe_emissao.py`): a chave é do tenant, a trava é a mesma (`travar`), a
fatura (`Invoice`) guarda a chave e o documento nasce ligado a ela. Mesma chave e mesmo corpo devolvem o mesmo
documento (uma linha, um envio, sem número novo); mesma chave e outro corpo é `409 IDEMPOTENCIA_CONFLITO`.

Onde a chave é opcional (rotas que já existiam antes dela), sem o cabeçalho nada muda: a rota de emissão segue
identificada pela chave de acesso do corpo, e a de geração reserva um número a cada pedido. Nas rotas novas
(CT-e Simplificado) o cabeçalho é obrigatório.

A chave guarda, na fatura, a impressão digital do corpo (SHA-256 da rota e do corpo canônico) e a chave de acesso do
documento criado; o documento é achado por essa chave de acesso, e `invoice_id` aponta para a fatura quando a linha
é nova.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Annotated, Any, overload

from fastapi import Header
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import Tenant

CABECALHO = "Idempotency-Key"
_DESCRICAO = (
    "Chave de idempotência do pedido (8 a 120 caracteres), por tenant: a mesma chave com o mesmo corpo devolve o "
    "mesmo documento, sem novo número nem novo envio; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`."
)

#: Rota que já existia antes da chave: sem o cabeçalho, o comportamento anterior continua valendo.
ChaveOpcional = Annotated[
    str | None,
    Header(alias=CABECALHO, min_length=8, max_length=120, description=_DESCRICAO),
]
#: Rota nova: sem o cabeçalho, 422.
ChaveObrigatoria = Annotated[
    str,
    Header(alias=CABECALHO, min_length=8, max_length=120, description=_DESCRICAO),
]


def impressao(rota: str, corpo: BaseModel) -> str:
    """SHA-256 da rota e do corpo canônico (campos omitidos e nulos não mudam o resultado)."""
    canonico = json.dumps(
        corpo.model_dump(mode="json", exclude_none=True),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(f"{rota}\n{canonico}".encode()).hexdigest()


@dataclass(slots=True)
class Idempotencia:
    """Resultado de `abrir`: a fatura da chave e, se já houve resposta, o documento dela."""

    fatura: Invoice
    #: O documento já criado com esta chave (mesma chave, mesmo corpo): a rota devolve o gravado.
    existente: FiscalDocument | None

    def vincular(self, documento: FiscalDocument) -> None:
        """Liga o documento criado à chave: a chave de acesso fica na fatura, e a linha nova aponta para ela."""
        if documento.invoice_id is None:
            documento.invoice_id = self.fatura.id
        self.fatura.payload = {**(self.fatura.payload or {}), "chave": documento.chave}


@overload
async def abrir(
    db: AsyncSession,
    tenant: Tenant,
    chave: str,
    *,
    tipo: TipoDocumento,
    rota: str,
    corpo: BaseModel,
) -> Idempotencia: ...


@overload
async def abrir(
    db: AsyncSession,
    tenant: Tenant,
    chave: str | None,
    *,
    tipo: TipoDocumento,
    rota: str,
    corpo: BaseModel,
) -> Idempotencia | None: ...


async def abrir(
    db: AsyncSession,
    tenant: Tenant,
    chave: str | None,
    *,
    tipo: TipoDocumento,
    rota: str,
    corpo: BaseModel,
) -> Idempotencia | None:
    """Trava a chave, acha a fatura dela ou cria uma; `None` quando o cliente não mandou o cabeçalho.

    Chamar **antes** de gastar número ou tocar o certificado. A trava vale até o commit da rota: uma requisição
    igual e simultânea espera a primeira gravar o documento e então responde com ele.
    """
    if chave is None:
        return None
    assinatura = impressao(rota, corpo)
    await travar(db, tenant.id, chave)
    fatura = await db.scalar(
        select(Invoice).where(Invoice.tenant_id == tenant.id, Invoice.idempotency_key == chave)
    )
    if fatura is None:
        fatura = Invoice(
            tenant_id=tenant.id,
            idempotency_key=chave,
            tipo_documento=tipo,
            valor_servico="0",
            descricao_servico=f"{rota} por Idempotency-Key",
            payload={"hash": assinatura, "rota": rota},
        )
        db.add(fatura)
        await db.flush()
        return Idempotencia(fatura, None)

    guardado: dict[str, Any] = fatura.payload or {}
    if fatura.tipo_documento != tipo or "rota" not in guardado:
        raise _conflito()
    chave_de_acesso = guardado.get("chave")
    existente = (
        await db.scalar(
            select(FiscalDocument).where(
                FiscalDocument.tenant_id == tenant.id,
                FiscalDocument.chave == chave_de_acesso,
            )
        )
        if chave_de_acesso
        else None
    )
    if existente is None:
        # A chave foi aberta e nada chegou a ser gravado (pedido recusado depois do commit da fatura, reserva
        # desfeita): nada foi emitido, então o corpo desta vez vale.
        fatura.payload = {"hash": assinatura, "rota": rota}
        return Idempotencia(fatura, None)
    if guardado.get("hash") != assinatura:
        raise _conflito()
    return Idempotencia(fatura, existente)


def _conflito() -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.IDEMPOTENCIA_CONFLITO,
        detalhe="a mesma Idempotency-Key já foi usada com outro pedido; nada foi alterado",
        proxima_acao="use uma Idempotency-Key nova para um pedido diferente",
    )


__all__ = [
    "CABECALHO",
    "ChaveObrigatoria",
    "ChaveOpcional",
    "Idempotencia",
    "abrir",
    "impressao",
]
