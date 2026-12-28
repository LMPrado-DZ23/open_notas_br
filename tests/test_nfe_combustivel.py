"""Grupo `comb` da NF-e e da NFC-e e a tributação monofásica de combustíveis, pela rota e regra a regra.

Fontes: NT 2023.001 v1.60 (p. 28 a 44), NT 2026.002 v1.11 (p. 13 a 15), NT 2025.002-RTC v1.62 (p. 37, 45, 46 e 66 a 76), MOC
7.0, Anexo I (p. 97 e 98) e a Tabela de Combustíveis Sujeitos à Tributação Monofásica do ICMS (05/12/2025).
"""

from __future__ import annotations

import copy
import uuid
from datetime import date
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace

import pytest
from app.contrato_v2 import regras_combustivel
from app.contrato_v2.avisos import avisos_do_pedido
from app.contrato_v2.numeracao import PedidoV2NumeradoIn, representacao_canonica
from app.contrato_v2.pedido import (
    CAPACIDADES,
    CAPACIDADES_NFCE,
    PedidoV2In,
    converter,
    hash_canonico,
)
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.danfe.a4 import extrair_danfe_a4
from app.danfe.nfce import extrair_cupom
from app.db.models.contrato_v2 import DocumentoV2
from pydantic import ValidationError
from pypdf import PdfReader
from scripts.gerar_integracao_v2 import ITEM_BOTIJAO
from sqlalchemy import func, select

from tests import nfe_conteudo_comum as c
from tests.test_nfe_campos_comuns import _com, _item
from tests.test_onb_102_103_nfe_conteudo import NS, _emitir, _erros, _recusa, _t, _tags, _xml

JANEIRO = "2027-01-04T10:00:00-03:00"
TEXTO_CST_61 = (
    "ICMS monofásico sobre combustíveis cobrado anteriormente conforme Convênio ICMS 199/2022;"
)
GASOLINA_C, GASOLINA_A, DIESEL_A, DIESEL_B, ETANOL = (
    "320102001",
    "320101001",
    "420105001",
    "820101034",
    "810101001",
)
LUBRIFICANTE = {"cProdANP": "620101004", "descANP": "OLEO LUBRIFICANTE", "UFCons": "GO"}


# ------------------------------------------------------------------ cenários


def _comb(corpo: dict, **campos) -> dict:
    """Muda o `comb` do primeiro item; `None` tira o campo."""
    grupo = {**corpo["itens"][0].get("comb", {}), **campos}
    corpo["itens"][0]["comb"] = {k: v for k, v in grupo.items() if v is not None}
    return corpo


def _icms(corpo: dict, **campos) -> dict:
    grupo = {**corpo["itens"][0]["ICMS"], **campos}
    corpo["itens"][0]["ICMS"] = {k: v for k, v in grupo.items() if v is not None}
    return corpo


def _regras(corpo: dict, modelo: str = "55") -> list[str]:
    """Código de rejeição entre parênteses de cada recusa."""
    return [d.get("regra", "").partition("(")[2].partition(")")[0] for d in _erros(corpo, modelo)]


def _avisos(corpo: dict) -> list[tuple[str, str]]:
    return [(a.codigo, a.tag) for a in avisos_do_pedido(PedidoV2In.model_validate(corpo))]


def em_2027(crt: str) -> dict:
    """O botijão em janeiro de 2027 com IBS e CBS cobrados antes (620006): IBS ad valorem e CBS por quantidade."""
    corpo = _com(c.botijao(crt), dhEmi=JANEIRO)
    corpo["itens"][0] |= {
        "IBSCBS": {
            "CST": "620",
            "cClassTrib": "620006",
            "gIBSCBSMono": {
                "gIBSMonoAdValorem": {"gMonoRet": {"vIBSMonoRet_cents": 11}},
                "gCBSMonoAdRem": {"gMonoRet": {"vCBSMonoRet_cents": 215}},
                "vTotIBSMonoItem_cents": 0,
                "vTotCBSMonoItem_cents": 0,
            },
        },
        "vItem_cents": 11000,
    }
    zerados = ("vIBSMono", "vCBSMono", "vIBSMonoReten", "vCBSMonoReten")
    corpo["total"] |= {
        "IBSCBSTot": {
            "vBCIBSCBS_cents": 0,
            "gMono": {
                **{f"{campo}_cents": 0 for campo in zerados},
                "vIBSMonoRet_cents": 11,
                "vCBSMonoRet_cents": 215,
            },
        },
        "vNFTot_cents": 11000,
    }
    return corpo


def lubrificante(cfop: str) -> dict:
    """Óleo lubrificante com ICMS-ST cobrado antes (CST 60): fora da tabela do ICMS monofásico."""
    corpo = c.nfce_pagamentos()
    corpo["total"] |= {"vBC_cents": 0, "vICMS_cents": 0}
    return _item(
        corpo,
        CFOP=cfop,
        NCM="27101932",
        CEST="0600700",
        ICMS={"orig": "0", "CST": "60"},
        comb=dict(LUBRIFICANTE),
    )


