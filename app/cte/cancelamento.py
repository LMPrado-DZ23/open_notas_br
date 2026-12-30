"""O que se confere antes de enviar o cancelamento do CT-e, do CT-e Simplificado e do CT-e OS (110111).

Só recusa o que a fonte manda recusar sem exceção e que está provado aqui; o que depende do fisco, ou que este
sistema não sabe ao certo, vira aviso e o pedido vai ao autorizador.

| Regra | Fonte | Efeito |
|---|---|---|
| CT-e em MDF-e autorizado deste tenant (528) | MOC CT-e 4.00, Visão Geral §6.2.1, Q15, "Obrig." | recusa |
| Comprovante de entrega registrado e não cancelado (862) | idem, Q16, "Obrig." | recusa |
| Autorizado há mais de 168 h (220) | Ajuste SINIEF 09/2007, cl. 14ª, caput e § 8º; MOC §6.2.1, O06 | aviso |

O prazo não recusa porque a UF pode recepcionar o pedido extemporâneo (§ 8º) e o fisco pode liberá-lo pelo evento
240170, que este sistema não lê. Na Q15, o único MDF-e que deixa de impedir é o cancelado; o encerrado continua
autorizado (e já não se cancela: MOC MDF-e 3.00b, K06, rejeição 609). O MDF-e não transporta CT-e OS, e o
comprovante de entrega é só do modelo 57: nas outras combinações as regras não acham nada.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contingencia.regras import mais_168_horas
from app.contrato_v2.prova import extrair_prova_de_transporte, instante
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.retorno_de_evento import pode_estar_registrado
from app.cte import eventos_prestacao as ev
from app.cte.evento import TIPO_CANCELAMENTO
from app.cte.evento_retorno import CSTAT_DUPLICADO, CSTAT_OCUPA_SEQUENCIA
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.mdfe.evento import TIPO_ENCERRAMENTO
from app.nfe.reconciliacao import consulta_diz_encerrado, foi_cancelada, tem_autorizacao
from app.tributario.aviso_total_dfe import AvisoOut

FONTE_PRAZO = "Ajuste SINIEF 09/2007, cláusula 14ª; MOC CT-e 4.00, Visão Geral §6.2.1, O06 (220)"
FONTE_MDFE = "MOC CT-e 4.00, Visão Geral §6.2.1, Q15 (528)"
FONTE_COMPROVANTE = "MOC CT-e 4.00, Visão Geral §6.2.1, Q16 (862)"


def agora() -> datetime:
    """O relógio do prazo (os testes o fixam)."""
    return datetime.now(UTC)


def _recusa(detalhe: str, proxima_acao: str) -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
        detalhe=f"{detalhe}; nada foi enviado",
        proxima_acao=proxima_acao,
    )


def _aviso_de_prazo(documento: FiscalDocument, *, rotulo: str) -> list[AvisoOut]:
    autorizado_em = instante(extrair_prova_de_transporte(documento.xml_autorizado)["dhRecbto"])
    if autorizado_em is None:
        return []
    prazo = mais_168_horas(autorizado_em)
    if agora() <= prazo:
        return []
    return [
        AvisoOut(
            codigo="CANCELAMENTO_CTE_FORA_DO_PRAZO",
            mensagem=(
                f"o prazo de 168 h para cancelar o {rotulo} terminou em {prazo.isoformat()}: o autorizador "
                "recusa com 220, salvo se a UF receber o pedido extemporâneo ou liberar o prazo. Se vier o "
                "220, peça a liberação à SEFAZ da UF emitente e repita o cancelamento"
            ),
            fonte=FONTE_PRAZO,
        )
    ]


def _comprovante(chave: str, eventos: Sequence[NfeEvento]) -> list[AvisoOut]:
    """Recusa com o comprovante certo; avisa quando o registro dele, ou o cancelamento dele, está sem prova."""

    def sem_prova(tipo: str) -> list[NfeEvento]:
        return [
            item
            for item in eventos
            if item.tipo_evento == tipo
            and (pode_estar_registrado(item) or item.cstat in CSTAT_DUPLICADO)
        ]

    ativos = ev.ativos(
        eventos, ev.TIPO_COMPROVANTE_ENTREGA, ev.TIPO_CANCELAMENTO_COMPROVANTE, "nProtCE"
    )
    talvez_cancelados = ev.protocolos_citados(
        sem_prova(ev.TIPO_CANCELAMENTO_COMPROVANTE), "nProtCE"
    )
    certos = [
        str(item.protocolo_evento)
        for item in ativos
        if item.protocolo_evento not in talvez_cancelados
    ]
    if certos:
        raise _recusa(
            f"rejeição 862: o CT-e {chave} tem comprovante de entrega registrado (protocolo "
            f"{', '.join(certos)}) ({FONTE_COMPROVANTE})",
            f"se o comprovante foi registrado por engano, cancele-o (POST /v1/transportes/cte/{chave}/"
            "comprovante-entrega/cancelar) e repita o cancelamento do CT-e",
        )
    if not ativos and not sem_prova(ev.TIPO_COMPROVANTE_ENTREGA):
        return []
    return [
        AvisoOut(
            codigo="COMPROVANTE_ENTREGA_A_CONFIRMAR",
            mensagem=(
                "há comprovante de entrega deste CT-e, ou o cancelamento dele, sem a prova do autorizador: se o "
                "comprovante estiver registrado, o cancelamento do CT-e volta com 862"
            ),
            fonte=FONTE_COMPROVANTE,
        )
    ]


async def _mdfes(
    db: AsyncSession, documento: FiscalDocument, *, simulado: bool
) -> list[tuple[FiscalDocument, list[NfeEvento]]]:
    """Os MDF-e do tenant, no ambiente do CT-e, que o listam e não estão cancelados, com os eventos de cada um.

    O de simulação grava como homologação e só conta para o CT-e da simulação. Leitura sem trava: é conferência
    antes do envio, e quem decide de fato é o autorizador.
    """
    da_simulacao = exists().where(
        DocumentoV2.fiscal_document_id == FiscalDocument.id, DocumentoV2.ambiente == "simulacao"
    )
    mdfes = (
        await db.scalars(
            select(FiscalDocument)
            .where(
                FiscalDocument.tenant_id == documento.tenant_id,
                FiscalDocument.tipo_documento == TipoDocumento.MDFE,
                FiscalDocument.ambiente == documento.ambiente,
                FiscalDocument.cancelado_em.is_(None),
                FiscalDocument.xml_assinado.contains(f"<chCTe>{documento.chave}</chCTe>"),
                da_simulacao if simulado else ~da_simulacao,
            )
            .order_by(FiscalDocument.chave)
        )
    ).all()
    eventos = (
        await db.scalars(
            select(NfeEvento).where(NfeEvento.fiscal_document_id.in_([item.id for item in mdfes]))
        )
    ).all()
    return [
        (item, [evento for evento in eventos if evento.fiscal_document_id == item.id])
        for item in mdfes
        if not foi_cancelada(item)
    ]


async def _mdfe(db: AsyncSession, documento: FiscalDocument, *, simulado: bool) -> list[AvisoOut]:
    abertos: list[str] = []
    encerrados: list[str] = []
    a_confirmar: list[str] = []
    for mdfe, eventos in await _mdfes(db, documento, simulado=simulado):
        chave = str(mdfe.chave)
        cancelamento_sem_desfecho = consulta_diz_encerrado(mdfe) or any(
            item.tipo_evento == TIPO_CANCELAMENTO
            and (pode_estar_registrado(item) or item.cstat in CSTAT_OCUPA_SEQUENCIA)
            for item in eventos
        )
        if not tem_autorizacao(mdfe):
            # `SEM_CONF`: foi ao autorizador e não se sabe o desfecho. Rejeitado ou só gerado não impede.
            if mdfe.codigo_status == "SEM_CONF":
                a_confirmar.append(chave)
        elif cancelamento_sem_desfecho:
            a_confirmar.append(chave)
        elif any(
            item.tipo_evento == TIPO_ENCERRAMENTO and item.cstat in CSTAT_OCUPA_SEQUENCIA
            for item in eventos
        ):
            encerrados.append(chave)
        else:
            abertos.append(chave)
    if abertos or encerrados:
        partes, acoes = [], []
        if abertos:
            partes.append(f"autorizado {', '.join(abertos)}")
            acoes.append(
                "cancele o MDF-e (POST /v1/transportes/mdfe/{chave}/cancelar; até 24 h, sem encerramento nem "
                "registro de circulação) e repita o cancelamento do CT-e. Se ele já foi cancelado fora daqui, "
                "grave-o com GET /v1/transportes/consulta?documento=mdfe&chave={chave}"
            )
        if encerrados:
            partes.append(f"encerrado {', '.join(encerrados)}")
            acoes.append(
                "o MDF-e encerrado não se cancela (MOC MDF-e 3.00b, K06, rejeição 609), e por isso este CT-e "
                "não pode ser cancelado: trate a correção com a SEFAZ da UF emitente"
            )
        raise _recusa(
            f"rejeição 528: o CT-e {documento.chave} consta no MDF-e {' e no '.join(partes)} ({FONTE_MDFE})",
            ". ".join(acoes),
        )
    if not a_confirmar:
        return []
    return [
        AvisoOut(
            codigo="CTE_EM_MDFE_A_CONFIRMAR",
            mensagem=(
                f"o CT-e consta no MDF-e {', '.join(a_confirmar)}, com a autorização ou o cancelamento sem "
                "desfecho conhecido: se o MDF-e estiver autorizado, o cancelamento do CT-e volta com 528. "
                "Consulte-o em GET /v1/transportes/consulta?documento=mdfe"
            ),
            fonte=FONTE_MDFE,
        )
    ]


async def conferir(
    db: AsyncSession,
    *,
    documento: FiscalDocument,
    rotulo: str,
    eventos: Sequence[NfeEvento],
    pendente: bool,
    simulado: bool,
) -> tuple[AvisoOut, ...]:
    """Recusa o cancelamento que o autorizador rejeita com certeza e devolve os avisos do que vai mesmo assim.

    `pendente`: já há um envio deste cancelamento sem resposta. Ele pode estar registrado, e só a repetição
    resolve: nada é recusado, e sobra o aviso do prazo.
    """
    prazo = _aviso_de_prazo(documento, rotulo=rotulo)
    if pendente:
        return tuple(prazo)
    comprovante = _comprovante(str(documento.chave), eventos)
    mdfe = await _mdfe(db, documento, simulado=simulado)
    return (*prazo, *mdfe, *comprovante)


__all__ = ["agora", "conferir"]
