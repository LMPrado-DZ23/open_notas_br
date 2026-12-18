"""Registro único de serviços SOAP (`app.core.servicos_soap`): cada entrada contra a fonte que declara.

Nenhum esperado escrito à mão: o WSDL oficial versionado é lido de forma programática (targetNamespace,
`soap12:operation`, partes de entrada e saída); o catálogo do ACBr é lido como INI (inclusive a variação da Bahia e
as seções de SP que nenhuma UF usa); a raiz fiscal do retorno é procurada no XSD versionado. O que não tem fonte
oficial precisa declarar `pendencia`.

O envelope e o retorno de cada entrada são `tests/test_envelope_por_servico.py`.
"""

from __future__ import annotations

import configparser
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from app.core import servicos_soap
from app.core.servicos_soap import (
    NS_BPE,
    NS_CTE,
    NS_DCE,
    NS_MDFE,
    NS_NF3E,
    NS_NFAG,
    NS_NFCOM,
    NS_NFE,
    NS_NFGAS,
    SERVICOS,
    Procedencia,
    ServicoSoap,
)
from lxml import etree

RAIZ = Path(__file__).resolve().parents[1]
NS_WSDL = "http://schemas.xmlsoap.org/wsdl/"
NS_WSDL_SOAP12 = "http://schemas.xmlsoap.org/wsdl/soap12/"
NS_XS = "http://www.w3.org/2001/XMLSchema"
WSDL_STATUS = RAIZ / "tests/fixtures/wsdl/NfeStatusServico4_svrs_homolog.wsdl"
IDS = [servico.nome for servico in SERVICOS]
_PREFIXO = {
    NS_NFE: "nfe",
    NS_CTE: "cte",
    NS_MDFE: "mdfe",
    NS_NFCOM: "NFCom",
    NS_NFAG: "nfag",
    NS_NFGAS: "nfgas",
    NS_NF3E: "nf3e",
    NS_BPE: "bpe",
    NS_DCE: "dce",
}
#: Namespace do WSDL quando difere do prefixo do elemento de dados: NFAg e NFGás escrevem `nfagDadosMsg`, mas o
#: exemplo do §3.4.1 do MOC põe o serviço em `.../NFAg/wsdl/...`.
_PREFIXO_WSDL = {NS_NFAG: "NFAg", NS_NFGAS: "NFGas"}


def _ns_fiscal(servico: ServicoSoap) -> str:
    return etree.QName(servico.retorno_fiscal).namespace or ""


# ---------------------------------------------------------------------------------------------- fontes
def test_nomes_unicos_e_registro_completo() -> None:
    assert len(set(IDS)) == len(IDS)
    publicas = {
        valor
        for nome, valor in vars(servicos_soap).items()
        if nome.isupper() and isinstance(valor, ServicoSoap)
    }
    assert publicas == set(SERVICOS), "toda entrada declarada precisa estar em SERVICOS"


@pytest.mark.parametrize("servico", SERVICOS, ids=IDS)
def test_toda_entrada_declara_fonte_de_cada_grupo(servico: ServicoSoap) -> None:
    fontes = [*servico.fontes, *(variacao.fonte for variacao in servico.variacoes)]
    for fonte in fontes:
        assert fonte.referencia.strip()
        if fonte.arquivo is not None:
            assert (RAIZ / fonte.arquivo).is_file(), fonte.arquivo
        if fonte.procedencia is not Procedencia.OFICIAL:
            assert fonte.pendencia, f"{servico.nome}: fonte não oficial sem pendência declarada"


@pytest.mark.parametrize("servico", SERVICOS, ids=IDS)
def test_action_e_namespace_do_servico_mais_metodo(servico: ServicoSoap) -> None:
    assert servico.ns_servico.endswith(f"/wsdl/{servico.servico_ws}")
    assert servico.acao == f"{servico.ns_servico}/{servico.metodo}"
    assert servico.soap_versao == "1.2"


