"""Fluxos da NFCom com banco: gerar, transmitir, consultar e cancelar. Usados pela rota v1 e pelo `/v2/nfcom`.

Ordem da emissão, e por que ela importa:

1. **conferência** do pedido (`app.nfcom.pedido.conferir`), sem efeito colateral;
2. **certificado** do emitente (CNPJ-base igual ao do emitente: MOC NFCom 1.00a §3.2.4 e regra E03, rejeição 213);
3. **número** reservado por identidade, modelo, série e ambiente (`app.nfcom.numeracao`), na mesma transação;
4. **gera, assina e valida** no XSD; fora do leiaute é `REGRA_LEIAUTE` e o rollback devolve o número;
5. o documento é **gravado antes do envio** (commit de quem chama): se a conexão cai depois de enviar, a NFCom
   existe aqui, com o XML assinado, e a consulta pela chave resolve o desfecho — reenviar às cegas pode duplicar;
6. **transmite** pelo circuito da UF e só grava autorizada com `protNFCom` e `nProt` de 16 dígitos; `cStat` de
   autorização sem protocolo fica `SEM_CONF` (sem prova). `SEM_CONF` é rótulo interno: nunca sai como `cStat`.

Toda gravação que depende da resposta da rede relê o documento **com trava** depois dela (`reler`): outra
requisição pode ter autorizado ou cancelado a NFCom enquanto esta esperava, e a prova gravada não é trocada.

Produção fica **desligada por padrão**, por tenant: exige o modelo `nfcom` habilitado pelo operador
(`tenants.producao_modelos`) **e** o escopo `producao` na chave de API (mesma regra do `/v2`, ONB-070/074).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from lxml import etree
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.core import auditoria
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.ufs import codigo_de, sigla_de
from app.core.xml_seguro import parser_endurecido
from app.db.documento_travado import reler_com_trava
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfcom import MODELO, NS, ErroNFCom, consulta, evento, gerador, numeracao, transmissao, xsd
from app.nfcom.autorizacao import CSTAT_AUTORIZADA, ResultadoNFCom, interpretar_retorno, montar_proc
from app.nfcom.pedido import DocumentoNFComIn, EmitenteNFComIn, Totais
from app.nfcom.qrcode import SemFonteOficial
from app.nfe.reconciliacao import tem_autorizacao
from app.nfe.transporte import ErroTransporte, TransporteSOAP

#: Valor do modelo em `tenants.producao_modelos` (o mesmo slug do `/v2`).
SLUG = "nfcom"
SEM_CONFIRMACAO = "SEM_CONF"


def recusa_de_leiaute(exc: ErroNFCom) -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.REGRA_LEIAUTE,
        detalhe=str(exc),
        detalhes=[{"regra": exc.regra, "recebido": str(exc)[:500]}],
    )


def sem_fonte(exc: SemFonteOficial) -> ErroDeCliente:
    return ErroDeCliente(CodigoErro.CAPACIDADE_INDISPONIVEL, detalhe=str(exc), capacidade="nfcom")


async def url_servico(db: AsyncSession, *, uf: str, ambiente: str, servico: ServicoSefaz) -> str:
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == MODELO,
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.ambiente == ambiente,
            WebserviceSefaz.servico == servico,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint {servico} da NFCom para {uf.upper()} no ambiente {ambiente}",
        )
    return url


async def certificado_do_emitente(db: AsyncSession, tenant: Tenant, cnpj: str):
    registro = await certificados.ativo(db, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: a NFCom precisa ser assinada pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro, operacao="assinatura")
    do_certificado = re.sub(r"[^0-9A-Z]", "", (getattr(certificado, "cnpj", None) or "").upper())
    if do_certificado[:8] != cnpj[:8]:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE,
            detalhe=(
                f"CNPJ-base do certificado {do_certificado[:8] or 'ausente'} ≠ CNPJ-base do emitente "
                f"{cnpj[:8]} (MOC NFCom 1.00a, regra E03, rejeição 213)"
            ),
        )
    return certificado


async def gerar_documento(
    db: AsyncSession,
    *,
    tenant: Tenant,
    emitente: EmitenteNFComIn,
    documento: DocumentoNFComIn,
    totais: Totais,
    serie: int,
    ambiente: AmbienteFiscal,
    dh_emissao: datetime,
    certificado,
    numero: int | None = None,
) -> FiscalDocument:
    """Reserva o número (ou usa o dado), gera, assina, valida e acrescenta o documento à sessão (sem commit)."""
    tp = tp_amb(ambiente)
    if numero is None:
        numero = await numeracao.reservar(
            db, tenant.id, cnpj=emitente.CNPJ, serie=serie, ambiente=tp
        )
    identificacao = gerador.Identificacao(
        serie=serie, numero=numero, cnf=gerador.cnf_aleatorio(), ambiente=tp, dh_emissao=dh_emissao
    )
    try:
        chave, xml = gerador.gerar_assinado(
            emitente,
            documento,
            identificacao,
            totais,
            certificado,
            cuf=codigo_de(emitente.enderEmit.UF),
        )
    except ErroNFCom as exc:
        raise recusa_de_leiaute(exc) from exc
    except SemFonteOficial as exc:
        raise sem_fonte(exc) from exc
    gravado = FiscalDocument(
        tenant_id=tenant.id,
        tipo_documento=TipoDocumento.NFCOM,
        ambiente=ambiente,
        chave=chave,
        numero=str(numero),
        serie=str(serie),
        xml_assinado=xml.decode("utf-8"),
        emitido_em=datetime.now(UTC),
    )
    db.add(gravado)
    await db.flush()
    return gravado


async def reler(db: AsyncSession, documento: FiscalDocument) -> FiscalDocument:
    """O documento travado até o fim da transação, com o que está gravado agora (o mesmo objeto da sessão)."""
    atual = await reler_com_trava(db, documento.tenant_id, FiscalDocument.id == documento.id)
    if atual is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"a NFCom {documento.chave} não existe mais",
        )
    return atual


def fechado(documento: FiscalDocument) -> bool:
    """Autorização (ou cancelamento) já gravada: nenhuma resposta posterior a troca."""
    return tem_autorizacao(documento) or documento.cancelado_em is not None


def encerrada_sem_prova(documento: FiscalDocument) -> bool:
    """O autorizador disse 101 na consulta, mas o `procEventoNFCom` do cancelamento desta nota ainda não está
    gravado: nem autorizada, nem cancelada. A reconsulta (ou o pedido de cancelamento repetido) decide."""
    return documento.codigo_status == consulta.CSTAT_CANCELADA and documento.cancelado_em is None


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


def uf_do_documento(documento: FiscalDocument) -> str:
    """UF do autorizador: a do emitente, pela posição cUF da chave."""
    return sigla_de((documento.chave or "")[:2])


async def transmitir(
    db: AsyncSession,
    documento: FiscalDocument,
    *,
    transporte: TransporteSOAP,
    url: str,
    circuito: str,
) -> ResultadoNFCom:
    """Envia a NFCom gravada e anota o desfecho no documento (sem commit).

    Levanta `CircuitoAberto` (nada saiu), `ErroSefazDefinitivo` (SOAP Fault) e `ErroTransporte` (sem resposta).
    Resposta que chega depois de outra requisição fechar o documento não muda nada nele.
    """

    async def chamada():
        return await transmissao.enviar(
            transporte, url=url, nfcom_assinada=(documento.xml_assinado or "").encode("utf-8")
        )

    resposta = await executar(
        registro_padrao, circuito, chamada, erros_transitorios=(ErroTransporte,)
    )
    resultado = interpretar_retorno(resposta.elemento)
    await reler(db, documento)
    if fechado(documento):
        return resultado
    documento.codigo_status = resultado.cstat
    documento.mensagem_status = (resultado.motivo or "")[:500] or None
    proc = _proc(documento, resultado) if _autoriza(documento, resultado) else None
    if proc is not None:
        documento.xml_autorizado = proc
        documento.protocolo = resultado.protocolo
    elif resultado.cstat in CSTAT_AUTORIZADA:
        # Autorização sem protocolo de 16 dígitos, de outra chave ou ambiente, ou com `protNFCom` fora do leiaute,
        # não é autorização (A5): o desfecho fica sem prova, e a consulta pela chave resolve.
        documento.codigo_status = SEM_CONFIRMACAO
        documento.mensagem_status = f"autorizador respondeu {resultado.cstat} sem protocolo válido"
    # No banco antes de qualquer releitura (`reler` repõe o objeto com o que está gravado).
    await db.flush()
    return resultado


def _autoriza(documento: FiscalDocument, resultado: ResultadoNFCom) -> bool:
    return resultado.autoriza(
        chave=documento.chave or "", tp_amb=tp_amb(AmbienteFiscal(documento.ambiente))
    )


def _proc(documento: FiscalDocument, resultado: ResultadoNFCom) -> str | None:
    """`nfcomProc` validado no XSD; `protNFCom` que não monta um processado válido não é prova."""
    assert resultado.protocolo_xml is not None  # só chamado com `autorizada`, que exige o protNFCom
    try:
        return montar_proc(
            (documento.xml_assinado or "").encode("utf-8"), resultado.protocolo_xml
        ).decode("utf-8")
    except ErroNFCom:
        return None


def circuito(uf: str) -> str:
    return chave_sefaz(uf, "nfcom")


async def consultar(
    db: AsyncSession, documento: FiscalDocument, *, transporte: TransporteSOAP, url: str
) -> consulta.Situacao:
    """Consulta a situação e completa a prova quando o autorizador a tiver (sem commit).

    NFCom gravada sem desfecho que o autorizador lista como autorizada ganha o `nfcomProc`. O cancelamento só é
    marcado (`cancelado_em`) com o `procEventoNFCom` da consulta: o cStat 101 sem ele deixa a situação incerta
    (`encerrada_sem_prova`). Nada que já tem prova é trocado.
    """
    situacao = await consulta.consultar(
        transporte,
        url=url,
        chave=documento.chave or "",
        tp_amb=tp_amb(AmbienteFiscal(documento.ambiente)),
    )
    if any(item.tipo == evento.TIPO_CANCELAMENTO for item in situacao.eventos):
        # Mesma trava e mesma ordem do cancelamento (evento, depois documento): a prova pode criar o registro.
        await travar(db, documento.tenant_id, _trava_cancelamento(documento))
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
    await _prova_do_cancelamento(db, documento, situacao)
    if (
        situacao.cstat == consulta.CSTAT_CANCELADA
        and tem_autorizacao(documento)
        and documento.cancelado_em is None
    ):
        # 101 sozinho não prova o cancelamento (nem desta nota nem deste ambiente): fica incerto até a consulta
        # listar o `procEventoNFCom` vinculado, como na NF3e.
        documento.codigo_status = consulta.CSTAT_CANCELADA
        documento.mensagem_status = situacao.motivo
    await _registrar_eventos_do_fisco(db, documento, situacao)
    await db.flush()
    return situacao


def _trava_cancelamento(documento: FiscalDocument) -> str:
    return f"evento:nfcom:{documento.chave}:{evento.TIPO_CANCELAMENTO}"


async def _registrar_eventos_do_fisco(
    db: AsyncSession, documento: FiscalDocument, situacao: consulta.Situacao
) -> None:
    """Eventos de marcação do Fisco (MOC §3.6.2) listados pela consulta: grava o `procEventoNFCom` de cada um que
    passa no XSD, está registrado e é desta chave, tipo, sequência e ambiente. O que já está gravado fica."""
    chave = documento.chave or ""
    ambiente = tp_amb(AmbienteFiscal(documento.ambiente))
    gravados = {
        (tipo, sequencia)
        for tipo, sequencia in await db.execute(
            select(NfeEvento.tipo_evento, NfeEvento.sequencia).where(
                NfeEvento.fiscal_document_id == documento.id
            )
        )
    }
    for item in situacao.eventos:
        if item.tipo not in evento.EVENTOS_DO_FISCO or (item.tipo, item.sequencia) in gravados:
            continue
        proc = etree.fromstring(item.xml, parser_endurecido())
        try:
            xsd.validar(proc, "procEventoNFCom_v1.00.xsd")
        except ErroNFCom:
            continue
        resultado = evento.interpretar_retorno(proc.find(f"{{{NS}}}retEventoNFCom"))
        # Só o 135 vincula o evento a esta NFCom autorizada (MOC §5.1.7): o 136 (NFCom inexistente quando o evento
        # chegou) e o 134 (NFCom em outra situação) não bloqueiam o cancelamento nem marcam a nota substituída.
        if (
            resultado.cstat != evento.CSTAT_VINCULADO
            or not resultado.registrado
            or not _confere(
                resultado, chave=chave, ambiente=ambiente, tipo=item.tipo, sequencia=item.sequencia
            )
        ):
            continue
        pedido = proc.find(f"{{{NS}}}eventoNFCom")
        db.add(
            NfeEvento(
                tenant_id=documento.tenant_id,
                fiscal_document_id=documento.id,
                tipo_evento=item.tipo,
                sequencia=item.sequencia,
                cstat=resultado.cstat,
                motivo=resultado.motivo,
                protocolo_evento=resultado.protocolo,
                xml_evento=etree.tostring(pedido).decode("utf-8"),
                proc_evento=item.xml.decode("utf-8"),
            )
        )
        gravados.add((item.tipo, item.sequencia))


@dataclass(frozen=True, slots=True)
class SituacaoFiscal:
    """Efeito dos eventos do Fisco gravados na situação da NFCom (MOC §6.1.1 e §6.1.2)."""

    eventos: tuple[NfeEvento, ...]

    def _quantos(self, *tipos: str) -> int:
        return sum(item.tipo_evento in tipos for item in self.eventos)

    @property
    def substituida(self) -> bool:
        """240140: outra NFCom a substituiu (situação 102); não pode mais ser cancelada (L06, 224)."""
        return self._quantos(evento.FISCO_SUBSTITUICAO) > 0

    @property
    def ajuste_ativo(self) -> bool:
        """240150 sem o 240151 correspondente: referenciada por NFCom de Ajuste autorizada (L08, 525)."""
        return self._quantos(evento.FISCO_AJUSTE) > self._quantos(evento.FISCO_AJUSTE_CANCELADO)

    @property
    def cofaturamento_ativo(self) -> bool:
        """240160 sem o 240161/240162: referenciada por NFCom de cofaturamento autorizada (L09, 526)."""
        return self._quantos(evento.FISCO_COFATURAMENTO) > self._quantos(
            *evento.FISCO_COFATURAMENTO_LIBERADO
        )


async def situacao_fiscal(db: AsyncSession, documento: FiscalDocument) -> SituacaoFiscal:
    eventos = await db.scalars(
        select(NfeEvento)
        .where(
            NfeEvento.fiscal_document_id == documento.id,
            NfeEvento.tipo_evento.in_(tuple(evento.EVENTOS_DO_FISCO)),
        )
        .order_by(NfeEvento.tipo_evento, NfeEvento.sequencia)
    )
    return SituacaoFiscal(tuple(eventos))


def exigir_cancelavel(fiscal: SituacaoFiscal) -> None:
    """Recusas do cancelamento que os eventos do Fisco gravados permitem conferir aqui (MOC §6.1.1)."""
    for bloqueia, regra in (
        (fiscal.substituida, "a NFCom foi substituída (L06, 224)"),
        (
            fiscal.ajuste_ativo,
            "a NFCom está referenciada por NFCom de Ajuste autorizada (L08, 525)",
        ),
        (
            fiscal.cofaturamento_ativo,
            "a NFCom está referenciada por NFCom de Cofaturamento autorizada (L09, 526)",
        ),
    ):
        if bloqueia:
            raise ErroDeCliente(CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO, detalhe=regra)


def finalidade(documento: FiscalDocument) -> str:
    """`ide/finNFCom` do XML gravado (0 normal, 3 substituição, 4 ajuste)."""
    raiz = etree.fromstring((documento.xml_assinado or "").encode("utf-8"), parser_endurecido())
    return raiz.findtext(f".//{{{NS}}}ide/{{{NS}}}finNFCom") or ""


async def conferir_cancelamento(db: AsyncSession, documento: FiscalDocument) -> None:
    """Recusas do cancelamento que se conferem sem ir à rede: L07 (a NFCom de substituição não se cancela, 524) e
    as do Fisco gravadas (L06, L08, L09)."""
    if finalidade(documento) == "3":
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe="a NFCom de substituição não pode ser cancelada (L07, 524)",
        )
    exigir_cancelavel(await situacao_fiscal(db, documento))


async def _prova_do_cancelamento(
    db: AsyncSession, documento: FiscalDocument, situacao: consulta.Situacao
) -> None:
    """Cancelamento com o `procEventoNFCom` que a consulta lista (§4.3.2): grava a prova e marca a NFCom cancelada.

    Só vale o evento desta chave, deste ambiente, de tipo 110111 e sequência 1, vinculado (135), com protocolo de
    16 dígitos e válido no XSD. Registro nosso ainda sem prova ganha o `procEventoNFCom`; sem registro (cancelado
    por outro meio), a prova cria o registro.
    """
    registro = await db.scalar(
        select(NfeEvento)
        .where(
            NfeEvento.fiscal_document_id == documento.id,
            NfeEvento.tipo_evento == evento.TIPO_CANCELAMENTO,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if registro is not None and registro.proc_evento is not None:
        return
    ambiente = tp_amb(AmbienteFiscal(documento.ambiente))
    for item in situacao.eventos:
        achado = _cancelamento_vinculado(item, chave=documento.chave or "", ambiente=ambiente)
        if achado is None:
            continue
        resultado, pedido = achado
        if registro is None:
            registro = NfeEvento(
                tenant_id=documento.tenant_id,
                fiscal_document_id=documento.id,
                tipo_evento=evento.TIPO_CANCELAMENTO,
                sequencia=evento.SEQUENCIA_CANCELAMENTO,
            )
            db.add(registro)
            registro.xml_evento = etree.tostring(pedido).decode("utf-8")
        registro.cstat = resultado.cstat
        registro.motivo = resultado.motivo
        registro.protocolo_evento = resultado.protocolo
        registro.proc_evento = item.xml.decode("utf-8")
        documento.cancelado_em = documento.cancelado_em or datetime.now(UTC)
        return


def _do_pedido(
    proc: etree._Element, *, chave: str, ambiente: str, tipo: str, sequencia: int
) -> etree._Element | None:
    """O `eventoNFCom` do `procEventoNFCom`, se é desta chave, deste ambiente, tipo e sequência."""
    pedido = proc.find(f"{{{NS}}}eventoNFCom")
    assert pedido is not None  # obrigatório no `procEventoNFCom`, validado no XSD antes
    campos = {
        tag: (pedido.findtext(f"{{{NS}}}infEvento/{{{NS}}}{tag}") or "").strip()
        for tag in ("chNFCom", "tpAmb", "tpEvento", "nSeqEvento")
    }
    esperado = {
        "chNFCom": chave,
        "tpAmb": ambiente,
        "tpEvento": tipo,
        "nSeqEvento": str(sequencia),
    }
    return pedido if campos == esperado else None


def _cancelamento_vinculado(
    item: consulta.EventoConsultado, *, chave: str, ambiente: str
) -> tuple[evento.ResultadoEvento, etree._Element] | None:
    """O cancelamento listado, se prova o desta nota: o pedido e o retorno falam desta chave, ambiente, tipo e
    sequência (todos presentes), e o evento está vinculado (135)."""
    if item.tipo != evento.TIPO_CANCELAMENTO:
        return None
    proc = etree.fromstring(item.xml, parser_endurecido())
    try:
        xsd.validar(proc, "procEventoNFCom_v1.00.xsd")
    except ErroNFCom:
        return None
    pedido = _do_pedido(
        proc,
        chave=chave,
        ambiente=ambiente,
        tipo=evento.TIPO_CANCELAMENTO,
        sequencia=evento.SEQUENCIA_CANCELAMENTO,
    )
    resultado = evento.interpretar_retorno(proc.find(f"{{{NS}}}retEventoNFCom"))
    vinculado = resultado.registrado and resultado.cstat == evento.CSTAT_VINCULADO
    if pedido is None or not vinculado or not _confere(resultado, chave=chave, ambiente=ambiente):
        return None
    return resultado, pedido


# ------------------------------------------------------------------------------------------- cancelamento


@dataclass(frozen=True, slots=True)
class Cancelamento:
    registro: NfeEvento
    aceito: bool
    duplicado: bool
    #: A NFCom ficou cancelada: 135 (evento vinculado), ou o 631 com o `procEventoNFCom` vinculado que a consulta
    #: trouxe. 134 e 136 registram o evento sem vinculá-lo a uma NFCom autorizada (§5.1.7) e não cancelam.
    cancelou: bool


def _cnpj_emitente(documento: FiscalDocument) -> str:
    raiz = etree.fromstring((documento.xml_assinado or "").encode("utf-8"), parser_endurecido())
    return raiz.findtext(f".//{{{NS}}}emit/{{{NS}}}CNPJ") or ""


def _confere(
    resultado: evento.ResultadoEvento,
    *,
    chave: str,
    ambiente: str,
    tipo: str = evento.TIPO_CANCELAMENTO,
    sequencia: int = evento.SEQUENCIA_CANCELAMENTO,
) -> bool:
    """O retorno prova **este** evento? Ambiente, chave, tipo e sequência têm de vir e bater.

    O `TRetEvento` deixa chave, tipo e sequência opcionais (0-1): o retorno sem eles é válido no XSD, mas não diz de
    qual NFCom nem de qual evento fala. Faltando um, não é prova: a tentativa fica pendente e o desfecho sai da
    consulta, que traz o `procEventoNFCom` completo. Rejeição pode vir sem os campos (não passa por aqui).
    """
    return (
        resultado.ambiente == ambiente
        and resultado.chave == chave
        and resultado.tipo == tipo
        and resultado.sequencia == str(sequencia)
    )


def _justificativa_gravada(registro: NfeEvento) -> str | None:
    """`xJust` do evento gravado (montado e assinado aqui)."""
    raiz = etree.fromstring((registro.xml_evento or "<x/>").encode("utf-8"), parser_endurecido())
    return raiz.findtext(f".//{{{NS}}}xJust")


async def _assinar_cancelamento(
    db: AsyncSession,
    tenant: Tenant,
    documento: FiscalDocument,
    *,
    justificativa: str,
    tp_amb_evento: str,
) -> bytes:
    cnpj = _cnpj_emitente(documento)
    certificado = await certificado_do_emitente(db, tenant, cnpj)
    try:
        return evento.assinar(
            evento.montar_cancelamento(
                chave=documento.chave or "",
                cnpj=cnpj,
                protocolo=documento.protocolo or "",
                justificativa=justificativa,
                tp_amb=tp_amb_evento,
                momento=datetime.now(UTC),
            ),
            certificado,
        )
    except ErroNFCom as exc:
        raise recusa_de_leiaute(exc) from exc


async def cancelar(
    db: AsyncSession,
    *,
    tenant: Tenant,
    documento: FiscalDocument,
    justificativa: str,
    transporte: TransporteSOAP,
    url: str,
    url_consulta: str,
) -> Cancelamento:
    """Registra o cancelamento (110111, sequência 1) e grava a prova. Commit próprio, como o MDF-e.

    A intenção é gravada **antes** do envio (linha com o evento assinado e `cstat` nulo): sem resposta, o pedido
    repetido reenvia o mesmo evento. Já registrado com prova, devolve o gravado sem chamar o autorizador.

    631 (duplicidade de evento) diz que **um** cancelamento desta chave existe no autorizador, não que é este nem
    em que ambiente: não é aceite. A NFCom só fica cancelada com o `procEventoNFCom` vinculado (135) que a consulta
    da situação lista (MOC NFCom 1.00a §4.3.2); sem ele, o estado é incerto, e o pedido repetido volta a consultar
    (nunca reenvia).
    """
    chave = documento.chave or ""
    trava = _trava_cancelamento(documento)
    await travar(db, tenant.id, trava)
    registro = await db.scalar(
        select(NfeEvento).where(
            NfeEvento.fiscal_document_id == documento.id,
            NfeEvento.tipo_evento == evento.TIPO_CANCELAMENTO,
        )
    )
    # Aceite gravado (procEventoNFCom) ou duplicidade ainda sem prova: nada é reenviado.
    if registro is not None and (
        registro.proc_evento is not None or registro.cstat == evento.CSTAT_DUPLICADO
    ):
        if _justificativa_gravada(registro) != justificativa:
            raise ErroDeCliente(
                CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
                detalhe="a NFCom já tem cancelamento registrado com outra justificativa",
            )
        if registro.proc_evento is None:
            return await _provar_duplicidade(
                db, documento, registro, transporte=transporte, url=url_consulta
            )
        return Cancelamento(
            registro, aceito=True, duplicado=True, cancelou=documento.cancelado_em is not None
        )
    if encerrada_sem_prova(documento):
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                "o autorizador deu a NFCom por cancelada (101), mas a consulta ainda não trouxe o evento que "
                "prova: reconsulte"
            ),
        )
    if not documento.protocolo or documento.cancelado_em is not None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe="cancelamento pede NFCom autorizada e não cancelada",
        )
    await conferir_cancelamento(db, documento)
    ambiente = tp_amb(AmbienteFiscal(documento.ambiente))
    if registro is not None and registro.cstat is None and registro.xml_evento:
        # Tentativa sem desfecho: reenvia o mesmo evento assinado (mesmo `dhEvento`), não um novo. Outra
        # justificativa não troca o que pode já estar registrado no autorizador.
        if _justificativa_gravada(registro) != justificativa:
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_CONFLITO,
                detalhe=(
                    "há cancelamento desta NFCom sem desfecho com outra justificativa: repita o mesmo pedido "
                    "ou consulte a chave"
                ),
            )
        assinado = registro.xml_evento.encode("utf-8")
    else:
        assinado = await _assinar_cancelamento(
            db, tenant, documento, justificativa=justificativa, tp_amb_evento=ambiente
        )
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
        return await evento.enviar(transporte, url=url, evento_assinado=assinado)

    resposta = await executar(
        registro_padrao,
        chave_sefaz(uf, "nfcom-evento"),
        chamada,
        erros_transitorios=(ErroTransporte,),
    )
    resultado = evento.interpretar_retorno(resposta.elemento)
    duplicado = resultado.cstat == evento.CSTAT_DUPLICADO
    aceito = resultado.registrado
    proc = None
    try:
        if (aceito or duplicado) and not _confere(resultado, chave=chave, ambiente=ambiente):
            raise ErroNFCom(
                "o retorno não corresponde ao evento enviado (ambiente, chave, tipo ou sequência)"
            )
        if resultado.registrado:
            proc = evento.montar_proc(assinado, resposta.elemento).decode("utf-8")
    except ErroNFCom as exc:
        # Registro anunciado sem prova que confere não é aceite: a intenção fica pendente, sem desfecho.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"{exc}; o desfecho não foi gravado. Repita o mesmo pedido",
        ) from exc
    # A trava caiu no commit da intenção: outro pedido (ou a consulta) pode ter gravado a prova enquanto este
    # esperava a resposta (que então é 631). A prova gravada não é trocada. Documento antes do evento.
    await travar(db, tenant.id, trava)
    await reler(db, documento)
    await db.refresh(registro, with_for_update=True)
    if registro.proc_evento is not None:
        return Cancelamento(
            registro, aceito=True, duplicado=True, cancelou=documento.cancelado_em is not None
        )
    registro.cstat = resultado.cstat
    registro.motivo = resultado.motivo
    registro.protocolo_evento = resultado.protocolo if resultado.registrado else None
    registro.proc_evento = proc
    cancelou = resultado.cstat == evento.CSTAT_VINCULADO
    if cancelou:
        documento.cancelado_em = datetime.now(UTC)
    await auditoria.registrar(
        db,
        acao="nfcom.evento",
        recurso_tipo=SLUG,
        recurso_id=chave,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado=resultado.cstat,
        detalhe={"chave": chave, "tipo_evento": evento.TIPO_CANCELAMENTO, "aceito": aceito},
    )
    await db.commit()
    if duplicado:
        return await _provar_duplicidade(
            db, documento, registro, transporte=transporte, url=url_consulta
        )
    return Cancelamento(registro, aceito=aceito, duplicado=False, cancelou=cancelou)


async def _provar_duplicidade(
    db: AsyncSession,
    documento: FiscalDocument,
    registro: NfeEvento,
    *,
    transporte: TransporteSOAP,
    url: str,
) -> Cancelamento:
    """Depois de um 631: a consulta da situação traz o `procEventoNFCom` do cancelamento, se for desta chave e
    deste ambiente e estiver vinculado (`_prova_do_cancelamento`). Sem ele, nada é marcado cancelado."""
    await consultar(db, documento, transporte=transporte, url=url)
    comprovado = registro.proc_evento is not None
    await db.commit()
    return Cancelamento(registro, aceito=comprovado, duplicado=True, cancelou=comprovado)


# ------------------------------------------------------------------------------- vinculação de pagamento


@dataclass(frozen=True, slots=True)
class RegistroEvento:
    registro: NfeEvento
    #: O evento já estava registrado com prova: nada foi transmitido agora.
    ja_registrado: bool

    @property
    def aceito(self) -> bool:
        return self.registro.proc_evento is not None

    @property
    def incerto(self) -> bool:
        """631 sem a prova que a consulta traria, ou intenção sem resposta: nem aceito nem rejeitado."""
        return not self.aceito and self.registro.cstat in (None, evento.CSTAT_DUPLICADO)


#: Monta o evento sem assinatura: `(cnpj, protocolo da NFCom, nSeqEvento, dhEvento)`.
Montador = Callable[[str, str, int, datetime], bytes]


async def _nova_intencao(db: AsyncSession, documento: FiscalDocument, tipo: str) -> NfeEvento:
    """Evento na sequência seguinte do tipo (L02/Q02: 1 a 999). Rejeição também ocupa a linha: a próxima
    tentativa sai na seguinte, e o autorizador nunca vê a mesma sequência com outro conteúdo."""
    ultima = await db.scalar(
        select(func.max(NfeEvento.sequencia)).where(
            NfeEvento.fiscal_document_id == documento.id, NfeEvento.tipo_evento == tipo
        )
    )
    sequencia = (ultima or 0) + 1
    if sequencia > evento.SEQUENCIA_MAXIMA:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"o tipo {tipo} já tem {evento.SEQUENCIA_MAXIMA} eventos nesta NFCom (NT 2026.001, 636)",
        )
    return NfeEvento(
        tenant_id=documento.tenant_id,
        fiscal_document_id=documento.id,
        tipo_evento=tipo,
        sequencia=sequencia,
    )


def _assinatura(xml: bytes) -> str | None:
    raiz = etree.fromstring(xml, parser_endurecido())
    return raiz.findtext(".//{http://www.w3.org/2000/09/xmldsig#}SignatureValue")


def _prova_por_assinatura(
    situacao: consulta.Situacao, registro: NfeEvento, *, chave: str, ambiente: str
) -> tuple[evento.ResultadoEvento, bytes] | None:
    """O `procEventoNFCom` listado pela consulta que contém **o** evento que este sistema assinou (mesma
    `SignatureValue`), registrado e com o retorno desta chave, tipo, sequência e ambiente."""
    nossa = _assinatura((registro.xml_evento or "").encode("utf-8"))
    for item in situacao.eventos:
        if item.tipo != registro.tipo_evento or item.sequencia != registro.sequencia:
            continue
        proc = etree.fromstring(item.xml, parser_endurecido())
        try:
            xsd.validar(proc, "procEventoNFCom_v1.00.xsd")
        except ErroNFCom:
            continue
        resultado = evento.interpretar_retorno(proc.find(f"{{{NS}}}retEventoNFCom"))
        if (
            _assinatura(item.xml) == nossa
            and resultado.registrado
            and _confere(
                resultado,
                chave=chave,
                ambiente=ambiente,
                tipo=registro.tipo_evento,
                sequencia=registro.sequencia,
            )
        ):
            return resultado, item.xml
    return None


async def _provar_pela_consulta(
    db: AsyncSession,
    documento: FiscalDocument,
    registro: NfeEvento,
    *,
    transporte: TransporteSOAP,
    url: str,
) -> None:
    """631 numa vinculação: só a consulta, com o evento assinado aqui, prova o registro (sem trocar prova)."""
    situacao = await consultar(db, documento, transporte=transporte, url=url)
    await db.refresh(registro, with_for_update=True)
    achado = _prova_por_assinatura(
        situacao,
        registro,
        chave=documento.chave or "",
        ambiente=tp_amb(AmbienteFiscal(documento.ambiente)),
    )
    if achado is not None and registro.proc_evento is None:
        resultado, proc = achado
        registro.cstat = resultado.cstat
        registro.motivo = resultado.motivo
        registro.protocolo_evento = resultado.protocolo
        registro.proc_evento = proc.decode("utf-8")
    await db.commit()


async def registrar_de_pagamento(
    db: AsyncSession,
    *,
    tenant: Tenant,
    documento: FiscalDocument,
    tipo: str,
    montar: Montador,
    transporte: TransporteSOAP,
    url: str,
    url_consulta: str,
    anterior: NfeEvento | None,
    ao_registrar_intencao: Callable[[NfeEvento], None],
) -> RegistroEvento:
    """110300 ou 110301 (NT 2026.001 v1.01 §3 e §4). Commit próprio.

    `anterior` é a tentativa do mesmo pedido (idempotência do /v2): com prova, volta sem rede; sem resposta, o
    mesmo evento assinado é reenviado (mesma sequência e `dhEvento`); com 631, a consulta procura o evento
    assinado aqui. Sem `anterior`, a NFCom precisa estar autorizada e não cancelada (L04, 218) e o evento sai na
    sequência seguinte do tipo.
    """
    chave = documento.chave or ""
    trava = f"evento:nfcom:{chave}:{tipo}"
    await travar(db, tenant.id, trava)
    ambiente = tp_amb(AmbienteFiscal(documento.ambiente))
    if anterior is not None:
        await db.refresh(anterior)
        if anterior.proc_evento is not None:
            return RegistroEvento(anterior, ja_registrado=True)
        if anterior.cstat == evento.CSTAT_DUPLICADO:
            await _provar_pela_consulta(
                db, documento, anterior, transporte=transporte, url=url_consulta
            )
            return RegistroEvento(anterior, ja_registrado=False)
    if anterior is not None and anterior.cstat is None and anterior.xml_evento:
        registro = anterior
        assinado = anterior.xml_evento.encode("utf-8")
    else:
        if (
            not documento.protocolo
            or documento.cancelado_em is not None
            or encerrada_sem_prova(documento)
        ):
            raise ErroDeCliente(
                CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
                detalhe=f"o evento {tipo} pede NFCom autorizada e não cancelada (NT 2026.001, L04/218)",
            )
        registro = await _nova_intencao(db, documento, tipo)
        cnpj = _cnpj_emitente(documento)
        certificado = await certificado_do_emitente(db, tenant, cnpj)
        try:
            assinado = evento.assinar(
                montar(cnpj, documento.protocolo, registro.sequencia, datetime.now(UTC)),
                certificado,
            )
        except ErroNFCom as exc:
            raise recusa_de_leiaute(exc) from exc
    registro.cstat = None
    registro.motivo = None
    registro.xml_evento = assinado.decode("utf-8")
    db.add(registro)
    await db.flush()
    ao_registrar_intencao(registro)
    await db.commit()

    uf = uf_do_documento(documento)

    async def chamada():
        return await evento.enviar(transporte, url=url, evento_assinado=assinado)

    resposta = await executar(
        registro_padrao,
        chave_sefaz(uf, "nfcom-evento"),
        chamada,
        erros_transitorios=(ErroTransporte,),
    )
    resultado = evento.interpretar_retorno(resposta.elemento)
    duplicado = resultado.cstat == evento.CSTAT_DUPLICADO
    proc = None
    try:
        if (resultado.registrado or duplicado) and not _confere(
            resultado, chave=chave, ambiente=ambiente, tipo=tipo, sequencia=registro.sequencia
        ):
            raise ErroNFCom(
                "o retorno não corresponde ao evento enviado (ambiente, chave, tipo ou sequência)"
            )
        if resultado.registrado:
            proc = evento.montar_proc(assinado, resposta.elemento).decode("utf-8")
    except ErroNFCom as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"{exc}; o desfecho não foi gravado. Repita o mesmo pedido",
        ) from exc
    # Documento antes do evento, os dois com trava: a consulta pode ter gravado a prova durante a espera.
    await travar(db, tenant.id, trava)
    await reler(db, documento)
    await db.refresh(registro, with_for_update=True)
    if registro.proc_evento is not None:
        await db.commit()
        return RegistroEvento(registro, ja_registrado=True)
    registro.cstat = resultado.cstat
    registro.motivo = resultado.motivo
    registro.protocolo_evento = resultado.protocolo if resultado.registrado else None
    registro.proc_evento = proc
    await auditoria.registrar(
        db,
        acao="nfcom.evento",
        recurso_tipo=SLUG,
        recurso_id=chave,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado=resultado.cstat,
        detalhe={"chave": chave, "tipo_evento": tipo, "aceito": proc is not None},
    )
    await db.commit()
    return RegistroEvento(registro, ja_registrado=False)


__all__ = [
    "SEM_CONFIRMACAO",
    "SLUG",
    "Cancelamento",
    "Montador",
    "RegistroEvento",
    "SituacaoFiscal",
    "anotar_falha",
    "cancelar",
    "certificado_do_emitente",
    "circuito",
    "conferir_cancelamento",
    "consultar",
    "encerrada_sem_prova",
    "exigir_cancelavel",
    "fechado",
    "finalidade",
    "gerar_documento",
    "recusa_de_leiaute",
    "registrar_de_pagamento",
    "reler",
    "sem_fonte",
    "situacao_fiscal",
    "transmitir",
    "uf_do_documento",
    "url_servico",
]
