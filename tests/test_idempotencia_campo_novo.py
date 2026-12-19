"""Pedido gravado antes de o contrato ganhar um campo opcional: o reenvio idêntico continua sendo o mesmo pedido."""

from __future__ import annotations

import uuid
from typing import Any

from app.api.v1.emissoes import _payload_comparavel
from app.core.idempotencia_corpo import sem_nulos
from app.db.models.invoice import Invoice
from app.db.models.nfse_lote_municipal import NfseLoteMunicipal
from sqlalchemy import update

from tests.apoio_emissao_municipal import enviar_lote
from tests.test_nfse_substituicao_nacional import (  # noqa: F401 - fixtures
    _original,
    _substituir,
    sefin,
    tenant,
)

pytest_plugins = ["tests.apoio_fixtures_municipal"]


def test_sem_nulos_so_tira_o_que_e_nulo() -> None:
    corpo: dict[str, Any] = {
        "a": None,
        "itens": [{"x": None, "y": 0, "z": ""}, None, {"w": False}],
        "g": {"h": None},
    }
    assert sem_nulos(corpo) == {"itens": [{"y": 0, "z": ""}, None, {"w": False}], "g": {}}


async def test_lote_gravado_sem_o_campo_novo_aceita_o_reenvio(
    cliente, sessao_db, prestador, transporte
) -> None:
    primeira = await enviar_lote(cliente, prestador, "lote-campo-novo")
    lote_id = uuid.UUID(primeira.json()["id"])
    lote = await sessao_db.get(NfseLoteMunicipal, lote_id)
    antigo = {
        **{k: v for k, v in lote.payload.items() if v is not None},
        "itens": [
            {k: v for k, v in i.items() if k != "tomador_email"} for i in lote.payload["itens"]
        ],
    }
    assert antigo != lote.payload
    await sessao_db.execute(update(NfseLoteMunicipal).values(payload=antigo))
    await sessao_db.commit()

    segunda = await enviar_lote(cliente, prestador, "lote-campo-novo")
    assert (segunda.status_code, segunda.json()["ja_existia"]) == (200, True)
    outra = await enviar_lote(cliente, prestador, "lote-campo-novo", itens=1)
    assert outra.status_code == 409
    assert transporte.operacoes() == ["RecepcionarLoteRps"]


async def test_substituicao_gravada_sem_o_campo_novo_aceita_o_reenvio(
    cliente,
    sessao_db,
    tenant,  # noqa: F811
    sefin,  # noqa: F811
) -> None:
    original = await _original(cliente, tenant)
    primeira = await _substituir(cliente, tenant, original)
    assert primeira.status_code == 201, primeira.text
    nova = await sessao_db.get(Invoice, uuid.UUID(primeira.json()["invoice_id"]))
    antigo = {k: v for k, v in nova.payload.items() if k != "competencia"}
    assert antigo != nova.payload
    await sessao_db.execute(update(Invoice).where(Invoice.id == nova.id).values(payload=antigo))
    await sessao_db.commit()

    segunda = await _substituir(cliente, tenant, original)
    assert (segunda.status_code, segunda.json()["ja_existia"]) == (200, True)
    assert (await _substituir(cliente, tenant, original, valor="11.00")).status_code == 409


def test_grupo_da_emissao_sem_o_campo_novo_e_o_mesmo_corpo() -> None:
    antigo = {"idempotency_key": "k", "evento": {"nome": "Feira"}}
    novo = {"evento": {"nome": "Feira", "campo_novo": None}, "grupo_novo": None}
    assert _payload_comparavel(antigo) == _payload_comparavel(novo)
