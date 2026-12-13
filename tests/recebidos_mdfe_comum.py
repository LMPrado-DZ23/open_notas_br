"""Respostas de leiaute da distribuição DF-e do MDF-e para os testes de recebidos.

**Nenhuma resposta aqui é gravação de resposta real.** O repositório não tem retorno real do
`MDFeDistribuicaoDFe`. Cada resposta é **sintética**, montada campo a campo a partir do XSD oficial versionado e
**validada nele antes de ser usada** (`conferir` falha o teste se não validar):

- `retDistDFeInt` → `mdfe-distdfe-1.00/retDistDFeInt_v1.00.xsd`;
- `mdfeProc` → `mdfe-3.00/procMDFe_v3.00.xsd`, com o MDF-e gerado e assinado pelo próprio motor
  (`app.mdfe.gerador.gerar_assinado`, certificado de teste gerado em memória) e o `protMDFe` montado no leiaute
  (`app.mdfe.autorizacao.montar_proc`);
- `procEventoMDFe` → `mdfe-3.00/procEventoMDFe_v3.00.xsd`.

CNPJs: `11222333000181` é o do certificado de teste (o interessado); `11444777000161` é o emitente fictício — a NT
§3.5 diz que documento da própria empresa não é distribuído a ela.
"""

from __future__ import annotations

import copy
from functools import lru_cache

from lxml import etree

from notasbr.chave import montar_chave
from tests.recebidos_comum import CNPJ_EMITENTE, CNPJ_INTERESSADO, PARSER, conferir, zipado

NS = "http://www.portalfiscal.inf.br/mdfe"
URL_DIST_HOMOLOGACAO = (
    "https://mdfe-homologacao.svrs.rs.gov.br/ws/MDFeDistribuicaoDFe/MDFeDistribuicaoDFe.asmx"
)
SCHEMA_DO_CONTEUDO = {
    "mdfeProc": "procMDFe_v3.00.xsd",
    "procEventoMDFe": "procEventoMDFe_v3.00.xsd",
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


def chave(numero: int, *, cnpj: str = CNPJ_EMITENTE) -> str:
    return montar_chave(
        c_uf="52",
        aamm="2612",
        cnpj=cnpj,
        modelo="58",
        serie="1",
        numero=str(numero),
        tp_emis="1",
        c_nf=f"{numero:08d}",
    )


@lru_cache(maxsize=8)
def mdfe_proc(numero: int = 1, *, cstat: str = "100", valor: str = "1000.00") -> tuple[str, bytes]:
    """`mdfeProc` de verdade: MDF-e gerado e assinado pelo motor (emitente fictício) + `protMDFe`."""
    from app.mdfe.autorizacao import montar_proc
    from app.mdfe.gerador import gerar_assinado
    from app.mdfe.schemas import MDFeIn

    from tests.test_nfe_pedido import _certificado
    from tests.test_transporte_schemas import TestMDFeIn

    chave_mdfe = chave(numero)
    pedido = copy.deepcopy(TestMDFeIn().base(numero=numero, chave=chave_mdfe, valor_carga=valor))
    pedido["emitente"]["cnpj"] = CNPJ_EMITENTE
    pedido["emitente"]["nome"] = "TRANSPORTADORA FICTICIA LTDA"
    assinado = gerar_assinado(MDFeIn(**pedido).para_dominio(ambiente="2"), _certificado())
    protocolo = (
        f'<protMDFe xmlns="{NS}" versao="3.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<chMDFe>{chave_mdfe}</chMDFe><dhRecbto>2026-12-01T10:00:05-03:00</dhRecbto>"
        f"<nProt>958260000000{numero:03d}</nProt><digVal>YWJjZA==</digVal><cStat>{cstat}</cStat>"
        "<xMotivo>Autorizado o uso do MDF-e</xMotivo></infProt></protMDFe>"
    ).encode()
    xml = montar_proc(assinado, protocolo)
    return chave_mdfe, conferir(xml, "mdfe-3.00", "procMDFe_v3.00.xsd")


_DETALHES = {
    "110111": (
        "Cancelamento",
        "<evCancMDFe><descEvento>Cancelamento</descEvento><nProt>958260000000001</nProt>"
        "<xJust>Viagem desfeita antes da saida</xJust></evCancMDFe>",
    ),
    "110112": (
        "Encerramento",
        "<evEncMDFe><descEvento>Encerramento</descEvento><nProt>958260000000001</nProt>"
        "<dtEnc>2026-12-03</dtEnc><cUF>52</cUF><cMun>5208707</cMun></evEncMDFe>",
    ),
}


def proc_evento(chave_mdfe: str, *, tipo: str = "110111", cstat: str = "135") -> bytes:
    """`procEventoMDFe` (evento do emitente + `retEventoMDFe`), validado no `procEventoMDFe_v3.00.xsd`."""
    descricao, detalhe = _DETALHES[tipo]
    ident = f"ID{tipo}{chave_mdfe}01"
    protocolo = "<nProt>958260000000002</nProt>" if cstat == "135" else ""
    xml = (
        f'<procEventoMDFe xmlns="{NS}" versao="3.00"><eventoMDFe versao="3.00">'
        f'<infEvento Id="{ident}"><cOrgao>52</cOrgao><tpAmb>2</tpAmb>'
        f"<CNPJ>{CNPJ_EMITENTE}</CNPJ><chMDFe>{chave_mdfe}</chMDFe>"
        f"<dhEvento>2026-12-02T09:00:00-03:00</dhEvento><tpEvento>{tipo}</tpEvento>"
        f'<nSeqEvento>1</nSeqEvento><detEvento versaoEvento="3.00">{detalhe}</detEvento>'
        f"</infEvento>{_ASSINATURA.format(id=ident)}</eventoMDFe>"
        '<retEventoMDFe versao="3.00"><infEvento><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<cOrgao>52</cOrgao><cStat>{cstat}</cStat><xMotivo>Evento processado</xMotivo>"
        f"<chMDFe>{chave_mdfe}</chMDFe><tpEvento>{tipo}</tpEvento><xEvento>{descricao}</xEvento>"
        "<nSeqEvento>1</nSeqEvento><dhRegEvento>2026-12-02T09:00:03-03:00</dhRegEvento>"
        f"{protocolo}</infEvento></retEventoMDFe></procEventoMDFe>"
    ).encode()
    return conferir(xml, "mdfe-3.00", "procEventoMDFe_v3.00.xsd")


def ret_dist(
    cstat: str,
    *,
    ult: int,
    maximo: int,
    docs: tuple[tuple[int, bytes], ...] = (),
    motivo: str = "Documento localizado",
    brutos: tuple[tuple[int, str, str], ...] = (),
) -> bytes:
    """Envelope SOAP 1.2 com o `retDistDFeInt` do MDF-e validado no `retDistDFeInt_v1.00.xsd`.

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
        f'<retDistDFeInt xmlns="{NS}" versao="1.00"><tpAmb>2</tpAmb><verAplic>RS20261201</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo><dhResp>2026-12-12T10:00:00</dhResp>"
        f"<ultNSU>{ult:015d}</ultNSU><maxNSU>{maximo:015d}</maxNSU>{lote}</retDistDFeInt>"
    ).encode()
    conferir(interno, "mdfe-distdfe-1.00", "retDistDFeInt_v1.00.xsd")
    return (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        + interno
        + b"</soap:Body></soap:Envelope>"
    )
