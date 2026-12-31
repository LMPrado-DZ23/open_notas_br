"""Respostas de leiaute da distribuição DF-e da NF-e para os testes de recebidos.

**Nenhuma resposta aqui é gravação de resposta real.** O repositório não tem retorno real do
`NFeDistribuicaoDFe` (os exemplos da NT 2014.002 v1.40 §5 nem passam no próprio XSD: `ultNSU` com 16 dígitos e
`loteDistDFInt`). Cada resposta é **sintética** e montada campo a campo a partir do XSD oficial versionado,
e **validada nele antes de ser usada** (`_conferir` falha o teste se não validar):

- `retDistDFeInt` → `nfe-distdfe-1.01/retDistDFeInt_v1.01.xsd`;
- `resNFe` → `nfe-distdfe-1.01/resNFe_v1.01.xsd`; `resEvento` → `nfe-distdfe-1.01/resEvento_v1.01.xsd`;
- `nfeProc` → `nfe-4.00/procNFe_v4.00.xsd`, com a NF-e gerada e assinada pelo próprio motor (certificado de
  teste gerado em memória) e o `protNFe` montado no leiaute;
- `procEventoNFe` → `nfe-evento-1.00/procEventoNFe_v1.00.xsd`;
- `retEnvEvento` da manifestação → `nfe-manifestacao-1.00/retEnvConfRecebto_v1.00.xsd`.

CNPJs: `11222333000181` é o do certificado de teste (o interessado); `11444777000161` é o emitente fictício.
"""

from __future__ import annotations

import base64
import copy
import gzip
from functools import lru_cache

from app.core.schemas import raiz_schemas
from lxml import etree

from notasbr.chave import montar_chave
from tests.test_fase2_certificado import CNPJ as CNPJ_INTERESSADO

NS = "http://www.portalfiscal.inf.br/nfe"
NS_WSDL = "http://www.portalfiscal.inf.br/nfe/wsdl/NFeDistribuicaoDFe"
CNPJ_EMITENTE = "11444777000161"
CPF_EMITENTE = "11144477735"
URL_DIST_HOMOLOGACAO = "https://hom1.nfe.fazenda.gov.br/NFeDistribuicaoDFe/NFeDistribuicaoDFe.asmx"
URL_EVENTO_HOMOLOGACAO = (
    "https://hom1.nfe.fazenda.gov.br/NFeRecepcaoEvento4/NFeRecepcaoEvento4.asmx"
)
PARSER = etree.XMLParser(resolve_entities=False, no_network=True)

__all__ = ["CNPJ_INTERESSADO"]


@lru_cache(maxsize=8)
def _schema(pasta: str, arquivo: str) -> etree.XMLSchema:
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    return etree.XMLSchema(etree.parse(str(raiz_schemas() / pasta / arquivo), parser))


def conferir(xml: bytes, pasta: str, arquivo: str) -> bytes:
    """Falha o teste se a resposta sintética não validar no XSD oficial."""
    schema = _schema(pasta, arquivo)
    assert schema.validate(etree.fromstring(xml, PARSER)), (arquivo, schema.error_log.last_error)
    return xml


def chave(numero: int, *, cnpj: str = CNPJ_EMITENTE) -> str:
    return montar_chave(
        c_uf="52",
        aamm="2612",
        cnpj=cnpj,
        modelo="55",
        serie="1",
        numero=str(numero),
        tp_emis="1",
        c_nf=f"{numero:08d}",
    )


def res_nfe(
    chave_nfe: str,
    *,
    situacao: str = "1",
    valor: str = "150.00",
    dh_emi: str = "2026-12-01T10:00:00-03:00",
    cpf: bool = False,
) -> bytes:
    emitente = f"<CPF>{CPF_EMITENTE}</CPF>" if cpf else f"<CNPJ>{CNPJ_EMITENTE}</CNPJ>"
    xml = (
        f'<resNFe xmlns="{NS}" versao="1.01"><chNFe>{chave_nfe}</chNFe>{emitente}'
        f"<xNome>EMITENTE FICTICIO LTDA</xNome><IE>123456789</IE><dhEmi>{dh_emi}</dhEmi>"
        f"<tpNF>1</tpNF><vNF>{valor}</vNF><dhRecbto>2026-12-01T10:00:05-03:00</dhRecbto>"
        f"<nProt>152260000000001</nProt><cSitNFe>{situacao}</cSitNFe></resNFe>"
    ).encode()
    return conferir(xml, "nfe-distdfe-1.01", "resNFe_v1.01.xsd")


def res_evento(chave_nfe: str, *, tipo: str = "110111", descricao: str = "Cancelamento") -> bytes:
    xml = (
        f'<resEvento xmlns="{NS}" versao="1.01"><cOrgao>52</cOrgao><CNPJ>{CNPJ_EMITENTE}</CNPJ>'
        f"<chNFe>{chave_nfe}</chNFe><dhEvento>2026-12-02T09:00:00-03:00</dhEvento>"
        f"<tpEvento>{tipo}</tpEvento><nSeqEvento>1</nSeqEvento><xEvento>{descricao}</xEvento>"
        "<dhRecbto>2026-12-02T09:00:02-03:00</dhRecbto><nProt>152260000000002</nProt></resEvento>"
    ).encode()
    return conferir(xml, "nfe-distdfe-1.01", "resEvento_v1.01.xsd")


