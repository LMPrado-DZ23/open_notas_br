"""O contrato publicado: OpenAPI, `llms.txt` e a referência em Markdown (V7 §10.7).

Nada aqui é escrito à mão: rota nova, parâmetro novo ou resumo alterado entram no texto na próxima geração, e
`scripts/gerar_llms.py --check` reprova o gate quando os arquivos versionados divergem do que a API publica.

Quem gera são os scripts e o CI, a partir do OpenAPI do código. A API só entrega os arquivos versionados (`publicado`), que
vão na imagem.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any, Final

RAIZ: Final = Path(__file__).resolve().parent.parent
OPENAPI: Final = "openapi.json"
LLMS: Final = "llms.txt"
REFERENCIA: Final = "docs/API.md"

METODOS: Final = ("get", "post", "put", "patch", "delete")
#: Parâmetro que toda rota autenticada repete; vai para a seção de autenticação, não para cada tabela.
CABECALHO_DE_CHAVE: Final = "X-API-Key"


@cache
def publicado(arquivo: str) -> str:
    """O arquivo versionado, lido uma vez por processo; o OpenAPI sai compacto, sem a indentação do repositório."""
    texto = (RAIZ / arquivo).read_text(encoding="utf-8")
    if arquivo == OPENAPI:
        return json.dumps(json.loads(texto), ensure_ascii=False, separators=(",", ":"))
    return texto


def carregar() -> None:
    """Lê os três na partida do processo. Arquivo ausente impede a subida, em vez de virar erro no primeiro pedido."""
    for arquivo in (OPENAPI, LLMS, REFERENCIA):
        publicado(arquivo)


def _operacoes(esquema: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    return [
        (metodo.upper(), caminho, operacao)
        for caminho, item in esquema["paths"].items()
        for metodo, operacao in item.items()
        if metodo in METODOS
    ]


def _por_area(esquema: dict[str, Any]) -> dict[str, list[tuple[str, str, dict[str, Any]]]]:
    areas: dict[str, list[tuple[str, str, dict[str, Any]]]] = {}
    for metodo, caminho, operacao in _operacoes(esquema):
        areas.setdefault((operacao.get("tags") or ["geral"])[0], []).append(
            (metodo, caminho, operacao)
        )
    return dict(sorted(areas.items()))


def _tipo(schema: dict[str, Any]) -> str:
    if "$ref" in schema:
        return str(schema["$ref"]).rsplit("/", 1)[-1]
    if "anyOf" in schema or "oneOf" in schema:
        alternativas = schema.get("anyOf") or schema["oneOf"]
        partes = [_tipo(parte) for parte in alternativas if parte.get("type") != "null"]
        return " ou ".join(partes) or "null"
    if schema.get("type") == "array":
        return f"lista de {_tipo(schema.get('items', {}))}"
    if "enum" in schema:
        return "|".join(map(str, schema["enum"]))
    return str(schema.get("type", "objeto"))


def _celula(texto: str | None) -> str:
    return " ".join((texto or "").split()).replace("|", "\\|")


def _corpo(operacao: dict[str, Any]) -> str | None:
    conteudo = (operacao.get("requestBody") or {}).get("content", {})
    return next(
        (f"`{tipo}`: {_tipo(detalhe.get('schema', {}))}" for tipo, detalhe in conteudo.items()),
        None,
    )


def markdown_da_api(esquema: dict[str, Any]) -> str:
    info = esquema["info"]
    linhas = [
        f"# {info['title']} — referência da API {info['version']}",
        "",
        "> Gerado do OpenAPI por `python -m scripts.gerar_llms`; não edite à mão.",
        "",
        f"Toda rota autenticada exige o header `{CABECALHO_DE_CHAVE}` com a credencial do tenant ou do "
        "consumidor; o escopo da credencial vale em cada rota. Esquemas completos em `/openapi.json`.",
        "",
    ]
    for area, operacoes in _por_area(esquema).items():
        linhas += [f"## {area}", ""]
        for metodo, caminho, operacao in operacoes:
            linhas += [f"### `{metodo} {caminho}`", "", _celula(operacao.get("summary")), ""]
            parametros = [
                p for p in operacao.get("parameters", []) if p["name"] != CABECALHO_DE_CHAVE
            ]
            if parametros:
                linhas += [
                    "| Parâmetro | Em | Obrigatório | Tipo | Descrição |",
                    "|---|---|---|---|---|",
                ]
                linhas += [
                    f"| `{p['name']}` | {p['in']} | {'sim' if p.get('required') else 'não'} | "
                    f"{_celula(_tipo(p.get('schema', {})))} | {_celula(p.get('description'))} |"
                    for p in parametros
                ]
                linhas.append("")
            if corpo := _corpo(operacao):
                linhas += [f"Corpo: {corpo}", ""]
            linhas += [
                f"- `{codigo}`: {_celula(resposta.get('description'))}"
                for codigo, resposta in operacao.get("responses", {}).items()
            ]
            linhas.append("")
    return "\n".join(linhas).rstrip() + "\n"


def llms_txt(esquema: dict[str, Any]) -> str:
    info = esquema["info"]
    resumo = _celula(info.get("description", "").strip().split("\n\n", 1)[0])
    linhas = [
        f"# {info['title']}",
        "",
        f"> {resumo}",
        "",
        f"API HTTP versão {info['version']}. Autenticação: header `{CABECALHO_DE_CHAVE}`. O servidor MCP "
        "(`POST /mcp`) usa a mesma credencial e os mesmos escopos e lista só as ferramentas que eles alcançam; "
        "ferramenta de escrita exige o token de confirmação de duas etapas e fica na trilha de auditoria. "
        "Contrato das ferramentas: `docs/MCP-CONTRATO.json`.",
        "",
        "## Documentação",
        "",
        "- [Referência da API em Markdown](/api.md): rotas, parâmetros e respostas, gerada do OpenAPI",
        "- [OpenAPI](/openapi.json): esquema completo",
        "",
    ]
    for area, operacoes in _por_area(esquema).items():
        linhas += [f"## {area}", ""]
        linhas += [
            f"- `{metodo} {caminho}`: {_celula(operacao.get('summary'))}"
            for metodo, caminho, operacao in operacoes
        ]
        linhas.append("")
    return "\n".join(linhas).rstrip() + "\n"
