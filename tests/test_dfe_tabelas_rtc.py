"""Tabelas da SVRS (cClassTrib com indicadores, cClass da NFAg e da NFGás) no módulo comum e nas rotas.

Fontes: `sources/oficiais/rtc-tabelas-svrs-2026-12-15` (ORIGEM.md), extraídas por `scripts/extrair_tabelas_rtc.py`
para `app/tax/data/tabelas_rtc_svrs.json`. Regras: MOC NFGas 1.00g Anexo I (G57, G59, G60, G68, G71, G72, G79 a G81,
G90 a G92, G100 a G104, G108 a G110, rejeições 303/304) e MOC NFAg 1.00l Anexo I (G69, G71 a G73, G75, G78, G79,
G83, G85 a G87, G113 a G115, G139, G143); NT 2026.004 v1.02 §3 (1056, 1057) e §8 da NFAg (regras 06 a 08, 534, 1066,
1067); NT 2026.002 (CBS zero pelo cClass, 1028, 1029).
"""

from __future__ import annotations

import json
from datetime import date

import pytest
from app.rtc import tabelas
from scripts import extrair_tabelas_rtc as extrator

from tests import nfag_comum as ag
from tests import nfgas_comum as gas
from tests.test_nfag_rotas_v1 import _pedido as _pedido_ag
from tests.test_nfag_substituicao_faturamento import _agregador as _agregador_ag
from tests.test_nfag_substituicao_faturamento import _conjunto as _conjunto_ag
from tests.test_nfgas_rotas_v1 import _pedido as _pedido_gas
from tests.test_nfgas_substituicao_faturamento import _agregadora as _agregadora_gas
from tests.verificacao_xmldsig import erros_xsd

# --- extrator --------------------------------------------------------------------------------------------------


def test_json_versionado_e_o_que_as_fontes_produzem() -> None:
    assert extrator.main(["--check"]) == 0


def test_check_reprova_json_divergente_e_apply_regrava(tmp_path, monkeypatch) -> None:
    saida = tmp_path / "tabelas.json"
    saida.write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(extrator, "SAIDA", saida)
    monkeypatch.setattr(extrator, "RAIZ", tmp_path)

    assert extrator.main(["--check"]) == 1
    assert extrator.main(["--apply"]) == 0
    assert extrator.main(["--check"]) == 0
    assert saida.read_bytes() == extrator.ARQUIVO_VERSIONADO.read_bytes()


def test_fonte_com_outro_sha256_aborta(monkeypatch) -> None:
    monkeypatch.setitem(extrator.SHA256, "nfag-cclass.html", "0" * 64)

    with pytest.raises(extrator.ErroExtracao, match="sha256"):
        extrator.ler("nfag-cclass.html")


def test_contagens_e_concordancia_com_a_calculadora_sem_escolher() -> None:
    """Contagens da página e as divergências com a calculadora da Receita, gravadas e não resolvidas."""
    dados = json.loads(extrator.ARQUIVO_VERSIONADO.read_text(encoding="utf-8"))

    assert dados["contagens"] == {
        "cst": 18,
        "cclasstrib": 182,
        "cclass_nfag": 25,
        "cclass_nfgas": 46,
        "cclass_nfcom": 85,
    }
    assert len(dados["credito_presumido"]) == 13
    concordancia = dados["concordancia"]
    # Os 9 códigos novos do IT 2025.002 v1.80, que a calculadora 1.7.3 ainda não tem.
    assert concordancia["so_tabela"] == [
        "200057",
        "200058",
        "200059",
        "410038",
        "410039",
        "510002",
        "550030",
        "550031",
        "820010",
    ]
    assert "000007" in concordancia["so_calculadora"] and len(concordancia["so_calculadora"]) == 14
    assert {
        "codigo": "220001",
        "tabela": ["2025-05-05", "2026-01-01"],
        "calculadora": [["2026-01-01", "2026-01-01"]],
    } in concordancia["vigencia_diferente"]
    assert dados["divergencias_da_fonte"] == [
        "nfag-cclass.html: colunas da tabela de exportação ['Valor Deduzido', 'CBS zero ZFM/ALC', 'Fat Conjunto', "
        "'Fat Centralizado'] e da tabela visual ['Valor Deduzido', 'CBS zero ZFM/ALC', 'Fat Conjunto', "
        "'Fat Agregado']",
        'credito-presumido.html: cCredPres 04 com "Apropria Evento" ativo; a planilha do IT 2025.002 v1.70 traz 0, e vale',
    ]


