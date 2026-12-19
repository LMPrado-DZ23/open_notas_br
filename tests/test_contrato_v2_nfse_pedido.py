"""Modelo do pedido da NFS-e do contrato v2 (ONB-011, ONB-012 e ONB-120): nomes do leiaute, escalas e recusas de forma."""

from __future__ import annotations

from typing import Any

import pytest
from app.contrato_v2.nfse import PedidoNfseV2In
from lxml import etree
from pydantic import ValidationError

from notasbr import schemas
from tests.contrato_v2_nfse_comum import corpo

XS = "{http://www.w3.org/2001/XMLSchema}"
SUFIXOS = ("_cents", "_ppm", "_dec")


def _tags_do_leiaute() -> set[str]:
    raiz = etree.parse(str(schemas.__path__[0] + "/nfse-1.02/tiposComplexos_v1.02.xsd")).getroot()
    return {e.get("name") for e in raiz.iter(XS + "element")}


def _campos(modelo: Any, vistos: set[Any]) -> set[str]:
    if modelo in vistos or not hasattr(modelo, "model_fields"):
        return set()
    vistos.add(modelo)
    nomes = set(modelo.model_fields)
    for campo in modelo.model_fields.values():
        for tipo in _modelos(campo.annotation):
            nomes |= _campos(tipo, vistos)
    return nomes


def _modelos(anotacao: Any) -> list[Any]:
    if hasattr(anotacao, "model_fields"):
        return [anotacao]
    return [m for arg in getattr(anotacao, "__args__", ()) for m in _modelos(arg)]


def test_onb_012_todo_campo_do_documento_e_tag_do_leiaute_com_sufixo_de_unidade() -> None:
    """ONB-012: nenhum nome inventado em `emitente` e `documento`."""
    tags = _tags_do_leiaute()
    vistos: set[Any] = set()
    for grupo in ("emitente", "documento"):
        for nome in _campos(PedidoNfseV2In.model_fields[grupo].annotation, vistos):
            tag = next((nome.removesuffix(s) for s in SUFIXOS if nome.endswith(s)), nome)
            assert tag in tags, nome


def test_onb_120_corpo_do_cliente_e_aceito_com_retencoes_e_ibscbs() -> None:
    pedido = PedidoNfseV2In.model_validate(
        corpo(
            documento__valores__trib__tribFed={
                "piscofins": {
                    "CST": "01",
                    "vBCPisCofins_cents": 15050,
                    "pAliqPis_ppm": 6500,
                    "pAliqCofins_ppm": 30000,
                    "vPis_cents": 98,
                    "vCofins_cents": 452,
                    "tpRetPisCofins": "0",
                },
                "vRetCP_cents": 1656,
                "vRetIRRF_cents": 226,
            },
            documento__IBSCBS={
                "indFinal": "1",
                "cIndOp": "100301",
                "valores": {"trib": {"CST": "000", "cClassTrib": "000001"}},
            },
        )
    )
    trib = pedido.documento.valores.trib
    assert trib.tribFed is not None and trib.tribFed.vRetCP_cents == 1656
    assert pedido.documento.IBSCBS is not None
    assert pedido.documento.IBSCBS.valores.trib.cClassTrib == "000001"


@pytest.mark.parametrize(
    ("trocas", "campo"),
    [
        ({"documento__valores__trib__tribMun__pAliq_ppm": 20137}, "pAliq_ppm"),
        ({"documento__valores__trib__tribMun__pAliq_ppm": 0.05}, "pAliq_ppm"),
        ({"documento__valores__vServPrest__vServ_cents": 0}, "vServ_cents"),
        ({"documento__valores__vServPrest__vServ_cents": "150.50"}, "vServ_cents"),
        ({"documento__serv__cServ__cTribNac": None}, "cTribNac"),
        ({"documento__serv__locPrest": None}, "locPrest"),
        ({"documento__valores__trib__tribMun__tribISSQN": None}, "tribISSQN"),
        ({"documento__valores__trib__tribMun__tpRetISSQN": None}, "tpRetISSQN"),
        ({"emitente__regTrib": None}, "regTrib"),
        ({"emitente__regTrib__regEspTrib": None}, "regEspTrib"),
        ({"documento__dCompet": None}, "dCompet"),
        ({"documento__tpEmit": "2"}, "tpEmit"),
        ({"documento__serie": "1"}, "serie"),
    ],
)
def test_onb_011_120_forma_recusada_sem_completar_nem_arredondar(
    trocas: dict[str, Any], campo: str
) -> None:
    with pytest.raises(ValidationError) as recusa:
        PedidoNfseV2In.model_validate(corpo(**trocas))
    assert campo in {str(erro["loc"][-1]) for erro in recusa.value.errors()}


@pytest.mark.parametrize(
    ("trocas", "texto"),
    [
        ({"documento__toma__CNPJ": "11222333000181"}, "CNPJ, CPF, NIF, cNaoNIF"),
        ({"documento__toma__CPF": None}, "CNPJ, CPF, NIF, cNaoNIF"),
        ({"documento__serv__locPrest__cPaisPrestacao": "US"}, "cLocPrestacao, cPaisPrestacao"),
        ({"documento__valores__trib__totTrib__indTotTrib": "0"}, "indTotTrib"),
        ({"documento__valores__trib__totTrib": {}}, "indTotTrib"),
        (
            {
                "documento__toma__end": {
                    "xLgr": "Rua A",
                    "nro": "1",
                    "xBairro": "Centro",
                }
            },
            "endNac, endExt",
        ),
        (
            {
                "documento__valores__trib__tribMun__BM": {
                    "nBM": "1" * 14,
                    "vRedBCBM_cents": 1,
                    "pRedBCBM_ppm": 100,
                }
            },
            "não ambos",
        ),
    ],
)
def test_onb_120_escolhas_do_leiaute_sao_exclusivas(trocas: dict[str, Any], texto: str) -> None:
    with pytest.raises(ValidationError, match=texto):
        PedidoNfseV2In.model_validate(corpo(**trocas))
