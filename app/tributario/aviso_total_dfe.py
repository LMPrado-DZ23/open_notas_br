"""Aviso do `vTotDFe` com CBS e IBS por fora entre 01/01/2027 e o início da incidência.

As notas técnicas mandam somar IBS e CBS ao total do documento desde 01/01/2027, e o motor segue o texto publicado até o
ajuste anunciado no comunicado conjunto de 23/12/2026. Só que até a incidência (`app.tributario.incidencia`) nada disso é
cobrado: quem integra precisa saber que o total não é o valor a cobrar.

O aviso sai do XML gravado, então a emissão, a consulta e a repetição da mesma chave respondem igual.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from pydantic import BaseModel, Field

from app.core.fiscal import FUSO_BRASILIA
from app.tributario import incidencia

CODIGO = "TOTAL_COM_CBS_IBS_DE_TESTE"
#: Cabeçalho com o código, nas rotas que devolvem só o XML (o corpo é o documento assinado).
CABECALHO = "X-Aviso"
#: O cabeçalho no OpenAPI das rotas que o emitem (`responses[200]["headers"]`).
CABECALHO_OPENAPI: Final[dict[str, Any]] = {
    CABECALHO: {
        "description": (
            "só quando há aviso. `TOTAL_COM_CBS_IBS_DE_TESTE`: emitido de 01/01 a 28/02/2027, com IBS ou CBS somados ao "
            "vTotDFe que ainda não são cobrados. É o mesmo código do campo `avisos` das respostas em JSON"
        ),
        "schema": {"type": "string", "enum": [CODIGO]},
    }
}

#: `dhEmi` do documento ou `dhEvento` do evento: o primeiro do XML é o da identificação.
_RE_MOMENTO = re.compile(r"<(?:dhEmi|dhEvento)>([^<]+)<")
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
            "soma IBS ou CBS, que ainda não são cobrados"
        ),
    )


def avisos_do_xml(xml: str | None) -> list[AvisoOut]:
    """O aviso, quando o `vTotDFe` soma IBS ou CBS maior que zero e a emissão é da transição (data de Brasília)."""
    if xml is None or "<vTotDFe>" not in xml or not _soma_ibs_cbs(xml):
        return []
    achado = _RE_MOMENTO.search(xml)
    if achado is None:
        return []
    dia = datetime.fromisoformat(achado[1]).astimezone(FUSO_BRASILIA).date()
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
    """`X-Aviso` com o código, para a resposta que é o próprio XML; vazio sem aviso."""
    avisos = avisos_do_xml(xml)
    return {CABECALHO: avisos[0].codigo} if avisos else {}


__all__ = [
    "CABECALHO",
    "CABECALHO_OPENAPI",
    "CODIGO",
    "AvisoOut",
    "ComAvisos",
    "avisos_do_xml",
    "cabecalho_do_xml",
]
