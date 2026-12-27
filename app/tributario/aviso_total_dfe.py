"""Aviso do total com CBS e IBS por fora entre 01/01/2027 e o início da incidência.

As notas técnicas mandam somar IBS e CBS ao total do documento desde 01/01/2027 (`vTotDFe`; `vNFTot` na NF-e e na NFC-e,
NT 2026.008; `vTotNF` na NFS-e nacional, Anexo I v1.02, E1555), e o motor segue o texto publicado até o
ajuste anunciado no comunicado conjunto de 23/12/2026. Só que até a incidência (`app.tributario.incidencia`) nada disso é
cobrado: quem integra precisa saber que o total não é o valor a cobrar.

O aviso sai do XML gravado, então a emissão, a consulta e a repetição da mesma chave respondem igual.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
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
#: NT 2025.002-RTC v1.62, YA03-10 (865), VB01-05 (1137) e W60-05 (1004).
_PAGAMENTO_DA_NFCE = (
    " (na NFC-e com vNFTot, o autorizador exige pagamento que cubra o vNFTot, rejeição 865; para registrar só o vNF, emita "
    "sem vItem e sem vNFTot enquanto a falta deles é aceita)"
)


@dataclass(frozen=True, slots=True)
class _Total:
    """O campo do total de um leiaute, as parcelas que a regra soma nele e de onde sai a data do fato."""

    tag: str
    #: As parcelas de IBS e CBS do total. O `gTribSN` do Simples tem tags próprias e não entra.
    parcelas: re.Pattern[str]
    #: Total do mesmo documento sem IBS e CBS: o valor a cobrar enquanto não há incidência.
    a_cobrar: str | None = None
    momento: re.Pattern[str] = _RE_MOMENTO
    #: Onde a nota técnica do documento, já ajustada ao adiamento, trata do destaque de teste. `None`: sem ajuste lido.
    ajuste: str | None = None

    def soma_ibs_cbs(self, xml: str) -> bool:
        """Lê o `IBSCBSTot` ou, no modelo sem ele, o grupo único do documento."""
        totais = xml[max(xml.find("<IBSCBSTot>"), 0) :]
        return any(Decimal(valor) > 0 for valor in self.parcelas.findall(totais))

    def dia(self, xml: str) -> date | None:
        """Data de Brasília; a da NFS-e é a competência, que o leiaute já traz sem hora."""
        achado = self.momento.search(xml)
        if achado is None:
            return None
        lido = datetime.fromisoformat(achado[1])
        return (lido.astimezone(FUSO_BRASILIA) if lido.tzinfo else lido).date()

    def valor_a_cobrar(self, xml: str) -> str:
        if self.a_cobrar is None:
            return "o valor a cobrar não os inclui"
        achado = re.search(rf"<{self.a_cobrar}>([^<]+)<", xml)
        valor = f", R$ {achado[1].replace('.', ',')}" if achado else ""
        texto = f"o valor a cobrar, sem eles, é o {self.a_cobrar}{valor}"
        return texto + (_PAGAMENTO_DA_NFCE if "<mod>65</mod>" in xml else "")


_TOTAIS = (
    # NT 2026.004 §4.
    _Total("vTotDFe", re.compile(r"<v(?:IBS|CBS)>([^<]+)<")),
    # NT 2026.008 v1.02, VB01-10: vIBS, vCBS e, no monofásico, o devido e o retido (UB105a-10 e UB105b-10).
    # A NT 2025.002-RTC v1.62, já ajustada, não os tira da soma e diz que não são cobrados.
    _Total(
        "vNFTot",
        re.compile(r"<v(?:IBS|CBS)(?:Mono(?:Reten)?)?>([^<]+)<"),
        "vNF",
        ajuste="NT 2025.002-RTC v1.62, p. 7, observação 2",
    ),
    # Anexo I v1.02 da NFS-e, linha 73 (E1555).
    _Total(
        "vTotNF",
        re.compile(r"<v(?:IBSTot|CBS)>([^<]+)<"),
        "vLiq",
        re.compile(r"<dCompet>([^<]+)<"),
    ),
)


class AvisoOut(BaseModel):
    codigo: str = Field(description="identificador estável do aviso")
    mensagem: str
    fonte: str = Field(description="ato oficial que sustenta o aviso")


class ComAvisos(BaseModel):
    """Campo comum às respostas de documento e de evento."""

    avisos: list[AvisoOut] = Field(
        default_factory=list,
        description=(
            "não impedem a emissão. `TOTAL_COM_CBS_IBS_DE_TESTE`: documento emitido de 01/01 a 28/02/2027 (na NFS-e, com "
            "essa competência) em que o total (vTotDFe, vNFTot ou vTotNF) soma IBS ou CBS, que ainda não são cobrados"
        ),
    )


def ressalva_do_vnftot(emissao: date) -> str:
    """Complemento do aviso que pede o `vNFTot`, enquanto ele é maior que o valor a cobrar."""
    if not incidencia.em_transicao(emissao):
        return ""
    return (
        ". Informado, o vNFTot soma o IBS e a CBS, que não são cobrados antes de "
        f"{incidencia.inicio_por_extenso()}: até lá, o valor a cobrar é o vNF"
    )


def avisos_do_xml(xml: str | None) -> list[AvisoOut]:
    """O aviso, quando o total soma IBS ou CBS maior que zero e o fato é da transição (data de Brasília)."""
    if xml is None:
        return []
    total = next((t for t in _TOTAIS if f"<{t.tag}>" in xml), None)
    if total is None or not total.soma_ibs_cbs(xml):
        return []
    dia = total.dia(xml)
    if dia is None or not incidencia.em_transicao(dia):
        return []
    ressalva, norma = "", f" e {total.ajuste}"
    if total.ajuste is None:
        ressalva = (
            ". A regra do total pode mudar com o ajuste das notas técnicas anunciado no comunicado"
        )
        norma = " e 5 (ajuste das notas técnicas)"
    vespera = incidencia.INICIO_DA_INCIDENCIA - timedelta(days=1)
    return [
        AvisoOut(
            codigo=CODIGO,
            mensagem=(
                f"o {total.tag} soma o IBS e a CBS porque a nota técnica vigente manda, mas esse destaque é de teste: não "
                f"há cobrança de CBS e IBS até {vespera:%d/%m/%Y}, e {total.valor_a_cobrar(xml)}{ressalva}"
            ),
            fonte=f"{incidencia.DOCUMENTO}, itens 1 e 3.2 (sem cobrança até lá){norma}",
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
    "ressalva_do_vnftot",
]
