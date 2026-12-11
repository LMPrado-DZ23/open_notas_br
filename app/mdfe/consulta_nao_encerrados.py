"""Consulta de MDF-e não encerrados (`MDFeConsNaoEnc`): pedido, envelope e leitura do retorno.

Tudo daqui vem de três fontes, e nenhuma é a memória:

| O quê | Valor | Onde está fixado |
|---|---|---|
| serviço, método, área de dados | `MDFeConsNaoEnc`, `mdfeConsNaoEnc`, "XML sem compactação" | MOC MDF-e 3.00b §4.4 |
| pedido | `consMDFeNaoEnc` versão 3.00: `tpAmb`, `xServ` = "CONSULTAR NÃO ENCERRADOS", `CNPJ` ou `CPF` | MOC §4.4.1 (EP01-EP06) e `consMDFeNaoEncTiposBasico_v3.00.xsd` |
| retorno | `retConsMDFeNaoEnc`: `tpAmb`, `verAplic`, `cStat`, `xMotivo`, `cUF` e 0-N `infMDFe` (`chMDFe`, `nProt`) | MOC §4.4.2 (ER01-ER10) e o mesmo XSD |
| desfecho | `111` não encerrados localizados (com a relação), `112` nenhum localizado | MOC §4.4.6 |
| regras de negócio | H01 (252), H02 (207), H04 (213 — CNPJ-base do emitente difere do certificado) | MOC §4.4.5 |
| URL | página oficial de serviços do MDF-e (`data/endpoints_mdfe_oficial.json`) | `scripts.extrair_servicos_svrs` |

O envelope é o do `ClienteSefaz` (SOAP 1.2, `mdfeDadosMsg` no namespace do serviço), sem `mdfeCabecMsg`: o MOC
3.00b §3.2.2 e §3.4.1 tornou o SOAP Header opcional e "recomenda-se que o emitente não envie esses dados".

O pedido é **validado no XSD** antes de sair. O retorno é lido sem DTD (o `ClienteSefaz` recusa na porta) e exige
`cStat`; qualquer outro código que não 111/112 é rejeição e volta com o motivo do autorizador.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

from lxml import etree

from app.core.schemas import raiz_schemas
from app.nfe.transporte import ClienteSefaz, RespostaSefaz

NS_MDFE = "http://www.portalfiscal.inf.br/mdfe"
#: MOC MDF-e 3.00b §4.4: "Nome Serviço: MDFeConsNaoEnc", "Método: mdfeConsNaoEnc". O namespace do WSDL e a
#: `action` seguem a forma `.../mdfe/wsdl/<Serviço>/<método>` dos demais serviços do MDF-e (status medido com
#: chamada real, `app.mdfe.consulta`); o WSDL deste serviço não foi lido (exige certificado de cliente).
NS_SERVICO = "http://www.portalfiscal.inf.br/mdfe/wsdl/MDFeConsNaoEnc"
METODO = "mdfeConsNaoEnc"
ACAO = f"{NS_SERVICO}/{METODO}"
#: MOC §3.2.2: "A chamada dos diferentes Web Services do Projeto MDFe é realizada com o envio de uma mensagem
#: através do campo mdfeDadosMsg"; mensagens "no padrão SOAP versão 1.2".
ELEMENTO_DADOS = "mdfeDadosMsg"
SOAP_VERSAO = "1.2"
VERSAO = "3.00"
#: Valor fixo de `xServ` no XSD (`fixed="CONSULTAR NÃO ENCERRADOS"`), com o til.
SERVICO = "CONSULTAR NÃO ENCERRADOS"
CSTAT_LOCALIZADOS = "111"
CSTAT_NENHUM = "112"
SCHEMA_PEDIDO = "consMDFeNaoEnc_v3.00.xsd"
SCHEMA_RETORNO = "retConsMDFeNaoEnc_v3.00.xsd"


class ErroConsultaNaoEncerrados(ValueError):
    """Pedido fora do leiaute ou resposta que não é um `retConsMDFeNaoEnc` legível."""


@dataclass(frozen=True, slots=True)
class MDFeNaoEncerrado:
    chave: str
    protocolo: str


@dataclass(frozen=True, slots=True)
class ResultadoNaoEncerrados:
    cstat: str
    motivo: str | None
    ambiente: str | None
    uf: str | None
    manifestos: tuple[MDFeNaoEncerrado, ...] = ()

    @property
    def situacao(self) -> Literal["localizados", "nenhum", "rejeitado"]:
        """`localizados` (111), `nenhum` (112) ou `rejeitado` (qualquer outro `cStat`, MOC §4.4.5)."""
        if self.cstat == CSTAT_LOCALIZADOS:
            return "localizados"
        if self.cstat == CSTAT_NENHUM:
            return "nenhum"
        return "rejeitado"


@lru_cache(maxsize=2)
def _schema(arquivo: str) -> etree.XMLSchema:
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    return etree.XMLSchema(etree.parse(str(raiz_schemas() / "mdfe-3.00" / arquivo), parser))


def validar(xml: bytes, *, arquivo: str) -> None:
    """Valida no XSD oficial (`consMDFeNaoEnc` ou `retConsMDFeNaoEnc`)."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    schema = _schema(arquivo)
    if not schema.validate(etree.fromstring(xml, parser)):
        raise ErroConsultaNaoEncerrados(
            f"documento recusado por {arquivo}: {schema.error_log.last_error}"
        )


