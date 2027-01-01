"""Casos que a revisão dos tributos da venda e da devolução encontrou: desonerado deduzido do preço, parcelas cobradas por fora,
chave com data impossível e árvore livre malformada.

O total esperado de cada parcela é somado aqui, pela lista da W16-10 e da VB01-20, e não pelo motor.
"""

from __future__ import annotations

import copy
import math
from datetime import date
from typing import Any

import pytest
from app.api.v1.tributario_devolucao import calcular_devolucao
from app.api.v1.tributario_venda import calcular_venda
from app.contrato_v2.pedido import PedidoV2In, converter
from app.contrato_v2.tributos_devolucao_schemas import TributosDaDevolucaoIn
from app.contrato_v2.tributos_venda_schemas import TributosDaVendaIn
from app.core.catalogo_erros import ErroDeCliente
from pydantic import ValidationError

from notasbr.chave import montar_chave
from tests.test_tributos_devolucao import COMPRA_900, MONO, _original
from tests.test_tributos_devolucao import ROTA as ROTA_DA_DEVOLUCAO
from tests.test_tributos_venda_tabela import ROTA as ROTA_DA_VENDA
from tests.tributos_devolucao_comum import devolucao, em_partes
from tests.tributos_venda_comum import (
    CUMULATIVO,
    DEZEMBRO,
    INTEGRAL,
    MAIO,
    icms,
    item,
    pedido_v2,
    venda,
)

SEM_CONTRIBUICAO = {"PIS": None, "COFINS": None}


def _vender(pedido: dict[str, Any]) -> dict[str, Any]:
    return calcular_venda(TributosDaVendaIn(**pedido), tenant=None).model_dump(mode="json")


def _devolver(pedido: dict[str, Any]) -> dict[str, Any]:
    return calcular_devolucao(TributosDaDevolucaoIn(**pedido), tenant=None).model_dump(mode="json")


# ------------------------------------------------------------------ ICMS desonerado deduzido do preço

PIS_COFINS, IBS_CBS = "excluir_desonerado_pis_cofins", "excluir_desonerado_ibs_cbs"


def _desonerada(deduz: str = "1", quando: date = DEZEMBRO, **extra: Any) -> dict[str, Any]:
    """R$ 100,00 com metade da base, ICMS de 9,00 e outros 9,00 desonerados."""
    campos = {"pRedBC_ppm": 500_000, "vICMSDeson_cents": 900, "motDesICMS": "9"}
    contribuicoes = CUMULATIVO if quando == DEZEMBRO else SEM_CONTRIBUICAO
    linha = item(
        "20", ICMS=icms("20", **campos, indDeduzDeson=deduz), IBSCBS=INTEGRAL, **contribuicoes
    )
    return venda(linha, modelo="55", regime="lucro_real", data_emissao=quando.isoformat(), **extra)


def _bases(pedido: dict[str, Any]) -> tuple[int | None, int]:
    resposta = _vender(pedido)
    assert resposta["situacao"] == "calculado", resposta
    converter(PedidoV2In(**pedido_v2(pedido, resposta)), modelo_codigo="55")
    pronto = resposta["v2"]["itens"][0]
    pis = pronto.get("PIS", {}).get("vBC_cents")
    assert pis == pronto.get("COFINS", {}).get("vBC_cents")
    return pis, pronto["IBSCBS"]["gIBSCBS"]["vBC_cents"]


def test_desonerado_deduzido_do_preco_deixa_as_bases_pendentes() -> None:
    resposta = _vender(_desonerada())
    assert resposta["situacao"] == "pendente" and resposta["v2"] is None
    motivo = "ICMS_DESONERADO_NA_BASE_SEM_FONTE"
    assert {p["campo"]: p["motivo"] for p in resposta["pendencias"]} == {
        PIS_COFINS: motivo,
        IBS_CBS: motivo,
    }
    assert all("contador" in p["detalhe"] for p in resposta["pendencias"])
    linhas = {m["tributo"]: m for m in resposta["itens"][0]["memoria"]}
    for tributo in ("PIS", "COFINS", "IBS", "CBS"):
        assert linhas[tributo]["situacao"] == "pendente" and linhas[tributo]["valor"] is None
        assert linhas[tributo]["motivo"] == motivo and linhas[tributo]["fonte_faltante"]
    so_uma = _vender(_desonerada(**{PIS_COFINS: True}))
    assert [p["campo"] for p in so_uma["pendencias"]] == [IBS_CBS]


