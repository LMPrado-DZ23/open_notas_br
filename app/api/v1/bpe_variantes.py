"""BP-e TM (`/v1/bpe-tm`) e BP-e TA (`/v1/bpe-ta`) na API v1: gerar, emitir (normal ou em contingência off-line),
consultar, XML, documento auxiliar (só o TA) e eventos.

Mesmo desenho do `/v1/bpe` (`app.api.v1.bpe`): o corpo traz as tags do leiaute de cada variante (`app.bpe.pedido_tm`,
`app.bpe.pedido_ta`) com tributos e valores calculados pelo cliente, e o serviço confere e monta, nunca corrige. A
chave e a numeração são as do BP-e normal. O status do serviço é um só (`GET /v1/bpe/status`).

**Sem `from __future__ import annotations`:** as rotas são montadas por uma fábrica e as classes do corpo são variáveis
da fábrica; o FastAPI precisa dos tipos reais nas anotações.

Produção: modelo da variante (`bpe-tm` ou `bpe-ta`) habilitado no tenant **e** escopo `producao` (credenciamento
próprio de cada modalidade, NT TM §1 e NT TA §4.1). O BP-e TA não tem XSD de processado publicado: `GET .../protocolo`
devolve o `protBPe` (a prova) e `GET .../xml-assinado` o `BPeTA` assinado.
"""

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import AwareDatetime, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.bpe import (
    BPeOut,
    EventoBPeIn,
    EventoBPeOut,
    buscar_documento,
    consultar_documento,
    evento_saida,
    registrar_evento_documento,
    saida,
    transmitir_gravado,
)
from app.api.v1.nfe_emissao import obter_transporte
from app.bpe import evento, gerador_ta, gerador_tm, pedido_ta, pedido_tm, servico
from app.bpe.pedido import ContingenciaBPeIn, EmitenteBPeIn
from app.bpe.variante import TA, TM, Variante
from app.contrato_v2.grupos import Estrito
from app.core import auditoria
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.fiscal import FUSO_BRASILIA
from app.core.transmissao import exigir_escopo_de_transmissao, exigir_producao_habilitada
from app.danfe import gerar as gerar_representacao
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfe.reconciliacao import cstat_da_prova, tem_autorizacao
from app.nfe.transporte import TransporteSOAP

MEDIA_XML = "application/xml"


class PedidoBase(Estrito):
    """Envelope comum; `emitente` e `documento` ganham o tipo de cada variante na subclasse da fábrica."""

    serie: int = Field(default=1, ge=0, le=999)
    dhEmi: AwareDatetime | None = Field(
        default=None, description="ISO 8601 com fuso; sem valor, agora"
    )
    emitente: Any
    documento: Any


def _tipos_de(variante: Variante) -> str:
    return ", ".join(sorted(variante.eventos))


