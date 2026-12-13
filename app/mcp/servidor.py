"""Protocolo MCP sobre HTTP (JSON-RPC 2.0, uma mensagem por requisição) e execução das ferramentas."""

from __future__ import annotations

import json
import re
from typing import Any, Final
from urllib.parse import quote

import httpx
from fastapi import FastAPI

from app.mcp.ferramentas import FERRAMENTAS, POR_NOME, Ferramenta
from app.versao import APP_VERSION

VERSOES: Final = ("2025-06-18", "2025-03-26")
PARSE, REQUISICAO_INVALIDA, METODO_INEXISTENTE, PARAMETROS = -32700, -32600, -32601, -32602
TIPOS: Final = {"string": str, "integer": int, "boolean": bool}
INSTRUCOES: Final = (
    "Ferramentas de leitura consultam a API com a sua credencial. Ferramenta de escrita só executa com "
    "`confirmar: true`, enviado depois de o usuário confirmar a ação."
)


def erro(codigo: int, mensagem: str, id_: Any = None) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": codigo, "message": mensagem}}


def _ferramenta_publica(ferramenta: Ferramenta) -> dict[str, Any]:
    return {
        "name": ferramenta.nome,
        "description": ferramenta.descricao,
        "inputSchema": ferramenta.esquema(),
        "annotations": {
            "readOnlyHint": not ferramenta.escrita,
            "destructiveHint": ferramenta.escrita,
        },
    }


def _problema_do_argumento(ferramenta: Ferramenta, argumentos: dict[str, Any]) -> str | None:
    """Primeiro problema dos argumentos contra o esquema da ferramenta, ou `None`."""
    esquema = ferramenta.esquema()
    propriedades = esquema["properties"]
    if extras := sorted(set(argumentos) - set(propriedades)):
        return f"argumento desconhecido: {', '.join(extras)}"
    # `confirmar` ausente não é argumento mal formado: é a escrita sem confirmação, que `chamar` recusa à parte.
    if faltando := [n for n in esquema["required"] if n not in argumentos and n != "confirmar"]:
        return f"argumento obrigatório ausente: {', '.join(faltando)}"
    for nome, valor in argumentos.items():
        regra = propriedades[nome]
        if not isinstance(valor, TIPOS[regra["type"]]) or (
            regra["type"] == "integer" and isinstance(valor, bool)
        ):
            return f"`{nome}` deve ser {regra['type']}"
        if "enum" in regra and valor not in regra["enum"]:
            return f"`{nome}` fora do domínio: {', '.join(map(str, regra['enum']))}"
        if "pattern" in regra and not re.fullmatch(regra["pattern"], str(valor)):
            return f"`{nome}` fora do formato {regra['pattern']}"
        if regra["type"] == "integer" and not (
            regra.get("minimum", valor) <= valor <= regra.get("maximum", valor)
        ):
            return f"`{nome}` fora do intervalo"
    return None


def _resultado(texto: str, *, com_erro: bool) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": texto}], "isError": com_erro}


def _recusa(codigo: str, detalhe: str) -> dict[str, Any]:
    return _resultado(
        json.dumps({"codigo": codigo, "detail": detalhe}, ensure_ascii=False), com_erro=True
    )


async def requisicao_interna(
    app: FastAPI,
    chave: str,
    metodo: str,
    caminho: str,
    *,
    consulta: dict[str, Any] | None = None,
    corpo: dict[str, Any] | None = None,
) -> httpx.Response:
    """Chama a própria API, em processo, com a credencial do chamador (nunca outra)."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://mcp.interno",
        headers={"X-API-Key": chave},
    ) as cliente:
        return await cliente.request(metodo, caminho, params=consulta, json=corpo)


async def chamar(app: FastAPI, chave: str, nome: str, argumentos: dict[str, Any]) -> dict[str, Any]:
    ferramenta = POR_NOME[nome]
    if problema := _problema_do_argumento(ferramenta, argumentos):
        return _recusa("ARGUMENTO_INVALIDO", problema)
    if ferramenta.escrita and argumentos.get("confirmar") is not True:
        return _recusa(
            "CONFIRMACAO_NECESSARIA",
            "ferramenta de escrita: peça a confirmação do usuário e repita com `confirmar: true`",
        )
    dados = {k: v for k, v in argumentos.items() if k != "confirmar"}
    caminho = ferramenta.caminho.format(
        **{k: quote(str(dados[k]), safe="") for k in ferramenta.no_caminho}
    )
    corpo = {k: dados[k] for k in ferramenta.no_corpo if k in dados}
    consulta = {
        k: v
        for k, v in dados.items()
        if k not in ferramenta.no_caminho and k not in ferramenta.no_corpo
    }
    resposta = await requisicao_interna(
        app,
        chave,
        ferramenta.metodo,
        caminho,
        consulta=None if ferramenta.escrita else consulta,
        corpo=corpo if ferramenta.escrita else None,
    )
    return _resultado(resposta.text, com_erro=resposta.status_code >= 400)


async def tratar(app: FastAPI, chave: str, mensagem: Any) -> dict[str, Any] | None:
    """Responde uma mensagem JSON-RPC; `None` para notificação (sem `id`), que não tem resposta."""
    if not isinstance(mensagem, dict) or mensagem.get("jsonrpc") != "2.0":
        return erro(REQUISICAO_INVALIDA, "mensagem JSON-RPC 2.0 inválida")
    metodo, id_, parametros = (
        mensagem.get("method"),
        mensagem.get("id"),
        mensagem.get("params") or {},
    )
    if not isinstance(metodo, str) or not isinstance(parametros, dict):
        return erro(REQUISICAO_INVALIDA, "method ou params inválidos", id_)
    if "id" not in mensagem:
        return None
    if metodo == "initialize":
        pedida = parametros.get("protocolVersion")
        return {
            "jsonrpc": "2.0",
            "id": id_,
            "result": {
                "protocolVersion": pedida if pedida in VERSOES else VERSOES[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "open_notas_br", "version": APP_VERSION},
                "instructions": INSTRUCOES,
            },
        }
    if metodo == "ping":
        return {"jsonrpc": "2.0", "id": id_, "result": {}}
    if metodo == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": id_,
            "result": {"tools": [_ferramenta_publica(f) for f in FERRAMENTAS]},
        }
    if metodo == "tools/call":
        nome, argumentos = parametros.get("name"), parametros.get("arguments") or {}
        if nome not in POR_NOME or not isinstance(argumentos, dict):
            return erro(PARAMETROS, "ferramenta desconhecida ou argumentos inválidos", id_)
        return {"jsonrpc": "2.0", "id": id_, "result": await chamar(app, chave, nome, argumentos)}
    return erro(METODO_INEXISTENTE, f"método não suportado: {metodo}", id_)
