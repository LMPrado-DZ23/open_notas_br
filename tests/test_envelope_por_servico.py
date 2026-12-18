"""Envelope e retorno por serviço, tirados do registro único (`app.core.servicos_soap`).

Para cada entrada do registro:

- `envelopar` passa pela mesma conferência do teste de rota contra o servidor mTLS (`tests/envelope_comum.py`):
  versão SOAP, ausência de Header, namespace do WSDL, elemento de dados, compactação;
- `desenvelopar` aceita o formato que a fonte descreve (elemento de retorno no namespace do serviço, ou a raiz
  fiscal direto no `Body`) e recusa, com erro estável (`RetornoForaDoServico`), elemento ou namespace de outro
  serviço — o `ClienteSefaz` o converte em `ErroTransporte`, nunca em sucesso.

A conferência do registro contra as fontes (WSDL, ACBr, XSD) é `tests/test_servicos_soap.py`.
"""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

import pytest
from app.core import servicos_soap
from app.core.servicos_soap import NS_NFE, SERVICOS, ServicoSoap
from app.nfe.soap import ErroSOAP, RetornoForaDoServico, desenvelopar, envelopar
from app.nfe.transporte import ClienteSefaz, ErroTransporte
from lxml import etree

from tests.envelope_comum import _NS_FISCAIS, NS_SOAP11, NS_SOAP12, conferir_envelope

RAIZ = Path(__file__).resolve().parents[1]
IDS = [servico.nome for servico in SERVICOS]
_URL_BA = (
    "https://hnfe.sefaz.ba.gov.br/webservices/NFeConsultaProtocolo4/NFeConsultaProtocolo4.asmx"
)


def _ns_fiscal(servico: ServicoSoap) -> str:
    return etree.QName(servico.retorno_fiscal).namespace or ""


def test_namespaces_fiscais_da_conferencia_sao_os_dos_xsd_oficiais() -> None:
    """A lista de `envelope_comum` não vale por si: cada namespace é o `targetNamespace` de um XSD oficial, e são os dos
    serviços do registro, nem mais nem menos."""
    dos_xsd = {
        # Lido dos bytes: há XSD oficial que declara UTF-8 e não é.
        achado[1].decode()
        for arquivo in (RAIZ / "src/notasbr/schemas").rglob("*.xsd")
        if (achado := re.search(rb'targetNamespace="([^"]+)"', arquivo.read_bytes()))
    }
    assert dos_xsd >= _NS_FISCAIS
    assert {_ns_fiscal(servico) for servico in SERVICOS} == _NS_FISCAIS
    dce = etree.parse(RAIZ / "src/notasbr/schemas/dce-1.00/dce_v1.00.xsd").getroot()
    assert dce.get("targetNamespace") == servicos_soap.NS_DCE


def test_resposta_real_da_sefaz_go_desenvelopa_pelo_registro() -> None:
    evidencia = RAIZ / "tests/fixtures/evidencias/sefaz_go_status_homolog_2026-11-26.xml"
    assert "SEFAZ-GO" in servicos_soap.NFE_STATUS.fonte_retorno.referencia
    fiscal = desenvelopar(evidencia.read_bytes(), servicos_soap.NFE_STATUS)
    assert fiscal.tag == servicos_soap.NFE_STATUS.retorno_fiscal
    assert fiscal.findtext(f"{{{NS_NFE}}}cStat") == "107"


# ------------------------------------------------------------------------------------- envelope (unitário)
def _fiscal(servico: ServicoSoap) -> bytes:
    ns = _ns_fiscal(servico)
    return f'<pedido xmlns="{ns}" versao="9.99"><tpAmb>2</tpAmb></pedido>'.encode()


