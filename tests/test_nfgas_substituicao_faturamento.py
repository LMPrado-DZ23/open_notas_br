"""NFGás de substituição (finNFGas 3, gSub) e faturamento agregado e agregador (tpFat 2 e 3), pela rota real.

Fontes: MOC NFGas 1.00g Anexo I: G36 a G45 (substituição, pp. 8-9), G46 a G50 (tipo de faturamento e NFGás anterior,
p. 9), G166 (vTotDFe do agregador, p. 22) e G167 a G170 (fatura e agência por tipo de faturamento, p. 23); NT 2026.004
v1.02 da NFGás §5 (vTotDFe = soma de gAgregadora/vTotDFe no agregador, p. 9) e a observação dos totais (p. 20: no
agregador, todos os totais zerados e vNF = vTotDFe = soma dos itens). Anexo II v1.00a §2.4 (DANFGas da substituta: número,
chave e motivo da substituição). Ficam com o autorizador as regras que dependem da base dele (G39 a G42, G44, G45, G55,
G59 e G60).
"""

from __future__ import annotations

import pytest
from app.danfe import gerar as gerar_representacao
from lxml import etree

from notasbr.chave import montar_chave
from tests import nfgas_comum as c
from tests.golden_pdf import texto_normalizado
from tests.idempotencia_comum import com_chave
from tests.test_fase2_certificado import CNPJ
from tests.test_nfgas_rotas_v1 import NS, _pedido
from tests.verificacao_xmldsig import erros_xsd


def _chave(*, modelo: str = "76", aamm: str = "2611", cnpj: str = CNPJ, numero: int = 7) -> str:
    return montar_chave(
        c_uf="43", aamm=aamm, cnpj=cnpj, modelo=modelo, serie=1, numero=numero, c_nf="01234567"
    )