def do_distribuidor(
    produto: str = GASOLINA_C, cst: str = "02", *, aliquota: str = "1.5700", valor: int = 15700
) -> dict:
    """NF-e de 100 litros a revendedor, por R$ 500,00, com pBio e origComb: 100 x 1,57 = 157,00."""
    icms = {
        "orig": "0",
        "CST": cst,
        "qBCMono_dec": "100.0000",
        "adRemICMS_dec": aliquota,
        "vICMSMono_cents": valor,
    }
    corpo = c.botijao_ao_revendedor()
    corpo["itens"] = [
        c._item(
            "CB",
            "5655",
            "100.0000",
            500,
            50000,
            uCom="L",
            NCM="27101259",
            ICMS=icms,
            PIS={"CST": "04"},
            COFINS={"CST": "04"},
            comb={
                "cProdANP": produto,
                "descANP": "COMBUSTIVEL",
                "UFCons": "GO",
                "pBio_ppm": 300_000,
                "origComb": [{"indImport": "0", "cUFOrig": "35", "pOrig_ppm": 1_000_000}],
            },
        )
    ]
    total = corpo["total"]
    del total["qBCMonoRet_dec"], total["vICMSMonoRet_cents"]
    total |= {
        "qBCMono_dec": "100.00",
        "vICMSMono_cents": valor,
        "vProd_cents": 50000,
        "vNF_cents": 50000,
    }
    corpo["pag"] = {"detPag": [{"tPag": "15", "vPag_cents": 50000}]}
    return corpo


def com_retencao(produto: str, aliquota: str, valor: int, retido: int) -> dict:
    """CST 15: 100 litros próprios e 50 sujeitos à retenção."""
    corpo = _icms(
        do_distribuidor(produto, "15", aliquota=aliquota, valor=valor),
        qBCMonoReten_dec="50.0000",
        adRemICMSReten_dec=aliquota,
        vICMSMonoReten_cents=retido,
    )
    corpo["total"] |= {
        "qBCMonoReten_dec": "50.00",
        "vICMSMonoReten_cents": retido,
        "vNF_cents": 50000 + retido,
    }
    corpo["pag"]["detPag"][0]["vPag_cents"] = 50000 + retido
    return corpo


# ------------------------------------------------------------------ pela rota


@pytest.mark.parametrize("crt", ["1", "3"])
async def test_botijao_na_nfce(cliente, tenant_pronto, crt):
    nota = await _xml(cliente, tenant_pronto, c.botijao(crt), "nfce")
    assert _tags(nota, "det/prod/comb") == ["cProdANP", "descANP", "pGLP", "UFCons"]
    assert (_t(nota, "det/prod/comb/cProdANP"), _t(nota, "det/prod/comb/pGLP")) == (
        "210203001",
        "100.0000",
    )
    assert [_t(nota, f"det/prod/{t}") for t in ("uCom", "qCom", "uTrib", "qTrib", "vUnTrib")] == [
        "UN", "1.0000", "KG", "13.0000", "8.4615384615",
    ]  # fmt: skip
    assert [n.text for n in nota.find(f"{NS}det/{NS}imposto/{NS}ICMS/{NS}ICMS61")] == [
        "0", "61", "13.0000", "1.4700", "19.11",
    ]  # fmt: skip
    assert _t(nota, "total/ICMSTot/qBCMonoRet") == "13"
    assert _t(nota, "total/ICMSTot/vICMSMonoRet") == "19.11"
    assert _t(nota, "total/ICMSTot/vNF") == "110.00"


async def test_botijao_ao_revendedor_na_nfe(cliente, tenant_pronto):
    nota = await _xml(cliente, tenant_pronto, c.botijao_ao_revendedor(), "nfe")
    assert _tags(nota, "det/prod/comb") == [
        "cProdANP", "descANP", "pGLP", "pGNn", "pGNi", "vPart", "UFCons", "origComb", "origComb", "origComb",
    ]  # fmt: skip
    origens = nota.findall(f"{NS}det/{NS}prod/{NS}comb/{NS}origComb")
    assert [[campo.text for campo in o] for o in origens] == [
        ["0", "33", "60.0000"],
        ["0", "35", "40.0000"],
        ["1", "35", "100.0000"],
    ]
    assert _t(nota, "det/prod/comb/vPart") == "2.15"


async def test_gasolina_na_bomba_com_todos_os_campos(cliente, tenant_pronto):
    corpo = _comb(
        _item(c.botijao("3"), uCom="L", uTrib="L", CFOP="5656"),
        cProdANP=GASOLINA_C,
        pGLP_ppm=None,
        CODIF="123456789",
        qTemp_dec="12.5",
        CIDE={"qBCProd_dec": "13", "vAliqProd_dec": "0.1", "vCIDE_cents": 130},
        encerrante={
            "nBico": "4",
            "nBomba": "2",
            "nTanque": "1",
            "vEncIni_dec": "1000",
            "vEncFin_dec": "1013.5",
        },
        pBio_ppm=300_000,
        origComb=[{"indImport": "0", "cUFOrig": "52", "pOrig_ppm": 1_000_000}],
    )
    corpo["itens"][0]["ICMS"] |= {"adRemICMSRet_dec": "1.57", "vICMSMonoRet_cents": 2041}
    corpo["total"]["vICMSMonoRet_cents"] = 2041
    nota = await _xml(cliente, tenant_pronto, corpo, "nfce")
    assert _tags(nota, "det/prod/comb") == [
        "cProdANP", "descANP", "CODIF", "qTemp", "UFCons", "CIDE", "encerrante", "pBio", "origComb",
    ]  # fmt: skip
    grupo = nota.find(f"{NS}det/{NS}prod/{NS}comb")
    assert [n.text for n in grupo.find(f"{NS}CIDE")] == ["13", "0.1000", "1.30"]
    assert [n.text for n in grupo.find(f"{NS}encerrante")] == [
        "4",
        "2",
        "1",
        "1000",
        "1013.500",
    ]
    assert (_t(nota, "det/prod/comb/qTemp"), _t(nota, "det/prod/comb/pBio")) == (
        "12.5000",
        "30.0000",
    )


