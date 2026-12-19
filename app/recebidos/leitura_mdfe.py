"""O que vem dentro de cada `docZip` da distribuição do MDF-e, validado no XSD oficial antes de valer.

A NT MDF-e 2015.002 v1.03 (§3, tabela de distribuição a terceiros, e AR13) diz o que o interessado recebe: o
**MDF-e** (`mdfeProc`) e os eventos de **cancelamento**, **encerramento** e **inclusão de condutor**
(`procEventoMDFe`). Não há resumo: o MDF-e chega sempre inteiro. Os dois conteúdos têm XSD oficial no pacote
`mdfe-3.00`:

| Raiz | Schema |
|---|---|
| `mdfeProc` | `procMDFe_v3.00.xsd` |
| `procEventoMDFe` | `procEventoMDFe_v3.00.xsd` |

Conteúdo com outra raiz, que não valida no schema, ou com protocolo que não é de uso autorizado
(`app.mdfe.autorizacao.CSTAT_AUTORIZADA`; o MDF-e não tem denegação) é recusado aqui
(`DocumentoRecebidoInvalido`): quem chama não grava o documento e o NSU dele vira lacuna.

O valor do item na visão por chave é o `tot/vCarga` (valor total da carga transportada): é o único valor
monetário total do leiaute do MDF-e. Um evento é registrado quando o `retEventoMDFe` traz um dos `cStat` de
registro do MOC 3.00b (`app.mdfe.evento_retorno.CSTAT_REGISTRADO`); o de `tpEvento` 110111 cancela o MDF-e. O
encerramento (110112) não muda a situação: aparece nos eventos do detalhe.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from lxml import etree

from app.core.erro_seguro import falha_do_xsd
from app.mdfe.autorizacao import CSTAT_AUTORIZADA
from app.mdfe.evento_retorno import CSTAT_REGISTRADO
from app.recebidos.conteudo import (
    DocumentoRecebidoInvalido,
    EventoRecebido,
    NotaRecebida,
    data,
    decimal,
    grupo,
    obrigatorio,
    raiz,
    schema,
    texto,
)

NS = "http://www.portalfiscal.inf.br/mdfe"
_NS = {"mdfe": NS}
PASTA = "mdfe-3.00"
SCHEMAS: dict[str, tuple[str, str]] = {
    "mdfeProc": (PASTA, "procMDFe_v3.00.xsd"),
    "procEventoMDFe": (PASTA, "procEventoMDFe_v3.00.xsd"),
}

_texto = partial(texto, ns=_NS)
_obrigatorio = partial(obrigatorio, ns=_NS)
_grupo = partial(grupo, ns=_NS)


def validar(xml: bytes) -> etree._Element:
    """Raiz do documento, já conferida contra o XSD oficial da raiz."""
    elemento = raiz(xml)
    qname = etree.QName(elemento)
    if qname.namespace != NS or qname.localname not in SCHEMAS:
        raise DocumentoRecebidoInvalido(
            f"conteúdo {qname.localname!r} fora do leiaute da distribuição do MDF-e"
        )
    pasta, arquivo = SCHEMAS[qname.localname]
    xsd = schema(pasta, arquivo)
    if not xsd.validate(elemento):
        raise DocumentoRecebidoInvalido(
            f"recusado por {arquivo}: {falha_do_xsd(xsd.error_log.last_error)}"
        )
    return elemento


def _documento(no: etree._Element) -> str:
    return _texto(no, "mdfe:CNPJ") or _obrigatorio(no, "mdfe:CPF")


def _manifesto(elemento: etree._Element) -> NotaRecebida:
    inf = _grupo(elemento, "mdfe:MDFe/mdfe:infMDFe")
    prot = _grupo(elemento, "mdfe:protMDFe/mdfe:infProt")
    chave = _obrigatorio(prot, "mdfe:chMDFe")
    if inf.get("Id") != f"MDFe{chave}":
        raise DocumentoRecebidoInvalido("a chave do protocolo não é a do MDF-e do mdfeProc")
    cstat = _obrigatorio(prot, "mdfe:cStat")
    if cstat not in CSTAT_AUTORIZADA:
        raise DocumentoRecebidoInvalido(f"protocolo {cstat} não é de uso autorizado do MDF-e")
    emitente = _grupo(inf, "mdfe:emit")
    return NotaRecebida(
        tipo="completo",
        chave=chave,
        emitente_documento=_documento(emitente),
        emitente_nome=_obrigatorio(emitente, "mdfe:xNome"),
        emissao=data(_obrigatorio(inf, "mdfe:ide/mdfe:dhEmi")),
        valor=decimal(_obrigatorio(inf, "mdfe:tot/mdfe:vCarga")),
        situacao="autorizada",
        protocolo=_texto(prot, "mdfe:nProt"),
        autorizado_em=data(_obrigatorio(prot, "mdfe:dhRecbto")),
    )


def _evento(elemento: etree._Element) -> EventoRecebido:
    inf = _grupo(elemento, "mdfe:eventoMDFe/mdfe:infEvento")
    ret = _grupo(elemento, "mdfe:retEventoMDFe/mdfe:infEvento")
    return EventoRecebido(
        chave=_obrigatorio(inf, "mdfe:chMDFe"),
        tipo_evento=_obrigatorio(inf, "mdfe:tpEvento"),
        sequencia=int(_obrigatorio(inf, "mdfe:nSeqEvento")),
        autor_documento=_documento(inf),
        ocorrido_em=data(_obrigatorio(inf, "mdfe:dhEvento")),
        protocolo=_texto(ret, "mdfe:nProt"),
        # `detEvento` é `xs:any`: a descrição mora no grupo do evento (`evCancMDFe/descEvento`, ...).
        descricao=_texto(inf, "mdfe:detEvento/*/mdfe:descEvento"),
        registrado=_texto(ret, "mdfe:cStat") in CSTAT_REGISTRADO,
    )


_LEITORES: dict[str, Callable[[etree._Element], NotaRecebida | EventoRecebido]] = {
    "mdfeProc": _manifesto,
    "procEventoMDFe": _evento,
}


def ler(xml: bytes) -> NotaRecebida | EventoRecebido:
    """Valida no XSD oficial e extrai o que a visão por chave precisa."""
    elemento = validar(xml)
    return _LEITORES[etree.QName(elemento).localname](elemento)


__all__ = ["NS", "SCHEMAS", "ler", "validar"]
