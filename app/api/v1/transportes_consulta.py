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
import uuid
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from lxml import etree
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session, tenant_atual
from app.contingencia import cte as contingencia_cte
from app.contrato_v2.simulador_transporte import URL_SIMULADOR
from app.core import auditoria
from app.core.ambiente import ambiente_fiscal
from app.core.catalogo_erros import CodigoErro, ErroDeCliente, consulta_sem_resposta
from app.core.config import Settings, get_settings
from app.core.identificadores import ChaveDeAcesso
from app.core.marca_simulada import SobreDocumento
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.transmissao import (
    RESPOSTA_SEM_PRODUCAO,
    exigir_escopo_de_consulta,
    exigir_escopo_de_emissao,
)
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
from app.nfe.trilha_da_consulta import Origem
from app.transportes import reconciliacao

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/transportes", tags=["transporte"])

_PERFIS = {
    "cte": ("57", ServicoSefaz.CTE_CONSULTA_PROTOCOLO, cte_consulta, cte_autorizacao),
    "cteos": ("67", ServicoSefaz.CTE_CONSULTA_PROTOCOLO, cte_consulta, cteos_autorizacao),
    "mdfe": ("58", ServicoSefaz.MDFE_CONSULTA_PROTOCOLO, mdfe_consulta, mdfe_autorizacao),
}


DESCRICAO_CONFIRMAR = (
    'Pede para tirar a marca "SITUAÇÃO A CONFIRMAR" que uma consulta anterior deixou no documento autorizado. Ela só sai se '
    "esta consulta responde 100 ou 150 com o protocolo gravado e não lista cancelamento nem substituição; senão a resposta "
    "traz o código da marca com `autorizada` falso. Exige o escopo `emissao`, fica na trilha de auditoria e, sem marca, é 422."
)


class TransporteConsultaOut(SobreDocumento):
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


@dataclass(frozen=True, slots=True)
class Destino:
    """Para onde vai a pergunta, decidido antes da rede (a tabela oficial é lida com a transação aberta)."""

    documento: Literal["cte", "cteos", "mdfe"]
    chave: str
    ambiente: str
    url: str
    circuito: str


async def destino(
    sessao: AsyncSession,
    *,
    documento: Literal["cte", "cteos", "mdfe"],
    chave: str,
    uf: str,
    ambiente: str,
    simulado: bool = False,
) -> Destino:
    if simulado:
        return Destino(documento, chave, ambiente, URL_SIMULADOR, "simulador:consulta_situacao")
    modelo, servico, _, _ = _PERFIS[documento]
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
    return Destino(
        documento,
        chave,
        ambiente,
        url,
        chave_sefaz(svc or uf, "consulta_situacao", ambiente=ambiente, modelo=modelo),
    )


async def perguntar(alvo: Destino, transporte: TransporteSOAP) -> etree._Element:
    """A chamada ao autorizador, sem tocar no banco; a resposta volta desenvelopada e sem interpretar."""
    modulo = _PERFIS[alvo.documento][2]
    cliente = ClienteSefaz(transporte)

    async def chamada():
        return await modulo.consultar_situacao(
            cliente, url=alvo.url, chave=alvo.chave, ambiente=alvo.ambiente
        )

    try:
        resposta = await executar(
            registro_padrao, alvo.circuito, chamada, erros_transitorios=(ErroTransporte,)
        )
    except ErroSefazDefinitivo as exc:
        # A consulta só lê: o Fault não prova nada sobre a nota, e repetir é seguro (revisão fault4, R2).
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"o autorizador recusou a consulta de {alvo.documento.upper()} (SOAP Fault); nada foi gravado",
            motivo=str(exc),
            retryable=True,
        ) from None
    except ErroTransporte as exc:
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=str(exc),
        ) from exc
    except ValueError as exc:
        # Pedido de consulta recusado pelo próprio leiaute antes de sair (ex.: chave fora do `TChDFe`).
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    return resposta.elemento


def interpretar(
    documento: Literal["cte", "cteos", "mdfe"],
    elemento: etree._Element,
    *,
    chave: str,
    ambiente: str,
) -> Any:
    """A situação lida do retorno; `ValueError` quando ele não é da consulta ou fala de outra chave ou ambiente."""
    return _PERFIS[documento][2].interpretar_retorno(elemento, chave=chave, ambiente=ambiente)


