"""Regressão: renovação do token do Melhor Envio.

1. **Corrida**: duas requisições com o token vencido renovavam ao mesmo tempo, com o mesmo
   `refresh_token`. O provedor rotaciona o valor; a última gravação vence e a outra fica com um
   refresh invalidado. Agora a renovação trava a linha da credencial (`SELECT ... FOR UPDATE`) e
   recheca depois de obter a trava — a segunda requisição usa o token que a primeira gravou.
2. **Classificação**: `invalid_grant` (refresh expirado/revogado/rotacionado) era `ErroMelhorEnvio`,
   isto é, transitório — a credencial nunca era desativada e o lojista nunca era mandado reautorizar.
   Agora os códigos do OAuth que exigem nova autorização são `ErroDeAutorizacao`.
"""

from __future__ import annotations

import asyncio
import base64
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.core.config import Settings
from app.db.session import obter_sessionmaker
from app.frete import oauth, service
from sqlalchemy import select


def _settings() -> Settings:
    return Settings(
        environment="test",
        nfse_adapter="mock",
        master_encryption_key=base64.b64encode(b"k" * 32).decode(),
        melhor_envio_client_id="id",
        melhor_envio_client_secret="secret",
    )


class RespostaFalsa:
    def __init__(self, status: int, corpo: dict) -> None:
        self.status_code = status
        self._corpo = corpo
        self.text = str(corpo)

    def json(self) -> dict:
        return self._corpo


class ClienteFalso:
    def __init__(self, resposta: RespostaFalsa, **kwargs) -> None:
        self._resposta = resposta

    def __enter__(self) -> ClienteFalso:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def post(self, *args: object, **kwargs: object) -> RespostaFalsa:
        return self._resposta


@pytest.fixture
async def tenant_frete(cliente) -> dict:
    resposta = await cliente.post(
        "/v1/tenants", json={"slug": "frete-renovacao", "nome": "Frete Renovacao LTDA"}
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


async def test_renovacao_concorrente_usa_um_unico_refresh(
    cliente, tenant_frete, monkeypatch
) -> None:
    from uuid import UUID

    settings = _settings()
    tenant_id = UUID(tenant_frete["id"])
    fabrica = obter_sessionmaker()

    async with fabrica() as sessao:
        token = SimpleNamespace(
            access_token="access",
            refresh_token="refresh-antigo",
            expira_em=datetime.now(UTC) - timedelta(minutes=1),
            escopo="shipping-calculate",
        )
        await service.salvar(sessao, tenant_id, token, sandbox=True, settings=settings)
        await sessao.commit()

    chamadas: list[str] = []

    def renovar_lento(**kwargs):
        chamadas.append(kwargs.get("refresh_token", ""))
        import time

        time.sleep(0.2)
        return SimpleNamespace(
            access_token="novo",
            refresh_token="novo-refresh",
            expira_em=datetime.now(UTC) + timedelta(hours=1),
            escopo="shipping-calculate",
        )

    monkeypatch.setattr(service, "renovar", renovar_lento)

    async def renovar_em_sessao_propria() -> str:
        async with fabrica() as sessao:
            from app.db.models.frete import FreteCredencial

            credencial = await sessao.scalar(
                select(FreteCredencial).where(FreteCredencial.tenant_id == tenant_id)
            )
            assert credencial is not None
            token = await service._token_valido(sessao, credencial, settings)
            await sessao.commit()
            return token.access_token

    tokens = await asyncio.gather(renovar_em_sessao_propria(), renovar_em_sessao_propria())

    assert tokens == ["novo", "novo"]
    assert len(chamadas) == 1, (
        f"as duas requisições renovaram ao mesmo tempo ({len(chamadas)} chamadas com o mesmo refresh)"
    )


def test_invalid_grant_exige_reautorizacao(monkeypatch) -> None:
    resposta = RespostaFalsa(400, {"error": "invalid_grant", "error_description": "expired"})
    monkeypatch.setattr(oauth.httpx, "Client", lambda **kwargs: ClienteFalso(resposta, **kwargs))

    with pytest.raises(oauth.ErroDeAutorizacao):
        oauth.renovar(
            refresh_token="refresh-queimado",
            client_id="id",
            client_secret="secret",
            sandbox=True,
        )


def test_erro_generico_continua_transitorio(monkeypatch) -> None:
    """5xx e resposta sem código OAuth seguem transitórios — não podem desativar a credencial."""
    resposta = RespostaFalsa(503, {"mensagem": "indisponível"})
    monkeypatch.setattr(oauth.httpx, "Client", lambda **kwargs: ClienteFalso(resposta, **kwargs))

    with pytest.raises(oauth.ErroMelhorEnvio) as erro:
        oauth.renovar(
            refresh_token="refresh",
            client_id="id",
            client_secret="secret",
            sandbox=True,
        )

    assert not isinstance(erro.value, oauth.ErroDeAutorizacao)
