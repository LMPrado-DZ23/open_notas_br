"""`POST /v1/tributario/regime/calcular`: Lucro Presumido e Lucro Real pela rota real, com PostgreSQL real.

Cada caso de referência foi calculado à mão a partir da regra legal (a conta está no docstring) e o grupo
devolvido em `grupos_nfe` é emitido pelo `/v2` em simulação: a conferência do `/v2` (aritmética NBR 5891,
regras do MOC) e o XSD oficial da NF-e 4.00 aceitam o item, e o XML autorizado traz os mesmos números da
memória. Arredondamento: 2 casas (TDec_1302 do leiaute NF-e 4.00), empate para o par (ABNT NBR 5891), cada
valor sobre a base já arredondada (MOC 7.0, Anexo I, N17c-10).

Bordas por tributo: base reduzida (ICMS, ST), alíquota zero informada (IPI, PIS, COFINS), falta de parâmetro
(cada tributo fica `pendente` com `motivo` e `fonte_faltante`, valor `null`, nunca zero) e combinação que o
leiaute recusa (422 com `motivo`). Simples Nacional e MEI: 422 `TRIBUTO_NAO_SUPORTADO`.
"""

from __future__ import annotations

import copy
import uuid
from decimal import Decimal

import pytest
from app.nfe.validacao import validar_xsd
from app.tributario import regimes
from lxml import etree

from tests import nfe_conteudo_comum as c
from tests.contrato_v2_comum import cabecalho

ROTA = "/v1/tributario/regime/calcular"
#: Fatos do grupo ISSQN da NF-e (cMunFG, cListServ, indISS, indIncentivo): Goiânia, item 14.01, exigível.
ISSQN_FATOS = {
    "municipio_fato_gerador": "5208707",
    "item_lista_servico": "14.01",
    "exigibilidade": "1",
    "incentivo_fiscal": False,
}
NS = "{http://www.portalfiscal.inf.br/nfe}"


async def _calcular(cliente, tenant, corpo: dict) -> dict:
    resposta = await cliente.post(ROTA, json=corpo, headers=tenant["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


def _linhas(corpo: dict) -> dict[str, dict]:
    return {linha["tributo"]: linha for linha in corpo["tributos"]}


def _valores(corpo: dict) -> dict[str, str | None]:
    return {linha["tributo"]: linha["valor"] for linha in corpo["tributos"]}


async def _emitir_v2(cliente, tenant, item: dict, total: dict, **extra) -> etree._Element:
    """Emite o item no `/v2` em simulação e devolve a NF-e autorizada, revalidada no XSD 4.00."""
    corpo = c._base([item], total, **extra)
    corpo["referencia"] = uuid.uuid4().hex
    resposta = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant["cabecalho"], corpo)
    )
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "autorizado"
    xml = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}/xml", headers=tenant["cabecalho"]
    )
    assert xml.status_code == 200
    nfe = etree.fromstring(xml.content).find(f".//{NS}NFe")
    assert nfe is not None
    validar_xsd(etree.tostring(nfe))
    return nfe


def _item(cfop: str, vprod: int, grupos: dict, **extra) -> dict:
    return c._item("R1", cfop, "1.0000", vprod, vprod, **copy.deepcopy(grupos), **extra)


DEST_CONTRIBUINTE = {
    **c.DESTINATARIO,
    "documento": c.CNPJ_FORNECEDOR,
    "nome": "Revenda Teste",
    "indIEDest": "1",
    "IE": "1098765432",
}


# ------------------------------------------------------------------------- casos de referência


LUCRO_REAL_ST = {
    "regime": "lucro_real",
    "tributos": ["IPI", "ICMS", "FCP", "ICMS_ST", "PIS", "COFINS"],
    "operacao": {"valor_produto": "1000.00", "frete": "50.00"},
    "ipi": {"aliquota": "10"},
    "icms": {"origem": "0", "aliquota": "18", "ipi_na_base": False},
    "fcp": {"aliquota": "2", "aliquota_st": "2"},
    "icms_st": {"mva": "40", "aliquota_interna_destino": "18"},
}


