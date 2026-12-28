"""O que só a nota referenciada que está na conta diz.

BA02-35 (679, NT 2026.002 v1.11) e VC02-40 (679, NT 2025.002-RTC v1.62) pelo `tpImp` dela, que a chave não traz: a nota
autorizada é lida e, se for do DANFE Simplificado Tipo 2, recusa o pedido; a que não está, a que está sem o XML autorizado e a
referência com código zerado (`refNFeSig`) saem com aviso.

Nota da conta cancelada e referenciada, no cabeçalho ou no item, sai com aviso, sem recusa. A de outra conta não é lida.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2.avisos import AvisoV2Out
from app.contrato_v2.pedido import PedidoV2In, _Coletor, data_emissao
from app.contrato_v2.regras import _regra
from app.contrato_v2.regras_dfe_item import VC02_40, saida_sem_varejo
from app.contrato_v2.regras_referencias import BA02_35, modelo_da_chave, varejo_vedado
from app.db.models.invoice import FiscalDocument


def _referencias(pedido: PedidoV2In) -> dict[tuple[str, int | None], tuple[str, str]]:
    """(tag, item) das referências que a BA02-35 e a VC02-40 alcançam -> (chave, regra)."""
    emissao = data_emissao(pedido)
    chaves: dict[tuple[str, int | None], tuple[str, str]] = {}
    if varejo_vedado(pedido.tpNF, pedido.finNFe, emissao, pedido.ambiente):
        for indice, ref in enumerate(pedido.NFref or [], start=1):
            if ref.refNFeSig is not None:
                chaves[f"NFref[{indice}]/refNFeSig", None] = (ref.refNFeSig, BA02_35)
            elif ref.refNFe is not None and modelo_da_chave(ref.refNFe) == "55":
                chaves[f"NFref[{indice}]/refNFe", None] = (ref.refNFe, BA02_35)
    if saida_sem_varejo(pedido.tpNF, pedido.finNFe, emissao, pedido.ambiente):
        for n, item in enumerate(pedido.itens, start=1):
            for indice, do_item in enumerate(item.DFeReferenciado or [], start=1):
                if modelo_da_chave(do_item.chaveAcesso) == "55":
                    tag = f"DFeReferenciado[{indice}]/chaveAcesso"
                    chaves[tag, n] = (do_item.chaveAcesso, VC02_40)
    return chaves


async def _tp_imp(
    db: AsyncSession, tenant_id: uuid.UUID, pedido: PedidoV2In
) -> list[tuple[str, int | None, str, str | None]]:
    """(tag, item, regra, `tpImp` da nota referenciada); `None` quando não dá para saber."""
    referencias = _referencias(pedido)
    if not referencias:
        return []
    tp_imp_da_nota = func.substring(FiscalDocument.xml_autorizado, "<tpImp>([0-9])</tpImp>")
    linhas = await db.execute(
        select(FiscalDocument.chave, tp_imp_da_nota).where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.chave.in_([chave for chave, _ in referencias.values()]),
        )
    )
    achados = {chave: tp_imp for chave, tp_imp in linhas}
    return [(tag, n, regra, achados.get(chave)) for (tag, n), (chave, regra) in referencias.items()]


def _citadas(pedido: PedidoV2In) -> list[tuple[str, int | None, str, str]]:
    """(tag, item, regra que recusa a nota cancelada, chave) de cada NF-e ou NFC-e que o pedido referencia."""
    nt = "NT 2025.002-RTC v1.62"
    cabecalho = f"{nt}, 3BA02-30 (686) e 3BA02-70 (1095)"
    citadas: list[tuple[str, int | None, str, str]] = [
        (f"NFref[{indice}]/{campo}", None, cabecalho, chave)
        for indice, ref in enumerate(pedido.NFref or [], start=1)
        for campo, chave in (("refNFe", ref.refNFe), ("refNFeSig", ref.refNFeSig))
        if chave is not None
    ]
    anteriores = pedido.gCompraGov.refDFeAnt if pedido.gCompraGov is not None else None
    citadas += [
        (f"gCompraGov/refDFeAnt[{indice}]", None, f"{nt}, BB05-170 (1214)", chave)
        for indice, chave in enumerate(anteriores or [], start=1)
    ]
    citadas += [
        (f"DFeReferenciado[{indice}]/chaveAcesso", n, f"{nt}, 3VC02-10 (1343)", ref.chaveAcesso)
        for n, item in enumerate(pedido.itens, start=1)
        for indice, ref in enumerate(item.DFeReferenciado or [], start=1)
    ]
    return citadas


async def _avisos_das_canceladas(
    db: AsyncSession, tenant_id: uuid.UUID, pedido: PedidoV2In
) -> list[AvisoV2Out]:
    citadas = _citadas(pedido)
    if not citadas:
        return []
    # Até o `tpEmis`: a `refNFeSig` zera o código numérico e, com ele, o dígito verificador.
    sem_codigo = func.left(FiscalDocument.chave, 35)
    canceladas = set(
        await db.scalars(
            select(FiscalDocument.chave).where(
                FiscalDocument.tenant_id == tenant_id,
                FiscalDocument.codigo_status == "CANCELADA",
                sem_codigo.in_([chave[:35] for _, _, _, chave in citadas]),
            )
        )
    )
    prefixos = {str(chave)[:35] for chave in canceladas}
    return [
        AvisoV2Out(
            codigo="REFERENCIA_CANCELADA",
            item=n,
            tag=tag,
            regra=regra,
            fonte=regra,
            mensagem="a nota referenciada é desta conta e está cancelada: a SEFAZ pode recusar esta nota",
        )
        for tag, n, regra, chave in citadas
        if (chave[:35] in prefixos if tag.endswith("refNFeSig") else chave in canceladas)
    ]


async def recusar_tipo_2(db: AsyncSession, tenant_id: uuid.UUID, pedido: PedidoV2In) -> None:
    erros = _Coletor()
    for tag, n, regra, tp_imp in await _tp_imp(db, tenant_id, pedido):
        if tp_imp == "6":
            _regra(erros.add, regra, item=n, tag=tag, recebido="tpImp 6", esperado="outro tpImp")
    erros.levantar()


async def avisos_das_referencias(
    db: AsyncSession, tenant_id: uuid.UUID, pedido: PedidoV2In
) -> list[AvisoV2Out]:
    nao_conferidas = [
        AvisoV2Out(
            codigo="REFERENCIA_NAO_CONFERIDA",
            item=n,
            tag=tag,
            regra=regra,
            fonte=regra,
            mensagem=(
                "não dá para saber por aqui o DANFE da nota referenciada: se for NFC-e, CF-e ou NF-e com DANFE "
                "Simplificado Tipo 2, a SEFAZ recusa esta nota"
            ),
        )
        for tag, n, regra, tp_imp in await _tp_imp(db, tenant_id, pedido)
        if tp_imp is None
    ]
    return nao_conferidas + await _avisos_das_canceladas(db, tenant_id, pedido)


__all__ = ["avisos_das_referencias", "recusar_tipo_2"]
