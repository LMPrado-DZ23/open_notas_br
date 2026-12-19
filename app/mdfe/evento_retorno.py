"""Leitura do `retEventoMDFe`: o evento foi registrado, já existia ou foi recusado?

Os códigos vêm do MOC MDF-e 3.00b, não de analogia com NF-e ou CT-e (que usam outros números):

| `cStat` | Significado | Fonte |
|---|---|---|
| `135` | evento registrado e vinculado ao MDF-e | item 5.1.7 |
| `136` | evento registrado, vínculo prejudicado (MDF-e ainda não está na base) | item 5.1.7 |
| `134` | evento registrado e vinculado a MDF-e em situação diferente de autorizada (alerta) | item 5.1.7 |
| `631` | duplicidade de evento (`cOrgao` + `tpEvento` + `chMDFe` + `nSeqEvento`) | item 5.1.5, regra J08 |

Os três primeiros são registro; `631` diz que o evento **já estava** registrado — tratar como falha faria o
cliente reenviar para sempre. O resto é rejeição, e o motivo vem no `xMotivo`.

No schema (`TRetEvento` em `eventoMDFeTiposBasico_v3.00.xsd`) só `tpAmb`, `verAplic`, `cOrgao`, `cStat` e
`xMotivo` são obrigatórios; `chMDFe`, `tpEvento`, `nSeqEvento`, `dhRegEvento` e `nProt` são `minOccurs="0"`.
O texto do MOC (5.1.2) os dá como obrigatórios quando há registro, mas o XSD não garante — então quem lê não
pode contar com eles: ausentes, viram `None`, e quem confere o retorno compara só o que veio.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache

from lxml import etree

from app.core import xml_seguro
from app.core.erro_seguro import falha_do_xsd
from app.core.schemas import raiz_schemas

NS = "http://www.portalfiscal.inf.br/mdfe"
VERSAO = "3.00"
CSTAT_REGISTRADO = frozenset({"134", "135", "136"})
CSTAT_DUPLICADO = frozenset({"631"})


class ErroRetornoEventoMDFe(ValueError):
    """A resposta não é um `retEventoMDFe` legível: não dá para saber o desfecho do evento."""


@dataclass(frozen=True, slots=True)
class ResultadoEventoMDFe:
    cstat: str
    motivo: str | None
    chave: str | None
    tipo_evento: str | None
    sequencia: str | None
    protocolo: str | None
    registrado_em: str | None
    ambiente: str | None
    registrado: bool
    duplicado: bool

    @property
    def aceito(self) -> bool:
        """Registrado ou duplicado: nos dois casos o evento existe no autorizador."""
        return self.registrado or self.duplicado


def _raiz(dados: bytes | etree._Element) -> etree._Element:
    if isinstance(dados, bytes):
        try:
            raiz = xml_seguro.ler_xml_externo(dados)
        except xml_seguro.XmlComDtd as exc:
            raise ErroRetornoEventoMDFe("resposta com DOCTYPE: recusada (ADR 0013)") from exc
        except etree.XMLSyntaxError as exc:
            raise ErroRetornoEventoMDFe(f"resposta mal formada: {exc}") from exc
    else:
        raiz = dados

    if raiz.tag == f"{{{NS}}}retEventoMDFe":
        return raiz
    internos = raiz.xpath(".//mdfe:retEventoMDFe", namespaces={"mdfe": NS})
    if not internos:
        raise ErroRetornoEventoMDFe("resposta não é retEventoMDFe")
    return internos[0]


def interpretar_retorno(dados: bytes | etree._Element) -> ResultadoEventoMDFe:
    raiz = _raiz(dados)
    ns = {"mdfe": NS}

    def primeiro(campo: str) -> str | None:
        valores = raiz.xpath(f"./mdfe:infEvento/mdfe:{campo}/text()", namespaces=ns)
        return valores[0].strip() if valores else None

    cstat = primeiro("cStat")
    if not cstat:
        # `cStat` é obrigatório no leiaute; sem ele a resposta não diz nada sobre o evento.
        raise ErroRetornoEventoMDFe("retEventoMDFe sem cStat")
    return ResultadoEventoMDFe(
        cstat=cstat,
        motivo=primeiro("xMotivo"),
        chave=primeiro("chMDFe"),
        tipo_evento=primeiro("tpEvento"),
        sequencia=primeiro("nSeqEvento"),
        protocolo=primeiro("nProt"),
        registrado_em=primeiro("dhRegEvento"),
        ambiente=primeiro("tpAmb"),
        registrado=cstat in CSTAT_REGISTRADO,
        duplicado=cstat in CSTAT_DUPLICADO,
    )


@cache
def _schema_proc() -> etree.XMLSchema:
    """Compila o XSD uma vez por processo. Trocar schema em runtime é deploy, não requisição."""
    caminho = raiz_schemas() / "mdfe-3.00" / "procEventoMDFe_v3.00.xsd"
    return etree.XMLSchema(
        etree.parse(str(caminho), etree.XMLParser(resolve_entities=False, no_network=True))
    )


def validar_proc(xml: bytes) -> None:
    """Valida o `procEventoMDFe` no XSD oficial; fora do leiaute não é prova de registro."""
    schema = _schema_proc()
    raiz = etree.fromstring(xml, etree.XMLParser(resolve_entities=False, no_network=True))
    if not schema.validate(raiz):
        raise ErroRetornoEventoMDFe(
            f"procEventoMDFe fora do leiaute: {falha_do_xsd(schema.error_log.last_error)}"
        )


def montar_proc(evento_assinado: bytes, retorno: bytes | etree._Element) -> bytes:
    """Junta evento e retorno no `procEventoMDFe` (`TProcEvento`): o par que prova o registro."""
    proc = etree.Element(f"{{{NS}}}procEventoMDFe", nsmap={None: NS}, versao=VERSAO)
    proc.append(etree.fromstring(evento_assinado))
    # Reparsear solta o retorno do envelope SOAP: sem isso os prefixos do envelope viajam junto no `proc`.
    proc.append(etree.fromstring(etree.tostring(_raiz(retorno))))
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(proc, encoding="utf-8")


__all__ = [
    "CSTAT_DUPLICADO",
    "CSTAT_REGISTRADO",
    "ErroRetornoEventoMDFe",
    "ResultadoEventoMDFe",
    "interpretar_retorno",
    "montar_proc",
    "validar_proc",
]
