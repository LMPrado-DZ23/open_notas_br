"""Autorizador simulado da DC-e: o ambiente `simulacao` do `/v2/dce` (ONB-070).

Mesmo papel e mesmas marcas do `app.contrato_v2.simulador` (NF-e): é um **transporte** que responde em processo, sem
rede, e todo o caminho real roda (numeração, geração, assinatura, XSD, envelope, interpretação do retorno). Marcas:
`tpAmb` 2, `verAplic` `SIMULADOR-ONB`, `xMotivo` começando com `SIMULACAO:` e `nProt` sintético de **16** dígitos
começando com `9` (o `TProt` da DC-e tem 16).

Cenários: `autorizar` (100), `rejeitar` (999, sem protocolo) e `sem_resposta` (o envio estoura). O evento de
cancelamento é registrado com `nProt` (o `cStat` 135 do retorno simulado é sintético: as fontes não dão o código do
registro, e o motor decide pelo protocolo — ADR 0030, item 4.5); a consulta responde 217 (o simulador não guarda
estado) e o status, 107.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

from lxml import etree

from app.core.ambiente import tp_amb
from app.core.fiscal import FUSO_BRASILIA
from app.core.xml_seguro import parser_endurecido
from app.db.models.enums import AmbienteFiscal
from app.dce import NS

NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"
VER_APLIC = "SIMULADOR-ONB"
TP_AMB = tp_amb(AmbienteFiscal.HOMOLOGACAO)
URL_SIMULADOR = "https://simulador.sefaz.invalid/dce"
CENARIOS = {
    "autorizar": ("100", "SIMULACAO: Autorizado o Uso"),
    "rejeitar": ("999", "SIMULACAO: Rejeição: Erro não catalogado"),
}


def _agora() -> str:
    return datetime.now(UTC).astimezone(FUSO_BRASILIA).isoformat(timespec="seconds")


def protocolo(semente: str) -> str:
    """16 dígitos determinísticos por semente, prefixo `9` (sintético)."""
    numero = int(hashlib.sha256(semente.encode()).hexdigest(), 16) % 10**15
    return f"9{numero:015d}"


def _envelope(conteudo: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f"{conteudo}</soap:Body></soap:Envelope>"
    ).encode()


class SefazSimuladaDCe:
    """Transporte em processo; `cenario` vale para a autorização."""

    def __init__(self, cenario: str = "autorizar") -> None:
        self.cenario = cenario

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        dados = etree.fromstring(corpo, parser_endurecido()).find(".//{*}dceDadosMsg")
        assert dados is not None and len(
            dados
        )  # todo envelope da DC-e sai do registro com dceDadosMsg
        pedido = dados[0]
        tipo = etree.QName(pedido).localname
        if tipo == "eventoDCe":
            return self._evento(pedido)
        if tipo == "consSitDCe":
            return self._consulta(pedido)
        if tipo == "consStatServDCe":
            return self._status()
        return self._autorizar(pedido)

    def _autorizar(self, dce: etree._Element) -> bytes:
        if self.cenario == "sem_resposta":
            raise TimeoutError("SIMULACAO: autorizador sem resposta")
        inf = dce.find(f"{{{NS}}}infDCe")
        assert inf is not None  # a DC-e sai do gerador, que sempre escreve infDCe
        chave = inf.attrib["Id"][3:]
        digest = dce.findtext(f".//{{{NS_DSIG}}}DigestValue") or ""
        cstat, motivo = CENARIOS[self.cenario]
        prot = "" if cstat == "999" else f"<nProt>{protocolo(chave)}</nProt>"
        momento = _agora()
        return _envelope(
            f'<retDCe xmlns="{NS}" versao="1.00"><tpAmb>{TP_AMB}</tpAmb><verAplic>{VER_APLIC}</verAplic>'
            f"<cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo><cUF>{chave[:2]}</cUF>"
            f'<dhRecbto>{momento}</dhRecbto><protDCe versao="1.00"><infProt><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><chDCe>{chave}</chDCe><dhRecbto>{momento}</dhRecbto>{prot}"
            f"<digVal>{digest}</digVal><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>"
            "</infProt></protDCe></retDCe>"
        )

    def _evento(self, evento: etree._Element) -> bytes:
        def campo(tag: str) -> str:
            return evento.findtext(f".//{{{NS}}}{tag}") or ""

        chave, tipo, sequencia = campo("chDCe"), campo("tpEvento"), campo("nSeqEvento")
        return _envelope(
            f'<retEventoDCe xmlns="{NS}" versao="1.00"><infEvento><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><cOrgao>{chave[:2]}</cOrgao><cStat>135</cStat>"
            "<xMotivo>SIMULACAO: Cancelamento homologado</xMotivo>"
            f"<chDCe>{chave}</chDCe><tpEvento>{tipo}</tpEvento><xEvento>Cancelamento homologado</xEvento>"
            f"<nSeqEvento>{sequencia}</nSeqEvento><dhRegEvento>{_agora()}</dhRegEvento>"
            f"<nProt>{protocolo(chave + tipo + sequencia)}</nProt></infEvento></retEventoDCe>"
        )

    def _consulta(self, consulta: etree._Element) -> bytes:
        chave = consulta.findtext(f"{{{NS}}}chDCe") or ""
        return _envelope(
            f'<retConsSitDCe xmlns="{NS}" versao="1.00"><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><cStat>217</cStat>"
            "<xMotivo>SIMULACAO: Rejeição: DCe inexistente na base de dados do SITE de autorização "
            f"consultado</xMotivo><cUF>{chave[:2]}</cUF><dhRecbto>{_agora()}</dhRecbto>"
            f"<chDCe>{chave}</chDCe></retConsSitDCe>"
        )

    def _status(self) -> bytes:
        return _envelope(
            f'<retConsStatServDCe xmlns="{NS}" versao="1.00"><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><cStat>107</cStat>"
            "<xMotivo>SIMULACAO: Serviço em Operação</xMotivo><cUF>41</cUF>"
            f"<dhRecbto>{_agora()}</dhRecbto></retConsStatServDCe>"
        )


__all__ = ["CENARIOS", "URL_SIMULADOR", "SefazSimuladaDCe", "protocolo"]
