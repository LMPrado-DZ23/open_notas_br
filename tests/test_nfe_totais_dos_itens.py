"""Total da NF-e e da NFC-e igual à soma dos itens do XML **assinado**, na v1 e no `/v2`.

Pega a classe inteira: cada campo do `ICMSTot` (tabela de `app/nfe/totais.py`: MOC 7.0, Anexo I, W03 a W16; 531 a
538, 564, 601 a 604, 610, 795, 861 a 863 e 859) é somado aqui a partir do XML, sem usar as contas do motor.
"""

from __future__ import annotations

import copy
from decimal import Decimal
from typing import Any

import pytest
from app.certificates.cofre import CertificadoA1
from app.contrato_v2.pedido import PedidoV2In, converter
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.nfe.assinatura import gerar_e_assinar_nfe
from app.nfe.base import PisCofins, centavos
from app.nfe.pedido import PedidoNfceIn, PedidoNfeIn, montar_nota
from app.nfe.validacao import validar_xsd
from hypothesis import example, given
from hypothesis import strategies as st
from lxml import etree
from pydantic import ValidationError
from sqlalchemy import func, select

from tests.contrato_v2_comum import cabecalho
from tests.nfe_comum import autorizar_enviado
from tests.nfe_conteudo_comum import NT, URL_CONSULTA, URL_QRCODE, _base, _item
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_nfce_emitir_rota import _endpoint_nfce
from tests.test_nfe_emissao_servico import PEDIDO

NS = "{http://www.portalfiscal.inf.br/nfe}"
CENTAVO = Decimal("0.01")
CERTIFICADO = CertificadoA1.de_pfx(gerar_pfx(), SENHA)

#: Total -> onde o item tem o valor.
ORIGEM = {
    "vBC": "imposto/ICMS/*/vBC",
    "vICMS": "imposto/ICMS/*/vICMS",
    "vICMSDeson": "imposto/ICMS/*/vICMSDeson",
    "vFCPUFDest": "imposto/ICMSUFDest/vFCPUFDest",
    "vICMSUFDest": "imposto/ICMSUFDest/vICMSUFDest",
    "vICMSUFRemet": "imposto/ICMSUFDest/vICMSUFRemet",
    "vFCP": "imposto/ICMS/*/vFCP",
    "vBCST": "imposto/ICMS/*/vBCST",
    "vST": "imposto/ICMS/*/vICMSST",
    "vFCPST": "imposto/ICMS/*/vFCPST",
    "vFCPSTRet": "imposto/ICMS/*/vFCPSTRet",
    "qBCMono": "imposto/ICMS/*/qBCMono",
    "vICMSMono": "imposto/ICMS/*/vICMSMono",
    "qBCMonoReten": "imposto/ICMS/*/qBCMonoReten",
    "vICMSMonoReten": "imposto/ICMS/*/vICMSMonoReten",
    "qBCMonoRet": "imposto/ICMS/*/qBCMonoRet",
    "vICMSMonoRet": "imposto/ICMS/*/vICMSMonoRet",
    "vProd": "prod/vProd",
    "vFrete": "prod/vFrete",
    "vSeg": "prod/vSeg",
    "vDesc": "prod/vDesc",
    "vII": "imposto/II/vII",
    "vIPI": "imposto/IPI/IPITrib/vIPI",
    "vIPIDevol": "impostoDevol/IPI/vIPIDevol",
    "vPIS": "imposto/PIS/*/vPIS",
    "vCOFINS": "imposto/COFINS/*/vCOFINS",
    "vOutro": "prod/vOutro",
    "vTotTrib": "imposto/vTotTrib",
}
SOMADOS_NO_VNF = (
    *("vProd", "vST", "vFCPST", "vICMSMonoReten", "vFrete", "vSeg"),
    *("vOutro", "vII", "vIPI", "vIPIDevol"),
)


def _caminho(caminho: str) -> str:
    return "/".join(p if p == "*" else f"{NS}{p}" for p in caminho.split("/"))


def _valor(no: etree._Element, tag: str) -> Decimal:
    return Decimal(no.findtext(_caminho(tag)) or "0")


def conferir_totais(xml: bytes) -> etree._Element:
    """Cada campo do `ICMSTot` contra a soma dos itens; `vNF` pela W16-10; o pagamento único pelo `vNF`."""
    validar_xsd(xml)
    inf = etree.fromstring(xml).find(f"{NS}infNFe")
    itens = inf.findall(f"{NS}det")
    total = inf.find(_caminho("total/ICMSTot"))
    soma = {
        tag: sum((_valor(det, origem) for det in itens), Decimal("0"))
        for tag, origem in ORIGEM.items()
    }
    escrito = {etree.QName(f).localname: Decimal(f.text) for f in total}
    v_nf = escrito.pop("vNF")
    assert escrito == {tag: soma[tag] for tag in escrito}
    # Valor no item que o total não mostra também é divergência.
    assert {tag for tag, valor in soma.items() if valor} <= set(escrito)
    assert v_nf == sum(soma[t] for t in SOMADOS_NO_VNF) - soma["vDesc"]
    assert _valor(inf, "pag/detPag/vPag") == v_nf
    for det in itens:
        # I11-10 (629) e N17-10 (528), com a tolerância de um centavo.
        assert (
            abs(_valor(det, "prod/qCom") * _valor(det, "prod/vUnCom") - _valor(det, "prod/vProd"))
            <= CENTAVO
        )
        base, aliquota = _valor(det, "imposto/ICMS/*/vBC"), _valor(det, "imposto/ICMS/*/pICMS")
        assert abs(base * aliquota / 100 - _valor(det, "imposto/ICMS/*/vICMS")) <= CENTAVO
        # O tributo não incide sobre o desconto, que já reduziu o `vNF`.
        cobrado = sum(_valor(det, f"prod/{c}") for c in ("vProd", "vFrete", "vSeg", "vOutro"))
        assert base <= cobrado - _valor(det, "prod/vDesc")
        for sigla in ("PIS", "COFINS"):
            base, aliquota = (_valor(det, f"imposto/{sigla}/*/{t}") for t in ("vBC", f"p{sigla}"))
            informado = _valor(det, f"imposto/{sigla}/*/v{sigla}")
            assert abs(base * aliquota / 100 - informado) <= CENTAVO
    return inf