async def test_lucro_real_com_st_ipi_fcp_pis_cofins(cliente, tenant_pronto) -> None:
    """Indústria do Lucro Real vende a revendedor da mesma UF, com ST por MVA.

    - IPI (RIPI, art. 190, §1º): base 1.000,00 + frete 50,00 = 1.050,00; 10% = 105,00.
    - ICMS (LC 87, art. 13): IPI fora da base (§2º, entre contribuintes para comercialização): base 1.050,00;
      18% = 189,00. FCP 2% na mesma base = 21,00.
    - ST (LC 87, art. 8º, II e §5º; Conv. 142/2018, cl. 11ª, III): (1.050,00 + IPI 105,00) x 1,40 = 1.617,00;
      18% = 291,06; menos o ICMS próprio 189,00 = 102,06. FCP-ST 2% de 1.617,00 = 32,34.
    - PIS/COFINS não cumulativos (Lei 10.637 e 10.833, art. 2º; ICMS fora da base pelo art. 1º, §3º, XIV):
      base 1.050,00 - 189,00 = 861,00; PIS 1,65% = 14,2065 -> 14,21; COFINS 7,6% = 65,436 -> 65,44.
    """
    corpo = await _calcular(cliente, tenant_pronto, LUCRO_REAL_ST)

    assert _valores(corpo) == {
        "IPI": "105.00",
        "ICMS": "189.00",
        "FCP": "21.00",
        "ICMS_ST": "102.06",
        "FCP_ST": "32.34",
        "PIS": "14.21",
        "COFINS": "65.44",
    }
    linhas = _linhas(corpo)
    assert linhas["ICMS_ST"]["base"] == "1617.00"
    assert linhas["ICMS_ST"]["detalhes"] == {
        "mva": "40",
        "icms_base_st": "291.06",
        "icms_proprio": "189.00",
    }
    assert linhas["PIS"]["base"] == "861.00"
    assert linhas["PIS"]["aliquota"] == "1.65"
    assert "art. 1º, §3º, XIV" in " ".join(linhas["PIS"]["passos"])
    assert "IPI fora da base" in linhas["ICMS"]["passos"][1]
    assert all(linha["situacao"] == "calculado" for linha in corpo["tributos"])
    assert all(linha["fundamento"] and linha["fontes"] for linha in corpo["tributos"])
    fontes = {f["arquivo"]: f["sha256"] for linha in corpo["tributos"] for f in linha["fontes"]}
    assert fontes[regimes.LC87.arquivo] == regimes.LC87.sha256
    assert fontes[regimes.CV142.arquivo] == regimes.CV142.sha256
    assert corpo["versao_regra"] == regimes.VERSAO_REGRA
    assert corpo["regra_arredondamento"].startswith("nbr5891-half-even-v1")
    assert corpo["grupos_nfe"] == {
        "ICMS": {
            "orig": "0",
            "CST": "10",
            "modBC": "3",
            "vBC_cents": 105000,
            "pICMS_ppm": 180000,
            "vICMS_cents": 18900,
            "vBCFCP_cents": 105000,
            "pFCP_ppm": 20000,
            "vFCP_cents": 2100,
            "modBCST": "4",
            "pMVAST_ppm": 400000,
            "vBCST_cents": 161700,
            "pICMSST_ppm": 180000,
            "vICMSST_cents": 10206,
            "vBCFCPST_cents": 161700,
            "pFCPST_ppm": 20000,
            "vFCPST_cents": 3234,
        },
        "IPI": {
            "cEnq": "999",
            "CST": "50",
            "vBC_cents": 105000,
            "pIPI_ppm": 100000,
            "vIPI_cents": 10500,
        },
        "PIS": {"CST": "01", "vBC_cents": 86100, "pPIS_ppm": 16500, "vPIS_cents": 1421},
        "COFINS": {"CST": "01", "vBC_cents": 86100, "pCOFINS_ppm": 76000, "vCOFINS_cents": 6544},
    }

    # O grupo gerado passa na conferência do /v2 e no XSD, e o XML tem os números da memória.
    vnf = 100000 + 5000 + 10206 + 3234 + 10500  # vProd + vFrete + vST + vFCPST + vIPI (MOC W16)
    total = {
        "vBC_cents": 105000,
        "vICMS_cents": 18900,
        "vFCP_cents": 2100,
        "vBCST_cents": 161700,
        "vST_cents": 10206,
        "vFCPST_cents": 3234,
        "vProd_cents": 100000,
        "vFrete_cents": 5000,
        "vDesc_cents": 0,
        "vIPI_cents": 10500,
        "vPIS_cents": 1421,
        "vCOFINS_cents": 6544,
        "vNF_cents": vnf,
    }
    nfe = await _emitir_v2(
        cliente,
        tenant_pronto,
        _item("5401", 100000, corpo["grupos_nfe"], vFrete_cents=5000),
        total,
        destinatario=copy.deepcopy(DEST_CONTRIBUINTE),
        indFinal="0",
        pag={"detPag": [{"tPag": "15", "vPag_cents": vnf}]},
    )
    assert nfe.findtext(f".//{NS}ICMS10/{NS}vICMSST") == "102.06"
    assert nfe.findtext(f".//{NS}ICMS10/{NS}vFCPST") == "32.34"
    assert nfe.findtext(f".//{NS}IPITrib/{NS}vIPI") == "105.00"
    assert nfe.findtext(f".//{NS}PISAliq/{NS}vPIS") == "14.21"
    assert nfe.findtext(f".//{NS}COFINSAliq/{NS}vCOFINS") == "65.44"
    assert nfe.findtext(f".//{NS}ICMSTot/{NS}vNF") == "1289.40"


async def test_lucro_presumido_difal_base_dupla_e_pis_cofins_cumulativos(
    cliente, tenant_pronto
) -> None:
    """Venda GO -> SP a consumidor final não contribuinte, empresa do Lucro Presumido.

    - ICMS de origem 12% (interestadual) sobre 1.000,00 = 120,00.
    - DIFAL base dupla (LC 87, art. 13, IX, b, e §6º, II; FCP na alíquota interna pelo Conv. 236/2021,
      cl. 2ª, §4º): (1.000,00 - 120,00) / (1 - 0,20) = 1.100,00; 18% = 198,00; DIFAL = 198,00 - 120,00 = 78,00,
      100% ao destino (EC 87/2015, ADCT art. 99, V). FCP do destino 2% de 1.100,00 = 22,00.
    - PIS/COFINS cumulativos (Lei 10.637, art. 8º, II; Lei 10.833, art. 10, II), sem excluir o ICMS (informado):
      PIS 0,65% de 1.000,00 = 6,50; COFINS 3% = 30,00.
    """
    pedido = {
        "regime": "lucro_presumido",
        "tributos": ["ICMS", "DIFAL", "PIS", "COFINS"],
        "operacao": {"valor_produto": "1000.00"},
        "icms": {"origem": "0", "aliquota": "12"},
        "difal": {
            "metodo": "base_dupla",
            "aliquota_interna_destino": "18",
            "aliquota_fcp_destino": "2",
        },
        "pis_cofins": {"excluir_icms": False},
    }
    corpo = await _calcular(cliente, tenant_pronto, pedido)

    assert _valores(corpo) == {
        "ICMS": "120.00",
        "DIFAL": "78.00",
        "FCP_UF_DESTINO": "22.00",
        "PIS": "6.50",
        "COFINS": "30.00",
    }
    difal = _linhas(corpo)["DIFAL"]
    assert difal["base"] == "1100.00"
    assert difal["detalhes"]["icms_total_destino"] == "198.00"
    assert difal["detalhes"]["partilha_destino"] == "100"
    assert difal["detalhes"]["valor_origem"] == "0.00"
    assert "ADCT art. 99, V" in difal["passos"][2]
    assert _linhas(corpo)["PIS"]["aliquota"] == "0.65"
    assert "cumulativo" in _linhas(corpo)["PIS"]["fundamento"]
    assert corpo["grupos_nfe"]["ICMS"] == {
        "orig": "0",
        "CST": "00",
        "modBC": "3",
        "vBC_cents": 100000,
        "pICMS_ppm": 120000,
        "vICMS_cents": 12000,
    }
    assert corpo["grupos_nfe"]["ICMSUFDest"] == {
        "vBCUFDest_cents": 110000,
        "vBCFCPUFDest_cents": 110000,
        "pFCPUFDest_ppm": 20000,
        "pICMSUFDest_ppm": 180000,
        "pICMSInter_ppm": 120000,
        "pICMSInterPart_ppm": 1000000,
        "vFCPUFDest_cents": 2200,
        "vICMSUFDest_cents": 7800,
        "vICMSUFRemet_cents": 0,
    }

    destino = c.interestadual_difal()["destinatario"]
    total = {
        "vBC_cents": 100000,
        "vICMS_cents": 12000,
        "vFCPUFDest_cents": 2200,
        "vICMSUFDest_cents": 7800,
        "vICMSUFRemet_cents": 0,
        "vProd_cents": 100000,
        "vDesc_cents": 0,
        "vPIS_cents": 650,
        "vCOFINS_cents": 3000,
        "vNF_cents": 100000,
    }
    nfe = await _emitir_v2(
        cliente,
        tenant_pronto,
        _item("6102", 100000, corpo["grupos_nfe"]),
        total,
        destinatario=destino,
        idDest="2",
        indPres="2",
        indIntermed="0",
        pag={"detPag": [{"tPag": "17", "vPag_cents": 100000}]},
    )
    assert nfe.findtext(f".//{NS}ICMSUFDest/{NS}vBCUFDest") == "1100.00"
    assert nfe.findtext(f".//{NS}ICMSUFDest/{NS}vICMSUFDest") == "78.00"
    assert nfe.findtext(f".//{NS}ICMSUFDest/{NS}vFCPUFDest") == "22.00"