def montar_router(
    variante: Variante,
    emitente_in: type[Estrito],
    documento_in: type[Estrito],
    conferir: Callable[..., Any],
    gerar: Callable[..., Any],
) -> APIRouter:
    """Rotas de uma variante; o corpo muda com o leiaute, o resto é o do `/v1/bpe`."""
    router = APIRouter(prefix=f"/{variante.slug}", tags=[variante.slug])
    nome = variante.nome

    # Em tempo de execução o corpo tem o leiaute da variante; para o mypy, o envelope comum.
    if TYPE_CHECKING:

        class PedidoIn(PedidoBase):
            pass

    else:

        class PedidoIn(PedidoBase):
            emitente: emitente_in
            documento: documento_in

    class EmitirIn(PedidoIn):
        ambiente: Literal["homologacao", "producao"] = Field(
            default="homologacao",
            description=f"produção: modelo {variante.slug} habilitado no tenant e escopo `producao`",
        )
        contingencia: ContingenciaBPeIn | None = Field(
            default=None,
            description=(
                "contingência off-line (tpEmis 2): o documento é gerado com dhCont e xJust e NÃO é transmitido; "
                "a transmissão é a posterior, por POST /v1/contingencia/{chave}/transmitir"
            ),
        )

    async def gerar_documento(
        db: AsyncSession,
        tenant: Tenant,
        pedido: PedidoIn,
        ambiente: AmbienteFiscal,
        contingencia: ContingenciaBPeIn | None = None,
        *,
        em_voo: bool = False,
    ) -> FiscalDocument:
        momento = (pedido.dhEmi or datetime.now(UTC)).astimezone(FUSO_BRASILIA)
        totais = conferir(
            pedido.emitente, pedido.documento, dh_emissao=momento, contingencia=contingencia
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
            gerar=gerar,
            em_voo=em_voo,
        )

    @router.post(
        "",
        summary=f"Gera e assina um {nome} em homologação (não transmite)",
        response_class=Response,
        responses={
            200: {
                "content": {MEDIA_XML: {}},
                "description": f"{nome} assinado e validado no XSD oficial",
            },
            409: {"description": "Capacidade fora desta entrega ou UF sem autorizador publicado"},
            422: {"description": "Pedido, regra do leiaute, tributo ou valor divergente"},
        },
    )
    async def gerar_xml(
        pedido: PedidoIn,
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
    ) -> Response:
        documento = await gerar_documento(db, tenant, pedido, AmbienteFiscal.HOMOLOGACAO)
        await db.commit()
        return Response(
            content=(documento.xml_assinado or "").encode("utf-8"), media_type=MEDIA_XML
        )

    @router.post(
        "/emitir",
        response_model=BPeOut,
        summary=f"Emite {nome}: confere, numera, gera, assina, valida, transmite e grava o protocolo",
        responses={
            409: {"description": "Produção não habilitada, capacidade fora desta entrega"},
            502: {"description": "O autorizador recusou o envelope (SOAP Fault)"},
            504: {"description": "Autorizador sem resposta: consulte a chave antes de reenviar"},
        },
    )
    async def emitir(
        pedido: EmitirIn,
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
        transporte: TransporteSOAP = Depends(obter_transporte),
    ) -> BPeOut:
        exigir_escopo_de_transmissao(tenant)
        ambiente = AmbienteFiscal(pedido.ambiente)
        if ambiente is AmbienteFiscal.PRODUCAO:
            exigir_producao_habilitada(tenant, modelo=variante.slug, ambiente=ambiente)
        uf = pedido.emitente.enderEmit.UF
        if pedido.contingencia is not None:
            documento = await gerar_documento(db, tenant, pedido, ambiente, pedido.contingencia)
            await auditoria.registrar(
                db,
                acao=f"{variante.slug}.emissao_contingencia",
                recurso_tipo=variante.slug,
                recurso_id=documento.chave,
                ator=tenant.api_key_prefix,
                tenant_id=tenant.id,
                resultado="pendente",
                detalhe={"chave": documento.chave, "uf": uf, "tp_emis": "2"},
            )
            await db.commit()
            return saida(
                documento, proxima_acao=f"POST /v1/contingencia/{documento.chave}/transmitir"
            )
        url = await servico.url_servico(
            db, uf=uf, ambiente=tp_amb(ambiente), servico=variante.servico_sefaz
        )
        documento = await gerar_documento(db, tenant, pedido, ambiente, em_voo=True)
        await db.commit()
        return await transmitir_gravado(
            db, tenant, documento, transporte=transporte, url=url, uf=uf, variante=variante
        )

    @router.get("/{chave}", response_model=BPeOut, summary=f"Situação gravada do {nome}")
    async def situacao(
        chave: str,
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
    ) -> BPeOut:
        return saida(await buscar_documento(db, tenant, chave, variante))

    @router.post(
        "/{chave}/consultar",
        response_model=BPeOut,
        summary=f"Consulta a situação do {nome} no autorizador e completa a prova",
    )
    async def consultar(
        chave: str,
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
        transporte: TransporteSOAP = Depends(obter_transporte),
    ) -> BPeOut:
        documento = await buscar_documento(db, tenant, chave, variante)
        return await consultar_documento(
            db, tenant, documento, transporte=transporte, variante=variante
        )

    def _com_prova(documento: FiscalDocument) -> str:
        if not tem_autorizacao(documento) or not documento.xml_autorizado:
            raise ErroDeCliente(
                CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
                detalhe=f"{nome} sem protocolo gravado (cStat {cstat_da_prova(documento) or 'nenhum'})",
            )
        return documento.xml_autorizado

    def _xml(corpo: bytes) -> Response:
        resumo = hashlib.sha256(corpo).hexdigest()
        return Response(
            content=corpo,
            media_type=MEDIA_XML,
            headers={"ETag": f'"{resumo}"', "X-Sha256": resumo},
        )

    if variante.raiz_proc is not None:

        @router.get(
            "/{chave}/xml",
            summary=f"XML autorizado do {nome} com o protocolo ({variante.raiz_proc})",
            response_class=Response,
            responses={200: {"content": {MEDIA_XML: {}}}, 409: {"description": "Sem protocolo"}},
        )
        async def xml(
            chave: str,
            tenant: Tenant = Depends(tenant_atual),
            db: AsyncSession = Depends(get_session),
        ) -> Response:
            documento = await buscar_documento(db, tenant, chave, variante)
            return _xml(_com_prova(documento).encode("utf-8"))

    else:

        @router.get(
            "/{chave}/protocolo",
            summary=f"protBPe: a prova de autorização do {nome} (o pacote oficial não traz XSD do processado)",
            response_class=Response,
            responses={200: {"content": {MEDIA_XML: {}}}, 409: {"description": "Sem protocolo"}},
        )
        async def protocolo(
            chave: str,
            tenant: Tenant = Depends(tenant_atual),
            db: AsyncSession = Depends(get_session),
        ) -> Response:
            documento = await buscar_documento(db, tenant, chave, variante)
            return _xml(_com_prova(documento).encode("utf-8"))

        @router.get(
            "/{chave}/xml-assinado",
            summary=f"{variante.raiz} assinado, como foi transmitido",
            response_class=Response,
            responses={200: {"content": {MEDIA_XML: {}}}},
        )
        async def xml_assinado(
            chave: str,
            tenant: Tenant = Depends(tenant_atual),
            db: AsyncSession = Depends(get_session),
        ) -> Response:
            documento = await buscar_documento(db, tenant, chave, variante)
            return _xml((documento.xml_assinado or "").encode("utf-8"))

        @router.get(
            "/{chave}/dabpe",
            summary="DABPE em PDF (Anexo II do MOC); sem protocolo, com a marca de sem valor fiscal",
            response_class=Response,
            responses={200: {"content": {"application/pdf": {}}}},
        )
        async def dabpe(
            chave: str,
            tenant: Tenant = Depends(tenant_atual),
            db: AsyncSession = Depends(get_session),
        ) -> Response:
            documento = await buscar_documento(db, tenant, chave, variante)
            pdf = gerar_representacao(
                "bpe", servico.xml_da_representacao(documento), formato="dabpe"
            )
            return Response(content=pdf, media_type="application/pdf")

    @router.post(
        "/{chave}/eventos",
        response_model=EventoBPeOut,
        summary=f"Registra evento do {nome} ({_tipos_de(variante)}) e grava o procEventoBPe",
        responses={
            409: {
                "description": "Sem protocolo, cancelado, evento sem XSD ou outro pedido em curso"
            },
            422: {"description": f"Evento que o {nome} não aceita"},
            502: {"description": "O autorizador recusou o envelope (SOAP Fault)"},
            504: {"description": "Sem resposta: repita o mesmo pedido para conferir o desfecho"},
        },
    )
    async def registrar_evento(
        chave: str,
        pedido: EventoBPeIn,
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
        transporte: TransporteSOAP = Depends(obter_transporte),
    ) -> EventoBPeOut:
        return await registrar_evento_documento(
            db, tenant, chave, pedido, transporte=transporte, variante=variante
        )

    @router.get(
        "/{chave}/eventos",
        response_model=list[EventoBPeOut],
        summary=f"Eventos do {nome} gravados aqui, com a prova (procEventoBPe) quando houver",
    )
    async def listar_eventos(
        chave: str,
        tenant: Tenant = Depends(tenant_atual),
        db: AsyncSession = Depends(get_session),
    ) -> list[EventoBPeOut]:
        documento = await buscar_documento(db, tenant, chave, variante)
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

    return router


router_tm = montar_router(
    TM, EmitenteBPeIn, pedido_tm.DocumentoTMIn, pedido_tm.conferir, gerador_tm.gerar_assinado
)
router_ta = montar_router(
    TA,
    pedido_ta.EmitenteTAIn,
    pedido_ta.DocumentoTAIn,
    pedido_ta.conferir,
    gerador_ta.gerar_assinado,
)

__all__ = ["montar_router", "router_ta", "router_tm"]