async def test_lubrificante_com_cfop_5656_e_5405(cliente, tenant_pronto):
    for cfop in ("5656", "5405"):
        nota = await _xml(cliente, tenant_pronto, lubrificante(cfop), "nfce")
        assert (_t(nota, "det/prod/CFOP"), _t(nota, "det/prod/comb/cProdANP")) == (
            cfop,
            "620101004",
        )
        assert _tags(nota, "det/imposto/ICMS") == ["ICMS60"]


@pytest.mark.parametrize(
    ("mudanca", "tag", "regra"),
    [
        (lambda b: b["itens"][0].pop("comb"), "ICMS/CST", "N12-100 (959)"),
        (lambda b: _comb(b, pGLP_ppm=999_999), "comb/pGLP", "LA03c-20 (855)"),
    ],
    ids=["CST 61 sem comb", "percentuais abaixo de 100"],
)
async def test_recusa_do_botijao_pela_rota(cliente, tenant_pronto, mudanca, tag, regra):
    corpo = c.botijao()
    mudanca(corpo)
    erro = await _recusa(cliente, tenant_pronto, corpo, "nfce")
    assert erro["codigo"] == "REGRA_LEIAUTE"
    [detalhe] = erro["detalhes"]
    assert (detalhe["item"], detalhe["tag"]) == (1, tag)
    assert regra in detalhe["regra"]


async def test_codigo_da_anp_inexistente_pela_rota(cliente, tenant_pronto):
    corpo = _comb(lubrificante("5405"), cProdANP="999999999")
    erro = await _recusa(cliente, tenant_pronto, corpo, "nfce")
    [detalhe] = erro["detalhes"]
    assert detalhe["tag"] == "comb/cProdANP"
    assert "LA02-10 (761)" in detalhe["regra"]


async def test_botijao_em_simulacao(cliente, tenant_pronto):
    corpo = _com(c.botijao(), ambiente="simulacao")
    nota = await _xml(cliente, tenant_pronto, corpo, "nfce")
    assert _t(nota, "det/prod/comb/cProdANP") == "210203001"
    corpo["itens"][0].pop("comb")
    assert (await _recusa(cliente, tenant_pronto, corpo, "nfce"))["codigo"] == "REGRA_LEIAUTE"


async def test_botijao_com_ibs_e_cbs_em_dezembro_de_2026(cliente, tenant_pronto):
    corpo = _com(em_2027("3"), dhEmi="2026-12-31T23:59:59-03:00")
    nota = await _xml(cliente, tenant_pronto, corpo, "nfce")
    assert _t(nota, "det/imposto/IBSCBS/cClassTrib") == "620006"


@pytest.mark.parametrize("crt", ["1", "3"])
async def test_botijao_em_janeiro_de_2027(cliente, tenant_pronto, crt):
    nota = await _xml(cliente, tenant_pronto, em_2027(crt), "nfce")
    mono = "det/imposto/IBSCBS/gIBSCBSMono"
    assert _t(nota, f"{mono}/gIBSMonoAdValorem/gMonoRet/vIBSMonoRet") == "0.11"
    assert _t(nota, f"{mono}/gCBSMonoAdRem/gMonoRet/vCBSMonoRet") == "2.15"
    assert _t(nota, "total/IBSCBSTot/gMono/vCBSMonoRet") == "2.15"
    assert _t(nota, "total/vNFTot") == "110.00"


async def test_botijao_sem_ibs_e_cbs_em_janeiro_de_2027(cliente, tenant_pronto):
    """UB12-10, exceção 2: o produto da tabela do ICMS monofásico não precisa do grupo IBSCBS."""
    nota = await _xml(cliente, tenant_pronto, _com(c.botijao("3"), dhEmi=JANEIRO), "nfce")
    assert _tags(nota, "det/imposto/IBSCBS") == []


async def test_repetir_o_pedido_devolve_a_mesma_nota_e_os_mesmos_avisos(
    cliente, tenant_pronto, sessao_db
):
    corpo = _icms(c.botijao(), adRemICMSRet_dec="1.3900", vICMSMonoRet_cents=1807)
    corpo["total"]["vICMSMonoRet_cents"] = 1807
    corpo["referencia"] = uuid.uuid4().hex
    primeira = await _emitir(cliente, tenant_pronto, corpo, "nfce")
    repetida = await _emitir(cliente, tenant_pronto, corpo, "nfce")
    assert (primeira.status_code, repetida.status_code) == (201, 200)
    assert repetida.json()["chave"] == primeira.json()["chave"]
    [aviso] = primeira.json()["avisos"]
    assert aviso["codigo"] == "ALIQUOTA_MONOFASICA_DIFERENTE"
    assert repetida.json()["avisos"] == [aviso]
    gravadas = select(func.count()).where(DocumentoV2.referencia == corpo["referencia"])
    assert await sessao_db.scalar(gravadas) == 1

    outro = _comb(copy.deepcopy(corpo), descANP="GAS LIQUEFEITO")
    assert (await _emitir(cliente, tenant_pronto, outro, "nfce")).status_code == 409


