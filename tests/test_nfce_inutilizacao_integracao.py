"""Inutilização de NFC-e (modelo 65) pela rota real: prova de integração.

`POST /v1/nfe/inutilizacao` com `modelo=65`, PostgreSQL real e transporte falso (respostas validadas no XSD
oficial antes de usar). O que se prova:

- o `inutNFe` que sai vai ao endpoint `NFeInutilizacao` do **modelo 65**, valida no `inutNFe_v4.00.xsd`, leva
  `mod=65`, o CNPJ do certificado e a assinatura conferida contra o A1 de teste do tenant (sem signxml);
- `102` grava protocolo e o retorno oficial, relidos depois de descartar o pool;
- a numeração é por modelo: a mesma faixa no 55 e no 65 são duas inutilizações; repetir a do 65 é `422` sem
  transmitir; outro tenant não bloqueia nem enxerga a faixa deste;
- **retorno que não é desta faixa** (outro modelo, outra série, outros números) não vira prova de inutilização:
  nada é gravado e a mesma faixa pode ser pedida de novo. Antes desta prova, um `102` de outra faixa era
  gravado como a inutilização pedida.

Sem SEFAZ real: transporte falso.
"""

from __future__ import annotations

from copy import deepcopy

import pytest
from app.db.models.invoice import NfeInutilizacao
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import dispose_engine, obter_sessionmaker
from lxml import etree
from sqlalchemy import select

from tests.nfe_comum import NS, tenant_com_escopo
from tests.test_fase2_certificado import CNPJ, SENHA, gerar_pfx
from tests.verificacao_xmldsig import (
    AssinaturaInvalida,
    adulterar_um_byte,
    certificado_der,
    erros_xsd,
    verificar_assinatura,
)

URL_65 = "https://homologacao.sefaz.invalida/nfce/NFeInutilizacao4"
URL_55 = "https://homologacao.sefaz.invalida/nfe/NFeInutilizacao4"
JUSTIFICATIVA = "Falha de energia durante a emissao"


def _corpo(modelo: str = "65", **extra: object) -> dict:
    return {
        "uf": "GO",
        "ano": "26",
        "modelo": modelo,
        "serie": 1,
        "numero_inicial": 10,
        "numero_final": 12,
        "justificativa": JUSTIFICATIVA,
    } | extra


def ret_inut(
    *,
    modelo: str = "65",
    serie: str = "1",
    inicial: str = "10",
    final: str = "12",
    cstat: str = "102",
    protocolo: str = "152260000000654",
    ano: str = "26",
    cnpj: str = CNPJ,
    fora_do_xsd: bool = False,
) -> bytes:
    """`retInutNFe` sintético, validado no XSD oficial antes de sair do dublê.

    `fora_do_xsd` deixa passar o retorno inválido de propósito: o motor não valida o `retInutNFe` no XSD,
    então campo vazio ou não numérico chega à conferência da faixa.
    """
    interno = (
        f'<retInutNFe xmlns="{NS}" versao="4.00"><infInut><tpAmb>2</tpAmb><verAplic>GO-NFCE</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Inutilizacao de numero homologado</xMotivo><cUF>52</cUF>"
        f"<ano>{ano}</ano><CNPJ>{cnpj}</CNPJ><mod>{modelo}</mod><serie>{serie}</serie>"
        f"<nNFIni>{inicial}</nNFIni><nNFFin>{final}</nNFFin>"
        f"<dhRecbto>2026-12-12T12:00:00-03:00</dhRecbto><nProt>{protocolo}</nProt></infInut>"
        "</retInutNFe>"
    ).encode()
    assert (erros_xsd(interno, "nfe-4.00/retInutNFe_v4.00.xsd") == []) is not fora_do_xsd
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        + interno
        + b"</soap:Body></soap:Envelope>"
    )


class _Autorizador:
    def __init__(self, *respostas: bytes) -> None:
        self.respostas = list(respostas)
        self.pedidos: list[tuple[str, bytes]] = []

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.pedidos.append((url, corpo))
        return self.respostas.pop(0)


async def _emissor(cliente) -> dict:
    dados = await tenant_com_escopo(cliente)
    pfx = gerar_pfx()
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", pfx, "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=dados["cabecalho"],
    )
    assert enviado.status_code in (200, 201), enviado.text
    return {**dados, "cert_der": certificado_der(pfx, SENHA.decode())}


@pytest.fixture
async def emissor(cliente, sessao_db, transporte_falso) -> dict:
    for modelo, url in (("65", URL_65), ("55", URL_55)):
        sessao_db.add(
            WebserviceSefaz(
                uf="GO",
                modelo=modelo,
                ambiente="2",
                servico=ServicoSefaz.NFE_INUTILIZACAO,
                url=url,
                versao_soap="1.2",
                versao_layout="4.00",
                fonte_url="https://www.nfe.fazenda.gov.br/portal/",
            )
        )
    await sessao_db.commit()
    return await _emissor(cliente)


async def _registros() -> list[NfeInutilizacao]:
    async with obter_sessionmaker()() as sessao:
        resultado = await sessao.execute(
            select(NfeInutilizacao).order_by(NfeInutilizacao.modelo, NfeInutilizacao.created_at)
        )
        return list(resultado.scalars())


