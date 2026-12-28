"""Compra governamental na NF-e: `ide/gCompraGov`, `gTribCompraGov` no item e o que muda no resto da nota.

Fonte: NT 2025.002-RTC v1.62, grupos BB, B25-80, UB18-20 a UB82a-30, e NT 2026.008 v1.02, NB01. Cada caso diz a
regra e a rejeição da norma. As contas estão feitas à mão nas tabelas; a CBS de 2027 é 10,4% e o redutor é o da Resolução
do Senado Federal 61/2026 (39,7%). Sem banco e sem rede, menos o caso da rota.
"""

from __future__ import annotations

import copy
import hashlib
import re
import uuid
from datetime import date
from typing import Any

import pytest
from app.contrato_v2.avisos import AvisoV2Out, avisos_do_pedido
from app.contrato_v2.grupos import IbsCbsIn
from app.contrato_v2.pedido import (
    CAPACIDADES,
    CAPACIDADES_NFCE,
    COMPLEMENTOS_NFE,
    COMPRA_GOV_NFE,
    LIMITES_DA_NFE,
    MUNICIPIO_NFCE,
    TP_IMP_NFCE,
    VEDADOS_NFCE,
    PedidoV2In,
    converter,
)
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.nfe import compra_gov
from app.nfe.assinatura import assinar_nfe
from app.nfe.base import digito_verificador
from app.nfe.validacao import validar_xsd
from app.rtc import nfe, regras
from lxml import etree
from pydantic import ValidationError

from notasbr.cadastros import dv_cpf
from tests import nfe_conteudo_comum as c
from tests.contrato_v2_comum import EMITENTE, cabecalho
from tests.test_nfe_nfce_2027 import JANEIRO, NS, _ibscbs_tot, _pedido, certificado

__all__ = ["certificado"]

REDUTOR = 397_000
CNPJ = EMITENTE["cnpj"]
CPF = "11144477735"
#: tpEnteGov -> alíquotas de IBSUF, IBSMun e CBS desde 01/03/2027 (UB18-20, UB37-20 e UB56-20, exceção 6).
ALIQUOTAS = {
    "1": (0, 0, 105_000),
    "2": (1000, 0, 104_000),
    "3": (1000, 0, 104_000),
    "4": (0, 1000, 104_000),
    "5": (500, 500, 104_000),
    "6": (500, 500, 104_000),
}
#: Com o redutor de 39,7% sobre R$ 1.000,00: alíquota efetiva em ppm e valor em centavos.
#: 0,05% x 0,603 = 0,03015% (empate: 0,0301 ou 0,0302); 0,1% x 0,603 = 0,0603%; 10,4% x 0,603 = 6,2712%;
#: 10,5% x 0,603 = 6,3315%.
EFETIVAS = {
    0: (0, 0),
    500: (302, 30),
    1000: (603, 60),
    104_000: (62_712, 6271),
    105_000: (63_315, 6332),
}


def chave(
    cnpj: str = CNPJ,
    *,
    uf: str = "52",
    aamm: str = "2612",
    modelo: str = "55",
    serie: str = "001",
    numero: str = "000000007",
    emissao: str = "1",
) -> str:
    base = f"{uf}{aamm}{cnpj}{modelo}{serie}{numero}{emissao}12345678"
    return base + digito_verificador(base)


def parcela(tag: str, aliquota: int, efetiva: int, valor: int, reducao: int = 0) -> dict[str, Any]:
    return {
        f"p{tag}_ppm": aliquota,
        "gRed": {"pRedAliq_ppm": reducao, "pAliqEfet_ppm": efetiva},
        f"v{tag}_cents": valor,
    }


def grupo(ente: str = "4") -> dict[str, Any]:
    """`gIBSCBS` de R$ 1.000,00 para o ente comprador, com o redutor de 39,7%."""
    uf, mun, cbs = ALIQUOTAS[ente]
    return {
        "vBC_cents": 100_000,
        "gIBSUF": parcela("IBSUF", uf, *EFETIVAS[uf]),
        "gIBSMun": parcela("IBSMun", mun, *EFETIVAS[mun]),
        "vIBS_cents": EFETIVAS[uf][1] + EFETIVAS[mun][1],
        "gCBS": parcela("CBS", cbs, *EFETIVAS[cbs]),
        # O que seria devido a cada ente sem a destinação ao comprador.
        "gTribCompraGov": {
            "pAliqIBSUF_ppm": 302,
            "vTribIBSUF_cents": 30,
            "pAliqIBSMun_ppm": 302,
            "vTribIBSMun_cents": 30,
            "pAliqCBS_ppm": 62_712,
            "vTribCBS_cents": 6271,
        },
    }


def nota(
    ente: str = "4", operacao: str = "1", refs: list[str] | None = None, dh: str = JANEIRO
) -> dict:
    """NF-e de um item de R$ 1.000,00 com ICMS de 18%, IBS e CBS da compra governamental."""
    g = grupo(ente)
    tributos = g["vIBS_cents"] + g["gCBS"]["vCBS_cents"]
    item = c._item(
        "P1",
        "5102",
        "1.0000",
        100_000,
        100_000,
        ICMS={
            "orig": "0",
            "CST": "00",
            "modBC": "3",
            "vBC_cents": 100_000,
            "pICMS_ppm": 180_000,
            "vICMS_cents": 18_000,
        },
        IBSCBS={"CST": "000", "cClassTrib": "000001", "gIBSCBS": g},
        vItem_cents=100_000 + tributos,
    )
    compra: dict[str, Any] = {
        "tpEnteGov": ente,
        "pRedutor_ppm": REDUTOR,
        "tpOperGov": operacao,
    }
    if refs is not None:
        compra["refDFeAnt"] = refs
    return _pedido([item], dh, gCompraGov=compra)


def sem_icms(corpo: dict) -> dict:
    corpo["itens"][0].pop("ICMS")
    corpo["total"].update(vBC_cents=0, vICMS_cents=0)
    return corpo


def recebimento(refs: list[str] | None = None) -> dict:
    """`tpOperGov` 2: só IBS e CBS, com a nota do fornecimento nos dois lugares."""
    corpo = sem_icms(nota(operacao="2", refs=[chave()] if refs is None else refs))
    corpo["NFref"] = [{"refNFe": chave()}]
    return corpo


def aceita(corpo: dict, modelo: str = "55"):
    return converter(PedidoV2In.model_validate(corpo), modelo_codigo=modelo)


