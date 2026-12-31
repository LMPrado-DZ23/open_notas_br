"""BP-e (modelo 63) na API v1: gerar, emitir (normal ou em contingência off-line), consultar, status, XML, DABPE e
eventos.

O corpo é o mesmo do `/v2/bpe/documentos` (tags do leiaute + sufixo de unidade, `app.bpe.pedido`): o cliente manda os
tributos e os valores calculados, e o serviço confere e monta — nunca corrige. O número é do emissor
(`app.bpe.numeracao`, por identidade, série e ambiente). A resposta traz `cStat`, motivo e protocolo como o
autorizador os devolveu; `cstat` é sempre o código do autorizador, nunca um rótulo interno.

**Nada vai a autorizador real nos testes**: o transporte é a dependência `obter_transporte`, substituída por um
dublê. Produção é recusada salvo modelo `bpe` habilitado no tenant **e** escopo `producao` na chave.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, Query, Response
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_emissao import MODO_DE_EMISSAO, obter_cota, obter_transporte
from app.bpe import evento, servico
from app.bpe.autorizacao import CSTAT_AUTORIZADA, CSTAT_INCERTA
from app.bpe.pedido import ContingenciaBPeIn, DocumentoBPeIn, EmitenteBPeIn, conferir
from app.bpe.variante import COMUM, Variante, da_raiz
from app.cadastro.logos import logo_do_emitente
from app.contrato_v2.grupos import Estrito
from app.contrato_v2.repeticao import exigir_inteiros, tolerar_texto
from app.core import auditoria, idempotencia_corpo
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import LEITURA_SO_LE, CodigoErro, ErroDeCliente, consulta_sem_resposta
from app.core.circuit import CircuitoAberto
from app.core.cota_emissao import EmissaoCota, exigir_cota
from app.core.fiscal import FUSO_BRASILIA
from app.core.idempotencia import travar
from app.core.identificadores import chave_da_rota
from app.core.marca_simulada import SobreDocumento
from app.core.retorno_de_evento import RESERVA_DO_EVENTO as RESERVA_DA_EMISSAO
from app.core.retorno_de_evento import limite_da_ausencia, recusa_em_duvida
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
from app.danfe.situacao import e_de_simulacao, situacao_do_documento
from app.db.models.enums import AmbienteFiscal, StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz
from app.db.session import get_session
from app.nfe.reconciliacao import cstat_da_prova, cstat_gravado, tem_autorizacao
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.tributario.aviso_total_dfe import (
    CABECALHO_OPENAPI,
    ComAvisos,
    avisos_do_xml,
    cabecalho_do_xml,
)

router = APIRouter(prefix="/bpe", tags=["bpe"])
MEDIA_XML = "application/xml"


class BPeIn(Estrito):
    serie: int = Field(default=1, ge=0, le=999)
    dhEmi: AwareDatetime | None = Field(
        default=None, description="ISO 8601 com fuso; sem valor, agora"
    )
    emitente: EmitenteBPeIn
    documento: DocumentoBPeIn


class BPeEmitirIn(BPeIn):
    ambiente: Literal["homologacao", "producao"] = Field(
        default="homologacao",
        description="produção: modelo bpe habilitado no tenant e escopo `producao`",
    )
    contingencia: ContingenciaBPeIn | None = Field(
        default=None,
        description=(
            "contingência off-line (tpEmis 2, MOC BP-e 1.00b §12): o bilhete é gerado com dhCont, xJust e o sign no "
            "QR Code e NÃO é transmitido; a transmissão é a posterior, por POST /v1/contingencia/{chave}/transmitir"
        ),
    )


class BPeOut(ComAvisos, SobreDocumento):
    chave: str
    numero: int
    serie: int
    ambiente: str
    tp_emis: str = Field(description="1 normal, 2 contingência off-line")
    cstat: str = Field(
        description="cStat do autorizador (vazio sem resposta); nunca um rótulo interno"
    )
    motivo: str | None = None
    protocolo: str | None = None
    autorizado: bool = Field(
        description=(
            "true só com cStat 100/150, protocolo de 15 dígitos e bpeProc gravado, sem cancelamento nem substituição"
        )
    )
    cancelado: bool = False
    substituido: bool = Field(
        default=False,
        description="a consulta deu a situação 102 (substituição homologada, MOC §4.2): o bilhete não vale mais",
    )
    proxima_acao: str | None = None
    ja_existia: bool = Field(
        default=False,
        description="repetição da mesma `Idempotency-Key` com o mesmo corpo: é o bilhete já gravado, nada foi reenviado",
    )


class EventoBPeIn(Estrito):
    tipo: str = Field(
        description=(
            "cancelamento, nao_embarque, alteracao_poltrona, excesso_bagagem, vinculacao_pagamento, "
            "cancelamento_vinculacao ou fornecimento_nao_realizado"
        ),
        min_length=1,
        max_length=60,
    )
    dados: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "justificativa (cancelamento, não embarque); poltrona; qBagagem e vTotBag_cents; nPag, idTransacao, "
            "tpMeioPgto, CNPJReceb e CNPJBasePSP (vinculação); nProtVincPgto (cancelamento da vinculação); ou "
            "vIBS_cents e vCBS_cents"
        ),
    )


class EventoBPeOut(ComAvisos, SobreDocumento):
    chave: str
    tipo_evento: str
    sequencia: int
    cstat: str | None
    motivo: str | None
    protocolo: str | None
    aceito: bool
    duplicado: bool
    comprovado: bool = Field(description="há procEventoBPe gravado; o aceite por 631 não tem")


class StatusBPeOut(BaseModel):
    uf: str
    ambiente: str
    cstat: str
    motivo: str | None
    em_operacao: bool
    recebido_em: str | None = None
    tempo_medio_s: str | None = None
    retorno_previsto: str | None = None
    observacao: str | None = None


def _tp_emis(documento: FiscalDocument) -> str:
    return (documento.chave or "")[34:35]


def saida(
    documento: FiscalDocument, *, proxima_acao: str | None = None, ja_existia: bool = False
) -> BPeOut:
    cancelado = documento.cancelado_em is not None
    substituido = servico.foi_substituido(documento)
    return BPeOut(
        chave=documento.chave or "",
        numero=int(documento.numero or 0),
        serie=int(documento.serie or 0),
        ambiente=str(documento.ambiente),
        tp_emis=_tp_emis(documento),
        # Cancelado ou substituído não devolve o 100 do protocolo: quem só olha o código o trataria como válido. O
        # substituído devolve a situação que a consulta deu (102); o cancelado, vazio (o cancelamento está em `cancelado`).
        cstat=documento.codigo_status or "" if substituido else cstat_gravado(documento),
        motivo=documento.mensagem_status,
        protocolo=documento.protocolo,
        autorizado=bool(documento.xml_autorizado) and not cancelado and not substituido,
        cancelado=cancelado,
        substituido=substituido,
        proxima_acao=proxima_acao,
        ja_existia=ja_existia,
        avisos=avisos_do_xml(documento.xml_assinado),
    )


async def buscar_documento(
    db: AsyncSession, tenant: Tenant, chave: str, variante: Variante = COMUM
) -> FiscalDocument:
    """O documento do tenant com a chave, **da variante**: a chave do TM ou do TA não é do BP-e normal (404)."""
    documento = await db.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant.id,
            FiscalDocument.tipo_documento == TipoDocumento.BPE,
            # Forma canônica da chave (máscara, espaço e minúscula do CNPJ alfanumérico; fora da forma é 422).
            FiscalDocument.chave == chave_da_rota(chave),
        )
    )
    if documento is None or da_raiz(documento.xml_assinado) is not variante:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"{variante.nome} {chave} não encontrado para este tenant",
        )
    return documento


async def _gerar(
    db: AsyncSession,
    tenant: Tenant,
    pedido: BPeIn,
    ambiente: AmbienteFiscal,
    contingencia: ContingenciaBPeIn | None = None,
    *,
    em_voo: bool = False,
) -> FiscalDocument:
    # A data do leiaute é a de Brasília: AAMM da chave, `dhEmi`, validade e a regra do `vTotDFe` (NT 2027.001 §6).
    momento = (pedido.dhEmi or datetime.now(UTC)).astimezone(FUSO_BRASILIA)
    servico.exigir_cnpjs_vigentes(
        pedido.emitente,
        pedido.documento,
        ambiente=tp_amb(ambiente),
        dh_emissao=momento,
    )
    totais = conferir(
        pedido.emitente,
        pedido.documento,
        dh_emissao=momento,
        ambiente=ambiente.value,
        contingencia=contingencia,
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
        contingencia=contingencia,
        em_voo=em_voo,
    )


@router.post(
    "",
    summary="Gera e assina um BP-e em homologação (não transmite)",
    response_class=Response,
    responses={
        200: {
            "content": {MEDIA_XML: {}},
            "headers": CABECALHO_OPENAPI,
            "description": "BP-e assinado e validado no XSD oficial",
        },
        409: {"description": "Capacidade fora desta entrega ou UF sem autorizador publicado"},
        422: {"description": "Pedido, regra do leiaute, tributo ou valor divergente"},
    },
)
async def gerar_bpe(
    pedido: BPeIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    documento = await _gerar(db, tenant, pedido, AmbienteFiscal.HOMOLOGACAO)
    await db.commit()
    return Response(
        content=(documento.xml_assinado or "").encode("utf-8"),
        media_type=MEDIA_XML,
        headers=cabecalho_do_xml(documento.xml_assinado),
    )


async def transmitir_gravado(
    db: AsyncSession,
    tenant: Tenant,
    documento: FiscalDocument,
    *,
    transporte: TransporteSOAP,
    url: str,
    uf: str,
    variante: Variante = COMUM,
) -> BPeOut:
    """Transmite o documento já gravado (commit de quem chama) e responde; compartilhado com o TM e o TA."""
    try:
        await servico.transmitir(
            db,
            documento,
            transporte=transporte,
            url=url,
            circuito=servico.circuito(uf, variante, ambiente=documento.ambiente),
        )
    except CircuitoAberto as exc:
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {uf}; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            chave=documento.chave,
            pode_ter_sido_processada=False,
        ) from exc
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # SOAP Fault como a queda: o Fault não prova que o documento não foi recebido; o número fica preso até a consulta.
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="o autorizador não respondeu; consulte a chave antes de reenviar",
            chave=documento.chave,
            proxima_acao=f"POST /v1/{variante.slug}/{documento.chave}/consultar",
            pode_ter_sido_processada=True,
        ) from exc
    await auditoria.registrar(
        db,
        acao=f"{variante.slug}.emissao",
        recurso_tipo=variante.slug,
        recurso_id=documento.chave,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado=documento.codigo_status,
        detalhe={"chave": documento.chave, "cstat": documento.codigo_status, "uf": uf},
    )
    await db.commit()
    return saida(documento)


def _veredito(documento: FiscalDocument) -> bool:
    """O autorizador respondeu e recusou o bilhete: `cStat` numérico que não é de autorização nem de "sem
    desfecho". SOAP Fault, `SEM_CONF` e o gravado sem envio não são veredito."""
    return (
        not tem_autorizacao(documento)
        and _cstat_numerico(documento.codigo_status)
        and documento.codigo_status not in CSTAT_INCERTA
    )


