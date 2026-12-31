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

A próxima ação sai do contrato de quem pediu, com endereço e corpo preenchidos. A consulta que grava o que foi feito
fora daqui só existe na `/v1`; o que é de simulação nunca é mandado para lá, porque iria ao autorizador.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contingencia.regras import mais_168_horas
from app.contrato_v2.prova import (
    CSTAT_AUTORIZADA,
    CSTAT_INCERTA,
    CSTAT_PROCESSANDO,
    extrair_prova_de_transporte,
    instante,
)
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.retorno_de_evento import pode_estar_registrado
from app.core.ufs import sigla_de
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


#: O MDF-e foi ao autorizador e não há a prova: aceito sem XML, duplicidade, em processamento ou sem resposta.
_MDFE_SEM_PROVA = CSTAT_AUTORIZADA | CSTAT_INCERTA | CSTAT_PROCESSANDO | {"SEM_CONF"}
#: Rejeições do cancelamento do MDF-e que dizem o que ele já é no autorizador (MOC MDF-e 3.00b, K03 e K06).
_MDFE_JA_CANCELADO = "218"
_MDFE_JA_ENCERRADO = "609"
#: A rejeição 228 (F80) não deixa o MDF-e normal sair com `dhEmi` mais de 24 h atrás, e a 671 exige o CT-e já na base.
_FOLGA_DA_EMISSAO = timedelta(hours=24)
_JUSTIFICATIVA = '"justificativa": "<motivo, de 15 a 255 caracteres>"'


def agora() -> datetime:
    """O relógio do prazo (os testes o fixam)."""
    return datetime.now(UTC)


def _recusa(detalhe: str, proxima_acao: str) -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
        detalhe=f"{detalhe}; nada foi enviado",
        proxima_acao=proxima_acao,
    )


def _consulta(documento: FiscalDocument) -> str:
    """A consulta por chave da `/v1`, que grava o cancelamento, o encerramento e os eventos que o autorizador lista."""
    chave = str(documento.chave)
    return (
        f"GET /v1/transportes/consulta?documento={documento.tipo_documento.value}&chave={chave}"
        f"&uf={sigla_de(chave[:2])}&ambiente={tp_amb(documento.ambiente)}"
    )


def _evento_v2(registro: DocumentoV2, tipo: str, dados: str) -> str:
    return (
        f"POST /v2/{registro.modelo}/documentos/{registro.referencia}/eventos com "
        f'{{"tipo": "{tipo}", "idempotencia": "<nova, de 8 a 64 caracteres>", "dados": {{{dados}}}}}'
    )


async def _registros(
    db: AsyncSession, documentos: Sequence[FiscalDocument]
) -> dict[uuid.UUID, DocumentoV2]:
    """A referência da `/v2` de cada documento que tem uma."""
    achados = await db.scalars(
        select(DocumentoV2).where(
            DocumentoV2.fiscal_document_id.in_([item.id for item in documentos])
        )
    )
    return {item.fiscal_document_id: item for item in achados if item.fiscal_document_id}


def _aviso_de_prazo(documento: FiscalDocument, *, rotulo: str, contrato_v2: bool) -> list[AvisoOut]:
    autorizado_em = instante(extrair_prova_de_transporte(documento.xml_autorizado)["dhRecbto"])
    if autorizado_em is None:
        return []
    prazo = mais_168_horas(autorizado_em)
    if agora() <= prazo:
        return []
    repetir = (
        "repita o cancelamento com outra `idempotencia`" if contrato_v2 else "repita o cancelamento"
    )
    return [
        AvisoOut(
            codigo="CANCELAMENTO_CTE_FORA_DO_PRAZO",
            mensagem=(
                f"o prazo de 168 h para cancelar o {rotulo} terminou em {prazo.isoformat()}: o autorizador "
                "recusa com 220, salvo se a UF receber o pedido extemporâneo ou liberar o prazo. Se vier o "
                f"220, peça a liberação à SEFAZ da UF emitente e {repetir}"
            ),
            fonte=FONTE_PRAZO,
        )
    ]