async def test_difal_base_unica_e_sem_fcp_do_destino(cliente, tenant_pronto) -> None:
    """Base única (Conv. 236/2021, cl. 2ª, §1º): 1.000,00 x 18% = 180,00 - 120,00 = 60,00 (o cenário do
    `/v2` em `nfe_conteudo_comum.interestadual_difal`). FCP do destino 0 informado: a memória mostra 0,00 e o
    grupo não leva as tags de FCP."""
    pedido = {
        "regime": "lucro_real",
        "tributos": ["ICMS", "DIFAL"],
        "operacao": {"valor_produto": "1000.00"},
        "icms": {"origem": "0", "aliquota": "12"},
        "difal": {
            "metodo": "base_unica",
            "aliquota_interna_destino": "18",
            "aliquota_fcp_destino": "0",
        },
    }
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    assert _valores(corpo) == {"ICMS": "120.00", "DIFAL": "60.00", "FCP_UF_DESTINO": "0.00"}
    assert "pFCPUFDest_ppm" not in corpo["grupos_nfe"]["ICMSUFDest"]
    assert _linhas(corpo)["DIFAL"]["base"] == "1000.00"
    assert "vBCFCPUFDest_cents" not in corpo["grupos_nfe"]["ICMSUFDest"]
    assert corpo["grupos_nfe"]["ICMSUFDest"]["vICMSUFDest_cents"] == 6000


async def test_base_reduzida_do_icms_com_fcp_e_st_reduzida(cliente, tenant_pronto) -> None:
    """Borda de base reduzida, Lucro Presumido, ICMS com redução e ST com redução (CST 70).

    - ICMS: 1.000,00 x (1 - 33,33%) = 666,70; 18% = 120,006 -> 120,01. FCP 2% de 666,70 = 13,334 -> 13,33.
    - ST: 1.000,00 x 1,30 x (1 - 10%) = 1.170,00; 18% = 210,60; menos 120,01 = 90,59.
    - Sem IPI pedido: fica fora das bases, e a memória diz isso.
    """
    pedido = {
        "regime": "lucro_presumido",
        "tributos": ["ICMS", "FCP", "ICMS_ST"],
        "operacao": {"valor_produto": "1000.00"},
        "icms": {"origem": "0", "aliquota": "18", "reducao_base": "33.33"},
        "fcp": {"aliquota": "2"},
        "icms_st": {"mva": "30", "aliquota_interna_destino": "18", "reducao_base": "10"},
    }
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    assert _valores(corpo) == {
        "ICMS": "120.01",
        "FCP": "13.33",
        "ICMS_ST": "90.59",
        "FCP_ST": None,
    }
    linhas = _linhas(corpo)
    assert linhas["ICMS"]["base"] == "666.70"
    assert linhas["ICMS"]["reducao_base"] == "33.3300"
    assert "IPI não pedido" in linhas["ICMS"]["passos"][1]
    assert linhas["FCP_ST"]["motivo"] == "FCP_ST_SEM_ALIQUOTA"
    assert corpo["grupos_nfe"] is None

    pedido["fcp"]["aliquota_st"] = "0"
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    grupo = corpo["grupos_nfe"]["ICMS"]
    assert grupo["CST"] == "70"
    assert grupo["pRedBC_ppm"] == 333300
    assert grupo["pRedBCST_ppm"] == 100000
    assert grupo["vBCFCP_cents"] == 66670
    assert _valores(corpo)["FCP_ST"] == "0.00"
    assert "pFCPST_ppm" not in grupo  # percentual zero não vai ao XML (MOC N23b, regra 881)

    vnf = 100000 + 9059 + 0
    total = {
        "vBC_cents": 66670,
        "vICMS_cents": 12001,
        "vFCP_cents": 1333,
        "vBCST_cents": 117000,
        "vST_cents": 9059,
        "vFCPST_cents": 0,
        "vProd_cents": 100000,
        "vDesc_cents": 0,
        "vPIS_cents": 0,
        "vCOFINS_cents": 0,
        "vNF_cents": vnf,
    }
    item = _item("5401", 100000, {**corpo["grupos_nfe"], **c.NT})
    nfe = await _emitir_v2(
        cliente,
        tenant_pronto,
        item,
        total,
        destinatario=copy.deepcopy(DEST_CONTRIBUINTE),
        indFinal="0",
        pag={"detPag": [{"tPag": "15", "vPag_cents": vnf}]},
    )
    assert nfe.findtext(f".//{NS}ICMS70/{NS}vICMS") == "120.01"
    assert nfe.findtext(f".//{NS}ICMS70/{NS}vICMSST") == "90.59"