def _reais(maximo: int) -> st.SearchStrategy[Decimal]:
    return st.integers(0, maximo).map(lambda c: Decimal(c).scaleb(-2))


ITENS = st.lists(
    st.fixed_dictionaries(
        {
            "quantidade": st.integers(1, 9_999_999).map(lambda q: Decimal(q).scaleb(-4)),
            "valor_unitario": _reais(500_000),
            "desconto": st.integers(0, 100),
            "frete": _reais(20_000),
            "seguro": _reais(20_000),
            "outras_despesas": _reais(20_000),
            "aliquota": st.sampled_from(["0", "7", "12", "17", "19.5"]),
            "contribuicoes": st.sampled_from([("0.65", "3"), ("1.65", "7.6"), None]),
        }
    ),
    min_size=1,
    max_size=4,
)
#: Centavos que só fecham somando o que cada item mostra: 0,3333 x 10,01 = 3,336333.
QUEBRADO = {
    "quantidade": Decimal("0.3333"),
    "valor_unitario": Decimal("10.01"),
    "desconto": 33,
    "frete": Decimal("1.11"),
    "seguro": Decimal("0.07"),
    "outras_despesas": Decimal("0.03"),
    "aliquota": "19.5",
    "contribuicoes": ("1.65", "7.6"),
}


def _bruto(item: dict[str, Any]) -> Decimal:
    return (item["quantidade"] * item["valor_unitario"]).quantize(CENTAVO)


def _desconto(item: dict[str, Any]) -> Decimal:
    bruto = item["quantidade"] * item["valor_unitario"]
    return (bruto * item["desconto"] / 100).quantize(CENTAVO, rounding="ROUND_DOWN")


def _tributo(base: Decimal, aliquota: str) -> Decimal:
    return (base * Decimal(aliquota) / 100).quantize(CENTAVO)


def _v1(itens: list[dict[str, Any]], modelo: str, modalidade: str) -> dict[str, Any]:
    linhas = []
    for item in itens:
        frete = item["frete"] if modelo == "55" else Decimal("0")
        base = _bruto(item) - _desconto(item) + item["seguro"] + item["outras_despesas"]
        receita = base + frete
        base += frete if modalidade in {"0", "3"} else Decimal("0")
        declaradas = [
            {"cst": "01", "aliquota": a, "valor": str(_tributo(receita, a))}
            for a in item["contribuicoes"] or ()
        ] or [{"cst": "07"}] * 2
        linhas.append(
            {
                **PEDIDO["itens"][0],
                **{c: str(item[c]) for c in ("quantidade", "valor_unitario", "seguro")},
                "outras_despesas": str(item["outras_despesas"]),
                "frete": str(frete),
                "desconto": str(_desconto(item)),
                "aliquota_icms": item["aliquota"],
                "valor_icms": str(_tributo(base, item["aliquota"])),
                **dict(zip(("pis", "cofins"), declaradas, strict=True)),
            }
        )
    corpo = {**copy.deepcopy(PEDIDO), "itens": linhas, "modelo": modelo}
    if modelo == "65":
        return {**corpo, "url_qrcode": URL_QRCODE, "url_consulta": URL_CONSULTA}
    return {**corpo, "modalidade_frete": modalidade}


def _assinar_v1(corpo: dict[str, Any]) -> bytes:
    nfce = corpo["modelo"] == "65"
    pedido = (PedidoNfceIn if nfce else PedidoNfeIn).model_validate(corpo)
    return gerar_e_assinar_nfe(montar_nota(pedido, permitir_nfce=nfce), CERTIFICADO)


def _cents(valor: Decimal) -> int:
    return int(valor * 100)


def _v2(itens: list[dict[str, Any]], modelo: str) -> dict[str, Any]:
    linhas, total = (
        [],
        dict.fromkeys(("vBC", "vICMS", "vProd", "vFrete", "vSeg", "vDesc", "vOutro"), 0),
    )
    for n, item in enumerate(itens, start=1):
        bruto, desconto = _bruto(item), _desconto(item)
        valores = {
            "vProd": bruto,
            "vFrete": item["frete"] if modelo == "55" else Decimal("0"),
            "vSeg": item["seguro"],
            "vDesc": desconto,
            "vOutro": item["outras_despesas"],
        }
        base = bruto - desconto + valores["vFrete"] + valores["vSeg"] + valores["vOutro"]
        valores |= {"vBC": base, "vICMS": _tributo(base, item["aliquota"])}
        for tag, valor in valores.items():
            total[tag] += _cents(valor)
        linhas.append(
            _item(
                f"P{n}",
                "5102",
                str(item["quantidade"]),
                _cents(item["valor_unitario"]),
                _cents(bruto),
                **{
                    f"{t}_cents": _cents(valores[t])
                    for t in ("vFrete", "vSeg", "vDesc", "vOutro")
                    if valores[t]
                },
                ICMS={
                    "orig": "0",
                    "CST": "00",
                    "modBC": "3",
                    "vBC_cents": _cents(base),
                    "pICMS_ppm": int(Decimal(item["aliquota"]) * 10_000),
                    "vICMS_cents": _cents(valores["vICMS"]),
                },
                **NT,
            )
        )
    v_nf = sum(total[t] for t in ("vProd", "vFrete", "vSeg", "vOutro")) - total["vDesc"]
    corpo = _base(
        linhas,
        {f"{t}_cents": v for t, v in total.items()}
        | {"vNF_cents": v_nf, "vPIS_cents": 0, "vCOFINS_cents": 0},
        pag={"detPag": [{"tPag": "01", "vPag_cents": v_nf}]},
    )
    if modelo == "65":
        return corpo | {"nfce": {"url_qrcode": URL_QRCODE, "url_consulta": URL_CONSULTA}}
    return corpo | {"transp": {"modFrete": "0"}}