def recusa(corpo: dict, modelo: str = "55") -> list[str]:
    """Regras da recusa, como "BB05-70/1204"."""
    with pytest.raises(ErroDeCliente) as exc:
        aceita(corpo, modelo)
    assert exc.value.codigo in {CodigoErro.REGRA_LEIAUTE, CodigoErro.TRIBUTO_INCONSISTENTE}
    achadas = []
    for d in exc.value.extras["detalhes"]:
        assert set(d) >= {"tag", "regra", "esperado", "recebido"}
        achado = re.search(r", (\S+) \(rejeição (\d+)\)$", d["regra"])
        achadas.append("/".join(achado.groups()) if achado else d["regra"])
    return achadas


def xml(corpo: dict, certificado) -> etree._Element:
    texto = c.gerar(corpo, "55")
    assert validar_xsd(assinar_nfe(texto, certificado)) is None
    return etree.fromstring(texto)


def escrito(no: etree._Element) -> list[tuple[str, str]]:
    return [(etree.QName(f).localname, f.text or "") for f in no]


# ------------------------------------------------------------------ XML


def test_compra_de_municipio_em_2027_no_xml_e_no_xsd(certificado) -> None:
    raiz = xml(nota(), certificado)
    compra = raiz.find(f".//{NS}ide/{NS}gCompraGov")
    assert escrito(compra) == [("tpEnteGov", "4"), ("pRedutor", "39.7000"), ("tpOperGov", "1")]
    g = raiz.find(f".//{NS}gIBSCBS")
    assert escrito(g.find(f"{NS}gTribCompraGov")) == [
        ("pAliqIBSUF", "0.0302"),
        ("vTribIBSUF", "0.30"),
        ("pAliqIBSMun", "0.0302"),
        ("vTribIBSMun", "0.30"),
        ("pAliqCBS", "6.2712"),
        ("vTribCBS", "62.71"),
    ]
    assert g.findtext(f"{NS}gCBS/{NS}gRed/{NS}pAliqEfet") == "6.2712"


def test_o_grupo_fica_depois_da_nota_referenciada_e_leva_as_chaves(certificado) -> None:
    raiz = xml(recebimento(), certificado)
    ide = [etree.QName(f).localname for f in raiz.find(f".//{NS}ide")]
    assert ide.index("NFref") < ide.index("gCompraGov") == len(ide) - 1
    assert raiz.findtext(f".//{NS}gCompraGov/{NS}refDFeAnt") == chave()
    assert raiz.find(f".//{NS}imposto/{NS}ICMS") is None


@pytest.mark.parametrize("ente", sorted(ALIQUOTAS))
def test_cada_ente_comprador_em_2027(ente, certificado) -> None:
    raiz = xml(nota(ente, dh="2027-03-01T00:00:00-03:00"), certificado)
    assert raiz.findtext(f".//{NS}tpEnteGov") == ente


@pytest.mark.parametrize(
    ("corpo", "chaves"),
    [
        pytest.param(nota(operacao="1"), 0, id="pagamento-posterior"),
        pytest.param(recebimento(), 1, id="recebe-o-pagamento"),
        pytest.param(nota(operacao="3", refs=[chave()]), 1, id="ja-pago"),
        pytest.param(
            nota(operacao="3", refs=[chave(), chave(numero="000000008")]), 2, id="ja-pago-em-duas"
        ),
        pytest.param(nota(operacao="4"), 0, id="recebe-antes"),
    ],
)
def test_cada_tipo_de_operacao(corpo, chaves, certificado) -> None:
    assert len(xml(corpo, certificado).findall(f".//{NS}refDFeAnt")) == chaves


@pytest.mark.parametrize("nome", sorted(c.CENARIOS))
def test_nota_sem_compra_governamental_sai_como_antes(nome) -> None:
    """O grupo só existe quando pedido: nenhum cenário anterior ganha tag, e o pedido com `None` é o mesmo XML."""
    construir, modelo = c.CENARIOS[nome]
    corpo = construir()
    serie = 920 if "produtor_rural" in nome else 1  # emitente com CPF
    antes = c.gerar(corpo, modelo, serie=serie)
    assert b"gCompraGov" not in antes and b"PagtoAntecip" not in antes
    assert (
        hashlib.sha256(c.gerar({**corpo, "gCompraGov": None}, modelo, serie=serie)).digest()
        == hashlib.sha256(antes).digest()
    )


# ------------------------------------------------------------------ cabeçalho


@pytest.mark.parametrize(
    ("operacao", "refs", "esperada"),
    [
        ("1", [chave()], "BB05-10/1195"),
        ("3", None, "BB05-40/1198"),
        ("4", [chave()], "BB05-50/1199"),
    ],
)
def test_documento_anterior_pelo_tipo_da_operacao(operacao, refs, esperada) -> None:
    assert recusa(nota(operacao=operacao, refs=refs)) == [esperada]


def test_recebimento_do_pagamento_tem_uma_nota_anterior() -> None:
    duas = recebimento([chave(), chave(numero="000000008")])
    assert recusa(duas) == ["BB05-30/1197"]
    nenhuma = recebimento()
    nenhuma["gCompraGov"].pop("refDFeAnt")
    assert recusa(nenhuma) == ["BB05-20/1196"]


@pytest.mark.parametrize("nfref", [None, [{"refCTe": chave(modelo="57")}]])
def test_recebimento_do_pagamento_nao_pede_nota_no_nfref(nfref) -> None:
    """A B34-10 (1140) foi riscada na v1.61 (p. 39) e não existe na v1.62: a nota anterior vai só em `refDFeAnt` (BB05-20)."""
    aceita({**recebimento(), "NFref": nfref})


def _dv_errado(valor: str) -> str:
    return valor[:-1] + str((int(valor[-1]) + 1) % 10)


OUTRO_CNPJ = "11444777000161"


@pytest.mark.parametrize(
    ("ref", "esperadas"),
    [
        (_dv_errado(chave()), ["BB05-70/1204"]),
        (chave(uf="99"), ["BB05-80/1205"]),
        (chave(aamm="0512"), ["BB05-90/1206"]),
        (chave(aamm="2801"), ["BB05-90/1206"]),
        (chave(aamm="2600"), ["BB05-100/1207"]),
        (chave(aamm="2613"), ["BB05-100/1207"]),
        (chave("0" * 14), ["BB05-110/1208", "BB05-180/1215"]),
        (chave(modelo="65"), ["BB05-120/1209"]),
        (chave(numero="0" * 9), ["BB05-130/1210"]),
        (chave(emissao="8"), ["BB05-160/1213"]),
        (chave(OUTRO_CNPJ), ["BB05-180/1215"]),
        # Série 910 a 969 leva CPF: o CNPJ do emitente ali não é CPF válido.
        (chave(serie="920"), ["BB05-110/1208"]),
        (chave(f"000{CPF}", serie="920"), ["BB05-180/1215"]),
        (chave(f"001{CPF}", serie="920"), ["BB05-110/1208", "BB05-180/1215"]),
        # NFF (tpEmis 3): o quinto dígito do número diz se é CPF.
        (chave(emissao="3", numero="000020007"), ["BB05-110/1208"]),
    ],
)
def test_chave_do_documento_anterior_recusada(ref, esperadas) -> None:
    assert recusa(nota(operacao="3", refs=[ref])) == esperadas


