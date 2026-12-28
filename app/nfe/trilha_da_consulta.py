"""O fim comum do cancelamento que uma consulta de situação achou: a linha da contingência fecha, e a trilha diz quem
perguntou, por qual rota e com qual prova."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import auditoria
from app.db.models.invoice import FiscalDocument, NfeEvento

ACAO = "documento.cancelado_pela_consulta"


@dataclass(frozen=True, slots=True)
class Origem:
    """Quem fez a consulta (prefixo da chave de API ou o worker) e a rota, com o nome que ela tem na trilha."""

    ator: str
    rota: str


#: Consulta feita por serviço que não disse a origem: a linha sai mesmo assim.
ORIGEM_INTERNA = Origem(ator="servico", rota="interna")


async def cancelado_pela_consulta(
    sessao: AsyncSession, documento: FiscalDocument, evento: NfeEvento, origem: Origem
) -> None:
    """Na transação que grava a prova, depois das outras travas (`auditoria.registrar` trava a cadeia do tenant).

    Toda consulta que grava um cancelamento passa por aqui, na nota e no transporte: por isso a contingência fecha aqui."""
    # Importado na chamada: a contingência depende da reconciliação, que depende deste módulo.
    from app.contingencia.desfecho import fechar_linha_do_cancelado

    await fechar_linha_do_cancelado(sessao, documento, ator=origem.ator)
    await auditoria.registrar(
        sessao,
        acao=ACAO,
        recurso_tipo="fiscal_document",
        ator=origem.ator,
        tenant_id=documento.tenant_id,
        recurso_id=documento.chave,
        resultado="cancelada",
        detalhe={
            "chave": documento.chave,
            "modelo": documento.tipo_documento,
            "rota": origem.rota,
            "tipo_evento": evento.tipo_evento,
            "sequencia": evento.sequencia,
            "cstat": evento.cstat,
            "protocolo": evento.protocolo_evento,
        },
    )


__all__ = ["ACAO", "ORIGEM_INTERNA", "Origem", "cancelado_pela_consulta"]
