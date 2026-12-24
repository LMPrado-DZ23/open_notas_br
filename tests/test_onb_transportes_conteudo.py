"""ONB-141/142/151/160/170/171/172/173/174 pelo `/v2`: o conteúdo e os eventos do transporte provados pela rota.

PostgreSQL real e autorizador falso que guarda o que recebeu. As regras do carregamento posterior são do MOC MDF-e 3.00b,
Anexo I (F21 a F27), e as da prestação parcial, da NT MDF-e 2024.002 v1.01.
"""

from __future__ import annotations

from typing import Any

import pytest
from app.api.v1 import transportes_mdfe_nao_encerrados
from app.core import resiliencia
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.webservice_sefaz import ServicoSefaz
from lxml import etree

from notasbr.chave import montar_chave
from tests.contrato_v2_tags_comum import CNPJ, chave, com
from tests.contrato_v2_transportes_comum import (
    MODELOS,
    contar,
    emitir,
    ler,
    pedido,
    pedir,
    preparar,
    referencia,
)
from tests.mdfe_consultas_comum import autorizador_falso, catalogo_mdfe, envelope
from tests.nfe_comum import tenant_com_escopo
from tests.test_contingencia_cte import URL_SVSP, _linha_ws, ret_status
from tests.test_contrato_v2_tags_rotas import (
    _confere_com_o_pedido,
    _prestador,
    _simplificado_com_totais,
    _xml,
    novo,
)
from tests.test_cte_eventos_prestacao_rotas import COMPROVANTE, GTV, MULTIMODAL
from tests.test_mdfe_evento_rotas import PAGAMENTO
from tests.test_mdfe_nao_encerrados import CHAVE_1, LOCALIZADOS, NENHUM

__all__ = ["autorizador_falso", "catalogo_mdfe"]

GOIANIA = "5208707"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


@pytest.fixture
async def sefaz(sessao_db, tenant_pronto, transporte_falso):
    return await preparar(sessao_db, transporte_falso)


async def _emitido(cliente, tenant, modelo: str, corpo: dict[str, Any]) -> dict[str, Any]:
    resposta = await emitir(cliente, tenant, modelo, corpo)
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "autorizado", resposta.text
    return dict(resposta.json())


async def _evento(cliente, tenant, modelo: str, ref: str, tipo: str, codigo: str, dados: dict):
    """Registra o evento e devolve o `detEvento` do XML com prova que a rota serve."""
    feito = await pedir(cliente, tenant, modelo, ref, tipo, dados, idem=f"evento-{codigo}")
    assert feito.status_code == 201, feito.text
    corpo = feito.json()
    assert (corpo["estado"], corpo["prova_evento"]["tpEvento"]) == ("registrado", codigo)
    xml = await ler(cliente, tenant, f"/v2/{modelo}/documentos/{ref}/eventos/{tipo}/1/xml")
    assert xml.status_code == 200, xml.text
    return next(etree.fromstring(xml.content).iter("{*}detEvento"))


# ------------------------------------------------------------------ carregamento posterior (ONB-170)


def posterior() -> dict[str, Any]:
    """O corpo do cliente DZ23 para o carregamento posterior: interno, carga própria, município de descarga sem nota."""
    corpo = com(novo("mdfe"), "documento.ide.indCarregaPosterior", "1")
    corpo["documento"]["ide"]["UFFim"] = "GO"
    corpo["documento"]["infDoc"] = {"infMunDescarga": [{"cMunDescarga": GOIANIA}]}
    del corpo["documento"]["tot"]["qNFe"]
    return corpo


async def test_onb_170_carregamento_posterior_autoriza_sem_documento_e_recebe_a_inclusao(
    cliente, tenant_pronto, sefaz
) -> None:
    corpo = posterior()
    doc = await _emitido(cliente, tenant_pronto, "mdfe", corpo)
    inf = await _xml(cliente, tenant_pronto, "mdfe", corpo["referencia"])
    _confere_com_o_pedido(inf, "mdfe", corpo)
    assert inf.findtext("{*}ide/{*}indCarregaPosterior") == "1"
    assert inf.find("{*}tot/{*}qNFe") is None and not list(inf.iter("{*}infNFe"))
    pdf = await ler(cliente, tenant_pronto, f"/v2/mdfe/documentos/{doc['referencia']}/pdf")
    assert pdf.status_code == 200, pdf.text

    detalhe = await _evento(
        cliente,
        tenant_pronto,
        "mdfe",
        doc["referencia"],
        "inclusao_dfe",
        "110115",
        {
            "municipio_carregamento_ibge": GOIANIA,
            "municipio_carregamento": "GOIANIA",
            "documentos": [
                {
                    "municipio_descarga_ibge": GOIANIA,
                    "municipio_descarga": "GOIANIA",
                    "chave_nfe": chave("55", 3),
                }
            ],
        },
    )
    assert [e.text for e in detalhe.iter("{*}chNFe")] == [chave("55", 3)]


