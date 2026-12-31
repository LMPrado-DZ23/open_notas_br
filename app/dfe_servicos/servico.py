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

import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from lxml import etree
from sqlalchemy import inspect, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.certificates import service as certificados
from app.core import auditoria, recepcao_compactada, retorno_de_evento
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.retorno_de_evento import (
    Duvida,
    RetornoSemProva,
    concluindo,
    exigir_sem_reserva_vigente,
    foto_do_desfecho,
    pode_estar_registrado,
    reservar,
    travar_linhas_do_evento,
)
from app.core.transmissao import exigir_producao_habilitada
from app.core.ufs import codigo_de, sigla_de
from app.core.xml_seguro import parser_endurecido
from app.db.documento_travado import fechar_fatura, reler_com_trava
from app.db.models.enums import AmbienteFiscal, StatusFatura
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.dfe_servicos import ErroLeiaute, Perfil, consulta, evento, xsd
from app.dfe_servicos.autorizacao import (
    CSTAT_AUTORIZADA,
    CSTAT_INCERTA,
    Resultado,
    interpretar_retorno,
    montar_proc,
)
from app.dfe_servicos.qrcode import SemFonteOficial
from app.nfe.reconciliacao import tem_autorizacao
from app.nfe.transporte import ErroTransporte, TransporteSOAP
from notasbr.cadastros import mesma_raiz, raiz_cnpj

SEM_CONFIRMACAO = "SEM_CONF"
#: `fin*` 3: documento de substituição (L07 dos três MOC: não pode ser cancelado, rejeição 524).
FINALIDADE_SUBSTITUICAO = "3"
#: Eventos de pagamento do emitente (NT 2026.001 v1.01): a vinculação e o cancelamento dela.
EVENTOS_DE_PAGAMENTO = (evento.TIPO_VINCULACAO, evento.TIPO_CANCELAMENTO_VINCULACAO)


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
    do_certificado = getattr(certificado, "cnpj", None)
    if not mesma_raiz(do_certificado, cnpj):
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE,
            detalhe=(
                f"CNPJ-base do certificado {raiz_cnpj(do_certificado) or 'ausente'} ≠ CNPJ-base do emitente "
                f"{raiz_cnpj(cnpj)} ({perfil.moc}, regra E03, rejeição 213)"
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
    return await _reler_pelo_id(perfil, db, documento.tenant_id, documento.id, documento.chave)


async def _reler_pelo_id(
    perfil: Perfil, db: AsyncSession, tenant_id: Any, documento_id: Any, chave: str | None
) -> FiscalDocument:
    atual = await reler_com_trava(db, tenant_id, FiscalDocument.id == documento_id)
    if atual is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"a {perfil.rotulo} {chave} não existe mais",
        )
    return atual


def fechado(documento: FiscalDocument) -> bool:
    """Autorização (ou cancelamento) já gravada: nenhuma resposta posterior a troca."""
    return tem_autorizacao(documento) or documento.cancelado_em is not None


def sem_confirmacao(documento: FiscalDocument) -> bool:
    """O envio ficou sem desfecho comprovado: sem resposta, autorização sem protocolo válido ou duplicidade (204 e
    539: o documento pode existir no autorizador). Só a consulta da chave decide."""
    return not fechado(documento) and documento.codigo_status in CSTAT_INCERTA | {SEM_CONFIRMACAO}


async def anotar_falha(
    perfil: Perfil,
    db: AsyncSession,
    documento: FiscalDocument,
    *,
    mensagem: str,
    codigo: str,
) -> None:
    """Falha de rede depois do envio: anota sem prova, salvo se outra requisição já fechou o documento."""
    await reler(perfil, db, documento)
    if fechado(documento):
        return
    documento.codigo_status = codigo
    documento.mensagem_status = mensagem[:500]
    await db.flush()


async def acompanhar_fatura(db: AsyncSession, documento: FiscalDocument) -> None:
    """A fatura da emissão v1 (a da `Idempotency-Key`) acompanha o desfecho gravado no documento; sem desfecho, fica
    como está. O documento do v2 não tem fatura (`fechar_fatura` não faz nada)."""
    if documento.cancelado_em is not None:
        await fechar_fatura(db, documento, StatusFatura.CANCELADA)
    elif tem_autorizacao(documento):
        await fechar_fatura(db, documento, StatusFatura.AUTORIZADA)
    elif documento.codigo_status is not None and not sem_confirmacao(documento):
        await fechar_fatura(db, documento, StatusFatura.REJEITADA)


def uf_do_documento(documento: FiscalDocument) -> str:
    """UF do autorizador: a do emitente, pela posição cUF da chave."""
    return sigla_de((documento.chave or "")[:2])


