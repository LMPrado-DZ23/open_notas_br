"""Guarda de compatibilidade do contrato `/v1`.

O `openapi.json` é o contrato que os ERPs consomem. Sem um retrato do que já foi publicado, remover
uma rota, um parâmetro ou um campo obrigatório passa no CI sem ninguém notar — e o cliente descobre
em produção.

Este teste compara o contrato atual com `tests/fixtures/openapi-baseline.json` e **reprova** o que
quebra cliente:

- rota ou método que existia e sumiu;
- parâmetro que sumiu, ou que passou de opcional para obrigatório;
- campo obrigatório do corpo que sumiu, ou corpo que deixou de existir;
- formato da resposta que mudou (ref ou tipo).

Adicionar rota, método ou campo opcional é permitido — é assim que o contrato evolui. Depois de uma
mudança intencional, regenere o retrato:

    ATUALIZAR_OPENAPI=1 pytest tests/test_contrato_compativel.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

RAIZ = Path(__file__).resolve().parent.parent
BASELINE = RAIZ / "tests" / "fixtures" / "openapi-baseline.json"
METODOS = ("get", "post", "put", "delete", "patch")


def _resolver(spec: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    if "$ref" in schema:
        nome = schema["$ref"].rsplit("/", 1)[-1]
        return spec["components"]["schemas"].get(nome, {})
    return schema


def resumir(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Retrato estável do contrato: só o que quebra cliente se mudar."""
    retrato: dict[str, dict[str, Any]] = {}
    for rota, operacoes in spec["paths"].items():
        if not rota.startswith("/v1/"):
            continue
        for metodo, operacao in operacoes.items():
            if metodo not in METODOS:
                continue
            parametros = sorted(
                [p["name"], p["in"], bool(p.get("required"))]
                for p in operacao.get("parameters", [])
            )

            corpo: list[str] = []
            request_body = operacao.get("requestBody")
            if request_body:
                midia = request_body["content"].get("application/json")
                if midia:
                    schema = _resolver(spec, midia["schema"])
                    corpo = sorted(schema.get("required", []))

            resposta = ""
            for codigo in ("200", "201"):
                if codigo not in operacao.get("responses", {}):
                    continue
                conteudo = operacao["responses"][codigo].get("content", {})
                midia = conteudo.get("application/json") or next(iter(conteudo.values()), None)
                if midia and "schema" in midia:
                    resposta = midia["schema"].get("$ref") or midia["schema"].get("type", "")
                break

            retrato[f"{metodo.upper()} {rota}"] = {
                "parametros": parametros,
                "corpo_obrigatorio": corpo,
                "resposta": resposta,
            }
    return retrato


def comparar(baseline: dict[str, dict[str, Any]], atual: dict[str, dict[str, Any]]) -> list[str]:
    """Lista de quebras de compatibilidade (vazia = compatível)."""
    problemas: list[str] = []

    for chave in sorted(set(baseline) - set(atual)):
        problemas.append(f"{chave}: rota/método removido")

    for chave in sorted(set(baseline) & set(atual)):
        antes, agora = baseline[chave], atual[chave]

        parametros_antes = {tuple(p[:2]): p[2] for p in antes["parametros"]}
        parametros_agora = {tuple(p[:2]): p[2] for p in agora["parametros"]}
        for nome in sorted(set(parametros_antes) - set(parametros_agora)):
            problemas.append(f"{chave}: parâmetro {nome[1]}={nome[0]} removido")
        for nome in sorted(set(parametros_antes) & set(parametros_agora)):
            if parametros_agora[nome] and not parametros_antes[nome]:
                problemas.append(f"{chave}: parâmetro {nome[1]}={nome[0]} virou obrigatório")

        obrigatorios_antes = set(antes["corpo_obrigatorio"])
        obrigatorios_agora = set(agora["corpo_obrigatorio"])
        for campo in sorted(obrigatorios_antes - obrigatorios_agora):
            problemas.append(f"{chave}: campo obrigatório {campo!r} saiu do corpo")

        if antes["resposta"] and antes["resposta"] != agora["resposta"]:
            problemas.append(
                f"{chave}: resposta mudou de {antes['resposta']!r} para {agora['resposta']!r}"
            )

    return problemas


def _baseline() -> dict[str, dict[str, Any]]:
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def test_contrato_atual_compativel_com_o_publicado() -> None:
    from app.main import criar_app

    atual = resumir(criar_app().openapi())

    if os.environ.get("ATUALIZAR_OPENAPI") == "1":
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        BASELINE.write_text(
            json.dumps(atual, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    problemas = comparar(_baseline(), atual)
    assert not problemas, (
        "mudança incompatível no contrato /v1 (quebraria cliente existente):\n- "
        + "\n- ".join(problemas)
    )


def test_guarda_reprova_rota_removida() -> None:
    """Meta-teste: se o guarda não reprovasse remoção, seria decoração."""
    baseline = _baseline()
    alguma = next(iter(baseline))
    sem_uma = {k: v for k, v in baseline.items() if k != alguma}

    problemas = comparar(baseline, sem_uma)

    assert any("removido" in p for p in problemas), problemas


def test_guarda_reprova_campo_obrigatorio_removido() -> None:
    baseline = _baseline()
    chave = next(k for k, v in baseline.items() if v["corpo_obrigatorio"])
    adulterado = json.loads(json.dumps(baseline))
    adulterado[chave]["corpo_obrigatorio"] = adulterado[chave]["corpo_obrigatorio"][1:]

    problemas = comparar(baseline, adulterado)

    assert any("obrigatório" in p for p in problemas), problemas
