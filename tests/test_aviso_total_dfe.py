"""Aviso do `vTotDFe` com CBS e IBS por fora em 01 e 02/2027, pelas rotas v1 e v2 dos oito modelos.

A nota técnica vigente manda somar IBS e CBS ao total desde 01/01/2027, e o comunicado de 23/12/2026 diz que nada é cobrado
até 28/02/2027. A fórmula fica; a resposta avisa. PostgreSQL real e autorizador falso, dos dois lados da fronteira.
"""

from __future__ import annotations

import copy
import uuid
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

import pytest
from app.api.v1.bpe import evento_saida
from app.contrato_v2.tipos import arredonda_par
from app.core.resiliencia import registro_padrao
from app.db.models.invoice import NfeEvento
from app.tributario import aviso_total_dfe, incidencia
from lxml import etree

from tests import (
    bpe_comum,
    cte_comum,
    ctesimp_comum,
    nf3e_comum,
    nfag_comum,
    nfcom_comum,
    nfgas_comum,
)
from tests import contrato_v2_transportes_comum as transportes
from tests.test_bpe_evento_ibscbs import _dados, _montar
from tests.test_cteos_ibscbs import ibscbs as ibscbs_os
from tests.test_transportes_repeticao import ROTAS

ANTES, PRIMEIRO, VESPERA, INCIDENCIA = (
    "2026-12-31T23:59:00-03:00",
    "2027-01-01T00:00:00-03:00",
    "2027-02-28T23:59:00-03:00",
    "2027-03-01T00:00:00-03:00",
)
EM_TAGS = ("bpe", "nf3e", "nfcom", "nfag", "nfgas")
TRANSPORTES = {"cte": "cte", "cteos": "cte-os", "cte-simplificado": "cte-simplificado"}
MODELOS = (*EM_TAGS, *TRANSPORTES)
CALCULO = {
    "id": "c5d8a3f0-0000-4000-8000-000000000001",
    "motor": "fiscal-engine:v1",
    "arredondamento": "nbr5891-half-even-v1",
}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


# ------------------------------------------------------------------------------- pedidos com as alíquotas do ano


def _recalcular(grupo: dict[str, Any], quando: str) -> tuple[int, int, int]:
    """Alíquotas do ano no `gIBSCBS`: 0,1% e 0,9% em 2026; 0,05% + 0,05% e 10,4% em 2027."""
    uf, mun, cbs = (1000, 0, 9000) if quando < "2027" else (500, 500, 104000)
    base = grupo["vBC_cents"]
    v_uf, v_mun, v_cbs = (arredonda_par(Decimal(base * ppm) / 1_000_000) for ppm in (uf, mun, cbs))
    if "gIBSUF" in grupo:
        grupo["gIBSUF"] = {"pIBSUF_ppm": uf, "vIBSUF_cents": v_uf}
        grupo["gIBSMun"] = {"pIBSMun_ppm": mun, "vIBSMun_cents": v_mun}
        grupo["vIBS_cents"] = v_uf + v_mun
        grupo["gCBS"] = {"pCBS_ppm": cbs, "vCBS_cents": v_cbs}
    else:
        grupo.update(
            pIBSUF_ppm=uf,
            vIBSUF_cents=v_uf,
            pIBSMun_ppm=mun,
            vIBSMun_cents=v_mun,
            pCBS_ppm=cbs,
            vCBS_cents=v_cbs,
        )
    return v_uf, v_mun, v_cbs


