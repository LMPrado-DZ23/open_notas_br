"""CBS zero de 01/01/2027 em diante na NFAg e na NFGás, cujo leiaute não traz o CRT: decide o regime do cadastro fiscal.

NT 2026.004 v1.02 §3 de cada modelo (rejeição 326): "A alíquota da CBS (tag: pCBS) deve ser igual a alíquota vigente para o
período conforme legislação", com três exceções (tributação regular, `gALCZFMCBS` e compra da União). O Simples não é uma
delas. PostgreSQL real, cadastro pela rota `PUT /v1/me/config-fiscal` e autorizador falso.
"""

from __future__ import annotations

import uuid
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest
from app.dfe_servicos import ibscbs, regime_cadastro
from app.dfe_servicos.ibscbs import IbsCbsDfeIn
from app.nfag.pedido import ROTULOS_IBSCBS as ROTULOS_NFAG
from app.nfgas.pedido import ROTULOS_IBSCBS as ROTULOS_NFGAS
from app.tributario import aviso_total_dfe

from tests.test_aviso_total_dfe import CALCULO, _pedido_em_tags, _preparar
from tests.test_aviso_total_dfe import _circuitos_limpos as _circuitos_limpos

EM_2026, NA_TRANSICAO, EM_2027 = (
    "2026-12-20T10:00:00-03:00",
    "2027-02-10T10:00:00-03:00",
    "2027-03-10T10:00:00-03:00",
)
MODELOS = ("nfag", "nfgas")
INICIO = "2025-01-01"
NORMAL = {"regime_tributario": 3, "simples_nacional": False}
SIMPLES = {"regime_tributario": 1, "simples_nacional": True}
EXCESSO = {"regime_tributario": 2, "simples_nacional": True}
MEI = {"regime_tributario": 4, "simples_nacional": True, "optante_mei": True}

#: (cadastros gravados, o que a recusa de 2027 diz do cadastro ou `None` quando aceita com aviso)
CADASTROS: dict[str, tuple[list[dict[str, Any]], str | None]] = {
    "sem-cadastro": ([], None),
    "normal": ([NORMAL | {"regime_inicio": INICIO}], "regime normal (CRT 3)"),
    "normal-sem-vigencia": ([NORMAL], None),
    "excesso-de-sublimite": ([EXCESSO | {"regime_inicio": INICIO}], None),
    "simples": ([SIMPLES | {"regime_inicio": INICIO}], "Simples Nacional (CRT 1)"),
    "simples-sem-vigencia": ([SIMPLES], None),
    "mei": ([MEI | {"regime_inicio": INICIO}], "MEI (CRT 4)"),
    "contraditorio": (
        [{"regime_tributario": 3, "simples_nacional": True, "regime_inicio": INICIO}],
        None,
    ),
    "de-outro-cnpj": (
        [NORMAL | {"regime_inicio": INICIO, "cnpj_prestador": "11444777000161"}],
        None,
    ),
    "do-outro-ambiente": ([NORMAL | {"regime_inicio": INICIO, "ambiente": "producao"}], None),
    "divergentes": (
        [
            NORMAL | {"regime_inicio": INICIO},
            SIMPLES | {"regime_inicio": INICIO, "municipio_ibge": "4304606"},
        ],
        None,
    ),
}


async def _cadastrar(cliente, cabecalho: dict[str, str], cadastros: list[dict[str, Any]]) -> None:
    for cadastro in cadastros:
        gravado = await cliente.put(
            "/v1/me/config-fiscal",
            json={"municipio_ibge": "4314902", "ambiente": "homologacao", **cadastro},
            headers=cabecalho,
        )
        assert gravado.status_code == 200, gravado.text


def _pedido(modelo: str, quando: str) -> dict[str, Any]:
    """O pedido do ano com a CBS zerada no item e no total."""
    corpo = _pedido_em_tags(modelo, quando)
    documento = corpo["documento"]
    documento["det"][0]["imposto"]["IBSCBS"]["gIBSCBS"]["gCBS"] = {"pCBS_ppm": 0, "vCBS_cents": 0}
    documento["total"]["IBSCBSTot"]["vCBS_cents"] = 0
    return corpo


