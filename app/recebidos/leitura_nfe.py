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
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from functools import lru_cache

from lxml import etree

from app.contrato_v2.prova import CSTAT_AUTORIZADA, CSTAT_DENEGADA
from app.contrato_v2.reconsulta import CSTAT_EVENTO_REGISTRADO
from app.core.schemas import raiz_schemas

NS = "http://www.portalfiscal.inf.br/nfe"
_NS = {"nfe": NS}
PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)

SCHEMAS: dict[str, tuple[str, str]] = {
    "resNFe": ("nfe-distdfe-1.01", "resNFe_v1.01.xsd"),
    "resEvento": ("nfe-distdfe-1.01", "resEvento_v1.01.xsd"),
    "nfeProc": ("nfe-4.00", "procNFe_v4.00.xsd"),
    "procEventoNFe": ("nfe-evento-1.00", "procEventoNFe_v1.00.xsd"),
}
#: `cSitNFe` do `resNFe` (NT 2014.002 v1.40, campo C14).
SITUACAO_DO_RESUMO = {"1": "autorizada", "2": "denegada", "3": "cancelada"}
#: Evento que muda a situação da nota recebida: cancelamento (MOC 7.0, tabela de eventos).
TIPO_CANCELAMENTO = "110111"


class DocumentoRecebidoInvalido(ValueError):
    """O conteúdo do `docZip` não é um dos quatro do leiaute, ou não valida no XSD oficial."""


@dataclass(frozen=True, slots=True)
class NotaRecebida:
    """`resNFe` (`tipo="resumo"`) ou `nfeProc` (`tipo="completo"`)."""

    tipo: str
    chave: str
    emitente_documento: str
    emitente_nome: str
    emissao: datetime
    valor: Decimal
    situacao: str
    protocolo: str | None
    autorizado_em: datetime


@dataclass(frozen=True, slots=True)
class EventoRecebido:
    """`resEvento` ou `procEventoNFe`. `registrado` é falso só para `procEventoNFe` sem registro aceito."""

    chave: str
    tipo_evento: str
    sequencia: int
    autor_documento: str
    ocorrido_em: datetime
    protocolo: str | None
    descricao: str | None
    registrado: bool

    @property
    def cancela(self) -> bool:
        return self.registrado and self.tipo_evento == TIPO_CANCELAMENTO


@lru_cache(maxsize=len(SCHEMAS))
def _schema(pasta: str, arquivo: str) -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(raiz_schemas() / pasta / arquivo), PARSER))


def _raiz(xml: bytes) -> etree._Element:
    if b"<!DOCTYPE" in xml.upper():
        raise DocumentoRecebidoInvalido("documento com DOCTYPE: recusado (ADR-005)")
    try:
        return etree.fromstring(xml, PARSER)
    except etree.XMLSyntaxError as exc:
        raise DocumentoRecebidoInvalido(f"documento mal formado: {exc}") from exc


def validar(xml: bytes) -> etree._Element:
    """Raiz do documento, já conferida contra o XSD oficial da raiz."""
    raiz = _raiz(xml)
    qname = etree.QName(raiz)
    if qname.namespace != NS or qname.localname not in SCHEMAS:
        raise DocumentoRecebidoInvalido(
            f"conteúdo {qname.localname!r} fora do leiaute da distribuição da NF-e"
        )
    pasta, arquivo = SCHEMAS[qname.localname]
    schema = _schema(pasta, arquivo)
    if not schema.validate(raiz):
        raise DocumentoRecebidoInvalido(f"recusado por {arquivo}: {schema.error_log.last_error}")
    return raiz


def _texto(no: etree._Element, caminho: str) -> str | None:
    valor = no.findtext(caminho, namespaces=_NS)
    return valor.strip() if valor is not None and valor.strip() else None


def _obrigatorio(no: etree._Element, caminho: str) -> str:
    """Campo que o XSD exige. A recusa aqui só acontece com schema trocado: o documento já foi validado."""
    valor = _texto(no, caminho)
    if valor is None:
        raise DocumentoRecebidoInvalido(f"campo {caminho} ausente")
    return valor


def _no(pai: etree._Element, caminho: str) -> etree._Element:
    """Grupo que o XSD exige (mesma ressalva de `_obrigatorio`)."""
    achado = pai.find(caminho, _NS)
    if achado is None:
        raise DocumentoRecebidoInvalido(f"grupo {caminho} ausente")
    return achado


def _data(valor: str) -> datetime:
    return datetime.fromisoformat(valor)


def _valor(valor: str) -> Decimal:
    try:
        return Decimal(valor)
    except InvalidOperation as exc:  # o padrão TDec_1302 do XSD já recusa: só com schema trocado
        raise DocumentoRecebidoInvalido(f"valor fora do padrão: {valor!r}") from exc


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
    raiz = validar(xml)
    return _LEITORES[etree.QName(raiz).localname](raiz)


__all__ = [
    "SCHEMAS",
    "SITUACAO_DO_RESUMO",
    "TIPO_CANCELAMENTO",
    "DocumentoRecebidoInvalido",
    "EventoRecebido",
    "NotaRecebida",
    "ler",
    "validar",
]
