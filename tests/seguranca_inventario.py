"""O inventário do isolamento, tirado do roteador: toda rota com a sua classe e todo campo que pode identificar recurso com
a sua decisão (E9). Quem cobra é `tests/test_seguranca_bola.py`.

- **Rota**: `rotas` percorre o que o app serve de verdade, com sub-aplicação montada, rota fora do OpenAPI e caminho fora
  de `/v1` e `/v2`. A classe declarada tem de ser a que as dependências de credencial mostram.
- **Campo**: caminho, query, cabeçalho, cookie e corpo (aninhado, em lista, em união). A decisão é da rota: na query, por
  rota e nome (`QUERY`); no corpo, por rota, modelo e campo (`tests/seguranca_campos.json`). Não há decisão que valha para um
  nome em qualquer lugar. Sem decisão, `sem_decisao` acusa.

Para a rota nova, leia o que ela faz com o campo antes de declarar. Campo que escolhe registro é `recurso: <caso>` e ganha
ataque entre duas empresas; `tests/seguranca_sonda.py` confere no banco o que a declaração diz.
"""

from __future__ import annotations

import datetime
import enum
import json
import typing
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from app.api.deps import tenant_atual
from app.consumidores.deps import consumidor_autenticado
from app.rbac.deps import sujeito_atual
from fastapi.routing import iter_route_contexts
from pydantic import AliasChoices, AliasPath, AwareDatetime, BaseModel
from pydantic.fields import FieldInfo
from starlette.routing import Mount, Route

from tests.consumidor_comum import ROTAS_MULTICONSUMIDOR
from tests.test_consumidores_vinculo import CLASSIFICACAO_DO_VINCULADO
from tests.test_entrada_inventario import _partes, anotacoes_do_corpo

PUBLICA, PLATAFORMA, CONSUMIDOR, EMPRESA = "pública", "plataforma", "consumidor", "empresa"

# ---------------------------------------------------------------------------
# Classe de cada rota
# ---------------------------------------------------------------------------

#: Atendidas sem credencial: nada do que respondem é de uma empresa.
SEM_CREDENCIAL: Final = {
    "GET /health": "estado do processo",
    "GET /health/live": "estado do processo",
    "GET /version": "versão do serviço",
    "GET /v1/health": "estado do processo",
    "GET /v1/health/live": "estado do processo",
    "GET /v1/health/circuitos": "estado dos autorizadores, sem empresa",
    "GET /v1/version": "versão do serviço",
    "GET /v2/version": "versão do serviço",
    "GET /openapi.json": "contrato publicado",
    "GET /docs": "página do contrato publicado",
    "GET /redoc": "página do contrato publicado",
    "GET /llms.txt": "contrato publicado",
    "GET /api.md": "contrato publicado",
    "GET /painel/*": "arquivos estáticos do painel, que chama a API com a credencial de quem usa",
    "GET /v1/cep/{cep}": "dado público",
    "GET /v1/municipios": "cadastro público de municípios",
    "GET /v1/municipios/{codigo_ibge}": "cadastro público de municípios",
    "GET /v1/representacoes": "catálogo do produto",
    "GET /v1/emissoes/cancelamento/motivos": "catálogo do leiaute",
    "GET /v1/emissoes/eventos/tipos": "catálogo do leiaute",
    "GET /v1/emissoes/eventos/disponiveis": "catálogo do leiaute",
    "GET /v1/fretes/oauth/callback": "retorno do OAuth: a empresa vem do `state`, assinado e de uso único",
}
DA_PLATAFORMA: Final = frozenset(
    {
        "GET /metrics",
        "GET /v1/tenants",
        "POST /v1/tenants",
        "GET /v1/admin/auditoria/integridade",
        "GET /v1/admin/consumidores",
        "POST /v1/admin/consumidores",
        "PATCH /v1/admin/consumidores/{consumidor_id}",
        "POST /v1/admin/consumidores/{consumidor_id}/credenciais",
        "POST /v1/admin/consumidores/{consumidor_id}/credenciais/substituir",
        "POST /v1/admin/dlq/{item_id}/descartar",
        "POST /v1/admin/dlq/{item_id}/replay",
        "GET /v1/admin/servicos",
        "POST /v1/admin/servicos",
        "POST /v1/admin/servicos/{servico_id}/chaves",
        "DELETE /v1/admin/servicos/{servico_id}/chaves/{chave_id}",
        "POST /v1/admin/servicos/{servico_id}/consumidores",
        "DELETE /v1/admin/servicos/{servico_id}/consumidores/{consumidor_id}",
        "POST /v1/admin/tenants/{tenant_id}/chave",
        "GET /v1/admin/tenants/{tenant_id}/chaves",
        "POST /v1/admin/tenants/{tenant_id}/chaves",
        "DELETE /v1/admin/tenants/{tenant_id}/chaves/{chave_id}",
        "PUT /v1/admin/tenants/{tenant_id}/papeis-dce",
        "PUT /v1/admin/tenants/{tenant_id}/producao",
        "POST /v1/admin/tenants/{tenant_id}/revogar-chave",
        "* /v1/admin",
    }
)
DO_CONSUMIDOR: Final = frozenset(
    {
        "GET /v1/consumidor",
        "GET /v1/consumidor/auditoria",
        "GET /v1/consumidor/credenciais",
        "POST /v1/consumidor/credenciais",
        "GET /v1/consumidor/tenants",
        "POST /v1/consumidor/tenants",
        "GET /v1/consumidor/uso",
        "GET /v1/consumidor/uso/documentos",
        "GET /v1/consumidor/vinculos",
        "GET /v1/consumidor/webhook",
        "POST /v1/consumidor/webhook",
        "POST /v1/consumidor/webhook/confirmar-rotacao",
        "GET /v1/consumidor/webhook/entregas",
    }
) | {rota for rota in ROTAS_MULTICONSUMIDOR if "/v1/consumidor/" in rota}
#: O protocolo MCP confere a credencial dentro da rota; o isolamento por ferramenta está em `tests/test_mcp_operacional.py`.
#: `* /v1/admin` é a porta da chave de serviço (`app.api.porta_do_servico`), que também a confere.
CREDENCIAL_DENTRO_DA_ROTA: Final = frozenset({"POST /mcp", "* /v1/admin"})
DECLARADAS: Final[dict[str, str]] = {
    **dict.fromkeys(CLASSIFICACAO_DO_VINCULADO, EMPRESA),
    **dict.fromkeys(SEM_CREDENCIAL, PUBLICA),
    **dict.fromkeys(DA_PLATAFORMA, PLATAFORMA),
    **dict.fromkeys(DO_CONSUMIDOR, CONSUMIDOR),
}