def _pedido_em_tags(modelo: str, quando: str) -> dict[str, Any]:
    if modelo == "nf3e":
        corpo = nf3e_comum.pedido(dhEmi=quando)
        _recalcular(corpo["itens"][0]["IBSCBS"]["gIBSCBS"], quando)
        return corpo
    comum = {"bpe": bpe_comum, "nfcom": nfcom_comum, "nfag": nfag_comum, "nfgas": nfgas_comum}[
        modelo
    ]
    documento = comum.documento()
    if modelo == "bpe":
        embarque = (datetime.fromisoformat(quando) + timedelta(hours=8)).isoformat()
        documento["infPassagem"]["dhEmb"] = embarque
        documento["infViagem"][0]["dhViagem"] = embarque
        documento["imp"]["IBSCBS"] = bpe_comum.ibscbs()
        _recalcular(documento["imp"]["IBSCBS"]["gIBSCBS"], quando)
    else:
        imposto = documento["det"][0]["imposto"]
        if modelo == "nfcom":
            imposto["IBSCBS"] = {
                "CST": "000",
                "cClassTrib": "000001",
                "gIBSCBS": {"vBC_cents": 10000, "gIBSUF": {}},
            }
        v_uf, v_mun, v_cbs = _recalcular(imposto["IBSCBS"]["gIBSCBS"], quando)
        if modelo == "nfcom":
            documento["total"]["IBSCBSTot"] = {
                "vBCIBSCBS_cents": 10000,
                "gIBS": {
                    "gIBSUF": {"vIBSUF_cents": v_uf},
                    "gIBSMun": {"vIBSMun_cents": v_mun},
                    "vIBS_cents": v_uf + v_mun,
                },
                "gCBS": {"vCBS_cents": v_cbs},
            }
        else:
            documento["total"]["IBSCBSTot"].update(
                vIBSUF_cents=v_uf, vIBSMun_cents=v_mun, vIBS_cents=v_uf + v_mun, vCBS_cents=v_cbs
            )
    return {"dhEmi": quando, "emitente": comum.emitente(), "documento": documento}


def _valores(grupo: dict[str, Any], base: int, quando: str) -> dict[str, Any]:
    if quando < "2027":
        return grupo
    grupo = copy.deepcopy(grupo)
    ibs = (base * Decimal("0.0005")).quantize(Decimal("0.01"), ROUND_HALF_EVEN)
    grupo["valores"] = {
        "base": f"{base}.00",
        "ibs_uf": {"aliquota": "0.05", "valor": str(ibs)},
        "ibs_mun": {"aliquota": "0.05", "valor": str(ibs)},
        "valor_ibs": str(2 * ibs),
        "cbs": {"aliquota": "10.40", "valor": f"{base * Decimal('0.104'):.2f}"},
    }
    return grupo


def _pedido_de_transporte(modelo: str, quando: str) -> dict[str, Any]:
    corpo = transportes.pedido(modelo, data_emissao=quando)
    por_fora = quando >= "2027"
    if modelo == "cte":
        corpo["ibscbs"] = _valores(cte_comum.ibscbs_2026(), 100, quando)
        corpo["valor_total_dfe"] = "110.50" if por_fora else "100.00"
    elif modelo == "cteos":
        corpo["ibscbs"] = _valores(ibscbs_os(), 1000, quando)
        corpo["valor_total_dfe"] = "1105.00" if por_fora else "1000.00"
        corpo["modal"]["fretamento"]["dh_viagem"] = "2027-03-02T08:00:00-03:00"
    else:
        for entrega in corpo["entregas"]:
            entrega["ibscbs"] = _valores(ctesimp_comum.ibscbs_item(), 50, quando)
        corpo["valor_total_dfe"] = "110.48" if por_fora else "100.00"
    return corpo


def _pedido(modelo: str, quando: str) -> dict[str, Any]:
    if modelo in TRANSPORTES:
        return _pedido_de_transporte(modelo, quando)
    return _pedido_em_tags(modelo, quando)


# --------------------------------------------------------------------------------------------------- rotas