async def test_icms_20_com_fcp_e_ipi_na_base(cliente, tenant_pronto) -> None:
    """Venda a consumidor final (IPI na base do ICMS, LC 87, art. 13, §2º, a contrario), com redução.

    IPI 5% de 200,00 = 10,00; base do ICMS (200,00 + 10,00) x (1 - 50%) = 105,00; 12% = 12,60; FCP 1% = 1,05.
    """
    pedido = {
        "regime": "lucro_real",
        "tributos": ["IPI", "ICMS", "FCP"],
        "operacao": {"valor_produto": "200.00"},
        "ipi": {"aliquota": "5"},
        "icms": {"origem": "0", "aliquota": "12", "reducao_base": "50", "ipi_na_base": True},
        "fcp": {"aliquota": "1"},
    }
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    assert _valores(corpo) == {"IPI": "10.00", "ICMS": "12.60", "FCP": "1.05"}
    assert "+ IPI 10.00" in _linhas(corpo)["ICMS"]["passos"][1]
    grupo = corpo["grupos_nfe"]["ICMS"]
    assert (grupo["CST"], grupo["vBCFCP_cents"], grupo["pRedBC_ppm"]) == ("20", 10500, 500000)
    assert "modBCST" not in grupo


async def test_empate_arredonda_para_o_par(cliente, tenant_pronto) -> None:
    """NBR 5891: 50,00 x 0,65% = 0,325 -> 0,32 (o comercial daria 0,33); 50,00 x 3% = 1,50."""
    pedido = {
        "regime": "lucro_presumido",
        "tributos": ["PIS", "COFINS"],
        "operacao": {"valor_produto": "50.00"},
        "pis_cofins": {"excluir_icms": False},
    }
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    assert _valores(corpo) == {"PIS": "0.32", "COFINS": "1.50"}


async def test_aliquota_zero_e_diferenciada_informadas(cliente, tenant_pronto) -> None:
    """Alíquota zero informada sai zero **com** CST de alíquota zero (PIS/COFINS 06, IPI 51), não pendente;
    alíquota diferente do padrão do regime sai CST 02. 300,00 x 2,1% = 6,30."""
    pedido = {
        "regime": "lucro_real",
        "tributos": ["IPI", "PIS", "COFINS"],
        "operacao": {"valor_produto": "300.00"},
        "ipi": {"aliquota": "0"},
        "pis_cofins": {"aliquota_pis": "2.1", "aliquota_cofins": "0", "excluir_icms": False},
    }
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    assert _valores(corpo) == {"IPI": "0.00", "PIS": "6.30", "COFINS": "0.00"}
    assert corpo["grupos_nfe"] == {
        "IPI": {"cEnq": "999", "CST": "51"},
        "PIS": {"CST": "02", "vBC_cents": 30000, "pPIS_ppm": 21000, "vPIS_cents": 630},
        "COFINS": {"CST": "06"},
    }
    assert _linhas(corpo)["PIS"]["fundamento"].startswith("alíquota informada")


async def test_ipi_zero_nao_pede_destino_do_ipi_no_icms(cliente, tenant_pronto) -> None:
    """IPI pedido com alíquota zero: não há IPI para a base do ICMS, e `ipi_na_base` não é exigido."""
    pedido = {
        "regime": "lucro_real",
        "tributos": ["IPI", "ICMS"],
        "operacao": {"valor_produto": "100.00"},
        "ipi": {"aliquota": "0"},
        "icms": {"origem": "0", "aliquota": "17"},
    }
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    assert _valores(corpo) == {"IPI": "0.00", "ICMS": "17.00"}


async def test_icms_00_com_fcp_usa_vbc_e_fcp_zero_fica_fora_do_grupo(
    cliente, tenant_pronto
) -> None:
    """ICMS00 com FCP: a base do FCP é o próprio vBC (MOC N17c, regra 860), sem vBCFCP. 100,00 x 17% = 17,00;
    FCP 2% = 2,00. Com FCP 0 informado a memória mostra 0,00 e o grupo não leva pFCP (MOC N18-10, regra 880)."""
    pedido = {
        "regime": "lucro_presumido",
        "tributos": ["ICMS", "FCP"],
        "operacao": {"valor_produto": "100.00"},
        "icms": {"origem": "0", "aliquota": "17"},
        "fcp": {"aliquota": "2"},
    }
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    assert _valores(corpo) == {"ICMS": "17.00", "FCP": "2.00"}
    grupo = corpo["grupos_nfe"]["ICMS"]
    assert (grupo["CST"], grupo["pFCP_ppm"], grupo["vFCP_cents"]) == ("00", 20000, 200)
    assert "vBCFCP_cents" not in grupo

    pedido["fcp"]["aliquota"] = "0"
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    assert _valores(corpo)["FCP"] == "0.00"
    assert "pFCP_ppm" not in corpo["grupos_nfe"]["ICMS"]


async def test_ipi_com_desconto_exige_base_informada(cliente, tenant_pronto) -> None:
    """RIPI, art. 190, §3º: com desconto o IPI fica pendente; com `ipi.base` informada, 950,00 x 10% = 95,00.
    O ICMS deduz o desconto incondicional (LC 87, art. 13, §1º, II, a): 1.000,00 - 50,00 = 950,00 x 18% = 171,00
    (com o IPI fora da base)."""
    pedido = {
        "regime": "lucro_real",
        "tributos": ["IPI", "ICMS"],
        "operacao": {"valor_produto": "1000.00", "desconto_incondicional": "50.00"},
        "ipi": {"aliquota": "10"},
        "icms": {"origem": "0", "aliquota": "18", "ipi_na_base": False},
    }
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    assert _linhas(corpo)["IPI"]["motivo"] == "IPI_DESCONTO_SEM_REGRA"
    assert _linhas(corpo)["ICMS"]["motivo"] == "ICMS_DEPENDE_DO_IPI"
    assert corpo["grupos_nfe"] is None

    pedido["ipi"]["base"] = "950.00"
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    assert _valores(corpo) == {"IPI": "95.00", "ICMS": "171.00"}
    assert "base informada" in _linhas(corpo)["IPI"]["passos"][0]


