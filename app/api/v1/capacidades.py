"""Capability API: o que o motor oferece por documento, UF e ambiente (V7 §10.4).

O estado de cada operação vem da matriz de capacidades (`docs/MATRIZ-CAPACIDADES.md`, gerada de
`scripts/matriz.py`), servida por `app.capacidades`; a rota não tem lista própria. `estado` diz o que o
consumidor pode esperar: `implementado`, `dependencia_externa` (falta algo que o motor não controla, nomeado em
`dependencia`), `nao_aplicavel` (o autorizador dispensa; `fonte` cita onde), `em_andamento` ou `nao_iniciado`.

A matriz descreve a operação do motor, igual em toda UF e ambiente. O recorte por UF e ambiente vem do registro
de serviços do autorizador (`webservices_sefaz`) e do roteiro de credenciamento da UF: informado `uf` e
`ambiente`, `servicos_registrados` lista os serviços que o motor sabe endereçar ali. `GET /v2/capacidades`
descreve outra coisa: o contrato v2 e o que o tenant habilitou.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import capacidades
from app.api.deps import tenant_atual
from app.cadastro.credenciamento import UfSemRoteiro, roteiro
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.ufs import UfDesconhecida, codigo_de
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import WebserviceSefaz
from app.db.session import get_session

router = APIRouter(prefix="/capacidades", tags=["capacidades"])


class OperacaoOut(BaseModel):
    capacidade: str
    escopo: dict[str, str] = Field(description="recorte da célula na matriz; vazio = agregado")
    estado: str = Field(description=", ".join(capacidades.ESTADOS))
    implementacao: str
    validacao: str
    dependencia: str = Field(description="o que externo impede o próximo nível; NONE = nada")
    evidencia: str
    fonte: str = Field(description="onde o autorizador dispensa a operação (nao_aplicavel)")
    nota: str


class CredenciamentoOut(BaseModel):
    status: str
    conferido: bool = Field(description="false = roteiro genérico ou não confirmado na fonte da UF")


class DocumentoCapacidadesOut(BaseModel):
    modelo: str
    nome: str
    resumo: dict[str, int]
    operacoes: list[OperacaoOut]
    servicos_registrados: list[str] | None = Field(
        description=(
            "serviços do autorizador cadastrados para (modelo, uf, ambiente); null sem uf e ambiente, ou "
            "em modelo que não é de SEFAZ (NFS-e)"
        )
    )
    credenciamento: CredenciamentoOut | None = Field(
        description="roteiro de credenciamento da UF; null sem uf ou sem roteiro para o modelo"
    )


class CapacidadesOut(BaseModel):
    fonte: str
    uf: str | None
    ambiente: str | None
    documentos: list[DocumentoCapacidadesOut]


#: O TM e o TA são variantes do BP-e: o autorizador, os serviços e o roteiro de credenciamento são os do modelo 63.
_MODELO_DA_VARIANTE = {"bpe-tm": "63", "bpe-ta": "63"}


async def servicos_da_uf(
    sessao: AsyncSession, modelo: str, uf: str | None, ambiente: str | None
) -> list[str] | None:
    """Serviços do autorizador no catálogo; `None` sem UF e ambiente, ou em modelo sem autorizador por UF."""
    modelo = _MODELO_DA_VARIANTE.get(modelo, modelo)
    if uf is None or ambiente is None or modelo not in capacidades.MODELOS_SEFAZ:
        return None
    linhas = await sessao.execute(
        select(WebserviceSefaz.servico).where(
            WebserviceSefaz.uf == uf,
            WebserviceSefaz.modelo == modelo,
            WebserviceSefaz.ambiente == tp_amb(ambiente),
        )
    )
    return sorted(str(servico) for servico in linhas.scalars())


def _credenciamento(modelo: str, uf: str | None) -> CredenciamentoOut | None:
    if uf is None:
        return None
    try:
        dados = roteiro(uf, _MODELO_DA_VARIANTE.get(modelo, modelo))
    except UfSemRoteiro:
        return None
    return CredenciamentoOut(status=dados.status, conferido=dados.conferido)


@router.get(
    "",
    response_model=CapacidadesOut,
    summary="Operações que o motor oferece por documento, UF e ambiente, com o estado de cada uma",
    responses={422: {"description": "PEDIDO_INVALIDO: modelo, UF ou ambiente fora do catálogo"}},
)
async def listar_capacidades(
    modelo: Annotated[
        str | None,
        Query(
            description="55, 65, 57, 67, 58, 62, 63, 66, 75, 76, 99, bpe-tm, bpe-ta, nfse-nacional, nfse-municipal"
        ),
    ] = None,
    uf: Annotated[str | None, Query(min_length=2, max_length=2, description="sigla da UF")] = None,
    ambiente: Annotated[Literal["homologacao", "producao"] | None, Query()] = None,
    tenant: Tenant = Depends(tenant_atual),
    sessao: AsyncSession = Depends(get_session),
) -> CapacidadesOut:
    if modelo is not None and modelo not in capacidades.modelos():
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"modelo desconhecido: {modelo!r} (aceitos: {', '.join(capacidades.modelos())})",
        )
    if uf is not None:
        uf = uf.upper()
        try:
            codigo_de(uf)
        except UfDesconhecida as exc:
            raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    documentos: list[DocumentoCapacidadesOut] = []
    for alvo in capacidades.modelos() if modelo is None else (modelo,):
        dados: dict[str, Any] = capacidades.documento(alvo)
        documentos.append(
            DocumentoCapacidadesOut(
                **dados,
                servicos_registrados=await servicos_da_uf(sessao, alvo, uf, ambiente),
                credenciamento=_credenciamento(alvo, uf),
            )
        )
    return CapacidadesOut(
        fonte=capacidades.fonte(),
        uf=uf,
        ambiente=ambiente,
        documentos=documentos,
    )


__all__ = ["router", "servicos_da_uf"]
