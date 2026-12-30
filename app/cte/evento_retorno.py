"""Leitura do `retEventoCTe`: o evento foi registrado, duplicado ou recusado?

O leiaute separa dois níveis, e confundir os dois é o erro clássico:

- **lote**: `cStat 128` = "Lote de Evento Processado" — diz que o pedido foi processado, **não** que o evento
  vale;
- **evento**: `cStat 135`, `134` ou `136` — o registro. O MOC CT-e 4.00 (Visão Geral, §5, leiaute do
  `retEventoCTe`, p. 53) torna `dhRegEvento` e `nProt` obrigatórios "no caso de homologação do evento
  cStat=135, 134 ou cStat=136";
- `cStat 631` = "Rejeição: Duplicidade de evento" (§5, regra N16, p. 55: duplicidade por `cOrgao + tpEvento +
  chCTe + nSeqEvento`) — **já existe** um evento naquela sequência. O `573` é a duplicidade da NF-e; o MOC do
  CT-e não o usa, e tratá-lo como duplicidade aqui aceitava rejeição como se fosse registro.

Se um 631 vale como aceite do pedido é decisão do serviço (`app.cte.evento_registro`): no cancelamento, que é
único, sim; na carta de correção, só repetindo tentativa pendente de mesmo conteúdo. O resto é recusa, e o
motivo vem no `xMotivo`.

O `procEventoCTe` (`procEventoCTe_v4.00.xsd`, `TProcEvento`) é o par evento assinado + retorno: é ele que prova
o registro, e só existe depois de passar no XSD.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache

from lxml import etree

from app.core import xml_seguro
from app.core.erro_seguro import falha_do_xsd
from app.core.schemas import raiz_schemas
from app.nfe.validacao import ErroValidacaoNFe

NS = "http://www.portalfiscal.inf.br/cte"
VERSAO = "4.00"
SCHEMA_PROC = raiz_schemas() / "cte-4.00" / "procEventoCTe_v4.00.xsd"
#: MOC CT-e 4.00 §5 (retorno do evento): registro homologado.
CSTAT_REGISTRADO = frozenset({"135", "134", "136"})
#: MOC CT-e 4.00 §5, regra N16: "Rejeição: Duplicidade de evento".
CSTAT_DUPLICADO = frozenset({"631"})
#: Registrado ou duplicado: há evento no autorizador nesta sequência.
CSTAT_OCUPA_SEQUENCIA = CSTAT_REGISTRADO | CSTAT_DUPLICADO


@dataclass(frozen=True, slots=True)
class ResultadoEventoCTe:
    cstat: str
    motivo: str | None
    chave: str | None
    tipo_evento: str | None
    sequencia: str | None
    protocolo: str | None
    registrado: bool
    duplicado: bool
    #: `tpAmb` do retorno, para conferir que o autorizador respondeu sobre o ambiente do evento enviado.
    ambiente: str | None = None

    @property
    def aceito(self) -> bool:
        """Registrado ou duplicado: nos dois casos existe evento naquela sequência no autorizador.

        Não diz se o pedido foi atendido: um 631 na carta de correção pode ser de outro conteúdo.
        """
        return self.registrado or self.duplicado


def _raiz(dados: bytes | etree._Element) -> etree._Element:
    if isinstance(dados, bytes):
        try:
            raiz = xml_seguro.ler_xml_externo(dados)
        except xml_seguro.XmlComDtd as exc:
            raise ErroValidacaoNFe("resposta com DOCTYPE: recusada (ADR 0013)") from exc
        except etree.XMLSyntaxError as exc:
            raise ErroValidacaoNFe(f"resposta mal formada: {exc}") from exc
    else:
        raiz = dados

    if raiz.tag == f"{{{NS}}}retEventoCTe":
        return raiz
    internos = raiz.xpath(".//cte:retEventoCTe", namespaces={"cte": NS})
    if not internos:
        raise ErroValidacaoNFe("resposta não é retEventoCTe")
    return internos[0]


def interpretar_retorno(dados: bytes | etree._Element) -> ResultadoEventoCTe:
    raiz = _raiz(dados)
    ns = {"cte": NS}

    def primeiro(caminho: str) -> str | None:
        valores = raiz.xpath(f"{caminho}/text()", namespaces=ns)
        return valores[0].strip() if valores else None

    cstat = primeiro("./cte:infEvento/cte:cStat") or ""
    return ResultadoEventoCTe(
        cstat=cstat,
        motivo=primeiro("./cte:infEvento/cte:xMotivo"),
        chave=primeiro("./cte:infEvento/cte:chCTe"),
        tipo_evento=primeiro("./cte:infEvento/cte:tpEvento"),
        sequencia=primeiro("./cte:infEvento/cte:nSeqEvento"),
        protocolo=primeiro("./cte:infEvento/cte:nProt"),
        registrado=cstat in CSTAT_REGISTRADO,
        duplicado=cstat in CSTAT_DUPLICADO,
        ambiente=primeiro("./cte:infEvento/cte:tpAmb"),
    )


def montar_proc(evento_assinado: bytes, retorno: bytes | etree._Element) -> bytes:
    """Junta evento assinado e `retEventoCTe` no `procEventoCTe`, na ordem do `TProcEvento`."""
    proc = etree.Element(f"{{{NS}}}procEventoCTe", nsmap={None: NS}, versao=VERSAO)
    proc.append(etree.fromstring(evento_assinado))
    # Reparsear solta o retorno do envelope SOAP: sem isso os prefixos do envelope viajam junto no `proc`.
    proc.append(etree.fromstring(etree.tostring(_raiz(retorno))))
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(proc, encoding="utf-8")


def _parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True)


@cache
def _schema_proc() -> etree.XMLSchema:
    """Compila o XSD uma vez por processo. Trocar schema em runtime é deploy, não requisição."""
    return etree.XMLSchema(etree.parse(str(SCHEMA_PROC), _parser()))


def validar_proc(xml: bytes) -> None:
    """Valida o `procEventoCTe` no XSD oficial; fora do leiaute não é prova de registro."""
    schema = _schema_proc()
    if not schema.validate(etree.fromstring(xml, _parser())):
        raise ErroValidacaoNFe(
            f"procEventoCTe fora do leiaute: {falha_do_xsd(schema.error_log.last_error)}"
        )


__all__ = [
    "CSTAT_DUPLICADO",
    "CSTAT_OCUPA_SEQUENCIA",
    "CSTAT_REGISTRADO",
    "SCHEMA_PROC",
    "ResultadoEventoCTe",
    "interpretar_retorno",
    "montar_proc",
    "validar_proc",
]
