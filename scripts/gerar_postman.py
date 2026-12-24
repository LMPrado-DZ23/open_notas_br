"""Gera a coleção Postman a partir do `openapi.json` versionado.

Por que gerar em vez de escrever à mão: coleção manual divergiu do contrato em todo projeto que
cresceu. Aqui a fonte é o próprio contrato, e `--check` reprova quando o arquivo commitado não
corresponde — então a coleção não pode envelhecer em silêncio.

Os corpos são **esqueletos derivados do schema** (string vazia, zero, lista vazia), não exemplos de
negócio: inventar CNPJ, valor ou município "de exemplo" produziria coleção que parece pronta e
falha no primeiro uso. Onde há `examples` no schema, eles são usados.

**Cabeçalhos da operação.** Vêm dos `parameters` (`in: header`) do próprio OpenAPI, sem lista de rotas: o
obrigatório entra ligado, com valor que funciona; o opcional entra desligado (`disabled: true`). O
`Idempotency-Key` leva a variável dinâmica `{{$guid}}` (36 caracteres, dentro dos limites do parâmetro). Quando o
corpo tem a `referencia` (v2: o cabeçalho tem de ser igual a ela, ou 422 `IDEMPOTENCIA_CABECALHO_DIVERGENTE`), o
par sai coerente: um script de pré-requisição grava o mesmo valor (32 caracteres, só letras e dígitos, que é o
formato da `referencia`) em `{{idempotency_key}}`, e cabeçalho e corpo o usam. `{{$guid}}` sozinho mudaria a cada
uso, e o par divergiria.

Uso:

    python -m scripts.gerar_postman            # grava docs/postman_collection.json
    python -m scripts.gerar_postman --check    # compara sem gravar (sai 1 se divergir)
"""

from __future__ import annotations

import json
import re
import sys
import uuid
from pathlib import Path
from typing import Any

RAIZ = Path(__file__).resolve().parents[1]
OPENAPI = RAIZ / "openapi.json"
DESTINO = RAIZ / "docs" / "postman_collection.json"

#: Valor de exemplo por tipo JSON Schema. Deliberadamente vazio/neutro: ver docstring do módulo.
_POR_TIPO: dict[str, Any] = {
    "string": "",
    "integer": 0,
    "number": 0,
    "boolean": False,
    "array": [],
    "object": {},
}


def _esqueleto(schema: dict[str, Any], *, profundidade: int = 0) -> Any:
    """Corpo mínimo que satisfaz a forma do schema. Não inventa dado de negócio."""
    if profundidade > 4:
        return {}

    if "example" in schema:
        return schema["example"]
    if schema.get("examples"):
        return schema["examples"][0]
    if "default" in schema:
        return schema["default"]

    for chave in ("allOf", "anyOf", "oneOf"):
        if schema.get(chave):
            return _esqueleto(schema[chave][0], profundidade=profundidade + 1)

    if "$ref" in schema:
        # Referência não resolvida aqui de propósito: quem chama resolve antes (ver `_resolver`).
        return {}

    tipo = schema.get("type")
    if tipo == "object" or "properties" in schema:
        return {
            nome: _esqueleto(prop, profundidade=profundidade + 1)
            for nome, prop in (schema.get("properties") or {}).items()
        }
    if tipo == "array":
        item = schema.get("items") or {}
        return [_esqueleto(item, profundidade=profundidade + 1)]
    return _POR_TIPO.get(tipo, "")


def _resolver(schema: dict[str, Any], componentes: dict[str, Any]) -> dict[str, Any]:
    """Resolve `$ref` de primeiro nível (os schemas deste projeto não são cíclicos).

    Corpo com mais de um formato (`oneOf` ou `anyOf`): o primeiro é o do contrato; os outros são os obsoletos, ainda
    aceitos.
    """
    schema = next(iter(schema.get("oneOf") or schema.get("anyOf") or ()), schema)
    if "$ref" not in schema:
        return schema
    nome = schema["$ref"].rsplit("/", 1)[-1]
    return componentes.get(nome, {})


#: Cabeçalhos que a coleção já manda em todas as requisições (a chave do tenant e o tipo do corpo).
_CABECALHOS_FIXOS = frozenset({"x-api-key", "content-type"})
#: O que a variável dinâmica `{{$guid}}` do Postman produz: 36 caracteres.
_TAMANHO_GUID = 36
#: Valor sem hífen do mesmo GUID (32 caracteres `[0-9a-f]`), para a `referencia` da v2.
_TAMANHO_REFERENCIA = 32
_SCRIPT_REFERENCIA = (
    'pm.variables.set("idempotency_key", pm.variables.replaceIn("{{$guid}}").replace(/-/g, ""));'
)


