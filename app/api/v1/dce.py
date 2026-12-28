"""DC-e (modelo 99) na API v1: gerar, emitir (normal ou em contingência off-line), status, consultar, XML, DACE e
cancelamento.

**Quando usar**: declaração de conteúdo do transporte de bens por quem **não é contribuinte do ICMS**, quando o
documento fiscal não é exigido (Ajuste SINIEF 05/2021; Manual DC-e, Visão Geral §2.2 e §2.2.2). Não é documento de
venda e não substitui NF-e/NFC-e (§2.3.1). O pedido declara o enquadramento do usuário emitente (`emit.condicao`,
regra C02-30) e o motor recusa o que a fonte proíbe (ADR 0030).

O corpo é o mesmo do `/v2/dce/documentos` (tags do leiaute + sufixo de unidade, `app.dce.pedido`). O número é do
emissor (`app.dfe_servicos.numeracao`, por CNPJ de quem assina, série e ambiente). `POST /v1/dce/emitir` exige
`Idempotency-Key`: repetida com o mesmo corpo, devolve a DC-e gravada sem reenviar (a mesma
declaração pedida de novo em contingência é o mesmo corpo); com outro corpo é 409 (`app.core.idempotencia_corpo`). A resposta traz `cStat`, motivo e
protocolo como o autorizador os devolveu; a DC-e cancelada não devolve o 100 da autorização.

**Nada vai a autorizador real nos testes**: o transporte é a dependência `obter_transporte`, substituída por um
dublê. Produção é recusada salvo modelo `dce` habilitado no tenant **e** escopo `producao` na chave, antes de
certificado, número e rede; consultar a produção exige o escopo `emissao`. Remetente e
destinatário costumam ser pessoas físicas: o 422 de nenhuma rota ecoa o corpo (só `loc`, `msg` e `type`), e a
auditoria grava só chave e `cStat`.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Path, Query, Response
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_emissao import obter_cota, obter_transporte
from app.cadastro.logos import logo_do_emitente
from app.contrato_v2.grupos import Estrito
from app.contrato_v2.repeticao import exigir_inteiros, tolerar_texto
from app.core import auditoria, idempotencia_corpo
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.cota_emissao import EmissaoCota, exigir_cota
from app.core.fiscal import FUSO_BRASILIA
from app.core.idempotencia import travar
from app.core.identificadores import ChaveDeAcesso
from app.core.retorno_de_evento import EM_VOO, RESERVA_DA_EMISSAO
from app.core.transmissao import (
    RESPOSTA_SEM_PRODUCAO,
    exigir_escopo_de_consulta,
    exigir_escopo_de_transmissao,
    exigir_producao_habilitada,
)
from app.core.ufs import UfDesconhecida, codigo_de
from app.danfe import ErroRepresentacao
from app.danfe import gerar as gerar_representacao
from app.danfe.fora_do_laco import gerar_pdf
from app.danfe.situacao import situacao_do_documento
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.dce import APLICABILIDADE, evento, gerador, servico, servicos
from app.dce.pedido import DocumentoDCeIn, EmissorDCeIn, cnpj_assinante, conferir
from app.nfe.reconciliacao import cstat_gravado, foi_cancelada
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP

router = APIRouter(prefix="/dce", tags=["dce"])
MEDIA_XML = "application/xml"
ChaveDCe = Annotated[ChaveDeAcesso, Path(description="chave de acesso da DC-e (44 posições)")]
#: Rota na impressão do corpo da `Idempotency-Key` (ver `app/core/idempotencia_corpo.py`).
ROTA_EMITIR = "POST /v1/dce/emitir"
#: Como emitir (normal ou off-line) não muda a declaração: fora da impressão, como nos outros documentos.
MODO_DE_EMISSAO = ("contingencia_offline",)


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
        description=(
            "cStat do autorizador (o do protocolo, quando há); null sem resposta conclusiva e na DC-e cancelada "
            "(o 100 da autorização não vale mais)"
        ),
    )
    motivo: str | None = None
    protocolo: str | None = None
    autorizado: bool = Field(
        description="true só com cStat 100 e protocolo de 16 dígitos gravado, e a DC-e não cancelada"
    )
    cancelado: bool = False
    sem_confirmacao: bool = Field(
        default=False,
        description="sem desfecho comprovado (sem resposta, SOAP Fault, autorização sem protocolo válido, duplicidade ou consulta "
        "101 sem o evento de cancelamento): consulte a chave antes de qualquer reenvio",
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


class CancelamentoDCeIn(Estrito):
    justificativa: str = Field(
        min_length=evento.MIN_JUSTIFICATIVA,
        max_length=evento.MAX_JUSTIFICATIVA,
        pattern=evento.FORMA_JUSTIFICATIVA,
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
    comprovado: bool = Field(
        description="há procEventoDCe gravado: só com ele o cancelamento é aceito"
    )
    desfecho_pendente: bool = Field(
        default=False,
        description=(
            "true quando esta recusa (`cstat`) é da repetição de um cancelamento que ficou sem resposta: ela não prova "
            "que o anterior ficou de fora, e só a consulta decide"
        ),
    )
    proxima_acao: str | None = None


def _tp_emis(documento: FiscalDocument) -> str:
    chave = documento.chave or ""
    return chave[34:35] if len(chave) == 44 else ""


def _saida(documento: FiscalDocument) -> DCeOut:
    cancelada = foi_cancelada(documento)
    encerrada = servico.encerrada_sem_prova(documento)
    sem_confirmacao = servico.sem_confirmacao(documento)
    tp_emis = _tp_emis(documento)
    proxima_acao = None
    if sem_confirmacao:
        proxima_acao = f"POST /v1/dce/{documento.chave}/consultar"
    elif tp_emis == gerador.TP_EMIS_OFFLINE and documento.codigo_status is None:
        proxima_acao = f"POST /v1/contingencia/{documento.chave}/transmitir"
    return DCeOut(
        chave=documento.chave or "",
        numero=int(documento.numero or 0),
        serie=int(documento.serie or 0),
        ambiente=str(documento.ambiente),
        tp_emis=tp_emis,
        cstat=documento.codigo_status if encerrada else cstat_gravado(documento) or None,
        motivo=documento.mensagem_status,
        protocolo=documento.protocolo,
        autorizado=bool(documento.xml_autorizado) and not cancelada and not encerrada,
        cancelado=cancelada,
        sem_confirmacao=sem_confirmacao,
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
    invoice_id: UUID | None = None,
) -> FiscalDocument:
    # A data do leiaute é a de Brasília: AAMM da chave e `dhEmi`.
    momento = (pedido.dhEmi or datetime.now(UTC)).astimezone(FUSO_BRASILIA)
    totais = conferir(
        pedido.emissor,
        pedido.documento,
        dh_emissao=momento,
        ambiente=tp_amb(ambiente),
        papeis=tenant.papeis_dce,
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
        invoice_id=invoice_id,
    )


async def _ja_emitida(
    db: AsyncSession, tenant: Tenant, idempotency_key: str, assinatura: str
) -> FiscalDocument | None:
    """A DC-e que esta `Idempotency-Key` já emitiu; 409 se o corpo é outro ou se o envio ainda está em voo."""
    fatura = await db.scalar(
        select(Invoice).where(
            Invoice.tenant_id == tenant.id, Invoice.idempotency_key == idempotency_key
        )
    )
    if fatura is None:
        return None
    idempotencia_corpo.conferir(fatura, tipo=TipoDocumento.DCE, assinatura=assinatura)
    achado = (
        await db.execute(
            select(
                FiscalDocument, FiscalDocument.updated_at > func.now() - RESERVA_DA_EMISSAO
            ).where(FiscalDocument.tenant_id == tenant.id, FiscalDocument.invoice_id == fatura.id)
        )
    ).one_or_none()
    if achado is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe="a DC-e desta `Idempotency-Key` foi removida; nada foi reenviado",
        )
    documento, recente = achado
    if documento.mensagem_status == EM_VOO and recente:
        raise ErroDeCliente(
            CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
            detalhe="esta DC-e está sendo transmitida por outra requisição; nada foi reenviado",
        )
    return documento


async def _abrir_fatura(
    db: AsyncSession,
    tenant: Tenant,
    idempotency_key: str,
    assinatura: str,
    ambiente: AmbienteFiscal,
) -> UUID:
    """Registro da `Idempotency-Key`, como o da NF-e; sai no rollback se a emissão é recusada antes do envio."""
    fatura = Invoice(
        tenant_id=tenant.id,
        idempotency_key=idempotency_key,
        tipo_documento=TipoDocumento.DCE,
        ambiente=ambiente,
        valor_servico=Decimal(0),
        descricao_servico="DC-e emitida por /v1/dce/emitir",
        payload=idempotencia_corpo.marca(ROTA_EMITIR, assinatura),
    )
    db.add(fatura)
    await db.flush()
    return fatura.id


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
    dependencies=[Depends(tolerar_texto)],
    response_model=DCeOut,
    summary="Emite a DC-e: confere, numera, gera, assina, valida, transmite e grava o protocolo",
    description=APLICABILIDADE,
    responses={
        409: {
            "description": (
                "Produção não habilitada, emissor fora desta entrega, ou `Idempotency-Key` em transmissão ou usada com "
                "outro corpo"
            )
        },
        429: {"description": "Cota de emissão excedida; a repetição da mesma chave não gasta cota"},
        502: {"description": "O autorizador recusou o envelope (SOAP Fault)"},
        503: {
            "description": "Cota de emissão sem contagem (limitador fora do ar): nada foi emitido"
        },
        504: {"description": "Autorizador sem resposta: consulte a chave antes de reenviar"},
    },
)
async def emitir_dce(
    pedido: DCeEmitirIn,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=120),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
    cota: EmissaoCota = Depends(obter_cota),
) -> DCeOut:
    exigir_escopo_de_transmissao(tenant)
    assinatura = idempotencia_corpo.impressao(ROTA_EMITIR, pedido, fora=MODO_DE_EMISSAO)
    # A trava cai no commit que grava a DC-e em voo, antes da rede: quem repete acha a linha e não envia.
    await travar(db, tenant.id, idempotency_key)
    existente = await _ja_emitida(db, tenant, idempotency_key, assinatura)
    if existente is not None:
        return _saida(existente)
    exigir_inteiros(pedido)
    # Depois da repetição, que só devolve o gravado (não gasta cota nem é barrada por ela, como no /v2), e antes da
    # trava de produção, do certificado e do número, como na NF-e.
    await exigir_cota(cota, str(tenant.id))
    ambiente = AmbienteFiscal(pedido.ambiente)
    exigir_producao_habilitada(tenant, modelo=servico.SLUG, ambiente=ambiente)
    invoice_id = await _abrir_fatura(db, tenant, idempotency_key, assinatura, ambiente)
    if pedido.contingencia_offline:
        # Off-line: nada vai ao autorizador agora (Visão Geral §7); a DC-e nasce com o prazo da regularização.
        documento = await _gerar(
            db, tenant, pedido, ambiente, contingencia=True, invoice_id=invoice_id
        )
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
        return _saida(documento)
    url = servicos.url(servicos.AUTORIZACAO, tp_amb=tp_amb(ambiente))
    documento = await _gerar(db, tenant, pedido, ambiente, invoice_id=invoice_id)
    chave = documento.chave or ""
    try:
        await servico.transmitir(db, documento, transporte=transporte, url=url)
    except CircuitoAberto as exc:
        # Nada saiu e nada foi confirmado: número e `Idempotency-Key` voltam no rollback da requisição.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
        ) from exc
    except ErroSefazDefinitivo as exc:
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe="o autorizador recusou o envelope da DC-e (SOAP Fault)",
            motivo=str(exc),
            chave=chave,
            proxima_acao=f"POST /v1/dce/{chave}/consultar",
        ) from None
    except ErroTransporte as exc:
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="sem resposta válida do autorizador; consulte a chave antes de reenviar",
            chave=chave,
            pode_ter_sido_processada=True,
            proxima_acao=f"POST /v1/dce/{chave}/consultar",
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
    responses={
        **RESPOSTA_SEM_PRODUCAO,
        502: {"description": "SOAP Fault"},
        504: {"description": "Sem resposta"},
    },
)
async def status_dce(
    uf: str = Query(min_length=2, max_length=2, description="sigla da UF consultada (cUF)"),
    ambiente: Literal["homologacao", "producao"] = Query(default="homologacao"),
    tenant: Tenant = Depends(tenant_atual),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> StatusDCeOut:
    exigir_escopo_de_transmissao(tenant)
    exigir_escopo_de_consulta(tenant, ambiente=ambiente)
    exigir_producao_habilitada(tenant, modelo=servico.SLUG, ambiente=ambiente)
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
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe="o autorizador recusou a consulta de status (SOAP Fault)",
            motivo=str(exc),
        ) from exc
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL, detalhe="status sem resposta válida do autorizador"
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
    chave: ChaveDCe, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> DCeOut:
    return _saida(await _documento(db, tenant, chave))


@router.post(
    "/{chave}/consultar",
    response_model=DCeOut,
    summary="Consulta a situação no autorizador e completa a prova (protocolo, cancelamento)",
)
async def consultar_dce(
    chave: ChaveDCe,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> DCeOut:
    documento = await _documento(db, tenant, chave)
    exigir_escopo_de_consulta(tenant, ambiente=documento.ambiente)
    url = servicos.url(servicos.CONSULTA, tp_amb=tp_amb(AmbienteFiscal(documento.ambiente)))
    try:
        await servico.consultar(db, documento, transporte=transporte, url=url)
    except ErroSefazDefinitivo as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe="o autorizador recusou a consulta (SOAP Fault); nada foi gravado",
            motivo=str(exc),
        ) from None
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="consulta sem resposta válida do autorizador; nada foi gravado",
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
    chave: ChaveDCe, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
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
    chave: ChaveDCe,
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
    try:
        pdf = await gerar_pdf(
            gerar_representacao,
            "dce",
            xml.encode("utf-8"),
            formato=formato,
            situacao=await situacao_do_documento(db, documento),
            logo=await logo_do_emitente(db, tenant.id, xml),
        )
    except ErroRepresentacao as exc:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA, detalhe=f"não foi possível gerar o PDF: {exc}"
        ) from exc
    return Response(
        content=pdf, media_type="application/pdf", headers={"Cache-Control": "no-store"}
    )


@router.post(
    "/{chave}/cancelar",
    response_model=EventoDCeOut,
    summary="Cancela a DC-e (evento 110111, sequência 1) e grava o procEventoDCe",
    responses={
        409: {
            "description": "Produção não habilitada, DC-e sem protocolo ou já cancelada, ou cancelamento em envio"
        },
        504: {
            "description": "Sem resposta ou SOAP Fault (`AUTORIZADOR_INACESSIVEL`, `pode_ter_sido_processada`): o evento pode ter sido registrado; repita o MESMO pedido ou consulte o documento antes de pedir outro texto"
        },
    },
)
async def cancelar_dce(
    chave: ChaveDCe,
    pedido: CancelamentoDCeIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoDCeOut:
    exigir_escopo_de_transmissao(tenant)
    documento = await _documento(db, tenant, chave)
    if not foi_cancelada(documento):
        # A repetição do cancelamento já registrado só devolve o gravado, sem transmitir.
        exigir_producao_habilitada(tenant, modelo=servico.SLUG, ambiente=documento.ambiente)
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
            pode_ter_sido_processada=False,
        ) from exc
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # SOAP Fault como a queda: o Fault não prova que o evento ficou de fora; ele fica sem desfecho até a consulta.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="o autorizador não respondeu; a tentativa ficou gravada. Consulte a DC-e ou repita o MESMO pedido",
            pode_ter_sido_processada=True,
            proxima_acao=f"POST /v1/dce/{chave}/consultar",
        ) from exc
    registro = resultado.registro
    return EventoDCeOut(
        chave=chave,
        tipo_evento=registro.tipo_evento,
        sequencia=registro.sequencia,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        protocolo=registro.protocolo_evento,
        aceito=resultado.aceito,
        duplicado=resultado.duplicado,
        comprovado=registro.proc_evento is not None,
        desfecho_pendente=resultado.desfecho_pendente,
        proxima_acao=(
            f"POST /v1/dce/{chave}/consultar"
            if resultado.desfecho_pendente or (resultado.duplicado and not resultado.aceito)
            else None
        ),
    )


__all__ = ["router"]