async def test_iss_no_lucro_presumido(cliente, tenant_pronto) -> None:
    """ISS (LC 116, art. 7º): 1.000,00 + outras 20,00 - desconto 20,00 = 1.000,00 x 5% = 50,00; PIS/COFINS
    cumulativos sobre a receita: 6,50 e 30,00."""
    pedido = {
        "regime": "lucro_presumido",
        "tributos": ["ISS", "PIS", "COFINS"],
        "operacao": {
            "valor_produto": "1000.00",
            "outras_despesas": "20.00",
            "desconto_incondicional": "20.00",
        },
        "iss": {"aliquota": "5", **ISSQN_FATOS},
        "pis_cofins": {"excluir_icms": False},
    }
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    assert _valores(corpo) == {"ISS": "50.00", "PIS": "6.50", "COFINS": "30.00"}
    assert set(corpo["grupos_nfe"]) == {"PIS", "COFINS", "ISSQN"}
    assert corpo["grupos_nfe"]["ISSQN"] == {
        "vBC_cents": 100000,
        "vAliq_ppm": 50000,
        "vISSQN_cents": 5000,
        "cMunFG": "5208707",
        "cListServ": "14.01",
        "indISS": "1",
        "indIncentivo": "2",
    }


async def test_grupo_issqn_emitido_pelo_v2_e_aceito_no_xsd(cliente, tenant_pronto) -> None:
    """O grupo ISSQN devolvido pelo motor vai ao `/v2` como está: a conferência (vISSQN = vBC x vAliq, MOC U01)
    e o XSD 4.00 aceitam, e o XML traz os números da memória. Serviço de 130,00 a 5% = 6,50 (LC 116, art. 7º);
    PIS/COFINS cumulativos: 0,845 -> 0,84 (empate para o par) e 3,90; incentivo fiscal informado: indIncentivo 1."""
    pedido = {
        "regime": "lucro_presumido",
        "tributos": ["ISS", "PIS", "COFINS"],
        "operacao": {"valor_produto": "130.00"},
        "iss": {**ISSQN_FATOS, "aliquota": "5", "incentivo_fiscal": True},
        "pis_cofins": {"excluir_icms": False},
    }
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    assert _valores(corpo) == {"ISS": "6.50", "PIS": "0.84", "COFINS": "3.90"}
    assert corpo["grupos_nfe"]["ISSQN"]["indIncentivo"] == "1"
    total = {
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
            "vPIS_cents": 84,
            "vCOFINS_cents": 390,
            "dCompet": "2026-12-10",
            "cRegTrib": "6",
        },
    }
    nfe = await _emitir_v2(
        cliente,
        tenant_pronto,
        _item("5933", 13000, corpo["grupos_nfe"]),
        total,
        pag={"detPag": [{"tPag": "01", "vPag_cents": 13000}]},
        transp={"modFrete": "9"},
    )
    assert nfe.findtext(f".//{NS}ISSQN/{NS}vISSQN") == "6.50"
    assert nfe.findtext(f".//{NS}ISSQN/{NS}cListServ") == "14.01"
    assert nfe.findtext(f".//{NS}ISSQN/{NS}indIncentivo") == "1"


async def test_iss_sem_fatos_do_grupo_fica_pendente_e_nao_monta_grupo(
    cliente, tenant_pronto
) -> None:
    """O ISS é calculado (a conta só precisa da alíquota), mas o grupo ISSQN sem cMunFG, cListServ, indISS e
    indIncentivo não existe no leiaute: linha GRUPO_ISSQN pendente com o que falta, e `grupos_nfe` nulo."""
    pedido = {
        "regime": "lucro_real",
        "tributos": ["ISS"],
        "operacao": {"valor_produto": "100.00"},
        "iss": {"aliquota": "2", "item_lista_servico": "14.01"},
    }
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    linhas = _linhas(corpo)
    assert linhas["ISS"]["valor"] == "2.00"
    grupo = linhas["GRUPO_ISSQN"]
    assert (grupo["situacao"], grupo["motivo"], grupo["valor"]) == (
        "pendente",
        "ISSQN_GRUPO_SEM_DADOS",
        None,
    )
    assert grupo["fonte_faltante"] == (
        "`iss.municipio_fato_gerador` (cMunFG), `iss.exigibilidade` (indISS), `iss.incentivo_fiscal` "
        "(indIncentivo)"
    )
    assert corpo["grupos_nfe"] is None


async def test_presumido_com_exclusao_do_icms_informada(cliente, tenant_pronto) -> None:
    """Exclusão informada pelo chamador no cumulativo: (100,00 - 18,00) x 0,65% = 0,533 -> 0,53."""
    pedido = {
        "regime": "lucro_presumido",
        "tributos": ["ICMS", "PIS"],
        "operacao": {"valor_produto": "100.00"},
        "icms": {"origem": "0", "aliquota": "18"},
        "pis_cofins": {"excluir_icms": True},
    }
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    assert _valores(corpo) == {"ICMS": "18.00", "PIS": "0.53"}
    assert "informada pelo chamador" in _linhas(corpo)["PIS"]["passos"][1]


# ------------------------------------------------------------------------- pendências (nunca zero)


