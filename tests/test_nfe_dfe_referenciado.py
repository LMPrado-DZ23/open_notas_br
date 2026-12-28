"""`det/DFeReferenciado` (grupo VC) da NF-e, pela rota e regra a regra.

Fontes: NT 2025.002-RTC v1.62 (p. 6, 7 e 84 a 86; UB95a-20 e UB100-10 nas p. 72 e 75) e MOC 7.0, Anexo I (p. 115).
"""

from __future__ import annotations

import copy
import uuid
from datetime import date

import pytest
from app.contrato_v2 import referencias
from app.contrato_v2.pedido import PedidoV2In
from app.contrato_v2.referencias import avisos_das_referencias, recusar_referencias
from app.contrato_v2.regras_dfe_item import emitente_de_fora
from app.contrato_v2.regras_rtc import Etapa
from app.contrato_v2.simulador import SefazSimulada
from app.core.catalogo_erros import ErroDeCliente
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument
from app.nfe.base import digito_verificador
from pydantic import ValidationError
from scripts.gerar_integracao_v2 import REFERENCIA_NO_ITEM
from sqlalchemy import update

from tests import nfe_conteudo_comum as c
from tests.nfe_comum import tenant_com_escopo
from tests.test_contrato_v2 import _evento
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_nfe_campos_comuns import _com, _item
from tests.test_nfe_combustivel import _avisos, _regras
from tests.test_nfe_referencias_vedadas import _tipo_2_emitida
from tests.test_onb_102_103_nfe_conteudo import NS, _emitir, _erros, _recusa, _t, _tags, _xml

OUTRO_CNPJ = "12345678000195"
ANTES = "2027-03-21T10:00:00-03:00"
MARCO = "2027-03-22T10:00:00-03:00"
VESPERA = "2027-04-25T10:00:00-03:00"
ABRIL = "2027-04-26T10:00:00-03:00"
JANEIRO = "2027-01-04T10:00:00-03:00"


def _chave(cnpj: str = c.CNPJ_FORNECEDOR, numero: int = 321, modelo: str = "55", aamm="2611"):
    base = f"52{aamm}{cnpj}{modelo}001{numero:09d}1{numero:08d}"
    return base + digito_verificador(base)


def _chave_avulsa() -> str:
    """Nota avulsa (série 890 a 899): a chave leva o CNPJ da SEFAZ."""
    base = f"522611{OUTRO_CNPJ}55890000000001100000001"
    return base + digito_verificador(base)


def _ref(corpo: dict, *refs: dict, item: int = 0) -> dict:
    corpo["itens"][item]["DFeReferenciado"] = list(refs)
    return corpo


def _devolucao(*refs: dict, **campos) -> dict:
    """A devolução ao fornecedor com a nota dele referenciada no item, sem `NFref`."""
    corpo = _com(c.devolucao(), **campos)
    del corpo["NFref"]
    return _ref(corpo, *(refs or ({"chaveAcesso": _chave(), "nItem": "3"},)))


def _venda(*refs: dict, **campos) -> dict:
    return _ref(_com(c.venda_interna(), **campos), *refs)


def _em(corpo: dict) -> set[str]:
    """Recusas em produção, onde valem as datas cheias. Nas de 2027 sobram recusas de IBS e CBS do cenário de 2026:
    confere a presença."""
    return set(_regras(_com(corpo, ambiente="producao")))


def _avisos_em(corpo: dict) -> list[tuple[str, str]]:
    return _avisos(_com(corpo, ambiente="producao"))


# ------------------------------------------------------------------ pela rota


async def test_devolucao_com_a_nota_no_item_vai_da_rota_ao_xml(cliente, tenant_pronto):
    inf = await _xml(cliente, tenant_pronto, _devolucao(), "nfe")
    assert inf.find(f"{NS}ide/{NS}NFref") is None
    assert _tags(inf, "det/DFeReferenciado") == ["chaveAcesso", "nItem"]
    assert _t(inf, "det/DFeReferenciado/chaveAcesso") == _chave()
    assert _t(inf, "det/DFeReferenciado/nItem") == "3"
    assert inf.find(f"{NS}det")[-1].tag == f"{NS}DFeReferenciado"


