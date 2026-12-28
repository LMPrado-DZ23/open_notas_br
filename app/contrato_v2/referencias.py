"""O que só a nota referenciada que está na conta diz.

BA02-35 (679, NT 2026.002 v1.11) e VC02-40 (679, NT 2025.002-RTC v1.62) pelo `tpImp` dela, que a chave não traz: a nota
autorizada é lida e, se for do DANFE Simplificado Tipo 2, recusa o pedido; a que não está, a que está sem o XML autorizado e a
referência com código zerado (`refNFeSig`) saem com aviso.

Nota da conta cancelada: 3BA02-30 (686), BB05-170 (1214) e 3VC02-10 (1343) recusam, cada uma no seu caso e desde a sua data
(NT 2025.002-RTC v1.62, p. 41, 91 e 94). Fora deles, e com o cancelamento sem confirmação do autorizador, sai aviso. A
3BA02-70 (1095) é de nota de crédito (finNFe 5), que o pedido não monta. A nota de outra conta não é lida.
"""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import ColumnElement, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2.avisos import AvisoV2Out
from app.contrato_v2.pedido import PedidoV2In, _Coletor, data_emissao
from app.contrato_v2.regras import _regra
from app.contrato_v2.regras_dfe_item import VC02_40, saida_sem_varejo
from app.contrato_v2.regras_referencias import BA02_35, modelo_da_chave, varejo_vedado
from app.contrato_v2.regras_rtc import ETAPA_3, Etapa
from app.core.ambiente import ambiente_do_contrato_v2
from app.cte.comum import codigo_da_uf
from app.db.models.invoice import FiscalDocument, NfeEvento

NT = "NT 2025.002-RTC v1.62"
#: A BB05 é da v1.40 (p. 5 e 6).
COMPRA_GOV = Etapa("v1.40", homologacao=date(2026, 7, 1), producao=date(2026, 8, 3))
#: Cancelamento e cancelamento por substituição.
EVENTOS_DE_CANCELAMENTO = ("110111", "110112")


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


def _das_chaves(citadas: list[tuple[str, int | None, str]]) -> ColumnElement[bool]:
    """As chaves citadas, por busca no índice (conta, chave). A `refNFeSig` zera o código numérico e, com ele, o dígito
    verificador: vale o intervalo das chaves que começam igual até o `tpEmis`. Só há dígitos nas nove posições seguintes."""
    exatas = [chave for tag, _, chave in citadas if not tag.endswith("refNFeSig")]
    intervalos = [
        FiscalDocument.chave.between(chave[:35] + "0" * 9, chave[:35] + "9" * 9)
        for tag, _, chave in citadas
        if tag.endswith("refNFeSig")
    ]
    return or_(FiscalDocument.chave.in_(exatas), *intervalos)


def _citadas(pedido: PedidoV2In) -> list[tuple[str, int | None, str]]:
    """(tag, item, chave) de cada documento que o pedido referencia."""
    citadas: list[tuple[str, int | None, str]] = [
        (f"NFref[{indice}]/{campo}", None, chave)
        for indice, ref in enumerate(pedido.NFref or [], start=1)
        for campo, chave in (("refNFe", ref.refNFe), ("refNFeSig", ref.refNFeSig))
        if chave is not None
    ]
    anteriores = pedido.gCompraGov.refDFeAnt if pedido.gCompraGov is not None else None
    citadas += [
        (f"gCompraGov/refDFeAnt[{indice}]", None, chave)
        for indice, chave in enumerate(anteriores or [], start=1)
    ]
    citadas += [
        (f"DFeReferenciado[{indice}]/chaveAcesso", n, ref.chaveAcesso)
        for n, item in enumerate(pedido.itens, start=1)
        for indice, ref in enumerate(item.DFeReferenciado or [], start=1)
    ]
    return citadas


