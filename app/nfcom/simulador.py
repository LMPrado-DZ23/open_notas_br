"""Autorizador simulado da NFCom: o ambiente `simulacao` do `/v2/nfcom` (ONB-070).

Mesmo papel e mesmas marcas do `app.contrato_v2.simulador` (NF-e): é um **transporte** que responde em processo,
sem rede, e todo o caminho real roda (numeração, geração, assinatura, XSD, envelope compactado, interpretação do
retorno). Marcas: `tpAmb` 2, `verAplic` `SIMULADOR-ONB`, `xMotivo` começando com `SIMULACAO:` e `nProt` sintético
de **16** dígitos começando com `9` (o protocolo da NFCom tem 16, MOC NFCom 1.00a §7.4).

Cenários: `autorizar` (100), `rejeitar` (999, sem protocolo) e `sem_resposta` (o envio estoura). A NFCom não tem
denegação: o §4.2.6 do MOC só prevê rejeição ou autorização. Evento de cancelamento é sempre registrado (135); a
consulta de situação responde 217 (o simulador não guarda estado, e o único desfecho que pede reconsulta é
`sem_resposta`, em que nada chegou à "autoridade").
"""

from __future__ import annotations

import base64
import gzip
import hashlib
from datetime import UTC, datetime

from lxml import etree

from app.core.ambiente import tp_amb
from app.core.fiscal import FUSO_BRASILIA
from app.core.xml_seguro import parser_endurecido
from app.db.models.enums import AmbienteFiscal
from app.nfcom import NS

NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"
VER_APLIC = "SIMULADOR-ONB"
TP_AMB = tp_amb(AmbienteFiscal.HOMOLOGACAO)
URL_SIMULADOR = "https://simulador.sefaz.invalid/nfcom"
CENARIOS = {
    "autorizar": ("100", "SIMULACAO: Autorizado o uso da NFCom"),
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


class SefazSimuladaNFCom:
    """Transporte em processo; `cenario` vale para a autorização."""

    def __init__(self, cenario: str = "autorizar") -> None:
        self.cenario = cenario

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        dados = etree.fromstring(corpo, parser_endurecido()).find(".//{*}NFComDadosMsg")
        assert dados is not None  # todo envelope da NFCom sai do registro com NFComDadosMsg
        if len(dados):
            pedido = dados[0]
            if pedido.tag == f"{{{NS}}}eventoNFCom":
                return self._evento(pedido)
            return self._consulta(pedido)
        nfcom = etree.fromstring(
            gzip.decompress(base64.b64decode(dados.text or "")), parser_endurecido()
        )
        return self._autorizar(nfcom)

    def _autorizar(self, nfcom: etree._Element) -> bytes:
        if self.cenario == "sem_resposta":
            raise TimeoutError("SIMULACAO: autorizador sem resposta")
        inf = nfcom.find(f"{{{NS}}}infNFCom")
        assert inf is not None  # a NFCom sai do gerador, que sempre escreve infNFCom
        chave = inf.attrib["Id"][5:]
        digest = nfcom.findtext(f".//{{{NS_DSIG}}}DigestValue") or ""
        cstat, motivo = CENARIOS[self.cenario]
        prot = "" if cstat == "999" else f"<nProt>{protocolo(chave)}</nProt>"
        momento = _agora()
        return _envelope(
            f'<retNFCom xmlns="{NS}" versao="1.00"><tpAmb>{TP_AMB}</tpAmb><cUF>{chave[:2]}</cUF>'
            f"<verAplic>{VER_APLIC}</verAplic><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>"
            f'<protNFCom versao="1.00"><infProt><tpAmb>{TP_AMB}</tpAmb><verAplic>{VER_APLIC}</verAplic>'
            f"<chNFCom>{chave}</chNFCom><dhRecbto>{momento}</dhRecbto>{prot}"
            f"<digVal>{digest}</digVal><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>"
            "</infProt></protNFCom></retNFCom>"
        )

    def _evento(self, evento: etree._Element) -> bytes:
        def campo(tag: str) -> str:
            return evento.findtext(f".//{{{NS}}}{tag}") or ""

        chave, tipo, sequencia = campo("chNFCom"), campo("tpEvento"), campo("nSeqEvento")
        return _envelope(
            f'<retEventoNFCom xmlns="{NS}" versao="1.00"><infEvento><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><cOrgao>{chave[:2]}</cOrgao><cStat>135</cStat>"
            "<xMotivo>SIMULACAO: Evento registrado e vinculado a NFCom</xMotivo>"
            f"<chNFCom>{chave}</chNFCom><tpEvento>{tipo}</tpEvento><xEvento>Cancelamento</xEvento>"
            f"<nSeqEvento>{sequencia}</nSeqEvento><dhRegEvento>{_agora()}</dhRegEvento>"
            f"<nProt>{protocolo(chave + tipo + sequencia)}</nProt></infEvento></retEventoNFCom>"
        )

    def _consulta(self, consulta: etree._Element) -> bytes:
        chave = consulta.findtext(f"{{{NS}}}chNFCom") or ""
        return _envelope(
            f'<retConsSitNFCom xmlns="{NS}" versao="1.00"><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><cStat>217</cStat>"
            "<xMotivo>SIMULACAO: Rejeição: NFCom não consta na base de dados da SEFAZ</xMotivo>"
            f"<cUF>{chave[:2]}</cUF></retConsSitNFCom>"
        )


__all__ = ["CENARIOS", "URL_SIMULADOR", "SefazSimuladaNFCom", "protocolo"]