@pytest.mark.parametrize("servico", SERVICOS, ids=IDS)
def test_elemento_de_dados_e_namespace_do_documento(servico: ServicoSoap) -> None:
    ns = _ns_fiscal(servico)
    prefixo = _PREFIXO[ns]
    assert servico.elemento_dados == f"{prefixo}DadosMsg"
    wsdl = _PREFIXO_WSDL.get(ns, prefixo)
    assert servico.ns_servico.startswith(f"http://www.portalfiscal.inf.br/{wsdl}/wsdl/")


def test_compactacao_so_nas_recepcoes() -> None:
    """CT-e, CT-e OS, CT-e Simplificado (NT CT-e 2024.002 §2), MDF-e e NF3e: só as recepções vão compactadas."""
    assert {servico.nome for servico in SERVICOS if servico.compactado} == {
        "cte.recepcao_sinc",
        "cteos.recepcao",
        "ctesimp.recepcao",
        "mdfe.recepcao_sinc",
        "bpe.recepcao",
        "bpe.recepcao_tm",
        "bpe.recepcao_ta",
        "nfcom.recepcao",
        "nfag.recepcao",
        "nfgas.recepcao",
        "nf3e.recepcao_sinc",
    }
    assert [s.nome for s in SERVICOS if s.elemento_operacao] == [
        "nfe.distribuicao_dfe",
        "cte.distribuicao_dfe",
    ]


def test_procedencia_e_a_do_grupo_mais_fraco() -> None:
    assert servicos_soap.NFE_STATUS.procedencia is Procedencia.OFICIAL
    assert servicos_soap.NFE_DISTRIBUICAO_DFE.procedencia is Procedencia.TERCEIRO
    assert servicos_soap.NFE_AUTORIZACAO.procedencia is Procedencia.NAO_CONFIRMADO
    terceiro = replace(
        servicos_soap.NFE_STATUS, fonte_servico=servicos_soap.NFE_AUTORIZACAO.fonte_servico
    )
    assert terceiro.procedencia is Procedencia.TERCEIRO


# ------------------------------------------------------------------------------- WSDL oficial versionado
def _resolver(no: etree._Element, qname: str) -> str:
    prefixo, _, local = qname.rpartition(":")
    return f"{{{no.nsmap[prefixo or None]}}}{local}"


def test_status_de_nfe_confere_com_o_wsdl_oficial_versionado() -> None:
    """Namespace, action, versão SOAP, elemento de dados e elemento de retorno extraídos do WSDL, não escritos."""
    servico = servicos_soap.NFE_STATUS
    # A cópia versionada do WSDL citado na fonte (o registro de runtime não cita caminho de teste).
    assert "NfeStatusServico4.asmx?wsdl" in servico.fonte_servico.referencia
    assert "NfeStatusServico4.asmx?wsdl" in servico.fonte_retorno.referencia
    wsdl = etree.parse(str(WSDL_STATUS)).getroot()
    tns = wsdl.get("targetNamespace")
    assert tns == servico.ns_servico

    bindings = [
        binding
        for binding in wsdl.iter(f"{{{NS_WSDL}}}binding")
        if binding.find(f"{{{NS_WSDL_SOAP12}}}binding") is not None
    ]
    assert bindings, "o WSDL declara binding SOAP 1.2"
    (operacao,) = bindings[0].iter(f"{{{NS_WSDL}}}operation")
    assert operacao.get("name") == servico.metodo
    acao = operacao.find(f"{{{NS_WSDL_SOAP12}}}operation")
    assert acao is not None and acao.get("soapAction") == servico.acao

    mensagens = {mensagem.get("name"): mensagem for mensagem in wsdl.iter(f"{{{NS_WSDL}}}message")}
    tipo_porta = next(wsdl.iter(f"{{{NS_WSDL}}}portType"))
    (op_porta,) = tipo_porta.iter(f"{{{NS_WSDL}}}operation")

    def elemento_da_parte(direcao: str) -> str:
        referencia = op_porta.find(f"{{{NS_WSDL}}}{direcao}")
        assert referencia is not None
        mensagem = mensagens[_resolver(referencia, str(referencia.get("message"))).split("}")[1]]
        (parte,) = mensagem.iter(f"{{{NS_WSDL}}}part")
        return _resolver(parte, str(parte.get("element")))

    assert elemento_da_parte("input") == f"{{{tns}}}{servico.elemento_dados}"
    assert (servico.retornos_envelope[0],) == (
        (etree.QName(elemento_da_parte("output")).localname,),
    )
    assert etree.QName(elemento_da_parte("output")).namespace == tns

    declarados = {
        elemento.get("name")
        for esquema in wsdl.iter(f"{{{NS_XS}}}schema")
        if esquema.get("targetNamespace") == tns
        for elemento in esquema.iterfind(f"{{{NS_XS}}}element")
    }
    assert {servico.elemento_dados, servico.retornos_envelope[0][0]} <= declarados