@pytest.mark.parametrize(
    ("pis_cofins", "ibs_cbs", "esperado"),
    [
        # 100,00 - 9,00 de ICMS - 9,00 desonerados = 82,00; menos 1,35 e 6,23 = 74,42.
        (True, True, (8_200, 7_442)),
        # 100,00 - 9,00 = 91,00; menos 1,50 e 6,92 = 82,58.
        (False, False, (9_100, 8_258)),
        (True, False, (8_200, 8_342)),
        (False, True, (9_100, 7_358)),
    ],
)
def test_a_loja_diz_se_o_desonerado_sai_de_cada_base(pis_cofins, ibs_cbs, esperado) -> None:
    pedido = _desonerada(**{PIS_COFINS: pis_cofins, IBS_CBS: ibs_cbs})
    assert _bases(pedido) == esperado
    resposta = _vender(pedido)
    assert resposta["total_a_pagar_cents"] == 9_100
    memoria = {m["tributo"]: " ".join(m["passos"]) for m in resposta["itens"][0]["memoria"]}
    for tributo in ("PIS", "COFINS", "IBS", "CBS"):
        assert "desonerado de 9.00" in memoria[tributo]
    em_maio = _desonerada(quando=MAIO, **{IBS_CBS: ibs_cbs})
    assert _bases(em_maio) == (None, 8_200 if ibs_cbs else 9_100)


def test_desonerado_que_nao_sai_do_preco_nao_pergunta_nada() -> None:
    assert _bases(_desonerada("0")) == (9_100, 8_258)
    assert _bases(_desonerada("0", **{PIS_COFINS: True, IBS_CBS: True})) == (9_100, 8_258)


def test_sem_base_a_calcular_nao_ha_pergunta() -> None:
    """PIS e COFINS de alíquota zero (CST 06), como na venda à Zona Franca: não há base para o desonerado entrar."""
    pedido = _desonerada()
    pedido["itens"][0] |= {"PIS": {"CST": "06"}, "COFINS": {"CST": "06"}}
    pedido["itens"][0]["IBSCBS"] = {"CST": "410", "cClassTrib": "410999"}
    assert _vender(pedido)["situacao"] == "calculado"


# ------------------------------------------------------------------ dinheiro a devolver: toda parcela do vNF

#: As parcelas da W16-10 (NT 2023.004 v1.20) e da VB01-20 (NT 2025.002-RTC v1.62). Cada uma: o grupo que a traz e quanto soma ao
#: valor dos produtos. `II` e `vServ` não se devolvem por esta rota.
PARCELAS: dict[str, tuple[dict[str, Any], int]] = {
    "vProd": ({}, 0),
    "vDesc": ({"vDesc_cents": 700}, -700),
    "vFrete": ({"vFrete_cents": 310}, 310),
    "vSeg": ({"vSeg_cents": 220}, 220),
    "vOutro": ({"vOutro_cents": 130}, 130),
    "vICMSDeson": (
        {"ICMS": {"orig": "0", "CST": "40", "vICMSDeson_cents": 500, "motDesICMS": "9", "indDeduzDeson": "1"}},
        -500,
    ),
    "vICMSST": (
        {"ICMS": {"orig": "0", "CST": "30", "modBCST": "4", "pMVAST_ppm": 400_000, "vBCST_cents": 14_000, "pICMSST_ppm": 180_000,
                  "vICMSST_cents": 2_520}},
        2_520,
    ),
    "vFCPST": (
        {"ICMS": {"orig": "0", "CST": "30", "modBCST": "4", "pMVAST_ppm": 400_000, "vBCST_cents": 14_000, "pICMSST_ppm": 180_000,
                  "vICMSST_cents": 2_520, "vBCFCPST_cents": 14_000, "pFCPST_ppm": 20_000, "vFCPST_cents": 280}},
        2_800,
    ),
    "vICMSMonoReten": (
        {"ICMS": {"orig": "0", "CST": "15", "qBCMono_dec": "10.0000", "adRemICMS_dec": "1.1700", "vICMSMono_cents": 1_170,
                  "qBCMonoReten_dec": "10.0000", "adRemICMSReten_dec": "1.1200", "vICMSMonoReten_cents": 1_120}},
        1_120,
    ),
    "vIPI": (
        {"IPI": {"CST": "50", "cEnq": "999", "vBC_cents": 10_000, "pIPI_ppm": 50_000, "vIPI_cents": 500}},
        500,
    ),
    "PISST/vPIS": (
        {"PISST": {"vBC_cents": 10_000, "pPIS_ppm": 16_500, "vPIS_cents": 165, "indSomaPISST": "1"}},
        165,
    ),
    "COFINSST/vCOFINS": (
        {"COFINSST": {"vBC_cents": 10_000, "pCOFINS_ppm": 76_000, "vCOFINS_cents": 760, "indSomaCOFINSST": "1"}},
        760,
    ),
    "PISST sem somar": (
        {"PISST": {"vBC_cents": 10_000, "pPIS_ppm": 16_500, "vPIS_cents": 165, "indSomaPISST": "0"}},
        0,
    ),
    "vIBS e vCBS": ({"IBSCBS": "gIBSCBS"}, 0),
    "vIS": (
        {"IS": {"CSTIS": "000", "cClassTribIS": "000001", "vBCIS_cents": 10_000, "pIS_ppm": 20_000, "vIS_cents": 200}},
        200,
    ),
    "vTotIBSMonoItem e vTotCBSMonoItem": (
        {"IBSCBS": {"CST": "620", "cClassTrib": "620002", "gIBSCBSMono": MONO}},
        110 + 228,
    ),
}  # fmt: skip