@pytest.mark.parametrize(
    ("texto", "trecho"),
    [
        pytest.param("<html></html>", "sem dadosOriginais", id="sem-json"),
        pytest.param(
            'var dadosOriginais = [{"Cst": "000", "NomeCst": "x", "DthIniVig": null, "DthFimVig": null, '
            + ", ".join(f'"{c}": false' for c in extrator.INDICADORES_CST)
            + ', "ClassificacoesTributarias": [{"Cst": "000", "CodClassTrib": "200001"}]}];',
            "fora do CST",
            id="cclasstrib-de-outro-cst",
        ),
    ],
)
def test_cclasstrib_fora_do_formato_aborta(texto, trecho) -> None:
    with pytest.raises(extrator.ErroExtracao, match=trecho):
        extrator.extrair_cclasstrib(texto)


def test_cclass_fora_do_formato_aborta() -> None:
    cabecalho = '<table id="tabelaParaExportar"><thead><tr><th>Grupo/Código</th><th>Descrição</th>'
    with pytest.raises(extrator.ErroExtracao, match="cabeçalho"):
        extrator.extrair_cclass(
            cabecalho + "<th>Outra</th></tr></thead><tbody></tbody></table>", "x"
        )
    corpo = (
        cabecalho
        + "<th>Valor Deduzido</th></tr></thead><tbody><tr><td>0101001</td><td>a</td><td>9</td></tr>"
    )
    with pytest.raises(extrator.ErroExtracao, match="sem grupo"):
        extrator.extrair_cclass(corpo + "</tbody></table>", "x")


# --- consulta pela data de emissão ------------------------------------------------------------------------------


def test_consulta_respeita_a_vigencia_e_so_afirma_o_que_as_duas_fontes_dizem() -> None:
    assert tabelas.classificacao("220001", date(2025, 12, 31)) is not None
    assert tabelas.classificacao("220001", date(2026, 1, 2)) is None
    assert tabelas.classificacao("000001", date(2025, 5, 4)) is None
    assert tabelas.cst("999", date(2026, 12, 14)) is None
    assert tabelas.existe_classificacao("000001", date(2026, 12, 14)) is True
    assert tabelas.existe_classificacao("999999", date(2026, 12, 14)) is False
    # Só na calculadora (vigência 2027): não afirmado nem negado; antes de 2027, nenhuma das duas tem.
    assert tabelas.existe_classificacao("000007", date(2027, 1, 2)) is None
    assert tabelas.existe_classificacao("000007", date(2026, 12, 14)) is False
    classe = tabelas.classificacao("410026", date(2026, 12, 14))
    assert classe is not None and classe.estorno_cred and classe.tipo_doacao == 1
    assert {"nfag", "nfgas"} <= classe.documentos and "nfcom" in classe.documentos


def test_cclass_por_documento() -> None:
    assert tabelas.cclass("nfag", "0921001") == tabelas.CClass(
        codigo="0921001",
        grupo="092",
        tipo_servico="0",
        deducao=False,
        cbs_zero=False,
        fat_conjunto=True,
        fat_agregado=False,
    )
    gas_deducao = tabelas.cclass("nfgas", "5001001")
    assert gas_deducao is not None and gas_deducao.deducao and gas_deducao.cbs_zero
    assert not gas_deducao.fat_conjunto
    assert tabelas.cclass("nfcom", "0921001") is None


# --- rotas ------------------------------------------------------------------------------------------------------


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


def _cclass(codigo: str):
    def mudar(d: dict) -> None:
        d["det"][0]["prod"]["cClass"] = codigo

    return mudar


def _tp_pag_ant(tipo: str, codigo: str):
    def mudar(d: dict) -> None:
        d["ide"]["tpPagAnt"] = tipo
        d["det"][0]["prod"]["cClass"] = codigo

    return mudar


def _ibs(d: dict) -> dict:
    return d["det"][0]["imposto"]["IBSCBS"]


def _classe_trib(cst: str, codigo: str, sem_grupo: bool = False):
    def mudar(d: dict) -> None:
        _ibs(d).update(CST=cst, cClassTrib=codigo)
        if sem_grupo:
            _ibs(d).pop("gIBSCBS")

    return mudar


def _com_diferimento(d: dict) -> None:
    _ibs(d)["gIBSCBS"]["gCBS"].update(gDif={"pDif_ppm": 1000000, "vDif_cents": 45}, vCBS_cents=0)
    d["total"]["IBSCBSTot"].update(vCBS_cents=0, gCBS={"vDif_cents": 45})


def _agregadora_gas_normal(d: dict) -> None:
    d["det"][0]["gAgregadora"]["cClass"] = "0100101"