def _cstat_numerico(codigo: str | None) -> bool:
    """`cStat` do autorizador (só dígitos); `SEM_CONF`, `FAULT` e o vazio não são."""
    valor = codigo or ""
    return valor.isascii() and valor.isdigit()


async def _repeticao(
    db: AsyncSession,
    tenant: Tenant,
    transporte: TransporteSOAP,
    existente: FiscalDocument,
    *,
    em_voo_vigente: bool,
    variante: Variante,
) -> BPeOut:
    """Mesma `Idempotency-Key` e mesmo corpo: responde com o que está gravado, sem numerar nem assinar de novo.

    Só reenvia o que **nunca saiu** (gravado sem `codigo_status`: o circuito abriu antes da rede); o resto não se
    reenvia às cegas, porque o autorizador pode ter recebido: autorizado ou recusado devolve o gravado, envio em
    voo vigente responde `IDEMPOTENCIA_EM_ANDAMENTO`, e `SEM_CONF`/`FAULT` mandam consultar a chave.
    """
    chave = existente.chave or ""
    if tem_autorizacao(existente) or _veredito(existente):
        return saida(existente, ja_existia=True)
    if _tp_emis(existente) == "2":
        return saida(
            existente,
            ja_existia=True,
            proxima_acao=f"POST /v1/contingencia/{chave}/transmitir",
        )
    if (
        existente.codigo_status == servico.SEM_CONFIRMACAO
        and existente.mensagem_status == servico.EM_VOO
        and em_voo_vigente
    ):
        raise ErroDeCliente(
            CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
            detalhe=(
                f"este {variante.nome} já está sendo transmitido por outra requisição; nada foi reenviado. "
                "Repita o mesmo pedido em instantes para ver o desfecho"
            ),
        )
    if existente.codigo_status is not None:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                "tentativa anterior desta chave terminou sem confirmação "
                f"(status {existente.codigo_status}); reemitir pode duplicar"
            ),
            proxima_acao=f"POST /v1/{variante.slug}/{chave}/consultar antes de repetir",
            chave=chave,
            pode_ter_sido_processada=True,
        )
    # A habilitação pode ter sido retirada depois da primeira tentativa: este é o único caminho da repetição que envia.
    exigir_producao_habilitada(tenant, modelo=variante.slug, ambiente=existente.ambiente)
    # Nunca saiu: volta a ser "em voo" e segue o caminho da emissão, com o mesmo número e o mesmo XML assinado.
    uf = servico.uf_do_documento(existente)
    url = await servico.url_servico(
        db,
        uf=uf,
        ambiente=tp_amb(AmbienteFiscal(existente.ambiente)),
        servico=variante.servico_sefaz,
    )
    existente.codigo_status = servico.SEM_CONFIRMACAO
    existente.mensagem_status = servico.EM_VOO
    await db.commit()
    return await transmitir_gravado(
        db, tenant, existente, transporte=transporte, url=url, uf=uf, variante=variante
    )


