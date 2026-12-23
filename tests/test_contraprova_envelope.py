"""Contraprova da revisão independente do lote do envelope SOAP (DeepSeek, 2026-12-11): um teste por achado.

Cada teste reproduz a afirmação do revisor. Se falhasse no código, era defeito e foi corrigido (vermelho → verde);
se passa, fica como prova de que o achado não procede. O relatório da rodada liga achado → teste → correção.
"""

from __future__ import annotations

import base64
import configparser
import gzip
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from app.core import recepcao_compactada, servicos_soap
from app.core.ambiente import tp_amb
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.nfe.soap import NS_SOAP11, NS_SOAP12, desenvelopar, envelopar
from app.nfe.transporte import ClienteSefaz
from lxml import etree

RAIZ = Path(__file__).resolve().parents[1]
NS_NFE = "http://www.portalfiscal.inf.br/nfe"
NS_MDFE = "http://www.portalfiscal.inf.br/mdfe"
CHAVE_NFE = "5" * 44
CHAVE_NFCE = "5" * 20 + "65" + "5" * 22
_ENV = f'<?xml version="1.0" encoding="utf-8"?><soap:Envelope xmlns:soap="{NS_SOAP12}"><soap:Body>'
_FIM = "</soap:Body></soap:Envelope>"


def _soap(interno: str) -> bytes:
    return (_ENV + interno + _FIM).encode()


#: Respostas hostis ou fora do leiaute que um autorizador (ou um intermediário) pode devolver.
HOSTIS = {
    "doctype": (
        '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x "107">]>'
        f'<soap:Envelope xmlns:soap="{NS_SOAP12}"><soap:Body><r>&x;</r></soap:Body></soap:Envelope>'
    ).encode(),
    "mal_formada": b"<soap:Envelope",
    "html_de_gateway": b"<html><body>502 Bad Gateway</body></html>",
    "body_vazio": _soap(""),
    "raiz_de_outro_servico": _soap(
        f'<retConsStatServ xmlns="{NS_NFE}" versao="4.00"><cStat>107</cStat></retConsStatServ>'
    ),
    "elemento_de_retorno_em_outro_namespace": _soap(
        f'<nfeResultMsg xmlns="{NS_NFE}"><retConsSitNFe xmlns="{NS_NFE}" versao="4.00"><cStat>100</cStat>'
        "</retConsSitNFe></nfeResultMsg>"
    ),
    "raiz_certa_sem_nada": _soap(f'<retConsSitNFe xmlns="{NS_NFE}" versao="4.00"/>'),
    "raiz_certa_de_outra_chave": _soap(
        f'<retConsSitNFe xmlns="{NS_NFE}" versao="4.00"><tpAmb>2</tpAmb><cStat>100</cStat>'
        f"<xMotivo>x</xMotivo><cUF>52</cUF><chNFe>{'6' * 44}</chNFe></retConsSitNFe>"
    ),
}


# ------------------------------------------------------------------------------ (1) nunca 500 na consulta
@pytest.fixture(autouse=True)
def _circuito_limpo():
    """Cada caso começa com o circuito fechado: falhas de um caso não abrem o circuito do seguinte."""
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


async def _endpoints(sessao_db, servico: ServicoSefaz, modelo: str = "55") -> None:
    sessao_db.add(
        WebserviceSefaz(
            modelo=modelo,
            uf="GO",
            ambiente="2",
            servico=servico,
            url="https://homologacao.sefaz.invalida/nfe/ws",
            versao_soap="1.2",
            versao_layout="4.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/",
        )
    )
    await sessao_db.commit()


