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
série e ambiente). Depois de um 539 o número é de outra nota: o 217 encerra a tentativa, e a nova sai com número
novo. Sem resposta, SOAP Fault ou autorizada não provam nada: reconsulte antes.

Sem nova tentativa automática: reenviar às cegas pode duplicar documento fiscal. A NF3e não tem serviço de
inutilização (MOC NF3e 1.00a, Visão Geral §3.3), então número consumido sem nota fica como lacuna registrada.

**Contingência off-line** (`tpEmis` 2, Visão Geral §11): numera, gera com `dhCont`/`xJust` e o `sign` no QR Code,
grava o assinado e a linha de `documentos_contingencia` (prazo: fim do primeiro dia útil seguinte à emissão) no
mesmo commit, e **não transmite**. A transmissão é a de `/v1/contingencia/{chave}/transmitir`, com a mesma chave.

**Reconsulta**: pergunta ao `NF3eConsulta` e grava o veredito com prova (autorizada, cancelada ou "não consta").
Nunca reenvia. Prova já gravada nunca é trocada.

**Cancelamento (110111)**: intenção gravada antes do envio (`cstat` nulo), uma só sequência (L02), recusa local
da NF3e de substituição (L08, 505) e da já cancelada (L05, 218) sem chamar o autorizador. Cancelamento registrado
(aqui ou trazido pela reconsulta) marca o documento `CANCELADA`, como a NF-e.

**Envio único do evento e nada travado durante a rede** (`app.core.retorno_de_evento`, o mesmo do CT-e e do MDF-e):
sob a trava do evento, a intenção é gravada e **reservada** por 3 minutos; o commit solta a trava antes da rede. Quem
acha a reserva vigente responde 409 `IDEMPOTENCIA_EM_ANDAMENTO` sem enviar; o processo que cai libera a tentativa
quando a reserva vence. Depois da rede a trava volta e a linha é relida: o desfecho gravado por outra requisição não
é sobrescrito, salvo pela prova no lugar de um desfecho sem prova. Registrado (135/134/136) só com o `procEventoNF3e`
válido no XSD e ambiente, chave, tipo e sequência do retorno iguais aos enviados; sem isso, e no 631 (duplicidade),
não há aceite: o retorno bruto fica guardado na tentativa e a reconsulta traz a prova.