def _assinar_v2(corpo: dict[str, Any], modelo: str) -> bytes:
    interno = converter(PedidoV2In.model_validate(corpo), modelo_codigo=modelo).pedido
    return gerar_e_assinar_nfe(montar_nota(interno, permitir_nfce=modelo == "65"), CERTIFICADO)


@pytest.mark.parametrize("modelo", ["55", "65"])
@given(itens=ITENS, modalidade=st.sampled_from(["0", "1", "2", "3", "4"]))
@example(itens=[QUEBRADO, QUEBRADO, QUEBRADO], modalidade="0")
@example(itens=[QUEBRADO, QUEBRADO], modalidade="1")
def test_v1_icmstot_e_a_soma_dos_itens(modelo, itens, modalidade) -> None:
    inf = conferir_totais(_assinar_v1(_v1(itens, modelo, modalidade)))
    assert _valor(inf, "total/ICMSTot/vSeg") == sum(i["seguro"] for i in itens)


@pytest.mark.parametrize("modelo", ["55", "65"])
@given(itens=ITENS)
@example(itens=[QUEBRADO, QUEBRADO, QUEBRADO])
def test_v2_icmstot_e_a_soma_dos_itens(modelo, itens) -> None:
    inf = conferir_totais(_assinar_v2(_v2(itens, modelo), modelo))
    assert _valor(inf, "total/ICMSTot/vOutro") == sum(i["outras_despesas"] for i in itens)


# ------------------------------------------------------------------ regras do pedido da v1


def _pedido(n: int = 1, itens: dict[str, Any] | None = None, **campos: Any) -> dict[str, Any]:
    linha = {**PEDIDO["itens"][0], **(itens or {})}
    return {**copy.deepcopy(PEDIDO), "itens": [dict(linha) for _ in range(n)], **campos}


def _recusa(corpo: dict[str, Any]) -> ErroDeCliente:
    with pytest.raises(ErroDeCliente) as erro:
        _assinar_v1({"modelo": "55", **corpo})
    return erro.value


@pytest.mark.parametrize(
    ("campo", "tag"), [("frete", "vFrete"), ("seguro", "vSeg"), ("outras_despesas", "vOutro")]
)
def test_v1_total_so_no_cabecalho(campo, tag) -> None:
    um = conferir_totais(
        _assinar_v1({"modelo": "55", **_pedido(**{campo: "7.50", "modalidade_frete": "0"})})
    )
    assert um.findtext(_caminho(f"det/prod/{tag}")) == "7.50"
    varios = _recusa(_pedido(2, **{campo: "7.50", "modalidade_frete": "0"}))
    assert varios.codigo is CodigoErro.REGRA_LEIAUTE
    assert f"informe `{campo}` em cada item" in str(varios)
    assert varios.extras["detalhes"][0]["tag"] == f"det/prod/{tag}"


def test_v1_cabecalho_igual_e_diferente_da_soma_dos_itens() -> None:
    corpo = _pedido(2, {"frete": "1.25"}, frete="2.50", modalidade_frete="0")
    corpo["itens"][1]["frete"] = "1.25"
    conferir_totais(_assinar_v1({"modelo": "55", **corpo}))
    erro = _recusa({**corpo, "frete": "2.51"})
    assert erro.codigo is CodigoErro.TOTAL_DIVERGENTE
    [detalhe] = erro.extras["detalhes"]
    assert (detalhe["esperado"], detalhe["recebido"]) == ("2.50", "2.51")
    assert detalhe["diferenca_cents"] == 1
    assert _recusa({**corpo, "frete": "4.50"}).extras["detalhes"][0]["diferenca_cents"] == 200
    # Item sem o campo vale zero quando outro o informa; zero no cabeçalho é o mesmo que omitido.
    corpo["itens"][1].pop("frete")
    inf = conferir_totais(_assinar_v1({"modelo": "55", **corpo, "frete": "0"}))
    assert _valor(inf, "total/ICMSTot/vFrete") == Decimal("1.25")
    assert _recusa(corpo).codigo is CodigoErro.TOTAL_DIVERGENTE


@pytest.mark.parametrize("campo", ["frete", "seguro", "outras_despesas"])
def test_v1_acrescimo_do_item_e_valor_em_centavos(campo) -> None:
    """`TDec_1302`: 13 inteiros e 2 decimais."""
    maior = PedidoNfeIn.model_validate(_pedido(1, {campo: "9999999999999.99"}))
    assert getattr(maior.itens[0], campo) == Decimal("9999999999999.99")
    for valor in ("-0.01", "0.001", "10000000000000.00"):
        with pytest.raises(ValidationError, match=campo):
            PedidoNfeIn.model_validate(_pedido(1, {campo: valor}))


def test_v1_frete_no_item_tambem_pede_modalidade() -> None:
    erro = _recusa(_pedido(1, {"frete": "1.00"}))
    assert erro.codigo is CodigoErro.PEDIDO_INVALIDO and "modalidade" in str(erro)