@pytest.mark.parametrize("caso", sorted(HOSTIS))
@pytest.mark.parametrize(
    ("rota", "modelo", "servico", "metodo"),
    [
        (f"/v1/nfe/{CHAVE_NFE}/situacao?uf=GO", "55", ServicoSefaz.NFE_CONSULTA_PROTOCOLO, "get"),
        (f"/v1/nfce/{CHAVE_NFCE}/situacao?uf=GO", "65", ServicoSefaz.NFE_CONSULTA_PROTOCOLO, "get"),
        ("/v1/nfe/status?uf=GO", "55", None, "get"),
        ("/v1/nfe/recibos/123456789012345?uf=GO", "55", ServicoSefaz.NFE_RET_AUTORIZACAO, "post"),
    ],
    ids=["nfe_situacao", "nfce_situacao", "nfe_status", "nfe_recibo"],
)
async def test_resposta_hostil_nunca_e_500_nas_consultas(
    caso, rota, modelo, servico, metodo, cliente, sessao_db, tenant_pronto, transporte_falso
) -> None:
    """Achado (1): a consulta de NF-e/NFC-e perdeu o `except ErroValidacaoNFe`. Toda resposta hostil ou fora do
    leiaute continua erro catalogado do autorizador (504), nunca 500."""
    if servico is not None:
        await _endpoints(sessao_db, servico, modelo)
    transporte_falso["resposta"] = HOSTIS[caso]

    resposta = await getattr(cliente, metodo)(rota, headers=tenant_pronto["cabecalho"])

    assert resposta.status_code != 500, resposta.text
    if caso == "raiz_certa_de_outra_chave" and "situacao" in rota:
        # Resposta legível de outra chave: recusa própria da consulta, também catalogada.
        assert resposta.status_code >= 400, resposta.text
    elif caso == "raiz_certa_sem_nada" and "situacao" in rota:
        assert resposta.status_code >= 400, resposta.text
    elif caso == "raiz_de_outro_servico" and rota.startswith("/v1/nfe/status"):
        assert resposta.status_code == 200, resposta.text  # é a raiz do status: resposta legítima
    else:
        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"


# ----------------------------------------------------------------------- (2) https na recepção compactada
@pytest.mark.parametrize(
    "servico",
    [
        servicos_soap.CTE_RECEPCAO_SINC,
        servicos_soap.CTE_RECEPCAO_OS,
        servicos_soap.MDFE_RECEPCAO_SINC,
    ],
    ids=lambda s: s.nome,
)
@pytest.mark.parametrize(
    "url",
    ["http://autorizador.invalido/ws", "ftp://autorizador.invalido/ws", "autorizador.invalido/ws"],
)
async def test_recepcao_compactada_recusa_url_que_nao_e_https_antes_de_enviar(servico, url) -> None:
    """Achado (2): a checagem saiu de `recepcao_compactada` porque o `ClienteSefaz.chamar` (único caminho de envio)
    a faz antes de tudo — para CT-e, CT-e OS e MDF-e, como para os demais serviços."""
    enviados: list[bytes] = []

    class Transporte:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            enviados.append(corpo)
            return b""

    with pytest.raises(ValueError, match="https"):
        await recepcao_compactada.enviar(
            Transporte(),
            url=url,
            xml_assinado=b"<CTe><Signature/></CTe>",
            servico=servico,
            rotulo="doc",
        )
    assert enviados == []


@pytest.mark.parametrize("servico", servicos_soap.SERVICOS, ids=lambda s: s.nome)
async def test_todo_servico_recusa_http_antes_de_enviar(servico) -> None:
    class Transporte:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise AssertionError("nada pode sair")

    with pytest.raises(ValueError, match="https"):
        await ClienteSefaz(Transporte()).chamar(
            url="http://autorizador.invalido/ws", xml_fiscal=b"<x/>", servico=servico
        )


# ------------------------------------------------------------------------------- (3) tp_amb nunca em silêncio
@pytest.mark.parametrize(
    "valor", ["1", "2", "PRODUCAO", "Producao", " producao", "simulacao", "", "0", "3"]
)
def test_tp_amb_recusa_valor_fora_do_dominio(valor: str) -> None:
    """Achado (3): `tp_amb` recebe nome de `AmbienteFiscal` (enum ou str) e o converte; fora do domínio é
    `ValueError`, nunca homologação por omissão (a omissão em "2" foi exatamente o defeito do evento)."""
    with pytest.raises(ValueError):
        tp_amb(valor)


@pytest.mark.parametrize("valor", ["1", "producao_x"])
def test_reconciliacao_nao_converte_ambiente_invalido_em_homologacao(valor: str) -> None:
    from app.nfe.reconciliacao import _tp_ambiente_documento

    with pytest.raises(ValueError):
        _tp_ambiente_documento(SimpleNamespace(ambiente=valor))  # type: ignore[arg-type]