#: Fora do OpenAPI de propósito.
FORA_DO_CONTRATO: Final = frozenset(
    {
        "GET /metrics",
        "GET /openapi.json",
        "GET /docs",
        "GET /redoc",
        "GET /painel/*",
        "* /v1/admin",
    }
)
#: Leem o `Request` direto: o que tiram dele, já que nenhum parâmetro declarado mostra.
LEEM_O_PEDIDO: Final = {
    "* /v1/admin": "a chave de serviço; a resposta é a mesma para todo caminho",
    "GET /openapi.json": "o prefixo do proxy",
    "GET /docs": "o prefixo do proxy",
    "GET /redoc": "o prefixo do proxy",
    **dict.fromkeys(
        (
            "POST /v1/exportacoes",
            "GET /v1/exportacoes",
            "GET /v1/exportacoes/{exportacao_id}",
            "DELETE /v1/exportacoes/{exportacao_id}",
            "GET /v1/exportacoes/{exportacao_id}/arquivo",
            "GET /v2/{modelo}/importacoes/{importacao_id}",
            "GET /v2/{modelo}/importacoes/{importacao_id}/linhas",
            "GET /v2/{modelo}/importacoes/{importacao_id}/recusadas",
            "POST /v2/{modelo}/importacoes/{importacao_id}/cancelar",
            "POST /v2/{modelo}/importacoes/{importacao_id}/confirmar",
        ),
        "o vínculo da credencial já autenticada",
    ),
    "POST /v2/{modelo}/importacoes": "o vínculo da credencial e o formulário do envio, com campos fechados",
    **dict.fromkeys(
        (
            "POST /v1/lotes",
            "POST /v1/me/certificados",
            "POST /v1/me/webhook",
            "PUT /v1/me/logos/{documento}",
        ),
        "a credencial, conferida de novo antes de gravar",
    ),
    **dict.fromkeys(
        ("POST /v1/integracoes/brizu/atendimentos", "POST /v1/integracoes/dz23/vendas"),
        "os tratadores de erro do app e o endereço, para dar à falha a resposta de sempre; nada do pedido escolhe registro",
    ),
    **dict.fromkeys(
        ("POST /v1/tributario/venda/calcular", "POST /v1/tributario/devolucao/calcular"),
        "o corpo cru, que o processo do cálculo valida pelo modelo; nada é gravado nem procurado no banco",
    ),
    "POST /v1/emissoes/{invoice_id}/substituicao": "a `Idempotency-Key`, que a rota também declara",
    "PUT /v1/me/config-fiscal": "o tipo da credencial já autenticada",
    "POST /mcp": "o corpo JSON-RPC, conferido pelo `inputSchema` de cada ferramenta",
}