@pytest.mark.parametrize(
    ("trocas", "rejeicao"),
    [
        ({"documento.infDoc.infMunDescarga.0.cMunDescarga": "5201405"}, "703"),
        (
            {
                "documento.infDoc.infMunDescarga": [
                    {"cMunDescarga": GOIANIA},
                    {"cMunDescarga": "5201405"},
                ]
            },
            "703",
        ),
        (
            {
                "documento.ide.infMunCarrega": [{"cMunCarrega": GOIANIA}] * 2,
                "documento.infDoc.infMunDescarga": [{"cMunDescarga": GOIANIA}] * 2,
            },
            "703",
        ),
        ({"documento.ide.UFFim": "DF"}, "704"),
        ({"documento.ide.UFIni": "EX", "documento.ide.UFFim": "EX"}, "704"),
        ({"documento.ide.tpEmit": "1"}, "707"),
        ({"documento.infDoc.infMunDescarga.0.infNFe": [{"chNFe": chave("55", 3)}]}, "706"),
    ],
)
async def test_onb_170_regras_do_carregamento_posterior(
    trocas, rejeicao, cliente, tenant_pronto, sefaz
) -> None:
    corpo = posterior()
    for caminho, valor in trocas.items():
        corpo = com(corpo, caminho, valor)
    if rejeicao == "706":
        corpo["documento"]["tot"]["qNFe"] = 1
    resposta = await emitir(cliente, tenant_pronto, "mdfe", corpo)
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
    assert f"rejeição {rejeicao}" in resposta.text
    assert sefaz.envios["documento"] == 0 and await contar(DocumentoV2) == 0


async def test_onb_170_sem_o_indicador_o_municipio_sem_documento_continua_recusado(
    cliente, tenant_pronto, sefaz
) -> None:
    corpo = com(posterior(), "documento.ide.indCarregaPosterior", ...)
    resposta = await emitir(cliente, tenant_pronto, "mdfe", corpo)
    assert resposta.status_code == 422 and "F26" in resposta.text
    # A recusa é a da entrada, que diz a posição do município; o gerador repete a regra para quem o chama direto.
    assert "descargas[1]" in resposta.text
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"


# ------------------------------------------------------------------ prestação parcial (ONB-173)

PARCIAL = "documento.infDoc.infMunDescarga.0.infCTe.1"


def _nfe(aamm: str, numero: int = 4) -> str:
    return montar_chave(
        c_uf="52", aamm=aamm, cnpj=CNPJ, modelo="55", serie="1", numero=str(numero), tp_emis="1",
        c_nf="12345678",
    )  # fmt: skip


async def test_onb_173_prestacao_parcial_de_cte_simplificado_vai_ao_xml_e_nao_conta_como_nfe(
    cliente, tenant_pronto, sefaz
) -> None:
    # Junho é o sexto mês antes de dezembro: ainda aceito (525 é "anterior a 6 meses").
    corpo = com(_prestador(), f"{PARCIAL}.infNFePrestParcial.0.chNFe", _nfe("2606"))
    await _emitido(cliente, tenant_pronto, "mdfe", corpo)
    inf = await _xml(cliente, tenant_pronto, "mdfe", corpo["referencia"])
    _confere_com_o_pedido(inf, "mdfe", corpo)
    primeiro, segundo = inf.iter("{*}infCTe")
    assert [etree.QName(e).localname for e in primeiro] == ["chCTe"]
    assert [etree.QName(e).localname for e in segundo] == [
        "chCTe",
        "indPrestacaoParcial",
        "infNFePrestParcial",
        "infNFePrestParcial",
    ]
    assert (inf.findtext("{*}tot/{*}qCTe"), inf.findtext("{*}tot/{*}qNFe")) == ("2", None)