def test_reconciliacao_converte_o_nome_persistido() -> None:
    from app.nfe.reconciliacao import _tp_ambiente_documento

    assert _tp_ambiente_documento(SimpleNamespace(ambiente="producao")) == "1"  # type: ignore[arg-type]
    assert _tp_ambiente_documento(SimpleNamespace(ambiente="homologacao")) == "2"  # type: ignore[arg-type]


# ------------------------------------------------------------- (4) manifestação: classificação do erro
async def test_manifestacao_com_retorno_fora_do_servico_e_retentavel_e_nao_grava(
    cliente, app_teste, sessao_db, tenant_pronto, endpoint_an_manifestacao
) -> None:
    """Achado (4): antes, raiz errada → `ErroValidacaoNFe` → `ErroTransporte` (retentável, 504, nada gravado).
    Agora o `desenvelopar` barra a raiz errada antes e o `ClienteSefaz` a converte no mesmo `ErroTransporte`: a
    rota responde igual. Raiz certa não levanta `ErroValidacaoNFe` no intérprete (o `_raiz` só confere a tag)."""
    from app.api.v1 import nfe_manifestacao
    from app.db.models.invoice import NfeManifestacao
    from sqlalchemy import select

    class Duble:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            return _soap(
                f'<retConsSitNFe xmlns="{NS_NFE}" versao="4.00"><cStat>135</cStat></retConsSitNFe>'
            )

    app_teste.dependency_overrides[nfe_manifestacao.obter_transporte] = lambda: Duble()
    try:
        resposta = await cliente.post(
            "/v1/nfe/52261211222333000181550010000000011000000019/manifestar",
            json={"tipo": "210210"},
            headers=tenant_pronto["cabecalho"],
        )
    finally:
        app_teste.dependency_overrides.pop(nfe_manifestacao.obter_transporte, None)
    assert resposta.status_code == 504, resposta.text
    assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    assert resposta.json()["retryable"] is True
    # A intenção fica pendente (a resposta não diz se o evento chegou), sem desfecho.
    [intencao] = (await sessao_db.scalars(select(NfeManifestacao))).all()
    assert (intencao.cstat, intencao.proc_evento) == (None, None)


def test_interpretar_retorno_da_manifestacao_nao_levanta_com_raiz_certa() -> None:
    from app.nfe.manifestacao import interpretar_retorno

    vazio = etree.fromstring(f'<retEnvEvento xmlns="{NS_NFE}" versao="1.00"/>'.encode())
    resultado = interpretar_retorno(vazio)
    assert resultado.cstat_lote == "" and resultado.eventos == ()


# ----------------------------------------------------------------------------- (5) variação da Bahia
def _ini() -> configparser.ConfigParser:
    ini = configparser.ConfigParser(interpolation=None, strict=False)
    ini.optionxform = str  # type: ignore[assignment,method-assign]
    ini.read_string(
        (RAIZ / "data/fontes/ACBrNFeServicos.ini").read_text(encoding="utf-8", errors="replace")
    )
    return ini


