"""DV do CNPJ do destinatário na NFCom, na NFAg e na NFGás ("Validar CNPJ Destinatário (dígito de controle, zeros)",
rejeição 422 dos três Anexos I), pela rota e com PostgreSQL real: recusado antes de número, certificado e rede."""

from __future__ import annotations

import pytest
from app.db.models.invoice import FiscalDocument
from sqlalchemy import func, select

from tests.dfe_servicos_comum import DOCUMENTOS, IDS

pytestmark = pytest.mark.parametrize("doc", DOCUMENTOS, ids=IDS)
REGRA = {"nfcom": "G22", "nfag": "G22", "nfgas": "G21"}
VALIDOS = ["11444777000161", "11.444.777/0001-61", "12ABC34501DE35", "12.abc.345/01de-35"]
INVALIDOS = ["11444777000162", "12ABC34501DE36", "00000000000000"]


def _pedido(doc, cnpj: str) -> dict:
    corpo = doc.pedido_v2()
    corpo["documento"]["dest"].pop("CPF", None)
    corpo["documento"]["dest"]["CNPJ"] = cnpj
    return corpo


async def _emitir(cliente, tenant, doc, corpo: dict):
    return await cliente.post(
        f"/v2/{doc.slug}/documentos",
        json=corpo,
        headers={**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]},
    )


@pytest.mark.parametrize("cnpj", INVALIDOS)
async def test_onb_013_dv_errado_ou_zerado_e_422_sem_gravar(
    cliente, sessao_db, transporte_falso, doc, cnpj
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)

    recusado = await _emitir(cliente, tenant, doc, _pedido(doc, cnpj))

    assert recusado.status_code == 422, recusado.text
    assert recusado.json()["codigo"] == "REGRA_LEIAUTE"
    (detalhe,) = recusado.json()["detalhes"]
    assert detalhe["campo"] == "dest.CNPJ"
    assert f"{REGRA[doc.slug]} (rejeição 422" in detalhe["regra"]
    assert cnpj not in recusado.text
    assert await sessao_db.scalar(select(func.count()).select_from(FiscalDocument)) == 0


@pytest.mark.parametrize("cnpj", VALIDOS)
async def test_onb_013_dv_certo_autoriza_com_ou_sem_letras(
    cliente, sessao_db, transporte_falso, doc, cnpj
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    aceito = await _emitir(cliente, tenant, doc, _pedido(doc, cnpj))
    assert aceito.status_code == 201 and aceito.json()["estado"] == "autorizado", aceito.text


async def test_repeticao_de_documento_gravado_antes_da_regra_devolve_o_gravado(
    cliente, sessao_db, transporte_falso, monkeypatch, doc
) -> None:
    import importlib

    tenant = await doc.tenant(cliente, sessao_db)
    corpo = _pedido(doc, INVALIDOS[0])
    pedido = importlib.import_module(f"app.{doc.slug}.pedido")
    with monkeypatch.context() as antes:
        antes.setattr(pedido, "conferir_cnpj_do_destinatario", lambda *_: None)
        gravado = await _emitir(cliente, tenant, doc, corpo)
    assert gravado.status_code == 201, gravado.text

    repetido = await _emitir(cliente, tenant, doc, corpo)

    assert repetido.status_code == 200 and repetido.json()["chave"] == gravado.json()["chave"]