@pytest.mark.parametrize(
    ("pedido", "tributo", "motivo"),
    [
        ({"tributos": ["ICMS"]}, "ICMS", "ICMS_SEM_ALIQUOTA"),
        ({"tributos": ["ICMS"], "icms": {"origem": "0"}}, "ICMS", "ICMS_SEM_ALIQUOTA"),
        (
            {"tributos": ["IPI", "ICMS"], "icms": {"origem": "0", "aliquota": "18"}},
            "ICMS",
            "ICMS_DEPENDE_DO_IPI",
        ),
        (
            {
                "tributos": ["IPI", "ICMS"],
                "ipi": {"aliquota": "10"},
                "icms": {"origem": "0", "aliquota": "18"},
            },
            "ICMS",
            "ICMS_IPI_NA_BASE_NAO_INFORMADO",
        ),
        ({"tributos": ["IPI"]}, "IPI", "IPI_SEM_ALIQUOTA"),
        ({"tributos": ["IPI"], "ipi": {"enquadramento": "999"}}, "IPI", "IPI_SEM_ALIQUOTA"),
        ({"tributos": ["FCP"], "fcp": {"aliquota": "2"}}, "FCP", "FCP_SEM_BASE_DO_ICMS"),
        (
            {"tributos": ["ICMS", "FCP"], "icms": {"origem": "0", "aliquota": "18"}},
            "FCP",
            "FCP_SEM_ALIQUOTA",
        ),
        (
            {"tributos": ["ICMS", "ICMS_ST"], "icms": {"origem": "0", "aliquota": "18"}},
            "ICMS_ST",
            "ICMS_ST_SEM_MVA_OU_ALIQUOTA",
        ),
        (
            {"tributos": ["ICMS_ST"], "icms_st": {"mva": "40", "aliquota_interna_destino": "18"}},
            "ICMS_ST",
            "ICMS_ST_SEM_ICMS_PROPRIO",
        ),
        (
            {
                "tributos": ["ICMS", "ICMS_ST"],
                "icms": {"origem": "0", "aliquota": "18"},
                "icms_st": {"mva": "0", "aliquota_interna_destino": "12"},
            },
            "ICMS_ST",
            "ICMS_ST_NEGATIVO",
        ),
        (
            {
                "tributos": ["ICMS_ST", "FCP"],
                "icms_st": {"mva": "40", "aliquota_interna_destino": "18"},
                "fcp": {"aliquota_st": "2"},
            },
            "FCP_ST",
            "FCP_ST_SEM_BASE_DA_ST",
        ),
        (
            {
                "tributos": ["ICMS", "ICMS_ST", "FCP"],
                "icms": {"origem": "0", "aliquota": "18"},
                "icms_st": {"mva": "40", "aliquota_interna_destino": "18"},
            },
            "FCP_ST",
            "FCP_ST_SEM_ALIQUOTA",
        ),
        (
            {"tributos": ["ICMS", "DIFAL"], "icms": {"origem": "0", "aliquota": "12"}},
            "DIFAL",
            "DIFAL_SEM_METODO_OU_ALIQUOTA",
        ),
        (
            {
                "tributos": ["DIFAL"],
                "difal": {"metodo": "base_unica", "aliquota_interna_destino": "18"},
            },
            "DIFAL",
            "DIFAL_SEM_ICMS_DE_ORIGEM",
        ),
        (
            {
                "tributos": ["ICMS", "DIFAL"],
                "icms": {"origem": "0", "aliquota": "18"},
                "difal": {"metodo": "base_unica", "aliquota_interna_destino": "18"},
            },
            "DIFAL",
            "DIFAL_ALIQUOTA_INTERESTADUAL_INVALIDA",
        ),
        (
            {
                "tributos": ["ICMS", "DIFAL"],
                "icms": {"origem": "1", "aliquota": "12"},
                "difal": {"metodo": "base_unica", "aliquota_interna_destino": "18"},
            },
            "DIFAL",
            "DIFAL_ORIGEM_X_ALIQUOTA",
        ),
        (
            {
                "tributos": ["ICMS", "DIFAL"],
                "icms": {"origem": "0", "aliquota": "4"},
                "difal": {"metodo": "base_unica", "aliquota_interna_destino": "18"},
            },
            "DIFAL",
            "DIFAL_ORIGEM_X_ALIQUOTA",
        ),
        (
            {
                "tributos": ["ICMS", "DIFAL"],
                "icms": {"origem": "0", "aliquota": "12", "reducao_base": "10"},
                "difal": {"metodo": "base_unica", "aliquota_interna_destino": "18"},
            },
            "DIFAL",
            "DIFAL_COM_REDUCAO_NA_ORIGEM",
        ),
        (
            {
                "tributos": ["ICMS", "DIFAL"],
                "icms": {"origem": "0", "aliquota": "12"},
                "difal": {
                    "metodo": "base_unica",
                    "aliquota_interna_destino": "10",
                    "aliquota_fcp_destino": "0",
                },
            },
            "DIFAL",
            "DIFAL_NEGATIVO",
        ),
        (
            {
                "tributos": ["ICMS", "DIFAL"],
                "icms": {"origem": "0", "aliquota": "12"},
                "difal": {
                    "metodo": "base_dupla",
                    "aliquota_interna_destino": "98",
                    "aliquota_fcp_destino": "2",
                },
            },
            "DIFAL",
            "DIFAL_ALIQUOTA_INVALIDA",
        ),
        (
            {"regime": "lucro_presumido", "tributos": ["PIS"]},
            "PIS",
            "PIS_COFINS_EXCLUSAO_DO_ICMS_NAO_INFORMADA",
        ),
        ({"tributos": ["COFINS"]}, "COFINS", "PIS_COFINS_SEM_ICMS_DA_OPERACAO"),
        ({"tributos": ["ISS"]}, "ISS", "ISS_SEM_ALIQUOTA"),
        (
            {
                "tributos": ["ICMS", "ICMS_ST", "FCP"],
                "icms": {"origem": "0", "aliquota": "18"},
                "icms_st": {"mva": "40", "aliquota_interna_destino": "18"},
                "fcp": {"aliquota_st": "2"},
            },
            "FCP",
            "FCP_SEM_ALIQUOTA",
        ),
        (
            {
                "tributos": ["ICMS", "DIFAL"],
                "icms": {"origem": "0", "aliquota": "12"},
                "difal": {"metodo": "base_dupla", "aliquota_interna_destino": "18"},
            },
            "DIFAL",
            "DIFAL_SEM_FCP_DO_DESTINO",
        ),
    ],
)
async def test_parametro_que_falta_deixa_pendente(
    cliente, tenant_pronto, pedido, tributo, motivo
) -> None:
    corpo = await _calcular(
        cliente,
        tenant_pronto,
        {"regime": "lucro_real", "operacao": {"valor_produto": "100.00"}, **pedido},
    )
    linha = _linhas(corpo)[tributo]
    assert linha["situacao"] == "pendente"
    assert linha["motivo"] == motivo
    assert linha["valor"] is None and linha["base"] is None
    assert linha["fonte_faltante"] and linha["fundamento"] and linha["fontes"]
    assert corpo["grupos_nfe"] is None