SUBSTITUIDA = _chave()
AGREGADA_1 = _chave(numero=8)
AGREGADA_2 = _chave(numero=9)


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_nfgas(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


def _substituta(**g_sub) -> dict:
    documento = c.documento()
    documento["ide"]["finNFGas"] = "3"
    documento["gSub"] = g_sub or {"chNFGas": SUBSTITUIDA, "motSub": "01"}
    return documento


def _agregada() -> dict:
    documento = c.documento()
    documento["ide"]["tpFat"] = "2"
    documento.pop("gFat")
    return documento


def _agregadora() -> dict:
    documento = c.documento()
    documento["ide"]["tpFat"] = "3"
    documento.pop("gAgencia")
    documento.pop("gMed")
    documento["det"] = [
        {
            "chNFGasAnt": AGREGADA_1,
            "nItemAnt": "3",
            "gAgregadora": {"cClass": "0600101", "vTotDFe_cents": 25000},
        },
        {"chNFGasAnt": AGREGADA_2, "gAgregadora": {"cClass": "0600101", "vTotDFe_cents": 12550}},
    ]
    documento["total"] = {
        "vProd_cents": 0,
        "ICMSTot": {"vBC_cents": 0, "vICMS_cents": 0, "vICMSDeson_cents": 0, "vFCP_cents": 0},
        "vCOFINS_cents": 0,
        "vPIS_cents": 0,
        "vTxReg_cents": 0,
        "vNF_cents": 37550,
        "IBSCBSTot": {
            "vBCIBSCBS_cents": 0,
            "vIBSUF_cents": 0,
            "vIBSMun_cents": 0,
            "vIBS_cents": 0,
            "vCBS_cents": 0,
        },
        "vTotDFe_cents": 37550,
    }
    return documento


async def _gerar(cliente, tenant, documento):
    return await cliente.post(
        "/v1/nfgas", json=_pedido(documento=documento), headers=tenant["cabecalho"]
    )


def _filhos(no) -> list[str]:
    return [etree.QName(f).localname for f in no]


async def test_substituta_de_nfgas_sai_no_xsd_e_no_danfgas(cliente, tenant) -> None:
    resposta = await _gerar(cliente, tenant, _substituta())

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []
    inf = etree.fromstring(resposta.content).find(f"{NS}infNFGas")
    assert inf.findtext(f"{NS}ide/{NS}finNFGas") == "3"
    assert _filhos(inf)[:6] == ["ide", "emit", "dest", "instalacao", "gSub", "gMed"]
    assert _filhos(inf.find(f"{NS}gSub")) == ["chNFGas", "motSub"]
    texto = " ".join(
        texto_normalizado(gerar_representacao("nfgas", resposta.content, formato="danfgas")).split()
    )
    assert f"Chave da NF substituída: {SUBSTITUIDA}" in texto
    assert "Nº nota fiscal substituída: 7" in texto and "Motivo da substituição: 01" in texto


async def test_substituta_de_nota_em_papel(cliente, tenant) -> None:
    documento = _substituta(
        gNF={
            "CNPJ": CNPJ,
            "serie": "A1",
            "nNF": "123",
            "CompetEmis": "202610",
            "CompetApur": "202610",
            "hash115": "A" * 43 + "=",
        },
        motSub="03",
    )

    resposta = await _gerar(cliente, tenant, documento)

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []
    gnf = etree.fromstring(resposta.content).find(f"{NS}infNFGas/{NS}gSub/{NS}gNF")
    assert _filhos(gnf) == ["CNPJ", "serie", "nNF", "CompetEmis", "CompetApur", "hash115"]
    texto = " ".join(
        texto_normalizado(gerar_representacao("nfgas", resposta.content, formato="danfgas")).split()
    )
    assert "NF EM PAPEL 123 SÉRIE A1" in texto.upper()


async def test_agregada_sem_fatura(cliente, tenant) -> None:
    resposta = await _gerar(cliente, tenant, _agregada())

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []
    inf = etree.fromstring(resposta.content).find(f"{NS}infNFGas")
    assert inf.find(f"{NS}gFat") is None and inf.find(f"{NS}gAgencia") is not None


async def test_agregadora_soma_as_agregadas_no_vnf_e_no_vtotdfe(cliente, tenant) -> None:
    resposta = await _gerar(cliente, tenant, _agregadora())

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []
    inf = etree.fromstring(resposta.content).find(f"{NS}infNFGas")
    det = inf.findall(f"{NS}det")
    assert det[0].attrib == {"nItem": "1", "chNFGasAnt": AGREGADA_1, "nItemAnt": "3"}
    assert _filhos(det[0]) == ["gAgregadora"] and "nItemAnt" not in det[1].attrib
    assert inf.findtext(f"{NS}total/{NS}vNF") == "375.50"
    assert inf.findtext(f"{NS}total/{NS}vTotDFe") == "375.50"
    assert inf.findtext(f"{NS}total/{NS}vProd") == "0.00"
    assert inf.find(f"{NS}gAgencia") is None
    texto = " ".join(
        texto_normalizado(gerar_representacao("nfgas", resposta.content, formato="danfgas")).split()
    )
    # A chave quebra dentro da coluna da descrição.
    assert f"NFGÁSAGREGADA{AGREGADA_1}" in texto.upper().replace(" ", "")
    assert "TOTAL 375,50" in texto


def _sem_gsub(d: dict) -> None:
    d.pop("gSub")


def _gsub_na_normal(d: dict) -> None:
    d["ide"]["finNFGas"] = "0"


def _chave_substituida(chave: str):
    def mudar(d: dict) -> None:
        d["gSub"]["chNFGas"] = chave

    return mudar


def _papel_de_outro_cnpj(d: dict) -> None:
    d["gSub"] = {
        "gNF": {
            "CNPJ": "99888777000190",
            "serie": "1",
            "nNF": "5",
            "CompetEmis": "202610",
            "CompetApur": "202610",
        },
        "motSub": "02",
    }


SUBSTITUICAO = [
    pytest.param(_sem_gsub, "G36 (rejeição 411", id="g36"),
    pytest.param(_gsub_na_normal, "G37 (rejeição 412", id="g37"),
    pytest.param(
        _chave_substituida(SUBSTITUIDA[:43] + str((int(SUBSTITUIDA[43]) + 1) % 10)),
        "dígito verificador inválido",
        id="g38-dv",
    ),
    pytest.param(_chave_substituida(_chave(modelo="75")), "modelo diferente de 76", id="g38-mod"),
    pytest.param(_chave_substituida(_chave(aamm="2512")), "ano anterior a 2026", id="g38-ano"),
    pytest.param(
        _chave_substituida(_chave(cnpj="11444777000161")), "G43 (rejeição 221", id="g43-chave"
    ),
    pytest.param(_papel_de_outro_cnpj, "G43 (rejeição 221", id="g43-papel"),
]


@pytest.mark.parametrize(("mudar", "trecho"), SUBSTITUICAO)
async def test_substituicao_recusada(cliente, tenant, mudar, trecho) -> None:
    documento = _substituta()
    mudar(documento)

    recusado = await _gerar(cliente, tenant, documento)

    assert recusado.status_code == 422, recusado.text
    assert trecho in recusado.text


async def test_gsub_com_as_duas_origens_e_recusado_na_entrada(cliente, tenant) -> None:
    documento = _substituta()
    documento["gSub"]["gNF"] = {
        "CNPJ": CNPJ,
        "serie": "1",
        "nNF": "5",
        "CompetEmis": "202610",
        "CompetApur": "202610",
    }

    recusado = await _gerar(cliente, tenant, documento)

    assert recusado.status_code == 422, recusado.text
    assert "exatamente um de chNFGas e gNF" in recusado.text


def _agregada_com_fatura(d: dict) -> None:
    d["gFat"] = c.documento()["gFat"]


def _agregada_sem_agencia(d: dict) -> None:
    d.pop("gAgencia")


def _agregadora_sem_fatura(d: dict) -> None:
    d.pop("gFat")


def _agregadora_com_agencia(d: dict) -> None:
    d["gAgencia"] = c.documento()["gAgencia"]


def _agregadora_com_item_normal(d: dict) -> None:
    d["det"].append(c.item())


def _agregadora_sem_chave(d: dict) -> None:
    d["det"][0].pop("chNFGasAnt")


def _agregadora_com_chave_invalida(d: dict) -> None:
    d["det"][0]["chNFGasAnt"] = _chave(modelo="75")


def _agregadora_vnf_errado(d: dict) -> None:
    d["total"]["vNF_cents"] = 37551


def _normal_com_agregadora(d: dict) -> None:
    d["det"].append(_agregadora()["det"][0])


FATURAMENTO = [
    pytest.param(_agregada, _agregada_com_fatura, "G168 (rejeição 273", id="g168"),
    pytest.param(_agregada, _agregada_sem_agencia, "G169 (rejeição 271", id="g169"),
    pytest.param(_agregadora, _agregadora_sem_fatura, "G167 (rejeição 270", id="g167"),
    pytest.param(_agregadora, _agregadora_com_agencia, "G170 (rejeição 272", id="g170"),
    pytest.param(_agregadora, _agregadora_com_item_normal, "G47 (rejeição 531", id="g47"),
    pytest.param(_agregadora, _agregadora_sem_chave, "G49 (rejeição 266", id="g49"),
    pytest.param(_agregadora, _agregadora_com_chave_invalida, "G50 (rejeição 242", id="g50"),
    pytest.param(_agregadora, _agregadora_vnf_errado, "total.vNF_cents", id="vnf-agregadora"),
    pytest.param(c.documento, _normal_com_agregadora, "G46 (rejeição 516", id="g46"),
]


@pytest.mark.parametrize(("base", "mudar", "trecho"), FATURAMENTO)
async def test_faturamento_recusado(cliente, tenant, base, mudar, trecho) -> None:
    documento = base()
    mudar(documento)

    recusado = await _gerar(cliente, tenant, documento)

    assert recusado.status_code == 422, recusado.text
    assert trecho in recusado.text


async def test_finalidade_e_faturamento_fora_do_xsd_sao_recusados_na_entrada(
    cliente, tenant
) -> None:
    for campo, valor in (("finNFGas", "4"), ("tpFat", "4")):
        documento = c.documento()
        documento["ide"][campo] = valor

        recusado = await _gerar(cliente, tenant, documento)

        assert recusado.status_code == 422, recusado.text
        assert campo in recusado.text


async def test_substituta_nao_sai_em_contingencia_offline(cliente, tenant) -> None:
    """G08 (rejeição 419, p. 6): a emissão off-line só vale para a NFGás normal (finNFGas 0)."""
    from tests.test_contingencia_nfgas import CONTINGENCIA, EMISSAO

    recusado = await cliente.post(
        "/v1/nfgas/emitir",
        json={
            "dhEmi": EMISSAO,
            "emitente": c.emitente(),
            "documento": _substituta(),
            "tipo_emissao": "2",
            "contingencia": CONTINGENCIA,
        },
        headers=com_chave(tenant["cabecalho"]),
    )

    assert recusado.status_code == 422, recusado.text
    assert "G08 (rejeição 419" in recusado.text


@pytest.mark.parametrize(
    ("mudar", "motivo"),
    [
        (lambda k: k[:4] + "13" + k[6:], "mês inválido"),
        (lambda k: k[:25] + "000000000" + k[34:], "número zerado"),
        (lambda k: k[:34] + "9" + k[35:], "tipo de emissão inválido"),
        (lambda k: "99" + k[2:], "UF inválida"),
        (lambda k: k[:6] + "00000000000000" + k[20:], "CNPJ zerado ou inválido"),
        (lambda k: k, None),
    ],
)
def test_motivos_da_chave_na_ordem_das_regras(mudar, motivo) -> None:
    """Motivos da rejeição da chave (Anexo I, G38/G50): o primeiro que falha; o DV só depois dos campos."""
    from app.dfe_servicos.leiaute import motivo_da_chave

    assert motivo_da_chave(mudar(SUBSTITUIDA), modelo="76", ano_minimo=2026, ano_atual=2026) == (
        motivo
    )
