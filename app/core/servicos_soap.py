"""Registro único dos serviços SOAP dos autorizadores de NF-e/NFC-e, CT-e, CT-e OS e MDF-e.

Cada entrada declara **tudo** o que o envelope e a leitura do retorno precisam: versão SOAP, namespace do WSDL,
elemento de dados (`nfeDadosMsg`/`cteDadosMsg`/`mdfeDadosMsg`), elemento de operação quando o serviço tem dois
níveis, compactação, `action`, elemento de retorno do envelope e raiz fiscal do retorno — e, para cada grupo de
campos, **de onde veio** (`Fonte`). `app.nfe.soap.envelopar`/`desenvelopar`, o `ClienteSefaz` e a recepção
compactada tiram daqui o que usam; nenhum outro módulo de `app/` escreve namespace de WSDL, nome de elemento de
dados ou action (o inventário `tests/test_transporte_inventario.py` reprova).

**Procedência**, por grupo de campos, na ordem de confiança:

- `oficial`: o valor está literalmente num documento oficial — WSDL versionado, MOC (os PDFs ficam na pasta do
  projeto, com sha256 em `MANIFESTO.tsv`), XSD versionado — ou num WSDL oficial lido com mTLS e transcrito no
  registro da auditoria (`docs/auditoria_inicial.md`), quando o MOC confirma serviço e método;
- `terceiro`: catálogo ou biblioteca de terceiro versionado no repositório (ACBr, NFePHP, Zeus DFe.NET);
- `nao_confirmado`: inferido de serviço irmão; o campo `pendencia` diz o que falta para confirmar.

**Cabeçalho SOAP**: nenhum serviço deste registro leva `Header`. NF-e 4.00 eliminou o `nfeCabecMsg` (MOC 7.0
§4.4.1); CT-e 4.00a eliminou o SOAP Header (MOC CT-e 4.00, histórico, "Eliminação do SOAP Header dos
Webservices"); MDF-e 3.00b o descontinuou (MOC MDF-e 3.00b §3.4.1). A fonte de cada um está em `fonte_envelope`.

**Variação por autorizador**: entra como dado (`Variacao`), escolhida pelo host da URL — é o servidor que define
a action que aceita. Hoje só a Bahia (NF-e modelo 55) tem variação de fonte: `[SOAP_V4_BA]` do ACBr, referida
por `SoapAction=SOAP_V4_BA` nas seções `[NFe_BA_P]` e `[NFe_BA_H]`. As seções `[SOAP_V4_SP]`/`[WSDL_V4_SP]` do
mesmo arquivo **não** são usadas por nenhuma seção de UF (nem a de SP) e por isso não entram aqui; um teste acusa
se isso mudar.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import StrEnum
from urllib.parse import urlsplit

NS_NFE = "http://www.portalfiscal.inf.br/nfe"
NS_CTE = "http://www.portalfiscal.inf.br/cte"
NS_MDFE = "http://www.portalfiscal.inf.br/mdfe"


class Procedencia(StrEnum):
    OFICIAL = "oficial"
    TERCEIRO = "terceiro"
    NAO_CONFIRMADO = "nao_confirmado"


#: Ordem de confiança: a procedência de uma entrada é a do seu campo mais fraco.
_ORDEM = (Procedencia.OFICIAL, Procedencia.TERCEIRO, Procedencia.NAO_CONFIRMADO)


@dataclass(frozen=True, slots=True)
class Fonte:
    """De onde veio um grupo de campos. `arquivo` é o caminho versionado que um teste lê e confere."""

    procedencia: Procedencia
    referencia: str
    arquivo: str | None = None
    pendencia: str | None = None


@dataclass(frozen=True, slots=True)
class Variacao:
    """Action própria de um autorizador, escolhida pelo host da URL chamada."""

    autorizador: str
    hosts: frozenset[str]
    acao: str
    fonte: Fonte


@dataclass(frozen=True, slots=True)
class ServicoSoap:
    """Um serviço do autorizador, com o envelope inteiro declarado e a fonte de cada parte."""

    nome: str
    documento: str
    servico_ws: str
    metodo: str
    soap_versao: str
    ns_servico: str
    elemento_dados: str
    acao: str
    #: Raiz fiscal do retorno, em notação Clark (`{namespace}nome`), do XSD do leiaute.
    retorno_fiscal: str
    #: Caminhos aceitos de elementos (nomes locais, no namespace do serviço) entre o `Body` e a raiz fiscal.
    retornos_envelope: tuple[tuple[str, ...], ...]
    fonte_envelope: Fonte
    fonte_servico: Fonte
    fonte_retorno: Fonte
    fonte_retorno_fiscal: Fonte
    #: Serviço de dois níveis (DF-e): elemento da operação que contém o elemento de dados.
    elemento_operacao: str | None = None
    #: Área de dados em GZip + Base64 (recepção de CT-e, CT-e OS e MDF-e).
    compactado: bool = False
    variacoes: tuple[Variacao, ...] = field(default=())

    @property
    def fontes(self) -> tuple[Fonte, ...]:
        return (
            self.fonte_envelope,
            self.fonte_servico,
            self.fonte_retorno,
            self.fonte_retorno_fiscal,
        )

    @property
    def procedencia(self) -> Procedencia:
        """A do campo mais fraco: uma entrada só é `oficial` se todos os grupos forem."""
        return max((fonte.procedencia for fonte in self.fontes), key=_ORDEM.index)

    def para_url(self, url: str) -> ServicoSoap:
        """A entrada ajustada ao autorizador da URL: aplica a variação cujo host bate, se houver."""
        host = (urlsplit(url).hostname or "").lower()
        for variacao in self.variacoes:
            if host in variacao.hosts:
                return replace(self, acao=variacao.acao, fonte_servico=variacao.fonte, variacoes=())
        return self


# ------------------------------------------------------------------------------------------------ fontes
_ACBR_NFE = "data/fontes/ACBrNFeServicos.ini"
#: WSDL oficial do status no SVRS (homologação). A cópia versionada fica nos fixtures de teste, que o lê de forma
#: programática; código de runtime não cita caminho de teste.
_WSDL_STATUS_SVRS = (
    "https://nfe-homologacao.svrs.rs.gov.br/ws/NfeStatusServico/NfeStatusServico4.asmx?wsdl (obtido com mTLS em "
    "2026-11-26, cópia versionada nos fixtures de teste)"
)
_SEM_WSDL = (
    "o WSDL exige certificado de cliente (mTLS) e não foi versionado; sondagem sem certificado em 2026-12-10: "
    "HTTP 403 nos .asmx do SVRS/SP/BA e aperto de mão recusado nos demais"
)

_ENVELOPE_NFE = Fonte(
    Procedencia.OFICIAL,
    "MOC 7.0 NF-e/NFC-e, Visão Geral, §4.2.2 (SOAP 1.2, document/literal, parâmetro nfeDadosMsg) e §4.4.1 "
    "(4.00 elimina o nfeCabecMsg do SOAP Header)",
)
_ENVELOPE_CTE = Fonte(
    Procedencia.OFICIAL,
    "MOC CT-e 4.00, Visão Geral, §3.2.2 (SOAP 1.2, campo cteDadosMsg), §3.4.1 (XML sem compactação nos "
    "demais serviços) e histórico 4.00a (eliminação do SOAP Header)",
)
_ENVELOPE_CTE_RECEPCAO = Fonte(
    Procedencia.OFICIAL,
    "MOC CT-e 4.00, Visão Geral, §3.2.2 (SOAP 1.2, cteDadosMsg), §3.4.1 (recepção de CT-e, CT-e OS e GTV-e "
    "compactada em GZip convertido para Base64) e histórico 4.00a (eliminação do SOAP Header)",
)
_ENVELOPE_MDFE = Fonte(
    Procedencia.OFICIAL,
    "MOC MDF-e 3.00b, Visão Geral, §3.2.2 (SOAP 1.2, campo mdfeDadosMsg) e §3.4.1 (XML sem compactação nos "
    "demais serviços; SOAP Header descontinuado)",
)
_ENVELOPE_MDFE_RECEPCAO = Fonte(
    Procedencia.OFICIAL,
    "MOC MDF-e 3.00b, Visão Geral, §3.2.2 (SOAP 1.2, mdfeDadosMsg) e §3.4.1 (recepção compactada em GZip "
    "convertido para Base64; SOAP Header descontinuado)",
)


def _acbr(servico: str, *, divergencia_moc: str | None = None) -> Fonte:
    referencia = f"ACBr, {_ACBR_NFE}: [WSDL_V4] e [SOAP_V4], chave {servico} (namespace e action padrão nacional)"
    if divergencia_moc:
        referencia += f"; {divergencia_moc}"
    return Fonte(
        Procedencia.TERCEIRO,
        referencia,
        arquivo=_ACBR_NFE,
        pendencia=f"versionar o WSDL oficial do serviço — {_SEM_WSDL}",
    )


def _retorno_nfe_inferido(servico_ws: str) -> Fonte:
    return Fonte(
        Procedencia.NAO_CONFIRMADO,
        f"nfeResultMsg no namespace de {servico_ws}: mesmo padrão do WSDL oficial do NFeStatusServico4 "
        "(saída tns:nfeResultMsg) e da resposta real da SEFAZ-GO; não lido no WSDL deste serviço",
        pendencia=f"WSDL do {servico_ws} — {_SEM_WSDL}",
    )


def _retorno_asmx_inferido(servico_ws: str, metodo: str, prefixo: str) -> Fonte:
    return Fonte(
        Procedencia.NAO_CONFIRMADO,
        f"{metodo}Result (padrão medido no SVRS para o status de CT-e, docs/auditoria_inicial.md §31) ou "
        f"{prefixo}ResultMsg (padrão do WSDL oficial de NF-e) no namespace de {servico_ws}; a raiz fiscal e o "
        "namespace do serviço continuam conferidos à risca",
        pendencia=f"WSDL do {servico_ws} — {_SEM_WSDL}",
    )


def _xsd(caminho: str, elemento: str) -> Fonte:
    return Fonte(
        Procedencia.OFICIAL,
        f"elemento global {elemento} do XSD oficial versionado",
        arquivo=caminho,
    )


def _ns_cte_inferido(servico_ws: str, metodo: str, secao: str) -> Fonte:
    return Fonte(
        Procedencia.NAO_CONFIRMADO,
        f"MOC CT-e 4.00 {secao}: 'Nome Serviço: {servico_ws}', 'Método: {metodo}' (oficial); o namespace "
        f"http://www.portalfiscal.inf.br/cte/wsdl/{servico_ws} segue a forma dos WSDL de CT-e 4.00 lidos com "
        "mTLS (status, consulta e recepção síncrona, docs/auditoria_inicial.md §31 e §37), não o WSDL deste "
        "serviço",
        pendencia=f"WSDL do {servico_ws} — {_SEM_WSDL}",
    )


# ------------------------------------------------------------------------------------------------ NF-e/NFC-e
_WSDL_NFE = "http://www.portalfiscal.inf.br/nfe/wsdl"
_HOSTS_BA = frozenset({"nfe.sefaz.ba.gov.br", "hnfe.sefaz.ba.gov.br"})
_FONTE_BA = Fonte(
    Procedencia.TERCEIRO,
    f"ACBr, {_ACBR_NFE}: [SOAP_V4_BA], referida por SoapAction=SOAP_V4_BA em [NFe_BA_P] e [NFe_BA_H]; o "
    "namespace do corpo continua o de [WSDL_V4] (não há [WSDL_V4_BA])",
    arquivo=_ACBR_NFE,
    pendencia=f"WSDL do autorizador da Bahia — {_SEM_WSDL}",
)
_RETORNO_NFE: tuple[tuple[str, ...], ...] = (("nfeResultMsg",),)

NFE_AUTORIZACAO = ServicoSoap(
    nome="nfe.autorizacao",
    documento="NF-e/NFC-e",
    servico_ws="NFeAutorizacao4",
    metodo="nfeAutorizacaoLote",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_NFE}/NFeAutorizacao4",
    elemento_dados="nfeDadosMsg",
    acao=f"{_WSDL_NFE}/NFeAutorizacao4/nfeAutorizacaoLote",
    retorno_fiscal=f"{{{NS_NFE}}}retEnviNFe",
    retornos_envelope=_RETORNO_NFE,
    fonte_envelope=_ENVELOPE_NFE,
    fonte_servico=_acbr("NFeAutorizacao_4.00"),
    fonte_retorno=_retorno_nfe_inferido("NFeAutorizacao4"),
    fonte_retorno_fiscal=Fonte(
        Procedencia.OFICIAL,
        "MOC 7.0 §5.1.2 ('Schema XML: retEnviNFe_v4.00.xsd'); tipo TRetEnviNFe do leiaute versionado",
        arquivo="src/notasbr/schemas/nfe-4.00/leiauteNFe_v4.00.xsd",
    ),
)

NFE_RET_AUTORIZACAO = ServicoSoap(
    nome="nfe.ret_autorizacao",
    documento="NF-e/NFC-e",
    servico_ws="NFeRetAutorizacao4",
    metodo="nfeRetAutorizacaoLote",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_NFE}/NFeRetAutorizacao4",
    elemento_dados="nfeDadosMsg",
    acao=f"{_WSDL_NFE}/NFeRetAutorizacao4/nfeRetAutorizacaoLote",
    retorno_fiscal=f"{{{NS_NFE}}}retConsReciNFe",
    retornos_envelope=_RETORNO_NFE,
    fonte_envelope=_ENVELOPE_NFE,
    fonte_servico=_acbr(
        "NFeRetAutorizacao_4.00",
        divergencia_moc="o MOC 7.0 §5.2 chama o método de 'nfeRetAutorizacao' (sem 'Lote')",
    ),
    fonte_retorno=_retorno_nfe_inferido("NFeRetAutorizacao4"),
    fonte_retorno_fiscal=_xsd(
        "src/notasbr/schemas/nfe-4.00/retConsReciNFe_v4.00.xsd", "retConsReciNFe"
    ),
)

NFE_INUTILIZACAO = ServicoSoap(
    nome="nfe.inutilizacao",
    documento="NF-e/NFC-e",
    servico_ws="NFeInutilizacao4",
    metodo="nfeInutilizacaoNF",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_NFE}/NFeInutilizacao4",
    elemento_dados="nfeDadosMsg",
    acao=f"{_WSDL_NFE}/NFeInutilizacao4/nfeInutilizacaoNF",
    retorno_fiscal=f"{{{NS_NFE}}}retInutNFe",
    retornos_envelope=_RETORNO_NFE,
    fonte_envelope=_ENVELOPE_NFE,
    fonte_servico=_acbr("NfeInutilizacao_4.00"),
    fonte_retorno=_retorno_nfe_inferido("NFeInutilizacao4"),
    fonte_retorno_fiscal=_xsd("src/notasbr/schemas/nfe-4.00/retInutNFe_v4.00.xsd", "retInutNFe"),
)

NFE_CONSULTA_PROTOCOLO = ServicoSoap(
    nome="nfe.consulta_protocolo",
    documento="NF-e/NFC-e",
    servico_ws="NFeConsultaProtocolo4",
    metodo="nfeConsultaNF",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_NFE}/NFeConsultaProtocolo4",
    elemento_dados="nfeDadosMsg",
    acao=f"{_WSDL_NFE}/NFeConsultaProtocolo4/nfeConsultaNF",
    retorno_fiscal=f"{{{NS_NFE}}}retConsSitNFe",
    retornos_envelope=_RETORNO_NFE,
    fonte_envelope=_ENVELOPE_NFE,
    fonte_servico=_acbr(
        "NFeConsultaProtocolo_4.00",
        divergencia_moc="o MOC 7.0 §5.4 chama o método de 'nfeConsulta'",
    ),
    fonte_retorno=_retorno_nfe_inferido("NFeConsultaProtocolo4"),
    fonte_retorno_fiscal=_xsd(
        "src/notasbr/schemas/nfe-4.00/retConsSitNFe_v4.00.xsd", "retConsSitNFe"
    ),
    variacoes=(
        Variacao(
            autorizador="BA",
            hosts=_HOSTS_BA,
            acao=f"{_WSDL_NFE}/NFeConsulta4/nfeConsultaNF",
            fonte=_FONTE_BA,
        ),
    ),
)

NFE_STATUS = ServicoSoap(
    nome="nfe.status",
    documento="NF-e/NFC-e",
    servico_ws="NFeStatusServico4",
    metodo="nfeStatusServicoNF",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_NFE}/NFeStatusServico4",
    elemento_dados="nfeDadosMsg",
    acao=f"{_WSDL_NFE}/NFeStatusServico4/nfeStatusServicoNF",
    retorno_fiscal=f"{{{NS_NFE}}}retConsStatServ",
    retornos_envelope=_RETORNO_NFE,
    fonte_envelope=_ENVELOPE_NFE,
    fonte_servico=Fonte(
        Procedencia.OFICIAL,
        "WSDL oficial do SVRS (homologação), targetNamespace, soap12:operation soapAction e parte de entrada "
        f"tns:nfeDadosMsg — {_WSDL_STATUS_SVRS}; o MOC 7.0 §5.5 chama o método de 'nfeStatusServico'",
    ),
    fonte_retorno=Fonte(
        Procedencia.OFICIAL,
        f"WSDL oficial do SVRS: parte de saída tns:nfeResultMsg — {_WSDL_STATUS_SVRS}; confirmado pela "
        "resposta real da SEFAZ-GO ao status em homologação, 2026-11-26 (evidência versionada nos fixtures)",
    ),
    fonte_retorno_fiscal=_xsd(
        "src/notasbr/schemas/nfe-4.00/retConsStatServ_v4.00.xsd", "retConsStatServ"
    ),
)

NFE_RECEPCAO_EVENTO = ServicoSoap(
    nome="nfe.recepcao_evento",
    documento="NF-e/NFC-e",
    servico_ws="NFeRecepcaoEvento4",
    metodo="nfeRecepcaoEvento",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_NFE}/NFeRecepcaoEvento4",
    elemento_dados="nfeDadosMsg",
    acao=f"{_WSDL_NFE}/NFeRecepcaoEvento4/nfeRecepcaoEvento",
    retorno_fiscal=f"{{{NS_NFE}}}retEnvEvento",
    retornos_envelope=_RETORNO_NFE,
    fonte_envelope=_ENVELOPE_NFE,
    fonte_servico=_acbr("RecepcaoEvento_4.00"),
    fonte_retorno=_retorno_nfe_inferido("NFeRecepcaoEvento4"),
    fonte_retorno_fiscal=_xsd(
        "src/notasbr/schemas/nfe-evento-1.00/retEnvEvento_v1.00.xsd", "retEnvEvento"
    ),
    variacoes=(
        Variacao(
            autorizador="BA",
            hosts=_HOSTS_BA,
            acao=f"{_WSDL_NFE}/NFeRecepcaoEvento4/nfeRecepcaoEventoNF",
            fonte=_FONTE_BA,
        ),
    ),
)

NFE_DISTRIBUICAO_DFE = ServicoSoap(
    nome="nfe.distribuicao_dfe",
    documento="NF-e (Ambiente Nacional)",
    servico_ws="NFeDistribuicaoDFe",
    metodo="nfeDistDFeInteresse",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_NFE}/NFeDistribuicaoDFe",
    elemento_dados="nfeDadosMsg",
    elemento_operacao="nfeDistDFeInteresse",
    acao=f"{_WSDL_NFE}/NFeDistribuicaoDFe/nfeDistDFeInteresse",
    retorno_fiscal=f"{{{NS_NFE}}}retDistDFeInt",
    retornos_envelope=(("nfeDistDFeInteresseResponse", "nfeDistDFeInteresseResult"),),
    fonte_envelope=_ENVELOPE_NFE,
    fonte_servico=Fonte(
        Procedencia.TERCEIRO,
        "NFePHP e Zeus DFe.NET (sources/manifest.yaml, registros do NFeDistribuicaoDFe): namespace, operação "
        "nfeDistDFeInteresse contendo nfeDadosMsg e soapAction; o MOC 7.0 §5.7 confirma o método "
        "nfeDistDFeInteresse",
        arquivo="docs/INVESTIGACAO-WSDL-DFE.md",
        pendencia="WSDL oficial do Ambiente Nacional — responde HTTP 403 a cliente automatizado",
    ),
    fonte_retorno=Fonte(
        Procedencia.TERCEIRO,
        "NFePHP: resposta nfeDistDFeInteresseResponse/nfeDistDFeInteresseResult (sources/manifest.yaml)",
        arquivo="docs/INVESTIGACAO-WSDL-DFE.md",
        pendencia="WSDL oficial do Ambiente Nacional — responde HTTP 403 a cliente automatizado",
    ),
    fonte_retorno_fiscal=_xsd(
        "src/notasbr/schemas/nfe-distdfe-1.01/retDistDFeInt_v1.01.xsd", "retDistDFeInt"
    ),
)

# ------------------------------------------------------------------------------------------------ CT-e
_WSDL_CTE = "http://www.portalfiscal.inf.br/cte/wsdl"
_SCHEMAS_CTE = "src/notasbr/schemas/cte-4.00"

CTE_STATUS = ServicoSoap(
    nome="cte.status",
    documento="CT-e",
    servico_ws="CTeStatusServicoV4",
    metodo="cteStatusServicoCT",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_CTE}/CTeStatusServicoV4",
    elemento_dados="cteDadosMsg",
    acao=f"{_WSDL_CTE}/CTeStatusServicoV4/cteStatusServicoCT",
    retorno_fiscal=f"{{{NS_CTE}}}retConsStatServCTe",
    retornos_envelope=(("cteStatusServicoCTResult",), ("cteResultMsg",)),
    fonte_envelope=_ENVELOPE_CTE,
    fonte_servico=Fonte(
        Procedencia.OFICIAL,
        "MOC CT-e 4.00 §4.6 ('Nome Serviço: CTeStatusServicoV4', 'Método: cteStatusServicoCT') e WSDL do SVRS "
        "lido com mTLS, transcrito em docs/auditoria_inicial.md §31 (cStat 107 medido)",
        arquivo="docs/auditoria_inicial.md",
        pendencia=f"versionar o WSDL — {_SEM_WSDL}",
    ),
    fonte_retorno=_retorno_asmx_inferido("CTeStatusServicoV4", "cteStatusServicoCT", "cte"),
    fonte_retorno_fiscal=_xsd(f"{_SCHEMAS_CTE}/retConsStatServCTe_v4.00.xsd", "retConsStatServCTe"),
)

CTE_CONSULTA = ServicoSoap(
    nome="cte.consulta",
    documento="CT-e e CT-e OS",
    servico_ws="CTeConsultaV4",
    metodo="cteConsultaCT",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_CTE}/CTeConsultaV4",
    elemento_dados="cteDadosMsg",
    acao=f"{_WSDL_CTE}/CTeConsultaV4/cteConsultaCT",
    retorno_fiscal=f"{{{NS_CTE}}}retConsSitCTe",
    retornos_envelope=(("cteConsultaCTResult",), ("cteResultMsg",)),
    fonte_envelope=_ENVELOPE_CTE,
    fonte_servico=Fonte(
        Procedencia.OFICIAL,
        "MOC CT-e 4.00 §4.5 ('Nome Serviço: CTeConsultaV4', 'Método: cteConsultaCT') e WSDL do SVRS lido com "
        "mTLS, transcrito em docs/auditoria_inicial.md (correção do §31: targetNamespace e action)",
        arquivo="docs/auditoria_inicial.md",
        pendencia=f"versionar o WSDL — {_SEM_WSDL}",
    ),
    fonte_retorno=_retorno_asmx_inferido("CTeConsultaV4", "cteConsultaCT", "cte"),
    fonte_retorno_fiscal=_xsd(f"{_SCHEMAS_CTE}/retConsSitCTe_v4.00.xsd", "retConsSitCTe"),
)

CTE_RECEPCAO_SINC = ServicoSoap(
    nome="cte.recepcao_sinc",
    documento="CT-e",
    servico_ws="CTeRecepcaoSincV4",
    metodo="cteRecepcao",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_CTE}/CTeRecepcaoSincV4",
    elemento_dados="cteDadosMsg",
    compactado=True,
    acao=f"{_WSDL_CTE}/CTeRecepcaoSincV4/cteRecepcao",
    retorno_fiscal=f"{{{NS_CTE}}}retCTe",
    retornos_envelope=(("cteRecepcaoResult",), ("cteResultMsg",)),
    fonte_envelope=_ENVELOPE_CTE_RECEPCAO,
    fonte_servico=Fonte(
        Procedencia.OFICIAL,
        "MOC CT-e 4.00 §4.2 ('Nome Serviço: CTeRecepcaoSincV4', 'Método: cteRecepcao') e WSDL do SVRS lido com "
        "mTLS, transcrito em docs/auditoria_inicial.md §37; o exemplo do §3.4.1 do MOC escreve o namespace "
        "sem o sufixo V4 — vale o WSDL",
        arquivo="docs/auditoria_inicial.md",
        pendencia=f"versionar o WSDL — {_SEM_WSDL}",
    ),
    fonte_retorno=_retorno_asmx_inferido("CTeRecepcaoSincV4", "cteRecepcao", "cte"),
    fonte_retorno_fiscal=_xsd(f"{_SCHEMAS_CTE}/retCTe_v4.00.xsd", "retCTe"),
)

CTE_RECEPCAO_OS = ServicoSoap(
    nome="cteos.recepcao",
    documento="CT-e OS",
    servico_ws="CTeRecepcaoOSV4",
    metodo="cteRecepcaoOS",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_CTE}/CTeRecepcaoOSV4",
    elemento_dados="cteDadosMsg",
    compactado=True,
    acao=f"{_WSDL_CTE}/CTeRecepcaoOSV4/cteRecepcaoOS",
    retorno_fiscal=f"{{{NS_CTE}}}retCTeOS",
    retornos_envelope=(("cteRecepcaoOSResult",), ("cteResultMsg",)),
    fonte_envelope=_ENVELOPE_CTE_RECEPCAO,
    fonte_servico=_ns_cte_inferido("CTeRecepcaoOSV4", "cteRecepcaoOS", "§4.3"),
    fonte_retorno=_retorno_asmx_inferido("CTeRecepcaoOSV4", "cteRecepcaoOS", "cte"),
    fonte_retorno_fiscal=_xsd(f"{_SCHEMAS_CTE}/retCTeOS_v4.00.xsd", "retCTeOS"),
)

CTE_RECEPCAO_EVENTO = ServicoSoap(
    nome="cte.recepcao_evento",
    documento="CT-e e CT-e OS",
    servico_ws="CTeRecepcaoEventoV4",
    metodo="cteRecepcaoEvento",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_CTE}/CTeRecepcaoEventoV4",
    elemento_dados="cteDadosMsg",
    acao=f"{_WSDL_CTE}/CTeRecepcaoEventoV4/cteRecepcaoEvento",
    retorno_fiscal=f"{{{NS_CTE}}}retEventoCTe",
    retornos_envelope=(("cteRecepcaoEventoResult",), ("cteResultMsg",)),
    fonte_envelope=_ENVELOPE_CTE,
    fonte_servico=_ns_cte_inferido("CTeRecepcaoEventoV4", "cteRecepcaoEvento", "§5"),
    fonte_retorno=_retorno_asmx_inferido("CTeRecepcaoEventoV4", "cteRecepcaoEvento", "cte"),
    fonte_retorno_fiscal=_xsd(f"{_SCHEMAS_CTE}/retEventoCTe_v4.00.xsd", "retEventoCTe"),
)

# ------------------------------------------------------------------------------------------------ MDF-e
_WSDL_MDFE = "http://www.portalfiscal.inf.br/mdfe/wsdl"
_SCHEMAS_MDFE = "src/notasbr/schemas/mdfe-3.00"

MDFE_STATUS = ServicoSoap(
    nome="mdfe.status",
    documento="MDF-e",
    servico_ws="MDFeStatusServico",
    metodo="mdfeStatusServicoMDF",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_MDFE}/MDFeStatusServico",
    elemento_dados="mdfeDadosMsg",
    acao=f"{_WSDL_MDFE}/MDFeStatusServico/mdfeStatusServicoMDF",
    retorno_fiscal=f"{{{NS_MDFE}}}retConsStatServMDFe",
    retornos_envelope=(("mdfeStatusServicoMDFResult",), ("mdfeResultMsg",)),
    fonte_envelope=_ENVELOPE_MDFE,
    fonte_servico=Fonte(
        Procedencia.OFICIAL,
        "MOC MDF-e 3.00b §4.5 ('Nome Serviço: MDFeStatusServico', 'Método: mdfeStatusServicoMDF') e WSDL do "
        "SVRS lido com mTLS, transcrito em docs/auditoria_inicial.md §31 (cStat 107 medido)",
        arquivo="docs/auditoria_inicial.md",
        pendencia=f"versionar o WSDL — {_SEM_WSDL}",
    ),
    fonte_retorno=_retorno_asmx_inferido("MDFeStatusServico", "mdfeStatusServicoMDF", "mdfe"),
    fonte_retorno_fiscal=_xsd(
        f"{_SCHEMAS_MDFE}/retConsStatServMDFe_v3.00.xsd", "retConsStatServMDFe"
    ),
)

MDFE_CONSULTA = ServicoSoap(
    nome="mdfe.consulta",
    documento="MDF-e",
    servico_ws="MDFeConsulta",
    metodo="mdfeConsultaMDF",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_MDFE}/MDFeConsulta",
    elemento_dados="mdfeDadosMsg",
    acao=f"{_WSDL_MDFE}/MDFeConsulta/mdfeConsultaMDF",
    retorno_fiscal=f"{{{NS_MDFE}}}retConsSitMDFe",
    retornos_envelope=(("mdfeConsultaMDFResult",), ("mdfeResultMsg",)),
    fonte_envelope=_ENVELOPE_MDFE,
    fonte_servico=Fonte(
        Procedencia.NAO_CONFIRMADO,
        "MOC MDF-e 3.00b §4.3: 'Nome Serviço: MDFeConsulta', 'Método: mdfeConsultaMDF' (oficial); o namespace "
        "http://www.portalfiscal.inf.br/mdfe/wsdl/MDFeConsulta segue a forma que o §3.4.1 do MOC escreve para "
        "a recepção e os eventos, não o WSDL deste serviço",
        pendencia=f"WSDL do MDFeConsulta — {_SEM_WSDL}",
    ),
    fonte_retorno=_retorno_asmx_inferido("MDFeConsulta", "mdfeConsultaMDF", "mdfe"),
    fonte_retorno_fiscal=_xsd(f"{_SCHEMAS_MDFE}/retConsSitMDFe_v3.00.xsd", "retConsSitMDFe"),
)

MDFE_RECEPCAO_SINC = ServicoSoap(
    nome="mdfe.recepcao_sinc",
    documento="MDF-e",
    servico_ws="MDFeRecepcaoSinc",
    metodo="mdfeRecepcao",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_MDFE}/MDFeRecepcaoSinc",
    elemento_dados="mdfeDadosMsg",
    compactado=True,
    acao=f"{_WSDL_MDFE}/MDFeRecepcaoSinc/mdfeRecepcao",
    retorno_fiscal=f"{{{NS_MDFE}}}retMDFe",
    retornos_envelope=(("mdfeRecepcaoResult",), ("mdfeResultMsg",)),
    fonte_envelope=_ENVELOPE_MDFE_RECEPCAO,
    fonte_servico=Fonte(
        Procedencia.OFICIAL,
        'MOC MDF-e 3.00b §3.4.1 (exemplo <mdfeDadosMsg xmlns=".../mdfe/wsdl/MDFeRecepcaoSinc">) e §4.2 '
        "('Nome Serviço: MDFeRecepcaoSinc', 'Método: mdfeRecepcao'); WSDL do SVRS lido com mTLS, "
        "docs/auditoria_inicial.md §37",
    ),
    fonte_retorno=_retorno_asmx_inferido("MDFeRecepcaoSinc", "mdfeRecepcao", "mdfe"),
    fonte_retorno_fiscal=_xsd(f"{_SCHEMAS_MDFE}/retMDFe_v3.00.xsd", "retMDFe"),
)

MDFE_RECEPCAO_EVENTO = ServicoSoap(
    nome="mdfe.recepcao_evento",
    documento="MDF-e",
    servico_ws="MDFeRecepcaoEvento",
    metodo="mdfeRecepcaoEvento",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_MDFE}/MDFeRecepcaoEvento",
    elemento_dados="mdfeDadosMsg",
    acao=f"{_WSDL_MDFE}/MDFeRecepcaoEvento/mdfeRecepcaoEvento",
    retorno_fiscal=f"{{{NS_MDFE}}}retEventoMDFe",
    retornos_envelope=(("mdfeRecepcaoEventoResult",), ("mdfeResultMsg",)),
    fonte_envelope=_ENVELOPE_MDFE,
    fonte_servico=Fonte(
        Procedencia.OFICIAL,
        'MOC MDF-e 3.00b §3.4.1 (exemplo <mdfeDadosMsg xmlns=".../mdfe/wsdl/MDFeRecepcaoEvento">) e §5 '
        "('Nome Serviço: MDFeRecepcaoEvento', 'Método: mdfeRecepcaoEvento')",
    ),
    fonte_retorno=_retorno_asmx_inferido("MDFeRecepcaoEvento", "mdfeRecepcaoEvento", "mdfe"),
    fonte_retorno_fiscal=_xsd(f"{_SCHEMAS_MDFE}/retEventoMDFe_v3.00.xsd", "retEventoMDFe"),
)

MDFE_CONS_NAO_ENC = ServicoSoap(
    nome="mdfe.consulta_nao_encerrados",
    documento="MDF-e",
    servico_ws="MDFeConsNaoEnc",
    metodo="mdfeConsNaoEnc",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_MDFE}/MDFeConsNaoEnc",
    elemento_dados="mdfeDadosMsg",
    acao=f"{_WSDL_MDFE}/MDFeConsNaoEnc/mdfeConsNaoEnc",
    retorno_fiscal=f"{{{NS_MDFE}}}retConsMDFeNaoEnc",
    retornos_envelope=(("mdfeConsNaoEncResult",), ("mdfeResultMsg",)),
    fonte_envelope=Fonte(
        Procedencia.OFICIAL,
        "MOC MDF-e 3.00b, Visão Geral, §3.2.2 (SOAP 1.2, campo mdfeDadosMsg), §3.4.1 (SOAP Header descontinuado) "
        "e §4.4 ('XML sem compactação')",
    ),
    fonte_servico=Fonte(
        Procedencia.NAO_CONFIRMADO,
        "MOC MDF-e 3.00b §4.4: 'Nome Serviço: MDFeConsNaoEnc', 'Método: mdfeConsNaoEnc' (oficial); o namespace "
        "http://www.portalfiscal.inf.br/mdfe/wsdl/MDFeConsNaoEnc e a action <namespace>/<método> seguem a forma "
        "dos demais serviços do MDF-e, não o WSDL deste serviço",
        pendencia=f"WSDL do MDFeConsNaoEnc — {_SEM_WSDL}",
    ),
    fonte_retorno=_retorno_asmx_inferido("MDFeConsNaoEnc", "mdfeConsNaoEnc", "mdfe"),
    fonte_retorno_fiscal=_xsd(f"{_SCHEMAS_MDFE}/retConsMDFeNaoEnc_v3.00.xsd", "retConsMDFeNaoEnc"),
)

#: NT MDF-e 2015.002 v1.03 §2.1.2 e §2.1.7 pedem o `mdfeCabecMsg` (cUF, versaoDados) no SOAP Header; o grupo C de
#: validações dele "deverá ser descontinuado em futura versão" (mesma NT, grupo C das regras de validação) e o MOC MDF-e 3.00b §3.4.1, posterior,
#: o descontinuou: "recomenda-se que o emitente não envie esses dados". Vale o MOC: sem Header, como os demais.
MDFE_DISTRIBUICAO_DFE = ServicoSoap(
    nome="mdfe.distribuicao_dfe",
    documento="MDF-e (Ambiente Nacional)",
    servico_ws="MDFeDistribuicaoDFe",
    metodo="mdfeDistDFeInteresse",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_MDFE}/MDFeDistribuicaoDFe",
    elemento_dados="mdfeDadosMsg",
    acao=f"{_WSDL_MDFE}/MDFeDistribuicaoDFe/mdfeDistDFeInteresse",
    retorno_fiscal=f"{{{NS_MDFE}}}retDistDFeInt",
    retornos_envelope=(
        ("mdfeDistribuicaoDFeResult",),
        ("mdfeDistDFeInteresseResult",),
        ("mdfeResultMsg",),
    ),
    fonte_envelope=Fonte(
        Procedencia.OFICIAL,
        "NT MDF-e 2015.002 v1.03 §2.1.2 (SOAP 1.2, document/literal, campo mdfeDadosMsg direto no Body) e MOC "
        "MDF-e 3.00b §3.4.1 (SOAP Header descontinuado; a NT, anterior, ainda mostra o mdfeCabecMsg)",
    ),
    fonte_servico=Fonte(
        Procedencia.NAO_CONFIRMADO,
        "NT MDF-e 2015.002 v1.03 §2.1.2/§2.1.7 (mdfeDadosMsg no namespace "
        "http://www.portalfiscal.inf.br/mdfe/wsdl/MDFeDistribuicaoDFe) e §3 ('Método: mdfeDistDFeInteresse') são "
        "oficiais; a action <namespace>/<método> segue a forma dos demais serviços, sem WSDL lido",
        pendencia=f"WSDL do MDFeDistribuicaoDFe — {_SEM_WSDL}",
    ),
    fonte_retorno=Fonte(
        Procedencia.NAO_CONFIRMADO,
        "NT MDF-e 2015.002 §2.1.2: exemplo de retorno mdfeDistribuicaoDFeResult (o exemplo o põe no namespace "
        ".../MdfeRecepcao, incoerente com o pedido; aqui vale o namespace do serviço); mdfeDistDFeInteresseResult "
        "e mdfeResultMsg pelos padrões dos demais serviços",
        pendencia=f"WSDL do MDFeDistribuicaoDFe — {_SEM_WSDL}",
    ),
    fonte_retorno_fiscal=_xsd(
        "src/notasbr/schemas/mdfe-distdfe-1.00/retDistDFeInt_v1.00.xsd", "retDistDFeInt"
    ),
)

#: Todas as entradas, na ordem do relatório. O inventário confere que cada uma tem fonte declarada.
SERVICOS: tuple[ServicoSoap, ...] = (
    NFE_AUTORIZACAO,
    NFE_RET_AUTORIZACAO,
    NFE_INUTILIZACAO,
    NFE_CONSULTA_PROTOCOLO,
    NFE_STATUS,
    NFE_RECEPCAO_EVENTO,
    NFE_DISTRIBUICAO_DFE,
    CTE_STATUS,
    CTE_CONSULTA,
    CTE_RECEPCAO_SINC,
    CTE_RECEPCAO_OS,
    CTE_RECEPCAO_EVENTO,
    MDFE_STATUS,
    MDFE_CONSULTA,
    MDFE_RECEPCAO_SINC,
    MDFE_RECEPCAO_EVENTO,
    MDFE_CONS_NAO_ENC,
    MDFE_DISTRIBUICAO_DFE,
)

__all__ = [
    "CTE_CONSULTA",
    "CTE_RECEPCAO_EVENTO",
    "CTE_RECEPCAO_OS",
    "CTE_RECEPCAO_SINC",
    "CTE_STATUS",
    "MDFE_CONSULTA",
    "MDFE_CONS_NAO_ENC",
    "MDFE_DISTRIBUICAO_DFE",
    "MDFE_RECEPCAO_EVENTO",
    "MDFE_RECEPCAO_SINC",
    "MDFE_STATUS",
    "NFE_AUTORIZACAO",
    "NFE_CONSULTA_PROTOCOLO",
    "NFE_DISTRIBUICAO_DFE",
    "NFE_INUTILIZACAO",
    "NFE_RECEPCAO_EVENTO",
    "NFE_RET_AUTORIZACAO",
    "NFE_STATUS",
    "NS_CTE",
    "NS_MDFE",
    "NS_NFE",
    "SERVICOS",
    "Fonte",
    "Procedencia",
    "ServicoSoap",
    "Variacao",
]
