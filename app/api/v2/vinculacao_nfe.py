"""Eventos de pagamento da NF-e e da NFC-e no `/v2`: `vinculacao_pagamento` (110300) e `cancelamento_vinculacao` (110001).

Atendidos por `POST /v2/{nfe|nfce}/documentos/{referencia}/eventos`, como nos outros DF-e: `documentos.pedir_evento`
entrega estes dois tipos aqui. A linha do tempo, o XML e a reconsulta do evento são as rotas comuns, porque a intenção é a
mesma linha (`NfeEvento`) ligada ao pedido (`EventoV2`) antes da rede.

Quem registra é a SVRS, e a reconsulta pergunta à UF da nota: a ausência lá não prova nada. O pedido sem desfecho só se
resolve com a prova, e a saída é repetir o **mesmo** pedido, que reenvia o mesmo XML na mesma sequência: se o primeiro envio
chegou, a SVRS acusa 573 em vez de registrar outro.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import Response
from fastapi.exceptions import RequestValidationError
from lxml import etree
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v2 import documentos as rotas
from app.api.v2.documentos import travar_linhas
from app.certificates.cofre import ErroCertificado
from app.contrato_v2 import regras
from app.contrato_v2.grupos import TransacaoPagamentoIn
from app.contrato_v2.modelos import EventoModelo, Modelo
from app.contrato_v2.pedido import hash_canonico
from app.contrato_v2.simulador import URL_SIMULADOR, SefazSimulada
from app.core import auditoria
from app.core.ambiente import tp_amb_do_contrato_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.idempotencia import travar
from app.core.resiliencia import executar, registro_padrao
from app.core.retorno_de_evento import (
    Duvida,
    agora,
    concluindo,
    detalhe_do_evento,
    fault_no_evento,
    ligar_pedido,
    registrar_pedido,
    reservar,
    transmitir,
)
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe import vinculacao_pagamento as vinculacao
from app.nfe.evento_servico import CSTAT_JA_REGISTRADO
from app.nfe.identidade import Identidade, do_xml, exigir_certificado_do_emitente
from app.nfe.reconciliacao import foi_cancelada
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.validacao import ErroValidacaoNFe

AUTORIZADOR = "SVRS"
CAMPO_DO_CANCELAMENTO = "idempotencia_vinculacao"


async def _url_svrs(db: AsyncSession, *, ambiente: str, modelo: str) -> str:
    """O `NFeRecepcaoEvento` da SVRS no modelo, a única URL das linhas dela; sem linha (ou com várias), recusa (A4)."""
    if ambiente == "simulacao":
        return URL_SIMULADOR
    urls = set(
        await db.scalars(
            select(WebserviceSefaz.url).where(
                WebserviceSefaz.modelo == modelo,
                WebserviceSefaz.ambiente == tp_amb_do_contrato_v2(ambiente),
                WebserviceSefaz.servico == ServicoSefaz.NFE_RECEPCAO_EVENTO,
                WebserviceSefaz.autorizador == AUTORIZADOR,
            )
        )
    )
    if len(urls) != 1:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=(
                f"sem endpoint único de eventos da SVRS para o modelo {modelo} em {ambiente} ({len(urls)} cadastrado(s)): "
                "a vinculação de pagamento é autorizada na SVRS (NT 2026.011 v1.01, §2.1)"
            ),
        )
    return urls.pop()


def _pagamento(dados: dict[str, str]) -> dict[str, str]:
    """`dados` do 110300, no leiaute do `gPgto` e nas regras P26-10 e P27-10, antes de gravar qualquer coisa."""
    try:
        pagamento = TransacaoPagamentoIn.model_validate(dados).model_dump()
    except ValidationError as exc:
        raise RequestValidationError(
            [{**erro, "loc": ("body", "dados", *erro["loc"])} for erro in exc.errors()]
        ) from exc
    detalhes: list[dict[str, object]] = []
    regras.conferir_transacao(
        lambda _codigo, **detalhe: detalhes.append(detalhe),
        pagamento,
        meio="P26-10",
        recebedor="P27-10",
        onde="gPgto",
    )
    if detalhes:
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe="vinculação de pagamento recusada; veja `detalhes`",
            detalhes=detalhes,
        )
    return pagamento


async def _a_cancelar(db: AsyncSession, registro: DocumentoV2, dados: dict[str, str]) -> NfeEvento:
    """A vinculação **registrada** que o 110001 cancela, pedida pela idempotência dela (1P06-10, 459)."""
    if set(dados) != {CAMPO_DO_CANCELAMENTO}:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"`dados` do cancelamento da vinculação leva só `{CAMPO_DO_CANCELAMENTO}`",
        )
    gravado: NfeEvento | None = await db.scalar(
        select(NfeEvento)
        .join(EventoV2, EventoV2.nfe_evento_id == NfeEvento.id)
        .where(
            EventoV2.documento_id == registro.id,
            EventoV2.idempotencia == dados[CAMPO_DO_CANCELAMENTO],
            EventoV2.estado == "registrado",
            NfeEvento.tipo_evento == vinculacao.TP_VINCULACAO,
        )
    )
    if gravado is None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"não há vinculação de pagamento registrada com a idempotência {dados[CAMPO_DO_CANCELAMENTO]} nesta nota "
                "(NT 2026.011 v1.01, §2.32.3, 1P06-10, rejeição 459)"
            ),
        )
    return gravado


async def _sequencia(
    db: AsyncSession, documento: FiscalDocument, cancelada: NfeEvento | None
) -> int:
    """No 110300, a próxima; no 110001, a da vinculação cancelada (P15), que só pode ser cancelada uma vez."""
    gravados = select(NfeEvento.sequencia).where(NfeEvento.fiscal_document_id == documento.id)
    if cancelada is None:
        do_tipo = gravados.where(NfeEvento.tipo_evento == vinculacao.TP_VINCULACAO)
        sequencia = max(await db.scalars(do_tipo), default=0) + 1
        if sequencia > vinculacao.SEQUENCIA_MAXIMA:
            raise ErroDeCliente(
                CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
                detalhe=f"a nota já tem {vinculacao.SEQUENCIA_MAXIMA} vinculações (nSeqEvento de 1 a 99)",
            )
        return sequencia
    repetido = await db.scalar(
        gravados.where(
            NfeEvento.tipo_evento == vinculacao.TP_CANCELAMENTO_DE_EVENTO,
            NfeEvento.sequencia == cancelada.sequencia,
        )
    )
    if repetido is not None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                "o cancelamento desta vinculação já foi pedido (NT 2026.011 v1.01, §2.32.3, 2P06-10, rejeição 573); "
                "veja a linha do tempo de eventos"
            ),
        )
    return cancelada.sequencia


async def _exigir_pagamento_sem_pendencia(
    db: AsyncSession, documento: FiscalDocument, assinado: bytes
) -> None:
    """O mesmo pagamento com outra `idempotencia`, enquanto o primeiro pedido não tem desfecho, registraria em dobro."""
    pendentes = await db.scalars(
        select(NfeEvento).where(
            NfeEvento.fiscal_document_id == documento.id,
            NfeEvento.tipo_evento == vinculacao.TP_VINCULACAO,
            NfeEvento.cstat.is_(None),
        )
    )
    detalhe = detalhe_do_evento(assinado)
    for pendente in pendentes:
        if detalhe_do_evento(pendente.xml_evento) == detalhe:
            raise ErroDeCliente(
                CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
                detalhe=(
                    f"este pagamento já tem um pedido de vinculação sem desfecho nesta nota (sequência {pendente.sequencia}): "
                    "repita aquele pedido, com a mesma `idempotencia`, ou reconsulte o evento dele"
                ),
            )


async def _a_reenviar(db: AsyncSession, evento: EventoV2) -> NfeEvento | None:
    """A intenção do pedido sem desfecho, se pode ir de novo à rede. Com 573 gravado a sequência já está ocupada na SVRS, e
    o reenvio não traria nada novo; com a reserva vigente, outra requisição está enviando."""
    linha: NfeEvento | None = await db.scalar(
        select(NfeEvento).where(NfeEvento.id == evento.nfe_evento_id, NfeEvento.cstat.is_(None))
    )
    if linha is None or (linha.reservado_ate is not None and linha.reservado_ate > agora()):
        return None
    return linha


async def pedir(
    cfg: Modelo,
    definicao: EventoModelo,
    referencia: str,
    pedido: rotas.EventoV2In,
    response: Response,
    *,
    tenant: Tenant,
    db: AsyncSession,
    transporte_real: TransporteSOAP,
) -> rotas.EventoV2Out:
    tipo = str(definicao.codigo)
    assert isinstance(pedido.dados, dict)  # só o evento de `EVENTOS_REENVIADOS` tem modelo próprio
    pagamento = _pagamento(pedido.dados) if tipo == vinculacao.TP_VINCULACAO else None
    registro = await rotas.registro_obrigatorio(db, tenant, cfg.slug, referencia)
    hash_pedido = hash_canonico(pedido.model_dump(mode="json"))
    await travar(db, tenant.id, f"v2ev:{registro.id}:{pedido.idempotencia}")
    evento: EventoV2 | None = await db.scalar(
        select(EventoV2).where(
            EventoV2.documento_id == registro.id, EventoV2.idempotencia == pedido.idempotencia
        )
    )
    if evento is not None and evento.hash_pedido != hash_pedido:
        raise ErroDeCliente(
            CodigoErro.IDEMPOTENCIA_CONFLITO,
            hash_guardado=evento.hash_pedido,
            hash_recebido=hash_pedido,
        )

    anterior = rotas.pedido_anterior(evento)
    documento = await rotas._documento(db, registro)
    chave = (documento.chave or "") if documento is not None else ""
    trava = f"evento:{chave}:{tipo}"
    if documento is not None:
        await travar(db, tenant.id, trava)
        # O estado que vale é o de depois da trava: o `/v1` pode ter cancelado a nota. O documento e o registro antes do
        # pedido, na ordem da venda: gravá-lo já trava os dois (chave estrangeira).
        await travar_linhas(db, registro)
    reenvio: NfeEvento | None = None
    if evento is not None:
        # Quem gravou o desfecho segurava só a trava do evento.
        await db.refresh(evento)
        if evento.estado != "nao_registrado":
            # Registrado, rejeitado, com 573 ou em envio agora: devolve o que está gravado.
            reenvio = await _a_reenviar(db, evento)
            if reenvio is None:
                response.status_code = 200
                return await rotas._saida_evento(db, evento, ja_existia=True)
    if documento is None or registro.estado != "autorizado" or foi_cancelada(documento):
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"{pedido.tipo} pede documento autorizado e não cancelado; estado atual: {registro.estado}",
        )
    url = await _url_svrs(db, ambiente=registro.ambiente, modelo=str(cfg.codigo))
    tp_amb = tp_amb_do_contrato_v2(registro.ambiente)
    if reenvio is not None:
        linha = reenvio
    else:
        cancelada = None if pagamento is not None else await _a_cancelar(db, registro, pedido.dados)
        sequencia = await _sequencia(db, documento, cancelada)
        xml = etree.fromstring((documento.xml_assinado or "").encode("utf-8"))
        emitente = do_xml(xml) or Identidade("CNPJ", "")
        certificado = await rotas._certificado_ativo(db, tenant)
        exigir_certificado_do_emitente(certificado, emitente)
        novo = vinculacao.assinar(
            tipo=tipo,
            chave=chave,
            autor=emitente.documento,
            tp_amb=tp_amb,
            sequencia=sequencia,
            quando=datetime.now(UTC),
            detalhe=(
                vinculacao.detalhe_da_vinculacao(documento.protocolo or "")
                if cancelada is None
                else vinculacao.detalhe_do_cancelamento(cancelada.protocolo_evento or "")
            ),
            certificado=certificado,
            pagamento=pagamento,
        )
        if cancelada is None:
            await _exigir_pagamento_sem_pendencia(db, documento, novo)
        linha = NfeEvento(
            tenant_id=tenant.id,
            fiscal_document_id=documento.id,
            tipo_evento=tipo,
            sequencia=sequencia,
            xml_evento=novo.decode("utf-8"),
        )
        db.add(linha)

    # Intenção antes da rede: a linha do evento e o pedido do v2, ligados, no mesmo commit que solta as travas.
    dono = reservar(linha)
    await db.flush()
    if evento is None:
        evento = EventoV2(
            tenant_id=tenant.id,
            documento_id=registro.id,
            tipo=pedido.tipo,
            idempotencia=pedido.idempotencia,
            hash_pedido=hash_pedido,
        )
        db.add(evento)
    evento.estado = "situacao_incerta"
    ligar_pedido(evento, linha)
    tentativa = evento.created_at = datetime.now(UTC)
    await db.commit()
    assinado, sequencia = (linha.xml_evento or "").encode("utf-8"), linha.sequencia
    #: O reenvio da tentativa sem resposta pode já estar registrado: a recusa dele fala só dele.
    duvida = Duvida(reenvio is not None)

    async def retomar_trava() -> None:
        await travar(db, tenant.id, trava)

    async def desistir() -> None:
        """Nada saiu. Se a linha nasceu nesta tentativa, `transmitir` a apagou e a `idempotencia` volta a ficar livre; a
        do reenvio continua lá, e o pedido segue sem desfecho."""
        await db.refresh(evento)
        if evento.nfe_evento_id is None:
            await rotas.desfazer_tentativa(
                db, tenant, registro, evento, anterior, tentativa=tentativa
            )
            await db.commit()

    transporte = SefazSimulada() if registro.ambiente == "simulacao" else transporte_real
    try:
        resultado, proc = await transmitir(
            db,
            linha,
            retomar_trava=retomar_trava,
            enviar=lambda: executar(
                registro_padrao,
                rotas._circuito(registro.ambiente, AUTORIZADOR, "evento", str(cfg.codigo)),
                lambda: vinculacao.enviar(
                    transporte,
                    url=url,
                    id_lote=str(int(registro.id.int % 10**15)),
                    assinado=assinado,
                    chave=chave,
                    tipo=tipo,
                    sequencia=sequencia,
                    tp_amb=tp_amb,
                ),
                erros_transitorios=(ErroTransporte,),
            ),
            dono=dono,
            nova=reenvio is None,
            duvida=duvida,
        )
    except ErroCertificado:
        await desistir()
        raise
    except CircuitoAberto as exc:
        await desistir()
        if reenvio is not None:
            raise ErroDeCliente(
                CodigoErro.AUTORIZADOR_INACESSIVEL,
                detalhe=(
                    "a SVRS está fora do ar e este reenvio não saiu; o envio anterior segue sem desfecho. Repita o mesmo "
                    f"pedido em {exc.retry_after_s:.0f}s"
                ),
                pode_ter_sido_processada=True,
                referencia=referencia,
            ) from exc
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
            referencia=referencia,
        ) from exc
    except ErroSefazDefinitivo as exc:
        raise fault_no_evento(exc, referencia=referencia) from exc
    except (ErroTransporte, ErroValidacaoNFe) as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_TIMEOUT,
            detalhe=(
                "a SVRS não respondeu ao evento, ou respondeu fora do leiaute: ele ficou sem desfecho. Reconsulte; se "
                "continuar incerto, repita o MESMO pedido, que reenvia o mesmo evento na mesma sequência"
            ),
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from exc

    async with concluindo(db, linha, retomar_trava, dono):
        await travar_linhas(db, registro)
        await db.refresh(evento, with_for_update=True)
        if proc is not None:
            linha.cstat, linha.motivo = resultado.cstat, resultado.motivo
            linha.protocolo_evento = resultado.protocolo
            linha.proc_evento = proc.decode("utf-8")
            linha.reservado_ate = None
            # A reconsulta pode ter registrado o pedido enquanto esta resposta vinha (e já avisou): nada a regravar.
            if evento.estado != "registrado":
                registrar_pedido(evento, linha, duplicidade="573")
                await rotas.avisar_registrado(db, tenant, registro, evento)
        elif resultado.cstat in CSTAT_JA_REGISTRADO:
            # O 573 não prova este evento: fica incerto, e a reconsulta procura a prova.
            linha.cstat, linha.motivo = resultado.cstat, resultado.motivo
            linha.reservado_ate = None
        elif evento.estado != "registrado":
            evento.rejeicao = {"cStat": resultado.cstat, "xMotivo": resultado.motivo}
            if not duvida.existe:
                # Recusado sem outra tentativa em dúvida: a linha some, e a sequência fica livre.
                evento.estado, evento.nfe_evento_id = "rejeitado", None
                await db.delete(linha)
                await rotas.avisar(
                    db, tenant, registro, tipo_evento="evento.rejeitado", evento=pedido.tipo
                )
        await auditoria.registrar(
            db,
            acao=f"v2.{cfg.slug}.evento",
            recurso_tipo="evento_v2",
            ator=tenant.api_key_prefix,
            tenant_id=tenant.id,
            recurso_id=chave,
            resultado=evento.estado,
            detalhe={
                "chave": chave,
                "tipo_evento": tipo,
                "sequencia": sequencia,
                "cstat": resultado.cstat,
                "idempotency_key": pedido.idempotencia,
            },
        )
        await db.commit()
    return await rotas._saida_evento(db, evento, ja_existia=False)


__all__ = ["pedir"]