def test_sem_o_grupo_nada_muda():
    assert _erros(c.devolucao()) == []
    assert _erros(_devolucao()) == []


# ------------------------------------------------------------------ devolução (321)


def test_321_sem_referencia_em_lugar_nenhum():
    corpo = c.devolucao()
    del corpo["NFref"]
    assert _regras(corpo) == ["321"]
    for item in corpo["itens"]:
        item["CFOP"] = "5921"  # CFOP que a 321 dispensa, sem referência em lugar nenhum
    assert "321" not in _regras(corpo)


def _dois_itens(cfop: str) -> dict:
    corpo = _devolucao()
    outro = copy.deepcopy(corpo["itens"][0])
    del outro["DFeReferenciado"]
    outro["CFOP"] = cfop
    corpo["itens"].append(outro)
    for tag in corpo["total"]:
        corpo["total"][tag] *= 2
    return corpo


def test_321_por_item_quando_so_alguns_referenciam():
    assert [d["item"] for d in _erros(_dois_itens("5202"))] == [2]
    assert "321" in _regras(_dois_itens("5202"))
    assert "321" not in _regras(_dois_itens("5921"))


# ------------------------------------------------------------------ onde o grupo não cabe


def test_708_na_nfce_e_no_tipo_2():
    corpo = _ref(c.nfce_pagamentos(), {"chaveAcesso": _chave()})
    assert _regras(corpo, "65") == ["708"]
    assert "708" in _regras(_venda({"chaveAcesso": _chave()}, tpImp="6"))


def test_1010_referencia_na_nota_e_no_item():
    assert _regras(_ref(c.devolucao(), {"chaveAcesso": _chave()})) == ["1010"]


def test_1130_chaves_diferentes_fora_da_devolucao():
    dois = (_chave(), _chave(numero=322))
    corpo = _venda({"chaveAcesso": dois[0]})
    assert _erros(corpo) == []
    _ref(corpo, {"chaveAcesso": dois[1]}, item=1)
    assert _regras(corpo) == ["1130"]
    _ref(corpo, {"chaveAcesso": dois[0]}, item=1)
    assert _erros(corpo) == []
    devolucao = _dois_itens("5202")
    _ref(devolucao, {"chaveAcesso": dois[1]}, item=1)
    assert _erros(devolucao) == []


@pytest.mark.parametrize("modelo", ["65", "59"])
def test_679_saida_nao_referencia_documento_de_varejo_desde_14_12(modelo):
    ref = {"chaveAcesso": _chave(modelo=modelo)}
    assert "679" not in _em(_venda(ref))  # DH_EMISSAO é 10/12
    assert "679" in _em(_venda(ref, dhEmi=JANEIRO))
    assert "679" not in _em(_devolucao(ref, dhEmi=JANEIRO))
    # Nem na complementar nem na entrada.
    assert "679" not in _em(_venda(ref, dhEmi=JANEIRO, finNFe="2"))
    assert "679" not in _em(_venda(ref, dhEmi=JANEIRO, tpNF="0"))


# ------------------------------------------------------------------ regras com data


def test_1326_uma_ocorrencia_por_item_desde_22_03_2027():
    dois = ({"chaveAcesso": _chave(), "nItem": "1"}, {"chaveAcesso": _chave(), "nItem": "2"})
    assert "1326" not in _em(_devolucao(*dois, dhEmi=ANTES))
    assert "1326" in _em(_devolucao(*dois, dhEmi=MARCO))
    assert "1326" not in _em(_devolucao(dhEmi=MARCO))


def test_1331_indicador_de_perda_desde_22_03_2027():
    ref = {"chaveAcesso": _chave(), "indRefPerda": "1"}
    assert "1331" not in _em(_devolucao(ref, dhEmi=ANTES))
    assert "1331" in _em(_devolucao(ref, dhEmi=MARCO))


