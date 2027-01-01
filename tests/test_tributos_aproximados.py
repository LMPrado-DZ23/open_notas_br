"""J49: tributos aproximados (Lei 12.741/2012), de ponta a ponta com a autoridade simulada.

O valor é sempre do cliente: o motor soma o dos itens, confere as três esferas contra o total, escreve no `infCpl` e
imprime só o que o XML traz. Na NFS-e nacional o leiaute não deixa omitir; sem o dado a DPS sai com 0,00 e a resposta
avisa. Fontes: `sources/oficiais/lei-12741/` (Lei 12.741/2012 e Decreto 8.264/2014).
"""

from __future__ import annotations

import io
import re
from typing import Any

import pytest
from app.core.resiliencia import registro_padrao
from app.danfe.formatos import esferas_do_inf_cpl, frase_das_esferas
from app.db.models.tenant import TenantFiscalConfig
from app.nfse.leiaute import versao_do_xml
from app.tributario.aviso_total_dfe import CODIGO_SEM_TRIBUTOS, aviso_sem_tributos
from lxml import etree
from pypdf import PdfReader
from sqlalchemy import update

from tests.contrato_v2_comum import DESTINATARIO, cabecalho, item, pedido, pedido_nfce, totais
from tests.contrato_v2_nfse_comum import corpo
from tests.test_contrato_v2_nfse_conteudo import (
    _regime,
    emitir,
    ler,
    normal,
    sefin,
    tags,
    tenant,
)
from tests.test_integracoes import cabecalho as cabecalho_v1
from tests.test_integracoes import pronto
from tests.test_nfse_leiaute_102 import _erros, _schema

__all__ = ["normal", "pronto", "sefin", "tenant"]

NS = "{http://www.portalfiscal.inf.br/nfe}"
FRASE = "Tributos Totais Incidentes (Lei Federal 12.741/2012): R$"
PARTES = {"vTotTribFed_cents": 251, "vTotTribEst_cents": 200, "vTotTribMun_cents": 50}
TEXTO_DAS_PARTES = "Valor aproximado dos tributos (Lei 12.741/2012): federal R$ 2,51, estadual R$ 2,00, municipal R$ 0,50."
ESFERAS = ("Fed", "Est", "Mun")


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


def _item_fracionado(**extra: Any) -> dict:
    """1,333 x R$ 7,50 = R$ 10,00, com R$ 1,00 de desconto."""
    return item(
        cProd="PESO",
        uCom="KG",
        qCom_dec="1.3330",
        vUnCom_cents=750,
        vProd_cents=1000,
        vDesc_cents=100,
        ICMS={
            "orig": "0",
            "CST": "00",
            "modBC": "3",
            "vBC_cents": 900,
            "pICMS_ppm": 170000,
            "vICMS_cents": 153,
        },
        PIS={"CST": "01", "vBC_cents": 900, "pPIS_ppm": 16500, "vPIS_cents": 15},
        COFINS={"CST": "01", "vBC_cents": 900, "pCOFINS_ppm": 76000, "vCOFINS_cents": 68},
        **extra,
    )


def _venda(fabrica=pedido, *, com_valor: bool = True, **extra: Any) -> dict:
    itens = [
        _item_fracionado(**({"vTotTrib_cents": 301} if com_valor else {})),
        item(**({"vTotTrib_cents": 200} if com_valor else {})),
    ]
    total = totais(itens)
    if com_valor:
        total["vTotTrib_cents"] = 501
    return fabrica(itens=itens, total=total, **extra)


async def _emitir_nf(cliente, quem, modelo: str, venda: dict):
    return await cliente.post(
        f"/v2/{modelo}/documentos", json=venda, headers=cabecalho(quem["cabecalho"], venda)
    )


