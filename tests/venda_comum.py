"""O roteiro da venda (`app.contrato_v2.venda`) no simulador de cada modelo: pedidos, emissão, prova gravada por outra
conexão e o que chegou ao autorizador. Nada sai da máquina."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.db.session import obter_sessionmaker
from sqlalchemy import select, update

from tests import test_bpe_variantes_v2
from tests.contrato_v2_comum import cabecalho
from tests.contrato_v2_transportes_comum import MODELOS as TRANSPORTES
from tests.test_cancelamento_pendente import JUSTIFICATIVA, SIMULADORES
from tests.test_cancelamento_pendente import PEDIDOS as _PEDIDOS

PROVA = {"protocolo": "3" * 15, "codigo_status": "100", "xml_autorizado": "<prova/>"}

PEDIDOS: dict[str, Callable[[], dict[str, Any]]] = {
    "bpe": _PEDIDOS["bpe"],
    "bpe-tm": lambda: test_bpe_variantes_v2.pedido("tm"),
    "bpe-ta": lambda: test_bpe_variantes_v2.pedido("ta"),
    "dce": _PEDIDOS["dce"],
    "nf3e": _PEDIDOS["nf3e"],
    **{modelo: _PEDIDOS[modelo] for modelo in TRANSPORTES},
}


class Venda:
    """Um tenant emitindo num modelo, em `simulacao`."""

    def __init__(self, cliente, tenant, modelo: str) -> None:
        self.cliente, self.cab, self.modelo = cliente, tenant["cabecalho"], modelo

    async def emitir(self, **extra: Any):
        corpo = {**(PEDIDOS.get(self.modelo) or _PEDIDOS[self.modelo])(), **extra}
        resposta = await self.cliente.post(
            f"/v2/{self.modelo}/documentos", json=corpo, headers=cabecalho(self.cab, corpo)
        )
        return corpo["referencia"], resposta

    async def rejeitada(self, **extra: Any) -> str:
        referencia, resposta = await self.emitir(cenario_simulacao="rejeitar", **extra)
        assert resposta.json().get("estado") == "rejeitado", resposta.text
        return referencia

    async def autorizada(self, **extra: Any) -> str:
        referencia, resposta = await self.emitir(**extra)
        assert resposta.status_code == 201, resposta.text
        assert resposta.json().get("estado") == "autorizado", resposta.text
        return referencia

    async def cancelar(self, referencia: str) -> None:
        """Pela rota de eventos: o cancelamento fica com a prova gravada."""
        resposta = await self.cliente.post(
            f"/v2/{self.modelo}/documentos/{referencia}/eventos",
            json={"tipo": "cancelamento", "idempotencia": "cancelar-0001", "dados": JUSTIFICATIVA},
            headers=self.cab,
        )
        assert resposta.status_code in (200, 201), resposta.text
        assert (await self.ler(referencia))["estado"] == "cancelado"

    async def ler(self, referencia: str) -> dict[str, Any]:
        resposta = await self.cliente.get(
            f"/v2/{self.modelo}/documentos/{referencia}", headers=self.cab
        )
        assert resposta.status_code == 200, resposta.text
        lido: dict[str, Any] = resposta.json()
        return lido


def barrada(resposta, referencia: str) -> None:
    assert resposta.status_code == 409, resposta.text
    corpo = resposta.json()
    assert (corpo["codigo"], corpo["referencia"]) == ("TENTATIVA_ANTERIOR_NAO_FINAL", referencia)


async def registro_de(referencia: str) -> DocumentoV2 | None:
    async with obter_sessionmaker()() as outra:
        return await outra.scalar(select(DocumentoV2).where(DocumentoV2.referencia == referencia))


async def referencias_gravadas() -> set[str]:
    async with obter_sessionmaker()() as outra:
        return set(await outra.scalars(select(DocumentoV2.referencia)))


async def gravar_no_documento(referencia: str, **valores: Any) -> None:
    """Grava no documento fiscal da referência, por outra conexão (como a v1 ou a consulta gravariam)."""
    registro = await registro_de(referencia)
    assert registro is not None
    async with obter_sessionmaker()() as outra:
        await outra.execute(
            update(FiscalDocument)
            .where(FiscalDocument.id == registro.fiscal_document_id)
            .values(**valores)
        )
        await outra.commit()


@pytest.fixture
def ao_enviar(monkeypatch) -> list[Callable[[], Any]]:
    """O que correr a cada pedido que chega ao autorizador simulado (de qualquer modelo), antes da resposta."""
    ganchos: list[Callable[[], Any]] = []
    for classe in SIMULADORES:

        async def enviar(self, *, _original=classe.enviar, **pedido: Any) -> bytes:
            for gancho in ganchos:
                await gancho()
            resposta: bytes = await _original(self, **pedido)
            return resposta

        monkeypatch.setattr(classe, "enviar", enviar)
    return ganchos