async def test_impresso_traz_o_texto_do_cst_61(cliente, tenant_pronto):
    """NT 2023.001 v1.60, item 6 (p. 44)."""
    for modelo, corpo in (("nfce", c.botijao()), ("nfe", c.botijao_ao_revendedor())):
        corpo["infCpl"] = "Obrigado"
        corpo["referencia"] = uuid.uuid4().hex
        assert (await _emitir(cliente, tenant_pronto, corpo, modelo)).status_code == 201
        base = f"/v2/{modelo}/documentos/{corpo['referencia']}"
        pdf = await cliente.get(f"{base}/pdf", headers=tenant_pronto["cabecalho"])
        texto = " ".join(
            " ".join(p.extract_text() for p in PdfReader(BytesIO(pdf.content)).pages).split()
        )
        assert f"Obrigado {TEXTO_CST_61}" in texto


def test_impresso_de_outro_cst_nao_traz_o_texto():
    assert (
        "monofásico"
        not in extrair_danfe_a4(c.gerar(c.venda_interna(), "55")).informacoes_adicionais
    )
    assert extrair_cupom(c.gerar(c.nfce_pagamentos(), "65")).informacoes_adicionais == ""
    assert extrair_cupom(c.gerar(c.botijao(), "65")).informacoes_adicionais == TEXTO_CST_61


# ------------------------------------------------------------------ contrato


def test_comb_ausente_ou_nulo_nao_entra_no_hash():
    def resumo(corpo: dict) -> str:
        pedido = PedidoV2NumeradoIn.model_validate(corpo)
        return hash_canonico(representacao_canonica(pedido.model_dump(mode="json")))

    antigo, nulo = c.venda_interna(), _item(c.venda_interna(), comb=None)
    assert resumo(antigo) == resumo(nulo)
    assert resumo(c.botijao()) != resumo(_comb(c.botijao(), descANP="OUTRO"))


def test_comb_saiu_dos_grupos_indisponiveis():
    for capacidades in (CAPACIDADES, CAPACIDADES_NFCE):
        assert "comb" not in {i["capacidade"] for i in capacidades["indisponiveis"]}
        assert any(grupo.startswith("comb ") for grupo in capacidades["grupos"])


@pytest.mark.parametrize(
    "campos",
    [
        {"cProdANP": "21020300"},
        {"cProdANP": "21020300\u0661"},
        {"descANP": "G"},
        {"pGLP_ppm": 1_000_001},
        {"pGLP_ppm": "1000000"},
        {"pBio_ppm": 0},
        {"UFCons": "go"},
        {"outro": "1"},
        {"origComb": [{"indImport": "2", "cUFOrig": "52", "pOrig_ppm": 1}]},
        {"origComb": [{"indImport": "0", "cUFOrig": "52", "pOrig_ppm": 0}]},
        {"origComb": [{"indImport": "0", "cUFOrig": "52", "pOrig_ppm": 1}] * 31},
        {"encerrante": {"nBico": "1", "nTanque": "1", "vEncIni_dec": "1.0001", "vEncFin_dec": "2"}},
    ],
)
def test_esquema_recusa(campos):
    with pytest.raises(ValidationError):
        PedidoV2In.model_validate(_comb(c.botijao(), **campos))


# ------------------------------------------------------------------ produto e unidade


def test_codigo_da_anp_tem_de_existir():
    assert _regras(_comb(lubrificante("5405"), cProdANP="999999999"), "65") == ["761"]


def test_unidade_tributavel_e_a_da_tabela():
    """I13-20 (854): maiúscula e minúscula não contam; a exportação e as operações vinculadas ficam fora."""
    for modelo, corpo in (("65", c.botijao()), ("55", c.botijao_ao_revendedor())):
        for unidade, regras in (("kg", []), ("UN", ["854"])):
            assert _regras(_item(corpo, uTrib=unidade), modelo) == regras
    vinculada = _item(c.botijao_ao_revendedor(), uTrib="UN", CFOP="5502")
    assert "854" not in _regras(vinculada)
    exportacao = _com(_item(c.botijao_ao_revendedor(), uTrib="UN", CFOP="7667"), idDest="3")
    assert "854" not in _regras(exportacao)
    assert "854" in _regras(_com(exportacao, tpNF="0"))
    # Fora da tabela do ICMS monofásico, qualquer unidade serve.
    assert _regras(_item(lubrificante("5405"), uCom="CX"), "65") == []


def test_percentuais_do_glp():
    assert _regras(_comb(c.botijao(), pGLP_ppm=None), "65") == ["855"]
    assert _regras(_comb(c.botijao(), pGNn_ppm=1), "65") == ["855"]
    assert _regras(_comb(c.botijao(), pGLP_ppm=999_999, pGNi_ppm=1), "65") == []
    # O propano (210203003) não leva os percentuais, nem zerados.
    assert _regras(_comb(c.botijao(), cProdANP="210203003"), "65") == ["461"]
    assert _regras(_comb(c.botijao(), cProdANP="210203003", pGLP_ppm=0), "65") == ["461"]
    assert _regras(_comb(c.botijao(), cProdANP="210203003", pGLP_ppm=None), "65") == []


def test_encerrante():
    leitura = {"nBico": "1", "nTanque": "1", "vEncIni_dec": "10", "vEncFin_dec": "10.001"}

    def nota(cfop: str, **campos) -> dict:
        corpo = _comb(c.botijao_ao_revendedor(), encerrante=leitura | campos)
        return _item(corpo, CFOP=cfop)

    for cfop in ("5656", "5667"):
        assert "379" not in _regras(nota(cfop))
    assert _regras(nota("5655")) == ["379"]
    assert _regras(nota("5656", vEncFin_dec="10")) == ["380"]
    assert _regras(nota("5656", vEncFin_dec="9")) == ["380"]
    # A 379 é só do modelo 55.
    varejo = _item(_comb(lubrificante("5405"), encerrante=leitura))
    assert _regras(varejo, "65") == []


