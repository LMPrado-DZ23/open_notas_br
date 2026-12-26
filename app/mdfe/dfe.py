"""Distribuição de DF-e de interesse dos atores do MDF-e (`MDFeDistribuicaoDFe`): pedido e leitura do retorno.

Fonte: **NT MDF-e 2015.002 v1.03** (Serviço de distribuição de DF-e de interesse dos atores do MDF-e) e o pacote
`PL_MDFeDistDFe_100` (`src/notasbr/schemas/mdfe-distdfe-1.00`). O leiaute é **próprio** — não é o `distDFeInt` da
NF-e:

| O quê | MDF-e (este módulo) | Onde está fixado |
|---|---|---|
| namespace | `http://www.portalfiscal.inf.br/mdfe` | NT §2.1.1 (b) e o XSD |
| pedido | `distDFeInt` 1.00: `tpAmb`, `CNPJ` ou `CPF`, e **um** de `distNSU/ultNSU` ou `consNSU/NSU` | NT §3.1 (AP01-AP09), `distDFeInt_v1.00.xsd` |
| sem | `cUFAutor` e consulta por chave (existem na NF-e, não aqui) | `distDFeInt_v1.00.xsd` |
| retorno | `retDistDFeInt`: `tpAmb`, `verAplic`, `cStat`, `xMotivo`, `dhResp`, `ultNSU`, `maxNSU`, lote de até 50 `docZip` | NT §3.2 (AR01-AR13), `retDistDFeInt_v1.00.xsd` |
| `docZip` | gzip + base64, com `NSU` e `schema` (`procMDFe_v3.00.xsd`, `procEventoMDFe_v3.00.xsd`) | NT §3.3 |
| desfecho | `137` nenhum documento, `138` documento localizado, `678` consumo indevido | NT §3.5, §3.6, §3.11 e §5 |
| serviço, método, dados | `MDFeDistribuicaoDFe`, `mdfeDistDFeInteresse`, `mdfeDadosMsg` | NT §2.1.2 e §3 |

O pedido **não é assinado** (o XSD não tem `ds:Signature`): a autenticação é o certificado no mTLS. O envelope é o
do `ClienteSefaz` (SOAP 1.2, `mdfeDadosMsg` direto no `Body`, como o exemplo da NT §2.1.2), **sem** `mdfeCabecMsg`:
a NT (2022) pede o cabeçalho, mas diz que o grupo C "deverá ser descontinuado", e o MOC MDF-e 3.00b (posterior,
§3.2.2 e §3.4.1) o tornou opcional e recomenda não enviar. Se o autorizador ainda exigir, a resposta é 242 e volta
como rejeição, sem gravar nada.

A descompactação de cada `docZip` reaproveita `app.nfe.dfe.descomprimir_doc_zip` (teto contra bomba de gzip).
Diferente da NF-e, um `docZip` ilegível **recusa o lote inteiro**: aceitar o resto e avançar o `ultNSU` abriria
uma lacuna que ninguém pediria de volta.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache

from lxml import etree

from app.core import servicos_soap, xml_seguro
from app.core.erro_seguro import falha_do_xsd
from app.core.schemas import raiz_schemas
from app.nfe.dfe import DocumentoDFe, descomprimir_doc_zip
from app.nfe.transporte import ClienteSefaz, RespostaSefaz
from app.nfe.validacao import ErroValidacaoNFe
from notasbr.cadastros import CnpjAlfanumericoNaoAceito, exigir_cnpj_numerico

NS = "http://www.portalfiscal.inf.br/mdfe"
VERSAO = "1.00"
#: Envelope, action e retorno do serviço: entrada do registro único (`app.core.servicos_soap`) — namespace,
#: `mdfeDadosMsg` direto no `Body` e SOAP 1.2 da NT §2.1.2/§2.1.7, método da NT §3, sem `mdfeCabecMsg` (MOC 3.00b
#: §3.4.1); a action `<namespace>/<método>` é "não confirmado" (WSDL não lido).
SERVICO = servicos_soap.MDFE_DISTRIBUICAO_DFE
CSTAT_SEM_DOCUMENTO = "137"
CSTAT_COM_DOCUMENTO = "138"
CSTAT_CONSUMO_INDEVIDO = "678"
#: NT §3.5: "Quantidade máxima de documentos no lote: 50 documentos"; o XSD repete (`maxOccurs="50"`).
LOTE_MAXIMO = 50
DIR_SCHEMAS = "mdfe-distdfe-1.00"
SCHEMA_PEDIDO = "distDFeInt_v1.00.xsd"
SCHEMA_RETORNO = "retDistDFeInt_v1.00.xsd"
#: `TCnpj` do `tiposDistDFe_v1.00.xsd` (PL_MDFeDistDFe_100) ainda só aceita dígitos: CNPJ alfanumérico não
#: consulta a distribuição do MDF-e até sair leiaute novo.
LEIAUTE = "da distribuição DF-e do MDF-e (PL_MDFeDistDFe_100, distDFeInt v1.00)"


class ErroDistribuicao(ValueError):
    """Pedido fora do leiaute, ou retorno ilegível/inconsistente: nada do lote é aproveitado."""

    #: A espera que a própria resposta recusada criou (137).
    espera_ate: datetime | None = None


@dataclass(frozen=True, slots=True)
class ResultadoDistMDFe:
    cstat: str
    motivo: str | None
    ambiente: str | None
    ultimo_nsu: str
    max_nsu: str
    documentos: tuple[DocumentoDFe, ...] = ()
    #: Sempre vazio: aqui um `docZip` ilegível recusa o lote.
    ilegiveis: tuple[str, ...] = ()
    #: O `NSU` de todo `docZip`, na ordem em que veio.
    #: Sem padrão: um leitor que o esquecesse passaria o lote sem conferência.
    nsus: tuple[str, ...] = field(kw_only=True)


@lru_cache(maxsize=2)
def _schema(arquivo: str) -> etree.XMLSchema:
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    return etree.XMLSchema(etree.parse(str(raiz_schemas() / DIR_SCHEMAS / arquivo), parser))


def validar(xml: bytes, *, arquivo: str) -> None:
    """Valida no XSD oficial da distribuição do MDF-e (pedido ou retorno)."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    schema = _schema(arquivo)
    if not schema.validate(etree.fromstring(xml, parser)):
        raise ErroDistribuicao(
            f"documento recusado por {arquivo}: {falha_do_xsd(schema.error_log.last_error)}"
        )