def test_1193_mesmo_emitente_em_todos_os_itens_da_devolucao():
    def corpo(segunda: str, quando: str) -> dict:
        nota = _com(_dois_itens("5202"), dhEmi=quando)
        return _ref(nota, {"chaveAcesso": segunda}, item=1)

    mesmo, outro = _chave(numero=9), _chave(OUTRO_CNPJ)
    filial = _chave("11444777000242")
    assert "1193" not in _em(corpo(outro, ANTES))
    assert "1193" in _em(corpo(outro, MARCO))
    assert "1193" not in _em(corpo(mesmo, MARCO))
    assert "1193" not in _em(corpo(filial, MARCO))


def test_1193_compara_o_cpf_inteiro():
    cpf_a, cpf_b = "00011144477735", "00011144000173"  # iguais até a 8ª posição
    nota = _com(_dois_itens("5202"), dhEmi=MARCO)
    _ref(nota, {"chaveAcesso": _chave(cpf_a)})
    _ref(nota, {"chaveAcesso": _chave(cpf_b)}, item=1)
    assert "1193" in _em(nota)


def test_1193_ignora_a_nota_avulsa_que_leva_o_cnpj_da_sefaz():
    avulsa = _chave_avulsa()
    nota = _com(_dois_itens("5202"), dhEmi=MARCO)
    _ref(nota, {"chaveAcesso": avulsa}, item=1)
    assert "1193" not in _em(nota)


def test_emitente_de_fora_da_devolucao_de_saida():
    """VC02-70 (1194, 22/03/2027) e VC02-72 (1330, 26/04/2027): o `tpNF` da nota referenciada não está na chave."""
    terceiro = {"chaveAcesso": _chave(OUTRO_CNPJ), "nItem": "1"}
    aviso = ("DEVOLUCAO_EMITENTE_DIFERENTE", "det[1]/DFeReferenciado[1]/chaveAcesso")
    assert aviso not in _avisos_em(_devolucao(terceiro, dhEmi=ANTES))
    assert aviso in _avisos_em(_devolucao(terceiro, dhEmi=MARCO))
    assert aviso not in _avisos_em(_venda(terceiro, dhEmi=MARCO))  # não é devolução
    assert not {"1194", "1330"} & _em(_devolucao(terceiro, dhEmi=VESPERA))
    # A regra é da devolução de saída.
    assert not {"1194", "1330"} & _em(_devolucao(terceiro, dhEmi=ABRIL, tpNF="0"))
    assert "1194" in _em(_devolucao(terceiro, dhEmi=ABRIL))
    assert aviso not in _avisos_em(_devolucao(terceiro, dhEmi=ABRIL))
    do_emitente = {"chaveAcesso": _chave(c.EMITENTE["cnpj"]), "nItem": "1"}
    for ref in (do_emitente, {"chaveAcesso": _chave(), "nItem": "1"}):
        assert "1194" not in _em(_devolucao(ref, dhEmi=ABRIL))
        assert aviso not in _avisos_em(_devolucao(ref, dhEmi=MARCO))


def test_1329_chave_invalida_desde_26_04_2027():
    errada = {"chaveAcesso": _chave()[:-1] + str((int(_chave()[-1]) + 1) % 10)}
    assert "1329" not in _em(_devolucao(errada, dhEmi=VESPERA))
    assert "1329" in _em(_devolucao(errada, dhEmi=ABRIL))
    assert "1329" not in _em(_devolucao(dhEmi=ABRIL))


@pytest.mark.parametrize("campo", ["indBemMovelUsado", "gEstornoCred"])
def test_1038_exige_o_documento_no_item_desde_26_04_2027(campo):
    def corpo(quando: str) -> dict:
        nota = _com(c.venda_interna(), dhEmi=quando)
        if campo == "indBemMovelUsado":
            return _item(nota, indBemMovelUsado="1")
        return _item(nota, IBSCBS={
            "CST": "000", "cClassTrib": "000001", "gEstornoCred": {
                "vIBSEstCred_cents": 1, "vCBSEstCred_cents": 1,
            },
        })  # fmt: skip

    assert "1038" not in _em(corpo(VESPERA))
    assert "1038" in _em(corpo(ABRIL))
    assert "1038" not in _em(_ref(corpo(ABRIL), {"chaveAcesso": _chave()}))


