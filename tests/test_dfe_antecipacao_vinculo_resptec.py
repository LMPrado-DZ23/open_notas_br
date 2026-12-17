"""NFGás e NFAg: fornecimento de pagamento antecipado (tpPagAnt 3), vinculação de pagamento na emissão e gRespTec.

Fontes:
- NT 2026.002 v1.00 §9 da NFGás (pp. 11-15) e §6 da NFAg (pp. 10-14): `tpPagAnt` 3 com `gPagAntecipado/chDFePagAnt`
  por item e o cClassTrib 820008 ("tributação realizada em fatura anterior", p. 11 da NFGás); regras 1026, 1027,
  1030, 1036, 1020 e 1046. Ficam com o autorizador as que pedem a tabela de cClass ou a nota antecipada na base dele
  (1028, 1029, 1031 a 1035, 1037 e 1038);
- NT 2026.001 v1.01 §2 dos dois documentos (pp. 5-6): `pgtoVinc` na emissão, regras 01 (1001, CNPJ do recebedor) e
  02 (1003, meio de pagamento da IT 2026.001 v1.01, p. 3: 15, 17, 18, 20, 23 e 24);
- Anexo I, `gRespTec` (NFGás campos 424 a 431; NFAg 312 a 319): CNPJ, contato, e-mail e telefone do responsável
  técnico do tenant (`/v1/me/responsavel-tecnico`). O `idCSRT`/`hashCSRT` ficam fora: o Anexo diz "Implementação em
  futura NT" e o `idCSRT` destes leiautes tem 3 dígitos (o da NF-e tem 2).
"""

from __future__ import annotations

from datetime import datetime

import pytest
from app.core.catalogo_erros import ErroDeCliente
from app.nfag import pedido as pedido_ag
from app.nfgas import pedido as pedido_gas
from lxml import etree

from notasbr.chave import montar_chave
from tests import nfag_comum as ag
from tests import nfgas_comum as gas
from tests.test_fase2_certificado import CNPJ
from tests.verificacao_xmldsig import erros_xsd

NS_GAS = "{http://www.portalfiscal.inf.br/nfgas}"
NS_AG = "{http://www.portalfiscal.inf.br/nfag}"
RT = {"cnpj": CNPJ, "contato": "Contato", "email": "rt@exemplo.invalid", "fone": "62999990000"}
PAGAMENTO = {
    "nPag": 1,
    "idTransacao": "TX-0001",
    "tpMeioPgto": "15",
    "CNPJReceb": CNPJ,
    "CNPJBasePSP": "12345678",
}


def _chave(modelo: str, *, cnpj: str = CNPJ, numero: int = 3) -> str:
    return montar_chave(
        c_uf="43", aamm="2611", cnpj=cnpj, modelo=modelo, serie=1, numero=numero, c_nf="01234567"
    )


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant_gas(cliente, sessao_db, transporte_falso):
    dados = await gas.tenant_nfgas(cliente, sessao_db)
    await gas.cadastrar_endpoints(sessao_db)
    return dados


@pytest.fixture
async def tenant_ag(cliente, sessao_db, transporte_falso):
    dados = await ag.tenant_nfag(cliente, sessao_db)
    await ag.cadastrar_endpoints(sessao_db)
    return dados


def _fornecimento(modulo, modelo: str) -> dict:
    """Item que entrega o serviço já pago: aponta a nota de antecipação e leva o cClassTrib 820008, sem gIBSCBS."""
    documento = modulo.documento()
    documento["ide"]["tpPagAnt"] = "3"
    item = documento["det"][0]
    item["prod"]["gPagAntecipado"] = {"chDFePagAnt": _chave(modelo), "nItemPagAnt": "1"}
    item["imposto"]["IBSCBS"] = {"CST": "820", "cClassTrib": "820008"}
    documento["total"]["IBSCBSTot"] = {
        "vBCIBSCBS_cents": 0,
        "vIBSUF_cents": 0,
        "vIBSMun_cents": 0,
        "vIBS_cents": 0,
        "vCBS_cents": 0,
    }
    return documento


async def _gerar(cliente, tenant, modelo: str, documento: dict):
    modulo = gas if modelo == "nfgas" else ag
    corpo = {"serie": 1, "dhEmi": gas.DH_EMI, "emitente": modulo.emitente(), "documento": documento}
    return await cliente.post(f"/v1/{modelo}", json=corpo, headers=tenant["cabecalho"])


def _filhos(no) -> list[str]:
    return [etree.QName(f).localname for f in no]