def test_bahia_a_fonte_da_uma_action_por_servico_e_nenhum_namespace_proprio() -> None:
    """Achado (5): `[SOAP_V4_BA]` não é constante única — é uma seção com uma action por serviço. As duas actions da
    variação são duas chaves distintas dela; as seções da BA não têm chave de WSDL e não há `[WSDL_V4_BA]`, então o
    namespace do corpo é o de `[WSDL_V4]`; as URLs 4.00 da BA usam os mesmos nomes de serviço do padrão."""
    ini = _ini()
    bahia = ini["SOAP_V4_BA"]
    assert (
        bahia["NFeConsultaProtocolo_4.00"]
        == servicos_soap.NFE_CONSULTA_PROTOCOLO.para_url("https://nfe.sefaz.ba.gov.br/x").acao
    )
    assert (
        bahia["RecepcaoEvento_4.00"]
        == servicos_soap.NFE_RECEPCAO_EVENTO.para_url("https://nfe.sefaz.ba.gov.br/x").acao
    )
    assert "WSDL_V4_BA" not in ini.sections()
    for secao in ("NFe_BA_P", "NFe_BA_H"):
        assert {chave for chave in ini[secao] if not chave[-1].isdigit()} - {"SoapAction"} <= {
            "URL-QRCode",
            "URL-ConsultaNFe",
        }, "nenhuma chave de WSDL na seção da BA"
        assert "/NFeConsultaProtocolo4/" in ini[secao]["NfeConsultaProtocolo_4.00"]
        assert "/NFeRecepcaoEvento4/" in ini[secao]["RecepcaoEvento_4.00"]
    for servico in (servicos_soap.NFE_CONSULTA_PROTOCOLO, servicos_soap.NFE_RECEPCAO_EVENTO):
        bahia_servico = servico.para_url("https://hnfe.sefaz.ba.gov.br/x")
        assert (
            bahia_servico.ns_servico
            == ini["WSDL_V4"][
                "NFeConsultaProtocolo_4.00"
                if servico is servicos_soap.NFE_CONSULTA_PROTOCOLO
                else "RecepcaoEvento_4.00"
            ]
        )
        assert bahia_servico.fonte_servico.procedencia is servicos_soap.Procedencia.TERCEIRO
        assert bahia_servico.soap_versao == "1.2"


# ------------------------------------------------------------------------- (6) SOAP 1.1 medido no SVRS
_URL_SVRS = "https://nfe-homologacao.svrs.rs.gov.br/ws/NfeStatusServico/NfeStatusServico4.asmx"


def test_svrs_recebe_nfe_em_soap_11_como_foi_medido() -> None:
    """Achado (6), procede: o registro mandava SOAP 1.2 ao SVRS, que respondeu 215 a 1.2 e 107 a 1.1 (medido).
    Corrigido com a variação "SVRS" (hosts de NF-e/NFC-e do SVRS no ACBr)."""
    ini = _ini()
    hosts = {
        (urlsplit(url).hostname or "").lower()
        for secao in ("NFe_SVRS_P", "NFe_SVRS_H", "NFCe_SVRS_P", "NFCe_SVRS_H")
        for chave, url in ini[secao].items()
        if chave.endswith("_4.00") and not chave.startswith("NfeConsultaCadastro")
    }
    for servico in servicos_soap.SERVICOS:
        if (
            etree.QName(servico.retorno_fiscal).namespace != NS_NFE
            or servico is servicos_soap.NFE_DISTRIBUICAO_DFE
        ):
            continue
        (svrs,) = [v for v in servico.variacoes if v.autorizador == "SVRS"]
        assert svrs.hosts == hosts, servico.nome
        assert svrs.soap_versao == "1.1" and svrs.acao is None
        no_svrs = servico.para_url(f"https://{next(iter(hosts))}/ws")
        assert no_svrs.soap_versao == "1.1"
        assert no_svrs.acao == servico.acao
    status = servicos_soap.NFE_STATUS.para_url(_URL_SVRS)
    assert status.fonte_envelope.procedencia is servicos_soap.Procedencia.OFICIAL
    autorizacao = servicos_soap.NFE_AUTORIZACAO.para_url(_URL_SVRS)
    assert autorizacao.fonte_envelope.procedencia is servicos_soap.Procedencia.NAO_CONFIRMADO
    # GO continua 1.2 (medido: GO exige 1.2); CT-e e MDF-e do SVRS foram medidos em 1.2 e não têm a variação.
    assert (
        servicos_soap.NFE_STATUS.para_url(
            "https://homolog.sefaz.go.gov.br/nfe/services/x"
        ).soap_versao
        == "1.2"
    )
    for servico in (servicos_soap.CTE_STATUS, servicos_soap.MDFE_STATUS):
        assert servico.para_url("https://cte-homologacao.svrs.rs.gov.br/ws/x").soap_versao == "1.2"


def test_wsdl_do_status_declara_o_binding_11() -> None:
    wsdl = etree.parse(
        str(RAIZ / "tests/fixtures/wsdl/NfeStatusServico4_svrs_homolog.wsdl")
    ).getroot()
    assert wsdl.find(".//{http://schemas.xmlsoap.org/wsdl/soap/}binding") is not None