# ------------------------------------------------------------------ mistura e origem


def test_distribuidor_aceito():
    assert _erros(do_distribuidor()) == []
    assert _avisos(do_distribuidor()) == []


@pytest.mark.parametrize("produto", [GASOLINA_C, GASOLINA_A, "320201001"])
def test_mistura_so_onde_a_tabela_preve(produto):
    """907 e 908: gasolina A e C têm a coluna pBio; a de aviação, não."""
    preve = produto != "320201001"
    com, sem = do_distribuidor(produto), _comb(do_distribuidor(produto), pBio_ppm=None)
    assert ("907" in _regras(com), "908" in _regras(sem)) == (not preve, preve)
    assert "907" in _regras(_comb(lubrificante("5405"), pBio_ppm=1), "65")


def test_origem_so_onde_a_tabela_preve():
    """747 e 909: a gasolina A pode levar a origem, mas não é obrigada; fora da tabela, é proibida."""
    assert _regras(_comb(do_distribuidor(), origComb=None)) == ["909"]
    assert _regras(_comb(do_distribuidor(GASOLINA_A), origComb=None)) == []
    origem = [{"indImport": "0", "cUFOrig": "52", "pOrig_ppm": 1_000_000}]
    assert _regras(_comb(lubrificante("5405"), origComb=origem), "65") == ["747"]


@pytest.mark.parametrize("campo", ["pGNn_ppm", "pGNi_ppm"])
def test_glp_com_gas_natural_exige_a_origem(campo):
    sem_gas = {"pGLP_ppm": 1_000_000, "pGNn_ppm": 0, "pGNi_ppm": None, "origComb": None}
    assert _regras(_comb(c.botijao_ao_revendedor(), **sem_gas)) == []
    com_gas = sem_gas | {"pGLP_ppm": 999_999, campo: 1}
    assert _regras(_comb(c.botijao_ao_revendedor(), **com_gas)) == ["909"]


@pytest.mark.parametrize(
    "dispensa",
    [
        {"finNFe": "2"},
        {"finNFe": "4"},
        {"indFinal": "1"},
        {"CFOP": "5922"},
        {"CFOP": "6922"},
        {"tpImp": "6"},
    ],
    ids=str,
)
def test_dispensa_da_mistura_e_da_origem(dispensa):
    corpo = _comb(do_distribuidor(), pBio_ppm=None, origComb=None)
    assert _regras(corpo) == ["908", "909"]
    destino = corpo["itens"][0] if "CFOP" in dispensa else corpo
    destino.update(dispensa)
    assert not {"908", "909"} & set(_regras(corpo))


@pytest.mark.parametrize(
    ("produto", "origens", "aceito"),
    [
        (GASOLINA_C, [("0", 999_000)], True),
        (GASOLINA_C, [("0", 998_999)], False),
        (GASOLINA_C, [("0", 600_000), ("1", 401_000)], True),
        (GASOLINA_C, [("0", 600_000), ("1", 401_001)], False),
        ("210203001", [("0", 999_000), ("1", 1_000_000)], True),
        ("210203001", [("0", 1_000_000)], True),
        ("210203001", [("1", 998_999)], False),
        ("210203001", [("0", 600_000), ("1", 400_000)], False),
        ("210203005", [("0", 1_000_000), ("1", 1_000_000)], True),
        ("210203005", [("0", 1_000_000), ("1", 500_000)], False),
    ],
)
def test_soma_das_origens(produto, origens, aceito):
    """958: 100% no total; no GLP, no propano e no butano, 100% em cada `indImport`. Folga de 0,1."""
    corpo = do_distribuidor() if produto == GASOLINA_C else c.botijao_ao_revendedor()
    if produto == "210203005":
        _comb(corpo, cProdANP=produto, pGLP_ppm=None, pGNn_ppm=None, pGNi_ppm=None)
    _comb(
        corpo,
        origComb=[{"indImport": i, "cUFOrig": "35", "pOrig_ppm": p} for i, p in origens],
    )
    recusas = _regras(corpo)
    assert set(recusas) == (set() if aceito else {"958"})


# ------------------------------------------------------------------ CST do ICMS


@pytest.mark.parametrize("cst", ["02", "15", "53", "61"])
def test_cst_monofasico_pede_produto_da_tabela(cst):
    corpo = _icms(_comb(do_distribuidor(), cProdANP="620101004"), CST=cst)
    assert "959" in _regras(corpo)
    corpo["itens"][0].pop("comb")
    assert "959" in _regras(corpo)


def test_a_tabela_e_a_da_data_da_emissao():
    """O GLP entrou no ICMS monofásico em 01/05/2023."""
    corpo = c.botijao()
    assert _regras(_com(corpo, dhEmi="2023-04-30T23:59:59-03:00"), "65") == ["959"]
    assert _regras(_com(corpo, dhEmi="2023-05-01T00:00:00-03:00"), "65") == []


@pytest.mark.parametrize("cst", ["40", "41", "50", "90"])
def test_produto_da_tabela_aceita_estes_cst(cst):
    corpo = _item(c.botijao_ao_revendedor(), ICMS={"orig": "0", "CST": cst})
    assert "960" not in _regras(corpo)