def _v2(corpo: dict[str, Any], referencia: str) -> dict[str, Any]:
    return {**corpo, "referencia": referencia, "ambiente": "simulacao", "calculo": CALCULO}


async def _tres_rotas(cliente, modelo: str, corpo: dict[str, Any], cabecalho: dict[str, str]):
    """O que só gera, a emissão do v1 e a do v2 em simulação."""
    referencia = uuid.uuid4().hex
    com_serie = {**corpo, "serie": 1}
    return (
        await cliente.post(f"/v1/{modelo}", json=com_serie, headers=cabecalho),
        await cliente.post(
            f"/v1/{modelo}/emitir",
            json=com_serie,
            headers={**cabecalho, "Idempotency-Key": uuid.uuid4().hex},
        ),
        await cliente.post(
            f"/v2/{modelo}/documentos",
            json=_v2(corpo, referencia),
            headers={**cabecalho, "Idempotency-Key": referencia},
        ),
    )


@pytest.mark.parametrize("nome", CADASTROS)
@pytest.mark.parametrize("modelo", MODELOS)
async def test_em_2027_decide_o_regime_do_cadastro(
    cliente, sessao_db, transporte_falso, tenant_pronto, modelo: str, nome: str
) -> None:
    cadastros, recusa = CADASTROS[nome]
    cabecalho = await _preparar(modelo, cliente, sessao_db, transporte_falso, tenant_pronto)
    await _cadastrar(cliente, cabecalho, cadastros)
    gerada, emitida, v2 = await _tres_rotas(cliente, modelo, _pedido(modelo, EM_2027), cabecalho)

    if recusa is not None:
        for resposta in (gerada, emitida, v2):
            assert resposta.status_code == 422, resposta.text
            (detalhe,) = resposta.json()["detalhes"]
            assert detalhe["grupo"] == "gCBS.pCBS_ppm" and detalhe["item"] == 1
            assert (detalhe["esperado"], detalhe["recebido"]) == ([104000], 0)
            assert "rejeição 326" in detalhe["regra"] and recusa in detalhe["regra"]
            assert "PUT /v1/me/config-fiscal" in detalhe["regra"]
        return
    assert gerada.status_code == 200, gerada.text
    assert gerada.headers["X-Aviso"] == "CBS_ZERO_SEM_REGRA"
    assert emitida.status_code == 200 and emitida.json()["autorizado"], emitida.text
    assert v2.status_code == 201 and v2.json()["estado"] == "autorizado", v2.text
    [aviso] = emitida.json()["avisos"]
    assert [aviso] == v2.json()["avisos"]
    assert aviso["codigo"] == "CBS_ZERO_SEM_REGRA"
    for trecho in ("item 1 ", "analogia com a NFCom", "pode rejeitar com 326", "regime_inicio"):
        assert trecho in aviso["mensagem"]
    lida = await cliente.get(
        f"/v2/{modelo}/documentos/{v2.json()['referencia']}", headers=cabecalho
    )
    assert lida.json()["avisos"] == [aviso]


@pytest.mark.parametrize(
    "nome", ["sem-cadastro", "normal", "excesso-de-sublimite", "simples", "mei"]
)
@pytest.mark.parametrize("modelo", MODELOS)
async def test_em_2026_a_nota_tecnica_fixa_o_percentual(
    cliente, sessao_db, transporte_falso, tenant_pronto, modelo: str, nome: str
) -> None:
    """§3, regra de 2026: 0,90%, com zero só na tributação regular e na área incentivada. O regime não muda nada."""
    cabecalho = await _preparar(modelo, cliente, sessao_db, transporte_falso, tenant_pronto)
    await _cadastrar(cliente, cabecalho, CADASTROS[nome][0])
    for resposta in await _tres_rotas(cliente, modelo, _pedido(modelo, EM_2026), cabecalho):
        assert resposta.status_code == 422, resposta.text
        (detalhe,) = resposta.json()["detalhes"]
        assert (detalhe["esperado"], detalhe["recebido"]) == ([9000, 104000], 0)
        assert "rejeição 326" in detalhe["regra"] and "cadastro" not in detalhe["regra"]