async def test_cliente_sefaz_manda_soap_11_com_soapaction_ao_svrs() -> None:
    from app.nfe.transporte import TransporteHTTP

    vistos: list[tuple[dict, bytes]] = []

    class Http:
        async def post(self, url: str, *, content: bytes, headers: dict) -> SimpleNamespace:
            vistos.append((headers, content))
            corpo = (
                f'<soap:Envelope xmlns:soap="{NS_SOAP11}"><soap:Body><nfeResultMsg '
                f'xmlns="{servicos_soap.NFE_STATUS.ns_servico}"><retConsStatServ xmlns="{NS_NFE}" versao="4.00">'
                "<cStat>107</cStat></retConsStatServ></nfeResultMsg></soap:Body></soap:Envelope>"
            ).encode()
            return SimpleNamespace(status_code=200, content=corpo)

    resposta = await ClienteSefaz(TransporteHTTP(cliente=Http())).chamar(
        url=_URL_SVRS,
        xml_fiscal=f'<consStatServ xmlns="{NS_NFE}"/>'.encode(),
        servico=servicos_soap.NFE_STATUS,
    )
    assert resposta.cstat == "107"
    ((cabecalhos, corpo),) = vistos
    assert cabecalhos["Content-Type"].startswith("text/xml")
    assert cabecalhos["SOAPAction"] == f'"{servicos_soap.NFE_STATUS.acao}"'
    assert etree.fromstring(corpo).tag == f"{{{NS_SOAP11}}}Envelope"


# --------------------------------------------------------------- (7) DF-e: envelope contra o exemplo da fonte
def _c14n(xml: bytes) -> bytes:
    return etree.tostring(etree.fromstring(xml), method="c14n")


def test_envelope_do_dfe_de_nfe_e_o_de_dois_niveis_da_fonte() -> None:
    """Achado (7): o envelope de dois níveis do DF-e de NF-e sai do registro (`elemento_operacao`), idêntico em
    forma canônica ao documentado por NFePHP e Zeus (`sources/manifest.yaml`)."""
    pedido = b'<distDFeInt xmlns="http://www.portalfiscal.inf.br/nfe" versao="1.01"><tpAmb>2</tpAmb></distDFeInt>'
    ns = "http://www.portalfiscal.inf.br/nfe/wsdl/NFeDistribuicaoDFe"
    esperado = (
        f'<soap12:Envelope xmlns:soap12="{NS_SOAP12}"><soap12:Body>'
        f'<nfeDistDFeInteresse xmlns="{ns}"><nfeDadosMsg>'
        '<distDFeInt xmlns="http://www.portalfiscal.inf.br/nfe" versao="1.01"><tpAmb>2</tpAmb></distDFeInt>'
        "</nfeDadosMsg></nfeDistDFeInteresse></soap12:Body></soap12:Envelope>"
    ).encode()
    assert _c14n(envelopar(pedido, servicos_soap.NFE_DISTRIBUICAO_DFE)) == _c14n(esperado)


def test_envelope_do_dfe_de_mdfe_e_o_do_exemplo_da_nt_sem_cabecalho() -> None:
    """NT MDF-e 2015.002 §2.1.2: `mdfeDadosMsg` no namespace do serviço direto no Body (sem `mdfeDistDFeInteresse`
    em volta); o `mdfeCabecMsg` do exemplo fica de fora porque o MOC 3.00b §3.4.1 o descontinuou."""
    pedido = f'<distDFeInt xmlns="{NS_MDFE}" versao="1.00"><tpAmb>2</tpAmb></distDFeInt>'.encode()
    ns = "http://www.portalfiscal.inf.br/mdfe/wsdl/MDFeDistribuicaoDFe"
    esperado = (
        f'<soap12:Envelope xmlns:soap12="{NS_SOAP12}"><soap12:Body>'
        f'<mdfeDadosMsg xmlns="{ns}"><distDFeInt xmlns="{NS_MDFE}" versao="1.00"><tpAmb>2</tpAmb></distDFeInt>'
        "</mdfeDadosMsg></soap12:Body></soap12:Envelope>"
    ).encode()
    assert _c14n(envelopar(pedido, servicos_soap.MDFE_DISTRIBUICAO_DFE)) == _c14n(esperado)


