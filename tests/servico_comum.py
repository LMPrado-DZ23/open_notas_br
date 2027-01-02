"""Apoio dos testes da chave de serviço (`nbs_`): o serviço com chave, o que ele cria pela API e a espera por trava.

Nenhum segredo fixo: toda chave vem do próprio motor. A contagem fica em memória, começando de zero em cada teste.
"""

from __future__ import annotations

import asyncio
import base64
import uuid
from dataclasses import dataclass, field
from typing import Any

import pytest
from app.consumidores import cota
from app.core.config import Settings, get_settings
from app.core.ratelimit import ArmazenamentoMemoria
from app.db.models.auditoria import AuditoriaEvento
from app.db.session import obter_sessionmaker
from app.servicos import service as servicos
from sqlalchemy import select, text

from tests.consumidor_comum import CHAVE_ADMIN

OPERACIONAIS = ["leitura", "emissao", "eventos", "recebidos"]


@dataclass
class Servico:
    id: uuid.UUID
    chave_id: uuid.UUID
    chave: str
    prefixo: str
    cab: dict[str, str] = field(init=False)

    def __post_init__(self) -> None:
        self.cab = {"X-Admin-Key": self.chave}


async def novo_servico(nome: str = "painel") -> Servico:
    async with obter_sessionmaker()() as sessao:
        servico, chave, valor = await servicos.criar(
            sessao, nome=nome, dias_validade=None, ator="teste"
        )
        await sessao.commit()
    return Servico(servico.id, chave.id, valor, chave.prefixo)


async def outra_chave(servico: Servico, *, dias: int | None = None) -> Servico:
    async with obter_sessionmaker()() as sessao:
        chave, valor = await servicos.emitir_chave(
            sessao, servico.id, dias_validade=dias, ator="teste"
        )
        await sessao.commit()
    return Servico(servico.id, chave.id, valor, chave.prefixo)


def configurar(app_teste, **extra: Any) -> None:
    """Ambiente de teste com a administração ligada e a chave estática valendo; `extra` muda o que o teste quer."""
    valores = {
        "environment": "test",
        "admin_habilitado": True,
        "admin_api_key": CHAVE_ADMIN,
        "nfse_adapter": "mock",
        **extra,
    }
    app_teste.dependency_overrides[get_settings] = lambda: Settings(**valores)


#: Produção de verdade, e a chave estática escapando do arranque de propósito: a requisição tem de recusá-la sozinha.
PRODUCAO: dict[str, Any] = {
    "_env_file": None,
    "environment": "production",
    "nfse_adapter": "sefin",
    "simulacao_fiscal_habilitada": False,
    "admin_bootstrap_aberto": False,
    "certificado_raizes_sinteticas_pem": "",
    "master_encryption_key": base64.b64encode(b"k" * 32).decode(),
}


@pytest.fixture(name="contagem")
def fixture_contagem(monkeypatch) -> ArmazenamentoMemoria:
    memoria = ArmazenamentoMemoria()
    monkeypatch.setattr(cota, "ARMAZENAMENTO", memoria)
    return memoria


@pytest.fixture(name="servico")
async def fixture_servico(app_teste, contagem) -> Servico:
    configurar(app_teste)
    return await novo_servico()


async def consumidor_do(cliente, servico: Servico, escopos: list[str] | None = None) -> dict:
    """Consumidor criado pela chave de serviço, no formato de `tests/consumidor_comum.criar_consumidor`."""
    corpo: dict[str, Any] = {"slug": f"cons-{uuid.uuid4().hex[:8]}", "nome": "Conta"}
    if escopos is not None:
        corpo["escopos"] = escopos
    resposta = await cliente.post("/v1/admin/consumidores", json=corpo, headers=servico.cab)
    assert resposta.status_code == 201, resposta.text
    dados = resposta.json()
    return {
        "id": dados["id"],
        "slug": dados["slug"],
        "chave": dados["credencial"]["chave"],
        "credencial_id": dados["credencial"]["id"],
        "cab": {"X-API-Key": dados["credencial"]["chave"]},
    }


async def emitir(cliente, servico_ou_cab: Any, consumidor: dict, escopos: list[str]) -> dict:
    """Credencial do consumidor pela administração."""
    cab = servico_ou_cab.cab if isinstance(servico_ou_cab, Servico) else servico_ou_cab
    resposta = await cliente.post(
        f"/v1/admin/consumidores/{consumidor['id']}/credenciais",
        json={"nome": "outra", "escopos": escopos},
        headers=cab,
    )
    assert resposta.status_code == 201, resposta.text
    return {**resposta.json(), "cab": {"X-API-Key": resposta.json()["chave"]}}


async def eventos(acao: str) -> list[AuditoriaEvento]:
    async with obter_sessionmaker()() as sessao:
        return list(
            await sessao.scalars(
                select(AuditoriaEvento)
                .where(AuditoriaEvento.acao == acao)
                .order_by(AuditoriaEvento.criado_em)
            )
        )


async def ate_esperar_por(sessao, tarefa: asyncio.Task) -> None:
    """Até alguém ficar na fila de uma trava que `sessao` segura. Se `tarefa` terminar antes, não houve espera: falha."""
    esperando = text(
        # `pg_stat_activity` fica congelada dentro da transação; `pg_locks` é sempre a de agora.
        "SELECT count(*) FROM pg_locks WHERE NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
    )
    while not await sessao.scalar(esperando):
        assert not tarefa.done(), f"terminou sem esperar pela trava: {tarefa.result()}"
        await asyncio.sleep(0)


async def o_que_o_motor_guardou() -> str:
    """Trilha inteira, em texto: para provar que nenhum segredo entrou nela."""
    async with obter_sessionmaker()() as sessao:
        linhas = await sessao.scalars(text("SELECT to_jsonb(a)::text FROM auditoria_eventos a"))
        return "\n".join(linhas)


__all__ = [
    "OPERACIONAIS",
    "PRODUCAO",
    "Servico",
    "ate_esperar_por",
    "configurar",
    "consumidor_do",
    "emitir",
    "eventos",
    "fixture_contagem",
    "fixture_servico",
    "novo_servico",
    "o_que_o_motor_guardou",
    "outra_chave",
]