RECUSAS_GAS = [
    pytest.param(_cclass("9999999"), "G57 (rejeição 276", id="g57"),
    pytest.param(_cclass("0600101"), "G59 (rejeição 534", id="g59"),
    pytest.param(_tp_pag_ant("1", "0100101"), "rejeição 1028", id="1028"),
    pytest.param(_tp_pag_ant("2", "0210103"), "rejeição 1029", id="1029"),
    pytest.param(_classe_trib("000", "000002"), "G71 (rejeição 388", id="g71"),
    pytest.param(_classe_trib("123", "123456"), "G68 (rejeição 311", id="g68"),
    pytest.param(_com_diferimento, "G104 (rejeição 385", id="g104"),
]


@pytest.mark.parametrize(("mudar", "trecho"), RECUSAS_GAS)
async def test_nfgas_recusa_pela_tabela(cliente, tenant_gas, mudar, trecho) -> None:
    documento = gas.documento()
    mudar(documento)

    resposta = await cliente.post(
        "/v1/nfgas", json=_pedido_gas(documento=documento), headers=tenant_gas["cabecalho"]
    )

    assert resposta.status_code == 422, resposta.text
    assert trecho in resposta.text


async def test_nfgas_agregadora_so_com_cclass_de_faturamento_agregado(cliente, tenant_gas) -> None:
    documento = _agregadora_gas()
    _agregadora_gas_normal(documento)

    resposta = await cliente.post(
        "/v1/nfgas", json=_pedido_gas(documento=documento), headers=tenant_gas["cabecalho"]
    )

    assert resposta.status_code == 422 and "G60 (rejeição 535" in resposta.text


