"""ONB-150: CT-e OS complementar e de substituição, seguro, cobrança, GTV-e relacionada e autorizados ao XML.

Pela rota `/v2/cteos`, com PostgreSQL real e autorizador falso. As recusas são as do MOC CT-e 4.00, Anexo I, item 2.2, uma
por regra conferível sem a base da SEFAZ. Chaves e documentos sintéticos.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from app.contrato_v2 import exemplos_transporte as exemplos
from app.core import resiliencia
from app.db.models.contrato_v2 import DocumentoV2
from lxml import etree

from notasbr.chave import montar_chave
from tests.contrato_v2_tags_comum import CNPJ_3, CPF_2, ano_futuro, chave, com
from tests.contrato_v2_transportes_comum import contar, emitir, ler, preparar
from tests.golden_pdf import colapsar, texto_normalizado
from tests.test_contrato_v2_tags_rotas import _confere_com_o_pedido, _nao_contribuinte, _xml, novo

NORM = "documento.infCTeNorm"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


@pytest.fixture
async def sefaz(sessao_db, tenant_pronto, transporte_falso):
    return await preparar(sessao_db, transporte_falso)


def de_outro(modelo: str) -> str:
    """Chave válida de outro emitente."""
    return montar_chave(
        c_uf="52", aamm="2611", cnpj=CNPJ_3, modelo=modelo, serie="1", numero="9", tp_emis="1",
        c_nf="12345678",
    )  # fmt: skip


def de(modelo: str, aamm: str, numero: int = 5) -> str:
    """Chave do emitente do mês `aamm`. A emissão dos corpos é de dezembro de 2026."""
    return montar_chave(
        c_uf="52", aamm=aamm, cnpj=exemplos.CNPJ_EMITENTE, modelo=modelo, serie="1",
        numero=str(numero), tp_emis="1", c_nf="12345678",
    )  # fmt: skip


def complementar(tp_serv: str = "6") -> dict[str, Any]:
    corpo = com(novo("cteos"), NORM, ...)
    corpo["documento"]["ide"] |= {"tpCTe": "1", "tpServ": tp_serv}
    corpo["documento"]["infCteComp"] = [{"chCTe": chave("67", 7)}, {"chCTe": chave("67", 8)}]
    return corpo


def substituto() -> dict[str, Any]:
    corpo = com(novo("cteos"), "documento.ide.tpCTe", "3")
    corpo["documento"]["infCTeNorm"]["infCteSub"] = {"chCte": chave("67", 5)}
    return corpo


def valores() -> dict[str, Any]:
    """Transporte de valores: sem modal, com GTV-e, cancelado referenciado, seguro e cobrança."""
    corpo = com(novo("cteos"), "documento.ide.tpServ", "7")
    corpo["documento"]["ide"] |= {"CFOP": "6353", "natOp": "TRANSPORTE DE VALORES"}
    corpo["documento"]["infCTeNorm"] = {
        "infServico": {"xDescServ": "TRANSPORTE DE VALORES", "infQ": {"qCarga_dec": "3"}},
        "seg": [
            {"respSeg": "4", "xSeg": "SEGURADORA UM", "nApol": "APOLICE-1"},
            {"respSeg": "5", "xSeg": "SEGURADORA DOIS", "nApol": "APOLICE-2"},
        ],
        "refCTeCanc": chave("67", 6),
        "cobr": {
            "fat": {"nFat": "FAT-1", "vOrig_cents": 100000, "vLiq_cents": 100000},
            "dup": [{"nDup": "001", "dVenc": "2026-12-20", "vDup_cents": 100000}],
        },
        "infGTVe": [
            {
                "chCTe": chave("64", 1),
                "Comp": [
                    {"tpComp": "1", "vComp_cents": 70000},
                    {"tpComp": "6", "vComp_cents": 10000, "xComp": "AGENDAMENTO"},
                ],
            },
            {"chCTe": chave("64", 2), "Comp": [{"tpComp": "5", "vComp_cents": 20000}]},
        ],
    }
    corpo["documento"]["autXML"] = [{"CNPJ": CNPJ_3}, {"CPF": CPF_2}]
    return corpo


@pytest.mark.parametrize(
    "montar",
    [complementar, lambda: complementar("7"), lambda: complementar("8"), substituto, valores],
    ids=["complementar-pessoas", "complementar-valores", "complementar-bagagem", "substituto", "valores"],
)  # fmt: skip
async def test_onb_150_tipos_e_grupos_autorizam_e_vao_inteiros_ao_xml(
    montar, cliente, tenant_pronto, sefaz
) -> None:
    corpo = montar()
    resposta = await emitir(cliente, tenant_pronto, "cteos", corpo)
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "autorizado"
    inf = await _xml(cliente, tenant_pronto, "cteos", corpo["referencia"])
    _confere_com_o_pedido(inf, "cteos", corpo)
    pdf = await ler(cliente, tenant_pronto, f"/v2/cteos/documentos/{corpo['referencia']}/pdf")
    assert pdf.status_code == 200, pdf.text


async def test_onb_150_substituto_e_complementar_dispensam_o_que_o_moc_so_exige_do_normal(
    cliente, tenant_pronto, sefaz
) -> None:
    """H026 (838) vale só para `tpCTe` 0 e H054 (650) só para 0 e 3."""
    viagem = f"{NORM}.infModal.rodoOS.infFretamento.dhViagem"
    passada = "2026-12-01T08:00:00-03:00"
    aceito = await emitir(cliente, tenant_pronto, "cteos", com(substituto(), viagem, passada))
    assert aceito.status_code == 201, aceito.text
    recusado = await emitir(cliente, tenant_pronto, "cteos", com(novo("cteos"), viagem, passada))
    assert recusado.status_code == 422 and "superiores" in recusado.text

    acima = 1_000_000_000
    for montar, status in ((complementar, 201), (substituto, 422)):
        corpo = com(montar(), "documento.vPrest", {"vTPrest_cents": acima, "vRec_cents": acima})
        resposta = await emitir(cliente, tenant_pronto, "cteos", corpo)
        assert resposta.status_code == status, resposta.text


def _gtve(n: int, **extra: Any) -> Callable[[], dict[str, Any]]:
    return lambda: com(valores(), f"{NORM}.infGTVe.{n}", {
        "chCTe": chave("64", n + 1), "Comp": [{"tpComp": "1", "vComp_cents": 20000}], **extra,
    })  # fmt: skip


RECUSAS: dict[str, tuple[Callable[[], dict[str, Any]], str]] = {
    "458": (lambda: com(novo("cteos"), NORM, ...), "rejeição 458"),
    "459": (lambda: com(complementar(), "documento.infCteComp", ...), "rejeição 459"),
    "complementar com grupo do normal": (
        lambda: com(complementar(), NORM, {"infServico": {"xDescServ": "X"}}),
        "retire infServico",
    ),
    "complementado repetido": (
        lambda: com(complementar(), "documento.infCteComp.1.chCTe", chave("67", 7)),
        "rejeição 907",
    ),
    "complementado de outro modelo": (
        lambda: com(complementar(), "documento.infCteComp.1.chCTe", chave("57", 7)),
        "rejeição 859",
    ),
    "complementado de outro emitente": (
        lambda: com(complementar(), "documento.infCteComp.1.chCTe", de_outro("67")),
        "rejeição 269",
    ),
    "infCteComp no normal": (
        lambda: com(novo("cteos"), "documento.infCteComp", [{"chCTe": chave("67", 7)}]),
        "só no CT-e OS complementar",
    ),
    "505": (lambda: com(substituto(), f"{NORM}.infCteSub", ...), "rejeição 505"),
    "infCteSub no normal": (
        lambda: com(substituto(), "documento.ide.tpCTe", "0"),
        "só no CT-e OS de substituição",
    ),
    "858": (
        lambda: com(substituto(), f"{NORM}.infCteSub.chCte", chave("57", 5)),
        "rejeição 858",
    ),
    "510": (
        lambda: com(substituto(), f"{NORM}.infCteSub.chCte", de_outro("67")),
        "rejeição 510",
    ),
    "815": (lambda: com(novo("cteos"), f"{NORM}.refCTeCanc", chave("67", 6)), "rejeição 815"),
    "856": (lambda: com(valores(), f"{NORM}.refCTeCanc", chave("64", 6)), "rejeição 856"),
    "827": (lambda: com(valores(), f"{NORM}.refCTeCanc", de_outro("67")), "rejeição 827"),
    "881": (
        lambda: com(
            novo("cteos"),
            f"{NORM}.infGTVe",
            [{"chCTe": chave("64", 1), "Comp": [{"tpComp": "1", "vComp_cents": 100000}]}],
        ),
        "rejeição 881",
    ),
    "882": (_gtve(1, chCTe=chave("67", 2)), "rejeição 882"),
    "886": (_gtve(1, chCTe=de_outro("64")), "rejeição 886"),
    "887": (_gtve(1, chCTe=chave("64", 1)), "rejeição 887"),
    "898": (_gtve(1, Comp=[{"tpComp": "6", "vComp_cents": 20000}]), "rejeição 898"),
    "899": (_gtve(1, Comp=[{"tpComp": "1", "vComp_cents": 20011}]), "rejeição 899"),
    "899 para menos": (_gtve(1, Comp=[{"tpComp": "1", "vComp_cents": 19989}]), "rejeição 899"),
    "715": (
        lambda: com(novo("cteos"), "documento.autXML", [{"CPF": CPF_2}, {"CPF": CPF_2}]),
        "rejeição 715",
    ),
    "828": (
        lambda: com(novo("cteos"), "documento.autXML", [{"CNPJ": exemplos.CNPJ_TOMADOR}]),
        "rejeição 828",
    ),
    "751/752 no complementar": (
        lambda: com(com(complementar(), "documento.ide.UFFim", ...), "documento.ide.cMunFim", ...),
        "751/752",
    ),
    "760 no complementar": (
        lambda: com(complementar(), "documento.imp.infTribFed", ...),
        "rejeição 760",
    ),
}


@pytest.mark.parametrize("caso", RECUSAS)
async def test_onb_150_regra_do_moc_recusa_antes_de_numerar_e_enviar(
    caso, cliente, tenant_pronto, sefaz
) -> None:
    montar, trecho = RECUSAS[caso]
    resposta = await emitir(cliente, tenant_pronto, "cteos", montar())
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO" and trecho in resposta.text
    assert sefaz.envios["documento"] == 0 and await contar(DocumentoV2) == 0


@pytest.mark.parametrize("tp_cte", ["0", "3"])
async def test_onb_150_transporte_de_valores_exige_a_gtve(
    tp_cte, cliente, tenant_pronto, sefaz
) -> None:
    """NT CT-e 2023.001 v1.03 §5, H045a (927): no normal e na substituição, não no complementar."""
    corpo = com(valores(), "documento.ide.tpCTe", tp_cte)
    if tp_cte == "3":
        corpo["documento"]["infCTeNorm"]["infCteSub"] = {"chCte": chave("67", 5)}
    sem = com(corpo, f"{NORM}.infGTVe", ...)
    recusada = await emitir(cliente, tenant_pronto, "cteos", sem)
    assert recusada.status_code == 422, recusada.text
    assert "rejeição 927" in recusada.text and "NT CT-e 2023.001" in recusada.text
    assert sefaz.envios["documento"] == 0 and await contar(DocumentoV2) == 0
    aceita = await emitir(cliente, tenant_pronto, "cteos", corpo)
    assert aceita.status_code == 201 and aceita.json()["numero"] == 1, aceita.text


def _com_bpe(aamm: str) -> dict[str, Any]:
    corpo = com(novo("cteos"), "documento.ide.tpServ", "8")
    corpo["documento"]["infCTeNorm"]["infDocRef"] = [{"chBPe": de("63", aamm)}]
    del corpo["documento"]["infCTeNorm"]["infModal"]["rodoOS"]["infFretamento"]
    return corpo


#: Regra -> (corpo com a chave do mês, último mês aceito, primeiro recusado), com emissão em 12/2026.
IDADE: dict[str, tuple[Callable[[str], dict[str, Any]], str, str]] = {
    "933": (
        lambda m: com(complementar(), "documento.infCteComp", [{"chCTe": de("67", m)}]),
        "2512",
        "2511",
    ),
    "934": (_com_bpe, "2606", "2605"),
    "935": (lambda m: com(valores(), f"{NORM}.refCTeCanc", de("67", m)), "2606", "2605"),
    "936": (lambda m: com(valores(), f"{NORM}.infGTVe.1.chCTe", de("64", m)), "2606", "2605"),
}


@pytest.mark.parametrize("rejeicao", IDADE)
async def test_onb_150_idade_da_chave_referenciada_nos_dois_lados_do_limite(
    rejeicao, cliente, tenant_pronto, sefaz
) -> None:
    """NT CT-e 2024.001 v1.04, p. 6: H102a (12 meses), H029a, H038a e H046a (6 meses)."""
    montar, aceito, recusado = IDADE[rejeicao]
    resposta = await emitir(cliente, tenant_pronto, "cteos", montar(recusado))
    assert resposta.status_code == 422 and f"rejeição {rejeicao}" in resposta.text, resposta.text
    assert await contar(DocumentoV2) == 0
    resposta = await emitir(cliente, tenant_pronto, "cteos", montar(aceito))
    assert resposta.status_code == 201, resposta.text


@pytest.mark.parametrize("aamm", ["ano que vem", "2613", "2600"])
@pytest.mark.parametrize(
    ("montar", "caminho", "modelo", "rejeicao"),
    [
        (complementar, "documento.infCteComp.0.chCTe", "67", "859"),
        (substituto, f"{NORM}.infCteSub.chCte", "67", "858"),
        (valores, f"{NORM}.refCTeCanc", "67", "856"),
        (valores, f"{NORM}.infGTVe.0.chCTe", "64", "882"),
    ],
)
async def test_onb_150_chave_referenciada_de_ano_futuro_ou_mes_impossivel(
    montar, caminho, modelo, rejeicao, aamm, cliente, tenant_pronto, sefaz
) -> None:
    # O ano futuro sai do relógio na hora do teste: ano fixo vira o corrente na virada.
    corpo = com(montar(), caminho, de(modelo, ano_futuro() if aamm == "ano que vem" else aamm))
    resposta = await emitir(cliente, tenant_pronto, "cteos", corpo)
    assert resposta.status_code == 422 and f"rejeição {rejeicao}" in resposta.text, resposta.text


@pytest.mark.parametrize(
    ("crt", "regime", "recusa"),
    [
        ("1", None, True),
        ("2", None, True),
        ("4", None, True),
        ("3", "2", True),
        ("3", "3", False),
        ("3", None, False),
    ],
)
async def test_onb_150_complementar_do_simples_so_de_um_mes(
    crt, regime, recusa, cliente, tenant_pronto, sefaz
) -> None:
    """NT CT-e 2026.005 v1.01 §10 (909)."""
    corpo = com(complementar(), "emitente.CRT", crt)
    if regime is not None:
        corpo["emitente"]["tpRegimeIBSCBS"] = regime
    if crt != "3":
        corpo["documento"]["imp"]["ICMS"] = {"ICMSSN": {"CST": "90", "indSN": "1"}}
    corpo["documento"]["infCteComp"][1]["chCTe"] = de("67", "2610")
    resposta = await emitir(cliente, tenant_pronto, "cteos", corpo)
    if recusa:
        assert resposta.status_code == 422 and "rejeição 909" in resposta.text, resposta.text
        # O mesmo mês de outro ano é outro período, e cabe nos 12 meses da 933.
        outro_ano = com(
            corpo, "documento.infCteComp", [{"chCTe": de("67", m)} for m in ("2512", "2612")]
        )
        resposta = await emitir(cliente, tenant_pronto, "cteos", outro_ano)
        assert resposta.status_code == 422 and "rejeição 909" in resposta.text, resposta.text
        corpo["documento"]["infCteComp"][1]["chCTe"] = de("67", "2611")
        resposta = await emitir(cliente, tenant_pronto, "cteos", corpo)
    assert "rejeição 909" not in resposta.text
    assert resposta.status_code == 201, resposta.text


async def test_onb_150_limites_do_xsd_param_na_entrada(cliente, tenant_pronto, sefaz) -> None:
    onze = [{"chCTe": chave("67", n)} for n in range(1, 12)]
    for corpo in (
        com(complementar(), "documento.infCteComp", onze),
        com(novo("cteos"), "documento.ide.tpCTe", "2"),
        com(novo("cteos"), "documento.autXML", [{"CPF": CPF_2}] * 11),
        com(valores(), f"{NORM}.seg.0.respSeg", "1"),
    ):
        resposta = await emitir(cliente, tenant_pronto, "cteos", corpo)
        assert (resposta.status_code, resposta.json()["codigo"]) == (422, "PEDIDO_INVALIDO")
        assert len(resposta.json()["detalhes"]) == 1, resposta.text
    so_duplicata = com(valores(), f"{NORM}.cobr.fat", ...)
    assert (await emitir(cliente, tenant_pronto, "cteos", so_duplicata)).status_code == 201


async def test_onb_150_gtve_tolera_dez_centavos(cliente, tenant_pronto, sefaz) -> None:
    for centavos in (20010, 19990):
        corpo = _gtve(1, Comp=[{"tpComp": "1", "vComp_cents": centavos}])()
        assert (await emitir(cliente, tenant_pronto, "cteos", corpo)).status_code == 201


@pytest.mark.parametrize("montar", [complementar, substituto])
async def test_onb_150_svc_e_offline_por_tipo(montar, cliente, tenant_pronto, sefaz) -> None:
    """H009 (517): a SVC só aceita o normal. H059 (503): o substituto é só `tpEmis` 1; o complementar pode ser off-line."""
    na_svc = await emitir(
        cliente, tenant_pronto, "cteos", com(montar(), "documento.ide.tpEmis", "8")
    )
    assert na_svc.status_code == 422 and "rejeição 517" in na_svc.text
    offline = montar()
    offline["documento"]["ide"] |= {
        "tpEmis": "2",
        "dhCont": "2026-12-10T14:00:00-03:00",
        "xJust": "SEM COMUNICACAO COM O AUTORIZADOR",
    }
    resposta = await emitir(cliente, tenant_pronto, "cteos", offline)
    if montar is substituto:
        assert resposta.status_code == 422 and "rejeição 503" in resposta.text
    else:
        assert resposta.status_code == 201 and resposta.json()["estado"] == "em_contingencia"


async def _texto_do_pdf(cliente, tenant_pronto, corpo: dict[str, Any]) -> str:
    assert (await emitir(cliente, tenant_pronto, "cteos", corpo)).status_code == 201
    pdf = await ler(cliente, tenant_pronto, f"/v2/cteos/documentos/{corpo['referencia']}/pdf")
    assert pdf.status_code == 200, pdf.text
    return colapsar(texto_normalizado(pdf.content))


async def test_onb_150_dacte_os_imprime_a_partilha_e_todos_os_seguros(
    cliente, tenant_pronto, sefaz
) -> None:
    com_partilha = await _texto_do_pdf(cliente, tenant_pronto, _nao_contribuinte())
    assert colapsar("PARTILHA DO ICMS COM A UF DE TÉRMINO") in com_partilha
    for rotulo in ("VALOR DO FCP", "ICMS PARA A UF DE TÉRMINO", "ICMS PARA A UF DE INÍCIO"):
        assert colapsar(rotulo) in com_partilha
    sem_partilha = await _texto_do_pdf(cliente, tenant_pronto, valores())
    assert "PARTILHA" not in sem_partilha
    for trecho in ("SEGURADORA UM", "APOLICE-1", "SEGURADORA DOIS", "APOLICE-2"):
        assert colapsar(trecho) in sem_partilha


async def test_onb_150_campo_novo_nao_entra_no_xml_de_quem_nao_o_informa(
    cliente, tenant_pronto, sefaz
) -> None:
    corpo = novo("cteos")
    assert (await emitir(cliente, tenant_pronto, "cteos", corpo)).status_code == 201
    inf = await _xml(cliente, tenant_pronto, "cteos", corpo["referencia"])
    tags = {etree.QName(e).localname for e in inf.iter()}
    assert inf.findtext("{*}ide/{*}tpCTe") == "0"
    assert not tags & {"seg", "cobr", "infGTVe", "autXML", "infCteSub", "refCTeCanc", "infCteComp"}