async def emitir_com_chave(
    db: AsyncSession,
    tenant: Tenant,
    transporte: TransporteSOAP,
    *,
    idempotency_key: str,
    pedido: Any,
    variante: Variante,
    gerar: Any,
    cota: EmissaoCota,
) -> BPeOut:
    """Emissão do BP-e, TM ou TA com `Idempotency-Key` (a mesma mecânica da NF-e: a fatura da chave, por tenant).

    A trava serializa as requisições da mesma chave até o commit que grava o bilhete "em voo", antes da rede; a
    segunda acha a fatura e o bilhete e responde sem numerar, assinar nem enviar. Corpo diferente com a mesma chave
    é `IDEMPOTENCIA_CONFLITO`. O que falha antes do commit (leiaute, certificado) não grava a fatura: a chave segue
    livre para a correção.
    """
    exigir_escopo_de_transmissao(tenant)
    tenant_id = tenant.id
    # A impressão do pedido recebido (a rota da variante entra nela): como emitir (contingência) não muda a venda.
    rota = f"POST /v1/{variante.slug}/emitir"
    assinatura = idempotencia_corpo.impressao(rota, pedido, fora=MODO_DE_EMISSAO)
    await travar(db, tenant_id, idempotency_key)
    achado = (
        await db.execute(
            select(
                Invoice, FiscalDocument, FiscalDocument.updated_at > func.now() - RESERVA_DA_EMISSAO
            )
            .outerjoin(FiscalDocument, FiscalDocument.invoice_id == Invoice.id)
            .where(Invoice.tenant_id == tenant_id, Invoice.idempotency_key == idempotency_key)
        )
    ).first()
    if achado is not None:
        fatura, existente, vigente = achado
        idempotencia_corpo.conferir(fatura, tipo=TipoDocumento.BPE, assinatura=assinatura)
        if existente is None:
            # Fatura da chave sem o bilhete (apagado por fora): não há o que devolver, e a chave não se reusa em silêncio.
            raise idempotencia_corpo.conflito()
        return await _repeticao(
            db, tenant, transporte, existente, em_voo_vigente=bool(vigente), variante=variante
        )
    exigir_inteiros(pedido)

    # Cota de emissão (COTA_EXCEDIDA e LIMITADOR_INDISPONIVEL, como a NF-e): depois da repetição, que só devolve o
    # gravado e por isso não gasta a cota nem é barrada por ela, e antes da produção, do número, do certificado e da rede.
    await exigir_cota(cota, str(tenant_id))
    ambiente = AmbienteFiscal(pedido.ambiente)
    # Produção depois da repetição (que só devolve o gravado) e antes do número, do certificado e da rede.
    exigir_producao_habilitada(tenant, modelo=variante.slug, ambiente=ambiente)
    ator = tenant.api_key_prefix
    uf = pedido.emitente.enderEmit.UF
    fatura = Invoice(
        tenant_id=tenant_id,
        idempotency_key=idempotency_key,
        status=StatusFatura.PROCESSANDO,
        tipo_documento=TipoDocumento.BPE,
        valor_servico="0",
        descricao_servico=f"{variante.nome} emitido por /v1/{variante.slug}/emitir",
        payload=idempotencia_corpo.marca(rota, assinatura),
    )
    db.add(fatura)
    await db.flush()
    # O endpoint da UF antes de numerar, também na contingência: sem autorizador cadastrado o bilhete off-line não teria
    # como ser regularizado, e o número gasto seria perdido.
    url = await servico.url_servico(
        db, uf=uf, ambiente=tp_amb(ambiente), servico=variante.servico_sefaz
    )
    if pedido.contingencia is not None:
        # Off-line: nada vai ao autorizador agora (MOC §12); o bilhete nasce com o prazo da regularização.
        documento = await gerar(db, tenant, pedido, ambiente, pedido.contingencia)
        documento.invoice_id = fatura.id
        await auditoria.registrar(
            db,
            acao=f"{variante.slug}.emissao_contingencia",
            recurso_tipo=variante.slug,
            recurso_id=documento.chave,
            ator=ator,
            tenant_id=tenant_id,
            resultado="pendente",
            detalhe={"chave": documento.chave, "uf": uf, "tp_emis": "2"},
        )
        await db.commit()
        return saida(documento, proxima_acao=f"POST /v1/contingencia/{documento.chave}/transmitir")
    documento = await gerar(db, tenant, pedido, ambiente, em_voo=True)
    documento.invoice_id = fatura.id
    # Gravado antes do envio: uma queda depois de transmitir deixa o bilhete aqui, para a consulta resolver.
    await db.commit()
    return await transmitir_gravado(
        db, tenant, documento, transporte=transporte, url=url, uf=uf, variante=variante
    )