def test_1038_nao_alcanca_o_bem_usado_na_entrada():
    nota = _com(c.venda_interna(), dhEmi=ABRIL, tpNF="0")
    assert "1038" not in _em(_item(nota, indBemMovelUsado="1"))


# ------------------------------------------------------------------ regras futuras viram aviso


def test_duplicidade_e_falta_do_nitem_so_avisam():
    """VC02-20 (1072) e VC03-20 (1048): implementação futura."""
    mesmo = {"chaveAcesso": _chave(), "nItem": "1"}
    duplicada = _ref(_dois_itens("5202"), mesmo)
    _ref(duplicada, mesmo, item=1)
    assert _erros(duplicada) == []
    assert ("DFE_REFERENCIADO_DUPLICADO", "det[2]/DFeReferenciado[1]") in _avisos(duplicada)
    sem_item = _devolucao({"chaveAcesso": _chave()})
    assert _erros(sem_item) == []
    assert ("DFE_REFERENCIADO_SEM_NITEM", "det[1]/DFeReferenciado[1]/nItem") in _avisos(sem_item)
    assert not [a for a in _avisos(_devolucao()) if a[0].startswith("DFE_")]


# ------------------------------------------------------------------ exceções que olham a referência


def test_nota_antiga_referenciada_no_item_dispensa_a_694():
    """NA01-20, exceção 3."""

    def corpo(aamm: str) -> set[str]:
        nota = c.interestadual_difal()
        del nota["itens"][0]["ICMSUFDest"]
        for tag in ("vFCPUFDest_cents", "vICMSUFDest_cents", "vICMSUFRemet_cents"):
            nota["total"].pop(tag, None)
        _com(nota, finNFe="4", pag={"detPag": [{"tPag": "90", "vPag_cents": 0}]})
        return _em(_ref(nota, {"chaveAcesso": _chave(aamm=aamm)}))

    assert "694" in corpo("2611")
    assert "694" not in corpo("1511")


def test_referencia_do_item_chega_as_excecoes_do_ibs(monkeypatch):
    """UB95a-20 e UB100-10, exceção 2: a NF-e anterior a 2027 referenciada no item."""
    vistos = []
    from app.rtc import nfe as rtc_nfe

    original = rtc_nfe.conferir_item

    def espiao(registrar, n, ibscbs, contexto, **resto):
        vistos.append((contexto.chaves_referenciadas, contexto.de_nota_anterior_a_2027))
        original(registrar, n, ibscbs, contexto, **resto)

    monkeypatch.setattr(rtc_nfe, "conferir_item", espiao)
    ibscbs = {"CST": "000", "cClassTrib": "000001"}
    _erros(_item(_devolucao(), IBSCBS=ibscbs))
    _erros(_item(_venda({"chaveAcesso": _chave()}), IBSCBS=ibscbs))
    assert vistos[0] == ((_chave(),), True)
    assert vistos[1] == ((), False)


# ------------------------------------------------------------------ leiaute


@pytest.mark.parametrize(
    "ref",
    [
        {},
        {"chaveAcesso": "1" * 43},
        {"chaveAcesso": _chave(), "nItem": "0"},
        {"chaveAcesso": _chave(), "nItem": "991"},
        {"chaveAcesso": _chave(), "indRefPerda": "4"},
    ],
)
def test_leiaute_do_grupo(ref):
    with pytest.raises(ValidationError):
        PedidoV2In.model_validate(_venda(ref))


def test_ate_99_ocorrencias():
    ref = {"chaveAcesso": _chave()}
    PedidoV2In.model_validate(_venda(*[ref] * 99))
    with pytest.raises(ValidationError):
        PedidoV2In.model_validate(_venda(*[ref] * 100))


def test_exemplo_publicado_da_referencia_no_item_e_aceito():
    item = copy.deepcopy(REFERENCIA_NO_ITEM)
    corpo = _devolucao(item["DFeReferenciado"][0])
    assert _erros(corpo) == []


