"""NFCom (modelo 62) na API v1: gerar, emitir, consultar, XML, DANFE-COM e cancelamento.

O corpo é o mesmo do `/v2/nfcom/documentos` (tags do leiaute + sufixo de unidade, `app.nfcom.pedido`): o cliente
manda os tributos e os totais calculados, e o serviço confere e monta — nunca corrige. O número é do emissor
(`app.nfcom.numeracao`, por identidade, modelo, série e ambiente). Idempotência por referência e estado com prova
são do `/v2/nfcom`; aqui a resposta traz `cStat`, motivo e protocolo como o autorizador os devolveu.

**Nada vai a autorizador real nos testes**: o transporte é a dependência `obter_transporte`, substituída por um
dublê. Produção é recusada salvo modelo `nfcom` habilitado no tenant **e** escopo `producao` na chave.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_emissao import obter_transporte
from app.contrato_v2.grupos import Estrito
from app.core import auditoria
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.fiscal import FUSO_BRASILIA
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.transmissao import exigir_escopo_de_transmissao, exigir_producao_habilitada
from app.danfe import gerar as gerar_representacao
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz
from app.db.session import get_session
from app.nfcom import evento, servico
from app.nfcom import status as status_servico
from app.nfcom.pedido import DocumentoNFComIn, EmitenteNFComIn, conferir
from app.nfe.reconciliacao import cstat_da_prova
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP

router = APIRouter(prefix="/nfcom", tags=["nfcom"])
MEDIA_XML = "application/xml"


class NFComIn(Estrito):
    serie: int = Field(default=1, ge=0, le=999)
    dhEmi: AwareDatetime | None = Field(
        default=None, description="ISO 8601 com fuso; sem valor, agora"
    )
    emitente: EmitenteNFComIn
    documento: DocumentoNFComIn


class NFComEmitirIn(NFComIn):
    ambiente: Literal["homologacao", "producao"] = Field(
        default="homologacao",
        description="produção: modelo nfcom habilitado no tenant e escopo `producao`",
    )


class EventoFiscoOut(BaseModel):
    tipo_evento: str
    descricao: str
    sequencia: int
    cstat: str | None
    protocolo: str | None


class NFComOut(BaseModel):
    chave: str
    numero: int
    serie: int
    ambiente: str
    cstat: str | None = Field(
        default=None,
        description="cStat do autorizador (o do protocolo, quando há); null sem resposta conclusiva",
    )
    motivo: str | None = None
    protocolo: str | None = None
    autorizado: bool = Field(
        description="true só com cStat 100/150 e protocolo de 16 dígitos gravado"
    )
    cancelado: bool = Field(
        default=False,
        description="true só com o procEventoNFCom do cancelamento (110111, vinculado) desta NFCom gravado",
    )
    situacao_incerta: bool = Field(
        default=False,
        description="a consulta deu a NFCom por cancelada (cStat 101), mas sem o procEventoNFCom que prova o "
        "cancelamento: nem autorizada nem cancelada até a reconsulta trazer o evento",
    )
    sem_confirmacao: bool = Field(
        default=False,
        description="o envio ficou sem desfecho comprovado (sem resposta ou autorização sem protocolo válido): "
        "consulte a chave antes de qualquer reenvio",
    )
    substituida: bool = Field(
        default=False,
        description="o Fisco registrou 240140 (Autorizada NFCom de Substituição): outra NFCom a substitui",
    )
    eventos_fisco: list[EventoFiscoOut] = Field(
        default_factory=list,
        description="eventos de marcação do Fisco (MOC NFCom §3.6.2) gravados com prova pela consulta",
    )


class CancelamentoIn(Estrito):
    justificativa: str = Field(
        min_length=evento.MIN_JUSTIFICATIVA,
        max_length=evento.MAX_JUSTIFICATIVA,
        description="xJust",
    )


class EventoNFComOut(BaseModel):
    chave: str
    tipo_evento: str
    sequencia: int
    cstat: str | None
    motivo: str | None
    protocolo: str | None
    aceito: bool
    duplicado: bool
    comprovado: bool = Field(description="há procEventoNFCom gravado; o aceite por 631 não tem")


def eventos_fisco(fiscal: servico.SituacaoFiscal) -> list[EventoFiscoOut]:
    return [
        EventoFiscoOut(
            tipo_evento=item.tipo_evento,
            descricao=evento.EVENTOS_DO_FISCO[item.tipo_evento],
            sequencia=item.sequencia,
            cstat=item.cstat,
            protocolo=item.protocolo_evento,
        )
        for item in fiscal.eventos
    ]


async def _saida(db: AsyncSession, documento: FiscalDocument) -> NFComOut:
    fiscal = await servico.situacao_fiscal(db, documento)
    incerta = servico.encerrada_sem_prova(documento)
    return NFComOut(
        chave=documento.chave or "",
        numero=int(documento.numero or 0),
        serie=int(documento.serie or 0),
        ambiente=str(documento.ambiente),
        cstat=cstat_da_prova(documento) or None,
        motivo=documento.mensagem_status,
        protocolo=documento.protocolo,
        autorizado=bool(documento.xml_autorizado) and not incerta,
        cancelado=documento.cancelado_em is not None,
        situacao_incerta=incerta,
        sem_confirmacao=documento.codigo_status == servico.SEM_CONFIRMACAO,
        substituida=fiscal.substituida,
        eventos_fisco=eventos_fisco(fiscal),
    )


async def _documento(db: AsyncSession, tenant: Tenant, chave: str) -> FiscalDocument:
    documento = await db.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant.id,
            FiscalDocument.tipo_documento == TipoDocumento.NFCOM,
            FiscalDocument.chave == chave,
        )
    )
    if documento is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"NFCom {chave} não encontrada para este tenant",
        )
    return documento


async def _gerar(
    db: AsyncSession, tenant: Tenant, pedido: NFComIn, ambiente: AmbienteFiscal
) -> FiscalDocument:
    # A data do leiaute é a de Brasília: AAMM da chave, `dhEmi` e o ano do `vTotDFe` (NT 2026.004 §4).
    momento = (pedido.dhEmi or datetime.now(UTC)).astimezone(FUSO_BRASILIA)
    totais = conferir(pedido.emitente, pedido.documento, dh_emissao=momento)
    certificado = await servico.certificado_do_emitente(db, tenant, pedido.emitente.CNPJ)
    return await servico.gerar_documento(
        db,
        tenant=tenant,
        emitente=pedido.emitente,
        documento=pedido.documento,
        totais=totais,
        serie=pedido.serie,
        ambiente=ambiente,
        dh_emissao=momento,
        certificado=certificado,
    )


@router.post(
    "",
    summary="Gera e assina uma NFCom em homologação (não transmite)",
    response_class=Response,
    responses={
        200: {
            "content": {MEDIA_XML: {}},
            "description": "NFCom assinada e validada no XSD oficial",
        },
        409: {"description": "Capacidade fora desta entrega ou UF sem autorizador publicado"},
        422: {"description": "Pedido, regra do leiaute, tributo ou total divergente"},
    },
)
async def gerar_nfcom(
    pedido: NFComIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    documento = await _gerar(db, tenant, pedido, AmbienteFiscal.HOMOLOGACAO)
    await db.commit()
    return Response(content=(documento.xml_assinado or "").encode("utf-8"), media_type=MEDIA_XML)


@router.post(
    "/emitir",
    response_model=NFComOut,
    summary="Emite NFCom: confere, numera, gera, assina, valida, transmite e grava o protocolo",
    responses={
        409: {"description": "Produção não habilitada, capacidade fora desta entrega"},
        502: {"description": "O autorizador recusou o envelope (SOAP Fault)"},
        504: {"description": "Autorizador sem resposta: consulte a chave antes de reenviar"},
    },
)
async def emitir_nfcom(
    pedido: NFComEmitirIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> NFComOut:
    exigir_escopo_de_transmissao(tenant)
    ambiente = AmbienteFiscal(pedido.ambiente)
    exigir_producao_habilitada(tenant, modelo=servico.SLUG, ambiente=ambiente)
    uf = pedido.emitente.enderEmit.UF
    url = await servico.url_servico(
        db, uf=uf, ambiente=tp_amb(ambiente), servico=ServicoSefaz.NFCOM_RECEPCAO
    )
    documento = await _gerar(db, tenant, pedido, ambiente)
    # Gravada antes do envio: uma queda depois de transmitir deixa a NFCom aqui, para a consulta resolver.
    await db.commit()
    try:
        await servico.transmitir(
            db, documento, transporte=transporte, url=url, circuito=servico.circuito(uf)
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {uf}; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            chave=documento.chave,
        ) from exc
    except ErroSefazDefinitivo as exc:
        # A NFCom gravada (e o número) fica com o desfecho consultável pela chave, que vai na resposta.
        await servico.anotar_falha(db, documento, mensagem=f"SOAP Fault: {exc}")
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"o autorizador recusou o envelope da NFCom ({exc}); a NFCom não foi recebida",
            motivo=str(exc),
            chave=documento.chave,
        ) from exc
    except ErroTransporte as exc:
        await servico.anotar_falha(db, documento, codigo=servico.SEM_CONFIRMACAO, mensagem=str(exc))
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="o autorizador não respondeu; consulte a chave antes de reenviar",
            proxima_acao=f"POST /v1/nfcom/{documento.chave}/consultar",
        ) from exc
    await auditoria.registrar(
        db,
        acao="nfcom.emissao",
        recurso_tipo=servico.SLUG,
        recurso_id=documento.chave,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado=documento.codigo_status,
        detalhe={"chave": documento.chave, "cstat": documento.codigo_status, "uf": uf},
    )
    await db.commit()
    return await _saida(db, documento)


class StatusNFComOut(BaseModel):
    uf: str
    ambiente: str
    cstat: str = Field(
        description="cStat do autorizador: 107 em operação, 108/109 paralisado (MOC §4.4.6)"
    )
    motivo: str | None
    em_operacao: bool
    recebido_em: str | None = Field(description="dhRecbto")
    tempo_medio_s: str | None = Field(
        description="tMed: tempo médio de resposta dos últimos 5 minutos"
    )
    retorno_previsto: str | None = Field(description="dhRetorno")
    observacao: str | None = Field(description="xObs")


@router.get(
    "/status",
    response_model=StatusNFComOut,
    summary="Status do serviço de autorização da NFCom na UF (NFComStatusServico; não emite)",
    responses={
        501: {"description": "UF sem endpoint de status publicado"},
        502: {"description": "O autorizador recusou o envelope (SOAP Fault)"},
        504: {"description": "Autorizador sem resposta"},
    },
)
async def status_nfcom(
    uf: str = Query(min_length=2, max_length=2, description="UF do emitente"),
    ambiente: AmbienteFiscal = Query(description="ambiente do autorizador consultado"),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> StatusNFComOut:
    sigla = uf.upper()
    tp = tp_amb(ambiente)
    url = await servico.url_servico(db, uf=sigla, ambiente=tp, servico=ServicoSefaz.NFCOM_STATUS)
    try:
        resultado = await executar(
            registro_padrao,
            chave_sefaz(sigla, "nfcom-status"),
            lambda: status_servico.consultar(transporte, url=url, tp_amb=tp),
            erros_transitorios=(ErroTransporte,),
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {sigla}; tente em {exc.retry_after_s:.0f}s",
        ) from exc
    except ErroSefazDefinitivo as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"o autorizador recusou a consulta de status ({exc})",
            motivo=str(exc),
        ) from exc
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL, detalhe=f"status sem resposta: {exc}"
        ) from exc
    return StatusNFComOut(
        uf=sigla,
        ambiente=str(ambiente),
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        em_operacao=resultado.em_operacao,
        recebido_em=resultado.recebido_em,
        tempo_medio_s=resultado.tempo_medio_s,
        retorno_previsto=resultado.retorno_previsto,
        observacao=resultado.observacao,
    )


@router.get(
    "/{chave}", response_model=NFComOut, summary="Situação gravada da NFCom (sem ir ao autorizador)"
)
async def situacao_nfcom(
    chave: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> NFComOut:
    return await _saida(db, await _documento(db, tenant, chave))


@router.post(
    "/{chave}/consultar",
    response_model=NFComOut,
    summary="Consulta a situação no autorizador e completa a prova (protocolo, cancelamento)",
)
async def consultar_nfcom(
    chave: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> NFComOut:
    # Vai ao autorizador com o A1 do tenant (e grava o veredito): a régua da transmissão, como a reconciliação
    # da NF-e (`POST /v1/nfe/{chave}/reconciliar`).
    exigir_escopo_de_transmissao(tenant)
    documento = await _documento(db, tenant, chave)
    url = await servico.url_servico(
        db,
        uf=servico.uf_do_documento(documento),
        ambiente=tp_amb(AmbienteFiscal(documento.ambiente)),
        servico=ServicoSefaz.NFCOM_CONSULTA,
    )
    try:
        situacao = await servico.consultar(db, documento, transporte=transporte, url=url)
    except ErroSefazDefinitivo as exc:
        # SOAP Fault: o autorizador respondeu e recusou a consulta; nada é gravado.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"o autorizador recusou a consulta ({exc}); nada foi gravado",
            motivo=str(exc),
        ) from exc
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL, detalhe=f"consulta sem resposta: {exc}"
        ) from exc
    await auditoria.registrar(
        db,
        acao="nfcom.consultar",
        recurso_tipo=servico.SLUG,
        recurso_id=chave,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado=situacao.cstat,
        detalhe={"chave": chave, "cstat": situacao.cstat},
    )
    await db.commit()
    return await _saida(db, documento)


@router.get(
    "/{chave}/xml",
    summary="XML autorizado com o protocolo (nfcomProc)",
    response_class=Response,
    responses={200: {"content": {MEDIA_XML: {}}}, 409: {"description": "Sem protocolo"}},
)
async def xml_nfcom(
    chave: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> Response:
    documento = await _documento(db, tenant, chave)
    if not documento.xml_autorizado:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
            detalhe=f"NFCom sem protocolo gravado (status {documento.codigo_status or 'nenhum'})",
        )
    corpo = documento.xml_autorizado.encode("utf-8")
    resumo = hashlib.sha256(corpo).hexdigest()
    return Response(
        content=corpo, media_type=MEDIA_XML, headers={"ETag": f'"{resumo}"', "X-Sha256": resumo}
    )


@router.get(
    "/{chave}/danfecom",
    summary="DANFE-COM em PDF; sem protocolo, com a marca de sem valor fiscal",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
async def danfecom(
    chave: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> Response:
    documento = await _documento(db, tenant, chave)
    xml = documento.xml_autorizado or documento.xml_assinado or ""
    pdf = gerar_representacao("nfcom", xml.encode("utf-8"), formato="danfecom")
    return Response(content=pdf, media_type="application/pdf")


@router.post(
    "/{chave}/cancelar",
    response_model=EventoNFComOut,
    summary="Cancela a NFCom (evento 110111, sequência 1) e grava o procEventoNFCom",
    responses={
        409: {"description": "NFCom sem protocolo ou já cancelada"},
        502: {"description": "O autorizador recusou o envelope (SOAP Fault)"},
        504: {"description": "Sem resposta: repita o mesmo pedido para conferir o desfecho"},
    },
)
async def cancelar_nfcom(
    chave: str,
    pedido: CancelamentoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoNFComOut:
    exigir_escopo_de_transmissao(tenant)
    documento = await _documento(db, tenant, chave)
    uf = servico.uf_do_documento(documento)
    ambiente = tp_amb(AmbienteFiscal(documento.ambiente))
    url = await servico.url_servico(
        db, uf=uf, ambiente=ambiente, servico=ServicoSefaz.NFCOM_RECEPCAO_EVENTO
    )
    url_consulta = await servico.url_servico(
        db, uf=uf, ambiente=ambiente, servico=ServicoSefaz.NFCOM_CONSULTA
    )
    try:
        resultado = await servico.cancelar(
            db,
            tenant=tenant,
            documento=documento,
            justificativa=pedido.justificativa,
            transporte=transporte,
            url=url,
            url_consulta=url_consulta,
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
        ) from exc
    except ErroSefazDefinitivo as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"o autorizador recusou o envelope do evento ({exc})",
        ) from exc
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="o autorizador não respondeu; a tentativa ficou gravada. Repita o MESMO pedido",
        ) from exc
    registro = resultado.registro
    return EventoNFComOut(
        chave=chave,
        tipo_evento=registro.tipo_evento,
        sequencia=registro.sequencia,
        cstat=registro.cstat,
        motivo=registro.motivo,
        protocolo=registro.protocolo_evento,
        aceito=resultado.aceito,
        duplicado=resultado.duplicado,
        comprovado=registro.proc_evento is not None,
    )


__all__ = ["router"]