#: Módulos das dependências que leem o `Request` para achar e conferir a credencial.
LEEM_A_CREDENCIAL: Final = frozenset(
    {
        "app.api.admin_auth",
        "app.api.admin_operador",
        "app.api.deps",
        "app.api.v1.integra_contador",
        "app.consumidores.cota",
        "app.consumidores.deps",
        "app.core.texto_limpo",
        "app.rbac.deps",
    }
)


@dataclass(frozen=True, slots=True)
class Rota:
    nome: str
    dependant: Any
    no_contrato: bool


def rotas(servidas: Any, prefixo: str = "") -> Iterator[Rota]:
    """Tudo o que o roteador atende, por método, ou `*` na rota que atende a todos. Tipo de rota que este percurso não conhece
    é erro, nunca silêncio."""
    for contexto in iter_route_contexts(servidas):
        original = contexto.original_route
        caminho = prefixo + (contexto.path or "")
        if isinstance(original, Mount):
            if original.routes:
                yield from rotas(original.routes, caminho)
            else:
                yield Rota(f"GET {caminho}/*", None, no_contrato=False)
        elif isinstance(original, Route):
            for metodo in sorted(set(contexto.methods or ()) - {"HEAD"}) or ["*"]:
                yield Rota(
                    f"{metodo} {caminho}",
                    getattr(contexto, "dependant", None),
                    no_contrato=bool(contexto.include_in_schema) and not prefixo,
                )
        else:
            raise TypeError(f"{type(original).__name__} em {caminho}: ensine o inventário a ler")


def _dependencias(dependant: Any) -> Iterator[Any]:
    yield dependant
    for sub in dependant.dependencies:
        yield from _dependencias(sub)


def classe(rota: Rota) -> str:
    """A classe que as credenciais exigidas mostram; sem nenhuma, a rota é pública."""
    if rota.dependant is None:
        return PUBLICA
    todas = list(_dependencias(rota.dependant))
    chamadas = {d.call for d in todas}
    cabecalhos = {p.alias.lower() for d in todas for p in d.header_params}
    if consumidor_autenticado in chamadas:
        return CONSUMIDOR
    if {tenant_atual, sujeito_atual} & chamadas:
        return EMPRESA
    if {"x-admin-key", "x-admin-token", "authorization"} & cabecalhos:
        return PLATAFORMA
    return PUBLICA


# ---------------------------------------------------------------------------
# Decisão de cada campo
# ---------------------------------------------------------------------------

_ATAQUE: Final = "recurso: "
CABECALHOS: Final = {
    "authorization": "credencial",
    "x-api-key": "credencial",
    "x-admin-key": "credencial",
    "x-admin-token": "credencial",
    "if-none-match": "o ETag do que a própria rota responderia",
    "idempotency-key": "recurso: idempotencia",
}
#: O que o campo é para a rota. Fora desta lista, só `recurso: <caso>`, com o ataque em `tests/test_seguranca_bola.py`.
MOTIVOS: Final = {
    "numeracao": "numeração do documento da própria empresa",
    "pessoa": "pessoa ou inscrição que vai ao documento ou à consulta",
    "configuracao": "configuração que a própria empresa grava",
    "periodo": "data, período ou exercício",
    "lugar": "lugar ou endereço",
    "grupo": "grupo do leiaute, que o motor não monta ou confere pelo leiaute",
    "dado": "dado do leiaute ou da apuração",
    "leiaute": "valor, quantidade, texto ou código do leiaute",
    "endereco_publico": "endereço público do consumidor; inexistente e inativo dão a mesma resposta",
    "ja_achado": "a rota já achou o registro da empresa pelo caminho",
    "anotacao": "anotação do pedido, devolvida só a quem a gravou",
    "chave_propria": "chave do próprio documento, conferida com o conteúdo do pedido",
    "chave_citada": "chave citada: vai ao XML, e o motor não a procura no banco",
    "citado": "número citado no documento, que o motor não procura no banco",
    "protocolo": "protocolo do evento: a rota já achou o documento da empresa pela chave",
    "conteudo": "conteúdo conferido campo a campo pela rota, que já achou o documento da empresa",
    "arquivo": "arquivo enviado, lido por inteiro na empresa da chave",
    "parceiro": "corpo do parceiro, gravado na empresa da chave",
    "nsu": "posição da fila do autorizador, lida com o certificado da empresa",
    "credencial": "credencial da própria empresa, que esta rota cadastra",
    "receita": "dado da Receita: a consulta sai com a credencial e a procuração de quem chama",
    "parte": "identificação de pessoa, equipamento ou pagamento no leiaute",
    "plataforma": "operação de plataforma, com credencial administrativa",
    "autorizador": "filtro que o autorizador responde à credencial da empresa",
    "filtro": "filtro, página ou termo de busca em catálogo",
    "oauth": "resposta do provedor do OAuth",
}
#: O que pode escolher linha da empresa sem ser identificador dela: a competência e o município da própria configuração.
ESCOLHEM_A_PROPRIA_LINHA: Final = frozenset(
    {"periodo", "lugar", "plataforma", "endereco_publico", "ja_achado", "numeracao"}
)