def _parametros_de_cabecalho(
    operacao: dict[str, Any], openapi: dict[str, Any]
) -> list[dict[str, Any]]:
    """Os `parameters` `in: header` da operação, com `$ref` resolvido (os do caminho já vêm mesclados em `construir`)."""
    componentes = (openapi.get("components") or {}).get("parameters") or {}
    achados: list[dict[str, Any]] = []
    for parametro in operacao.get("parameters") or []:
        if "$ref" in parametro:
            parametro = componentes.get(parametro["$ref"].rsplit("/", 1)[-1], {})
        if parametro.get("in") == "header":
            achados.append(parametro)
    return achados


def _com_parametros_do_caminho(
    operacao: dict[str, Any], do_caminho: list[dict[str, Any]], openapi: dict[str, Any]
) -> dict[str, Any]:
    """A operação com os `parameters` do caminho: cada par (`name`, `in`) vale uma vez, e o da operação prevalece."""
    componentes = (openapi.get("components") or {}).get("parameters") or {}

    def resolvido(parametro: dict[str, Any]) -> dict[str, Any]:
        if "$ref" in parametro:
            return componentes.get(parametro["$ref"].rsplit("/", 1)[-1], {})
        return parametro

    mesclados: dict[tuple[Any, Any], dict[str, Any]] = {}
    for parametro in [*do_caminho, *(operacao.get("parameters") or [])]:
        concreto = resolvido(parametro)
        mesclados[(concreto.get("name"), concreto.get("in"))] = concreto
    return {**operacao, "parameters": list(mesclados.values())}


def _limites(schema: dict[str, Any]) -> tuple[int, int | None]:
    """`minLength` e `maxLength` do parâmetro, inclusive quando o `anyOf` é (string | null)."""
    candidatos = [schema, *(schema.get("anyOf") or [])]
    minimo = max((c.get("minLength", 0) for c in candidatos), default=0)
    maximos = [c["maxLength"] for c in candidatos if "maxLength" in c]
    return minimo, (min(maximos) if maximos else None)


def _cabe(tamanho: int, schema: dict[str, Any]) -> bool:
    minimo, maximo = _limites(schema)
    return minimo <= tamanho and (maximo is None or tamanho <= maximo)


def _valor_do_cabecalho(
    nome: str,
    schema: dict[str, Any],
    *,
    obrigatorio: bool,
    pareado: bool,
    variaveis: dict[str, str],
) -> str:
    """Valor que funciona: dinâmico para a chave de idempotência; exemplo/padrão/enum quando o schema traz."""
    if nome.lower() == "idempotency-key":
        if pareado:
            assert _cabe(_TAMANHO_REFERENCIA, schema), f"{nome}: 32 caracteres fora dos limites"
            return "{{idempotency_key}}"
        assert _cabe(_TAMANHO_GUID, schema), f"{nome}: o `{{{{$guid}}}}` (36) fora dos limites"
        return "{{$guid}}"
    for candidato in (schema, *(schema.get("anyOf") or [])):
        if "example" in candidato:
            return str(candidato["example"])
        if "default" in candidato and candidato["default"] is not None:
            return str(candidato["default"])
        if candidato.get("enum"):
            return str(candidato["enum"][0])
    if not obrigatorio:
        return ""  # desligado: quem ligar preenche
    # Obrigatório sem valor conhecido: uma variável da coleção, para quem importa preencher uma vez só.
    variavel = re.sub(r"[^a-z0-9]+", "_", nome.lower()).strip("_")
    variaveis.setdefault(variavel, "")
    return "{{" + variavel + "}}"


def _cabecalhos_da_operacao(
    operacao: dict[str, Any],
    openapi: dict[str, Any],
    *,
    pareado: bool,
    variaveis: dict[str, str],
) -> list[dict[str, Any]]:
    cabecalhos: list[dict[str, Any]] = []
    for parametro in _parametros_de_cabecalho(operacao, openapi):
        nome = parametro["name"]
        if nome.lower() in _CABECALHOS_FIXOS:
            continue
        schema = parametro.get("schema") or {}
        item: dict[str, Any] = {
            "key": nome,
            "value": _valor_do_cabecalho(
                nome,
                schema,
                obrigatorio=bool(parametro.get("required")),
                pareado=pareado,
                variaveis=variaveis,
            ),
        }
        if parametro.get("description"):
            item["description"] = parametro["description"]
        if not parametro.get("required"):
            item["disabled"] = True
        cabecalhos.append(item)
    return cabecalhos


def _cabecalhos() -> list[dict[str, Any]]:
    return [
        {
            "key": "X-API-Key",
            "value": "{{api_key}}",
            "description": "Chave do tenant. Deriva o tenant — nunca envie tenant_id no corpo.",
        },
        {"key": "Content-Type", "value": "application/json"},
    ]