@pytest.mark.parametrize(
    ("crt", "icms"),
    [("3", {"CST": "00"}), ("3", {"CST": "60"}), ("1", {"CSOSN": "500"}), ("1", {"CSOSN": "102"})],
)
def test_produto_da_tabela_recusa_os_outros(crt, icms):
    corpo = _item(c.botijao(crt), ICMS={"orig": "0", **icms})
    [detalhe] = [d for d in _erros(corpo, "65") if "N12-110 (960)" in d.get("regra", "")]
    assert detalhe["recebido"] == next(iter(icms.values()))


def test_produto_da_tabela_sem_icms():
    corpo = c.botijao()
    del corpo["itens"][0]["ICMS"]
    [detalhe] = [d for d in _erros(corpo, "65") if "N12-110 (960)" in d.get("regra", "")]
    assert detalhe["recebido"] is None


def test_compra_governamental_dispensa_o_cst():
    """N12-110: o recebimento do pagamento (tpOperGov 2) e o ICMSPrevistoPagtoAntecip ficam fora."""
    corpo = c.botijao_ao_revendedor()
    corpo["itens"][0]["ICMS"] = {"orig": "0", "CST": "00"}
    compra = {"tpEnteGov": "2", "pRedutor_ppm": 0, "tpOperGov": "1"}
    assert "960" in _regras(_com(corpo, gCompraGov=compra))
    assert "960" not in _regras(_com(corpo, gCompraGov=compra | {"tpOperGov": "2"}))
    del corpo["itens"][0]["ICMS"]
    corpo["itens"][0]["ICMSPrevistoPagtoAntecip"] = {"vICMSPrevisto_cents": 0}
    assert "960" not in _regras(_com(corpo, gCompraGov=compra | {"tpOperGov": "4"}))


@pytest.mark.parametrize(
    ("cst", "campo", "regra"),
    [
        ("02", "qBCMono", "767"),
        ("15", "qBCMono", "767"),
        ("53", "qBCMono", "767"),
        ("15", "qBCMonoReten", "768"),
        ("61", "qBCMonoRet", "769"),
    ],
)
def test_quantidade_tributada_e_exigida(cst, campo, regra):
    corpo = _icms(do_distribuidor(), CST=cst)
    assert (regra in _regras(corpo)) == (campo != "qBCMono")
    faltando = _icms(corpo, qBCMono_dec=None)
    assert regra in _regras(faltando)
    assert regra not in _regras(_icms(faltando, **{f"{campo}_dec": "1.0000"}))


# ------------------------------------------------------------------ contas do ICMS


def _inconsistentes(corpo: dict) -> list[tuple[str, int]]:
    return [
        (d["tag"], d["esperado"]) for d in _erros(corpo) if "esperado" in d and "ICMS/v" in d["tag"]
    ]


@pytest.mark.parametrize(("valor", "aceito"), [(15700, True), (15701, True), (15699, True), (15702, False), (15698, False)])  # fmt: skip
def test_icms_proprio_e_quantidade_vezes_aliquota(valor, aceito):
    """N39-10 (962), com um centavo de tolerância."""
    assert _inconsistentes(do_distribuidor(valor=valor)) == (
        [] if aceito else [("ICMS/vICMSMono", 15700)]
    )


@pytest.mark.parametrize(
    ("produto", "aliquota", "proprio", "certo"),
    [
        (GASOLINA_C, "1.5700", 15700, 7850),  # 50 x 1,57 = 78,50
        (DIESEL_A, "1.1700", 11700, 1950),  # 50 x 1,17 x 0,3333 = 19,498
        (DIESEL_B, "1.1700", 11700, 1950),
    ],
)
def test_icms_retido_por_quem_vende(produto, aliquota, proprio, certo):
    """N41-10 e N41-20 (964): no óleo diesel, só 0,3333 da conta."""
    for retido in (certo - 1, certo, certo + 1):
        assert _erros(com_retencao(produto, aliquota, proprio, retido)) == []
    for retido in (certo - 2, certo + 2):
        errado = com_retencao(produto, aliquota, proprio, retido)
        assert _inconsistentes(errado) == [("ICMS/vICMSMonoReten", certo)]


def test_contas_do_icms_so_na_nota_normal_e_no_cst_02_e_15():
    nota = [{"refNFe": c.chave(c.EMITENTE["cnpj"], 6)}]
    complementar = _com(do_distribuidor(valor=1), finNFe="2", NFref=nota)
    assert _erros(complementar) == []
    assert _inconsistentes(_icms(do_distribuidor(valor=1), CST="53")) == []


def test_conta_errada_e_tributo_inconsistente():
    with pytest.raises(ErroDeCliente) as erro:
        converter(PedidoV2In.model_validate(do_distribuidor(valor=1)), modelo_codigo="55")
    assert erro.value.codigo is CodigoErro.TRIBUTO_INCONSISTENTE
    [detalhe] = erro.value.extras["detalhes"]
    assert detalhe["regra"] == "NT 2023.001 v1.60, N39-10 (962)"


# ------------------------------------------------------------------ IBS e CBS


@pytest.mark.parametrize("classe", ["410013", "620001", "620006"])
def test_classe_de_combustivel_sem_comb(classe):
    corpo = c.monofasico()
    corpo["itens"][0]["IBSCBS"]["cClassTrib"] = classe
    assert "1106" not in _regras(corpo)
    del corpo["itens"][0]["comb"]
    assert "1106" in _regras(corpo)


def test_classe_comum_nao_pede_comb():
    assert _erros(c.com_ibs_cbs()) == []


