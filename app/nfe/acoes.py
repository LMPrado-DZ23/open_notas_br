"""`action` (SOAPAction) e versão SOAP dos webservices de NF-e/NFC-e 4.00.

A action não se deduz do leiaute fiscal: vem do WSDL de cada serviço (`soap12:operation soapAction=...`).
Sem ela os endpoints `.asmx` respondem HTTP 500 ao XML correto. Os módulos de CT-e e MDF-e já carregam a
sua (`ACAO`/`SOAP_VERSAO` em `app/cte/*.py` e `app/mdfe/*.py`); a NF-e espalha os serviços por vários
módulos, por isso as actions ficam reunidas aqui, uma por serviço.

**Fontes, conferidas por teste (`tests/test_transporte_mtls.py`)**:

| Serviço | Fonte |
|---|---|
| status | WSDL oficial do SVRS versionado em `tests/fixtures/wsdl/NfeStatusServico4_svrs_homolog.wsdl` |
| demais | `data/fontes/ACBrNFeServicos.ini`, seção `[SOAP_V4]` (padrão nacional) |
| distribuição DF-e | fica em `app/nfe/dfe_servico.py` (`SOAP_ACTION`), corroborada por NFePHP e Zeus DFe.NET |

Limite conhecido (não resolvido aqui): o mesmo arquivo do ACBr registra variações por UF (`[SOAP_V4_SP]`,
`[SOAP_V4_BA]`). O corpo SOAP deste projeto também usa o namespace nacional, então a action segue o mesmo
namespace do corpo; adotar a variação por UF exige mudar o envelope junto, e isso é outro lote.
"""

from __future__ import annotations

_WSDL = "http://www.portalfiscal.inf.br/nfe/wsdl"

#: Versão SOAP usada nos envelopes de NF-e (padrão de `ClienteSefaz.chamar`); o cabeçalho HTTP acompanha.
SOAP_VERSAO = "1.2"

ACAO_AUTORIZACAO = f"{_WSDL}/NFeAutorizacao4/nfeAutorizacaoLote"
ACAO_RET_AUTORIZACAO = f"{_WSDL}/NFeRetAutorizacao4/nfeRetAutorizacaoLote"
ACAO_INUTILIZACAO = f"{_WSDL}/NFeInutilizacao4/nfeInutilizacaoNF"
ACAO_CONSULTA_PROTOCOLO = f"{_WSDL}/NFeConsultaProtocolo4/nfeConsultaNF"
ACAO_STATUS = f"{_WSDL}/NFeStatusServico4/nfeStatusServicoNF"
ACAO_RECEPCAO_EVENTO = f"{_WSDL}/NFeRecepcaoEvento4/nfeRecepcaoEvento"

__all__ = [
    "ACAO_AUTORIZACAO",
    "ACAO_CONSULTA_PROTOCOLO",
    "ACAO_INUTILIZACAO",
    "ACAO_RECEPCAO_EVENTO",
    "ACAO_RET_AUTORIZACAO",
    "ACAO_STATUS",
    "SOAP_VERSAO",
]