#: `rotas`: os modelos do corpo de cada rota; `modelos`: a decisão de cada campo do modelo; `query`: a de cada parâmetro da
#: rota. O modelo que entra em rota nova é declarado nela outra vez, com os campos relidos.
_DECISOES: Final[dict[str, Any]] = json.loads(
    Path(__file__).with_name("seguranca_campos.json").read_text(encoding="utf-8")
)


def _por_campo(decisoes: dict[str, list[str]]) -> dict[str, str]:
    return {campo: decisao for decisao, campos in decisoes.items() for campo in campos}


CORPO: Final = {
    rota: {modelo: _por_campo(_DECISOES["modelos"][modelo]) for modelo in modelos}
    for rota, modelos in _DECISOES["rotas"].items()
}
QUERY: Final = {rota: _por_campo(decisoes) for rota, decisoes in _DECISOES["query"].items()}

#: Não apontam recurso: booleano, número com casas, data e lista fechada. Todo o resto precisa de decisão.
_FECHADOS: Final = (bool, float, Decimal, datetime.date, datetime.time, enum.Enum, AwareDatetime)


def _pode_identificar(parte: Any) -> bool:
    if typing.get_origin(parte) is typing.Literal or parte in (type(None), ...):
        return False
    return not (isinstance(parte, type) and issubclass(parte, _FECHADOS))


def _nomes(nome: str, definicao: FieldInfo) -> set[str]:
    """Os nomes por que o pedido pode trazer o campo."""
    opcoes = definicao.validation_alias or definicao.alias or nome
    partes = opcoes.choices if isinstance(opcoes, AliasChoices) else [opcoes]
    return {".".join(map(str, p.path)) if isinstance(p, AliasPath) else p for p in partes}


def _folhas(
    anotacao: Any, dono: str, nomes: set[str], vistos: set[Any]
) -> Iterator[tuple[str, str, Any]]:
    """(modelo, campo, tipo) de cada ponta do corpo que pode identificar algo."""
    for parte in _partes(anotacao):
        if isinstance(parte, type) and issubclass(parte, BaseModel):
            if parte not in vistos:
                vistos.add(parte)
                modelo = f"{parte.__module__.removeprefix('app.')}.{parte.__qualname__}"
                for campo, definicao in parte.model_fields.items():
                    yield from _folhas(
                        definicao.annotation, modelo, _nomes(campo, definicao), vistos
                    )
        elif _pode_identificar(parte):
            for nome in sorted(nomes):
                yield dono, nome, parte


def _do_corpo(rota: Rota, dependant: Any) -> Iterator[tuple[str, str, Any]]:
    for corpo in dependant.body_params:
        for anotacao in anotacoes_do_corpo(corpo):
            yield from _folhas(anotacao, rota.nome, {corpo.alias}, set())


def _da_query(dependant: Any) -> Iterator[tuple[str, Any]]:
    for parametro in dependant.query_params:
        for parte in _partes(parametro.field_info.annotation):
            if _pode_identificar(parte):
                yield parametro.alias, parte


def decidido(decisao: str | None, tipo: Any) -> bool:
    """UUID é sempre registro de alguém: não há motivo que o dispense do ataque."""
    if decisao is None or decisao.startswith(_ATAQUE):
        return decisao is not None
    return decisao == "plataforma" or (decisao in MOTIVOS and tipo is not uuid.UUID)


def identificadores(rota: Rota, catalogo: frozenset[str]) -> set[str]:
    """O que a rota recebe, em caminho ou query, que aponta recurso: ela precisa de caso de ataque."""
    achados = set()
    for dependant in _dependencias(rota.dependant) if rota.dependant else ():
        achados |= {p.alias for p in dependant.path_params} - catalogo
        achados |= {
            alias
            for alias, _ in _da_query(dependant)
            if QUERY.get(rota.nome, {}).get(alias) == f"{_ATAQUE}varredura"
        }
    return achados