@pytest.mark.parametrize(
    ("modalidade", "base", "icms"),
    [
        ("0", "13.00", "2.21"),
        ("3", "13.00", "2.21"),
        ("1", "12.00", "2.04"),
        ("2", "12.00", "2.04"),
    ],
)
def test_v1_base_do_icms_com_acrescimos(modalidade, base, icms) -> None:
    """LC 87/1996, art. 13, § 1º, II: 10,00 + seguro 1,50 + outras 0,50, e o frete de 1,00 só por conta do remetente."""
    linha = {"frete": "1", "seguro": "1.5", "outras_despesas": "0.5", "aliquota_icms": "17"}
    corpo = _pedido(1, {**linha, "valor_icms": icms}, modalidade_frete=modalidade)
    inf = conferir_totais(_assinar_v1({"modelo": "55", **corpo}))
    assert inf.findtext(_caminho("det/imposto/ICMS/ICMS00/vBC")) == base
    corpo["itens"][0]["valor_icms"] = "1.70"
    erro = _recusa(corpo)
    assert erro.codigo is CodigoErro.TRIBUTO_INCONSISTENTE
    [detalhe] = erro.extras["detalhes"]
    assert (detalhe["item"], detalhe["esperado"]) == (1, icms)
    assert f"item 1, ICMS/ICMS00/vICMS: {base}" in str(erro)


def test_v1_centavo_de_tolerancia_no_icms_com_acrescimos() -> None:
    linha = {"seguro": "1", "aliquota_icms": "17"}
    for valor in ("1.86", "1.88"):
        _assinar_v1({"modelo": "55", **_pedido(1, {**linha, "valor_icms": valor})})
    for valor in ("1.85", "1.89"):
        assert _recusa(_pedido(1, {**linha, "valor_icms": valor})).codigo is (
            CodigoErro.TRIBUTO_INCONSISTENTE
        )


@pytest.mark.parametrize(
    ("linha", "base", "icms"),
    [
        ({"desconto": "10"}, "90.00", "16.20"),
        ({"desconto": "10", "outras_despesas": "5"}, "95.00", "17.10"),
        # O desconto anula o acréscimo: a base volta ao `vProd` e a conferência continua valendo.
        ({"desconto": "5", "seguro": "5"}, "100.00", "18.00"),
        ({"desconto": "100"}, "0.00", "0.00"),
        # Frete do destinatário: item com acréscimo que não entra na base.
        ({"frete": "7"}, "100.00", "18.00"),
    ],
)
def test_v1_desconto_sai_da_base_do_icms(linha, base, icms) -> None:
    """LC 87/1996, art. 13, § 1º, II, a: só o desconto condicionado integra a base; o `vDesc` já reduziu o `vNF`."""
    linha = {"valor_unitario": "100", "aliquota_icms": "18", **linha}
    corpo = _pedido(1, {**linha, "valor_icms": icms}, modalidade_frete="1")
    inf = conferir_totais(_assinar_v1({"modelo": "55", **corpo}))
    assert inf.findtext(_caminho("det/imposto/ICMS/ICMS00/vBC")) == base
    assert inf.findtext(_caminho("total/ICMSTot/vBC")) == base
    corpo["itens"][0]["valor_icms"] = str(Decimal(icms) + Decimal("0.02"))
    erro = _recusa(corpo)
    assert erro.codigo is CodigoErro.TRIBUTO_INCONSISTENTE
    assert f"item 1, ICMS/ICMS00/vICMS: {base}" in str(erro)
    assert erro.extras["detalhes"][0]["esperado"] == icms


@pytest.mark.parametrize("modalidade", ["0", "1"])
def test_v1_base_do_pis_e_da_cofins_e_a_receita_da_operacao(modalidade) -> None:
    """Leis 10.637/2002 e 10.833/2003, art. 1º, § 3º, V, a; Lei 9.718/1998, art. 3º, § 2º, I: o desconto incondicional
    sai. O frete cobrado é receita em qualquer modalidade, ao contrário da base do ICMS."""
    linha = {
        **{"valor_unitario": "100", "desconto": "10", "frete": "4", "seguro": "5"},
        "outras_despesas": "1",
        "pis": {"cst": "01", "aliquota": "1.65", "valor": "1.65"},
        "cofins": {"cst": "01", "aliquota": "7.6", "valor": "7.60"},
    }
    corpo = _pedido(1, linha, modalidade_frete=modalidade)
    inf = conferir_totais(_assinar_v1({"modelo": "55", **corpo}))
    for sigla in ("PIS", "COFINS"):
        assert inf.findtext(_caminho(f"det/imposto/{sigla}/{sigla}Aliq/vBC")) == "100.00"
    for sigla, valor in (("pis", "1.67"), ("cofins", "7.58")):
        errado = copy.deepcopy(corpo)
        errado["itens"][0][sigla]["valor"] = valor
        erro = _recusa(errado)
        assert erro.codigo is CodigoErro.TRIBUTO_INCONSISTENTE
        [detalhe] = erro.extras["detalhes"]
        tag = f"{sigla.upper()}/v{sigla.upper()}"
        assert (detalhe["item"], detalhe["tag"], detalhe["recebido"]) == (1, tag, valor)
        assert detalhe["esperado"] == {"pis": "1.65", "cofins": "7.60"}[sigla]
        assert f"item 1, {tag}: 100.00" in str(erro)


def test_v1_sem_desconto_nem_acrescimo_o_icms_segue_como_veio() -> None:
    corpo = _pedido(1, {"aliquota_icms": "17", "valor_icms": "1.53"})
    xml = _assinar_v1({"modelo": "55", **corpo})
    inf = etree.fromstring(xml).find(f"{NS}infNFe")
    assert inf.findtext(_caminho("det/imposto/ICMS/ICMS00/vBC")) == "10.00"
    assert inf.findtext(_caminho("total/ICMSTot/vICMS")) == "1.53"


