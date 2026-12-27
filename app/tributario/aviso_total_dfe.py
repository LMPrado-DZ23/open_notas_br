"""Avisos da resposta de emissão, a começar pelo do `vTotDFe` com CBS e IBS por fora entre 01/01/2027 e a incidência.

As notas técnicas mandam somar IBS e CBS ao total do documento desde 01/01/2027, e o motor segue o texto publicado até o
ajuste anunciado no comunicado conjunto de 23/12/2026. Só que até a incidência (`app.tributario.incidencia`) nada disso é
cobrado: quem integra precisa saber que o total não é o valor a cobrar.

Os outros dois são do que o motor deixa passar sem fonte para recusar e o autorizador pode rejeitar: a CBS zero de 2027 em
diante na NFAg e na NFGás (`CBS_ZERO_SEM_REGRA`) e o item do Simples sem o grupo `IBSCBS` na NFCom e no BP-e
(`SIMPLES_SEM_GTRIBSN`).

O aviso sai do XML gravado, então a emissão, a consulta e a repetição da mesma chave respondem igual.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from lxml import etree
from pydantic import BaseModel, Field

from app.contrato_v2.prova import PARSER_SEGURO
from app.core.ambiente import ambiente_fiscal
from app.core.fiscal import FUSO_BRASILIA
from app.db.models.enums import AmbienteFiscal
from app.dfe_servicos import simples
from app.rtc import tabelas
from app.tributario import incidencia
from app.tributario.aliquotas_publicadas import cbs_publicada

CODIGO = "TOTAL_COM_CBS_IBS_DE_TESTE"
CODIGO_CBS_ZERO = "CBS_ZERO_SEM_REGRA"
CODIGO_SEM_GTRIBSN = "SIMPLES_SEM_GTRIBSN"
#: Cabeçalho com o código, nas rotas que devolvem só o XML (o corpo é o documento assinado).
CABECALHO = "X-Aviso"
#: O cabeçalho no OpenAPI das rotas que o emitem (`responses[200]["headers"]`).
CABECALHO_OPENAPI: Final[dict[str, Any]] = {
    CABECALHO: {
        "description": (
            "só quando há aviso: os códigos do campo `avisos` das respostas em JSON, separados por vírgula. "
            "`TOTAL_COM_CBS_IBS_DE_TESTE`: emitido de 01/01 a 28/02/2027, com IBS ou CBS somados ao vTotDFe que ainda não são "
            "cobrados. `CBS_ZERO_SEM_REGRA` (NFAg e NFGás, de 2027 em diante) e `SIMPLES_SEM_GTRIBSN` (NFCom e BP-e): o "
            "autorizador pode rejeitar o documento"
        ),
        "schema": {"type": "string", "example": CODIGO},
    }
}

#: `dhEmi` do documento ou `dhEvento` do evento: o primeiro do XML é o da identificação.
_RE_MOMENTO = re.compile(r"<(?:dhEmi|dhEvento)>([^<]+)<")
#: NFAg (75) e NFGás (76): o leiaute não traz o CRT do emitente.
_RE_SEM_CRT = re.compile(r"<mod>7[56]</mod>")
#: NFCom (62) e BP-e (63) de emitente do Simples Nacional.
_RE_CRT_SIMPLES = re.compile(r"<mod>6[23]</mod>.*<CRT>[12]</CRT>", re.DOTALL)
#: As duas parcelas que a regra soma ao total (NT 2026.004 §4). O `gTribSN` do Simples tem tags próprias e não entra.
_RE_PARCELAS = re.compile(r"<v(?:IBS|CBS)>([^<]+)<")


def _soma_ibs_cbs(xml: str) -> bool:
    """O total soma IBS ou CBS maior que zero: lê o `IBSCBSTot` ou, no modelo sem ele, o grupo único do documento."""
    totais = xml[max(xml.find("<IBSCBSTot>"), 0) :]
    return any(Decimal(valor) > 0 for valor in _RE_PARCELAS.findall(totais))


class AvisoOut(BaseModel):
    codigo: str = Field(description="identificador estável do aviso")
    mensagem: str
    fonte: str = Field(description="ato oficial que sustenta o aviso")


class ComAvisos(BaseModel):
    """Campo comum às respostas de documento e de evento."""

    avisos: list[AvisoOut] = Field(
        default_factory=list,
        description=(
            "não impedem a emissão. `TOTAL_COM_CBS_IBS_DE_TESTE`: documento emitido de 01/01 a 28/02/2027 em que o vTotDFe "
            "soma IBS ou CBS, que ainda não são cobrados. `CBS_ZERO_SEM_REGRA`: NFAg ou NFGás de 2027 em diante com CBS zero em "
            "cClassTrib de alíquota padrão, que o autorizador pode rejeitar (326). `SIMPLES_SEM_GTRIBSN`: NFCom ou BP-e do "
            "Simples sem regime regular com item sem o grupo IBSCBS, e portanto sem o gTribSN"
        ),
    )


def _momento(xml: str) -> date | None:
    achado = _RE_MOMENTO.search(xml)
    return datetime.fromisoformat(achado[1]).astimezone(FUSO_BRASILIA).date() if achado else None


def _cbs_zero_sem_regra(xml: str, dia: date) -> list[AvisoOut]:
    """NFAg e NFGás com CBS zero na alíquota padrão do ano: aceita sem o regime do cadastro ou por analogia (CRT 2)."""
    if _RE_SEM_CRT.search(xml) is None or cbs_publicada(dia) is None:
        return []
    itens = []
    for det in etree.fromstring(xml.encode(), PARSER_SEGURO).iter("{*}det"):
        # `det/imposto` na NFAg e `det/gNormal/imposto` na NFGás.
        g = det.find(".//{*}IBSCBS/{*}gIBSCBS")
        if g is None or Decimal(g.findtext("{*}gCBS/{*}pCBS")) != 0:
            continue
        # As exceções da regra que pedem zero: tributação regular e área incentivada.
        if g.find("{*}gTribRegular") is not None or g.find("{*}gCBS/{*}gALCZFMCBS") is not None:
            continue
        classe = tabelas.classificacao(g.getparent().findtext("{*}cClassTrib"), dia)
        if classe is not None and classe.aliquota_padrao:
            itens.append(det.get("nItem"))
    if not itens:
        return []
    return [
        AvisoOut(
            codigo=CODIGO_CBS_ZERO,
            mensagem=(
                f"item {', '.join(itens)} com CBS zero em cClassTrib de alíquota padrão. O leiaute não leva o regime do "
                "emitente e a nota técnica não dá exceção ao Simples Nacional: o motor aceitou por analogia com a NFCom, em que "
                "o Simples em excesso de sublimite sem regime regular leva a CBS zerada, e o autorizador pode rejeitar com 326. "
                "Se o emitente não é esse caso, corrija a alíquota; declare o regime dele, com regime_inicio, em PUT "
                "/v1/me/config-fiscal"
            ),
            fonte="NT 2026.004 v1.02, §3 (rejeição 326); analogia com a NT NFCom 2026.005 v1.01, §6",
        )
    ]


def _simples_sem_gtribsn(xml: str, dia: date) -> list[AvisoOut]:
    """NFCom e BP-e do Simples sem regime regular com item sem o grupo `IBSCBS`: nenhuma regra o recusa, mas falta o
    `gTribSN` que a NT 2026.005 pede."""
    if _RE_CRT_SIMPLES.search(xml) is None or "<tpRegimeIBSCBS>" in xml:
        return []
    raiz = etree.fromstring(xml.encode(), PARSER_SEGURO)
    ambiente = ambiente_fiscal(raiz.findtext(".//{*}tpAmb"))
    if not simples.exigido(dia, homologacao=ambiente is AmbienteFiscal.HOMOLOGACAO):
        return []
    grupos = [e for e in raiz.iter("{*}imposto", "{*}imp")]
    if all(e.find("{*}IBSCBS") is not None for e in grupos):
        return []
    return [
        AvisoOut(
            codigo=CODIGO_SEM_GTRIBSN,
            mensagem=(
                "o emitente é do Simples Nacional sem regime regular do IBS e da CBS e há item sem o grupo IBSCBS, que leva o "
                "gTribSN com as alíquotas e os valores do Simples. O motor não os calcula: informe-os no pedido. O autorizador "
                "pode rejeitar com 1101 (CRT 1) ou 1103 (CRT 2)"
            ),
            fonte="NT 2026.005 v1.01 (Simples Nacional), §2.2 e §6",
        )
    ]


def avisos_do_xml(xml: str | None) -> list[AvisoOut]:
    """Os avisos do documento ou do evento, na data de Brasília."""
    if xml is None or (dia := _momento(xml)) is None:
        return []
    return [
        *_total_por_fora(xml, dia),
        *_cbs_zero_sem_regra(xml, dia),
        *_simples_sem_gtribsn(xml, dia),
    ]


def _total_por_fora(xml: str, dia: date) -> list[AvisoOut]:
    """O aviso, quando o `vTotDFe` soma IBS ou CBS maior que zero e a emissão é da transição (data de Brasília)."""
    if "<vTotDFe>" not in xml or not _soma_ibs_cbs(xml):
        return []
    if not incidencia.em_transicao(dia):
        return []
    vespera = incidencia.INICIO_DA_INCIDENCIA - timedelta(days=1)
    return [
        AvisoOut(
            codigo=CODIGO,
            mensagem=(
                "o vTotDFe soma o IBS e a CBS porque a nota técnica vigente manda, mas esse destaque é de teste: não há "
                f"cobrança de CBS e IBS até {vespera:%d/%m/%Y}, e o valor a cobrar não os inclui. A regra do total pode "
                "mudar com o ajuste das notas técnicas anunciado no comunicado"
            ),
            fonte=f"{incidencia.DOCUMENTO}, itens 3.2 e 5",
        )
    ]


def cabecalho_do_xml(xml: str | None) -> dict[str, str]:
    """`X-Aviso` com os códigos, para a resposta que é o próprio XML; vazio sem aviso."""
    avisos = avisos_do_xml(xml)
    return {CABECALHO: ",".join(aviso.codigo for aviso in avisos)} if avisos else {}


__all__ = [
    "CABECALHO",
    "CABECALHO_OPENAPI",
    "CODIGO",
    "CODIGO_CBS_ZERO",
    "CODIGO_SEM_GTRIBSN",
    "AvisoOut",
    "ComAvisos",
    "avisos_do_xml",
    "cabecalho_do_xml",
]
