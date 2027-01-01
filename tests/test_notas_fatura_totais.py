"""Totais com sinal de NF3e, NFCom, NFAg e NFGás, pelas rotas v1 e v2 e no XSD oficial, com PostgreSQL real e autorizador falso.

Fontes: observação geral do grupo totais do Anexo I de cada MOC (NF3e p. 24, NFCom p. 20, NFAg e NFGás p. 23) e NT 2027.001 v1.00
de cada modelo: cronograma (p. 3: homologação até 11/01/2027, produção até 18/01/2027), sinal (NF3e, NFAg e NFGás §4, pp. 5-6;
NFCom §7, pp. 9-10), disposição transitória (§4.1, p. 7; NFCom §7.1, p. 10), resíduo de R$ 0,01 e crédito maior que a fatura
(NF3e e NFAg §§5.4 e 5.5, p. 10; NFCom §§8.4 e 8.5, p. 13; NFGás §§7.4 e 7.5, p. 10) e, na NFGás, o ICMS ST no `vNF` (§6, p. 7).
"""

from __future__ import annotations

import copy
import uuid
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest
from app.core import idempotencia_corpo
from app.db.models.invoice import FiscalDocument
from app.dfe_servicos.ibscbs import TotaisIbsCbs
from app.dfe_servicos.totais import Regime
from app.nf3e.pedido import NF3eIn
from app.nfcom.pedido import DocumentoNFComIn
from hypothesis import example, given
from hypothesis import strategies as st
from lxml import etree
from sqlalchemy import select

from tests import nf3e_comum
from tests import propriedades as _perfil  # noqa: F401  (registra o perfil do hypothesis)
from tests.impressos_comum import ler_paginas
from tests.notas_fatura_comum import (
    AJUSTE,
    DEDUCAO,
    MODELOS,
    SOMA,
    VPROD,
    devolver,
    documento_v2,
    emitir_v2,
    imposto,
    informar,
    itens,
    linha,
    pedido,
    prod,
    reais,
    total,
)
from tests.test_aviso_total_dfe import (
    ANTES,
    INCIDENCIA,
    PRIMEIRO,
    VESPERA,
    _no_xsd,
    _pedido_em_tags,
    _preparar,
    _recalcular,
    em_producao,
)
from tests.test_aviso_total_dfe import _circuitos_limpos as _circuitos_limpos
from tests.test_dace_modelo import _linhas

VESPERA_HOMOLOGACAO, HOMOLOGACAO = "2027-01-10T23:59:00-03:00", "2027-01-11T00:00:00-03:00"
VESPERA_PRODUCAO, PRODUCAO = "2027-01-17T23:59:00-03:00", "2027-01-18T00:00:00-03:00"


@pytest.fixture
async def cabecalho(cliente, sessao_db, transporte_falso, tenant_pronto, modelo: str) -> Any:
    return await _preparar(modelo, cliente, sessao_db, transporte_falso, tenant_pronto)


# ------------------------------------------------------------------------------------------------- sinal


@pytest.mark.parametrize("quando", [ANTES, INCIDENCIA])
@pytest.mark.parametrize("modelo", MODELOS)
async def test_deducao_e_devolucao_subtraem_e_as_duas_juntas_somam(
    cliente, cabecalho, modelo: str, quando: str
) -> None:
    corpo = pedido(
        modelo,
        quando,
        linha(modelo, 1000, cclass=DEDUCAO[modelo]),
        linha(modelo, 500, cclass=SOMA[modelo], devolucao=True),
        linha(modelo, 200, cclass=DEDUCAO[modelo], devolucao=True),
        v_prod=VPROD[modelo] - 1300,
    )
    raiz = await documento_v2(cliente, modelo, cabecalho, corpo)
    esperado = reais(VPROD[modelo] - 1300)
    assert (total(raiz, "vProd"), total(raiz, "vNF")) == (esperado, esperado)
    assert len(raiz.findall(".//{*}prod/{*}indDevolucao")) == 2


