"""Autorização da NFCom: lê o `retNFCom` e monta o `nfcomProc` (núcleo comum, `app.dfe_servicos.autorizacao`).

MOC NFCom 1.00a, Visão Geral, §4.2: recepção **síncrona e sem lote** — o retorno já traz o desfecho. §4.2.6:
rejeição descarta a NFCom ("podendo ser corrigida e novamente transmitida"); autorização a grava, com protocolo.
§7.4: o protocolo tem **16** dígitos. Autorizado (`100`, ou `150` fora de prazo, regra G38) **só com** `protNFCom`
e `nProt`; `cStat` de autorização sem protocolo não é autorização (A5).
"""

from __future__ import annotations

from lxml import etree

from app.dfe_servicos import autorizacao as _nucleo
from app.dfe_servicos.autorizacao import CSTAT_AUTORIZADA, CSTAT_INCERTA, PROTOCOLO
from app.dfe_servicos.autorizacao import Resultado as ResultadoNFCom
from app.nfcom.perfil import PERFIL


def interpretar_retorno(raiz: etree._Element) -> ResultadoNFCom:
    """`retNFCom` → desfecho. O `cStat` do `infProt`, quando existe, é o da NFCom (o externo é do serviço)."""
    return _nucleo.interpretar_retorno(PERFIL, raiz)


def montar_proc(nfcom_assinada: bytes, protocolo_xml: bytes) -> bytes:
    """`nfcomProc` = NFCom assinada + `protNFCom` (`procNFCom_v1.00.xsd`), validado antes de sair."""
    return _nucleo.montar_proc(PERFIL, nfcom_assinada, protocolo_xml)


__all__ = [
    "CSTAT_AUTORIZADA",
    "CSTAT_INCERTA",
    "PROTOCOLO",
    "ResultadoNFCom",
    "interpretar_retorno",
    "montar_proc",
]