# ------------------------------------------------------------------------- recusas estáveis


@pytest.mark.parametrize(
    ("regime", "motivo"),
    [("simples_nacional", "REGIME_SIMPLES_PELA_PREVIA_DO_DAS"), ("mei", "REGIME_MEI_VALOR_FIXO")],
)
async def test_regime_sem_calculo_por_item_e_erro_estavel(
    cliente, tenant_pronto, regime, motivo
) -> None:
    resposta = await cliente.post(
        ROTA,
        json={"regime": regime, "tributos": ["ICMS"], "operacao": {"valor_produto": "10.00"}},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422
    corpo = resposta.json()
    assert corpo["codigo"] == "TRIBUTO_NAO_SUPORTADO"
    assert corpo["motivo"] == motivo
    assert corpo["fonte_faltante"]
    assert "18" in corpo["detail"]


@pytest.mark.parametrize(
    ("pedido", "motivo"),
    [
        (
            {
                "tributos": ["PIS"],
                "operacao": {"valor_produto": "10.00", "desconto_incondicional": "10.01"},
            },
            "DESCONTO_MAIOR_QUE_OPERACAO",
        ),
        ({"tributos": ["ISS", "ICMS"]}, "ISS_COM_TRIBUTO_DE_MERCADORIA"),
        ({"tributos": ["DIFAL", "ICMS_ST"]}, "DIFAL_COM_ST"),
        ({"tributos": ["DIFAL", "FCP"]}, "FCP_PROPRIO_COM_DIFAL"),
    ],
)
async def test_combinacao_recusada_pelo_leiaute(cliente, tenant_pronto, pedido, motivo) -> None:
    resposta = await cliente.post(
        ROTA,
        json={"regime": "lucro_real", "operacao": {"valor_produto": "10.00"}, **pedido},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 422
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
    assert resposta.json()["motivo"] == motivo


@pytest.mark.parametrize(
    "mudanca",
    [
        {"iss": {"aliquota": "5.01"}},  # LC 116/2003, art. 8º, II
        {"icms": {"origem": "9"}},
        {"ipi": {"enquadramento": "\u0661\u0662\u0663"}},  # dígito arábico-índico: cEnq é [0-9]
        {"icms": {"origem": "0", "aliquota": "18.12345"}},  # pICMS tem até 4 casas (TDec_0302a04)
        {"operacao": {"valor_produto": "0"}},
        {"tributos": []},
        {"campo_inventado": 1},
    ],
)
async def test_entrada_fora_do_contrato_e_422(cliente, tenant_pronto, mudanca) -> None:
    corpo = {
        "regime": "lucro_real",
        "tributos": ["ISS"],
        "operacao": {"valor_produto": "10.00"},
        **mudanca,
    }
    resposta = await cliente.post(ROTA, json=corpo, headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 422


async def test_sem_credencial_e_401(cliente) -> None:
    resposta = await cliente.post(ROTA, json=LUCRO_REAL_ST)
    assert resposta.status_code == 401


def test_padroes_legais_do_pis_cofins_por_regime() -> None:
    """Os padrões do PIS/COFINS são os números da lei, não constantes soltas."""
    assert regimes.PADRAO_PIS_COFINS[regimes.Regime.LUCRO_PRESUMIDO][:2] == (
        Decimal("0.65"),
        Decimal("3.00"),
    )
    assert regimes.PADRAO_PIS_COFINS[regimes.Regime.LUCRO_REAL][:2] == (
        Decimal("1.65"),
        Decimal("7.60"),
    )


@pytest.mark.parametrize("regime", ["lucro_presumido", "lucro_real"])
async def test_ipi_e_iss_valem_nos_dois_regimes(cliente, tenant_pronto, regime) -> None:
    """IPI e ISS não dependem do regime do IRPJ: 100,00 x 10% = 10,00 (RIPI, art. 190); serviço de 100,00 x 2%
    = 2,00 (LC 116, art. 7º). Itens separados: o item da NF-e tem ICMS ou ISSQN."""
    ipi = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": regime,
            "tributos": ["IPI"],
            "operacao": {"valor_produto": "100.00"},
            "ipi": {"aliquota": "10"},
        },
    )
    iss = await _calcular(
        cliente,
        tenant_pronto,
        {
            "regime": regime,
            "tributos": ["ISS"],
            "operacao": {"valor_produto": "100.00"},
            "iss": {"aliquota": "2", **ISSQN_FATOS},
        },
    )
    assert (ipi["regime"], _valores(ipi), _valores(iss)) == (
        regime,
        {"IPI": "10.00"},
        {"ISS": "2.00"},
    )
    assert ipi["grupos_nfe"]["IPI"]["vIPI_cents"] == 1000


async def test_st_com_fcp_proprio_e_fcp_st_informados(cliente, tenant_pronto) -> None:
    """FCP pedido com ST exige os dois percentuais; sem o próprio, FCP fica pendente e não some do grupo.

    Com FCP próprio 0 (UF sem fundo na operação própria) e FCP-ST 2%, Lucro Presumido, 500,00 a 18%:
    ICMS 500,00 x 18% = 90,00; FCP 500,00 x 0% = 0,00 (memória, fora do XML pela regra 880); base da ST
    500,00 x 1,35 = 675,00; 675,00 x 18% = 121,50 - 90,00 = 31,50; FCP-ST 675,00 x 2% = 13,50.
    """
    pedido = {
        "regime": "lucro_presumido",
        "tributos": ["ICMS", "ICMS_ST", "FCP"],
        "operacao": {"valor_produto": "500.00"},
        "icms": {"origem": "0", "aliquota": "18"},
        "icms_st": {"mva": "35", "aliquota_interna_destino": "18"},
        "fcp": {"aliquota_st": "2"},
    }
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    assert _linhas(corpo)["FCP"]["motivo"] == "FCP_SEM_ALIQUOTA"
    assert _valores(corpo)["FCP_ST"] == "13.50"
    assert corpo["grupos_nfe"] is None

    pedido["fcp"]["aliquota"] = "0"
    corpo = await _calcular(cliente, tenant_pronto, pedido)
    assert _valores(corpo) == {
        "ICMS": "90.00",
        "FCP": "0.00",
        "ICMS_ST": "31.50",
        "FCP_ST": "13.50",
    }
    grupo = corpo["grupos_nfe"]["ICMS"]
    assert grupo["CST"] == "10"
    assert "pFCP_ppm" not in grupo and "vBCFCP_cents" not in grupo
    assert (grupo["vBCFCPST_cents"], grupo["pFCPST_ppm"], grupo["vFCPST_cents"]) == (
        67500,
        20000,
        1350,
    )


def test_reducao_base_tem_um_formato_so_em_toda_linha_do_motor() -> None:
    """Toda linha que expõe `reducao_base` sai com 4 casas (`regimes.CASAS_PERCENTUAL`, as do `Percentual` do
    contrato), informada ou não: "33.3300", "10.0000", "0.0000". Cenários que produzem cada tipo de linha."""
    from datetime import date

    r = regimes
    cenarios = [
        r.calcular(
            r.Regime.LUCRO_REAL,
            [r.TributoRegime(t) for t in ("IPI", "ICMS", "FCP", "ICMS_ST", "PIS", "COFINS")],
            r.Operacao(valor_produto=Decimal("1000.00")),
            ipi=r.ParamIpi(aliquota=Decimal("10")),
            icms=r.ParamIcms(
                origem="0", aliquota=Decimal("18"), reducao_base=Decimal("33.33"), ipi_na_base=False
            ),
            fcp=r.ParamFcp(aliquota=Decimal("2"), aliquota_st=Decimal("2")),
            icms_st=r.ParamSt(
                mva=Decimal("40"),
                aliquota_interna_destino=Decimal("18"),
                reducao_base=Decimal("10"),
            ),
        ),
        r.calcular(
            r.Regime.LUCRO_PRESUMIDO,
            [r.TributoRegime(t) for t in ("ICMS", "DIFAL", "PIS", "COFINS", "IBS", "CBS")],
            r.Operacao(valor_produto=Decimal("1000.00")),
            icms=r.ParamIcms(origem="0", aliquota=Decimal("12")),
            difal=r.ParamDifal(
                metodo=r.MetodoDifal.BASE_UNICA,
                aliquota_interna_destino=Decimal("18"),
                aliquota_fcp_destino=Decimal("2"),
            ),
            pis_cofins=r.ParamPisCofins(excluir_icms=False),
            ibs_cbs=r.ParamIbsCbs(data_fato_gerador=date(2026, 12, 13)),
        ),
        r.calcular(
            r.Regime.LUCRO_REAL,
            [r.TributoRegime.ICMS, r.TributoRegime.DIFAL],
            r.Operacao(valor_produto=Decimal("1000.00")),
            icms=r.ParamIcms(origem="0", aliquota=Decimal("12")),
            difal=r.ParamDifal(
                metodo=r.MetodoDifal.BASE_UNICA,
                aliquota_interna_destino=Decimal("18"),
                aliquota_fcp_destino=Decimal("0"),
                reducao_base_destino=Decimal("10"),
            ),
        ),
        r.calcular(
            r.Regime.LUCRO_PRESUMIDO,
            [r.TributoRegime.ISS],
            r.Operacao(valor_produto=Decimal("100.00")),
            iss=r.ParamIss(aliquota=Decimal("2")),
        ),
        r.calcular(
            r.Regime.SIMPLES_NACIONAL,
            [r.TributoRegime.ICMS_ST, r.TributoRegime.FCP],
            r.Operacao(valor_produto=Decimal("1000.00")),
            icms=r.ParamIcms(origem="0", aliquota=Decimal("12")),
            icms_st=r.ParamSt(mva=Decimal("40"), aliquota_interna_destino=Decimal("18")),
            fcp=r.ParamFcp(aliquota_st=Decimal("2")),
            simples=r.ParamSimples(permite_credito=True, aliquota_credito=Decimal("1.25")),
        ),
        r.calcular(
            r.Regime.SIMPLES_NACIONAL,
            [r.TributoRegime.DIFAL],
            r.Operacao(valor_produto=Decimal("1000.00")),
            icms=r.ParamIcms(origem="0", aliquota=Decimal("12")),
            difal=r.ParamDifal(
                hipotese=r.HipoteseDifal.ENTRADA_DE_OUTRA_UF,
                metodo=r.MetodoDifal.BASE_UNICA,
                aliquota_interna_destino=Decimal("18"),
                aliquota_fcp_destino=Decimal("0"),
            ),
        ),
    ]
    vistas: dict[str, set[str]] = {}
    for resultado in cenarios:
        for linha in resultado.linhas:
            if linha.reducao_base is None:
                continue
            assert linha.reducao_base.as_tuple().exponent == -4, (linha.tributo, linha.reducao_base)
            vistas.setdefault(linha.tributo, set()).add(str(linha.reducao_base))
    assert set(vistas) == {
        "IPI",
        "ICMS",
        "FCP",
        "ICMS_ST",
        "FCP_ST",
        "PIS",
        "COFINS",
        "DIFAL",
        "FCP_UF_DESTINO",
        "IBS",
        "CBS",
        "ISS",
        "CREDITO_ICMS_SN",
    }
    assert vistas["ICMS"] == {"33.3300", "0.0000"}
    assert vistas["ICMS_ST"] == {"10.0000", "0.0000"}
    assert vistas["DIFAL"] == {"0.0000", "10.0000"}