@pytest.mark.parametrize("modelo", MODELOS)
async def test_a_devolucao_desfaz_todos_os_totais_do_item(cliente, cabecalho, modelo: str) -> None:
    """Dois itens iguais e a devolução de um deles: o grupo `total` inteiro é o da nota com um item só."""
    um = _pedido_em_tags(modelo, INCIDENCIA)
    tres = copy.deepcopy(um)
    unico = itens(modelo, tres)[0]
    itens(modelo, tres).extend(
        [copy.deepcopy(unico), devolver(modelo, copy.deepcopy(unico))],
    )
    totais = [
        etree.tostring(
            (await documento_v2(cliente, modelo, cabecalho, corpo)).find(".//{*}total"),
            method="c14n",
        )
        for corpo in (um, tres)
    ]
    assert totais[0] == totais[1]
    assert b"<vCBS>0.00<" not in totais[0]


@pytest.mark.parametrize("modelo", MODELOS)
async def test_v1_grava_a_devolucao_com_sinal(cliente, sessao_db, cabecalho, modelo: str) -> None:
    corpo = pedido(
        modelo,
        PRODUCAO,
        linha(modelo, 700, cclass=SOMA[modelo], devolucao=True),
        v_prod=VPROD[modelo] - 700,
    )
    emitida = await _emitir_v1(cliente, modelo, cabecalho, corpo)
    assert emitida.status_code in (200, 201), emitida.text
    xml = (await sessao_db.scalar(select(FiscalDocument.xml_autorizado))).encode()
    assert total(etree.fromstring(xml), "vNF") == reais(VPROD[modelo] - 700)
    _no_xsd(xml)


async def _emitir_v1(cliente: Any, modelo: str, cabecalho: dict[str, str], corpo: Any) -> Any:
    return await cliente.post(
        f"/v1/{modelo}/emitir",
        json=corpo | {"serie": 1},
        headers={**cabecalho, "Idempotency-Key": uuid.uuid4().hex},
    )


# ------------------------------------------------------------------------- resíduo de R$ 0,01 e soma negativa


@pytest.mark.parametrize(
    ("quando", "ambiente", "aceita"),
    [
        (VESPERA_HOMOLOGACAO, "homologacao", False),
        (HOMOLOGACAO, "homologacao", True),
        (VESPERA_PRODUCAO, "producao", False),
        (PRODUCAO, "producao", True),
    ],
)
@pytest.mark.parametrize("modelo", MODELOS)
async def test_soma_de_um_centavo_negativo_vira_zero_na_data_de_cada_ambiente(
    cliente, sessao_db, transporte_falso, cabecalho, modelo, quando, ambiente, aceita
) -> None:
    corpo = pedido(
        modelo, quando, linha(modelo, VPROD[modelo] + 1, cclass=DEDUCAO[modelo]), v_prod=0
    )
    if ambiente == "producao":
        await em_producao(sessao_db, transporte_falso, modelo)
        corpo["ambiente"] = "producao"
    emitida = await _emitir_v1(cliente, modelo, cabecalho, corpo)
    if not aceita:
        assert emitida.status_code == 422, emitida.text
        assert "soma negativa" in emitida.text
        return
    assert emitida.status_code in (200, 201), emitida.text
    xml = (await sessao_db.scalar(select(FiscalDocument.xml_autorizado))).encode()
    raiz = etree.fromstring(xml)
    assert (total(raiz, "vProd"), total(raiz, "vNF")) == ("0.00", "0.00")
    _no_xsd(xml)