async def _canceladas(
    db: AsyncSession, tenant_id: uuid.UUID, pedido: PedidoV2In
) -> list[tuple[str, int | None, str, bool]]:
    """(tag, item, chave, comprovado) das referências a nota da conta cancelada (`True`) ou com cancelamento sem
    confirmação (`False`)."""
    citadas = _citadas(pedido)
    if not citadas:
        return []
    cancelada = FiscalDocument.codigo_status.is_not_distinct_from("CANCELADA")
    # A linha do evento só fica sem o documento cancelado enquanto o autorizador não confirma.
    pedida = exists().where(
        NfeEvento.fiscal_document_id == FiscalDocument.id,
        NfeEvento.tipo_evento.in_(EVENTOS_DE_CANCELAMENTO),
    )
    linhas = await db.execute(
        select(FiscalDocument.chave, cancelada).where(
            FiscalDocument.tenant_id == tenant_id,
            # A nota de outro ambiente é como a desconhecida.
            FiscalDocument.ambiente == ambiente_do_contrato_v2(pedido.ambiente),
            _das_chaves(citadas),
            or_(cancelada, pedida),
        )
    )
    estados = {str(chave): bool(comprovado) for chave, comprovado in linhas}
    achadas = []
    for tag, n, chave in citadas:
        casa = 35 if tag.endswith("refNFeSig") else 44
        for outra, comprovado in estados.items():
            if outra[:casa] == chave[:casa]:
                achadas.append((tag, n, chave, comprovado))
                break
    return achadas


def _recusa_da_cancelada(
    tag: str, item: int | None, chave: str, pedido: PedidoV2In, modelo: str
) -> str | None:
    """A regra que recusa esta referência à nota cancelada, ou `None`.

    As três só com a chave da UF do emitente: a de outra UF o autorizador pode não ter (exceção 1 da 3VC02-10 e da BB05-170;
    condição da 3BA02-30). As demais exceções dispensam a nota inexistente, e a que está cancelada existe."""
    if chave[:2] != codigo_da_uf(pedido.emitente.uf):
        return None
    emissao = data_emissao(pedido)
    if item is not None:
        if modelo == "55" == modelo_da_chave(chave) and ETAPA_3.vigente(emissao, pedido.ambiente):
            return f"{NT}, 3VC02-10 (1343): DF-e referenciado no item cancelado"
    elif tag.startswith("gCompraGov"):
        if COMPRA_GOV.vigente(emissao, pedido.ambiente):
            return f"{NT}, BB05-170 (1214): DF-e anterior da compra governamental cancelado"
    elif (
        tag.endswith("refNFe")
        and pedido.finNFe == "2"
        and modelo_da_chave(chave) == "55"
        and ETAPA_3.vigente(emissao, pedido.ambiente)
    ):
        return f"{NT}, 3BA02-30 (686): NF-e complementar referencia NF-e cancelada"
    return None


async def recusar_referencias(
    db: AsyncSession, tenant_id: uuid.UUID, pedido: PedidoV2In, modelo: str
) -> None:
    erros = _Coletor()
    for tag, n, regra, tp_imp in await _tp_imp(db, tenant_id, pedido):
        if tp_imp == "6":
            _regra(erros.add, regra, item=n, tag=tag, recebido="tpImp 6", esperado="outro tpImp")
    for tag, n, chave, comprovado in await _canceladas(db, tenant_id, pedido):
        recusa = _recusa_da_cancelada(tag, n, chave, pedido, modelo) if comprovado else None
        if recusa is not None:
            _regra(
                erros.add,
                recusa,
                item=n,
                tag=tag,
                recebido="nota cancelada",
                esperado="nota não cancelada",
            )
    erros.levantar()


def _aviso_da_cancelada(tag: str, item: int | None, comprovado: bool) -> AvisoV2Out:
    if item is not None:
        regra = f"{NT}, grupo 3B"
    else:
        regra = f"{NT}, BB05-170" if tag.startswith("gCompraGov") else f"{NT}, grupo 3A"
    situacao = "está cancelada" if comprovado else "tem cancelamento sem confirmação do autorizador"
    return AvisoV2Out(
        codigo="REFERENCIA_CANCELADA",
        item=item,
        tag=tag,
        regra=regra,
        fonte=regra,
        mensagem=f"a nota referenciada é desta conta e {situacao}: confira a chave",
    )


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
    return nao_conferidas + [
        _aviso_da_cancelada(tag, n, comprovado)
        for tag, n, _, comprovado in await _canceladas(db, tenant_id, pedido)
    ]


__all__ = ["avisos_das_referencias", "recusar_referencias"]