@pytest.mark.parametrize("servico", SERVICOS, ids=IDS)
def test_envelopar_segue_o_registro(servico: ServicoSoap) -> None:
    envelope = envelopar(_fiscal(servico), servico)
    enviado = conferir_envelope(envelope, servico)
    assert enviado.tag == f"{{{_ns_fiscal(servico)}}}pedido"
    assert enviado.get("versao") == "9.99"
    # Forma dos exemplos dos MOC: o namespace do WSDL é o padrão do elemento de dados, sem prefixo.
    externo = servico.elemento_operacao or servico.elemento_dados
    assert f'<{externo} xmlns="{servico.ns_servico}">'.encode() in envelope
    if not servico.compactado:
        assert f'<pedido xmlns="{_ns_fiscal(servico)}"'.encode() in envelope
        assert b"<nfe:" not in envelope and b"<ns0:" not in envelope


def test_envelopar_em_soap_11_usa_o_envelope_11() -> None:
    servico = replace(servicos_soap.NFE_STATUS, soap_versao="1.1")
    envelope = envelopar(_fiscal(servico), servico)
    assert NS_SOAP11.encode() in envelope and NS_SOAP12.encode() not in envelope
    conferir_envelope(envelope, servico)


def test_envelopar_recusa_xml_fiscal_invalido() -> None:
    with pytest.raises(ErroSOAP, match="XML fiscal inválido"):
        envelopar(b"<nao-fecha>", servicos_soap.NFE_STATUS)


# ------------------------------------------------------------------------------------ retorno (unitário)
def _resposta(
    servico: ServicoSoap,
    caminho: tuple[str, ...],
    *,
    ns_envelope: str | None = None,
    raiz: str | None = None,
    soap: str = NS_SOAP12,
) -> bytes:
    """Resposta sintética no formato que a fonte descreve: Body > caminho de retorno > raiz fiscal."""
    nome = etree.QName(raiz or servico.retorno_fiscal)
    conteudo = f'<{nome.localname} xmlns="{nome.namespace}" versao="4.00"><cStat>999</cStat></{nome.localname}>'
    ns = ns_envelope or servico.ns_servico
    for elemento in reversed(caminho):
        conteudo = f'<{elemento} xmlns="{ns}">{conteudo}</{elemento}>'
    return f'<s:Envelope xmlns:s="{soap}"><s:Body>{conteudo}</s:Body></s:Envelope>'.encode()


_FORMATOS = [
    pytest.param(servico, caminho, id=f"{servico.nome}-{'/'.join(caminho) or 'direto'}")
    for servico in SERVICOS
    for caminho in ((), *servico.retornos_envelope)
]


@pytest.mark.parametrize(("servico", "caminho"), _FORMATOS)
def test_desenvelopar_aceita_o_formato_da_fonte(
    servico: ServicoSoap, caminho: tuple[str, ...]
) -> None:
    fiscal = desenvelopar(_resposta(servico, caminho), servico)
    assert fiscal.tag == servico.retorno_fiscal
    assert fiscal.findtext(f"{{{_ns_fiscal(servico)}}}cStat") == "999"


@pytest.mark.parametrize("servico", SERVICOS, ids=IDS)
def test_elemento_de_retorno_em_outro_namespace_e_erro(servico: ServicoSoap) -> None:
    resposta = _resposta(servico, servico.retornos_envelope[0], ns_envelope=_ns_fiscal(servico))
    with pytest.raises(RetornoForaDoServico, match=re.escape(servico.nome)):
        desenvelopar(resposta, servico)


@pytest.mark.parametrize("servico", SERVICOS, ids=IDS)
def test_raiz_fiscal_de_outro_servico_e_erro(servico: ServicoSoap) -> None:
    outro = next(s for s in SERVICOS if s.retorno_fiscal != servico.retorno_fiscal)
    for caminho in ((), servico.retornos_envelope[0]):
        with pytest.raises(RetornoForaDoServico):
            desenvelopar(_resposta(servico, caminho, raiz=outro.retorno_fiscal), servico)