async def _comprovante(
    db: AsyncSession,
    documento: FiscalDocument,
    eventos: Sequence[NfeEvento],
    *,
    contrato_v2: bool,
    simulado: bool,
) -> list[AvisoOut]:
    """Recusa com o comprovante certo; avisa quando o registro dele, ou o cancelamento dele, está sem prova."""

    def sem_prova(tipo: str) -> list[NfeEvento]:
        return [
            item
            for item in eventos
            if item.tipo_evento == tipo
            and (pode_estar_registrado(item) or item.cstat in CSTAT_DUPLICADO)
        ]

    chave = str(documento.chave)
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
        registro = (await _registros(db, [documento])).get(documento.id) if contrato_v2 else None
        pedidos = [
            _evento_v2(
                registro, "cancelamento_comprovante", f'"protocolo_comprovante": "{protocolo}"'
            )
            if registro
            else f"POST /v1/transportes/cte/{chave}/comprovante-entrega/cancelar com "
            f'{{"protocolo_comprovante": "{protocolo}"}}'
            for protocolo in certos
        ]
        acao = (
            "se o comprovante foi registrado por engano, cancele-o e repita o cancelamento do CT-e: "
            + "; ".join(pedidos)
        )
        if not simulado:
            acao += f". Se ele já foi cancelado fora daqui, grave o cancelamento com {_consulta(documento)}"
        raise _recusa(
            f"rejeição 862: o CT-e {chave} tem comprovante de entrega registrado (protocolo "
            f"{', '.join(certos)}) ({FONTE_COMPROVANTE})",
            acao,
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
    # A janela usa o índice (tenant, emitido_em) e poupa o `LIKE` no histórico inteiro.
    desde = (
        [FiscalDocument.emitido_em >= documento.emitido_em - _FOLGA_DA_EMISSAO]
        if documento.emitido_em
        else []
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
                *desde,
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


async def _mdfe(
    db: AsyncSession, documento: FiscalDocument, *, contrato_v2: bool, simulado: bool
) -> list[AvisoOut]:
    abertos: list[FiscalDocument] = []
    encerrados: list[FiscalDocument] = []
    #: (MDF-e, `True` quando só a consulta da `/v1` grava o que falta: documento autorizado e nada em aberto aqui)
    a_confirmar: list[tuple[FiscalDocument, bool]] = []
    for mdfe, eventos in await _mdfes(db, documento, simulado=simulado):
        cancelamentos = [item for item in eventos if item.tipo_evento == TIPO_CANCELAMENTO]
        # Registrado (135, 134, 136) grava `cancelado_em` na mesma transação, e o MDF-e nem chega aqui.
        sem_resposta = any(
            pode_estar_registrado(item) or item.cstat in CSTAT_OCUPA_SEQUENCIA
            for item in cancelamentos
        )
        rejeicoes = {item.cstat for item in cancelamentos}
        if not tem_autorizacao(mdfe):
            # Rejeitado ou só gerado não impede.
            if mdfe.codigo_status in _MDFE_SEM_PROVA:
                a_confirmar.append((mdfe, False))
        elif sem_resposta:
            a_confirmar.append((mdfe, False))
        elif consulta_diz_encerrado(mdfe) or _MDFE_JA_CANCELADO in rejeicoes:
            a_confirmar.append((mdfe, True))
        elif _MDFE_JA_ENCERRADO in rejeicoes or any(
            item.tipo_evento == TIPO_ENCERRAMENTO and item.cstat in CSTAT_OCUPA_SEQUENCIA
            for item in eventos
        ):
            encerrados.append(mdfe)
        else:
            abertos.append(mdfe)
    citados = [*abertos, *encerrados, *(mdfe for mdfe, _ in a_confirmar)]
    registros = await _registros(db, citados) if contrato_v2 else {}

    def cancelar(mdfe: FiscalDocument) -> str:
        registro = registros.get(mdfe.id)
        if registro:
            return _evento_v2(registro, "cancelamento", _JUSTIFICATIVA)
        return f"POST /v1/transportes/mdfe/{mdfe.chave}/cancelar com {{{_JUSTIFICATIVA}}}"

    if abertos or encerrados:
        partes, acoes = [], []
        if abertos:
            partes.append(f"autorizado {', '.join(str(item.chave) for item in abertos)}")
            acoes.append(
                "cancele o MDF-e (até 24 h, sem encerramento nem registro de circulação) e repita o "
                f"cancelamento do CT-e: {'; '.join(cancelar(item) for item in abertos)}"
            )
            if not simulado:
                consultas = "; ".join(_consulta(item) for item in abertos)
                acoes.append(
                    f"Se ele já foi cancelado fora daqui, grave o cancelamento com {consultas}"
                )
        if encerrados:
            partes.append(f"encerrado {', '.join(str(item.chave) for item in encerrados)}")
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

    def conferir_mdfe(mdfe: FiscalDocument, so_na_consulta: bool) -> str:
        registro = registros.get(mdfe.id)
        if registro and (simulado or not so_na_consulta):
            return f"POST /v2/{registro.modelo}/documentos/{registro.referencia}/reconsultar"
        return _consulta(mdfe)

    return [
        AvisoOut(
            codigo="CTE_EM_MDFE_A_CONFIRMAR",
            mensagem=(
                f"o CT-e consta no MDF-e {', '.join(str(mdfe.chave) for mdfe, _ in a_confirmar)}, com a "
                "autorização ou o cancelamento sem prova aqui: se o MDF-e estiver autorizado, o cancelamento do "
                f"CT-e volta com 528. Confira com {'; '.join(conferir_mdfe(*item) for item in a_confirmar)}"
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
    contrato_v2: bool,
    simulado: bool,
) -> tuple[AvisoOut, ...]:
    """Recusa o cancelamento que o autorizador rejeita com certeza e devolve os avisos do que vai mesmo assim.

    `pendente`: já há um envio deste cancelamento sem resposta. Ele pode estar registrado, e só a repetição
    resolve: nada é recusado, e sobra o aviso do prazo.
    """
    prazo = _aviso_de_prazo(documento, rotulo=rotulo, contrato_v2=contrato_v2)
    if pendente:
        return tuple(prazo)
    comprovante = await _comprovante(
        db, documento, eventos, contrato_v2=contrato_v2, simulado=simulado
    )
    mdfe = await _mdfe(db, documento, contrato_v2=contrato_v2, simulado=simulado)
    return (*prazo, *mdfe, *comprovante)


__all__ = ["agora", "conferir"]