@pytest.mark.parametrize(
    ("quando", "excesso"), [(ANTES, 18), (PRIMEIRO, 18), (HOMOLOGACAO, 2), (INCIDENCIA, 2)]
)
@pytest.mark.parametrize("modelo", MODELOS)
async def test_credito_maior_que_a_fatura_e_recusado_em_qualquer_data(
    cliente, cabecalho, modelo: str, quando: str, excesso: int
) -> None:
    """NT 2027.001, "Créditos superiores ao valor da fatura": 17,62 com dedução de 17,80 dá -0,18, e a dedução fica em 17,62."""
    ajuda = linha(modelo, 1762, cclass=SOMA[modelo])
    corpo = _pedido_em_tags(modelo, quando)
    base = itens(modelo, corpo)[0]
    corpo_ok = pedido(
        modelo,
        quando,
        ajuda,
        linha(modelo, 1762, cclass=DEDUCAO[modelo]),
        v_prod=VPROD[modelo],
    )
    raiz = await documento_v2(cliente, modelo, cabecalho, corpo_ok)
    assert total(raiz, "vProd") == reais(VPROD[modelo])

    itens(modelo, corpo).append(
        linha(modelo, prod(modelo, base)["vProd_cents"] + excesso, cclass=DEDUCAO[modelo])
    )
    informar(modelo, corpo, vProd_cents=0, vNF_cents=0)
    recusada = await emitir_v2(cliente, modelo, cabecalho, corpo)
    assert recusada.status_code == 422, recusada.text
    assert "REGRA_LEIAUTE" in recusada.text
    assert {"nf3e": "497", "nfcom": "514", "nfag": "§§5.3.1 e 5.5", "nfgas": "514"}[
        modelo
    ] in recusada.text


@pytest.mark.parametrize(
    ("quando", "aceita"),
    [(ANTES, False), (PRIMEIRO, True), (VESPERA_HOMOLOGACAO, True), (HOMOLOGACAO, False)],
)
@pytest.mark.parametrize("modelo", MODELOS)
async def test_cbs_negativa_vai_zerada_so_na_transicao(
    cliente, cabecalho, modelo: str, quando: str, aceita: bool
) -> None:
    """O item vem com a CBS de 2026 (0,9%) e a devolução com a de 2027 (10,4%), as duas aceitas em homologação até 28/02/2027: a
    base fecha em zero e a CBS fica negativa."""
    corpo = _pedido_em_tags(modelo, ANTES)
    corpo["dhEmi"] = quando
    volta = devolver(modelo, copy.deepcopy(itens(modelo, corpo)[0]))
    _recalcular(imposto(modelo, volta)["IBSCBS"]["gIBSCBS"], PRIMEIRO)
    itens(modelo, corpo).append(volta)
    if modelo != "nf3e":
        informado = _zerado(corpo["documento"]["total"])
        # O município fica negativo e vai zerado: o total do IBS é só o da UF (rejeição 356).
        uf = {"nfcom": 10 - 5, "nfag": 5 - 2, "nfgas": 25 - 12}[modelo]
        if modelo == "nfcom":
            informado["IBSCBSTot"]["gIBS"] |= {"gIBSUF": {"vIBSUF_cents": uf}, "vIBS_cents": uf}
        else:
            informado["IBSCBSTot"] |= {"vIBSUF_cents": uf, "vIBS_cents": uf}
        corpo["documento"]["total"] = informado
    corpo |= {"vNF_cents": 0} if modelo == "nf3e" else {}
    emitida = await emitir_v2(cliente, modelo, cabecalho, corpo)
    if aceita:
        assert emitida.status_code == 201, emitida.text
        raiz = await documento_v2(cliente, modelo, cabecalho, corpo)
        assert raiz.findtext(".//{*}IBSCBSTot//{*}vCBS") == "0.00"
    else:
        assert emitida.status_code == 422, emitida.text
        assert "vCBS" in emitida.text and "soma negativa" in emitida.text


def _zerado(valor: Any) -> Any:
    if isinstance(valor, dict):
        return {k: _zerado(v) for k, v in valor.items()}
    return 0


# ------------------------------------------------------------------------------------------ regras da NFGás