def nsu_15(valor: str, *, rotulo: str = "NSU") -> str:
    """NSU no formato `TNSU` (`[0-9]{15}`): até 15 dígitos, completado com zeros à esquerda."""
    if not (valor.isascii() and valor.isdigit()) or len(valor) > 15:
        raise ErroDistribuicao(f"{rotulo} precisa ter até 15 dígitos: {valor!r}")
    return valor.zfill(15)


def _montar(*, cnpj: str, ambiente: str, grupo: str, campo: str, nsu: str) -> bytes:
    if ambiente not in ("1", "2"):
        raise ErroDistribuicao(f"ambiente precisa ser '1' ou '2': {ambiente!r}")
    try:
        cnpj = exigir_cnpj_numerico(cnpj, leiaute=LEIAUTE)
    except CnpjAlfanumericoNaoAceito as erro:
        raise ErroDistribuicao(str(erro)) from erro
    raiz = etree.Element(f"{{{NS}}}distDFeInt", nsmap={None: NS}, versao=VERSAO)
    etree.SubElement(raiz, f"{{{NS}}}tpAmb").text = ambiente
    etree.SubElement(raiz, f"{{{NS}}}CNPJ").text = cnpj
    etree.SubElement(etree.SubElement(raiz, f"{{{NS}}}{grupo}"), f"{{{NS}}}{campo}").text = nsu_15(
        nsu, rotulo=campo
    )
    xml = b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz, encoding="utf-8")
    validar(xml, arquivo=SCHEMA_PEDIDO)
    return xml


def montar_dist_nsu(*, cnpj: str, ult_nsu: str, ambiente: str) -> bytes:
    """`distNSU`: o lote seguinte ao último NSU recebido (NT §3.5)."""
    return _montar(cnpj=cnpj, ambiente=ambiente, grupo="distNSU", campo="ultNSU", nsu=ult_nsu)


def montar_cons_nsu(*, cnpj: str, nsu: str, ambiente: str) -> bytes:
    """`consNSU`: um NSU específico, para fechar lacuna (NT §3.6)."""
    return _montar(cnpj=cnpj, ambiente=ambiente, grupo="consNSU", campo="NSU", nsu=nsu)


