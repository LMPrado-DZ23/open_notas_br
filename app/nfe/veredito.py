"""O veredito de autorização da NF-e e da NFC-e: a fonte única dos `cStat` que autorizam e dos alertas que os acompanham.

Autorizam (MOC 7.0, Anexo I, 4.4.1; NT 2026.002 v1.11, §2.1, p. 4, tabela de resultados): 100, 120 "Autorizado o uso da
NF-e, com alerta" e 150 (fora de prazo). O 120 existe em produção desde 05/10/2026 (p. 3), "inicialmente somente para a
NFC-e" (p. 4); a tabela é da NF-e, e por isso ele vale nos dois modelos. A nota "será autorizada normalmente" e não precisa
ser "corrigida e novamente transmitida" (p. 5). Fora de prazo e com alerta, o autorizador responde 120, não 150 (p. 5).

Os alertas vêm no grupo PR13 do `protNFe/infProt` (0 a 5 pares `cMsg` e `xMsg`, pp. 5 e 6) da autorização, do recibo e da
consulta, e também na rejeição, com os identificados até ela (p. 5). O texto é da SEFAZ: é dado, tem limite e nunca muda a
decisão. O leiaute instalado discorda da nota em dois pontos: `leiauteConsSitNFe_v4.00.xsd` não tem o grupo, e
`leiauteNFe_v4.00.xsd` exige o `cMsg` que a nota deixa opcional. Por isso o XSD confere a resposta sem os alertas
(`tirar_alertas`), e o `protNFe` é guardado como veio.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from lxml import etree

from app.core.xml_seguro import parser_endurecido

NS: Final = "http://www.portalfiscal.inf.br/nfe"
CSTAT_AUTORIZADA: Final = frozenset({"100", "120", "150"})
#: O autorizador diz que autorizou, ou que processou o lote (104), e a prova da nota não veio ou não confere: a nota pode
#: valer lá. O desfecho é por consulta da chave, nunca rejeição.
CSTAT_SEM_PROVA: Final = CSTAT_AUTORIZADA | {"104"}
#: Modelos desta tabela. Nos outros DF-e, nenhum manual ou nota em `sources/` traz autorização com alerta.
MODELOS: Final = frozenset({"55", "65"})
#: NT 2026.002 v1.11, §2.2 (p. 5) e PR13 a PR15 (p. 6).
MAX_ALERTAS: Final = 5
MAX_TEXTO: Final = 255

_TAGS: Final = frozenset({f"{{{NS}}}cMsg", f"{{{NS}}}xMsg"})


@dataclass(frozen=True, slots=True)
class Alerta:
    """Um par do grupo PR13; `codigo` é `None` quando a SEFAZ não o manda (0-1) ou manda fora de 1 a 4 dígitos."""

    codigo: str | None
    mensagem: str


def ler_alertas(inf_prot: etree._Element | None) -> tuple[Alerta, ...]:
    """Os alertas do `infProt`, na ordem, até 5, com o texto em uma linha e até 255 caracteres."""
    lidos: list[Alerta] = []
    codigo: str | None = None
    for filho in inf_prot if inf_prot is not None else ():
        if filho.tag not in _TAGS:
            continue
        texto = " ".join((filho.text or "").split())
        if filho.tag == f"{{{NS}}}cMsg":
            codigo = texto if re.fullmatch(r"[0-9]{1,4}", texto) else None
            continue
        if texto:
            lidos.append(Alerta(codigo, texto[:MAX_TEXTO]))
        codigo = None
    return tuple(lidos[:MAX_ALERTAS])


def alertas_do_xml(xml_autorizado: str | None) -> tuple[Alerta, ...]:
    """Os alertas do `nfeProc` gravado, que guarda o `protNFe` como veio."""
    # Sem o grupo, o caso de quase toda nota, o XML nem é aberto.
    if not xml_autorizado or "xMsg>" not in xml_autorizado:
        return ()
    raiz = etree.fromstring(xml_autorizado.encode("utf-8"), parser_endurecido())
    return ler_alertas(raiz.find(f"{{{NS}}}protNFe/{{{NS}}}infProt"))


def tirar_alertas(raiz: etree._Element) -> etree._Element:
    """A árvore sem os alertas dos `protNFe`, para conferir no XSD. Muda a árvore recebida."""
    for inf_prot in raiz.iter(f"{{{NS}}}infProt"):
        for filho in [filho for filho in inf_prot if filho.tag in _TAGS]:
            inf_prot.remove(filho)
    return raiz


def sem_espaco(valor: str | None) -> str | None:
    """`xs:base64Binary` sem o espaço em branco do XML, que nele não tem significado; vazio é ausente."""
    return re.sub(r"[ \t\r\n]+", "", valor or "") or None


def texto_do_protocolo(inf_prot: etree._Element, tag: str) -> str | None:
    """O campo do `infProt` sem o espaço em volta; o `digVal` (`DigestValueType`, `xmldsig-core-schema_v1.01.xsd`), sem
    espaço nenhum. Vazio é ausente (`None`). O campo é o filho direto e único, só com texto (comentário não o corta):
    aninhado, repetido, de outro namespace, com elemento dentro ou só com comentário sai `""`, que não confere com nada
    nem passa por ausente."""
    achados = list(inf_prot.iter(f"{{*}}{tag}"))
    if not achados:
        return None
    campo = achados[0]
    if (
        len(achados) > 1
        or campo.tag != f"{{{NS}}}{tag}"
        or campo.getparent() is not inf_prot
        or campo.find("*") is not None
    ):
        return ""
    texto = campo.xpath("string()")
    lido = sem_espaco(texto) if tag == "digVal" else texto.strip(" \t\r\n")
    return lido or ("" if len(campo) else None)


def aparar_protocolo(raiz: etree._Element) -> etree._Element:
    """A árvore com os campos do `infProt` sem o espaço em volta, para conferir no XSD, que nos `xs:string` o preserva e
    recusa (`tiposBasico_v4.00.xsd`). Muda a árvore recebida."""
    for inf_prot in raiz.iter(f"{{{NS}}}infProt"):
        for filho in inf_prot:
            filho.text = (filho.text or "").strip(" \t\r\n")
    return raiz


__all__ = [
    "CSTAT_AUTORIZADA",
    "CSTAT_SEM_PROVA",
    "MAX_ALERTAS",
    "MAX_TEXTO",
    "MODELOS",
    "Alerta",
    "alertas_do_xml",
    "aparar_protocolo",
    "ler_alertas",
    "sem_espaco",
    "texto_do_protocolo",
    "tirar_alertas",
]
