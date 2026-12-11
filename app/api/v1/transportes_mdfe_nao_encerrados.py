"""Consulta de MDF-e não encerrados (`MDFeConsNaoEnc`, MOC MDF-e 3.00b §4.4) por rota.

O que a rota decide, e por quê:

- **quem é consultado é o titular do certificado ativo do tenant**: o MOC (§4.4.3) permite o acesso "apenas pelo
  CNPJ / CPF do emitente do MDFe", e a regra H04 (rejeição 213) recusa CNPJ-base diferente do certificado. O
  `cnpj` da query é opcional (outro estabelecimento da mesma empresa) e, com base diferente, a recusa é aqui,
  sem chamar o autorizador;
- **a URL é a do catálogo** (`webservices_sefaz`, modelo 58, serviço `MDFeConsNaoEnc`), carregado da página
  oficial da SVRS; sem linha, 501 com o que falta;
- **o transporte é o mTLS do certificado do tenant**, com a SOAPAction do serviço; os testes trocam a fábrica;
- **rejeição do autorizador não é erro HTTP**: volta 200 com `situacao = rejeitado`, `cStat` e motivo, como a
  consulta de status. Timeout, SOAP Fault e resposta ilegível são 504.

Só leitura: nada é gravado no banco.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session, tenant_atual
from app.certificates import service as certificados
from app.certificates.cofre import CertificadoA1
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.config import Settings, get_settings
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.mdfe import consulta_nao_encerrados as nao_encerrados
from app.nfe.transporte import (
    ClienteSefaz,
    ErroSefazDefinitivo,
    ErroTransporte,
    TransporteHTTP,
    TransporteSOAP,
)

router = APIRouter(prefix="/transportes", tags=["transporte"])

MODELO_MDFE = "58"
#: Padrão de `TCnpj` em `tiposGeralMDFe_v3.00.xsd` (12 posições alfanuméricas + 2 dígitos).
PADRAO_CNPJ = r"^[A-Z0-9]{12}[0-9]{2}$"

FabricaTransporte = Callable[[CertificadoA1, str], TransporteSOAP]


def obter_fabrica_transporte() -> FabricaTransporte:
    """Transporte mTLS com o certificado do tenant e a SOAPAction do serviço. Testes sobrescrevem."""

    def fabricar(certificado: CertificadoA1, acao: str) -> TransporteSOAP:
        return TransporteHTTP(
            ssl_context=certificado.ssl_context(),
            soap_action=acao,
            soap_versao="1.2",
        )

    return fabricar


async def certificado_e_interessado(
    sessao: AsyncSession,
    tenant: Tenant,
    conf: Settings,
    *,
    cnpj: str | None,
    operacao: str,
    ambiente: str,
) -> tuple[CertificadoA1, str]:
    """Abre o A1 ativo do tenant e decide o CNPJ consultado (o do certificado ou outro de mesma base)."""
    registro = await certificados.ativo(sessao, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="a consulta ao autorizador do MDF-e exige certificado A1 ativo (mTLS)",
        )
    certificado = await certificados.abrir_para_uso(
        sessao, registro, operacao=operacao, ambiente=ambiente, settings=conf
    )
    do_certificado = re.sub(r"[^0-9A-Z]", "", (certificado.cnpj or "").upper())
    if not do_certificado:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="certificado sem CNPJ no titular: não há emitente/interessado para consultar",
        )
    interessado = cnpj or do_certificado
    if interessado[:8] != do_certificado[:8]:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE,
            detalhe=(
                f"o CNPJ consultado ({interessado}) não tem a base do certificado ativo ({do_certificado}); "
                "o autorizador recusaria com 213 (MDF-e) ou 491 (distribuição DF-e)"
            ),
        )
    return certificado, interessado


async def url_do_servico(
    sessao: AsyncSession, *, uf: str, ambiente: str, servico: ServicoSefaz
) -> str:
    url = await sessao.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == MODELO_MDFE,
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.ambiente == ambiente,
            WebserviceSefaz.servico == servico,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=(
                f"sem endpoint de {servico.value} para {uf.upper()} no ambiente {ambiente}: importe "
                "data/endpoints_mdfe_oficial.json com scripts.importar_catalogo"
            ),
        )
    return url


class MDFeNaoEncerradoOut(BaseModel):
    chave: str
    protocolo: str


class NaoEncerradosOut(BaseModel):
    cnpj: str
    ambiente: str
    cstat: str
    motivo: str | None = None
    uf_atendimento: str | None = Field(
        default=None, description="cUF que atendeu à solicitação (ER07)"
    )
    situacao: Literal["localizados", "nenhum", "rejeitado"] = Field(
        description="111 = localizados (com a relação), 112 = nenhum, outro cStat = rejeição"
    )
    nao_encerrados: list[MDFeNaoEncerradoOut]


@router.get(
    "/mdfe/nao-encerrados",
    response_model=NaoEncerradosOut,
    summary="Consulta os MDF-e não encerrados do emitente no autorizador (MDFeConsNaoEnc)",
)
async def consultar_nao_encerrados(
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    conf: Annotated[Settings, Depends(get_settings)],
    fabrica: Annotated[FabricaTransporte, Depends(obter_fabrica_transporte)],
    uf: Annotated[str, Query(min_length=2, max_length=2, description="UF do emitente")],
    ambiente: Annotated[Literal["1", "2"], Query(description="1 produção, 2 homologação")] = "2",
    cnpj: Annotated[
        str | None,
        Query(pattern=PADRAO_CNPJ, description="omitido, vale o CNPJ do certificado ativo"),
    ] = None,
) -> NaoEncerradosOut:
    url = await url_do_servico(
        sessao, uf=uf, ambiente=ambiente, servico=ServicoSefaz.MDFE_CONS_NAO_ENC
    )
    certificado, interessado = await certificado_e_interessado(
        sessao, tenant, conf, cnpj=cnpj, operacao="mdfe_nao_encerrados", ambiente=ambiente
    )
    cliente = ClienteSefaz(fabrica(certificado, nao_encerrados.ACAO))

    async def chamada():
        return await nao_encerrados.consultar(cliente, url=url, cnpj=interessado, ambiente=ambiente)

    try:
        resposta = await executar(
            registro_padrao,
            chave_sefaz(uf.upper(), "mdfe-nao-encerrados"),
            chamada,
            erros_transitorios=(ErroTransporte,),
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para o autorizador; tente em {exc.retry_after_s:.0f}s",
        ) from exc
    except (ErroTransporte, ErroSefazDefinitivo) as exc:
        raise ErroDeCliente(CodigoErro.AUTORIZADOR_INACESSIVEL, detalhe=str(exc)) from exc

    try:
        resultado = nao_encerrados.interpretar_retorno(resposta.elemento)
    except nao_encerrados.ErroConsultaNaoEncerrados as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"resposta do autorizador ilegível: {exc}",
        ) from exc
    # A sessão só carregou o registro de uso do certificado; sem commit ele se perderia.
    await sessao.commit()
    return NaoEncerradosOut(
        cnpj=interessado,
        ambiente=ambiente,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        uf_atendimento=resultado.uf,
        situacao=resultado.situacao,
        nao_encerrados=[
            MDFeNaoEncerradoOut(chave=item.chave, protocolo=item.protocolo)
            for item in resultado.manifestos
        ],
    )


__all__ = [
    "NaoEncerradosOut",
    "certificado_e_interessado",
    "consultar_nao_encerrados",
    "obter_fabrica_transporte",
    "router",
    "url_do_servico",
]
