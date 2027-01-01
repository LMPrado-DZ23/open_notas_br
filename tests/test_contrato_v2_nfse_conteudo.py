"""NFS-e nacional pelo `/v2` com o conteúdo fiscal no pedido (ONB-010, 013, 014, 120, 122, 123 e 124).

Pela rota, com PostgreSQL real e um só dublê da SEFIN para o teste inteiro: o que se confere é a DPS que saiu para ele.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta
from typing import Any

import pytest
from app.core.fiscal import hoje_em_brasilia
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant, TenantFiscalConfig
from app.db.session import obter_sessionmaker
from app.nfse.adapter import RespostaEmissao, SefinMockAdapter
from app.nfse.constants import FUSO_BR, VersaoLeiaute
from app.nfse.errors import ErroSefin, MensagemSefin, TipoErroFiscal
from app.nfse.leiaute import versao_do_xml
from app.nfse.resiliencia import registro_padrao
from lxml import etree
from sqlalchemy import select, update

from tests.contrato_v2_nfse_comum import CNPJ, MUNICIPIO, corpo
from tests.contrato_v2_transportes_comum import contar, referencia
from tests.nfe_comum import tenant_com_escopo
from tests.test_contrato_v2_nfse import pedido as corpo_obsoleto
from tests.test_integracoes import cabecalho, pronto
from tests.test_nfse_leiaute_102 import _erros, _schema

__all__ = ["pronto"]

BASE = "/v2/nfse-nacional/documentos"
NBS = "101011100"


@pytest.fixture
async def tenant(cliente) -> dict[str, Any]:
    dados = await tenant_com_escopo(cliente)
    return {**dados["tenant"], "api_key": dados["cabecalho"]["X-API-Key"]}


@pytest.fixture
def sefin(monkeypatch) -> SefinMockAdapter:
    registro_padrao.resetar()
    duble = SefinMockAdapter(AmbienteFiscal.HOMOLOGACAO)
    for modulo in (
        "app.api.v1.emissoes",
        "app.api.v1.emissoes_substituicao",
        "app.api.v2.nfse",
    ):
        monkeypatch.setattr(f"{modulo}.SefinMockAdapter", lambda *_a, **_k: duble)
    return duble


@pytest.fixture
async def normal(pronto, sefin, sessao_db) -> dict[str, Any]:
    """Tenant não optante, com a configuração fiscal cheia de tributos que o pedido não traz."""
    await sessao_db.execute(
        update(TenantFiscalConfig).values(
            simples_nacional=False,
            regime_inicio=None,
            codigo_tributacao_nacional="170101",
            inscricao_municipal="998877",
            extra={
                "c_nbs": "115011000",
                "c_ind_op": "100301",
                "c_class_trib": "000001",
                "c_trib_mun": "777",
                "reg_esp_trib": "4",
            },
        )
    )
    await sessao_db.commit()
    return pronto


async def emitir(cliente, quem, pedido: dict[str, Any]):
    return await cliente.post(
        BASE, json=pedido, headers={**cabecalho(quem), "Idempotency-Key": pedido["referencia"]}
    )


async def ler(cliente, quem, sufixo: str, metodo: str = "get"):
    return await getattr(cliente, metodo)(f"{BASE}/{sufixo}", headers=cabecalho(quem))


def dps_enviadas(sefin: SefinMockAdapter) -> list[bytes]:
    return [xml for nome, xml in sefin.chamadas if nome == "emitir"]


def tags(dps: bytes) -> dict[str, str]:
    """Caminho (sem `infDPS`) -> texto de cada folha da DPS."""
    raiz = etree.fromstring(dps)
    (inf,) = raiz.iterfind("{*}infDPS")
    folhas: dict[str, str] = {}

    def andar(no: etree._Element, caminho: str) -> None:
        for filho in no.iterchildren(tag=etree.Element):
            nome = f"{caminho}/{etree.QName(filho).localname}".lstrip("/")
            if len(filho):
                andar(filho, nome)
            else:
                folhas[nome] = filho.text or ""

    andar(inf, "")
    return folhas


IBSCBS = {
    "indFinal": "0",
    "cIndOp": "100301",
    "valores": {"trib": {"CST": "000", "cClassTrib": "000001"}},
}
FEDERAIS = {
    "piscofins": {
        "CST": "01",
        "vBCPisCofins_cents": 15050,
        "pAliqPis_ppm": 6500,
        "pAliqCofins_ppm": 30000,
        "vPis_cents": 98,
        "vCofins_cents": 452,
        "tpRetPisCofins": "3",
    },
    "vRetCP_cents": 1656,
    "vRetIRRF_cents": 226,
    # Tipo 3: PIS 0,98 + COFINS 4,52 + CSLL 1,50 retidos, somados em `vRetCSLL` (leiaute, linha 355).
    "vRetCSLL_cents": 700,
}
ENDERECO = {
    "endNac": {"cMun": "5208707", "CEP": "74000000"},
    "xLgr": "Rua A",
    "nro": "1",
    "xBairro": "Centro",
}


async def test_onb_010_120_a_dps_leva_o_que_o_pedido_diz_e_nada_da_configuracao(
    cliente, normal, sefin
) -> None:
    pedido = corpo(
        dhEmi="2026-12-01T09:30:00-03:00",
        documento__dCompet="2026-11-28",
        emitente__IM="12345",
        documento__serv__cServ__cTribMun="123",
        documento__serv__locPrest={"cLocPrestacao": "3509502"},
        documento__toma={"CNPJ": "00000000000191", "xNome": "Tomador SA", "end": ENDERECO},
        documento__valores__vDescCondIncond={"vDescIncond_cents": 50},
        documento__valores__trib__tribMun={"tribISSQN": "1", "tpRetISSQN": "2"},
        documento__valores__trib__tribFed=FEDERAIS,
        documento__IBSCBS=IBSCBS,
    )
    resposta = await emitir(cliente, normal, pedido)
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "autorizado"

    (dps,) = dps_enviadas(sefin)
    assert _erros(_schema(VersaoLeiaute.V1_02, "DPS"), dps) == []
    enviado = tags(dps)
    for tag in ("verAplic", "serie", "nDPS", "tpAmb", "finNFSe"):
        assert enviado.pop(tag)
    assert enviado == {
        "dhEmi": "2026-12-01T09:30:00-03:00",
        "dCompet": "2026-11-28",
        "tpEmit": "1",
        "cLocEmi": MUNICIPIO,
        "prest/CNPJ": CNPJ,
        "prest/IM": "12345",
        "prest/regTrib/opSimpNac": "1",
        "prest/regTrib/regEspTrib": "0",
        "toma/CNPJ": "00000000000191",
        "toma/xNome": "Tomador SA",
        "toma/end/endNac/cMun": "5208707",
        "toma/end/endNac/CEP": "74000000",
        "toma/end/xLgr": "Rua A",
        "toma/end/nro": "1",
        "toma/end/xBairro": "Centro",
        "indDest": "0",
        "serv/locPrest/cLocPrestacao": "3509502",
        "serv/cServ/cTribNac": "010701",
        "serv/cServ/cTribMun": "123",
        "serv/cServ/cNBS": NBS,
        "serv/cServ/xDescServ": "Corte e barba",
        "valores/vServPrest/vServ": "150.50",
        "valores/vDescCondIncond/vDescIncond": "0.50",
        "valores/trib/tribMun/tribISSQN": "1",
        "valores/trib/tribMun/tpRetISSQN": "2",
        "valores/trib/tribFed/piscofins/CST": "01",
        "valores/trib/tribFed/piscofins/vBCPisCofins": "150.50",
        "valores/trib/tribFed/piscofins/pAliqPis": "0.65",
        "valores/trib/tribFed/piscofins/pAliqCofins": "3.00",
        "valores/trib/tribFed/piscofins/vPis": "0.98",
        "valores/trib/tribFed/piscofins/vCofins": "4.52",
        "valores/trib/tribFed/piscofins/tpRetPisCofins": "3",
        "valores/trib/tribFed/vRetCP": "16.56",
        "valores/trib/tribFed/vRetIRRF": "2.26",
        "valores/trib/tribFed/vRetCSLL": "7.00",
        "valores/trib/totTrib/pTotTrib/pTotTribFed": "13.45",
        "valores/trib/totTrib/pTotTrib/pTotTribEst": "0.00",
        "valores/trib/totTrib/pTotTrib/pTotTribMun": "2.00",
        "IBSCBS/indFinal": "0",
        "IBSCBS/cIndOp": "100301",
        "IBSCBS/valores/trib/CST": "000",
        "IBSCBS/valores/trib/cClassTrib": "000001",
    }
    async with obter_sessionmaker()() as sessao:
        fatura = (await sessao.scalars(select(Invoice))).one()
    assert (str(fatura.valor_servico), str(fatura.valor_desconto)) == ("150.50", "0.50")
    assert (fatura.competencia, fatura.tomador_documento) == ("2026-11", "00000000000191")


async def test_onb_120_campo_que_so_a_configuracao_tem_nao_e_completado(
    cliente, normal, sefin
) -> None:
    """A configuração tem NBS, IBS/CBS, código municipal, inscrição, regime especial e alíquota: nada disso entra."""
    resposta = await emitir(cliente, normal, corpo(documento__serv__cServ__cNBS=None))
    assert resposta.status_code == 201, resposta.text
    enviado = tags(dps_enviadas(sefin)[0])
    for ausente in ("prest/IM", "serv/cServ/cTribMun", "serv/cServ/cNBS", "IBSCBS/cIndOp"):
        assert ausente not in enviado
    assert "valores/trib/tribMun/pAliq" not in enviado
    assert enviado["prest/regTrib/regEspTrib"] == "0"
    assert enviado["serv/cServ/cTribNac"] == "010701"


async def test_onb_120_os_grupos_do_leiaute_saem_do_pedido_e_validam_no_xsd(
    cliente, normal, sefin
) -> None:
    evento = {
        "xNome": "Show",
        "dtIni": "2026-12-20",
        "dtFim": "2026-12-21",
        "end": {"CEP": "01001000", "xLgr": "Rua B", "nro": "2", "xBairro": "Sé"},
    }
    ajuste = {
        "documentos": {
            "docAjusteBC": [
                {
                    "tpAjusteBC": "2",
                    "vTotDoc_cents": 900,
                    "vAjusteAplic_cents": 100,
                    "dFeNacional": {"tipoChaveDFe": "2", "chaveDFe": "9" * 44},
                    "fornec": {"CPF": "11144477735", "xNome": "Fornecedor"},
                },
                {
                    "tpAjusteBC": "5",
                    "vTotDoc_cents": 900,
                    "vAjusteAplic_cents": 0,
                    "docFiscalOutro": {
                        "cMunDocFiscal": MUNICIPIO,
                        "nDocFiscal": "7",
                        "xDocFiscal": "Nota",
                    },
                },
                {
                    "tpAjusteBC": "6",
                    "vTotDoc_cents": 900,
                    "vAjusteAplic_cents": 1,
                    "docOutro": {"nDoc": "8", "xDoc": "Recibo"},
                },
            ]
        }
    }
    pedido = corpo(
        documento__serv__cServ__cTribNac="120701",
        documento__serv__cServ__cIntContrib="SKU1",
        documento__serv__atvEvento=evento,
        documento__serv__infoCompl={
            "idDocTec": "ART1",
            "docRef": "Contrato 9",
            "xPed": "PED-1",
            "gItemPed": {"xItemPed": ["1", "2"]},
            "xInfComp": "Observação",
        },
        documento__interm={
            "CPF": "52998224725",
            "CAEPF": "12345678901234",
            "IM": "55",
            "xNome": "Intermediário",
            "fone": "11999990000",
            "end": ENDERECO,
        },
        documento__indDest="1",
        documento__dest={
            "NIF": "NIF-1",
            "xNome": "Destinatário",
            "end": {
                "endExt": {
                    "cPais": "US",
                    "cEndPost": "10001",
                    "xCidade": "NY",
                    "xEstProvReg": "NY",
                },
                "xLgr": "Main",
                "nro": "1",
                "xBairro": "Down",
            },
        },
        documento__valores__vAjusteBC=ajuste,
        documento__valores__trib__tribMun={
            "tribISSQN": "1",
            "tpRetISSQN": "1",
            "exigSusp": {"tpSusp": "1", "nProcesso": "1" * 30},
            "BM": {"nBM": "2" * 14, "pRedBCBM_ppm": 100000},
        },
        documento__valores__trib__totTrib={
            "vTotTrib": {"vTotTribFed_cents": 100, "vTotTribEst_cents": 0, "vTotTribMun_cents": 50}
        },
        documento__IBSCBS={
            **IBSCBS,
            "tpOper": "2",
            "tpEnteGov": "1",
            "gRefNFSe": {"refNFSe": ["1" * 50]},
            "valores": {
                "trib": {
                    "CST": "550",
                    "cClassTrib": "550001",
                    "gIBSCBS": {
                        "cCredPres": "01",
                        "gTribRegular": {"CSTReg": "000", "cClassTribReg": "000001"},
                        "gDif": {"pDifUF_ppm": 10000, "pDifMun_ppm": 20000, "pDifCBS_ppm": 30000},
                    },
                }
            },
        },
    )
    resposta = await emitir(cliente, normal, pedido)
    assert resposta.status_code == 201, resposta.text
    (dps,) = dps_enviadas(sefin)
    assert _erros(_schema(VersaoLeiaute.V1_02, "DPS"), dps) == []
    enviado = tags(dps)
    for caminho, valor in {
        "toma/CPF": "11144477735",
        "interm/CAEPF": "12345678901234",
        "interm/IM": "55",
        "interm/fone": "11999990000",
        "indDest": "1",
        "dest/NIF": "NIF-1",
        "dest/end/endExt/cPais": "US",
        "serv/cServ/cIntContrib": "SKU1",
        "serv/atvEvento/end/CEP": "01001000",
        "serv/infoCompl/docRef": "Contrato 9",
        "serv/infoCompl/gItemPed/xItemPed": "2",
        "serv/infoCompl/xInfComp": "Observação",
        "valores/vAjusteBC/documentos/docAjusteBC/docOutro/nDoc": "8",
        "valores/vAjusteBC/documentos/docAjusteBC/fornec/CPF": "11144477735",
        "valores/trib/tribMun/exigSusp/tpSusp": "1",
        "valores/trib/tribMun/BM/nBM": "2" * 14,
        "valores/trib/tribMun/BM/pRedBCBM": "10.00",
        "valores/trib/totTrib/vTotTrib/vTotTribMun": "0.50",
        "IBSCBS/tpOper": "2",
        "IBSCBS/tpEnteGov": "1",
        "IBSCBS/gRefNFSe/refNFSe": "1" * 50,
        "IBSCBS/valores/trib/CST": "550",
        "IBSCBS/valores/trib/gIBSCBS/cCredPres": "01",
        "IBSCBS/valores/trib/gIBSCBS/gTribRegular/CSTReg": "000",
        "IBSCBS/valores/trib/gIBSCBS/gDif/pDifCBS": "3.00",
    }.items():
        assert enviado[caminho] == valor, caminho


async def test_onb_120_exportacao_com_pais_do_resultado(cliente, normal, sefin) -> None:
    """Cenário 2 da E0590: antes recusado porque o pedido não tinha `cPaisResult`."""
    pedido = corpo(
        documento__serv__comExt={
            "mdPrestacao": "1",
            "vincPrest": "0",
            "tpMoeda": "220",
            "nFatura": "77",
            "vFatura_cents": 3000,
            "mecAFComexP": "01",
            "mecAFComexT": "01",
            "movTempBens": "1",
            "mdic": "0",
            "nContCambio": "5",
        },
        documento__valores__trib__tribMun={
            "tribISSQN": "3",
            "tpRetISSQN": "1",
            "cPaisResult": "US",
        },
        documento__valores__vAjusteBC={"vAjusteBCIBSCBSComExt_cents": -100},
    )
    resposta = await emitir(cliente, normal, pedido)
    assert resposta.status_code == 201, resposta.text
    (dps,) = dps_enviadas(sefin)
    assert _erros(_schema(VersaoLeiaute.V1_02, "DPS"), dps) == []
    enviado = tags(dps)
    assert enviado["valores/trib/tribMun/cPaisResult"] == "US"
    assert enviado["serv/comExt/vFatura"] == "30.00"
    assert enviado["valores/vAjusteBC/vAjusteBCIBSCBSComExt"] == "-1.00"


async def test_onb_120_locacao_e_condominio_saem_do_pedido(cliente, normal, sefin) -> None:
    imovel = {
        "cMun": MUNICIPIO,
        "gLocacao": {
            "pCopropriedade_ppm": 500000,
            "vTotOper_cents": 30100,
            "dVencOrig": "2026-12-20",
        },
        "gUnidImob": [
            {
                "cCIB": "ABC1234X",
                "gAjusteBCLocImoveis": [
                    {"tpAjusteBCLocImoveis": "01", "vAjusteBCLocImoveis_cents": 100}
                ],
            },
            {"end": {"CEP": "01001000", "xLgr": "Rua B", "nro": "2"}},
        ],
    }
    nao_incide = {"tribISSQN": "4", "tpRetISSQN": "1"}
    locacao = corpo(
        documento__serv__cServ__cTribNac="990301",
        documento__valores__trib__tribMun=nao_incide,
        documento__IBSCBS={**IBSCBS, "cIndOp": "020201", "imovel": imovel},
    )
    condominio = corpo(
        documento__serv__cServ__cTribNac="990501",
        documento__valores__trib__tribMun=nao_incide,
        documento__valores__vDescCondIncond={"vDescIncond_cents": 100},
        documento__IBSCBS={
            **IBSCBS,
            "imovel": {"cMun": MUNICIPIO},
            "bensMoveis": [
                {"cNCMBemMovel": "84713012", "xNCMBemMovel": "Notebook", "qtdNCMBemMovel": 2}
            ],
            "condominios": {
                "dVencOrig": "2026-12-10",
                "gCobranca": [
                    {
                        "tpCobranca": "01",
                        "vCobranca_cents": 15050,
                        "gDetCobranca": [{"tpDetCobranca": "007", "vDetCobranca_cents": 50}],
                    }
                ],
                "gDesconto": [
                    {"tpDesconto": "1", "xTpDesconto": "Pontualidade", "vDesconto_cents": 100}
                ],
            },
        },
    )
    for pedido in (locacao, condominio):
        resposta = await emitir(cliente, normal, pedido)
        assert resposta.status_code == 201, resposta.text
    da_locacao, do_condominio = dps_enviadas(sefin)
    for dps in (da_locacao, do_condominio):
        assert _erros(_schema(VersaoLeiaute.V1_02, "DPS"), dps) == []
    assert tags(da_locacao)["IBSCBS/imovel/gLocacao/pCopropriedade"] == "50.00"
    assert tags(da_locacao)["IBSCBS/imovel/gUnidImob/end/CEP"] == "01001000"
    assert tags(do_condominio)["IBSCBS/condominios/gCobranca/gDetCobranca/vDetCobranca"] == "0.50"
    assert tags(do_condominio)["IBSCBS/bensMoveis/qtdNCMBemMovel"] == "2"


@pytest.mark.parametrize(
    ("trocas", "codigo", "detalhe"),
    [
        (
            {
                "documento__valores__trib__tribFed": {
                    "piscofins": {**FEDERAIS["piscofins"], "vPis_cents": 97, "vCofins_cents": 450},
                    "vRetCSLL_cents": 1,
                }
            },
            "TRIBUTO_INCONSISTENTE",
            [
                {"regra": "E0694", "tag": "vPis", "esperado": 98, "recebido": 97},
                {"regra": "E0696", "tag": "vCofins", "esperado": 452, "recebido": 450},
            ],
        ),
        (
            {"documento__valores__trib__tribMun__pAliq_ppm": 60000},
            "REGRA_LEIAUTE",
            {"regra": "E0595", "tag": "pAliq"},
        ),
        (
            {"documento__valores__trib__totTrib": {"indTotTrib": "0"}},
            "REGRA_LEIAUTE",
            {"regra": "E0713", "tag": "totTrib"},
        ),
        (
            {"documento__IBSCBS": IBSCBS, "documento__serv__cServ__cNBS": None},
            "REGRA_LEIAUTE",
            {"regra": "E0322", "tag": "cNBS"},
        ),
        (
            {"dhEmi": "2099-01-01T00:00:00-03:00"},
            "REGRA_LEIAUTE",
            {"regra": "E0008", "tag": "dhEmi"},
        ),
        (
            {"documento__dCompet": "2099-01-01"},
            "REGRA_LEIAUTE",
            {"regra": "E0015", "tag": "d_compet"},
        ),
        (
            {"emitente__regTrib": {"opSimpNac": "3", "regApTribSN": "1", "regEspTrib": "0"}},
            "REGRA_LEIAUTE",
            {"regra": "E0160", "tag": "opSimpNac"},
        ),
        (
            {
                "documento__toma": {"CNPJ": "00000000000192", "xNome": "X"},
                "emitente__CNPJ": "1" * 14,
            },
            "REGRA_LEIAUTE",
            [{"regra": "E0080", "tag": "emitente.CNPJ"}, {"regra": "E0188", "tag": "toma.CNPJ"}],
        ),
        (
            {"documento__interm": {"CPF": "11144477736", "xNome": "X"}},
            "REGRA_LEIAUTE",
            [{"regra": "E0266", "tag": "interm.CPF"}],
        ),
        ({"documento__indDest": "1"}, "PEDIDO_INVALIDO", None),
        ({"documento__cLocEmi": "5208707"}, "PEDIDO_INVALIDO", None),
        ({"emitente__CNPJ": "00000000000191"}, "PEDIDO_INVALIDO", None),
        (
            {"documento__serv__obra": {"cObra": "1"}},
            "REGRA_LEIAUTE",
            {"regra": "E0372", "tag": "obra"},
        ),
        (
            {
                "documento__IBSCBS": {**IBSCBS, "cIndOp": "999999"},
            },
            "NFSE_CINDOP_INVALIDO",
            None,
        ),
    ],
)
async def test_onb_013_120_recusa_e_nunca_corrige(
    trocas: dict[str, Any], codigo: str, detalhe: Any, cliente, normal, sefin
) -> None:
    """A recusa traz a regra e a tag, vem antes da SEFIN e não deixa nada gravado: a referência continua livre."""
    pedido = corpo(**trocas)
    resposta = await emitir(cliente, normal, pedido)
    assert resposta.json()["codigo"] == codigo, resposta.text
    if isinstance(detalhe, dict):
        (recebido,) = resposta.json()["detalhes"]
        assert detalhe.items() <= recebido.items()
    elif detalhe is not None:
        assert resposta.json()["detalhes"] == detalhe
    assert not dps_enviadas(sefin)
    assert await contar(DocumentoV2) == 0 and await contar(Invoice) == 0
    corrigido = corpo(referencia=pedido["referencia"])
    assert (await emitir(cliente, normal, corrigido)).status_code == 201


@pytest.mark.parametrize(
    "mistura",
    [
        {"valor": "10.00"},
        {"descricao": "x"},
        {"municipio_ibge": MUNICIPIO},
        {"ajuste_bc": {"p_ajuste_issqn": "1"}},
    ],
)
async def test_onb_120_os_dois_corpos_nao_se_misturam(cliente, normal, sefin, mistura) -> None:
    misturado = await emitir(cliente, normal, {**corpo(), **mistura})
    assert misturado.status_code == 422, misturado.text
    so_metade = corpo()
    del so_metade["documento"]
    assert (await emitir(cliente, normal, so_metade)).status_code == 422
    assert not dps_enviadas(sefin)


async def test_onb_120_o_corpo_obsoleto_continua_com_a_configuracao(cliente, pronto, sefin) -> None:
    resposta = await emitir(cliente, pronto, corpo_obsoleto())
    assert resposta.status_code == 201, resposta.text
    enviado = tags(dps_enviadas(sefin)[0])
    assert enviado["prest/regTrib/opSimpNac"] == "3"
    # E0625/E0631: a ME/EPP que apura pelo Simples não leva a alíquota da configuração sem retenção.
    assert "valores/trib/tribMun/pAliq" not in enviado
    esquema = (await cliente.get("/openapi.json")).json()["components"]["schemas"]
    assert esquema["NfseNacionalV2In"]["deprecated"] is True
    assert "deprecated" not in esquema["PedidoNfseV2In"]


async def test_onb_120_me_epp_com_iss_retido_leva_a_aliquota_do_pedido(
    cliente, pronto, sefin
) -> None:
    pedido = corpo(
        emitente__regTrib={"opSimpNac": "3", "regApTribSN": "1", "regEspTrib": "0"},
        documento__toma={"CPF": "11144477735", "xNome": "Ana", "end": ENDERECO},
        documento__valores__trib={
            "tribMun": {"tribISSQN": "1", "tpRetISSQN": "2", "pAliq_ppm": 20100},
            "totTrib": {"pTotTribSN_ppm": 60000},
        },
    )
    resposta = await emitir(cliente, pronto, pedido)
    assert resposta.status_code == 201, resposta.text
    enviado = tags(dps_enviadas(sefin)[0])
    assert enviado["valores/trib/tribMun/pAliq"] == "2.01"
    assert enviado["valores/trib/totTrib/pTotTribSN"] == "6.00"


async def test_me_epp_sem_tot_trib_sai_com_os_percentuais_zerados(cliente, pronto, sefin) -> None:
    """Decisão pendente do dono: sem o percentual a nota sai, com 0,00 por esfera (DECISOES, `totTrib` da ME/EPP)."""
    pedido = corpo(
        emitente__regTrib={"opSimpNac": "3", "regApTribSN": "1", "regEspTrib": "0"},
        documento__valores__trib__totTrib=None,
    )
    assert (await emitir(cliente, pronto, pedido)).status_code == 201
    enviado = tags(dps_enviadas(sefin)[0])
    assert enviado["valores/trib/totTrib/pTotTrib/pTotTribFed"] == "0.00"


# ---------------------------------------------------------------------------- apurado pela autoridade e leiaute


def _com_valores(sefin: SefinMockAdapter, valores: str, depois: str = "") -> None:
    """A SEFIN devolve estes `infNFSe/valores` no lugar dos do dublê."""
    original = SefinMockAdapter.emitir

    def emitir_com(dps: bytes) -> RespostaEmissao:
        nota = original(sefin, dps)
        antes, _, resto = nota.nfse_xml.decode().partition("<valores>")
        nota.nfse_xml = (
            antes.replace("<cStat>", f"{depois}<cStat>")
            + f"<valores>{valores}</valores>"
            + resto.partition("</valores>")[2]
        ).encode()
        return nota

    sefin.emitir = emitir_com  # type: ignore[method-assign]


@pytest.mark.parametrize(
    ("competencia_da_autoridade", "v_ibs_uf", "v_ibs_mun", "v_ibs", "v_cbs", "p_cbs", "v_tot_nf"),
    [
        ("2026-11-30", 15, 0, 15, 135, 9000, 15050),
        ("2027-01-01", 8, 8, 16, 1565, 104000, 16631),
    ],
)
async def test_onb_014_123_apurado_pela_autoridade_separado_do_declarado(
    cliente,
    normal,
    sefin,
    competencia_da_autoridade,
    v_ibs_uf,
    v_ibs_mun,
    v_ibs,
    v_cbs,
    p_cbs,
    v_tot_nf,
) -> None:
    """Valor apurado diferente do que o cliente calculou: volta em centavos e o estado segue `autorizado`."""
    _com_valores(
        sefin,
        "<vBC>100.00</vBC><pAliqAplic>2.90</pAliqAplic><vISSQN>2.90</vISSQN>"
        "<vTotalRet>0.00</vTotalRet><vLiq>150.50</vLiq><tpBM>1</tpBM><vCalcBM>x</vCalcBM>",
        "<cLocIncid>3550308</cLocIncid>",
    )
    # As alíquotas saem da competência que o dublê lê. A de 2027 é trocada só na entrada dele: o pedido continua
    # numa data que a rota aceita em qualquer dia em que o teste rode (E0015 recusa competência futura).
    com_valores = sefin.emitir

    def na_competencia(dps: bytes) -> RespostaEmissao:
        declarada = b"<dCompet>2026-11-30</dCompet>"
        assert declarada in dps
        return com_valores(
            dps.replace(declarada, f"<dCompet>{competencia_da_autoridade}</dCompet>".encode())
        )

    sefin.emitir = na_competencia  # type: ignore[method-assign]
    pedido = corpo(documento__dCompet="2026-11-30", documento__IBSCBS=IBSCBS)
    resposta = await emitir(cliente, normal, pedido)
    assert resposta.status_code == 201, resposta.text
    doc = resposta.json()
    assert doc["estado"] == "autorizado"
    apurado = doc["apurado_pela_autoridade"]
    ibscbs = apurado.pop("IBSCBS")
    assert apurado == {
        "cLocIncid": "3550308",
        "vBC_cents": 10000,
        "pAliqAplic_ppm": 29000,
        "vISSQN_cents": 290,
        "vTotalRet_cents": 0,
        "vLiq_cents": 15050,
        "tpBM": "1",
        "vIBSUF_cents": v_ibs_uf,
        "vIBSMun_cents": v_ibs_mun,
        "vIBSTot_cents": v_ibs,
        "vCBS_cents": v_cbs,
        "vTotNF_cents": v_tot_nf,
    }
    assert ibscbs["valores"]["fed"] == {"pCBS_ppm": p_cbs, "pAliqEfetCBS_ppm": p_cbs}
    assert ibscbs["totCIBS"]["gCBS"] == {"vCBS_cents": v_cbs}
    lido = (await ler(cliente, normal, pedido["referencia"])).json()
    assert lido["apurado_pela_autoridade"]["vBC_cents"] == 10000


async def test_onb_123_sem_nota_autorizada_nao_ha_apurado(cliente, normal, sefin) -> None:
    sefin.falhar_emissao = ErroSefin(
        TipoErroFiscal.REJEICAO, "a SEFIN recusou", [MensagemSefin("E0120", "IM não cadastrada")]
    )
    doc = (await emitir(cliente, normal, corpo())).json()
    assert (doc["estado"], doc["apurado_pela_autoridade"]) == ("rejeitado", None)


async def test_onb_124_a_resposta_diz_a_versao_em_que_a_dps_saiu(cliente, normal, sefin) -> None:
    """Homologação é 1.02: a versão é a da DPS enviada, na nota autorizada e na recusada, que não tem documento."""
    autorizada = (await emitir(cliente, normal, corpo())).json()
    sefin.falhar_emissao = ErroSefin(
        TipoErroFiscal.REJEICAO, "a SEFIN recusou", [MensagemSefin("E0120", "IM não cadastrada")]
    )
    recusada = (await emitir(cliente, normal, corpo())).json()
    for doc, dps in zip((autorizada, recusada), dps_enviadas(sefin), strict=True):
        assert doc["leiaute"]["versao"] == versao_do_xml(dps).value == "1.02"


# ---------------------------------------------------------------------------- substituição


MOTIVO = "Valor do servico informado errado na nota anterior"


def substituta(**trocas: Any) -> dict[str, Any]:
    pedido = corpo(**trocas)
    del pedido["ambiente"]
    return {"cMotivo": "99", "xMotivo": MOTIVO, **pedido}


async def substituir(cliente, quem, ref: str, pedido: dict[str, Any], chave: str | None = None):
    return await cliente.post(
        f"{BASE}/{ref}/substituicao",
        json=pedido,
        headers={**cabecalho(quem), "Idempotency-Key": chave or pedido["referencia"]},
    )


async def test_onb_122_substitui_com_vinculo_aviso_e_xml_do_105102(
    cliente, normal, sefin, sessao_db
) -> None:
    await sessao_db.execute(update(Tenant).values(webhook_url="https://hooks.example.com/notas"))
    await sessao_db.commit()
    antiga = corpo()
    emitida = (await emitir(cliente, normal, antiga)).json()
    assert emitida["substituicao"] is None
    ref = antiga["referencia"]
    nova = substituta(documento__valores__vServPrest__vServ_cents=9900)
    resposta = await substituir(cliente, normal, ref, nova)
    assert resposta.status_code == 201, resposta.text
    doc = resposta.json()
    assert (doc["estado"], doc["referencia"]) == ("autorizado", nova["referencia"])
    assert doc["calculo"] == nova["calculo"] and doc["substitui_referencia"] is None
    assert doc["substituicao"] == {
        "substitui_referencia": ref,
        "substitui_chave": emitida["chave"],
        "substituida_por_referencia": None,
        "substituida_por_chave": None,
        "situacao": "substituida",
    }
    dps = dps_enviadas(sefin)[-1]
    assert _erros(_schema(VersaoLeiaute.V1_02, "DPS"), dps) == []
    enviado = tags(dps)
    assert enviado["subst/chSubstda"] == emitida["chave"]
    assert (enviado["subst/cMotivo"], enviado["subst/xMotivo"]) == ("99", MOTIVO)
    assert enviado["valores/vServPrest/vServ"] == "99.00"

    velha = (await ler(cliente, normal, ref)).json()
    assert velha["estado"] == "cancelado"
    assert velha["substituicao"]["substituida_por_referencia"] == nova["referencia"]
    assert velha["substituicao"]["substituida_por_chave"] == doc["chave"]
    xml = await ler(cliente, normal, f"{ref}/eventos/cancelamento_substituicao/1/xml")
    assert xml.status_code == 200 and b"<e105102>" in xml.content
    sessao_db.expire_all()
    avisos = (await sessao_db.scalars(select(WebhookDelivery))).all()
    estados = {(a.payload.get("referencia"), a.payload.get("estado")) for a in avisos if a.payload}
    assert {(ref, "cancelado"), (nova["referencia"], "autorizado")} <= estados
    # A trilha diz o que foi feito: a substituta é `substituir`, e não `emitir`.
    acoes = dict(
        (
            await sessao_db.execute(
                select(AuditoriaEvento.recurso_id, AuditoriaEvento.acao).where(
                    AuditoriaEvento.acao.like("v2.nfse-nacional.%")
                )
            )
        ).all()
    )
    assert acoes[doc["chave"]] == "v2.nfse-nacional.substituir"
    assert acoes[emitida["chave"]] == "v2.nfse-nacional.emitir"


async def test_onb_122_repeticao_conflito_e_segunda_substituicao(cliente, normal, sefin) -> None:
    antiga = corpo()
    await emitir(cliente, normal, antiga)
    ref, nova = antiga["referencia"], substituta()
    primeira = await substituir(cliente, normal, ref, nova)
    assert primeira.status_code == 201, primeira.text
    repetida = await substituir(cliente, normal, ref, nova)
    assert repetida.status_code == 200 and repetida.json()["ja_existia"] is True
    assert repetida.json()["chave"] == primeira.json()["chave"]
    outro_corpo = await substituir(cliente, normal, ref, {**nova, "cMotivo": "05"})
    assert outro_corpo.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    outra_nota = corpo()
    await emitir(cliente, normal, outra_nota)
    na_outra = await substituir(cliente, normal, outra_nota["referencia"], nova)
    assert na_outra.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    de_novo = await substituir(cliente, normal, ref, substituta())
    assert de_novo.status_code == 409
    assert de_novo.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    cabecalho_errado = await substituir(cliente, normal, ref, nova, chave=referencia())
    assert cabecalho_errado.json()["codigo"] == "IDEMPOTENCIA_CABECALHO_DIVERGENTE"
    assert len(dps_enviadas(sefin)) == 3


@pytest.mark.parametrize(
    ("trocas", "codigo", "texto"),
    [
        ({"documento__dCompet": "2026-12-01"}, "PEDIDO_INVALIDO", "E0059 a E0064"),
        ({"documento__serv__cServ__cTribNac": "010501"}, "PEDIDO_INVALIDO", "E0059"),
        ({"cMotivo": "99", "xMotivo": None}, "PEDIDO_INVALIDO", "E0078"),
        ({"documento__valores__trib__tribMun__tribISSQN": "2"}, "REGRA_LEIAUTE", "tpImunidade"),
    ],
)
async def test_onb_122_o_que_a_substituicao_nao_deixa_mudar(
    trocas: dict[str, Any], codigo: str, texto: str, cliente, normal, sefin
) -> None:
    antiga = corpo(documento__dCompet="2026-11-30")
    assert (await emitir(cliente, normal, antiga)).status_code == 201
    nova = substituta(**{"documento__dCompet": "2026-11-30", **trocas})
    if trocas.get("xMotivo", "") is None:
        del nova["xMotivo"]
    resposta = await substituir(cliente, normal, antiga["referencia"], nova)
    assert resposta.json()["codigo"] == codigo, resposta.text
    assert texto in resposta.text
    assert len(dps_enviadas(sefin)) == 1 and await contar(DocumentoV2) == 1
    assert (await ler(cliente, normal, antiga["referencia"])).json()["estado"] == "autorizado"


async def test_onb_122_nota_confirmada_pelo_prestador_nao_e_substituida(
    cliente, normal, sefin
) -> None:
    antiga = corpo()
    await emitir(cliente, normal, antiga)
    ref = antiga["referencia"]
    confirmada = await cliente.post(
        f"{BASE}/{ref}/eventos",
        json={"tipo": "confirmacao_prestador", "idempotencia": "evento-0001", "dados": {}},
        headers=cabecalho(normal),
    )
    assert confirmada.status_code == 201, confirmada.text
    recusada = await substituir(cliente, normal, ref, substituta())
    assert recusada.status_code == 409, recusada.text
    assert recusada.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert "E0070" in recusada.text and await contar(DocumentoV2) == 1


async def test_onb_122_queda_sem_resposta_fica_incerta_e_a_reconsulta_fecha_a_troca(
    cliente, normal, sefin, monkeypatch
) -> None:
    antiga = corpo()
    await emitir(cliente, normal, antiga)
    ref, nova = antiga["referencia"], substituta()
    aceitar = SefinMockAdapter.emitir

    def cair(dps: bytes) -> RespostaEmissao:
        aceitar(sefin, dps)
        raise ErroSefin(TipoErroFiscal.AMBIGUO, "a conexão caiu antes da resposta")

    def muda(_id_dps: str) -> str | None:
        raise ErroSefin(TipoErroFiscal.AMBIGUO, "sem resposta")

    monkeypatch.setattr(sefin, "emitir", cair)
    monkeypatch.setattr(sefin, "consultar_dps", muda)
    caiu = await substituir(cliente, normal, ref, nova)
    assert caiu.status_code == 504 and caiu.json()["codigo"] == "AUTORIZADOR_TIMEOUT", caiu.text
    incerta = (await ler(cliente, normal, nova["referencia"])).json()
    assert incerta["estado"] == "situacao_incerta"
    assert incerta["substituicao"]["situacao"] == "aguardando_autorizador"
    assert (await ler(cliente, normal, ref)).json()["estado"] == "autorizado"
    outra = await substituir(cliente, normal, ref, substituta())
    assert outra.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"

    monkeypatch.undo()
    monkeypatch.setattr("app.api.v2.nfse.SefinMockAdapter", lambda *_a, **_k: sefin)
    fechada = await ler(cliente, normal, f"{nova['referencia']}/reconsultar", "post")
    assert fechada.json()["estado"] == "autorizado", fechada.text
    assert fechada.json()["substituicao"]["situacao"] == "substituida"
    async with obter_sessionmaker()() as sessao:
        estados = dict(
            (await sessao.execute(select(DocumentoV2.referencia, DocumentoV2.estado))).all()
        )
    assert estados == {ref: "cancelado", nova["referencia"]: "autorizado"}
    assert len(dps_enviadas(sefin)) == 2


async def test_onb_122_substituicao_que_nao_chegou_se_repete_pela_substituicao(
    cliente, normal, sefin, monkeypatch
) -> None:
    """A SEFIN não recebeu a substituta: a resposta manda repetir a substituição, e a nota comum no lugar dela é recusada.

    Uma nota comum com `substitui_referencia` deixaria a original autorizada: duas notas do mesmo serviço.
    """
    antiga = corpo()
    await emitir(cliente, normal, antiga)
    ref, perdida = antiga["referencia"], substituta()

    def fora_do_ar(_dps: bytes) -> RespostaEmissao:
        raise ErroSefin(TipoErroFiscal.INDISPONIVEL, "fora do ar antes do envio")

    monkeypatch.setattr(sefin, "emitir", fora_do_ar)
    caiu = await substituir(cliente, normal, ref, perdida)
    assert caiu.status_code == 504 and caiu.json()["codigo"] == "AUTORIZADOR_INACESSIVEL", caiu.text
    assert f"repita POST {BASE}/{ref}/substituicao com nova referência" in caiu.text
    assert "substitui_referencia" not in caiu.json()["detail"]
    assert (await ler(cliente, normal, perdida["referencia"])).json()["estado"] == "erro_envio"

    monkeypatch.undo()
    monkeypatch.setattr("app.api.v2.nfse.SefinMockAdapter", lambda *_a, **_k: sefin)
    monkeypatch.setattr("app.api.v1.emissoes.SefinMockAdapter", lambda *_a, **_k: sefin)
    monkeypatch.setattr(
        "app.api.v1.emissoes_substituicao.SefinMockAdapter", lambda *_a, **_k: sefin
    )
    comum = corpo(substitui_referencia=perdida["referencia"])
    recusada = await emitir(cliente, normal, comum)
    assert recusada.status_code == 409, recusada.text
    assert recusada.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
    assert "era uma substituição" in recusada.text
    assert len(dps_enviadas(sefin)) == 1

    repetida = await substituir(cliente, normal, ref, substituta())
    assert repetida.status_code == 201, repetida.text
    assert repetida.json()["substituicao"]["situacao"] == "substituida"
    assert (await ler(cliente, normal, ref)).json()["estado"] == "cancelado"
    async with obter_sessionmaker()() as sessao:
        estados = sorted((await sessao.scalars(select(DocumentoV2.estado))).all())
    assert estados == ["autorizado", "cancelado", "erro_envio"]


async def test_onb_122_troca_sem_prova_e_confirmada_pela_reconsulta(
    cliente, normal, sefin, monkeypatch
) -> None:
    """A substituta volta autorizada sem `subst`: a antiga segue autorizada até a reconsulta provar a troca."""
    antiga = corpo()
    await emitir(cliente, normal, antiga)
    ref, nova = antiga["referencia"], substituta()
    aceitar = SefinMockAdapter.emitir

    def sem_subst(dps: bytes) -> RespostaEmissao:
        nota = aceitar(sefin, dps)
        xml = nota.nfse_xml.decode()
        inicio, fim = xml.index("<subst>"), xml.index("</subst>") + len("</subst>")
        return RespostaEmissao(
            chave_acesso=nota.chave_acesso,
            nfse_xml=(xml[:inicio] + xml[fim:]).encode(),
            codigo_status="100",
        )

    monkeypatch.setattr(sefin, "emitir", sem_subst)
    doc = (await substituir(cliente, normal, ref, nova)).json()
    assert (doc["estado"], doc["substituicao"]["situacao"]) == ("autorizado", "a_confirmar")
    assert (await ler(cliente, normal, ref)).json()["estado"] == "autorizado"
    depois = await ler(cliente, normal, f"{nova['referencia']}/reconsultar", "post")
    assert depois.json()["substituicao"]["situacao"] == "substituida", depois.text
    assert (await ler(cliente, normal, ref)).json()["estado"] == "cancelado"
    consultas = len(sefin.chamadas)
    await ler(cliente, normal, f"{nova['referencia']}/reconsultar", "post")
    assert len(sefin.chamadas) == consultas


async def test_onb_122_nota_da_v1_substituida_por_la_aparece_so_pela_chave(
    cliente, normal, sefin, sessao_db
) -> None:
    """O vínculo com a ponta criada fora do v2 não tem referência: só a chave."""
    antiga = corpo()
    emitida = (await emitir(cliente, normal, antiga)).json()
    fatura = (await sessao_db.scalars(select(Invoice))).one()
    await sessao_db.execute(
        update(TenantFiscalConfig).values(
            codigo_tributacao_nacional="010701", inscricao_municipal=None, extra={}
        )
    )
    await sessao_db.commit()
    v1 = await cliente.post(
        f"/v1/emissoes/{fatura.id}/substituicao",
        json={
            "valor": "10.00",
            "descricao": "Refeito",
            "codigo_cancelamento": "99",
            "motivo": MOTIVO,
        },
        headers={**cabecalho(normal), "Idempotency-Key": "substituta-v1-0001"},
    )
    assert v1.status_code == 201, v1.text
    lida = (await ler(cliente, normal, antiga["referencia"])).json()
    assert lida["estado"] == "cancelado" and lida["chave"] == emitida["chave"]
    assert lida["substituicao"]["substituida_por_referencia"] is None
    assert lida["substituicao"]["substituida_por_chave"] == v1.json()["chave"]


# ---------------------------------------------------------------------------- regime na competência


async def _regime(cliente, quem, **campos: Any):
    return await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "municipio_ibge": MUNICIPIO,
            "uf": "SP",
            "ambiente": "homologacao",
            "codigo_tributacao_nacional": "010701",
            "regime_tributario": 3,
            **campos,
        },
        headers=cabecalho(quem),
    )


def _mes_passado() -> str:
    return (hoje_em_brasilia().replace(day=1) - timedelta(days=1)).isoformat()


async def test_regime_na_competencia_retroativa_segue_o_periodo_declarado(
    cliente, pronto, sefin
) -> None:
    """Hoje ME/EPP, MEI até o mês passado: a nota do mês passado sai como MEI, sem `pAliq` nem `regApTribSN`."""
    passado = _mes_passado()
    inicio = hoje_em_brasilia().replace(day=1).isoformat()
    gravada = await _regime(
        cliente,
        pronto,
        simples_nacional=True,
        regime_inicio=inicio,
        regimes_anteriores=[
            {"inicio": "2024-01-01", "fim": passado, "simples_nacional": True, "optante_mei": True}
        ],
    )
    assert gravada.status_code == 200, gravada.text
    assert gravada.json()["regime_inicio"] == inicio
    for pedido in (corpo_obsoleto(data_competencia=passado), corpo_obsoleto()):
        assert (await emitir(cliente, pronto, pedido)).status_code == 201
    retroativa, atual = map(tags, dps_enviadas(sefin))
    assert (retroativa["dCompet"], retroativa["prest/regTrib/opSimpNac"]) == (passado, "2")
    assert "prest/regTrib/regApTribSN" not in retroativa
    assert atual["prest/regTrib/opSimpNac"] == "3"


async def test_regime_da_competencia_decide_o_que_a_configuracao_de_hoje_manda(
    cliente, pronto, sefin, sessao_db
) -> None:
    """Hoje ME/EPP com código municipal, regime especial e alíquota; MEI até o mês passado.

    A nota do mês passado sai como MEI, sem `cTribMun` (E0313) nem regime especial (E0174); a de hoje, com o regime
    especial e sem `pAliq` (E0604).
    """
    passado = _mes_passado()
    await _regime(
        cliente,
        pronto,
        simples_nacional=True,
        regime_inicio=hoje_em_brasilia().replace(day=1).isoformat(),
        regimes_anteriores=[
            {"inicio": "2024-01-01", "fim": passado, "simples_nacional": True, "optante_mei": True}
        ],
    )
    await sessao_db.execute(
        update(TenantFiscalConfig).values(
            extra={"c_trib_mun": "777", "reg_esp_trib": "5", "reg_ap_trib_sn": "2"}
        )
    )
    await sessao_db.commit()
    for pedido in (corpo_obsoleto(data_competencia=passado), corpo_obsoleto()):
        resposta = await emitir(cliente, pronto, pedido)
        assert resposta.status_code == 201, resposta.text
    retroativa, atual = map(tags, dps_enviadas(sefin))
    assert retroativa["prest/regTrib/opSimpNac"] == "2"
    assert retroativa["prest/regTrib/regEspTrib"] == "0"
    assert "serv/cServ/cTribMun" not in retroativa
    assert (atual["prest/regTrib/regEspTrib"], atual["serv/cServ/cTribMun"]) == ("5", "777")
    assert "valores/trib/tribMun/pAliq" not in atual


async def test_regra_do_conteudo_recusa_a_v1_antes_do_numero(
    cliente, pronto, sefin, sessao_db
) -> None:
    """E0315 (linha 378) pela configuração: recusa antes da reserva, sem gastar o número da DPS."""
    await sessao_db.execute(update(TenantFiscalConfig).values(extra={"c_trib_mun": "000"}))
    await sessao_db.commit()

    async def emitir_v1():
        return await cliente.post(
            "/v1/emissoes",
            json={"valor": "100.00", "descricao": "Servico"},
            headers={**cabecalho(pronto), "Idempotency-Key": f"v1-{referencia()}"},
        )

    recusada = await emitir_v1()
    assert recusada.status_code == 422 and "E0315" in recusada.text, recusada.text
    sessao_db.expire_all()
    assert await sessao_db.scalar(select(TenantFiscalConfig.proximo_numero_dps)) == 1
    assert dps_enviadas(sefin) == []
    await sessao_db.execute(update(TenantFiscalConfig).values(extra={}))
    await sessao_db.commit()
    assert (await emitir_v1()).status_code == 201
    assert tags(dps_enviadas(sefin)[0])["nDPS"] == "1"


async def test_forma_que_a_montagem_recusa_e_recusa_local_antes_do_numero(
    cliente, pronto, sefin, sessao_db
) -> None:
    """`regEspTrib` fora do domínio na configuração: `ErroDps` da prévia é a recusa local da v1, sem gastar número."""
    await sessao_db.execute(update(TenantFiscalConfig).values(extra={"reg_esp_trib": "8"}))
    await sessao_db.commit()
    recusada = await cliente.post(
        "/v1/emissoes",
        json={"valor": "100.00", "descricao": "Servico"},
        headers={**cabecalho(pronto), "Idempotency-Key": f"v1-{referencia()}"},
    )
    assert recusada.status_code == 422, recusada.text
    assert "regEspTrib inválido" in recusada.text
    sessao_db.expire_all()
    assert await sessao_db.scalar(select(TenantFiscalConfig.proximo_numero_dps)) == 1
    assert dps_enviadas(sefin) == []


async def test_regime_na_competencia_desconhecido_recusa_com_orientacao(
    cliente, pronto, sefin, sessao_db
) -> None:
    await sessao_db.execute(update(TenantFiscalConfig).values(regime_inicio=None))
    await sessao_db.commit()
    passado = _mes_passado()
    pelo_v2 = await emitir(cliente, pronto, corpo_obsoleto(data_competencia=passado))
    pela_v1 = await cliente.post(
        "/v1/emissoes",
        json={"valor": "10.00", "descricao": "Serviço", "data_competencia": passado},
        headers={**cabecalho(pronto), "Idempotency-Key": "retroativa-0001"},
    )
    for resposta in (pelo_v2, pela_v1):
        assert resposta.status_code == 422, resposta.text
        assert "regime_inicio" in resposta.text and "regimes_anteriores" in resposta.text
    assert not dps_enviadas(sefin)
    # O tenant diz que o regime atual já valia: a mesma nota sai.
    assert (
        await _regime(cliente, pronto, simples_nacional=True, regime_inicio="2020-01-01")
    ).status_code == 200
    assert (
        await emitir(cliente, pronto, corpo_obsoleto(data_competencia=passado))
    ).status_code == 201


async def test_regime_na_competencia_decide_a_rota(cliente, pronto, sefin, sessao_db) -> None:
    """E0039: o MEI daquela competência é da rota nacional, mesmo no município que hoje o mandaria à prefeitura."""
    passado = _mes_passado()
    await _regime(
        cliente,
        pronto,
        simples_nacional=False,
        regime_inicio=hoje_em_brasilia().replace(day=1).isoformat(),
        regimes_anteriores=[
            {"inicio": "2024-01-01", "fim": passado, "simples_nacional": True, "optante_mei": True}
        ],
    )
    await sessao_db.execute(
        update(TenantFiscalConfig).values(
            aderente_emissor_nacional=False, aderente_confirmado_em=datetime.now(FUSO_BR)
        )
    )
    await sessao_db.commit()
    atual = await emitir(cliente, pronto, corpo_obsoleto())
    # A rota municipal tem modelo próprio no v2: a recusa aponta para ele.
    assert atual.json()["codigo"] == "MUNICIPIO_NAO_ADERENTE", atual.text
    assert "/v2/nfse-municipal/documentos" in atual.json()["detail"]
    antiga = await emitir(cliente, pronto, corpo_obsoleto(data_competencia=passado))
    assert antiga.status_code == 201, antiga.text


async def test_pedido_nacional_nunca_sai_pela_municipal_nem_sem_a_conferencia_do_contrato(
    cliente, normal, sefin, sessao_db, monkeypatch
) -> None:
    """Par de `test_critico_servico_recusa_a_divergencia_sem_a_conferencia_do_contrato` para a nacional: sem a recusa
    de `_conferir_rota`, a decisão de `servico.emitir` ainda não deixa o corpo da DPS sair pela rota municipal."""
    from app.api.v2 import nfse as rotas_nacionais

    async def sem_conferencia(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(rotas_nacionais, "_conferir_rota", sem_conferencia)
    await sessao_db.execute(
        update(TenantFiscalConfig).values(
            aderente_emissor_nacional=False, aderente_confirmado_em=datetime.now(FUSO_BR)
        )
    )
    await sessao_db.commit()

    resposta = await emitir(cliente, normal, corpo())

    assert resposta.status_code == 422, resposta.text
    assert "o pedido é da nacional" in resposta.json()["detail"]
    assert dps_enviadas(sefin) == [] and await contar(Invoice) == 0


async def test_regime_declarado_no_pedido_vale_quando_o_cadastro_nao_sabe(
    cliente, normal, sefin
) -> None:
    """O cliente do contrato declara o regime da competência; contra o que o cadastro sabe, a nota não sai."""
    passado = _mes_passado()
    simples = {"opSimpNac": "3", "regApTribSN": "1", "regEspTrib": "0"}
    pedido = corpo(documento__dCompet=passado, emitente__regTrib=simples)
    assert (await emitir(cliente, normal, pedido)).status_code == 201
    assert tags(dps_enviadas(sefin)[0])["prest/regTrib/opSimpNac"] == "3"
    await _regime(cliente, normal, simples_nacional=False, regime_inicio="2020-01-01")
    contrario = await emitir(
        cliente, normal, corpo(documento__dCompet=passado, emitente__regTrib=simples)
    )
    assert contrario.json()["detalhes"][0]["regra"] == "E0160", contrario.text


async def test_trocar_o_regime_apaga_a_data_do_anterior_e_omitir_o_resto_preserva(
    cliente, pronto
) -> None:
    anteriores = [{"inicio": "2020-01-01", "fim": "2023-12-31", "simples_nacional": False}]
    await _regime(
        cliente,
        pronto,
        simples_nacional=True,
        regime_inicio="2024-01-01",
        regimes_anteriores=anteriores,
    )
    igual = (await _regime(cliente, pronto, simples_nacional=True)).json()
    assert igual["regime_inicio"] == "2024-01-01"
    assert igual["regimes_anteriores"] == [{**anteriores[0], "optante_mei": False}]
    trocado = (await _regime(cliente, pronto, simples_nacional=False)).json()
    assert trocado["regime_inicio"] is None
    assert len(trocado["regimes_anteriores"]) == 1
    datado = await _regime(cliente, pronto, simples_nacional=True, regime_inicio="2026-12-01")
    assert datado.json()["regime_inicio"] == "2026-12-01"
    assert (await _regime(cliente, pronto, simples_nacional=True, regimes_anteriores=None)).json()[
        "regimes_anteriores"
    ] is None


@pytest.mark.parametrize(
    ("campos", "texto"),
    [
        ({"regime_inicio": "2099-01-01"}, "data futura"),
        (
            {
                "regimes_anteriores": [
                    {"inicio": "2020-01-01", "fim": "2021-01-01", "simples_nacional": True},
                    {"inicio": "2021-01-01", "fim": "2022-01-01", "simples_nacional": False},
                ]
            },
            "sobrepostos",
        ),
        (
            {
                "regime_inicio": "2022-01-01",
                "regimes_anteriores": [
                    {"inicio": "2020-01-01", "fim": "2022-01-01", "simples_nacional": True}
                ],
            },
            "terminar antes",
        ),
        (
            {
                "regimes_anteriores": [
                    {"inicio": "2020-01-01", "fim": "2019-01-01", "simples_nacional": True}
                ]
            },
            "antes do início",
        ),
    ],
)
async def test_vigencias_incoerentes_sao_recusadas(
    cliente, pronto, campos: dict[str, Any], texto: str
) -> None:
    resposta = await _regime(cliente, pronto, simples_nacional=True, **campos)
    assert resposta.status_code == 422 and texto in resposta.text, resposta.text


async def test_fatura_e_referencia_gravadas_no_formato_antigo_continuam_validas(
    cliente, pronto, sefin, sessao_db
) -> None:
    """Registro de antes deste contrato: a repetição é reconhecida, e o leiaute é o que o XML da nota declara.

    Sem a versão gravada com a tentativa, ela sai do atributo `versao` da própria NFS-e (ONB-090), e não de um padrão.
    """
    pedido = corpo_obsoleto()
    assert (await emitir(cliente, pronto, pedido)).status_code == 201
    fatura = (await sessao_db.scalars(select(Invoice))).one()
    assert "dps" not in fatura.payload
    for evento in (await sessao_db.scalars(select(InvoiceEvent))).all():
        evento.requisicao = None
    await sessao_db.commit()
    repetida = await emitir(cliente, pronto, pedido)
    assert repetida.status_code == 200 and repetida.json()["ja_existia"] is True
    versao = repetida.json()["leiaute"]["versao"]
    documento = (await sessao_db.scalars(select(FiscalDocument))).one()
    assert f'versao="{versao}"' in (documento.xml_autorizado or "")
    assert await contar(FiscalDocument) == 1


async def test_vigencia_do_pedido_que_nao_combina_com_a_gravada_e_recusada_sem_gravar(
    cliente, pronto
) -> None:
    """O PUT traz só uma das duas vigências: a recusa é da soma com a gravada, e o cadastro fica como estava."""
    anteriores = [
        {
            "inicio": "2020-01-01",
            "fim": "2023-12-31",
            "simples_nacional": False,
            "optante_mei": False,
        }
    ]
    gravado = {"regime_inicio": "2024-01-01", "regimes_anteriores": anteriores}
    assert (await _regime(cliente, pronto, simples_nacional=True, **gravado)).status_code == 200
    for campos in (
        {"regime_inicio": "2023-12-31"},
        {"regimes_anteriores": [{**anteriores[0], "fim": "2024-01-01"}]},
    ):
        resposta = await _regime(cliente, pronto, simples_nacional=True, **campos)
        assert resposta.status_code == 422, resposta.text
        assert "terminar antes do regime atual" in resposta.text
        (config,) = (await cliente.get("/v1/me/config-fiscal", headers=cabecalho(pronto))).json()
        assert {campo: config[campo] for campo in gravado} == gravado


async def test_apuracao_da_nota_do_pedido_usa_o_iss_que_a_sefin_apurou(
    cliente, normal, sefin, sessao_db
) -> None:
    """A alíquota da configuração (5 %) só vale para a nota da v1; a do pedido tem o ISS que a SEFIN apurou."""
    competencia = hoje_em_brasilia().isoformat()[:7]
    v1 = await cliente.post(
        "/v1/emissoes",
        json={"valor": "100.00", "descricao": "Servico da v1"},
        headers={**cabecalho(normal), "Idempotency-Key": f"v1-{referencia()}"},
    )
    assert v1.status_code == 201, v1.text
    tributavel, imune = corpo(), corpo()
    for pedido in (tributavel, imune):
        assert (await emitir(cliente, normal, pedido)).status_code == 201

    async def apurar() -> dict[str, Any]:
        resposta = await cliente.post(
            "/v1/apuracoes", json={"competencia": competencia}, headers=cabecalho(normal)
        )
        assert resposta.status_code == 200, resposta.text
        return resposta.json()

    # A nota guardada pelo dublê é tributável e não traz `vISSQN`: indeterminado, nunca 5 % da configuração.
    pendente = await apurar()
    assert (pendente["status"], pendente["total_iss"]) == ("pending", None)
    assert [p["codigo"] for p in pendente["pendencias"]] == ["ISS_NAO_APURADO"] * 2

    async def trocar_xml(pedido: dict[str, Any], trocar: Any) -> None:
        fatura = await sessao_db.scalar(
            select(Invoice).where(
                Invoice.idempotency_key == f"v2:nfse-nacional:{pedido['referencia']}"
            )
        )
        documento = await sessao_db.scalar(
            select(FiscalDocument).where(FiscalDocument.invoice_id == fatura.id)
        )
        documento.xml_autorizado = trocar(documento.xml_autorizado)
        await sessao_db.commit()

    await trocar_xml(
        tributavel,
        lambda xml: xml.replace("<vTotalRet>", "<vISSQN>2.93</vISSQN><vTotalRet>"),
    )
    await trocar_xml(
        imune, lambda xml: xml.replace("<tribISSQN>1</tribISSQN>", "<tribISSQN>2</tribISSQN>")
    )
    fechada = await apurar()
    assert fechada["status"] == "closed", fechada
    # 5 % de 100,00 (v1) + 2,93 apurado pela SEFIN + 0,00 da imune; a configuração daria 15,05 nas duas do pedido.
    assert fechada["total_iss"] == "7.93"
    assert fechada["pendencias"] == []


NO_EXTERIOR = {
    "endExt": {"cPais": "US", "cEndPost": "10001", "xCidade": "New York", "xEstProvReg": "NY"},
    "xLgr": "Fifth Avenue",
    "nro": "1",
    "xBairro": "Manhattan",
}


def exportacao_me_epp(nif: str) -> dict[str, Any]:
    """Serviço exportado por ME/EPP a tomador no exterior, identificado por NIF."""
    return {
        "emitente__regTrib": {"opSimpNac": "3", "regApTribSN": "1", "regEspTrib": "0"},
        "documento__toma": {"NIF": nif, "xNome": "John Doe", "end": NO_EXTERIOR},
        "documento__serv__comExt": {
            "mdPrestacao": "1",
            "vincPrest": "0",
            "tpMoeda": "220",
            "nFatura": "77",
            "vFatura_cents": 3000,
            "mecAFComexP": "01",
            "mecAFComexT": "01",
            "movTempBens": "1",
            "mdic": "0",
            "nContCambio": "5",
        },
        "documento__valores__trib__tribMun": {
            "tribISSQN": "3",
            "tpRetISSQN": "1",
            "cPaisResult": "US",
        },
    }


@pytest.mark.parametrize(("nif_novo", "aceita"), [("US123", True), ("US999", False)])
async def test_onb_122_me_epp_substitui_nota_de_tomador_com_nif(
    nif_novo: str, aceita: bool, cliente, pronto, sefin
) -> None:
    """E0063 (linha 193): na ME/EPP o tomador fica, identificado por CPF, CNPJ ou NIF."""
    antiga = corpo(**exportacao_me_epp("US123"))
    assert (await emitir(cliente, pronto, antiga)).status_code == 201
    nova = substituta(**exportacao_me_epp(nif_novo))
    resposta = await substituir(cliente, pronto, antiga["referencia"], nova)
    if aceita:
        assert resposta.status_code == 201, resposta.text
        assert tags(dps_enviadas(sefin)[-1])["toma/NIF"] == "US123"
    else:
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO", resposta.text
        assert "E0063: a substituta não pode alterar tomador" in resposta.text


async def test_onb_122_substituicoes_simultaneas_da_mesma_nota_geram_uma_so_dps(
    cliente, normal, sefin, monkeypatch
) -> None:
    """Quatro substituições ao mesmo tempo, com referências novas diferentes: uma DPS, e nada `processando` órfão."""
    antiga = corpo()
    await emitir(cliente, normal, antiga)
    ref = antiga["referencia"]
    aceitar = SefinMockAdapter.emitir

    enviada: list[float] = []

    def devagar(dps: bytes) -> RespostaEmissao:
        # O envio demora: as outras chegam com a primeira ainda na rede.
        time.sleep(0.5)
        enviada.append(time.monotonic())
        return aceitar(sefin, dps)

    async def substituir_e_marcar(nova: dict[str, Any]) -> tuple[Any, float]:
        resposta = await substituir(cliente, normal, ref, nova)
        return resposta, time.monotonic()

    monkeypatch.setattr(sefin, "emitir", devagar)
    novas = [substituta() for _ in range(4)]
    marcadas = await asyncio.gather(*(substituir_e_marcar(nova) for nova in novas))
    respostas = [resposta for resposta, _ in marcadas]
    # Ao menos uma perdedora respondeu com a vencedora ainda na rede: houve corrida de verdade.
    assert any(r.status_code == 409 and fim < enviada[0] for r, fim in marcadas)

    status = sorted(r.status_code for r in respostas)
    assert status == [201, 409, 409, 409], [r.text for r in respostas]
    perdedoras = [r.json() for r in respostas if r.status_code == 409]
    assert {p["codigo"] for p in perdedoras} == {"EVENTO_NAO_PERMITIDO_NO_ESTADO"}
    assert len(dps_enviadas(sefin)) == 2
    async with obter_sessionmaker()() as sessao:
        estados = dict(
            (await sessao.execute(select(DocumentoV2.referencia, DocumentoV2.estado))).all()
        )
    vencedora = next(r.json()["referencia"] for r in respostas if r.status_code == 201)
    assert estados == {ref: "cancelado", vencedora: "autorizado"}
    for nova in novas:
        if nova["referencia"] != vencedora:
            lida = await ler(cliente, normal, nova["referencia"])
            assert lida.status_code == 404


# ---------------------------------------------------------------------------- filiais (ONB-071)


async def test_onb_071_o_emitente_do_pedido_escolhe_a_configuracao_da_filial(
    cliente, normal, sefin, sessao_db
) -> None:
    """Duas filiais no município: a configuração (série e número) é a do `emitente.CNPJ`, sem `prestador_cnpj`."""
    from sqlalchemy import inspect as inspecionar

    filial = "11222333000262"
    config = await sessao_db.scalar(select(TenantFiscalConfig))
    config.cnpj_prestador = CNPJ
    copia = {
        atributo.key: getattr(config, atributo.key)
        for atributo in inspecionar(TenantFiscalConfig).column_attrs
        if atributo.key not in ("id", "created_at", "updated_at")
    }
    sessao_db.add(
        TenantFiscalConfig(**{**copia, "cnpj_prestador": filial, "proximo_numero_dps": 50})
    )
    await sessao_db.commit()

    for cnpj in (filial, CNPJ, filial):
        feita = await emitir(cliente, normal, corpo(emitente__CNPJ=cnpj))
        assert feita.status_code == 201, feita.text
    numeros = [(tags(dps)["prest/CNPJ"], tags(dps)["nDPS"]) for dps in dps_enviadas(sefin)]
    assert numeros == [(filial, "50"), (CNPJ, "1"), (filial, "51")]


@pytest.mark.parametrize(
    ("caminho", "valor"),
    [
        ("documento__valores__vServPrest__vServ_cents", "100.00"),
        ("documento__valores__vServPrest__vServ_cents", 100.0),
        ("documento__valores__trib__totTrib__pTotTrib__pTotTribFed_ppm", "134500"),
    ],
)
async def test_onb_011_centavos_e_ppm_em_texto_nao_viram_outro_valor(
    cliente, normal, sefin, caminho, valor
) -> None:
    """`"100.00"` era lido como R$ 1,00: é 422 com o campo, sem DPS e sem documento."""
    resposta = await emitir(cliente, normal, corpo(**{caminho: valor}))
    assert resposta.status_code == 422, resposta.text
    (erro,) = resposta.json()["detail"]
    assert (erro["type"], erro["loc"]) == ("int_type", ["body", "dps", *caminho.split("__")])
    assert dps_enviadas(sefin) == [] and await contar(DocumentoV2) == 0


async def test_trecho_de_rodovia_e_local_da_prestacao_no_22_01(cliente, normal, sefin) -> None:
    """O leiaute (Anexo I v1.02, linha 220) admite o trecho de concessão do cadastro do Sistema Nacional, fora do IBGE."""
    trecho = {"cLocPrestacao": "9900001"}
    pedido = corpo(documento__serv__cServ__cTribNac="220101", documento__serv__locPrest=trecho)
    resposta = await emitir(cliente, normal, pedido)
    assert resposta.status_code == 201, resposta.text
    (dps,) = dps_enviadas(sefin)
    assert tags(dps)["serv/locPrest/cLocPrestacao"] == "9900001"
    assert _erros(_schema(VersaoLeiaute.V1_02, "DPS"), dps) == []
    assert (await ler(cliente, normal, f"{pedido['referencia']}/pdf")).status_code == 200
    outro_servico = corpo(documento__serv__locPrest=trecho)
    recusado = await emitir(cliente, normal, outro_servico)
    assert recusado.json()["detalhes"][0]["regra"] == "E0302", recusado.text
