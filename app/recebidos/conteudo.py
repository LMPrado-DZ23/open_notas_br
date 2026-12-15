"""O que um leitor de distribuição DF-e devolve, seja qual for o documento (NF-e, MDF-e, e os próximos).

Cada leitor (`leitura_nfe`, `leitura_mdfe`) valida o conteúdo do `docZip` no XSD oficial do documento e o reduz a
uma de duas formas, que a visão por chave (`app.recebidos.repositorio`) sabe gravar:

- `NotaRecebida` — o documento em si: resumo (`resNFe`) ou completo (`nfeProc`, `mdfeProc`);
- `EventoRecebido` — um evento do documento (`resEvento`, `procEventoNFe`, `procEventoMDFe`).

Conteúdo fora do leiaute, que não valida no XSD ou com protocolo que não é de uso autorizado é
`DocumentoRecebidoInvalido`: quem chama não grava o documento e o NSU dele vira lacuna.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from functools import lru_cache

from lxml import etree

from app.core import xml_seguro
from app.core.schemas import raiz_schemas

PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
#: Evento que cancela o documento: 110111 na NF-e (MOC 7.0) e no MDF-e (MOC 3.00b, `tpEvento`).
TIPO_CANCELAMENTO = "110111"


class DocumentoRecebidoInvalido(ValueError):
    """O conteúdo do `docZip` não é do leiaute da distribuição, ou não valida no XSD oficial."""


@dataclass(frozen=True, slots=True)
class NotaRecebida:
    """O documento: `tipo="resumo"` (`resNFe`) ou `tipo="completo"` (`nfeProc`, `mdfeProc`)."""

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
    """Evento do documento. `registrado` é falso só para evento completo sem registro aceito."""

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


@lru_cache(maxsize=16)
def schema(pasta: str, arquivo: str) -> etree.XMLSchema:
    """XSD oficial versionado em `src/notasbr/schemas/<pasta>/<arquivo>`, carregado uma vez."""
    return etree.XMLSchema(etree.parse(str(raiz_schemas() / pasta / arquivo), PARSER))


def raiz(xml: bytes) -> etree._Element:
    """Raiz do conteúdo, sem DTD nem entidade (ADR 0013)."""
    try:
        return xml_seguro.ler_xml_externo(xml)
    except xml_seguro.XmlComDtd as exc:
        raise DocumentoRecebidoInvalido("documento com DOCTYPE: recusado (ADR 0013)") from exc
    except etree.XMLSyntaxError as exc:
        raise DocumentoRecebidoInvalido(f"documento mal formado: {exc}") from exc


def texto(no: etree._Element, caminho: str, ns: dict[str, str]) -> str | None:
    valor = no.findtext(caminho, namespaces=ns)
    return valor.strip() if valor is not None and valor.strip() else None


def obrigatorio(no: etree._Element, caminho: str, ns: dict[str, str]) -> str:
    """Campo que o XSD exige. A recusa aqui só acontece com schema trocado: o documento já foi validado."""
    valor = texto(no, caminho, ns)
    if valor is None:
        raise DocumentoRecebidoInvalido(f"campo {caminho} ausente")
    return valor


def grupo(pai: etree._Element, caminho: str, ns: dict[str, str]) -> etree._Element:
    """Grupo que o XSD exige (mesma ressalva de `obrigatorio`)."""
    achado = pai.find(caminho, ns)
    if achado is None:
        raise DocumentoRecebidoInvalido(f"grupo {caminho} ausente")
    return achado


def data(valor: str) -> datetime:
    return datetime.fromisoformat(valor)


def decimal(valor: str) -> Decimal:
    try:
        return Decimal(valor)
    except InvalidOperation as exc:  # os padrões `TDec_*` do XSD já recusam: só com schema trocado
        raise DocumentoRecebidoInvalido(f"valor fora do padrão: {valor!r}") from exc


__all__ = [
    "PARSER",
    "TIPO_CANCELAMENTO",
    "DocumentoRecebidoInvalido",
    "EventoRecebido",
    "NotaRecebida",
    "data",
    "decimal",
    "grupo",
    "obrigatorio",
    "raiz",
    "schema",
    "texto",
]
