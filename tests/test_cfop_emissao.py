"""O CFOP que não vale é recusado antes de numerar, em todo modelo que o leva, pela mesma função (`app.tax.cfop.recusa`).

Para cada modelo: código fora da relação dele (ou inexistente), código de grupo e código fora de vigência na data de
emissão em Brasília, com o último dia aceito.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.fiscal import FUSO_BRASILIA
from app.nfe.base import ErroDeNFe

from tests import (
    cte_comum,
    cteos_comum,
    ctesimp_comum,
    nf3e_comum,
    nfcom_comum,
    nfe_conteudo_comum,
    nfgas_comum,
)
from tests.cfop_comum import por_vigencia
from tests.contrato_v2_comum import pedido as pedido_v2

#: 01h de 26/11 em UTC é 22h de 25/11 em Brasília: a data que vale é a de Brasília.
EMISSAO = datetime(2026, 11, 26, 1, 0, tzinfo=UTC)
DIA = date(2026, 11, 25)


def _nfe_v1(cfop: str) -> None:
    from app.nfe.pedido import PedidoNfeIn, montar_nota

    from tests.test_nfe_pedido import PEDIDO

    corpo = {**PEDIDO, "itens": [{**PEDIDO["itens"][0], "cfop": "5101"}]}
    nota = montar_nota(PedidoNfeIn.model_validate(corpo), numero=1)
    nota.dh_emissao = EMISSAO
    nota.itens[0].cfop = cfop
    nota.validar()


def _v2(corpo: dict, modelo: str, cfop: str) -> None:
    from app.contrato_v2.pedido import PedidoV2In, converter

    corpo["dhEmi"] = EMISSAO.isoformat()
    corpo["itens"] = [{**corpo["itens"][0], "CFOP": cfop}]
    converter(PedidoV2In.model_validate(corpo), modelo_codigo=modelo)


def _nfe_v2(cfop: str) -> None:
    _v2(pedido_v2(), "55", cfop)


def _nfce_v2(cfop: str) -> None:
    _v2(nfe_conteudo_comum.nfce_pagamentos(), "65", cfop)


def _cte(cfop: str) -> None:
    from app.cte.comum import conferir_cfop

    conferir_cfop(
        cfop,
        emissao=EMISSAO,
        uf_inicio="GO",
        uf_fim="DF",
        uf_emitente="GO",
        regra_uf_diversa_indevida="908",
    )


def _cte_gerador(cfop: str) -> None:
    from app.cte.gerador import _validar_cfop

    _validar_cfop(cte_comum.dados(cfop=cfop, data_emissao=EMISSAO))


def _ctesimp(cfop: str) -> None:
    from app.ctesimp.gerador import validar_regras

    validar_regras(ctesimp_comum.dados(cfop=cfop, data_emissao=EMISSAO))


def _cteos(cfop: str) -> None:
    from app.cteos.gerador import validar_regras

    validar_regras(cteos_comum.dados(cfop=cfop, data_emissao=EMISSAO))


def _nfcom(cfop: str) -> None:
    from app.nfcom.pedido import DocumentoNFComIn, EmitenteNFComIn, conferir

    documento = nfcom_comum.documento()
    documento["det"][0]["prod"]["CFOP"] = cfop
    conferir(
        EmitenteNFComIn.model_validate(nfcom_comum.emitente()),
        DocumentoNFComIn.model_validate(documento),
        dh_emissao=EMISSAO.astimezone(FUSO_BRASILIA),
        ambiente="homologacao",
    )


def _nfgas(cfop: str) -> None:
    from app.nfgas.pedido import DocumentoNFGasIn, EmitenteNFGasIn, conferir

    documento = nfgas_comum.documento()
    for det in documento["det"]:
        det["prod"]["CFOP"] = cfop
    conferir(
        EmitenteNFGasIn.model_validate(nfgas_comum.emitente()),
        DocumentoNFGasIn.model_validate(documento),
        dh_emissao=EMISSAO.astimezone(FUSO_BRASILIA),
        ambiente="homologacao",
    )


def _nf3e(cfop: str) -> None:
    from app.nf3e.gerador import Identidade, conferir
    from app.nf3e.pedido import NF3eIn

    corpo = nf3e_comum.pedido(dhEmi=EMISSAO.isoformat())
    corpo["itens"][0]["CFOP"] = cfop
    conferir(NF3eIn.model_validate(corpo), Identidade(numero=7, tp_amb="2", c_nf="1234567"))


#: modelo -> (função, CFOP aceito, código da rejeição).
MODELOS: dict[str, tuple[Callable[[str], Any], str, str]] = {
    "nfe-v1": (_nfe_v1, "5102", "770"),
    "nfe-v2": (_nfe_v2, "5102", "770"),
    "nfce-v2": (_nfce_v2, "5102", "770"),
    "cte": (_cte, "6353", "676"),
    "cte-gerador": (_cte_gerador, "6353", "676"),
    "cte-simplificado": (_ctesimp, "6353", "676"),
    "cte-os": (_cteos, "6357", "676"),
    "nfcom": (_nfcom, "5307", "433"),
    "nfgas": (_nfgas, "5352", "433"),
    "nf3e": (_nf3e, "5258", "433"),
}


def _texto(exc: Exception) -> str:
    return f"{exc} {exc.extras}" if isinstance(exc, ErroDeCliente) else str(exc)


@pytest.mark.parametrize("modelo", MODELOS)
def test_codigo_vigente_passa_ate_o_ultimo_dia(modelo: str, monkeypatch) -> None:
    emitir, cfop, _ = MODELOS[modelo]
    emitir(cfop)
    por_vigencia(monkeypatch, cfop, DIA, DIA)
    emitir(cfop)


@pytest.mark.parametrize("modelo", MODELOS)
@pytest.mark.parametrize("caso", ["revogado", "futuro", "inexistente", "grupo"])
def test_codigo_que_nao_vale_e_recusado(modelo: str, caso: str, monkeypatch) -> None:
    emitir, cfop, rejeicao = MODELOS[modelo]
    um_dia = timedelta(days=1)
    if caso == "revogado":
        por_vigencia(monkeypatch, cfop, date(2006, 1, 1), DIA - um_dia)
    elif caso == "futuro":
        por_vigencia(monkeypatch, cfop, DIA + um_dia, None)
    else:
        cfop = "5999" if caso == "inexistente" else "5100"
    with pytest.raises((ErroDeCliente, ErroDeNFe, ValueError)) as exc:
        emitir(cfop)
    assert rejeicao in _texto(exc.value)
    if caso in {"revogado", "futuro"}:
        assert "não vigora em 25/11/2026" in _texto(exc.value)


@pytest.mark.parametrize("modelo", ["cte", "cte-simplificado", "cte-os", "nfcom", "nfgas"])
def test_codigo_vigente_fora_da_relacao_do_leiaute(modelo: str) -> None:
    emitir, _, rejeicao = MODELOS[modelo]
    with pytest.raises((ErroDeCliente, ValueError)) as exc:
        emitir("5102")
    assert rejeicao in _texto(exc.value)
    assert "fora da relação de CFOP do leiaute" in _texto(exc.value)


@pytest.mark.parametrize("emitir", [_nfcom, _nfgas])
def test_item_sem_cfop_fica_com_a_regra_da_falta(emitir: Callable[[Any], None]) -> None:
    """540 (item com CST e sem CFOP), e não a 433."""
    with pytest.raises(ErroDeCliente) as exc:
        emitir(None)
    assert "rejeição 540" in _texto(exc.value) and "433" not in _texto(exc.value)


def test_nf3e_aceita_so_a_relacao_do_moc() -> None:
    """MOC NF3e, Visão Geral, item 7.8: 5.250 a 5.258. O 5.250 é de grupo na tabela, e o leiaute vale sobre ela."""
    from app.nf3e.gerador import CFOP_NF3E

    assert {f"525{n}" for n in range(9)} == CFOP_NF3E
    _nf3e("5250")
    with pytest.raises(ErroDeCliente) as exc:
        _nf3e("6251")
    assert "433" in _texto(exc.value)


@pytest.mark.parametrize("cfop", ["5353", "5100", "5999"])
def test_nfe_v1_recusa_ao_montar(cfop: str) -> None:
    from app.nfe.pedido import PedidoNfeIn, montar_nota

    from tests.test_nfe_pedido import PEDIDO

    corpo = {**PEDIDO, "itens": [{**PEDIDO["itens"][0], "cfop": cfop}]}
    with pytest.raises(ErroDeCliente, match=f"item 1: CFOP {cfop} .*rejeição 770") as exc:
        montar_nota(PedidoNfeIn.model_validate(corpo), numero=1)
    assert exc.value.codigo is CodigoErro.PEDIDO_INVALIDO


def test_v2_com_dhemi_de_ontem_usa_a_vigencia_de_ontem(monkeypatch) -> None:
    """O CFOP que acabou depois do `dhEmi` vale para a nota, mesmo montada quando ele já não vigora."""
    from app.contrato_v2.pedido import PedidoV2In, converter
    from app.nfe.pedido import montar_nota

    por_vigencia(monkeypatch, "5102", date(2006, 1, 1), DIA)
    convertido = converter(
        PedidoV2In.model_validate(pedido_v2(dhEmi=EMISSAO.isoformat())), modelo_codigo="55"
    )
    assert montar_nota(convertido.pedido, numero=1).itens[0].cfop == "5102"
