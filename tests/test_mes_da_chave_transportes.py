"""O mês da chave dos documentos de transporte é o do `dhEmi`, em Brasília, seja qual for o fuso do pedido."""

from __future__ import annotations

from typing import Any

import pytest
from app.db.models.invoice import FiscalDocument
from lxml import etree
from sqlalchemy import select

from tests.contrato_v2_transportes_comum import DA_V1, MODELOS, emitir, pedido, preparar

#: O mesmo instante, 30/11/2026 às 22h em Brasília: no texto, o primeiro já é dezembro.
INSTANTES = ("2026-12-01T01:00:00+00:00", "2026-11-30T22:00:00-03:00", "2026-11-30T22:00:00")


def _pedido(modelo: str, data_emissao: str) -> dict[str, Any]:
    corpo = pedido(modelo, data_emissao=data_emissao)
    if modelo == "cteos":
        corpo["modal"]["fretamento"]["dh_viagem"] = "2026-12-02T08:00:00-03:00"
    return corpo


def _conferir(xml: bytes) -> None:
    raiz = etree.fromstring(xml)
    (dh_emi,) = raiz.xpath("//*[local-name()='ide']/*[local-name()='dhEmi']/text()")
    (identificador,) = raiz.xpath("//*[local-name()='ide']/../@Id")
    assert dh_emi == "2026-11-30T22:00:00-03:00"
    assert identificador[-44:][2:6] == "2611"


@pytest.mark.parametrize(
    ("modelo", "data_emissao"),
    # O CT-e OS exige fuso na emissão.
    [(m, d) for m in MODELOS for d in (INSTANTES[:2] if m == "cteos" else INSTANTES)],
)
async def test_v2(
    cliente, tenant_pronto, sessao_db, transporte_falso, modelo: str, data_emissao: str
) -> None:
    await preparar(sessao_db, transporte_falso)
    resposta = await emitir(cliente, tenant_pronto, modelo, _pedido(modelo, data_emissao))
    assert resposta.status_code in (201, 202), resposta.text
    documento = (await sessao_db.scalars(select(FiscalDocument))).one()
    _conferir((documento.xml_assinado or documento.xml_autorizado).encode())


@pytest.mark.parametrize("data_emissao", INSTANTES[:2])
@pytest.mark.parametrize("modelo", sorted(set(DA_V1.values())))
async def test_v1(cliente, tenant_pronto, modelo: str, data_emissao: str) -> None:
    corpo = _pedido(next(v2 for v2, v1 in DA_V1.items() if v1 == modelo), data_emissao)
    for campo in ("referencia", "calculo", "ambiente"):
        corpo.pop(campo)
    resposta = await cliente.post(
        f"/v1/transportes/{modelo}",
        json=corpo,
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "mes-da-chave"},
    )
    assert resposta.status_code == 200, resposta.text
    _conferir(resposta.content)