@pytest.mark.parametrize(
    "ref",
    [
        pytest.param(chave(aamm="0601"), id="primeiro-ano"),
        pytest.param(chave(aamm="2701"), id="ano-da-emissao"),
        pytest.param(chave(aamm="1104", emissao="8"), id="tipo-de-emissao-ate-abril-de-2011"),
        pytest.param(chave(CNPJ[:8] + "000262"), id="outro-estabelecimento"),
        pytest.param(chave(serie="889"), id="ultima-serie-propria"),
        pytest.param(chave(OUTRO_CNPJ, serie="890"), id="avulsa-com-cnpj-da-sefaz"),
        pytest.param(chave(OUTRO_CNPJ, serie="899"), id="ultima-serie-da-avulsa"),
        pytest.param(chave(serie="909"), id="ultima-serie-com-cnpj"),
        pytest.param(chave(emissao="3", numero="000010007"), id="nff-com-cnpj"),
        pytest.param(chave(serie="970"), id="serie-que-a-regra-nao-cita"),
        pytest.param(chave(emissao="3"), id="nff-sem-o-digito-da-regra"),
    ],
)
def test_chave_do_documento_anterior_aceita(ref) -> None:
    aceita(nota(operacao="3", refs=[ref]))


def test_chave_repetida() -> None:
    assert recusa(nota(operacao="3", refs=[chave(), chave()])) == ["BB05-140/1211"]


@pytest.mark.parametrize("serie", ["910", "969"])
def test_emitente_cpf_referencia_a_propria_nota(serie) -> None:
    """O CPF da chave é o do emitente inteiro, não a raiz de oito posições."""
    achadas: list[str] = []

    def conferir(cpf_da_chave: str) -> list[str]:
        achadas.clear()
        compra_gov.conferir(
            lambda _codigo, **d: achadas.append(d["regra"]),
            compra_gov.CompraGovIn(
                tpEnteGov="4",
                pRedutor_ppm=0,
                tpOperGov="3",
                refDFeAnt=[chave(f"000{cpf_da_chave}", serie=serie)],
            ),
            emitente=f"000{CPF}",
            emissao=date(2027, 1, 4),
        )
        return list(achadas)

    assert conferir(CPF) == []
    outro = CPF[:8] + "8"
    assert conferir(outro + dv_cpf(outro)) == ["NT 2025.002-RTC v1.62, BB05-180 (rejeição 1215)"]


@pytest.mark.parametrize(
    "ruim",
    [
        {"tpEnteGov": "7"},
        {"tpOperGov": "5"},
        {"pRedutor_ppm": 1_000_001},
        {"refDFeAnt": ["1" * 43]},
    ],
)
def test_campo_fora_do_leiaute_nao_passa_do_esquema(ruim) -> None:
    corpo = nota()
    corpo["gCompraGov"].update(ruim)
    with pytest.raises(ValidationError):
        PedidoV2In.model_validate(corpo)


# ------------------------------------------------------------------ impostos da nota


def test_recebimento_do_pagamento_leva_so_ibs_e_cbs() -> None:
    corpo = recebimento()
    corpo["itens"][0].update(copy.deepcopy(c.NT))
    corpo["itens"][0]["impostoDevol"] = {"pDevol_ppm": 0, "IPI": {"vIPIDevol_cents": 0}}
    achadas = recusa(corpo)
    assert achadas.count("B25-80/1001") == 3
    corpo = recebimento()
    corpo["itens"][0]["ICMS"] = {"orig": "0", "CST": "41"}
    assert recusa(corpo) == ["B25-80/1001"]


@pytest.mark.parametrize("tag", compra_gov.FORA_DO_RECEBIMENTO)
def test_cada_imposto_fora_do_recebimento(tag) -> None:
    def achados(operacao: str | None) -> list[tuple[str, int]]:
        lista: list[tuple[str, int]] = []
        compra_gov.conferir_impostos(
            lambda _codigo, **d: lista.append((d["tag"], d["item"])),
            [{"imposto": {"IBSCBS": {}}}, {"imposto": {tag: {"CST": "00"}}}],
            modelo="55",
            operacao=operacao,
            emissao=date(2027, 1, 4),
            ambiente="producao",
        )
        return lista

    assert achados("2") == [(tag, 2)]
    assert achados("1") == achados(None) == []


def test_pis_e_cofins_dispensados_no_recebimento_de_2026() -> None:
    """Exceção 1 da Q01-20 (745) e da S01-20 (748). Em 2026 os dois ainda são exigidos nas outras notas."""

    def de_2026(corpo: dict) -> dict:
        corpo = copy.deepcopy(corpo)
        corpo["dhEmi"] = "2026-12-20T10:00:00-03:00"
        g = corpo["itens"][0]["IBSCBS"]["gIBSCBS"]
        # 0,1% e 0,9% de R$ 1.000,00, com o redutor: 0,0603% e 0,5427%.
        g["gIBSUF"] = parcela("IBSUF", 1000, 603, 60)
        g["gIBSMun"] = parcela("IBSMun", 0, 0, 0)
        g["vIBS_cents"] = 60
        g["gCBS"] = parcela("CBS", 9000, 5427, 543)
        g["gTribCompraGov"].update(vTribIBSUF_cents=60, vTribIBSMun_cents=0, vTribCBS_cents=543)
        corpo["total"]["IBSCBSTot"] = _ibscbs_tot(100_000, 543, 60, 0)
        corpo["itens"][0]["vItem_cents"] = corpo["total"]["vNFTot_cents"] = 100_000
        corpo["pag"]["detPag"][0]["vPag_cents"] = 100_000
        return corpo

    aceita(de_2026(recebimento()))
    regras_da_venda = recusa(de_2026(nota()))
    assert len(regras_da_venda) == 2
    assert "745" in regras_da_venda[0] and "748" in regras_da_venda[1]


FEVEREIRO, MARCO = "2027-02-01T10:00:00-03:00", "2027-03-01T10:00:00-03:00"
PREVISTO = {"vICMSPrevisto_cents": 18_000}


def com_previsto(corpo: dict) -> dict:
    corpo = sem_icms(corpo)
    corpo["itens"][0]["ICMSPrevistoPagtoAntecip"] = PREVISTO
    return corpo