@router.post(
    "/emitir",
    dependencies=[Depends(tolerar_texto)],
    response_model=BPeOut,
    summary="Emite BP-e: confere, numera, gera, assina, valida, transmite e grava o protocolo",
    responses={
        200: {
            "description": "Repetição da mesma Idempotency-Key e do mesmo corpo: o bilhete já gravado"
        },
        409: {
            "description": (
                "Produção não habilitada, capacidade fora desta entrega, Idempotency-Key com outro corpo "
                "(IDEMPOTENCIA_CONFLITO) ou envio da mesma chave em andamento (IDEMPOTENCIA_EM_ANDAMENTO)"
            )
        },
        504: {
            "description": "Autorizador sem resposta ou SOAP Fault: pode ter sido processado; consulte a chave antes de reenviar"
        },
    },
)
async def emitir_bpe(
    pedido: BPeEmitirIn,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=120),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
    cota: EmissaoCota = Depends(obter_cota),
) -> BPeOut:
    return await emitir_com_chave(
        db,
        tenant,
        transporte,
        idempotency_key=idempotency_key,
        pedido=pedido,
        variante=COMUM,
        gerar=_gerar,
        cota=cota,
    )


@router.get(
    "/status",
    response_model=StatusBPeOut,
    summary="Status do serviço do autorizador do BP-e da UF (BPeStatusServico, MOC §4.3)",
    responses=RESPOSTA_SEM_PRODUCAO,
)
async def status_bpe(
    uf: str = Query(min_length=2, max_length=2, description="UF do emitente"),
    ambiente: Literal["homologacao", "producao"] = Query(default="homologacao"),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> StatusBPeOut:
    # Em produção o status também exige o escopo de emissão: consulta com efeito de sondagem do autorizador.
    exigir_escopo_de_consulta(tenant, ambiente=AmbienteFiscal(ambiente))
    exigir_producao_habilitada(tenant, modelo=servico.SLUG, ambiente=ambiente)
    sigla = uf.upper()
    try:
        codigo_de(sigla)
    except UfDesconhecida as exc:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO, detalhe=f"UF {uf!r} fora da tabela do IBGE"
        ) from exc
    tp = tp_amb(AmbienteFiscal(ambiente))
    url = await servico.url_servico(db, uf=sigla, ambiente=tp, servico=ServicoSefaz.BPE_STATUS)
    try:
        resultado = await servico.status_servico(transporte, url=url, tp_amb=tp, uf=sigla)
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {sigla}; tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
        ) from exc
    except ErroSefazDefinitivo as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"o autorizador recusou o status ({exc})",
            motivo=str(exc),
            retryable=True,
            proxima_acao=LEITURA_SO_LE,
        ) from exc
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"status sem resposta: {exc}",
            pode_ter_sido_processada=False,
        ) from exc
    return StatusBPeOut(
        uf=sigla,
        ambiente=ambiente,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        em_operacao=resultado.em_operacao,
        recebido_em=resultado.recebido_em,
        tempo_medio_s=resultado.tempo_medio_s,
        retorno_previsto=resultado.retorno_previsto,
        observacao=resultado.observacao,
    )