async def test_102_sai_no_xsd_assinado_pelo_tenant_e_fica_gravado(
    cliente, emissor, transporte_falso
) -> None:
    autorizador = _Autorizador(ret_inut())
    transporte_falso["impl"] = autorizador

    resposta = await cliente.post(
        "/v1/nfe/inutilizacao", json=_corpo(), headers=emissor["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    assert (resposta.json()["cstat"], resposta.json()["protocolo"]) == ("102", "152260000000654")
    ((url, enviado),) = autorizador.pedidos
    assert url == URL_65, "a NFC-e inutiliza no endpoint do modelo 65"
    inut = etree.fromstring(enviado).find(f".//{{{NS}}}inutNFe")
    assert inut is not None
    # Documento próprio, sem as declarações do envelope SOAP, que não fazem parte do que foi assinado.
    xml = etree.tostring(deepcopy(inut))
    assert erros_xsd(xml, "nfe-4.00/inutNFe_v4.00.xsd") == []
    assert inut.findtext(f".//{{{NS}}}mod") == "65"
    assert inut.findtext(f".//{{{NS}}}CNPJ") == CNPJ, "o CNPJ sai do certificado"
    assert inut.findtext(f".//{{{NS}}}xJust") == JUSTIFICATIVA
    alvo = verificar_assinatura(xml, emissor["cert_der"])
    assert etree.QName(alvo).localname == "infInut"
    with pytest.raises(AssinaturaInvalida, match="DigestValue"):
        verificar_assinatura(adulterar_um_byte(xml, b"<xJust>"), emissor["cert_der"])
    with pytest.raises(AssinaturaInvalida):
        verificar_assinatura(xml, certificado_der(gerar_pfx(), SENHA.decode()))

    await dispose_engine()
    (registro,) = await _registros()
    assert (registro.modelo, registro.serie, registro.numero_inicial, registro.numero_final) == (
        "65",
        "1",
        "10",
        "12",
    )
    assert (registro.cstat, registro.protocolo) == ("102", "152260000000654")
    assert registro.proc_inutilizacao is not None
    assert erros_xsd(registro.proc_inutilizacao.encode(), "nfe-4.00/retInutNFe_v4.00.xsd") == []
    assert registro.xml_pedido is not None and "<mod>65</mod>" in registro.xml_pedido


async def test_numeracao_por_modelo_e_por_tenant(cliente, emissor, transporte_falso) -> None:
    autorizador = _Autorizador(
        ret_inut(), ret_inut(modelo="55", protocolo="152260000000655"), ret_inut()
    )
    transporte_falso["impl"] = autorizador
    cab = emissor["cabecalho"]

    assert (
        await cliente.post("/v1/nfe/inutilizacao", json=_corpo(), headers=cab)
    ).status_code == 200
    mesma_no_55 = await cliente.post("/v1/nfe/inutilizacao", json=_corpo("55"), headers=cab)
    assert mesma_no_55.status_code == 200, "a faixa do 55 é outra numeração"
    repetida = await cliente.post("/v1/nfe/inutilizacao", json=_corpo(), headers=cab)
    assert repetida.status_code == 422 and "já inutilizada" in repetida.json()["detail"]
    assert [url for url, _ in autorizador.pedidos] == [URL_65, URL_55]

    outro = await _emissor(cliente)
    do_outro = await cliente.post("/v1/nfe/inutilizacao", json=_corpo(), headers=outro["cabecalho"])
    assert do_outro.status_code == 200, "a faixa de um tenant não bloqueia o outro"
    registros = await _registros()
    assert sorted((r.modelo, str(r.tenant_id)) for r in registros) == sorted(
        [
            ("55", emissor["tenant"]["id"]),
            ("65", emissor["tenant"]["id"]),
            ("65", outro["tenant"]["id"]),
        ]
    )


@pytest.mark.parametrize(
    "divergente",
    [{"modelo": "55"}, {"serie": "2"}, {"inicial": "11"}, {"final": "13"}],
    ids=["outro-modelo", "outra-serie", "outro-inicio", "outro-fim"],
)
async def test_102_de_outra_faixa_nao_e_prova(
    cliente, emissor, transporte_falso, divergente
) -> None:
    autorizador = _Autorizador(ret_inut(**divergente), ret_inut())
    transporte_falso["impl"] = autorizador
    cab = emissor["cabecalho"]

    recusada = await cliente.post("/v1/nfe/inutilizacao", json=_corpo(), headers=cab)

    assert recusada.status_code == 504, recusada.text
    assert recusada.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    assert recusada.json()["retryable"] is True
    (reservada,) = await _registros()
    assert (reservada.cstat, reservada.protocolo) == (None, None), (
        "a faixa segue reservada, sem prova"
    )

    de_novo = await cliente.post("/v1/nfe/inutilizacao", json=_corpo(), headers=cab)
    assert de_novo.status_code == 200, de_novo.text
    (registro,) = await _registros()
    assert (registro.modelo, registro.numero_inicial, registro.numero_final) == ("65", "10", "12")


@pytest.mark.parametrize(
    "malformado",
    [{"inicial": ""}, {"final": "doze"}, {"serie": " "}],
    ids=["numero-inicial-vazio", "numero-final-nao-numerico", "serie-em-branco"],
)
async def test_campo_numerico_invalido_no_retorno_nao_e_500_nem_prova(
    cliente, emissor, transporte_falso, malformado
) -> None:
    """Depois da transmissão, retorno com faixa ilegível é recusado como resposta, não estoura em 500."""
    transporte_falso["impl"] = _Autorizador(ret_inut(**malformado, fora_do_xsd=True), ret_inut())
    cab = emissor["cabecalho"]

    recusada = await cliente.post("/v1/nfe/inutilizacao", json=_corpo(), headers=cab)

    assert recusada.status_code == 504, recusada.text
    assert recusada.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    (reservada,) = await _registros()
    assert (reservada.cstat, reservada.protocolo) == (None, None), (
        "a faixa segue reservada, sem prova"
    )
    assert (
        await cliente.post("/v1/nfe/inutilizacao", json=_corpo(), headers=cab)
    ).status_code == 200