def test_icms_previsto_no_recebimento_antecipado(certificado) -> None:
    raiz = xml(com_previsto(nota(operacao="4", dh=MARCO)), certificado)
    icms = raiz.find(f".//{NS}imposto/{NS}ICMS")
    assert escrito(icms[0]) == [("vICMSPrevisto", "180.00")]
    assert etree.QName(icms[0]).localname == "ICMSPrevistoPagtoAntecip"
    assert raiz.findtext(f".//{NS}ICMSTot/{NS}vICMS") == "0.00"


@pytest.mark.parametrize(
    ("operacao", "dh", "ambiente", "exigido"),
    [
        ("4", "2027-01-31T10:00:00-03:00", "homologacao", False),
        ("4", FEVEREIRO, "homologacao", True),
        ("4", "2027-02-28T10:00:00-03:00", "producao", False),
        ("4", MARCO, "producao", True),
        ("1", MARCO, "producao", False),
    ],
)
def test_icms_previsto_exigido_pela_data_do_ambiente(operacao, dh, ambiente, exigido) -> None:
    corpo = {**nota(operacao=operacao, dh=dh), "ambiente": ambiente}
    if exigido:
        assert recusa(corpo) == ["NB01-30/1281"]
    else:
        aceita(corpo)


def test_icms_previsto_fora_do_recebimento_antecipado() -> None:
    assert recusa(com_previsto(nota())) == ["NB01-20/1280"]
    sem_grupo = com_previsto(c.CENARIOS["ibs_cbs"][0]())
    achadas = recusa(sem_grupo)
    assert "NB01-20/1280" in achadas


def test_icms_previsto_na_nfce() -> None:
    achadas: list[str] = []
    compra_gov.conferir_impostos(
        lambda _codigo, **d: achadas.append(d["regra"]),
        [{"imposto": {"ICMS": {"ICMSPrevistoPagtoAntecip": {}}}}],
        modelo="65",
        operacao=None,
        emissao=date(2027, 3, 1),
        ambiente="producao",
    )
    assert achadas == ["NT 2026.008 v1.02, NB01-10 (rejeição 1280)"]


def test_icms_e_icms_previsto_juntos() -> None:
    corpo = nota(operacao="4")
    corpo["itens"][0]["ICMSPrevistoPagtoAntecip"] = PREVISTO
    with pytest.raises(ErroDeCliente) as exc:
        aceita(corpo)
    assert exc.value.codigo is CodigoErro.PEDIDO_INVALIDO
    assert exc.value.extras["detalhes"][0]["campo"] == "ICMSPrevistoPagtoAntecip"


# ------------------------------------------------------------------ IBS e CBS do item


def item_rtc(
    g: dict[str, Any] | None,
    *,
    ente: str = "4",
    redutor: int = REDUTOR,
    emissao: date = date(2027, 1, 4),
    codigo: str = "000001",
    compra: bool = True,
    **ctx: Any,
) -> list[str]:
    achadas: list[str] = []

    def registrar(_codigo: CodigoErro, **d: Any) -> None:
        achado = re.fullmatch(r"NT 2025\.002-RTC v1\.62, (\S+) \(rejeição (\d+)\)", d["regra"])
        assert achado is not None, d["regra"]
        achadas.append("/".join(achado.groups()))

    contexto = {
        "modelo": "55",
        "crt": "3",
        "fin_nfe": "1",
        "emissao": emissao,
        "homologacao": False,
        "cmun_emit": "5208707",
        "cmun_dest": "5208707",
        "compra_gov": regras.CompraGov(ente, redutor) if compra else None,
        **ctx,
    }
    nfe.conferir_item(
        registrar,
        1,
        IbsCbsIn.model_validate(
            {"CST": codigo[:3], "cClassTrib": codigo, **({"gIBSCBS": g} if g else {})}
        ),
        nfe.ContextoNfe(**contexto),
        ncm="22030000",
    )
    return achadas


def livre(uf: int, mun: int, cbs: int) -> dict[str, Any]:
    """`gIBSCBS` sem redutor: valor = alíquota sobre R$ 1.000,00, e a composição igual ao devido."""
    v_uf, v_mun, v_cbs = uf // 10, mun // 10, cbs // 10
    return {
        "vBC_cents": 100_000,
        "gIBSUF": parcela("IBSUF", uf, uf, v_uf),
        "gIBSMun": parcela("IBSMun", mun, mun, v_mun),
        "vIBS_cents": v_uf + v_mun,
        "gCBS": parcela("CBS", cbs, cbs, v_cbs),
        "gTribCompraGov": {
            "pAliqIBSUF_ppm": uf,
            "vTribIBSUF_cents": v_uf,
            "pAliqIBSMun_ppm": mun,
            "vTribIBSMun_cents": v_mun,
            "pAliqCBS_ppm": cbs,
            "vTribCBS_cents": v_cbs,
        },
    }


REGULAR = {
    "CSTReg": "000",
    "cClassTribReg": "000001",
    "pAliqEfetRegIBSUF_ppm": 0,
    "vTribRegIBSUF_cents": 0,
    "pAliqEfetRegIBSMun_ppm": 1000,
    "vTribRegIBSMun_cents": 100,
    "pAliqEfetRegCBS_ppm": 104_000,
    "vTribRegCBS_cents": 10_400,
}
UF, MUN, CBS = "UB18-20/1313", "UB37-20/1314", "UB56-10/UB56-20/1037"