@router.get(
    "/{chave}", response_model=BPeOut, summary="Situação gravada do BP-e (sem ir ao autorizador)"
)
async def situacao_bpe(
    chave: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> BPeOut:
    return saida(await buscar_documento(db, tenant, chave))


async def consultar_documento(
    db: AsyncSession,
    tenant: Tenant,
    documento: FiscalDocument,
    *,
    transporte: TransporteSOAP,
    variante: Variante = COMUM,
) -> BPeOut:
    """Consulta a situação no autorizador e completa a prova; compartilhado com o TM e o TA."""
    # Em produção a consulta exige o escopo de emissão, o mesmo da transmissão.
    exigir_escopo_de_consulta(tenant, ambiente=AmbienteFiscal(documento.ambiente))
    chave = documento.chave
    url = await servico.url_servico(
        db,
        uf=servico.uf_do_documento(documento),
        ambiente=tp_amb(AmbienteFiscal(documento.ambiente)),
        servico=ServicoSefaz.BPE_CONSULTA,
    )
    # Sem `CircuitoAberto` aqui: a consulta não passa pelo circuito (`servico.consultar` chama o autorizador direto).
    # Antes da pergunta: envio que começar deste instante em diante pode não estar na resposta.
    limite = await limite_da_ausencia(db)
    try:
        situacao = await servico.consultar(db, documento, transporte=transporte, url=url)
    except ErroSefazDefinitivo as exc:
        # SOAP Fault: o autorizador respondeu e recusou a consulta; nada é gravado.
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe="o autorizador recusou a consulta (SOAP Fault); nada foi gravado",
            motivo=str(exc),
            retryable=True,
        ) from None
    except ErroTransporte as exc:
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"consulta sem resposta: {exc}",
        ) from exc
    if situacao.cstat in CSTAT_AUTORIZADA:
        # Na chamada: o `/v2` importa esta rota.
        from app.api.v2.documentos import descartar_ausentes_da_consulta

        # O bilhete autorizado, sem o evento listado e fora da janela: a intenção sem desfecho não chegou lá e sai.
        await descartar_ausentes_da_consulta(
            db,
            documento.id,
            listados={(item.tipo, item.sequencia) for item in situacao.eventos},
            limite=limite,
        )
    await auditoria.registrar(
        db,
        acao=f"{variante.slug}.consulta",
        recurso_tipo=variante.slug,
        recurso_id=chave,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        resultado=situacao.cstat or None,
        detalhe={"chave": chave, "cstat": situacao.cstat},
    )
    await db.commit()
    return saida(documento)