@pytest.mark.parametrize("modelo", MODELOS)
async def test_a_aliquota_vigente_passa_sem_aviso_no_regime_normal(
    cliente, sessao_db, transporte_falso, tenant_pronto, modelo: str
) -> None:
    cabecalho = await _preparar(modelo, cliente, sessao_db, transporte_falso, tenant_pronto)
    await _cadastrar(cliente, cabecalho, CADASTROS["normal"][0])
    corpo = _pedido_em_tags(modelo, EM_2027)
    gerada, emitida, v2 = await _tres_rotas(cliente, modelo, corpo, cabecalho)
    assert gerada.status_code == 200 and "X-Aviso" not in gerada.headers, gerada.text
    assert emitida.json()["avisos"] == v2.json()["avisos"] == []


@pytest.mark.parametrize("modelo", MODELOS)
async def test_na_transicao_a_cbs_zero_ja_segue_o_cadastro(
    cliente, sessao_db, transporte_falso, tenant_pronto, modelo: str
) -> None:
    """A NT 2027.001 (p. 3) só acrescenta 0,9% às alíquotas até 28/02/2027: a zero continua sem fundamento na nota, com o
    aviso sem o cadastro e com a 326 no regime normal, que aceita as duas alíquotas."""
    cabecalho = await _preparar(modelo, cliente, sessao_db, transporte_falso, tenant_pronto)
    corpo = _pedido(modelo, NA_TRANSICAO)
    gerada, emitida, _ = await _tres_rotas(cliente, modelo, corpo, cabecalho)
    assert gerada.headers["X-Aviso"] == "CBS_ZERO_SEM_REGRA"
    assert [aviso["codigo"] for aviso in emitida.json()["avisos"]] == ["CBS_ZERO_SEM_REGRA"]
    await _cadastrar(cliente, cabecalho, CADASTROS["normal"][0])
    for resposta in await _tres_rotas(cliente, modelo, corpo, cabecalho):
        assert resposta.status_code == 422, resposta.text
        (detalhe,) = resposta.json()["detalhes"]
        assert (detalhe["esperado"], detalhe["recebido"]) == ([9000, 104000], 0)
        assert "rejeição 326" in detalhe["regra"]


# ------------------------------------------------------------------------------------- regra e exceções da nota técnica


def _grupo(cbs: dict[str, Any], **extra: Any) -> IbsCbsDfeIn:
    return IbsCbsDfeIn.model_validate(
        {
            "CST": "000",
            "cClassTrib": "000001",
            "gIBSCBS": {
                "vBC_cents": 10000,
                "gIBSUF": {"pIBSUF_ppm": 500, "vIBSUF_cents": 5},
                "gIBSMun": {"pIBSMun_ppm": 500, "vIBSMun_cents": 5},
                "vIBS_cents": 10,
                "gCBS": cbs,
                **extra,
            },
        }
    )


def _regras_326(grupo: IbsCbsDfeIn, crt: str | None, rotulos, compra=None) -> list[dict[str, Any]]:
    """As recusas da alíquota da CBS do item em 2027, com o regime do cadastro."""
    contexto = ibscbs.contexto(
        emissao=date(2027, 3, 10),
        ambiente="producao",
        cmun_fg="4314902",
        cmun_emit="4314902",
        isuf_emit=None,
        cnpj_emit="11222333000181",
        cnpj_dest=None,
        compra_gov=compra,
        modelo="nfag",
    )
    erros = ibscbs.Coletor()
    zero, rotulos = ibscbs.cbs_zero_pelo_cadastro(contexto, rotulos, grupo, crt)
    ibscbs.conferir_item(erros, 1, grupo, contexto=contexto, rotulos=rotulos, cbs_zero=zero)
    return [
        e for lista in erros.itens.values() for e in lista if "rejeição 326" in e.get("regra", "")
    ]


