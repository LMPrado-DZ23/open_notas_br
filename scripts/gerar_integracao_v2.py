"""Gera `docs/integrations/contrato-v2.md` a partir do código (ONB-001).

A página de integração do contrato v2 envelhecia escrita à mão: rota nova sem linha na tabela, código de erro
novo sem menção. Aqui tudo sai do que roda:

- **rotas**: o OpenAPI do app vivo (`criar_app().openapi()`), só `/v2`, com método, resumo e parâmetros;
- **corpos**: os campos de cada corpo de entrada (`requestBody` → schema), com tipo e obrigatoriedade;
- **erros**: os `CodigoErro` citados pelo código do v2 (`app/api/v2`, `app/contrato_v2`), com status e próxima
  ação do catálogo (`app/core/catalogo_erros.py`);
- **estados**: o vocabulário de `app/api/v2/documentos.py` (`ESTADOS_DOCUMENTO`) e o `Literal` do evento;
- **avisos**: os tipos de webhook que o código do v2 enfileira.

Uso:
    python -m scripts.gerar_integracao_v2            # imprime
    python -m scripts.gerar_integracao_v2 --apply    # grava
    python -m scripts.gerar_integracao_v2 --check    # falha (exit 1) se a página divergir — usado no gate
"""

from __future__ import annotations

import argparse
import re
import sys
import typing
from pathlib import Path
from typing import Any

RAIZ = Path(__file__).resolve().parent.parent
DESTINO = RAIZ / "docs" / "integrations" / "contrato-v2.md"
FONTES = ("app/api/v2", "app/contrato_v2", "app/webhooks/avisos.py")
METODOS = ("get", "post", "put", "delete", "patch")


def _arquivos() -> list[Path]:
    arquivos: list[Path] = []
    for fonte in FONTES:
        caminho = RAIZ / fonte
        arquivos.extend(sorted(caminho.rglob("*.py")) if caminho.is_dir() else [caminho])
    return arquivos


def _texto_fontes() -> str:
    return "\n".join(arquivo.read_text(encoding="utf-8") for arquivo in _arquivos())


def _tipo(spec: dict[str, Any], schema: dict[str, Any]) -> str:
    if "$ref" in schema:
        return schema["$ref"].rsplit("/", 1)[-1]
    if "enum" in schema:
        return " \\| ".join(f"`{valor}`" for valor in schema["enum"])
    if "anyOf" in schema:
        return " ou ".join(_tipo(spec, parte) for parte in schema["anyOf"])
    if schema.get("type") == "array":
        return f"lista de {_tipo(spec, schema.get('items', {}))}"
    if "const" in schema:
        return f"`{schema['const']}`"
    return str(schema.get("type", "objeto"))


def _rotas(spec: dict[str, Any]) -> list[str]:
    linhas = ["| Método | Rota | Para quê | Parâmetros |", "|---|---|---|---|"]
    for caminho, operacoes in sorted(spec["paths"].items()):
        if not caminho.startswith("/v2"):
            continue
        for metodo in METODOS:
            operacao = operacoes.get(metodo)
            if operacao is None:
                continue
            parametros = ", ".join(
                f"`{p['name']}` ({p['in']}{', obrigatório' if p.get('required') else ''})"
                for p in operacao.get("parameters", [])
                if p["name"] != "X-API-Key"
            )
            resumo = (operacao.get("summary") or "").replace("|", "\\|")
            linhas.append(f"| `{metodo.upper()}` | `{caminho}` | {resumo} | {parametros or '—'} |")
    return linhas


def _corpos(spec: dict[str, Any]) -> list[str]:
    linhas: list[str] = []
    vistos: set[str] = set()
    esquemas = spec["components"]["schemas"]
    for caminho, operacoes in sorted(spec["paths"].items()):
        if not caminho.startswith("/v2"):
            continue
        for metodo in METODOS:
            corpo = (operacoes.get(metodo) or {}).get("requestBody")
            if not corpo:
                continue
            nome = _tipo(spec, corpo["content"]["application/json"]["schema"])
            if nome in vistos:
                continue
            vistos.add(nome)
            schema = esquemas[nome]
            obrigatorios = set(schema.get("required", []))
            linhas += [
                "",
                f"### `{nome}` — `{metodo.upper()} {caminho}`",
                "",
                "| Campo | Tipo | Obrigatório |",
                "|---|---|---|",
            ]
            for campo, propriedade in schema.get("properties", {}).items():
                obrigatorio = "sim" if campo in obrigatorios else "não"
                linhas.append(f"| `{campo}` | {_tipo(spec, propriedade)} | {obrigatorio} |")
    return linhas


