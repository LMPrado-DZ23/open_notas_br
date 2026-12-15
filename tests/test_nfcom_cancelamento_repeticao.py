"""Cancelamento da NFCom repetido: o mesmo evento, a mesma justificativa e o 631 só com prova.

- depois de uma queda, o pedido repetido reenvia **o mesmo** evento assinado (mesmo `dhEvento`), como a docstring
  de `app.nfcom.servico.cancelar` promete;
- pedido com outra justificativa não recebe o resultado do anterior calado: é 409;
- 631 (duplicidade de evento) não prova que o cancelamento registrado é este: sem o `procEventoNFCom` da consulta,
  a NFCom não é marcada cancelada.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from app.nfcom import servico
from lxml import etree

from tests import nfcom_comum as c

JUSTIFICATIVA = "erro de faturamento do periodo"
OUTRA = "faturamento emitido em duplicidade"


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_nfcom(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


@pytest.fixture
def relogio_que_anda(monkeypatch):
    """Cada `datetime.now` do serviço anda um minuto: evento remontado teria outro `dhEvento`."""

    class Relogio(datetime):
        atual = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            cls.atual += timedelta(minutes=1)
            return cls.atual

    monkeypatch.setattr(servico, "datetime", Relogio)


async def _autorizada(cliente, tenant, transporte_falso) -> str:
    async def autoriza(*, url, corpo, timeout_s):
        return c.ret_nfcom(c.chave_do_envio(corpo))

    transporte_falso["impl"] = autoriza
    emitida = await cliente.post(
        "/v1/nfcom/emitir",
        json={"serie": 1, "emitente": c.emitente(), "documento": c.documento()},
        headers=tenant["cabecalho"],
    )
    return emitida.json()["chave"]


async def _cancelar(cliente, tenant, chave: str, justificativa: str = JUSTIFICATIVA):
    return await cliente.post(
        f"/v1/nfcom/{chave}/cancelar",
        json={"justificativa": justificativa},
        headers=tenant["cabecalho"],
    )


def _evento(corpo: bytes) -> bytes:
    evento = etree.fromstring(corpo).find(f".//{{{c.NS}}}eventoNFCom")
    assert evento is not None
    return etree.tostring(evento, method="c14n")


async def test_repeticao_depois_da_queda_reenvia_o_mesmo_evento_assinado(
    cliente, tenant, transporte_falso, relogio_que_anda
) -> None:
    chave = await _autorizada(cliente, tenant, transporte_falso)
    enviados: list[bytes] = []

    async def cai(*, url, corpo, timeout_s):
        enviados.append(_evento(corpo))
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    assert (await _cancelar(cliente, tenant, chave)).status_code == 504

    async def registra(*, url, corpo, timeout_s):
        enviados.append(_evento(corpo))
        return c.ret_evento(chave)

    transporte_falso["impl"] = registra
    repetido = await _cancelar(cliente, tenant, chave)

    assert repetido.status_code == 200, repetido.text
    assert repetido.json()["comprovado"] is True
    assert len(enviados) == 2 and enviados[0] == enviados[1]


async def test_outra_justificativa_nao_recebe_o_pendente_nem_o_registrado(
    cliente, tenant, transporte_falso
) -> None:
    chave = await _autorizada(cliente, tenant, transporte_falso)
    enviados: list[bytes] = []

    async def cai(*, url, corpo, timeout_s):
        enviados.append(corpo)
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    assert (await _cancelar(cliente, tenant, chave)).status_code == 504

    pendente_outra = await _cancelar(cliente, tenant, chave, OUTRA)
    assert pendente_outra.status_code == 409, pendente_outra.text
    assert pendente_outra.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert len(enviados) == 1, "o pedido divergente não vai ao autorizador"

    async def registra(*, url, corpo, timeout_s):
        enviados.append(corpo)
        return c.ret_evento(chave)

    transporte_falso["impl"] = registra
    assert (await _cancelar(cliente, tenant, chave)).json()["comprovado"] is True

    registrado_outra = await _cancelar(cliente, tenant, chave, OUTRA)
    assert registrado_outra.status_code == 409, registrado_outra.text
    assert registrado_outra.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    mesma = await _cancelar(cliente, tenant, chave)
    assert mesma.status_code == 200 and mesma.json()["duplicado"] is True
    assert len(enviados) == 2
