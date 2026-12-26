"""Numeração de NF-e, NFC-e, CT-e, CT-e OS, CT-e Simplificado e MDF-e, por identidade fiscal (ONB-023).

A sequência é do emitente, do modelo, da série e do ambiente: é a chave com que o autorizador acusa duplicidade (204 e
539), e homologação e produção são bases separadas. O contador é o dos demais modelos (`app.dfe_servicos.numeracao`,
tabela `numeracao_identidade`), com a mesma reserva numa instrução só: dois workers recebem números distintos, e o
rollback devolve o número.

`emitente` é o que vai na chave de acesso: o CNPJ, ou o CPF do produtor rural precedido de zeros até 14 posições
(NT 2018.001, 2.1). As séries 920 a 969 são só de CPF, então os dois nunca se confundem.

O contador anterior, por tenant, série e modelo (`numeracao_nfe`), foi carregado pela migration 0076. Na série em que ele
contava número sem registro de quem o usou, a identidade que aparece depois parte do `piso`, e não do 1.
"""

from __future__ import annotations

import uuid

from sqlalchemy import ColumnElement, and_, func, literal, or_, select, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ambiente import ambiente_fiscal
from app.core.idempotencia import travar
from app.db.models.invoice import FiscalDocument, NfeInutilizacao
from app.db.models.numeracao import NumeracaoIdentidade, NumeracaoNFe
from app.dfe_servicos import numeracao as _nucleo
from app.nfe.base import SERIES_EMITENTE_CPF

MODELO_NFE = 55
MODELO_NFCE = 65
MODELO_CTE = 57
MODELO_MDFE = 58


async def travar_serie_de_cpf(sessao: AsyncSession, tenant_id: uuid.UUID, serie: int) -> None:
    """Até o fim da transação: a série de CPF não troca de dono durante uma reserva, nem o contrário."""
    await travar(sessao, tenant_id, f"serie-cpf:{serie}")


async def _partir_do_piso(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    emitente: str,
    ambiente: str,
    serie: int,
    modelo: int,
) -> None:
    """Abre a linha de quem ainda não tem, na série com piso. Nas outras, nada: a reserva abre no 1."""
    antigo = NumeracaoNFe
    origem = select(
        func.gen_random_uuid(),
        antigo.tenant_id,
        literal(emitente),
        antigo.modelo,
        antigo.serie,
        literal(ambiente),
        antigo.piso,
        literal("0076: identidade sem linha na migration; partiu do piso da série"),
    ).where(
        antigo.tenant_id == tenant_id,
        antigo.serie == serie,
        antigo.modelo == modelo,
        antigo.piso.is_not(None),
    )
    await sessao.execute(
        insert(NumeracaoIdentidade)
        .from_select(
            [
                "id",
                "tenant_id",
                "cnpj_emitente",
                "modelo",
                "serie",
                "ambiente",
                "proximo_numero",
                "nota",
            ],
            origem,
        )
        .on_conflict_do_nothing(constraint="uq_numeracao_identidade_chave")
    )


async def reservar(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    emitente: str,
    ambiente: str,
    serie: int = 1,
    modelo: int = MODELO_NFE,
) -> int:
    """Reserva o próximo número no ambiente (`tpAmb` "1" ou "2"). Chamar dentro da transação da emissão."""
    if serie in SERIES_EMITENTE_CPF:
        await travar_serie_de_cpf(sessao, tenant_id, serie)
    await _partir_do_piso(
        sessao, tenant_id, emitente=emitente, ambiente=ambiente, serie=serie, modelo=modelo
    )
    return await _nucleo.reservar(
        sessao, tenant_id, modelo=str(modelo), cnpj=emitente, serie=serie, ambiente=ambiente
    )


def _da_identidade(
    tenant_id: uuid.UUID, *, emitente: str | None, ambiente: str | None, serie: int, modelo: int
) -> ColumnElement[bool]:
    """`None` não casa com nenhuma linha: as colunas são obrigatórias."""
    return and_(
        NumeracaoIdentidade.tenant_id == tenant_id,
        NumeracaoIdentidade.cnpj_emitente == emitente,
        NumeracaoIdentidade.ambiente == ambiente,
        NumeracaoIdentidade.serie == serie,
        NumeracaoIdentidade.modelo == modelo,
    )


async def proximo(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    emitente: str | None,
    ambiente: str | None,
    serie: int = 1,
    modelo: int = MODELO_NFE,
) -> int:
    """Próximo número **sem** reservar (leitura para tela/relatório). Sem linha da identidade (ou com ela incompleta,
    `None`), é o piso da série ou 1."""
    valor = await sessao.scalar(
        select(NumeracaoIdentidade.proximo_numero).where(
            _da_identidade(
                tenant_id, emitente=emitente, ambiente=ambiente, serie=serie, modelo=modelo
            )
        )
    )
    if valor is None:
        valor = await sessao.scalar(
            select(NumeracaoNFe.piso).where(
                NumeracaoNFe.tenant_id == tenant_id,
                NumeracaoNFe.serie == serie,
                NumeracaoNFe.modelo == modelo,
            )
        )
    return int(valor or 1)


async def travar_contador(
    sessao: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    emitente: str,
    ambiente: str,
    serie: int,
    modelo: int,
) -> None:
    """Trava a linha do contador até o fim da transação; sem linha, ela nasce no piso da série ou no 1."""
    await _partir_do_piso(
        sessao, tenant_id, emitente=emitente, ambiente=ambiente, serie=serie, modelo=modelo
    )
    await sessao.execute(
        insert(NumeracaoIdentidade)
        .values(
            tenant_id=tenant_id,
            cnpj_emitente=emitente,
            modelo=modelo,
            serie=serie,
            ambiente=ambiente,
            proximo_numero=1,
        )
        .on_conflict_do_update(
            constraint="uq_numeracao_identidade_chave",
            set_={"proximo_numero": NumeracaoIdentidade.__table__.c.proximo_numero},
        )
    )


def documento_da_identidade(*, emitente: str | None, ambiente: str | None) -> ColumnElement[bool]:
    """Filtro de `fiscal_documents`: o emitente está na chave de acesso (posições 7 a 20). `None` não restringe."""
    filtros: list[ColumnElement[bool]] = [true()]
    if emitente is not None:
        filtros.append(func.substr(FiscalDocument.chave, 7, 14) == emitente)
    if ambiente is not None:
        filtros.append(FiscalDocument.ambiente == ambiente_fiscal(ambiente))
    return and_(*filtros)


def inutilizacao_da_identidade(
    *, emitente: str | None, ambiente: str | None
) -> ColumnElement[bool]:
    """Filtro de `nfe_inutilizacoes`: a tabela não tem o ambiente, que está no pedido; sem o pedido, vale para os dois.
    `None` não restringe."""
    filtros: list[ColumnElement[bool]] = [true()]
    if emitente is not None:
        filtros.append(NfeInutilizacao.cnpj == emitente)
    if ambiente is not None:
        filtros.append(
            or_(
                NfeInutilizacao.xml_pedido.is_(None),
                NfeInutilizacao.xml_pedido.contains(f"<tpAmb>{ambiente}</tpAmb>"),
            )
        )
    return and_(*filtros)