def _com_parcela(nome: str) -> tuple[dict[str, Any], int]:
    """Nota original de R$ 100,00 com a parcela, e o que o cliente pagou."""
    grupos, soma = copy.deepcopy(PARCELAS[nome])
    de_2027 = bool({"IBSCBS", "IS"} & set(grupos))
    original = _original(
        "15" if nome == "vICMSMonoReten" else "41",
        quando=MAIO if de_2027 else DEZEMBRO,
        qCom_dec="10.0000",
        vUnCom_cents=1_000,
        vDesc_cents=0,
        vFrete_cents=0,
    )
    linha = original["itens"][0]
    if grupos.get("IBSCBS") == "gIBSCBS":
        ibscbs = linha["IBSCBS"]["gIBSCBS"]
        soma = ibscbs["vIBS_cents"] + ibscbs["gCBS"]["vCBS_cents"]
        assert soma > 0
    else:
        linha |= grupos
    if "IS" in grupos:
        ibscbs = linha["IBSCBS"]["gIBSCBS"]
        soma += ibscbs["vIBS_cents"] + ibscbs["gCBS"]["vCBS_cents"]
    return original, 10_000 + soma


#: Os termos das duas fórmulas, e onde cada um é provado acima.
TERMOS = {
    "vProd": "vProd", "vDesc": "vDesc", "vICMSDeson": "vICMSDeson", "vICMSST": "vICMSST", "vFCPST": "vFCPST",
    "vICMSMonoReten": "vICMSMonoReten", "vFrete": "vFrete", "vSeg": "vSeg", "vOutro": "vOutro", "vIPI": "vIPI",
    "PISST/vPIS": "PISST/vPIS", "COFINSST/vCOFINS": "COFINSST/vCOFINS", "vIBS": "vIBS e vCBS", "vCBS": "vIBS e vCBS", "vIS": "vIS",
    "vTotIBSMonoItem": "vTotIBSMonoItem e vTotCBSMonoItem", "vTotCBSMonoItem": "vTotIBSMonoItem e vTotCBSMonoItem",
}  # fmt: skip
#: Os que a rota recusa: a nota que os tem não é devolvida por aqui, e nada se perde em silêncio.
RECUSADOS: dict[str, dict[str, Any]] = {
    "vII": {"II": {"vBC_cents": 1, "vDespAdu_cents": 0, "vII_cents": 1, "vIOF_cents": 0}},
    "vServ": {"ISSQN": {"vBC_cents": 1, "vAliq_ppm": 50_000, "vISSQN_cents": 1, "cMunFG": "5208707", "cListServ": "14.01",
                        "indISS": "1", "indIncentivo": "2"}},
    "vIPIDevol": {"impostoDevol": {"pDevol_ppm": 1_000_000, "IPI": {"vIPIDevol_cents": 1}}},
}  # fmt: skip


