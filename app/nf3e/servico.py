"""Emissão, reconsulta e cancelamento da NF3e: o caminho comum das rotas `/v1/nf3e` e `/v2/nf3e`.

**Emissão** (ordem e por quê):

1. reserva o número da identidade (tenant + CNPJ + série + `tpAmb`) na transação da rota;
2. confere, monta, assina e valida no XSD (`app.nf3e.gerador`) — recusa aqui desfaz a transação e o número volta;
3. grava o documento como `SEM_CONF` e faz **commit imediatamente antes da rede**, dentro do circuito: com o
   circuito aberto nada é gravado nem enviado (o número volta); depois do commit, uma queda deixa o documento
   visível e reconsultável, nunca "perdido" com um número que o autorizador pode ter usado;
4. lê o `retNF3e` (validado no XSD): autorizado só com `nProt` de **esta** nota (chave e `tpAmb`), e o
   `nf3eProc` é validado antes de gravar.

**Número reaproveitado** (tentativa nova de uma NF3e que não virou nota): só com a prova gravada de que o
autorizador não guardou a anterior — rejeição do `retNF3e` (Visão Geral §4.3: a NF3e rejeitada não é armazenada
e pode ser corrigida e transmitida de novo) ou "não consta" (217) da reconsulta — e na mesma identidade (CNPJ,
série e ambiente). Sem resposta, SOAP Fault ou autorizada não provam nada: reconsulte antes.

Sem nova tentativa automática: reenviar às cegas pode duplicar documento fiscal. A NF3e não tem serviço de
inutilização (MOC NF3e 1.00a, Visão Geral §3.3), então número consumido sem nota fica como lacuna registrada.

**Contingência off-line** (`tpEmis` 2, Visão Geral §11): numera, gera com `dhCont`/`xJust` e o `sign` no QR Code,
grava o assinado e a linha de `documentos_contingencia` (prazo: fim do primeiro dia útil seguinte à emissão) no
mesmo commit, e **não transmite**. A transmissão é a de `/v1/contingencia/{chave}/transmitir`, com a mesma chave.

**Reconsulta**: pergunta ao `NF3eConsulta` e grava o veredito com prova (autorizada, cancelada ou "não consta").
Nunca reenvia. Prova já gravada nunca é trocada.

**Cancelamento (110111)**: intenção gravada antes do envio (`cstat` nulo), uma só sequência (L02), recusa local
da NF3e de substituição (L08, 505) e da já cancelada (L05, 218) sem chamar o autorizador. Uma trava por
(tenant, chave) serializa pedidos simultâneos; o commit da intenção a solta e ela é retomada antes do envio, para
toda a janela da rede. Se nesse intervalo outro pedido gravou a própria intenção (ou concluiu o evento), este
desiste com 409 `IDEMPOTENCIA_EM_ANDAMENTO` em vez de transmitir de novo. Cancelamento registrado (aqui ou trazido
pela reconsulta) marca o documento `CANCELADA`, como a NF-e.
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.certificates.cofre import CertificadoA1
from app.contingencia import servico as contingencia
from app.core.ambiente import ambiente_fiscal, tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.fiscal import FUSO_BRASILIA
from app.core.idempotencia import travar
from app.core.resiliencia import executar, registro_padrao
from app.core.ufs import sigla_de
from app.db.documento_travado import reler_com_trava
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nf3e import (
    MODELO,
    NS,
    SCHEMA_RETORNO,
    ErroNF3e,
    ler_xml,
    numeracao,
    transmissao,
    validar_no_schema,
)
from app.nf3e import consulta as consulta_nf3e
from app.nf3e import evento as evento_nf3e
from app.nf3e.autorizacao import extrair_prova, interpretar_retorno, montar_proc, prova_completa
from app.nf3e.gerador import Identidade, gerar_assinado
from app.nf3e.pedido import NF3eIn
from app.nfe.reconciliacao import foi_cancelada, tem_autorizacao
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, RespostaSefaz, TransporteSOAP

SEM_CONFIRMACAO = "SEM_CONF"
#: SOAP Fault: o autorizador recusou o envelope sem receber o documento.
RECUSA_ENVELOPE = "FAULT"
#: Cancelamento registrado com prova: o documento deixa de ser "autorizado vivo" (mesmo marcador da NF-e).
CANCELADA = "CANCELADA"
#: A consulta diz que a nota não está mais viva (101 cancelamento, 102 substituição homologados), mas não traz
#: a prova do evento: a autorização gravada não vale como "autorizada" até a reconsulta trazer o evento.
CSTAT_ENCERRADA = frozenset({"101", "102"})


class RespostaForaDoLeiaute(ErroTransporte):
    """O autorizador respondeu algo que não passa no XSD: para o chamador, é como não ter resposta (incerto)."""


async def relido(db: AsyncSession, documento: FiscalDocument) -> FiscalDocument:
    """O documento como está gravado agora, travado até o fim da transação (`app.db.documento_travado`).

    Toda gravação depois da rede passa por aqui: outra requisição pode ter autorizado, cancelado ou apagado o
    documento enquanto esta esperava a resposta.
    """
    chave = documento.chave
    atual = await reler_com_trava(db, documento.tenant_id, FiscalDocument.id == documento.id)
    if atual is None:
        await db.rollback()
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"a NF3e {chave} foi removida enquanto a resposta do autorizador era esperada",
        )
    return atual


def encerrada_sem_prova(documento: FiscalDocument) -> bool:
    """A autoridade disse 101/102 e o evento com prova ainda não está gravado: nem autorizada, nem cancelada."""
    return documento.codigo_status in CSTAT_ENCERRADA and not foi_cancelada(documento)


def uf_da_chave(chave: str) -> str:
    """Sigla da UF do emitente (posições 1-2 da chave). Só para chave de documento já gravado aqui."""
    return sigla_de(chave[:2])


def finalidade(xml_assinado: str) -> str:
    """`ide/finNF3e` do documento gravado."""
    return ler_xml(xml_assinado.encode("utf-8")).findtext(f".//{{{NS}}}ide/{{{NS}}}finNF3e") or ""


async def certificado_do_emitente(
    db: AsyncSession, tenant_id: uuid.UUID, cnpj_emitente: str
) -> CertificadoA1:
    """A1 ativo do tenant, do mesmo CNPJ-base do emitente (Visão Geral §3.2, "a": o certificado de assinatura
    contém o CNPJ de um dos estabelecimentos da empresa emissora)."""
    registro = await certificados.ativo(db, tenant_id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: a NF3e precisa ser assinada pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro, operacao="assinatura")
    base_certificado = (certificado.cnpj or "")[:8]
    if base_certificado != cnpj_emitente[:8]:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE,
            detalhe=(
                f"CNPJ-base do certificado {base_certificado or 'ausente'} "
                f"≠ CNPJ-base do emitente {cnpj_emitente[:8]}"
            ),
        )
    return certificado


async def url_do_servico(db: AsyncSession, *, uf: str, tp_amb: str, servico: ServicoSefaz) -> str:
    """Endpoint da tabela oficial (modelo 66); sem linha é 501 antes de qualquer chamada."""
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == str(MODELO),
            WebserviceSefaz.uf == uf,
            WebserviceSefaz.ambiente == tp_amb,
            WebserviceSefaz.servico == servico,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint {servico} da NF3e para {uf} no tpAmb {tp_amb}",
        )
    return url


def numero_reaproveitavel(anterior: FiscalDocument, *, pedido: NF3eIn, tp_amb_emissao: str) -> int:
    """Número da tentativa anterior, só com a prova de que o autorizador não o guardou (ver o topo do módulo)."""
    if (
        (anterior.chave or "")[6:20] != pedido.emit.CNPJ
        or anterior.serie != str(pedido.serie)
        or anterior.ambiente != ambiente_fiscal(tp_amb_emissao)
    ):
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                "a tentativa anterior é de outra identidade (CNPJ, série ou ambiente): o número dela não vale "
                "para este pedido"
            ),
        )
    if anterior.xml_autorizado or anterior.codigo_status in (SEM_CONFIRMACAO, RECUSA_ENVELOPE):
        raise ErroDeCliente(
            CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL,
            detalhe=(
                f"sem prova de que o autorizador não guardou a NF3e {anterior.chave} (situação "
                f"{anterior.codigo_status}): reconsulte; só rejeição ou 217 liberam o número"
            ),
        )
    return int(anterior.numero or "")


async def emitir(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    pedido: NF3eIn,
    tp_amb_emissao: str,
    certificado: CertificadoA1,
    transporte: TransporteSOAP,
    url: str,
    chave_circuito: str,
    ao_persistir: Callable[[FiscalDocument], None],
    reaproveitar: FiscalDocument | None = None,
) -> FiscalDocument:
    """Numera, gera, grava, transmite e interpreta; devolve o documento **como ficou gravado**.

    Antes de gravar (nada sai, a transação é desfeita): `ErroDeCliente`, `ErroNF3e`, `CircuitoAberto`. Depois do
    commit (o documento fica gravado): `ErroTransporte` (sem resposta, ou `RespostaForaDoLeiaute`) e
    `ErroSefazDefinitivo` (SOAP Fault, documento marcado `FAULT`). `ao_persistir` roda antes do commit, na mesma
    transação do documento. `reaproveitar` (tentativa anterior que não virou nota) dá o número dela, conferido
    por `numero_reaproveitavel`, em vez de reservar outro.
    """
    if reaproveitar is not None:
        numero = numero_reaproveitavel(reaproveitar, pedido=pedido, tp_amb_emissao=tp_amb_emissao)
    else:
        numero = await numeracao.reservar(
            db, tenant_id, cnpj=pedido.emit.CNPJ, serie=pedido.serie, tp_amb=tp_amb_emissao
        )
    identidade = Identidade(
        numero=numero, tp_amb=tp_amb_emissao, c_nf=f"{secrets.randbelow(10**7):07d}"
    )
    gerada = gerar_assinado(pedido, identidade, certificado)
    documento = FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento=TipoDocumento.NF3E,
        ambiente=ambiente_fiscal(tp_amb_emissao),
        chave=gerada.chave,
        numero=str(numero),
        serie=str(pedido.serie),
        codigo_status=SEM_CONFIRMACAO,
        xml_assinado=gerada.xml.decode("utf-8"),
        emitido_em=datetime.now(UTC),
    )
    db.add(documento)
    await db.flush()
    ao_persistir(documento)

    async def chamada() -> RespostaSefaz:
        # O número só é consumido quando o envio vai acontecer: circuito aberto não chega aqui.
        await db.commit()
        return await transmissao.enviar(transporte, url=url, nf3e_assinada=gerada.xml)

    try:
        resposta = await executar(
            registro_padrao, chave_circuito, chamada, erros_transitorios=(ErroTransporte,)
        )
    except ErroSefazDefinitivo as exc:
        documento = await relido(db, documento)
        if not tem_autorizacao(documento):
            documento.codigo_status = RECUSA_ENVELOPE
            documento.mensagem_status = str(exc)[:500]
            await db.commit()
            raise
        await db.commit()
        return documento
    except ErroTransporte:
        documento = await relido(db, documento)
        await db.commit()
        if not tem_autorizacao(documento):
            raise
        return documento
    try:
        validar_no_schema(resposta.elemento, SCHEMA_RETORNO, rotulo="retNF3e")
        resultado = interpretar_retorno(resposta.elemento)
        proc = resultado.proc(gerada.xml)
    except ErroNF3e as exc:
        documento = await relido(db, documento)
        await db.commit()
        if not tem_autorizacao(documento):
            raise RespostaForaDoLeiaute(str(exc)) from exc
        return documento
    documento = await relido(db, documento)
    if tem_autorizacao(documento):
        # Outra requisição já gravou a prova (e talvez o cancelamento): a resposta atrasada não a troca.
        await db.commit()
        return documento
    documento.codigo_status = resultado.cstat
    documento.mensagem_status = (resultado.motivo or "")[:500] or None
    if proc is not None:
        documento.protocolo = resultado.protocolo
        documento.xml_autorizado = proc.decode("utf-8")
    elif resultado.autorizada:
        # Autorização sem `nProt` não é autorização: fica sem confirmação, para a reconsulta resolver.
        documento.codigo_status = SEM_CONFIRMACAO
        documento.mensagem_status = f"cStat {resultado.cstat} sem protocolo de autorização"
    await db.commit()
    return documento


#: `tpEmis` da contingência off-line (Visão Geral §11.1; `TtpEmis` só aceita 1 e 2).
TP_EMIS_OFFLINE = "2"


async def emitir_em_contingencia(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    pedido: NF3eIn,
    tp_amb_emissao: str,
    certificado: CertificadoA1,
    dh_cont: datetime,
    justificativa: str,
) -> tuple[FiscalDocument, DocumentoContingencia]:
    """Emite sem autorização prévia e grava documento e prazo juntos; nada vai à rede."""
    numero = await numeracao.reservar(
        db, tenant_id, cnpj=pedido.emit.CNPJ, serie=pedido.serie, tp_amb=tp_amb_emissao
    )
    identidade = Identidade(
        numero=numero,
        tp_amb=tp_amb_emissao,
        c_nf=f"{secrets.randbelow(10**7):07d}",
        tp_emis=TP_EMIS_OFFLINE,
        dh_cont=dh_cont,
        x_just=justificativa,
    )
    gerada = gerar_assinado(pedido, identidade, certificado)
    documento = FiscalDocument(
        tenant_id=tenant_id,
        tipo_documento=TipoDocumento.NF3E,
        ambiente=ambiente_fiscal(tp_amb_emissao),
        chave=gerada.chave,
        numero=str(numero),
        serie=str(pedido.serie),
        xml_assinado=gerada.xml.decode("utf-8"),
        emitido_em=pedido.dhEmi,
        mensagem_status="emitida em contingência off-line (tpEmis 2), sem autorização",
    )
    db.add(documento)
    await db.flush()
    linha = contingencia.registrar(
        db,
        documento=documento,
        modelo=str(MODELO),
        tp_emis=TP_EMIS_OFFLINE,
        uf=pedido.emit.enderEmit.UF,
        ambiente=tp_amb_emissao,
        emitido_em=pedido.dhEmi,
        dh_cont=dh_cont,
        justificativa=justificativa,
    )
    await db.commit()
    return documento, linha


def em_contingencia(documento: FiscalDocument) -> bool:
    """Emitida off-line e ainda sem desfecho do autorizador (o `tpEmis` está na posição 35 da chave)."""
    return (
        documento.xml_autorizado is None
        and documento.codigo_status is None
        and (documento.chave or "")[34:35] == TP_EMIS_OFFLINE
    )


async def documento_da_chave(
    db: AsyncSession, *, tenant_id: uuid.UUID, chave: str
) -> FiscalDocument:
    documento = await db.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.tipo_documento == TipoDocumento.NF3E,
            FiscalDocument.chave == chave,
        )
    )
    if documento is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"NF3e {chave} não encontrada para este tenant",
        )
    return documento


async def _gravar_eventos(
    db: AsyncSession, documento: FiscalDocument, situacao: consulta_nf3e.Situacao
) -> None:
    """Cancelamento registrado que a consulta lista e que ainda não está gravado aqui (com a prova que veio)."""
    for consultado in situacao.eventos:
        if (
            consultado.tipo != evento_nf3e.TIPO_CANCELAMENTO
            or consultado.cstat not in evento_nf3e.CSTAT_REGISTRADO
        ):
            continue
        gravado = await db.scalar(
            select(NfeEvento).where(
                NfeEvento.fiscal_document_id == documento.id,
                NfeEvento.tipo_evento == consultado.tipo,
                NfeEvento.sequencia == consultado.sequencia,
            )
        )
        proc = ler_xml(consultado.proc_evento)
        evento_xml = proc.find(f"{{{NS}}}eventoNF3e")
        assert evento_xml is not None  # obrigatório no `TProcEvento`, validado no XSD do retorno
        if gravado is None:
            gravado = NfeEvento(
                tenant_id=documento.tenant_id,
                fiscal_document_id=documento.id,
                tipo_evento=consultado.tipo,
                sequencia=consultado.sequencia,
            )
            db.add(gravado)
        gravado.cstat = consultado.cstat
        gravado.protocolo_evento = consultado.protocolo
        gravado.xml_evento = etree.tostring(evento_xml, encoding="unicode")
        gravado.proc_evento = consultado.proc_evento.decode("utf-8")
        _marcar_cancelada(documento, consultado.motivo)


def _marcar_cancelada(documento: FiscalDocument, motivo: str | None) -> None:
    documento.codigo_status = CANCELADA
    documento.mensagem_status = motivo
    documento.cancelado_em = documento.cancelado_em or datetime.now(UTC)


async def reconsultar(
    db: AsyncSession,
    documento: FiscalDocument,
    *,
    transporte: TransporteSOAP,
    url: str,
) -> consulta_nf3e.Situacao:
    """Consulta a chave e grava o que a resposta prova. Exceções de transporte e de leiaute sobem sem gravar."""
    situacao = await consulta_nf3e.consultar(
        transporte, url=url, chave=documento.chave or "", tp_amb=tp_amb(documento.ambiente)
    )
    proc = None
    if situacao.protocolo_xml is not None and situacao.cstat in consulta_nf3e.CSTAT_COM_AUTORIZACAO:
        candidato = montar_proc(
            (documento.xml_assinado or "").encode("utf-8"), situacao.protocolo_xml
        )
        # O protocolo tem o próprio cStat: o de uma rejeição não prova autorização, diga o que disser o topo.
        if prova_completa(
            extrair_prova(candidato.decode("utf-8")), tp_amb=tp_amb(documento.ambiente)
        ):
            proc = candidato
    documento = await relido(db, documento)
    if not tem_autorizacao(documento) and proc is not None:
        documento.xml_autorizado = proc.decode("utf-8")
        documento.protocolo = situacao.protocolo
        documento.codigo_status = situacao.cstat
        documento.mensagem_status = situacao.motivo
    elif not tem_autorizacao(documento) and situacao.cstat == consulta_nf3e.CSTAT_NAO_CONSTA:
        documento.codigo_status = situacao.cstat
        documento.mensagem_status = situacao.motivo
    if tem_autorizacao(documento):
        await _gravar_eventos(db, documento, situacao)
        if situacao.cstat in CSTAT_ENCERRADA and not foi_cancelada(documento):
            documento.codigo_status = situacao.cstat
            documento.mensagem_status = situacao.motivo
    await db.commit()
    return situacao


@dataclass(frozen=True, slots=True)
class Cancelamento:
    evento: NfeEvento
    #: O evento já estava registrado aqui com prova: nada foi transmitido.
    ja_registrado: bool


async def cancelar(
    db: AsyncSession,
    documento: FiscalDocument,
    *,
    justificativa: str,
    certificado: CertificadoA1,
    transporte: TransporteSOAP,
    url: str,
    chave_circuito: str,
) -> Cancelamento:
    """Registra o 110111. Recusas locais antes de gravar; intenção gravada (commit) antes da rede, com a trava
    retomada para a janela do envio (ver o topo do módulo)."""
    trava = f"evento:nf3e:{documento.chave}:{evento_nf3e.TIPO_CANCELAMENTO}"
    await travar(db, documento.tenant_id, trava)
    existente = await db.scalar(
        select(NfeEvento).where(
            NfeEvento.fiscal_document_id == documento.id,
            NfeEvento.tipo_evento == evento_nf3e.TIPO_CANCELAMENTO,
            NfeEvento.sequencia == evento_nf3e.SEQUENCIA_CANCELAMENTO,
        )
    )
    if existente is not None and existente.proc_evento is not None:
        return Cancelamento(evento=existente, ja_registrado=True)
    if not documento.protocolo or not documento.xml_autorizado:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe="cancelamento pede NF3e autorizada, com protocolo gravado",
        )
    if finalidade(documento.xml_assinado or "") == "2":
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe="MOC NF3e 1.00a, Visão Geral §6.1, L08 (505): NF3e de substituição não pode ser cancelada",
        )
    assinado = evento_nf3e.montar_cancelamento(
        chave=documento.chave or "",
        cnpj=(documento.chave or "")[6:20],
        tp_amb=tp_amb(documento.ambiente),
        protocolo=documento.protocolo,
        justificativa=justificativa,
        dh_evento=datetime.now(UTC).astimezone(FUSO_BRASILIA),
        certificado=certificado,
    )
    evento = existente or NfeEvento(
        tenant_id=documento.tenant_id,
        fiscal_document_id=documento.id,
        tipo_evento=evento_nf3e.TIPO_CANCELAMENTO,
        sequencia=evento_nf3e.SEQUENCIA_CANCELAMENTO,
    )
    evento.cstat = None
    evento.motivo = None
    evento.xml_evento = assinado.decode("utf-8")
    db.add(evento)
    await db.commit()

    await travar(db, documento.tenant_id, trava)
    await db.refresh(evento)
    if evento.cstat is not None or evento.xml_evento != assinado.decode("utf-8"):
        raise ErroDeCliente(
            CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
            detalhe="outro pedido de cancelamento desta NF3e está em curso ou terminou; consulte a situação",
        )

    elemento = await executar(
        registro_padrao,
        chave_circuito,
        lambda: evento_nf3e.enviar(transporte, url=url, evento_assinado=assinado),
        erros_transitorios=(ErroTransporte,),
    )
    try:
        retorno = evento_nf3e.interpretar(elemento)
        proc = (
            evento_nf3e.montar_proc(assinado, retorno.retorno_xml) if retorno.registrado else None
        )
    except ErroNF3e as exc:
        raise RespostaForaDoLeiaute(str(exc)) from exc
    # Documento primeiro, depois o evento (a mesma ordem da reconsulta, que grava os dois).
    documento = await relido(db, documento)
    await db.refresh(evento, with_for_update=True)
    if evento.proc_evento is not None:
        # A reconsulta trouxe o evento com prova enquanto esta resposta vinha: ela prevalece.
        await db.commit()
        return Cancelamento(evento=evento, ja_registrado=True)
    evento.cstat = retorno.cstat
    evento.motivo = retorno.motivo
    if proc is not None:
        evento.protocolo_evento = retorno.protocolo
        evento.proc_evento = proc.decode("utf-8")
        _marcar_cancelada(documento, retorno.motivo)
    await db.commit()
    return Cancelamento(evento=evento, ja_registrado=False)


__all__ = [
    "CANCELADA",
    "CSTAT_ENCERRADA",
    "RECUSA_ENVELOPE",
    "SEM_CONFIRMACAO",
    "TP_EMIS_OFFLINE",
    "Cancelamento",
    "RespostaForaDoLeiaute",
    "cancelar",
    "certificado_do_emitente",
    "documento_da_chave",
    "em_contingencia",
    "emitir",
    "emitir_em_contingencia",
    "encerrada_sem_prova",
    "finalidade",
    "numero_reaproveitavel",
    "reconsultar",
    "relido",
    "uf_da_chave",
    "url_do_servico",
]
