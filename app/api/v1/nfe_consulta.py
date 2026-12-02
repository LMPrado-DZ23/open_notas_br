"""Consulta de situação e reconciliação de `SEM_CONF` — a rota que evita reenvio às cegas.

Dois caminhos:

- `POST /v1/nfe/{chave}/reconciliar`: consulta a chave, grava o protocolo e o `procNFe` se a SEFAZ disser que
  está autorizada, marca `NAO_CONSTA` quando a chave não existe, e deixa o resto como veio. É o que resolve o
  documento que ficou `SEM_CONF` por timeout.
- `GET /v1/nfe/{chave}/situacao`: só consulta e devolve o que a SEFAZ respondeu, sem alterar nada.

A consulta é **idempotente**, então usa retentativa e circuito. Autorização continua sem retry.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_emissao import _exigir_escopo_de_transmissao, obter_transporte
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.metrics import registro as metricas
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.db.models.enums import AmbienteFiscal
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import get_session
from app.nfe import reconciliacao
from app.nfe.consulta import interpretar_retorno, montar_consSitNFe, validar_pedido
from app.nfe.retentativa import RetentativasEsgotadas, com_retentativa
from app.nfe.transporte import ClienteSefaz, ErroTransporte, TransporteSOAP

router = APIRouter(prefix="/nfe", tags=["nfe"])

MODELO_NFE = "55"
CHAVE_TAMANHO = 44


class SituacaoOut(BaseModel):
    chave: str = Field(min_length=44, max_length=44)
    cstat: str
    motivo: str | None = None
    autorizada: bool = False
    protocolo: str | None = None


class ReconciliacaoOut(SituacaoOut):
    xml_autorizado: str | None = Field(
        default=None, description="procNFe montado a partir do XML assinado + protNFe da consulta"
    )
    documento_autorizado: bool = Field(
        default=False, description="true só quando havia protocolo e o documento foi atualizado"
    )


async def _url_consulta(db: AsyncSession, *, uf: str, ambiente: AmbienteFiscal) -> str:
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == MODELO_NFE,
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.ambiente == ("1" if ambiente == AmbienteFiscal.PRODUCAO else "2"),
            WebserviceSefaz.servico == ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de consulta de NF-e para {uf.upper()} no ambiente {ambiente}",
        )
    return url


def _validar_chave(chave: str) -> str:
    if len(chave) != CHAVE_TAMANHO or not chave.isdigit():
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"chave de acesso deve ter {CHAVE_TAMANHO} dígitos",
        )
    return chave


async def _consultar(
    *,
    chave: str,
    uf: str,
    url: str,
    ambiente: str,
    transporte: TransporteSOAP,
    uf_circuito: str,
) -> bytes:
    """Chamada protegida por circuito + retentativa (consulta é idempotente)."""
    pedido = montar_consSitNFe(chave=chave, ambiente=ambiente)
    validar_pedido(pedido)

    try:
        resposta = await executar(
            registro_padrao,
            chave_sefaz(uf_circuito, "consulta"),
            lambda: com_retentativa(
                lambda: ClienteSefaz(transporte).chamar(url=url, xml_fiscal=pedido)
            ),
            erros_transitorios=(ErroTransporte, RetentativasEsgotadas),
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {uf_circuito.upper()}; tente em {exc.retry_after_s:.0f}s",
        ) from exc
    except (ErroTransporte, RetentativasEsgotadas) as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=str(exc) or "o autorizador não respondeu",
        ) from exc
    return resposta.xml_fiscal


@router.get(
    "/{chave}/situacao",
    response_model=SituacaoOut,
    summary="Consulta a situação da NF-e na SEFAZ (não altera nada)",
)
async def situacao_nfe(
    chave: str,
    uf: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> SituacaoOut:
    chave = _validar_chave(chave)
    url = await _url_consulta(db, uf=uf, ambiente=AmbienteFiscal.HOMOLOGACAO)
    bruto = await _consultar(
        chave=chave, uf=uf, url=url, ambiente="2", transporte=transporte, uf_circuito=uf
    )
    situacao = interpretar_retorno(bruto)
    return SituacaoOut(
        chave=chave,
        cstat=situacao.cstat,
        motivo=situacao.motivo,
        autorizada=situacao.autorizada,
        protocolo=situacao.protocolo,
    )


@router.post(
    "/{chave}/reconciliar",
    response_model=ReconciliacaoOut,
    summary="Reconcilia documento sem confirmação: consulta a chave e grava o veredito",
)
async def reconciliar_nfe(
    chave: str,
    uf: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> ReconciliacaoOut:
    _exigir_escopo_de_transmissao(tenant)
    chave = _validar_chave(chave)
    url = await _url_consulta(db, uf=uf, ambiente=AmbienteFiscal.HOMOLOGACAO)

    try:
        # Uma única chamada: quem consulta e grava é o serviço. Consultar aqui antes gastaria duas
        # requisições no autorizador para a mesma pergunta.
        resultado = await reconciliacao.reconciliar(
            db,
            tenant_id=tenant.id,
            chave=chave,
            transporte=transporte,
            url=url,
            ambiente="2",
        )
    except reconciliacao.DocumentoNaoEncontrado as exc:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe="a chave não pertence a documento deste tenant",
        ) from exc

    metricas.registrar_emissao(
        autorizador=uf.upper(),
        resultado="autorizada" if resultado.autorizada else "rejeitada",
    )
    await auditoria.registrar(
        db,
        acao="nfe.reconciliar",
        recurso_tipo="fiscal_document",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=chave,
        resultado="autorizada" if resultado.autorizada else "sem_autorizacao",
        detalhe={"chave": chave, "cstat": resultado.cstat, "uf": uf.upper()},
    )
    await db.commit()

    return ReconciliacaoOut(
        chave=chave,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        autorizada=resultado.autorizada,
        protocolo=resultado.protocolo,
        xml_autorizado=(
            resultado.xml_autorizado.decode("utf-8") if resultado.xml_autorizado else None
        ),
        documento_autorizado=resultado.autorizada,
    )


__all__ = ["ReconciliacaoOut", "SituacaoOut", "router"]