#: Subgrupo, valores dos campos do leiaute, campo conferido, valor certo e regra: base de R$ 100,00 ou de 100 unidades.
CONTAS = [
    ("gIBSMonoAdRem/gMonoPadrao", {"qBCMono": "100", "adRemIBS": "0.25"}, "vIBSMono", "25", "UB86c-10 (1221)"),
    ("gIBSMonoAdRem/gMonoReten", {"qBCMonoReten": "100", "adRemIBSReten": "0.25"}, "vIBSMonoReten", "25", "UB87c-10 (1222)"),
    ("gIBSMonoAdValorem/gMonoPadrao", {"vBCMono": "100", "pAliqMonoUF": "0.1"}, "vIBSMonoUF", "0.10", "UB91c-10 (1232)"),
    ("gIBSMonoAdValorem/gMonoPadrao", {"vBCMono": "100", "pAliqMonoMun": "0.1"}, "vIBSMonoMun", "0.10", "UB91e-10 (1233)"),
    ("gIBSMonoAdValorem/gMonoPadrao", {"vIBSMonoUF": "0.10", "vIBSMonoMun": "0.05"}, "vIBSMono", "0.15", "UB91f-10 (1234)"),
    ("gIBSMonoAdValorem/gMonoReten", {"vBCMonoReten": "100", "pAliqMonoReten": "0.1"}, "vIBSMonoReten", "0.10", "UB92c-10 (1237)"),
    ("gCBSMonoAdRem/gMonoPadrao", {"qBCMono": "100", "adRemCBS": "0.25"}, "vCBSMono", "25", "UB96c-10 (1249)"),
    ("gCBSMonoAdRem/gMonoReten", {"qBCMonoReten": "100", "adRemCBSReten": "0.25"}, "vCBSMonoReten", "25", "UB97c-10 (1252)"),
    ("gCBSMonoAdValorem/gMonoPadrao", {"vBCMono": "100", "pAliqMonoCBS": "0.9"}, "vCBSMono", "0.90", "UB101c-10 (1262)"),
    ("gCBSMonoAdValorem/gMonoReten", {"vBCMonoReten": "100", "pAliqMonoReten": "0.9"}, "vCBSMonoReten", "0.90", "UB102c-10 (1265)"),
]  # fmt: skip


@pytest.mark.parametrize(
    ("caminho", "campos", "conferido", "certo", "regra"),
    CONTAS,
    ids=[conta[-1] for conta in CONTAS],
)
def test_conta_do_ibs_e_da_cbs(caminho, campos, conferido, certo, regra):
    """Direto na árvore: o ano da emissão só admite parte das modalidades, e a falta delas é outra recusa."""

    def recusas(diferenca: str) -> list[tuple[CodigoErro, dict]]:
        modalidade, subgrupo = caminho.split("/")
        grupo = {campo: Decimal(valor) for campo, valor in campos.items()}
        grupo[conferido] = Decimal(certo) + Decimal(diferenca)
        mono = {"gIBSCBSMono": {modalidade: {subgrupo: grupo}}}
        det = {"prod": {}, "imposto": {"IBSCBS": {"cClassTrib": "000001", **mono}}}
        contexto = SimpleNamespace(
            det=[det], ide={"finNFe": "1"}, tp_oper_gov=None, data_emissao=date(2026, 12, 28)
        )
        achados: list[tuple[CodigoErro, dict]] = []
        regras_combustivel.conferir(contexto, lambda codigo, **d: achados.append((codigo, d)))
        return achados

    for aceita in ("0", "0.01", "-0.01"):
        assert recusas(aceita) == []
    for errada in ("0.02", "-0.02"):
        [(codigo, detalhe)] = recusas(errada)
        assert codigo is CodigoErro.TRIBUTO_INCONSISTENTE
        assert detalhe["tag"] == f"IBSCBS/gIBSCBSMono/{caminho}/{conferido}"
        assert detalhe["regra"] == f"NT 2025.002-RTC v1.62, {regra}"
        assert (detalhe["item"], detalhe["esperado"]) == (1, int(Decimal(certo) * 100))


async def test_conta_do_ibs_pela_rota(cliente, tenant_pronto):
    corpo = c.monofasico()
    ibs = corpo["itens"][0]["IBSCBS"]["gIBSCBSMono"]["gIBSMonoAdValorem"]["gMonoPadrao"]
    ibs["vIBSMonoUF_cents"] = 12
    erro = await _recusa(cliente, tenant_pronto, corpo, "nfe")
    assert erro["codigo"] == "TRIBUTO_INCONSISTENTE"
    assert [d["regra"].rpartition(", ")[2] for d in erro["detalhes"]] == [
        "UB91c-10 (1232)",
        "UB91f-10 (1234)",
    ]


# ------------------------------------------------------------------ avisos


