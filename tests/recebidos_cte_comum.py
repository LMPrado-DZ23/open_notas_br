"""Respostas de leiaute da distribuição DF-e do CT-e para os testes de recebidos.

**Nenhuma resposta aqui é gravação de resposta real.** O repositório não tem retorno real do
`CTeDistribuicaoDFe`. Cada resposta é **sintética**, montada campo a campo a partir do XSD oficial versionado e
**validada nele antes de ser usada** (`conferir` falha o teste se não validar):

- `retDistDFeInt` → `cte-distdfe-1.00/retDistDFeInt_v1.00.xsd` (pacote `PL_CTeDistDFe_100`);
- `cteProc` → `cte-4.00/procCTe_v4.00.xsd`, com o CT-e gerado e assinado pelo próprio motor
  (`app.cte.gerador.gerar_assinado`, certificado de teste gerado em memória) e o `protCTe` montado no leiaute
  (`app.cte.autorizacao.montar_proc`);
- `cteSimpProc` → `cte-4.00/procCTeSimp_v4.00.xsd`, com o CT-e Simplificado do motor (`app.ctesimp.gerador`);
- `cteOSProc` → `cte-4.00/procCTeOS_v4.00.xsd`, com o CT-e OS do motor (`app.cteos.gerador.gerar_assinado`);
- `procEventoCTe` → `cte-4.00/procEventoCTe_v4.00.xsd`.

CNPJs: `11222333000181` é o do certificado de teste (o interessado, destinatário do CT-e); `11444777000161` é o
emitente fictício — a NT CT-e 2015.002 §2.5 diz que "documentos emitidos pela própria empresa não estarão
disponíveis para consulta".
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from functools import lru_cache

from lxml import etree

from notasbr.chave import montar_chave
from tests.recebidos_comum import CNPJ_EMITENTE, CNPJ_INTERESSADO, PARSER, conferir, zipado

NS = "http://www.portalfiscal.inf.br/cte"
NS_WSDL = "http://www.portalfiscal.inf.br/cte/wsdl/CTeDistribuicaoDFe"
#: URL de homologação da "Relação de Serviços Web" do Portal de Homologação do CT-e (`data/endpoints_an.json`).
URL_DIST_HOMOLOGACAO = "https://hom1.cte.fazenda.gov.br/CTeDistribuicaoDFe/CTeDistribuicaoDFe.asmx"
SCHEMA_DO_CONTEUDO = {
    "cteProc": "procCTe_v4.00.xsd",
    "cteSimpProc": "procCTeSimp_v4.00.xsd",
    "cteOSProc": "procCTeOS_v4.00.xsd",
    "procEventoCTe": "procEventoCTe_v4.00.xsd",
}

__all__ = ["CNPJ_EMITENTE", "CNPJ_INTERESSADO"]

_ASSINATURA = (
    '<Signature xmlns="http://www.w3.org/2000/09/xmldsig#"><SignedInfo>'
    '<CanonicalizationMethod Algorithm="http://www.w3.org/TR/2001/REC-xml-c14n-20010315"/>'
    '<SignatureMethod Algorithm="http://www.w3.org/2000/09/xmldsig#rsa-sha1"/>'
    '<Reference URI="#{id}"><Transforms>'
    '<Transform Algorithm="http://www.w3.org/2000/09/xmldsig#enveloped-signature"/>'
    '<Transform Algorithm="http://www.w3.org/TR/2001/REC-xml-c14n-20010315"/></Transforms>'
    '<DigestMethod Algorithm="http://www.w3.org/2000/09/xmldsig#sha1"/>'
    "<DigestValue>YWJjZGVmZ2hpamtsbW5vcHFyc3Q=</DigestValue></Reference></SignedInfo>"
    "<SignatureValue>YWJjZA==</SignatureValue><KeyInfo><X509Data>"
    "<X509Certificate>YWJjZA==</X509Certificate></X509Data></KeyInfo></Signature>"
)


def chave(numero: int, *, modelo: str = "57", cnpj: str = CNPJ_EMITENTE) -> str:
    return montar_chave(
        c_uf="52",
        aamm="2612",
        cnpj=cnpj,
        modelo=modelo,
        serie="1",
        numero=str(numero),
        tp_emis="1",
        c_nf=f"{numero:08d}",
    )


def _protocolo(chave_cte: str, numero: int, cstat: str) -> bytes:
    return (
        f'<protCTe xmlns="{NS}" versao="4.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<chCTe>{chave_cte}</chCTe><dhRecbto>2026-12-01T10:00:05-03:00</dhRecbto>"
        f"<nProt>152260000000{numero:03d}</nProt><digVal>YWJjZA==</digVal><cStat>{cstat}</cStat>"
        "<xMotivo>Autorizado o uso do CT-e</xMotivo></infProt></protCTe>"
    ).encode()


@lru_cache(maxsize=16)
def cte_proc(numero: int = 1, *, cstat: str = "100", valor: str = "250.00") -> tuple[str, bytes]:
    """`cteProc` de verdade: CT-e gerado e assinado pelo motor (emitente fictício, destinatário = interessado)."""
    from decimal import Decimal

    from app.cte.autorizacao import montar_proc
    from app.cte.gerador import gerar_assinado
    from app.cte.schemas import CTeIn

    from tests.cte_comum import ENDERECO_DF, endereco, pessoa
    from tests.test_nfe_pedido import _certificado
    from tests.test_transporte_schemas import cte

    chave_cte = chave(numero)
    base = cte()
    icms = f"{Decimal(valor) * Decimal('0.12'):.2f}"
    pedido = cte(
        numero=numero,
        chave=chave_cte,
        emitente={
            **base["emitente"],
            "cnpj": CNPJ_EMITENTE,
            "nome": "TRANSPORTADORA FICTICIA LTDA",
        },
        remetente=pessoa("REMETENTE DE TESTE", cnpj=CNPJ_EMITENTE),
        destinatario=pessoa(
            "DESTINATARIO DE TESTE", cnpj=CNPJ_INTERESSADO, endereco=endereco(**ENDERECO_DF)
        ),
        valor_total=valor,
        valor_receber=valor,
        componentes=[{"nome": "FRETE PESO", "valor": valor}],
        icms={"grupo": "ICMS00", "base": valor, "aliquota": "12.00", "valor": icms},
    )
    assinado = gerar_assinado(CTeIn(**pedido).para_dominio(ambiente="2"), _certificado())
    xml = montar_proc(assinado, _protocolo(chave_cte, numero, cstat))
    return chave_cte, conferir(xml, "cte-4.00", "procCTe_v4.00.xsd")


@lru_cache(maxsize=4)
def cteos_proc(numero: int = 5) -> tuple[str, bytes]:
    """`cteOSProc` de verdade: CT-e OS (modelo 67) gerado e assinado pelo motor, emitente fictício."""
    from app.cteos.autorizacao import montar_proc
    from app.cteos.gerador import gerar_assinado

    from tests.cteos_comum import dados
    from tests.test_nfe_pedido import _certificado

    chave_os = chave(numero, modelo="67")
    base = dados()
    documento = dados(
        numero=numero,
        chave=chave_os,
        emitente=replace(base.emitente, cnpj=CNPJ_EMITENTE, nome="TRANSPORTADORA OS FICTICIA"),
    )
    assinado = gerar_assinado(documento, _certificado())
    xml = montar_proc(assinado, _protocolo(chave_os, numero, "100"))
    return chave_os, conferir(xml, "cte-4.00", "procCTeOS_v4.00.xsd")


@lru_cache(maxsize=4)
def ctesimp_proc(numero: int = 8) -> tuple[str, bytes]:
    """`cteSimpProc` de verdade: CT-e Simplificado do motor, emitente fictício e o interessado como tomador."""
    from app.cte.autorizacao import montar_proc
    from app.ctesimp.gerador import gerar_assinado

    from tests.ctesimp_comum import dados
    from tests.test_nfe_pedido import _certificado

    chave_simp = chave(numero)
    base = dados()
    documento = replace(
        base,
        numero=numero,
        chave=chave_simp,
        data_emissao=datetime(2026, 12, 1, 13, 0, tzinfo=UTC),
        emitente=replace(base.emitente, cnpj=CNPJ_EMITENTE, nome="TRANSPORTADORA SIMP FICTICIA"),
        tomador=replace(base.tomador, cnpj=CNPJ_INTERESSADO),
    )
    assinado = gerar_assinado(documento, _certificado())
    xml = montar_proc(assinado, _protocolo(chave_simp, numero, "100"))
    return chave_simp, conferir(xml, "cte-4.00", "procCTeSimp_v4.00.xsd")


_DETALHES = {
    "110111": (
        "Cancelamento",
        "<evCancCTe><descEvento>Cancelamento</descEvento><nProt>152260000000001</nProt>"
        "<xJust>Prestacao desfeita antes do inicio</xJust></evCancCTe>",
    ),
    "110110": (
        "Carta de Correcao",
        "<evCCeCTe><descEvento>Carta de Correcao</descEvento><infCorrecao><grupoAlterado>ide</grupoAlterado>"
        "<campoAlterado>xObs</campoAlterado><valorAlterado>corrigido</valorAlterado></infCorrecao>"
        "<xCondUso>A Carta de Correcao e disciplinada</xCondUso></evCCeCTe>",
    ),
    # O grupo do 240140 não tem XSD em `sources/` (`detEvento` é `xs:any` com `processContents="skip"`).
    "240140": (
        "CTe de Substituicao",
        "<evFisco><descEvento>CTe de Substituicao</descEvento></evFisco>",
    ),
}


def proc_evento(chave_cte: str, *, tipo: str = "110111", cstat: str = "135") -> bytes:
    """`procEventoCTe` (evento do emitente + `retEventoCTe`), validado no `procEventoCTe_v4.00.xsd`."""
    descricao, detalhe = _DETALHES[tipo]
    ident = f"ID{tipo}{chave_cte}001"
    protocolo = "<nProt>152260000000002</nProt>" if cstat == "135" else ""
    xml = (
        f'<procEventoCTe xmlns="{NS}" versao="4.00"><eventoCTe versao="4.00">'
        f'<infEvento Id="{ident}"><cOrgao>52</cOrgao><tpAmb>2</tpAmb>'
        f"<CNPJ>{CNPJ_EMITENTE}</CNPJ><chCTe>{chave_cte}</chCTe>"
        f"<dhEvento>2026-12-02T09:00:00-03:00</dhEvento><tpEvento>{tipo}</tpEvento>"
        f'<nSeqEvento>1</nSeqEvento><detEvento versaoEvento="4.00">{detalhe}</detEvento>'
        f"</infEvento>{_ASSINATURA.format(id=ident)}</eventoCTe>"
        '<retEventoCTe versao="4.00"><infEvento><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<cOrgao>52</cOrgao><cStat>{cstat}</cStat><xMotivo>Evento processado</xMotivo>"
        f"<chCTe>{chave_cte}</chCTe><tpEvento>{tipo}</tpEvento><xEvento>{descricao}</xEvento>"
        "<nSeqEvento>1</nSeqEvento><dhRegEvento>2026-12-02T09:00:03-03:00</dhRegEvento>"
        f"{protocolo}</infEvento></retEventoCTe></procEventoCTe>"
    ).encode()
    return conferir(xml, "cte-4.00", "procEventoCTe_v4.00.xsd")


def ret_dist(
    cstat: str,
    *,
    ult: int,
    maximo: int,
    docs: tuple[tuple[int, bytes], ...] = (),
    motivo: str = "Documento localizado",
    brutos: tuple[tuple[int, str, str], ...] = (),
) -> bytes:
    """Envelope SOAP 1.2 do `cteDistDFeInteresse` com o `retDistDFeInt` do CT-e validado no XSD 1.00.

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
    zips.extend(
        f'<docZip NSU="{nsu:015d}" schema="{schema}">{conteudo}</docZip>'
        for nsu, schema, conteudo in brutos
    )
    lote = f"<loteDistDFeInt>{''.join(zips)}</loteDistDFeInt>" if zips else ""
    interno = (
        f'<retDistDFeInt xmlns="{NS}" versao="1.00"><tpAmb>2</tpAmb><verAplic>AN_1.0.0</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo><dhResp>2026-12-12T10:00:00</dhResp>"
        f"<ultNSU>{ult:015d}</ultNSU><maxNSU>{maximo:015d}</maxNSU>{lote}</retDistDFeInt>"
    ).encode()
    conferir(interno, "cte-distdfe-1.00", "retDistDFeInt_v1.00.xsd")
    return (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        + f'<cteDistDFeInteresseResponse xmlns="{NS_WSDL}"><cteDistDFeInteresseResult>'.encode()
        + interno
        + b"</cteDistDFeInteresseResult></cteDistDFeInteresseResponse></soap:Body></soap:Envelope>"
    )