def _nfgas_com_st(quando: str, v_nf: int) -> dict[str, Any]:
    corpo = _pedido_em_tags("nfgas", quando)
    grupo = itens("nfgas", corpo)[0]["imposto"]
    base = {k: v for k, v in grupo.pop("ICMS00").items() if k != "CST"}
    grupo["ICMS10"] = {
        "CST": "10",
        "modBC": "1",
        **base,
        "modBCST": "2",
        "vBCST_cents": 35000,
        "pICMSST_ppm": 170000,
        "vICMSST_cents": 5950,
        "pFCPST_ppm": 20000,
        "vFCPST_cents": 700,
    }
    corpo["documento"]["total"]["ICMSTot"] |= {
        "vBCST_cents": 35000,
        "vST_cents": 5950,
        "vFCPST_cents": 700,
    }
    informar("nfgas", corpo, vNF_cents=v_nf)
    return corpo


@pytest.mark.parametrize(("quando", "st"), [(VESPERA_HOMOLOGACAO, 0), (HOMOLOGACAO, 5950)])
@pytest.mark.parametrize("modelo", ["nfgas"])
async def test_nfgas_soma_o_icms_st_no_vnf_desde_a_adequacao(
    cliente, cabecalho, modelo: str, quando: str, st: int
) -> None:
    raiz = await documento_v2(cliente, modelo, cabecalho, _nfgas_com_st(quando, 25000 + st))
    assert total(raiz, "vNF") == total(raiz, "vTotDFe") == reais(25000 + st)
    outro = await emitir_v2(cliente, modelo, cabecalho, _nfgas_com_st(quando, 25000 + 5950 - st))
    assert outro.status_code == 422 and "TOTAL_DIVERGENTE" in outro.text


#: NT 2027.001 v1.00, exemplo "crédito por pagamento anterior" (NFAg §5.1.1 e NFGás §7.1.1, p. 8): (vProd, vProdLiq) em centavos.
EXEMPLO = ((10649, 8061), (4425, 3350), (1711, 1711))


def _exemplo_da_nt(modelo: str, quando: str) -> dict[str, Any]:
    corpo = _pedido_em_tags(modelo, quando)
    linhas = []
    for bruto, liquido in EXEMPLO:
        item = linha(modelo, bruto, cclass=SOMA[modelo])
        item["prod"] |= {"vItemLiq_dec": reais(liquido), "vProdLiq_cents": liquido}
        linhas.append(item)
    itens(modelo, corpo)[:] = [*linhas, linha(modelo, 16785, cclass=DEDUCAO[modelo])]
    corpo["documento"]["total"] = _zerado(corpo["documento"]["total"]) | {"vProdLiq_cents": 13122}
    return corpo


@pytest.mark.parametrize("modelo", ["nfag", "nfgas"])
async def test_exemplo_da_nota_com_credito_por_pagamento_anterior(
    cliente, cabecalho, modelo: str
) -> None:
    raiz = await documento_v2(cliente, modelo, cabecalho, _exemplo_da_nt(modelo, HOMOLOGACAO))
    assert (total(raiz, "vProd"), total(raiz, "vProdLiq"), total(raiz, "vNF")) == (
        "0.00",
        "131.22",
        "0.00",
    )


@pytest.mark.parametrize("modelo", ["nfgas"])
async def test_nfgas_so_leva_valor_liquido_com_indsemcst_desde_a_adequacao(
    cliente, cabecalho, modelo: str
) -> None:
    corpo = _exemplo_da_nt(modelo, VESPERA_HOMOLOGACAO)
    recusada = await emitir_v2(cliente, modelo, cabecalho, corpo)
    assert recusada.status_code == 422
    assert "valor líquido não vai em item com indSemCST" in recusada.text


@pytest.mark.parametrize(("quando", "status"), [(VESPERA_PRODUCAO, 422), (PRODUCAO, 200)])
@pytest.mark.parametrize("modelo", ["nfgas"])
async def test_nfgas_em_producao_leva_valor_liquido_com_indsemcst_na_data_dela(
    cliente, sessao_db, transporte_falso, cabecalho, modelo: str, quando: str, status: int
) -> None:
    await em_producao(sessao_db, transporte_falso, modelo)
    corpo = _exemplo_da_nt(modelo, quando) | {"ambiente": "producao"}
    emitida = await _emitir_v1(cliente, modelo, cabecalho, corpo)
    assert emitida.status_code == status, emitida.text
    assert ("valor líquido não vai em item com indSemCST" in emitida.text) is (status == 422)


