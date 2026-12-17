"""NFGás bloco (c), parte estrutural: `gVolContrat` e `gProcRef`, pela rota real e no XSD oficial.

Fonte: MOC NFGas 1.00g Anexo I, campos 84 a 87 (`gVolContrat`, 0 a 20, `nContrat` único), 113 (`prod/gMedicao/nContrat`,
referência ao volume) e 332 a 339 (`gProcRef`: valores do item sem a influência do processo, 1 a 10 `gProc`). O Anexo
não traz regra G de cálculo para os dois: o motor confere a estrutura, a unicidade e a referência, e o `gProcRef` não
entra nos totais.
"""

from __future__ import annotations

import pytest
from lxml import etree

from tests import nfgas_comum as c
from tests.test_nfgas_rotas_v1 import NS, _pedido
from tests.verificacao_xmldsig import erros_xsd

VOLUMES = [
    {"nContrat": "01", "tpVolContrat": "1", "qUnidContrat_dec": "1000"},
    {"nContrat": "20", "tpVolContrat": "4", "qUnidContrat_dec": "250.5"},
]
PROCESSO = {
    "vItem_dec": "2.5",
    "qFaturada_dec": "100",
    "vProd_cents": 25000,
    "indDevolucao": "1",
    "gIBSCBS": {"vBC_cents": 25000, "vIBSUF_cents": 25, "vIBSMun_cents": 0, "vCBS_cents": 225},
    "gProc": [
        {"tpProc": "2", "nProcesso": "0001234-56.2026.8.21.0001"},
        {"tpProc": "5", "nProcesso": "P-9"},
    ],
}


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


async def _gerar(cliente, tenant, documento):
    return await cliente.post(
        "/v1/nfgas", json=_pedido(documento=documento), headers=tenant["cabecalho"]
    )


async def test_volumes_contratados_e_processo_referenciado_vao_ao_xml_na_ordem_do_xsd(
    cliente, tenant
) -> None:
    documento = c.documento()
    documento["gVolContrat"] = VOLUMES
    documento["det"][0]["prod"]["gMedicao"]["nContrat"] = "20"
    documento["det"][0]["gProcRef"] = PROCESSO

    resposta = await _gerar(cliente, tenant, documento)

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []
    inf = etree.fromstring(resposta.content).find(f"{NS}infNFGas")
    filhos = [etree.QName(f).localname for f in inf]
    assert filhos.index("instalacao") < filhos.index("gVolContrat") < filhos.index("gMed")
    volumes = inf.findall(f"{NS}gVolContrat")
    assert [(v.attrib["nContrat"], v.findtext(f"{NS}qUnidContrat")) for v in volumes] == [
        ("01", "1000.00"),
        ("20", "250.50"),
    ]
    assert inf.findtext(f"{NS}det/{NS}gNormal/{NS}prod/{NS}gMedicao/{NS}nContrat") == "20"
    normal = inf.find(f"{NS}det/{NS}gNormal")
    assert [etree.QName(f).localname for f in normal] == ["gTarif", "prod", "imposto", "gProcRef"]
    ref = normal.find(f"{NS}gProcRef")
    assert [etree.QName(f).localname for f in ref] == [
        "vItem",
        "qFaturada",
        "vProd",
        "indDevolucao",
        "gIBSCBS",
        "gProc",
        "gProc",
    ]
    # O processo é só referência: o total da nota não muda.
    assert inf.findtext(f"{NS}total/{NS}vProd") == "250.00"


async def test_processo_minimo_sem_ibscbs_nem_devolucao(cliente, tenant) -> None:
    documento = c.documento()
    documento["det"][0]["gProcRef"] = {
        "vItem_dec": "2.5",
        "qFaturada_dec": "100",
        "vProd_cents": 25000,
        "gProc": [{"tpProc": "0", "nProcesso": "ADM-1"}],
    }

    resposta = await _gerar(cliente, tenant, documento)

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []


def _contrato_repetido(d: dict) -> None:
    d["gVolContrat"] = [VOLUMES[0], dict(VOLUMES[0])]


def _referencia_inexistente(d: dict) -> None:
    d["gVolContrat"] = [VOLUMES[0]]
    d["det"][0]["prod"]["gMedicao"]["nContrat"] = "02"


def _referencia_sem_volume(d: dict) -> None:
    d["det"][0]["prod"]["gMedicao"]["nContrat"] = "01"


@pytest.mark.parametrize(
    ("mudar", "trecho"),
    [
        (_contrato_repetido, "nContrat repetido"),
        (_referencia_inexistente, "existir em gVolContrat"),
        (_referencia_sem_volume, "existir em gVolContrat"),
    ],
)
async def test_regras_de_coerencia_recusam_antes_de_numerar(cliente, tenant, mudar, trecho) -> None:
    documento = c.documento()
    mudar(documento)

    recusado = await _gerar(cliente, tenant, documento)

    assert recusado.status_code == 422, recusado.text
    assert recusado.json()["codigo"] == "REGRA_LEIAUTE" and trecho in recusado.text


@pytest.mark.parametrize(
    "mudar",
    [
        lambda d: d.update(gVolContrat=VOLUMES[:1] * 21),
        lambda d: d.update(gVolContrat=[{**VOLUMES[0], "nContrat": "21"}]),
        lambda d: d.update(gVolContrat=[{**VOLUMES[0], "tpVolContrat": "5"}]),
        lambda d: d["det"][0].update(gProcRef={**PROCESSO, "gProc": []}),
        lambda d: d["det"][0].update(gProcRef={**PROCESSO, "gProc": PROCESSO["gProc"][:1] * 11}),
        lambda d: d["det"][0].update(
            gProcRef={**PROCESSO, "gProc": [{"tpProc": "6", "nProcesso": "x"}]}
        ),
    ],
    ids=[
        "21-volumes",
        "ncontrat-21",
        "tipo-5",
        "sem-processo",
        "11-processos",
        "tipo-de-processo-6",
    ],
)
async def test_estrutura_fora_do_xsd_recusada_na_entrada(cliente, tenant, mudar) -> None:
    documento = c.documento()
    mudar(documento)

    recusado = await _gerar(cliente, tenant, documento)

    # Barrado na entrada (esquema do pedido), antes de montar o XML: não é recusa do XSD (REGRA_LEIAUTE).
    assert recusado.status_code == 422, recusado.text
    assert recusado.json().get("codigo") != "REGRA_LEIAUTE"