async def aplicar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    documento: Literal["cte", "cteos", "mdfe"],
    chave: str,
    ambiente: str,
    elemento: etree._Element,
    marca: tuple[str, str] | None = None,
    origem: Origem,
) -> reconciliacao.ResultadoReconciliacaoLocal:
    """Grava no documento deste tenant e do ambiente consultado o que o retorno prova (`app.transportes.reconciliacao`)."""
    autorizacao = _PERFIS[documento][3]
    return await reconciliacao.aplicar_retorno(
        sessao,
        tenant_id=tenant_id,
        tipo_documento=documento,
        chave=chave,
        ambiente=ambiente,
        retorno=interpretar(documento, elemento, chave=chave, ambiente=ambiente),
        montar_proc=autorizacao.montar_proc,
        validar_proc=autorizacao.validar_proc,
        marca=marca,
        origem=origem,
    )


async def _marca_a_confirmar(
    sessao: AsyncSession,
    tenant: Tenant,
    *,
    documento: Literal["cte", "cteos", "mdfe"],
    chave: str,
    ambiente: str,
) -> tuple[str, str]:
    exigir_escopo_de_emissao(
        tenant, detalhe="confirmar a situação do documento exige o escopo `emissao` na chave de API"
    )
    try:
        marca = await reconciliacao.marca_a_confirmar(
            sessao, tenant_id=tenant.id, tipo_documento=documento, chave=chave, ambiente=ambiente
        )
    except reconciliacao.DocumentoNaoEncontrado as exc:
        raise _nao_encontrado() from exc
    if marca is None:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="nenhuma consulta disse este documento encerrado: não há o que confirmar, e nada foi consultado",
        )
    return marca


def _nao_encontrado() -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
        detalhe="a chave não pertence a documento deste tenant no ambiente consultado",
    )


@router.get(
    "/consulta",
    response_model=TransporteConsultaOut,
    summary="Consulta por chave de CT-e, CT-e OS ou MDF-e e reconcilia o documento",
    responses=RESPOSTA_SEM_PRODUCAO,
)
async def consultar_por_chave(
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    transporte: Annotated[TransporteSOAP, Depends(obter_transporte_consulta)],
    documento: Annotated[Literal["cte", "cteos", "mdfe"], Query(description="Documento")],
    chave: Annotated[ChaveDeAcesso, Query()],
    uf: Annotated[str, Query(min_length=2, max_length=2)],
    ambiente: Annotated[Literal["1", "2"], Query(description="1 produção, 2 homologação")] = "2",
    confirmar: Annotated[bool, Query(description=DESCRICAO_CONFIRMAR)] = False,
) -> TransporteConsultaOut:
    """A consulta que lista o cancelamento registrado (110111) ou, no CT-e e no CT-e OS, a marcação de substituição (240140)
    grava a prova: o documento passa a cancelado ou substituído. O 101, 102, 151 ou 155 sem o evento não muda o estado: o PDF
    passa a sair com "SITUAÇÃO A CONFIRMAR", e o 100 de outra consulta não tira a marca. Para o documento válido marcado
    por engano, `confirmar=true`."""
    exigir_escopo_de_consulta(tenant, ambiente=ambiente_fiscal(ambiente))
    marca = None
    if confirmar:
        marca = await _marca_a_confirmar(
            sessao, tenant, documento=documento, chave=chave, ambiente=ambiente
        )
    alvo = await destino(sessao, documento=documento, chave=chave, uf=uf, ambiente=ambiente)
    elemento = await perguntar(alvo, transporte)
    try:
        resultado = await aplicar(
            sessao,
            tenant_id=tenant.id,
            documento=documento,
            chave=chave,
            ambiente=ambiente,
            elemento=elemento,
            marca=marca,
            origem=Origem(
                tenant.api_key_prefix,
                "transportes.confirmar" if confirmar else "transportes.consulta",
            ),
        )
    except reconciliacao.DocumentoNaoEncontrado as exc:
        raise _nao_encontrado() from exc
    except (ValueError, reconciliacao.RetornoInconsistente) as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    if confirmar:
        await auditoria.registrar(
            sessao,
            acao="transportes.confirmar",
            recurso_tipo="fiscal_document",
            ator=tenant.api_key_prefix,
            tenant_id=tenant.id,
            recurso_id=chave,
            resultado=resultado.desfecho_da_confirmacao,
            detalhe={"chave": chave, "cstat": resultado.cstat, "modelo": documento},
        )
        await sessao.commit()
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


__all__ = [
    "Destino",
    "TransporteConsultaOut",
    "aplicar",
    "consultar_por_chave",
    "destino",
    "interpretar",
    "obter_transporte_consulta",
    "perguntar",
    "router",
]