@pytest.mark.parametrize(
    ("campo", "valor", "trecho"),
    [
        ("infNFePrestParcial.0.chNFe", _nfe("2605"), "rejeição 525"),
        ("infNFePrestParcial.0.chNFe", chave("55", 5), "rejeição 526"),
        ("infNFePrestParcial.0.chNFe", chave("57", 5), "rejeição 527"),
        ("infNFePrestParcial.0.chNFe", chave("55", 4)[:-1] + "x", None),
        ("infNFePrestParcial", ..., "vão juntos"),
        ("indPrestacaoParcial", ..., "vão juntos"),
    ],
)
async def test_onb_173_regras_da_prestacao_parcial(
    campo, valor, trecho, cliente, tenant_pronto, sefaz
) -> None:
    if trecho is None:
        dv = int(chave("55", 4)[-1])
        valor, trecho = f"{chave('55', 4)[:-1]}{(dv + 1) % 10}", "rejeição 527"
    resposta = await emitir(
        cliente, tenant_pronto, "mdfe", com(_prestador(), f"{PARCIAL}.{campo}", valor)
    )
    assert resposta.status_code == 422 and trecho in resposta.text, resposta.text
    assert sefaz.envios["documento"] == 0 and await contar(DocumentoV2) == 0


# ------------------------------------------------------------------ não encerrados (ONB-172)

NAO_ENCERRADOS = "/v2/mdfe/nao-encerrados"


async def test_onb_172_nao_encerrados_do_emitente_no_vocabulario_do_v2(
    cliente, tenant_pronto, catalogo_mdfe, autorizador_falso
) -> None:
    autorizador_falso["respostas"] = [envelope(LOCALIZADOS), envelope(NENHUM)]
    parametros = {"uf": "GO", "ambiente": "homologacao"}
    achados = await cliente.get(
        NAO_ENCERRADOS, params=parametros, headers=tenant_pronto["cabecalho"]
    )
    assert achados.status_code == 200, achados.text
    corpo = achados.json()
    assert (corpo["ambiente"], corpo["situacao"], corpo["cnpj"]) == (
        "homologacao",
        "localizados",
        CNPJ,
    )
    assert corpo["nao_encerrados"][0] == {"chave": CHAVE_1, "protocolo": "900000000000001"}
    (enviado,) = autorizador_falso["enviados"]
    assert b"<tpAmb>2</tpAmb>" in enviado["corpo"]
    nenhum = await cliente.get(
        NAO_ENCERRADOS, params=parametros, headers=tenant_pronto["cabecalho"]
    )
    assert (nenhum.json()["situacao"], nenhum.json()["nao_encerrados"]) == ("nenhum", [])