# ------------------------------------------------------------------------------- catálogo de terceiro
def _ini() -> configparser.ConfigParser:
    ini = configparser.ConfigParser(interpolation=None, strict=False)
    ini.optionxform = str  # type: ignore[assignment,method-assign]
    ini.read_string(
        (RAIZ / "data/fontes/ACBrNFeServicos.ini").read_text(encoding="utf-8", errors="replace")
    )
    return ini


_CHAVES_ACBR = {
    servicos_soap.NFE_AUTORIZACAO: "NFeAutorizacao_4.00",
    servicos_soap.NFE_RET_AUTORIZACAO: "NFeRetAutorizacao_4.00",
    servicos_soap.NFE_INUTILIZACAO: "NfeInutilizacao_4.00",
    servicos_soap.NFE_CONSULTA_PROTOCOLO: "NFeConsultaProtocolo_4.00",
    servicos_soap.NFE_STATUS: "NFeStatusServico_4.00",
    servicos_soap.NFE_RECEPCAO_EVENTO: "RecepcaoEvento_4.00",
}


@pytest.mark.parametrize("servico", list(_CHAVES_ACBR), ids=[s.nome for s in _CHAVES_ACBR])
def test_namespace_e_action_de_nfe_conferem_com_o_acbr(servico: ServicoSoap) -> None:
    ini = _ini()
    chave = _CHAVES_ACBR[servico]
    assert ini["WSDL_V4"][chave] == servico.ns_servico
    assert ini["SOAP_V4"][chave] == servico.acao
    if servico.fonte_servico.procedencia is Procedencia.TERCEIRO:
        assert chave in servico.fonte_servico.referencia
        assert servico.fonte_servico.arquivo == "data/fontes/ACBrNFeServicos.ini"


def test_todo_servico_de_nfe_terceiro_esta_conferido_no_acbr() -> None:
    terceiros = {
        servico
        for servico in SERVICOS
        if servico.fonte_servico.arquivo == "data/fontes/ACBrNFeServicos.ini"
    }
    assert terceiros <= set(_CHAVES_ACBR)