def test_toda_parcela_do_vnf_esta_provada_ou_recusada() -> None:
    from app.nfe import totais

    doc = (totais.valor_item.__doc__ or "") + "vTotIBSMonoItem"
    assert all(termo in doc for termo in [*TERMOS, *RECUSADOS])
    assert set(TERMOS.values()) | {"PISST sem somar"} == set(PARCELAS)
    for termo, grupo in RECUSADOS.items():
        original, _ = _com_parcela("vProd")
        original["itens"][0] |= grupo
        resposta = _devolver(devolucao(original, regime="lucro_real"))
        assert resposta["situacao"] == "recusado", termo
        assert (
            resposta["itens"][0]["recusas"][0]["campo"] == f"itens[1].original.{next(iter(grupo))}"
        )


@pytest.mark.parametrize("como", ["venda", "compra", "compra com PIS", "compra do Simples"])
@pytest.mark.parametrize("parcela", list(PARCELAS))
def test_o_dinheiro_a_devolver_tem_toda_parcela_da_nota(parcela, como) -> None:
    original, pago = _com_parcela(parcela)
    codigos = {"PIS": "49", "COFINS": "49"}
    extra: dict[str, Any] = {
        "venda": {"regime": "lucro_real"},
        "compra": {"tipo": "compra", "regime": "lucro_real", "codigos": codigos},
        "compra com PIS": {
            "tipo": "compra",
            "regime": "lucro_real",
            "codigos": codigos,
            "destacar_pis_cofins": True,
        },
        "compra do Simples": COMPRA_900,
    }[como]
    recusa = {"vICMSDeson": "desonerado", "vICMSMonoReten": "(960)"}.get(parcela)
    if (
        como == "compra do Simples" and recusa
    ):  # o CSOSN 900 não leva a parcela, e a devolução não sai
        resposta = _devolver(devolucao(original, **extra))
        assert resposta["situacao"] == "recusado" and resposta["valor_a_devolver_cents"] is None
        assert recusa in resposta["itens"][0]["recusas"][0]["regra"]
        return
    devolvido = 0
    for antes, agora in em_partes("10.0000", 3):
        resposta = _devolver(devolucao(original, antes=[antes], agora=[agora], **extra))
        assert resposta["situacao"] == "calculado", resposta
        devolvido += resposta["valor_a_devolver_cents"]
        falta = resposta["valor_a_devolver_cents"] - resposta["valor_da_nota_cents"]
        assert falta >= 0
        codigos_do_aviso = {a["codigo"] for a in resposta["avisos"]}
        assert ("TOTAL_MENOR_QUE_O_DA_ORIGINAL" in codigos_do_aviso) == (falta > 0)
    assert devolvido == pago


def test_o_que_foi_cobrado_por_fora_aparece_separado() -> None:
    original, _ = _com_parcela("PISST/vPIS")
    original["itens"][0] |= PARCELAS["COFINSST/vCOFINS"][0]
    resposta = _devolver(devolucao(original, **COMPRA_900))
    assert (resposta["valor_da_nota_cents"], resposta["valor_a_devolver_cents"]) == (10_000, 10_925)
    fora = resposta["fora_dos_campos"]
    assert (fora["vPISST_cents"], fora["vCOFINSST_cents"]) == (165, 760)
    assert "PIS-ST R$ 1,65; COFINS-ST R$ 7,60" in resposta["v2"]["infCpl"]
    mono, _ = _com_parcela("vICMSMonoReten")
    codigos = {"CST": "90", "PIS": "49", "COFINS": "49"}
    trocada = _devolver(devolucao(mono, tipo="compra", regime="lucro_real", codigos=codigos))
    assert trocada["fora_dos_campos"]["vICMSMonoReten_cents"] == 1_120
    assert trocada["valor_a_devolver_cents"] - trocada["valor_da_nota_cents"] == 1_120


# ------------------------------------------------------------------ chave de acesso


def _chave(aamm: str = "2612", uf: str = "52", modelo: str = "55") -> str:
    return montar_chave(
        c_uf=uf, aamm=aamm, cnpj="11222333000181", modelo=modelo, serie=1, numero=321, c_nf="87654321"
    )  # fmt: skip


