"""Autorização: lê o `ret*` da recepção síncrona e monta o documento processado (`*Proc`).

MOC (NFCom 1.00a, NFAg 1.00l, NFGás 1.00g), Visão Geral, §4.2: recepção **síncrona e sem lote** — o retorno já traz
o desfecho; rejeição descarta o documento ("podendo ser corrigida e novamente transmitida"). §7.4: o protocolo tem
**16** dígitos. Autorizado (`100`, ou `150` fora de prazo) **só com** `prot*` e `nProt`; `cStat` de autorização sem
protocolo não é autorização.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from lxml import etree

from app.core.xml_seguro import parser_endurecido
from app.dfe_servicos import Perfil, xsd

CSTAT_AUTORIZADA = frozenset({"100", "150"})
#: Duplicidade, "Validações de Banco de Dados" do Anexo I (539 e 204: NFCom 1.00a G39/G40, NFAg 1.00l G33/G34, NFGás
#: 1.00g G32/G33): o documento pode existir no autorizador — nem rejeição nem autorização.
CSTAT_INCERTA = frozenset({"204", "539"})
#: O autorizador guarda o número: 218 "já está cancelada na base de dados da SEFAZ" e 224 "já está substituída" (NFCom
#: G41/G42, NFAg G35/G36, NFGás G34/G35), as situações 101 (cancelada) e 102 (substituída) e a duplicidade. A tentativa
#: nova não o reaproveita.
NUMERO_GUARDADO_NO_AUTORIZADOR = frozenset({"218", "224", "101", "102"}) | CSTAT_INCERTA
PROTOCOLO = re.compile(r"[0-9]{16}")


@dataclass(frozen=True, slots=True)
class Resultado:
    cstat: str
    motivo: str | None
    chave: str | None
    protocolo: str | None
    protocolo_xml: bytes | None
    #: `tpAmb` do `infProt`.
    ambiente: str | None = None

    @property
    def autorizada(self) -> bool:
        return (
            self.cstat in CSTAT_AUTORIZADA
            and self.protocolo_xml is not None
            and bool(self.protocolo and PROTOCOLO.fullmatch(self.protocolo))
        )

    def autoriza(self, *, chave: str, tp_amb: str) -> bool:
        """Autoriza **este** documento neste ambiente: protocolo de outra chave ou de outro `tpAmb` não é prova."""
        return self.autorizada and self.chave == chave and self.ambiente == tp_amb


def _texto(no: etree._Element, caminho: str, ns: dict[str, str]) -> str | None:
    valor = no.findtext(caminho, namespaces=ns)
    return valor.strip() if valor and valor.strip() else None


def interpretar_retorno(perfil: Perfil, raiz: etree._Element) -> Resultado:
    """`ret*` → desfecho. O `cStat` do `infProt`, quando existe, é o do documento (o externo é do serviço)."""
    ns = {"n": perfil.ns}
    cstat = _texto(raiz, "n:cStat", ns) or ""
    motivo = _texto(raiz, "n:xMotivo", ns)
    protocolo = raiz.find(f"n:{perfil.prot}", ns)
    # `infProt` é 1-1 no `TProt*`, mas o retorno não passa pelo XSD: `prot*` sem ele não é protocolo.
    inf = protocolo.find("n:infProt", ns) if protocolo is not None else None
    if protocolo is None or inf is None:
        return Resultado(cstat, motivo, None, None, None)
    return Resultado(
        cstat=_texto(inf, "n:cStat", ns) or cstat,
        motivo=_texto(inf, "n:xMotivo", ns) or motivo,
        chave=_texto(inf, f"n:{perfil.ch}", ns),
        protocolo=_texto(inf, "n:nProt", ns),
        protocolo_xml=etree.tostring(protocolo),
        ambiente=_texto(inf, "n:tpAmb", ns),
    )


def montar_proc(perfil: Perfil, assinado: bytes, protocolo_xml: bytes) -> bytes:
    """`*Proc` = documento assinado + `prot*` (`proc*_v1.00.xsd`), validado antes de sair."""
    raiz = etree.Element(
        f"{{{perfil.ns}}}{perfil.proc}", nsmap={None: perfil.ns}, versao=perfil.versao
    )
    raiz.append(etree.fromstring(assinado, parser_endurecido()))
    raiz.append(etree.fromstring(protocolo_xml, parser_endurecido()))
    proc = etree.tostring(raiz, encoding="utf-8", xml_declaration=True)
    xsd.validar(perfil, proc, perfil.xsd(f"proc{perfil.radical}"))
    return proc


__all__ = [
    "CSTAT_AUTORIZADA",
    "CSTAT_INCERTA",
    "NUMERO_GUARDADO_NO_AUTORIZADOR",
    "PROTOCOLO",
    "Resultado",
    "interpretar_retorno",
    "montar_proc",
]
