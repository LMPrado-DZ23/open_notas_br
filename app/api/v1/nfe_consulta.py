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
from app.nfe import acoes, reconciliacao
from app.nfe.consulta import SituacaoNFe, interpretar_retorno, montar_consSitNFe, validar_pedido
from app.nfe.retentativa import RetentativasEsgotadas, com_retentativa
from app.nfe.transporte import ClienteSefaz, ErroTransporte, TransporteSOAP
from app.nfe.validacao import ErroValidacaoNFe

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


async def _url_consulta(
    db: AsyncSession,
    *,
    uf: str,
    ambiente: AmbienteFiscal,
    modelo: str = MODELO_NFE,
) -> str:
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == modelo,
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.ambiente == ("1" if ambiente == AmbienteFiscal.PRODUCAO else "2"),
            WebserviceSefaz.servico == ServicoSefaz.NFE_CONSULTA_PROTOCOLO,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de consulta do modelo {modelo} para {uf.upper()} no ambiente {ambiente}",
        )
    return url


def _validar_chave(chave: str, *, modelo: str | None = None, rotulo: str = "NF-e") -> str:
    if len(chave) != CHAVE_TAMANHO or not chave.isdigit():
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"chave de acesso deve ter {CHAVE_TAMANHO} dígitos",
        )
    if modelo is not None and chave[20:22] != modelo:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"chave de acesso não é {rotulo} modelo {modelo}",
        )
    return chave


def _validar_resposta(chave: str, bruto: bytes) -> SituacaoNFe:
    try:
        situacao = interpretar_retorno(bruto)
    except ErroValidacaoNFe as exc:
        # Resposta fora do leiaute (raiz errada, DOCTYPE, mal formada) é falha do autorizador ou de
        # transporte corrompido: erro mapeado e retentável, como na consulta de recibo — nunca 500.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"resposta do autorizador fora do leiaute: {exc}",
        ) from exc
    if situacao.chave != chave:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="o autorizador devolveu situação para outra chave",
        )
    return situacao


async def _protegido(*, uf_circuito: str, chamada, transporte: TransporteSOAP) -> bytes:
    """Executa a chamada sob circuito + retentativa (consulta é idempotente) e devolve o XML fiscal."""
    try:
        resposta = await executar(
            registro_padrao,
            chave_sefaz(uf_circuito, "consulta"),
            lambda: com_retentativa(chamada),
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
    pedido = montar_consSitNFe(chave=chave, ambiente="2")
    validar_pedido(pedido)
    bruto = await _protegido(
        uf_circuito=uf,
        transporte=transporte,
        chamada=lambda: ClienteSefaz(transporte).chamar(
            url=url,
            xml_fiscal=pedido,
            soap_action=acoes.ACAO_CONSULTA_PROTOCOLO,
            soap_versao=acoes.SOAP_VERSAO,
        ),
    )
    situacao = _validar_resposta(chave, bruto)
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
            modelo_esperado=MODELO_NFE,
        )
    except reconciliacao.DocumentoNaoEncontrado as exc:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe="a chave não pertence a documento deste tenant",
        ) from exc
    except ValueError as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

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


__all__ = [
    "ReconciliacaoOut",
    "SituacaoOut",
    "_protegido",
    "_url_consulta",
    "_validar_chave",
    "_validar_resposta",
    "router",
]