def montar_cons_nao_enc(*, cnpj: str, ambiente: str = "2") -> bytes:
    """Monta o `consMDFeNaoEnc` (MOC §4.4.1) e valida no XSD antes de devolver."""
    if ambiente not in ("1", "2"):
        raise ErroConsultaNaoEncerrados(f"ambiente precisa ser '1' ou '2': {ambiente!r}")
    raiz = etree.Element(f"{{{NS_MDFE}}}consMDFeNaoEnc", nsmap={None: NS_MDFE}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS_MDFE}}}tpAmb").text = ambiente
    etree.SubElement(raiz, f"{{{NS_MDFE}}}xServ").text = SERVICO
    etree.SubElement(raiz, f"{{{NS_MDFE}}}CNPJ").text = cnpj
    xml = b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz, encoding="utf-8")
    validar(xml, arquivo=SCHEMA_PEDIDO)
    return xml


async def consultar(
    sefaz: ClienteSefaz, *, url: str, cnpj: str, ambiente: str = "2"
) -> RespostaSefaz:
    """Envia a consulta; `url` vem do catálogo, nunca de literal aqui."""
    return await sefaz.chamar(
        url=url,
        xml_fiscal=montar_cons_nao_enc(cnpj=cnpj, ambiente=ambiente),
        ns_servico=NS_SERVICO,
        soap_versao=SOAP_VERSAO,
        soap_action=ACAO,
        elemento_dados=ELEMENTO_DADOS,
    )


def interpretar_retorno(dados: bytes | etree._Element) -> ResultadoNaoEncerrados:
    """Lê o `retConsMDFeNaoEnc`, dentro ou fora do envelope já desmontado."""
    if isinstance(dados, bytes):
        if b"<!DOCTYPE" in dados.upper():
            raise ErroConsultaNaoEncerrados("resposta com DOCTYPE: recusada (ADR-005)")
        try:
            raiz = etree.fromstring(dados, etree.XMLParser(resolve_entities=False, no_network=True))
        except etree.XMLSyntaxError as exc:
            raise ErroConsultaNaoEncerrados(f"resposta mal formada: {exc}") from exc
    else:
        raiz = dados
    ns = {"mdfe": NS_MDFE}
    if raiz.tag != f"{{{NS_MDFE}}}retConsMDFeNaoEnc":
        encontrados = raiz.xpath(".//mdfe:retConsMDFeNaoEnc", namespaces=ns)
        if not encontrados:
            raise ErroConsultaNaoEncerrados("resposta não é retConsMDFeNaoEnc")
        raiz = encontrados[0]

    def texto(no: etree._Element, campo: str) -> str | None:
        valor = no.findtext(f"mdfe:{campo}", namespaces=ns)
        return valor.strip() if valor and valor.strip() else None

    cstat = texto(raiz, "cStat")
    if cstat is None:
        raise ErroConsultaNaoEncerrados("retConsMDFeNaoEnc sem cStat")
    manifestos: list[MDFeNaoEncerrado] = []
    for item in raiz.findall("mdfe:infMDFe", namespaces=ns):
        chave = texto(item, "chMDFe")
        protocolo = texto(item, "nProt")
        if chave is None or protocolo is None:
            # ER09/ER10 são obrigatórios dentro do grupo: um item sem chave ou protocolo não identifica nada.
            raise ErroConsultaNaoEncerrados("infMDFe sem chMDFe ou nProt no retorno")
        manifestos.append(MDFeNaoEncerrado(chave=chave, protocolo=protocolo))
    return ResultadoNaoEncerrados(
        cstat=cstat,
        motivo=texto(raiz, "xMotivo"),
        ambiente=texto(raiz, "tpAmb"),
        uf=texto(raiz, "cUF"),
        manifestos=tuple(manifestos),
    )


__all__ = [
    "ACAO",
    "CSTAT_LOCALIZADOS",
    "CSTAT_NENHUM",
    "ELEMENTO_DADOS",
    "NS_SERVICO",
    "SOAP_VERSAO",
    "ErroConsultaNaoEncerrados",
    "MDFeNaoEncerrado",
    "ResultadoNaoEncerrados",
    "consultar",
    "interpretar_retorno",
    "montar_cons_nao_enc",
    "validar",
]