@pytest.mark.parametrize(
    ("chave", "regra"),
    [
        (_chave("2613"), "524"),
        (_chave("2513"), "524"),
        (_chave("2600"), "524"),
        (_chave("2699"), "524"),
        (_chave("0512"), "524"),
        (_chave("2701"), "524"),
        (_chave("9912"), "524"),
        (_chave(uf="99"), "522"),
        (_chave(uf="00"), "522"),
        (_chave(modelo="57"), "679"),
    ],
)
@pytest.mark.parametrize("com_ibs", [True, False])
def test_chave_impossivel_e_erro_do_pedido(chave, regra, com_ibs) -> None:
    original = _original("00")
    if not com_ibs:
        del original["itens"][0]["IBSCBS"]
    pedido = devolucao(original, regime="lucro_real") | {"chave_original": chave}
    with pytest.raises(ErroDeCliente) as erro:
        _devolver(pedido)
    assert erro.value.extras["motivo"] == "CHAVE_INVALIDA" and regra in str(erro.value)


@pytest.mark.parametrize("aamm", ["0601", "2601", "2612"])
def test_chave_no_limite_do_mes_passa(aamm) -> None:
    pedido = devolucao(_original("00"), regime="lucro_real") | {"chave_original": _chave(aamm)}
    assert _devolver(pedido)["situacao"] == "calculado"


async def test_mes_impossivel_pela_rota(cliente, tenant_pronto) -> None:
    pedido = devolucao(_original("00"), regime="lucro_real") | {"chave_original": _chave("2613")}
    r = await cliente.post(ROTA_DA_DEVOLUCAO, headers=tenant_pronto["cabecalho"], json=pedido)
    assert (r.status_code, r.json()["motivo"]) == (422, "CHAVE_INVALIDA")


def test_cupom_sat_devolvido_diz_o_numero_dele() -> None:
    """Chave do CF-e: série do equipamento com 9 dígitos e número com 6 (Especificação do SAT 2.29.04)."""
    chave = montar_chave(
        c_uf="35", aamm="2612", cnpj="11222333000181", modelo="59", serie=123, numero=456_000_789, c_nf="12345678"
    )  # fmt: skip
    pedido = devolucao(_original("00"), **COMPRA_900) | {"chave_original": chave}
    serie, numero = int(chave[22:31]), int(chave[31:37])
    assert f"ao CF-e {numero}, série {serie}, " in _devolver(pedido)["v2"]["infCpl"]


# ------------------------------------------------------------------ árvores livres malformadas

FORMAS: tuple[Any, ...] = (
    1, 0, -1, 1.5, math.nan, math.inf, True, "", "x", "1", [], [1], [{}], ["gMonoPadrao"], {}, {"x": 1}, {"gMonoPadrao": 1},
    {"gMonoPadrao": None}, 10**30, "9" * 400,
)  # fmt: skip