async def test_onb_172_recusas_sem_ir_a_rede_e_simulacao(
    cliente, tenant_pronto, catalogo_mdfe, autorizador_falso, monkeypatch
) -> None:
    circuitos: list[str] = []

    async def espiao(registro, chave_do_circuito, chamada, **extra):
        circuitos.append(chave_do_circuito)
        return await resiliencia.executar(registro, chave_do_circuito, chamada, **extra)

    monkeypatch.setattr(transportes_mdfe_nao_encerrados, "executar", espiao)
    casos = (
        ({"uf": "GO", "ambiente": "producao"}, 403, "AMBIENTE_PRODUCAO_NAO_HABILITADO"),
        ({"uf": "XX", "ambiente": "homologacao"}, 422, None),
        ({"uf": "GO"}, 422, None),
        ({"uf": "GO", "ambiente": "2"}, 422, None),
        (
            {"uf": "GO", "ambiente": "homologacao", "cnpj": "11444777000161"},
            422,
            "CERTIFICADO_CNPJ_BASE_DIVERGENTE",
        ),
    )
    for parametros, status, codigo in casos:
        resposta = await cliente.get(
            NAO_ENCERRADOS, params=parametros, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == status, resposta.text
        assert codigo is None or resposta.json()["codigo"] == codigo
    simulada = await cliente.get(
        NAO_ENCERRADOS,
        params={"uf": "GO", "ambiente": "simulacao"},
        headers=tenant_pronto["cabecalho"],
    )
    assert simulada.status_code == 200, simulada.text
    assert (simulada.json()["ambiente"], simulada.json()["situacao"]) == ("simulacao", "nenhum")
    # Circuito próprio: a simulação não abre nem fecha o do autorizador real.
    assert circuitos == ["simulador:mdfe-nao-encerrados"]
    sem_certificado = await tenant_com_escopo(cliente)
    recusada = await cliente.get(
        NAO_ENCERRADOS,
        params={"uf": "GO", "ambiente": "homologacao"},
        headers=sem_certificado["cabecalho"],
    )
    assert recusada.status_code == 422 and recusada.json()["codigo"] == "CERTIFICADO_AUSENTE"
    assert autorizador_falso["enviados"] == []


# ------------------------------------------------------------------ eventos (ONB-142, 151, 160, 171)


async def test_onb_151_informacoes_da_gtv_no_cteos_de_valores(
    cliente, tenant_pronto, sefaz
) -> None:
    corpo = com(novo("cteos"), "documento.ide.tpServ", "7")
    corpo["documento"]["infCTeNorm"] = {"infServico": {"xDescServ": "TRANSPORTE DE VALORES"}}
    doc = await _emitido(cliente, tenant_pronto, "cteos", corpo)
    detalhe = await _evento(
        cliente, tenant_pronto, "cteos", doc["referencia"], "gtv", "110170", GTV
    )
    assert [e.text for e in detalhe.iter("{*}nDoc")] == ["1001"]

    pessoas = await _emitido(cliente, tenant_pronto, "cteos", novo("cteos"))
    antes = sefaz.envios["evento"]
    recusada = await pedir(cliente, tenant_pronto, "cteos", pessoas["referencia"], "gtv", GTV)
    assert recusada.status_code == 409, recusada.text
    assert recusada.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert sefaz.envios["evento"] == antes


async def test_onb_142_registro_do_multimodal_no_cte_multimodal(
    cliente, tenant_pronto, sefaz
) -> None:
    corpo = com(novo("cte"), "documento.ide.modal", "06")
    corpo["documento"]["infCTeNorm"]["infModal"] = {
        "versaoModal": "4.00",
        "multimodal": {"COTM": "COTM1", "indNegociavel": "0"},
    }
    doc = await _emitido(cliente, tenant_pronto, "cte", corpo)
    detalhe = await _evento(
        cliente,
        tenant_pronto,
        "cte",
        doc["referencia"],
        "registro_multimodal",
        "110160",
        MULTIMODAL,
    )
    assert detalhe.findtext(".//{*}xRegistro") == MULTIMODAL["registro"]


async def test_onb_160_entregas_no_xml_e_comprovante_da_nfe_de_uma_delas(
    cliente, tenant_pronto, sefaz
) -> None:
    corpo = _simplificado_com_totais()
    doc = await _emitido(cliente, tenant_pronto, "cte-simplificado", corpo)
    inf = await _xml(cliente, tenant_pronto, "cte-simplificado", doc["referencia"])
    _confere_com_o_pedido(inf, "cte-simplificado", corpo)
    entregas = list(inf.iter("{*}det"))
    assert [e.get("nItem") for e in entregas] == ["1", "2"]
    nfe = entregas[1].findtext("{*}infNFe/{*}chNFe")
    detalhe = await _evento(
        cliente,
        tenant_pronto,
        "cte-simplificado",
        doc["referencia"],
        "comprovante_entrega",
        "110180",
        {**COMPROVANTE, "data_hora": corpo["dhEmi"], "data_hora_hash": corpo["dhEmi"], "chaves_nfe": [nfe]},
    )  # fmt: skip
    assert [e.text for e in detalhe.iter("{*}chNFe")] == [nfe]


async def test_onb_171_pagamento_da_operacao_do_tac_agregado(cliente, tenant_pronto, sefaz) -> None:
    corpo = _prestador()
    rodo = corpo["documento"]["infModal"]["rodo"]
    rodo["veicTracao"]["prop"] = {
        "CPF": "98765432100",
        "RNTRC": "87654321",
        "xNome": "PROPRIETARIO",
        "IE": "ISENTO",
        "UF": "GO",
        "tpProp": "0",
    }
    corpo["documento"]["ide"]["tpTransp"] = "2"
    rodo["infANTT"]["infContratante"] = [{"CNPJ": CNPJ}]
    doc = await _emitido(cliente, tenant_pronto, "mdfe", corpo)
    detalhe = await _evento(
        cliente,
        tenant_pronto,
        "mdfe",
        doc["referencia"],
        "pagamento_operacao",
        "110116",
        PAGAMENTO,
    )
    assert detalhe.findtext(".//{*}qtdViagens") == "00003"


# ------------------------------------------------------------------ SVC (ONB-142)


@pytest.mark.parametrize(
    ("modelo", "codigo", "servico", "metodo"),
    [
        ("cte", "57", ServicoSefaz.CTE_RECEPCAO_SINC, "CTeRecepcaoSincV4"),
        ("cteos", "67", ServicoSefaz.CTE_RECEPCAO_OS, "CTeRecepcaoOSV4"),
        ("cte-simplificado", "57", ServicoSefaz.CTE_RECEPCAO_SIMP, "CTeRecepcaoSimpV4"),
    ],
)
async def test_onb_142_svc_em_operacao_autoriza_e_fora_dela_nada_sai(
    modelo, codigo, servico, metodo, cliente, tenant_pronto, sefaz, sessao_db, transporte_falso
) -> None:
    status = f"{URL_SVSP}CTeStatusServicoV4"
    sessao_db.add(_linha_ws(codigo, "SP", servico, URL_SVSP + metodo, "SVSP"))
    sessao_db.add(_linha_ws(codigo, "SP", ServicoSefaz.CTE_STATUS, status, "SVSP"))
    await sessao_db.commit()
    urls: list[str] = []
    situacao = "114"

    async def roteado(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        urls.append(url)
        if url == status:
            return ret_status(situacao)
        return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = roteado
    corpo = com(novo(modelo), "documento.ide.tpEmis", "8")
    fora = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert fora.status_code >= 400, fora.text
    assert urls == [status] and sefaz.envios["documento"] == 0

    situacao = "113"
    urls.clear()
    outro = {**corpo, "referencia": referencia()}
    doc = await _emitido(cliente, tenant_pronto, modelo, outro)
    assert urls == [status, URL_SVSP + metodo] and doc["chave"][34] == "8"
    assert doc["contingencia"]["modalidade"] == "svc"
    inf = await _xml(cliente, tenant_pronto, modelo, outro["referencia"])
    assert inf.findtext("{*}ide/{*}tpEmis") == "8"


# ------------------------------------------------------------------ idempotência (ONB-141, 174)


@pytest.mark.parametrize("modelo", MODELOS)
@pytest.mark.parametrize("vivo", ["processando", "situacao_incerta", "em_contingencia"])
async def test_onb_141_174_tentativa_viva_nao_e_substituida(
    vivo, modelo, cliente, tenant_pronto, sefaz
) -> None:
    extra: dict[str, Any] = {}
    if vivo == "situacao_incerta":
        sefaz.cai = True
    elif vivo == "processando":
        sefaz.cstat = "103"
    else:
        extra["tipo_emissao"] = "2"
        if modelo != "mdfe":
            extra["contingencia"] = {
                "dh_cont": "2026-11-26T11:00:00-03:00",
                "justificativa": "Sem conexao com a internet",
            }
    primeiro = pedido(modelo, **extra)
    await emitir(cliente, tenant_pronto, modelo, primeiro)
    rota = f"/v2/{modelo}/documentos/{primeiro['referencia']}"
    assert (await ler(cliente, tenant_pronto, rota)).json()["estado"] == vivo
    sefaz.cai, sefaz.cstat = False, "100"
    enviados = sefaz.envios["documento"]
    recusada = await emitir(
        cliente,
        tenant_pronto,
        modelo,
        pedido(modelo, substitui_referencia=primeiro["referencia"]),
    )
    assert recusada.status_code == 409, recusada.text
    assert recusada.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
    assert sefaz.envios["documento"] == enviados and await contar(DocumentoV2) == 1


async def test_onb_174_evento_do_mdfe_com_outro_corpo_na_mesma_idempotencia_e_conflito(
    cliente, tenant_pronto, sefaz
) -> None:
    doc = await _emitido(cliente, tenant_pronto, "mdfe", novo("mdfe"))
    dados = {"nome": "CONDUTOR UM", "cpf": "12345678909"}
    for nome, status in (("CONDUTOR UM", 201), ("CONDUTOR UM", 200), ("CONDUTOR DOIS", 409)):
        resposta = await pedir(
            cliente,
            tenant_pronto,
            "mdfe",
            doc["referencia"],
            "inclusao_condutor",
            {**dados, "nome": nome},
        )
        assert resposta.status_code == status, resposta.text
    assert resposta.json()["codigo"] == "IDEMPOTENCIA_CONFLITO" and sefaz.envios["evento"] == 1
