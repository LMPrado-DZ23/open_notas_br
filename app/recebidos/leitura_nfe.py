"""O que vem dentro de cada `docZip` da distribuição da NF-e, validado no XSD oficial antes de valer.

A NT 2014.002 v1.40 (§2, tabela de distribuição) diz o que o destinatário recebe: o **resumo** (`resNFe`) e o
cancelamento antes da manifestação; a **NF-e completa** (`nfeProc`) e os demais eventos depois da ciência,
confirmação ou operação não realizada. Os quatro conteúdos têm XSD oficial no repositório:

| Raiz | Schema | Pacote |
|---|---|---|
| `resNFe` | `resNFe_v1.01.xsd` | `nfe-distdfe-1.01` |
| `resEvento` | `resEvento_v1.01.xsd` | `nfe-distdfe-1.01` |
| `nfeProc` | `procNFe_v4.00.xsd` | `nfe-4.00` |
| `procEventoNFe` | `procEventoNFe_v1.00.xsd` | `nfe-evento-1.00` |

Conteúdo com outra raiz, que não valida no schema, ou com protocolo que não é de autorização/denegação, é
recusado aqui (`DocumentoRecebidoInvalido`). Quem chama não grava o documento e o NSU dele fica como lacuna —
visível e pedível de novo com `consNSU`, nunca aceito sem validação.

`cSitNFe` do resumo (C14 da NT): 1 = uso autorizado, 2 = uso denegado, 3 = NF-e cancelada.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from lxml import etree

from app.contrato_v2.prova import CSTAT_DENEGADA
from app.contrato_v2.reconsulta import CSTAT_EVENTO_REGISTRADO
from app.core.erro_seguro import falha_do_xsd
from app.nfe.veredito import CSTAT_AUTORIZADA, tirar_alertas
from app.recebidos.conteudo import (
    PARSER,
    TIPO_CANCELAMENTO,
    DocumentoRecebidoInvalido,
    EventoRecebido,
    NotaRecebida,
    grupo,
    obrigatorio,
    raiz,
    schema,
    texto,
)
from app.recebidos.conteudo import data as _data
from app.recebidos.conteudo import decimal as _valor

NS = "http://www.portalfiscal.inf.br/nfe"
_NS = {"nfe": NS}

SCHEMAS: dict[str, tuple[str, str]] = {
    "resNFe": ("nfe-distdfe-1.01", "resNFe_v1.01.xsd"),
    "resEvento": ("nfe-distdfe-1.01", "resEvento_v1.01.xsd"),
    "nfeProc": ("nfe-4.00", "procNFe_v4.00.xsd"),
    "procEventoNFe": ("nfe-evento-1.00", "procEventoNFe_v1.00.xsd"),
}
#: `cSitNFe` do `resNFe` (NT 2014.002 v1.40, campo C14).
SITUACAO_DO_RESUMO = {"1": "autorizada", "2": "denegada", "3": "cancelada"}


def validar(xml: bytes) -> etree._Element:
    """Raiz do documento, já conferida contra o XSD oficial da raiz."""
    elemento = tirar_alertas(raiz(xml))
    qname = etree.QName(elemento)
    if qname.namespace != NS or qname.localname not in SCHEMAS:
        raise DocumentoRecebidoInvalido(
            f"conteúdo {qname.localname!r} fora do leiaute da distribuição da NF-e"
        )
    pasta, arquivo = SCHEMAS[qname.localname]
    xsd = schema(pasta, arquivo)
    if not xsd.validate(elemento):
        raise DocumentoRecebidoInvalido(
            f"recusado por {arquivo}: {falha_do_xsd(xsd.error_log.last_error)}"
        )
    return elemento


_texto = partial(texto, ns=_NS)
_obrigatorio = partial(obrigatorio, ns=_NS)
_no = partial(grupo, ns=_NS)


def _documento(no: etree._Element) -> str:
    return _texto(no, "nfe:CNPJ") or _obrigatorio(no, "nfe:CPF")


def _resumo(raiz: etree._Element) -> NotaRecebida:
    return NotaRecebida(
        tipo="resumo",
        chave=_obrigatorio(raiz, "nfe:chNFe"),
        emitente_documento=_documento(raiz),
        emitente_nome=_obrigatorio(raiz, "nfe:xNome"),
        emissao=_data(_obrigatorio(raiz, "nfe:dhEmi")),
        valor=_valor(_obrigatorio(raiz, "nfe:vNF")),
        situacao=SITUACAO_DO_RESUMO[_obrigatorio(raiz, "nfe:cSitNFe")],
        protocolo=_obrigatorio(raiz, "nfe:nProt"),
        autorizado_em=_data(_obrigatorio(raiz, "nfe:dhRecbto")),
    )


def _completa(raiz: etree._Element) -> NotaRecebida:
    inf = _no(raiz, "nfe:NFe/nfe:infNFe")
    prot = _no(raiz, "nfe:protNFe/nfe:infProt")
    chave = _obrigatorio(prot, "nfe:chNFe")
    if inf.get("Id") != f"NFe{chave}":
        raise DocumentoRecebidoInvalido("a chave do protocolo não é a da NF-e do nfeProc")
    cstat = _obrigatorio(prot, "nfe:cStat")
    if cstat in CSTAT_AUTORIZADA:
        situacao = "autorizada"
    elif cstat in CSTAT_DENEGADA:
        situacao = "denegada"
    else:
        raise DocumentoRecebidoInvalido(f"protocolo {cstat} não é de autorização nem de denegação")
    emitente = _no(inf, "nfe:emit")
    return NotaRecebida(
        tipo="completo",
        chave=chave,
        emitente_documento=_documento(emitente),
        emitente_nome=_obrigatorio(emitente, "nfe:xNome"),
        emissao=_data(_obrigatorio(inf, "nfe:ide/nfe:dhEmi")),
        valor=_valor(_obrigatorio(inf, "nfe:total/nfe:ICMSTot/nfe:vNF")),
        situacao=situacao,
        protocolo=_texto(prot, "nfe:nProt"),
        autorizado_em=_data(_obrigatorio(prot, "nfe:dhRecbto")),
    )


def _resumo_evento(raiz: etree._Element) -> EventoRecebido:
    return EventoRecebido(
        chave=_obrigatorio(raiz, "nfe:chNFe"),
        tipo_evento=_obrigatorio(raiz, "nfe:tpEvento"),
        sequencia=int(_obrigatorio(raiz, "nfe:nSeqEvento")),
        autor_documento=_documento(raiz),
        ocorrido_em=_data(_obrigatorio(raiz, "nfe:dhEvento")),
        protocolo=_obrigatorio(raiz, "nfe:nProt"),
        descricao=_texto(raiz, "nfe:xEvento"),
        registrado=True,
    )


def _evento_completo(raiz: etree._Element) -> EventoRecebido:
    inf = _no(raiz, "nfe:evento/nfe:infEvento")
    ret = _no(raiz, "nfe:retEvento/nfe:infEvento")
    return EventoRecebido(
        chave=_obrigatorio(inf, "nfe:chNFe"),
        tipo_evento=_obrigatorio(inf, "nfe:tpEvento"),
        sequencia=int(_obrigatorio(inf, "nfe:nSeqEvento")),
        autor_documento=_documento(inf),
        ocorrido_em=_data(_obrigatorio(inf, "nfe:dhEvento")),
        protocolo=_texto(ret, "nfe:nProt"),
        descricao=_texto(inf, "nfe:detEvento/nfe:descEvento"),
        registrado=_texto(ret, "nfe:cStat") in CSTAT_EVENTO_REGISTRADO,
    )


_LEITORES: dict[str, Callable[[etree._Element], NotaRecebida | EventoRecebido]] = {
    "resNFe": _resumo,
    "nfeProc": _completa,
    "resEvento": _resumo_evento,
    "procEventoNFe": _evento_completo,
}


def ler(xml: bytes) -> NotaRecebida | EventoRecebido:
    """Valida no XSD oficial e extrai o que a visão por chave precisa."""
    elemento = validar(xml)
    return _LEITORES[etree.QName(elemento).localname](elemento)


__all__ = [
    "PARSER",
    "SCHEMAS",
    "SITUACAO_DO_RESUMO",
    "TIPO_CANCELAMENTO",
    "DocumentoRecebidoInvalido",
    "EventoRecebido",
    "NotaRecebida",
    "ler",
    "validar",
]