async def test_nfgas_fornecimento_de_pagamento_antecipado(cliente, tenant_gas) -> None:
    resposta = await _gerar(cliente, tenant_gas, "nfgas", _fornecimento(gas, "76"))

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []
    inf = etree.fromstring(resposta.content).find(f"{NS_GAS}infNFGas")
    assert inf.findtext(f"{NS_GAS}ide/{NS_GAS}tpPagAnt") == "3"
    prod = inf.find(f"{NS_GAS}det/{NS_GAS}gNormal/{NS_GAS}prod")
    assert _filhos(prod)[-1] == "gPagAntecipado"
    assert prod.findtext(f"{NS_GAS}gPagAntecipado/{NS_GAS}nItemPagAnt") == "1"


async def test_nfag_fornecimento_de_pagamento_antecipado(cliente, tenant_ag) -> None:
    resposta = await _gerar(cliente, tenant_ag, "nfag", _fornecimento(ag, "75"))

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfag-1.00/nfag_v1.00.xsd") == []
    inf = etree.fromstring(resposta.content).find(f"{NS_AG}infNFAg")
    assert inf.findtext(f"{NS_AG}ide/{NS_AG}tpPagAnt") == "3"
    assert inf.findtext(f"{NS_AG}det/{NS_AG}prod/{NS_AG}gPagAntecipado/{NS_AG}chDFePagAnt") == (
        _chave("75")
    )


def _sem_tipo(d: dict) -> None:
    d["ide"].pop("tpPagAnt")


def _sem_grupo(d: dict) -> None:
    d["det"][0]["prod"].pop("gPagAntecipado")


def _chave_de(modelo: str, **extra):
    def mudar(d: dict) -> None:
        d["det"][0]["prod"]["gPagAntecipado"]["chDFePagAnt"] = _chave(modelo, **extra)

    return mudar


def _deducao(d: dict) -> None:
    d["det"][0]["prod"]["cClass"] = "5001001"


def _repetida(d: dict) -> None:
    from copy import deepcopy

    d["det"].append(deepcopy(d["det"][0]))
    d["det"][1]["prod"].pop("gMedicao", None)
    d["total"]["vProd_cents"] = 50000
    d["total"]["vNF_cents"] = 50000


@pytest.mark.parametrize(
    ("mudar", "trecho"),
    [
        pytest.param(_sem_tipo, "rejeição 1026", id="1026"),
        pytest.param(_sem_grupo, "rejeição 1027", id="1027"),
        pytest.param(_chave_de("75"), "rejeição 1030) [Motivo: modelo diferente de 76", id="1030"),
        pytest.param(_deducao, "rejeição 1036", id="1036"),
        pytest.param(
            _chave_de("76", cnpj="11444777000161"),
            "regra 014 (rejeição 1020): a nota de antecipação tem de ser do CNPJ-base do emitente",
            id="1020",
        ),
        pytest.param(
            _repetida,
            "regra 015 (rejeição 1046): o par chave e nItemPagAnt não pode se repetir",
            id="1046",
        ),
    ],
)
async def test_nfgas_antecipacao_recusada(cliente, tenant_gas, mudar, trecho) -> None:
    documento = _fornecimento(gas, "76")
    mudar(documento)

    recusado = await _gerar(cliente, tenant_gas, "nfgas", documento)

    assert recusado.status_code == 422, recusado.text
    assert trecho in recusado.text


async def test_nfag_antecipacao_sem_tipo_recusada(cliente, tenant_ag) -> None:
    documento = _fornecimento(ag, "75")
    documento["ide"].pop("tpPagAnt")

    recusado = await _gerar(cliente, tenant_ag, "nfag", documento)

    assert recusado.status_code == 422, recusado.text
    assert "rejeição 1026" in recusado.text


@pytest.mark.parametrize(
    ("modelo", "modulo", "ns", "xsd", "depois"),
    [
        ("nfgas", gas, NS_GAS, "nfgas-1.00/nfgas_v1.00.xsd", "gFat"),
        ("nfag", ag, NS_AG, "nfag-1.00/nfag_v1.00.xsd", "gFat"),
    ],
)
async def test_vinculacao_de_pagamento_na_emissao(
    cliente, tenant_gas, tenant_ag, modelo, modulo, ns, xsd, depois
) -> None:
    tenant = tenant_gas if modelo == "nfgas" else tenant_ag
    documento = modulo.documento()
    documento["pgtoVinc"] = {
        "pgto": [dict(PAGAMENTO), {**PAGAMENTO, "nPag": 2, "idTransacao": "TX-2"}]
    }

    resposta = await _gerar(cliente, tenant, modelo, documento)

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, xsd) == []
    inf = etree.fromstring(resposta.content)[0]
    nomes = _filhos(inf)
    assert (
        nomes.index("pgtoVinc") == nomes.index("total") + 1
        and nomes[nomes.index("pgtoVinc") + 1] == depois
    )
    pgto = inf.find(f"{ns}pgtoVinc/{ns}pgto")
    assert pgto.attrib == {"nPag": "1", "idTransacao": "TX-0001"}
    assert _filhos(pgto) == ["tpMeioPgto", "CNPJReceb", "CNPJBasePSP"]


