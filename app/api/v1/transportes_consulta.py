"""Consulta por chave de CT-e, CT-e OS e MDF-e e reconciliação local.

O endpoint consulta somente a URL registrada no catálogo, interpreta a resposta fiscal e
aplica a prova local com filtro de tenant/modelo/chave. Nenhum `cStat` isolado autoriza um
documento: o retorno precisa conter protocolo e o `procCTe`/`cteOSProc`/`procMDFe` precisa passar no XSD.

O CT-e OS (modelo 67) usa o mesmo serviço do CT-e 57 (`CTeConsultaV4`, "CT-e e CT-e OS" no registro de
serviços) e o mesmo `consSitCTe`; muda o endpoint da tabela (`modelo='67'`), o tipo do documento gravado
(`cteos`, então um CT-e 57 de mesma chave não é tocado) e a prova montada (`cteOSProc`, `procCTeOS_v4.00.xsd`).

Falha de transporte (queda, timeout, corpo sem `Body`) é 504 `AUTORIZADOR_INACESSIVEL`, retentável. SOAP Fault
(`ErroSefazDefinitivo`) é o autorizador respondendo e recusando o pedido: 502 `AUTORIZADOR_RECUSOU`, não
retentável, com o que ele devolveu em `motivo`. Vale igual para os três documentos.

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
from app.contingencia import cte as contingencia_cte
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.identificadores import ChaveDeAcesso
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.cte import autorizacao as cte_autorizacao
from app.cte import consulta_situacao as cte_consulta
from app.cteos import autorizacao as cteos_autorizacao
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.mdfe import autorizacao as mdfe_autorizacao
from app.mdfe import consulta_situacao as mdfe_consulta
from app.nfe.transporte import (
    ClienteSefaz,
    ErroSefazDefinitivo,
    ErroTransporte,
    TransporteSOAP,
)
from app.nfe.transporte_tenant import TransporteDoTenant
from app.transportes import reconciliacao

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/transportes", tags=["transporte"])

_PERFIS = {
    "cte": ("57", ServicoSefaz.CTE_CONSULTA_PROTOCOLO, cte_consulta, cte_autorizacao),
    "cteos": ("67", ServicoSefaz.CTE_CONSULTA_PROTOCOLO, cte_consulta, cteos_autorizacao),
    "mdfe": ("58", ServicoSefaz.MDFE_CONSULTA_PROTOCOLO, mdfe_consulta, mdfe_autorizacao),
}


class TransporteConsultaOut(BaseModel):
    documento: Literal["cte", "cteos", "mdfe"]
    chave: str = Field(min_length=44, max_length=44)
    cstat: str
    motivo: str | None = None
    autorizada: bool
    protocolo: str | None = None


async def obter_transporte_consulta(
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    conf: Annotated[Settings, Depends(get_settings)],
    documento: Annotated[Literal["cte", "cteos", "mdfe"], Query(description="Documento")],
    ambiente: Annotated[Literal["1", "2"], Query(description="1 produção, 2 homologação")],
) -> TransporteSOAP:
    """Transporte mTLS do tenant, aberto só na chamada de rede; testes substituem esta dependência.

    O certificado passa pelo ponto único (`TransporteDoTenant`); a action do serviço de consulta fica como
    padrão do transporte e é reaplicada por chamada pelo módulo do documento.
    """
    modulo = _PERFIS[documento][2]
    return TransporteDoTenant(
        sessao,
        tenant.id,
        operacao="consulta_transporte",
        ambiente=ambiente,
        settings=conf,
        soap_action=modulo.SERVICO.acao,
        soap_versao=modulo.SERVICO.soap_versao,
    )


@router.get(
    "/consulta",
    response_model=TransporteConsultaOut,
    summary="Consulta por chave de CT-e, CT-e OS ou MDF-e e reconcilia o documento",
)
async def consultar_por_chave(
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    transporte: Annotated[TransporteSOAP, Depends(obter_transporte_consulta)],
    documento: Annotated[Literal["cte", "cteos", "mdfe"], Query(description="Documento")],
    chave: Annotated[ChaveDeAcesso, Query()],
    uf: Annotated[str, Query(min_length=2, max_length=2)],
    ambiente: Annotated[Literal["1", "2"], Query(description="1 produção, 2 homologação")] = "2",
) -> TransporteConsultaOut:
    modelo, servico, modulo, autorizacao = _PERFIS[documento]
    # Documento da SVC é consultado na SVC: o autorizador normal pode estar fora do ar ou ainda não o conhecer.
    svc = contingencia_cte.svc_da_chave(chave)
    url = (
        await contingencia_cte.url_da_svc(
            sessao, svc=svc, modelo=modelo, ambiente=ambiente, servico=servico
        )
        if svc
        else await sessao.scalar(
            select(WebserviceSefaz.url).where(
                WebserviceSefaz.modelo == modelo,
                WebserviceSefaz.uf == uf.upper(),
                WebserviceSefaz.ambiente == ambiente,
                WebserviceSefaz.servico == servico,
            )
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
            chave_sefaz(svc or uf.upper(), "consulta_situacao"),
            chamada,
            erros_transitorios=(ErroTransporte,),
        )
    except ErroSefazDefinitivo as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"o autorizador recusou a consulta de {documento.upper()} ({exc}); nada foi gravado",
            motivo=str(exc),
        ) from exc
    except ErroTransporte as exc:
        raise ErroDeCliente(CodigoErro.AUTORIZADOR_INACESSIVEL, detalhe=str(exc)) from exc
    except ValueError as exc:
        # Pedido de consulta recusado pelo próprio leiaute antes de sair (ex.: chave fora do `TChDFe`).
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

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
