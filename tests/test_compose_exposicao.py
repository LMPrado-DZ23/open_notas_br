"""Compose sem banco e Redis expostos fora do host (V7 §11).

Publicar `5432`/`6379` sem IP escuta em **todas** as interfaces: o PostgreSQL com a senha de desenvolvimento e o
Redis sem senha ficam ao alcance de qualquer máquina da rede. O teste lê o compose e exige o loopback em toda
porta publicada de banco ou Redis; a publicação da API é conferida em `tests/test_onb_plataforma.py` (ONB-074).

Não prova: o firewall do host nem o que um operador faz ao copiar o compose para outro ambiente.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

RAIZ = Path(__file__).resolve().parent.parent
LOOPBACK = {"127.0.0.1", "[::1]", "::1", "localhost"}
IMAGENS_DE_DADOS = re.compile(r"(?:^|/)(?:postgres|postgis|redis|valkey|keydb|pgbouncer)(?::|$|-)")
PORTAS_DE_DADOS = {"5432", "6379"}
_VARIAVEL = re.compile(r"\$\{[^}]*\}")
_PORTA = re.compile(
    r"^(?:(?P<ip>\[[0-9a-fA-F:]+\]|[^:\[\]]+):)?(?:(?P<publicada>[^:]+):)?(?P<alvo>[^:/]+)(?:/\w+)?$"
)


def _arquivos_de_compose() -> list[Path]:
    achados = [
        caminho
        for padrao in (
            "docker-compose*.yml",
            "docker-compose*.yaml",
            "compose*.yml",
            "compose*.yaml",
        )
        for caminho in RAIZ.rglob(padrao)
        if not {".venv", ".cache", "node_modules", ".git", "worktrees"}
        & set(caminho.relative_to(RAIZ).parts)
    ]
    return sorted(set(achados))


def _porta_publicada(porta: Any) -> tuple[str | None, str]:
    """`(ip, porta do contêiner)` de uma entrada de `ports`, na sintaxe curta ou na longa."""
    if isinstance(porta, dict):
        return porta.get("host_ip"), str(porta.get("target"))
    # `${PORTA:-55434}` tem `:` dentro; vira um nome simples antes de separar os campos.
    texto = _VARIAVEL.sub("VARIAVEL", str(porta))
    correspondencia = _PORTA.match(texto)
    assert correspondencia, f"porta fora do formato esperado: {texto!r}"
    return correspondencia.group("ip"), correspondencia.group("alvo")


def _servicos_de_dados(compose: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        nome: servico
        for nome, servico in compose.get("services", {}).items()
        if IMAGENS_DE_DADOS.search(str(servico.get("image", "")))
        or PORTAS_DE_DADOS & {_porta_publicada(p)[1] for p in servico.get("ports", [])}
    }


def _violacoes(compose: dict[str, Any]) -> list[str]:
    erros: list[str] = []
    for nome, servico in _servicos_de_dados(compose).items():
        if servico.get("network_mode") == "host":
            erros.append(f"{nome}: network_mode host expõe o serviço de dados na rede do host")
        for porta in servico.get("ports", []):
            ip, alvo = _porta_publicada(porta)
            if ip not in LOOPBACK:
                erros.append(
                    f"{nome}: porta {porta!r} publicada em todas as interfaces (alvo {alvo})"
                )
    return erros


def test_o_compose_principal_tem_banco_e_redis() -> None:
    compose = yaml.safe_load((RAIZ / "docker-compose.yml").read_text(encoding="utf-8"))

    assert {"postgres", "redis"} <= set(_servicos_de_dados(compose))


@pytest.mark.parametrize(
    "caminho", _arquivos_de_compose(), ids=lambda c: c.relative_to(RAIZ).as_posix()
)
def test_banco_e_redis_so_no_loopback(caminho: Path) -> None:
    compose = yaml.safe_load(caminho.read_text(encoding="utf-8"))

    assert _violacoes(compose) == []


def test_o_principal_publica_as_portas_de_dados_no_loopback_com_a_variavel_de_porta() -> None:
    compose = yaml.safe_load((RAIZ / "docker-compose.yml").read_text(encoding="utf-8"))

    publicadas = {nome: servico["ports"] for nome, servico in _servicos_de_dados(compose).items()}
    assert publicadas == {
        "postgres": ["127.0.0.1:${POSTGRES_HOST_PORT:-55434}:5432"],
        "redis": ["127.0.0.1:${REDIS_HOST_PORT:-56379}:6379"],
    }


class TestAAnaliseEnxergaAExposicao:
    """Controle positivo: sem isto, "nenhuma violação" poderia ser um analisador cego."""

    @pytest.mark.parametrize(
        ("imagem", "porta"),
        [
            ("postgres:16-alpine", "5432:5432"),
            ("postgres:16-alpine", "55434:5432"),
            ("postgres:16-alpine", "0.0.0.0:55434:5432"),
            ("postgres:16-alpine", "${POSTGRES_HOST_PORT:-55434}:5432"),
            ("redis:7-alpine", "6379"),
            ("redis:7-alpine", "56379:6379/tcp"),
        ],
    )
    def test_porta_sem_loopback_e_apontada(self, imagem: str, porta: str) -> None:
        servico = {"image": imagem, "ports": [porta]}

        assert len(_violacoes({"services": {"dados": servico}})) == 1

    def test_sintaxe_longa_e_host_network(self) -> None:
        exposto = {"image": "redis:7", "ports": [{"target": 6379, "published": 56379}]}
        local = {"image": "redis:7", "ports": [{"target": 6379, "host_ip": "127.0.0.1"}]}
        rede = {"image": "postgres:16", "network_mode": "host"}

        assert len(_violacoes({"services": {"a": exposto}})) == 1
        assert _violacoes({"services": {"a": local}}) == []
        assert "network_mode host" in _violacoes({"services": {"a": rede}})[0]

    def test_servico_de_dados_e_reconhecido_pela_porta_mesmo_com_imagem_propria(self) -> None:
        servico = {"image": "minha-empresa/banco:1", "ports": ["5432:5432"]}

        assert _servicos_de_dados({"services": {"banco": servico}}) == {"banco": servico}

    def test_loopback_ipv6_e_aceito_e_a_api_publica_fica_de_fora(self) -> None:
        compose = {
            "services": {
                "redis": {"image": "redis:7", "ports": ["[::1]:56379:6379"]},
                "api": {"image": "open-notas-br", "ports": ["8081:8080"]},
            }
        }

        assert _violacoes(compose) == []
        assert set(_servicos_de_dados(compose)) == {"redis"}