async def test_679_no_item_pelo_tp_imp_da_nota_que_esta_no_motor(cliente, tenant_pronto):
    """VC02-40: o `tpImp` 6 não está na chave; vem do XML gravado. Sem a nota na conta, só aviso."""
    chave = await _tipo_2_emitida(cliente, tenant_pronto)
    corpo = _venda({"chaveAcesso": chave, "nItem": "1"}, referencia=uuid.uuid4().hex)
    erro = await _recusa(cliente, tenant_pronto, corpo, "nfe")
    (detalhe,) = erro["detalhes"]
    assert (detalhe["tag"], detalhe["item"]) == ("DFeReferenciado[1]/chaveAcesso", 1)
    assert "VC02-40 (679)" in detalhe["regra"]

    fora = _venda({"chaveAcesso": _chave(), "nItem": "1"}, referencia=uuid.uuid4().hex)
    resposta = await _emitir(cliente, tenant_pronto, fora, "nfe")
    assert resposta.status_code == 201, resposta.text
    (aviso,) = [a for a in resposta.json()["avisos"] if a["codigo"] == "REFERENCIA_NAO_CONFERIDA"]
    assert (aviso["tag"], aviso["item"]) == ("DFeReferenciado[1]/chaveAcesso", 1)
    assert "VC02-40" in aviso["regra"]

    # Documento que não é NF-e não tem `tpImp` a consultar.
    cte = _venda({"chaveAcesso": _chave(modelo="57"), "nItem": "1"}, referencia=uuid.uuid4().hex)
    resposta = await _emitir(cliente, tenant_pronto, cte, "nfe")
    assert resposta.status_code == 201, resposta.text
    assert "REFERENCIA_NAO_CONFERIDA" not in {a["codigo"] for a in resposta.json()["avisos"]}


@pytest.mark.parametrize(
    ("chave", "destinatario"),
    [(_chave(OUTRO_CNPJ), None), (_chave_avulsa(), c.CNPJ_FORNECEDOR)],
    ids=["destinatário sem CNPJ e CPF", "nota avulsa"],
)
def test_emitente_sem_o_que_comparar_nao_recusa(chave, destinatario):
    assert not emitente_de_fora(chave, c.CNPJ_FORNECEDOR, destinatario)


def _com_dv(base: str) -> str:
    return base + digito_verificador(base)


def _cupom_sat(n_cfe: str, uf: str = "35", aamm: str = "2611", cnpj: str = OUTRO_CNPJ) -> str:
    """CF-e SAT: cUF, AAMM, CNPJ, 59, série do equipamento (9), número do cupom (6), código (6) e DV. A posição do
    `tpEmis` da NF-e cai dentro do número do cupom."""
    return _com_dv(f"{uf}{aamm}{cnpj}59000123456{n_cfe}123456")


@pytest.mark.parametrize("cnpj", [OUTRO_CNPJ, "12ABC34501DE35"], ids=["numérico", "alfanumérico"])
@pytest.mark.parametrize(
    "modelo", ["55", "57", "58", "62", "63", "64", "65", "66", "67", "75", "76", "99"]
)
def test_1329_aceita_a_chave_de_cada_modelo_de_dfe(modelo, cnpj):
    chave = _chave(cnpj, modelo=modelo)
    assert "1329" not in _em(_devolucao({"chaveAcesso": chave, "nItem": "1"}, dhEmi=ABRIL))


@pytest.mark.parametrize("cnpj", [OUTRO_CNPJ, "12ABC34501DE35"], ids=["numérico", "alfanumérico"])
@pytest.mark.parametrize("n_cfe", ["001012", "000012", "123012", "123456", "000001", "999999"])
def test_1329_aceita_o_cupom_sat_com_qualquer_numero(n_cfe, cnpj):
    """NT 2025.002-RTC v1.62, p. 85, VC02-03, observação 1: todos os modelos de DF-e."""
    chave = _cupom_sat(n_cfe, cnpj=cnpj)
    assert "1329" not in _em(_devolucao({"chaveAcesso": chave, "nItem": "1"}, dhEmi=ABRIL))