@pytest.mark.parametrize(
    ("ano", "ente", "aliquotas", "esperadas"),
    [
        # 2027: soma do IBS no comprador, zero no outro; na União o IBS vai a zero e soma na CBS.
        (2027, "1", (0, 0, 105_000), []),
        (2027, "1", (0, 0, 104_000), [CBS]),
        (2027, "1", (10, 0, 105_000), [UF]),
        (2027, "1", (0, 10, 105_000), [MUN]),
        (2027, "2", (1000, 0, 104_000), []),
        (2027, "2", (500, 0, 104_000), [UF]),
        (2027, "2", (1000, 500, 104_000), [MUN]),
        (2027, "2", (1000, 0, 105_000), [CBS]),
        (2027, "3", (1000, 0, 104_000), []),
        (2027, "3", (500, 500, 104_000), [UF, MUN]),
        (2027, "4", (0, 1000, 104_000), []),
        (2027, "4", (500, 1000, 104_000), [UF]),
        (2027, "4", (0, 500, 104_000), [MUN]),
        # Consórcio e comitê gestor: a alíquota de todos, com a regra de todos.
        (2027, "5", (500, 500, 104_000), []),
        (2027, "6", (500, 500, 104_000), []),
        (2027, "5", (0, 1000, 104_000), ["UB18-10/1026", "UB37-10/1036"]),
        # 2028: IBS da lei; CBS sem resolução publicada, não conferida.
        (2028, "4", (0, 1000, 70), []),
        (2028, "1", (0, 0, 70), []),
        (2028, "1", (1000, 0, 70), [UF]),
        # 2029 em diante: a UB18-20 e a UB37-20 acabam em 2028, e a BB02-10 (1008), do zero, não existe mais.
        (2029, "1", (0, 0, 70), []),
        (2029, "1", (70, 70, 70), []),
        (2032, "4", (70, 70, 70), []),
        (2029, "5", (70, 70, 70), []),
        (2033, "2", (70, 0, 70), []),
        (2033, "4", (70, 70, 70), []),
        # 2026: a UB18-10 e a UB37-10 não alcançam a compra do ente público em ano nenhum (v1.62, p. 53 e 56).
        (2026, "4", (1000, 0, 9000), []),
        (2026, "4", (0, 1000, 9000), []),
        (2026, "1", (70, 70, 9000), []),
        (2026, "4", (0, 1000, 104_000), ["UB56-10/UB56-20/1037"]),
        (2026, "5", (0, 1000, 9000), ["UB18-10/1026", "UB37-10/1036"]),
    ],
)
def test_aliquota_de_cada_ente(ano, ente, aliquotas, esperadas) -> None:
    dia = date(ano, 12, 20) if ano == 2026 else date(ano, 4, 26)
    assert item_rtc(livre(*aliquotas), ente=ente, redutor=0, emissao=dia) == esperadas


@pytest.mark.parametrize(
    ("homologacao", "dia", "recusada"),
    [
        (True, date(2027, 1, 1), False),
        (True, date(2027, 3, 28), False),
        (True, date(2027, 3, 29), True),
        (False, date(2027, 3, 29), False),
        (False, date(2027, 4, 25), False),
        (False, date(2027, 4, 26), True),
        (False, date(2028, 12, 31), True),
    ],
)
def test_aliquota_do_ibs_da_compra_so_e_recusada_desde_a_data_da_norma(
    homologacao, dia, recusada
) -> None:
    """UB18-20 e UB37-20: criadas para 29/03/2027 na homologação e 26/04/2027 na produção (NT, p. 7)."""
    achadas = item_rtc(livre(500, 500, 104_000), redutor=0, emissao=dia, homologacao=homologacao)
    assert achadas == ([UF, MUN] if recusada else [])


def test_cbs_da_compra_continua_conferida_antes_da_data_do_ibs() -> None:
    assert item_rtc(livre(500, 500, 90_000), redutor=0, emissao=date(2027, 1, 1)) == [CBS]


@pytest.mark.parametrize("homologacao", [False, True])
@pytest.mark.parametrize(
    ("cbs", "ate_fevereiro", "desde_marco"),
    [(9000, [], [CBS]), (104_000, [], [CBS]), (105_000, [CBS], []), (10_000, [CBS], [CBS])],
)
def test_cbs_da_uniao_so_soma_o_ibs_desde_marco(
    cbs, ate_fevereiro, desde_marco, homologacao
) -> None:
    """UB56-20 da v1.62 (p. 60): exceção 6, "maior ou igual a 01/03/2027", e exceção 7, até 28/02/2027."""
    for dia, esperadas in (
        (date(2027, 1, 1), ate_fevereiro),
        (date(2027, 2, 28), ate_fevereiro),
        (date(2027, 3, 1), desde_marco),
    ):
        achadas = item_rtc(
            livre(0, 0, cbs), ente="1", redutor=0, emissao=dia, homologacao=homologacao
        )
        assert achadas == esperadas, dia


def test_tributacao_regular_em_2029_nao_confere_a_aliquota_do_ibs() -> None:
    """A UB18-10 e a UB37-10 excluem a compra do ente público, e a UB18-20 e a UB37-20 acabam em 2028."""
    g = livre(70, 70, 0)
    g["gTribRegular"] = REGULAR
    assert item_rtc(g, codigo="550001", redutor=0, emissao=date(2029, 1, 1)) == []


def compra_livre(
    ente: str, aliquotas: tuple[int, int, int], dia: str, *, ambiente: str = "producao"
) -> dict:
    """Nota de R$ 1.000,00 sem redutor, com as alíquotas dadas, emitida ao meio-dia de Brasília."""
    corpo = {**nota(ente, dh=f"{dia}T12:00:00-03:00"), "ambiente": ambiente}
    g = livre(*aliquotas)
    tributos = g["vIBS_cents"] + g["gCBS"]["vCBS_cents"]
    item = corpo["itens"][0]
    item["IBSCBS"]["gIBSCBS"] = g
    item["vItem_cents"] = 100_000 + tributos
    corpo["gCompraGov"]["pRedutor_ppm"] = 0
    corpo["total"].update(
        vNFTot_cents=100_000 + tributos,
        IBSCBSTot=_ibscbs_tot(
            100_000,
            g["gCBS"]["vCBS_cents"],
            g["gIBSUF"]["vIBSUF_cents"],
            g["gIBSMun"]["vIBSMun_cents"],
        ),
    )
    return corpo


def avisos_473(corpo: dict) -> list[AvisoV2Out]:
    avisos = avisos_do_pedido(PedidoV2In.model_validate(corpo))
    return [a for a in avisos if a.codigo == "COMPRA_GOV_FORA_DO_ART_473"]


#: Dias de produção com a CBS de cada um: em janeiro ainda não há soma na compra da União; 2028 e 2029 não têm CBS fixada.
SEM_REGRA_DO_IBS = [("2027-01-15", 104_000), ("2027-03-01", 104_000), ("2027-04-25", 104_000)]
COM_REGRA_DO_IBS = [("2027-04-26", 104_000), ("2028-06-01", 90_000)]
#: tpEnteGov -> parcela do comprador ("CBS" na União) e parcelas do IBS que o art. 473, § 1º, zera.
ENTES = {
    "1": ("CBS", {"UF", "Mun"}),
    "2": ("UF", {"Mun"}),
    "3": ("UF", {"Mun"}),
    "4": ("Mun", {"UF"}),
}
INCISO = {"1": "I", "2": "II", "3": "IV", "4": "III"}


