"""Consulta de municípios atendidos (onboarding do cliente).

Rotas **públicas** (sem API key) de propósito: quem está integrando precisa saber quais
municípios existem e o que cada um exige **antes** de ter conta. Nada aqui é dado de
tenant, então não há o que vazar.

Cada cidade diz por onde emite (`emissao`) e o que foi provado nela (`comprovacao`), pela regra de
`app/nfse/cidade.py`. `provedor`, `homologado` e os demais campos são os do registro, e não dizem por onde emitir; cidade
do IBGE sem registro responde com eles vazios.

Não existe rota de escrita: município vem do seed do IBGE, não do cliente. Deixar um
tenant inventar município permitiria apontar emissão para código inexistente.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.consumidores.cota import recusar_se_ip_esgotado
from app.core.fiscal import hoje_em_brasilia
from app.danfse import localidades
from app.db.models.municipio import MunicipioNFSe, ProvedorNFSe
from app.db.session import get_session
from app.nfse import cidade

#: Rota pública que faz trabalho (provedor externo ou banco): chave falsa no cabeçalho não pode furar a cota do IP.
router = APIRouter(
    prefix="/municipios",
    tags=["municipios"],
    dependencies=[Depends(recusar_se_ip_esgotado)],
)


def _serializar(
    codigo_ibge: str, registro: MunicipioNFSe | None, situacao: dict[str, Any]
) -> dict[str, Any]:
    nome, uf = (
        (registro.nome, registro.uf) if registro else localidades.municipio(codigo_ibge) or ("", "")
    )
    return {
        "codigo_ibge": codigo_ibge,
        "nome": nome,
        "uf": uf,
        "registrado": registro is not None,
        "provedor": str(registro.provedor) if registro else None,
        "versao_layout": registro.versao_layout if registro else None,
        "homologado": bool(registro and registro.homologado),
        "exige_credencial_municipal": registro.exige_credencial_municipal if registro else None,
        "assina_rps": registro.assina_rps if registro else None,
        "assina_lote": registro.assina_lote if registro else None,
        "encoding": str(registro.encoding) if registro else None,
        # `fonte_url` exposta: R3 exige origem rastreável, e o cliente tem o direito de
        # conferir de onde veio a configuração que vai emitir a nota dele.
        "fonte_url": registro.fonte_url if registro else None,
        **situacao,
    }


@router.get("")
async def listar(
    uf: str | None = Query(default=None, min_length=2, max_length=2),
    nome: str | None = Query(default=None, min_length=2, max_length=60),
    provedor: ProvedorNFSe | None = None,
    homologado: bool | None = None,
    emissao: cidade.Emissao | None = None,
    limite: int = Query(default=50, ge=1, le=200),
    deslocamento: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_session),
) -> dict:
    """Cidades registradas, paginadas e com filtros. `total` é o total do filtro, não da página.

    `emissao` filtra pela situação de hoje, sem olhar a empresa: a palavra final por empresa é `GET /v2/capacidades` e
    `GET /v2/preflight`.
    """
    filtros = []
    if uf:
        filtros.append(MunicipioNFSe.uf == uf.upper())
    if nome:
        # `ilike` sem acento não resolve "goiania" -> "Goiânia"; quem busca com acento
        # encontra. Documentado como limitação, não fingido como busca fuzzy.
        filtros.append(MunicipioNFSe.nome.ilike(f"{nome}%"))
    if provedor is not None:
        filtros.append(MunicipioNFSe.provedor == provedor)
    if homologado is not None:
        filtros.append(MunicipioNFSe.homologado == homologado)

    hoje = hoje_em_brasilia()
    consulta = select(MunicipioNFSe).where(*filtros).order_by(MunicipioNFSe.uf, MunicipioNFSe.nome)
    if emissao is None:
        total = (
            await db.execute(select(func.count()).select_from(MunicipioNFSe).where(*filtros))
        ).scalar_one()
        pagina = (await db.execute(consulta.limit(limite).offset(deslocamento))).scalars()
        itens = [(m, cidade.situacao(m.codigo_ibge, m, hoje)) for m in pagina]
    else:
        # `emissao` é calculada, não é coluna: filtra-se antes de paginar.
        achados = [
            (m, situacao)
            for m in (await db.execute(consulta)).scalars()
            if (situacao := cidade.situacao(m.codigo_ibge, m, hoje))["emissao"] == emissao
        ]
        total = len(achados)
        itens = achados[deslocamento : deslocamento + limite]
    return {
        "itens": [_serializar(m.codigo_ibge, m, situacao) for m, situacao in itens],
        "total": total,
        "limite": limite,
        "deslocamento": deslocamento,
    }


@router.get("/{codigo_ibge}")
async def obter(codigo_ibge: str, db: AsyncSession = Depends(get_session)) -> dict:
    """Por onde a cidade emite, o que foi provado nela e o que exige, para o cliente se preparar.

    `emissao` é `nacional`, `municipal`, `nao_atendida` ou `indefinida`, sem olhar a empresa: a palavra final por empresa
    é `GET /v2/capacidades` e `GET /v2/preflight`.
    """
    if len(codigo_ibge) != 7 or not (codigo_ibge.isascii() and codigo_ibge.isdigit()):
        raise HTTPException(
            status_code=422,
            detail="código IBGE deve ter 7 dígitos",
        )
    registro = await db.get(MunicipioNFSe, codigo_ibge)
    if registro is None and localidades.municipio(codigo_ibge) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="município inexistente no IBGE"
        )
    situacao = cidade.situacao(codigo_ibge, registro, hoje_em_brasilia())
    return _serializar(codigo_ibge, registro, situacao)
