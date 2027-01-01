"""CT-e Simplificado (tpCTe 5 e 6) com emitente e tomador de CNPJ alfanumérico (NT Conjunta DF-e 2025.001).

Pela rota HTTP real, com PostgreSQL real e transporte falso (nada sai da máquina), com o certificado A1 de TESTE do
emitente de CNPJ `12ABC34501DE35` (DV calculado pela regra da NT): gerar, emitir, consultar, cancelar, imprimir, SVC e
off-line com a chave de letras, e a recusa de CNPJ com letra e dígito errado antes de número e rede.

A regra é uma só para o CT-e e o Simplificado: `app.cte.comum.conferir_chave` (forma da chave, vigência do CNPJ com
letra, CNPJ e UF da chave) e `conferir_cnpj_vigente`; a base do tomador da regra 944 sai de `mesma_raiz`.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from app.ctesimp import validar
from app.ctesimp.gerador import DocumentoAnterior, validar_regras
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from lxml import etree
from sqlalchemy import func, select

from notasbr.cadastros import dv_cnpj
from notasbr.chave import ChaveAcesso, chave_valida, montar_chave
from tests import test_cnpj_alfa_fluxos as _fluxos
from tests import test_ctesimp_gerador as _gerador
from tests import test_ctesimp_rotas as _rotas
from tests.ctesimp_comum import NS, pedido

# Fixtures dos testes vizinhos, por atribuição (a importação direta vira F811 no parâmetro).
alfa = _fluxos.alfa
roteador = _rotas.roteador
endpoints = _rotas.endpoints
consulta_falsa = _rotas.consulta_falsa
circuitos_limpos = _rotas.circuitos_limpos

EMITENTE = _fluxos.EMITENTE
EMITENTE_NA_ENTRADA = _fluxos.EMITENTE_NA_ENTRADA
DESTINATARIO = _fluxos.DESTINATARIO
DESTINATARIO_NA_ENTRADA = _fluxos.DESTINATARIO_NA_ENTRADA
DESTINATARIO_DV_ERRADO = "ZX9KM2PQ000134"
URL_SVC_CONSULTA = "https://svsp.invalido/ws/CTeConsultaV4"
URL_SVC_EVENTO = "https://svsp.invalido/ws/CTeRecepcaoEventoV4"


def _chave(tp_emis: str = "1", *, aamm: str = "2611", cnpj: str = EMITENTE, numero: int = 1) -> str:
    return montar_chave(
        c_uf="52",
        aamm=aamm,
        cnpj=cnpj,
        modelo="57",
        serie="1",
        numero=str(numero),
        tp_emis=tp_emis,
        c_nf="12345678",
    )


def _pedido_alfa(**extra) -> dict:
    """Pedido do Simplificado com emitente e tomador alfanuméricos, na forma da entrada (máscara e minúscula)."""
    base = pedido()
    emitente = {**base["emitente"], "cnpj": EMITENTE_NA_ENTRADA}
    tomador = {**base["tomador"], "cnpj": DESTINATARIO_NA_ENTRADA}
    corpo = {**base, "emitente": emitente, "tomador": tomador, "chave": _chave(), **extra}
    return corpo


async def _emitir(cliente, cabecalho: dict, **extra):
    return await cliente.post(
        _rotas.EMITIR, json=_pedido_alfa(**extra), headers=_rotas._idem(cabecalho)
    )


async def _documento_de(chave: str) -> FiscalDocument:
    async with _rotas.obter_sessionmaker()() as sessao:
        documento = await sessao.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert documento is not None
    return documento


def test_chaves_do_teste_sao_validas() -> None:
    assert chave_valida(_chave()) and chave_valida(_chave("8")) and chave_valida(_chave("2"))
    assert ChaveAcesso.parse(_chave()).cnpj == EMITENTE


# --------------------------------------------------------------------------------------------- gerar


async def test_gerar_grava_o_xml_com_o_cnpj_e_a_chave_de_letras(cliente, alfa) -> None:
    corpo = _pedido_alfa()
    corpo.pop("numero")
    corpo.pop(
        "chave"
    )  # a rota reserva o número e compõe a chave com o CNPJ do emitente (letras inclusas)

    resposta = await cliente.post(_rotas.ROTA, json=corpo, headers=_rotas._idem(alfa["cabecalho"]))

    assert resposta.status_code == 200, resposta.text
    validar(resposta.content)
    raiz = etree.fromstring(resposta.content)
    inf = raiz.find(f"{{{NS}}}infCte")
    assert inf.findtext(f"{{{NS}}}emit/{{{NS}}}CNPJ") == EMITENTE
    assert inf.findtext(f"{{{NS}}}ide/{{{NS}}}tpCTe") == "5"
    chave = ChaveAcesso.parse(inf.get("Id").removeprefix("CTe"))
    assert chave.cnpj == EMITENTE and chave_valida(chave.valor)


# ------------------------------------------------------------------- emitir, consultar, cancelar e imprimir


@pytest.mark.usefixtures("endpoints")
async def test_emitir_consultar_cancelar_e_imprimir(
    cliente, alfa, roteador, consulta_falsa
) -> None:
    cab = alfa["cabecalho"]
    chave = _chave()
    roteador.respostas[_rotas.URL_RECEPCAO] = _rotas.ret_simp(chave=chave)

    emitido = await _emitir(cliente, cab, chave=chave.lower())

    assert emitido.status_code == 200, emitido.text
    assert (emitido.json()["autorizado"], emitido.json()["chave"]) == (True, chave)
    (enviado,) = roteador.para(_rotas.URL_RECEPCAO)
    validar(enviado)
    raiz = etree.fromstring(enviado)
    assert raiz.findtext(f".//{{{NS}}}emit/{{{NS}}}CNPJ") == EMITENTE
    assert raiz.findtext(f".//{{{NS}}}toma/{{{NS}}}CNPJ") == DESTINATARIO
    documento = await _documento_de(chave)
    assert documento.codigo_status == "100"

    consulta_falsa["resposta"] = _rotas.ret_cons_sit(chave)
    consulta = await cliente.get(
        "/v1/transportes/consulta",
        params={"documento": "cte", "chave": chave.lower(), "uf": "GO", "ambiente": "2"},
        headers=cab,
    )
    assert consulta.status_code == 200 and consulta.json()["autorizada"] is True, consulta.text
    assert consulta.json()["chave"] == chave

    pdf = await cliente.post(
        "/v1/representacoes",
        params={"formato": "dacte"},
        files={"arquivo": ("proc.xml", documento.xml_autorizado.encode(), "application/xml")},
        headers=cab,
    )
    assert pdf.status_code == 200, pdf.text
    texto = _rotas._texto_pdf(pdf.content)
    assert "de Transporte Eletrônico Simplificado" in texto
    assert " ".join(chave[i : i + 4] for i in range(0, 44, 4)) in texto
    assert EMITENTE in texto.replace(".", "").replace("/", "").replace("-", "")

    roteador.respostas[_rotas.URL_EVENTO] = _rotas.ret_evento(chave)
    cancelado = await cliente.post(
        f"/v1/transportes/cte/{chave.lower()}/cancelar",
        json={"justificativa": "CANCELAMENTO POR ERRO DE DIGITACAO"},
        headers=cab,
    )
    assert cancelado.status_code == 200 and cancelado.json()["aceito"] is True, cancelado.text


# ---------------------------------------------------------------------------------- SVC e off-line (chave)


async def _semear_svc(sessao_db) -> None:
    for servico, url in (
        (ServicoSefaz.CTE_CONSULTA_PROTOCOLO, URL_SVC_CONSULTA),
        (ServicoSefaz.CTE_RECEPCAO_EVENTO, URL_SVC_EVENTO),
    ):
        sessao_db.add(
            WebserviceSefaz(
                modelo="57",
                uf="SP",
                ambiente="2",
                servico=servico,
                url=url,
                versao_layout="4.00",
                versao_soap="1.2",
                fonte_url=_rotas.FONTE,
                autorizador="SVSP",
            )
        )
    await sessao_db.commit()


@pytest.mark.usefixtures("endpoints")
async def test_svc_com_chave_de_letras_emite_consulta_e_cancela_na_svc(
    cliente, alfa, roteador, consulta_falsa, sessao_db
) -> None:
    await _semear_svc(sessao_db)
    cab = alfa["cabecalho"]
    chave = _chave("8")
    roteador.respostas[_rotas.URL_SVC_STATUS] = _rotas.ret_status("113")
    roteador.respostas[_rotas.URL_SVC_RECEPCAO] = _rotas.ret_simp(chave=chave)

    emitido = await _emitir(cliente, cab, chave=chave, tipo_emissao="8")

    assert emitido.status_code == 200, emitido.text
    assert emitido.json()["contingencia"]["autorizador"] == "SVC-SP"
    assert roteador.para(_rotas.URL_RECEPCAO) == []  # a chave diz SVC: nunca a SEFAZ de origem

    consulta_falsa["resposta"] = _rotas.ret_cons_sit(chave)
    consulta = await cliente.get(
        "/v1/transportes/consulta",
        params={"documento": "cte", "chave": chave, "uf": "GO", "ambiente": "2"},
        headers=cab,
    )
    assert consulta.status_code == 200, consulta.text
    assert consulta_falsa["enviados"] == [URL_SVC_CONSULTA]

    roteador.respostas[URL_SVC_EVENTO] = _rotas.ret_evento(chave)
    cancelado = await cliente.post(
        f"/v1/transportes/cte/{chave}/cancelar",
        json={"justificativa": "CANCELAMENTO POR ERRO DE DIGITACAO"},
        headers=cab,
    )
    assert cancelado.status_code == 200, cancelado.text
    assert roteador.para(URL_SVC_EVENTO) and roteador.para(_rotas.URL_EVENTO) == []


@pytest.mark.usefixtures("endpoints")
async def test_offline_com_chave_de_letras_imprime_e_transmite_com_a_mesma_chave(
    cliente, alfa, roteador
) -> None:
    cab = alfa["cabecalho"]
    chave = _chave("2")
    roteador.respostas[_rotas.URL_RECEPCAO] = _rotas.ret_simp(chave=chave)

    emitida = await _emitir(
        cliente,
        cab,
        chave=chave,
        tipo_emissao="2",
        contingencia={
            "dh_cont": "2026-11-26T11:00:00-03:00",
            "justificativa": "AUTORIZADOR FORA DO AR NO MOMENTO",
        },
    )

    assert emitida.status_code == 200, emitida.text
    assert emitida.json()["contingencia"]["status"] == "pendente" and roteador.enviados == []
    impresso = await cliente.get(f"/v1/contingencia/{chave.lower()}/representacao", headers=cab)
    assert impresso.status_code == 200, impresso.text
    assert "de Transporte Eletrônico Simplificado" in _rotas._texto_pdf(impresso.content)
    transmitida = await cliente.post(f"/v1/contingencia/{chave.lower()}/transmitir", headers=cab)
    assert transmitida.status_code == 200 and transmitida.json()["autorizado"] is True
    assert len(roteador.para(_rotas.URL_RECEPCAO)) == 1


# ------------------------------------------------------------------------------------------------ recusas


async def _contar() -> int:
    async with _rotas.obter_sessionmaker()() as sessao:
        return await sessao.scalar(select(func.count()).select_from(FiscalDocument))


@pytest.mark.usefixtures("endpoints")
async def test_tomador_com_letra_e_dv_errado_recusa_antes_de_numero_e_rede(
    cliente, alfa, roteador
) -> None:
    corpo = _pedido_alfa()
    corpo["tomador"] = {**corpo["tomador"], "cnpj": DESTINATARIO_DV_ERRADO}

    resposta = await cliente.post(
        _rotas.EMITIR, json=corpo, headers=_rotas._idem(alfa["cabecalho"])
    )

    assert resposta.status_code == 422 and "rejeição 444" in resposta.text, resposta.text
    assert roteador.enviados == [] and await _contar() == 0
    # Nada foi gasto: o mesmo número sai com o pedido certo.
    roteador.respostas[_rotas.URL_RECEPCAO] = _rotas.ret_simp(chave=_chave())
    certo = await _emitir(cliente, alfa["cabecalho"])
    assert certo.status_code == 200, certo.text


@pytest.mark.usefixtures("endpoints")
async def test_gerar_com_tomador_de_dv_errado_devolve_o_numero(cliente, alfa) -> None:
    corpo = _pedido_alfa()
    corpo.pop("numero")
    corpo.pop("chave")
    errado = {**corpo, "tomador": {**corpo["tomador"], "cnpj": DESTINATARIO_DV_ERRADO}}
    recusada = await cliente.post(_rotas.ROTA, json=errado, headers=_rotas._idem(alfa["cabecalho"]))
    assert recusada.status_code == 422, recusada.text
    seguinte = await cliente.post(_rotas.ROTA, json=corpo, headers=_rotas._idem(alfa["cabecalho"]))
    assert seguinte.status_code == 200, seguinte.text
    assert (
        ChaveAcesso.parse(
            etree.fromstring(seguinte.content).find(f"{{{NS}}}infCte").get("Id").removeprefix("CTe")
        ).numero_int
        == 1
    )


@pytest.mark.usefixtures("endpoints")
async def test_antes_da_vigencia_do_cnpj_com_letra_e_422_com_o_codigo(
    cliente, alfa, roteador
) -> None:
    """Homologação aceita o CNPJ com letra a partir de 06/04/2026 (NT 2025.001, cronograma)."""
    chave = _chave(aamm="2603")
    resposta = await _emitir(
        cliente, alfa["cabecalho"], chave=chave, data_emissao="2026-03-30T12:00:00-03:00"
    )
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "CNPJ_ALFANUMERICO_NAO_ACEITO"
    assert roteador.enviados == [] and await _contar() == 0


@pytest.mark.usefixtures("endpoints")
async def test_vigencia_vale_so_para_o_emitente_com_letra(cliente, alfa, roteador) -> None:
    """Tomador numérico: quem acusa é o CNPJ do emitente (na chave), não o do tomador."""
    from tests.cte_comum import CNPJ_DESTINATARIO

    corpo = _pedido_alfa(chave=_chave(aamm="2603"), data_emissao="2026-03-30T12:00:00-03:00")
    corpo["tomador"] = {**corpo["tomador"], "cnpj": CNPJ_DESTINATARIO}
    resposta = await cliente.post(
        _rotas.EMITIR, json=corpo, headers=_rotas._idem(alfa["cabecalho"])
    )
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "CNPJ_ALFANUMERICO_NAO_ACEITO"
    assert EMITENTE in resposta.json()["detail"] and roteador.enviados == []


@pytest.mark.usefixtures("endpoints")
async def test_vigencia_vale_para_o_autxml_com_letra(cliente, tenant_pronto, roteador) -> None:
    """Emitente e tomador numéricos: o autXML de CNPJ com letra, antes da vigência, é recusado."""
    from tests.cte_comum import CNPJ

    chave = montar_chave(
        c_uf="52",
        aamm="2603",
        cnpj=CNPJ,
        modelo="57",
        serie="1",
        numero="1",
        tp_emis="1",
        c_nf="12345678",
    )
    resposta = await cliente.post(
        _rotas.EMITIR,
        json=pedido(
            chave=chave,
            data_emissao="2026-03-30T12:00:00-03:00",
            autorizados_xml=[DESTINATARIO],
        ),
        headers=_rotas._idem(tenant_pronto["cabecalho"]),
    )
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "CNPJ_ALFANUMERICO_NAO_ACEITO"
    assert DESTINATARIO in resposta.json()["detail"] and roteador.enviados == []


# ------------------------------------------------------------------- regra 944 (base do tomador) com letras


def _filial(raiz_cnpj: str) -> str:
    base = raiz_cnpj + "0002"
    return base + dv_cnpj(base)


def _com_anterior(cnpj_do_emitente_anterior: str, **extra):
    anterior = _chave(cnpj=cnpj_do_emitente_anterior, numero=7)
    caso = _gerador._subcontratacao(DocumentoAnterior(anterior, "1"))
    tomador = replace(caso.tomador, cnpj=DESTINATARIO)
    return replace(caso, tomador=tomador, **extra)


def test_944_aceita_filial_do_tomador_alfanumerico_e_recusa_outra_raiz() -> None:
    filial = _filial(DESTINATARIO[:8])
    assert filial[:8] == DESTINATARIO[:8] and filial != DESTINATARIO
    validar_regras(_com_anterior(filial))
    outra = _filial("AB1CD2EF")
    with pytest.raises(ValueError, match="rejeição 944"):
        validar_regras(_com_anterior(outra))


def test_autxml_com_letra_vale_so_com_dv_certo() -> None:
    base = _com_anterior(_filial(DESTINATARIO[:8]))
    validar_regras(replace(base, autorizados_xml=(_filial("AB1CD2EF"),)))
    with pytest.raises(ValueError, match="rejeição 699"):
        validar_regras(replace(base, autorizados_xml=("AB1CD2EF000299",)))
