"""DC-e (modelo 99) na API v1: gerar, emitir (normal ou em contingência off-line), status, consultar, XML, DACE e
cancelamento.

**Quando usar**: declaração de conteúdo do transporte de bens por quem **não é contribuinte do ICMS**, quando o
documento fiscal não é exigido (Ajuste SINIEF 05/2021; Manual DC-e, Visão Geral §2.2 e §2.2.2). Não é documento de
venda e não substitui NF-e/NFC-e (§2.3.1). O pedido declara o enquadramento do usuário emitente (`emit.condicao`,
regra C02-30) e o motor recusa o que a fonte proíbe (ADR 0030).

O corpo é o mesmo do `/v2/dce/documentos` (tags do leiaute + sufixo de unidade, `app.dce.pedido`). O número é do
emissor (`app.dce.numeracao`, por CNPJ de quem assina, série e ambiente). Idempotência por referência e estado com
prova são do `/v2/dce`; aqui a resposta traz `cStat`, motivo e protocolo como o autorizador os devolveu.

**Nada vai a autorizador real nos testes**: o transporte é a dependência `obter_transporte`, substituída por um
dublê. Produção é recusada salvo modelo `dce` habilitado no tenant **e** escopo `producao` na chave. Remetente e
destinatário costumam ser pessoas físicas: o 422 destas rotas não ecoa o corpo (`ROTAS_COM_SEGREDO_NO_CORPO`), e a
auditoria grava só chave e `cStat`.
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
from app.core.transmissao import exigir_escopo_de_transmissao, exigir_producao_habilitada
from app.core.ufs import UfDesconhecida, codigo_de
from app.danfe import gerar as gerar_representacao
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.dce import APLICABILIDADE, evento, servico, servicos
from app.dce.pedido import DocumentoDCeIn, EmissorDCeIn, cnpj_assinante, conferir
from app.nfe.reconciliacao import cstat_da_prova
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP

router = APIRouter(prefix="/dce", tags=["dce"])
MEDIA_XML = "application/xml"


class DCeIn(Estrito):
    serie: int = Field(
        default=1,
        ge=0,
        le=909,
        description="0 a 909: a chave da DC-e leva CNPJ (NT 2024.001 §8.1, P12-44)",
    )
    dhEmi: AwareDatetime | None = Field(
        default=None, description="ISO 8601 com fuso; sem valor, agora"
    )
    emissor: EmissorDCeIn
    documento: DocumentoDCeIn


class DCeEmitirIn(DCeIn):
    ambiente: Literal["homologacao", "producao"] = Field(
        default="homologacao",
        description="produção: modelo dce habilitado no tenant e escopo `producao`",
    )
    contingencia_offline: bool = Field(
        default=False,
        description=(
            "contingência off-line (tpEmis 2, Manual DC-e Visão Geral §7): a DC-e é gerada com o sign no QR Code e "
            "NÃO é transmitida; a transmissão é a posterior, por POST /v1/contingencia/{chave}/transmitir, até o "
            "fim do primeiro dia útil seguinte"
        ),
    )


class DCeOut(BaseModel):
    chave: str
    numero: int
    serie: int
    ambiente: str
    tp_emis: str = Field(description="1 normal, 2 contingência off-line")
    cstat: str | None = Field(
        default=None,
        description="cStat do autorizador (o do protocolo, quando há); null sem resposta conclusiva",
    )
    motivo: str | None = None
    protocolo: str | None = None
    autorizado: bool = Field(description="true só com cStat 100 e protocolo de 16 dígitos gravado")
    cancelado: bool = False
    sem_confirmacao: bool = Field(
        default=False,
        description="o envio ficou sem desfecho comprovado (sem resposta, autorização sem protocolo válido ou "
        "duplicidade): consulte a chave antes de qualquer reenvio",
    )
    proxima_acao: str | None = None


class StatusDCeOut(BaseModel):
    autorizador: str
    ambiente: str
    cstat: str
    motivo: str | None
    em_operacao: bool
    tempo_medio_s: int | None
    observacao: str | None


class CancelamentoIn(Estrito):
    justificativa: str = Field(
        min_length=evento.MIN_JUSTIFICATIVA,
        max_length=evento.MAX_JUSTIFICATIVA,
        description="xJust",
    )


class EventoDCeOut(BaseModel):
    chave: str
    tipo_evento: str
    sequencia: int
    cstat: str | None
    motivo: str | None
    protocolo: str | None
    aceito: bool
    duplicado: bool
    comprovado: bool = Field(description="há procEventoDCe gravado; o aceite por 573 não tem")


def _tp_emis(documento: FiscalDocument) -> str:
    chave = documento.chave or ""
    return chave[34:35] if len(chave) == 44 else ""


def _saida(documento: FiscalDocument, *, proxima_acao: str | None = None) -> DCeOut:
    return DCeOut(
        chave=documento.chave or "",
        numero=int(documento.numero or 0),
        serie=int(documento.serie or 0),
        ambiente=str(documento.ambiente),
        tp_emis=_tp_emis(documento),
        cstat=cstat_da_prova(documento) or None,
        motivo=documento.mensagem_status,
        protocolo=documento.protocolo,
        autorizado=bool(documento.xml_autorizado),
        cancelado=documento.cancelado_em is not None,
        sem_confirmacao=documento.codigo_status == servico.SEM_CONFIRMACAO,
        proxima_acao=proxima_acao,
    )


async def _documento(db: AsyncSession, tenant: Tenant, chave: str) -> FiscalDocument:
    documento = await db.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant.id,
            FiscalDocument.tipo_documento == TipoDocumento.DCE,
            FiscalDocument.chave == chave,
        )
    )
    if documento is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"DC-e {chave} não encontrada para este tenant",
        )
    return documento


async def _gerar(
    db: AsyncSession,
    tenant: Tenant,
    pedido: DCeIn,
    ambiente: AmbienteFiscal,
    *,
    contingencia: bool = False,
) -> FiscalDocument:
    # A data do leiaute é a de Brasília: AAMM da chave e `dhEmi`.
    momento = (pedido.dhEmi or datetime.now(UTC)).astimezone(FUSO_BRASILIA)
    totais = conferir(
        pedido.emissor, pedido.documento, dh_emissao=momento, ambiente=tp_amb(ambiente)
    )
    certificado = await servico.certificado_do_assinante(
        db, tenant, cnpj_assinante(pedido.emissor, pedido.documento.emit)
    )
    return await servico.gerar_documento(
        db,
        tenant=tenant,
        emissor=pedido.emissor,
        documento=pedido.documento,
        totais=totais,
        serie=pedido.serie,
        ambiente=ambiente,
        dh_emissao=momento,
        certificado=certificado,
        contingencia=contingencia,
    )


@router.post(
    "",
    summary="Gera e assina uma DC-e em homologação (não transmite)",
    description=APLICABILIDADE,
    response_class=Response,
    responses={
        200: {"content": {MEDIA_XML: {}}, "description": "DC-e assinada e validada no XSD oficial"},
        409: {"description": "Emissor fora desta entrega (fisco, ECT)"},
        422: {
            "description": "Pedido, regra do leiaute (inclusive a de aplicabilidade C02-30) ou total divergente"
        },
    },
)
async def gerar_dce(
    pedido: DCeIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    documento = await _gerar(db, tenant, pedido, AmbienteFiscal.HOMOLOGACAO)
    await db.commit()
    return Response(content=(documento.xml_assinado or "").encode("utf-8"), media_type=MEDIA_XML)


@router.post(
    "/emitir",
    response_model=DCeOut,
    summary="Emite a DC-e: confere, numera, gera, assina, valida, transmite e grava o protocolo",
    description=APLICABILIDADE,
    responses={
        409: {"description": "Produção não habilitada, emissor fora desta entrega"},
        502: {"description": "O autorizador recusou o envelope (SOAP Fault)"},
        504: {"description": "Autorizador sem resposta: consulte a chave antes de reenviar"},
    },
)
async def emitir_dce(
    pedido: DCeEmitirIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> DCeOut:
    exigir_escopo_de_transmissao(tenant)
    ambiente = AmbienteFiscal(pedido.ambiente)
    exigir_producao_habilitada(tenant, modelo=servico.SLUG, ambiente=ambiente)
    if pedido.contingencia_offline:
        # Off-line: nada vai ao autorizador agora (Visão Geral §7); a DC-e nasce com o prazo da regularização.
        documento = await _gerar(db, tenant, pedido, ambiente, contingencia=True)
        await auditoria.registrar(
            db,
            acao="dce.emissao_contingencia",
            recurso_tipo=servico.SLUG,
            recurso_id=documento.chave,
            ator=tenant.api_key_prefix,
            tenant_id=tenant.id,
            resultado="pendente",
            detalhe={"chave": documento.chave},
        )
        await db.commit()
        return _saida(documento, proxima_acao=f"POST /v1/contingencia/{documento.chave}/transmitir")
    url = servicos.url(servicos.AUTORIZACAO, tp_amb=tp_amb(ambiente))
    documento = await _gerar(db, tenant, pedido, ambiente)
    # Gravada antes do envio: uma queda depois de transmitir deixa a DC-e aqui, para a consulta resolver.
    await db.commit()
    try:
        await servico.transmitir(db, documento, transporte=transporte, url=url)
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            chave=documento.chave,
        ) from exc
    except ErroSefazDefinitivo as exc:
        await servico.anotar_falha(db, documento, mensagem=f"SOAP Fault: {exc}")
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"o autorizador recusou o envelope da DC-e ({exc}); a DC-e não foi recebida",
            motivo=str(exc),
            chave=documento.chave,
        ) from exc
    except ErroTransporte as exc:
        await servico.anotar_falha(db, documento, codigo=servico.SEM_CONFIRMACAO, mensagem=str(exc))
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="o autorizador não respondeu; consulte a chave antes de reenviar",
            proxima_acao=f"POST /v1/dce/{documento.chave}/consultar",
        ) from exc
    await auditoria.registrar(
        db,
        acao="dce.emissao",
        recurso_tipo=servico.SLUG,
        recurso_id=documento.chave,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado=documento.codigo_status,
        detalhe={"chave": documento.chave, "cstat": documento.codigo_status},
    )
    await db.commit()
    return _saida(documento)


@router.get(
    "/status",
    response_model=StatusDCeOut,
    summary="Status do serviço do Ambiente Nacional da DCe (DCeStatusServico, sem efeito no banco)",
    responses={502: {"description": "SOAP Fault"}, 504: {"description": "Sem resposta"}},
)
async def status_dce(
    uf: str = Query(min_length=2, max_length=2, description="sigla da UF consultada (cUF)"),
    ambiente: Literal["homologacao", "producao"] = Query(default="homologacao"),
    tenant: Tenant = Depends(tenant_atual),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> StatusDCeOut:
    exigir_escopo_de_transmissao(tenant)
    try:
        codigo_de(uf)
    except UfDesconhecida as exc:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="UF fora da tabela do IBGE",
            detalhes=[{"campo": "uf"}],
        ) from exc
    try:
        resultado = await servico.status(
            transporte, ambiente=AmbienteFiscal(ambiente), uf=uf.upper()
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto; tente em {exc.retry_after_s:.0f}s",
        ) from exc
    except ErroSefazDefinitivo as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU, detalhe=f"SOAP Fault: {exc}", motivo=str(exc)
        ) from exc
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL, detalhe=f"status sem resposta: {exc}"
        ) from exc
    return StatusDCeOut(
        autorizador=servicos.autorizador(),
        ambiente=ambiente,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        em_operacao=resultado.em_operacao,
        tempo_medio_s=resultado.tempo_medio_s,
        observacao=resultado.observacao,
    )


@router.get(
    "/{chave}", response_model=DCeOut, summary="Situação gravada da DC-e (sem ir ao autorizador)"
)
async def situacao_dce(
    chave: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> DCeOut:
    return _saida(await _documento(db, tenant, chave))


@router.post(
    "/{chave}/consultar",
    response_model=DCeOut,
    summary="Consulta a situação no autorizador e completa a prova (protocolo, cancelamento)",
)
async def consultar_dce(
    chave: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> DCeOut:
    documento = await _documento(db, tenant, chave)
    url = servicos.url(servicos.CONSULTA, tp_amb=tp_amb(AmbienteFiscal(documento.ambiente)))
    try:
        await servico.consultar(db, documento, transporte=transporte, url=url)
    except ErroSefazDefinitivo as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"o autorizador recusou a consulta ({exc}); nada foi gravado",
            motivo=str(exc),
        ) from exc
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL, detalhe=f"consulta sem resposta: {exc}"
        ) from exc
    await db.commit()
    return _saida(documento)


@router.get(
    "/{chave}/xml",
    summary="XML autorizado com o protocolo (dceProc)",
    response_class=Response,
    responses={200: {"content": {MEDIA_XML: {}}}, 409: {"description": "Sem protocolo"}},
)
async def xml_dce(
    chave: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> Response:
    documento = await _documento(db, tenant, chave)
    if not documento.xml_autorizado:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
            detalhe=f"DC-e sem protocolo gravado (status {documento.codigo_status or 'nenhum'})",
        )
    corpo = documento.xml_autorizado.encode("utf-8")
    resumo = hashlib.sha256(corpo).hexdigest()
    return Response(
        content=corpo, media_type=MEDIA_XML, headers={"ETag": f'"{resumo}"', "X-Sha256": resumo}
    )


@router.get(
    "/{chave}/dace",
    summary="DACE em PDF (completa ou resumida); sem protocolo, com a marca de sem valor fiscal ou de contingência",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
async def dace(
    chave: str,
    modelo: Literal["completa", "resumida"] = Query(
        default="completa",
        description="Manual DC-e, Anexo II §2.5.1 (completa) e §2.5.2 (resumida)",
    ),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    documento = await _documento(db, tenant, chave)
    xml = documento.xml_autorizado or documento.xml_assinado or ""
    formato = "dace" if modelo == "completa" else "dace_resumida"
    pdf = gerar_representacao("dce", xml.encode("utf-8"), formato=formato)
    return Response(content=pdf, media_type="application/pdf")


@router.post(
    "/{chave}/cancelar",
    response_model=EventoDCeOut,
    summary="Cancela a DC-e (evento 110111, sequência 1) e grava o procEventoDCe",
    responses={
        409: {"description": "DC-e sem protocolo ou já cancelada"},
        502: {"description": "O autorizador recusou o envelope (SOAP Fault)"},
        504: {"description": "Sem resposta: repita o mesmo pedido para conferir o desfecho"},
    },
)
async def cancelar_dce(
    chave: str,
    pedido: CancelamentoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoDCeOut:
    exigir_escopo_de_transmissao(tenant)
    documento = await _documento(db, tenant, chave)
    url = servicos.url(servicos.EVENTO, tp_amb=tp_amb(AmbienteFiscal(documento.ambiente)))
    try:
        resultado = await servico.cancelar(
            db,
            tenant=tenant,
            documento=documento,
            justificativa=pedido.justificativa,
            transporte=transporte,
            url=url,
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
    return EventoDCeOut(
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