@pytest.mark.parametrize("modelo", ["nfag", "nfgas"])
async def test_retencao_maior_que_o_vprod_nao_deixa_vnf_negativo(
    cliente, cabecalho, modelo: str
) -> None:
    corpo = pedido(modelo, VESPERA, linha(modelo, VPROD[modelo], cclass=DEDUCAO[modelo]), v_prod=0)
    itens(modelo, corpo)[0]["imposto"]["retTrib"] = {
        "vRetPIS_cents": 10,
        "vRetCofins_cents": 0,
        "vRetCSLL_cents": 0,
        "vIRRF_cents": 0,
    }
    informar(modelo, corpo, vRetTribTot=dict(itens(modelo, corpo)[0]["imposto"]["retTrib"]))
    recusada = await emitir_v2(cliente, modelo, cabecalho, corpo)
    assert recusada.status_code == 422
    assert "REGRA_LEIAUTE" in recusada.text and "total.vNF" in recusada.text


# ------------------------------------------------------------------------------- pedido da NF3e e da NFCom


@pytest.mark.parametrize("modelo", ["nf3e"])
async def test_nf3e_indsemcst_e_o_lugar_do_grupo_de_icms(cliente, cabecalho, modelo: str) -> None:
    corpo = pedido(modelo, ANTES, linha(modelo, 100, cclass=SOMA[modelo]), v_prod=12100)
    raiz = await documento_v2(cliente, modelo, cabecalho, corpo)
    imposto_xml = raiz.findall(".//{*}imposto")[1]
    assert [etree.QName(e).localname for e in imposto_xml] == ["indSemCST", "IBSCBS"]

    com_cfop = copy.deepcopy(corpo)
    com_cfop["itens"][1]["CFOP"] = "5258"
    recusada = await emitir_v2(cliente, modelo, cabecalho, com_cfop)
    assert recusada.status_code == 422 and "não pode ter CFOP" in recusada.text

    for troca in ({"ICMS": {"CST": "41"}}, {"indSemCST": None}):
        invalido = copy.deepcopy(corpo)
        invalido["itens"][1] |= troca
        resposta = await emitir_v2(cliente, modelo, cabecalho, invalido)
        assert resposta.status_code == 422
        assert "exatamente um de ICMS e indSemCST" in resposta.text


def test_pedido_gravado_antes_dos_campos_novos_continua_o_mesmo() -> None:
    """A impressão de um pedido que não usa os campos novos é a que a versão anterior gravou na fatura."""
    nf3e = idempotencia_corpo.impressao("nf3e", NF3eIn.model_validate(nf3e_comum.pedido()))
    nfcom = idempotencia_corpo.impressao(
        "nfcom", DocumentoNFComIn.model_validate(_pedido_em_tags("nfcom", ANTES)["documento"])
    )
    assert nf3e == "692faaa32151849816488292517dd85879fbe3e01396e671bb8c7796c161c032"
    assert nfcom == "f99b3ae712341d2f8d0e0f5211e671db94fcba49eecf36e1e714a352acad94fa"