def _caminhos(arvore: dict[str, Any], ate: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    todos = []
    for campo, valor in arvore.items():
        todos.append((*ate, campo))
        if isinstance(valor, dict):
            todos += _caminhos(valor, (*ate, campo))
    return todos


def _trocado(arvore: dict[str, Any], caminho: tuple[str, ...], valor: Any) -> dict[str, Any]:
    nova = copy.deepcopy(arvore)
    grupo = nova
    for campo in caminho[:-1]:
        grupo = grupo[campo]
    grupo[caminho[-1]] = valor
    return nova


def _malformados(arvore: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Cada campo de cada nível trocado por cada forma, e um campo a mais em cada nível."""
    grupos = [(), *(c for c in _caminhos(arvore) if isinstance(_em(arvore, c), dict))]
    alvos = _caminhos(arvore) + [(*c, "inventado") for c in grupos]
    return [(".".join(c), _trocado(arvore, c, forma)) for c in alvos for forma in FORMAS]


def _em(arvore: Any, caminho: tuple[str, ...]) -> Any:
    for campo in caminho:
        arvore = arvore[campo]
    return arvore


def _combustivel(mono: Any) -> dict[str, Any]:
    linha = item(
        "61",
        IBSCBS={"CST": "620", "cClassTrib": "620002", "gIBSCBSMono": mono},
        **SEM_CONTRIBUICAO,
    )
    return venda(linha, modelo="55", regime="lucro_real", data_emissao=MAIO.isoformat())


def _resultado(calcular: Any, pedido: dict[str, Any]) -> str:
    """`formato` (o 422 do Pydantic) ou a situação. Qualquer outra exceção é o defeito."""
    try:
        resposta = calcular(pedido)
    except ValidationError:
        return "formato"
    if resposta["situacao"] == "recusado":
        campos = [r["campo"] for i in resposta["itens"] for r in i["recusas"]]
        assert any("gIBSCBSMono" in campo for campo in campos), campos
    return str(resposta["situacao"])


def test_venda_com_monofasico_malformado_nunca_quebra() -> None:
    for caminho, mono in _malformados(MONO):
        pedido = _combustivel(mono)
        situacao = _resultado(_vender, pedido)
        assert situacao in {"formato", "recusado", "calculado"}, caminho
        if situacao == "calculado":
            resposta = _vender(pedido)
            converter(PedidoV2In(**pedido_v2(pedido, resposta)), modelo_codigo="55")


def test_devolucao_com_monofasico_malformado_nunca_quebra() -> None:
    original = _original("61", quando=MAIO, **SEM_CONTRIBUICAO)
    for caminho, mono in _malformados(MONO):
        original["itens"][0]["IBSCBS"] = {
            "CST": "620",
            "cClassTrib": "620002",
            "gIBSCBSMono": mono,
        }
        situacao = _resultado(_devolver, devolucao(original, regime="lucro_real"))
        assert situacao in {"formato", "recusado", "calculado"}, caminho


def test_outros_grupos_livres_ou_abertos_da_devolucao() -> None:
    """Todo campo do item original, trocado por cada forma: ou o formato é recusado, ou a resposta sai explicada."""
    original = _original("10", quando=MAIO)["itens"][0]
    original["IBSCBS"]["gCredPresIBSZFM"] = {"tpCredPresIBSZFM": "1", "vCredPresIBSZFM_cents": 1}
    base = devolucao(_original("10", quando=MAIO), regime="lucro_real")
    for caminho, linha in _malformados(original):
        pedido = copy.deepcopy(base)
        pedido["itens"][0]["original"] = linha
        try:
            resposta = _devolver(pedido)
        except ValidationError:
            continue
        assert resposta["situacao"] in {"recusado", "pendente", "calculado"}, caminho


def test_corpo_da_venda_malformado_nunca_quebra() -> None:
    """Cada campo do cabeçalho e do item, com todos os grupos, trocado por cada forma."""
    linha = _desonerada()["itens"][0] | {
        "IPI": {"CST": "50", "cEnq": "999", "pIPI_ppm": 50_000, "vBC_cents": 10_000},
        "ICMSUFDest": {"metodo": "base_unica", "pICMSUFDest_ppm": 180_000, "pFCPUFDest_ppm": 0},
        "ISSQN": SERVICO,
    }
    cabecalho = _desonerada(
        **{PIS_COFINS: True, IBS_CBS: True}, vFrete_cents=10, aliquota_cbs_ppm=1
    )
    del cabecalho["itens"]
    pedidos = [({**cabecalho, "itens": [trocada]}, c) for c, trocada in _malformados(linha)]
    pedidos += [({**trocado, "itens": [linha]}, c) for c, trocado in _malformados(cabecalho)]
    for pedido, caminho in pedidos:
        try:
            resposta = _vender(pedido)
        except (ValidationError, ErroDeCliente):  # os dois são 422
            continue
        assert resposta["situacao"] in {"recusado", "pendente", "calculado"}, caminho


@pytest.mark.parametrize("valor", ["1", "NaN", "Infinity", '"x"', "[1]"])
async def test_monofasico_malformado_pelas_duas_rotas(cliente, tenant_pronto, valor) -> None:
    import json

    original = _original("61", quando=MAIO, **SEM_CONTRIBUICAO)
    grupo = {"CST": "620", "cClassTrib": "620002", "gIBSCBSMono": {"gIBSMonoAdValorem": "AQUI"}}
    original["itens"][0]["IBSCBS"] = grupo
    for rota, pedido in (
        (ROTA_DA_VENDA, _combustivel(grupo["gIBSCBSMono"])),
        (ROTA_DA_DEVOLUCAO, devolucao(original, regime="lucro_real")),
    ):
        corpo = json.dumps(pedido).replace('"AQUI"', valor)
        r = await cliente.post(
            rota,
            headers={**tenant_pronto["cabecalho"], "Content-Type": "application/json"},
            content=corpo,
        )
        assert r.status_code in {200, 422}, r.text
        if r.status_code == 200:
            assert r.json()["situacao"] == "recusado"
            assert any("gIBSMonoAdValorem" in x["campo"] for x in r.json()["itens"][0]["recusas"])


# ------------------------------------------------------------------ pontos baixos da mesma revisão


def _avisos(resposta: dict[str, Any]) -> set[str]:
    assert resposta["situacao"] == "calculado", resposta
    return {a["codigo"] for a in resposta["avisos"]}


def _diesel(**campos: Any) -> dict[str, Any]:
    linha = item("02", ICMS=icms("02", **campos), IBSCBS=INTEGRAL, **CUMULATIVO)
    return _vender(venda(linha, modelo="55", regime="lucro_real"))


def test_aliquota_por_unidade_diferente_da_tabela_sai_com_aviso() -> None:
    da_tabela = _diesel()["v2"]["itens"][0]["ICMS"]["adRemICMS_dec"]
    assert "ADREM_DIFERENTE_DA_TABELA" in _avisos(_diesel(adRemICMS_dec="0.0100"))
    assert "ADREM_DIFERENTE_DA_TABELA" not in _avisos(_diesel())
    assert "ADREM_DIFERENTE_DA_TABELA" not in _avisos(_diesel(adRemICMS_dec=f"{da_tabela}0"[:6]))


SERVICO = {"vAliq_ppm": 50_000, "cMunFG": "5208707", "cListServ": "14.01", "indISS": "1", "indIncentivo": "2"}  # fmt: skip


def _servico(**campos: Any) -> dict[str, Any]:
    return item(CFOP="5933", ICMS=None, ISSQN={**SERVICO, **campos})


def test_iss_retido_nao_passa_do_iss_do_item() -> None:
    assert _vender(venda(_servico(vISSRet_cents=500), modelo="55"))["situacao"] == "calculado"
    passou = _vender(venda(_servico(vISSRet_cents=501), modelo="55"))
    recusa = passou["itens"][0]["recusas"][0]
    assert passou["situacao"] == "recusado" and recusa["campo"] == "itens[1].ISSQN.vISSRet_cents"
    assert (recusa["esperado"], recusa["recebido"]) == ("até 500", 501)


@pytest.mark.parametrize("cfop", ["5501", "5502", "6501", "6502"])
def test_remessa_com_fim_de_exportacao_e_venda_cobrada(cfop) -> None:
    """Lei 10.637/2002, art. 5º, III: são "vendas a empresa comercial exportadora com o fim específico de exportação"."""
    destino = "SP" if cfop[0] == "6" else "GO"
    pedido = venda(
        item("41", CFOP=cfop, IBSCBS=INTEGRAL, **CUMULATIVO),
        modelo="55", regime="lucro_real", uf_destino=destino, indFinal="0", indIEDest="1",
    )  # fmt: skip
    resposta = _vender(pedido)
    assert (resposta["total_a_pagar_cents"], resposta["razao_do_total"]) == (10_000, None)


@pytest.mark.parametrize(
    ("quando", "regime", "usada"),
    [
        (DEZEMBRO, "lucro_real", False),
        (MAIO, "lucro_real", True),
        (date(2028, 5, 10), "lucro_real", True),
        (MAIO, "simples_nacional", False),
    ],
)
def test_aliquota_da_cbs_que_nao_entra_na_conta_sai_com_aviso(quando, regime, usada) -> None:
    normal = regime == "lucro_real"
    grupos = CUMULATIVO if quando == DEZEMBRO else SEM_CONTRIBUICAO
    linha = item("41" if normal else "102", IBSCBS=INTEGRAL if normal else None, **grupos)
    resposta = _vender(
        venda(
            linha, modelo="55", regime=regime, data_emissao=quando.isoformat(), aliquota_cbs_ppm=104_000,
            **({} if normal else {"simples_regime_regular": False}),
        )
    )  # fmt: skip
    assert ("ALIQUOTA_CBS_NAO_USADA" in _avisos(resposta)) == (not usada)
    if normal:
        cbs = resposta["v2"]["itens"][0]["IBSCBS"]["gIBSCBS"]["gCBS"]
        assert (cbs["pCBS_ppm"] == 104_000) == usada


def test_seguro_da_venda_so_entre_mercadorias() -> None:
    pedido = venda(item(), _servico(), modelo="55", vSeg_cents=101, vOutro_cents=101)
    itens = _vender(pedido)["v2"]["itens"]
    assert [i.get("vSeg_cents") for i in itens] == [101, None]
    assert [i["vOutro_cents"] for i in itens] == [51, 50]  # no empate, o centavo vai ao primeiro


@pytest.mark.parametrize(
    ("ind_ie", "ind_final", "base"),
    [
        ("1", "0", 10_000),
        ("1", "1", 10_500),
        ("9", "1", 10_500),
        ("2", "1", 10_500),
        ("2", "0", 10_500),
    ],
)
def test_ipi_na_base_do_icms_so_sai_entre_contribuintes_para_revenda(
    ind_ie, ind_final, base
) -> None:
    """LC 87/1996, art. 13, §2º: as duas condições juntas."""
    linha = item(
        "00", CFOP="5101", IBSCBS=INTEGRAL, IPI={"CST": "50", "cEnq": "999", "pIPI_ppm": 50_000}, **CUMULATIVO
    )  # fmt: skip
    pedido = venda(linha, modelo="55", regime="lucro_real", indFinal=ind_final, indIEDest=ind_ie)
    assert _vender(pedido)["v2"]["itens"][0]["ICMS"]["vBC_cents"] == base


def test_simples_com_opcao_e_icms_destacado_nao_deduz_da_base_do_ibs() -> None:
    """CRT 1 com CSOSN 900 e ICMS no campo: o imposto está no DAS, e não incide por operação (LC 214/2025, art. 12, §2º, V)."""
    linha = item("900", ICMS=icms("900", pICMS_ppm=180_000), IBSCBS=INTEGRAL, **SEM_CONTRIBUICAO)
    pedido = venda(
        linha, modelo="55", data_emissao=MAIO.isoformat(), simples_regime_regular=True, indFinal="0", indIEDest="1"
    )  # fmt: skip
    pronto = _vender(pedido)["v2"]["itens"][0]
    assert pronto["ICMS"]["vICMS_cents"] == 1_800
    assert pronto["IBSCBS"]["gIBSCBS"]["vBC_cents"] == 10_000


@pytest.mark.parametrize(
    ("fracao", "percentual"),
    [
        ((1, 3), 333_300),
        ((2, 3), 666_700),
        ((1, 800), 1_200),
        ((3, 800), 3_800),
        ((1, 1), 1_000_000),
    ],
)
def test_percentual_devolvido_do_ipi_no_centesimo_mais_proximo(fracao, percentual) -> None:
    """`pDevol` tem 2 casas: 33,33; 66,67; 0,125 vai a 0,12 e 0,375 a 0,38 (meio exato ao par)."""
    original, _ = _com_parcela("vIPI")
    original["itens"][0]["IPI"] |= {"pIPI_ppm": 100_000, "vIPI_cents": 1_000}
    pedido = devolucao(original, regime="lucro_real")
    numerador, denominador = fracao
    pedido["itens"][0] |= {
        "devolvida_dec": None,
        "devolvida_fracao": {"numerador": numerador * 10, "denominador": denominador},
    }
    devolvido = _devolver(pedido)["v2"]["itens"][0]["impostoDevol"]
    assert devolvido["pDevol_ppm"] == percentual


def test_venda_da_transicao_devolvida_depois_devolve_o_que_foi_cobrado() -> None:
    """Em fevereiro de 2027 o IBS e a CBS iam na nota sem somar ao preço: devolver em maio não os soma ao dinheiro."""
    original = _original("00", quando=date(2027, 2, 15))
    assert original["itens"][0]["IBSCBS"]["gIBSCBS"]["vIBS_cents"] > 0
    cobrado = original["total"]["vNF_cents"]
    for quando in (date(2027, 2, 28), date(2027, 3, 1), MAIO):
        resposta = _devolver(
            devolucao(original, regime="lucro_real", data_emissao=quando.isoformat())
        )
        assert resposta["situacao"] == "calculado", resposta
        assert resposta["valor_a_devolver_cents"] == cobrado, quando
