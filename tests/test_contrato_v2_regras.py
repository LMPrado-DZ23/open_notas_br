"""Recusas do pedido v2 por regra do MOC, do XSD, da aritmética e dos totais — uma linha por regra.

Cada caso parte de um cenário válido (`tests/nfe_conteudo_comum.py`), muda só o que a regra olha e confere
o código do catálogo e o número/identificador da regra no detalhe. Nada é corrigido pelo serviço.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from decimal import Decimal

import pytest
from app.contrato_v2.pedido import PedidoV2In, converter
from app.core.catalogo_erros import CodigoErro, ErroDeCliente

from tests import nfe_conteudo_comum as c

R = CodigoErro.REGRA_LEIAUTE
T = CodigoErro.TRIBUTO_INCONSISTENTE
TOT = CodigoErro.TOTAL_DIVERGENTE
CAP = CodigoErro.CAPACIDADE_INDISPONIVEL
INV = CodigoErro.PEDIDO_INVALIDO
DEST_CONTRIBUINTE = {"indIEDest": "1", "IE": "1098765432"}


def _recusa(corpo: dict, modelo: str) -> ErroDeCliente:
    with pytest.raises(ErroDeCliente) as exc:
        converter(PedidoV2In.model_validate(corpo), modelo_codigo=modelo)
    return exc.value


def _aceita(corpo: dict, modelo: str):
    return converter(PedidoV2In.model_validate(corpo), modelo_codigo=modelo)


def _i(corpo: dict) -> dict:
    return corpo["itens"][0]


def _set(**campos) -> Callable[[dict], None]:
    def mudar(corpo: dict) -> None:
        corpo.update(campos)

    return mudar


def _item(**campos) -> Callable[[dict], None]:
    def mudar(corpo: dict) -> None:
        _i(corpo).update(copy.deepcopy(campos))

    return mudar


def _icms(**campos) -> Callable[[dict], None]:
    def mudar(corpo: dict) -> None:
        _i(corpo)["ICMS"].update(campos)

    return mudar


def _varios(*mudancas: Callable[[dict], None]) -> Callable[[dict], None]:
    def mudar(corpo: dict) -> None:
        for mudanca in mudancas:
            mudanca(corpo)

    return mudar


def _dest(**campos) -> Callable[[dict], None]:
    def mudar(corpo: dict) -> None:
        corpo["destinatario"] = {**copy.deepcopy(c.DESTINATARIO), **campos}

    return mudar


def _sem_campos_dest(*campos: str) -> Callable[[dict], None]:
    def mudar(corpo: dict) -> None:
        for campo in campos:
            corpo["destinatario"].pop(campo)

    return mudar


def _pag(*det_pag: dict, **extra) -> Callable[[dict], None]:
    def mudar(corpo: dict) -> None:
        corpo["pag"] = {"detPag": list(det_pag), **extra}

    return mudar


def _transp(**campos) -> Callable[[dict], None]:
    def mudar(corpo: dict) -> None:
        corpo["transp"] = {"modFrete": "9", **campos}

    return mudar


def _sem(*campos: str) -> Callable[[dict], None]:
    def mudar(corpo: dict) -> None:
        for campo in campos:
            _i(corpo).pop(campo)

    return mudar


def _icms_novo(**campos) -> Callable[[dict], None]:
    def mudar(corpo: dict) -> None:
        _i(corpo)["ICMS"] = campos

    return mudar


DIFAL_PADRAO = {
    "vBCUFDest_cents": 100000,
    "pICMSUFDest_ppm": 180000,
    "pICMSInter_ppm": 120000,
    "pICMSInterPart_ppm": 1000000,
    "vICMSUFDest_cents": 6000,
    "vICMSUFRemet_cents": 0,
}
VEICULO = {"placa": "ABC1234", "UF": "GO"}
CARTAO = {"tpIntegra": "2"}
REF_OUTRA = c.chave(c.CNPJ_FORNECEDOR, 5)
REF_PROPRIA = c.chave(c.EMITENTE["cnpj"], 6)
CRT1 = _set(emitente={**c.EMITENTE, "crt": "1"})

NFCE = [
    ("865", _pag({"tPag": "01", "vPag_cents": 1})),
    ("706", _set(tpNF="0")),
    ("707", _set(idDest="2")),
    ("715", _set(finNFe="2")),
    ("716", _set(indFinal="0")),
    ("717", _set(indPres="3", indIntermed="0")),
    ("708", _set(NFref=[{"refNFe": REF_PROPRIA}])),
    (
        "787",
        _set(indPres="4", indIntermed="0", transp={"modFrete": "0", "transporta": {"xNome": "T"}}),
    ),
    (
        "788",
        _varios(
            _set(
                indPres="4", indIntermed="0", transp={"modFrete": "0", "transporta": {"xNome": "T"}}
            ),
            _set(destinatario={"documento": "11144477735", "nome": "Consumidor", "indIEDest": "9"}),
        ),
    ),
    ("789", _set(destinatario={"documento": "11144477735", "indIEDest": "1", "IE": "1098765432"})),
    ("753", _transp(modFrete="0")),
    ("756", _transp(veicTransp=VEICULO)),
    ("757", _transp(reboque=[VEICULO])),
    ("758", _transp(vagao="V1")),
    ("759", _transp(balsa="B1")),
    (
        "755",
        _transp(
            retTransp={
                "vServ_cents": 1,
                "vBCRet_cents": 1,
                "pICMSRet_ppm": 1,
                "vICMSRet_cents": 0,
                "CFOP": "5353",
                "cMunFG": "5208707",
            }
        ),
    ),
    ("857", _pag({"tPag": "14", "vPag_cents": 10000})),
    ("899", _pag({"tPag": "90", "vPag_cents": 0})),
    ("436", _pag({"tPag": "99", "xPag": "Vale", "vPag_cents": 10000})),
    ("391", _pag({"tPag": "04", "vPag_cents": 10000})),
    ("807", _item(ICMSUFDest=DIFAL_PADRAO)),
    ("742", _item(IPI={"cEnq": "999", "CST": "53"})),
    ("743", _item(II={"vBC_cents": 0, "vDespAdu_cents": 0, "vII_cents": 0, "vIOF_cents": 0})),
    ("746", _item(PISST={"vBC_cents": 0, "pPIS_ppm": 0, "vPIS_cents": 0})),
    ("749", _item(COFINSST={"vBC_cents": 0, "pCOFINS_ppm": 0, "vCOFINS_cents": 0})),
    ("390", _item(impostoDevol={"pDevol_ppm": 1000000, "IPI": {"vIPIDevol_cents": 0}})),
    ("741", _icms(CST="10", UFST="SP")),
    (
        "740",
        _icms_novo(
            orig="0",
            CST="41",
            vBCSTRet_cents=0,
            vICMSSTRet_cents=0,
            vBCSTDest_cents=0,
            vICMSSTDest_cents=0,
        ),
    ),
    ("766", _icms_novo(orig="0", CST="51")),
    (
        "381",
        _icms_novo(
            orig="0",
            CST="90",
            modBCST="4",
            pMVAST_ppm=1,
            vBCST_cents=0,
            pICMSST_ppm=0,
            vICMSST_cents=0,
        ),
    ),
    ("382", _item(CFOP="5405")),
    (
        "N12a-20",
        _varios(CRT1, _icms_novo(orig="0", CSOSN="101", pCredSN_ppm=0, vCredICMSSN_cents=0)),
    ),
    (
        "386",
        _varios(
            CRT1,
            _icms_novo(
                orig="0",
                CSOSN="900",
                modBCST="4",
                pMVAST_ppm=1,
                vBCST_cents=0,
                pICMSST_ppm=0,
                vICMSST_cents=0,
            ),
        ),
    ),
    ("N12-40/N12-50 (382)", _varios(CRT1, _icms_novo(orig="0", CSOSN="500"))),
]


@pytest.mark.parametrize(("regra", "mudar"), NFCE, ids=[r for r, _ in NFCE])
def test_regras_da_nfce(regra, mudar):
    corpo = c.nfce_pagamentos()
    mudar(corpo)
    erro = _recusa(corpo, "65")
    assert erro.codigo == R, erro.extras
    assert regra in str(erro.extras["detalhes"])


def test_nfce_cst_60_com_cfop_de_st_e_csosn_900_sao_aceitos():
    corpo = c.nfce_pagamentos()
    corpo["itens"][0].update(CFOP="5405", ICMS={"orig": "0", "CST": "60"})
    corpo["total"].update(vBC_cents=0, vICMS_cents=0)
    _aceita(corpo, "65")
    simples = c.nfce_pagamentos()
    CRT1(simples)
    simples["itens"][0]["ICMS"] = {"orig": "0", "CSOSN": "900"}
    simples["total"].update(vBC_cents=0, vICMS_cents=0)
    _aceita(simples, "65")


@pytest.mark.parametrize("transporta", [None, {"xNome": "Entregador"}], ids=["sem", "com"])
@pytest.mark.parametrize("ind_pres", ["1", "4", "5"])
def test_nfce_com_e_sem_transportador_e_aceita(ind_pres, transporta):
    """X03-10 (754) e X03-20 (786) foram desabilitadas pela NT 2023.004 v1.20, itens 2.3.2 e 4.3."""
    corpo = c.nfce_pagamentos()
    corpo.update(
        indPres=ind_pres,
        destinatario={**c.DESTINATARIO, "indIEDest": "9"},
        transp={"modFrete": "0" if ind_pres == "4" else "9"},
    )
    if ind_pres == "4":
        corpo["indIntermed"] = "0"
    if ind_pres == "5":
        corpo["cMunFGIBS"] = "5201108"
    if transporta is not None:
        corpo["transp"]["transporta"] = transporta
    _aceita(corpo, "65")


NFE = [
    ("719", _set(destinatario=None)),
    ("724", _sem_campos_dest("nome")),
    (
        "726",
        _sem_campos_dest(
            "logradouro", "numero", "bairro", "municipio", "codigo_municipio", "uf", "cep"
        ),
    ),
    ("794", _set(indPres="4", indIntermed="0")),
    ("864", _set(indPres="5")),
    (
        "868",
        _varios(
            _dest(uf="SP", codigo_municipio="3550308"),
            _set(idDest="2"),
            _item(CFOP="6102"),
            _transp(veicTransp=VEICULO),
        ),
    ),
    ("871", _set(finNFe="3")),
    ("deve usar tPag=90", _set(finNFe="4", NFref=[{"refNFe": REF_OUTRA}])),
    ("354", _item(impostoDevol={"pDevol_ppm": 1000000, "IPI": {"vIPIDevol_cents": 0}})),
    ("254", _set(finNFe="2")),
    (
        "255",
        _set(
            finNFe="2", NFref=[{"refNFe": REF_PROPRIA}, {"refNFe": c.chave(c.EMITENTE["cnpj"], 7)}]
        ),
    ),
    ("269", _set(finNFe="2", NFref=[{"refNFe": REF_OUTRA}])),
    (
        "321",
        _varios(
            _set(finNFe="4", pag={"detPag": [{"tPag": "90", "vPag_cents": 0}]}), _item(CFOP="5202")
        ),
    ),
    ("745", _item(PIS=None)),
    ("748", _item(COFINS=None)),
    ("518", _item(CFOP="1102")),
    ("519", _set(tpNF="0")),
    ("731", _item(CFOP="7101")),
    ("732", _item(CFOP="6102")),
    ("733", _varios(_dest(uf="SP", codigo_municipio="3550308"), _set(idDest="2"))),
    ("525", _varios(_set(idDest="3", destinatario=None), _item(CFOP="3102"))),
    ("772", _varios(_set(idDest="2"), _item(CFOP="6102"))),
    ("773", _varios(_dest(uf="SP", codigo_municipio="3550308"), _set(idDest="1", indFinal="0"))),
    ("720", _set(idDest="3")),
    ("721", _varios(_set(indFinal="0"), _dest(documento=None, idEstrangeiro="EXP1"))),
    ("695", _item(ICMSUFDest=DIFAL_PADRAO)),
    (
        "697",
        _varios(
            _dest(uf="SP", codigo_municipio="3550308"),
            _set(idDest="2"),
            _item(CFOP="6102", ICMSUFDest={**DIFAL_PADRAO, "pICMSInter_ppm": 40000}),
        ),
    ),
    (
        "876",
        _varios(
            _dest(uf="SP", codigo_municipio="3550308"),
            _set(idDest="2"),
            _item(CFOP="6102"),
            _icms(vFCP_cents=0, pFCP_ppm=10000),
        ),
    ),
    ("388", _item(IPI={"cEnq": "999", "CST": "52"})),
    ("434", _set(indPres="2")),
    ("435", _set(indIntermed="0")),
    ("438", _set(indPres="2", indIntermed="1")),
    ("547", _set(NFref=[{"refNFe": REF_OUTRA[:-1] + str((int(REF_OUTRA[-1]) + 1) % 10)}])),
    ("680", _set(NFref=[{"refNFe": REF_OUTRA}, {"refNFe": REF_OUTRA}])),
    ("542/543", _transp(transporta={"CNPJ": "11444777000100"})),
    ("559", _transp(transporta={"xNome": "Transp", "IE": "123456"})),
    ("925", _dest(documento=None, idEstrangeiro="EXP1", IE="123456")),
    (
        "331",
        _item(
            DI=[
                {
                    "nDI": "1",
                    "dDI": "2026-12-01",
                    "xLocDesemb": "Santos",
                    "UFDesemb": "SP",
                    "dDesemb": "2026-12-02",
                    "tpViaTransp": "1",
                    "tpIntermedio": "2",
                    "cExportador": "X",
                    "adi": [{"nSeqAdic": "1", "cFabricante": "F"}],
                }
            ]
        ),
    ),
    ("627", _icms_novo(orig="0", CST="40", vICMSDeson_cents=0, motDesICMS="9")),
    ("880", _icms(pFCP_ppm=0, vFCP_cents=0)),
    (
        "881",
        _icms_novo(
            orig="0",
            CST="30",
            modBCST="4",
            pMVAST_ppm=1,
            vBCST_cents=0,
            pICMSST_ppm=0,
            vICMSST_cents=0,
            vBCFCPST_cents=0,
            pFCPST_ppm=0,
            vFCPST_cents=0,
        ),
    ),
    (
        "932",
        _icms_novo(orig="0", CST="30", modBCST="4", vBCST_cents=0, pICMSST_ppm=0, vICMSST_cents=0),
    ),
    (
        "933",
        _icms_novo(
            orig="0",
            CST="30",
            modBCST="0",
            pMVAST_ppm=1,
            vBCST_cents=0,
            pICMSST_ppm=0,
            vICMSST_cents=0,
        ),
    ),
    (
        "904",
        _pag({"tPag": "01", "vPag_cents": 13500}, {"tPag": "90", "vPag_cents": 1}, vTroco_cents=1),
    ),
    ("963", _pag({"tPag": "01", "vPag_cents": 13500, "card": CARTAO})),
    ("392", _pag({"tPag": "03", "vPag_cents": 13500, "card": {"tpIntegra": "1"}})),
    (
        "437",
        _pag({"tPag": "03", "vPag_cents": 13500, "card": {**CARTAO, "CNPJ": "11444777000100"}}),
    ),
    (
        "796",
        _pag(
            {"tPag": "03", "vPag_cents": 13500, "card": {**CARTAO, "CNPJReceb": "11444777000100"}}
        ),
    ),
    ("961", _pag({"tPag": "01", "vPag_cents": 13500, "CNPJPag": "11444777000100", "UFPag": "GO"})),
    ("866", _pag({"tPag": "01", "vPag_cents": 13501})),
    ("869", _pag({"tPag": "01", "vPag_cents": 13600}, vTroco_cents=99)),
    ("não existe em nenhum grupo de IPI", _item(IPI={"cEnq": "999", "CST": "77"})),
    ("não existe em nenhum grupo de PIS", _item(PIS={"CST": "88"})),
    ("enumeração de finNFe", _set(finNFe="7")),
    ("informe só uma das alternativas", _set(NFref=[{"refNFe": REF_OUTRA, "refCTe": REF_OUTRA}])),
    ("dest/IE", _dest(IE="ISENTO", indIEDest="1")),
    ("transp/modFrete", _transp(modFrete="8")),
    ("pag/detPag/indPag", _pag({"indPag": "7", "tPag": "01", "vPag_cents": 13500})),
]


@pytest.mark.parametrize(("regra", "mudar"), NFE, ids=[r for r, _ in NFE])
def test_regras_da_nfe(regra, mudar):
    corpo = c.venda_interna()
    mudar(corpo)
    erro = _recusa(corpo, "55")
    assert erro.codigo == R, erro.extras
    assert regra in str(erro.extras["detalhes"])


def test_importacao_dispensada_de_di_ipi_e_ii_pelo_cfop():
    corpo = c.importacao()
    item = corpo["itens"][0]
    for campo in ("DI", "IPI", "II"):
        item.pop(campo)
    item["CFOP"] = "3201"
    detalhes = str(_recusa(corpo, "55").extras)
    assert "525" not in detalhes and "597" not in detalhes and "599" not in detalhes


def test_devolucao_por_cfop_dispensado_nao_exige_referencia():
    corpo = c.devolucao()
    corpo.pop("NFref")
    corpo["itens"][0]["CFOP"] = "5921"
    _aceita(corpo, "55")


def test_operacao_interestadual_do_proprio_cnpj_nao_cai_na_772():
    corpo = c.venda_interna()
    corpo["idDest"] = "2"
    # Retorno de depósito fechado do próprio emitente: a venda a não contribuinte pediria o ICMSUFDest (694).
    corpo["itens"][0]["CFOP"] = corpo["itens"][1]["CFOP"] = "6906"
    corpo["destinatario"]["documento"] = c.EMITENTE["cnpj"]
    _aceita(corpo, "55")


# ------------------------------------------------------------------ aritmética (ONB-013, item 3)

ARITMETICA = [
    (
        "ICMS/vFCP",
        "interestadual_difal",
        _varios(
            _set(idDest="1"),
            _dest(),
            _item(CFOP="5102", ICMSUFDest=None),
            _icms(pFCP_ppm=10000, vFCP_cents=1),
        ),
    ),
    (
        "ICMSUFDest/vFCPUFDest",
        "interestadual_difal",
        _item(
            ICMSUFDest={
                **DIFAL_PADRAO,
                "vBCFCPUFDest_cents": 100000,
                "pFCPUFDest_ppm": 20000,
                "vFCPUFDest_cents": 2001,
            }
        ),
    ),
    (
        "ICMS/vICMSOp",
        "venda_interna",
        _varios(
            _dest(**DEST_CONTRIBUINTE),
            _icms_novo(orig="0", CST="51", vBC_cents=10000, pICMS_ppm=170000, vICMSOp_cents=1701),
        ),
    ),
    (
        "ICMS/vICMSDif",
        "venda_interna",
        _varios(
            _dest(**DEST_CONTRIBUINTE),
            _icms_novo(orig="0", CST="51", vICMSOp_cents=1000, pDif_ppm=500000, vICMSDif_cents=499),
        ),
    ),
    (
        "353",
        "venda_interna",
        _varios(
            _dest(**DEST_CONTRIBUINTE),
            _icms_novo(orig="0", CST="51", vICMSOp_cents=1000, vICMSDif_cents=400, vICMS_cents=601),
        ),
    ),
    (
        "PIS/vPIS",
        "venda_interna",
        _item(
            PIS={"CST": "03", "qBCProd_dec": "2.0000", "vAliqProd_dec": "0.5000", "vPIS_cents": 101}
        ),
    ),
    (
        "COFINS/vCOFINS",
        "venda_interna",
        _item(COFINSST={"vBC_cents": 1000, "pCOFINS_ppm": 10000, "vCOFINS_cents": 11}),
    ),
    (
        "IPI/vIPI",
        "venda_interna",
        _item(
            IPI={
                "cEnq": "999",
                "CST": "50",
                "vBC_cents": 10000,
                "pIPI_ppm": 100000,
                "vIPI_cents": 1001,
            }
        ),
    ),
    (
        "IPI/vIPI",
        "venda_interna",
        _item(
            IPI={
                "cEnq": "999",
                "CST": "50",
                "qUnid_dec": "2.0000",
                "vUnid_dec": "1.5000",
                "vIPI_cents": 301,
            }
        ),
    ),
]


@pytest.mark.parametrize(
    ("tag", "cenario", "mudar"), ARITMETICA, ids=[a[0] + a[1] for a in ARITMETICA]
)
def test_aritmetica_recusa_e_diz_o_esperado(tag, cenario, mudar):
    corpo = getattr(c, cenario)()
    # Sem pagamento: as regras do `pag`, que olham o vNF, não entram na conta.
    corpo["pag"] = {"detPag": [{"tPag": "90", "vPag_cents": 0}]}
    mudar(corpo)
    erro = _recusa(corpo, "55")
    assert erro.codigo == T, erro.extras
    assert tag in str(erro.extras["detalhes"])


def _devolucao_com_ipi(vipi: int, *, por_unidade: bool = False) -> dict:
    """Devolução (finNFe 4) de 50,00 com IPI destacado: 50,00 x 10 % = 2,0000 x 2,5000 = 5,00."""
    corpo = c.devolucao()
    item = _i(corpo)
    item.pop("impostoDevol")
    conta = (
        {"qUnid_dec": "2.0000", "vUnid_dec": "2.5000"}
        if por_unidade
        else {"vBC_cents": 5000, "pIPI_ppm": 100000}
    )
    item["IPI"] = {"cEnq": "999", "CST": "99", **conta, "vIPI_cents": vipi}
    corpo["total"].pop("vIPIDevol_cents")
    corpo["total"].update(vIPI_cents=vipi, vNF_cents=5000 + vipi)
    return corpo


@pytest.mark.parametrize("por_unidade", [False, True], ids=["por-aliquota", "por-unidade"])
@pytest.mark.parametrize("diferenca", [-5, -1, 0, 1, 5])
def test_devolucao_aceita_ate_cinco_centavos_no_ipi_do_item(diferenca, por_unidade):
    pedido = _aceita(_devolucao_com_ipi(500 + diferenca, por_unidade=por_unidade), "55")
    trib = pedido.conteudo.det[0]["imposto"]["IPI"]["IPITrib"]
    assert trib["vIPI"] == Decimal(500 + diferenca) / 100  # o valor enviado, sem correção


@pytest.mark.parametrize("por_unidade", [False, True], ids=["por-aliquota", "por-unidade"])
@pytest.mark.parametrize("diferenca", [-6, 6])
def test_devolucao_recusa_ipi_do_item_acima_de_cinco_centavos(diferenca, por_unidade):
    erro = _recusa(_devolucao_com_ipi(500 + diferenca, por_unidade=por_unidade), "55")
    assert erro.codigo == T, erro.extras
    (detalhe,) = [d for d in erro.extras["detalhes"] if d.get("tag") == "IPI/vIPI"]
    assert (detalhe["esperado"], detalhe["recebido"]) == (500, 500 + diferenca)


@pytest.mark.parametrize("finalidade", ["1", "2", "3"])
def test_ipi_do_item_continua_exato_fora_da_devolucao(finalidade):
    corpo = _devolucao_com_ipi(501)
    corpo["finNFe"] = finalidade
    _i(corpo)["CFOP"] = "5102"  # o 5202, de devolução, só passa em nota de devolução (328)
    corpo["NFref"] = [
        {"refNFe": REF_PROPRIA}
    ]  # a complementar referencia nota do mesmo emitente (269)
    detalhes = _recusa(corpo, "55").extras["detalhes"]
    assert [d for d in detalhes if d.get("tag") == "IPI/vIPI" and d.get("esperado") == 500]


@pytest.mark.parametrize("campo", ["vIPI_cents", "vNF_cents"])
def test_devolucao_com_ipi_continua_conferindo_soma_e_total(campo):
    corpo = _devolucao_com_ipi(502)
    corpo["total"][campo] -= 1  # W12-10 (538) e W16-10 (610)
    erro = _recusa(corpo, "55")
    assert erro.codigo == TOT, erro.extras
    assert campo.removesuffix("_cents") in str(erro.extras["detalhes"])


#: Contas do item com 1 centavo de folga só na devolução (ADR-029): campo, grupos do item e totais que mudam com a diferença.
#: Base de R$ 50,00. No CST 51 o ICMS da operação é 9,00, com 50% diferidos.
def _pis_da_devolucao(d: int) -> tuple[dict, dict]:
    pis = {"CST": "01", "vBC_cents": 5000, "pPIS_ppm": 10000, "vPIS_cents": 50 + d}
    return {"PIS": pis}, {"vPIS_cents": 50 + d}


def _cofins_por_unidade(d: int) -> tuple[dict, dict]:
    cofins = {"CST": "03", "qBCProd_dec": "2.0000", "vAliqProd_dec": "1.5000"}
    return {"COFINS": {**cofins, "vCOFINS_cents": 300 + d}}, {"vCOFINS_cents": 300 + d}


def _icms_diferido(op: int, dif: int) -> tuple[dict, dict]:
    icms = {
        "orig": "0", "CST": "51", "modBC": "3", "vBC_cents": 5000, "pICMS_ppm": 180000, "vICMSOp_cents": op,
        "pDif_ppm": 500000, "vICMSDif_cents": dif, "vICMS_cents": op - dif,
    }  # fmt: skip
    return {"ICMS": icms}, {"vBC_cents": 5000, "vICMS_cents": op - dif}


CONTAS_DA_DEVOLUCAO = {
    "PIS/vPIS": _pis_da_devolucao,
    "COFINS/vCOFINS": _cofins_por_unidade,
    "ICMS/vICMSOp": lambda d: _icms_diferido(900 + d, 450),
    "ICMS/vICMSDif": lambda d: _icms_diferido(900, 450 + d),
}


def _devolucao_com_conta(campo: str, diferenca: int) -> dict:
    corpo = _devolucao_com_ipi(500)
    corpo["emitente"]["crt"] = "3"
    grupos, totais = CONTAS_DA_DEVOLUCAO[campo](diferenca)
    _i(corpo).update(copy.deepcopy(grupos))
    corpo["total"].update(totais)
    return corpo


@pytest.mark.parametrize("diferenca", [-1, 0, 1])
@pytest.mark.parametrize("campo", CONTAS_DA_DEVOLUCAO)
def test_devolucao_aceita_um_centavo_na_conta_do_item(campo, diferenca):
    _aceita(_devolucao_com_conta(campo, diferenca), "55")


@pytest.mark.parametrize("diferenca", [-2, 2])
@pytest.mark.parametrize("campo", CONTAS_DA_DEVOLUCAO)
def test_devolucao_recusa_dois_centavos_na_conta_do_item(campo, diferenca):
    erro = _recusa(_devolucao_com_conta(campo, diferenca), "55")
    assert erro.codigo == T, erro.extras
    assert campo in {d.get("tag") for d in erro.extras["detalhes"]}


@pytest.mark.parametrize("diferenca", [-1, 1])
@pytest.mark.parametrize("campo", CONTAS_DA_DEVOLUCAO)
def test_a_conta_do_item_continua_exata_na_venda(campo, diferenca):
    corpo = _devolucao_com_conta(campo, diferenca)
    corpo.pop("NFref")
    corpo["finNFe"] = "1"
    _i(corpo)["CFOP"] = "5102"
    detalhes = _recusa(corpo, "55").extras["detalhes"]
    assert campo in {d.get("tag") for d in detalhes}


def test_o_diferimento_da_devolucao_continua_fechando_no_centavo():
    """353: `vICMS` é a diferença dos outros dois, sem tolerância no MOC."""
    corpo = _devolucao_com_conta("ICMS/vICMSOp", 0)
    _i(corpo)["ICMS"]["vICMS_cents"] += 1
    corpo["total"]["vICMS_cents"] += 1
    detalhes = _recusa(corpo, "55").extras["detalhes"]
    assert [d["tag"] for d in detalhes] == ["ICMS/vICMS"]


@pytest.mark.parametrize(("diferenca", "aceita"), [(-2, False), (-1, True), (1, True), (2, False)])
def test_devolucao_aceita_um_centavo_no_fcp_do_difal(diferenca, aceita):
    """NA13 (793), com a nota (*4): a mesma nota de venda, agora como devolução de venda interestadual."""
    corpo = c.interestadual_difal()
    corpo.update(finNFe="4", tpNF="0", NFref=[{"refNFe": REF_PROPRIA}])
    corpo["pag"] = {"detPag": [{"tPag": "90", "vPag_cents": 0}]}
    _i(corpo)["CFOP"] = "2202"
    _i(corpo)["ICMSUFDest"]["vFCPUFDest_cents"] += diferenca
    corpo["total"]["vFCPUFDest_cents"] += diferenca
    if aceita:
        _aceita(corpo, "55")
    else:
        detalhes = _recusa(corpo, "55").extras["detalhes"]
        assert [d["tag"] for d in detalhes] == ["ICMSUFDest/vFCPUFDest"]


def test_issqn_confere_valor_e_totais_do_servico():
    corpo = c.venda_interna()
    servico = {
        "vBC_cents": 13000,
        "vAliq_ppm": 50000,
        "vISSQN_cents": 650,
        "cMunFG": "5208707",
        "cListServ": "14.01",
        "indISS": "1",
        "indIncentivo": "2",
    }
    corpo["itens"] = [c._item("S1", "5933", "1.0000", 13000, 13000, ISSQN=servico, **c.NT)]
    corpo["pag"]["detPag"][0]["vPag_cents"] = 13000
    corpo["total"] = {
        "vBC_cents": 0,
        "vICMS_cents": 0,
        "vProd_cents": 0,
        "vDesc_cents": 0,
        "vPIS_cents": 0,
        "vCOFINS_cents": 0,
        "vNF_cents": 13000,
        "ISSQNtot": {
            "vServ_cents": 13000,
            "vBC_cents": 13000,
            "vISS_cents": 650,
            "dCompet": "2026-12-10",
            "cRegTrib": "6",
        },
    }
    corpo["transp"] = {"modFrete": "9"}
    convertido = _aceita(corpo, "55")
    assert convertido.conteudo.total["ISSQNtot"]["vISS"] == Decimal("6.50")
    corpo["itens"][0]["ISSQN"]["vISSQN_cents"] = 651
    corpo["total"]["ISSQNtot"]["vISS_cents"] = 651
    assert _recusa(corpo, "55").codigo == T
    corpo["itens"][0]["ISSQN"]["vISSQN_cents"] = 650
    corpo["total"].pop("ISSQNtot")
    erro = _recusa(corpo, "55")
    assert erro.codigo == R and "ISSQNtot/dCompet" in str(erro.extras)


# ------------------------------------------------------------------ totais (ONB-013, item 2)


def test_total_aplicavel_nao_informado_diverge_sem_virar_zero():
    corpo = c.st_mva()
    corpo["total"].pop("vST_cents")
    erro = _recusa(corpo, "55")
    assert erro.codigo == TOT
    assert {"tag": "vST", "esperado": 680, "recebido": None} in erro.extras["detalhes"]


def test_total_informado_sem_item_correspondente_diverge():
    corpo = c.venda_interna()
    corpo["total"]["ISTot"] = {"vIS_cents": 3}
    corpo["total"]["vII_cents"] = 5
    detalhes = _recusa(corpo, "55").extras["detalhes"]
    assert {"tag": "ISTot/vIS", "esperado": None, "recebido": 3, "diferenca_cents": 3} in detalhes
    assert {"tag": "vII", "esperado": 0, "recebido": 5, "diferenca_cents": 5} in detalhes


def test_total_de_ibs_cbs_e_de_quantidade_monofasica():
    corpo = c.com_ibs_cbs()
    corpo["total"]["IBSCBSTot"]["gCBS"]["vCBS_cents"] = 91
    corpo["total"]["qBCMono_dec"] = "1.0000"
    detalhes = _recusa(corpo, "55").extras["detalhes"]
    assert {
        "tag": "IBSCBSTot/gCBS/vCBS",
        "esperado": 90,
        "recebido": 91,
        "diferenca_cents": 1,
    } in detalhes
    assert {"tag": "qBCMono", "esperado": None, "recebido": "1.0000"} in detalhes


# ------------------------------------------------------------------ capacidade e esquema


@pytest.mark.parametrize(
    ("mudar", "capacidade"),
    [
        (_set(exporta={"UFSaidaPais": "GO"}), "exporta"),
        (_item(veicProd={"tpOp": "1"}), "veicProd"),
        (_set(finNFe="5"), "finNFe=5"),
    ],
)
def test_grupo_nao_montado_e_capacidade_indisponivel_nomeada(mudar, capacidade):
    corpo = c.venda_interna()
    mudar(corpo)
    erro = _recusa(corpo, "55")
    assert erro.codigo == CAP
    assert erro.extras["detalhes"][0]["capacidade"] == capacidade


@pytest.mark.parametrize(
    "mono",
    [
        {"vTotIBSMonoItem_cents": "1"},
        {"vTotIBSMonoItem_cents": True},
        {"gIBSMonoAdRem": {"gMonoPadrao": {"qBCMono_dec": "abc"}}},
        {"gIBSMonoAdRem": {"gMonoPadrao": {"qBCMono_dec": "-1"}}},
        {"gIBSMonoAdRem": {"gMonoPadrao": {"qBCMono_dec": 1}}},
        {"vTotIBSMonoItem": 1},
    ],
)
def test_arvore_livre_com_tipo_errado_e_pedido_invalido(mono):
    corpo = c.com_ibs_cbs()
    corpo["itens"][0]["IBSCBS"]["gIBSCBSMono"] = mono
    assert _recusa(corpo, "55").codigo == INV


def test_arvore_livre_valida_vai_para_o_xml():
    corpo = c.monofasico()
    _aceita(corpo, "55")
    corpo["itens"][0]["IBSCBS"]["gIBSCBSMono"]["lista"] = [1]
    erro = _recusa(corpo, "55")
    # `lista` não existe no XSD: a árvore livre é conferida inteira contra o leiaute.
    assert erro.codigo == R
    assert [d["tag"] for d in erro.extras["detalhes"]] == ["imposto/IBSCBS/gIBSCBSMono/lista"]


def test_destinatario_com_documento_e_estrangeiro_ao_mesmo_tempo():
    corpo = c.venda_interna()
    corpo["destinatario"]["idEstrangeiro"] = "EXP1"
    assert _recusa(corpo, "55").codigo == INV


def test_campos_opcionais_do_item_e_do_documento_vao_para_o_xml():
    corpo = c.venda_interna()
    corpo.update(
        indPres="2",
        indIntermed="1",
        infIntermed={"CNPJ": c.CNPJ_FORNECEDOR, "idCadIntTran": "loja-1"},
    )
    corpo["transp"]["reboque"] = []
    item = corpo["itens"][0]
    item.update(
        CEST="0300100",
        xPed="PED-1",
        nItemPed="1",
        vTotTrib_cents=3000,
        infAdProd="lote 1",
        IPI={"cEnq": "301", "CST": "52"},
        DI=[
            {
                "nDI": "1",
                "dDI": "2026-12-01",
                "xLocDesemb": "Santos",
                "UFDesemb": "SP",
                "dDesemb": "2026-12-02",
                "tpViaTransp": "1",
                "tpIntermedio": "2",
                "CNPJ": c.CNPJ_FORNECEDOR,
                "cExportador": "X",
                "adi": [{"nSeqAdic": "1", "cFabricante": "F"}],
            }
        ],
    )
    corpo["total"]["vTotTrib_cents"] = 3000
    det = _aceita(corpo, "55").conteudo.det[0]
    assert det["prod"]["CEST"] == "0300100" and det["infAdProd"] == "lote 1"
    assert det["imposto"]["vTotTrib"] == Decimal("30.00")
    assert det["imposto"]["IPI"] == {"cEnq": "301", "IPINT": {"CST": "52"}}


@pytest.mark.parametrize("modelo", ["55", "65"])
def test_nota_so_com_ibs_cbs_e_recusada_sem_icms_nem_issqn(modelo):
    """B25-90 (1002), NT 2025.002-RTC v1.62. A regra fala da nota: basta um item com ICMS ou ISSQN."""
    corpo = c.nfce_pagamentos() if modelo == "65" else c.venda_interna()
    com_icms = copy.deepcopy(corpo["itens"][0])
    corpo["itens"] = corpo["itens"][:1]
    corpo["itens"][0].pop("ICMS")
    corpo["itens"][0]["IBSCBS"] = {"CST": "410", "cClassTrib": "410001"}
    corpo["total"].update(vBC_cents=0, vICMS_cents=0, IBSCBSTot={"vBCIBSCBS_cents": 0})

    def da_regra() -> list[dict]:
        detalhes = _recusa(corpo, modelo).extras["detalhes"]
        return [d for d in detalhes if "(1002)" in d.get("regra", "")]

    [detalhe] = da_regra()
    assert (detalhe["tag"], detalhe["esperado"]) == ("det/imposto", "ICMS ou ISSQN")
    # Os totais do pedido não acompanham o item novo: a recusa que resta é a deles.
    corpo["itens"].append(com_icms)
    assert da_regra() == []


@pytest.mark.parametrize("campo", ["refNFe", "refNFeSig", "refCTe"])
def test_chave_referenciada_so_aceita_digito_ascii(campo: str) -> None:
    """O padrão é `[0-9]{44}`: `\\d` do pydantic aceitava dígito de outro alfabeto (ex.: U+0661)."""
    from app.contrato_v2.grupos import NfRefIn
    from pydantic import ValidationError

    NfRefIn(**{campo: "5" * 44})
    with pytest.raises(ValidationError):
        NfRefIn(**{campo: "5" * 43 + chr(0x0661)})
