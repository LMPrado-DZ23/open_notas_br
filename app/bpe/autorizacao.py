"""Autorização do BP-e: lê o `retBPe` e monta o `bpeProc`.

MOC BP-e 1.00b, Visão Geral, §4.1: recepção **síncrona sem a formação de lotes** — o retorno já traz o desfecho.
"Final do Processamento": rejeição descarta o BP-e ("podendo ser corrigido e novamente transmitido"); autorização o
grava, com protocolo. §8.5: o protocolo tem **15** dígitos. Autorizado (`100`, ou `150` fora de prazo, regra F52)
**só com** `protBPe` e `nProt`; `cStat` de autorização sem protocolo não é autorização (A5).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from lxml import etree

from app.bpe import NS, VERSAO, xsd

CSTAT_AUTORIZADA = frozenset({"100", "150"})
#: Duplicidade (§5.3, "Validações de Banco de Dados", rejeições 539 e 204): o BP-e pode existir no autorizador —
#: nem rejeição nem autorização.
CSTAT_INCERTA = frozenset({"204", "539"})
#: Rejeições 218 ("BP-e já está cancelado na base de dados da SEFAZ") e 224 ("já está substituído"), as situações 101
#: (cancelado) e 102 (substituído) e a duplicidade 539 (o número já é de OUTRO bilhete, com diferença na chave): o
#: autorizador guarda o número, e a tentativa nova não o reaproveita. O 539 prende o número para sempre: a reconsulta que
#: responde 217 ("não consta") sobre a NOSSA chave não o libera, porque o número é de outra. O 204 (a mesma chave) não está
#: aqui: seguido de 217 ele libera. A marca é o `codigo_status` do documento, que a reconsulta do 217 não reescreve.
NUMERO_GUARDADO_NO_AUTORIZADOR = frozenset({"218", "224", "101", "102", "539"})
PROTOCOLO = re.compile(r"[0-9]{15}")
_NS = {"n": NS}


@dataclass(frozen=True, slots=True)
class ResultadoBPe:
    cstat: str
    motivo: str | None
    chave: str | None
    protocolo: str | None
    protocolo_xml: bytes | None
    #: `tpAmb` do infProt.
    ambiente: str | None = None

    @property
    def autorizada(self) -> bool:
        return (
            self.cstat in CSTAT_AUTORIZADA
            and self.protocolo_xml is not None
            and bool(self.protocolo and PROTOCOLO.fullmatch(self.protocolo))
        )

    def autoriza(self, *, chave: str, tp_amb: str) -> bool:
        """Autoriza **este** BP-e neste ambiente: protocolo de outra chave ou de outro `tpAmb` não é prova."""
        return self.autorizada and self.chave == chave and self.ambiente == tp_amb


def _texto(no: etree._Element, caminho: str) -> str | None:
    valor = no.findtext(caminho, namespaces=_NS)
    return valor.strip() if valor and valor.strip() else None


def interpretar_retorno(raiz: etree._Element) -> ResultadoBPe:
    """`retBPe` → desfecho. O `cStat` do `infProt`, quando existe, é o do BP-e (o externo é do serviço)."""
    cstat = _texto(raiz, "n:cStat") or ""
    motivo = _texto(raiz, "n:xMotivo")
    protocolo = raiz.find("n:protBPe", _NS)
    # `infProt` é 1-1 no `TProtBPe`, mas o retorno não passa pelo XSD: `protBPe` sem ele não é protocolo.
    inf = protocolo.find("n:infProt", _NS) if protocolo is not None else None
    if protocolo is None or inf is None:
        return ResultadoBPe(cstat, motivo, None, None, None)
    return ResultadoBPe(
        cstat=_texto(inf, "n:cStat") or cstat,
        motivo=_texto(inf, "n:xMotivo") or motivo,
        chave=_texto(inf, "n:chBPe"),
        protocolo=_texto(inf, "n:nProt"),
        protocolo_xml=etree.tostring(protocolo),
        ambiente=_texto(inf, "n:tpAmb"),
    )


def montar_proc(
    bpe_assinado: bytes,
    protocolo_xml: bytes,
    *,
    raiz: str = "bpeProc",
    xsd_proc: str = "procBPe_v1.00.xsd",
) -> bytes:
    """`bpeProc` = BP-e assinado + `protBPe` (`procBPe_v1.00.xsd`), validado antes de sair; o TM usa `bpeTMProc`."""
    no = etree.Element(f"{{{NS}}}{raiz}", nsmap={None: NS}, versao=VERSAO)
    no.append(etree.fromstring(bpe_assinado, xsd.parser()))
    no.append(etree.fromstring(protocolo_xml, xsd.parser()))
    proc = etree.tostring(no, encoding="utf-8", xml_declaration=True)
    xsd.validar(proc, xsd_proc)
    return proc


__all__ = [
    "CSTAT_AUTORIZADA",
    "CSTAT_INCERTA",
    "NUMERO_GUARDADO_NO_AUTORIZADOR",
    "ResultadoBPe",
    "interpretar_retorno",
    "montar_proc",
]