@pytest.mark.parametrize(
    "wrapper", ["mdfeDistribuicaoDFeResult", "mdfeDistDFeInteresseResult", "mdfeResultMsg"]
)
def test_retorno_do_dfe_de_mdfe_aceita_so_os_nomes_declarados_e_so_no_namespace_do_servico(
    wrapper,
) -> None:
    """Achado (7, MDF-e): os três nomes aceitos não são "silêncio": fora deles, ou no namespace do exemplo da NT
    (`.../MdfeRecepcao`), é erro explícito."""
    from app.nfe.soap import RetornoForaDoServico

    servico = servicos_soap.MDFE_DISTRIBUICAO_DFE
    fiscal = f'<retDistDFeInt xmlns="{NS_MDFE}" versao="1.00"><cStat>137</cStat></retDistDFeInt>'
    ok = _soap(f'<{wrapper} xmlns="{servico.ns_servico}">{fiscal}</{wrapper}>')
    assert desenvelopar(ok, servico).tag == servico.retorno_fiscal
    for errado in (
        _soap(
            f'<{wrapper} xmlns="http://www.portalfiscal.inf.br/mdfe/wsdl/MdfeRecepcao">{fiscal}</{wrapper}>'
        ),
        _soap(f'<mdfeOutroResult xmlns="{servico.ns_servico}">{fiscal}</mdfeOutroResult>'),
    ):
        with pytest.raises(RetornoForaDoServico):
            desenvelopar(errado, servico)


def test_envelope_do_dfe_de_cte_e_o_de_dois_niveis_do_an() -> None:
    """CT-e: a NT CT-e 2015.002 §2 fixa serviço e método (`cteDistDFeInteresse`); a forma de dois níveis é a do
    NFeDistribuicaoDFe do mesmo Ambiente Nacional (registro `nao_confirmado`, com pendência do WSDL)."""
    ns_cte = "http://www.portalfiscal.inf.br/cte"
    pedido = f'<distDFeInt xmlns="{ns_cte}" versao="1.00"><tpAmb>2</tpAmb></distDFeInt>'.encode()
    ns = "http://www.portalfiscal.inf.br/cte/wsdl/CTeDistribuicaoDFe"
    esperado = (
        f'<soap12:Envelope xmlns:soap12="{NS_SOAP12}"><soap12:Body>'
        f'<cteDistDFeInteresse xmlns="{ns}"><cteDadosMsg>'
        f'<distDFeInt xmlns="{ns_cte}" versao="1.00"><tpAmb>2</tpAmb></distDFeInt>'
        "</cteDadosMsg></cteDistDFeInteresse></soap12:Body></soap12:Envelope>"
    ).encode()
    servico = servicos_soap.CTE_DISTRIBUICAO_DFE
    assert _c14n(envelopar(pedido, servico)) == _c14n(esperado)
    assert servico.procedencia is servicos_soap.Procedencia.NAO_CONFIRMADO


@pytest.mark.parametrize(
    "caminho",
    [("cteDistDFeInteresseResponse", "cteDistDFeInteresseResult"), ("cteDistDFeInteresseResult",)],
)
def test_retorno_do_dfe_de_cte_aceita_so_os_caminhos_declarados(caminho) -> None:
    from app.nfe.soap import RetornoForaDoServico

    servico = servicos_soap.CTE_DISTRIBUICAO_DFE
    fiscal = '<retDistDFeInt xmlns="http://www.portalfiscal.inf.br/cte" versao="1.00"><cStat>137</cStat></retDistDFeInt>'
    abre = "".join(f"<{nome}>" for nome in caminho[1:])
    fecha = "".join(f"</{nome}>" for nome in reversed(caminho[1:]))
    ok = _soap(f'<{caminho[0]} xmlns="{servico.ns_servico}">{abre}{fiscal}{fecha}</{caminho[0]}>')
    assert desenvelopar(ok, servico).tag == servico.retorno_fiscal
    for errado in (
        _soap(
            f'<{caminho[0]} xmlns="{servicos_soap.NFE_DISTRIBUICAO_DFE.ns_servico}">{fiscal}</{caminho[0]}>'
        ),
        _soap(f'<cteResultMsg xmlns="{servico.ns_servico}">{fiscal}</cteResultMsg>'),
        _soap(
            f'<cteDistDFeInteresseResult xmlns="{servico.ns_servico}">'
            '<retDistDFeInt xmlns="http://www.portalfiscal.inf.br/mdfe" versao="1.00"/>'
            "</cteDistDFeInteresseResult>"
        ),
    ):
        with pytest.raises(RetornoForaDoServico):
            desenvelopar(errado, servico)