@pytest.mark.parametrize(
    ("mudanca", "trecho"),
    [
        pytest.param({"tpMeioPgto": "01"}, "rejeição 1003", id="1003"),
        pytest.param({"CNPJReceb": "11222333000180"}, "rejeição 1001", id="1001"),
    ],
)
async def test_vinculacao_na_emissao_recusada(cliente, tenant_gas, mudanca, trecho) -> None:
    documento = gas.documento()
    documento["pgtoVinc"] = {"pgto": [{**PAGAMENTO, **mudanca}]}

    recusado = await _gerar(cliente, tenant_gas, "nfgas", documento)

    assert recusado.status_code == 422, recusado.text
    assert trecho in recusado.text and "[nPag: 001]" in recusado.text


@pytest.mark.parametrize(
    ("ambiente", "dia", "recusa"),
    [
        ("homologacao", "2026-04-05", "06/04/2026 no tpAmb 2"),
        ("homologacao", "2026-04-06", None),
        ("simulacao", "2026-04-06", None),
        ("producao", "2026-05-03", "04/05/2026 no tpAmb 1"),
        ("producao", "2026-05-04", None),
    ],
)
@pytest.mark.parametrize("modelo", ["nfag", "nfgas"])
def test_vinculacao_na_emissao_segue_o_cronograma_do_ambiente(
    modelo, ambiente, dia, recusa
) -> None:
    """NT 2026.001 v1.01, cronograma (p. 3): homologação em 06/04/2026 e produção em 04/05/2026."""
    modulo, pedido, emitente, entrada = (
        (ag, pedido_ag, pedido_ag.EmitenteNFAgIn, pedido_ag.DocumentoNFAgIn)
        if modelo == "nfag"
        else (gas, pedido_gas, pedido_gas.EmitenteNFGasIn, pedido_gas.DocumentoNFGasIn)
    )
    documento = modulo.documento()
    documento["pgtoVinc"] = {"pgto": [dict(PAGAMENTO)]}

    def conferir() -> None:
        pedido.conferir(
            emitente.model_validate(modulo.emitente()),
            entrada.model_validate(documento),
            dh_emissao=datetime.fromisoformat(f"{dia}T12:00:00-03:00"),
            ambiente=ambiente,
        )

    if recusa is None:
        conferir()
        return
    with pytest.raises(ErroDeCliente) as erro:
        conferir()
    assert recusa in str(erro.value.detalhe)


async def test_vinculacao_com_numerador_repetido_e_recusada(cliente, tenant_gas) -> None:
    documento = gas.documento()
    documento["pgtoVinc"] = {"pgto": [dict(PAGAMENTO), {**PAGAMENTO, "idTransacao": "TX-2"}]}

    recusado = await _gerar(cliente, tenant_gas, "nfgas", documento)

    assert recusado.status_code == 422, recusado.text
    assert "nPag repetido (chave única do XSD)" in recusado.text


@pytest.mark.parametrize(
    ("modelo", "modulo", "ns"),
    [("nfgas", gas, NS_GAS), ("nfag", ag, NS_AG)],
)
async def test_responsavel_tecnico_do_tenant_sai_no_grupo(
    cliente, tenant_gas, tenant_ag, modelo, modulo, ns
) -> None:
    tenant = tenant_gas if modelo == "nfgas" else tenant_ag
    gravado = await cliente.put("/v1/me/responsavel-tecnico", json=RT, headers=tenant["cabecalho"])
    assert gravado.status_code == 200, gravado.text

    resposta = await _gerar(cliente, tenant, modelo, modulo.documento())

    assert resposta.status_code == 200, resposta.text
    inf = etree.fromstring(resposta.content)[0]
    assert _filhos(inf)[-1] == "gRespTec"
    assert [(etree.QName(f).localname, f.text) for f in inf.find(f"{ns}gRespTec")] == [
        ("CNPJ", CNPJ),
        ("xContato", "Contato"),
        ("email", "rt@exemplo.invalid"),
        ("fone", "62999990000"),
    ]
