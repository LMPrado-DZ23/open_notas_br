"""Regressão: cotação de frete sai do event loop.

`MelhorEnvioClient.cotar` usa `httpx.Client` (síncrono). Chamado direto da rota async, ele para o
worker durante o round-trip com o Melhor Envio. A rota agora usa `asyncio.to_thread`; o teste prova
pelo comportamento — o dublê do cliente registra a thread e um ticker mede se o loop continuou.
"""

from __future__ import annotations

import threading
import time
from decimal import Decimal

from app.api.v1 import fretes as rota
from app.core.config import Settings


class Opcao:
    servico_id = 1
    transportadora = "Correios"
    servico = "PAC"
    preco = Decimal("23.45")
    prazo_dias = 5
    moeda = "BRL"


class Cotacao:
    def __init__(self) -> None:
        self.disponiveis = [Opcao()]
        self.mais_barata = Opcao()
        self.mais_rapida = Opcao()


class ClienteFalso:
    def __init__(self, registro: dict) -> None:
        self._registro = registro

    def cotar(self, *, cep_origem: str, cep_destino: str, produtos) -> Cotacao:
        self._registro["thread"] = threading.get_ident()
        time.sleep(0.2)
        return Cotacao()


async def test_cotacao_roda_fora_do_loop(monkeypatch) -> None:
    import asyncio

    registro: dict[str, int] = {}

    async def cliente_para(sessao, tenant_id, settings=None):
        return ClienteFalso(registro)

    monkeypatch.setattr(rota.frete_service, "cliente_para", cliente_para)

    dados = rota.CotacaoIn(
        cep_destino="01001000",
        cep_origem="52000000",
        itens=[
            rota.ItemCarrinho(
                peso_kg=Decimal("1"),
                altura_cm=Decimal("10"),
                largura_cm=Decimal("10"),
                comprimento_cm=Decimal("10"),
                valor=Decimal("50"),
            )
        ],
    )
    settings = Settings(
        environment="test",
        melhor_envio_client_id="id",
        melhor_envio_client_secret="secret",
    )

    loop = asyncio.get_running_loop()
    atrasos: list[float] = []

    async def ticker() -> None:
        while True:
            inicio = loop.time()
            await asyncio.sleep(0.01)
            atrasos.append(loop.time() - inicio - 0.01)

    vigia = asyncio.create_task(ticker())
    from types import SimpleNamespace

    tenant = SimpleNamespace(id="00000000-0000-0000-0000-000000000001")
    saida = await rota.cotar(dados, tenant=tenant, db=None, settings=settings)
    vigia.cancel()

    assert saida.opcoes and saida.opcoes[0].preco == Decimal("23.45")
    assert registro["thread"] != threading.get_ident(), (
        "a cotação rodou na thread do event loop: o worker fica parado no round-trip"
    )
    assert atrasos, "o loop não rodou nenhuma volta durante a cotação"
    assert max(atrasos) < 0.15, f"o loop ficou {max(atrasos) * 1000:.0f} ms parado"