@pytest.mark.parametrize(
    "cst", ["10", "20", "40", "41", "60", "90", "102", "XX", "000", "0", "0000"]
)
def test_v1_cst_que_o_xml_nao_leva_e_recusado(cst) -> None:
    corpo = _pedido(2)
    corpo["itens"][1]["cst"] = cst
    for pedido, extras in ((PedidoNfeIn, {}), (PedidoNfceIn, NFCE)):
        with pytest.raises(ValidationError, match=r"itens\.1\.cst"):
            pedido.model_validate({**corpo, **extras, "modalidade_frete": "9"})


@pytest.mark.parametrize("falta", ["quantidade", "valor_unitario"])
def test_v1_desconto_sem_quantidade_ou_preco_e_maior_que_o_item(falta) -> None:
    linha = {"quantidade": "10", "valor_unitario": "10", "desconto": "5"}
    corpo = _pedido(1, linha)
    del corpo["itens"][0][falta]
    with pytest.raises(ValidationError, match="desconto maior que quantidade"):
        PedidoNfeIn.model_validate(corpo)


@pytest.mark.parametrize("crt", ["1", "2", "4"])
def test_v1_cst_00_fora_do_regime_normal_nao_e_recusado_aqui(crt) -> None:
    """N12-20 (590) é facultativa (MOC 7.0, Anexo I, p. 99; NT 2024.001 v1.20, p. 12): decide a UF."""
    corpo = _pedido()
    corpo["emitente"]["crt"] = crt
    inf = conferir_totais(_assinar_v1({"modelo": "55", **corpo}))
    assert inf.findtext(_caminho("det/imposto/ICMS/ICMS00/CST")) == "00"


@pytest.mark.parametrize("campo", ["frete", "seguro", "outras_despesas"])
@pytest.mark.parametrize("valor", ["0.004", "1.004", "1.999", "10000000000000", "1e40"])
def test_v1_total_do_cabecalho_fora_do_leiaute_e_recusado(campo, valor) -> None:
    corpo = _pedido(1, {campo: "1.00"}, modalidade_frete="0", **{campo: valor})
    erro = _recusa(corpo)
    assert erro.codigo is CodigoErro.REGRA_LEIAUTE
    [detalhe] = erro.extras["detalhes"]
    assert (
        detalhe["tag"] == f"ICMSTot/{ {'frete': 'vFrete', 'seguro': 'vSeg'}.get(campo, 'vOutro') }"
    )
    assert "TDec_1302" in detalhe["regra"]
    conferir_totais(_assinar_v1({"modelo": "55", **corpo, campo: "1.0000"}))


@pytest.mark.parametrize(
    ("campo", "limite", "tag"),
    [
        ("quantidade", "100000000000", "prod/qCom"),
        ("valor_unitario", "100000000000", "prod/vUnCom"),
        ("desconto", "10000000000000", "prod/vDesc"),
        ("valor_icms", "10000000000000", "ICMS/ICMS00/vICMS"),
    ],
)
def test_v1_valor_do_item_maior_que_o_leiaute(campo, limite, tag) -> None:
    grande = {"quantidade": "99999999999", "valor_unitario": "99999999999"}
    for valor in (limite, "1e40"):
        linha = {**(grande if campo == "desconto" else {}), campo: valor}
        if (campo, valor) == ("desconto", "1e40"):
            with pytest.raises(ValidationError, match="desconto maior"):
                PedidoNfeIn.model_validate(_pedido(1, linha))
            continue
        erro = _recusa(_pedido(1, linha))
        assert erro.codigo is CodigoErro.REGRA_LEIAUTE
        [detalhe] = erro.extras["detalhes"]
        assert (detalhe["item"], detalhe["tag"]) == (1, tag)
        assert Decimal(detalhe["recebido"]) == Decimal(valor)


def test_v1_produto_que_estoura_o_decimal_e_erro_do_pedido() -> None:
    linha = {"quantidade": "1e600000", "valor_unitario": "1e600000", "desconto": "1"}
    with pytest.raises(ValidationError, match="fora do leiaute"):
        PedidoNfeIn.model_validate(_pedido(1, linha))


def test_v1_fracao_de_centavo_soma_o_que_o_item_mostra() -> None:
    corpo = _pedido(3, {"desconto": "0.006", "valor_icms": "0.004"})
    inf = etree.fromstring(_assinar_v1({"modelo": "55", **corpo})).find(f"{NS}infNFe")
    assert inf.findtext(_caminho("det/prod/vDesc")) == "0.01"
    assert inf.findtext(_caminho("total/ICMSTot/vDesc")) == "0.03"
    assert inf.findtext(_caminho("total/ICMSTot/vICMS")) == "0.00"


# ------------------------------------------------------------------ pelas rotas