@pytest.mark.parametrize("ente", sorted(ENTES))
@pytest.mark.parametrize(("dia", "cbs"), [*SEM_REGRA_DO_IBS, *COM_REGRA_DO_IBS])
def test_compra_pelo_art_473_em_2027_e_2028_nao_tem_aviso(ente, dia, cbs) -> None:
    uf, mun = {"UF": (1000, 0), "Mun": (0, 1000), "CBS": (0, 0)}[ENTES[ente][0]]
    if ente == "1" and "2027-03-01" <= dia < "2028":
        cbs = 105_000  # UB56-20, exceção 6
    corpo = compra_livre(ente, (uf, mun, cbs), dia)
    aceita(corpo)
    assert avisos_473(corpo) == []


@pytest.mark.parametrize("ente", sorted(ENTES))
@pytest.mark.parametrize(("dia", "cbs"), SEM_REGRA_DO_IBS)
def test_aliquota_geral_antes_da_regra_do_ibs_tem_aviso(ente, dia, cbs) -> None:
    """Até 25/04/2027 a produção não confere o IBS da compra (UB18-20 e UB37-20, etapa 3)."""
    if ente == "1" and dia >= "2027-03-01":
        cbs = 105_000
    corpo = compra_livre(ente, (500, 500, cbs), dia)
    aceita(corpo)
    comprador, zerados = ENTES[ente]
    fora = zerados | ({comprador} - {"CBS"})
    avisos = avisos_473(corpo)
    assert [a.tag for a in avisos] == [
        f"imposto/IBSCBS/gIBSCBS/gIBS{e}/pIBS{e}" for e in ("UF", "Mun") if e in fora
    ]
    for aviso in avisos:
        assert aviso.item == 1
        assert aviso.regra == aviso.fonte
        assert f"LC 214/2025, art. 473, § 1º, {INCISO[ente]}," in aviso.fonte
        assert "0,05%" in aviso.mensagem
        zerado = any(f"gIBS{e}/" in aviso.tag for e in zerados)
        assert ("deveria estar zerad" in aviso.mensagem) is zerado
        assert ("0,1%" in aviso.mensagem) is not zerado
        assert (aviso.obrigatorio_desde, aviso.obrigatorio_desde_homologacao) == (
            date(2027, 4, 26),
            date(2027, 3, 29),
        )


@pytest.mark.parametrize("ente", sorted(ENTES))
@pytest.mark.parametrize(("dia", "cbs"), COM_REGRA_DO_IBS)
def test_aliquota_geral_com_a_regra_do_ibs_e_recusa(ente, dia, cbs) -> None:
    if ente == "1" and dia < "2028":
        cbs = 105_000
    assert recusa(compra_livre(ente, (500, 500, cbs), dia)) == [UF, MUN]


@pytest.mark.parametrize(
    ("dia", "ente", "aliquotas", "fora"),
    [
        ("2029-01-02", "1", (0, 0, 90_000), []),
        ("2029-01-02", "1", (7000, 7000, 90_000), ["UF", "Mun"]),
        ("2029-01-02", "2", (14_000, 0, 90_000), []),
        ("2029-01-02", "2", (7000, 7000, 90_000), ["Mun"]),
        ("2029-01-02", "3", (14_000, 0, 90_000), []),
        ("2029-01-02", "3", (0, 14_000, 90_000), ["Mun"]),
        ("2029-01-02", "4", (0, 14_000, 90_000), []),
        ("2029-01-02", "4", (7000, 7000, 90_000), ["UF"]),
        # Até 2032 parte da CBS ainda é da União (art. 372, parágrafo único); em 2033 ela vai a zero.
        ("2032-12-31", "4", (0, 14_000, 90_000), []),
        ("2033-01-01", "1", (0, 0, 260_000), []),
        ("2033-01-01", "1", (90_000, 90_000, 80_000), ["UF", "Mun"]),
        ("2033-01-01", "2", (260_000, 0, 0), []),
        ("2033-01-01", "2", (90_000, 90_000, 80_000), ["Mun", "CBS"]),
        ("2033-01-01", "3", (260_000, 0, 0), []),
        ("2033-01-01", "3", (180_000, 0, 80_000), ["CBS"]),
        ("2033-01-01", "4", (0, 260_000, 0), []),
        ("2033-01-01", "4", (90_000, 90_000, 80_000), ["UF", "CBS"]),
    ],
)
def test_ente_que_o_art_473_zera_desde_2029(dia, ente, aliquotas, fora) -> None:
    """Nenhuma regra da NT confere a compra governamental de 2029 em diante: a nota passa, com aviso."""
    corpo = compra_livre(ente, aliquotas, dia)
    aceita(corpo)
    avisos = avisos_473(corpo)
    grupos = [a.tag.split("/")[3] for a in avisos]
    assert grupos == ["gCBS" if e == "CBS" else f"gIBS{e}" for e in fora]
    for aviso in avisos:
        assert "deveria estar zerad" in aviso.mensagem
        assert f"§ 1º, {INCISO[ente]}," in aviso.fonte
        assert aviso.obrigatorio_desde is None
        assert aviso.obrigatorio_desde_homologacao is None


def test_em_homologacao_a_recusa_do_ibs_da_compra_comeca_em_29_de_marco() -> None:
    def corpo(dia: str) -> dict:
        return compra_livre("4", (500, 1000, 104_000), dia, ambiente="homologacao")

    aceita(corpo("2027-03-28"))
    assert [a.tag for a in avisos_473(corpo("2027-03-28"))] == [
        "imposto/IBSCBS/gIBSCBS/gIBSUF/pIBSUF"
    ]
    assert recusa(corpo("2027-03-29")) == [UF]


def test_mensagem_do_aviso_diz_o_comprador_o_ente_e_as_excecoes() -> None:
    (aviso,) = avisos_473(compra_livre("4", (0, 90_000, 80_000), "2033-01-01"))
    assert aviso.tag == "imposto/IBSCBS/gIBSCBS/gCBS/pCBS"
    assert aviso.fonte == "LC 214/2025, art. 473, § 1º, III, e art. 372"
    assert aviso.mensagem == (
        "compra de Município (tpEnteGov 4): a CBS deveria estar zerada, e a nota traz 8%. Nenhuma regra de validação "
        "recusa esta nota na data dela; confira a alíquota, a não ser que a compra seja presencial e dispensada de licitação "
        "(art. 473, § 2º)"
    )
    (inteira,) = avisos_473(compra_livre("4", (0, 90_000, 100_000), "2033-01-01"))
    assert "a nota traz 10%." in inteira.mensagem
    uf, mun = avisos_473(compra_livre("2", (500, 500, 104_000), "2027-03-01"))
    assert (
        "o IBS estadual deveria ser 0,1%, a soma das alíquotas do IBS, e a nota traz 0,05%"
        in uf.mensagem
    )
    assert "o IBS municipal deveria estar zerado, e a nota traz 0,05%" in mun.mensagem