def _acusar(rota: Rota) -> Iterator[str]:
    nome = rota.nome
    if nome not in DECLARADAS:
        yield f"{nome}: rota sem classe declarada (mostra {classe(rota)})"
    elif nome not in CREDENCIAL_DENTRO_DA_ROTA and classe(rota) != DECLARADAS[nome]:
        yield f"{nome}: declarada {DECLARADAS[nome]}, mostra {classe(rota)}"
    if not rota.no_contrato and nome not in FORA_DO_CONTRATO:
        yield f"{nome}: fora do OpenAPI sem declaração"
    if rota.dependant is None:
        return
    for dependant in _dependencias(rota.dependant):
        cru = dependant.request_param_name or dependant.websocket_param_name
        modulo = getattr(dependant.call, "__module__", "")
        propria = dependant is rota.dependant or modulo not in LEEM_A_CREDENCIAL
        if cru and propria and nome not in LEEM_O_PEDIDO:
            yield f"{nome}: lê o `Request` sem declarar o que tira dele"
        for alias, tipo in _da_query(dependant):
            if not decidido(QUERY.get(nome, {}).get(alias), tipo):
                yield f"{nome}: query `{alias}` sem decisão"
        for parametro in (*dependant.header_params, *dependant.cookie_params):
            if parametro.alias.lower() not in CABECALHOS:
                yield f"{nome}: cabeçalho `{parametro.alias}` sem decisão"
        for modelo, campo, tipo in _do_corpo(rota, dependant):
            if not decidido(CORPO.get(nome, {}).get(modelo, {}).get(campo), tipo):
                yield f"{nome}: corpo `{modelo}.{campo}` sem decisão"


def sem_decisao(servidas: Any) -> list[str]:
    """Toda rota sem classe e todo campo sem decisão, do que o app serve."""
    return sorted({acusada for rota in rotas(servidas) for acusada in _acusar(rota)})


def _decisoes() -> Iterator[tuple[str, str, str]]:
    """(rota, campo, decisão) de tudo o que foi declarado."""
    for rota, campos in QUERY.items():
        for campo, decisao in campos.items():
            yield rota, campo, decisao
    for rota, modelos in CORPO.items():
        for decididos in modelos.values():
            for campo, decisao in decididos.items():
                yield rota, campo, decisao


def do_caso(caso: str) -> set[tuple[str, str]]:
    """(rota, campo) que o ataque de nome `caso` precisa cobrir."""
    return {(rota, campo) for rota, campo, decisao in _decisoes() if decisao == _ATAQUE + caso}


def campos_do_corpo(rota: str) -> set[str]:
    return {campo for decididos in CORPO.get(rota, {}).values() for campo in decididos}


def decisoes(rota: str, campo: str) -> set[str]:
    return {decisao for r, c, decisao in _decisoes() if (r, c) == (rota, campo)}


def pode_escolher(decisao: str) -> bool:
    """A decisão admite que o campo escolha linha da empresa?"""
    return decisao.startswith(_ATAQUE) or decisao in ESCOLHEM_A_PROPRIA_LINHA


def casos_declarados() -> set[str]:
    """Os casos de ataque que as decisões citam."""
    citadas = {*CABECALHOS.values(), *(decisao for _, _, decisao in _decisoes())}
    return {d.removeprefix(_ATAQUE) for d in citadas if d.startswith(_ATAQUE)}


def campos_que_nao_existem(servidas: Any) -> set[str]:
    """Decisão que sobrou de rota, modelo ou campo removido: lista velha engana."""
    vivos, cabecalhos = set(), set()
    for rota in rotas(servidas):
        for dependant in _dependencias(rota.dependant) if rota.dependant else ():
            cabecalhos |= {p.alias.lower() for p in dependant.header_params}
            vivos |= {f"{rota.nome} ? {alias}" for alias, _ in _da_query(dependant)}
            vivos |= {f"{rota.nome} {m} {campo}" for m, campo, _ in _do_corpo(rota, dependant)}
    declarados = {f"{rota} ? {campo}" for rota, campos in QUERY.items() for campo in campos} | {
        f"{rota} {modelo} {campo}"
        for rota, modelos in CORPO.items()
        for modelo, campos in modelos.items()
        for campo in campos
    }
    usados = {modelo for modelos in CORPO.values() for modelo in modelos}
    return (
        (declarados - vivos)
        | (set(CABECALHOS) - cabecalhos)
        | (set(_DECISOES["modelos"]) - usados)
        | (set(MOTIVOS) - {decisao for _, _, decisao in _decisoes()})
    )
