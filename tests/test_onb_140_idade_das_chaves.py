"""ONB-140: idade das chaves referenciadas no CT-e 57 (930 a 933) e complementar do Simples de um mês só (909).

NT CT-e 2024.001 v1.04, p. 6 (G040a, G065a, G071a e G161a); NT CT-e 2025.001 v1.14b, §12, p. 20 (G161a); NT CT-e 2026.005
v1.01, §10, p. 12. Pela rota, com PostgreSQL real e autorizador falso; emissão fixada em dezembro de 2026.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from app.core import resiliencia
from app.db.models.contrato_v2 import DocumentoV2

from notasbr.chave import montar_chave
from tests.contrato_v2_transportes_comum import contar, emitir, pedido, preparar
from tests.cte_comum import CNPJ, pessoa


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


@pytest.fixture
async def sefaz(sessao_db, tenant_pronto, transporte_falso):
    return await preparar(sessao_db, transporte_falso)


def de(modelo: str, aamm: str, numero: int = 9) -> str:
    return montar_chave(
        c_uf="52", aamm=aamm, cnpj=CNPJ, modelo=modelo, serie="1", numero=str(numero), tp_emis="1",
        c_nf="12345678",
    )  # fmt: skip


def cte(**extra: Any) -> dict[str, Any]:
    return pedido("cte", data_emissao="2026-12-10T08:00:00-03:00", **extra)


def com_nfe(*meses: str) -> dict[str, Any]:
    return cte(chaves_documentos=[de("55", mes, n) for n, mes in enumerate(meses, start=1)])


def com_anterior(*meses: str) -> dict[str, Any]:
    emissor = {"cnpj": CNPJ, "ie": "123456789", "uf": "GO", "nome": "ANTERIOR"}
    chaves = [de("57", mes, n) for n, mes in enumerate(meses, start=1)]
    return cte(tipo_servico="1", documentos_anteriores=[{**emissor, "chaves_cte": chaves}])


def com_multimodal(*meses: str) -> dict[str, Any]:
    return cte(
        tipo_servico="4",
        expedidor=pessoa("EXP"),
        recebedor=pessoa("REC"),
        chaves_documentos=[],
        chaves_multimodal=[de("57", mes, n) for n, mes in enumerate(meses, start=1)],
    )


def complementar(*meses: str, **extra: Any) -> dict[str, Any]:
    return cte(
        **{
            "tipo_cte": "1",
            "carga": None,
            "rntrc": None,
            "chaves_documentos": [],
            "chaves_complementadas": [de("57", mes, n) for n, mes in enumerate(meses, start=1)],
            **extra,
        }
    )


def no_modal(modal: str) -> Callable[..., dict[str, Any]]:
    return lambda *meses: complementar(*meses, modal=modal)


@pytest.mark.parametrize(
    ("montar", "rejeicao", "aceito", "recusado"),
    [
        (com_nfe, "930", "2606", "2605"),
        (com_anterior, "931", "2606", "2605"),
        (com_multimodal, "932", "2606", "2605"),
        (no_modal("01"), "933", "2512", "2511"),
        (no_modal("02"), "933", "2512", "2511"),
        (no_modal("05"), "933", "2512", "2511"),
        # Exceção de 24 meses: aquaviário na NT 2024.001, multimodal na 2025.001, ferroviário nas duas.
        (no_modal("03"), "933", "2412", "2411"),
        (no_modal("04"), "933", "2412", "2411"),
        (no_modal("06"), "933", "2412", "2411"),
    ],
    ids=["930", "931", "932", "933-01", "933-02", "933-05", "933-03", "933-04", "933-06"],
)
async def test_onb_140_idade_da_chave_nos_dois_lados_do_limite(
    montar, rejeicao, aceito, recusado, cliente, tenant_pronto, sefaz
) -> None:
    # A antiga vem depois de uma recente: a regra é de cada chave.
    resposta = await emitir(cliente, tenant_pronto, "cte", montar("2611", recusado))
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
    assert f"rejeição {rejeicao}" in resposta.text, resposta.text
    assert await contar(DocumentoV2) == 0 and sefaz.envios["documento"] == 0
    resposta = await emitir(cliente, tenant_pronto, "cte", montar("2611", aceito))
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "autorizado"


@pytest.mark.parametrize(
    ("crt", "regime", "recusa"),
    [
        ("1", None, True),
        ("2", None, True),
        ("4", None, True),
        ("3", "2", True),
        ("3", "3", False),
        ("3", None, False),
    ],
)
async def test_onb_140_complementar_do_simples_so_de_um_mes(
    crt, regime, recusa, cliente, tenant_pronto, sefaz
) -> None:
    def montar(*meses: str) -> dict[str, Any]:
        corpo = complementar(*meses)
        corpo["emitente"] = {**corpo["emitente"], "crt": crt, "regime_ibscbs": regime}
        if crt != "3":
            corpo["icms"] = {"grupo": "ICMSSN"}
        return corpo

    resposta = await emitir(cliente, tenant_pronto, "cte", montar("2610", "2611"))
    if recusa:
        assert resposta.status_code == 422 and "rejeição 909" in resposta.text, resposta.text
        assert sefaz.envios["documento"] == 0
        # O mesmo mês de outro ano é outro período, e cabe nos 12 meses da 933.
        outro_ano = await emitir(cliente, tenant_pronto, "cte", montar("2512", "2612"))
        assert outro_ano.status_code == 422 and "rejeição 909" in outro_ano.text, outro_ano.text
        resposta = await emitir(cliente, tenant_pronto, "cte", montar("2611", "2611"))
    assert resposta.status_code == 201, resposta.text
