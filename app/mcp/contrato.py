"""Contrato público do servidor MCP: o que outro MCP ou agente pode assumir sem ler o código (V7 §10.7).

Sai do código (`app.mcp.ferramentas`, `app.mcp.servidor`) e do OpenAPI vivo, e fica versionado em
`docs/MCP-CONTRATO.json`. `python -m scripts.gerar_contrato_mcp --check` reprova o gate quando o arquivo e o código
divergem: ferramenta nova, argumento novo, escopo ou formato de resposta mudado aparecem no diff do PR.

`contrato` sobe quando uma mudança quebra quem já usa (ferramenta removida ou renomeada, argumento obrigatório novo,
formato de resposta diferente); acréscimo compatível não muda o número.
"""

from __future__ import annotations

from typing import Any, Final

from app.mcp.ferramentas import FERRAMENTAS, Ferramenta
from app.mcp.servidor import CAPACIDADES, NOME_SERVIDOR, VERSOES, ferramenta_publica

VERSAO_CONTRATO: Final = 1
FORMATOS_DE_RESPOSTA: Final = {
    "json": (
        "`content[0]` é texto com o corpo JSON da rota, como a API o devolve; `isError` é verdadeiro quando a rota "
        "responde 4xx ou 5xx, ou quando o servidor MCP recusa antes da rota (corpo `{codigo, detail}`)."
    ),
    "pdf": (
        "Com a rota em 200: `content[0]` é texto JSON `{media_type, bytes, sha256}` e `content[1]` é um recurso "
        "embutido (`type: resource`) com `mimeType` e o PDF em `blob` (base64). Fora do 200, como `json`."
    ),
}
RECUSAS_DO_SERVIDOR: Final = {
    "ARGUMENTO_INVALIDO": "argumento fora do `inputSchema`, ou chave de idempotência ausente; nada chega à rota",
    "ESCOPO_INSUFICIENTE": "a credencial não tem o escopo da rota da ferramenta; nada chega à rota",
    "CONFIRMACAO_INVALIDA": "token vencido, já usado, de outra credencial ou de outros argumentos",
    "CONFIRMACAO_INDISPONIVEL": "sem Redis para guardar a confirmação; a escrita falha fechada",
}


def _nome(esquema: dict[str, Any]) -> str | None:
    """Nome do componente do OpenAPI (`DocumentoV2Out`), também em lista (`lista de EventoV2Out`).

    Corpo com alternativas (`oneOf`): a primeira, que é a do contrato atual.
    """
    esquema = esquema.get("oneOf", [esquema])[0]
    if referencia := esquema.get("$ref"):
        return str(referencia).rsplit("/", 1)[-1]
    if esquema.get("type") == "array" and (item := _nome(esquema.get("items", {}))):
        return f"lista de {item}"
    return None


def _resposta_da_rota(operacao: dict[str, Any]) -> dict[str, Any]:
    """O 2xx documentado da rota (o primeiro com corpo): status, media type e o esquema do OpenAPI."""
    sucessos = sorted(codigo for codigo in operacao["responses"] if codigo.startswith("2"))
    status = next((c for c in sucessos if operacao["responses"][c].get("content")), sucessos[0])
    conteudo = operacao["responses"][status].get("content", {})
    media_type = next(iter(conteudo), None)
    return {
        "status": int(status),
        "media_type": media_type,
        "esquema": _nome(conteudo[media_type].get("schema", {})) if media_type else None,
    }


def _ferramenta(ferramenta: Ferramenta, openapi: dict[str, Any]) -> dict[str, Any]:
    operacao = openapi["paths"][ferramenta.caminho][ferramenta.metodo.lower()]
    corpo = operacao.get("requestBody", {}).get("content", {}).get("application/json", {})
    publica = ferramenta_publica(ferramenta)
    return {
        "nome": ferramenta.nome,
        "descricao": ferramenta.descricao,
        "rota": f"{ferramenta.metodo} {ferramenta.caminho}",
        "valores_fixos": {"caminho": ferramenta.caminho_fixo, "corpo": ferramenta.corpo_fixo},
        "corpo_da_rota": _nome(corpo.get("schema", {})),
        "escopos": list(ferramenta.escopos()),
        "escrita": ferramenta.escrita,
        "confirmacao_em_duas_etapas": ferramenta.escrita,
        "idempotencia": (
            {
                "argumento": ferramenta.idempotencia,
                "cabecalho": "Idempotency-Key" if ferramenta.cabecalho_idempotencia else None,
            }
            if ferramenta.idempotencia
            else None
        ),
        "annotations": publica["annotations"],
        "inputSchema": publica["inputSchema"],
        "resposta": {"formato": ferramenta.resposta, "rota": _resposta_da_rota(operacao)},
    }


def contrato(openapi: dict[str, Any]) -> dict[str, Any]:
    """O contrato inteiro, determinístico (mesma entrada, mesmo JSON)."""
    return {
        "contrato": VERSAO_CONTRATO,
        "servidor": NOME_SERVIDOR,
        "transporte": "HTTP: POST /mcp, JSON-RPC 2.0, uma mensagem por requisição, credencial em X-API-Key",
        "protocolVersion": {"proposta": VERSOES[0], "aceitas": list(VERSOES)},
        "capabilities": CAPACIDADES,
        "formatos_de_resposta": FORMATOS_DE_RESPOSTA,
        "recusas_do_servidor": RECUSAS_DO_SERVIDOR,
        "ferramentas": [_ferramenta(ferramenta, openapi) for ferramenta in FERRAMENTAS],
    }


__all__ = ["VERSAO_CONTRATO", "contrato"]
