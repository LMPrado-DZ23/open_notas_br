"""Registro único dos serviços SOAP dos autorizadores de NF-e/NFC-e, CT-e, CT-e OS, MDF-e, NF3e e DC-e.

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
o que aceita. Duas, cada uma com a sua fonte:

- **SVRS (NF-e e NFC-e): SOAP 1.1.** Medido em 2026-11 no status de NF-e (`docs/auditoria_inicial.md`, "RESOLVIDO:
  o 215 era SOAP 1.1 e prefixo de namespace"): o SVRS respondeu 215 ao envelope 1.2 e 107 ao 1.1 (ES, SC, TO); a
  SEFAZ-GO exige 1.2. O WSDL do status declara os dois bindings. Nos demais serviços de NF-e do SVRS (mesmos `.asmx`)
  a versão é inferida dessa medição — "não confirmado". CT-e e MDF-e no SVRS foram medidos em 1.2 (1.1 → HTTP 500)
  e não têm esta variação;
- **Bahia (NF-e modelo 55): action.** `[NFe_BA_P]`/`[NFe_BA_H]` do ACBr trazem `SoapAction=SOAP_V4_BA` e nenhuma
  chave de WSDL: a seção `[SOAP_V4_BA]` dá uma action por serviço (só a consulta de protocolo e o evento diferem da
  `[SOAP_V4]`), e o namespace do corpo segue o padrão `[WSDL_V4]` (não existe `[WSDL_V4_BA]`). As URLs 4.00 da BA
  usam os mesmos nomes de serviço do padrão (`NFeConsultaProtocolo4`, `NFeRecepcaoEvento4`). Terceiro.

As seções `[SOAP_V4_SP]`/`[WSDL_V4_SP]` do ACBr **não** são usadas por nenhuma seção de UF (nem a de SP) e por isso
não entram aqui; um teste acusa se isso mudar.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import StrEnum
from urllib.parse import urlsplit

NS_NFE = "http://www.portalfiscal.inf.br/nfe"
NS_CTE = "http://www.portalfiscal.inf.br/cte"
NS_MDFE = "http://www.portalfiscal.inf.br/mdfe"
NS_NF3E = "http://www.portalfiscal.inf.br/nf3e"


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
    """O que um autorizador muda no serviço (action e/ou versão SOAP), escolhido pelo host da URL chamada.

    `fonte` passa a ser a fonte do grupo que a variação troca: `fonte_servico` para a action, `fonte_envelope` para a
    versão SOAP. Campo `None` = o autorizador segue a entrada.
    """

    autorizador: str
    hosts: frozenset[str]
    fonte: Fonte
    acao: str | None = None
    soap_versao: str | None = None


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
                return replace(
                    self,
                    acao=variacao.acao or self.acao,
                    fonte_servico=variacao.fonte if variacao.acao else self.fonte_servico,
                    soap_versao=variacao.soap_versao or self.soap_versao,
                    fonte_envelope=variacao.fonte if variacao.soap_versao else self.fonte_envelope,
                    variacoes=(),
                )
        return self


# ------------------------------------------------------------------------------------------------ fontes
_ACBR_NFE = "data/fontes/ACBrNFeServicos.ini"
#: URL do WSDL oficial do status no SVRS (homologação), só o endereço.
_URL_WSDL_STATUS_SVRS = (
    "https://nfe-homologacao.svrs.rs.gov.br/ws/NfeStatusServico/NfeStatusServico4.asmx?wsdl"
)
#: Como o WSDL foi obtido. A cópia versionada fica nos fixtures de teste, que a leem de forma programática; código de
#: runtime não cita caminho de teste.
_CAPTURA_WSDL_STATUS_SVRS = "obtido com mTLS em 2026-11-26, cópia versionada nos fixtures de teste"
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
    "MOC CT-e 4.00, Visão Geral, §3.2.2 (SOAP 1.2, cteDadosMsg), §3.4.1 (recepção compactada em GZip convertido "
    "para Base64 — o MOC a define para CT-e, CT-e OS e GTV-e, e a NT CT-e 2024.002 §2 para o CT-e Simplificado; este registro "
    "implementa todas menos a GTV-e) e "
    "histórico 4.00a (eliminação do SOAP Header)",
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


def _fonte_ba(chave: str) -> Fonte:
    return Fonte(
        Procedencia.TERCEIRO,
        f"ACBr, {_ACBR_NFE}: [SOAP_V4_BA], chave {chave} (a seção é referida por SoapAction=SOAP_V4_BA em "
        "[NFe_BA_P] e [NFe_BA_H]); o namespace do corpo segue [WSDL_V4], porque as seções da BA não têm chave de "
        "WSDL e não existe [WSDL_V4_BA]",
        arquivo=_ACBR_NFE,
        pendencia=f"WSDL do autorizador da Bahia — {_SEM_WSDL}",
    )


#: Hosts de NF-e e NFC-e do SVRS nas seções [NFe_SVRS_P/H] e [NFCe_SVRS_P/H] do ACBr (URLs 4.00, sem o cadastro).
_HOSTS_SVRS_NFE = frozenset(
    {
        "nfe.svrs.rs.gov.br",
        "nfe-homologacao.svrs.rs.gov.br",
        "nfce.svrs.rs.gov.br",
        "nfce-homologacao.svrs.rs.gov.br",
    }
)
_MEDICAO_SVRS_11 = (
    "medição com o código do projeto em 2026-11, docs/auditoria_inicial.md 'RESOLVIDO: o 215 era SOAP 1.1 e "
    "prefixo de namespace': o SVRS respondeu cStat 215 ao envelope SOAP 1.2 e cStat 107 ao 1.1 (Content-Type "
    "text/xml + SOAPAction) no NFeStatusServico4 (ES, SC, TO); o WSDL do status declara soap:binding e "
    "soap12:binding"
)


def _svrs_soap_11(medido: bool) -> Variacao:
    fonte = (
        Fonte(Procedencia.OFICIAL, _MEDICAO_SVRS_11, arquivo="docs/auditoria_inicial.md")
        if medido
        else Fonte(
            Procedencia.NAO_CONFIRMADO,
            f"inferido do status no mesmo servidor .asmx do SVRS — {_MEDICAO_SVRS_11}",
            arquivo="docs/auditoria_inicial.md",
            pendencia="medir este serviço no SVRS em 1.1 e 1.2 (exige credenciamento e certificado)",
        )
    )
    return Variacao(autorizador="SVRS", hosts=_HOSTS_SVRS_NFE, fonte=fonte, soap_versao="1.1")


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
    variacoes=(_svrs_soap_11(medido=False),),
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
    variacoes=(_svrs_soap_11(medido=False),),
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
    variacoes=(_svrs_soap_11(medido=False),),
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
        _svrs_soap_11(medido=False),
        Variacao(
            autorizador="BA",
            hosts=_HOSTS_BA,
            acao=f"{_WSDL_NFE}/NFeConsulta4/nfeConsultaNF",
            fonte=_fonte_ba("NFeConsultaProtocolo_4.00"),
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
        f"tns:nfeDadosMsg — {_URL_WSDL_STATUS_SVRS} ({_CAPTURA_WSDL_STATUS_SVRS}); o MOC 7.0 §5.5 chama o método "
        "de 'nfeStatusServico'",
    ),
    fonte_retorno=Fonte(
        Procedencia.OFICIAL,
        f"WSDL oficial do SVRS: parte de saída tns:nfeResultMsg — {_URL_WSDL_STATUS_SVRS} "
        f"({_CAPTURA_WSDL_STATUS_SVRS}); confirmado pela "
        "resposta real da SEFAZ-GO ao status em homologação, 2026-11-26 (evidência versionada nos fixtures)",
    ),
    fonte_retorno_fiscal=_xsd(
        "src/notasbr/schemas/nfe-4.00/retConsStatServ_v4.00.xsd", "retConsStatServ"
    ),
    variacoes=(_svrs_soap_11(medido=True),),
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
        _svrs_soap_11(medido=False),
        Variacao(
            autorizador="BA",
            hosts=_HOSTS_BA,
            acao=f"{_WSDL_NFE}/NFeRecepcaoEvento4/nfeRecepcaoEventoNF",
            fonte=_fonte_ba("RecepcaoEvento_4.00"),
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

CTE_RECEPCAO_SIMP = ServicoSoap(
    nome="ctesimp.recepcao",
    documento="CT-e Simplificado",
    servico_ws="CTeRecepcaoSimpV4",
    metodo="cteRecepcaoSimp",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_CTE}/CTeRecepcaoSimpV4",
    elemento_dados="cteDadosMsg",
    compactado=True,
    acao=f"{_WSDL_CTE}/CTeRecepcaoSimpV4/cteRecepcaoSimp",
    retorno_fiscal=f"{{{NS_CTE}}}retCTeSimp",
    retornos_envelope=(("cteRecepcaoSimpResult",), ("cteResultMsg",)),
    fonte_envelope=_ENVELOPE_CTE_RECEPCAO,
    fonte_servico=Fonte(
        Procedencia.NAO_CONFIRMADO,
        "NT CT-e 2024.002 v1.05 §2: 'Nome Serviço: CTeRecepcaoSimpV4', 'Método: cteRecepcaoSimp', 'Compactada "
        "utilizando GZip (Base64)' (oficial; o V4 no nome é a correção da v1.04); o namespace "
        "http://www.portalfiscal.inf.br/cte/wsdl/CTeRecepcaoSimpV4 segue a forma dos WSDL de CT-e 4.00 lidos com "
        "mTLS (status, consulta e recepção síncrona, docs/auditoria_inicial.md §31 e §37), não o WSDL deste serviço",
        pendencia=f"WSDL do CTeRecepcaoSimpV4 — {_SEM_WSDL}",
    ),
    fonte_retorno=_retorno_asmx_inferido("CTeRecepcaoSimpV4", "cteRecepcaoSimp", "cte"),
    fonte_retorno_fiscal=_xsd(f"{_SCHEMAS_CTE}/retCTeSimp_v4.00.xsd", "retCTeSimp"),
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

#: Distribuição de DF-e de interesse dos atores do CT-e, no Ambiente Nacional do CT-e (NT CT-e 2015.002 v1.00a).
#: A NT fixa serviço, método e processo; **não** mostra o envelope, e o WSDL do AN exige certificado de cliente.
#: A forma de dois níveis (`cteDistDFeInteresse` contendo `cteDadosMsg`, retorno em
#: `cteDistDFeInteresseResponse/cteDistDFeInteresseResult`) é a do serviço irmão do mesmo Ambiente Nacional, o
#: `NFeDistribuicaoDFe` (mesmo método `<doc>DistDFeInteresse`, mesmo `.asmx` de AN), não a do MDF-e, que é da SVRS.
CTE_DISTRIBUICAO_DFE = ServicoSoap(
    nome="cte.distribuicao_dfe",
    documento="CT-e (Ambiente Nacional)",
    servico_ws="CTeDistribuicaoDFe",
    metodo="cteDistDFeInteresse",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_CTE}/CTeDistribuicaoDFe",
    elemento_dados="cteDadosMsg",
    elemento_operacao="cteDistDFeInteresse",
    acao=f"{_WSDL_CTE}/CTeDistribuicaoDFe/cteDistDFeInteresse",
    retorno_fiscal=f"{{{NS_CTE}}}retDistDFeInt",
    retornos_envelope=(
        ("cteDistDFeInteresseResponse", "cteDistDFeInteresseResult"),
        ("cteDistDFeInteresseResult",),
    ),
    fonte_envelope=_ENVELOPE_CTE,
    fonte_servico=Fonte(
        Procedencia.NAO_CONFIRMADO,
        "NT CT-e 2015.002 v1.00a §2 ('Web Service CTeDistribuicaoDFe', 'Método: cteDistDFeInteresse', processo "
        "síncrono) é oficial; o namespace http://www.portalfiscal.inf.br/cte/wsdl/CTeDistribuicaoDFe e a operação "
        "cteDistDFeInteresse contendo cteDadosMsg seguem o NFeDistribuicaoDFe do mesmo Ambiente Nacional, sem "
        "WSDL lido (cópia da NT em sources/oficiais/cte-distdfe-2026-12-13, sha256 no sources/manifest.yaml)",
        pendencia=f"WSDL do CTeDistribuicaoDFe — {_SEM_WSDL}",
    ),
    fonte_retorno=Fonte(
        Procedencia.NAO_CONFIRMADO,
        "cteDistDFeInteresseResponse/cteDistDFeInteresseResult pelo padrão do NFeDistribuicaoDFe do mesmo "
        "Ambiente Nacional (e cteDistDFeInteresseResult direto, padrão dos .asmx de CT-e); a raiz fiscal e o "
        "namespace do serviço continuam conferidos à risca",
        pendencia=f"WSDL do CTeDistribuicaoDFe — {_SEM_WSDL}",
    ),
    fonte_retorno_fiscal=_xsd(
        "src/notasbr/schemas/cte-distdfe-1.00/retDistDFeInt_v1.00.xsd", "retDistDFeInt"
    ),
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

# ------------------------------------------------------------------------------------------------ BP-e
#: MOC BP-e 1.00b, Visão Geral (`sources/oficiais/insumos-2026-12-03/bpe/manuais/`): §3.2 ("SOAP versão 1.2",
#: "Document/Literal", "campo bpeDadosMsg", resposta "através do campo bpeResultMsg", e o exemplo
#: <bpeDadosMsg xmlns="http://www.portalfiscal.inf.br/bpe/wsdl/BPeRecepcao">) e §3.4 (recepção em GZip + Base64;
#: consulta, recepção de eventos e status em XML puro, com o exemplo .../bpe/wsdl/BPeRecepcaoEvento; "A área referente
#: ao SOAP Header não deverá ser informada").
NS_BPE = "http://www.portalfiscal.inf.br/bpe"
_WSDL_BPE = "http://www.portalfiscal.inf.br/bpe/wsdl"
_SCHEMAS_BPE = "src/notasbr/schemas/bpe-1.00"
_MOC_BPE = "sources/oficiais/insumos-2026-12-03/bpe/manuais/MOC-BPe-VisaoGeral-v1.00b.pdf"
_SEM_WSDL_BPE = (
    "o WSDL fica nos hosts dos autorizadores, atrás de TLS com certificado de cliente, e este lote não contata "
    "autorizador (sources/manifest.yaml, nao_encontrado)"
)
_ENVELOPE_BPE = Fonte(
    Procedencia.OFICIAL,
    "MOC BP-e 1.00b, Visão Geral, §3.2 (SOAP 1.2, document/literal, bpeDadosMsg) e §3.4 (XML sem compactação na "
    "consulta, nos eventos e no status; sem SOAP Header)",
    arquivo=_MOC_BPE,
)
_ENVELOPE_BPE_RECEPCAO = Fonte(
    Procedencia.OFICIAL,
    "MOC BP-e 1.00b, Visão Geral, §3.4 e §4.1 (recepção 'Compactada utilizando GZip (Base64)', SOAP 1.2, "
    "bpeDadosMsg, sem SOAP Header)",
    arquivo=_MOC_BPE,
)
_RETORNO_BPE = Fonte(
    Procedencia.OFICIAL,
    "MOC BP-e 1.00b, Visão Geral, §3.2: 'A resposta do processamento [...] será realizada através de uma mensagem "
    "XML através do campo bpeResultMsg'",
    arquivo=_MOC_BPE,
)


def _servico_bpe(servico_ws: str, metodo: str, secao: str, *, exemplo_no_moc: bool) -> Fonte:
    """Fonte do namespace/método/action: oficial onde o MOC mostra o namespace; inferido nos demais."""
    base = f"MOC BP-e 1.00b {secao}: 'Método: {metodo}' e o serviço {servico_ws} da página oficial de serviços"
    if exemplo_no_moc:
        texto = (
            f"{base}; o namespace {_WSDL_BPE}/{servico_ws} é o do exemplo do §3.2/§3.4 (oficiais); a action "
            "<namespace>/<método> segue a forma dos demais DF-e, sem WSDL lido"
        )
    else:
        texto = (
            f"{base} (oficiais); o namespace {_WSDL_BPE}/{servico_ws} segue a forma que o §3.2/§3.4 escreve para a "
            "recepção e os eventos, e a action <namespace>/<método> a dos demais DF-e"
        )
    return Fonte(
        Procedencia.NAO_CONFIRMADO,
        texto,
        arquivo=_MOC_BPE,
        pendencia=f"WSDL do {servico_ws} — {_SEM_WSDL_BPE}",
    )


_NT_BPE_TM = "sources/oficiais/bpe-nts-2026-12-15/BPe_NT-2020.002-BPeTM_v1.01.pdf"
_NT_BPE_TA = "sources/oficiais/insumos-2026-12-03/bpe/notas-tecnicas/BP-e-TA-NT-BP-e-TA-NT-2025-002-RTC-v2.00.pdf"


def _servico_variante(servico_ws: str, metodo: str, nota: str, arquivo: str) -> Fonte:
    """Fonte do serviço de recepção do BP-e TM e do TA: a NT dá o método e o formato; o WSDL não foi lido."""
    return Fonte(
        Procedencia.NAO_CONFIRMADO,
        f"{nota}: 'Método: {metodo}', processo síncrono, área de dados 'Compactada utilizando GZip (Base64)' e o "
        f"serviço {servico_ws} da página oficial de serviços (oficiais); o namespace {_WSDL_BPE}/{servico_ws} segue a "
        "forma que o MOC §3.2/§3.4 escreve para a recepção, e a action <namespace>/<método> a dos demais DF-e",
        arquivo=arquivo,
        pendencia=f"WSDL do {servico_ws} — {_SEM_WSDL_BPE}",
    )


def _bpe(
    nome: str,
    servico_ws: str,
    metodo: str,
    retorno: str,
    secao: str,
    *,
    recepcao: bool = False,
    fonte_variante: Fonte | None = None,
    documento: str = "BP-e",
) -> ServicoSoap:
    return ServicoSoap(
        nome=nome,
        documento=documento,
        servico_ws=servico_ws,
        metodo=metodo,
        soap_versao="1.2",
        ns_servico=f"{_WSDL_BPE}/{servico_ws}",
        elemento_dados="bpeDadosMsg",
        compactado=recepcao,
        acao=f"{_WSDL_BPE}/{servico_ws}/{metodo}",
        retorno_fiscal=f"{{{NS_BPE}}}{retorno}",
        retornos_envelope=(("bpeResultMsg",), (f"{metodo}Result",)),
        fonte_envelope=_ENVELOPE_BPE_RECEPCAO if recepcao else _ENVELOPE_BPE,
        fonte_servico=fonte_variante
        or _servico_bpe(
            servico_ws,
            metodo,
            secao,
            exemplo_no_moc=servico_ws in ("BPeRecepcao", "BPeRecepcaoEvento"),
        ),
        fonte_retorno=_RETORNO_BPE,
        fonte_retorno_fiscal=_xsd(f"{_SCHEMAS_BPE}/{retorno}_v1.00.xsd", retorno),
    )


BPE_RECEPCAO = _bpe("bpe.recepcao", "BPeRecepcao", "bpeRecepcao", "retBPe", "§4.1", recepcao=True)
BPE_CONSULTA = _bpe("bpe.consulta", "BPeConsulta", "bpeConsultaBP", "retConsSitBPe", "§4.2")
BPE_STATUS = _bpe(
    "bpe.status", "BPeStatusServico", "bpeStatusServicoBP", "retConsStatServBPe", "§4.3"
)
BPE_RECEPCAO_EVENTO = _bpe(
    "bpe.recepcao_evento", "BPeRecepcaoEvento", "bpeRecepcaoEvento", "retEventoBPe", "§6"
)
BPE_RECEPCAO_TM = _bpe(
    "bpe.recepcao_tm",
    "BPeRecepcaoTM",
    "bpeRecepcaoTM",
    "retBPe",
    "",
    recepcao=True,
    fonte_variante=_servico_variante(
        "BPeRecepcaoTM", "bpeRecepcaoTM", "NT BP-e 2020.002 v1.01 §1", _NT_BPE_TM
    ),
    documento="BP-e TM",
)
BPE_RECEPCAO_TA = _bpe(
    "bpe.recepcao_ta",
    "BPeRecepcaoTA",
    "bpeRecepcaoTA",
    "retBPe",
    "",
    recepcao=True,
    fonte_variante=_servico_variante(
        "BPeRecepcaoTA", "bpeRecepcaoTA", "NT BP-e TA 2025.002 v2.00 §4.1", _NT_BPE_TA
    ),
    documento="BP-e TA",
)

# ------------------------------------------------------------------------------------------------ NFCom
#: MOC NFCom 1.00a, Visão Geral (`sources/oficiais/nfcom-2026-12-13/`): §3.2.2 ("SOAP versão 1.2",
#: "Document/Literal", "campo NFComDadosMsg", resposta "através do campo NFComResultMsg") e §3.4.1 (recepção em GZip
#: + Base64; consulta, eventos e status em XML puro; "A área referente ao SOAP Header não deverá ser informada").
#: Os exemplos do §3.4.1 escrevem o namespace dos serviços de recepção e de eventos como
#: http://www.portalfiscal.inf.br/NFCom/wsdl/<serviço>, com "NFCom" maiúsculo — o do leiaute é "nfcom". Vale o
#: exemplo, que é o único documento oficial do envelope; o WSDL (que confirmaria) exige certificado de cliente.
NS_NFCOM = "http://www.portalfiscal.inf.br/nfcom"
_WSDL_NFCOM = "http://www.portalfiscal.inf.br/NFCom/wsdl"
_SCHEMAS_NFCOM = "src/notasbr/schemas/nfcom-1.00"
_MOC_NFCOM = "sources/oficiais/nfcom-2026-12-13/MOC_NFCOM_VisaoGeral_v1.00a.pdf"
_SEM_WSDL_NFCOM = (
    "o WSDL fica nos hosts dos autorizadores, atrás de TLS com certificado de cliente, e este lote não contata "
    "autorizador (sources/manifest.yaml, nao_encontrado)"
)
_ENVELOPE_NFCOM = Fonte(
    Procedencia.OFICIAL,
    "MOC NFCom 1.00a, Visão Geral, §3.2.2 (SOAP 1.2, document/literal, NFComDadosMsg) e §3.4.1 (XML sem "
    "compactação na consulta, nos eventos e no status; sem SOAP Header)",
    arquivo=_MOC_NFCOM,
)
_ENVELOPE_NFCOM_RECEPCAO = Fonte(
    Procedencia.OFICIAL,
    "MOC NFCom 1.00a, Visão Geral, §3.4.1 e §4.2 (recepção 'Compactada utilizando GZip (Base64)', SOAP 1.2, "
    "NFComDadosMsg, sem SOAP Header)",
    arquivo=_MOC_NFCOM,
)
_RETORNO_NFCOM = Fonte(
    Procedencia.OFICIAL,
    "MOC NFCom 1.00a, Visão Geral, §3.2.2: 'A resposta [...] será realizada através de uma mensagem XML através "
    "do campo NFComResultMsg'",
    arquivo=_MOC_NFCOM,
)


def _servico_nfcom(servico_ws: str, metodo: str, secao: str, *, exemplo_no_moc: bool) -> Fonte:
    """Fonte do namespace/método/action: oficial onde o §3.4.1 mostra o namespace; inferido nos demais."""
    if exemplo_no_moc:
        return Fonte(
            Procedencia.NAO_CONFIRMADO,
            f"MOC NFCom 1.00a {secao}: 'Nome Serviço: {servico_ws}', 'Método: {metodo}' e o exemplo "
            f'<NFComDadosMsg xmlns="{_WSDL_NFCOM}/{servico_ws}"> do §3.4.1 (oficiais); a action '
            "<namespace>/<método> segue a forma dos demais DF-e, sem WSDL lido",
            arquivo=_MOC_NFCOM,
            pendencia=f"WSDL do {servico_ws} — {_SEM_WSDL_NFCOM}",
        )
    return Fonte(
        Procedencia.NAO_CONFIRMADO,
        f"MOC NFCom 1.00a {secao}: 'Nome Serviço: {servico_ws}', 'Método: {metodo}' (oficial); o namespace "
        f"{_WSDL_NFCOM}/{servico_ws} segue a forma que o §3.4.1 escreve para a recepção e os eventos, e a action "
        "<namespace>/<método> a dos demais DF-e",
        arquivo=_MOC_NFCOM,
        pendencia=f"WSDL do {servico_ws} — {_SEM_WSDL_NFCOM}",
    )


def _nfcom(
    nome: str, servico_ws: str, metodo: str, retorno: str, secao: str, *, recepcao: bool = False
) -> ServicoSoap:
    return ServicoSoap(
        nome=nome,
        documento="NFCom",
        servico_ws=servico_ws,
        metodo=metodo,
        soap_versao="1.2",
        ns_servico=f"{_WSDL_NFCOM}/{servico_ws}",
        elemento_dados="NFComDadosMsg",
        compactado=recepcao,
        acao=f"{_WSDL_NFCOM}/{servico_ws}/{metodo}",
        retorno_fiscal=f"{{{NS_NFCOM}}}{retorno}",
        retornos_envelope=(("NFComResultMsg",), (f"{metodo}Result",)),
        fonte_envelope=_ENVELOPE_NFCOM_RECEPCAO if recepcao else _ENVELOPE_NFCOM,
        fonte_servico=_servico_nfcom(
            servico_ws,
            metodo,
            secao,
            exemplo_no_moc=servico_ws in ("NFComRecepcao", "NFComRecepcaoEvento"),
        ),
        fonte_retorno=_RETORNO_NFCOM,
        fonte_retorno_fiscal=_xsd(f"{_SCHEMAS_NFCOM}/{retorno}_v1.00.xsd", retorno),
    )


NFCOM_RECEPCAO = _nfcom(
    "nfcom.recepcao", "NFComRecepcao", "nfcomRecepcao", "retNFCom", "§4.2", recepcao=True
)
NFCOM_CONSULTA = _nfcom(
    "nfcom.consulta", "NFComConsulta", "nfcomConsultaNF", "retConsSitNFCom", "§4.3"
)
NFCOM_RECEPCAO_EVENTO = _nfcom(
    "nfcom.recepcao_evento", "NFComRecepcaoEvento", "nfcomRecepcaoEvento", "retEventoNFCom", "§5"
)
NFCOM_STATUS = _nfcom(
    "nfcom.status_servico",
    "NFComStatusServico",
    "nfcomStatusServicoNF",
    "retConsStatServNFCom",
    "§4.4",
)

# ------------------------------------------------------------------------------------------ NFAg e NFGás
#: MOC NFAg 1.00l e MOC NFGas 1.00g, Visão Geral (`sources/oficiais/insumos-2026-12-03/{nfag,nfgas}/manuais/`):
#: §3.2.2 ("SOAP versão 1.2", "Document/Literal", mensagem "através do campo nfagDadosMsg"/"nfgasDadosMsg" e
#: resposta "através do campo nfagResultMsg"/"nfgasResultMsg") e §3.4.1 (recepção em GZip + Base64; consulta,
#: eventos e status em XML puro; sem SOAP Header). Diferente da NFCom, o elemento de dados começa em minúsculo e o
#: namespace dos exemplos do §3.4.1 usa o nome do documento com maiúsculas (".../NFAg/wsdl/NFAgRecepcao"). Os
#: métodos são os de "Nome Serviço"/"Método" de §4.2 a §4.4 e §5 de cada MOC.
_SEM_WSDL_SVRS = (
    "o WSDL fica no host da SVRS, atrás de TLS com certificado de cliente, e este lote não contata o autorizador "
    "(sources/manifest.yaml, nao_encontrado)"
)


@dataclass(frozen=True, slots=True)
class _DocumentoSvrs:
    documento: str
    radical: str
    ns: str
    moc: str
    rotulo_moc: str
    pasta: str


def _svrs(
    doc: _DocumentoSvrs,
    *,
    nome: str,
    servico_ws: str,
    metodo: str,
    retorno: str,
    secao: str,
    recepcao: bool = False,
) -> ServicoSoap:
    """Entrada do registro de um serviço da NFAg ou da NFGás (o mesmo desenho, com o radical do documento)."""
    documento, radical, ns, moc, rotulo_moc, pasta = (
        doc.documento,
        doc.radical,
        doc.ns,
        doc.moc,
        doc.rotulo_moc,
        doc.pasta,
    )
    wsdl = f"http://www.portalfiscal.inf.br/{radical}/wsdl"
    minusculo = radical.lower()
    envelope = Fonte(
        Procedencia.OFICIAL,
        f"{rotulo_moc}, Visão Geral, §3.2.2 (SOAP 1.2, document/literal, {minusculo}DadosMsg) e §3.4.1 "
        + (
            "(recepção 'compactada no padrão GZip [...] convertido para Base64', sem SOAP Header)"
            if recepcao
            else "(XML sem compactação na consulta, nos eventos e no status; sem SOAP Header)"
        ),
        arquivo=moc,
    )
    exemplo = servico_ws in (f"{radical}Recepcao", f"{radical}RecepcaoEvento")
    servico = Fonte(
        Procedencia.NAO_CONFIRMADO,
        f"{rotulo_moc} {secao}: 'Nome Serviço: {servico_ws}', 'Método: {metodo}' (oficial); "
        + (
            f'o namespace é o do exemplo <{minusculo}DadosMsg xmlns="{wsdl}/{servico_ws}"> do §3.4.1'
            if exemplo
            else f"o namespace {wsdl}/{servico_ws} segue a forma que o §3.4.1 escreve para a recepção e os eventos"
        )
        + "; a action <namespace>/<método> segue a forma dos demais DF-e, sem WSDL lido",
        arquivo=moc,
        pendencia=f"WSDL do {servico_ws} — {_SEM_WSDL_SVRS}",
    )
    return ServicoSoap(
        nome=nome,
        documento=documento,
        servico_ws=servico_ws,
        metodo=metodo,
        soap_versao="1.2",
        ns_servico=f"{wsdl}/{servico_ws}",
        elemento_dados=f"{minusculo}DadosMsg",
        compactado=recepcao,
        acao=f"{wsdl}/{servico_ws}/{metodo}",
        retorno_fiscal=f"{{{ns}}}{retorno}",
        retornos_envelope=((f"{minusculo}ResultMsg",), (f"{metodo}Result",)),
        fonte_envelope=envelope,
        fonte_servico=servico,
        fonte_retorno=Fonte(
            Procedencia.OFICIAL,
            f"{rotulo_moc}, Visão Geral, §3.2.2: a resposta vem 'através do campo {minusculo}ResultMsg'",
            arquivo=moc,
        ),
        fonte_retorno_fiscal=_xsd(f"src/notasbr/schemas/{pasta}/{retorno}_v1.00.xsd", retorno),
    )


NS_NFAG = "http://www.portalfiscal.inf.br/nfag"
_NFAG = _DocumentoSvrs(
    documento="NFAg",
    radical="NFAg",
    ns=NS_NFAG,
    moc="sources/oficiais/insumos-2026-12-03/nfag/manuais/MOC-da-NFAg-Viso-Geral-v.1.00l.pdf",
    rotulo_moc="MOC NFAg 1.00l",
    pasta="nfag-1.00",
)
NFAG_RECEPCAO = _svrs(
    _NFAG,
    nome="nfag.recepcao",
    servico_ws="NFAgRecepcao",
    metodo="NFAgRecepcao",
    retorno="retNFAg",
    secao="§4.2",
    recepcao=True,
)
NFAG_CONSULTA = _svrs(
    _NFAG,
    nome="nfag.consulta",
    servico_ws="NFAgConsulta",
    metodo="NFAgConsultaNF",
    retorno="retConsSitNFAg",
    secao="§4.3",
)
NFAG_STATUS = _svrs(
    _NFAG,
    nome="nfag.status",
    servico_ws="NFAgStatusServico",
    metodo="NFAgStatusServicoNF",
    retorno="retConsStatServNFAg",
    secao="§4.4",
)
NFAG_RECEPCAO_EVENTO = _svrs(
    _NFAG,
    nome="nfag.recepcao_evento",
    servico_ws="NFAgRecepcaoEvento",
    metodo="NFAgRecepcaoEvento",
    retorno="retEventoNFAg",
    secao="§5",
)

NS_NFGAS = "http://www.portalfiscal.inf.br/nfgas"
_NFGAS = _DocumentoSvrs(
    documento="NFGas",
    radical="NFGas",
    ns=NS_NFGAS,
    moc="sources/oficiais/insumos-2026-12-03/nfgas/manuais/MOC-da-NFGas-Viso-Geral-v.1.00g.pdf",
    rotulo_moc="MOC NFGas 1.00g",
    pasta="nfgas-1.00",
)
NFGAS_RECEPCAO = _svrs(
    _NFGAS,
    nome="nfgas.recepcao",
    servico_ws="NFGasRecepcao",
    metodo="NFGasRecepcao",
    retorno="retNFGas",
    secao="'Serviço de Recepção NFGas' (p. 26)",
    recepcao=True,
)
NFGAS_CONSULTA = _svrs(
    _NFGAS,
    nome="nfgas.consulta",
    servico_ws="NFGasConsulta",
    metodo="NFGasConsultaNF",
    retorno="retConsSitNFGas",
    secao="'Serviço de Consulta Situação da NFGas' (p. 29)",
)
NFGAS_STATUS = _svrs(
    _NFGAS,
    nome="nfgas.status",
    servico_ws="NFGasStatusServico",
    metodo="NFGasStatusServicoNF",
    retorno="retConsStatServNFGas",
    secao="'Serviço de Consulta Status do Serviço de Autorização' (p. 32)",
)
NFGAS_RECEPCAO_EVENTO = _svrs(
    _NFGAS,
    nome="nfgas.recepcao_evento",
    servico_ws="NFGasRecepcaoEvento",
    metodo="NFGasRecepcaoEvento",
    retorno="retEventoNFGas",
    secao="§5 'Sistema de Registro de Eventos' (p. 34)",
)


# ------------------------------------------------------------------------------------------------ NF3e
_WSDL_NF3E = "http://www.portalfiscal.inf.br/nf3e/wsdl"
_SCHEMAS_NF3E = "src/notasbr/schemas/nf3e-1.00"
_SEM_WSDL_NF3E = (
    "o WSDL exige certificado de cliente (mTLS) e não foi lido; sondagem sem certificado em 2026-12-13: HTTP 403 "
    "no .asmx da SVRS, aperto de mão recusado em MG e conexão encerrada em MS (sources/manifest.yaml, "
    "nao_encontrado E17.2)"
)
_ENVELOPE_NF3E = Fonte(
    Procedencia.OFICIAL,
    "MOC NF3e 1.00a, Visão Geral, §3.2 (SOAP 1.2, document/literal, campo nf3eDadosMsg, resposta em "
    "nf3eResultMsg) e §3.4.1 (XML sem compactação nos demais serviços; 'A área referente ao SOAP Header não "
    "deverá ser informada')",
)
_ENVELOPE_NF3E_RECEPCAO = Fonte(
    Procedencia.OFICIAL,
    "MOC NF3e 1.00a, Visão Geral, §3.2 (SOAP 1.2, nf3eDadosMsg) e §3.4.1 (recepção compactada em GZip "
    "convertido para Base64; sem SOAP Header)",
)


def _servico_nf3e(servico_ws: str, metodo: str, secao: str) -> Fonte:
    return Fonte(
        Procedencia.NAO_CONFIRMADO,
        f"MOC NF3e 1.00a, Visão Geral {secao}: 'Nome Serviço: {servico_ws}', 'Método: {metodo}' (oficial); o "
        f"namespace http://www.portalfiscal.inf.br/nf3e/wsdl/{servico_ws} segue a forma do exemplo do §3.4.1 "
        "(.../nf3e/wsdl/<NomeServiço>) e a action <namespace>/<método>, não o WSDL deste serviço",
        pendencia=f"WSDL do {servico_ws} — {_SEM_WSDL_NF3E}",
    )


def _retorno_nf3e(servico_ws: str, metodo: str) -> Fonte:
    return Fonte(
        Procedencia.NAO_CONFIRMADO,
        f"nf3eResultMsg (MOC NF3e 1.00a, Visão Geral §3.2) ou {metodo}Result (padrão medido nos .asmx da SVRS "
        f"para CT-e, docs/auditoria_inicial.md §31) no namespace de {servico_ws}; a raiz fiscal e o namespace do "
        "serviço continuam conferidos à risca",
        pendencia=f"WSDL do {servico_ws} — {_SEM_WSDL_NF3E}",
    )


NF3E_RECEPCAO_SINC = ServicoSoap(
    nome="nf3e.recepcao_sinc",
    documento="NF3e",
    servico_ws="NF3eRecepcaoSinc",
    metodo="nf3eRecepcao",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_NF3E}/NF3eRecepcaoSinc",
    elemento_dados="nf3eDadosMsg",
    compactado=True,
    acao=f"{_WSDL_NF3E}/NF3eRecepcaoSinc/nf3eRecepcao",
    retorno_fiscal=f"{{{NS_NF3E}}}retNF3e",
    retornos_envelope=(("nf3eResultMsg",), ("nf3eRecepcaoResult",)),
    fonte_envelope=_ENVELOPE_NF3E_RECEPCAO,
    fonte_servico=_servico_nf3e("NF3eRecepcaoSinc", "nf3eRecepcao", "§4.3"),
    fonte_retorno=_retorno_nf3e("NF3eRecepcaoSinc", "nf3eRecepcao"),
    fonte_retorno_fiscal=_xsd(f"{_SCHEMAS_NF3E}/retNF3e_v1.00.xsd", "retNF3e"),
)

NF3E_CONSULTA = ServicoSoap(
    nome="nf3e.consulta",
    documento="NF3e",
    servico_ws="NF3eConsulta",
    metodo="nf3eConsultaNF",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_NF3E}/NF3eConsulta",
    elemento_dados="nf3eDadosMsg",
    acao=f"{_WSDL_NF3E}/NF3eConsulta/nf3eConsultaNF",
    retorno_fiscal=f"{{{NS_NF3E}}}retConsSitNF3e",
    retornos_envelope=(("nf3eResultMsg",), ("nf3eConsultaNFResult",)),
    fonte_envelope=_ENVELOPE_NF3E,
    fonte_servico=_servico_nf3e("NF3eConsulta", "nf3eConsultaNF", "§4.5"),
    fonte_retorno=_retorno_nf3e("NF3eConsulta", "nf3eConsultaNF"),
    fonte_retorno_fiscal=_xsd(f"{_SCHEMAS_NF3E}/retConsSitNF3e_v1.00.xsd", "retConsSitNF3e"),
)

NF3E_STATUS = ServicoSoap(
    nome="nf3e.status",
    documento="NF3e",
    servico_ws="NF3eStatusServico",
    metodo="nf3eStatusServicoNF",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_NF3E}/NF3eStatusServico",
    elemento_dados="nf3eDadosMsg",
    acao=f"{_WSDL_NF3E}/NF3eStatusServico/nf3eStatusServicoNF",
    retorno_fiscal=f"{{{NS_NF3E}}}retConsStatServNF3e",
    retornos_envelope=(("nf3eResultMsg",), ("nf3eStatusServicoNFResult",)),
    fonte_envelope=_ENVELOPE_NF3E,
    fonte_servico=_servico_nf3e("NF3eStatusServico", "nf3eStatusServicoNF", "§4.6"),
    fonte_retorno=_retorno_nf3e("NF3eStatusServico", "nf3eStatusServicoNF"),
    fonte_retorno_fiscal=_xsd(
        f"{_SCHEMAS_NF3E}/retConsStatServNF3e_v1.00.xsd", "retConsStatServNF3e"
    ),
)

NF3E_RECEPCAO_EVENTO = ServicoSoap(
    nome="nf3e.recepcao_evento",
    documento="NF3e",
    servico_ws="NF3eRecepcaoEvento",
    metodo="nf3eRecepcaoEvento",
    soap_versao="1.2",
    ns_servico=f"{_WSDL_NF3E}/NF3eRecepcaoEvento",
    elemento_dados="nf3eDadosMsg",
    acao=f"{_WSDL_NF3E}/NF3eRecepcaoEvento/nf3eRecepcaoEvento",
    retorno_fiscal=f"{{{NS_NF3E}}}retEventoNF3e",
    retornos_envelope=(("nf3eResultMsg",), ("nf3eRecepcaoEventoResult",)),
    fonte_envelope=_ENVELOPE_NF3E,
    fonte_servico=Fonte(
        Procedencia.NAO_CONFIRMADO,
        "MOC NF3e 1.00a, Visão Geral §5: 'Nome Serviço: NF3eRecepcaoEvento', 'Método: nf3eRecepcaoEvento' "
        '(oficial); o namespace é o do exemplo do §3.4.1 (<nf3eDadosMsg xmlns=".../nf3e/wsdl/'
        'NF3eRecepcaoEvento">); a action <namespace>/<método> segue a forma dos demais serviços, sem WSDL lido',
        pendencia=f"WSDL do NF3eRecepcaoEvento — {_SEM_WSDL_NF3E}",
    ),
    fonte_retorno=_retorno_nf3e("NF3eRecepcaoEvento", "nf3eRecepcaoEvento"),
    fonte_retorno_fiscal=_xsd(f"{_SCHEMAS_NF3E}/retEventoNF3e_v1.00.xsd", "retEventoNF3e"),
)

# ------------------------------------------------------------------------------------------------ DC-e
#: Manual DC-e, Visão Geral (`sources/oficiais/insumos-2026-12-03/dce/manuais/`): §4.2.2 ("SOAP versão 1.2",
#: "Document/Literal", "parâmetro dceDadosMsg") e §5 (nome de cada serviço e método; serviços síncronos, sem lote). A
#: autorização vai em XML puro: o método compactado `DCeAutorizacaoZip` é "a critério da SEFAZ" (§5.1.1) e não é
#: usado. O namespace do WSDL e o elemento de retorno não estão em fonte nenhuma (ADR 0030, item 5).
NS_DCE = "http://www.portalfiscal.inf.br/dce"
_WSDL_DCE = "http://www.portalfiscal.inf.br/dce/wsdl"
_SCHEMAS_DCE = "src/notasbr/schemas/dce-1.00"
_MANUAL_DCE = "sources/oficiais/insumos-2026-12-03/dce/manuais/Manual-DC-e-Viso-Geral.pdf"
_SEM_WSDL_DCE = (
    "o WSDL fica no host do Ambiente Nacional da DCe, atrás de TLS com certificado de cliente, e este lote não "
    "contata autorizador (sources/manifest.yaml, nao_encontrado)"
)
_ENVELOPE_DCE = Fonte(
    Procedencia.OFICIAL,
    "Manual DC-e, Visão Geral, §4.2.2 (SOAP 1.2, document/literal, parâmetro dceDadosMsg) e §5.1.1 (mensagem sem "
    "compactação no método dceAutorizacao)",
    arquivo=_MANUAL_DCE,
)
_RETORNO_DCE = Fonte(
    Procedencia.NAO_CONFIRMADO,
    "o manual não nomeia o elemento de retorno do envelope: dceResultMsg e <método>Result seguem a forma dos "
    "demais DF-e",
    arquivo=_MANUAL_DCE,
    pendencia=f"WSDL da DC-e — {_SEM_WSDL_DCE}",
)


def _dce(nome: str, servico_ws: str, metodo: str, retorno: str, secao: str) -> ServicoSoap:
    return ServicoSoap(
        nome=nome,
        documento="DC-e",
        servico_ws=servico_ws,
        metodo=metodo,
        soap_versao="1.2",
        ns_servico=f"{_WSDL_DCE}/{servico_ws}",
        elemento_dados="dceDadosMsg",
        acao=f"{_WSDL_DCE}/{servico_ws}/{metodo}",
        retorno_fiscal=f"{{{NS_DCE}}}{retorno}",
        retornos_envelope=(("dceResultMsg",), (f"{metodo}Result",)),
        fonte_envelope=_ENVELOPE_DCE,
        fonte_servico=Fonte(
            Procedencia.NAO_CONFIRMADO,
            f"Manual DC-e, Visão Geral {secao}: serviço {servico_ws}, 'Método: {metodo}' (oficial); o namespace "
            f"{_WSDL_DCE}/{servico_ws} e a action <namespace>/<método> seguem a forma dos demais DF-e",
            arquivo=_MANUAL_DCE,
            pendencia=f"WSDL do {servico_ws} — {_SEM_WSDL_DCE}",
        ),
        fonte_retorno=_RETORNO_DCE,
        fonte_retorno_fiscal=_xsd(f"{_SCHEMAS_DCE}/{retorno}_v1.00.xsd", retorno),
    )


DCE_AUTORIZACAO = _dce("dce.autorizacao", "DCeAutorizacao", "dceAutorizacao", "retDCe", "§5.1")
DCE_CONSULTA = _dce("dce.consulta", "DCeConsulta", "dceConsulta", "retConsSitDCe", "§5.2")
DCE_STATUS = _dce(
    "dce.status", "DCeStatusServico", "dceStatusServico", "retConsStatServDCe", "§5.3"
)
DCE_RECEPCAO_EVENTO = _dce(
    "dce.recepcao_evento", "DCeRecepcaoEvento", "dceRecepcaoEvento", "retEventoDCe", "§5.4"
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
    CTE_RECEPCAO_SIMP,
    CTE_RECEPCAO_EVENTO,
    CTE_DISTRIBUICAO_DFE,
    MDFE_STATUS,
    MDFE_CONSULTA,
    MDFE_RECEPCAO_SINC,
    MDFE_RECEPCAO_EVENTO,
    MDFE_CONS_NAO_ENC,
    MDFE_DISTRIBUICAO_DFE,
    BPE_RECEPCAO,
    BPE_CONSULTA,
    BPE_STATUS,
    BPE_RECEPCAO_EVENTO,
    BPE_RECEPCAO_TM,
    BPE_RECEPCAO_TA,
    NFCOM_RECEPCAO,
    NFCOM_CONSULTA,
    NFCOM_RECEPCAO_EVENTO,
    NFAG_RECEPCAO,
    NFAG_CONSULTA,
    NFAG_STATUS,
    NFAG_RECEPCAO_EVENTO,
    NFGAS_RECEPCAO,
    NFGAS_CONSULTA,
    NFGAS_STATUS,
    NFGAS_RECEPCAO_EVENTO,
    NFCOM_STATUS,
    NF3E_RECEPCAO_SINC,
    NF3E_CONSULTA,
    NF3E_STATUS,
    NF3E_RECEPCAO_EVENTO,
    DCE_AUTORIZACAO,
    DCE_CONSULTA,
    DCE_STATUS,
    DCE_RECEPCAO_EVENTO,
)

__all__ = [
    "BPE_CONSULTA",
    "BPE_RECEPCAO",
    "BPE_RECEPCAO_EVENTO",
    "BPE_RECEPCAO_TA",
    "BPE_RECEPCAO_TM",
    "BPE_STATUS",
    "CTE_CONSULTA",
    "CTE_DISTRIBUICAO_DFE",
    "CTE_RECEPCAO_EVENTO",
    "CTE_RECEPCAO_OS",
    "CTE_RECEPCAO_SIMP",
    "CTE_RECEPCAO_SINC",
    "CTE_STATUS",
    "DCE_AUTORIZACAO",
    "DCE_CONSULTA",
    "DCE_RECEPCAO_EVENTO",
    "DCE_STATUS",
    "MDFE_CONSULTA",
    "MDFE_CONS_NAO_ENC",
    "MDFE_DISTRIBUICAO_DFE",
    "MDFE_RECEPCAO_EVENTO",
    "MDFE_RECEPCAO_SINC",
    "MDFE_STATUS",
    "NF3E_CONSULTA",
    "NF3E_RECEPCAO_EVENTO",
    "NF3E_RECEPCAO_SINC",
    "NF3E_STATUS",
    "NFCOM_CONSULTA",
    "NFCOM_RECEPCAO",
    "NFCOM_RECEPCAO_EVENTO",
    "NFCOM_STATUS",
    "NFE_AUTORIZACAO",
    "NFE_CONSULTA_PROTOCOLO",
    "NFE_DISTRIBUICAO_DFE",
    "NFE_INUTILIZACAO",
    "NFE_RECEPCAO_EVENTO",
    "NFE_RET_AUTORIZACAO",
    "NFE_STATUS",
    "NS_BPE",
    "NS_CTE",
    "NS_DCE",
    "NS_MDFE",
    "NS_NF3E",
    "NS_NFCOM",
    "NS_NFE",
    "SERVICOS",
    "Fonte",
    "Procedencia",
    "ServicoSoap",
    "Variacao",
]