async def consultar(sefaz: ClienteSefaz, *, url: str, xml_pedido: bytes) -> RespostaSefaz:
    """Envia o pedido já montado; `url` vem do catálogo (página oficial da SVRS)."""
    return await sefaz.chamar(
        url=url,
        xml_fiscal=xml_pedido,
        servico=SERVICO,
    )


def _raiz(dados: bytes | etree._Element) -> etree._Element:
    if isinstance(dados, bytes):
        try:
            raiz = xml_seguro.ler_xml_externo(dados)
        except xml_seguro.XmlComDtd as exc:
            raise ErroDistribuicao("resposta com DOCTYPE: recusada (ADR 0013)") from exc
        except etree.XMLSyntaxError as exc:
            raise ErroDistribuicao(f"resposta mal formada: {exc}") from exc
    else:
        raiz = dados
    if raiz.tag == f"{{{NS}}}retDistDFeInt":
        return raiz
    internos = raiz.xpath(".//mdfe:retDistDFeInt", namespaces={"mdfe": NS})
    if not internos:
        raise ErroDistribuicao("resposta não é retDistDFeInt do MDF-e")
    return internos[0]


def interpretar_retorno(dados: bytes | etree._Element) -> ResultadoDistMDFe:
    """Lê o `retDistDFeInt` e descompacta cada `docZip`. Qualquer documento ilegível recusa o lote."""
    raiz = _raiz(dados)
    ns = {"mdfe": NS}

    def texto(campo: str) -> str | None:
        valor = raiz.findtext(f"mdfe:{campo}", namespaces=ns)
        return valor.strip() if valor and valor.strip() else None

    cstat = texto("cStat")
    if cstat is None:
        raise ErroDistribuicao("retDistDFeInt sem cStat")
    documentos: list[DocumentoDFe] = []
    nos = raiz.findall("mdfe:loteDistDFeInt/mdfe:docZip", namespaces=ns)
    if len(nos) > LOTE_MAXIMO:
        raise ErroDistribuicao(f"lote com {len(nos)} documentos, acima do máximo de {LOTE_MAXIMO}")
    for no in nos:
        nsu = nsu_15(no.get("NSU") or "", rotulo="NSU do docZip")
        try:
            xml = descomprimir_doc_zip((no.text or "").strip())
        except ErroValidacaoNFe as exc:
            raise ErroDistribuicao(f"docZip do NSU {nsu} ilegível: {exc}") from exc
        documentos.append(DocumentoDFe(nsu=nsu, schema=no.get("schema") or "", xml=xml))
    return ResultadoDistMDFe(
        cstat=cstat,
        motivo=texto("xMotivo"),
        ambiente=texto("tpAmb"),
        ultimo_nsu=nsu_15(texto("ultNSU") or "0", rotulo="ultNSU"),
        max_nsu=nsu_15(texto("maxNSU") or "0", rotulo="maxNSU"),
        documentos=tuple(documentos),
        nsus=tuple(no.get("NSU") or "" for no in nos),
    )


def chave_do_xml(xml: bytes) -> str | None:
    """Chave do MDF-e no documento recebido: `chMDFe` (evento, protocolo) ou o `Id` de `infMDFe`."""
    try:
        raiz = xml_seguro.ler_xml_externo(xml)
    except (etree.XMLSyntaxError, xml_seguro.XmlComDtd):
        return None
    achado = raiz.findtext(f".//{{{NS}}}chMDFe")
    if achado is None:
        inf = raiz.find(f".//{{{NS}}}infMDFe")
        achado = (inf.get("Id") or "").removeprefix("MDFe") if inf is not None else None
    if achado and len(achado.strip()) == 44:
        return achado.strip()
    return None


__all__ = [
    "CSTAT_COM_DOCUMENTO",
    "CSTAT_CONSUMO_INDEVIDO",
    "CSTAT_SEM_DOCUMENTO",
    "LOTE_MAXIMO",
    "SERVICO",
    "ErroDistribuicao",
    "ResultadoDistMDFe",
    "chave_do_xml",
    "consultar",
    "interpretar_retorno",
    "montar_cons_nsu",
    "montar_dist_nsu",
    "nsu_15",
    "validar",
]
