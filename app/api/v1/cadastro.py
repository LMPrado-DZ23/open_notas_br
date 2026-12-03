"""Rotas de cadastro para o onboarding: credenciamento por UF e cobertura municipal da NFS-e.

O DZ23 monta a tela e este motor entrega o dado. Duas regras de honestidade guiam estas rotas:

1. **UF sem roteiro conferido devolve `status: A_CONFIRMAR`** e passos genéricos — nunca um roteiro inventado.
   A resposta carrega `conferido: false` e `exige_acao_da_software_house`, para a tela poder dizer de quem é a
   ação e o que ainda não sabemos;
2. **cobertura municipal é contagem medida**, não promessa: município que não aderiu ao emissor nacional aparece
   como dependente de driver próprio, e a página pública (F25) usa o mesmo número.

Erro de parâmetro é `PEDIDO_INVALIDO` (422): UF inexistente, documento fora de 55/65/57/58, limite inválido. Não
é 404, porque o recurso não "sumiu" — o pedido é que não se sustenta.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.api.deps import tenant_atual
from app.cadastro import credenciamento, municipios
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.tenant import Tenant

router = APIRouter(prefix="/cadastro", tags=["cadastro"])


class PassoOut(BaseModel):
    titulo: str
    detalhe: str | None = None


class RoteiroOut(BaseModel):
    uf: str
    documento: str
    status: str = Field(description="CONFERIDO ou A_CONFIRMAR")
    conferido: bool = Field(description="false = roteiro genérico; a tela precisa avisar")
    exige_acao_da_software_house: bool = False
    credenciamento: str | None = None
    homologacao_separada: bool | None = None
    onde_gerar_csc: str | None = None
    passos: list[PassoOut]
    observacoes: list[str] = []


class UfResumoOut(BaseModel):
    uf: str
    status: str
    exige_acao_da_software_house: bool
    documentos: list[str]


class CoberturaOut(BaseModel):
    total: int
    atendidos_padrao_nacional: int
    dependem_de_driver_municipal: int


class MunicipioOut(BaseModel):
    uf: str
    municipio: str
    cnpj: str
    status_convenio: str
    atende_padrao_nacional: bool
    populacao: int | None = None
    inicio_vigencia: str


def _documento_valido(documento: str) -> str:
    if documento not in credenciamento.DOCUMENTOS:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                f"documento inválido: {documento!r} (aceitos {list(credenciamento.DOCUMENTOS)})"
            ),
        )
    return documento


@router.get(
    "/credenciamento",
    response_model=list[UfResumoOut],
    summary="Lista as UFs com roteiro próprio e o estado de cada uma",
)
async def listar_credenciamento(
    tenant: Tenant = Depends(tenant_atual),
) -> list[UfResumoOut]:
    saida: list[UfResumoOut] = []
    for uf in credenciamento.ufs_com_roteiro():
        # Cada UF tem roteiro para documentos diferentes (PA só tem NFC-e): usar o primeiro disponível em vez
        # de assumir NF-e. Assumir 55 estourava na listagem e derrubava a rota inteira.
        documentos = credenciamento.documentos_da_uf(uf)
        if not documentos:
            continue
        roteiro = credenciamento.roteiro(uf, documentos[0])
        saida.append(
            UfResumoOut(
                uf=uf,
                status=roteiro.status,
                exige_acao_da_software_house=roteiro.exige_acao_da_software_house,
                documentos=list(credenciamento.documentos_da_uf(uf)),
            )
        )
    return saida


@router.get(
    "/credenciamento/{uf}",
    response_model=RoteiroOut,
    summary="Passo a passo de credenciamento da UF para um documento",
)
async def roteiro_da_uf(
    uf: str,
    documento: str = Query(default="55", description="55, 65, 57 ou 58"),
    tenant: Tenant = Depends(tenant_atual),
) -> RoteiroOut:
    _documento_valido(documento)
    try:
        roteiro = credenciamento.roteiro(uf, documento)
    except credenciamento.UfSemRoteiro as exc:
        # UF com roteiro de NF-e mas sem MDF-e levantado cai aqui: melhor erro que roteiro de outro documento.
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    return RoteiroOut(
        uf=roteiro.uf,
        documento=documento,
        status=roteiro.status,
        conferido=roteiro.conferido,
        exige_acao_da_software_house=roteiro.exige_acao_da_software_house,
        credenciamento=roteiro.credenciamento,
        homologacao_separada=roteiro.homologacao_separada,
        onde_gerar_csc=roteiro.onde_gerar_csc,
        passos=[PassoOut(titulo=passo.titulo, detalhe=passo.detalhe) for passo in roteiro.passos],
        observacoes=list(roteiro.observacoes),
    )


@router.get(
    "/nfse/cobertura",
    response_model=CoberturaOut,
    summary="Cobertura da NFS-e nacional: quantos municípios o padrão atende",
)
async def cobertura_municipal(tenant: Tenant = Depends(tenant_atual)) -> CoberturaOut:
    dados = municipios.cobertura()
    return CoberturaOut(
        total=dados["total"],
        atendidos_padrao_nacional=dados["atendidos_padrao_nacional"],
        dependem_de_driver_municipal=dados["dependem_de_driver_municipal"],
    )


@router.get(
    "/nfse/municipios",
    response_model=list[MunicipioOut],
    summary="Municípios de uma UF, priorizados por adesão ao padrão nacional e população",
)
async def listar_municipios(
    uf: str,
    limite: int = Query(default=50, ge=1, le=5571),
    tenant: Tenant = Depends(tenant_atual),
) -> list[MunicipioOut]:
    try:
        fila = municipios.por_uf(uf)[:limite]
    except municipios.MunicipioDesconhecido as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    return [
        MunicipioOut(
            uf=municipio.uf,
            municipio=municipio.nome,
            cnpj=municipio.cnpj,
            status_convenio=municipio.status_convenio,
            atende_padrao_nacional=municipio.atende_padrao_nacional,
            populacao=municipio.populacao,
            inicio_vigencia=municipio.inicio_vigencia,
        )
        for municipio in fila
    ]


__all__ = ["router"]