def proc_evento(
    chave_nfe: str, *, tipo: str = "110110", cstat: str = "135", autorizacao: str = ""
) -> bytes:
    """`autorizacao` é o `nProt` que o cancelamento cita no `detEvento`."""
    citado = f"<nProt>{autorizacao}</nProt>" if autorizacao else ""
    xml = (
        f'<procEventoNFe xmlns="{NS}" versao="1.00"><evento versao="1.00">'
        f'<infEvento Id="ID{tipo}{chave_nfe}01"><cOrgao>52</cOrgao><tpAmb>2</tpAmb>'
        f"<CNPJ>{CNPJ_EMITENTE}</CNPJ><chNFe>{chave_nfe}</chNFe>"
        f"<dhEvento>2026-12-02T11:00:00-03:00</dhEvento><tpEvento>{tipo}</tpEvento>"
        "<nSeqEvento>1</nSeqEvento><verEvento>1.00</verEvento>"
        f'<detEvento versao="1.00"><descEvento>Carta de Correcao</descEvento>{citado}</detEvento>'
        "</infEvento>"
        '<Signature xmlns="http://www.w3.org/2000/09/xmldsig#"><SignedInfo>'
        '<CanonicalizationMethod Algorithm="http://www.w3.org/TR/2001/REC-xml-c14n-20010315"/>'
        '<SignatureMethod Algorithm="http://www.w3.org/2000/09/xmldsig#rsa-sha1"/>'
        f'<Reference URI="#ID{tipo}{chave_nfe}01"><Transforms>'
        '<Transform Algorithm="http://www.w3.org/2000/09/xmldsig#enveloped-signature"/>'
        '<Transform Algorithm="http://www.w3.org/TR/2001/REC-xml-c14n-20010315"/></Transforms>'
        '<DigestMethod Algorithm="http://www.w3.org/2000/09/xmldsig#sha1"/>'
        "<DigestValue>YWJjZGVmZ2hpamtsbW5vcHFyc3Q=</DigestValue></Reference></SignedInfo>"
        "<SignatureValue>YWJjZA==</SignatureValue><KeyInfo><X509Data>"
        "<X509Certificate>YWJjZA==</X509Certificate></X509Data></KeyInfo></Signature>"
        '</evento><retEvento versao="1.00"><infEvento><tpAmb>2</tpAmb><verAplic>AN_1.0</verAplic>'
        f"<cOrgao>52</cOrgao><cStat>{cstat}</cStat><xMotivo>Evento registrado</xMotivo>"
        f"<chNFe>{chave_nfe}</chNFe><tpEvento>{tipo}</tpEvento><nSeqEvento>1</nSeqEvento>"
        "<dhRegEvento>2026-12-02T11:00:03-03:00</dhRegEvento><nProt>152260000000003</nProt>"
        "</infEvento></retEvento></procEventoNFe>"
    ).encode()
    return conferir(xml, "nfe-evento-1.00", "procEventoNFe_v1.00.xsd")


@lru_cache(maxsize=4)
def nota_completa(numero: int = 7, *, cstat: str = "100") -> tuple[str, bytes]:
    """`nfeProc` de verdade: NF-e gerada e assinada pelo motor (destinatário = interessado) + `protNFe`."""
    from app.nfe.assinatura import assinar_nfe
    from app.nfe.gerador import gerar_nfe
    from app.nfe.pedido import PedidoNfeIn, montar_nota
    from app.nfe.reconciliacao import montar_procnfe

    from tests.test_nfe_pedido import PEDIDO, _certificado

    pedido = copy.deepcopy(PEDIDO)
    pedido["emitente"]["cnpj"] = CNPJ_EMITENTE  # type: ignore[index]
    pedido["destinatario"]["documento"] = CNPJ_INTERESSADO  # type: ignore[index]
    pedido["destinatario"]["nome"] = "DESTINATARIO DE TESTE"  # type: ignore[index]
    nota = montar_nota(PedidoNfeIn.model_validate(pedido), numero=numero, serie=1)
    assinada = assinar_nfe(gerar_nfe(nota), _certificado())
    inf = etree.fromstring(assinada).find(f".//{{{NS}}}infNFe")
    assert inf is not None
    chave_nfe = inf.get("Id", "")[3:]
    protocolo = (
        f'<protNFe xmlns="{NS}" versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<chNFe>{chave_nfe}</chNFe><dhRecbto>2026-12-01T10:00:05-03:00</dhRecbto>"
        f"<nProt>152260000000009</nProt><digVal>YWJjZA==</digVal><cStat>{cstat}</cStat>"
        "<xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe>"
    ).encode()
    xml = montar_procnfe(assinada, protocolo)
    return chave_nfe, conferir(xml, "nfe-4.00", "procNFe_v4.00.xsd")