def test_aviso_do_art_473_vale_por_item() -> None:
    corpo = compra_livre("4", (0, 90_000, 0), "2033-01-01")
    outro = compra_livre("4", (90_000, 90_000, 0), "2033-01-01")["itens"][0]
    semgrupo = copy.deepcopy(corpo["itens"][0])
    semgrupo["IBSCBS"].pop("gIBSCBS")
    sem_ibscbs = copy.deepcopy(corpo["itens"][0])
    sem_ibscbs.pop("IBSCBS")
    corpo["itens"] += [semgrupo, sem_ibscbs, outro]
    assert [(a.item, a.tag.split("/")[3]) for a in avisos_473(corpo)] == [(4, "gIBSUF")]


@pytest.mark.parametrize(
    "muda",
    [
        pytest.param({"finNFe": "2"}, id="complementar"),
        pytest.param({"finNFe": "4"}, id="devolucao"),
        pytest.param({"gCompraGov": None}, id="sem-compra"),
        pytest.param({"dhEmi": "2026-12-31T23:59:59-03:00"}, id="2026"),
    ],
)
def test_quando_o_art_473_nao_se_confere_nao_ha_aviso(muda) -> None:
    corpo = compra_livre("4", (500, 500, 104_000), "2027-01-15")
    assert avisos_473(corpo) != []
    assert avisos_473({**corpo, **muda}) == []


@pytest.mark.parametrize("ente", ["5", "6"])
def test_consorcio_e_comite_gestor_nao_tem_aviso(ente) -> None:
    """A NT só trata dos entes 1 a 4; nos outros confere a alíquota de todos."""
    assert avisos_473(compra_livre(ente, (500, 500, 104_000), "2027-04-26")) == []


def test_tributacao_regular_com_aliquota_zero_nao_tem_aviso() -> None:
    corpo = compra_livre("4", (0, 0, 0), "2027-01-15")
    assert [a.tag for a in avisos_473(corpo)] == ["imposto/IBSCBS/gIBSCBS/gIBSMun/pIBSMun"]
    corpo["itens"][0]["IBSCBS"]["gIBSCBS"]["gTribRegular"] = REGULAR
    assert avisos_473(corpo) == []
    # Só a alíquota zero é a da tributação regular: a outra continua contrária ao art. 473.
    corpo = compra_livre("4", (500, 500, 0), "2027-01-15")
    corpo["itens"][0]["IBSCBS"]["gIBSCBS"]["gTribRegular"] = REGULAR
    assert [a.tag.split("/")[3] for a in avisos_473(corpo)] == ["gIBSUF", "gIBSMun"]


def test_art_473_so_se_aplica_desde_2027() -> None:
    """LC 214/2025, art. 372, I e II."""
    compra = regras.CompraGov("2", 0)
    assert regras.aliquotas_do_art_473(compra, 2026) == {}
    assert regras.aliquotas_do_art_473(compra, 2027) == {"UF": 1000, "Mun": 0}


@pytest.mark.parametrize("finalidade", ["2", "4"])
@pytest.mark.parametrize("ano", [2026, 2027, 2029, 2033])
def test_complementar_e_devolucao_nao_tem_regra_de_aliquota(finalidade, ano) -> None:
    """Exceção 2 da UB18-20 e da UB37-20."""
    dia = date(ano, 12, 20) if ano == 2026 else date(ano, 4, 26)
    g = livre(7000, 7000, 9000 if ano == 2026 else 7000)
    achadas = item_rtc(g, ente="4", redutor=0, emissao=dia, fin_nfe=finalidade)
    assert achadas == []


def test_tributacao_regular_leva_aliquota_zero_ao_comprador() -> None:
    g = livre(0, 0, 0)
    g["gTribRegular"] = REGULAR
    assert item_rtc(g, codigo="550001", redutor=0, emissao=date(2027, 4, 26)) == []


def test_reducao_exigida_nas_tres_parcelas_mesmo_com_cst_que_a_veda() -> None:
    g = livre(0, 1000, 104_000)
    for ente in ("gIBSUF", "gIBSMun", "gCBS"):
        g[ente].pop("gRed")
    exigida = ["UB26-20/1033", "UB45-20/1074", "UB64-20/1079"]
    assert item_rtc(g, redutor=0) == exigida
    assert item_rtc(livre(500, 500, 104_000), compra=False) == [
        "UB26-10/1032",
        "UB45-10/1007",
        "UB64-10/1028",
        "UB82a-30/1144",
    ]


def test_reducao_do_item_e_zero_quando_o_cst_a_veda() -> None:
    g = livre(0, 1000, 104_000)
    g["gCBS"] = parcela("CBS", 104_000, 52_000, 5200, reducao=500_000)
    g["gTribCompraGov"]["vTribCBS_cents"] = 5200
    assert item_rtc(g, redutor=0) == ["UB65-10/1063"]


def reduzida(ibs: int, cbs: int) -> dict[str, Any]:
    """cClassTrib 200047 (redução de 40%) com o redutor de 39,7%: 0,1% x 0,6 x 0,603 = 0,03618%, que vai a 0,0362%;
    10,4% x 0,6 x 0,603 = 3,76272%, que vai a 3,7627%."""
    g = grupo("4")
    g["gIBSUF"] = parcela("IBSUF", 0, 0, 0, reducao=400_000)
    g["gIBSMun"] = parcela("IBSMun", 1000, ibs, 36, reducao=400_000)
    g["gCBS"] = parcela("CBS", 104_000, cbs, 3763, reducao=400_000)
    g["vIBS_cents"] = 36
    g["gTribCompraGov"].update(vTribIBSUF_cents=18, vTribIBSMun_cents=18, vTribCBS_cents=3763)
    return g


@pytest.mark.parametrize(
    ("ibs", "cbs", "esperadas"),
    [
        (362, 37_627, []),
        (361, 37_627, ["UB47-10/1047"]),
        (363, 37_627, ["UB47-10/1047"]),
        (362, 37_628, ["UB66-10/1064"]),
        (362, 37_626, ["UB66-10/1064"]),
    ],
)
def test_reducao_do_item_combina_com_o_redutor(ibs, cbs, esperadas) -> None:
    assert item_rtc(reduzida(ibs, cbs), codigo="200047") == esperadas


@pytest.mark.parametrize(
    ("efetiva", "aceita_"), [(301, True), (302, True), (300, False), (303, False)]
)
def test_empate_no_arredondamento_da_aliquota_efetiva(efetiva, aceita_) -> None:
    """0,05% x 0,603 = 0,03015%: a norma manda arredondar na quarta casa sem dizer o critério do empate."""
    g = grupo("5")
    g["gIBSUF"] = parcela("IBSUF", 500, efetiva, 30)
    assert item_rtc(g, ente="5") == ([] if aceita_ else ["UB28-10/1035"])


