"""Fluxos da DC-e com banco: gerar, transmitir, consultar, status e cancelar. Usados pela rota v1 e pelo `/v2/dce`.

Ordem da emissão, e por que ela importa:

1. **conferência** do pedido (`app.dce.pedido.conferir`), sem efeito colateral;
2. **certificado** de quem assina: CNPJ-base igual ao do marketplace, da transportadora ou do usuário emitente na
   emissão própria (Anexo I, F03/F05/F05a, rejeições 213/224/223; ADR 0030, item 2);
3. **número** reservado por CNPJ do assinante, série e ambiente (`app.dce.numeracao`), na mesma transação;
4. **gera, assina e valida** no XSD; fora do leiaute é `REGRA_LEIAUTE` e o rollback devolve o número;
5. o documento é **gravado antes do envio** (commit de quem chama): se a conexão cai depois de enviar, a DC-e existe
   aqui, com o XML assinado, e a consulta pela chave resolve o desfecho — reenviar às cegas pode duplicar;
6. **transmite** e só grava autorizada com `protDCe` desta chave e deste ambiente, `nProt` de 16 dígitos e `dceProc`
   válido no XSD; `cStat` 100 sem essa prova, ou duplicidade (452/453), fica `SEM_CONF` (sem prova). `SEM_CONF` é
   rótulo interno: nunca sai como `cStat`.

Toda gravação que depende da resposta da rede relê o documento **com trava** depois dela (`reler`): outra requisição
pode ter autorizado ou cancelado a DC-e enquanto esta esperava, e a prova gravada não é trocada.

**Contingência off-line** (`tpEmis` 2, Visão Geral §7): a DC-e nasce com o `sign` no QR Code e com a linha de
`documentos_contingencia` (prazo até o fim do primeiro dia útil seguinte); não vai ao autorizador agora. A transmissão
é a posterior, com a mesma chave, por `/v1/contingencia/{chave}/transmitir`.

Produção fica **desligada por padrão**, por tenant: exige o modelo `dce` habilitado pelo operador
(`tenants.producao_modelos`) **e** o escopo `producao` na chave de API (mesma regra do `/v2`, ONB-070/074).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.contingencia import servico as contingencia_servico
from app.contingencia.assinatura import assinar_chave
from app.core import auditoria
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.ufs import codigo_de
from app.core.xml_seguro import parser_endurecido
from app.db.documento_travado import reler_com_trava
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.dce import MODELO, NS, ErroDCe, consulta, evento, gerador, numeracao, servicos, xsd
from app.dce.autorizacao import (
    CSTAT_AUTORIZADA,
    CSTAT_INCERTA,
    ResultadoDCe,
    enviar,
    interpretar_retorno,
    montar_proc,
)
from app.dce.pedido import DocumentoDCeIn, EmissorDCeIn, Totais, cnpj_assinante
from app.nfe.reconciliacao import tem_autorizacao
from app.nfe.transporte import ErroTransporte, TransporteSOAP

#: Valor do modelo em `tenants.producao_modelos` (o mesmo slug do `/v2`).
SLUG = "dce"
SEM_CONFIRMACAO = "SEM_CONF"
#: Circuito do autorizador: um só, nacional (ADR 0030, item 5).
CIRCUITO = chave_sefaz("AN", "dce")
CIRCUITO_EVENTO = chave_sefaz("AN", "dce-evento")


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
    do_certificado = re.sub(r"[^0-9A-Z]", "", (getattr(certificado, "cnpj", None) or "").upper())
    if do_certificado[:8] != cnpj[:8]:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE,
            detalhe=(
                f"CNPJ-base do certificado {do_certificado[:8] or 'ausente'} ≠ CNPJ-base de quem assina a DC-e "
                f"{cnpj[:8]} (Manual DC-e, Anexo I, F03/F05/F05a, rejeições 213/224/223)"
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
) -> FiscalDocument:
    """Reserva o número (ou usa o dado), gera, assina, valida e acrescenta o documento à sessão (sem commit)."""
    tp = tp_amb(ambiente)
    cnpj = cnpj_assinante(emissor, documento.emit)
    if numero is None:
        numero = await numeracao.reservar(db, tenant.id, cnpj=cnpj, serie=serie, tp_amb=tp)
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


async def reler(db: AsyncSession, documento: FiscalDocument) -> FiscalDocument:
    """O documento travado até o fim da transação, com o que está gravado agora (o mesmo objeto da sessão)."""
    atual = await reler_com_trava(db, documento.tenant_id, FiscalDocument.id == documento.id)
    if atual is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"a DC-e {documento.chave} não existe mais",
        )
    return atual


def fechado(documento: FiscalDocument) -> bool:
    """Autorização (ou cancelamento) já gravada: nenhuma resposta posterior a troca."""
    return tem_autorizacao(documento) or documento.cancelado_em is not None


async def anotar_falha(
    db: AsyncSession, documento: FiscalDocument, *, mensagem: str, codigo: str | None = None
) -> None:
    """Falha de rede depois do envio: anota sem prova, salvo se outra requisição já fechou o documento."""
    await reler(db, documento)
    if fechado(documento):
        return
    if codigo is not None:
        documento.codigo_status = codigo
    documento.mensagem_status = mensagem[:500]
    await db.flush()


def _autoriza(documento: FiscalDocument, resultado: ResultadoDCe) -> bool:
    return resultado.autoriza(
        chave=documento.chave or "", tp_amb=tp_amb(AmbienteFiscal(documento.ambiente))
    )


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
    circuito: str = CIRCUITO,
) -> ResultadoDCe:
    """Envia a DC-e gravada e anota o desfecho no documento (sem commit).

    Levanta `CircuitoAberto` (nada saiu), `ErroSefazDefinitivo` (SOAP Fault) e `ErroTransporte` (sem resposta).
    Resposta que chega depois de outra requisição fechar o documento não muda nada nele.
    """

    async def chamada():
        return await enviar(
            transporte, url=url, dce_assinada=(documento.xml_assinado or "").encode("utf-8")
        )

    resposta = await executar(
        registro_padrao, circuito, chamada, erros_transitorios=(ErroTransporte,)
    )
    resultado = interpretar_retorno(resposta.elemento)
    await reler(db, documento)
    if fechado(documento):
        return resultado
    documento.codigo_status = resultado.cstat[:10]
    documento.mensagem_status = (resultado.motivo or "")[:500] or None
    proc = _proc(documento, resultado) if _autoriza(documento, resultado) else None
    if proc is not None:
        documento.xml_autorizado = proc
        documento.protocolo = resultado.protocolo
    elif resultado.cstat in CSTAT_AUTORIZADA | CSTAT_INCERTA:
        # 100 sem protocolo desta chave/ambiente (ou fora do leiaute), ou duplicidade: sem prova; a consulta resolve.
        documento.codigo_status = SEM_CONFIRMACAO
        documento.mensagem_status = f"autorizador respondeu {resultado.cstat} sem protocolo válido"
    await db.flush()
    return resultado


async def consultar(
    db: AsyncSession, documento: FiscalDocument, *, transporte: TransporteSOAP, url: str
) -> consulta.Situacao:
    """Consulta a situação e completa a prova quando o autorizador a tiver (sem commit).

    DC-e gravada sem desfecho que o autorizador lista como autorizada ganha o `dceProc`; 101 (cancelada) marca
    `cancelado_em`. Nada que já tem prova é trocado.
    """
    situacao = await consulta.consultar(
        transporte,
        url=url,
        chave=documento.chave or "",
        tp_amb=tp_amb(AmbienteFiscal(documento.ambiente)),
    )
    await reler(db, documento)
    autorizacao = situacao.autorizacao
    proc = (
        _proc(documento, autorizacao)
        if documento.xml_autorizado is None and _autoriza(documento, autorizacao)
        else None
    )
    if proc is not None:
        documento.xml_autorizado = proc
        documento.protocolo = autorizacao.protocolo
        documento.codigo_status = autorizacao.cstat
        documento.mensagem_status = autorizacao.motivo
    if (
        situacao.cstat == consulta.CSTAT_CANCELADA
        and documento.cancelado_em is None
        and documento.xml_autorizado is not None
    ):
        documento.cancelado_em = datetime.now(UTC)
    await _prova_do_cancelamento(db, documento, situacao)
    await db.flush()
    return situacao


async def _prova_do_cancelamento(
    db: AsyncSession, documento: FiscalDocument, situacao: consulta.Situacao
) -> None:
    """Cancelamento aceito por 573 (ou sem desfecho) ganha o `procEventoDCe` que a consulta lista.

    Só o do cancelamento desta chave, neste ambiente, com protocolo de 16 dígitos e válido no XSD.
    """
    registro = await db.scalar(
        select(NfeEvento).where(
            NfeEvento.fiscal_document_id == documento.id,
            NfeEvento.tipo_evento == evento.TIPO_CANCELAMENTO,
        )
    )
    if registro is None or registro.proc_evento is not None:
        return
    ambiente = tp_amb(AmbienteFiscal(documento.ambiente))
    for item in situacao.eventos:
        resultado = _cancelamento_registrado(item, chave=documento.chave or "", ambiente=ambiente)
        if resultado is not None:
            registro.cstat = resultado.cstat
            registro.motivo = resultado.motivo
            registro.protocolo_evento = resultado.protocolo
            registro.proc_evento = item.xml.decode("utf-8")
            return


def _cancelamento_registrado(
    item: consulta.EventoConsultado, *, chave: str, ambiente: str
) -> evento.ResultadoEvento | None:
    if item.tipo != evento.TIPO_CANCELAMENTO:
        return None
    proc = etree.fromstring(item.xml, parser_endurecido())
    try:
        xsd.validar(proc, "procEventoDCe_v1.00.xsd")
    except ErroDCe:
        return None
    retorno = proc.find(f"{{{NS}}}retEventoDCe")
    assert retorno is not None  # o procEventoDCe_v1.00.xsd exige o retEventoDCe
    resultado = evento.interpretar_retorno(retorno)
    registrado = resultado.registrado and _confere(resultado, chave=chave, ambiente=ambiente)
    return resultado if registrado else None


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

    return await executar(registro_padrao, CIRCUITO, chamada, erros_transitorios=(ErroTransporte,))


# ------------------------------------------------------------------------------------------- cancelamento


@dataclass(frozen=True, slots=True)
class Cancelamento:
    registro: NfeEvento
    #: Na DC-e o aceite é o cancelamento: o evento só existe para cancelar (Visão Geral §3.1).
    aceito: bool
    duplicado: bool


def _confere(resultado: evento.ResultadoEvento, *, chave: str, ambiente: str) -> bool:
    """O retorno prova **este** evento? Ambiente, chave, tipo e sequência têm de vir e bater.

    O `TRetEvento` deixa `chDCe`, `tpEvento` e `nSeqEvento` opcionais (0-1): o retorno sem eles é válido no XSD, mas
    não diz de qual DC-e nem de qual evento fala, e não prova o cancelamento. Faltando um, a tentativa fica pendente
    e o desfecho sai da consulta, que traz o `procEventoDCe` completo.
    """
    return (
        resultado.ambiente == ambiente
        and resultado.chave == chave
        and resultado.tipo == evento.TIPO_CANCELAMENTO
        and resultado.sequencia == str(evento.SEQUENCIA_CANCELAMENTO)
    )


async def cancelar(
    db: AsyncSession,
    *,
    tenant: Tenant,
    documento: FiscalDocument,
    justificativa: str,
    transporte: TransporteSOAP,
    url: str,
) -> Cancelamento:
    """Registra o cancelamento (110111, sequência 1) e grava a prova. Commit próprio.

    A intenção é gravada **antes** do envio (linha com o evento assinado e `cstat` nulo): sem resposta, o pedido
    repetido reenvia o mesmo evento, e um 573 depois dele vale como aceite — o cancelamento é único por DC-e. Já
    registrado (com prova ou por 573), devolve o gravado sem chamar o autorizador.
    """
    chave = documento.chave or ""
    trava = f"evento:dce:{chave}:{evento.TIPO_CANCELAMENTO}"
    await travar(db, tenant.id, trava)
    registro = await db.scalar(
        select(NfeEvento).where(
            NfeEvento.fiscal_document_id == documento.id,
            NfeEvento.tipo_evento == evento.TIPO_CANCELAMENTO,
        )
    )
    if registro is not None and (
        registro.proc_evento is not None or registro.cstat == evento.CSTAT_DUPLICADO
    ):
        return Cancelamento(registro, aceito=True, duplicado=True)
    if not documento.protocolo or documento.cancelado_em is not None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe="cancelamento pede DC-e autorizada e não cancelada (Visão Geral §5.5.3, rejeição 580)",
        )
    autor = evento.autor_da_dce((documento.xml_assinado or "").encode("utf-8"))
    certificado = await certificado_do_assinante(db, tenant, autor.cnpj)
    ambiente = tp_amb(AmbienteFiscal(documento.ambiente))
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
    if registro is None:
        registro = NfeEvento(
            tenant_id=tenant.id,
            fiscal_document_id=documento.id,
            tipo_evento=evento.TIPO_CANCELAMENTO,
            sequencia=evento.SEQUENCIA_CANCELAMENTO,
        )
        db.add(registro)
    registro.cstat = None
    registro.motivo = None
    registro.xml_evento = assinado.decode("utf-8")
    await db.commit()

    async def chamada():
        return await evento.enviar(transporte, url=url, evento_assinado=assinado)

    resposta = await executar(
        registro_padrao, CIRCUITO_EVENTO, chamada, erros_transitorios=(ErroTransporte,)
    )
    resultado = evento.interpretar_retorno(resposta.elemento)
    duplicado = resultado.cstat == evento.CSTAT_DUPLICADO
    aceito = resultado.registrado or duplicado
    proc = None
    try:
        if aceito and not _confere(resultado, chave=chave, ambiente=ambiente):
            raise ErroDCe(
                "o retorno não prova o evento enviado (ambiente, chave, tipo ou sequência ausente ou "
                "divergente); consulte a DC-e para gravar o desfecho"
            )
        if resultado.registrado:
            proc = evento.montar_proc(assinado, resposta.elemento).decode("utf-8")
    except ErroDCe as exc:
        # Registro anunciado sem prova que confere não é aceite: a intenção fica pendente, sem desfecho.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"{exc}; o desfecho não foi gravado. Repita o mesmo pedido",
        ) from exc
    # A trava caiu no commit da intenção: outro pedido (ou a consulta) pode ter gravado a prova enquanto este
    # esperava a resposta. A prova gravada não é trocada. Documento antes do evento.
    await travar(db, tenant.id, trava)
    await reler(db, documento)
    await db.refresh(registro, with_for_update=True)
    if registro.proc_evento is not None:
        return Cancelamento(registro, aceito=True, duplicado=True)
    registro.cstat = resultado.cstat
    registro.motivo = resultado.motivo
    registro.protocolo_evento = resultado.protocolo if resultado.registrado else None
    registro.proc_evento = proc
    if aceito:
        documento.cancelado_em = documento.cancelado_em or datetime.now(UTC)
    await auditoria.registrar(
        db,
        acao="dce.evento",
        recurso_tipo=SLUG,
        recurso_id=chave,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado=resultado.cstat,
        detalhe={"chave": chave, "tipo_evento": evento.TIPO_CANCELAMENTO, "aceito": aceito},
    )
    await db.commit()
    return Cancelamento(registro, aceito=aceito, duplicado=duplicado)


__all__ = [
    "CIRCUITO",
    "SEM_CONFIRMACAO",
    "SLUG",
    "Cancelamento",
    "anotar_falha",
    "cancelar",
    "certificado_do_assinante",
    "consultar",
    "fechado",
    "gerar_documento",
    "recusa_de_leiaute",
    "reler",
    "status",
    "transmitir",
]
