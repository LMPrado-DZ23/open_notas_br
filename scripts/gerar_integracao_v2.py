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
import json
import re
import sys
import typing
from pathlib import Path
from typing import Any

RAIZ = Path(__file__).resolve().parent.parent
DESTINO = RAIZ / "docs" / "integrations" / "contrato-v2.md"
FONTES = (
    "app/api/v2",
    "app/contrato_v2",
    "app/webhooks/avisos.py",
    "app/contingencia/regularizacao_nfce.py",
)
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
    for caminho, operacoes in sorted(spec["paths"].items()):
        if not caminho.startswith("/v2"):
            continue
        for metodo in METODOS:
            corpo = (operacoes.get(metodo) or {}).get("requestBody")
            if not corpo:
                continue
            raiz = corpo["content"]["application/json"]["schema"]
            for parte in raiz.get("anyOf") or [raiz]:
                nome = _tipo(spec, parte)
                if nome not in vistos:
                    vistos.add(nome)
                    linhas += _corpo(spec, nome, f"{metodo.upper()} {caminho}")
    return linhas


def _corpo(spec: dict[str, Any], nome: str, rota: str) -> list[str]:
    """Um formato de corpo: os campos, o exemplo publicado no OpenAPI e, se for obsoleto, a descrição que o diz."""
    schema = spec["components"]["schemas"][nome]
    obrigatorios = set(schema.get("required", []))
    linhas = ["", f"### `{nome}` — `{rota}`", ""]
    if schema.get("deprecated"):
        linhas += [f"{schema['description']}.", ""]
    linhas += ["| Campo | Tipo | Obrigatório |", "|---|---|---|"]
    for campo, propriedade in schema.get("properties", {}).items():
        obrigatorio = "sim" if campo in obrigatorios else "não"
        linhas.append(f"| `{campo}` | {_tipo(spec, propriedade)} | {obrigatorio} |")
    if "example" in schema:
        exemplo = json.dumps(schema["example"], ensure_ascii=False, indent=2)
        linhas += ["", "```json", *exemplo.splitlines(), "```"]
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
                # Só o que vai no `tipo_evento` do aviso: capacidade e ação de auditoria têm a mesma forma.
                r"(?:tipo_evento\"?|AVISO_\w+)\s*[=,]\s*\"([a-z]+\.[a-z_]+)\"",
                fontes,
            )
        )
    )
    return [
        "Tipos de aviso enfileirados pelo código do v2: " + ", ".join(f"`{t}`" for t in tipos) + "."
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
        "## Limites da distribuição DF-e",
        "",
        "- `nsu_inicial` (`POST /v2/recebidos/configurar`) é declaração do cliente. Acima do que o AN tem, a negativa",
        "  aparece em `nsu_inicial_negado`. Um número acima do real que o AN nunca chegue a negar (a fila passou dele",
        "  antes da primeira consulta) não é detectável: os documentos até ele não vêm pela distribuição.",
        "- Depois de uma negativa, declarar um número menor a suspende; declarar em seguida outro acima do que o AN",
        "  informou a traz de volta sem nova consulta. Consulte entre as duas declarações para o controle saber até onde o",
        "  AN já tem.",
        "- Um intervalo pulado se busca um NSU por vez (20 por hora, só os últimos 90 dias); o que o AN não entrega mais",
        "  fica no intervalo, e o controle não afirma `completo`.",
        "- A sequência de NSU é por tenant, e o AN a controla por CNPJ: com dois tenants no mesmo CNPJ, um deles pode não",
        "  receber nada pela distribuição.",
        "",
        "## Mudança de contrato no `/v1` (`POST /v1/nfe/dfe/consultar`)",
        "",
        "`nsu` (consNSU) e `chave` gravam o documento e **não andam mais `ultimo_nsu`**. Quem fazia laço com",
        "`nsu = ultimo_nsu + 1` passa a receber sempre o mesmo número. Siga a fila com `ult_nsu = ultimo_nsu`",
        "(distNSU), enquanto `deve_continuar`; use `nsu` só para os números de `lacunas` e `intervalos_pulados`.",
        "",
        "O NSU é do interessado (o CNPJ do A1 ativo) e do ambiente. Cursor, `max_nsu`, lacunas, intervalos pulados,",
        "intervalo mínimo entre consultas e `barrado_desde` valem para esse par. `GET /v1/nfe/dfe/controle` mostra o do",
        "CNPJ do A1 ativo, no ambiente consultado por último, ou no de `?ambiente=1|2`. `GET /v1/nfe/dfe/recebidos`",
        "lista os documentos de todos os pares do tenant; dois documentos podem ter o mesmo `nsu`.",
        "O tenant de antes dessa separação vê o `ultimo_nsu` antigo até o primeiro `ult_nsu` aceito; esse aceite, de um",
        "par, zera a vista dos outros que ainda não têm cursor: quem usa dois pares parte, em cada um, do último NSU que",
        "guardou. Na consulta por `chave`, o documento sem `NSU` é gravado com `000000000000000` (sem número) e se lê por",
        "`GET /v1/nfe/dfe/recebidos?chave=`, que traz todos os documentos da chave. Na consulta por `nsu`, o documento",
        "único sem `NSU` é gravado com o número pedido.",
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
