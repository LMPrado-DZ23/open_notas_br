"""O compose repassa à aplicação toda variável que o `.env.example` documenta.

Variável fora do `environment` não chega ao contêiner: quem a preenche no `.env` acha que ligou uma proteção (login por
token, limite de requisições, administração) e a API sobe com o padrão, sem aviso. O teste lê o compose e reprova a
esquecida. Quem confere o que o Docker faz com a variável sem valor é `docker compose config`, à mão.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from app.core.config import Settings

RAIZ = Path(__file__).resolve().parent.parent
SERVICOS_DA_APLICACAO = ("migrate", "api", "worker")

#: Fora do repasse, com o motivo.
FORA = {
    "API_HOST": "fixado no comando do serviço `api` (0.0.0.0 dentro do contêiner)",
    "API_PORT": "fixado no comando do serviço `api` (8080), que a publicação de porta usa",
    "API_HOST_PORT": "porta do host, lida pelo próprio compose",
    "POSTGRES_HOST_PORT": "porta do host, lida pelo próprio compose",
    "REDIS_HOST_PORT": "porta do host, lida pelo próprio compose",
}


def _documentadas(texto: str) -> set[str]:
    return set(re.findall(r"^([A-Z][A-Z0-9_]*)=", texto, re.M))


def _esquecidas(compose: dict[str, Any], documentadas: set[str]) -> dict[str, list[str]]:
    return {
        servico: faltam
        for servico in SERVICOS_DA_APLICACAO
        if (
            faltam := sorted(
                documentadas - set(FORA) - set(compose["services"][servico]["environment"])
            )
        )
    }


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    lido: dict[str, Any] = yaml.safe_load((RAIZ / "docker-compose.yml").read_text("utf-8"))
    return lido


def test_toda_variavel_documentada_chega_a_aplicacao(compose) -> None:
    documentadas = _documentadas((RAIZ / ".env.example").read_text("utf-8"))

    assert _esquecidas(compose, documentadas) == {}
    assert set(FORA) <= documentadas, "exceção que o `.env.example` não tem mais"


def test_o_compose_nao_repassa_variavel_que_a_aplicacao_nao_le(compose) -> None:
    conhecidas = {campo.upper() for campo in Settings.model_fields}

    assert set(compose["x-app-env"]) - conhecidas == set()


def test_valor_no_compose_so_repete_o_nome_da_propria_variavel(compose) -> None:
    """`A: ${B}` ou um valor fixo faria a variável do operador não valer."""
    trocadas = {
        nome: valor
        for nome, valor in compose["x-app-env"].items()
        if valor is not None and not re.fullmatch(rf"\$\{{{nome}(:-[^}}]*)?\}}", str(valor))
    }

    assert trocadas == {}


def test_a_analise_enxerga_a_variavel_esquecida(compose) -> None:
    ambiente = {k: v for k, v in compose["x-app-env"].items() if k != "OIDC_ISSUER"}
    servicos = {s: {"environment": ambiente} for s in SERVICOS_DA_APLICACAO}

    assert _esquecidas({"services": servicos}, {"OIDC_ISSUER", "API_HOST"}) == {
        servico: ["OIDC_ISSUER"] for servico in SERVICOS_DA_APLICACAO
    }
