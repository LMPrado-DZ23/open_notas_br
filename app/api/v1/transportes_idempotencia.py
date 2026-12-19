"""`Idempotency-Key` das rotas de transporte (CT-e, CT-e OS, CT-e Simplificado e MDF-e).

O mesmo mecanismo da NF-e (`app/api/v1/nfe_emissao.py`): a chave é do tenant, a trava é a mesma (`travar`), a
fatura (`Invoice`) guarda a chave e o documento nasce ligado a ela. Mesma chave e mesmo corpo devolvem o mesmo
documento (uma linha, um envio, sem número novo); mesma chave e outro corpo é `409 IDEMPOTENCIA_CONFLITO`.

Onde a chave é opcional (rotas que já existiam antes dela), sem o cabeçalho nada muda: a rota de emissão segue
identificada pela chave de acesso do corpo, e a de geração reserva um número a cada pedido. Nas rotas novas
(CT-e Simplificado) o cabeçalho é obrigatório.

A chave guarda, na fatura, a impressão digital do corpo (a comum, `app.core.idempotencia_corpo`) e a chave de acesso do
documento criado; o documento é achado por essa chave de acesso, e `invoice_id` aponta para a fatura quando a linha
é nova.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, overload

from fastapi import Header
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.idempotencia import travar
from app.core.idempotencia_corpo import CAMPO_ROTA, conferir, conflito, impressao, marca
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
            payload=marca(rota, assinatura),
        )
        db.add(fatura)
        await db.flush()
        return Idempotencia(fatura, None)

    guardado: dict[str, Any] = fatura.payload or {}
    # Sem a marca, a chave foi aberta por outra emissão: estas rotas sempre gravam a impressão, então não existe aqui
    # a "fatura antiga" que `conferir` deixa passar.
    if fatura.tipo_documento != tipo or CAMPO_ROTA not in guardado:
        raise conflito()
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
        fatura.payload = marca(rota, assinatura)
        return Idempotencia(fatura, None)
    conferir(fatura, tipo=tipo, assinatura=assinatura)
    return Idempotencia(fatura, existente)


__all__ = [
    "CABECALHO",
    "ChaveObrigatoria",
    "ChaveOpcional",
    "Idempotencia",
    "abrir",
]
