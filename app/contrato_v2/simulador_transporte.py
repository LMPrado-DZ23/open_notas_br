"""Autorizador simulado do CT-e, CT-e OS, CT-e Simplificado e MDF-e: o ambiente `simulacao` do v2 (ONB-070).

Como `app.contrato_v2.simulador` (NF-e), é um **transporte** em processo, sem rede: geração, assinatura, XSD,
reserva, interpretação do retorno e montagem do `proc` são os reais; só a autoridade é trocada. As marcas são as
mesmas: `tpAmb` 2, `verAplic` `SIMULADOR-ONB`, `xMotivo` começando com `SIMULACAO:` e `nProt` sintético com prefixo 9.

Cenários (`cenario_simulacao`): `autorizar` (100), `rejeitar` (203, "Emissor não habilitado", código que existe nas duas
tabelas) e `sem_resposta` (o envio estoura e nada é registrado). Evento é sempre registrado (135). O simulador não
guarda estado: a consulta por chave responde 217, coerente com o único desfecho que a pede (`sem_resposta`).
"""

from __future__ import annotations

import base64
import gzip

from lxml import etree

from app.contrato_v2.simulador import TP_AMB, VER_APLIC, _agora, _envelope, _protocolo
from app.core.xml_seguro import ler_xml_externo

URL_SIMULADOR = "https://simulador.sefaz.invalid/transporte"
NS_CTE = "http://www.portalfiscal.inf.br/cte"
NS_MDFE = "http://www.portalfiscal.inf.br/mdfe"
NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"
NS_SOAP = "http://www.w3.org/2003/05/soap-envelope"

#: Documento → elemento do retorno da recepção.
RETORNO_DA_RECEPCAO = {
    "CTe": "retCTe",
    "CTeOS": "retCTeOS",
    "CTeSimp": "retCTeSimp",
    "MDFe": "retMDFe",
}
CENARIOS = {
    "autorizar": ("100", "SIMULACAO: Autorizado o uso do documento"),
    "rejeitar": ("203", "SIMULACAO: Rejeicao: Emissor nao habilitado para emissao"),
}


def _documento_do_pedido(corpo: bytes) -> etree._Element:
    """O XML fiscal do envelope: filho da área de dados ou, na recepção, GZip em Base64 (MOC §3.4.1)."""
    dados = ler_xml_externo(corpo).find(f"{{{NS_SOAP}}}Body")[0]
    if len(dados):
        return dados[0]
    return ler_xml_externo(gzip.decompress(base64.b64decode(dados.text)))


class AutorizadorDeTransporteSimulado:
    """Transporte em processo. `cenario` vale para a recepção do documento."""

    def __init__(self, cenario: str = "autorizar") -> None:
        self.cenario = cenario

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        raiz = _documento_do_pedido(corpo)
        nome = etree.QName(raiz).localname
        mdfe = etree.QName(raiz).namespace == NS_MDFE
        if nome in RETORNO_DA_RECEPCAO:
            return self._autorizar(raiz, nome, mdfe=mdfe)
        if nome == "consMDFeNaoEnc":
            # Sem base própria, como na consulta da chave: nenhum manifesto em aberto (112). O `cUF` é o da "UF que
            # atendeu à solicitação" (MOC MDF-e 3.00b §4.4.2, ER07): a SVRS, autorizador único do MDF-e.
            return _envelope(
                f'<retConsMDFeNaoEnc xmlns="{NS_MDFE}" versao="3.00"><tpAmb>{TP_AMB}</tpAmb>'
                f"<verAplic>{VER_APLIC}</verAplic><cStat>112</cStat>"
                "<xMotivo>SIMULACAO: Consulta MDF-e nao encerrados nao localizado</xMotivo>"
                "<cUF>43</cUF></retConsMDFeNaoEnc>"
            )
        if nome.startswith("evento"):
            return self._evento(raiz, mdfe=mdfe)
        return self._consulta(raiz, mdfe=mdfe)

    def _autorizar(self, raiz: etree._Element, nome: str, *, mdfe: bool) -> bytes:
        if self.cenario == "sem_resposta":
            raise TimeoutError("SIMULACAO: autorizador sem resposta")
        sufixo, ns, versao = _familia(mdfe)
        chave = raiz[0].attrib["Id"][-44:]
        cstat, motivo = CENARIOS[self.cenario]
        protocolo = ""
        if cstat == "100":
            digest = raiz.findtext(f".//{{{NS_DSIG}}}DigestValue") or ""
            protocolo = (
                f'<prot{sufixo} versao="{versao}"><infProt><tpAmb>{TP_AMB}</tpAmb>'
                f"<verAplic>{VER_APLIC}</verAplic><ch{sufixo}>{chave}</ch{sufixo}>"
                f"<dhRecbto>{_agora()}</dhRecbto><nProt>{_protocolo(chave)}</nProt><digVal>{digest}</digVal>"
                f"<cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo></infProt></prot{sufixo}>"
            )
        retorno = RETORNO_DA_RECEPCAO[nome]
        return _envelope(
            f'<{retorno} xmlns="{ns}" versao="{versao}"><tpAmb>{TP_AMB}</tpAmb><cUF>{chave[:2]}</cUF>'
            f"<verAplic>{VER_APLIC}</verAplic><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>"
            f"{protocolo}</{retorno}>"
        )

    def _evento(self, raiz: etree._Element, *, mdfe: bool) -> bytes:
        sufixo, ns, versao = _familia(mdfe)
        inf = raiz[0]

        def campo(tag: str) -> str:
            return inf.findtext(f"{{{ns}}}{tag}") or ""

        chave, tipo, sequencia = campo(f"ch{sufixo}"), campo("tpEvento"), campo("nSeqEvento")
        return _envelope(
            f'<retEvento{sufixo} xmlns="{ns}" versao="{versao}"><infEvento><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><cOrgao>{chave[:2]}</cOrgao><cStat>135</cStat>"
            f"<xMotivo>SIMULACAO: Evento registrado e vinculado ao documento</xMotivo>"
            f"<ch{sufixo}>{chave}</ch{sufixo}><tpEvento>{tipo}</tpEvento><xEvento>Evento simulado</xEvento>"
            f"<nSeqEvento>{sequencia}</nSeqEvento><dhRegEvento>{_agora()}</dhRegEvento>"
            f"<nProt>{_protocolo(chave + tipo + sequencia)}</nProt></infEvento></retEvento{sufixo}>"
        )

    def _consulta(self, raiz: etree._Element, *, mdfe: bool) -> bytes:
        sufixo, ns, versao = _familia(mdfe)
        chave = raiz.findtext(f"{{{ns}}}ch{sufixo}") or ""
        return _envelope(
            f'<retConsSit{sufixo} xmlns="{ns}" versao="{versao}"><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><cStat>217</cStat>"
            "<xMotivo>SIMULACAO: Rejeicao: documento nao consta na base de dados da SEFAZ</xMotivo>"
            f"<cUF>{chave[:2]}</cUF></retConsSit{sufixo}>"
        )


def _familia(mdfe: bool) -> tuple[str, str, str]:
    return ("MDFe", NS_MDFE, "3.00") if mdfe else ("CTe", NS_CTE, "4.00")


__all__ = ["CENARIOS", "URL_SIMULADOR", "AutorizadorDeTransporteSimulado"]
