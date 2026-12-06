"""Regressão: falha transitória na renovação do Melhor Envio não pode desativar a credencial.

Antes: `_token_valido` capturava `Exception` e marcava `ativo = False` para qualquer erro. Um timeout
de rede obrigava o lojista a reautorizar o aplicativo, e a credencial continuava barrada depois de a
rede voltar — `ativo` é checado antes de tentar renovar.

Depois: `ErroDeAutorizacao` (autorização recusada) desativa e devolve 409; `ErroMelhorEnvio`
(rede/5xx/JSON) é transitório, mantém a credencial ativa e devolve erro de frete (503 no HTTP).
"""

from __future__ import annotations

import base64
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.core.config import Settings
from app.frete import service
from app.frete.oauth import ErroDeAutorizacao, ErroMelhorEnvio


def _settings() -> Settings:
    return Settings(
        environment="test",
        nfse_adapter="mock",
        master_encryption_key=base64.b64encode(b"k" * 32).decode(),
        melhor_envio_client_id="id",
        melhor_envio_client_secret="secret",
    )


class ResultadoFalso:
    def __init__(self, item) -> None:
        self._item = item

    def scalars(self) -> ResultadoFalso:
        return self

    def first(self):
        return self._item


class SessaoFalsa:
    def __init__(self) -> None:
        self.adicionados: list = []
        self.flushes = 0

    def add(self, objeto: object) -> None:
        self.adicionados.append(objeto)

    async def flush(self) -> None:
        self.flushes += 1

    async def execute(self, consulta: object) -> ResultadoFalso:
        return ResultadoFalso(None)


async def _credencial_vencida(settings: Settings):
    sessao = SessaoFalsa()
    token = SimpleNamespace(
        access_token="access",
        refresh_token="refresh",
        expira_em=datetime.now(UTC) - timedelta(minutes=1),
        escopo="shipping-calculate",
    )
    credencial = await service.salvar(sessao, uuid.uuid4(), token, sandbox=True, settings=settings)
    return sessao, credencial


async def test_falha_de_rede_mantem_credencial_ativa(monkeypatch) -> None:
    settings = _settings()
    sessao, credencial = await _credencial_vencida(settings)

    def renovar_sem_rede(**kwargs):
        raise ErroMelhorEnvio("falha de rede ao falar com o Melhor Envio: timeout")

    monkeypatch.setattr(service, "renovar", renovar_sem_rede)

    with pytest.raises(service.ErroDeFrete) as erro:
        await service._token_valido(sessao, credencial, settings)

    assert not isinstance(erro.value, service.NaoAutorizado), (
        "falha transitória não pode ser reportada como falta de autorização"
    )
    assert credencial.ativo is True, "credencial foi desativada por um erro transitório"

    chamadas: list[str] = []

    def renovar_ok(**kwargs):
        chamadas.append("renovou")
        return SimpleNamespace(
            access_token="novo",
            refresh_token="novo-refresh",
            expira_em=datetime.now(UTC) + timedelta(hours=1),
            escopo="shipping-calculate",
        )

    monkeypatch.setattr(service, "renovar", renovar_ok)
    token = await service._token_valido(sessao, credencial, settings)

    assert chamadas == ["renovou"]
    assert token.access_token == "novo"


async def test_autorizacao_recusada_desativa_e_pede_reautorizacao(monkeypatch) -> None:
    settings = _settings()
    sessao, credencial = await _credencial_vencida(settings)

    def renovar_recusado(**kwargs):
        raise ErroDeAutorizacao("a API recusou a autorização (Client invalid)")

    monkeypatch.setattr(service, "renovar", renovar_recusado)

    with pytest.raises(service.NaoAutorizado) as erro:
        await service._token_valido(sessao, credencial, settings)

    assert "autorizar de novo" in str(erro.value)
    assert credencial.ativo is False