def circuito(perfil: Perfil, uf: str, *, ambiente: AmbienteFiscal | str) -> str:
    return chave_sefaz(uf, perfil.slug, ambiente=ambiente, modelo=perfil.modelo)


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
    await acompanhar_fatura(db, documento)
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
    ao_voltar: Callable[[], Awaitable[None]] | None = None,
) -> consulta.Situacao:
    """Consulta a situação e completa a prova quando o autorizador a tiver (sem commit).

    Documento gravado sem desfecho que o autorizador lista como autorizado ganha o `*Proc`. O cancelamento só é
    marcado (`cancelado_em`) com o `procEvento*` do cancelamento que a consulta lista e que prova este evento
    (`prova_listada`); o cStat 101 sem ele deixa a situação incerta (`encerrado_sem_prova`). Os eventos de
    pagamento do emitente sem desfecho ganham a prova do evento assinado aqui. Nada que já tem prova é trocado.

    `ao_voltar` roda depois da rede e antes de qualquer trava daqui: é onde quem chama retoma a dele.
    """
    situacao = await consulta.consultar(
        perfil,
        transporte,
        url=url,
        chave=documento.chave or "",
        tp_amb=tp_amb(AmbienteFiscal(documento.ambiente)),
    )
    if ao_voltar is not None:
        await ao_voltar()
    if any(item.tipo == evento.TIPO_CANCELAMENTO for item in situacao.eventos):
        # Mesma trava e mesma ordem do cancelamento (evento, depois documento): a prova pode criar o registro.
        await travar(
            db, documento.tenant_id, trava_evento(perfil, documento, evento.TIPO_CANCELAMENTO)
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
    await _prova_do_cancelamento(perfil, db, documento, situacao)
    await _prova_dos_pagamentos(perfil, db, documento, situacao)
    if situacao.cstat == consulta.CSTAT_CANCELADA and tem_autorizacao(documento):
        # O 101 do autorizador fica gravado, com ou sem a prova. Sozinho ele não prova o cancelamento (nem deste
        # documento nem deste ambiente): sem o `procEvento*` vinculado (`cancelado_em` nulo), a situação é incerta
        # (`encerrado_sem_prova`).
        documento.codigo_status = consulta.CSTAT_CANCELADA
        documento.mensagem_status = situacao.motivo
    await _registrar_eventos_do_fisco(perfil, db, documento, situacao)
    await db.flush()
    await acompanhar_fatura(db, documento)
    return situacao


def encerrado_sem_prova(documento: FiscalDocument) -> bool:
    """O autorizador disse 101 na consulta, mas o `procEvento*` do cancelamento ainda não está gravado: nem
    autorizado, nem cancelado. A reconsulta (ou o pedido de cancelamento repetido) decide."""
    return documento.codigo_status == consulta.CSTAT_CANCELADA and documento.cancelado_em is None


def trava_evento(perfil: Perfil, documento: FiscalDocument, tipo: str) -> str:
    return f"evento:{perfil.slug}:{documento.chave}:{tipo}"


def _raiz(xml: bytes | str | None) -> etree._Element | None:
    """O XML gravado já lido, ou `None` se vazio ou ilegível: dado gravado ruim não derruba a consulta."""
    bruto = xml.encode("utf-8") if isinstance(xml, str) else xml
    if not bruto:
        return None
    try:
        return etree.fromstring(bruto, parser_endurecido())
    except etree.XMLSyntaxError:
        return None


def assinatura(xml: bytes | str | None) -> str | None:
    """`SignatureValue` do evento: identifica **o** evento assinado aqui entre os da mesma sequência. Sem XML
    legível, `None`, e a linha não casa com evento nenhum."""
    raiz = _raiz(xml)
    return (
        None
        if raiz is None
        else raiz.findtext(".//{http://www.w3.org/2000/09/xmldsig#}SignatureValue")
    )


def prova_listada(
    perfil: Perfil,
    item: consulta.EventoConsultado,
    *,
    chave: str,
    ambiente: str,
    tipo: str,
    sequencia: int,
    vinculado: bool = False,
    assinado: str | None = None,
) -> tuple[evento.ResultadoEvento, etree._Element] | None:
    """O `procEvento*` listado pela consulta prova **este** evento? Devolve o retorno e o pedido, ou `None`.

    Prova é o processado válido no XSD cujo pedido **e** retorno falam desta chave, deste ambiente, deste tipo e
    desta sequência (os quatro presentes e iguais, `confere`), com o retorno registrado (134/135/136 e protocolo
    de 16 dígitos). `vinculado` exige o 135 (o cancelamento: 134 e 136 não cancelam). `assinado` exige o mesmo
    `SignatureValue` do evento assinado aqui (o de outra origem na mesma sequência não é este).
    """
    if item.tipo != tipo or item.sequencia != sequencia:
        return None
    proc = etree.fromstring(item.xml, parser_endurecido())
    try:
        xsd.validar(perfil, proc, perfil.xsd(perfil.proc_evento))
    except ErroLeiaute:
        return None
    pedido = proc.find(f"{{{perfil.ns}}}{perfil.evento_raiz}")
    assert pedido is not None  # obrigatório no `procEvento*`, validado no XSD acima
    ns = perfil.ns
    campos = {
        tag: (pedido.findtext(f"{{{ns}}}infEvento/{{{ns}}}{tag}") or "").strip()
        for tag in (perfil.ch, "tpAmb", "tpEvento", "nSeqEvento")
    }
    esperado = {perfil.ch: chave, "tpAmb": ambiente, "tpEvento": tipo, "nSeqEvento": str(sequencia)}
    if campos != esperado or (assinado is not None and assinatura(item.xml) != assinado):
        return None
    resultado = evento.interpretar_retorno(perfil, proc.find(f"{{{ns}}}{perfil.ret_evento}"))
    prova = resultado.registrado and confere(
        resultado, chave=chave, ambiente=ambiente, tipo=tipo, sequencia=sequencia
    )
    if not prova or (vinculado and resultado.cstat != evento.CSTAT_VINCULADO):
        return None
    return resultado, pedido


async def _prova_do_cancelamento(
    perfil: Perfil, db: AsyncSession, documento: FiscalDocument, situacao: consulta.Situacao
) -> None:
    """Cancelamento com o `procEvento*` que a consulta lista (§4.3.2): grava a prova e marca o documento cancelado.

    Só o vinculado (135) que prova este cancelamento (`prova_listada`). Registro daqui ainda sem prova ganha o
    `procEvento*`; sem registro (cancelado por outro meio, como o portal), a prova cria o registro.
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
        achado = prova_listada(
            perfil,
            item,
            chave=documento.chave or "",
            ambiente=ambiente,
            tipo=evento.TIPO_CANCELAMENTO,
            sequencia=evento.SEQUENCIA_CANCELAMENTO,
            vinculado=True,
        )
        if achado is None:
            continue
        resultado, pedido = achado
        if registro is None:
            registro = NfeEvento(
                tenant_id=documento.tenant_id,
                fiscal_document_id=documento.id,
                tipo_evento=evento.TIPO_CANCELAMENTO,
                sequencia=evento.SEQUENCIA_CANCELAMENTO,
                xml_evento=etree.tostring(pedido).decode("utf-8"),
            )
            db.add(registro)
        _gravar_prova(registro, resultado, item.xml)
        documento.cancelado_em = documento.cancelado_em or datetime.now(UTC)
        return


def _gravar_prova(registro: NfeEvento, resultado: evento.ResultadoEvento, proc: bytes) -> None:
    registro.cstat = resultado.cstat
    registro.motivo = resultado.motivo
    registro.protocolo_evento = resultado.protocolo
    registro.proc_evento = proc.decode("utf-8")
    # Resolvida pela consulta: nenhuma tentativa está mais em voo para esta linha.
    registro.reservado_ate = None


async def _prova_dos_pagamentos(
    perfil: Perfil, db: AsyncSession, documento: FiscalDocument, situacao: consulta.Situacao
) -> None:
    """Vinculação de pagamento (ou o cancelamento dela) sem desfecho — sem resposta ou com 631 — ganha o
    `procEvento*` listado que contém o evento assinado aqui (`prova_listada` com `assinado`)."""
    pendentes = (
        await db.scalars(
            select(NfeEvento).where(
                NfeEvento.fiscal_document_id == documento.id,
                NfeEvento.tipo_evento.in_(EVENTOS_DE_PAGAMENTO),
                NfeEvento.proc_evento.is_(None),
                or_(NfeEvento.cstat.is_(None), NfeEvento.cstat == evento.CSTAT_DUPLICADO),
            )
        )
    ).all()
    ambiente = tp_amb(AmbienteFiscal(documento.ambiente))
    for registro in pendentes:
        nossa = assinatura(registro.xml_evento)
        if nossa is None:
            continue
        for item in situacao.eventos:
            achado = prova_listada(
                perfil,
                item,
                chave=documento.chave or "",
                ambiente=ambiente,
                tipo=registro.tipo_evento,
                sequencia=registro.sequencia,
                assinado=nossa,
            )
            if achado is not None:
                _gravar_prova(registro, achado[0], item.xml)
                break


# ------------------------------------------------------------------------------------- eventos do Fisco


async def _registrar_eventos_do_fisco(
    perfil: Perfil, db: AsyncSession, documento: FiscalDocument, situacao: consulta.Situacao
) -> None:
    """Eventos de marcação do Fisco (§3.6.2) listados pela consulta: grava o `procEvento*` de cada um que prova o
    evento desta chave, tipo, sequência e ambiente, vinculado (135), pela mesma régua dos eventos do emitente
    (`prova_listada`). O 136 (documento inexistente quando o evento chegou) e o 134 (em outra situação) não
    bloqueiam o cancelamento nem marcam o documento. O que já está gravado fica."""
    tipos = dict(perfil.eventos_fisco)
    if not any(item.tipo in tipos for item in situacao.eventos):
        return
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
        if item.tipo not in tipos or (item.tipo, item.sequencia) in gravados:
            continue
        achado = prova_listada(
            perfil,
            item,
            chave=chave,
            ambiente=ambiente,
            tipo=item.tipo,
            sequencia=item.sequencia,
            vinculado=True,
        )
        if achado is None:
            continue
        resultado, pedido = achado
        registro = NfeEvento(
            tenant_id=documento.tenant_id,
            fiscal_document_id=documento.id,
            tipo_evento=item.tipo,
            sequencia=item.sequencia,
            xml_evento=etree.tostring(pedido).decode("utf-8"),
        )
        _gravar_prova(registro, resultado, item.xml)
        db.add(registro)
        gravados.add((item.tipo, item.sequencia))


@dataclass(frozen=True, slots=True)
class SituacaoFiscal:
    """Efeito dos eventos do Fisco gravados na situação do documento (§6.1.1 dos MOC, regras L06, L08 e L09)."""

    eventos: tuple[NfeEvento, ...]

    def _quantos(self, *tipos: str) -> int:
        return sum(item.tipo_evento in tipos for item in self.eventos)

    @property
    def substituida(self) -> bool:
        """240140: outro documento o substituiu (situação 102); não pode mais ser cancelado (L06, 224)."""
        return self._quantos(evento.FISCO_SUBSTITUICAO) > 0

    @property
    def ajuste_ativo(self) -> bool:
        """240150 sem o 240151 correspondente: referenciada por NFCom de Ajuste autorizada (L08, 525)."""
        return self._quantos(evento.FISCO_AJUSTE) > self._quantos(evento.FISCO_AJUSTE_CANCELADO)

    @property
    def conjunto_ativo(self) -> bool:
        """240160 sem o 240161/240162: referenciado por documento de faturamento conjunto autorizado (L09, 526)."""
        return self._quantos(evento.FISCO_CONJUNTO) > self._quantos(*evento.FISCO_CONJUNTO_LIBERADO)


async def situacao_fiscal(
    perfil: Perfil, db: AsyncSession, documento: FiscalDocument
) -> SituacaoFiscal:
    eventos = await db.scalars(
        select(NfeEvento)
        .where(
            NfeEvento.fiscal_document_id == documento.id,
            NfeEvento.tipo_evento.in_([tipo for tipo, _ in perfil.eventos_fisco]),
        )
        .order_by(NfeEvento.tipo_evento, NfeEvento.sequencia)
    )
    return SituacaoFiscal(tuple(eventos))


def exigir_cancelavel(perfil: Perfil, fiscal: SituacaoFiscal) -> None:
    """Recusas do cancelamento que os eventos do Fisco gravados permitem conferir aqui (§6.1.1 dos MOC)."""
    rotulo = perfil.rotulo
    for bloqueia, regra in (
        (fiscal.substituida, f"a {rotulo} foi substituída (L06, 224)"),
        (
            fiscal.ajuste_ativo,
            f"a {rotulo} está referenciada por {rotulo} de Ajuste autorizada (L08, 525)",
        ),
        (
            fiscal.conjunto_ativo,
            f"a {rotulo} está referenciada por {perfil.faturamento_conjunto} autorizada (L09, 526)",
        ),
    ):
        if bloqueia:
            raise ErroDeCliente(CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO, detalhe=regra)


def finalidade(perfil: Perfil, documento: FiscalDocument) -> str:
    """`ide/fin*` do XML gravado (0 normal, 3 substituição; 4 ajuste na NFCom)."""
    raiz = _raiz(documento.xml_assinado)
    return (
        ""
        if raiz is None
        else raiz.findtext(f".//{{{perfil.ns}}}ide/{{{perfil.ns}}}{perfil.fin}") or ""
    )


async def conferir_cancelamento(
    perfil: Perfil, db: AsyncSession, documento: FiscalDocument
) -> None:
    """Recusas do cancelamento que se conferem sem ir à rede: L07 (o documento de substituição não se cancela,
    524) e as que os eventos do Fisco gravados mostram (L06, L08, L09)."""
    if finalidade(perfil, documento) == FINALIDADE_SUBSTITUICAO:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"a {perfil.rotulo} de substituição não pode ser cancelada (L07, 524)",
        )
    exigir_cancelavel(perfil, await situacao_fiscal(perfil, db, documento))


# ------------------------------------------------------------------------------------------- cancelamento


@dataclass(frozen=True, slots=True)
class Cancelamento:
    registro: NfeEvento
    aceito: bool
    duplicado: bool
    #: O documento ficou cancelado: 135 (evento vinculado), ou o 631 com o `procEvento*` vinculado que a consulta
    #: trouxe. 134 e 136 registram o evento sem vinculá-lo a um documento autorizado (§5.1.7) e não cancelam.
    cancelou: bool
    #: Recusa da repetição de tentativa sem resposta: não diz se a anterior foi registrada, e a linha segue pendente
    #: (`app.core.retorno_de_evento`). `cstat` e `motivo` são os desta recusa, que a linha não grava.
    desfecho_pendente: bool = False
    cstat: str | None = None
    motivo: str | None = None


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

    O `TRetEvento` deixa a chave, `tpEvento` e `nSeqEvento` opcionais (0-1): o retorno sem eles é válido no XSD,
    mas não diz de qual documento nem de qual evento fala, e não prova nada. Faltando um, a tentativa fica pendente
    e o desfecho sai da consulta, que traz o `procEvento*` completo. Só vale para aceite e duplicidade: a rejeição
    pode vir sem os campos.
    """
    return (
        resultado.ambiente == ambiente
        and resultado.chave == chave
        and resultado.tipo == tipo
        and resultado.sequencia == str(sequencia)
    )


def _justificativa_gravada(perfil: Perfil, registro: NfeEvento) -> str | None:
    """`xJust` do evento gravado (montado e assinado aqui, ou o pedido que a consulta trouxe)."""
    raiz = etree.fromstring((registro.xml_evento or "<x/>").encode("utf-8"), parser_endurecido())
    return raiz.findtext(f".//{{{perfil.ns}}}xJust")


async def _assinar_cancelamento(
    perfil: Perfil, db: AsyncSession, tenant: Tenant, documento: FiscalDocument, justificativa: str
) -> bytes:
    cnpj = cnpj_emitente(perfil, documento)
    certificado = await certificado_do_emitente(perfil, db, tenant, cnpj)
    try:
        return evento.assinar(
            perfil,
            evento.montar_cancelamento(
                perfil,
                chave=documento.chave or "",
                cnpj=cnpj,
                protocolo=documento.protocolo or "",
                justificativa=justificativa,
                tp_amb=tp_amb(AmbienteFiscal(documento.ambiente)),
                momento=datetime.now(UTC),
            ),
            certificado,
        )
    except ErroLeiaute as exc:
        raise recusa_de_leiaute(exc) from exc


def exigir_prova_do_retorno(
    perfil: Perfil,
    resultado: evento.ResultadoEvento,
    *,
    chave: str,
    ambiente: str,
    tipo: str,
    sequencia: int,
) -> None:
    """Aceite (134/135/136) ou duplicidade (631) que não fala deste evento não prova nada: a intenção fica pendente
    (504) e o desfecho sai da consulta. A regra é uma só para todos os eventos do emitente (`confere`)."""
    anunciado = resultado.registrado or resultado.cstat == evento.CSTAT_DUPLICADO
    if anunciado and not confere(
        resultado, chave=chave, ambiente=ambiente, tipo=tipo, sequencia=sequencia
    ):
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                "o retorno não corresponde ao evento enviado (ambiente, chave, tipo ou sequência ausente ou "
                "divergente) e não o prova; o desfecho não foi gravado. Repita o mesmo pedido ou consulte o "
                f"documento ({perfil.regra_xsd})"
            ),
            pode_ter_sido_processada=True,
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
    url_consulta: str,
    ao_registrar_intencao: Callable[[NfeEvento], None] | None = None,
) -> Cancelamento:
    """Registra o cancelamento (110111, sequência 1) e grava a prova. Commit próprio, como o MDF-e.

    `ao_registrar_intencao` recebe a linha do evento na transação que a grava, logo antes da rede: recusa anterior a
    ela não saiu.

    A intenção é gravada **antes** do envio (linha com o evento assinado e `cstat` nulo): sem resposta, o pedido
    repetido reenvia **o mesmo** evento assinado (mesmo `dhEvento`). Já registrado com prova, devolve o gravado sem
    chamar o autorizador; outra justificativa não recebe o resultado do pedido anterior calado (409).

    631 (duplicidade de evento) diz que **um** cancelamento desta chave existe no autorizador, não que é este nem
    em que ambiente: não é aceite. O documento só fica cancelado com o `procEvento*` vinculado (135) que a consulta
    da situação lista (§4.3.2); sem ele, o estado é incerto, e o pedido repetido volta a consultar (nunca reenvia).
    """
    chave = documento.chave or ""
    trava = trava_evento(perfil, documento, evento.TIPO_CANCELAMENTO)
    await travar(db, tenant.id, trava)
    # O estado que vale é o de depois da trava (evento, depois documento, a ordem de todo o fluxo).
    await reler(perfil, db, documento)
    await travar_linhas_do_evento(db, documento.id)
    registro = await db.scalar(
        select(NfeEvento).where(
            NfeEvento.fiscal_document_id == documento.id,
            NfeEvento.tipo_evento == evento.TIPO_CANCELAMENTO,
        )
    )
    # Aceite gravado (procEvento*) ou duplicidade ainda sem prova: nada é reenviado.
    if registro is not None and (
        registro.proc_evento is not None or registro.cstat == evento.CSTAT_DUPLICADO
    ):
        if _justificativa_gravada(perfil, registro) != justificativa:
            raise ErroDeCliente(
                CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
                detalhe=f"a {perfil.rotulo} já tem cancelamento registrado com outra justificativa",
            )
        if registro.proc_evento is None:
            return await _provar_duplicidade(
                perfil, db, documento, registro, transporte=transporte, url=url_consulta
            )
        return Cancelamento(
            registro, aceito=True, duplicado=True, cancelou=documento.cancelado_em is not None
        )
    # Daqui em diante o pedido transmite: a trava de produção (E9) do modelo, antes do certificado e da rede. A
    # repetição que só devolve o gravado (acima) não passa por ela.
    exigir_producao_habilitada(
        tenant, modelo=perfil.slug, ambiente=AmbienteFiscal(documento.ambiente)
    )
    if encerrado_sem_prova(documento):
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"o autorizador deu a {perfil.rotulo} por cancelada (101), mas a consulta ainda não trouxe o "
                "evento que prova: reconsulte"
            ),
        )
    if not documento.protocolo or documento.cancelado_em is not None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"cancelamento pede {perfil.rotulo} autorizada e não cancelada",
        )
    await conferir_cancelamento(perfil, db, documento)
    if registro is not None and registro.cstat is None and registro.xml_evento:
        # Tentativa sem desfecho: reenvia o mesmo evento assinado (mesmo `dhEvento`), não um novo. Outra
        # justificativa não troca o que pode já estar registrado no autorizador.
        if _justificativa_gravada(perfil, registro) != justificativa:
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_CONFLITO,
                detalhe=(
                    f"há cancelamento desta {perfil.rotulo} sem desfecho com outra justificativa: repita o mesmo "
                    "pedido ou consulte a chave"
                ),
                proxima_acao=(
                    f"consulte a chave (POST /v1/{perfil.slug}/{chave}/consultar): com a nota autorizada e "
                    "sem o cancelamento listado, 10 minutos depois do envio, a tentativa é solta e este pedido pode "
                    "sair; com o cancelamento listado, ele é o que vale"
                ),
            )
        # Tentativa em voo (reserva vigente): esta não envia (`app.core.retorno_de_evento`).
        exigir_sem_reserva_vigente(registro)
        assinado = registro.xml_evento.encode("utf-8")
    else:
        assinado = await _assinar_cancelamento(perfil, db, tenant, documento, justificativa)
    nova = registro is None
    #: Tentativa anterior sem resposta, reenviada igual: o cancelamento pode estar registrado.
    pendente = pode_estar_registrado(registro)
    #: Ligada também se outra tentativa tomar a reserva durante a rede (`transmitir`).
    duvida = Duvida(pendente)
    recusada: dict[str, Any] | None = None
    if registro is None:
        registro = NfeEvento(
            tenant_id=tenant.id,
            fiscal_document_id=documento.id,
            tipo_evento=evento.TIPO_CANCELAMENTO,
            sequencia=evento.SEQUENCIA_CANCELAMENTO,
        )
        db.add(registro)
    elif not pendente:
        recusada = foto_do_desfecho(registro)
    registro.cstat = None
    registro.motivo = None
    registro.xml_evento = assinado.decode("utf-8")
    dono = reservar(registro)
    if ao_registrar_intencao is not None:
        await db.flush()
        ao_registrar_intencao(registro)
    await db.commit()

    enviado = await enviar_evento(
        perfil,
        db,
        tenant=tenant,
        documento=documento,
        registro=registro,
        trava=trava,
        transporte=transporte,
        url=url,
        dono=dono,
        nova=nova,
        recusada=recusada,
        duvida=duvida,
    )
    if enviado is None:
        return Cancelamento(
            registro, aceito=True, duplicado=True, cancelou=documento.cancelado_em is not None
        )
    resultado, proc = enviado
    duplicado = resultado.cstat == evento.CSTAT_DUPLICADO
    cancelou = resultado.cstat == evento.CSTAT_VINCULADO
    # A recusa da repetição fala só dela: a linha segue pendente, com o XML que tinha.
    em_duvida = duvida.existe and proc is None and not duplicado
    async with concluindo(
        db, registro, retomada(perfil, db, tenant, documento, trava, registro), dono
    ):
        if not em_duvida:
            # Com a reserva de outra tentativa (`duvida`), o desfecho gravado a encerra.
            registro.reservado_ate = None
            registro.cstat = resultado.cstat
            registro.motivo = resultado.motivo
            registro.protocolo_evento = resultado.protocolo if resultado.registrado else None
            registro.proc_evento = proc
        if cancelou:
            documento.cancelado_em = datetime.now(UTC)
            await acompanhar_fatura(db, documento)
        await auditoria.registrar(
            db,
            acao=f"{perfil.slug}.evento",
            recurso_tipo=perfil.slug,
            recurso_id=chave,
            ator=tenant.api_key_prefix,
            tenant_id=tenant.id,
            resultado=resultado.cstat,
            detalhe={
                "chave": chave,
                "tipo_evento": evento.TIPO_CANCELAMENTO,
                "aceito": resultado.registrado,
            },
        )
        await db.commit()
    if duplicado:
        return await _provar_duplicidade(
            perfil, db, documento, registro, transporte=transporte, url=url_consulta
        )
    return Cancelamento(
        registro,
        aceito=resultado.registrado,
        duplicado=False,
        cancelou=cancelou,
        desfecho_pendente=em_duvida,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
    )


