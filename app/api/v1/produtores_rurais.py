"""Cadastro do emitente pessoa física (produtor rural) por série: `/v1/me/produtores-rurais`.

NT 2018.001 v1.10, 3.2: o emitente CPF com aplicativo próprio usa a série 920 a 969, uma por estabelecimento rural
(IE), e a numeração é sequencial por CPF. A série cadastrada aqui fica amarrada a um CPF, uma UF e uma IE; a emissão por
CPF (`/v1/nfe`, `/v1/nfce`, `/v2`) só sai na série cadastrada para aquele CPF, UF e IE.

Administração do tenant: está sob `/v1/me`, então só a chave do dono grava ou lê.

Privacidade: o CPF é pedido como segredo (não aparece em `repr` nem em erro de validação), nunca vai para log,
auditoria ou mensagem de erro, e a resposta devolve só a forma mascarada (`***.444.777-**`).
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Path, Response, status
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia import travar
from app.core.ufs import UfDesconhecida, codigo_de
from app.db.models.produtor_rural import ProdutorRural
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfe.identidade import serie_usada, travar_serie_do_produtor
from notasbr.cadastros import cpf_valido

router = APIRouter(tags=["produtores-rurais"])

ROTA = "/me/produtores-rurais"
RECURSO = "produtor_rural"
#: Tipo `TIe` do XSD do leiaute 4.00 é `[0-9]{2,14}|ISENTO`; o ISENTO não vale para o emitente CPF (regra C17-30).
IE_DE_PRODUTOR = re.compile(r"[0-9]{2,14}")
SERIE = Path(
    ge=920, le=969, description="série do estabelecimento rural: 920 a 969 (NT 2018.001 v1.10, 3.2)"
)


class ProdutorRuralIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: `SecretStr`: o CPF não aparece em `repr`, log nem erro de validação.
    cpf: SecretStr = Field(description="CPF do produtor (11 dígitos); nunca é devolvido inteiro")
    uf: str = Field(min_length=2, max_length=2, description="UF da inscrição estadual de produtor")
    ie: str = Field(
        description="inscrição estadual de produtor (2 a 14 dígitos; ISENTO não vale, regra C17-30)"
    )


class ProdutorRuralOut(BaseModel):
    serie: int
    cpf_mascarado: str = Field(description="só os 6 dígitos do meio, como `***.444.777-**`")
    uf: str
    ie: str
    criado_em: datetime
    atualizado_em: datetime


def mascarar(cpf: str) -> str:
    return f"***.{cpf[3:6]}.{cpf[6:9]}-**"


def _saida(registro: ProdutorRural) -> ProdutorRuralOut:
    return ProdutorRuralOut(
        serie=registro.serie,
        cpf_mascarado=mascarar(registro.cpf),
        uf=registro.uf,
        ie=registro.ie,
        criado_em=registro.created_at,
        atualizado_em=registro.updated_at,
    )


async def _recusar_se_usada(
    db: AsyncSession, tenant_id: uuid.UUID, serie: int, operacao: str
) -> None:
    """Série com número reservado ou documento não muda de dono. Trocar a IE na mesma série também é troca: nenhuma
    fonte do repositório diz que a IE do produtor muda mantendo a sequência (NT 2018.001 v1.10, 3.2: série por IE)."""
    if await serie_usada(db, tenant_id, serie):
        await db.rollback()
        raise ErroDeCliente(
            CodigoErro.SERIE_DO_PRODUTOR_EM_USO,
            detalhe=f"{operacao} recusada: a série {serie} já teve número reservado ou documento",
        )


@router.put(
    f"{ROTA}/{{serie}}",
    response_model=ProdutorRuralOut,
    summary="Amarra a série 920-969 do tenant a um emitente pessoa física (CPF, UF e IE de produtor)",
    responses={
        409: {
            "description": "SERIE_DO_PRODUTOR_EM_USO: a série já foi numerada e o emitente dela é outro"
        },
        422: {"description": "CPF, UF ou IE fora do leiaute (o valor recebido não é ecoado)"},
    },
)
async def gravar_produtor(
    dados: ProdutorRuralIn,
    serie: int = SERIE,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> ProdutorRuralOut:
    cpf = dados.cpf.get_secret_value()
    erros = []
    if not (len(cpf) == 11 and cpf.isdigit() and cpf_valido(cpf)):
        erros.append(
            {"campo": "cpf", "esperado": "11 dígitos com dígito verificador válido (regra C02a-20)"}
        )
    uf = dados.uf.upper()
    try:
        codigo_de(uf)
    except UfDesconhecida:
        erros.append({"campo": "uf", "esperado": "sigla de UF da tabela do IBGE"})
    if not IE_DE_PRODUTOR.fullmatch(dados.ie):
        erros.append(
            {
                "campo": "ie",
                "esperado": "IE de produtor no tipo TIe do XSD, sem ISENTO (regra C17-30)",
            }
        )
    if erros:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="emitente pessoa física fora do leiaute",
            detalhes=erros,
        )

    await travar(db, tenant.id, f"{RECURSO}:{serie}")
    await travar_serie_do_produtor(db, tenant.id, serie)
    registro = await db.scalar(
        select(ProdutorRural).where(
            ProdutorRural.tenant_id == tenant.id, ProdutorRural.serie == serie
        )
    )
    if registro is not None and (registro.cpf, registro.uf, registro.ie) == (cpf, uf, dados.ie):
        # O mesmo cadastro de novo: idempotente, sem tocar na linha nem na trilha.
        await db.commit()
        return _saida(registro)
    # Criar o vínculo também confere o uso: série numerada sem cadastro (dado de antes do cadastro) não recebe um
    # CPF em cima da sequência de outro emitente.
    await _recusar_se_usada(
        db,
        tenant.id,
        serie,
        "cadastro" if registro is None else "troca do CPF, da UF ou da IE",
    )
    if registro is None:
        registro = ProdutorRural(tenant_id=tenant.id, serie=serie)
        db.add(registro)
    registro.cpf, registro.uf, registro.ie = cpf, uf, dados.ie
    await auditoria.registrar(
        db,
        acao=f"{RECURSO}.gravar",
        recurso_tipo=RECURSO,
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=f"serie-{serie}",
        resultado="gravado",
        detalhe={"uf": uf},
    )
    await db.commit()
    await db.refresh(registro)
    return _saida(registro)


@router.get(
    ROTA,
    response_model=list[ProdutorRuralOut],
    summary="Séries de emitente pessoa física do tenant",
)
async def listar_produtores(
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> list[ProdutorRuralOut]:
    registros = await db.scalars(
        select(ProdutorRural)
        .where(ProdutorRural.tenant_id == tenant.id)
        .order_by(ProdutorRural.serie)
    )
    return [_saida(r) for r in registros]


@router.delete(
    f"{ROTA}/{{serie}}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Desfaz o vínculo da série ainda não numerada com o emitente pessoa física; idempotente",
    responses={
        409: {"description": "SERIE_DO_PRODUTOR_EM_USO: a série já foi numerada; o vínculo fica"}
    },
)
async def apagar_produtor(
    serie: int = SERIE,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    # Lê depois das duas travas, como o PUT: um PUT ou DELETE concorrente da mesma série termina antes desta leitura.
    await travar(db, tenant.id, f"{RECURSO}:{serie}")
    await travar_serie_do_produtor(db, tenant.id, serie)
    registro = await db.scalar(
        select(ProdutorRural).where(
            ProdutorRural.tenant_id == tenant.id, ProdutorRural.serie == serie
        )
    )
    if registro is not None:
        await _recusar_se_usada(db, tenant.id, serie, "exclusão do vínculo")
        await db.delete(registro)
        await auditoria.registrar(
            db,
            acao=f"{RECURSO}.apagar",
            recurso_tipo=RECURSO,
            ator=tenant.api_key_prefix,
            tenant_id=tenant.id,
            recurso_id=f"serie-{serie}",
            resultado="apagado",
        )
        await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