def test_variacao_da_bahia_vem_do_acbr() -> None:
    ini = _ini()
    referidas = {
        secao: ini[secao]["SoapAction"] for secao in ini.sections() if "SoapAction" in ini[secao]
    }
    assert referidas == {"NFe_BA_P": "SOAP_V4_BA", "NFe_BA_H": "SOAP_V4_BA"}
    hosts = {
        (urlsplit(url).hostname or "").lower()
        for secao in referidas
        for chave, url in ini[secao].items()
        if chave.endswith("_4.00")
    }
    assert "WSDL_V4_BA" not in ini.sections(), "a Bahia só troca a action, não o namespace"

    padrao, bahia = ini["SOAP_V4"], ini["SOAP_V4_BA"]
    divergentes = {chave: bahia[chave] for chave in padrao if bahia[chave] != padrao[chave]}
    registradas = {
        _CHAVES_ACBR[servico]: variacao.acao
        for servico in SERVICOS
        for variacao in servico.variacoes
        if variacao.acao is not None
    }
    assert registradas == divergentes
    for servico in SERVICOS:
        for variacao in servico.variacoes:
            if variacao.acao is None:
                # A outra variação é a de versão SOAP do SVRS (medição), conferida em test_contraprova_envelope.
                assert (variacao.autorizador, variacao.soap_versao) == ("SVRS", "1.1")
                continue
            assert variacao.autorizador == "BA"
            assert variacao.hosts == hosts
            assert "SOAP_V4_BA" in variacao.fonte.referencia
            assert _CHAVES_ACBR[servico] in variacao.fonte.referencia


def test_secoes_de_sp_do_acbr_nao_sao_usadas_por_nenhuma_uf() -> None:
    """`[SOAP_V4_SP]`/`[WSDL_V4_SP]` existem no arquivo, mas nenhuma seção as referencia: o ACBr não as aplica."""
    ini = _ini()
    assert {"SOAP_V4_SP", "WSDL_V4_SP"} <= set(ini.sections())
    valores = {valor for secao in ini.sections() for valor in ini[secao].values()}
    assert not valores & {"SOAP_V4_SP", "WSDL_V4_SP"}
    assert all(v.autorizador != "SP" for s in SERVICOS for v in s.variacoes)


# --------------------------------------------------------------------------------------- XSD do retorno
@pytest.mark.parametrize("servico", SERVICOS, ids=IDS)
def test_raiz_fiscal_do_retorno_esta_no_xsd_versionado(servico: ServicoSoap) -> None:
    fonte = servico.fonte_retorno_fiscal
    assert fonte.procedencia is Procedencia.OFICIAL
    assert fonte.arquivo is not None and fonte.arquivo.endswith(".xsd")
    esquema = etree.parse(str(RAIZ / fonte.arquivo)).getroot()
    nome = etree.QName(servico.retorno_fiscal)
    assert esquema.get("targetNamespace") == nome.namespace
    globais = {elemento.get("name") for elemento in esquema.iterfind(f"{{{NS_XS}}}element")}
    tipos = {tipo.get("name") for tipo in esquema.iterfind(f"{{{NS_XS}}}complexType")}
    # `retEnviNFe_v4.00.xsd` não está no pacote versionado; o tipo do elemento está no leiaute (MOC 7.0 §5.1.2).
    assert nome.localname in globais or f"T{nome.localname[0].upper()}{nome.localname[1:]}" in tipos


# --------------------------------------------------------------------------------- variação por autorizador
_URL_BA = (
    "https://hnfe.sefaz.ba.gov.br/webservices/NFeConsultaProtocolo4/NFeConsultaProtocolo4.asmx"
)


def test_variacao_escolhida_pelo_host_da_url() -> None:
    base = servicos_soap.NFE_CONSULTA_PROTOCOLO
    bahia = base.para_url(_URL_BA)
    assert bahia.acao == "http://www.portalfiscal.inf.br/nfe/wsdl/NFeConsulta4/nfeConsultaNF"
    assert bahia.ns_servico == base.ns_servico
    assert bahia.fonte_servico.procedencia is Procedencia.TERCEIRO
    assert bahia.variacoes == ()
    assert base.para_url("https://NFE.SEFAZ.BA.GOV.BR/x").acao == bahia.acao
    assert base.para_url("https://nfe.sefaz.go.gov.br/nfe/services/NFeConsultaProtocolo4") is base
    assert base.para_url("sem-host") is base
    assert servicos_soap.NFE_STATUS.para_url(_URL_BA) is servicos_soap.NFE_STATUS
