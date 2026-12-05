"""Consulta por chave de CT-e/MDF-e e reconciliação local.

O endpoint consulta somente a URL registrada no catálogo, interpreta a resposta fiscal e
aplica a prova local com filtro de tenant/modelo/chave. Nenhum `cStat` isolado autoriza um
documento: o retorno precisa conter protocolo e o `procCTe`/`procMDFe` precisa passar no XSD.

O transporte é uma dependência injetável para que a suíte use respostas sintéticas. O caminho
real exige certificado A1 do tenant, mas esta implementação não executa chamadas externas.
"""

from __future__ import annotations

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session, tenant_atual
from app.certificates import service as certificados
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.cte import autorizacao as cte_autorizacao
from app.cte import consulta_situacao as cte_consulta
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.mdfe import autorizacao as mdfe_autorizacao
from app.mdfe import consulta_situacao as mdfe_consulta
from app.nfe.transporte import (
    ClienteSefaz,
    ErroSefazDefinitivo,
    ErroTransporte,
    TransporteHTTP,
    TransporteSOAP,
)
from app.transportes import reconciliacao

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/transportes", tags=["transporte"])

_PERFIS = {
    "cte": ("57", ServicoSefaz.CTE_CONSULTA_PROTOCOLO, cte_consulta, cte_autorizacao),
    "mdfe": ("58", ServicoSefaz.MDFE_CONSULTA_PROTOCOLO, mdfe_consulta, mdfe_autorizacao),
}


class TransporteConsultaOut(BaseModel):
    documento: Literal["cte", "mdfe"]
    chave: str = Field(min_length=44, max_length=44)
    cstat: str
    motivo: str | None = None
    autorizada: bool
    protocolo: str | None = None


async def obter_transporte_consulta(
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    conf: Annotated[Settings, Depends(get_settings)],
    documento: Annotated[Literal["cte", "mdfe"], Query(description="Documento")],
    ambiente: Annotated[Literal["1", "2"], Query(description="1 produção, 2 homologação")],
) -> TransporteSOAP:
    """Abre o transporte mTLS apenas no caminho real; testes substituem esta dependência."""
    registro = await certificados.ativo(sessao, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo para este tenant",
        )
    certificado = await certificados.abrir_para_uso(
        sessao,
        registro,
        operacao="consulta_transporte",
        ambiente=ambiente,
        settings=conf,
    )
    modulo = _PERFIS[documento][2]
    return TransporteHTTP(
        ssl_context=certificado.ssl_context(),
        soap_action=modulo.ACAO,
        soap_versao=modulo.SOAP_VERSAO,
    )


@router.get(
    "/consulta",
    response_model=TransporteConsultaOut,
    summary="Consulta por chave de CT-e ou MDF-e e reconcilia o documento",
)
async def consultar_por_chave(
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    transporte: Annotated[TransporteSOAP, Depends(obter_transporte_consulta)],
    documento: Annotated[Literal["cte", "mdfe"], Query(description="Documento")],
    chave: Annotated[str, Query(min_length=44, max_length=44, pattern=r"^\d{44}$")],
    uf: Annotated[str, Query(min_length=2, max_length=2)],
    ambiente: Annotated[Literal["1", "2"], Query(description="1 produção, 2 homologação")] = "2",
) -> TransporteConsultaOut:
    modelo, servico, modulo, autorizacao = _PERFIS[documento]
    url = await sessao.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == modelo,
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.ambiente == ambiente,
            WebserviceSefaz.servico == servico,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de consulta de {documento.upper()} para {uf.upper()} no ambiente {ambiente}",
        )

    cliente = ClienteSefaz(transporte)

    async def chamada():
        return await modulo.consultar_situacao(cliente, url=url, chave=chave, ambiente=ambiente)

    try:
        resposta = await executar(
            registro_padrao,
            chave_sefaz(uf.upper(), "consulta_situacao"),
            chamada,
            erros_transitorios=(ErroTransporte,),
        )
    except ErroSefazDefinitivo as exc:
        raise ErroDeCliente(CodigoErro.AUTORIZADOR_INACESSIVEL, detalhe=str(exc)) from exc
    except ErroTransporte as exc:
        raise ErroDeCliente(CodigoErro.AUTORIZADOR_INACESSIVEL, detalhe=str(exc)) from exc

    try:
        situacao = modulo.interpretar_retorno(resposta.elemento, chave=chave)
    except ValueError as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    try:
        resultado = await reconciliacao.aplicar_retorno(
            sessao,
            tenant_id=tenant.id,
            tipo_documento=documento,
            chave=chave,
            retorno=situacao,
            montar_proc=autorizacao.montar_proc,
            validar_proc=autorizacao.validar_proc,
        )
    except reconciliacao.DocumentoNaoEncontrado as exc:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe="a chave não pertence a documento deste tenant",
        ) from exc
    except reconciliacao.RetornoInconsistente as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    logger.info(
        "consulta de transporte reconciliada",
        extra={
            "tenant_id": str(tenant.id),
            "documento": documento,
            "chave": chave,
            "uf": uf.upper(),
            "cstat": resultado.cstat,
            "autorizada": resultado.autorizada,
        },
    )
    return TransporteConsultaOut(
        documento=documento,
        chave=chave,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        autorizada=resultado.autorizada,
        protocolo=resultado.protocolo,
    )


__all__ = ["TransporteConsultaOut", "consultar_por_chave", "obter_transporte_consulta", "router"]