NFCE = {"modelo": "65", "url_qrcode": URL_QRCODE, "url_consulta": URL_CONSULTA}


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_v1_gerar_leva_os_acrescimos_do_item(cliente, tenant_pronto, modelo) -> None:
    linha = {"seguro": "1.50", "outras_despesas": "0.50"}
    campos: dict[str, Any] = {"modalidade_frete": "0"} if modelo == "nfe" else NFCE
    corpo = _pedido(2, linha | ({"frete": "3.00"} if modelo == "nfe" else {}), **campos)
    resposta = await cliente.post(
        f"/v1/{modelo}/gerar", json=corpo, headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 201, resposta.text
    inf = conferir_totais(resposta.json()["xml"].encode())
    tags = [etree.QName(f).localname for f in inf.find(_caminho("det/prod"))]
    esperadas = ["vFrete", "vSeg", "vOutro", "indTot"]
    assert tags[-len(esperadas) :] == esperadas if modelo == "nfe" else tags[-3:] == esperadas[1:]


@pytest.mark.parametrize(
    "campos",
    [{"frete": "1.00"}, {"modalidade_frete": "0"}, {"frete": "1", "modalidade_frete": "0"}],
)
async def test_v1_nfce_com_frete_recusada_sem_gastar_numero(cliente, tenant_pronto, campos) -> None:
    """X02-10 (753): a NFC-e da v1 é presencial (`indPres` 1)."""
    cab = tenant_pronto["cabecalho"]
    resposta = await cliente.post("/v1/nfce/gerar", json=_pedido(**NFCE, **campos), headers=cab)
    assert resposta.status_code == 422, resposta.text
    if "modalidade_frete" in campos:
        # O corpo da NFC-e só tem `modFrete` 9.
        assert [e["loc"][-1] for e in resposta.json()["detail"]] == ["modalidade_frete"]
    else:
        assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
        assert "753" in resposta.json()["detalhes"][0]["regra"]
    seguinte = await cliente.post("/v1/nfce/gerar", json=_pedido(**NFCE), headers=cab)
    assert seguinte.json()["chave"][25:34] == "000000001"


#: O que o gerador escrevia fixo no item e na nota, antes de virar declaração obrigatória do pedido.
ZERADA = {"cst": "01", "aliquota": "0", "valor": "0"}
COMO_SAIA: dict[str, Any] = {
    "codigo": "SKU",
    "origem": "0",
    "cst": "00",
    "pis": ZERADA,
    "cofins": ZERADA,
}
NATUREZA_QUE_SAIA = "VENDA DE MERCADORIA"


async def test_v1_emitir_recusa_o_total_sem_itens_e_devolve_o_ja_gravado(
    cliente, tenant_pronto, transporte_falso, sessao_db, monkeypatch
) -> None:
    """A chave antiga, com o corpo que hoje é recusado, devolve o documento gravado e não emite outro."""
    from app.api.v1.nfe_emissao import ROTA_EMITIR
    from app.db.models.invoice import FiscalDocument, Invoice

    transporte_falso["impl"] = autorizar_enviado
    antigo = _pedido(2, COMO_SAIA, seguro="5.00", natureza_operacao=NATUREZA_QUE_SAIA)

    async def emitir(corpo: dict[str, Any], chave: str):
        cab = {**tenant_pronto["cabecalho"], "Idempotency-Key": chave}
        return await cliente.post("/v1/nfe/emitir", json=corpo, headers=cab)

    recusada = await emitir(antigo, "acrescimo-novo-01")
    assert (recusada.status_code, recusada.json()["codigo"]) == (422, "REGRA_LEIAUTE")
    assert await sessao_db.scalar(select(func.count()).select_from(FiscalDocument)) == 0

    emitida = await emitir(_pedido(2), "acrescimo-antigo-01")
    assert emitida.status_code == 201, emitida.text
    assert emitida.json()["numero"] == 1
    # O registro como a versão anterior o gravou: a impressão do corpo sem os campos que ela não tinha.
    fatura = await sessao_db.scalar(
        select(Invoice).where(Invoice.idempotency_key == "acrescimo-antigo-01")
    )
    fatura.payload = {"hash": _impressao_antiga(ROTA_EMITIR, antigo), "rota": ROTA_EMITIR}
    await sessao_db.commit()
    repetida = await emitir(antigo, "acrescimo-antigo-01")
    assert repetida.status_code in {200, 201}, repetida.text
    assert repetida.json()["chave"] == emitida.json()["chave"]
    mudada = await emitir({**antigo, "seguro": "6.00"}, "acrescimo-antigo-01")
    assert (mudada.status_code, mudada.json()["codigo"]) == (409, "IDEMPOTENCIA_CONFLITO")


ANTIGOS = {
    "desconto": {"desconto": "1.00", "aliquota_icms": "17", "valor_icms": "1.70"},
}


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
@pytest.mark.parametrize("caso", ANTIGOS)
async def test_v1_pedido_antigo_hoje_recusado_devolve_o_gravado(
    cliente, tenant_pronto, transporte_falso, sessao_db, modelo, caso
) -> None:
    """A recusa vem depois da busca pela `Idempotency-Key`; chave nova é 422 e não gasta número."""
    from app.db.models.invoice import FiscalDocument, Invoice

    transporte_falso["impl"] = autorizar_enviado
    extras: dict[str, Any] = NFCE if modelo == "nfce" else {}
    if modelo == "nfce":
        await _endpoint_nfce(sessao_db)
    antigo = _pedido(2, ANTIGOS[caso] | COMO_SAIA, natureza_operacao=NATUREZA_QUE_SAIA, **extras)
    rota = f"/v1/{modelo}/emitir"

    async def emitir(corpo: dict[str, Any], chave: str):
        cab = {**tenant_pronto["cabecalho"], "Idempotency-Key": chave}
        return await cliente.post(rota, json=corpo, headers=cab)

    recusada = await emitir(antigo, "pedido-novo-0001")
    assert recusada.status_code == 422, recusada.text
    assert recusada.json()["codigo"] in {"PEDIDO_INVALIDO", "TRIBUTO_INCONSISTENTE"}
    assert await sessao_db.scalar(select(func.count()).select_from(FiscalDocument)) == 0
    emitida = await emitir(_pedido(2, **extras), "pedido-antigo-0001")
    assert emitida.status_code == 201, emitida.text
    assert emitida.json()["numero"] == 1
    fatura = await sessao_db.scalar(
        select(Invoice).where(Invoice.idempotency_key == "pedido-antigo-0001")
    )
    rota_gravada = fatura.payload["rota"]
    fatura.payload = {"hash": _impressao_antiga(rota_gravada, antigo), "rota": rota_gravada}
    await sessao_db.commit()
    repetida = await emitir(antigo, "pedido-antigo-0001")
    assert repetida.status_code in {200, 201}, repetida.text
    assert repetida.json()["chave"] == emitida.json()["chave"]


@pytest.mark.parametrize("campos", [{"seguro": "1e40"}, {"outras_despesas": "1.004"}])
async def test_v1_valor_sem_limite_e_422_na_rota(cliente, tenant_pronto, campos) -> None:
    resposta = await cliente.post(
        "/v1/nfe/gerar", json=_pedido(**campos), headers=tenant_pronto["cabecalho"]
    )
    assert (resposta.status_code, resposta.json()["codigo"]) == (422, "REGRA_LEIAUTE")


def _impressao_antiga(rota: str, corpo: dict[str, Any]) -> str:
    """Escrita à mão no formato gravado antes deste lote: rota, quebra de linha e o JSON sem os padrões."""
    import hashlib
    import json

    fixos = {**COMO_SAIA, "aliquota_icms": "0", "valor_icms": "0"}
    linha = {c: v for c, v in corpo["itens"][0].items() if v != fixos.get(c)}
    canonico = {
        "emitente": corpo["emitente"],
        "destinatario": {c: v for c, v in corpo["destinatario"].items() if c != "indicador_ie"},
        "itens": [linha, linha],
        **({"seguro": corpo["seguro"]} if "seguro" in corpo else {}),
    }
    texto = json.dumps(canonico, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(f"{rota}\n{texto}".encode()).hexdigest()


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_v2_rota_com_acrescimos_fecha_com_os_itens(cliente, tenant_pronto, modelo) -> None:
    corpo = _v2([QUEBRADO, QUEBRADO], "55" if modelo == "nfe" else "65")
    cab = tenant_pronto["cabecalho"]
    resposta = await cliente.post(
        f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(cab, corpo)
    )
    assert resposta.status_code == 201, resposta.text
    xml = await cliente.get(f"/v2/{modelo}/documentos/{corpo['referencia']}/xml", headers=cab)
    raiz = etree.fromstring(xml.content)
    nota = raiz if raiz.tag == f"{NS}NFe" else raiz.find(f"{NS}NFe")
    conferir_totais(etree.tostring(nota))


# ------------------------------------------------------------------ PIS e COFINS sem o ICMS na base


def _contribuicoes(pis: str, cofins: str) -> dict[str, Any]:
    return {
        "pis": {"cst": "01", "aliquota": "1.65", "valor": pis},
        "cofins": {"cst": "01", "aliquota": "7.6", "valor": cofins},
    }


@pytest.mark.parametrize(
    ("linha", "icms", "contribuicoes", "base"),
    [
        # 90,00 com ICMS de 16,20: a receita inteira, ou 73,80.
        ({"desconto": "10"}, "16.20", ("1.48", "6.84"), "90.00"),
        ({"desconto": "10"}, "16.20", ("1.22", "5.61"), "73.80"),
        # Com um centavo de tolerância.
        ({"desconto": "10"}, "16.20", ("1.21", "5.60"), "73.80"),
        ({"seguro": "5"}, "18.90", ("1.73", "7.98"), "105.00"),
        ({"seguro": "5"}, "18.90", ("1.42", "6.54"), "86.10"),
        # Sem desconto nem acréscimo o valor não é conferido, mas o `vBC` acompanha o que ele prova.
        ({}, "18.00", ("1.65", "7.60"), "100.00"),
        ({}, "18.00", ("1.35", "6.23"), "82.00"),
        # Sem ICMS as duas são a mesma, e com alíquota zero nada prova a exclusão.
        ({"desconto": "10", "aliquota_icms": "0"}, "0.00", ("1.48", "6.84"), "90.00"),
    ],
)
def test_v1_pis_e_cofins_com_ou_sem_o_icms_na_base(linha, icms, contribuicoes, base) -> None:
    """Lei 10.637/2002, art. 1º, § 3º, XIV, e Lei 10.833/2003, art. 1º, § 3º, XIII: não integra a base o "valor do ICMS
    que tenha incidido sobre a operação". O XML leva a base que os valores declarados provam."""
    linha = {"valor_unitario": "100", "aliquota_icms": "18", **linha, "valor_icms": icms}
    inf = conferir_totais(
        _assinar_v1({"modelo": "55", **_pedido(1, {**linha, **_contribuicoes(*contribuicoes)})})
    )
    for sigla in ("PIS", "COFINS"):
        assert inf.findtext(_caminho(f"det/imposto/{sigla}/{sigla}Aliq/vBC")) == base


@pytest.mark.parametrize(("icms", "pis"), [("18.00", "9.99"), ("100.00", "0"), ("500.00", "0")])
def test_v1_sem_base_que_prove_o_vbc_e_a_receita(icms, pis) -> None:
    """Item sem desconto nem acréscimo não é conferido: o `vBC` segue a receita, e nunca fica zerado ou negativo."""
    linha = {"valor_unitario": "100", "aliquota_icms": "18", "valor_icms": icms}
    contribuicoes = {"pis": {"cst": "01", "aliquota": "0.001", "valor": pis}}
    xml = _assinar_v1({"modelo": "55", **_pedido(1, {**linha, **contribuicoes})})
    inf = etree.fromstring(xml).find(f"{NS}infNFe")
    assert inf.findtext(_caminho("det/imposto/PIS/PISAliq/vBC")) == "100.00"


def test_v1_pis_e_cofins_tem_a_mesma_base() -> None:
    linha = {
        "valor_unitario": "100",
        "desconto": "10",
        "aliquota_icms": "18",
        "valor_icms": "16.20",
    }
    # O PIS sobre 73,80 e a COFINS sobre 90,00: um dos dois está errado, e o motor não escolhe qual.
    erro = _recusa(_pedido(1, {**linha, **_contribuicoes("1.22", "6.84")}))
    assert erro.codigo is CodigoErro.TRIBUTO_INCONSISTENTE
    assert [(d["tag"], d["esperado"], d["recebido"]) for d in erro.extras["detalhes"]] == [
        ("PIS/vPIS", "1.48 ou 1.22", "1.22"),
        ("COFINS/vCOFINS", "6.84 ou 5.61", "6.84"),
    ]
    assert "item 1, PIS/vPIS: 90.00 ou 73.80" in str(erro)
    # Valor que nenhuma das duas explica: só ele é apontado.
    erro = _recusa(_pedido(1, {**linha, **_contribuicoes("1.22", "6.00")}))
    assert [d["tag"] for d in erro.extras["detalhes"]] == ["COFINS/vCOFINS"]
    # O ICMS errado não some por trás do PIS e da COFINS certos.
    erro = _recusa(_pedido(1, {**linha, "valor_icms": "18", **_contribuicoes("1.19", "5.47")}))
    assert [d["tag"] for d in erro.extras["detalhes"]] == ["ICMS/ICMS00/vICMS"]


def _linha(valor: str, aliquota: str, icms: str, pis: str, cofins: str) -> dict[str, Any]:
    icms_do_item = {"valor_unitario": valor, "aliquota_icms": aliquota, "valor_icms": icms}
    return {**PEDIDO["itens"][0], **icms_do_item, **_contribuicoes(pis, cofins)}


#: Cabe nas duas bases, 3,88 e 3,72.
PEQUENO = _linha("3.88", "4", "0.16", "0.06", "0.29")
SEM_ICMS = _linha("100", "18", "18.00", "1.35", "6.23")
INTEIRA = _linha("100", "18", "18.00", "1.65", "7.60")
SEM_PROVA = _linha("100", "18", "18.00", "9.99", "9.99")
SEM_ALIQUOTA = {
    **SEM_ICMS,
    **{s: {"cst": "01", "aliquota": "0", "valor": "0"} for s in ("pis", "cofins")},
}


@pytest.mark.parametrize(
    ("itens", "bases"),
    [
        ([PEQUENO], ["3.88"]),
        ([SEM_ALIQUOTA], ["100.00"]),
        # Quem decide o item pequeno é o resto da nota, em qualquer ordem.
        ([PEQUENO, SEM_ICMS], ["3.72", "82.00"]),
        ([SEM_ICMS, PEQUENO], ["82.00", "3.72"]),
        ([PEQUENO, INTEIRA], ["3.88", "100.00"]),
        # A nota se contradiz ou não prova nada: a receita inteira.
        ([PEQUENO, SEM_ICMS, INTEIRA], ["3.88", "82.00", "100.00"]),
        ([PEQUENO, PEQUENO], ["3.88", "3.88"]),
        ([PEQUENO, SEM_PROVA], ["3.88", "100.00"]),
        ([SEM_PROVA, SEM_ICMS], ["100.00", "82.00"]),
        # Item sem ICMS tem uma base só, e não diz nada sobre a exclusão.
        ([PEQUENO, _linha("50", "0", "0", "0.83", "3.80"), SEM_ICMS], ["3.72", "50.00", "82.00"]),
    ],
)
def test_v1_item_que_cabe_nas_duas_bases_segue_a_nota(itens, bases) -> None:
    xml = _assinar_v1({"modelo": "55", **copy.deepcopy(PEDIDO), "itens": copy.deepcopy(itens)})
    inf = etree.fromstring(xml).find(f"{NS}infNFe")
    for sigla in ("PIS", "COFINS"):
        vbc = inf.findall(_caminho(f"det/imposto/{sigla}/{sigla}Aliq/vBC"))
        assert [e.text for e in vbc] == bases


@pytest.mark.parametrize("aliquotas", [("1.65", "7.6"), ("0.65", "3")])
def test_v1_tributo_certo_sobre_a_receita_inteira_mantem_o_vbc(aliquotas) -> None:
    """A varredura do revisor: 0,01 a 30,00, ICMS de 4% a 20%. O `vBC` é o de antes da base sem o ICMS existir."""
    nota = montar_nota(PedidoNfeIn.model_validate({"modelo": "55", **_pedido()}))
    item = nota.itens[0]
    pis, cofins = (Decimal(a) for a in aliquotas)
    mudou = []
    for centavos_do_item in range(1, 3001):
        receita = item.valor_total = Decimal(centavos_do_item) / 100
        item.pis = PisCofins("01", pis, centavos(receita * pis / 100))
        item.cofins = PisCofins("01", cofins, centavos(receita * cofins / 100))
        for aliquota in (4, 7, 12, 18, 20):
            item.valor_icms = centavos(receita * aliquota / 100)
            if nota.bases_das_contribuicoes() != [receita]:
                mudou.append((receita, aliquota))
    assert mudou == []


def test_v1_cst_sem_valor_nao_prova_base() -> None:
    linha = {
        "valor_unitario": "100",
        "desconto": "10",
        "aliquota_icms": "18",
        "valor_icms": "16.20",
    }
    isento = {"pis": {"cst": "06"}, "cofins": {"cst": "01", "aliquota": "7.6", "valor": "5.61"}}
    inf = conferir_totais(_assinar_v1({"modelo": "55", **_pedido(1, {**linha, **isento})}))
    assert inf.findtext(_caminho("det/imposto/COFINS/COFINSAliq/vBC")) == "73.80"
    assert inf.find(_caminho("det/imposto/PIS/PISNT/vBC")) is None
    isento["cofins"]["valor"] = "6.00"
    erro = _recusa(_pedido(1, {**linha, **isento}))
    assert [d["tag"] for d in erro.extras["detalhes"]] == ["COFINS/vCOFINS"]
