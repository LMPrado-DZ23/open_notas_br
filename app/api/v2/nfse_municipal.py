"""`/v2/nfse-municipal` — o contrato v2 sobre a NFS-e municipal ABRASF 2.04 (ONB-130, ONB-132).

O fluxo é o da nacional (`app.api.v2.nfse`, com a `Via` municipal) sobre os serviços da v1: `emitir_nfse`, a
reconciliação por RPS, `CancelarNfse` e `SubstituirNfse`; o lote de RPS está em `app.api.v2.nfse_municipal_lotes`. O
corpo é o da NFS-e do contrato, e o RPS sai só dele (`app.contrato_v2.nfse_municipal`). O que é próprio daqui:

- **emitir** — município da rota municipal, com driver: senão `MUNICIPIO_SEM_DRIVER`, antes do certificado e do número;
- **reconsultar** — pelo RPS; item de lote é perguntado pelo lote, que é tudo-ou-nada;
- **pdf** — recusado: o padrão ABRASF 2.04 não define a representação, que é a de cada prefeitura;
- **substituicao** — nota nova no lugar de uma autorizada, com o vínculo nas duas pontas (`substituicao`);
- **simulacao** — o município é `MunicipioSimulado`; o registro do município continua exigido.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, Response
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.limites import Sequencia
from app.api.v1 import emissoes, nfe_emissao, nfse_municipal
from app.api.v2 import nfse
from app.api.v2.documentos import HTTP_201, registro_obrigatorio, verificar_cota
from app.api.v2.nfse import MUNICIPAL, DocumentoNfseMunicipalV2Out
from app.api.v2.transportes import EventoTransporteV2In, EventoTransporteV2Out, com_sha
from app.contrato_v2 import nfse_municipal as corpo
from app.contrato_v2.nfse import ConteudoNfseV2In
from app.contrato_v2.nfse_municipal import ConteudoNfseMunicipalV2In, PedidoNfseMunicipalV2In
from app.contrato_v2.pedido import REFERENCIA
from app.core.ambiente import ambiente_do_contrato_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.cota_emissao import EmissaoCota
from app.core.fiscal import hoje_em_brasilia
from app.core.transmissao import exigir_escopo_de_consulta
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.enums import StatusFatura
from app.db.models.invoice import Invoice, InvoiceEvent
from app.db.models.nfse_lote_municipal import NfseLoteMunicipal
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfse import competencia, lote_municipal, pedido_v2, servico, substituicao
from app.nfse.abrasf204.driver import TransporteSoapAbrasf
from app.nfse.abrasf204.roteamento import ErroRotaMunicipal
from app.nfse.abrasf204.simulador import MunicipioSimulado
from app.nfse.atendimento import exigir_rota, recusa_do_contrato, registro_utilizavel

router = APIRouter(prefix="/nfse-municipal", tags=["contrato-v2"])
MODELO = MUNICIPAL.modelo


class SubstituicaoV2In(ConteudoNfseMunicipalV2In):
    """A NFS-e nova e o motivo da troca; o ambiente e o município são os da nota substituída."""

    referencia: str = Field(pattern=REFERENCIA, description="a referência da NFS-e nova")
    codigo_cancelamento: Literal["1", "2", "4"] = Field(
        description=(
            "`tsCodigoCancelamentoNfse`: 1 erro na emissão, 2 serviço não prestado, 4 duplicidade. 3 e 5 são de uso "
            "restrito da prefeitura (manual ABRASF 2.04, p. 33)"
        )
    )


class _Substituta(SubstituicaoV2In):
    """O pedido da substituição como documento do contrato: o hash inclui a nota substituída."""

    ambiente: str
    substitui_nfse: str
    substitui_referencia: None = None


# ---------------------------------------------------------------------------- apoio


def transporte_do_ambiente(ambiente: str, real: TransporteSoapAbrasf) -> TransporteSoapAbrasf:
    return MunicipioSimulado() if ambiente == "simulacao" else real


async def saida(
    db: AsyncSession, registro: DocumentoV2, *, ja_existia: bool = False
) -> DocumentoNfseMunicipalV2Out:
    documento = await nfse._saida(db, registro, ja_existia=ja_existia)
    assert isinstance(documento, DocumentoNfseMunicipalV2Out)  # o modelo do registro é o daqui
    return documento


async def conferir_municipio(
    db: AsyncSession,
    tenant: Tenant,
    ambiente: str,
    conteudos: Sequence[ConteudoNfseV2In],
) -> None:
    """Configuração, rota e driver do município, antes do certificado, do número e da rede.

    A rota é a do regime que o pedido declara (`emitente.regTrib.opSimpNac`) na competência de cada documento.
    """
    municipio, fiscal = conteudos[0].documento.cLocEmi, ambiente_do_contrato_v2(ambiente)
    try:
        # A filial do pedido (ONB-071): o lote tem um prestador só (`emitente.CNPJ` conferido nele).
        config = await servico._config_do_tenant(
            db, tenant.id, fiscal, municipio, prestador_cnpj=conteudos[0].emitente.CNPJ
        )
    except servico.ErroDeEmissao as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    hoje = hoje_em_brasilia()
    lote = len(conteudos) > 1
    for posicao, conteudo in enumerate(conteudos, start=1):
        opcao = conteudo.emitente.regTrib.opSimpNac
        # No lote, a recusa diz qual documento a causou: a posição e a referência dele.
        referencia = getattr(conteudo, "referencia", None)
        no_lote = f"documento {posicao} (referência {referencia}): " if lote else ""
        onde = {"documento": posicao, "referencia": referencia} if lote else {}
        try:
            # A mesma decisão da emissão (`servico.decidir_rota_da_emissao`): o regime do pedido, conferido com o do
            # cadastro na data.
            rota = servico.decidir_rota_da_emissao(
                config,
                conteudo.documento.dCompet,
                hoje,
                declarado=pedido_v2.regime(conteudo),
                pedida=None,
            )
        except servico.ErroDeEmissao as exc:
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO,
                detalhe=f"{no_lote}{exc}",
                detalhes=[{"campo": "emitente.regTrib.opSimpNac", "recebido": opcao, **onde}],
            ) from exc
        d_compet = conteudo.documento.dCompet
        try:
            exigir_rota(config, competencia.mes(d_compet), rota.regime, municipal=True)
        except ErroDeCliente as exc:
            # A rota sai do regime que o pedido declara: a recusa diz qual campo a decidiu.
            recusa = ErroDeCliente(
                exc.codigo,
                detalhe=(
                    f"{no_lote}`emitente.regTrib.opSimpNac` {opcao} na competência "
                    f"{d_compet}: {exc}"
                ),
                retry_after=exc.retry_after,
            )
            recusa.extras = exc.extras
            raise recusa from exc
    try:
        await registro_utilizavel(db, municipio, fiscal)
    except ErroRotaMunicipal as exc:
        raise recusa_do_contrato(exc) from exc


# ---------------------------------------------------------------------------- lote, pelo documento


async def registros_do_lote(
    db: AsyncSession, tenant: Tenant, lote: NfseLoteMunicipal
) -> list[DocumentoV2]:
    """O documento de cada item, na ordem do lote."""
    chaves = {
        str(invoice_id): chave
        for invoice_id, chave in (
            await db.execute(
                select(Invoice.id, Invoice.idempotency_key).where(
                    Invoice.tenant_id == tenant.id,
                    Invoice.id.in_([item["invoice_id"] for item in lote.itens]),
                )
            )
        ).all()
    }
    return [
        await registro_obrigatorio(
            db, tenant, MODELO, str(nfse.referencia_da_fatura(chaves[item["invoice_id"]]))
        )
        for item in lote.itens
    ]


async def _recusa_gravada(db: AsyncSession, registro: DocumentoV2) -> dict[str, Any] | None:
    """A mensagem literal do município que recusou o item, da trilha da fatura."""
    fatura, _ = await nfse._fatura(db, registro)
    if fatura is None or fatura.status is not StatusFatura.REJEITADA:
        return None
    return nfse._recusa(
        await db.scalar(
            select(InvoiceEvent.resposta)
            .where(InvoiceEvent.invoice_id == fatura.id, InvoiceEvent.tipo == "rejeitada")
            .order_by(InvoiceEvent.created_at.desc())
            .limit(1)
        )
    )


async def acompanhar_lote(db: AsyncSession, tenant: Tenant, lote: NfseLoteMunicipal) -> None:
    """Cada documento segue a fatura do item, com o aviso da mudança."""
    for registro in await registros_do_lote(db, tenant, lote):
        await nfse._gravar_estado(db, tenant, registro, await _recusa_gravada(db, registro))
    await db.commit()


async def perguntar_pelo_lote(
    db: AsyncSession,
    tenant: Tenant,
    lote: NfseLoteMunicipal,
    *,
    settings: Settings,
    transporte: TransporteSoapAbrasf,
) -> NfseLoteMunicipal:
    try:
        lote = await lote_municipal.consultar(
            db, tenant, lote, transporte=transporte, settings=settings
        )
    except ErroRotaMunicipal as exc:
        raise recusa_do_contrato(exc) from exc
    await db.commit()
    await acompanhar_lote(db, tenant, lote)
    await db.refresh(lote)
    return lote


async def _lote_da_fatura(
    db: AsyncSession, tenant: Tenant, fatura: Invoice
) -> NfseLoteMunicipal | None:
    lote: NfseLoteMunicipal | None = await db.scalar(
        select(NfseLoteMunicipal).where(
            NfseLoteMunicipal.tenant_id == tenant.id,
            NfseLoteMunicipal.itens.contains([{"invoice_id": str(fatura.id)}]),
        )
    )
    return lote


# ---------------------------------------------------------------------------- emissão e consulta


@router.post(
    "/documentos",
    response_model=DocumentoNfseMunicipalV2Out,
    status_code=HTTP_201,
    summary="Emite a NFS-e municipal (ABRASF 2.04, GerarNfse): numera o RPS, assina, valida no XSD e transmite",
    responses={
        200: {"description": "Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir"},
        409: {"description": "Referência com outro corpo, ou tentativa anterior não final"},
        422: {
            "description": (
                "Campo que o RPS não comporta, MUNICIPIO_SEM_DRIVER, configuração fiscal ou certificado ausente"
            )
        },
        504: {"description": "Município sem resposta: reconsulte antes de qualquer reenvio"},
    },
)
async def emitir_nfse_municipal_v2(
    pedido: PedidoNfseMunicipalV2In,
    response: Response,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=120),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    cota: EmissaoCota = Depends(nfe_emissao.obter_cota),
    transporte: TransporteSoapAbrasf = Depends(emissoes.obter_transporte_municipal),
) -> DocumentoNfseMunicipalV2Out:
    existente = await nfse.aceitar(
        MUNICIPAL, pedido, response, idempotency_key, tenant=tenant, db=db, settings=settings
    )
    if existente is not None:
        return await saida(db, existente, ja_existia=True)
    corpo.conferir(pedido)
    dados = corpo.emissao(pedido)
    await conferir_municipio(db, tenant, pedido.ambiente, [pedido])
    await verificar_cota(cota, tenant)  # depois da recusa do município, que não gasta cota
    await nfse.registrar(MUNICIPAL, db, tenant, pedido)
    falha, recusa = await nfse.enviar(
        MUNICIPAL,
        pedido.referencia,
        emissoes.emitir_nfse(
            dados,
            nfse.chave_da_fatura(MODELO, pedido.referencia),
            tenant=tenant,
            db=db,
            settings=settings,
            transporte_municipal=transporte_do_ambiente(pedido.ambiente, transporte),
            confirmar_falha_local=False,
        ),
    )
    return await saida(
        db,
        await nfse.concluir(MUNICIPAL, db, tenant, pedido.referencia, falha=falha, recusa=recusa),
    )


@router.get(
    "/documentos/{referencia}",
    response_model=DocumentoNfseMunicipalV2Out,
    summary="Estado da NFS-e municipal com prova, sem ir à prefeitura",
)
async def consultar_nfse_municipal_v2(
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> DocumentoNfseMunicipalV2Out:
    return await saida(db, await registro_obrigatorio(db, tenant, MODELO, referencia))


@router.post(
    "/documentos/{referencia}/reconsultar",
    response_model=DocumentoNfseMunicipalV2Out,
    summary="Pergunta ao município pelo RPS e grava o veredito com prova (nunca reenvia)",
)
async def reconsultar_nfse_municipal_v2(
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte: TransporteSoapAbrasf = Depends(emissoes.obter_transporte_municipal),
) -> DocumentoNfseMunicipalV2Out:
    """Item de lote é perguntado pelo lote: o RPS que o município ainda não converteu não é "não existe".

    Na substituta autorizada com a troca a confirmar, a pergunta é pela NFS-e antiga.
    """
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    transporte = transporte_do_ambiente(registro.ambiente, transporte)
    fatura, _ = await nfse._fatura(db, registro)
    antiga = (fatura.payload or {}).get("substitui_invoice_id") if fatura is not None else None
    try:
        if fatura is not None and fatura.status is StatusFatura.PROCESSANDO:
            lote = await _lote_da_fatura(db, tenant, fatura)
            if lote is not None:
                exigir_escopo_de_consulta(tenant, ambiente=fatura.ambiente)
                await perguntar_pelo_lote(
                    db, tenant, lote, settings=settings, transporte=transporte
                )
                return await saida(db, registro)
        if (
            fatura is not None
            and antiga is not None
            and fatura.status is StatusFatura.AUTORIZADA
            and await substituicao.confirmacao_aberta(db, antiga) is not None
        ):
            exigir_escopo_de_consulta(tenant, ambiente=fatura.ambiente)
            await db.commit()
            await servico._consultar_e_concluir(
                db,
                tenant=tenant,
                invoice_id=fatura.id,
                adapter=None,
                settings=settings,
                transporte_municipal=transporte,
            )
            await db.commit()
        else:
            await nfse.reconsultar(
                MUNICIPAL,
                referencia,
                tenant=tenant,
                db=db,
                settings=settings,
                transporte_municipal=transporte,
            )
    except ErroRotaMunicipal as exc:
        raise recusa_do_contrato(exc) from exc
    if antiga is not None:
        await _acompanhar_original(db, tenant, antiga)
    return await saida(db, registro)


@router.get(
    "/documentos/{referencia}/xml",
    summary="XML da NFS-e municipal autorizada (CompNfse)",
    response_class=Response,
    responses={200: {"content": {"application/xml": {}}}, 409: {"description": "Sem prova"}},
)
async def xml_nfse_municipal_v2(
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    documento, _ = await nfse.autorizado(db, tenant, referencia, MODELO)
    return com_sha((documento.xml_autorizado or "").encode("utf-8"), "application/xml")


@router.get(
    "/documentos/{referencia}/pdf",
    summary="Recusado: o padrão ABRASF 2.04 não define a representação impressa da NFS-e",
    responses={409: {"description": "Sem XML autorizado, ou REPRESENTACAO_BLOQUEADA"}},
)
async def pdf_nfse_municipal_v2(
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    await nfse.autorizado(db, tenant, referencia, MODELO)
    raise ErroDeCliente(
        CodigoErro.REPRESENTACAO_BLOQUEADA,
        detalhe=(
            "o manual ABRASF 2.04 não define a representação impressa, e o DANFSe é só da NFS-e nacional: o espelho é o da "
            "prefeitura, com o número e o código de verificação do bloco `prova`"
        ),
        pendencia="MODELO_DE_IMPRESSAO_MUNICIPAL: leiaute oficial do espelho da NFS-e de cada prefeitura",
    )


# ---------------------------------------------------------------------------- eventos


@router.post(
    "/documentos/{referencia}/eventos",
    response_model=EventoTransporteV2Out,
    status_code=HTTP_201,
    summary="Cancela a NFS-e municipal (CancelarNfse), com prova",
    responses={
        200: {"description": "Mesma idempotência e mesmo corpo: o mesmo evento, sem reenviar"},
        409: {"description": "Idempotência com outro corpo, ou estado que não permite evento"},
        422: {"description": "Evento inexistente no modelo ou `dados` inválido"},
    },
)
async def pedir_evento_nfse_municipal_v2(
    referencia: str,
    pedido: EventoTransporteV2In,
    response: Response,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte: TransporteSoapAbrasf = Depends(emissoes.obter_transporte_municipal),
) -> EventoTransporteV2Out:
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    return await nfse.pedir_evento(
        MUNICIPAL,
        referencia,
        pedido,
        response,
        tenant=tenant,
        db=db,
        settings=settings,
        transporte_municipal=transporte_do_ambiente(registro.ambiente, transporte),
    )


@router.post(
    "/documentos/{referencia}/eventos/{idempotencia}/reconsultar",
    response_model=EventoTransporteV2Out,
    summary="Pergunta ao município se a NFS-e está cancelada e grava o veredito (nunca reenvia)",
    responses={404: {"description": "Referência ou evento inexistente para este tenant"}},
)
async def reconsultar_evento_nfse_municipal_v2(
    referencia: str,
    idempotencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte: TransporteSoapAbrasf = Depends(emissoes.obter_transporte_municipal),
) -> EventoTransporteV2Out:
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    try:
        return await nfse.reconsultar_evento(
            MUNICIPAL,
            referencia,
            idempotencia,
            tenant=tenant,
            db=db,
            settings=settings,
            transporte_municipal=transporte_do_ambiente(registro.ambiente, transporte),
        )
    except ErroRotaMunicipal as exc:
        raise recusa_do_contrato(exc) from exc


@router.get(
    "/documentos/{referencia}/eventos",
    response_model=list[EventoTransporteV2Out],
    summary="Linha do tempo de eventos com prova",
)
async def listar_eventos_nfse_municipal_v2(
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> list[EventoTransporteV2Out]:
    return await nfse.listar_eventos(db, await registro_obrigatorio(db, tenant, MODELO, referencia))


@router.get(
    "/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
    summary="XML do retorno do cancelamento, como o município o devolveu",
    response_class=Response,
    responses={200: {"content": {"application/xml": {}}}},
)
async def xml_evento_nfse_municipal_v2(
    referencia: str,
    tipo: str,
    sequencia: Sequencia,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    return await nfse.xml_do_evento(
        db, await registro_obrigatorio(db, tenant, MODELO, referencia), tipo, sequencia
    )


# ---------------------------------------------------------------------------- substituição


async def _acompanhar_original(db: AsyncSession, tenant: Tenant, invoice_id: Any) -> None:
    """A nota substituída segue a fatura dela, com o aviso da mudança. Só a que nasceu no v2 tem substituta no v2."""
    chave = await db.scalar(
        select(Invoice.idempotency_key).where(
            Invoice.tenant_id == tenant.id, Invoice.id == invoice_id
        )
    )
    referencia = str(nfse.referencia_da_fatura(chave))
    await nfse._gravar_estado(
        db, tenant, await registro_obrigatorio(db, tenant, MODELO, referencia)
    )
    await db.commit()


@router.post(
    "/documentos/{referencia}/substituicao",
    response_model=DocumentoNfseMunicipalV2Out,
    status_code=HTTP_201,
    summary="Substitui a NFS-e autorizada por outra (SubstituirNfse): cancela a antiga e gera a nova",
    responses={
        200: {
            "description": "Mesma referência e mesmo corpo: a mesma substituta, sem retransmitir"
        },
        409: {"description": "Nota não autorizada, já substituída ou com troca a confirmar"},
        504: {"description": "Município sem resposta: reconsulte a substituta"},
    },
)
async def substituir_nfse_municipal_v2(
    referencia: str,
    pedido: SubstituicaoV2In,
    response: Response,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=120),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    cota: EmissaoCota = Depends(nfe_emissao.obter_cota),
    transporte: TransporteSoapAbrasf = Depends(emissoes.obter_transporte_municipal),
) -> DocumentoNfseMunicipalV2Out:
    """A nota antiga só vira `cancelado` quando o município confirma a troca."""
    antigo = await registro_obrigatorio(db, tenant, MODELO, referencia)
    novo = _Substituta.model_validate(
        {
            **pedido.model_dump(exclude_unset=True),
            "ambiente": antigo.ambiente,
            "substitui_nfse": referencia,
        }
    )
    existente = await nfse.aceitar(
        MUNICIPAL, novo, response, idempotency_key, tenant=tenant, db=db, settings=settings
    )
    if existente is not None:
        return await saida(db, existente, ja_existia=True)
    corpo.conferir(pedido)
    dados = corpo.substituicao(pedido, pedido.codigo_cancelamento)
    original, documento = await nfse._fatura(db, antigo, travada=True)
    estado = await nfse._estado(db, antigo, original, documento)
    if estado != "autorizado" or original is None or documento is None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"a substituição pede documento autorizado; estado atual: {estado}",
        )
    municipio = str((documento.resposta_bruta or {})["codigo_ibge"])
    if pedido.documento.cLocEmi != municipio:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="a substituta sai no município da nota substituída",
            detalhes=[{"campo": "documento.cLocEmi", "esperado": municipio}],
        )
    # A mesma conferência da emissão: rota do regime declarado, conferido com o do cadastro, antes da cota e do registro.
    await conferir_municipio(db, tenant, antigo.ambiente, [pedido])
    await verificar_cota(cota, tenant)
    await nfse.registrar(MUNICIPAL, db, tenant, novo)
    original_id = original.id
    falha, recusa = await nfse.enviar(
        MUNICIPAL,
        pedido.referencia,
        nfse_municipal.substituir_municipal(
            db,
            tenant,
            original,
            documento,
            dados,
            chave=nfse.chave_da_fatura(MODELO, pedido.referencia),
            settings=settings,
            transporte=transporte_do_ambiente(antigo.ambiente, transporte),
        ),
    )
    registro = await nfse.concluir(
        MUNICIPAL, db, tenant, pedido.referencia, falha=falha, recusa=recusa
    )
    await _acompanhar_original(db, tenant, original_id)
    return await saida(db, registro)


__all__ = ["router"]