def test_aviso_de_aliquota_diferente_da_tabela():
    """As regras que comparavam a alíquota (N38-10, N40-10 e N44-10) foram revogadas: a nota passa, com aviso."""
    diferente = "ALIQUOTA_MONOFASICA_DIFERENTE"
    corpo = _icms(c.botijao(), adRemICMSRet_dec="1.39", vICMSMonoRet_cents=1807)
    corpo["total"]["vICMSMonoRet_cents"] = 1807
    assert _erros(corpo, "65") == []
    assert _avisos(corpo) == [(diferente, "imposto/ICMS/adRemICMSRet")]
    # A tabela é a da data da emissão: 1,39 até 31/12/2025.
    assert _avisos(_com(corpo, dhEmi="2025-12-31T23:59:59-03:00")) == []
    assert _avisos(_com(corpo, dhEmi="2026-01-01T00:00:00-03:00")) != []

    retencao = com_retencao(GASOLINA_C, "1.4700", 14700, 7350)
    assert _avisos(retencao) == [
        (diferente, "imposto/ICMS/adRemICMS"),
        (diferente, "imposto/ICMS/adRemICMSReten"),
    ]
    assert _avisos(_icms(retencao, pRedAdRem_ppm=100_000, motRedAdRem="1")) == []
    diferido = _icms(do_distribuidor(), CST="53", adRemICMSDif_dec="1.47")
    assert _avisos(diferido) == [(diferente, "imposto/ICMS/adRemICMSDif")]


def test_aviso_do_valor_retido_antes():
    """N45-10, revogada: no diesel B o valor soma parcelas do diesel A e do biodiesel, e nem o aviso cabe."""
    for valor, avisa in ((1911, False), (1912, False), (1910, False), (1913, True), (1909, True)):
        corpo = _icms(c.botijao(), vICMSMonoRet_cents=valor)
        esperado = [("ICMS_RETIDO_DIVERGENTE", "imposto/ICMS/vICMSMonoRet")] if avisa else []
        assert _avisos(corpo) == esperado
    assert _avisos(_icms(c.botijao(), qBCMonoRet_dec=None)) == []
    diesel = _icms(_comb(c.botijao_ao_revendedor(), cProdANP=DIESEL_B), adRemICMSRet_dec="1.17")
    assert _avisos(diesel) == []


def test_aviso_do_cfop_de_combustivel_sem_comb():
    """LA01-20 (660), facultativa: indComb 1 (5656) e 2 (5655)."""
    for cfop, avisa in (("5656", True), ("5655", True), ("5405", False)):
        corpo = lubrificante(cfop)
        assert _avisos(corpo) == []
        del corpo["itens"][0]["comb"]
        esperado = [("CFOP_DE_COMBUSTIVEL_SEM_COMB", "prod/comb")] if avisa else []
        assert _avisos(corpo) == esperado


def test_aviso_do_encerrante():
    """LA11-10 (378), facultativa: NFC-e e NF-e com tpImp 6, só nos produtos vendidos na bomba."""
    sem_encerrante = [("COMBUSTIVEL_SEM_ENCERRANTE", "prod/comb/encerrante")]
    bomba = _comb(lubrificante("5656"), cProdANP=ETANOL)
    assert _erros(bomba, "65") == []
    assert _avisos(bomba) == sem_encerrante
    leitura = {"nBico": "1", "nTanque": "1", "vEncIni_dec": "1", "vEncFin_dec": "2"}
    assert _avisos(_comb(copy.deepcopy(bomba), encerrante=leitura)) == []
    assert _avisos(_comb(copy.deepcopy(bomba), cProdANP="620101004")) == []
    del bomba["nfce"]
    assert _avisos(bomba) == []
    assert _avisos(_com(bomba, tpImp="6"))[-1:] == sem_encerrante


def test_aviso_nao_depende_do_icms_informado():
    corpo = c.botijao()
    del corpo["itens"][0]["ICMS"]
    assert _avisos(corpo) == []


# ------------------------------------------------------------------ outras regras que o grupo muda


@pytest.mark.parametrize(
    ("produto", "dispensado"), [("620101004", True), ("810101001", False), (None, False)]
)
def test_508_dispensa_o_derivado_de_petroleo_com_cst_30(produto, dispensado):
    """N12-70, exceção 5: CST 30 interestadual com combustível derivado de petróleo."""
    corpo = c.interestadual_difal()
    corpo["itens"][0]["ICMS"] = {"orig": "0", "CST": "30"}
    if produto is not None:
        _comb(corpo, **{**LUBRIFICANTE, "cProdANP": produto})
    assert ("508" in _regras(corpo)) != dispensado
    corpo["idDest"] = "1"
    assert "508" in _regras(corpo)


def test_devolucao_com_mais_de_uma_nota_referenciada():
    """B25-40 (255), NT 2025.002-RTC v1.62, imediata nos dois ambientes."""
    corpo = c.devolucao()
    assert len(corpo["NFref"]) == 1
    assert _erros(corpo) == []
    corpo["NFref"].append({"refNFe": c.chave(c.CNPJ_FORNECEDOR, 999)})
    venda = _com(c.venda_interna(), NFref=copy.deepcopy(corpo["NFref"]))
    assert "255" not in _regras(venda)
    [detalhe] = _erros(corpo)
    assert (detalhe["tag"], detalhe["recebido"], detalhe["esperado"]) == ("NFref", 2, 1)
    assert "B25-40 (255)" in detalhe["regra"]


async def test_devolucao_com_duas_notas_pela_rota(cliente, tenant_pronto):
    corpo = c.devolucao()
    corpo["NFref"].append({"refNFe": c.chave(c.CNPJ_FORNECEDOR, 999)})
    assert (await _recusa(cliente, tenant_pronto, corpo, "nfe"))["codigo"] == "REGRA_LEIAUTE"


async def test_exemplo_do_contrato_e_aceito(cliente, tenant_pronto):
    corpo = c.botijao()
    corpo["itens"] = [copy.deepcopy(ITEM_BOTIJAO)]
    nota = await _xml(cliente, tenant_pronto, corpo, "nfce")
    assert _t(nota, "det/prod/comb/descANP") == "GLP"