@pytest.mark.parametrize(
    "chave",
    [
        _cupom_sat("001012", uf="99"),
        _cupom_sat("001012", aamm="2613"),
        _cupom_sat("001012", aamm="9901"),
        _cupom_sat("001012", cnpj="0" * 14),
        _cupom_sat("000000"),
        _cupom_sat("001012")[:43] + str((int(_cupom_sat("001012")[43]) + 1) % 10),
    ],
    ids=["UF", "mês", "ano futuro", "documento zerado", "número zerado", "DV"],
)
def test_1329_ainda_recusa_o_cupom_sat_impossivel(chave):
    assert "1329" in _em(_devolucao({"chaveAcesso": chave, "nItem": "1"}, dhEmi=ABRIL))


def _canceladas(avisos: list[dict]) -> list[tuple[str, int | None, str]]:
    return [
        (a["tag"], a["item"], a["regra"].split(", ")[1])
        for a in avisos
        if a["codigo"] == "REFERENCIA_CANCELADA"
    ]


async def _nota_propria(cliente, tenant) -> tuple[str, str]:
    referencia = uuid.uuid4().hex
    resposta = await _emitir(cliente, tenant, c.venda_interna() | {"referencia": referencia}, "nfe")
    assert resposta.status_code == 201, resposta.text
    return referencia, resposta.json()["chave"]


async def _cancelada(cliente, tenant) -> str:
    referencia, chave = await _nota_propria(cliente, tenant)
    cancelada, _ = await _evento(cliente, tenant, referencia)
    assert cancelada.json()["estado"] == "registrado", cancelada.text
    return chave


async def _ambiente_da_nota(sessao, chave: str, ambiente: AmbienteFiscal) -> None:
    await sessao.execute(
        update(FiscalDocument).where(FiscalDocument.chave == chave).values(ambiente=ambiente)
    )
    await sessao.commit()


async def _cancelada_em_producao(cliente, tenant, sessao) -> str:
    chave = await _cancelada(cliente, tenant)
    await _ambiente_da_nota(sessao, chave, AmbienteFiscal.PRODUCAO)
    return chave


def _citando(chave: str) -> tuple[dict, dict]:
    """A nota citada no cabeçalho (`refNFe` e `refNFeSig`, de código zerado) e no item; juntos a VC01-20 recusa."""
    sig = _com_dv(chave[:35] + "0" * 8)
    cabecalho = c.venda_interna() | {"NFref": [{"refNFe": chave}, {"refNFeSig": sig}]}
    item = _venda({"chaveAcesso": chave, "nItem": "1"})
    return cabecalho | {"referencia": uuid.uuid4().hex}, item | {"referencia": uuid.uuid4().hex}


async def _emitidas(cliente, tenant, chave: str) -> list[tuple[str, int | None, str]]:
    """Emite as duas notas que citam a `chave`; a repetição devolve os mesmos avisos."""
    achadas = []
    for corpo in _citando(chave):
        resposta = await _emitir(cliente, tenant, corpo, "nfe")
        assert resposta.status_code == 201, resposta.text
        repetida = await _emitir(cliente, tenant, corpo, "nfe")
        assert (repetida.status_code, repetida.json()["avisos"]) == (200, resposta.json()["avisos"])
        achadas += _canceladas(resposta.json()["avisos"])
    return achadas


AS_TRES = [
    ("NFref[1]/refNFe", None, "grupo 3A"),
    ("NFref[2]/refNFeSig", None, "grupo 3A"),
    ("DFeReferenciado[1]/chaveAcesso", 1, "grupo 3B"),
]


async def test_fora_dos_casos_a_nota_propria_cancelada_so_avisa(cliente, tenant_pronto):
    """Venda que cita a nota cancelada: nenhuma das regras a alcança hoje."""
    referencia, chave = await _nota_propria(cliente, tenant_pronto)
    assert await _emitidas(cliente, tenant_pronto, chave) == []
    cancelada, _ = await _evento(cliente, tenant_pronto, referencia)
    assert cancelada.status_code == 201, cancelada.text
    assert await _emitidas(cliente, tenant_pronto, chave) == AS_TRES