async def _preparar(
    modelo: str, cliente, sessao_db, transporte_falso, tenant_pronto
) -> dict[str, str]:
    """Autorizador falso do modelo; devolve o cabeçalho do tenant emitente."""
    if modelo in TRANSPORTES:
        await transportes.preparar(sessao_db, transporte_falso)
        return tenant_pronto["cabecalho"]
    if modelo == "nf3e":
        sessao_db.add_all(nf3e_comum.endpoints())
        await sessao_db.commit()

        async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            return nf3e_comum.ret_nf3e(nf3e_comum.chave_enviada(corpo))

        transporte_falso["impl"] = responder
        return tenant_pronto["cabecalho"]
    comum, criar, retorno = {
        "bpe": (bpe_comum, bpe_comum.tenant_bpe, bpe_comum.ret_bpe),
        "nfcom": (nfcom_comum, nfcom_comum.tenant_nfcom, nfcom_comum.ret_nfcom),
        "nfag": (nfag_comum, nfag_comum.tenant_nfag, nfag_comum.ret_nfag),
        "nfgas": (nfgas_comum, nfgas_comum.tenant_nfgas, nfgas_comum.ret_nfgas),
    }[modelo]
    tenant = await criar(cliente, sessao_db)
    await comum.cadastrar_endpoints(sessao_db)

    async def responder_em_tags(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        return retorno(comum.chave_do_envio(corpo))

    transporte_falso["impl"] = responder_em_tags
    return tenant["cabecalho"]


def _confere(avisos: list[dict[str, str]], quando: str) -> None:
    if quando not in (PRIMEIRO, VESPERA):
        assert avisos == []
        return
    [aviso] = avisos
    assert aviso["codigo"] == "TOTAL_COM_CBS_IBS_DE_TESTE"
    assert "não há cobrança de CBS e IBS até 28/02/2027" in aviso["mensagem"]
    assert "pode mudar com o ajuste das notas técnicas" in aviso["mensagem"]
    assert "23/12/2026" in aviso["fonte"]


def _total_por_fora(xml: bytes) -> bool:
    raiz = etree.fromstring(xml)
    total = Decimal(raiz.findtext(".//{*}vTotDFe"))
    documento = next(
        Decimal(valor)
        for tag in ("vNF", "vTPrest", "vBP")
        if (valor := raiz.findtext(f".//{{*}}{tag}")) is not None
    )
    return total > documento


@pytest.mark.parametrize("quando", [ANTES, PRIMEIRO, VESPERA, INCIDENCIA])
@pytest.mark.parametrize("modelo", MODELOS)
async def test_v2_avisa_na_emissao_e_na_consulta(
    cliente, sessao_db, transporte_falso, tenant_pronto, modelo: str, quando: str
) -> None:
    cabecalho = await _preparar(modelo, cliente, sessao_db, transporte_falso, tenant_pronto)
    referencia = uuid.uuid4().hex
    corpo = {
        **_pedido(modelo, quando),
        "referencia": referencia,
        "ambiente": "simulacao",
        "calculo": CALCULO,
    }
    emitida = await cliente.post(
        f"/v2/{modelo}/documentos",
        json=corpo,
        headers={**cabecalho, "Idempotency-Key": referencia},
    )
    assert emitida.status_code == 201, emitida.text
    _confere(emitida.json()["avisos"], quando)
    lida = await cliente.get(f"/v2/{modelo}/documentos/{referencia}", headers=cabecalho)
    assert lida.json()["avisos"] == emitida.json()["avisos"]
    # A fórmula da nota técnica não mudou: o total soma IBS e CBS em 2027, com ou sem aviso.
    xml = await cliente.get(f"/v2/{modelo}/documentos/{referencia}/xml", headers=cabecalho)
    assert _total_por_fora(xml.content) is (quando != ANTES)


@pytest.mark.parametrize("quando", [ANTES, PRIMEIRO, VESPERA, INCIDENCIA])
@pytest.mark.parametrize("modelo", MODELOS)
async def test_v1_avisa_na_emissao_na_repeticao_e_na_consulta(
    cliente, sessao_db, transporte_falso, tenant_pronto, modelo: str, quando: str
) -> None:
    cabecalho = await _preparar(modelo, cliente, sessao_db, transporte_falso, tenant_pronto)
    corpo = _pedido(modelo, quando)
    base = f"/v1/{modelo}"
    if modelo in TRANSPORTES:
        base = f"/v1/transportes/{TRANSPORTES[modelo]}"
        for campo in ("referencia", "ambiente", "calculo"):
            corpo.pop(campo)
        corpo |= {"numero": 1, "chave": ROTAS[TRANSPORTES[modelo]].chave}
    elif modelo != "nf3e":
        corpo["serie"] = 1
    com_chave = {**cabecalho, "Idempotency-Key": uuid.uuid4().hex}
    emitida = await cliente.post(f"{base}/emitir", json=corpo, headers=com_chave)
    assert emitida.status_code == (201 if modelo == "nf3e" else 200), emitida.text
    _confere(emitida.json()["avisos"], quando)
    repetida = await cliente.post(f"{base}/emitir", json=corpo, headers=com_chave)
    assert repetida.json()["avisos"] == emitida.json()["avisos"]
    if modelo not in ("cte", "cte-simplificado"):  # os dois não têm rota de situação na v1
        lida = await cliente.get(f"{base}/{emitida.json()['chave']}", headers=cabecalho)
        assert lida.status_code == 200, lida.text
        assert lida.json()["avisos"] == emitida.json()["avisos"]
    if modelo != "nf3e":  # a NF3e não tem rota que só gera
        corpo.pop("chave", None)
        corpo.pop("numero", None)
        gerada = await cliente.post(
            base, json=corpo, headers={**cabecalho, "Idempotency-Key": uuid.uuid4().hex}
        )
        assert gerada.status_code == 200, gerada.text
        esperado = "TOTAL_COM_CBS_IBS_DE_TESTE" if quando in (PRIMEIRO, VESPERA) else None
        assert gerada.headers.get("X-Aviso") == esperado


# ------------------------------------------------------------------------------------------------ o que não avisa


def _xml(momento: str = VESPERA, meio: str = "<IBSCBS/><vTotDFe>1.00</vTotDFe>") -> str:
    return f"<x><ide><dhEmi>{momento}</dhEmi></ide>{meio}</x>"


@pytest.mark.parametrize(
    "xml",
    [
        None,
        "",
        _xml(meio="<vTotDFe>1.00</vTotDFe>"),  # sem IBS e CBS, o total não os soma
        _xml(meio="<IBSCBS/>"),  # NF-e: sem vTotDFe
        "<x><IBSCBS/><vTotDFe>1.00</vTotDFe></x>",  # sem data não há como dizer
    ],
)
def test_sem_total_por_fora_nao_ha_aviso(xml: str | None) -> None:
    assert aviso_total_dfe.avisos_do_xml(xml) == []
    assert aviso_total_dfe.cabecalho_do_xml(xml) == {}


@pytest.mark.parametrize(
    ("momento", "avisa"),
    [
        ("2027-03-01T02:59:59+00:00", True),  # 28/02 às 23h59 em Brasília
        ("2027-03-01T03:00:00+00:00", False),
        ("2027-02-28T23:30:00-04:00", False),  # Amazonas: já é 01/03 em Brasília
        ("2027-01-01T02:59:59+00:00", False),
        ("2027-01-01T03:00:00+00:00", True),
    ],
)
def test_a_data_do_aviso_e_a_de_brasilia(momento: str, avisa: bool) -> None:
    assert bool(aviso_total_dfe.avisos_do_xml(_xml(momento))) is avisa


def test_o_aviso_acompanha_a_data_da_incidencia(monkeypatch) -> None:
    monkeypatch.setattr(incidencia, "INICIO_DA_INCIDENCIA", date(2027, 6, 1))
    [aviso] = aviso_total_dfe.avisos_do_xml(_xml("2027-05-31T10:00:00-03:00"))
    assert "até 31/05/2027" in aviso.mensagem
    assert aviso_total_dfe.avisos_do_xml(_xml("2027-06-01T10:00:00-03:00")) == []


@pytest.mark.parametrize(("momento", "avisa"), [(VESPERA, True), (INCIDENCIA, False)])
def test_excesso_de_bagagem_do_bpe_avisa_pelo_evento(momento: str, avisa: bool) -> None:
    """O evento 110117 tem `vTotDFe` próprio, com a mesma regra da nota técnica: vale o `dhEvento`."""
    xml = _montar(_dados(vTotDFe_cents=5050), momento=datetime.fromisoformat(momento))
    gravado = NfeEvento(tipo_evento="110117", sequencia=1, xml_evento=xml.decode())
    saida = evento_saida("4" * 44, gravado, aceito=True, duplicado=False)
    assert [aviso.codigo for aviso in saida.avisos] == [aviso_total_dfe.CODIGO] * avisa
