"""BA02-35 (679, NT 2026.002 v1.11) pelo `tpImp` da NF-e referenciada, que a chave não traz.

A nota que está na conta é lida e, se for do DANFE Simplificado Tipo 2, recusa o pedido. A que não está (ou cujo XML já foi
apagado) e a referência com código zerado (`refNFeSig`) saem com aviso.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2.avisos import AvisoV2Out
from app.contrato_v2.pedido import PedidoV2In, _Coletor, data_emissao
from app.contrato_v2.regras import _regra
from app.contrato_v2.regras_referencias import BA02_35, modelo_da_chave, varejo_vedado
from app.db.models.invoice import FiscalDocument


async def _tp_imp(
    db: AsyncSession, tenant_id: uuid.UUID, pedido: PedidoV2In
) -> dict[str, str | None]:
    """Tag da referência que a BA02-35 alcança -> `tpImp` da nota; `None` quando não dá para saber."""
    if not varejo_vedado(pedido.tpNF, pedido.finNFe, data_emissao(pedido), pedido.ambiente):
        return {}
    chaves = {}
    for indice, ref in enumerate(pedido.NFref or [], start=1):
        if ref.refNFeSig is not None:
            chaves[f"NFref[{indice}]/refNFeSig"] = ref.refNFeSig
        elif ref.refNFe is not None and modelo_da_chave(ref.refNFe) == "55":
            chaves[f"NFref[{indice}]/refNFe"] = ref.refNFe
    if not chaves:
        return {}
    xml = func.coalesce(FiscalDocument.xml_autorizado, FiscalDocument.xml_assinado)
    linhas = await db.execute(
        select(FiscalDocument.chave, func.substring(xml, "<tpImp>([0-9])</tpImp>")).where(
            FiscalDocument.tenant_id == tenant_id, FiscalDocument.chave.in_(chaves.values())
        )
    )
    achados = {chave: tp_imp for chave, tp_imp in linhas}
    return {tag: achados.get(chave) for tag, chave in chaves.items()}


async def recusar_tipo_2(db: AsyncSession, tenant_id: uuid.UUID, pedido: PedidoV2In) -> None:
    erros = _Coletor()
    for tag, tp_imp in (await _tp_imp(db, tenant_id, pedido)).items():
        if tp_imp == "6":
            _regra(erros.add, BA02_35, tag=tag, recebido="tpImp 6", esperado="outro tpImp")
    erros.levantar()


async def avisos_das_referencias(
    db: AsyncSession, tenant_id: uuid.UUID, pedido: PedidoV2In
) -> list[AvisoV2Out]:
    return [
        AvisoV2Out(
            codigo="REFERENCIA_NAO_CONFERIDA",
            tag=tag,
            regra=BA02_35,
            fonte=BA02_35,
            mensagem=(
                "não dá para saber por aqui o DANFE da nota referenciada: se for NFC-e, CF-e ou NF-e com DANFE "
                "Simplificado Tipo 2, a SEFAZ recusa esta nota"
            ),
        )
        for tag, tp_imp in (await _tp_imp(db, tenant_id, pedido)).items()
        if tp_imp is None
    ]


__all__ = ["avisos_das_referencias", "recusar_tipo_2"]
