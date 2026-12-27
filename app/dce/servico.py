"""Fluxos da DC-e com banco: gerar, transmitir, consultar, status e cancelar. Usados pela rota v1 e pelo `/v2/dce`.

Ordem da emissão, e por que ela importa:

1. **conferência** do pedido (`app.dce.pedido.conferir`), sem efeito colateral;
2. **certificado** de quem assina: CNPJ-base igual ao do marketplace, da transportadora ou do usuário emitente na
   emissão própria (Anexo I, F03/F05/F05a, rejeições 213/224/223; ADR 0030, item 2);
3. **número** reservado por CNPJ do assinante, série e ambiente (`app.dfe_servicos.numeracao`), na mesma transação;
4. **gera, assina e valida** no XSD; fora do leiaute é `REGRA_LEIAUTE` e o rollback devolve o número;
5. o documento é gravado **em voo** (`SEM_CONF` e `EM_VOO`, com commit) imediatamente antes da rede, dentro do
   circuito: com o circuito aberto nada saiu e nada foi confirmado; se a conexão cai depois de enviar, a DC-e existe
   aqui, com o XML assinado, e a consulta pela chave resolve o desfecho — reenviar às cegas pode duplicar;
6. **transmite**, confere o `retDCe` no XSD e só grava autorizada com `protDCe` desta chave e deste ambiente, `nProt`
   de 16 dígitos e `dceProc` válido; `cStat` 100 sem essa prova ou veredito de outra DC-e fica `SEM_CONF` (sem
   prova), e a duplicidade (451, 452 e 453) fica com o código dela, também sem confirmação. `SEM_CONF` é rótulo interno: nunca sai como `cStat`.

Toda gravação que depende da resposta da rede relê o documento **com trava** depois dela (`reler`): outra requisição
pode ter autorizado ou cancelado a DC-e enquanto esta esperava, e a prova gravada não é trocada.

**Cancelamento**: a intenção é gravada e **reservada** por 3 minutos (`app.core.retorno_de_evento`), o commit solta a
trava antes da rede, e ela volta depois, com a linha relida. Aceito só com o `procEventoDCe` válido no XSD e com o
ambiente, a chave, o tipo, a sequência e o protocolo do retorno iguais aos enviados; a duplicidade (573) sem essa prova
**não é aceite**, e a consulta (que lista os eventos) a traz. A consulta que responde 101 sem o evento com prova deixa
a DC-e sem confirmação: nem autorizada, nem cancelada (`encerrada_sem_prova`).

**Número reaproveitado** (tentativa nova do `/v2`): só na mesma identidade (CNPJ do assinante, série e ambiente) e com
a prova de que o autorizador não guardou a anterior — rejeição desta DC-e, 217 da consulta ou nada enviado.

**Contingência off-line** (`tpEmis` 2, Visão Geral §7): a DC-e nasce com o `sign` no QR Code e com a linha de
`documentos_contingencia` (prazo até o fim do primeiro dia útil seguinte); não vai ao autorizador agora. A transmissão
é a posterior, com a mesma chave, por `/v1/contingencia/{chave}/transmitir`.

Produção fica **desligada por padrão**, por tenant: exige o modelo `dce` habilitado pelo operador
(`tenants.producao_modelos`) **e** o escopo `producao` na chave de API (mesma regra do `/v2`, ONB-070/074).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from lxml import etree
from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.contingencia import servico as contingencia_servico
from app.contingencia.assinatura import assinar_chave
from app.core import auditoria
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.retorno_de_evento import (
    EM_VOO,
    RESERVA_DA_EMISSAO,
    Duvida,
    RetornoSemProva,
    concluindo,
    exigir_sem_reserva_vigente,
    foto_do_desfecho,
    reservar,
)
from app.core.retorno_de_evento import transmitir as transmitir_reservado
from app.core.ufs import codigo_de
from app.db.documento_travado import fechar_fatura, reler_com_trava
from app.db.models.enums import AmbienteFiscal, StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.dce import MODELO, ErroDCe, consulta, evento, gerador, servicos, xsd
from app.dce.autorizacao import (
    CSTAT_AUTORIZADA,
    CSTAT_INCERTA,
    RespostaForaDoLeiaute,
    ResultadoDCe,
    conferir_retorno,
    enviar,
    montar_proc,
)
from app.dce.pedido import DocumentoDCeIn, EmissorDCeIn, Totais, cnpj_assinante
from app.dfe_servicos import numeracao
from app.nfe.reconciliacao import foi_cancelada, tem_autorizacao
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from notasbr.cadastros import mesma_raiz, mesmo_cnpj, raiz_cnpj
from notasbr.chave import cnpj_da_chave

logger = logging.getLogger(__name__)

#: Valor do modelo em `tenants.producao_modelos` (o mesmo slug do `/v2`).
SLUG = "dce"
SEM_CONFIRMACAO = "SEM_CONF"
#: SOAP Fault: o autorizador recusou o envelope. Não prova que a DC-e ficou de fora: o número não volta e a fatura
#: fica pendente até a consulta.
RECUSA_ENVELOPE = "FAULT"
#: Cancelamento registrado com prova (mesmo marcador da NF-e): a DC-e deixa de ser "autorizada viva".
CANCELADA = "CANCELADA"
SEM_RESPOSTA = "sem resposta válida do autorizador: consulte a chave antes de reenviar"


def circuito_nacional(servico: str, *, ambiente: AmbienteFiscal | str) -> str:
    """Circuito do autorizador: um só, nacional, por ambiente (ADR 0030, item 5)."""
    return chave_sefaz("AN", servico, ambiente=ambiente, modelo=MODELO)


def recusa_de_leiaute(exc: ErroDCe) -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.REGRA_LEIAUTE,
        detalhe=str(exc),
        detalhes=[{"regra": exc.regra, "recebido": str(exc)[:500]}],
    )


async def certificado_do_assinante(db: AsyncSession, tenant: Tenant, cnpj: str):
    """Certificado ativo do tenant, com o CNPJ-base de quem assina a DC-e (F03, F05, F05a)."""
    registro = await certificados.ativo(db, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: a DC-e é assinada por quem a emite",
        )
    certificado = await certificados.abrir_para_uso(db, registro, operacao="assinatura")
    do_certificado = getattr(certificado, "cnpj", None)
    if not mesma_raiz(do_certificado, cnpj):
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE,
            detalhe=(
                f"CNPJ-base do certificado {raiz_cnpj(do_certificado) or 'ausente'} ≠ CNPJ-base de quem assina a DC-e "
                f"{raiz_cnpj(cnpj)} (Manual DC-e, Anexo I, F03/F05/F05a, rejeições 213/224/223)"
            ),
        )
    return certificado


async def gerar_documento(
    db: AsyncSession,
    *,
    tenant: Tenant,
    emissor: EmissorDCeIn,
    documento: DocumentoDCeIn,
    totais: Totais,
    serie: int,
    ambiente: AmbienteFiscal,
    dh_emissao: datetime,
    certificado,
    numero: int | None = None,
    contingencia: bool = False,
    invoice_id: uuid.UUID | None = None,
) -> FiscalDocument:
    """Reserva o número (ou usa o dado), gera, assina, valida e acrescenta o documento à sessão (sem commit).

    `invoice_id` é a fatura da `Idempotency-Key` da emissão v1."""
    tp = tp_amb(ambiente)
    cnpj = cnpj_assinante(emissor, documento.emit)
    if numero is None:
        numero = await numeracao.reservar(
            db, tenant.id, modelo=MODELO, cnpj=cnpj, serie=serie, ambiente=tp
        )
    identificacao = gerador.Identificacao(
        serie=serie,
        numero=numero,
        cdc=gerador.cdc_aleatorio(numero),
        ambiente=tp,
        dh_emissao=dh_emissao,
        tp_emis=gerador.TP_EMIS_OFFLINE if contingencia else gerador.TP_EMIS_NORMAL,
    )
    uf = documento.emit.enderEmit.UF
    try:
        chave, xml = gerador.gerar_assinado(
            emissor,
            documento,
            identificacao,
            certificado,
            cuf=codigo_de(uf),
            vdc=totais.vDC,
            sign=(lambda chave: assinar_chave(chave, certificado)) if contingencia else None,
        )
    except ErroDCe as exc:
        raise recusa_de_leiaute(exc) from exc
    gravado = FiscalDocument(
        tenant_id=tenant.id,
        tipo_documento=TipoDocumento.DCE,
        ambiente=ambiente,
        chave=chave,
        numero=str(numero),
        serie=str(serie),
        invoice_id=invoice_id,
        xml_assinado=xml.decode("utf-8"),
        emitido_em=datetime.now(UTC),
    )
    db.add(gravado)
    await db.flush()
    if contingencia:
        contingencia_servico.registrar(
            db,
            documento=gravado,
            modelo=MODELO,
            tp_emis=gerador.TP_EMIS_OFFLINE,
            uf=uf,
            ambiente=tp,
            emitido_em=dh_emissao,
        )
        await db.flush()
    return gravado


async def reler(db: AsyncSession, documento: FiscalDocument) -> None:
    """Trava o documento até o fim da transação e traz o que está gravado agora (no mesmo objeto da sessão)."""
    await _travar_documento(db, documento.tenant_id, documento.id, documento.chave or "")


async def _travar_documento(
    db: AsyncSession, tenant_id: uuid.UUID, documento_id: uuid.UUID, chave: str
) -> None:
    if await reler_com_trava(db, tenant_id, FiscalDocument.id == documento_id) is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO, detalhe=f"a DC-e {chave} não existe mais"
        )


def fechado(documento: FiscalDocument) -> bool:
    """Autorização (ou cancelamento) já gravada: nenhuma resposta posterior a troca."""
    return tem_autorizacao(documento) or foi_cancelada(documento)


def em_voo(documento: FiscalDocument) -> bool:
    """A emissão gravou a DC-e e ainda espera o autorizador; vencida a reserva, o processo caiu no meio."""
    return (
        documento.codigo_status == SEM_CONFIRMACAO
        and documento.mensagem_status == EM_VOO
        and datetime.now(UTC) - documento.updated_at < RESERVA_DA_EMISSAO
    )


def encerrada_sem_prova(documento: FiscalDocument) -> bool:
    """O autorizador disse 101 e o evento com prova ainda não está gravado: nem autorizada, nem cancelada."""
    return documento.codigo_status == consulta.CSTAT_CANCELADA and not foi_cancelada(documento)


def sem_confirmacao(documento: FiscalDocument) -> bool:
    """Sem desfecho comprovado: consultar antes de reenviar. Envio sem resposta válida, SOAP Fault (recusa do envelope,
    não veredito sobre a DC-e), duplicidade ou 101 sem prova."""
    if encerrada_sem_prova(documento):
        return True
    return not fechado(documento) and documento.codigo_status in CSTAT_INCERTA | {
        SEM_CONFIRMACAO,
        RECUSA_ENVELOPE,
    }


def numero_reaproveitavel(
    documento: FiscalDocument, *, cnpj: str, serie: int, ambiente: AmbienteFiscal
) -> int | None:
    """Número da tentativa anterior; `None` (número novo) se ela é de outro assinante, série ou ambiente.

    Sem a prova de que o autorizador não guardou a DC-e anterior, nem o número volta nem se emite outra: é
    `TENTATIVA_ANTERIOR_NAO_FINAL`, e a reconsulta decide.
    """
    if fechado(documento) or sem_confirmacao(documento):
        raise ErroDeCliente(
            CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL,
            detalhe=(
                "sem prova de que o autorizador não guardou esta DC-e: reconsulte; só a rejeição ou "
                "o 217 liberam uma tentativa nova"
            ),
        )
    mesma_identidade = (
        mesmo_cnpj(cnpj_da_chave(documento.chave), cnpj)
        and documento.serie == str(serie)
        and AmbienteFiscal(documento.ambiente) == ambiente
    )
    return int(documento.numero or 0) if mesma_identidade else None


async def _fechar_fatura(db: AsyncSession, documento: FiscalDocument) -> None:
    """Fatura da `Idempotency-Key` no estado do documento; sem desfecho ela continua pendente."""
    if foi_cancelada(documento):
        status = StatusFatura.CANCELADA
    elif tem_autorizacao(documento):
        status = StatusFatura.AUTORIZADA
    elif documento.codigo_status is None or sem_confirmacao(documento):
        return
    else:
        status = StatusFatura.REJEITADA
    await fechar_fatura(db, documento, status)


async def _anotar_falha(
    db: AsyncSession, documento: FiscalDocument, *, codigo: str, mensagem: str
) -> None:
    """Envio sem veredito: anota, salvo se outra requisição já fechou o documento (sem commit)."""
    await reler(db, documento)
    if fechado(documento):
        return
    documento.codigo_status = codigo
    documento.mensagem_status = mensagem[:500]
    await _fechar_fatura(db, documento)
    await db.flush()


def _ambiente(documento: FiscalDocument) -> str:
    return tp_amb(AmbienteFiscal(documento.ambiente))


def _autoriza(documento: FiscalDocument, resultado: ResultadoDCe) -> bool:
    return resultado.autoriza(chave=documento.chave or "", tp_amb=_ambiente(documento))


def _proc(documento: FiscalDocument, resultado: ResultadoDCe) -> str | None:
    """`dceProc` validado no XSD; `protDCe` que não monta um processado válido não é prova."""
    assert resultado.protocolo_xml is not None  # só chamado com `autorizada`, que exige o protDCe
    try:
        return montar_proc(
            (documento.xml_assinado or "").encode("utf-8"), resultado.protocolo_xml
        ).decode("utf-8")
    except ErroDCe:
        return None


async def transmitir(
    db: AsyncSession,
    documento: FiscalDocument,
    *,
    transporte: TransporteSOAP,
    url: str,
    circuito: str | None = None,
    antes_de_enviar: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """Grava a DC-e em voo (commit), envia e anota o desfecho nela (sem commit). `antes_de_enviar` roda depois do commit,
    na transação do envio: o que ele levantar impede a transmissão.

    Levanta `CircuitoAberto` (nada saiu e nada foi confirmado no banco), `ErroSefazDefinitivo` (SOAP Fault) e
    `ErroTransporte` (sem resposta válida), os dois últimos já anotados. Resposta que chega depois de outra requisição
    fechar o documento não muda nada nele.
    """
    assinada = (documento.xml_assinado or "").encode("utf-8")

    async def chamada():
        # Só quando o envio vai acontecer: circuito aberto não chega aqui.
        documento.codigo_status = SEM_CONFIRMACAO
        documento.mensagem_status = EM_VOO
        await db.commit()
        if antes_de_enviar is not None:
            await antes_de_enviar()
        return await enviar(transporte, url=url, dce_assinada=assinada)

    try:
        resposta = await executar(
            registro_padrao,
            circuito or circuito_nacional("dce", ambiente=documento.ambiente),
            chamada,
            erros_transitorios=(ErroTransporte,),
        )
        resultado = conferir_retorno(resposta.elemento)
    except ErroSefazDefinitivo as exc:
        await _anotar_falha(db, documento, codigo=RECUSA_ENVELOPE, mensagem=str(exc))
        raise
    except ErroTransporte:
        await _anotar_falha(db, documento, codigo=SEM_CONFIRMACAO, mensagem=SEM_RESPOSTA)
        raise
    await reler(db, documento)
    if fechado(documento):
        return
    proc = _proc(documento, resultado) if _autoriza(documento, resultado) else None
    if proc is not None:
        documento.codigo_status = resultado.cstat
        documento.mensagem_status = (resultado.motivo or "")[:500] or None
        documento.xml_autorizado = proc
        documento.protocolo = resultado.protocolo
    elif resultado.cstat not in CSTAT_INCERTA and (
        resultado.cstat in CSTAT_AUTORIZADA
        or resultado.alheia(chave=documento.chave or "", tp_amb=_ambiente(documento))
    ):
        # 100 sem protocolo desta chave/ambiente ou veredito de outra DC-e: sem prova; a consulta resolve.
        documento.codigo_status = SEM_CONFIRMACAO
        documento.mensagem_status = (
            f"autorizador respondeu {resultado.cstat} sem prova desta DC-e: consulte a chave"
        )
    else:
        # Rejeição, ou a duplicidade com o código dela (`sem_confirmacao`).
        documento.codigo_status = resultado.cstat[:10]
        documento.mensagem_status = (resultado.motivo or "")[:500] or None
    await _fechar_fatura(db, documento)
    await db.flush()


async def consultar(
    db: AsyncSession, documento: FiscalDocument, *, transporte: TransporteSOAP, url: str
) -> consulta.Situacao:
    """Consulta a situação e completa a prova quando o autorizador a tiver (sem commit).

    DC-e sem desfecho que o autorizador lista como autorizada ganha o `dceProc`; o cancelamento listado com prova é
    gravado e a marca cancelada; 101 sem esse evento a deixa sem confirmação; 217 registra que ela não consta (salvo
    com a emissão em voo ou nunca transmitida). Nada que já tem prova é trocado.
    """
    situacao = await consulta.consultar(
        transporte, url=url, chave=documento.chave or "", tp_amb=_ambiente(documento)
    )
    await reler(db, documento)
    autorizacao = situacao.autorizacao
    if not tem_autorizacao(documento):
        proc = _proc(documento, autorizacao) if _autoriza(documento, autorizacao) else None
        if proc is not None:
            documento.xml_autorizado = proc
            documento.protocolo = autorizacao.protocolo
            documento.codigo_status = autorizacao.cstat
            documento.mensagem_status = autorizacao.motivo
        elif (
            situacao.cstat == consulta.CSTAT_NAO_CONSTA
            and documento.codigo_status is not None
            and not em_voo(documento)
        ):
            documento.codigo_status = situacao.cstat
            documento.mensagem_status = situacao.motivo
    if tem_autorizacao(documento):
        await _prova_do_cancelamento(db, documento, situacao)
        if situacao.cstat == consulta.CSTAT_CANCELADA and not foi_cancelada(documento):
            documento.codigo_status = situacao.cstat
            documento.mensagem_status = situacao.motivo
    await _fechar_fatura(db, documento)
    await db.flush()
    return situacao


def _marcar_cancelada(documento: FiscalDocument, motivo: str | None) -> None:
    documento.codigo_status = CANCELADA
    documento.mensagem_status = (motivo or "")[:500] or None
    documento.cancelado_em = documento.cancelado_em or datetime.now(UTC)


async def _prova_do_cancelamento(
    db: AsyncSession, documento: FiscalDocument, situacao: consulta.Situacao
) -> None:
    """O `procEventoDCe` do cancelamento que a consulta lista é gravado (também o pedido fora daqui) e marca a DC-e.

    Só o que passa pela conferência da resposta direta (`evento.prova_listada`): pedido e retorno desta DC-e.
    """
    registro = await db.scalar(
        select(NfeEvento)
        .where(
            NfeEvento.fiscal_document_id == documento.id,
            NfeEvento.tipo_evento == evento.TIPO_CANCELAMENTO,
        )
        .with_for_update()
    )
    if registro is not None and registro.proc_evento is not None:
        return
    for item in situacao.eventos:
        try:
            resultado, pedido = evento.prova_listada(
                item,
                chave=documento.chave or "",
                ambiente=_ambiente(documento),
                protocolo=documento.protocolo,
            )
        except evento.EventoSemProva as exc:
            # Para o diagnóstico: o id interno e o campo, sem o valor (a chave embute o CNPJ).
            logger.warning(
                "dce_evento_da_consulta_sem_prova",
                extra={"documento_id": str(documento.id), "campo": exc.campo},
            )
            continue
        if registro is None:
            registro = _novo_cancelamento(documento)
            db.add(registro)
        registro.cstat = resultado.cstat
        registro.motivo = resultado.motivo
        registro.protocolo_evento = resultado.protocolo
        registro.xml_evento = pedido.decode("utf-8")
        registro.proc_evento = item.decode("utf-8")
        _marcar_cancelada(documento, resultado.motivo)
        return


def _novo_cancelamento(documento: FiscalDocument) -> NfeEvento:
    return NfeEvento(
        tenant_id=documento.tenant_id,
        fiscal_document_id=documento.id,
        tipo_evento=evento.TIPO_CANCELAMENTO,
        sequencia=evento.SEQUENCIA_CANCELAMENTO,
    )


async def status(
    transporte: TransporteSOAP, *, ambiente: AmbienteFiscal, uf: str, url: str | None = None
) -> consulta.StatusServico:
    """Status do serviço (§5.3) para a UF do emitente; sem efeito no banco."""
    tp = tp_amb(ambiente)

    async def chamada():
        return await consulta.status(
            transporte,
            url=url or servicos.url(servicos.STATUS, tp_amb=tp),
            tp_amb=tp,
            cuf=codigo_de(uf),
        )

    return await executar(
        registro_padrao,
        circuito_nacional("dce", ambiente=ambiente),
        chamada,
        erros_transitorios=(ErroTransporte,),
    )


# ------------------------------------------------------------------------------------------- cancelamento


@dataclass(frozen=True, slots=True)
class Cancelamento:
    registro: NfeEvento
    #: Registrado com prova (`procEventoDCe`). Na DC-e o aceite é o cancelamento (Visão Geral §3.1).
    aceito: bool
    #: O evento já estava registrado aqui, ou o autorizador acusou a duplicidade (573).
    duplicado: bool
    #: O que o autorizador respondeu a este envio (o do registro, quando nada foi enviado).
    cstat: str | None
    motivo: str | None
    #: Recusa da repetição de tentativa sem resposta ou em 573: não diz se a anterior foi registrada, e o registro segue
    #: sem desfecho.
    desfecho_pendente: bool = False


def _ja_cancelada(registro: NfeEvento) -> Cancelamento:
    return Cancelamento(
        registro, aceito=True, duplicado=True, cstat=registro.cstat, motivo=registro.motivo
    )


def trava_do_cancelamento(chave: str | None) -> str:
    """A trava do evento, tomada antes das linhas do documento e do registro (`app.contrato_v2.venda.ORDEM_DAS_TRAVAS`)."""
    return f"evento:dce:{chave}:{evento.TIPO_CANCELAMENTO}"


async def cancelar(
    db: AsyncSession,
    *,
    tenant: Tenant,
    documento: FiscalDocument,
    justificativa: str,
    transporte: TransporteSOAP,
    url: str,
    circuito: str | None = None,
    ao_registrar_intencao: Callable[[NfeEvento], None] | None = None,
) -> Cancelamento:
    """Registra o cancelamento (110111, sequência 1) e grava a prova. Commit próprio.

    A intenção é gravada e reservada (commit) antes da rede, que corre sem trava. Já registrado com prova, devolve o
    gravado sem chamar o autorizador. `ao_registrar_intencao` roda antes do commit da intenção, na mesma transação.
    """
    # Identidade lida antes: um rollback do comum expira os objetos da sessão.
    tenant_id, ator, chave = tenant.id, tenant.api_key_prefix, documento.chave or ""
    documento_id = documento.id
    trava = trava_do_cancelamento(chave)
    do_cancelamento = (
        select(NfeEvento)
        .where(
            NfeEvento.fiscal_document_id == documento_id,
            NfeEvento.tipo_evento == evento.TIPO_CANCELAMENTO,
        )
        .with_for_update()
    )

    async def retomar() -> None:
        # A consulta grava a prova sem passar pela trava do evento: documento e evento são travados aqui, na ordem dela.
        await travar(db, tenant_id, trava)
        await _travar_documento(db, tenant_id, documento_id, chave)
        await db.scalar(do_cancelamento)

    await retomar()
    registro = await db.scalar(do_cancelamento)
    if registro is not None and registro.proc_evento is not None:
        if ao_registrar_intencao is not None:
            ao_registrar_intencao(registro)
        return _ja_cancelada(registro)
    if (
        not documento.protocolo
        or not documento.xml_autorizado
        or foi_cancelada(documento)
        or encerrada_sem_prova(documento)
    ):
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe="cancelamento pede DC-e autorizada e não cancelada (Visão Geral §5.5.3, rejeição 580)",
        )
    exigir_sem_reserva_vigente(registro)
    autor = evento.autor_da_dce((documento.xml_assinado or "").encode("utf-8"))
    certificado = await certificado_do_assinante(db, tenant, autor.cnpj)
    ambiente = _ambiente(documento)
    try:
        assinado = evento.assinar(
            evento.montar_cancelamento(
                chave=chave,
                autor=autor,
                protocolo=documento.protocolo,
                justificativa=justificativa,
                tp_amb=ambiente,
                momento=datetime.now(UTC),
            ),
            certificado,
        )
    except ErroDCe as exc:
        raise recusa_de_leiaute(exc) from exc
    registro = registro or _novo_cancelamento(documento)
    novo = inspect(registro).transient
    # Tentativa anterior sem resposta, ou que o 573 disse existir: o cancelamento pode estar registrado.
    duvida = Duvida(not novo and registro.cstat in (None, evento.CSTAT_DUPLICADO))
    recusada: dict[str, Any] | None = None
    if not duvida.existe:
        recusada = None if novo else foto_do_desfecho(registro)
        registro.motivo = None
        registro.xml_evento = assinado.decode("utf-8")
    registro.cstat = None
    db.add(registro)
    await db.flush()
    if ao_registrar_intencao is not None:
        ao_registrar_intencao(registro)
    dono = reservar(registro)
    await db.commit()

    async def enviar_evento() -> tuple[evento.ResultadoEvento, bytes | None]:
        resposta = await executar(
            registro_padrao,
            circuito or circuito_nacional("dce-evento", ambiente=ambiente),
            lambda: evento.enviar(transporte, url=url, evento_assinado=assinado),
            erros_transitorios=(ErroTransporte,),
        )
        try:
            return _desfecho_do_evento(resposta.elemento, assinado, chave=chave, ambiente=ambiente)
        except ErroDCe as exc:
            raise RetornoSemProva(
                detalhe=f"o retorno não prova o evento enviado ({exc}); consulte a DC-e para gravar o desfecho",
                elemento=resposta.elemento,
            ) from exc

    try:
        resultado, proc = await transmitir_reservado(
            db,
            registro,
            retomar_trava=retomar,
            enviar=enviar_evento,
            dono=dono,
            nova=novo,
            recusada=recusada,
            duvida=duvida,
        )
    except ErroDeCliente as exc:
        if exc.codigo is not CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO:
            raise
        # A consulta (ou outro envio) concluiu o evento enquanto esta aguardava: com prova, a resposta é a dela.
        await db.refresh(registro)
        await db.refresh(documento)
        await db.refresh(tenant)
        if registro.proc_evento is None:
            raise
        return _ja_cancelada(registro)
    duplicado = resultado.cstat == evento.CSTAT_DUPLICADO
    # A recusa da repetição fala só dela: o registro segue sem desfecho, com o XML que tinha.
    em_duvida = duvida.existe and proc is None and not duplicado
    async with concluindo(db, registro, retomar, dono):
        if not em_duvida:
            registro.reservado_ate = None
            registro.cstat = resultado.cstat
            registro.motivo = resultado.motivo
        if proc is not None:
            registro.xml_evento = assinado.decode("utf-8")
            registro.protocolo_evento = resultado.protocolo
            registro.proc_evento = proc.decode("utf-8")
            _marcar_cancelada(documento, resultado.motivo)
            await _fechar_fatura(db, documento)
        await auditoria.registrar(
            db,
            acao="dce.evento",
            recurso_tipo=SLUG,
            recurso_id=chave,
            ator=ator,
            tenant_id=tenant_id,
            resultado=resultado.cstat,
            detalhe={
                "chave": chave,
                "tipo_evento": evento.TIPO_CANCELAMENTO,
                "aceito": proc is not None,
            },
        )
        await db.commit()
    return Cancelamento(
        registro,
        aceito=proc is not None,
        duplicado=duplicado,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        desfecho_pendente=em_duvida,
    )


def _desfecho_do_evento(
    retorno: etree._Element, assinado: bytes, *, chave: str, ambiente: str
) -> tuple[evento.ResultadoEvento, bytes | None]:
    """Resultado do `retEventoDCe` (válido no XSD) e o `procEventoDCe`, que só existe com a prova do registro."""
    xsd.validar(retorno, "retEventoDCe_v1.00.xsd")
    resultado = evento.interpretar_retorno(retorno)
    campo = resultado.divergente(chave=chave, ambiente=ambiente)
    if campo is not None:
        raise ErroDCe(f"{campo} ausente ou diferente do enviado")
    return resultado, evento.montar_proc(assinado, retorno) if resultado.registrado else None


__all__ = [
    "CANCELADA",
    "RECUSA_ENVELOPE",
    "SEM_CONFIRMACAO",
    "SLUG",
    "Cancelamento",
    "RespostaForaDoLeiaute",
    "cancelar",
    "certificado_do_assinante",
    "consultar",
    "em_voo",
    "encerrada_sem_prova",
    "fechado",
    "gerar_documento",
    "numero_reaproveitavel",
    "recusa_de_leiaute",
    "reler",
    "sem_confirmacao",
    "status",
    "transmitir",
    "trava_do_cancelamento",
]