def _requisicao(
    metodo: str,
    caminho: str,
    operacao: dict[str, Any],
    openapi: dict[str, Any],
    variaveis: dict[str, str],
) -> dict[str, Any]:
    componentes = (openapi.get("components") or {}).get("schemas") or {}
    caminho_postman = "{{base_url}}" + caminho
    corpo = (operacao.get("requestBody") or {}).get("content", {}).get("application/json")
    schema_do_corpo = _resolver((corpo or {}).get("schema") or {}, componentes) if corpo else {}
    # A `referencia` do corpo e a `Idempotency-Key` são o mesmo valor (v2): o par sai coerente.
    pareado = "referencia" in (schema_do_corpo.get("properties") or {}) and any(
        p["name"].lower() == "idempotency-key" for p in _parametros_de_cabecalho(operacao, openapi)
    )
    itens: dict[str, Any] = {
        "name": operacao.get("summary") or f"{metodo.upper()} {caminho}",
        "request": {
            "method": metodo.upper(),
            "header": [
                *_cabecalhos(),
                *_cabecalhos_da_operacao(operacao, openapi, pareado=pareado, variaveis=variaveis),
            ],
            "url": {
                "raw": caminho_postman,
                "host": ["{{base_url}}"],
                "path": [parte for parte in caminho.split("/") if parte],
            },
            "description": (operacao.get("description") or "").strip(),
        },
    }

    if corpo:
        esqueleto = _esqueleto(schema_do_corpo)
        if pareado and isinstance(esqueleto, dict):
            esqueleto["referencia"] = "{{idempotency_key}}"
        itens["request"]["body"] = {
            "mode": "raw",
            "raw": json.dumps(esqueleto, ensure_ascii=False, indent=2),
            "options": {"raw": {"language": "json"}},
        }
    if pareado:
        itens["event"] = [
            {
                "listen": "prerequest",
                "script": {"type": "text/javascript", "exec": [_SCRIPT_REFERENCIA]},
            }
        ]
    return itens


def construir(openapi: dict[str, Any]) -> dict[str, Any]:
    pastas: dict[str, list[dict[str, Any]]] = {}
    variaveis_extras: dict[str, str] = {}

    for caminho, operacoes in sorted((openapi.get("paths") or {}).items()):
        for metodo, operacao in operacoes.items():
            if metodo.lower() not in {"get", "post", "put", "patch", "delete"}:
                continue
            etiquetas = operacao.get("tags") or ["outros"]
            pasta = etiquetas[0]
            pastas.setdefault(pasta, []).append(
                _requisicao(
                    metodo,
                    caminho,
                    _com_parametros_do_caminho(
                        operacao, operacoes.get("parameters") or [], openapi
                    ),
                    openapi,
                    variaveis_extras,
                )
            )

    return {
        "info": {
            "_postman_id": str(uuid.uuid5(uuid.NAMESPACE_URL, "open-notas-br/collection")),
            "name": "open_notas_br",
            "description": (
                "Coleção gerada por `python -m scripts.gerar_postman` a partir de `openapi.json`.\n"
                "Não edite à mão: `--check` reprova quando diverge do contrato.\n"
                "Os corpos são esqueletos derivados do schema (string vazia, zero) — preencha com "
                "dado real. Variáveis: `base_url` e `api_key`."
            ),
            "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
        },
        "variable": [
            {"key": "base_url", "value": "http://127.0.0.1:8081"},
            {"key": "api_key", "value": ""},
            *({"key": chave, "value": valor} for chave, valor in sorted(variaveis_extras.items())),
        ],
        "item": [{"name": pasta, "item": itens} for pasta, itens in sorted(pastas.items())],
    }


def gerar() -> str:
    openapi = json.loads(OPENAPI.read_text(encoding="utf-8"))
    return json.dumps(construir(openapi), ensure_ascii=False, indent=2) + "\n"


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    conteudo = gerar()

    if "--check" in argv:
        atual = DESTINO.read_text(encoding="utf-8") if DESTINO.exists() else ""
        if atual != conteudo:
            print(
                f"{DESTINO.relative_to(RAIZ)} diverge do contrato. "
                "Rode: python -m scripts.gerar_postman",
                file=sys.stderr,
            )
            return 1
        print(f"{DESTINO.relative_to(RAIZ)} em dia com o contrato")
        return 0

    DESTINO.parent.mkdir(parents=True, exist_ok=True)
    DESTINO.write_text(conteudo, encoding="utf-8")
    print(f"colecao gravada em {DESTINO.relative_to(RAIZ)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
