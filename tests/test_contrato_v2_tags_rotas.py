"""ONB-010/011/012/140/150/160/170 pela rota: CT-e, CT-e OS, CT-e Simplificado e MDF-e no corpo do contrato.

PostgreSQL real e autorizador falso que guarda o que recebeu. O corpo obsoleto (campos da v1) é o de
`tests/test_contrato_v2_transportes.py`; aqui, o do contrato e a convivência dos dois.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from app.contrato_v2 import exemplos_transporte as exemplos
from app.contrato_v2.modelos import MODELOS as CATALOGO
from app.core import resiliencia
from app.db.models.contrato_v2 import DocumentoV2
from app.main import criar_app
from lxml import etree

from tests.contrato_v2_tags_comum import chave, com, do_xml, mdfe, normal
from tests.contrato_v2_transportes_comum import (
    CODIGO,
    MODELOS,
    contar,
    emitir,
    ler,
    linha,
    pedido,
    preparar,
    referencia,
)
from tests.test_contrato_v2_tags import DOC, _conferir, _sem
from tests.test_transportes_repeticao import ROTAS

EXEMPLO = {
    "cte": exemplos.CTE,
    "cteos": exemplos.CTEOS,
    "cte-simplificado": exemplos.CTE_SIMPLIFICADO,
    "mdfe": exemplos.MDFE,
}
PARTILHA = {
    "vBCUFFim_cents": 100000,
    "pFCPUFFim_ppm": 20000,
    "pICMSUFFim_ppm": 180000,
    "pICMSInter_ppm": 120000,
    "vFCPUFFim_cents": 2000,
    "vICMSUFFim_cents": 6000,
    "vICMSUFIni_cents": 0,
}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


@pytest.fixture
async def sefaz(sessao_db, tenant_pronto, transporte_falso):
    return await preparar(sessao_db, transporte_falso)


def novo(modelo: str, **extra: Any) -> dict[str, Any]:
    """O exemplo publicado, com outra referência, em homologação."""
    corpo = copy.deepcopy(EXEMPLO[modelo])
    return {**corpo, "referencia": referencia(), "ambiente": "homologacao", **extra}


async def _xml(cliente, tenant_pronto, modelo: str, ref: str) -> etree._Element:
    resposta = await ler(cliente, tenant_pronto, f"/v2/{modelo}/documentos/{ref}/xml")
    assert resposta.status_code == 200, resposta.text
    raiz = etree.fromstring(resposta.content)
    return next(e for e in raiz.iter() if etree.QName(e).localname in ("infCte", "infMDFe"))


def _confere_com_o_pedido(inf: etree._Element, modelo: str, corpo: dict[str, Any]) -> None:
    documento = DOC[modelo].em_tags.model_fields["documento"].annotation
    sem_emit = _sem(inf, "emit")
    for no in [f for f in sem_emit if etree.QName(f).localname == "infRespTec"]:
        sem_emit.remove(no)
    _conferir(do_xml(sem_emit, documento), normal(corpo["documento"]), "documento", set())


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_010_011_012_140_150_160_170_o_corpo_do_contrato_autoriza_e_vai_inteiro_ao_xml(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """O exemplo publicado autoriza, e o XML com protocolo traz cada tag com o valor do pedido, sem recálculo."""
    corpo = novo(modelo)
    resposta = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert resposta.status_code == 201, resposta.text
    doc = resposta.json()
    assert (doc["estado"], doc["serie"], doc["numero"]) == ("autorizado", 1, 1)
    assert doc["chave"][20:22] == CODIGO[modelo] and doc["calculo"] == corpo["calculo"]
    inf = await _xml(cliente, tenant_pronto, modelo, corpo["referencia"])
    assert inf.get("Id")[-44:] == doc["chave"]
    assert inf.findtext("{*}ide/{*}dhEmi") == corpo["dhEmi"]
    _confere_com_o_pedido(inf, modelo, corpo)


def _complementar() -> dict[str, Any]:
    corpo = com(novo("cte"), "documento.infCTeNorm", ...)
    corpo["documento"]["ide"]["tpCTe"] = "1"
    corpo["documento"]["infCteComp"] = [{"chCTe": chave("57", 7)}]
    return corpo


def _substituto() -> dict[str, Any]:
    corpo = com(novo("cte"), "documento.ide.tpCTe", "3")
    corpo["documento"]["infCTeNorm"]["infCteSub"] = {"chCte": chave("57", 5)}
    return corpo


def _subcontratado() -> dict[str, Any]:
    corpo = com(novo("cte"), "documento.ide.tpServ", "1")
    corpo["documento"]["infCTeNorm"]["docAnt"] = {
        "emiDocAnt": [
            {
                "CNPJ": exemplos.CNPJ_EMITENTE,
                "IE": "123456789",
                "UF": "GO",
                "xNome": "ANTERIOR",
                "idDocAnt": [{"idDocAntEle": [{"chCTe": chave("57", 3)}]}],
            }
        ]
    }
    return corpo


def _icms(grupo: str, **valores: Any) -> dict[str, Any]:
    return com(novo("cte"), "documento.imp.ICMS", {grupo: valores})


def _pessoas_com_percurso_e_reforma() -> dict[str, Any]:
    corpo = novo("cteos")
    corpo["documento"]["ide"]["infPercurso"] = [{"UFPer": "MG"}]
    corpo["documento"]["imp"] |= {
        "IBSCBS": {
            "CST": "000",
            "cClassTrib": "000001",
            "gIBSCBS": {
                "vBC_cents": 88000,
                "gIBSUF": {"pIBSUF_ppm": 1000, "vIBSUF_cents": 88},
                "gIBSMun": {"pIBSMun_ppm": 0, "vIBSMun_cents": 0},
                "vIBS_cents": 88,
                "gCBS": {"pCBS_ppm": 9000, "vCBS_cents": 792},
            },
        },
        "vTotDFe_cents": 100000,
    }
    return corpo


def _simplificado_com_totais() -> dict[str, Any]:
    zero = {"vDif_cents": 0, "vDevTrib_cents": 0}
    return com(
        novo("cte-simplificado"),
        "documento.total.IBSCBSTot",
        {
            "vBCIBSCBS_cents": 10000,
            "gIBS": {
                "gIBSUF": {**zero, "vIBSUF_cents": 10},
                "gIBSMun": {**zero, "vIBSMun_cents": 0},
                "vIBS_cents": 10,
            },
            "gCBS": {**zero, "vCBS_cents": 90},
        },
    )


def _prestador() -> dict[str, Any]:
    """MDF-e de prestador com os grupos que a ONB-170 lista: percurso, reboque, proprietário, CIOT, seguro, pagamento."""
    corpo = novo("mdfe")
    completo = mdfe()["documento"]
    rodo = completo["infModal"]["rodo"]
    rodo["veicTracao"] |= {"tpCar": "00"}
    del rodo["veicTracao"]["prop"]
    del completo["ide"]["tpTransp"]
    del completo["infDoc"]["infMunDescarga"][0]["infNFe"]
    completo["tot"] |= {"qCTe": 2, "qNFe": None}
    corpo["documento"] = {**completo, "tot": {k: v for k, v in completo["tot"].items() if v}}
    return corpo


@pytest.mark.parametrize(
    ("modelo", "montar"),
    [
        ("cte", _complementar),
        ("cte", _substituto),
        ("cte", _subcontratado),
        (
            "cte",
            lambda: _icms(
                "ICMS60", CST="60", vBCSTRet_cents=10000, vICMSSTRet_cents=1200, pICMSSTRet_ppm=120000
            ),
        ),
        ("cte", lambda: _icms("ICMS45", CST="40")),
        ("cteos", _pessoas_com_percurso_e_reforma),
        ("cte-simplificado", _simplificado_com_totais),
        ("mdfe", _prestador),
    ],
    ids=[
        "complementar", "substituto", "subcontratado", "icms60", "isento", "cteos-completo", "totais", "prestador",
    ],
)  # fmt: skip
async def test_onb_140_150_160_170_combinacoes_do_leiaute_passam_pelas_regras_e_pelo_xsd(
    modelo, montar, cliente, tenant_pronto, sefaz
) -> None:
    corpo = montar()
    resposta = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "autorizado"
    _confere_com_o_pedido(
        await _xml(cliente, tenant_pronto, modelo, corpo["referencia"]), modelo, corpo
    )


@pytest.mark.parametrize("modelo", MODELOS)
async def test_exemplo_publicado_no_openapi_autoriza_na_simulacao(
    modelo, cliente, tenant_pronto, transporte_falso
) -> None:
    esquemas = criar_app().openapi()["components"]["schemas"]
    exemplo = esquemas[DOC[modelo].em_tags.__name__]["example"]
    assert exemplo == EXEMPLO[modelo] and exemplo["ambiente"] == "simulacao"
    resposta = await emitir(cliente, tenant_pronto, modelo, exemplo)
    assert resposta.status_code == 201, resposta.text
    assert (resposta.json()["estado"], resposta.json()["autoridade"]) == ("autorizado", "simulador")


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_021_repeticao_do_corpo_do_contrato_nao_retransmite_e_o_hash_e_o_do_corpo_recebido(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    corpo = novo(modelo)
    primeira = await emitir(cliente, tenant_pronto, modelo, corpo)
    segunda = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert segunda.status_code == 200 and segunda.json() == {**primeira.json(), "ja_existia": True}
    outro = await emitir(
        cliente, tenant_pronto, modelo, com(corpo, "emitente.xNome", "OUTRO NOME LTDA")
    )
    assert outro.status_code == 409 and outro.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    # A mesma referência no formato antigo é outro corpo: conflito, nunca segunda emissão.
    antigo = await emitir(
        cliente, tenant_pronto, modelo, pedido(modelo, referencia=corpo["referencia"])
    )
    assert antigo.status_code == 409 and antigo.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert sefaz.envios["documento"] == 1 and await contar(DocumentoV2) == 1


#: sha256 canônico do corpo obsoleto, calculado na base f522b2ca, antes de o corpo do contrato existir.
HASH_NA_BASE = {
    "cte": "ff899a11bbf5a5de1e253ae527247a05985ebf8bef2b9adb4c63cdb8eed0be28",
    "cteos": "a538df7b8325e47ae34bdd1146f5fe05266f7514a83439a4a3670e17c4a1a77e",
    "cte-simplificado": "62a7b0cab828aa4eab5b14d1197c07fd39aca83167d60efda942a87a0d2427e3",
    "mdfe": "e2c22a8a85c5534cc341fbb7b8831d4bbfe635f9a2d631dda4d78832631cb0b5",
}


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_021_registro_gravado_antes_do_corpo_novo_continua_valendo(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """O documento gravado na base (hash de lá) responde à repetição do mesmo corpo, sem novo envio."""
    corpo = pedido(modelo, **FIXO)
    assert (await emitir(cliente, tenant_pronto, modelo, corpo)).status_code == 201
    assert (await linha(DocumentoV2)).hash_pedido == HASH_NA_BASE[modelo]
    repetida = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert repetida.status_code == 200 and repetida.json()["ja_existia"] is True
    assert sefaz.envios["documento"] == 1


FIXO: dict[str, Any] = {
    "referencia": "0" * 32,
    "calculo": {"id": "c", "motor": "fiscal-engine:v1", "arredondamento": "nbr5891-half-even-v1"},
}


@pytest.mark.parametrize("modelo", MODELOS)
@pytest.mark.parametrize("primeiro", ["obsoleto", "contrato"])
async def test_onb_021_022_substitui_referencia_vale_entre_os_dois_formatos(
    primeiro, modelo, cliente, tenant_pronto, sefaz
) -> None:
    """A tentativa rejeitada num formato é substituída no outro, com o mesmo número."""
    sefaz.cstat = "203"
    montar = (pedido, novo) if primeiro == "obsoleto" else (novo, pedido)
    rejeitado = montar[0](modelo)
    primeira = (await emitir(cliente, tenant_pronto, modelo, rejeitado)).json()
    assert primeira["estado"] == "rejeitado"
    sefaz.cstat = "100"
    nova = await emitir(
        cliente,
        tenant_pronto,
        modelo,
        montar[1](modelo, substitui_referencia=rejeitado["referencia"]),
    )
    assert nova.status_code == 201, nova.text
    assert (nova.json()["estado"], nova.json()["numero"]) == ("autorizado", primeira["numero"])


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_012_mistura_dos_dois_formatos_e_422_e_nada_e_gravado(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    antigo, contrato = pedido(modelo), novo(modelo)
    misturas = {
        "v1 no contrato": (
            {**contrato, "data_emissao": "2026-12-10T12:00:00-03:00"},
            "data_emissao",
        ),
        "contrato no v1": ({**antigo, "documento": contrato["documento"]}, "serie"),
        "dhEmi no v1": ({**antigo, "dhEmi": contrato["dhEmi"]}, "data_emissao"),
        "emitente em tags no v1": ({**antigo, "emitente": contrato["emitente"]}, "CNPJ"),
        "emitente da v1 no contrato": ({**contrato, "emitente": antigo["emitente"]}, "cnpj"),
        "grupo da v1 no contrato": (
            com(contrato, "documento.valor_total", "100.00"),
            "valor_total",
        ),
        "nada do documento": (
            {k: contrato[k] for k in ("referencia", "ambiente", "calculo")},
            "documento",
        ),
    }
    for nome, (corpo, campo) in misturas.items():
        resposta = await emitir(cliente, tenant_pronto, modelo, corpo)
        assert resposta.status_code == 422, nome
        erros = resposta.json()["errors"]
        assert campo in {str(e["loc"][-1]) for e in erros}, (nome, erros)
        assert all(e["loc"][0] == "body" for e in erros)
    assert sefaz.envios["documento"] == 0 and await contar(DocumentoV2) == 0


async def test_recusa_do_corpo_obsoleto_mantem_o_caminho_do_campo(
    cliente, tenant_pronto, sefaz
) -> None:
    """O erro do corpo antigo tem o mesmo `loc` de antes: `["body", "cfop"]`, sem o nome do formato no meio."""
    resposta = await emitir(cliente, tenant_pronto, "cte", pedido("cte", cfop="9999"))
    assert [e["loc"] for e in resposta.json()["errors"]] == [["body", "cfop"]]


async def test_corpo_que_nao_e_objeto_e_422(cliente, tenant_pronto, sefaz) -> None:
    resposta = await cliente.post(
        "/v2/cte/documentos",
        json=["documento"],
        headers={**tenant_pronto["cabecalho"], "Idempotency-Key": referencia()},
    )
    assert resposta.status_code == 422


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_023_recusa_da_conversao_nao_gasta_numero_e_a_referencia_volta(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    corpo = novo(modelo)
    ruim = com(corpo, "emitente.enderEmit.CEP", "74")
    recusada = await emitir(cliente, tenant_pronto, modelo, ruim)
    assert recusada.status_code == 422 and recusada.json()["codigo"] == "PEDIDO_INVALIDO"
    assert recusada.json()["detalhes"][0]["campo"] == "emitente.enderEmit.CEP"
    assert await contar(DocumentoV2) == 0
    certa = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert certa.status_code == 201 and certa.json()["numero"] == 1


@pytest.mark.parametrize("modelo", MODELOS)
async def test_onb_011_centavos_em_texto_decimal_nao_viram_outro_valor(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    """`"100.00"` num campo `_cents` seria lido como R$ 1,00: é 422 com o caminho."""
    caminho = {
        "mdfe": "documento.tot.vCarga_cents",
        "cte-simplificado": "documento.total.vTPrest_cents",
    }.get(modelo, "documento.vPrest.vTPrest_cents")
    resposta = await emitir(cliente, tenant_pronto, modelo, com(novo(modelo), caminho, "100.00"))
    assert resposta.status_code == 422 and caminho in resposta.text
    assert sefaz.envios["documento"] == 0


@pytest.mark.parametrize("modelo", ["cte", "cteos", "cte-simplificado"])
async def test_onb_150_pgtovinc_e_capacidade_indisponivel(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    corpo = com(novo(modelo), "documento.pgtoVinc", {"pgto": [{"tpMeioPgto": "01"}]})
    resposta = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert resposta.status_code == 409, resposta.text
    assert resposta.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"
    assert resposta.json()["detalhes"][0]["tag"] == "documento.pgtoVinc"
    assert await contar(DocumentoV2) == 0


def _nao_contribuinte() -> dict[str, Any]:
    corpo = novo("cteos")
    corpo["documento"]["ide"]["indIEToma"] = "9"
    del corpo["documento"]["toma"]["IE"]
    corpo["documento"]["imp"]["ICMSUFFim"] = PARTILHA
    return corpo


async def test_onb_150_icms_de_partilha_no_cteos_vai_ao_xml_na_ordem_do_xsd(
    cliente, tenant_pronto, sefaz
) -> None:
    corpo = _nao_contribuinte()
    resposta = await emitir(cliente, tenant_pronto, "cteos", corpo)
    assert resposta.status_code == 201, resposta.text
    inf = await _xml(cliente, tenant_pronto, "cteos", corpo["referencia"])
    partilha = inf.find("{*}imp/{*}ICMSUFFim")
    assert [(etree.QName(e).localname, e.text) for e in partilha] == [
        ("vBCUFFim", "1000.00"),
        ("pFCPUFFim", "2.00"),
        ("pICMSUFFim", "18.00"),
        ("pICMSInter", "12.00"),
        ("vFCPUFFim", "20.00"),
        ("vICMSUFFim", "60.00"),
        ("vICMSUFIni", "0.00"),
    ]
    assert [etree.QName(e).localname for e in inf.find("{*}imp")] == [
        "ICMS",
        "ICMSUFFim",
        "infTribFed",
    ]


@pytest.mark.parametrize(
    "muda",
    [
        {"documento.ide.indIEToma": "1", "documento.toma.IE": "123456789"},
        {
            "documento.ide.cMunFim": "5201405",
            "documento.ide.UFFim": "GO",
            "documento.ide.CFOP": "5357",
            "documento.infCTeNorm.infModal.rodoOS.TAF": ...,
            "documento.infCTeNorm.infModal.rodoOS.NroRegEstadual": "1" * 25,
        },
    ],
    ids=["contribuinte", "prestacao interna"],
)
async def test_onb_150_partilha_fora_da_prestacao_interestadual_a_nao_contribuinte_e_recusada(
    muda, cliente, tenant_pronto, sefaz
) -> None:
    corpo = _nao_contribuinte()
    for caminho, valor in muda.items():
        corpo = com(corpo, caminho, valor)
    resposta = await emitir(cliente, tenant_pronto, "cteos", corpo)
    assert resposta.status_code == 422 and "item 124" in resposta.text
    sem = com(corpo, "documento.imp.ICMSUFFim", ...)
    assert (await emitir(cliente, tenant_pronto, "cteos", sem)).status_code == 201


async def test_onb_150_partilha_sem_inicio_e_fim_e_recusada(cliente, tenant_pronto, sefaz) -> None:
    """Excesso de bagagem pode vir sem início e fim: sem as UF não há prestação interestadual declarada."""
    corpo = _nao_contribuinte()
    corpo["documento"]["ide"]["tpServ"] = "8"
    for campo in ("cMunIni", "UFIni", "cMunFim", "UFFim"):
        del corpo["documento"]["ide"][campo]
    corpo["documento"]["infCTeNorm"]["infDocRef"] = [{"nDoc": "1", "dEmi": "2026-12-01"}]
    resposta = await emitir(cliente, tenant_pronto, "cteos", corpo)
    assert resposta.status_code == 422 and "item 124" in resposta.text, resposta.text


@pytest.mark.parametrize(("unidade", "esperada"), [("01", "01"), ("02", "02")])
async def test_onb_170_unidade_da_carga_vem_do_pedido(
    unidade, esperada, cliente, tenant_pronto, sefaz
) -> None:
    corpo = com(novo("mdfe"), "documento.tot.cUnid", unidade)
    assert (await emitir(cliente, tenant_pronto, "mdfe", corpo)).status_code == 201
    inf = await _xml(cliente, tenant_pronto, "mdfe", corpo["referencia"])
    tot = inf.find("{*}tot")
    assert (tot.findtext("{*}cUnid"), tot.findtext("{*}qCarga")) == (esperada, "12.5000")


async def test_onb_170_unidade_fora_do_xsd_ou_ausente_e_422(cliente, tenant_pronto, sefaz) -> None:
    fora = await emitir(
        cliente, tenant_pronto, "mdfe", com(novo("mdfe"), "documento.tot.cUnid", "03")
    )
    assert fora.status_code == 422
    assert fora.json()["detalhes"][0]["campo"] == "documento.tot.cUnid"
    sem = await emitir(
        cliente, tenant_pronto, "mdfe", com(novo("mdfe"), "documento.tot.cUnid", ...)
    )
    assert sem.status_code == 422 and "cUnid" in sem.text


@pytest.mark.parametrize("campo", ["emitente.uf", "uf_inicio", "uf_fim"])
async def test_onb_170_uf_que_nao_existe_no_corpo_obsoleto_e_na_v1_e_422(
    campo, cliente, tenant_pronto, sefaz
) -> None:
    """O corpo antigo aceitava qualquer par de letras, e a do emitente quebrava ao compor a chave (500)."""
    corpo = com(pedido("mdfe"), campo, "XX")
    resposta = await emitir(cliente, tenant_pronto, "mdfe", corpo)
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["errors"][0]["loc"] == ["body", *campo.split(".")]
    na_v1 = {k: v for k, v in corpo.items() if k in ROTAS["mdfe"].corpo()}
    resposta = await cliente.post(
        "/v1/transportes/mdfe", json=na_v1, headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 422, resposta.text
    assert sefaz.envios["documento"] == 0 and await contar(DocumentoV2) == 0


async def test_onb_170_uf_do_emitente_que_nao_existe_e_422(cliente, tenant_pronto, sefaz) -> None:
    """A UF entra na chave antes do XSD: inexistente, é recusada na entrada, e não vira erro interno."""
    corpo = com(novo("mdfe"), "emitente.enderEmit.UF", "XX")
    resposta = await emitir(cliente, tenant_pronto, "mdfe", corpo)
    assert resposta.status_code == 422 and resposta.json()["errors"][0]["loc"][-1] == "UF"


async def test_onb_170_corpo_obsoleto_sem_unidade_continua_em_quilo(
    cliente, tenant_pronto, sefaz
) -> None:
    corpo = pedido("mdfe")
    assert (await emitir(cliente, tenant_pronto, "mdfe", corpo)).status_code == 201
    inf = await _xml(cliente, tenant_pronto, "mdfe", corpo["referencia"])
    assert inf.findtext("{*}tot/{*}cUnid") == "01"


@pytest.mark.parametrize("modelo", ["cte", "cteos", "cte-simplificado"])
async def test_verproc_do_pedido_vai_ao_xml_e_sem_ele_vai_o_do_servico(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    corpo = com(novo(modelo), "documento.ide.verProc", "ERP-1.2")
    for pedido_, esperado in ((corpo, "ERP-1.2"), (novo(modelo), "open-notas-br")):
        assert (await emitir(cliente, tenant_pronto, modelo, pedido_)).status_code == 201
        inf = await _xml(cliente, tenant_pronto, modelo, pedido_["referencia"])
        assert inf.findtext("{*}ide/{*}verProc") == esperado


@pytest.mark.parametrize("modelo", ["cte", "cteos", "cte-simplificado"])
async def test_onb_142_offline_do_corpo_do_contrato_pelas_tags_tpemis_dhcont_xjust(
    modelo, cliente, tenant_pronto, sefaz
) -> None:
    corpo = novo(modelo)
    corpo["documento"]["ide"] |= {
        "tpEmis": "2",
        "dhCont": "2026-12-10T14:00:00-03:00",
        "xJust": "SEM COMUNICACAO COM O AUTORIZADOR",
    }
    resposta = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "em_contingencia" and resposta.json()["chave"][34] == "2"
    assert sefaz.envios["documento"] == 0
    inf = await _xml(cliente, tenant_pronto, modelo, corpo["referencia"])
    _confere_com_o_pedido(inf, modelo, corpo)


async def test_simulacao_sem_svc_tambem_no_corpo_do_contrato(cliente, tenant_pronto, sefaz) -> None:
    corpo = com(novo("cte", ambiente="simulacao"), "documento.ide.tpEmis", "7")
    resposta = await emitir(cliente, tenant_pronto, "cte", corpo)
    assert resposta.status_code == 422 and "não tem SVC" in resposta.text


async def test_repeticao_nao_converte_de_novo(cliente, tenant_pronto, sefaz, monkeypatch) -> None:
    """Documento gravado responde mesmo que a conversão de hoje recuse o corpo de ontem (tabela que mudou)."""
    corpo = novo("cte")
    assert (await emitir(cliente, tenant_pronto, "cte", corpo)).status_code == 201

    def proibida(*_: Any) -> None:
        raise AssertionError("a repetição não converte")

    monkeypatch.setattr(DOC["cte"].em_tags, "converter", proibida)
    assert (await emitir(cliente, tenant_pronto, "cte", corpo)).status_code == 200


@pytest.mark.parametrize("modelo", MODELOS)
async def test_openapi_publica_os_dois_corpos_e_marca_o_obsoleto(
    modelo, cliente, tenant_pronto
) -> None:
    spec = criar_app().openapi()
    corpo = spec["paths"][f"/v2/{modelo}/documentos"]["post"]["requestBody"]
    refs = [
        p["$ref"].rsplit("/", 1)[1] for p in corpo["content"]["application/json"]["schema"]["anyOf"]
    ]
    assert refs == [DOC[modelo].em_tags.__name__, DOC[modelo].pedido.__name__]
    contrato, obsoleto = (spec["components"]["schemas"][r] for r in refs)
    assert "deprecated" not in contrato and contrato["additionalProperties"] is False
    assert obsoleto["deprecated"] is True and "Obsoleto" in obsoleto["description"]
    capacidades = await cliente.get("/v2/capacidades", headers=tenant_pronto["cabecalho"])
    item = next(m for m in capacidades.json()["modelos"] if m["modelo"] == modelo)
    assert (
        "_cents" in item["conteudo_fiscal"]["valores"]
        and "tags" in item["conteudo_fiscal"]["campos"]
    )
    assert CATALOGO[DOC[modelo].modelo].motor_v2
