"""ONB-190: o grupo `IBSCBS` da NFCom com redução, diferimento, devolução e estorno, pelas regras da NT NFCom 2025.001 RTC
v1.14a (§5 e §8) e da NT NFCom 2026.002 v1.01a (§7).

A tabela da SVRS versionada (`app/tax/data/tabelas_rtc_svrs.json`) permite na NFCom os cClassTrib 200043 e 200044, com
60 % de redução. Sobre R$ 1.000,00 em 2026: IBS da UF 0,1 % x 0,4 = 0,04 % (R$ 0,40); CBS 0,9 % x 0,4 = 0,36 % (R$ 3,60).
"""

from __future__ import annotations

import copy
import re
from datetime import date
from typing import Any

import pytest
from app.core.catalogo_erros import ErroDeCliente
from app.dfe_servicos.totais import Regime
from lxml import etree

from tests import nfcom_comum as c
from tests.test_nfcom_pedido import _conferir, _recusa
from tests.test_nfcom_v2 import _emitir, pedido
from tests.verificacao_xmldsig import erros_xsd

NS = f"{{{c.NS}}}"


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_nfcom(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


def _parcela(sufixo: str, aliquota: int, efetiva: int, valor: int, **extra: Any) -> dict[str, Any]:
    return {
        f"p{sufixo}_ppm": aliquota,
        "gRed": {"pRedAliq_ppm": 600_000, "pAliqEfet_ppm": efetiva},
        f"v{sufixo}_cents": valor,
        **extra,
    }


def _reduzido(codigo: str = "200043") -> dict[str, Any]:
    return {
        "CST": "200",
        "cClassTrib": codigo,
        "gIBSCBS": {
            "vBC_cents": 100_000,
            "gIBSUF": _parcela("IBSUF", 1000, 400, 40),
            "gIBSMun": _parcela("IBSMun", 0, 0, 0),
            "vIBS_cents": 40,
            "gCBS": _parcela("CBS", 9000, 3600, 360),
        },
    }


def _total(uf: int = 40, cbs: int = 360, /, **parcelas: Any) -> dict[str, Any]:
    return {
        "vBCIBSCBS_cents": 100_000,
        "gIBS": {
            "gIBSUF": {"vIBSUF_cents": uf, **parcelas.get("uf", {})},
            "gIBSMun": {"vIBSMun_cents": 0},
            "vIBS_cents": uf,
        },
        "gCBS": {"vCBS_cents": cbs, **parcelas.get("cbs", {})},
    }


def _documento(ibscbs: dict[str, Any], total: dict[str, Any] | None) -> dict[str, Any]:
    documento = c.documento()
    documento["det"][0]["imposto"]["IBSCBS"] = ibscbs
    if total is not None:
        documento["total"]["IBSCBSTot"] = total
    return documento


def _com_devolucao() -> tuple[dict[str, Any], dict[str, Any]]:
    """Redução e devolução de 50 % na UF (R$ 0,20) e de 25 % na CBS (R$ 0,90)."""
    ibscbs = _reduzido()
    g = ibscbs["gIBSCBS"]
    g["gIBSUF"].update(gDevTrib={"pDevTrib_ppm": 500_000, "vDevTrib_cents": 20}, vIBSUF_cents=20)
    g["gCBS"].update(gDevTrib={"pDevTrib_ppm": 250_000, "vDevTrib_cents": 90}, vCBS_cents=270)
    g["vIBS_cents"] = 20
    return ibscbs, _total(20, 270, uf={"vDevTrib_cents": 20}, cbs={"vDevTrib_cents": 90})


async def _xml(cliente, tenant, documento: dict[str, Any]) -> etree._Element:
    corpo = pedido(documento=documento)
    resposta = await _emitir(cliente, tenant, corpo)
    assert resposta.status_code == 201 and resposta.json()["estado"] == "autorizado", resposta.text
    xml = await cliente.get(
        f"/v2/nfcom/documentos/{corpo['referencia']}/xml", headers=tenant["cabecalho"]
    )
    assert erros_xsd(xml.content, "nfcom-1.00/procNFCom_v1.00.xsd") == []
    return etree.fromstring(xml.content)


def _texto(raiz: etree._Element, caminho: str) -> str | None:
    return raiz.findtext(".//" + "/".join(f"{NS}{tag}" for tag in caminho.split("/")))


@pytest.mark.parametrize("codigo", ["200043", "200044"])
async def test_onb_190_v2_leva_a_reducao_do_cclasstrib_ao_xml(cliente, tenant, codigo) -> None:
    """Pelo `/v2`, com FUST, FUNTTEL e Pix: tudo o que o cliente mandou sai no XML autorizado e válido no XSD."""
    documento = _documento(_reduzido(codigo), _total())
    documento["det"][0]["imposto"].update(
        FUST={"vBC_cents": 10_000, "pFUST_ppm": 10_000, "vFUST_cents": 100},
        FUNTTEL={"vBC_cents": 10_000, "pFUNTTEL_ppm": 5_000, "vFUNTTEL_cents": 50},
    )
    documento["total"].update(vFUST_cents=100, vFUNTTEL_cents=50)
    documento["gFat"].update(dPerUsoIni="2026-11-01", dPerUsoFim="2026-11-30")
    documento["gFat"]["gPIX"] = {"urlQRCodePIX": "pix.example.test/qr/v2/abc"}

    raiz = await _xml(cliente, tenant, documento)

    assert _texto(raiz, "IBSCBS/cClassTrib") == codigo
    for grupo, efetiva, valor in (
        ("gIBSUF", "0.04", ("vIBSUF", "0.40")),
        ("gIBSMun", "0.00", ("vIBSMun", "0.00")),
        ("gCBS", "0.36", ("vCBS", "3.60")),
    ):
        assert _texto(raiz, f"gIBSCBS/{grupo}/gRed/pRedAliq") == "60.00"
        assert _texto(raiz, f"gIBSCBS/{grupo}/gRed/pAliqEfet") == efetiva
        assert _texto(raiz, f"gIBSCBS/{grupo}/{valor[0]}") == valor[1]
    assert _texto(raiz, "IBSCBSTot/gIBS/vIBS") == "0.40"
    assert _texto(raiz, "IBSCBSTot/gCBS/vCBS") == "3.60"
    assert _texto(raiz, "FUST/vFUST") == "1.00" and _texto(raiz, "FUNTTEL/vFUNTTEL") == "0.50"
    assert _texto(raiz, "gFat/gPIX/urlQRCodePIX") == "pix.example.test/qr/v2/abc"
    # Assinante, período, vencimento e código de barras, como vieram.
    for caminho, valor in (
        ("assinante/iCodAssinante", "ASS-0001"),
        ("assinante/tpAssinante", "3"),
        ("assinante/nContrato", "CT-2025-1"),
        ("gFat/CompetFat", "202612"),
        ("gFat/dVencFat", "2026-12-28"),
        ("gFat/dPerUsoIni", "2026-11-01"),
        ("gFat/dPerUsoFim", "2026-11-30"),
        ("gFat/codBarras", documento["gFat"]["codBarras"]),
        ("ICMS00/vICMS", "18.00"),
        ("PIS/vPIS", "0.65"),
        ("COFINS/vCOFINS", "3.00"),
    ):
        assert _texto(raiz, caminho) == valor, caminho


async def test_onb_190_v2_recusa_cclass_fora_da_tabela_e_tributo_divergente(
    cliente, tenant
) -> None:
    for alterar, codigo in (
        (lambda det: det["prod"].update(cClass="9999999"), "REGRA_LEIAUTE"),
        (lambda det: det["imposto"]["ICMS00"].update(vICMS_cents=1801), "TRIBUTO_INCONSISTENTE"),
    ):
        documento = c.documento()
        alterar(documento["det"][0])
        recusada = await _emitir(cliente, tenant, pedido(documento=documento))
        assert recusada.status_code == 422 and recusada.json()["codigo"] == codigo, recusada.text


async def test_onb_190_v2_leva_a_devolucao_e_o_total_dela_ao_xml(cliente, tenant) -> None:
    raiz = await _xml(cliente, tenant, _documento(*_com_devolucao()))

    assert _texto(raiz, "gIBSCBS/gIBSUF/gDevTrib/pDevTrib") == "50.00"
    assert _texto(raiz, "gIBSCBS/gIBSUF/gDevTrib/vDevTrib") == "0.20"
    assert _texto(raiz, "gIBSCBS/gIBSUF/vIBSUF") == "0.20"
    assert _texto(raiz, "IBSCBSTot/gIBS/gIBSUF/vDevTrib") == "0.20"
    assert _texto(raiz, "IBSCBSTot/gCBS/vDevTrib") == "0.90"
    assert _texto(raiz, "IBSCBSTot/gCBS/vDif") == "0.00"


async def test_onb_190_v2_doacao_com_estorno_de_credito(cliente, tenant) -> None:
    """410026 exige doação e estorno (indicadores da tabela da SVRS); sem `gIBSCBS`, o total leva só o estorno."""
    estorno = {"vIBSEstCred_cents": 11, "vCBSEstCred_cents": 22}
    ibscbs = {"CST": "410", "cClassTrib": "410026", "indDoacao": "1", "gEstornoCred": estorno}
    total = {**_total(0, 0), "vBCIBSCBS_cents": 0, "gEstornoCred": estorno}

    raiz = await _xml(cliente, tenant, _documento(ibscbs, total))

    assert _texto(raiz, "imposto/IBSCBS/gEstornoCred/vIBSEstCred") == "0.11"
    assert _texto(raiz, "IBSCBSTot/gEstornoCred/vCBSEstCred") == "0.22"


def _mudar(ibscbs: dict[str, Any], caminho: str, valor: Any) -> dict[str, Any]:
    novo = copy.deepcopy(ibscbs)
    alvo = novo["gIBSCBS"]
    *grupos, campo = caminho.split(".")
    for grupo in grupos:
        alvo = alvo[grupo]
    if valor is None:
        del alvo[campo]
    else:
        alvo[campo] = valor
    return novo


DIF = {"pDif_ppm": 100_000, "vDif_cents": 4}


@pytest.mark.parametrize(
    ("caminho", "valor", "rejeicao"),
    [
        ("gIBSUF.gRed", None, 366),
        ("gIBSMun.gRed", None, 369),
        ("gCBS.gRed", None, 383),
        ("gIBSUF.gRed.pRedAliq_ppm", 500_000, 389),
        ("gIBSMun.gRed.pRedAliq_ppm", 500_000, 391),
        ("gCBS.gRed.pRedAliq_ppm", 500_000, 393),
        ("gIBSUF.gDif", DIF, 368),
        ("gIBSMun.gDif", DIF, 382),
        ("gCBS.gDif", DIF, 385),
        ("gIBSUF.gDevTrib", {"vDevTrib_cents": 0}, 1040),
        ("gIBSMun.gDevTrib", {"vDevTrib_cents": 0}, 1042),
        ("gCBS.gDevTrib", {"vDevTrib_cents": 0}, 1044),
        ("gCBS.gALCZFMCBS", {"pAliqEfetRegCBS_ppm": 9000, "vTribRegCBS_cents": 900}, 1021),
        (
            "gTribCompraGov",
            {
                "pAliqIBSUF_ppm": 1000,
                "vTribIBSUF_cents": 40,
                "pAliqIBSMun_ppm": 0,
                "vTribIBSMun_cents": 0,
                "pAliqCBS_ppm": 9000,
                "vTribCBS_cents": 360,
            },
            399,
        ),
    ],
)
def test_onb_190_grupo_exigido_ou_vedado_pela_tabela_cita_a_rejeicao(
    caminho, valor, rejeicao
) -> None:
    codigo, detalhes = _recusa(_documento(_mudar(_reduzido(), caminho, valor), _total()))
    assert codigo == "REGRA_LEIAUTE"
    assert any(f"(rejeição {rejeicao}," in d["regra"] for d in detalhes), detalhes


@pytest.mark.parametrize(
    ("caminho", "valor", "rejeicao"),
    [
        ("gIBSUF.gRed.pAliqEfet_ppm", 401, 390),
        ("gIBSUF.gRed.pAliqEfet_ppm", 399, 390),
        ("gIBSMun.gRed.pAliqEfet_ppm", 1, 392),
        ("gCBS.gRed.pAliqEfet_ppm", 3601, 394),
        ("gIBSUF.gDevTrib.vDevTrib_cents", 19, 1041),
        ("gCBS.gDevTrib.vDevTrib_cents", 89, 1045),
        ("gIBSUF.vIBSUF_cents", 21, 318),
        ("gCBS.vCBS_cents", 271, 327),
        ("gIBSUF.gDevTrib.vDevTrib_cents", 41, 395),
        ("gCBS.gDevTrib.vDevTrib_cents", 361, 397),
        ("vIBS_cents", 21, 317),
    ],
)
def test_onb_190_conta_divergente_cita_a_rejeicao(caminho, valor, rejeicao) -> None:
    ibscbs, total = _com_devolucao()
    codigo, detalhes = _recusa(_documento(_mudar(ibscbs, caminho, valor), total))
    assert codigo == "TRIBUTO_INCONSISTENTE"
    assert any(f"(rejeição {rejeicao}," in d["regra"] for d in detalhes), detalhes


def test_onb_190_reducao_em_cst_que_a_veda() -> None:
    ibscbs = {**_reduzido("000001"), "CST": "000"}
    codigo, detalhes = _recusa(_documento(ibscbs, _total()))
    assert codigo == "REGRA_LEIAUTE"
    citadas = {d["regra"].split("rejeição ")[1][:3] for d in detalhes}
    assert {"367", "381", "384"} <= citadas


@pytest.mark.parametrize(
    ("ibscbs", "rejeicao"),
    [
        ({"CST": "410", "cClassTrib": "410026", "indDoacao": "1"}, 304),
        ({"CST": "410", "cClassTrib": "410003"}, 1057),
        ({"CST": "410", "cClassTrib": "410001", "indDoacao": "1"}, 1056),
        (
            {
                "CST": "410",
                "cClassTrib": "410001",
                "gEstornoCred": {"vIBSEstCred_cents": 0, "vCBSEstCred_cents": 0},
            },
            303,
        ),
        ({**_reduzido("410001"), "CST": "410"}, 314),
    ],
)
def test_onb_190_estorno_doacao_e_grupo_pelo_indicador(ibscbs, rejeicao) -> None:
    codigo, detalhes = _recusa(_documento(ibscbs, _total()))
    assert codigo == "REGRA_LEIAUTE"
    assert any(f"(rejeição {rejeicao}," in d["regra"] for d in detalhes), detalhes


def test_onb_190_total_da_devolucao_ausente_ou_errado_diverge() -> None:
    ibscbs, total = _com_devolucao()
    assert _conferir(_documento(ibscbs, total)).ibscbs.uf == (0, 20)
    del total["gIBS"]["gIBSUF"]["vDevTrib_cents"]
    total["gCBS"]["vDevTrib_cents"] = 91
    total["gIBS"]["gIBSMun"]["vDif_cents"] = 1
    total["gEstornoCred"] = {"vIBSEstCred_cents": 2, "vCBSEstCred_cents": 0}
    codigo, detalhes = _recusa(_documento(ibscbs, total))
    assert codigo == "TOTAL_DIVERGENTE"
    assert {d["tag"]: (d["esperado"], d["recebido"]) for d in detalhes} == {
        "total.IBSCBSTot.gIBS.gIBSUF.vDevTrib_cents": (20, None),
        "total.IBSCBSTot.gCBS.vDevTrib_cents": (90, 91),
        "total.IBSCBSTot.gIBS.gIBSMun.vDif_cents": (0, 1),
        "total.IBSCBSTot.gEstornoCred.vIBSEstCred_cents": (0, 2),
    }


def test_onb_190_item_de_deducao_subtrai_a_devolucao() -> None:
    """Anexo I, "Observação geral do grupo totais" (depois da G138): cada campo do total soma ou deduz pelo cClass."""
    ibscbs, _ = _com_devolucao()
    documento = c.documento()
    deducao = c.item()
    deducao["prod"]["cClass"] = "5900101"
    documento["det"] = [c.item(), deducao]
    for det in documento["det"]:
        det["imposto"]["IBSCBS"] = copy.deepcopy(ibscbs)
    from app.nfcom.pedido import DocumentoNFComIn, calcular_totais

    totais = calcular_totais(
        DocumentoNFComIn.model_validate(documento),
        regime=Regime(date(2027, 2, 28), homologacao=True),
    ).ibscbs
    assert (totais.uf, totais.cbs, totais.vIBS, totais.vCBS) == ((0, 0), (0, 0), 0, 0)


def _rejeicoes(documento: dict[str, Any], crt: str) -> set[str]:
    """Os códigos de rejeição citados na recusa; vazio quando o pedido passa."""
    try:
        _conferir(documento, emitente=c.emitente(CRT=crt))
    except ErroDeCliente as recusa:
        texto = str(recusa.extras["detalhes"])
        return set(re.findall(r"rejeição ([0-9]+)", texto))
    return set()


@pytest.mark.parametrize("cst", ["000", "200"])
def test_onb_190_regra_006_gibscbs_exigido_pelo_cst_no_regime_normal(cst) -> None:
    codigo_trib = {"000": "000001", "200": "200043"}[cst]
    documento = _documento({"CST": cst, "cClassTrib": codigo_trib}, None)
    codigo, detalhes = _recusa(documento, emitente=c.emitente(CRT="3"))
    assert codigo == "REGRA_LEIAUTE"
    assert ["regra 006 (rejeição 315," in d["regra"] for d in detalhes] == [True]
    # NT 2026.005 v1.02 §6, regra 01: a exceção do CRT 2 está riscada (p. 6). Fica a do CRT 1 sem tpRegimeIBSCBS, que em
    # troca leva o gTribSN (1101); o CRT 2 leva os dois grupos (315 e 1103).
    assert _rejeicoes(documento, "1") == {"1101"}
    assert _rejeicoes(documento, "2") == {"315", "1103"}
    com_grupo = copy.deepcopy(documento)
    com_grupo["det"][0]["imposto"]["IBSCBS"]["gTribSN"] = {
        "gIBSSN": {"pIBSSN_ppm": 1230, "vIBSSN_cents": 12},
        "gCBSSN": {"pCBSSN_ppm": 4560, "vCBSSN_cents": 46},
    }
    assert _rejeicoes(com_grupo, "1").isdisjoint({"315", "1101"})
    # E o CST que veda o grupo não o exige.
    assert _conferir(_documento({"CST": "410", "cClassTrib": "410001"}, None)).ibscbs is None


def test_onb_190_doacao_para_o_mesmo_cnpj_base_do_emitente() -> None:
    """NT 2026.004 v1.02 §3 (rejeição 1055)."""
    estorno = {"vIBSEstCred_cents": 11, "vCBSEstCred_cents": 22}
    documento = _documento(
        {"CST": "410", "cClassTrib": "410026", "indDoacao": "1", "gEstornoCred": estorno},
        {**_total(0, 0), "vBCIBSCBS_cents": 0, "gEstornoCred": estorno},
    )
    documento["dest"].update(CPF=None, CNPJ="11222333000262")
    codigo, detalhes = _recusa(documento)
    assert codigo == "REGRA_LEIAUTE" and "(rejeição 1055," in detalhes[0]["regra"]
    documento["dest"]["CNPJ"] = "11444777000161"
    assert _conferir(documento).ibscbs.estorno == (11, 22)


async def test_onb_190_total_zerado_com_item_que_so_classifica_vai_ao_xml(cliente, tenant) -> None:
    zerado = {**_total(0, 0), "vBCIBSCBS_cents": 0}
    classifica = {"CST": "410", "cClassTrib": "410001"}

    raiz = await _xml(cliente, tenant, _documento(classifica, zerado))

    assert _texto(raiz, "IBSCBSTot/vBCIBSCBS") == "0.00"
    assert _texto(raiz, "IBSCBSTot/gCBS/vCBS") == "0.00"
    codigo, detalhes = _recusa(_documento(classifica, {**zerado, "vBCIBSCBS_cents": 1}))
    assert codigo == "TOTAL_DIVERGENTE" and len(detalhes) == 1


async def test_onb_190_pedido_gravado_antes_dos_grupos_repete_igual(cliente, tenant) -> None:
    """Os campos novos ausentes não entram na impressão: o hash do pedido antigo continua o mesmo."""
    from app.api.v2.nfcom import PedidoNFComV2In

    corpo = pedido(documento=_documento(_simples(), _total(100, 900)))
    dump = PedidoNFComV2In.model_validate(corpo).model_dump(mode="json", exclude_none=True)
    assert dump["documento"]["total"]["IBSCBSTot"] == corpo["documento"]["total"]["IBSCBSTot"]
    assert (
        dump["documento"]["det"][0]["imposto"]["IBSCBS"]
        == corpo["documento"]["det"][0]["imposto"]["IBSCBS"]
    )
    assert (await _emitir(cliente, tenant, corpo)).status_code == 201
    assert (await _emitir(cliente, tenant, corpo)).status_code == 200


def _simples() -> dict[str, Any]:
    ibscbs = {**_reduzido("000001"), "CST": "000"}
    g = ibscbs["gIBSCBS"]
    for grupo, campo, valor in (
        ("gIBSUF", "vIBSUF_cents", 100),
        ("gIBSMun", "vIBSMun_cents", 0),
        ("gCBS", "vCBS_cents", 900),
    ):
        del g[grupo]["gRed"]
        g[grupo][campo] = valor
    g["vIBS_cents"] = 100
    return ibscbs