# ------------------------------------------------------------ (8) nenhum importador das constantes removidas
def test_nenhum_importador_das_constantes_removidas() -> None:
    """Achado (8): varredura em app/, src/, scripts/, tests/, docs/, examples/ e clients/."""
    import re

    padrao = re.compile(
        r"from app\.nfe import acoes|app\.nfe\.acoes|acoes\.ACAO_|"
        r"\b(?:transmissao|consulta|consulta_situacao|evento|dfe|dfe_servico|consulta_nao_encerrados|tx|cne)"
        r"\.(?:NS_SERVICO|ACAO|ELEMENTO_DADOS|SOAP_VERSAO|SOAP_ACTION|OPERACAO|METODO)\b|"
        r"\.chamar\([^)]*(?:ns_servico|soap_action)=|recepcao_compactada\.(?:envelopar|compactar|SOAP_VERSAO)"
    )
    achados = []
    for pasta in ("app", "src", "scripts", "tests", "docs", "examples", "clients"):
        for arquivo in (RAIZ / pasta).rglob("*"):
            if (
                arquivo.suffix not in {".py", ".md", ".ts", ".json"}
                or arquivo.name == Path(__file__).name
            ):
                continue
            texto = arquivo.read_text(encoding="utf-8", errors="replace")
            if padrao.search(texto):
                achados.append(str(arquivo.relative_to(RAIZ)))
    # Histórico da auditoria inicial cita a API antiga como registro do que foi feito na época; não é importador.
    assert set(achados) <= {"docs/auditoria_inicial.md", "docs\\auditoria_inicial.md"}, achados


def test_x_serv_de_nao_encerrados_e_o_valor_fixo_do_xsd() -> None:
    """Achado (10, `SERVICO` mudou de significado): o literal do `xServ` está em `X_SERV`, o pedido o usa e nenhum
    importador lia `SERVICO` como texto (varredura acima)."""
    from app.mdfe import consulta_nao_encerrados as cne

    assert cne.X_SERV == "CONSULTAR NÃO ENCERRADOS"
    assert cne.SERVICO is servicos_soap.MDFE_CONS_NAO_ENC
    pedido = etree.fromstring(
        cne.montar_cons_nao_enc(
            cnpj="11222333000181",
            ambiente="2",
        )
    )
    assert pedido.findtext(f"{{{NS_MDFE}}}xServ") == cne.X_SERV


# ------------------------------------------------------------------- (10) `_descer` e o filtro de elementos
def test_descer_ignora_comentario_e_instrucao_antes_do_filho() -> None:
    """Achado (10, `_descer`): `iterchildren(tag=etree.Element)` é o filtro do lxml para "só elementos"."""
    servico = servicos_soap.NFE_DISTRIBUICAO_DFE
    ns = servico.ns_servico
    fiscal = f'<retDistDFeInt xmlns="{NS_NFE}" versao="1.01"><cStat>137</cStat></retDistDFeInt>'
    resposta = _soap(
        f'<!-- antes --><nfeDistDFeInteresseResponse xmlns="{ns}"><?pi x?><!-- c -->'
        f"<nfeDistDFeInteresseResult><!-- d -->{fiscal}</nfeDistDFeInteresseResult>"
        "</nfeDistDFeInteresseResponse>"
    )
    assert desenvelopar(resposta, servico).tag == servico.retorno_fiscal


def test_envelope_de_recepcao_compactada_continua_texto_gzip() -> None:
    servico = replace(servicos_soap.CTE_RECEPCAO_SINC)
    xml = b'<CTe xmlns="http://www.portalfiscal.inf.br/cte"><Signature/></CTe>'
    dados = etree.fromstring(envelopar(xml, servico)).find(
        f".//{{{servico.ns_servico}}}cteDadosMsg"
    )
    assert dados is not None and gzip.decompress(base64.b64decode(dados.text or "")) == xml
