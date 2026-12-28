"""Cobertura das bordas que o patch deixou sem teste.

Dois caminhos que existiam sem exercício:

- `_requisitar_token` com corpo de erro fora do contrato (não-dicionário ou não-JSON): não há código
  OAuth a classificar, então o desfecho tem de ser transitório (`ErroMelhorEnvio`) — desativar a
  credencial por JSON inesperado seria errado.
- `webhooks.entregar` com entrega gravada **antes** da regra de destino interno: a URL é revalidada na
  entrega e a linha termina `FALHOU` sem abrir socket.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import httpx
import pytest
from app.frete import oauth
from app.webhooks import service as webhook_service


class RespostaFalsa:
    def __init__(self, *, status_code: int, corpo, texto: str) -> None:
        self.status_code = status_code
        self._corpo = corpo
        self.text = texto

    def json(self):
        return self._corpo


class RespostaJsonQuebrado(RespostaFalsa):
    def json(self):
        raise ValueError("corpo não é JSON")


class ClienteFalso:
    def __init__(self, resposta: RespostaFalsa) -> None:
        self._resposta = resposta

    def __enter__(self) -> ClienteFalso:
        return self

    def __exit__(self, *_args) -> bool:
        return False

    def post(self, *_args, **_kwargs) -> RespostaFalsa:
        return self._resposta


def _token() -> oauth.TokenOAuth:
    return oauth._requisitar_token(
        client_id="id",
        client_secret="secret",
        dados={"grant_type": "refresh_token", "refresh_token": "r"},
        sandbox=True,
        user_agent="teste",
        timeout=5.0,
    )


def test_corpo_de_erro_sem_codigo_oauth_e_transitorio(monkeypatch) -> None:
    resposta = RespostaFalsa(status_code=400, corpo=["inesperado"], texto="sem contrato")
    monkeypatch.setattr(httpx, "Client", lambda **_k: ClienteFalso(resposta))

    with pytest.raises(oauth.ErroMelhorEnvio) as erro:
        _token()

    assert not isinstance(erro.value, oauth.ErroDeAutorizacao)


def test_corpo_que_nao_e_json_e_transitorio(monkeypatch) -> None:
    resposta = RespostaJsonQuebrado(status_code=502, corpo=None, texto="bad gateway")
    monkeypatch.setattr(httpx, "Client", lambda **_k: ClienteFalso(resposta))

    with pytest.raises(oauth.ErroMelhorEnvio):
        _token()


def test_codigo_oauth_invalid_grant_desativa(monkeypatch) -> None:
    resposta = RespostaFalsa(
        status_code=400,
        corpo={"error": "invalid_grant"},
        texto="invalid_grant",
    )
    monkeypatch.setattr(httpx, "Client", lambda **_k: ClienteFalso(resposta))

    with pytest.raises(oauth.ErroDeAutorizacao) as erro:
        _token()

    assert "invalid_grant" in str(erro.value)


class SessaoWebhook:
    """Sessão mínima: `entregar` só consulta o tenant e dá flush na linha."""

    def __init__(self, tenant) -> None:
        self._tenant = tenant
        self.flushes = 0

    async def execute(self, _consulta, *_a, **_k):
        return SimpleNamespace(
            scalar_one_or_none=lambda: self._tenant,
            scalars=lambda: SimpleNamespace(first=lambda: self._tenant),
        )

    async def scalar(self, _consulta, *_a, **_k):
        return None  # nenhum item da entrega na DLQ

    def add(self, _objeto) -> None:
        pass

    async def flush(self) -> None:
        self.flushes += 1


async def test_entrega_antiga_com_destino_interno_nao_abre_socket(monkeypatch) -> None:
    tenant = SimpleNamespace(id=uuid.uuid4())
    entrega = SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        url_destino="http://127.0.0.1:8080/webhook",
        # Entrega do endpoint do tenant (0045): sem consumidor de destino.
        consumidor_id=None,
        status=None,
        ultimo_erro=None,
        proxima_tentativa=None,
        tentativas=0,
    )

    def cliente_proibido(**_kwargs):  # pragma: no cover - se chamar, o teste falha
        raise AssertionError("não pode abrir conexão com destino interno")

    monkeypatch.setattr(httpx, "AsyncClient", cliente_proibido)

    resultado = await webhook_service.entregar(SessaoWebhook(tenant), entrega)

    assert resultado is entrega
    assert getattr(entrega.status, "name", "") == "FALHOU"
    assert entrega.ultimo_erro, "a entrega precisa registrar o motivo da recusa"
    assert entrega.proxima_tentativa is None, "destino interno não deve ser retentado"