async def _xml(cliente, quem, modelo: str, venda: dict) -> etree._Element:
    resposta = await cliente.get(
        f"/v2/{modelo}/documentos/{venda['referencia']}/xml", headers=quem["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    return etree.fromstring(resposta.content)


async def _pdf(cliente, quem, modelo: str, venda: dict, **parametros: str) -> str:
    """Texto do PDF sem espaço nenhum: a quebra de linha da bobina não muda a comparação."""
    resposta = await cliente.get(
        f"/v2/{modelo}/documentos/{venda['referencia']}/pdf",
        params=parametros,
        headers=quem["cabecalho"],
    )
    assert resposta.status_code == 200, resposta.text
    paginas = PdfReader(io.BytesIO(resposta.content)).pages
    return _junto(" ".join(pagina.extract_text() for pagina in paginas))


def _junto(texto: str) -> str:
    return "".join(texto.split())


#: (modelo, fábrica do pedido, parâmetros de cada PDF)
IMPRESSOS = [
    pytest.param("nfce", pedido_nfce, [{"largura": "80"}, {"largura": "58"}], id="nfce-80-e-58"),
    pytest.param("nfe", pedido, [{}, {"formato": "simplificado"}], id="nfe-a4-e-simplificado"),
]


@pytest.mark.parametrize(("modelo", "fabrica", "formatos"), IMPRESSOS)
async def test_com_valor_o_xml_soma_os_itens_e_o_impresso_mostra(
    cliente, tenant_pronto, modelo, fabrica, formatos
):
    venda = _venda(fabrica, vTotTribPorEsfera=PARTES, infCpl="Pedido 42.")

    resposta = await _emitir_nf(cliente, tenant_pronto, modelo, venda)

    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "autorizado"
    raiz = await _xml(cliente, tenant_pronto, modelo, venda)
    assert [e.text for e in raiz.iter(f"{NS}vTotTrib")] == ["3.01", "2.00", "5.01"]
    assert next(raiz.iter(f"{NS}infCpl")).text == f"Pedido 42. {TEXTO_DAS_PARTES}"
    assert next(raiz.iter(f"{NS}qCom")).text == "1.3330"
    assert next(raiz.iter(f"{NS}vDesc")).text == "1.00"
    for parametros in formatos:
        texto = await _pdf(cliente, tenant_pronto, modelo, venda, **parametros)
        assert _junto(f"{FRASE} 5,01") in texto, parametros
        # O simplificado não tem quadro de informações complementares: as três esferas vão numa linha própria.
        if parametros.get("formato") == "simplificado":
            assert _junto("Federal: R$ 2,51 - Estadual: R$ 2,00 - Municipal: R$ 0,50") in texto
        else:
            assert _junto(TEXTO_DAS_PARTES) in texto, parametros


@pytest.mark.parametrize(("modelo", "fabrica", "formatos"), IMPRESSOS)
async def test_sem_valor_nem_o_xml_nem_o_impresso_falam_em_tributo(
    cliente, tenant_pronto, modelo, fabrica, formatos
):
    venda = _venda(fabrica, com_valor=False)

    resposta = await _emitir_nf(cliente, tenant_pronto, modelo, venda)

    assert resposta.status_code == 201, resposta.text
    raiz = await _xml(cliente, tenant_pronto, modelo, venda)
    assert list(raiz.iter(f"{NS}vTotTrib")) == [] and list(raiz.iter(f"{NS}infCpl")) == []
    for parametros in formatos:
        texto = await _pdf(cliente, tenant_pronto, modelo, venda, **parametros)
        assert "TributosTotaisIncidentes" not in texto and "12.741" not in texto, parametros


async def test_danfe_da_venda_que_nao_e_a_consumidor_final_nao_traz_a_linha(cliente, tenant_pronto):
    isento = {**DESTINATARIO, "documento": "11222333000181", "indIEDest": "2"}
    venda = _venda(indFinal="0", destinatario=isento)
    emissao = await _emitir_nf(cliente, tenant_pronto, "nfe", venda)
    assert emissao.status_code == 201, emissao.text
    for parametros in ({}, {"formato": "simplificado"}):
        texto = await _pdf(cliente, tenant_pronto, "nfe", venda, **parametros)
        assert "TributosTotaisIncidentes" not in texto, parametros


async def test_sem_as_esferas_o_infcpl_e_o_do_pedido(cliente, tenant_pronto):
    venda = _venda(infCpl="Pedido 42.")
    assert (await _emitir_nf(cliente, tenant_pronto, "nfe", venda)).status_code == 201
    raiz = await _xml(cliente, tenant_pronto, "nfe", venda)
    assert next(raiz.iter(f"{NS}infCpl")).text == "Pedido 42."
    texto = await _pdf(cliente, tenant_pronto, "nfe", venda, formato="simplificado")
    assert _junto(f"{FRASE} 5,01") in texto and "Estadual:R$" not in texto


async def test_esferas_sem_infcpl_do_pedido_viram_o_infcpl(cliente, tenant_pronto):
    venda = _venda(vTotTribPorEsfera=PARTES)
    assert (await _emitir_nf(cliente, tenant_pronto, "nfe", venda)).status_code == 201
    raiz = await _xml(cliente, tenant_pronto, "nfe", venda)
    assert next(raiz.iter(f"{NS}infCpl")).text == TEXTO_DAS_PARTES


@pytest.mark.parametrize("municipal", [49, 51], ids=["um-centavo-a-menos", "um-centavo-a-mais"])
async def test_esferas_que_nao_somam_o_total_sao_recusadas(cliente, tenant_pronto, municipal):
    venda = _venda(vTotTribPorEsfera={**PARTES, "vTotTribMun_cents": municipal})

    resposta = await _emitir_nf(cliente, tenant_pronto, "nfe", venda)

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "TOTAL_DIVERGENTE"
    (detalhe,) = resposta.json()["detalhes"]
    assert detalhe["tag"] == "vTotTribPorEsfera" and "total.vTotTrib_cents" in detalhe["regra"]
    assert (detalhe["esperado"], detalhe["recebido"]) == (501, 451 + municipal)


async def test_esferas_sem_o_total_dos_tributos_sao_recusadas(cliente, tenant_pronto):
    venda = _venda(com_valor=False, vTotTribPorEsfera=PARTES)

    resposta = await _emitir_nf(cliente, tenant_pronto, "nfe", venda)

    assert resposta.status_code == 422, resposta.text
    (detalhe,) = resposta.json()["detalhes"]
    assert (detalhe["tag"], detalhe["esperado"], detalhe["recebido"]) == (
        "vTotTribPorEsfera",
        None,
        501,
    )


async def test_esfera_que_falta_e_recusada(cliente, tenant_pronto):
    venda = _venda(vTotTribPorEsfera={"vTotTribFed_cents": 501})
    resposta = await _emitir_nf(cliente, tenant_pronto, "nfe", venda)
    assert resposta.status_code == 422 and "vTotTribMun_cents" in resposta.text


@pytest.mark.parametrize(("sobra", "codigo"), [(0, 201), (1, 422)], ids=["no-limite", "um-a-mais"])
async def test_infcpl_com_o_texto_das_esferas_respeita_o_limite_do_leiaute(
    cliente, tenant_pronto, sobra, codigo
):
    cabe = 5000 - len(TEXTO_DAS_PARTES) - 1
    venda = _venda(vTotTribPorEsfera=PARTES, infCpl="x" * (cabe + sobra))

    resposta = await _emitir_nf(cliente, tenant_pronto, "nfe", venda)

    assert resposta.status_code == codigo, resposta.text
    if sobra:
        (detalhe,) = resposta.json()["detalhes"]
        assert detalhe["tag"] == "infAdic/infCpl" and str(cabe) in detalhe["esperado"]


async def test_campo_nulo_nao_muda_a_idempotencia_e_informado_muda(cliente, tenant_pronto):
    venda = _venda()
    assert (await _emitir_nf(cliente, tenant_pronto, "nfe", venda)).status_code == 201

    nulo = await _emitir_nf(cliente, tenant_pronto, "nfe", {**venda, "vTotTribPorEsfera": None})
    informado = await _emitir_nf(
        cliente, tenant_pronto, "nfe", {**venda, "vTotTribPorEsfera": PARTES}
    )

    assert nulo.status_code == 200 and nulo.json()["ja_existia"] is True, nulo.text
    assert informado.status_code == 409, informado.text


# ------------------------------------------------------------------------------------------- NFS-e


def _sem_total(**trocas: Any) -> dict[str, Any]:
    return corpo(documento__valores__trib__totTrib=None, **trocas)


def _com_desconto(**trocas: Any) -> dict[str, Any]:
    return corpo(documento__valores__vDescCondIncond={"vDescIncond_cents": 505}, **trocas)


def _folhas(sefin) -> dict[str, str]:
    (dps,) = [xml for nome, xml in sefin.chamadas if nome == "emitir"]
    return {
        caminho.removeprefix("valores/trib/totTrib/"): texto
        for caminho, texto in tags(dps).items()
        if caminho.startswith("valores/trib/totTrib/")
    }


def _codigos(resposta) -> list[str]:
    return [aviso["codigo"] for aviso in resposta.json()["avisos"]]


async def _danfse(cliente, quem, ref: str) -> str:
    resposta = await ler(cliente, quem, f"{ref}/pdf")
    assert resposta.status_code == 200, resposta.text
    return _junto(" ".join(p.extract_text() for p in PdfReader(io.BytesIO(resposta.content)).pages))


async def test_nfse_de_nao_optante_sem_o_dado_sai_zerada_e_avisa(cliente, normal, sefin):
    pedido_ = _com_desconto()
    del pedido_["documento"]["valores"]["trib"]["totTrib"]

    emissao = await emitir(cliente, normal, pedido_)
    consulta = await ler(cliente, normal, pedido_["referencia"])
    repeticao = await emitir(cliente, normal, pedido_)

    assert emissao.status_code == 201, emissao.text
    assert _folhas(sefin) == {f"pTotTrib/pTotTrib{e}": "0.00" for e in ESFERAS}
    for resposta in (emissao, consulta, repeticao):
        assert _codigos(resposta) == [CODIGO_SEM_TRIBUTOS], resposta.text
        assert "0,00" in resposta.json()["avisos"][0]["mensagem"]
    assert "12.741/2012:" in await _danfse(cliente, normal, pedido_["referencia"])


@pytest.mark.parametrize(
    "total",
    [
        {"vTotTrib": {"vTotTribFed_cents": 2017, "vTotTribEst_cents": 0, "vTotTribMun_cents": 301}},
        {"pTotTrib": {f"pTotTrib{e}_ppm": 0 for e in ESFERAS}},
    ],
    ids=["valor", "zero-informado"],
)
async def test_nfse_com_o_dado_do_cliente_nao_avisa(cliente, normal, sefin, total):
    pedido_ = _com_desconto(documento__valores__trib__totTrib=total)

    emissao = await emitir(cliente, normal, pedido_)

    assert emissao.status_code == 201, emissao.text
    assert _codigos(emissao) == []
    ((grupo, valores),) = total.items()
    esperado = {
        f"{grupo}/{tag.rpartition('_')[0]}": f"{valor / (100 if grupo == 'vTotTrib' else 10_000):.2f}"
        for tag, valor in valores.items()
    }
    assert _folhas(sefin) == esperado
    impresso = await _danfse(cliente, normal, pedido_["referencia"])
    assert _junto("R$ 20,17" if grupo == "vTotTrib" else "0,00%") in impresso


def _simples(regime: str) -> dict[str, Any]:
    extra = {"regApTribSN": "1"} if regime == "3" else {}
    return _sem_total(emitente__regTrib={"opSimpNac": regime, "regEspTrib": "0", **extra})


@pytest.mark.parametrize(
    ("trocas", "folhas", "avisos"),
    [
        ({}, {f"pTotTrib/pTotTrib{e}": "0.00" for e in ESFERAS}, [CODIGO_SEM_TRIBUTOS]),
        ({"pTotTribSN_ppm": 60000}, {"pTotTribSN": "6.00"}, []),
    ],
    ids=["sem-o-dado", "aliquota-do-simples-no-pedido"],
)
async def test_nfse_de_me_epp(cliente, pronto, sefin, trocas, folhas, avisos):
    """`pronto` é ME/EPP (Simples, `regime_tributario` 1)."""
    pedido_ = _simples("3")
    if trocas:
        pedido_["documento"]["valores"]["trib"]["totTrib"] = trocas

    emissao = await emitir(cliente, pronto, pedido_)

    assert emissao.status_code == 201, emissao.text
    assert _folhas(sefin) == folhas
    assert _codigos(emissao) == avisos


async def test_nfse_do_mei_sem_o_dado_diz_que_nao_informa_e_nao_avisa(cliente, pronto, sefin):
    """Decreto 8.264/2014, art. 8º: a informação é facultativa para o MEI, e o leiaute tem o `indTotTrib` 0."""
    gravada = await _regime(
        cliente, pronto, simples_nacional=True, optante_mei=True, regime_inicio="2020-01-01"
    )
    assert gravada.status_code == 200, gravada.text

    emissao = await emitir(cliente, pronto, _simples("2"))

    assert emissao.status_code == 201, emissao.text
    assert _folhas(sefin) == {"indTotTrib": "0"}
    assert _codigos(emissao) == []
    assert "Federais:-;Estaduais:-;Municipais:-;" in await _danfse(
        cliente, pronto, emissao.json()["referencia"]
    )


@pytest.mark.parametrize(
    ("configurado", "avisos"),
    [(None, [CODIGO_SEM_TRIBUTOS]), ({"p_tot_trib_sn": "6.00"}, [])],
    ids=["sem-percentual", "com-percentual-na-configuracao"],
)
async def test_nfse_pela_v1_tambem_avisa(cliente, pronto, sefin, sessao_db, configurado, avisos):
    if configurado:
        await sessao_db.execute(update(TenantFiscalConfig).values(extra=configurado))
        await sessao_db.commit()
    emissao = await cliente.post(
        "/v1/emissoes",
        json={"municipio_ibge": "3550308", "valor": "150.50", "descricao": "Corte e barba"},
        headers={**cabecalho_v1(pronto), "Idempotency-Key": "tributos-v1-0001"},
    )

    assert emissao.status_code == 201, emissao.text
    consulta = await cliente.get(
        f"/v1/emissoes/{emissao.json()['invoice_id']}", headers=cabecalho_v1(pronto)
    )
    assert _codigos(emissao) == avisos
    assert _codigos(consulta) == avisos


@pytest.mark.parametrize("miolo", ["", "<totTrib/>"], ids=["sem-o-grupo", "grupo-vazio"])
async def test_o_leiaute_nao_deixa_omitir_o_tottrib(cliente, normal, sefin, miolo):
    """Sem forma válida de não informar: o grupo é obrigatório e a escolha não tem ramo vazio (XSD 1.01 e 1.02)."""
    emissao = await emitir(cliente, normal, _sem_total())
    assert emissao.status_code == 201, emissao.text
    (dps,) = [xml for nome, xml in sefin.chamadas if nome == "emitir"]
    sem = re.sub(rb"<totTrib>.*</totTrib>", miolo.encode(), dps, flags=re.DOTALL)
    assert sem != dps
    esquema = _schema(versao_do_xml(dps), "DPS")
    assert _erros(esquema, dps) == []
    assert any("totTrib" in erro for erro in _erros(esquema, sem))


@pytest.mark.parametrize(
    ("xml", "payload"),
    [
        (None, None),
        ("<pTotTrib><pTotTribFed>13.45</pTotTribFed></pTotTrib>", None),
        ("<indTotTrib>0</indTotTrib>", {"dps": None}),
    ],
)
def test_sem_zero_nas_tres_esferas_nao_ha_aviso(xml, payload):
    assert aviso_sem_tributos(xml, payload) == []


@pytest.mark.parametrize("com_valor", ["Fed", "Est", "Mun"])
def test_uma_esfera_com_valor_ja_nao_e_falta_do_dado(com_valor):
    xml = "".join(
        f"<pTotTrib{ente}>{'1.00' if ente == com_valor else '0.00'}</pTotTrib{ente}>"
        for ente in ESFERAS
    )
    assert aviso_sem_tributos(f"<pTotTrib>{xml}</pTotTrib>", None) == []


def test_as_esferas_lidas_do_infcpl_sao_as_ultimas_que_o_motor_escreveu():
    do_pedido = frase_das_esferas("9,00", "9,00", "9,00")
    do_motor = frase_das_esferas("1.234,56", "0,00", "0,10")

    assert esferas_do_inf_cpl(f"{do_pedido} {do_motor}") == ("1.234,56", "0,00", "0,10")
    assert esferas_do_inf_cpl("Pedido 42.") == ()