def _pedido(corpo: dict, **campos) -> PedidoV2In:
    return PedidoV2In.model_validate(corpo | campos)


def _complementar(chave: str, **campos) -> dict:
    return c.complementar() | {"NFref": [{"refNFe": chave}]} | campos


def _governo(chave: str, **campos) -> dict:
    compra = {"tpEnteGov": "1", "pRedutor_ppm": 0, "tpOperGov": "2", "refDFeAnt": [chave]}
    return c.venda_interna() | {"gCompraGov": compra} | campos


def _no_item(chave: str, **campos) -> dict:
    return _venda({"chaveAcesso": chave, "nItem": "1"}, **campos)


async def _recusas(sessao, tenant, corpo: dict, modelo: str = "55") -> list[tuple[str, str]]:
    conta = uuid.UUID(tenant["tenant"]["id"])
    try:
        await recusar_referencias(sessao, conta, _pedido(corpo), modelo)
    except ErroDeCliente as erro:
        return [
            (d["tag"], d["regra"].split(", ")[1].split(":")[0]) for d in erro.extras["detalhes"]
        ]
    return []


def _em_producao(dia: str) -> dict:
    return {"ambiente": "producao", "dhEmi": f"{dia}T10:00:00-03:00"}


@pytest.mark.parametrize(
    ("monta", "antes", "desde", "achada"),
    [
        (_complementar, "2027-04-25", "2027-04-26", ("NFref[1]/refNFe", "3BA02-30 (686)")),
        (
            _no_item,
            "2027-04-25",
            "2027-04-26",
            ("DFeReferenciado[1]/chaveAcesso", "3VC02-10 (1343)"),
        ),
        (_governo, "2026-08-02", "2026-08-03", ("gCompraGov/refDFeAnt[1]", "BB05-170 (1214)")),
    ],
    ids=["686", "1343", "1214"],
)
async def test_cada_regra_recusa_a_cancelada_desde_a_vigencia(
    cliente, tenant_pronto, sessao_db, monta, antes, desde, achada
):
    chave = await _cancelada_em_producao(cliente, tenant_pronto, sessao_db)
    recusa = monta(chave, **_em_producao(desde))
    assert await _recusas(sessao_db, tenant_pronto, recusa) == [achada]
    assert await _recusas(sessao_db, tenant_pronto, monta(chave, **_em_producao(antes))) == []
    # Antes da vigência, o aviso segue.
    avisos = await avisos_das_referencias(
        sessao_db,
        uuid.UUID(tenant_pronto["tenant"]["id"]),
        _pedido(monta(chave, **_em_producao(antes))),
    )
    assert [t for t, _, _ in _canceladas([a.model_dump() for a in avisos])] == [achada[0]]


async def test_excecoes_das_regras_da_cancelada(cliente, tenant_pronto, sessao_db):
    chave = await _cancelada_em_producao(cliente, tenant_pronto, sessao_db)
    abril = _em_producao("2027-04-26")
    de_outra_uf = c.EMITENTE | {"uf": "SP"}
    for corpo, modelo in [
        # Exceção 1 da 1343 e da 1214, e "UF igual à do emitente" na 686.
        (_complementar(chave, emitente=de_outra_uf, **abril), "55"),
        (_no_item(chave, emitente=de_outra_uf, **abril), "55"),
        (_governo(chave, emitente=de_outra_uf, **abril), "55"),
        # A 1343 é do modelo 55; a 686, só da complementar.
        (_no_item(chave, **abril), "65"),
        (_complementar(chave, finNFe="1", **abril), "55"),
    ]:
        assert await _recusas(sessao_db, tenant_pronto, corpo, modelo) == []
    # Só a referência à cancelada é recusada; a desconhecida ao lado segue como hoje.
    duas = _complementar(chave, NFref=[{"refNFe": chave}, {"refNFe": _chave()}], **abril)
    assert await _recusas(sessao_db, tenant_pronto, duas) == [("NFref[1]/refNFe", "3BA02-30 (686)")]
    # A `refNFeSig` não é a tag das regras: só aviso.
    sig = _com_dv(chave[:35] + "0" * 8)
    corpo = _complementar(chave, NFref=[{"refNFeSig": sig}], **abril)
    assert await _recusas(sessao_db, tenant_pronto, corpo) == []