def zipado(xml: bytes) -> str:
    return base64.b64encode(gzip.compress(xml, mtime=0)).decode("ascii")


SCHEMA_DO_CONTEUDO = {
    "resNFe": "resNFe_v1.01.xsd",
    "resEvento": "resEvento_v1.01.xsd",
    "nfeProc": "procNFe_v4.00.xsd",
    "procEventoNFe": "procEventoNFe_v1.00.xsd",
}


def ret_dist(
    cstat: str,
    *,
    ult: int,
    maximo: int,
    docs: tuple[tuple[int, bytes], ...] = (),
    motivo: str = "Documento localizado",
    tp_amb: str = "2",
    brutos: tuple[tuple[int | None, str, str], ...] = (),
) -> bytes:
    """Envelope SOAP 1.2 do `nfeDistDFeInteresse` com o `retDistDFeInt` validado no XSD.

    `docs` vira `docZip` (gzip + base64, `schema` tirado da raiz); `brutos` entra como veio (NSU, schema,
    conteúdo base64) — é como se monta docZip ilegível ou fora do XSD dentro de um retorno válido.
    """
    zips = []
    for nsu, xml in docs:
        raiz = etree.QName(etree.fromstring(xml, PARSER)).localname
        zips.append(
            f'<docZip NSU="{nsu:015d}" schema="{SCHEMA_DO_CONTEUDO.get(raiz, raiz)}">'
            f"{zipado(xml)}</docZip>"
        )
    for nsu, schema, conteudo in brutos:
        atributo = "" if nsu is None else f' NSU="{nsu:015d}"'
        zips.append(f'<docZip{atributo} schema="{schema}">{conteudo}</docZip>')
    lote = f"<loteDistDFeInt>{''.join(zips)}</loteDistDFeInt>" if zips else ""
    interno = (
        f'<retDistDFeInt xmlns="{NS}" versao="1.01"><tpAmb>{tp_amb}</tpAmb>'
        f"<verAplic>1.7.6</verAplic><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>"
        f"<dhResp>2026-12-12T10:00:00-03:00</dhResp><ultNSU>{ult:015d}</ultNSU>"
        f"<maxNSU>{maximo:015d}</maxNSU>{lote}</retDistDFeInt>"
    ).encode()
    conferir(interno, "nfe-distdfe-1.01", "retDistDFeInt_v1.01.xsd")
    return envelope(interno)


def envelope(interno: bytes) -> bytes:
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        + f'<nfeDistDFeInteresseResponse xmlns="{NS_WSDL}"><nfeDistDFeInteresseResult>'.encode()
        + interno
        + b"</nfeDistDFeInteresseResult></nfeDistDFeInteresseResponse></soap:Body></soap:Envelope>"
    )


def ret_env_evento(chave_nfe: str, *, tipo: str, cstat: str = "135", sequencia: int = 1) -> bytes:
    """`retEnvEvento` da manifestação, validado no `retEnvConfRecebto_v1.00.xsd`, em envelope SOAP."""
    protocolo = "<nProt>891260000000001</nProt>" if cstat in ("135", "136") else ""
    interno = (
        f'<retEnvEvento xmlns="{NS}" versao="1.00"><idLote>1</idLote><tpAmb>2</tpAmb>'
        "<verAplic>AN_1.0</verAplic><cOrgao>91</cOrgao><cStat>128</cStat>"
        '<xMotivo>Lote de evento processado</xMotivo><retEvento versao="1.00"><infEvento>'
        "<tpAmb>2</tpAmb><verAplic>AN_1.0</verAplic><cOrgao>91</cOrgao>"
        f"<cStat>{cstat}</cStat><xMotivo>Evento processado</xMotivo><chNFe>{chave_nfe}</chNFe>"
        f"<tpEvento>{tipo}</tpEvento><nSeqEvento>{sequencia}</nSeqEvento>"
        f"<dhRegEvento>2026-12-12T10:00:01-03:00</dhRegEvento>{protocolo}</infEvento></retEvento>"
        "</retEnvEvento>"
    ).encode()
    conferir_ret_evento(interno)
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        + interno
        + b"</soap:Body></soap:Envelope>"
    )


def conferir_ret_evento(interno: bytes) -> None:
    """O `retEnvConfRecebto_v1.00.xsd` declara UTF-8 e tem bytes Latin-1 (defeito do pacote oficial,
    `docs/REFERENCIAS.md` §22): é lido como Latin-1, sem editar o arquivo."""
    pasta = raiz_schemas() / "nfe-manifestacao-1.00"
    texto = (pasta / "retEnvConfRecebto_v1.00.xsd").read_bytes().decode("latin-1")
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    documento = etree.fromstring(
        texto.replace('encoding="UTF-8"', "").encode("utf-8"),
        parser,
        base_url=str(pasta / "retEnvConfRecebto_v1.00.xsd"),
    )
    schema = etree.XMLSchema(documento)
    assert schema.validate(etree.fromstring(interno, PARSER)), schema.error_log.last_error