REGULAR = {
    "CSTReg": "000",
    "cClassTribReg": "000001",
    "pAliqEfetRegIBSUF_ppm": 500,
    "vTribRegIBSUF_cents": 5,
    "pAliqEfetRegIBSMun_ppm": 500,
    "vTribRegIBSMun_cents": 5,
    "pAliqEfetRegCBS_ppm": 104000,
    "vTribRegCBS_cents": 1040,
}
INCENTIVADA = {"pAliqEfetRegCBS_ppm": 104000, "vTribRegCBS_cents": 1040}


@pytest.mark.parametrize("rotulos", [ROTULOS_NFAG, ROTULOS_NFGAS], ids=MODELOS)
@pytest.mark.parametrize("crt", ["1", "3", "4"])
def test_as_excecoes_da_nota_tecnica_passam_em_qualquer_regime(crt: str, rotulos) -> None:
    zero = {"pCBS_ppm": 0, "vCBS_cents": 0}
    assert _regras_326(_grupo(zero, gTribRegular=REGULAR), crt, rotulos) == []
    assert _regras_326(_grupo(zero | {"gALCZFMCBS": INCENTIVADA}), crt, rotulos) == []
    uniao = SimpleNamespace(tpEnteGov="1", pRedutor_ppm=397000, tpOperGov="1")
    soma = _grupo({"pCBS_ppm": 105000, "vCBS_cents": 1050})
    assert _regras_326(soma, crt, rotulos, uniao) == []
    [recusa] = _regras_326(_grupo(zero), crt, rotulos, uniao)
    assert recusa["esperado"] == [105000]


@pytest.mark.parametrize("crt", [None, "1", "2", "3", "4"])
def test_outra_aliquota_e_recusada_sem_falar_do_cadastro(crt: str | None) -> None:
    grupo = _grupo({"pCBS_ppm": 9000, "vCBS_cents": 90})
    [recusa] = _regras_326(grupo, crt, ROTULOS_NFAG)
    assert recusa["recebido"] == 9000 and "cadastro" not in recusa["regra"]


def test_item_sem_gibscbs_nao_tem_o_que_conferir() -> None:
    grupo = IbsCbsDfeIn.model_validate({"CST": "410", "cClassTrib": "410999"})
    assert _regras_326(grupo, "3", ROTULOS_NFAG) == []


# ------------------------------------------------------------------------------------------------ regime na data


def _config(**campos: Any) -> Any:
    return SimpleNamespace(
        **{
            "regime_tributario": 3,
            "simples_nacional": False,
            "optante_mei": False,
            "regime_inicio": date(2027, 1, 1),
            "regimes_anteriores": None,
            **campos,
        }
    )


@pytest.mark.parametrize(
    ("config", "dia", "crt"),
    [
        (_config(), date(2027, 1, 1), "3"),
        (_config(), date(2026, 12, 31), None),
        (_config(regime_inicio=None), date(2027, 1, 1), None),
        (_config(regime_tributario=1), date(2027, 1, 1), None),
        (_config(**SIMPLES), date(2027, 1, 1), "1"),
        (_config(**EXCESSO), date(2027, 1, 1), "2"),
        (_config(regime_tributario=4, simples_nacional=True), date(2027, 1, 1), None),
        (_config(**MEI), date(2027, 1, 1), "4"),
        (_config(regime_tributario=4, optante_mei=True), date(2027, 1, 1), "4"),
        (_config(regime_tributario=1, optante_mei=True), date(2027, 1, 1), None),
    ],
)
def test_regime_atual_so_com_vigencia_e_sem_contradicao(config, dia: date, crt) -> None:
    assert regime_cadastro.crt_na_data(config, dia) == crt


@pytest.mark.parametrize(
    ("simples", "mei", "crt"), [(False, False, "3"), (True, False, None), (True, True, "4")]
)
def test_regime_anterior_vale_nos_dias_dele(simples: bool, mei: bool, crt) -> None:
    """Do Simples anterior não se sabe se estourou o sublimite: não se afirma o CRT."""
    periodo = {
        "inicio": "2026-01-01",
        "fim": "2026-12-31",
        "simples_nacional": simples,
        "optante_mei": mei,
    }
    config = _config(regimes_anteriores=[periodo])
    assert regime_cadastro.crt_na_data(config, date(2026, 1, 1)) == crt
    assert regime_cadastro.crt_na_data(config, date(2026, 12, 31)) == crt
    assert regime_cadastro.crt_na_data(config, date(2025, 12, 31)) is None