@pytest.mark.parametrize(
    ("tipo", "codigo"),
    [
        pytest.param("1", "0210103", id="tppagant-1-nao-continuado"),
        pytest.param("2", "0100101", id="tppagant-2"),
    ],
)
async def test_nfgas_tp_pag_ant_com_cclass_compativel_passa(
    cliente, tenant_gas, tipo, codigo
) -> None:
    documento = gas.documento()
    _tp_pag_ant(tipo, codigo)(documento)

    resposta = await cliente.post(
        "/v1/nfgas", json=_pedido_gas(documento=documento), headers=tenant_gas["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfgas-1.00/nfgas_v1.00.xsd") == []


async def test_nfgas_cbs_zero_em_manaus_so_com_cclass_que_permite(cliente, tenant_gas) -> None:
    """NT 2026.002 (1022): a CBS zero em ZFM/ALC depende do indicador do cClass; 0100101 (gás natural) não tem."""
    manaus = {"cMun": "1302603", "UF": "AM", "CEP": "69005070"}
    emitente = gas.emitente(ISUFEmit="123456789")
    emitente["enderEmit"].update(manaus)
    documento = gas.documento()
    documento["ide"]["cMunFG"] = "1302603"
    _ibs(documento)["gIBSCBS"]["gCBS"] = {
        "pCBS_ppm": 0,
        "gALCZFMCBS": {"pAliqEfetRegCBS_ppm": 9000, "vTribRegCBS_cents": 225},
        "vCBS_cents": 0,
    }
    documento["total"]["IBSCBSTot"]["vCBS_cents"] = 0

    resposta = await cliente.post(
        "/v1/nfgas",
        json=_pedido_gas(documento=documento, emitente=emitente),
        headers=tenant_gas["cabecalho"],
    )

    assert resposta.status_code == 422, resposta.text
    detalhes = resposta.json()["detalhes"]
    assert [(d["grupo"], d.get("recebido")) for d in detalhes] == [
        ("gCBS.pCBS_ppm", 0),
        ("gCBS.gALCZFMCBS", "cClass sem o indicador de CBS zero em ZFM/ALC"),
    ]


def _ag_estorno(d: dict) -> None:
    _ibs(d)["gEstornoCred"] = {"vIBSEstCred_cents": 1, "vCBSEstCred_cents": 1}


def _ag_doacao_sem_estorno(d: dict) -> None:
    _classe_trib("410", "410026", sem_grupo=True)(d)
    _ibs(d)["indDoacao"] = "1"
    d["total"]["IBSCBSTot"] = dict.fromkeys(
        ("vBCIBSCBS_cents", "vIBSUF_cents", "vIBSMun_cents", "vIBS_cents", "vCBS_cents"), 0
    )


def _ag_bonificacao_com_doacao(d: dict) -> None:
    _classe_trib("410", "410001", sem_grupo=True)(d)
    _ibs(d)["indDoacao"] = "1"


def _ag_doacao_sem_indicador(d: dict) -> None:
    _ag_doacao_sem_estorno(d)
    _ibs(d).pop("indDoacao")
    _ibs(d)["gEstornoCred"] = {"vIBSEstCred_cents": 1, "vCBSEstCred_cents": 1}
    d["total"]["IBSCBSTot"]["gEstornoCred"] = {"vIBSEstCred_cents": 1, "vCBSEstCred_cents": 1}


def _ag_gibscbs_no_cst_410(d: dict) -> None:
    _ibs(d).update(CST="410", cClassTrib="410999")


def _ag_conjunto_com_gibscbs(d: dict) -> None:
    d["det"][0]["prod"]["cClass"] = "0921001"


def _ag_conjunto_sem_item_conjunto(d: dict) -> None:
    d["det"][0]["prod"]["cClass"] = "0601001"


def _ag_agregador_com_cclass_normal(d: dict) -> None:
    d["det"][0]["gAgregadora"]["cClass"] = "0601001"


RECUSAS_AG = [
    pytest.param(ag.documento, _cclass("9999999"), "G69 (rejeição 276", id="g69"),
    pytest.param(ag.documento, _cclass("0921001"), "G71 (rejeição 534", id="g71-regra-06"),
    pytest.param(ag.documento, _cclass("0931001"), "regra 07 (rejeição 1066", id="regra-07"),
    pytest.param(
        _agregador_ag, _ag_agregador_com_cclass_normal, "regra 08 (rejeição 1067", id="regra-08"
    ),
    pytest.param(_conjunto_ag, _ag_conjunto_sem_item_conjunto, "G72 (rejeição 535", id="g72"),
    pytest.param(ag.documento, _ag_conjunto_com_gibscbs, "G73 (rejeição 266", id="g73"),
    pytest.param(ag.documento, _tp_pag_ant("1", "0601001"), "regra 003 (rejeição 1028", id="1028"),
    pytest.param(ag.documento, _tp_pag_ant("2", "0621001"), "regra 004 (rejeição 1029", id="1029"),
    pytest.param(ag.documento, _classe_trib("000", "000002"), "G78 (rejeição 388", id="g78"),
    pytest.param(ag.documento, _ag_gibscbs_no_cst_410, "G79 (rejeição 314", id="g79"),
    pytest.param(ag.documento, _ag_estorno, "G139 (rejeição 303", id="g139"),
    pytest.param(ag.documento, _ag_doacao_sem_indicador, "rejeição 1057", id="1057"),
    pytest.param(ag.documento, _ag_bonificacao_com_doacao, "rejeição 1056", id="1056"),
    pytest.param(ag.documento, _ag_doacao_sem_estorno, "G143 (rejeição 304", id="g143"),
    pytest.param(ag.documento, _com_diferimento, "G109 (rejeição 385", id="g109"),
]


@pytest.mark.parametrize(("montar", "mudar", "trecho"), RECUSAS_AG)
async def test_nfag_recusa_pela_tabela(cliente, tenant_ag, montar, mudar, trecho) -> None:
    documento = montar()
    mudar(documento)

    resposta = await cliente.post(
        "/v1/nfag", json=_pedido_ag(documento=documento), headers=tenant_ag["cabecalho"]
    )

    assert resposta.status_code == 422, resposta.text
    assert trecho in resposta.text


async def test_nfag_doacao_com_estorno_pelo_cclasstrib_410026_sai_no_xsd(
    cliente, tenant_ag
) -> None:
    documento = ag.documento()
    _ag_doacao_sem_estorno(documento)
    _ibs(documento)["gEstornoCred"] = {"vIBSEstCred_cents": 1, "vCBSEstCred_cents": 1}
    documento["total"]["IBSCBSTot"]["gEstornoCred"] = {
        "vIBSEstCred_cents": 1,
        "vCBSEstCred_cents": 1,
    }

    resposta = await cliente.post(
        "/v1/nfag", json=_pedido_ag(documento=documento), headers=tenant_ag["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    assert erros_xsd(resposta.content, "nfag-1.00/nfag_v1.00.xsd") == []


def test_regras_com_cclass_do_proprio_documento_nao_usam_a_tabela_de_outro() -> None:
    """A NFGás confere o cClass na tabela da NFGás: 0921001 (faturamento conjunto da NFAg) não existe nela."""
    assert (
        tabelas.cclass("nfgas", "0921001") is None and tabelas.cclass("nfag", "0921001") is not None
    )


def test_credito_presumido_04_se_apropria_so_pela_nota() -> None:
    """A planilha do IT 2025.002 v1.70 traz 0 em "Apropria via evento?"; a página da SVRS marca o evento."""
    dados = json.loads(extrator.ARQUIVO_VERSIONADO.read_text(encoding="utf-8"))
    por_evento = {c["cCredPres"] for c in dados["credito_presumido"] if c["apropria_evento"]}
    por_nota = {c["cCredPres"] for c in dados["credito_presumido"] if c["apropria_dfe"]}
    assert por_evento == {"01", "02", "03", "08", "09", "12"}
    assert por_nota == {"04", "05", "06", "07", "10", "11", "13"}