async def test_complementar_de_nota_cancelada_nao_gasta_numero(cliente, tenant_pronto, monkeypatch):
    vigente = Etapa("teste", homologacao=date(2026, 1, 1), producao=date(2026, 1, 1))
    monkeypatch.setattr(referencias, "ETAPA_3", vigente)
    chave = await _cancelada(cliente, tenant_pronto)
    antes = await _emitir(
        cliente, tenant_pronto, c.venda_interna() | {"referencia": uuid.uuid4().hex}, "nfe"
    )
    erro = await _recusa(cliente, tenant_pronto, _complementar(chave), "nfe")
    (detalhe,) = erro["detalhes"]
    assert detalhe["tag"] == "NFref[1]/refNFe"
    assert "3BA02-30 (686)" in detalhe["regra"]
    depois = await _emitir(
        cliente, tenant_pronto, c.venda_interna() | {"referencia": uuid.uuid4().hex}, "nfe"
    )
    assert depois.json()["numero"] == antes.json()["numero"] + 1


async def test_cancelamento_sem_confirmacao_avisa_e_nao_recusa(
    cliente, tenant_pronto, sessao_db, monkeypatch
):
    referencia, chave = await _nota_propria(cliente, tenant_pronto)

    async def queda(self, **_):
        raise TimeoutError

    with monkeypatch.context() as sem_resposta:
        sem_resposta.setattr(SefazSimulada, "enviar", queda)
        await _evento(cliente, tenant_pronto, referencia)
    await _ambiente_da_nota(sessao_db, chave, AmbienteFiscal.PRODUCAO)
    corpo = _complementar(chave, **_em_producao("2027-04-26"))
    assert await _recusas(sessao_db, tenant_pronto, corpo) == []
    avisos = await avisos_das_referencias(
        sessao_db, uuid.UUID(tenant_pronto["tenant"]["id"]), _pedido(corpo)
    )
    (aviso,) = [a for a in avisos if a.codigo == "REFERENCIA_CANCELADA"]
    assert "sem confirmação" in aviso.mensagem


async def test_nota_cancelada_de_outra_conta_nao_e_revelada(cliente, tenant_pronto, sessao_db):
    chave = await _cancelada_em_producao(cliente, tenant_pronto, sessao_db)
    outro = await tenant_com_escopo(cliente)
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=outro["cabecalho"],
    )
    assert enviado.status_code == 201, enviado.text
    await _ambiente_da_nota(sessao_db, chave, AmbienteFiscal.HOMOLOGACAO)
    assert await _emitidas(cliente, outro, chave) == []
    await _ambiente_da_nota(sessao_db, chave, AmbienteFiscal.PRODUCAO)
    corpo = _complementar(chave, **_em_producao("2027-04-26"))
    assert await _recusas(sessao_db, outro, corpo) == []


@pytest.mark.parametrize(
    ("da_nota", "do_pedido"),
    [(AmbienteFiscal.HOMOLOGACAO, "producao"), (AmbienteFiscal.PRODUCAO, "homologacao")],
)
async def test_nota_cancelada_de_outro_ambiente_e_como_desconhecida(
    cliente, tenant_pronto, sessao_db, da_nota, do_pedido
):
    chave = await _cancelada(cliente, tenant_pronto)
    await _ambiente_da_nota(sessao_db, chave, da_nota)
    campos = {"ambiente": do_pedido, "dhEmi": "2027-04-26T10:00:00-03:00"}
    conta = uuid.UUID(tenant_pronto["tenant"]["id"])
    for corpo in (_complementar(chave, **campos), _no_item(chave, **campos)):
        assert await _recusas(sessao_db, tenant_pronto, corpo) == []
        avisos = await avisos_das_referencias(sessao_db, conta, _pedido(corpo))
        assert "REFERENCIA_CANCELADA" not in {a.codigo for a in avisos}
