"""CST, cClassTrib e alíquota do IBS/CBS pelas tabelas oficiais: CT-e regra a regra e as rotas de todos os documentos.

Fontes: NT CT-e 2025.001 v1.14b §5, NT CT-e 2026.004 v1.02 §3 e NT CT-e 2026.005 SN v1.02 §6; tabela da SVRS
(`sources/oficiais/rtc-tabelas-svrs-2026-12-15`). Pelas rotas, com PostgreSQL real e transporte falso, a recusa vem antes
do certificado (o tenant não tem nenhum), do número e da rede. NF-e regra a regra: `tests/test_rtc_documentos.py`.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal as D
from typing import Any

import pytest
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.cte import ibscbs as cte
from app.cte import ibscbs_pedido
from app.cte.schemas import CTeIn, IbsCbsIn
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument
from app.db.models.numeracao import NumeracaoIdentidade
from app.nfe.gerador import gerar_nfe
from app.nfe.pedido import PedidoNfeIn, montar_nota
from lxml import etree
from sqlalchemy import func, select

from tests import ctesimp_comum
from tests import nfe_conteudo_comum as c
from tests.contrato_v2_comum import cabecalho
from tests.cte_comum import ibscbs_2026
from tests.cte_comum import pedido as pedido_cte
from tests.nfe_comum import ITEM_DECLARADO, NOTA_DECLARADA, tenant_com_escopo

DIA = date(2026, 12, 14)
EM_2027 = {"emissao": date(2027, 3, 1)}
VENDA = "000001"


def _parcela(aliquota: str, **extra: Any) -> cte.Parcela:
    return cte.Parcela(aliquota=D(aliquota), valor=D(0), **extra)


def _valores(uf="0.10", mun="0", cbs="0.90", regular=None, **extra: Any) -> cte.ValoresIbsCbs:
    return cte.ValoresIbsCbs(
        base=D(100),
        ibs_uf=_parcela(uf, **extra),
        ibs_mun=_parcela(mun, **extra),
        valor_ibs=D(0),
        cbs=_parcela(cbs, **extra),
        tributacao_regular=regular,
    )


def _tributo(codigo: str, valores: cte.ValoresIbsCbs | None = None, **extra: Any) -> cte.IbsCbs:
    return cte.IbsCbs(**{"cst": codigo[:3], "c_class_trib": codigo, "valores": valores, **extra})


def _cte(tributo: cte.IbsCbs, **ctx: Any) -> list[str]:
    """Os cStat recusados, na ordem."""
    contexto = {
        "emissao": DIA,
        "homologacao": False,
        "crt": "3",
        "regime": None,
        "uf_emitente": "GO",
        **ctx,
    }
    try:
        cte.conferir_tabelas(tributo, **contexto)
    except cte.RecusaPelasTabelas as exc:
        assert all(str(d["campo"]).startswith("IBSCBS/") for d in exc.detalhes)
        return [str(d["regra"]).rsplit("rejeição ", 1)[1] for d in exc.detalhes]
    return []


def _red(percentual: str) -> dict[str, Any]:
    return {"reducao": cte.ReducaoAliquota(D(percentual), D(0))}


def _regular(cst="000", classe="000001") -> cte.TributacaoRegular:
    return cte.TributacaoRegular(cst, classe, D(0), D(0), D(0), D(0), D(0), D(0))


DIFERIDO = {"diferimento": cte.Diferimento(D(100), D(0))}
ESTORNO = cte.EstornoCredito(D(1), D(1))
OS = {"modelo": "cteos"}
SUBLIMITE = {"crt": "2"}


@pytest.mark.parametrize(
    ("tributo", "ctx"),
    [
        pytest.param(_tributo(VENDA, _valores()), {}, id="tributado"),
        pytest.param(_tributo(VENDA, _valores()), OS, id="tributado-os"),
        pytest.param(_tributo(VENDA, _valores(), doacao=True), {}, id="doacao-permitida"),
        pytest.param(_tributo("200050", _valores(**_red("40"))), OS, id="reducao-40"),
        pytest.param(_tributo("410001"), {}, id="imune"),
        pytest.param(_tributo("410026", doacao=True, estorno=ESTORNO), {}, id="estorno"),
        pytest.param(_tributo(VENDA), {"crt": "1"}, id="simples-sem-gibscbs"),
        pytest.param(_tributo(VENDA, _valores("0.05", "0.05", "10.40")), EM_2027, id="de-2027"),
        pytest.param(_tributo(VENDA, _valores("0.05", "0.05")), {"homologacao": True}, id="homol"),
        pytest.param(
            _tributo(VENDA, _valores(cbs="10.40")), {"homologacao": True}, id="homol-cbs-de-2027"
        ),
        pytest.param(_tributo(VENDA, _valores(cbs="0")), {"uf_emitente": "AM"}, id="area"),
        pytest.param(_tributo(VENDA, _valores(cbs="0")), SUBLIMITE, id="sublimite-cbs-zero"),
        pytest.param(_tributo(VENDA, _valores()), SUBLIMITE, id="sublimite-cbs-do-ano"),
        pytest.param(
            _tributo(VENDA, _valores("0.05", "0.05", "0")), {**SUBLIMITE, **EM_2027}, id="sub-2027"
        ),
        pytest.param(
            _tributo(VENDA, _valores("9", "9", "9")), {"emissao": date(2029, 1, 2)}, id="2029"
        ),
        pytest.param(_tributo("000007", _valores("9")), EM_2027, id="so-na-calculadora"),
    ],
)
def test_cte_aceita_o_que_a_norma_aceita(tributo, ctx) -> None:
    assert _cte(tributo, **ctx) == []


@pytest.mark.parametrize(
    ("tributo", "ctx", "cstats"),
    [
        (_tributo("999999", _valores()), {}, ["311", "312"]),
        (_tributo("410001", cst="400"), {}, ["313"]),
        (_tributo("410015"), OS, ["388"]),
        (_tributo("400002"), {}, ["388"]),
        (_tributo("410001", _valores()), {}, ["314"]),
        (_tributo(VENDA), {}, ["315"]),
        # A exceção da 315 para os CRT 1, 2 e 4 está riscada (NT 2026.005 SN v1.02 §6, p. 6): fica a do CRT 1 sem regime.
        (_tributo(VENDA), SUBLIMITE, ["315"]),
        (_tributo(VENDA), {"crt": "1", "regime": "1"}, ["315"]),
        (_tributo("200050", _valores()), {}, ["366", "369", "383"]),
        (_tributo(VENDA, _valores(**_red("0"))), {}, ["367", "381", "384"]),
        (_tributo("200050", _valores(**_red("60"))), {}, ["389", "391", "393"]),
        (_tributo("510001", _valores()), {}, ["388", "319", "324", "328"]),
        (_tributo(VENDA, _valores(**DIFERIDO)), {}, ["368", "382", "385"]),
        (_tributo("550001", _valores("0", "0", "0")), {}, ["388", "330"]),
        (_tributo(VENDA, _valores(regular=_regular())), {}, ["322"]),
        (
            _tributo("550001", _valores("0", "0", "0", _regular("999", "999999"))),
            {},
            ["331", "332", "388"],
        ),
        (_tributo("550001", _valores(regular=_regular())), {}, ["388", "316", "326"]),
        (_tributo(VENDA, _valores(), estorno=ESTORNO), {}, ["303"]),
        (_tributo("410026", doacao=True), {}, ["304"]),
        (_tributo("410001", doacao=True), {}, ["1056"]),
        (_tributo("410003"), {}, ["1057"]),
        # alíquota zero do IBS: só na tributação regular, que nenhum cClassTrib do CT-e tem
        (_tributo(VENDA, _valores("0")), {}, ["316"]),
        (_tributo(VENDA, _valores("0.05", "0.05")), {}, ["316", "321"]),
        (_tributo(VENDA, _valores(cbs="0")), {}, ["326"]),
        (_tributo(VENDA, _valores(cbs="0")), {**SUBLIMITE, "regime": "1"}, ["326"]),
        (_tributo(VENDA, _valores(cbs="0.80")), {"uf_emitente": "AM"}, ["326"]),
        (_tributo(VENDA, _valores("0.05", "0.05")), {**SUBLIMITE, **EM_2027}, ["326"]),
        (_tributo(VENDA, _valores("0.05", "0.05")), EM_2027, ["326"]),
        (_tributo(VENDA, _valores("0.05", "0.05", "10.50")), EM_2027, ["326"]),
    ],
)
def test_cte_recusa_com_a_rejeicao(tributo, ctx, cstats) -> None:
    assert _cte(tributo, **ctx) == cstats


@pytest.mark.parametrize("modelo", ["cte", "cteos"])
@pytest.mark.parametrize(
    ("codigo", "doacao", "cstats"),
    [
        ("410003", True, []),  # TipoDoacao 1: exige
        ("410003", False, ["1057"]),
        ("410001", True, ["1056"]),  # TipoDoacao 0: veda
        ("410001", False, []),
        (VENDA, True, []),  # TipoDoacao 2: só se tributada, e quem diz é o contribuinte
        (VENDA, False, []),
    ],
)
def test_inddoacao_do_pedido_chega_aos_indicadores(modelo, codigo, doacao, cstats) -> None:
    """Do pedido HTTP à conferência: `doacao` presente e ausente (o padrão do campo), sem erro interno."""
    corpo: dict[str, Any] = {"cst": codigo[:3], "c_class_trib": codigo}
    if doacao:
        corpo["doacao"] = True
    if codigo == VENDA:
        corpo["valores"] = ibscbs_2026()["valores"]
    assert _cte(IbsCbsIn(**corpo).para_dominio(), modelo=modelo) == cstats


def test_mensagem_do_cte_cita_norma_regra_rejeicao_e_valores() -> None:
    with pytest.raises(cte.RecusaPelasTabelas) as exc:
        cte.conferir_tabelas(
            _tributo("410004", _valores(cbs="0.8")),
            emissao=DIA,
            homologacao=False,
            crt="3",
            regime=None,
            uf_emitente="GO",
        )
    assert str(exc.value) == (
        "NT CT-e 2025.001 v1.14b, regra 005, rejeição 314: IBSCBS/gIBSCBS; "
        "NT CT-e 2026.004 v1.02, §3, rejeição 326: IBSCBS/gCBS/pCBS (recebido 8000, esperado [9000])"
    )


def test_pedido_do_cte_usa_o_ambiente_da_emissao() -> None:
    """Em 2026, as alíquotas de 2027 só em homologação (NT CT-e 2026.004 v1.02 §3)."""
    valores = ibscbs_2026()["valores"]
    valores.update(ibs_uf={"aliquota": "0.05", "valor": "0.05"})
    valores.update(ibs_mun={"aliquota": "0.05", "valor": "0.05"})
    pedido = CTeIn(**pedido_cte(ibscbs=ibscbs_2026(valores=valores)))

    def conferir(ambiente: AmbienteFiscal) -> None:
        ibscbs_pedido.conferir(
            [(None, pedido.ibscbs)],
            emitente=pedido.emitente,
            data_emissao=pedido.data_emissao,
            ambiente=ambiente,
        )

    conferir(AmbienteFiscal.HOMOLOGACAO)
    with pytest.raises(ErroDeCliente) as exc:
        conferir(AmbienteFiscal.PRODUCAO)
    assert [d["campo"] for d in exc.value.extras["detalhes"]] == [
        "IBSCBS/gIBSUF/pIBSUF",
        "IBSCBS/gIBSMun/pIBSMun",
    ]


# ------------------------------------------------------------------ rotas


def _nfe_v2(modelo: str, *, codigo: str | None = None, ambiente: str = "homologacao") -> dict:
    corpo = c.com_ibs_cbs()
    corpo["referencia"] = uuid.uuid4().hex
    corpo["ambiente"] = ambiente
    if modelo == "nfce":
        corpo["nfce"] = {"url_qrcode": c.URL_QRCODE, "url_consulta": c.URL_CONSULTA}
        corpo.update(indPres="1", indFinal="1")
    if codigo is not None:
        corpo["itens"][0]["IBSCBS"].update(CST=codigo[:3], cClassTrib=codigo)
    return corpo


async def _emitir_v2(cliente, cab, modelo: str, corpo: dict):
    return await cliente.post(f"/v2/{modelo}/documentos", json=corpo, headers=cabecalho(cab, corpo))


@pytest.fixture
async def sem_certificado(cliente, transporte_falso) -> dict:
    """Tenant com escopo de transmissão e **sem** certificado: só o que é conferido antes dele responde 422. Qualquer
    chamada ao autorizador derruba o teste."""

    async def rede(**_chamada: object) -> bytes:
        raise AssertionError("o pedido recusado chegou ao transporte")

    transporte_falso["impl"] = rede
    return (await tenant_com_escopo(cliente))["cabecalho"]


async def _nada_gravado(sessao_db) -> None:
    """Sem documento e sem número reservado em nenhuma sequência."""
    for tabela in (FiscalDocument, NumeracaoIdentidade):
        assert await sessao_db.scalar(select(func.count()).select_from(tabela)) == 0


@pytest.mark.parametrize(
    ("modelo", "codigo", "regra"),
    [
        ("nfe", "000999", "UB14-10 (rejeição 1023)"),
        ("nfe", "200001", "UB14-25 (rejeição 1025)"),
        ("nfce", "000005", "UB14-25 (rejeição 1025)"),
        ("nfce", "200047", "UB26-20 (rejeição 1033)"),
    ],
)
async def test_rota_v2_recusa_antes_do_certificado_do_numero_e_da_rede(
    cliente, sem_certificado, sessao_db, modelo, codigo, regra
) -> None:
    resposta = await _emitir_v2(cliente, sem_certificado, modelo, _nfe_v2(modelo, codigo=codigo))
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
    detalhes = resposta.json()["detalhes"]
    assert any(d["regra"].endswith(regra) and d["item"] == 1 for d in detalhes), detalhes
    await _nada_gravado(sessao_db)
    # O mesmo pedido, com o código certo, passa da conferência: o que falta é o certificado.
    resposta = await _emitir_v2(cliente, sem_certificado, modelo, _nfe_v2(modelo))
    assert "certificado" in resposta.text.lower() and "UB" not in resposta.text


async def test_rota_v2_vale_a_data_da_emissao_e_nao_a_do_servidor(cliente, tenant_pronto) -> None:
    """A mesma nota, com as alíquotas de 2026, é aceita até 28/02/2027 (NT 2025.002 v1.62, p. 7) e recusada desde
    01/03/2027."""
    cab = tenant_pronto["cabecalho"]
    resposta = await _emitir_v2(cliente, cab, "nfe", _nfe_v2("nfe", ambiente="simulacao"))
    assert resposta.status_code == 201, resposta.text
    corpo = _nfe_v2("nfe", ambiente="simulacao")
    corpo["dhEmi"] = "2027-02-28T23:59:59-03:00"
    resposta = await _emitir_v2(cliente, cab, "nfe", corpo)
    assert resposta.status_code == 201, resposta.text
    corpo = _nfe_v2("nfe", ambiente="simulacao")
    corpo["dhEmi"] = "2027-03-01T00:00:00-03:00"
    resposta = await _emitir_v2(cliente, cab, "nfe", corpo)
    assert resposta.status_code == 422, resposta.text
    assert {d["tag"] for d in resposta.json()["detalhes"]} == {
        "IBSCBS/gIBSCBS/gIBSUF/pIBSUF",
        "IBSCBS/gIBSCBS/gIBSMun/pIBSMun",
        "IBSCBS/gIBSCBS/gCBS/pCBS",
    }


def _na_zfm(corpo: dict, *, suframa: str | None) -> dict:
    """Venda de 2027 em Manaus com CBS zero pelo `gALCZFMCBS`: sem o incentivo, 10,4 % de 100,00 = 10,40."""
    manaus = {"municipio": "Manaus", "codigo_municipio": "1302603", "uf": "AM", "cep": "69000000"}
    corpo["dhEmi"] = "2027-01-04T10:00:00-03:00"
    corpo["emitente"].update(manaus)
    corpo["destinatario"].update(manaus)
    if suframa is not None:
        corpo["emitente"]["inscricao_suframa"] = suframa
    c.ibs_cbs_no_ano(corpo, 2027)
    item = corpo["itens"][0]
    item["NCM"] = "39241000"
    item["IBSCBS"]["gIBSCBS"]["gCBS"] = {
        "pCBS_ppm": 0,
        "gALCZFMCBS": {
            "tpALCZFMCBS": "1",
            "pAliqEfetRegCBS_ppm": 104000,
            "vTribRegCBS_cents": 1040,
        },
        "vCBS_cents": 0,
    }
    corpo["total"]["IBSCBSTot"]["gCBS"]["vCBS_cents"] = 0
    return corpo


async def test_rota_v2_galczfmcbs_exige_a_inscricao_do_emitente_na_suframa(
    cliente, tenant_pronto
) -> None:
    """UB66a-10 (1190): o grupo era aceito sem que o pedido tivesse onde informar o `ISUFEmit`."""
    cab = tenant_pronto["cabecalho"]
    sem = _na_zfm(_nfe_v2("nfe", ambiente="simulacao"), suframa=None)
    resposta = await _emitir_v2(cliente, cab, "nfe", sem)
    assert resposta.status_code == 422, resposta.text
    assert [d["regra"] for d in resposta.json()["detalhes"]] == [
        "NT 2025.002-RTC v1.62, UB66a-10 (rejeição 1190)"
    ]
    com = _na_zfm(_nfe_v2("nfe", ambiente="simulacao"), suframa="201234017")
    resposta = await _emitir_v2(cliente, cab, "nfe", com)
    assert resposta.status_code == 201, resposta.text
    xml = await cliente.get(f"/v2/nfe/documentos/{com['referencia']}/xml", headers=cab)
    raiz = etree.fromstring(xml.content)
    assert raiz.findtext(".//{*}emit/{*}ISUFEmit") == "201234017"
    assert raiz.find(".//{*}gALCZFMCBS") is not None


async def test_rota_v2_inscricao_na_suframa_fora_da_area_e_com_digito_errado(
    cliente, sem_certificado, sessao_db
) -> None:
    corpo = _nfe_v2("nfe")
    corpo["emitente"]["inscricao_suframa"] = "201234018"
    resposta = await _emitir_v2(cliente, sem_certificado, "nfe", corpo)
    assert resposta.status_code == 422, resposta.text
    assert [d["regra"].rsplit(" ", 1)[1] for d in resposta.json()["detalhes"]] == [
        "1185)",
        "1186)",
    ]
    await _nada_gravado(sessao_db)


def test_nfe_v1_leva_a_inscricao_na_suframa_e_recusa_a_invalida() -> None:
    manaus = {"municipio": "Manaus", "codigo_municipio": "1302603", "uf": "AM", "cep": "69000000"}
    emitente = {**c.EMITENTE, **manaus}
    item = {
        **ITEM_DECLARADO,
        "descricao": "Produto",
        "ncm": "39241000",
        "cfop": "5102",
        "unidade": "UN",
        "quantidade": "1",
        "valor_unitario": "10",
    }

    def montar(suframa: str | None):
        corpo = {
            "emitente": {**emitente, "inscricao_suframa": suframa},
            "destinatario": {
                **{k: v for k, v in c.DESTINATARIO.items() if k != "indIEDest"},
                "indicador_ie": "9",
            },
            **NOTA_DECLARADA,
            "itens": [item],
        }
        return montar_nota(PedidoNfeIn.model_validate(corpo))

    xml = etree.fromstring(gerar_nfe(montar("201234017")))
    assert xml.findtext(".//{*}emit/{*}ISUFEmit") == "201234017"
    assert etree.fromstring(gerar_nfe(montar(None))).find(".//{*}ISUFEmit") is None
    with pytest.raises(ErroDeCliente) as exc:
        montar("201234018")
    assert exc.value.codigo is CodigoErro.REGRA_LEIAUTE
    assert "1186" in str(exc.value.extras["detalhes"])


ERRADO = {"cst": "410", "c_class_trib": "410004"}


def _corpo_cte(ibscbs: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return pedido_cte(ibscbs=ibscbs, valor_total_dfe="100.00", **extra)


@pytest.mark.parametrize("sufixo", ["", "/emitir"])
async def test_rota_do_cte_recusa_antes_do_certificado_do_numero_e_da_rede(
    cliente, sem_certificado, sessao_db, sufixo
) -> None:
    rota = f"/v1/transportes/cte{sufixo}"
    resposta = await cliente.post(
        rota, json=_corpo_cte(ibscbs_2026(**ERRADO)), headers=sem_certificado
    )
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
    assert resposta.json()["detalhes"] == [
        {
            "campo": "IBSCBS/gIBSCBS",
            "regra": "NT CT-e 2025.001 v1.14b, regra 005, rejeição 314",
        }
    ]
    await _nada_gravado(sessao_db)
    for valido in (_corpo_cte(ibscbs_2026()), pedido_cte()):
        resposta = await cliente.post(rota, json=valido, headers=sem_certificado)
        assert "certificado" in resposta.text.lower() and "rejeição" not in resposta.text


def _com_chave(cabecalho: dict[str, str]) -> dict[str, str]:
    return {**cabecalho, "Idempotency-Key": f"rtc-{uuid.uuid4().hex}"}


@pytest.mark.parametrize("sufixo", ["", "/emitir"])
async def test_rota_do_simplificado_junta_as_recusas_de_todas_as_entregas(
    cliente, sem_certificado, sessao_db, sufixo
) -> None:
    rota = f"/v1/transportes/cte-simplificado{sufixo}"
    item = ctesimp_comum.ibscbs_item
    corpo = ctesimp_comum.pedido(
        entregas=[
            ctesimp_comum.entrega(n, ibscbs=grupo)
            for n, grupo in enumerate((item(c_class_trib="000999"), item(), item(**ERRADO)), 1)
        ]
    )
    # As duas rotas do Simplificado exigem `Idempotency-Key`: uma chave nova por chamada.
    resposta = await cliente.post(rota, json=corpo, headers=_com_chave(sem_certificado))
    assert resposta.status_code == 422, resposta.text
    assert [(d["item"], d["regra"].rsplit(" ", 1)[1]) for d in resposta.json()["detalhes"]] == [
        (1, "312"),
        (3, "314"),
    ]
    await _nada_gravado(sessao_db)
    resposta = await cliente.post(
        rota, json=ctesimp_comum.pedido(), headers=_com_chave(sem_certificado)
    )
    assert "certificado" in resposta.text.lower() and "rejeição" not in resposta.text


@pytest.mark.parametrize(
    ("emissao", "recusada"),
    [("2027-03-01T02:59:00+00:00", False), ("2027-03-01T03:00:00+00:00", True)],
)
async def test_rota_do_cte_usa_a_data_de_emissao_em_brasilia(
    cliente, sem_certificado, emissao, recusada
) -> None:
    """02h59 UTC de 01/03/2027 ainda é fevereiro em Brasília, que é a data do `dhEmi` do XML."""
    corpo = _corpo_cte(ibscbs_2026(), data_emissao=emissao)
    resposta = await cliente.post("/v1/transportes/cte", json=corpo, headers=sem_certificado)
    assert ("rejeição 316" in resposta.text) is recusada, resposta.text
    assert (resposta.json().get("codigo") == "REGRA_LEIAUTE") is recusada
