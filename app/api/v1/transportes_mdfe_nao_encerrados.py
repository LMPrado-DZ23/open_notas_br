"""Consulta de MDF-e não encerrados (`MDFeConsNaoEnc`, MOC MDF-e 3.00b §4.4) por rota.

O que a rota decide, e por quê:

- **quem é consultado é o titular do certificado ativo do tenant**: o MOC (§4.4.3) permite o acesso "apenas pelo
  CNPJ / CPF do emitente do MDFe", e a regra H04 (rejeição 213) recusa CNPJ-base diferente do certificado. O
  `cnpj` da query é opcional (outro estabelecimento da mesma empresa) e, com base diferente, a recusa é aqui,
  sem chamar o autorizador;
- **a URL é a do catálogo** (`webservices_sefaz`, modelo 58, serviço `MDFeConsNaoEnc`), carregado da página
  oficial da SVRS; sem linha, 501 com o que falta;
- **o transporte é o do tenant** (`TransporteDoTenant`, ponto único do mTLS com o A1 do cofre), pedido por
  `obter_transporte` depois da autenticação; a `action` e a versão SOAP saem do módulo do serviço em cada
  chamada (`ClienteSefaz.chamar(servico=)`, entrada do registro `app.core.servicos_soap`). Os testes substituem a dependência;
- **rejeição do autorizador não é erro HTTP**: volta 200 com `situacao = rejeitado`, `cStat` e motivo, como a
  consulta de status. Timeout e resposta ilegível são 504; SOAP Fault é 502 `AUTORIZADOR_RECUSOU`.

Só leitura: nada do autorizador é gravado; o uso do certificado fica registrado.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session, tenant_atual, tenant_autenticado
from app.certificates import service as certificados
from app.contrato_v2.simulador_transporte import URL_SIMULADOR
from app.core.ambiente import ambiente_fiscal
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.erro_seguro import cnpj_recebido
from app.core.identificadores import Cnpj, cnpj_do_leiaute_numerico
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.transmissao import MODELO_MDFE as SLUG_MDFE
from app.core.transmissao import RESPOSTA_SEM_PRODUCAO, exigir_producao_habilitada
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.mdfe import consulta_nao_encerrados as nao_encerrados
from app.nfe.transporte import (
    ClienteSefaz,
    ErroSefazDefinitivo,
    ErroTransporte,
    TransporteSOAP,
)
from app.nfe.transporte_tenant import TransporteDoTenant
from notasbr.cadastros import mesma_raiz, normalizar_cnpj

router = APIRouter(prefix="/transportes", tags=["transporte"])

MODELO_MDFE = "58"

#: Operação registrada em `certificado_usos` quando o A1 abre a conexão desta consulta.
OPERACAO = "mdfe_nao_encerrados"


async def obter_transporte(
    tenant: Tenant = Depends(tenant_autenticado),
    db: AsyncSession = Depends(get_session),
) -> TransporteSOAP:
    """Transporte do tenant (mTLS com o A1 do cofre), aberto só na chamada de rede. Testes sobrescrevem.

    Sem A1 ativo, `CERTIFICADO_AUSENTE` antes de conectar; o tenant é o que a rota já autenticou.
    """
    return TransporteDoTenant(db, tenant.id, operacao=OPERACAO)


async def interessado_do_certificado(
    sessao: AsyncSession, tenant: Tenant, *, cnpj: str | None, leiaute_numerico: str | None = None
) -> str:
    """CNPJ consultado: o do A1 ativo do tenant, ou outro estabelecimento da mesma base (`cnpj`).

    Lê o CNPJ que o cofre gravou ao registrar o certificado (`TenantCertificate.cnpj`, extraído do próprio A1):
    não abre o PFX nem registra uso — quem abre o certificado, uma vez, é o transporte do tenant, na chamada.
    """
    registro = await certificados.ativo(sessao, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="a consulta ao autorizador do MDF-e exige certificado A1 ativo (mTLS)",
        )
    do_certificado = normalizar_cnpj(registro.cnpj)
    if not do_certificado:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="certificado sem CNPJ no titular: não há emitente/interessado para consultar",
        )
    interessado = cnpj or do_certificado
    if leiaute_numerico is not None:
        interessado = cnpj_do_leiaute_numerico(interessado, leiaute=leiaute_numerico)
    if not mesma_raiz(interessado, do_certificado):
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE,
            detalhe=(
                f"o CNPJ consultado {cnpj_recebido(interessado)} não tem a base do certificado ativo ({do_certificado}); "
                "o autorizador recusaria com 213 (MDF-e) ou 491 (distribuição DF-e)"
            ),
        )
    return interessado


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
    responses=RESPOSTA_SEM_PRODUCAO,
)
async def consultar_nao_encerrados(
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    transporte: Annotated[TransporteSOAP, Depends(obter_transporte)],
    uf: Annotated[str, Query(min_length=2, max_length=2, description="UF do emitente")],
    ambiente: Annotated[Literal["1", "2"], Query(description="1 produção, 2 homologação")] = "2",
    cnpj: Annotated[
        Cnpj | None,
        Query(
            description="omitido, vale o CNPJ do certificado ativo (`TCnpj` do MDF-e 3.00, letras aceitas)"
        ),
    ] = None,
) -> NaoEncerradosOut:
    exigir_producao_habilitada(tenant, modelo=SLUG_MDFE, ambiente=ambiente_fiscal(ambiente))
    return await consultar_emitente(sessao, tenant, transporte, uf=uf, ambiente=ambiente, cnpj=cnpj)


async def consultar_emitente(
    sessao: AsyncSession,
    tenant: Tenant,
    transporte: TransporteSOAP,
    *,
    uf: str,
    ambiente: str,
    cnpj: str | None,
    simulado: bool = False,
) -> NaoEncerradosOut:
    """A consulta, com `ambiente` em `tpAmb`: o que a rota v1 e a do v2 têm em comum. `simulado` troca só o destino."""
    if simulado:
        url = URL_SIMULADOR
    else:
        url = await url_do_servico(
            sessao, uf=uf, ambiente=ambiente, servico=ServicoSefaz.MDFE_CONS_NAO_ENC
        )
    interessado = await interessado_do_certificado(sessao, tenant, cnpj=cnpj)
    cliente = ClienteSefaz(transporte)

    async def chamada():
        return await nao_encerrados.consultar(cliente, url=url, cnpj=interessado, ambiente=ambiente)

    try:
        resposta = await executar(
            registro_padrao,
            "simulador:mdfe-nao-encerrados"
            if simulado
            else chave_sefaz(uf, "mdfe-nao-encerrados", ambiente=ambiente, modelo=MODELO_MDFE),
            chamada,
            erros_transitorios=(ErroTransporte,),
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para o autorizador; tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
        ) from exc
    except ErroSefazDefinitivo as exc:
        # SOAP Fault: o autorizador respondeu e recusou. Repetir o mesmo pedido daria a mesma recusa.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe="o autorizador recusou o pedido (SOAP Fault)",
            motivo=str(exc),
        ) from None
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL, detalhe=str(exc), pode_ter_sido_processada=False
        ) from exc

    try:
        resultado = nao_encerrados.interpretar_retorno(resposta.elemento)
    except nao_encerrados.ErroConsultaNaoEncerrados as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"resposta do autorizador ilegível: {exc}",
            pode_ter_sido_processada=False,
        ) from exc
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
    "consultar_emitente",
    "consultar_nao_encerrados",
    "interessado_do_certificado",
    "obter_transporte",
    "router",
    "url_do_servico",
]