@pytest.mark.parametrize("modelo", ["nf3e"])
async def test_danf3e_mostra_o_sinal_do_item_e_dos_tributos(cliente, cabecalho, modelo) -> None:
    from app.danfe.nf3e import gerar_danf3e

    volta = devolver(modelo, copy.deepcopy(nf3e_comum.item()))
    volta["IBSCBS"]["gIBSCBS"] |= {"vIBSUF_cents": 12, "vCBS_cents": 108}
    corpo = pedido(modelo, ANTES, volta, linha(modelo, 3000, cclass=SOMA[modelo]), v_prod=3000)
    raiz = await documento_v2(cliente, modelo, cabecalho, corpo)
    pdf = gerar_danf3e(etree.tostring(raiz))
    linhas = [linha for pagina in ler_paginas(pdf) for linha in _linhas(pagina)]
    item = ("CONSUMO DE ENERGIA ELETRICA", "kWh", "150,00", "0,80")
    assert (*item, "120,00", "11,10", "120,00", "17,00", "20,40", "") in linhas
    devolvido = (f"{item[0]} (Devolução)", *item[1:])
    assert (*devolvido, "-120,00", "-11,10", "-120,00", "17,00", "-20,40", "") in linhas
    assert ("TOTAL", "", "", "", "30,00", "0,00", "0,00", "", "0,00", "") in linhas
    assert ("PIS", "0,00", "1,65", "0,00") in linhas and (
        "COFINS",
        "0,00",
        "7,60",
        "0,00",
    ) in linhas
    assert not any("-0,00" in celula for linha in linhas for celula in linha)


# ------------------------------------------------------------------------------------------ propriedades

DATAS = st.dates(date(2026, 12, 1), date(2027, 4, 30))


@given(DATAS, st.booleans(), st.integers(-300, 300), st.booleans())
def test_fechar_so_troca_a_soma_negativa_que_a_nota_manda(
    dia: date, homologacao: bool, soma: int, listado: bool
) -> None:
    novo = date(2027, 1, 11) if homologacao else date(2027, 1, 18)
    zera = soma < 0 and (soma == -1 if dia >= novo else listado and dia >= date(2027, 1, 1))
    assert Regime(dia, homologacao).fechar(soma, na_transicao=listado) == (0 if zera else soma)


@given(DATAS, st.integers(0, 5000), st.integers(0, 5000))
def test_o_total_do_documento_so_tira_o_ajuste_desde_a_incidencia(
    dia: date, v_nf: int, ajuste: int
) -> None:
    """Rejeição 365: "Até 01/03/2027 vTotDFe = total/vNF"; depois, menos o `vProd` do item de ajuste."""
    prods = [
        SimpleNamespace(cClass=AJUSTE, vProd_cents=ajuste),
        SimpleNamespace(cClass="0100101", vProd_cents=7),
    ]
    esperado = v_nf - ajuste if dia >= date(2027, 3, 1) else v_nf
    assert Regime(dia, homologacao=True).v_tot_dfe(v_nf, None, prods) == esperado


@given(DATAS, st.lists(st.integers(-3, 50), min_size=13, max_size=13))
@example(date(2027, 1, 5), [-5] * 13)
def test_o_total_do_ibs_e_o_da_uf_mais_o_do_municipio(dia: date, v: list[int]) -> None:
    """Rejeição 356, também quando um dos dois vai zerado."""
    regime = Regime(dia, homologacao=True)
    entrada = TotaisIbsCbs(
        vBC=v[0],
        vIBSUF=v[1],
        vIBSMun=v[2],
        vIBS=v[1] + v[2],
        vCBS=v[3],
        uf=(v[4], v[5]),
        mun=(v[6], v[7]),
        cbs=(v[8], v[9]),
        sn=(v[10], v[11]),
        estorno=(v[12], v[0]),
    )
    saida = regime.fechar_ibscbs(entrada)
    assert saida.vIBS == saida.vIBSUF + saida.vIBSMun
    assert saida.vBC == regime.fechar(v[0])
    for campo in ("vIBSUF", "vIBSMun", "vCBS", "uf", "mun", "cbs", "sn", "estorno"):
        antes, depois = getattr(entrada, campo), getattr(saida, campo)
        pares = zip(antes, depois, strict=True) if isinstance(antes, tuple) else [(antes, depois)]
        assert all(b == regime.fechar(a, na_transicao=True) for a, b in pares), campo
    assert regime.fechar_ibscbs(TotaisIbsCbs()) == TotaisIbsCbs()


