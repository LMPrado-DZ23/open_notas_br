"""Fluxos com banco: gravar, transmitir, consultar, status e cancelar. Usados pelas rotas v1 e v2 de cada documento.

Ordem da emissão, e por que ela importa (o pacote de cada documento faz os passos 1 a 4 e chama `gravar`):

1. **conferência** do pedido, sem efeito colateral;
2. **certificado** do emitente (CNPJ-base igual ao do emitente: Visão Geral §3.2.4 e regra E03, rejeição 213);
3. **número** reservado por identidade, modelo, série e ambiente (`app.dfe_servicos.numeracao`), na mesma transação;
4. **gera, assina e valida** no XSD; fora do leiaute é `REGRA_LEIAUTE` e o rollback devolve o número;
5. o documento é **gravado antes do envio** (commit de quem chama): se a conexão cai depois de enviar, o documento
   existe aqui, com o XML assinado, e a consulta pela chave resolve o desfecho — reenviar às cegas pode duplicar;
6. **transmite** pelo circuito da UF e só grava autorizado com `prot*` e `nProt` de 16 dígitos; `cStat` de
   autorização sem protocolo fica `SEM_CONF` (sem prova). `SEM_CONF` é rótulo interno: nunca sai como `cStat`.

Toda gravação que depende da resposta da rede relê o documento **com trava** depois dela (`reler`): outra
requisição pode ter autorizado ou cancelado o documento enquanto esta esperava, e a prova gravada não é trocada.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.core import auditoria, recepcao_compactada
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.ufs import codigo_de, sigla_de
from app.core.xml_seguro import parser_endurecido
from app.db.documento_travado import reler_com_trava
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.dfe_servicos import ErroLeiaute, Perfil, consulta, evento, xsd
from app.dfe_servicos.autorizacao import (
    CSTAT_AUTORIZADA,
    Resultado,
    interpretar_retorno,
    montar_proc,
)
from app.dfe_servicos.qrcode import SemFonteOficial
from app.nfe.reconciliacao import tem_autorizacao
from app.nfe.transporte import ErroTransporte, TransporteSOAP

SEM_CONFIRMACAO = "SEM_CONF"
#: Eventos do emitente cuja prova a consulta completa: cancelamento e, na NFAg e na NFGás, a vinculação de
#: pagamento e o cancelamento dela (NT 2026.001 v1.01).
EVENTOS_DO_EMITENTE = (
    evento.TIPO_CANCELAMENTO,
    evento.TIPO_VINCULACAO,
    evento.TIPO_CANCELAMENTO_VINCULACAO,
)


def recusa_de_leiaute(exc: ErroLeiaute) -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.REGRA_LEIAUTE,
        detalhe=str(exc),
        detalhes=[{"regra": exc.regra, "recebido": str(exc)[:500]}],
    )


def sem_fonte(perfil: Perfil, exc: SemFonteOficial) -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.CAPACIDADE_INDISPONIVEL, detalhe=str(exc), capacidade=perfil.slug
    )


async def url_servico(
    perfil: Perfil, db: AsyncSession, *, uf: str, ambiente: str, servico: ServicoSefaz
) -> str:
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == perfil.modelo,
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.ambiente == ambiente,
            WebserviceSefaz.servico == servico,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint {servico} da {perfil.rotulo} para {uf.upper()} no ambiente {ambiente}",
        )
    return url


async def certificado_do_emitente(perfil: Perfil, db: AsyncSession, tenant: Tenant, cnpj: str):
    registro = await certificados.ativo(db, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe=f"nenhum certificado A1 ativo: a {perfil.rotulo} precisa ser assinada pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro, operacao="assinatura")
    do_certificado = re.sub(r"[^0-9A-Z]", "", (getattr(certificado, "cnpj", None) or "").upper())
    if do_certificado[:8] != cnpj[:8]:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE,
            detalhe=(
                f"CNPJ-base do certificado {do_certificado[:8] or 'ausente'} ≠ CNPJ-base do emitente "
                f"{cnpj[:8]} ({perfil.moc}, regra E03, rejeição 213)"
            ),
        )
    return certificado


async def gerar_documento(
    perfil: Perfil,
    gerar_assinado: Callable[..., tuple[str, bytes]],
    db: AsyncSession,
    *,
    tenant: Tenant,
    emitente: Any,
    documento: Any,
    totais: Any,
    serie: int,
    ambiente: AmbienteFiscal,
    dh_emissao: datetime,
    certificado,
    numero: int | None = None,
    contingencia: tuple[datetime, str] | None = None,
) -> FiscalDocument:
    """Reserva o número (ou usa o dado), gera, assina, valida e acrescenta o documento à sessão (sem commit).

    `gerar_assinado(emitente, documento, identificacao, totais, certificado, cuf=...)` é o gerador do documento.
    `contingencia` (`dhCont`, `xJust`) emite off-line (`tpEmis` 2, §11.1): mesma numeração, chave com o tpEmis 2 e
    QR Code com o `sign`; quem chama grava a linha de `documentos_contingencia` no mesmo commit.
    """
    from app.dfe_servicos import leiaute, numeracao

    tp = tp_amb(ambiente)
    if numero is None:
        numero = await numeracao.reservar(
            db, tenant.id, modelo=perfil.modelo, cnpj=emitente.CNPJ, serie=serie, ambiente=tp
        )
    identificacao = leiaute.Identificacao(
        serie=serie,
        numero=numero,
        cnf=leiaute.cnf_aleatorio(),
        ambiente=tp,
        dh_emissao=dh_emissao,
        tp_emis=leiaute.TP_EMIS_OFFLINE if contingencia else leiaute.TP_EMIS_NORMAL,
        dh_cont=contingencia[0] if contingencia else None,
        x_just=contingencia[1] if contingencia else None,
    )
    try:
        chave, xml = gerar_assinado(
            emitente,
            documento,
            identificacao,
            totais,
            certificado,
            cuf=codigo_de(emitente.enderEmit.UF),
        )
    except ErroLeiaute as exc:
        raise recusa_de_leiaute(exc) from exc
    except SemFonteOficial as exc:
        raise sem_fonte(perfil, exc) from exc
    gravado = gravar(
        db,
        perfil,
        tenant=tenant,
        ambiente=ambiente,
        chave=chave,
        numero=numero,
        serie=serie,
        xml=xml,
        contingencia=contingencia is not None,
    )
    await db.flush()
    return gravado


def gravar(
    db: AsyncSession,
    perfil: Perfil,
    *,
    tenant: Tenant,
    ambiente: AmbienteFiscal,
    chave: str,
    numero: int,
    serie: int,
    xml: bytes,
    contingencia: bool,
) -> FiscalDocument:
    """Acrescenta o documento gerado e assinado à sessão (sem commit nem flush)."""
    gravado = FiscalDocument(
        tenant_id=tenant.id,
        tipo_documento=perfil.tipo_documento,
        ambiente=ambiente,
        chave=chave,
        numero=str(numero),
        serie=str(serie),
        xml_assinado=xml.decode("utf-8"),
        emitido_em=datetime.now(UTC),
        mensagem_status=(
            "emitida em contingência off-line (tpEmis 2), sem autorização" if contingencia else None
        ),
    )
    db.add(gravado)
    return gravado


async def reler(perfil: Perfil, db: AsyncSession, documento: FiscalDocument) -> FiscalDocument:
    """O documento travado até o fim da transação, com o que está gravado agora (o mesmo objeto da sessão)."""
    atual = await reler_com_trava(db, documento.tenant_id, FiscalDocument.id == documento.id)
    if atual is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"a {perfil.rotulo} {documento.chave} não existe mais",
        )
    return atual


def fechado(documento: FiscalDocument) -> bool:
    """Autorização (ou cancelamento) já gravada: nenhuma resposta posterior a troca."""
    return tem_autorizacao(documento) or documento.cancelado_em is not None


async def anotar_falha(
    perfil: Perfil,
    db: AsyncSession,
    documento: FiscalDocument,
    *,
    mensagem: str,
    codigo: str | None = None,
) -> None:
    """Falha de rede depois do envio: anota sem prova, salvo se outra requisição já fechou o documento."""
    await reler(perfil, db, documento)
    if fechado(documento):
        return
    if codigo is not None:
        documento.codigo_status = codigo
    documento.mensagem_status = mensagem[:500]
    await db.flush()


def uf_do_documento(documento: FiscalDocument) -> str:
    """UF do autorizador: a do emitente, pela posição cUF da chave."""
    return sigla_de((documento.chave or "")[:2])


def circuito(perfil: Perfil, uf: str) -> str:
    return chave_sefaz(uf, perfil.slug)


async def transmitir(
    perfil: Perfil,
    db: AsyncSession,
    documento: FiscalDocument,
    *,
    transporte: TransporteSOAP,
    url: str,
    circuito: str,
) -> Resultado:
    """Envia o documento gravado e anota o desfecho (sem commit).

    Levanta `CircuitoAberto` (nada saiu), `ErroSefazDefinitivo` (SOAP Fault) e `ErroTransporte` (sem resposta).
    Resposta que chega depois de outra requisição fechar o documento não muda nada nele.
    """

    async def chamada():
        return await recepcao_compactada.enviar(
            transporte,
            url=url,
            xml_assinado=(documento.xml_assinado or "").encode("utf-8"),
            servico=perfil.recepcao,
            rotulo=perfil.rotulo,
        )

    resposta = await executar(
        registro_padrao, circuito, chamada, erros_transitorios=(ErroTransporte,)
    )
    resultado = interpretar_retorno(perfil, resposta.elemento)
    await reler(perfil, db, documento)
    if fechado(documento):
        return resultado
    documento.codigo_status = resultado.cstat
    documento.mensagem_status = (resultado.motivo or "")[:500] or None
    proc = _proc(perfil, documento, resultado) if _autoriza(documento, resultado) else None
    if proc is not None:
        documento.xml_autorizado = proc
        documento.protocolo = resultado.protocolo
    elif resultado.cstat in CSTAT_AUTORIZADA:
        # Autorização sem protocolo de 16 dígitos, de outra chave ou ambiente, ou com `prot*` fora do leiaute, não
        # é autorização: o desfecho fica sem prova, e a consulta pela chave resolve.
        documento.codigo_status = SEM_CONFIRMACAO
        documento.mensagem_status = f"autorizador respondeu {resultado.cstat} sem protocolo válido"
    # No banco antes de qualquer releitura (`reler` repõe o objeto com o que está gravado).
    await db.flush()
    return resultado


def _autoriza(documento: FiscalDocument, resultado: Resultado) -> bool:
    return resultado.autoriza(
        chave=documento.chave or "", tp_amb=tp_amb(AmbienteFiscal(documento.ambiente))
    )


def _proc(perfil: Perfil, documento: FiscalDocument, resultado: Resultado) -> str | None:
    """`*Proc` validado no XSD; `prot*` que não monta um processado válido não é prova."""
    assert resultado.protocolo_xml is not None  # só chamado com `autorizada`, que exige o prot*
    try:
        return montar_proc(
            perfil, (documento.xml_assinado or "").encode("utf-8"), resultado.protocolo_xml
        ).decode("utf-8")
    except ErroLeiaute:
        return None


async def consultar(
    perfil: Perfil,
    db: AsyncSession,
    documento: FiscalDocument,
    *,
    transporte: TransporteSOAP,
    url: str,
) -> consulta.Situacao:
    """Consulta a situação e completa a prova quando o autorizador a tiver (sem commit).

    Documento gravado sem desfecho que o autorizador lista como autorizado ganha o `*Proc`; cancelamento (101)
    listado marca `cancelado_em`. Nada que já tem prova é trocado.
    """
    situacao = await consulta.consultar(
        perfil,
        transporte,
        url=url,
        chave=documento.chave or "",
        tp_amb=tp_amb(AmbienteFiscal(documento.ambiente)),
    )
    await reler(perfil, db, documento)
    autorizacao = situacao.autorizacao
    proc = (
        _proc(perfil, documento, autorizacao)
        if documento.xml_autorizado is None and _autoriza(documento, autorizacao)
        else None
    )
    if proc is not None:
        documento.xml_autorizado = proc
        documento.protocolo = autorizacao.protocolo
        documento.codigo_status = autorizacao.cstat
        documento.mensagem_status = autorizacao.motivo
    if situacao.cstat == consulta.CSTAT_CANCELADA and documento.cancelado_em is None:
        documento.cancelado_em = datetime.now(UTC)
    await _prova_do_cancelamento(perfil, db, documento, situacao)
    await db.flush()
    return situacao


async def _prova_do_cancelamento(
    perfil: Perfil, db: AsyncSession, documento: FiscalDocument, situacao: consulta.Situacao
) -> None:
    """Evento do emitente aceito por 631 (ou sem desfecho) ganha o `procEvento*` que a consulta lista (§4.3.2).

    Só o do mesmo tipo e sequência, desta chave, neste ambiente, vinculado (135), com protocolo de 16 dígitos e
    válido no XSD. Vale para o cancelamento e para a vinculação de pagamento e o cancelamento dela.
    """
    pendentes = (
        await db.scalars(
            select(NfeEvento).where(
                NfeEvento.fiscal_document_id == documento.id,
                NfeEvento.tipo_evento.in_(EVENTOS_DO_EMITENTE),
                NfeEvento.proc_evento.is_(None),
            )
        )
    ).all()
    ambiente = tp_amb(AmbienteFiscal(documento.ambiente))
    for registro in pendentes:
        for item in situacao.eventos:
            resultado = _evento_vinculado(
                perfil,
                item,
                chave=documento.chave or "",
                ambiente=ambiente,
                tipo=registro.tipo_evento,
                sequencia=registro.sequencia,
            )
            if resultado is not None:
                registro.cstat = resultado.cstat
                registro.motivo = resultado.motivo
                registro.protocolo_evento = resultado.protocolo
                registro.proc_evento = item.xml.decode("utf-8")
                break


def _evento_vinculado(
    perfil: Perfil,
    item: consulta.EventoConsultado,
    *,
    chave: str,
    ambiente: str,
    tipo: str,
    sequencia: int,
) -> evento.ResultadoEvento | None:
    if item.tipo != tipo or item.sequencia != sequencia:
        return None
    proc = etree.fromstring(item.xml, parser_endurecido())
    try:
        xsd.validar(perfil, proc, perfil.xsd(perfil.proc_evento))
    except ErroLeiaute:
        return None
    retorno = proc.find(f"{{{perfil.ns}}}{perfil.ret_evento}")
    resultado = evento.interpretar_retorno(perfil, retorno)
    vinculado = resultado.registrado and resultado.cstat == evento.CSTAT_VINCULADO
    prova = confere(resultado, chave=chave, ambiente=ambiente, tipo=tipo, sequencia=sequencia)
    return resultado if vinculado and prova else None


# ------------------------------------------------------------------------------------------- cancelamento


@dataclass(frozen=True, slots=True)
class Cancelamento:
    registro: NfeEvento
    aceito: bool
    duplicado: bool
    #: O documento ficou cancelado: 135 (evento vinculado) ou 631 (o cancelamento já existe). 134 e 136 registram
    #: o evento sem vinculá-lo a um documento autorizado (§5.1.7) e não cancelam.
    cancelou: bool


def cnpj_emitente(perfil: Perfil, documento: FiscalDocument) -> str:
    raiz = etree.fromstring((documento.xml_assinado or "").encode("utf-8"), parser_endurecido())
    return raiz.findtext(f".//{{{perfil.ns}}}emit/{{{perfil.ns}}}CNPJ") or ""


def confere(
    resultado: evento.ResultadoEvento,
    *,
    chave: str,
    ambiente: str,
    tipo: str = evento.TIPO_CANCELAMENTO,
    sequencia: int = evento.SEQUENCIA_CANCELAMENTO,
) -> bool:
    """O retorno prova **este** evento? Ambiente, chave, tipo e sequência têm de vir e bater.

    O `TRetEvento` deixa `chNFAg`/`chNFGas`, `tpEvento` e `nSeqEvento` opcionais (0-1): o retorno sem eles é válido
    no XSD, mas não diz de qual documento nem de qual evento fala, e não prova nada. Faltando um, a tentativa fica
    pendente e o desfecho sai da consulta, que traz o `procEvento*` completo. Só vale para aceite: a rejeição pode
    vir sem os campos.
    """
    return (
        resultado.ambiente == ambiente
        and resultado.chave == chave
        and resultado.tipo == tipo
        and resultado.sequencia == str(sequencia)
    )


async def cancelar(
    perfil: Perfil,
    db: AsyncSession,
    *,
    tenant: Tenant,
    documento: FiscalDocument,
    justificativa: str,
    transporte: TransporteSOAP,
    url: str,
) -> Cancelamento:
    """Registra o cancelamento (110111, sequência 1) e grava a prova. Commit próprio, como o MDF-e.

    A intenção é gravada **antes** do envio (linha com o evento assinado e `cstat` nulo): sem resposta, o pedido
    repetido reenvia o mesmo evento, e um 631 depois dele vale como aceite — o evento é único por documento. Já
    registrado (135/134/136 ou 631), devolve o gravado sem chamar o autorizador.
    """
    chave = documento.chave or ""
    trava = f"evento:{perfil.slug}:{chave}:{evento.TIPO_CANCELAMENTO}"
    await travar(db, tenant.id, trava)
    registro = await db.scalar(
        select(NfeEvento).where(
            NfeEvento.fiscal_document_id == documento.id,
            NfeEvento.tipo_evento == evento.TIPO_CANCELAMENTO,
        )
    )
    # Aceite gravado: registro com prova (procEvento*) ou duplicidade (o evento é único por documento).
    if registro is not None and (
        registro.proc_evento is not None or registro.cstat == evento.CSTAT_DUPLICADO
    ):
        return Cancelamento(
            registro, aceito=True, duplicado=True, cancelou=documento.cancelado_em is not None
        )
    if not documento.protocolo or documento.cancelado_em is not None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"cancelamento pede {perfil.rotulo} autorizada e não cancelada",
        )
    cnpj = cnpj_emitente(perfil, documento)
    certificado = await certificado_do_emitente(perfil, db, tenant, cnpj)
    ambiente = tp_amb(AmbienteFiscal(documento.ambiente))
    try:
        assinado = evento.assinar(
            perfil,
            evento.montar_cancelamento(
                perfil,
                chave=chave,
                cnpj=cnpj,
                protocolo=documento.protocolo,
                justificativa=justificativa,
                tp_amb=ambiente,
                momento=datetime.now(UTC),
            ),
            certificado,
        )
    except ErroLeiaute as exc:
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

    uf = uf_do_documento(documento)

    async def chamada():
        return await evento.enviar(perfil, transporte, url=url, evento_assinado=assinado)

    resposta = await executar(
        registro_padrao,
        chave_sefaz(uf, f"{perfil.slug}-evento"),
        chamada,
        erros_transitorios=(ErroTransporte,),
    )
    resultado = evento.interpretar_retorno(perfil, resposta.elemento)
    duplicado = resultado.cstat == evento.CSTAT_DUPLICADO
    aceito = resultado.registrado or duplicado
    proc = None
    try:
        if aceito and not confere(resultado, chave=chave, ambiente=ambiente):
            raise perfil.erro(
                "o retorno não prova o evento enviado (ambiente, chave, tipo ou sequência ausente ou "
                "divergente); consulte o documento para gravar o desfecho",
                regra=perfil.regra_xsd,
            )
        if resultado.registrado:
            proc = evento.montar_proc(perfil, assinado, resposta.elemento).decode("utf-8")
    except ErroLeiaute as exc:
        # Registro anunciado sem prova que confere não é aceite: a intenção fica pendente, sem desfecho.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"{exc}; o desfecho não foi gravado. Repita o mesmo pedido",
        ) from exc
    # A trava caiu no commit da intenção: outro pedido (ou a consulta) pode ter gravado a prova enquanto este
    # esperava a resposta (que então é 631). A prova gravada não é trocada. Documento antes do evento.
    await travar(db, tenant.id, trava)
    await reler(perfil, db, documento)
    await db.refresh(registro, with_for_update=True)
    if registro.proc_evento is not None:
        return Cancelamento(
            registro, aceito=True, duplicado=True, cancelou=documento.cancelado_em is not None
        )
    registro.cstat = resultado.cstat
    registro.motivo = resultado.motivo
    registro.protocolo_evento = resultado.protocolo if resultado.registrado else None
    registro.proc_evento = proc
    cancelou = resultado.cstat == evento.CSTAT_VINCULADO or duplicado
    if cancelou:
        documento.cancelado_em = datetime.now(UTC)
    await auditoria.registrar(
        db,
        acao=f"{perfil.slug}.evento",
        recurso_tipo=perfil.slug,
        recurso_id=chave,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado=resultado.cstat,
        detalhe={"chave": chave, "tipo_evento": evento.TIPO_CANCELAMENTO, "aceito": aceito},
    )
    await db.commit()
    return Cancelamento(registro, aceito=aceito, duplicado=duplicado, cancelou=cancelou)


__all__ = [
    "EVENTOS_DO_EMITENTE",
    "SEM_CONFIRMACAO",
    "Cancelamento",
    "anotar_falha",
    "cancelar",
    "certificado_do_emitente",
    "circuito",
    "cnpj_emitente",
    "consultar",
    "fechado",
    "gerar_documento",
    "gravar",
    "recusa_de_leiaute",
    "reler",
    "sem_fonte",
    "transmitir",
    "uf_do_documento",
    "url_servico",
]