@router.post(
    "/{chave}/consultar",
    response_model=BPeOut,
    summary="Consulta a situação no autorizador e completa a prova (protocolo, cancelamento, eventos)",
)
async def consultar_bpe(
    chave: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> BPeOut:
    documento = await buscar_documento(db, tenant, chave)
    return await consultar_documento(db, tenant, documento, transporte=transporte)


@router.get(
    "/{chave}/xml",
    summary="XML autorizado com o protocolo (bpeProc)",
    response_class=Response,
    responses={200: {"content": {MEDIA_XML: {}}}, 409: {"description": "Sem protocolo"}},
)
async def xml_bpe(
    chave: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> Response:
    documento = await buscar_documento(db, tenant, chave)
    if not tem_autorizacao(documento) or not documento.xml_autorizado:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
            detalhe=f"BP-e sem protocolo gravado (cStat {cstat_da_prova(documento) or 'nenhum'})",
        )
    corpo = documento.xml_autorizado.encode("utf-8")
    resumo = hashlib.sha256(corpo).hexdigest()
    return Response(
        content=corpo, media_type=MEDIA_XML, headers={"ETag": f'"{resumo}"', "X-Sha256": resumo}
    )


@router.get(
    "/{chave}/dabpe",
    summary="DABPE em PDF; sem protocolo, com a marca de sem valor fiscal (ou de contingência)",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
async def dabpe(
    chave: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> Response:
    documento = await buscar_documento(db, tenant, chave)
    try:
        pdf = await gerar_pdf(
            gerar_representacao,
            "bpe",
            servico.xml_da_representacao(documento),
            formato="dabpe",
            simulacao=await e_de_simulacao(db, documento),
            situacao=await situacao_do_documento(db, documento),
            logo=await logo_do_emitente(db, tenant.id, servico.xml_da_representacao(documento)),
        )
    except ErroRepresentacao as exc:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA, detalhe=f"não foi possível gerar o PDF: {exc}"
        ) from exc
    return Response(
        content=pdf, media_type="application/pdf", headers={"Cache-Control": "no-store"}
    )


def evento_saida(chave: str, registro: NfeEvento, *, aceito: bool, duplicado: bool) -> EventoBPeOut:
    return EventoBPeOut(
        chave=chave,
        tipo_evento=registro.tipo_evento,
        sequencia=registro.sequencia,
        cstat=registro.cstat,
        motivo=registro.motivo,
        protocolo=registro.protocolo_evento,
        aceito=aceito,
        duplicado=duplicado,
        comprovado=registro.proc_evento is not None,
        avisos=avisos_do_xml(registro.xml_evento),
    )


async def registrar_evento_documento(
    db: AsyncSession,
    tenant: Tenant,
    chave: str,
    pedido: EventoBPeIn,
    *,
    transporte: TransporteSOAP,
    variante: Variante = COMUM,
) -> EventoBPeOut:
    """Registra o evento permitido à variante e grava a prova; compartilhado com o TM e o TA."""
    exigir_escopo_de_transmissao(tenant)
    definicao = servico.tipo_disponivel(pedido.tipo, variante)
    documento = await buscar_documento(db, tenant, chave, variante)
    url = await servico.url_servico(
        db,
        uf=servico.uf_do_documento(documento),
        ambiente=tp_amb(AmbienteFiscal(documento.ambiente)),
        servico=ServicoSefaz.BPE_RECEPCAO_EVENTO,
    )
    try:
        resultado = await servico.registrar_evento(
            db,
            tenant=tenant,
            documento=documento,
            definicao=definicao,
            dados=pedido.dados,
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
            detalhe=(
                "o autorizador não respondeu ou respondeu SOAP Fault; a tentativa ficou gravada sem desfecho. "
                "Repita o MESMO pedido"
            ),
            pode_ter_sido_processada=True,
        ) from exc
    if resultado.desfecho_pendente:
        # A dúvida nunca sai com status de sucesso na v1 (a mesma regra da NF-e, da NF3e e da NFCom).
        raise recusa_em_duvida(
            resultado.cstat,
            resultado.motivo,
            consultar=f"POST /v1/{variante.slug}/{chave}/consultar",
        )
    return evento_saida(
        chave, resultado.registro, aceito=resultado.aceito, duplicado=resultado.duplicado
    )


@router.post(
    "/{chave}/eventos",
    response_model=EventoBPeOut,
    summary=(
        "Registra evento do BP-e (110111, 110115, 110116, 110117, 110300, 110301 ou 112140) e grava o procEventoBPe"
    ),
    responses={
        409: {
            "description": "BP-e sem protocolo ou cancelado, evento sem XSD publicado, outro pedido em curso"
        },
        504: {
            "description": "Sem resposta ou SOAP Fault (`AUTORIZADOR_INACESSIVEL`, `pode_ter_sido_processada`): o evento pode ter sido registrado; repita o MESMO pedido ou consulte o documento antes de pedir outro texto"
        },
    },
)
async def registrar_evento_bpe(
    chave: str,
    pedido: EventoBPeIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoBPeOut:
    return await registrar_evento_documento(db, tenant, chave, pedido, transporte=transporte)


@router.get(
    "/{chave}/eventos",
    response_model=list[EventoBPeOut],
    summary="Eventos do BP-e gravados aqui, com a prova (procEventoBPe) quando houver",
)
async def listar_eventos_bpe(
    chave: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> list[EventoBPeOut]:
    documento = await buscar_documento(db, tenant, chave)
    linhas = (
        await db.scalars(
            select(NfeEvento)
            .where(NfeEvento.fiscal_document_id == documento.id)
            .order_by(NfeEvento.tipo_evento, NfeEvento.sequencia)
        )
    ).all()
    return [
        evento_saida(
            chave,
            linha,
            aceito=linha.proc_evento is not None or linha.cstat == evento.CSTAT_DUPLICADO,
            duplicado=linha.cstat == evento.CSTAT_DUPLICADO,
        )
        for linha in linhas
    ]


__all__ = ["router"]
