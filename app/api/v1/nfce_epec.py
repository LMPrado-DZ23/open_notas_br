"""`GET /v1/nfce/epec/servicos` — os serviços do EPEC da NFC-e (SEFAZ-SP), com o endereço da fonte e o que falta.

Não consulta a SEFAZ: a consulta de status do EPEC (EPECStatusServico) não tem leiaute nem namespace nas fontes do
repositório (`app.contingencia.nfce_epec`). A rota diz, por serviço e ambiente, o endereço exatamente como está na
página oficial e se o motor pode usá-lo; quando não pode, as pendências nomeadas.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.api.deps import tenant_atual
from app.contingencia import nfce_epec
from app.db.models.tenant import Tenant

router = APIRouter(prefix="/nfce", tags=["nfce"])


class ServicoEpecOut(BaseModel):
    servico: str = Field(description="RecepcaoEPEC ou EPECStatusServico")
    ambiente: Literal["producao", "homologacao"]
    uf: str = nfce_epec.UF_EPEC
    url_na_fonte: str = Field(description="como está na página de WebServices da NFC-e da SEFAZ-SP")
    utilizavel: bool = Field(description="false: o motor recusa usar o serviço e diz por quê")
    pendencias: list[str]


@router.get(
    "/epec/servicos",
    response_model=list[ServicoEpecOut],
    summary="Serviços do EPEC da NFC-e (SEFAZ-SP): endereço da fonte e pendências (não consulta a SEFAZ)",
)
async def servicos_epec_nfce(_tenant: Tenant = Depends(tenant_atual)) -> list[ServicoEpecOut]:
    saida: list[ServicoEpecOut] = []
    for (servico, tp_amb), url in sorted(nfce_epec.ENDERECOS.items()):
        faltas = nfce_epec.pendencias(servico, tp_amb)
        ambiente: Literal["producao", "homologacao"] = (
            "producao" if tp_amb == "1" else "homologacao"
        )
        saida.append(
            ServicoEpecOut(
                servico=servico,
                ambiente=ambiente,
                url_na_fonte=url,
                utilizavel=not faltas,
                pendencias=faltas,
            )
        )
    return saida


__all__ = ["router"]
