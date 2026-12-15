"""Autorizador simulado do BP-e: o ambiente `simulacao` do `/v2/bpe` (ONB-070).

Mesmo papel e mesmas marcas do `app.contrato_v2.simulador` (NF-e): é um **transporte** que responde em processo, sem
rede, e todo o caminho real roda (numeração, geração, assinatura, XSD, envelope compactado, interpretação do retorno).
Marcas: `tpAmb` 2, `verAplic` `SIMULADOR-ONB`, `xMotivo` começando com `SIMULACAO:` e `nProt` sintético de **15**
dígitos começando com `9` (o protocolo do BP-e tem 15, MOC BP-e 1.00b §8.5).

Cenários: `autorizar` (100), `rejeitar` (999, sem protocolo) e `sem_resposta` (o envio estoura). O BP-e não tem
denegação: o "Final do Processamento" do §4.1 só prevê rejeição ou autorização. Evento é sempre registrado (135); a
consulta de situação responde 217 (o simulador não guarda estado) e o status, 107.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
from datetime import UTC, datetime

from lxml import etree

from app.bpe import NS
from app.core.ambiente import tp_amb
from app.core.fiscal import FUSO_BRASILIA
from app.db.models.enums import AmbienteFiscal

NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"
VER_APLIC = "SIMULADOR-ONB"
TP_AMB = tp_amb(AmbienteFiscal.HOMOLOGACAO)
URL_SIMULADOR = "https://simulador.sefaz.invalid/bpe"
CENARIOS = {
    "autorizar": ("100", "SIMULACAO: Autorizado o uso do BP-e"),
    "rejeitar": ("999", "SIMULACAO: Rejeição: Erro não catalogado"),
}


def _agora() -> str:
    return datetime.now(UTC).astimezone(FUSO_BRASILIA).isoformat(timespec="seconds")


def protocolo(semente: str) -> str:
    """15 dígitos determinísticos por semente, prefixo `9` (sintético)."""
    numero = int(hashlib.sha256(semente.encode()).hexdigest(), 16) % 10**14
    return f"9{numero:014d}"


def _envelope(conteudo: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f"{conteudo}</soap:Body></soap:Envelope>"
    ).encode()


class SefazSimuladaBPe:
    """Transporte em processo; `cenario` vale para a autorização."""

    def __init__(self, cenario: str = "autorizar") -> None:
        self.cenario = cenario

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        dados = etree.fromstring(corpo).find(".//{*}bpeDadosMsg")
        assert dados is not None  # todo envelope do BP-e sai do registro com bpeDadosMsg
        if len(dados):
            pedido = dados[0]
            if pedido.tag == f"{{{NS}}}eventoBPe":
                return self._evento(pedido)
            if pedido.tag == f"{{{NS}}}consStatServBPe":
                return self._status()
            return self._consulta(pedido)
        bpe = etree.fromstring(gzip.decompress(base64.b64decode(dados.text or "")))
        return self._autorizar(bpe)

    def _autorizar(self, bpe: etree._Element) -> bytes:
        if self.cenario == "sem_resposta":
            raise TimeoutError("SIMULACAO: autorizador sem resposta")
        inf = bpe.find(f"{{{NS}}}infBPe")
        assert inf is not None  # o BP-e sai do gerador, que sempre escreve infBPe
        chave = inf.attrib["Id"][3:]
        digest = bpe.findtext(f".//{{{NS_DSIG}}}DigestValue") or ""
        cstat, motivo = CENARIOS[self.cenario]
        prot = "" if cstat == "999" else f"<nProt>{protocolo(chave)}</nProt>"
        return _envelope(
            f'<retBPe xmlns="{NS}" versao="1.00"><tpAmb>{TP_AMB}</tpAmb><cUF>{chave[:2]}</cUF>'
            f"<verAplic>{VER_APLIC}</verAplic><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>"
            f'<protBPe versao="1.00"><infProt><tpAmb>{TP_AMB}</tpAmb><verAplic>{VER_APLIC}</verAplic>'
            f"<chBPe>{chave}</chBPe><dhRecbto>{_agora()}</dhRecbto>{prot}"
            f"<digVal>{digest}</digVal><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>"
            "</infProt></protBPe></retBPe>"
        )

    def _evento(self, evento: etree._Element) -> bytes:
        def campo(tag: str) -> str:
            return evento.findtext(f".//{{{NS}}}{tag}") or ""

        chave, tipo, sequencia = campo("chBPe"), campo("tpEvento"), campo("nSeqEvento")
        return _envelope(
            f'<retEventoBPe xmlns="{NS}" versao="1.00"><infEvento><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><cOrgao>{chave[:2]}</cOrgao><cStat>135</cStat>"
            "<xMotivo>SIMULACAO: Evento registrado e vinculado a BP-e</xMotivo>"
            f"<chBPe>{chave}</chBPe><tpEvento>{tipo}</tpEvento><xEvento>{campo('descEvento')}</xEvento>"
            f"<nSeqEvento>{sequencia}</nSeqEvento><dhRegEvento>{_agora()}</dhRegEvento>"
            f"<nProt>{protocolo(chave + tipo + sequencia)}</nProt></infEvento></retEventoBPe>"
        )

    def _consulta(self, consulta: etree._Element) -> bytes:
        chave = consulta.findtext(f"{{{NS}}}chBPe") or ""
        return _envelope(
            f'<retConsSitBPe xmlns="{NS}" versao="1.00"><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><cStat>217</cStat>"
            "<xMotivo>SIMULACAO: Rejeição: BP-e não consta na base de dados da SEFAZ</xMotivo>"
            f"<cUF>{chave[:2]}</cUF></retConsSitBPe>"
        )

    def _status(self) -> bytes:
        return _envelope(
            f'<retConsStatServBPe xmlns="{NS}" versao="1.00"><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><cStat>107</cStat>"
            f"<xMotivo>SIMULACAO: Serviço em Operação</xMotivo><cUF>43</cUF><dhRecbto>{_agora()}</dhRecbto>"
            "</retConsStatServBPe>"
        )


__all__ = ["CENARIOS", "URL_SIMULADOR", "SefazSimuladaBPe", "protocolo"]