# ------------------------------------------------------------------------------------------ avisos que saem do XML


def _xml(dentro: str, *, mod: str = "75", c_class: str = "000001", dia: str = EM_2027) -> str:
    return (
        f"<x><ide><mod>{mod}</mod><dhEmi>{dia}</dhEmi></ide>"
        '<det nItem="1"><gAjuste/></det><det nItem="2"><gNormal><imposto><IBSCBS>'
        f"<cClassTrib>{c_class}</cClassTrib>{dentro}</IBSCBS></imposto></gNormal></det></x>"
    )


ZERO = "<gIBSCBS><gCBS><pCBS>0.00</pCBS></gCBS></gIBSCBS>"


@pytest.mark.parametrize(
    ("xml", "avisa"),
    [
        (_xml(ZERO), True),
        (_xml(ZERO, mod="76"), True),
        (_xml(ZERO, mod="62"), False),
        (_xml(ZERO, dia=EM_2026), False),
        (_xml(ZERO, dia="2028-01-01T00:00:00-03:00"), False),  # sem alíquota publicada
        (_xml(ZERO.replace("0.00", "10.40")), False),
        (_xml(ZERO.replace("</gIBSCBS>", "<gTribRegular/></gIBSCBS>")), False),
        (_xml(ZERO.replace("</gCBS>", "<gALCZFMCBS/></gCBS>")), False),
        (_xml(ZERO, c_class="410999"), False),  # não é de alíquota padrão
        (_xml(ZERO, c_class="999999"), False),
        (_xml(""), False),
    ],
)
def test_quando_a_cbs_zero_avisa(xml: str, avisa: bool) -> None:
    avisos = aviso_total_dfe.avisos_do_xml(xml)
    assert [aviso.codigo for aviso in avisos] == ["CBS_ZERO_SEM_REGRA"] * avisa
    assert all("item 2 " in aviso.mensagem for aviso in avisos)


@pytest.mark.parametrize("grupo", ["imposto", "imp"])
@pytest.mark.parametrize(
    ("mudancas", "avisa"),
    [
        ({}, True),
        ({"<CRT>1</CRT>": "<CRT>2</CRT>"}, True),
        ({"<CRT>1</CRT>": "<CRT>3</CRT>"}, False),
        ({"<CRT>1</CRT>": "<CRT>1</CRT><tpRegimeIBSCBS>1</tpRegimeIBSCBS>"}, False),
        ({"<mod>62</mod>": "<mod>57</mod>"}, False),
        ({"2027-03-01": "2027-02-28"}, False),
        ({"2027-03-01": "2027-02-28", "<tpAmb>1</tpAmb>": "<tpAmb>2</tpAmb>"}, True),
        ({"<GRUPO/>": "<GRUPO><IBSCBS/></GRUPO>"}, False),
    ],
)
def test_item_do_simples_sem_o_grupo_avisa(
    grupo: str, mudancas: dict[str, str], avisa: bool
) -> None:
    """NT 2026.005 v1.02 §2.2 e regra 1101: em homologação, sempre; em produção, desde 01/03/2027 (pp. 3 e 7)."""
    xml = (
        "<x><ide><tpAmb>1</tpAmb><mod>62</mod><dhEmi>2027-03-01T00:00:00-03:00</dhEmi></ide>"
        "<emit><CRT>1</CRT></emit><GRUPO><IBSCBS/></GRUPO><GRUPO/></x>"
    )
    for velho, novo in mudancas.items():
        assert velho in xml
        xml = xml.replace(velho, novo)
    # O grupo vazio de antes de 01/03/2027 tem também o aviso da regra adiada, que é de outro teste.
    codigos = [
        a.codigo
        for a in aviso_total_dfe.avisos_do_xml(xml.replace("GRUPO", grupo))
        if a.codigo != "SIMPLES_REGRA_ADIADA"
    ]
    assert codigos == ["SIMPLES_SEM_GTRIBSN"] * avisa
