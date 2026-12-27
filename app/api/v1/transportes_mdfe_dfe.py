"""Distribuição DF-e do MDF-e (`MDFeDistribuicaoDFe`, NT MDF-e 2015.002) por rota: consultar, recebidos e controle.

Três rotas, como as da NF-e (`/v1/nfe/dfe/*`), mas com o escopo que o NSU do MDF-e tem: **tenant + CNPJ
interessado + ambiente** (`app.mdfe.dfe_servico`).

- `POST /mdfe/distribuicao/consultar` — um lote: `distNSU` a partir do controle, ou `consNSU` de um NSU (lacuna).
  O transporte é o do tenant (`TransporteDoTenant`, mTLS com o A1 do cofre) e a `action` vem do módulo do
  serviço em cada chamada. O interessado é o titular do certificado ativo ou outro CNPJ da mesma base (NT §3: "a empresa será autenticada
  pelo CNPJ base e poderá realizar a consulta com qualquer CNPJ da empresa"; base diferente é 491 lá e recusa
  aqui, antes da chamada). Espera gravada ainda valendo é 429 `DISTRIBUICAO_EM_ESPERA`, sem chamar o
  autorizador. Lote ilegível ou incoerente é 504 e **nada** é gravado (o mesmo pedido pode ser repetido);
- `GET /mdfe/distribuicao/recebidos` — o que chegou, do NSU mais recente;
- `GET /mdfe/distribuicao/controle` — último NSU, maior NSU, lacunas e espera de cada interessado/ambiente.

Nenhuma rota recebe identificador de recurso: o que se lê é sempre do tenant da credencial.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session, tenant_atual, tenant_autenticado
from app.api.v1.transportes_mdfe_nao_encerrados import (
    interessado_do_certificado,
    url_do_servico,
)
from app.contrato_v2.tipos import Estrito
from app.core.ambiente import ambiente_fiscal
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.identificadores import Cnpj
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.transmissao import MODELO_MDFE as SLUG_MDFE
from app.core.transmissao import RESPOSTA_SEM_PRODUCAO, exigir_producao_habilitada
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz
from app.mdfe import dfe
from app.mdfe import dfe_servico as servico
from app.nfe.transporte import ClienteSefaz, ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.transporte_tenant import TransporteDoTenant
from app.recebidos.distribuicao import (
    ESPERA_DO_LOTE_RECUSADO_S,
    ESPERE_ANTES_DE_REPETIR,
    anotar_recusa,
)
from app.recebidos.repositorio import Escopo
from app.recebidos.uso_do_an import recusa_da_espera

router = APIRouter(prefix="/transportes/mdfe/distribuicao", tags=["transporte"])

LIMITE_PADRAO = 20
LIMITE_MAXIMO = 100


#: Operação registrada em `certificado_usos` quando o A1 abre a conexão da distribuição.
OPERACAO = "mdfe_distribuicao_dfe"


async def obter_transporte(
    tenant: Tenant = Depends(tenant_autenticado),
    db: AsyncSession = Depends(get_session),
) -> TransporteSOAP:
    """Transporte do tenant (mTLS com o A1 do cofre), aberto só na chamada de rede. Testes sobrescrevem."""
    return TransporteDoTenant(db, tenant.id, operacao=OPERACAO)


def agora() -> datetime:
    """Relógio da rota (com fuso). Testes sobrescrevem para provar a espera sem dormir."""
    return datetime.now(UTC)


def relogio_da_resposta() -> Callable[[], datetime]:
    """Relido depois da resposta do autorizador: é dela que contam as esperas."""
    return lambda: datetime.now(UTC)


class ConsultaDistribuicaoIn(Estrito):
    uf: str = Field(min_length=2, max_length=2, description="UF do interessado (catálogo)")
    ambiente: Literal["1", "2"] = Field(default="2", description="1 produção, 2 homologação")
    cnpj: Cnpj | None = Field(
        default=None,
        description="interessado; omitido, vale o CNPJ do certificado ativo (mesma base obrigatória)",
    )
    nsu: str | None = Field(
        default=None,
        pattern=r"^[0-9]{1,15}$",
        description="consNSU: um NSU específico (lacuna); omitido, distNSU a partir do controle",
    )


class ConsultaDistribuicaoOut(BaseModel):
    cnpj: str
    ambiente: str
    modo: Literal["distNSU", "consNSU"]
    cstat: str
    motivo: str | None = None
    ultimo_nsu: str
    max_nsu: str
    documentos_gravados: int
    documentos_repetidos: int
    lacunas: list[str] = Field(description="NSUs pulados pelo autorizador, a pedir com `nsu`")
    proxima_consulta_em: datetime | None = Field(
        default=None, description="antes disto, nova distNSU é recusada (NT §3.5 e §3.11)"
    )
    motivo_espera: str | None = None
    deve_continuar: bool = Field(description="há NSU a buscar e nada manda esperar")


class DocumentoMDFeRecebidoOut(BaseModel):
    nsu: str
    schema_: str = Field(serialization_alias="schema")
    chave: str | None
    cnpj: str
    ambiente: str
    recebido_em: datetime
    xml: str = Field(description="XML descompactado, como veio no docZip")

    model_config = {"populate_by_name": True}


class RecebidosMDFeOut(BaseModel):
    total: int
    documentos: list[DocumentoMDFeRecebidoOut]


class ControleMDFeOut(BaseModel):
    cnpj: str
    ambiente: str
    ultimo_nsu: str
    max_nsu: str
    lacunas: list[str]
    proxima_consulta_em: datetime | None = None
    motivo_espera: str | None = None
    ultimo_cstat: str | None = None


class ControlesMDFeOut(BaseModel):
    controles: list[ControleMDFeOut]


@router.post(
    "/consultar",
    response_model=ConsultaDistribuicaoOut,
    summary="Consulta a distribuição DF-e do MDF-e (MDFeDistribuicaoDFe) e grava o que voltou",
    responses=RESPOSTA_SEM_PRODUCAO,
)
async def consultar_distribuicao(
    pedido: ConsultaDistribuicaoIn,
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    transporte: Annotated[TransporteSOAP, Depends(obter_transporte)],
    relogio: Annotated[datetime, Depends(agora)],
    depois: Annotated[Callable[[], datetime], Depends(relogio_da_resposta)],
) -> ConsultaDistribuicaoOut:
    exigir_producao_habilitada(tenant, modelo=SLUG_MDFE, ambiente=ambiente_fiscal(pedido.ambiente))
    url = await url_do_servico(
        sessao, uf=pedido.uf, ambiente=pedido.ambiente, servico=ServicoSefaz.MDFE_DISTRIBUICAO
    )
    interessado = await interessado_do_certificado(
        sessao, tenant, cnpj=pedido.cnpj, leiaute_numerico=dfe.LEIAUTE
    )
    if isinstance(transporte, TransporteDoTenant):
        await transporte.conferir_validade()
    cliente = ClienteSefaz(transporte)
    escopo = Escopo(
        tenant_id=tenant.id, cnpj=interessado, ambiente=pedido.ambiente, modelo=servico.DOCUMENTO
    )

    async def chamada() -> servico.ResumoDistribuicao:
        return await servico.consultar(
            sessao,
            tenant_id=tenant.id,
            cnpj=interessado,
            ambiente=pedido.ambiente,
            url=url,
            cliente=cliente,
            agora=relogio,
            nsu=pedido.nsu,
            relogio=depois,
            abrir=transporte.abrir if isinstance(transporte, TransporteDoTenant) else None,
        )

    try:
        resumo = await executar(
            registro_padrao,
            chave_sefaz(pedido.uf, "mdfe-distribuicao", ambiente=pedido.ambiente, modelo="58"),
            chamada,
            erros_transitorios=(ErroTransporte,),
        )
    except servico.EmEspera as exc:
        await anotar_recusa(sessao, escopo, exc)
        raise recusa_da_espera(exc, agora=relogio) from exc
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para o autorizador; tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
        ) from exc
    except ErroSefazDefinitivo as exc:
        # SOAP Fault: o autorizador respondeu e recusou. Nada é gravado nem o NSU anda, e repetir o mesmo pedido
        # daria a mesma recusa (o mesmo código do `/v2/recebidos/sincronizar`).
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe="o autorizador recusou a consulta (SOAP Fault)",
            motivo=str(exc),
        ) from None
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL, detalhe=str(exc), pode_ter_sido_processada=False
        ) from exc
    except dfe.ErroDistribuicao as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"lote recusado, nada gravado; {ESPERE_ANTES_DE_REPETIR}: {exc}",
            retry_after=ESPERA_DO_LOTE_RECUSADO_S,
            pode_ter_sido_processada=False,
        ) from exc
    await sessao.commit()
    return ConsultaDistribuicaoOut(
        cnpj=interessado,
        ambiente=pedido.ambiente,
        modo="consNSU" if pedido.nsu else "distNSU",
        cstat=resumo.cstat,
        motivo=resumo.motivo,
        ultimo_nsu=resumo.ultimo_nsu,
        max_nsu=resumo.max_nsu,
        documentos_gravados=resumo.gravados,
        documentos_repetidos=resumo.repetidos,
        lacunas=list(resumo.lacunas),
        proxima_consulta_em=resumo.proxima_consulta_em,
        motivo_espera=resumo.motivo_espera,
        deve_continuar=resumo.deve_continuar,
    )


@router.get(
    "/recebidos",
    response_model=RecebidosMDFeOut,
    summary="MDF-e e eventos recebidos por distribuição DF-e, do NSU mais recente",
)
async def listar_recebidos_mdfe(
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    ambiente: Annotated[Literal["1", "2"] | None, Query()] = None,
    cnpj: Annotated[Cnpj | None, Query()] = None,
    limite: Annotated[int, Query(ge=1, le=LIMITE_MAXIMO)] = LIMITE_PADRAO,
) -> RecebidosMDFeOut:
    documentos = await servico.documentos_do_tenant(
        sessao, tenant.id, ambiente=ambiente, cnpj=cnpj, limite=limite
    )
    return RecebidosMDFeOut(
        total=len(documentos),
        documentos=[
            DocumentoMDFeRecebidoOut(
                nsu=item.nsu,
                schema_=item.schema,
                chave=item.chave,
                cnpj=item.cnpj,
                ambiente=item.ambiente,
                recebido_em=item.created_at,
                xml=item.xml,
            )
            for item in documentos
        ],
    )


@router.get(
    "/controle",
    response_model=ControlesMDFeOut,
    summary="Último NSU, lacunas e espera da distribuição DF-e do MDF-e, por interessado e ambiente",
)
async def consultar_controle_mdfe(
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    ambiente: Annotated[Literal["1", "2"] | None, Query()] = None,
) -> ControlesMDFeOut:
    controles = await servico.controles_do_tenant(sessao, tenant.id, ambiente=ambiente)
    return ControlesMDFeOut(
        controles=[
            ControleMDFeOut(
                cnpj=item.cnpj,
                ambiente=item.ambiente,
                ultimo_nsu=item.ultimo_nsu,
                max_nsu=item.max_nsu,
                lacunas=list(item.lacunas),
                proxima_consulta_em=item.proxima_consulta_em,
                motivo_espera=item.motivo_espera,
                ultimo_cstat=item.ultimo_cstat,
            )
            for item in controles
        ]
    )


__all__ = ["agora", "obter_transporte", "router"]