def _erros(fontes: str) -> list[str]:
    from app.core.catalogo_erros import CodigoErro, definicao

    citados = sorted(set(re.findall(r"CodigoErro\.([A-Z_]+)", fontes)))
    linhas = ["| Código | HTTP | `retryable` | Próxima ação |", "|---|---|---|---|"]
    for nome in citados:
        item = definicao(CodigoErro[nome])
        retry = "sim" if item.retryable else "não"
        acao = item.proxima_acao.replace("|", "\\|")
        linhas.append(f"| `{nome}` | {item.status} | {retry} | {acao} |")
    return linhas


def _estados() -> list[str]:
    from app.api.v2.documentos import ESTADOS_DOCUMENTO, EventoV2Out

    eventos = typing.get_args(EventoV2Out.model_fields["estado"].annotation)
    return [
        "**Documento:** " + ", ".join(f"`{e}`" for e in ESTADOS_DOCUMENTO) + ".",
        "",
        "**Evento:** " + ", ".join(f"`{e}`" for e in eventos) + ".",
    ]


def _avisos(fontes: str) -> list[str]:
    tipos = sorted(
        set(
            re.findall(
                r"[\"']((?:documento|evento|servico|certificado|contingencia|recebido)\.[a-z_]+)[\"']",
                fontes,
            )
        )
    )
    return [
        "Tipos de aviso enfileirados pelo código do v2: " + ", ".join(f"`{t}`" for t in tipos) + "."
    ]


def _processamento() -> list[str]:
    from app.contrato_v2.processamento import CAMPO

    return [
        f"## `{CAMPO}`",
        "",
        "**Todo** problema do `/v2` (`application/problem+json`) traz este booleano, inclusive o `404`, o `401`, o `422`,",
        "o `429` e o `500`. Fala da referência do pedido (no evento, da `idempotencia` dele).",
        "",
        "| Valor | O que quer dizer | O que fazer |",
        "|---|---|---|",
        "| `false` | há prova de que ela nunca foi recebida nesta conta e neste modelo, ou de que nada saiu | pode "
        "repetir **com a mesma referência** |",
        "| `true` | foi recebida, está em andamento, já existiu, ou não dá para provar | reconsultar antes de "
        "qualquer outro envio |",
        "",
        "Um pedido ainda a caminho não aparece na consulta: repetir com a mesma referência é seguro porque os dois se",
        "encontram na trava e viram um documento só. Com referência nova não há essa garantia.",
    ]


def montar() -> str:
    from app.main import criar_app

    spec = criar_app().openapi()
    fontes = _texto_fontes()
    partes = [
        "# Contrato v2 — página gerada do código",
        "",
        "> **Gerado** por `python -m scripts.gerar_integracao_v2 --apply`. Não edite à mão: o gate",
        "> (`scripts/check_ci.py`) falha quando esta página diverge do código.",
        "",
        "## Rotas",
        "",
        *_rotas(spec),
        "",
        "## Corpos de entrada",
        *_corpos(spec),
        "",
        "## Estados",
        "",
        *_estados(),
        "",
        "## Avisos de webhook",
        "",
        *_avisos(fontes),
        "",
        *_processamento(),
        "",
        "## Códigos de erro usados pelo v2",
        "",
        *_erros(fontes),
        "",
    ]
    return "\n".join(partes)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="grava a página")
    parser.add_argument("--check", action="store_true", help="falha se a página estiver defasada")
    args = parser.parse_args(argv)
    texto = montar()
    if args.apply:
        DESTINO.write_text(texto, encoding="utf-8")
        print(f"página gravada: {DESTINO}")
        return 0
    if args.check:
        atual = DESTINO.read_text(encoding="utf-8") if DESTINO.is_file() else ""
        if atual != texto:
            print(
                "docs/integrations/contrato-v2.md defasada: rode "
                "`python -m scripts.gerar_integracao_v2 --apply` e revise o diff",
                file=sys.stderr,
            )
            return 1
        print("página de integração do v2 confere com o código")
        return 0
    print(texto)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