def retomada(
    perfil: Perfil,
    db: AsyncSession,
    tenant: Tenant,
    documento: FiscalDocument,
    trava: str,
    registro: NfeEvento,
) -> Callable[[], Awaitable[None]]:
    """Depois da rede: a trava do evento, o documento e a linha do evento relidos com trava (evento, documento,
    linha). A linha com `FOR UPDATE`: a gravação de outra transação ainda aberta (a consulta gravando a prova) é
    esperada e lida, e não sobrescrita.

    As identidades são lidas agora: o `rollback` de `app.core.retorno_de_evento` (linha concluída por outra
    requisição) expira os objetos da sessão, e a retomada não pode depender de atributo expirado.
    """
    tenant_id, documento_id, chave = tenant.id, documento.id, documento.chave

    async def retomar() -> None:
        await travar(db, tenant_id, trava)
        await _reler_pelo_id(perfil, db, tenant_id, documento_id, chave)
        await db.refresh(registro, with_for_update=True)

    return retomar


async def enviar_evento(
    perfil: Perfil,
    db: AsyncSession,
    *,
    tenant: Tenant,
    documento: FiscalDocument,
    registro: NfeEvento,
    trava: str,
    transporte: TransporteSOAP,
    url: str,
    dono: datetime,
    nova: bool = False,
    recusada: Mapping[str, Any] | None = None,
    duvida: Duvida | None = None,
) -> tuple[evento.ResultadoEvento, str | None] | None:
    """Envia a intenção reservada SEM trava (`app.core.retorno_de_evento.transmitir`) e devolve o desfecho com a trava
    retomada, o documento e a linha relidos e a reserva solta; `None` quando outra requisição gravou a prova
    enquanto esta estava na rede (a prova gravada vale e não é trocada).

    Retorno que não prova este evento (aceite ou 631 de outra chave, ambiente, tipo ou sequência; `procEvento*` fora
    do XSD) é `RetornoSemProva` (504): a linha fica pendente com o retorno bruto, e a consulta resolve.
    """
    assinado = (registro.xml_evento or "").encode("utf-8")
    chave = documento.chave or ""
    ambiente = tp_amb(AmbienteFiscal(documento.ambiente))
    retomar = retomada(perfil, db, tenant, documento, trava, registro)

    async def enviar() -> tuple[evento.ResultadoEvento, bytes | None]:
        async def chamada():
            return await evento.enviar(perfil, transporte, url=url, evento_assinado=assinado)

        resposta = await executar(
            registro_padrao,
            chave_sefaz(
                uf_do_documento(documento),
                f"{perfil.slug}-evento",
                ambiente=ambiente,
                modelo=perfil.modelo,
            ),
            chamada,
            erros_transitorios=(ErroTransporte,),
        )
        resultado = evento.interpretar_retorno(perfil, resposta.elemento)
        try:
            exigir_prova_do_retorno(
                perfil,
                resultado,
                chave=chave,
                ambiente=ambiente,
                tipo=registro.tipo_evento,
                sequencia=registro.sequencia,
            )
            proc = proc_do_evento(perfil, assinado, resposta.elemento, resultado)
        except ErroDeCliente as exc:
            raise RetornoSemProva(detalhe=exc.detalhe or "", elemento=resposta.elemento) from exc
        return resultado, proc.encode("utf-8") if proc is not None else None

    try:
        resultado, proc = await retorno_de_evento.transmitir(
            db,
            registro,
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
        # Outra requisição concluiu a linha durante a rede: só a prova dela encerra este pedido como aceito.
        await retomar()
        await db.refresh(registro)
        await db.refresh(tenant)
        if registro.proc_evento is None:
            raise
        await db.commit()
        return None
    except Exception as erro:
        if nova and retorno_de_evento.nada_saiu(erro) and not await _intencao_existe(db, registro):
            # Nada saiu, e a linha criada nesta tentativa já saiu (`transmitir`): não há o que reler.
            raise
        # A falha da rede pode encontrar a linha já de outra tentativa, e o `rollback` de
        # `app.core.retorno_de_evento` expira a sessão inteira: relê tudo que quem chama ainda usa. Se outra
        # requisição gravou a prova, ela vale, e a falha desta tentativa não a desmente.
        for objeto in (documento, registro, tenant):
            await db.refresh(objeto)
        if registro.proc_evento is None:
            raise
        await db.commit()
        return None
    return resultado, proc.decode("utf-8") if proc is not None else None


async def _intencao_existe(db: AsyncSession, registro: NfeEvento) -> bool:
    """A linha do evento ainda está no banco (`retorno_de_evento.transmitir` apaga a intenção que certamente não saiu).
    Pela identidade: o objeto da sessão expirou no commit, e ler um atributo dele iria ao banco fora do `await`."""
    identidade = cast(tuple[uuid.UUID], inspect(registro).identity)
    encontrada: uuid.UUID | None = await db.scalar(
        select(NfeEvento.id).where(NfeEvento.id == identidade[0])
    )
    return encontrada is not None


def proc_do_evento(
    perfil: Perfil, assinado: bytes, retorno: etree._Element, resultado: evento.ResultadoEvento
) -> str | None:
    """`procEvento*` do registro com prova; o que não monta um processado válido no XSD não é aceite (504).

    A mensagem não repete a do validador: ela cita o valor recebido, que pode ser chave ou CNPJ de outro documento.
    """
    if not resultado.registrado:
        return None
    try:
        return evento.montar_proc(perfil, assinado, retorno).decode("utf-8")
    except ErroLeiaute as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                f"o retorno do evento não forma um {perfil.proc_evento} válido no XSD oficial; o desfecho não foi "
                "gravado. Repita o mesmo pedido"
            ),
            pode_ter_sido_processada=True,
        ) from exc