#: Campo do total -> caminho do campo no item.
SOMADOS = {
    "vProd": "prod/vProd",
    "ICMSTot/vBC": "imposto/ICMS00/vBC",
    "ICMSTot/vICMS": "imposto/ICMS00/vICMS",
    "vPIS": "imposto/PIS/vPIS",
    "vCOFINS": "imposto/COFINS/vCOFINS",
    "IBSCBSTot/vBCIBSCBS": "imposto/IBSCBS/gIBSCBS/vBC",
    "IBSCBSTot/gIBS/vIBS": "imposto/IBSCBS/gIBSCBS/vIBS",
    "IBSCBSTot/gCBS/vCBS": "imposto/IBSCBS/gIBSCBS/gCBS/vCBS",
}
PASSOS = st.lists(
    st.tuples(st.integers(1, 400), st.booleans(), st.booleans()), min_size=1, max_size=8
)


def _xml_sem_assinatura(modelo: str, corpo: dict[str, Any]) -> Any:
    """Confere e monta, sem rota: a propriedade varre muitos pedidos."""
    import importlib
    from datetime import datetime

    quando = datetime.fromisoformat(corpo["dhEmi"])
    gerador = importlib.import_module(f"app.{modelo}.gerador")
    if modelo == "nf3e":
        entrada = NF3eIn.model_validate(corpo)
        identidade = gerador.Identidade(numero=1, tp_amb="2", c_nf="1234567")
        gerador.conferir(entrada, identidade)
        return etree.fromstring(
            gerador.montar(entrada, identidade, gerador.chave_de(entrada, identidade))
        )
    modulo = importlib.import_module(f"app.{modelo}.pedido")
    sufixo = {"nfcom": "NFCom", "nfag": "NFAg", "nfgas": "NFGas"}[modelo]
    emitente = getattr(modulo, f"Emitente{sufixo}In").model_validate(corpo["emitente"])
    documento = getattr(modulo, f"Documento{sufixo}In").model_validate(corpo["documento"])
    totais = modulo.conferir(emitente, documento, dh_emissao=quando, ambiente="homologacao")
    identificacao = gerador.Identificacao(
        serie=1, numero=1, cnf="1234567", dh_emissao=quando, ambiente="2"
    )
    return gerador.gerar(emitente, documento, identificacao, totais, cuf="43")[1]


@pytest.mark.parametrize("modelo", MODELOS)
@given(passos=PASSOS)
def test_cada_total_e_a_soma_com_sinal_dos_itens(modelo: str, passos: Any) -> None:
    """Itens gerados (valor, dedução, devolução) ao lado do item tributado e da devolução de uma cópia dele. O que entra cobre o que
    sai, para nenhum total ficar negativo; a soma é refeita pelo XML."""
    corpo = _pedido_em_tags(modelo, INCIDENCIA)
    unico = itens(modelo, corpo)[0]
    itens(modelo, corpo).extend(
        [copy.deepcopy(unico), devolver(modelo, copy.deepcopy(unico))],
    )
    v_prod = VPROD[modelo]
    for centavos, deduz, volta in passos:
        cclass = DEDUCAO[modelo] if deduz else SOMA[modelo]
        itens(modelo, corpo).append(linha(modelo, centavos, cclass=cclass, devolucao=volta))
        v_prod += centavos if deduz == volta else -centavos
    informar(modelo, corpo, vProd_cents=v_prod, vNF_cents=v_prod)
    raiz = _xml_sem_assinatura(modelo, corpo)

    def valor(de: Any, caminho: str) -> int | None:
        achado = de.findtext(".//" + "/".join(f"{{*}}{p}" for p in caminho.split("/")))
        return None if achado is None else int(achado.replace(".", ""))

    for no_total, no_item in SOMADOS.items():
        soma = 0
        for det in raiz.iter("{*}det"):
            deduz = det.findtext(".//{*}prod/{*}cClass").startswith("5")
            volta = det.findtext(".//{*}prod/{*}indDevolucao") == "1"
            soma += (1 if deduz == volta else -1) * (valor(det, no_item) or 0)
        informado = valor(raiz.find(".//{*}total"), no_total)
        assert informado == soma or (informado is None and soma == 0), no_total
