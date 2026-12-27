"""`/v2/nfse-municipal/lotes` — lote de RPS ABRASF 2.04 no contrato v2 (ONB-132).

O lote é o da v1 (`app.nfse.lote_municipal`): até 50 RPS, e um único erro recusa o lote inteiro (manual 2.04, 5.2). Cada
item é um documento de `/v2/nfse-municipal/documentos`, com a referência, o estado e os avisos dele. Um desfecho sem
resposta é o estado do lote (`situacao_incerta`), e nunca um reenvio.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1 import emissoes, nfe_emissao, nfse_lotes_rps
from app.api.v2 import nfse
from app.api.v2.documentos import (
    HTTP_200,
    HTTP_201,
    exigir_ambiente,
    registro_da_emissao,
    verificar_cota,
)
from app.api.v2.nfse import MUNICIPAL, DocumentoNfseMunicipalV2Out
from app.api.v2.nfse_municipal import (
    MODELO,
    acompanhar_lote,
    conferir_municipio,
    perguntar_pelo_lote,
    registros_do_lote,
    saida,
    transporte_do_ambiente,
)
from app.api.v2.transportes import conferir_hash
from app.contrato_v2 import nfse_municipal as corpo
from app.contrato_v2.nfse_municipal import ConteudoNfseMunicipalV2In, ItemRpsMunicipalIn
from app.contrato_v2.pedido import REFERENCIA
from app.contrato_v2.tipos import Estrito
from app.core.ambiente import ambiente_do_contrato_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.cota_emissao import EmissaoCota
from app.core.idempotencia import travar
from app.core.transmissao import exigir_escopo_de_consulta, exigir_escopo_de_transmissao
from app.db.models.nfse_lote_municipal import NfseLoteMunicipal, StatusLoteMunicipal
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfse.abrasf204.driver import TransporteSoapAbrasf
from app.nfse.schemas import LIMITE_RPS_POR_LOTE, LoteRpsIn

router = APIRouter(prefix="/nfse-municipal/lotes", tags=["contrato-v2"])

EstadoDoLote = Literal["processando", "processado", "rejeitado", "situacao_incerta"]
ESTADO_DO_LOTE: dict[StatusLoteMunicipal, EstadoDoLote] = {
    StatusLoteMunicipal.ENVIANDO: "processando",
    StatusLoteMunicipal.ENVIADO: "processando",
    StatusLoteMunicipal.PROCESSADO: "processado",
    StatusLoteMunicipal.REJEITADO: "rejeitado",
    StatusLoteMunicipal.AMBIGUO: "situacao_incerta",
}


class ItemDoLoteV2In(ConteudoNfseMunicipalV2In):
    referencia: str = Field(pattern=REFERENCIA)


class LoteNfseV2In(Estrito):
    referencia: str = Field(pattern=REFERENCIA, description="a chave de idempotência do lote")
    ambiente: Literal["simulacao", "homologacao", "producao"]
    sincrono: bool = Field(
        default=False,
        description=(
            "`RecepcionarLoteRpsSincrono`: as notas voltam na própria chamada. Sem ele, o município devolve um protocolo "
            "e as notas saem em `reconsultar`"
        ),
    )
    documentos: list[ItemDoLoteV2In] = Field(min_length=1, max_length=LIMITE_RPS_POR_LOTE)


class _ItemRegistrado(ItemDoLoteV2In):
    """O item como documento do contrato: o hash é o do item com o ambiente do lote."""

    ambiente: str
    substitui_referencia: None = None


class _LoteMunicipalIn(LoteRpsIn):
    """O lote da v1 com o conteúdo de cada item e o hash do pedido v2, que vão no `payload` dele."""

    itens: list[ItemRpsMunicipalIn]  # type: ignore[assignment]
    hash_pedido: str


class LoteNfseV2Out(BaseModel):
    referencia: str
    estado: EstadoDoLote
    ja_existia: bool = False
    ambiente: str
    municipio: str
    numero_lote: int
    protocolo: str | None = None
    situacao_municipio: str | None = Field(
        default=None,
        description="`tsSituacaoLoteRps`: 1 não recebido, 2 não processado, 3 com erro, 4 com sucesso",
    )
    mensagem: str | None = None
    documentos: list[DocumentoNfseMunicipalV2Out]


def _chave(referencia: str) -> str:
    return f"v2:{MODELO}:lote:{referencia}"


async def _buscar(db: AsyncSession, tenant: Tenant, referencia: str) -> NfseLoteMunicipal | None:
    lote: NfseLoteMunicipal | None = await db.scalar(
        select(NfseLoteMunicipal)
        .where(
            NfseLoteMunicipal.tenant_id == tenant.id,
            NfseLoteMunicipal.idempotency_key == _chave(referencia),
        )
        .execution_options(populate_existing=True)
    )
    return lote


async def _obrigatorio(db: AsyncSession, tenant: Tenant, referencia: str) -> NfseLoteMunicipal:
    lote = await _buscar(db, tenant, referencia)
    if lote is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"o lote {referencia} não existe para este tenant",
        )
    return lote


async def _saida(
    db: AsyncSession, tenant: Tenant, lote: NfseLoteMunicipal, *, ja_existia: bool = False
) -> LoteNfseV2Out:
    registros = await registros_do_lote(db, tenant, lote)
    return LoteNfseV2Out(
        referencia=lote.idempotency_key.removeprefix(_chave("")),
        estado=ESTADO_DO_LOTE[lote.status],
        ja_existia=ja_existia,
        ambiente=registros[0].ambiente,
        municipio=lote.codigo_ibge,
        numero_lote=lote.numero_lote,
        protocolo=lote.protocolo,
        situacao_municipio=lote.situacao_municipio,
        mensagem=lote.mensagem,
        documentos=[await saida(db, registro) for registro in registros],
    )


def _conferir(pedido: LoteNfseV2In) -> None:
    """Um município e um prestador por lote, referências distintas e cada item no que o RPS comporta."""
    primeiro = pedido.documentos[0]
    problemas: list[dict[str, Any]] = []
    if len({item.referencia for item in pedido.documentos}) != len(pedido.documentos):
        problemas.append({"campo": "documentos", "motivo": "referência repetida no lote"})
    for indice, item in enumerate(pedido.documentos):
        caminho = f"documentos.{indice}"
        if item.documento.cLocEmi != primeiro.documento.cLocEmi:
            problemas.append(
                {"campo": f"{caminho}.documento.cLocEmi", "motivo": "um município por lote"}
            )
        if (item.emitente.CNPJ, item.emitente.IM) != (primeiro.emitente.CNPJ, primeiro.emitente.IM):
            problemas.append({"campo": f"{caminho}.emitente", "motivo": "um prestador por lote"})
        problemas += [
            {"campo": f"{caminho}.{campo}", "motivo": motivo}
            for campo, motivo in corpo.recusas(item)
        ]
    if pedido.ambiente == "simulacao" and not pedido.sincrono:
        problemas.append(
            {
                "campo": "sincrono",
                "motivo": "a simulação não guarda o lote para a consulta: use `sincrono`",
            }
        )
    if problemas:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="o lote é tudo-ou-nada, e há itens que não podem sair: nada foi enviado",
            detalhes=problemas,
        )


@router.post(
    "",
    response_model=LoteNfseV2Out,
    status_code=HTTP_201,
    summary="Envia um lote de RPS (RecepcionarLoteRps); cada item é um documento com a referência dele",
    responses={
        200: {"description": "Mesma referência e mesmo corpo: o mesmo lote, sem retransmitir"},
        409: {"description": "Referência do lote com outro corpo, ou item com referência já usada"},
        422: {"description": "Item que não pode sair: o lote inteiro é recusado, sem enviar nada"},
    },
)
async def enviar_lote_nfse_v2(
    pedido: LoteNfseV2In,
    response: Response,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=120),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    cota: EmissaoCota = Depends(nfe_emissao.obter_cota),
    transporte: TransporteSoapAbrasf = Depends(emissoes.obter_transporte_municipal),
) -> LoteNfseV2Out:
    if idempotency_key != pedido.referencia:
        raise ErroDeCliente(CodigoErro.IDEMPOTENCIA_CABECALHO_DIVERGENTE)
    exigir_ambiente(pedido.ambiente, settings, tenant, MODELO)
    exigir_escopo_de_transmissao(tenant)
    hash_pedido = nfse.hash_do_pedido(pedido)
    await travar(db, tenant.id, _chave(pedido.referencia))
    existente = await _buscar(db, tenant, pedido.referencia)
    if existente is not None:
        conferir_hash(existente.payload["hash_pedido"], hash_pedido)
        response.status_code = HTTP_200
        return await _saida(db, tenant, existente, ja_existia=True)
    _conferir(pedido)
    # Em ordem, para dois lotes com as mesmas referências não se travarem um ao outro.
    for referencia in sorted(item.referencia for item in pedido.documentos):
        await travar(db, tenant.id, f"v2:{MODELO}:{referencia}")
        if await registro_da_emissao(db, tenant, MODELO, referencia) is not None:
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_CONFLITO,
                detalhe=f"a referência {referencia} já é de outro documento",
            )
    documentos = [item.documento for item in pedido.documentos]
    dados = _LoteMunicipalIn(
        ambiente=ambiente_do_contrato_v2(pedido.ambiente),
        municipio_ibge=documentos[0].cLocEmi,
        itens=[corpo.item_do_lote(item) for item in pedido.documentos],
        sincrono=pedido.sincrono,
        hash_pedido=hash_pedido,
    )
    await conferir_municipio(db, tenant, pedido.ambiente, list(pedido.documentos))
    for _ in documentos:  # depois da recusa do município, que não gasta cota
        await verificar_cota(cota, tenant)
    for item in pedido.documentos:
        await nfse.registrar(
            MUNICIPAL,
            db,
            tenant,
            _ItemRegistrado(**item.model_dump(exclude_unset=True), ambiente=pedido.ambiente),
        )
    falha, _ = await nfse.enviar(
        MUNICIPAL,
        pedido.referencia,
        nfse_lotes_rps.transmitir(
            db,
            tenant,
            dados,
            chave=_chave(pedido.referencia),
            settings=settings,
            transporte=transporte_do_ambiente(pedido.ambiente, transporte),
            chaves=[nfse.chave_da_fatura(MODELO, item.referencia) for item in pedido.documentos],
        ),
    )
    if falha is not None:
        await db.rollback()
        await db.refresh(tenant)
    lote = await _buscar(db, tenant, pedido.referencia)
    if lote is None:
        assert falha is not None
        raise nfse.recusa_local(falha) from falha
    await acompanhar_lote(db, tenant, lote)
    if falha is not None:
        # O A1 não abriu para a conexão: nada saiu, e os documentos ficaram em `erro_envio`.
        raise falha
    await db.refresh(lote)
    return await _saida(db, tenant, lote)


@router.get(
    "/{referencia}",
    response_model=LoteNfseV2Out,
    summary="Situação do lote e de cada documento, sem ir à prefeitura",
)
async def consultar_lote_nfse_v2(
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> LoteNfseV2Out:
    return await _saida(db, tenant, await _obrigatorio(db, tenant, referencia))


@router.post(
    "/{referencia}/reconsultar",
    response_model=LoteNfseV2Out,
    summary="Pergunta ao município pelo lote (ConsultarLoteRps) e grava o desfecho de cada documento",
)
async def reconsultar_lote_nfse_v2(
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte: TransporteSoapAbrasf = Depends(emissoes.obter_transporte_municipal),
) -> LoteNfseV2Out:
    lote = await _obrigatorio(db, tenant, referencia)
    exigir_escopo_de_consulta(tenant, ambiente=lote.ambiente)
    registros = await registros_do_lote(db, tenant, lote)
    lote = await perguntar_pelo_lote(
        db,
        tenant,
        lote,
        settings=settings,
        transporte=transporte_do_ambiente(registros[0].ambiente, transporte),
    )
    return await _saida(db, tenant, lote)


__all__ = ["router"]