async def _provar_duplicidade(
    perfil: Perfil,
    db: AsyncSession,
    documento: FiscalDocument,
    registro: NfeEvento,
    *,
    transporte: TransporteSOAP,
    url: str,
) -> Cancelamento:
    """Depois de um 631: a consulta da situação traz o `procEvento*` do cancelamento, se for deste documento e
    deste ambiente e estiver vinculado (`_prova_do_cancelamento`). Sem ele, nada é marcado cancelado."""
    # Nada fica travado durante a rede: a trava do evento (e a do pedido do v2) cai aqui.
    await db.commit()
    await consultar(perfil, db, documento, transporte=transporte, url=url)
    comprovado = registro.proc_evento is not None
    await db.commit()
    return Cancelamento(registro, aceito=comprovado, duplicado=True, cancelou=comprovado)


__all__ = [
    "EVENTOS_DE_PAGAMENTO",
    "FINALIDADE_SUBSTITUICAO",
    "SEM_CONFIRMACAO",
    "Cancelamento",
    "SituacaoFiscal",
    "acompanhar_fatura",
    "anotar_falha",
    "assinatura",
    "cancelar",
    "certificado_do_emitente",
    "circuito",
    "cnpj_emitente",
    "confere",
    "conferir_cancelamento",
    "consultar",
    "encerrado_sem_prova",
    "exigir_cancelavel",
    "exigir_prova_do_retorno",
    "fechado",
    "finalidade",
    "gerar_documento",
    "gravar",
    "proc_do_evento",
    "prova_listada",
    "recusa_de_leiaute",
    "reler",
    "sem_confirmacao",
    "sem_fonte",
    "situacao_fiscal",
    "transmitir",
    "trava_evento",
    "uf_do_documento",
    "url_servico",
]