def test_valor_conferido_com_a_aliquota_efetiva_tambem_em_2026() -> None:
    g = livre(1000, 0, 9000)
    g["gCBS"]["vCBS_cents"] = 902
    g["gTribCompraGov"]["vTribCBS_cents"] = 902
    dia = date(2026, 12, 20)
    assert item_rtc(g, redutor=0, emissao=dia) == ["UB67-10/1069"]
    sem = copy.deepcopy(g)
    sem.pop("gTribCompraGov")
    for ente in ("gIBSUF", "gIBSMun", "gCBS"):
        sem[ente].pop("gRed")
    # A nota de 2026 sem compra governamental continua com a conferência que tinha.
    assert item_rtc(sem, compra=False, emissao=dia) == []


@pytest.mark.parametrize(
    ("diferenca", "aceito"), [(0, True), (4, True), (-4, True), (5, False), (-5, False)]
)
def test_soma_da_composicao_com_tolerancia_de_quatro_centavos(diferenca, aceito) -> None:
    g = grupo("4")
    g["gTribCompraGov"]["vTribCBS_cents"] += diferenca
    assert item_rtc(g) == ([] if aceito else ["UB82a-20/1142"])


@pytest.mark.parametrize("tag", ["vTribIBSUF_cents", "vTribIBSMun_cents", "vTribCBS_cents"])
def test_cada_parcela_da_composicao_entra_na_soma(tag) -> None:
    g = grupo("4")
    g["gTribCompraGov"][tag] += 5
    assert item_rtc(g) == ["UB82a-20/1142"]


def test_composicao_exigida_e_vedada() -> None:
    g = grupo("4")
    g.pop("gTribCompraGov")
    assert item_rtc(g) == ["UB82a-10/1141"]
    # O CST que não admite o gIBSCBS (410) não pede a composição: a recusa é a dele.
    assert item_rtc(g, codigo="410001") == ["UB13-20/1021"]
    assert item_rtc(None, codigo="410001") == []


# ------------------------------------------------------------------ NFC-e, capacidades e rota


def test_nfce_recusa_o_grupo_com_a_rejeicao_da_norma() -> None:
    construir, modelo = c.CENARIOS["nfce_pagamentos"]
    corpo = {
        **construir(),
        "gCompraGov": {"tpEnteGov": "2", "pRedutor_ppm": REDUTOR, "tpOperGov": "3"},
    }
    # Só a regra do grupo: o que falta nele não importa numa nota que não pode tê-lo.
    assert recusa(corpo, modelo) == ["BB01-10/1006"]


def test_capacidades_dizem_quem_aceita_o_grupo() -> None:
    def aceito(capacidades: dict, nome: str) -> bool:
        return any(nome in g for g in capacidades["grupos"])

    def motivos(capacidades: dict) -> dict[str, str]:
        return {i["capacidade"]: i["motivo"] for i in capacidades["indisponiveis"]}

    for nome, rejeicao in (("gCompraGov", "1006"), ("ICMSPrevistoPagtoAntecip", "1280")):
        assert aceito(CAPACIDADES, nome) and nome not in motivos(CAPACIDADES)
        assert not aceito(CAPACIDADES_NFCE, nome) and rejeicao in motivos(CAPACIDADES_NFCE)[nome]
    # Fora a compra governamental, os campos vedados na NFC-e e o DANFE (tpImp), os dois modelos dizem o mesmo.
    so_na_nfe = set(CAPACIDADES["grupos"]) - set(CAPACIDADES_NFCE["grupos"])
    assert so_na_nfe == {COMPRA_GOV_NFE, *COMPLEMENTOS_NFE}
    assert set(CAPACIDADES_NFCE["grupos"]) - set(CAPACIDADES["grupos"]) == {
        TP_IMP_NFCE,
        MUNICIPIO_NFCE,
    }
    assert set(motivos(CAPACIDADES)) - set(motivos(CAPACIDADES_NFCE)) == set(LIMITES_DA_NFE)
    assert set(motivos(CAPACIDADES_NFCE)) - set(motivos(CAPACIDADES)) == set(VEDADOS_NFCE)


async def test_pela_rota_a_nota_e_autorizada_e_a_nfce_recusada(cliente, tenant_pronto) -> None:
    cab = tenant_pronto["cabecalho"]
    modelos = (await cliente.get("/v2/capacidades", headers=cab)).json()["modelos"]
    grupos = {m["modelo"]: m["conteudo_fiscal"] for m in modelos if m["modelo"] in {"nfe", "nfce"}}
    assert CAPACIDADES.items() <= grupos["nfe"].items()
    assert CAPACIDADES_NFCE.items() <= grupos["nfce"].items()

    corpo = {**nota(), "referencia": uuid.uuid4().hex}
    resposta = await cliente.post("/v2/nfe/documentos", json=corpo, headers=cabecalho(cab, corpo))
    recusada = {
        **c.CENARIOS["nfce_pagamentos"][0](),
        "referencia": uuid.uuid4().hex,
        "gCompraGov": corpo["gCompraGov"],
    }
    erro = await cliente.post(
        "/v2/nfce/documentos", json=recusada, headers=cabecalho(cab, recusada)
    )
    assert erro.status_code == 422, erro.text
    assert erro.json()["codigo"] == "REGRA_LEIAUTE" and "1006" in erro.text
    assert resposta.status_code == 201, resposta.text
    baixado = await cliente.get(f"/v2/nfe/documentos/{corpo['referencia']}/xml", headers=cab)
    assert etree.fromstring(baixado.content).findtext(f".//{NS}gCompraGov/{NS}tpEnteGov") == "4"


async def test_pela_rota_a_compra_fora_do_art_473_sai_com_aviso(cliente, tenant_pronto) -> None:
    cab = tenant_pronto["cabecalho"]
    corpo = {
        **compra_livre("4", (500, 500, 104_000), "2027-01-15", ambiente="homologacao"),
        "referencia": uuid.uuid4().hex,
    }
    emitida = await cliente.post("/v2/nfe/documentos", json=corpo, headers=cabecalho(cab, corpo))
    assert emitida.status_code == 201, emitida.text
    avisos = emitida.json()["avisos"]
    assert [a["codigo"] for a in avisos].count("COMPRA_GOV_FORA_DO_ART_473") == 2
    repetida = await cliente.post("/v2/nfe/documentos", json=corpo, headers=cabecalho(cab, corpo))
    assert (repetida.status_code, repetida.json()["avisos"]) == (200, avisos)