**Vinculação do pagamento (110300) e o cancelamento dela (110301)** (NT NF3e 2026.001 v1.01 §3 e §4): o mesmo
caminho do cancelamento (`_transmitir_evento`), com a próxima sequência do tipo (1 a 999, L02/Q02) sob a trava do
tipo, a NF3e viva (autorizada e não cancelada) e a vigência da NT por data (`app.nf3e.evento.exigir_vigencia`).
"""

from __future__ import annotations

import logging
import secrets
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from lxml import etree
from sqlalchemy import func, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.certificates.cofre import CertificadoA1
from app.contingencia import servico as contingencia
from app.core import auditoria
from app.core.ambiente import ambiente_fiscal, tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.fiscal import FUSO_BRASILIA
from app.core.idempotencia import travar
from app.core.resiliencia import executar, registro_padrao
from app.core.retorno_de_evento import (
    EM_VOO,
    Duvida,
    RetornoSemProva,
    concluindo,
    desligar_pedidos,
    detalhe_do_evento,
    exigir_sem_reserva_vigente,
    foto_do_desfecho,
    pode_estar_registrado,
    reservar,
    transmitir,
    travar_linhas_do_evento,
)
from app.core.ufs import sigla_de
from app.db.documento_travado import fechar_fatura, reler_com_trava
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import EventoV2
from app.db.models.enums import StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.dfe_servicos import numeracao
from app.nf3e import (
    MODELO,
    NS,
    SCHEMA_RETORNO,
    ErroNF3e,
    ler_xml,
    transmissao,
    validar_no_schema,
)
from app.nf3e import consulta as consulta_nf3e
from app.nf3e import evento as evento_nf3e
from app.nf3e.autorizacao import (
    CSTAT_INCERTA,
    extrair_prova,
    interpretar_retorno,
    montar_proc,
    prova_completa,
)
from app.nf3e.gerador import Identidade, gerar_assinado
from app.nf3e.pedido import NF3eIn
from app.nfe.reconciliacao import foi_cancelada, tem_autorizacao
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, RespostaSefaz, TransporteSOAP
from notasbr.cadastros import mesma_raiz, raiz_cnpj
from notasbr.chave import cnpj_da_chave

logger = logging.getLogger(__name__)

SEM_CONFIRMACAO = "SEM_CONF"
#: SOAP Fault: o autorizador recusou o envelope sem receber o documento.
RECUSA_ENVELOPE = "FAULT"
#: Cancelamento registrado com prova: o documento deixa de ser "autorizado vivo" (mesmo marcador da NF-e).
CANCELADA = "CANCELADA"
SEM_RESPOSTA = "sem resposta válida do autorizador: consulte a chave antes de reenviar"
#: A consulta diz que a nota não está mais viva (101 cancelamento, 102 substituição homologados), mas não traz
#: a prova do evento: a autorização gravada não vale como "autorizada" até a reconsulta trazer o evento.
CSTAT_ENCERRADA = frozenset({"101", "102"})
#: Rejeições da autorização em que o autorizador já tem uma NF3e com este número (MOC NF3e 1.00a, Anexo I, Validações
#: do Banco de Dados, p. 11 e 12): 539 duplicidade com outra chave (G45), 204 duplicidade (G46), 218 já cancelada
#: (G47) e 224 já substituída (G48).
CSTAT_NUMERO_PRESO = frozenset({"204", "218", "224", "539"})
#: O número é de OUTRA nota, com outra chave (G45): definitivo. O 217 da nossa chave encerra a tentativa, não libera o
#: número. A marca é o próprio retorno, em `resposta_bruta`, que a reconsulta não toca.
CSTAT_COLISAO = "539"
EMITIR_COM_NUMERO_NOVO = (
    "o número é de outra NF3e no autorizador (539): emita em pedido novo, que sai com outro número"
)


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


def sem_desfecho(documento: FiscalDocument) -> bool:
    """Enviada sem resposta que decida: sem confirmação ou duplicidade (204/539). Nem rejeitada, nem autorizada."""
    return documento.codigo_status == SEM_CONFIRMACAO or documento.codigo_status in CSTAT_INCERTA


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
    if not mesma_raiz(certificado.cnpj, cnpj_emitente):
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE,
            detalhe=(
                f"CNPJ-base do certificado {raiz_cnpj(certificado.cnpj) or 'ausente'} "
                f"≠ CNPJ-base do emitente {raiz_cnpj(cnpj_emitente)}"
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


def numero_de_outra_nota(documento: FiscalDocument) -> bool:
    """O autorizador já respondeu 539 a este número, diga o que disser a consulta depois."""
    return (documento.resposta_bruta or {}).get("cStat") == CSTAT_COLISAO


def numero_reaproveitavel(
    anterior: FiscalDocument, *, pedido: NF3eIn, tp_amb_emissao: str
) -> int | None:
    """Número da tentativa anterior, só com a prova de que o autorizador não o guardou (ver o topo do módulo); `None`
    quando ela terminou e o número é de outra nota: a nova reserva outro."""
    if (
        cnpj_da_chave(anterior.chave) != pedido.emit.CNPJ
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
    # 101/102 (encerrada sem prova): a nota existiu no autorizador, que consumiu o número.
    if (
        anterior.xml_autorizado
        or encerrada_sem_prova(anterior)
        or anterior.codigo_status in CSTAT_NUMERO_PRESO
        or anterior.codigo_status in (SEM_CONFIRMACAO, RECUSA_ENVELOPE, CANCELADA)
    ):
        raise ErroDeCliente(
            CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL,
            detalhe=(
                f"sem prova de que o autorizador não guardou a NF3e {anterior.chave} (situação "
                f"{anterior.codigo_status}): reconsulte, ou emita sem substituir, com número novo; só 217 ou "
                "rejeição que não acuse nota já existente libera o número"
            ),
        )
    return None if numero_de_outra_nota(anterior) else int(anterior.numero or "")


def _encerrar_reserva(documento: FiscalDocument) -> None:
    """Fim do envio sem desfecho: o documento deixa de estar em voo e a repetição passa a mostrar a incerteza."""
    if documento.mensagem_status == EM_VOO:
        documento.mensagem_status = SEM_RESPOSTA


async def _fechar_fatura(db: AsyncSession, documento: FiscalDocument) -> None:
    """Fatura da `Idempotency-Key` no estado do documento; sem desfecho ela continua pendente."""
    if documento.cancelado_em is not None:
        status = StatusFatura.CANCELADA
    elif tem_autorizacao(documento):
        status = StatusFatura.AUTORIZADA
    elif sem_desfecho(documento):
        return
    else:
        status = StatusFatura.REJEITADA
    await fechar_fatura(db, documento, status)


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
    antes_de_enviar: Callable[[FiscalDocument], Awaitable[None]] | None = None,
    reaproveitar: FiscalDocument | None = None,
    invoice_id: uuid.UUID | None = None,
) -> FiscalDocument:
    """Numera, gera, grava, transmite e interpreta; devolve o documento **como ficou gravado**.

    Antes de gravar (nada sai, a transação é desfeita): `ErroDeCliente`, `ErroNF3e`, `CircuitoAberto`. Depois do
    commit (o documento fica gravado): `ErroTransporte` (sem resposta, ou `RespostaForaDoLeiaute`) e
    `ErroSefazDefinitivo` (SOAP Fault, documento marcado `FAULT`). `ao_persistir` roda antes do commit, na mesma
    transação do documento; `antes_de_enviar`, depois dele, na transação do envio: o que ele levantar impede a
    transmissão. `reaproveitar` (tentativa anterior que não virou nota) dá o número dela, conferido
    por `numero_reaproveitavel`, em vez de reservar outro. `invoice_id` é a fatura da `Idempotency-Key` do v1.
    """
    numero = None
    if reaproveitar is not None:
        numero = numero_reaproveitavel(reaproveitar, pedido=pedido, tp_amb_emissao=tp_amb_emissao)
    if numero is None:
        numero = await numeracao.reservar(
            db,
            tenant_id,
            modelo=str(MODELO),
            cnpj=pedido.emit.CNPJ,
            serie=pedido.serie,
            ambiente=tp_amb_emissao,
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
        mensagem_status=EM_VOO,
        invoice_id=invoice_id,
        xml_assinado=gerada.xml.decode("utf-8"),
        emitido_em=datetime.now(UTC),
    )
    db.add(documento)
    await db.flush()
    ao_persistir(documento)

    async def chamada() -> RespostaSefaz:
        # O número só é consumido quando o envio vai acontecer: circuito aberto não chega aqui.
        await db.commit()
        if antes_de_enviar is not None:
            await antes_de_enviar(documento)
        return await transmissao.enviar(transporte, url=url, nf3e_assinada=gerada.xml)

    try:
        resposta = await executar(
            registro_padrao, chave_circuito, chamada, erros_transitorios=(ErroTransporte,)
        )
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        documento = await relido(db, documento)
        _encerrar_reserva(documento)
        if isinstance(exc, ErroSefazDefinitivo) and not tem_autorizacao(documento):
            # O SOAP Fault não prova que a NF3e não foi recebida: sem confirmação, como a queda, sem fechar a fatura,
            # e a consulta da chave decide.
            documento.codigo_status = SEM_CONFIRMACAO
            documento.mensagem_status = str(exc)[:500]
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
        _encerrar_reserva(documento)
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
    if resultado.cstat == CSTAT_COLISAO:
        documento.resposta_bruta = {"cStat": resultado.cstat, "xMotivo": resultado.motivo}
    if proc is not None:
        documento.protocolo = resultado.protocolo
        documento.xml_autorizado = proc.decode("utf-8")
    elif resultado.autorizada:
        # Autorização sem `nProt` não é autorização: fica sem confirmação, para a reconsulta resolver.
        documento.codigo_status = SEM_CONFIRMACAO
        documento.mensagem_status = f"cStat {resultado.cstat} sem protocolo de autorização"
    await _fechar_fatura(db, documento)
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
    invoice_id: uuid.UUID,
) -> tuple[FiscalDocument, DocumentoContingencia]:
    """Emite sem autorização prévia e grava documento e prazo juntos; nada vai à rede."""
    numero = await numeracao.reservar(
        db,
        tenant_id,
        modelo=str(MODELO),
        cnpj=pedido.emit.CNPJ,
        serie=pedido.serie,
        ambiente=tp_amb_emissao,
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
        invoice_id=invoice_id,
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
    """Emitida off-line e ainda sem desfecho do autorizador (o `tpEmis` está na posição 35 da chave).

    O 217 da consulta não é desfecho: só diz que a nota ainda não foi transmitida.
    """
    return (
        documento.xml_autorizado is None
        and documento.codigo_status in (None, consulta_nf3e.CSTAT_NAO_CONSTA)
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


def _rastrear_sem_prova(documento: FiscalDocument, *, tipo: str | None, campo: str) -> None:
    """Para o diagnóstico: o documento pelo id interno e o dado que não bateu, sem o valor (a chave embute o CNPJ)."""
    logger.warning(
        "nf3e_evento_da_consulta_sem_prova",
        extra={"documento_id": str(documento.id), "tipo_evento": tipo, "campo": campo},
    )


async def _gravar_eventos(
    db: AsyncSession, documento: FiscalDocument, situacao: consulta_nf3e.Situacao
) -> frozenset[uuid.UUID]:
    """Eventos do emitente que a consulta lista **com prova desta nota** (`evento.conferir_prova`) e que ainda não a têm
    aqui. O que não prova não é gravado nem muda a nota: fica o rastro, e a consulta segue com o resto.

    Cancelamento registrado marca o documento `CANCELADA`; a vinculação e o cancelamento dela só ganham a prova. Devolve os
    pedidos do `/v2` que soltou.
    """
    soltos: set[uuid.UUID] = set()
    for consultado in situacao.eventos:
        if consultado.tipo not in evento_nf3e.TIPOS_DO_EMITENTE:
            continue
        proc = ler_xml(consultado.proc_evento)
        evento_xml, retorno_xml = (
            proc.find(f"{{{NS}}}{t}") for t in ("eventoNF3e", "retEventoNF3e")
        )
        # Obrigatórios no `TProcEvento`, validado no XSD ao ler a consulta.
        assert evento_xml is not None and retorno_xml is not None
        try:
            evento_nf3e.conferir_prova(
                evento_xml,
                retorno_xml,
                chave=documento.chave or "",
                tp_amb=tp_amb(documento.ambiente),
            )
        except evento_nf3e.EventoSemProva as exc:
            _rastrear_sem_prova(documento, tipo=consultado.tipo, campo=exc.campo)
            continue
        gravado = await db.scalar(
            select(NfeEvento)
            .where(
                NfeEvento.fiscal_document_id == documento.id,
                NfeEvento.tipo_evento == consultado.tipo,
                NfeEvento.sequencia == consultado.sequencia,
            )
            .with_for_update()
        )
        registrado = etree.tostring(evento_xml, encoding="unicode")
        if gravado is None:
            gravado = NfeEvento(
                tenant_id=documento.tenant_id,
                fiscal_document_id=documento.id,
                tipo_evento=consultado.tipo,
                sequencia=consultado.sequencia,
            )
            db.add(gravado)
        elif gravado.proc_evento is None and not _mesmo_conteudo(gravado, registrado):
            # O envio daqui era de outro conteúdo, não deste evento.
            gravado.ultimo_envio_em = None
            if consultado.tipo != evento_nf3e.TIPO_CANCELAMENTO:
                soltos |= await desligar_pedidos(
                    db, gravado.id, duplicidade=evento_nf3e.CSTAT_DUPLICADO
                )
        if gravado.proc_evento is None:
            gravado.cstat = consultado.cstat
            gravado.motivo = consultado.motivo
            gravado.protocolo_evento = consultado.protocolo
            gravado.xml_evento = registrado
            gravado.proc_evento = consultado.proc_evento.decode("utf-8")
        if consultado.tipo == evento_nf3e.TIPO_CANCELAMENTO:
            _marcar_cancelada(documento, consultado.motivo)
    return frozenset(soltos)


def _mesmo_conteudo(evento: NfeEvento, xml: str | bytes) -> bool:
    return detalhe_do_evento(evento.xml_evento) == detalhe_do_evento(xml)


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
    ator: str,
) -> consulta_nf3e.Situacao:
    """Consulta a chave e grava o que a resposta prova. Exceções de transporte e de leiaute sobem sem gravar.

    `ator`: quem consultou, na trilha dos pedidos do `/v2` que a consulta soltou, gravada no mesmo commit."""
    situacao = await consulta_nf3e.consultar(
        transporte, url=url, chave=documento.chave or "", tp_amb=tp_amb(documento.ambiente)
    )
    proc = None
    prova: dict[str, str | None] = {}
    if situacao.protocolo_xml is not None and situacao.cstat in consulta_nf3e.CSTAT_COM_AUTORIZACAO:
        candidato = montar_proc(
            (documento.xml_assinado or "").encode("utf-8"), situacao.protocolo_xml
        )
        # O protocolo tem o próprio cStat: o de uma rejeição não prova autorização, diga o que disser o topo.
        prova = extrair_prova(candidato.decode("utf-8"))
        if prova_completa(prova, tp_amb=tp_amb(documento.ambiente)):
            proc = candidato
    documento = await relido(db, documento)
    if not tem_autorizacao(documento) and proc is not None:
        documento.xml_autorizado = proc.decode("utf-8")
        documento.protocolo = situacao.protocolo
        # O da autorização provada: o 110 da consulta (ajuste) seria lido adiante como a denegação da NF-e.
        documento.codigo_status = prova["cStat"]
        documento.mensagem_status = prova["xMotivo"]
    elif not tem_autorizacao(documento) and situacao.cstat == consulta_nf3e.CSTAT_NAO_CONSTA:
        documento.codigo_status = situacao.cstat
        documento.mensagem_status = situacao.motivo
    elif not tem_autorizacao(documento) and situacao.cstat in consulta_nf3e.CSTAT_COM_AUTORIZACAO:
        # O autorizador diz que a nota existe, mas não mandou o protocolo que prova: incerta, seja qual for o desfecho
        # que estava gravado.
        documento.codigo_status = SEM_CONFIRMACAO
        documento.mensagem_status = (
            f"consulta: cStat {situacao.cstat} ({situacao.motivo}) sem o protocolo de autorização desta NF3e; "
            "reconsulte"
        )[:500]
    if situacao.ilegiveis:
        _rastrear_sem_prova(documento, tipo=None, campo="leiaute")
    if tem_autorizacao(documento):
        situacao = replace(situacao, pedidos_soltos=await _gravar_eventos(db, documento, situacao))
        if situacao.cstat in CSTAT_ENCERRADA and not foi_cancelada(documento):
            documento.codigo_status = situacao.cstat
            documento.mensagem_status = situacao.motivo
    await _fechar_fatura(db, documento)
    for solto_id in situacao.pedidos_soltos:
        solto = await db.get_one(EventoV2, solto_id)
        await auditoria.registrar(
            db,
            acao="v2.nf3e.evento.reconsultar",
            recurso_tipo="evento_v2",
            ator=ator,
            tenant_id=documento.tenant_id,
            recurso_id=documento.chave,
            resultado=solto.estado,
            detalhe={
                "chave": documento.chave,
                "cstat": situacao.cstat,
                "idempotency_key": solto.idempotencia,
            },
        )
    await db.commit()
    return situacao


@dataclass(frozen=True, slots=True)
class Cancelamento:
    evento: NfeEvento
    #: O evento já estava registrado aqui com prova: nada foi transmitido.
    ja_registrado: bool
    #: Recusa da repetição de tentativa sem resposta (ou em 631): não diz se a anterior foi registrada, e a linha segue
    #: sem desfecho (`app.core.retorno_de_evento`). `cstat` e `motivo` são os desta recusa, que a linha não grava.
    desfecho_pendente: bool = False
    cstat: str | None = None
    motivo: str | None = None


#: Resultado de qualquer evento do emitente (mesmo desenho do cancelamento).
RegistroEvento = Cancelamento


def _exigir_autorizada(documento: FiscalDocument, rotulo: str) -> str:
    """Protocolo da NF3e viva: os três eventos pedem a nota autorizada (L04/L05 218; NT 2026.001 L04 e Q05)."""
    if not documento.protocolo or not documento.xml_autorizado or encerrada_sem_prova(documento):
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"{rotulo} pede NF3e autorizada, com protocolo gravado",
        )
    if foi_cancelada(documento):
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"{rotulo}: a NF3e já está cancelada (MOC NF3e 1.00a, L05; NT 2026.001, L04, 218)",
        )
    return documento.protocolo


async def _transmitir_evento(
    db: AsyncSession,
    documento: FiscalDocument,
    *,
    tipo: str,
    trava: str,
    evento: NfeEvento,
    assinado: bytes,
    transporte: TransporteSOAP,
    url: str,
    chave_circuito: str,
    ao_registrar_intencao: Callable[[NfeEvento], None] | None,
    ausencia_provada: bool = False,
) -> RegistroEvento:
    """Intenção gravada e reservada (commit) antes da rede, envio sem trava, e o desfecho gravado sobre o evento e o
    documento relidos com a trava retomada (`app.core.retorno_de_evento`). `ausencia_provada`: a intenção reaproveitada
    é de um pedido que a reconsulta provou não registrado (não há dúvida anterior)."""
    exigir_sem_reserva_vigente(evento)
    tenant_id = documento.tenant_id
    chave, ambiente = documento.chave or "", tp_amb(documento.ambiente)
    nova = inspect(evento).transient
    # Tentativa anterior sem resposta, ou que o 631 disse existir: o evento pode estar registrado, e a linha guarda o XML
    # dela até um desfecho deste envio que a substitua.
    pendente = (
        not nova
        and not ausencia_provada
        and (pode_estar_registrado(evento) or evento.cstat == evento_nf3e.CSTAT_DUPLICADO)
    )
    #: Ligada também se outra tentativa tomar a reserva durante a rede (`transmitir`).
    duvida = Duvida(pendente)
    recusada: dict[str, Any] | None = None
    if not pendente:
        recusada = None if nova else foto_do_desfecho(evento)
        evento.motivo = None
        evento.xml_evento = assinado.decode("utf-8")
    evento.cstat = None
    await travar_linhas_do_evento(db, documento.id)
    db.add(evento)
    await db.flush()
    if ao_registrar_intencao is not None:
        ao_registrar_intencao(evento)
    dono = reservar(evento)
    await db.commit()

    async def enviar() -> tuple[evento_nf3e.RetornoEvento, bytes | None]:
        elemento = await executar(
            registro_padrao,
            chave_circuito,
            lambda: evento_nf3e.enviar(transporte, url=url, evento_assinado=assinado),
            erros_transitorios=(ErroTransporte,),
        )
        try:
            retorno = evento_nf3e.interpretar(elemento)
            proc = (
                evento_nf3e.montar_proc(assinado, retorno.retorno_xml, chave=chave, tp_amb=ambiente)
                if retorno.registrado
                else None
            )
        except ErroNF3e as exc:
            raise RetornoSemProva(
                detalhe=(
                    f"resposta do autorizador sem prova deste evento ({exc}); o desfecho é desconhecido: "
                    "reconsulte a NF3e"
                ),
                elemento=elemento,
            ) from exc
        return retorno, proc

    async def retomar() -> None:
        # `tenant_id` lido antes: um rollback do comum expira os objetos da sessão.
        await travar(db, tenant_id, trava)

    try:
        # Nada saiu (circuito aberto, A1 que não abre): a intenção criada agora sai, e a sequência dela volta, se a
        # reserva ainda é desta tentativa (`transmitir`); a linha que outra tentativa tomou não é tocada. O SOAP Fault não
        # prova isso: a intenção fica, sem desfecho, até a consulta.
        retorno, proc = await transmitir(
            db,
            evento,
            retomar_trava=retomar,
            enviar=enviar,
            dono=dono,
            nova=nova,
            recusada=recusada,
            duvida=duvida,
        )
    except ErroDeCliente as exc:
        if exc.codigo is not CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO:
            raise
        # A reconsulta (ou outro envio) concluiu o evento enquanto esta aguardava: com prova, a resposta é a dela.
        await db.refresh(evento)
        await db.refresh(documento)
        if evento.proc_evento is None:
            raise
        if tipo != evento_nf3e.TIPO_CANCELAMENTO and not _mesmo_conteudo(evento, assinado):
            # A prova é a do evento que outro sistema registrou nesta sequência, e o pedido já saiu dela (`_gravar_eventos`).
            raise ErroDeCliente(
                CodigoErro.EVENTO_SEQUENCIA_EM_USO,
                detalhe=(
                    f"a sequência {evento.sequencia} do evento {tipo} é, no autorizador, de um evento de outro conteúdo: o "
                    "deste pedido NÃO foi registrado; repita o pedido, e ele sai na sequência seguinte"
                ),
            ) from exc
        return RegistroEvento(evento=evento, ja_registrado=True)
    # A recusa da repetição fala só dela: a linha segue sem desfecho, com o XML que tinha.
    em_duvida = duvida.existe and proc is None and retorno.cstat != evento_nf3e.CSTAT_DUPLICADO
    async with concluindo(db, evento, retomar, dono):
        if not em_duvida:
            evento.reservado_ate = None
            evento.cstat = retorno.cstat
            evento.motivo = retorno.motivo
        if proc is not None:
            evento.xml_evento = assinado.decode("utf-8")
            evento.protocolo_evento = retorno.protocolo
            evento.proc_evento = proc.decode("utf-8")
            if tipo == evento_nf3e.TIPO_CANCELAMENTO:
                documento = await relido(db, documento)
                _marcar_cancelada(documento, retorno.motivo)
                await _fechar_fatura(db, documento)
        await db.commit()
    return RegistroEvento(
        evento=evento,
        ja_registrado=False,
        desfecho_pendente=em_duvida,
        cstat=retorno.cstat,
        motivo=retorno.motivo,
    )


def _agora() -> datetime:
    return datetime.now(UTC).astimezone(FUSO_BRASILIA)


def trava_do_evento(chave: str | None, tipo: str | None) -> str:
    """A trava do evento, tomada antes das linhas do documento e do registro (`app.contrato_v2.venda.ORDEM_DAS_TRAVAS`)."""
    return f"evento:nf3e:{chave}:{tipo}"


async def cancelar(
    db: AsyncSession,
    documento: FiscalDocument,
    *,
    justificativa: str,
    certificado: CertificadoA1,
    transporte: TransporteSOAP,
    url: str,
    chave_circuito: str,
    ao_registrar_intencao: Callable[[NfeEvento], None] | None = None,
) -> Cancelamento:
    """Registra o 110111. Recusas locais antes de gravar; intenção gravada e reservada (commit) antes da rede, que
    corre sem trava (ver o topo do módulo)."""
    trava = trava_do_evento(documento.chave, evento_nf3e.TIPO_CANCELAMENTO)
    await travar(db, documento.tenant_id, trava)
    existente = await db.scalar(
        select(NfeEvento).where(
            NfeEvento.fiscal_document_id == documento.id,
            NfeEvento.tipo_evento == evento_nf3e.TIPO_CANCELAMENTO,
            NfeEvento.sequencia == evento_nf3e.SEQUENCIA_CANCELAMENTO,
        )
    )
    if existente is not None and existente.proc_evento is not None:
        if ao_registrar_intencao is not None:
            ao_registrar_intencao(existente)
        return Cancelamento(evento=existente, ja_registrado=True)
    protocolo = _exigir_autorizada(documento, "cancelamento")
    if finalidade(documento.xml_assinado or "") == "2":
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe="MOC NF3e 1.00a, Visão Geral §6.1, L08 (505): NF3e de substituição não pode ser cancelada",
        )
    assinado = evento_nf3e.montar_cancelamento(
        chave=documento.chave or "",
        tp_amb=tp_amb(documento.ambiente),
        protocolo=protocolo,
        justificativa=justificativa,
        dh_evento=_agora(),
        certificado=certificado,
    )
    evento = existente or NfeEvento(
        tenant_id=documento.tenant_id,
        fiscal_document_id=documento.id,
        tipo_evento=evento_nf3e.TIPO_CANCELAMENTO,
        sequencia=evento_nf3e.SEQUENCIA_CANCELAMENTO,
    )
    return await _transmitir_evento(
        db,
        documento,
        tipo=evento_nf3e.TIPO_CANCELAMENTO,
        trava=trava,
        evento=evento,
        assinado=assinado,
        transporte=transporte,
        url=url,
        chave_circuito=chave_circuito,
        ao_registrar_intencao=ao_registrar_intencao,
    )


async def _intencao_de_sequencia(
    db: AsyncSession, documento: FiscalDocument, tipo: str, reaproveitar: NfeEvento | None
) -> NfeEvento:
    """Evento da próxima sequência do tipo (L02/Q02: 1 a 999), ou a intenção sem prova que o pedido já tinha."""
    if reaproveitar is not None:
        return reaproveitar
    ultima = await db.scalar(
        select(func.max(NfeEvento.sequencia)).where(
            NfeEvento.fiscal_document_id == documento.id, NfeEvento.tipo_evento == tipo
        )
    )
    sequencia = (ultima or 0) + 1
    if sequencia > evento_nf3e.SEQUENCIA_MAXIMA:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"o tipo {tipo} já tem {evento_nf3e.SEQUENCIA_MAXIMA} eventos nesta NF3e "
                "(NT 2026.001 v1.01, L02/Q02, 636)"
            ),
        )
    return NfeEvento(
        tenant_id=documento.tenant_id,
        fiscal_document_id=documento.id,
        tipo_evento=tipo,
        sequencia=sequencia,
    )


async def registrar_de_pagamento(
    db: AsyncSession,
    documento: FiscalDocument,
    *,
    tipo: str,
    montar: Callable[[str, int, datetime], bytes],
    transporte: TransporteSOAP,
    url: str,
    chave_circuito: str,
    ao_registrar_intencao: Callable[[NfeEvento], None],
    reaproveitar: NfeEvento | None = None,
) -> RegistroEvento:
    """110300 ou 110301 (NT 2026.001 v1.01 §3 e §4). `montar(protocolo, sequencia, dh_evento)` monta e assina
    com o certificado que o chamador abriu.

    `reaproveitar`: a intenção sem prova de uma tentativa do mesmo pedido que a reconsulta provou não registrada;
    a sequência dela é usada de novo (o autorizador não a guardou).
    """
    trava = trava_do_evento(documento.chave, tipo)
    await travar(db, documento.tenant_id, trava)
    protocolo = _exigir_autorizada(documento, f"evento {tipo}")
    if reaproveitar is not None:
        # Quem chama a leu antes da trava do documento: a consulta pode ter gravado a prova nela, ou tê-la apagado.
        reaproveitar = await db.scalar(
            select(NfeEvento)
            .where(NfeEvento.id == reaproveitar.id)
            .execution_options(populate_existing=True)
        )
        if reaproveitar is not None and reaproveitar.proc_evento is not None:
            if _mesmo_conteudo(reaproveitar, montar(protocolo, reaproveitar.sequencia, _agora())):
                return RegistroEvento(evento=reaproveitar, ja_registrado=True)
            # A sequência é, no autorizador, de um evento de outro conteúdo: este vai à seguinte.
            reaproveitar = None
    evento = await _intencao_de_sequencia(db, documento, tipo, reaproveitar)
    assinado = montar(protocolo, evento.sequencia, _agora())
    return await _transmitir_evento(
        db,
        documento,
        tipo=tipo,
        trava=trava,
        evento=evento,
        assinado=assinado,
        transporte=transporte,
        url=url,
        chave_circuito=chave_circuito,
        ao_registrar_intencao=ao_registrar_intencao,
        ausencia_provada=reaproveitar is not None,
    )


__all__ = [
    "CANCELADA",
    "CSTAT_ENCERRADA",
    "EMITIR_COM_NUMERO_NOVO",
    "RECUSA_ENVELOPE",
    "SEM_CONFIRMACAO",
    "TP_EMIS_OFFLINE",
    "Cancelamento",
    "RegistroEvento",
    "RespostaForaDoLeiaute",
    "cancelar",
    "certificado_do_emitente",
    "documento_da_chave",
    "em_contingencia",
    "emitir",
    "emitir_em_contingencia",
    "encerrada_sem_prova",
    "finalidade",
    "numero_de_outra_nota",
    "numero_reaproveitavel",
    "reconsultar",
    "registrar_de_pagamento",
    "relido",
    "sem_desfecho",
    "trava_do_evento",
    "uf_da_chave",
    "url_do_servico",
]