def test_elemento_de_retorno_desconhecido_no_namespace_certo_e_erro() -> None:
    servico = servicos_soap.NFE_AUTORIZACAO
    with pytest.raises(RetornoForaDoServico):
        desenvelopar(_resposta(servico, ("nfeAutorizacaoLoteResult",)), servico)


def test_elemento_de_retorno_vazio_e_erro() -> None:
    servico = servicos_soap.NFE_DISTRIBUICAO_DFE
    ns = servico.ns_servico
    vazio = (
        f'<s:Envelope xmlns:s="{NS_SOAP12}"><s:Body>'
        f'<nfeDistDFeInteresseResponse xmlns="{ns}"/></s:Body></s:Envelope>'
    ).encode()
    with pytest.raises(RetornoForaDoServico):
        desenvelopar(vazio, servico)
    so_o_primeiro = (
        f'<s:Envelope xmlns:s="{NS_SOAP12}"><s:Body><nfeDistDFeInteresseResponse xmlns="{ns}">'
        "<nfeDistDFeInteresseResult/></nfeDistDFeInteresseResponse></s:Body></s:Envelope>"
    ).encode()
    with pytest.raises(RetornoForaDoServico):
        desenvelopar(so_o_primeiro, servico)


def test_retorno_em_soap_11_e_lido() -> None:
    servico = servicos_soap.NFE_STATUS
    resposta = _resposta(servico, ("nfeResultMsg",), soap=NS_SOAP11)
    assert desenvelopar(resposta, servico).tag == servico.retorno_fiscal


def test_body_sem_elemento_e_erro_de_soap_nao_de_formato() -> None:
    for resposta in (
        f'<s:Envelope xmlns:s="{NS_SOAP12}"><s:Body><!-- nada --></s:Body></s:Envelope>'.encode(),
        b"<html><body>gateway</body></html>",
    ):
        with pytest.raises(ErroSOAP, match="sem Body") as erro:
            desenvelopar(resposta, servicos_soap.NFE_STATUS)
        assert not isinstance(erro.value, RetornoForaDoServico)


async def test_cliente_sefaz_converte_retorno_fora_do_servico_em_erro_de_transporte() -> None:
    """Nunca sucesso: para o cliente é resposta inesperada, com mensagem estável que nomeia o serviço."""
    servico = servicos_soap.NFE_STATUS
    errada = _resposta(
        servico, ("nfeResultMsg",), ns_envelope=servicos_soap.NFE_AUTORIZACAO.ns_servico
    )

    class Duble:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            return errada

    with pytest.raises(
        ErroTransporte, match=re.escape("retorno fora do formato do serviço nfe.status")
    ):
        await ClienteSefaz(Duble()).chamar(
            url="https://exemplo.invalido/ws", xml_fiscal=_fiscal(servico), servico=servico
        )


async def test_cliente_sefaz_aplica_a_variacao_do_autorizador_na_action() -> None:
    """A Bahia recebe a action da sua seção do ACBr; o envelope continua o do registro."""
    servico = servicos_soap.NFE_CONSULTA_PROTOCOLO
    vistos: list[tuple[str, str]] = []

    class Duble:
        def __init__(self, acao: str = "") -> None:
            self._acao = acao

        def para_servico(self, *, soap_action: str, soap_versao: str) -> Duble:
            return Duble(soap_action)

        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            conferir_envelope(corpo, servico)
            vistos.append((url, self._acao))
            return _resposta(servico, ("nfeResultMsg",))

    cliente = ClienteSefaz(Duble())
    for url in (_URL_BA, "https://nfe.sefaz.go.gov.br/nfe/services/NFeConsultaProtocolo4"):
        await cliente.chamar(url=url, xml_fiscal=_fiscal(servico), servico=servico)
    assert vistos == [
        (_URL_BA, servico.para_url(_URL_BA).acao),
        ("https://nfe.sefaz.go.gov.br/nfe/services/NFeConsultaProtocolo4", servico.acao),
    ]
    assert vistos[0][1] != vistos[1][1]
