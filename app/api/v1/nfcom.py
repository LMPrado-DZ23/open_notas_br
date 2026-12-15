"""NFCom (modelo 62) na API v1: gerar, emitir, consultar, XML, DANFE-COM e cancelamento.

O corpo é o mesmo do `/v2/nfcom/documentos` (tags do leiaute + sufixo de unidade, `app.nfcom.pedido`): o cliente
manda os tributos e os totais calculados, e o serviço confere e monta — nunca corrige. O número é do emissor
(`app.nfcom.numeracao`, por identidade, modelo, série e ambiente). Idempotência por referência e estado com prova
são do `/v2/nfcom`; aqui a resposta traz `cStat`, motivo e protocolo como o autorizador os devolveu.

**Contingência off-line** (`tipo_emissao` 2, MOC NFCom 1.00a §11): a NFCom é gerada, assinada e gravada com
`tpEmis` 2, `dhCont`/`xJust` e o `sign` no QR Code, **sem transmitir**; a linha de `documentos_contingencia` nasce
no mesmo commit, com o prazo do manual (fim do primeiro dia útil seguinte), e a transmissão posterior, com a mesma
chave, é `POST /v1/contingencia/{chave}/transmitir`.

**Nada vai a autorizador real nos testes**: o transporte é a dependência `obter_transporte`, substituída por um
dublê. Produção é recusada salvo modelo `nfcom` habilitado no tenant **e** escopo `producao` na chave.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Literal, Self

from fastapi import APIRouter, Depends, Response
from pydantic import AwareDatetime, BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_emissao import obter_transporte
from app.contingencia import servico as contingencia
from app.contingencia.servico import ContingenciaOut
from app.contrato_v2.grupos import Estrito
from app.core import auditoria
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.fiscal import FUSO_BRASILIA
from app.core.transmissao import exigir_escopo_de_transmissao, exigir_producao_habilitada
from app.danfe import gerar as gerar_representacao
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz
from app.db.session import get_session
from app.nfcom import MODELO, evento, servico
from app.nfcom.gerador import TP_EMIS_OFFLINE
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


class ContingenciaNFComIn(Estrito):
    """`dhCont` e `xJust` do `ide` (MOC NFCom 1.00a §11.1; Anexo I, regras G04 a G06). Não vão ao DANFE-COM."""

    dh_cont: AwareDatetime = Field(description="data e hora da entrada em contingência, com fuso")
    justificativa: str = Field(
        min_length=15, max_length=256, description="xJust: motivo da entrada em contingência"
    )


class NFComEmitirIn(NFComIn):
    ambiente: Literal["homologacao", "producao"] = Field(
        default="homologacao",
        description="produção: modelo nfcom habilitado no tenant e escopo `producao`",
    )
    tipo_emissao: Literal["1", "2"] = Field(
        default="1",
        description=(
            "tpEmis: 1 normal; 2 contingência off-line (MOC §11): gera, assina e grava sem transmitir, com "
            "`contingencia` (dhCont/xJust) e sign no QR Code; transmita por POST /v1/contingencia/{chave}/transmitir "
            "até o fim do primeiro dia útil seguinte à emissão"
        ),
    )
    contingencia: ContingenciaNFComIn | None = Field(
        default=None,
        description="dhCont/xJust: obrigatório com tipo_emissao 2 e só nele (Anexo I, G04/G05)",
    )

    @model_validator(mode="after")
    def _contingencia_so_no_offline(self) -> Self:
        # G04/G05 (rejeições 415 e 416): dhCont e xJust no off-line, e só nele. O xJust sem os espaços das
        # pontas tem de ter o mínimo do XSD (15).
        if (self.tipo_emissao == TP_EMIS_OFFLINE) != (self.contingencia is not None):
            raise ValueError(
                "contingencia (dhCont/xJust) é obrigatória com tipo_emissao 2 e só com ele"
            )
        if self.contingencia is not None and len(self.contingencia.justificativa.strip()) < 15:
            raise ValueError(
                "contingencia.justificativa precisa de 15 caracteres sem os espaços das pontas"
            )
        return self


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
    cancelado: bool = False
    sem_confirmacao: bool = Field(
        default=False,
        description="o envio ficou sem desfecho comprovado (sem resposta ou autorização sem protocolo válido): "
        "consulte a chave antes de qualquer reenvio",
    )
    contingencia: ContingenciaOut | None = Field(
        default=None,
        description="emitida off-line (tpEmis 2): prazo e situação da transmissão posterior",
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


def _saida(documento: FiscalDocument) -> NFComOut:
    return NFComOut(
        chave=documento.chave or "",
        numero=int(documento.numero or 0),
        serie=int(documento.serie or 0),
        ambiente=str(documento.ambiente),
        cstat=cstat_da_prova(documento) or None,
        motivo=documento.mensagem_status,
        protocolo=documento.protocolo,
        autorizado=bool(documento.xml_autorizado),
        cancelado=documento.cancelado_em is not None,
        sem_confirmacao=documento.codigo_status == servico.SEM_CONFIRMACAO,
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


def _momento(pedido: NFComIn) -> datetime:
    # A data do leiaute é a de Brasília: AAMM da chave, `dhEmi` e o ano do `vTotDFe` (NT 2026.004 §4).
    return (pedido.dhEmi or datetime.now(UTC)).astimezone(FUSO_BRASILIA)


async def _gerar(
    db: AsyncSession,
    tenant: Tenant,
    pedido: NFComIn,
    ambiente: AmbienteFiscal,
    momento: datetime,
    contingencia: ContingenciaNFComIn | None = None,
) -> FiscalDocument:
    totais = conferir(pedido.emitente, pedido.documento, dh_emissao=momento)
    if contingencia is not None and contingencia.dh_cont > momento:
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe="a entrada em contingência (dhCont) não pode ser posterior à emissão (dhEmi)",
            detalhes=[{"campo": "contingencia.dh_cont", "regra": "G06 (rejeição 417)"}],
        )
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
        contingencia=(
            (contingencia.dh_cont.astimezone(FUSO_BRASILIA), contingencia.justificativa.strip())
            if contingencia is not None
            else None
        ),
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
    documento = await _gerar(db, tenant, pedido, AmbienteFiscal.HOMOLOGACAO, _momento(pedido))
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
    momento = _momento(pedido)
    if pedido.contingencia is not None:
        return await _emitir_offline(db, tenant, pedido, pedido.contingencia, ambiente, momento)
    url = await servico.url_servico(
        db, uf=uf, ambiente=tp_amb(ambiente), servico=ServicoSefaz.NFCOM_RECEPCAO
    )
    documento = await _gerar(db, tenant, pedido, ambiente, momento)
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
    return _saida(documento)


async def _emitir_offline(
    db: AsyncSession,
    tenant: Tenant,
    pedido: NFComEmitirIn,
    dados: ContingenciaNFComIn,
    ambiente: AmbienteFiscal,
    momento: datetime,
) -> NFComOut:
    """NFCom emitida sem autorização prévia (MOC §11): grava o assinado e o prazo, e não transmite."""
    documento = await _gerar(db, tenant, pedido, ambiente, momento, dados)
    uf = pedido.emitente.enderEmit.UF
    linha = contingencia.registrar(
        db,
        documento=documento,
        modelo=MODELO,
        tp_emis=TP_EMIS_OFFLINE,
        uf=uf,
        ambiente=tp_amb(ambiente),
        emitido_em=momento,
        dh_cont=dados.dh_cont,
        justificativa=dados.justificativa.strip(),
    )
    await auditoria.registrar(
        db,
        acao="nfcom.emissao",
        recurso_tipo=servico.SLUG,
        recurso_id=documento.chave,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado="contingencia",
        detalhe={"chave": documento.chave, "uf": uf, "tp_emis": TP_EMIS_OFFLINE},
    )
    await db.commit()
    saida = _saida(documento)
    saida.contingencia = contingencia.para_saida(linha)
    return saida


@router.get(
    "/{chave}", response_model=NFComOut, summary="Situação gravada da NFCom (sem ir ao autorizador)"
)
async def situacao_nfcom(
    chave: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> NFComOut:
    return _saida(await _documento(db, tenant, chave))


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
    documento = await _documento(db, tenant, chave)
    url = await servico.url_servico(
        db,
        uf=servico.uf_do_documento(documento),
        ambiente=tp_amb(AmbienteFiscal(documento.ambiente)),
        servico=ServicoSefaz.NFCOM_CONSULTA,
    )
    try:
        await servico.consultar(db, documento, transporte=transporte, url=url)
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
    await db.commit()
    return _saida(documento)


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
    url = await servico.url_servico(
        db,
        uf=servico.uf_do_documento(documento),
        ambiente=tp_amb(AmbienteFiscal(documento.ambiente)),
        servico=ServicoSefaz.NFCOM_RECEPCAO_EVENTO,
    )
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
