"""Autorizador simulado: o ambiente `simulacao` do `/v2/<documento>` (ONB-070).

Mesmo papel e mesmas marcas do `app.contrato_v2.simulador` (NF-e): é um **transporte** que responde em processo,
sem rede, e todo o caminho real roda (numeração, geração, assinatura, XSD, envelope compactado, interpretação do
retorno). Marcas: `tpAmb` 2, `verAplic` `SIMULADOR-ONB`, `xMotivo` começando com `SIMULACAO:` e `nProt` sintético
de **16** dígitos começando com `9` (o protocolo da família tem 16, Visão Geral §7.4).

Cenários: `autorizar` (100), `rejeitar` (999, sem protocolo) e `sem_resposta` (o envio estoura). A família não tem
denegação: o §4.2.6 dos MOC só prevê rejeição ou autorização. Evento de cancelamento é sempre registrado (135); a
consulta de situação responde 217 (o simulador não guarda estado, e o único desfecho que pede reconsulta é
`sem_resposta`, em que nada chegou à "autoridade"); o status responde 107 (em operação).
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
from app.dfe_servicos import Perfil

NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"
VER_APLIC = "SIMULADOR-ONB"
TP_AMB = tp_amb(AmbienteFiscal.HOMOLOGACAO)
CENARIOS = ("autorizar", "rejeitar", "sem_resposta")


def url_simulador(perfil: Perfil) -> str:
    return f"https://simulador.sefaz.invalid/{perfil.slug}"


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


class SefazSimulada:
    """Transporte em processo; `cenario` vale para a autorização."""

    def __init__(self, perfil: Perfil, cenario: str = "autorizar") -> None:
        self.perfil = perfil
        self.cenario = cenario

    def _cenario(self) -> tuple[str, str]:
        if self.cenario == "rejeitar":
            return "999", "SIMULACAO: Rejeição: Erro não catalogado"
        return "100", f"SIMULACAO: Autorizado o uso da {self.perfil.rotulo}"

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        perfil = self.perfil
        dados = etree.fromstring(corpo, parser_endurecido()).find(
            f".//{{*}}{perfil.recepcao.elemento_dados}"
        )
        assert dados is not None  # todo envelope da família sai do registro com o elemento de dados
        if len(dados):
            pedido = dados[0]
            if pedido.tag == f"{{{perfil.ns}}}{perfil.evento_raiz}":
                return self._evento(pedido)
            if pedido.tag == f"{{{perfil.ns}}}{perfil.cons_stat}":
                return self._status()
            return self._consulta(pedido)
        documento = etree.fromstring(
            gzip.decompress(base64.b64decode(dados.text or "")), parser_endurecido()
        )
        return self._autorizar(documento)

    def _autorizar(self, documento: etree._Element) -> bytes:
        if self.cenario == "sem_resposta":
            raise TimeoutError("SIMULACAO: autorizador sem resposta")
        perfil, ns = self.perfil, self.perfil.ns
        inf = documento.find(f"{{{ns}}}{perfil.inf}")
        assert inf is not None  # o documento sai do gerador, que sempre escreve o inf*
        chave = inf.attrib["Id"][len(perfil.prefixo_id) :]
        digest = documento.findtext(f".//{{{NS_DSIG}}}DigestValue") or ""
        cstat, motivo = self._cenario()
        prot = "" if cstat == "999" else f"<nProt>{protocolo(chave)}</nProt>"
        r = perfil.radical
        return _envelope(
            f'<ret{r} xmlns="{ns}" versao="{perfil.versao}"><tpAmb>{TP_AMB}</tpAmb><cUF>{chave[:2]}</cUF>'
            f"<verAplic>{VER_APLIC}</verAplic><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>"
            f'<prot{r} versao="{perfil.versao}"><infProt><tpAmb>{TP_AMB}</tpAmb><verAplic>{VER_APLIC}</verAplic>'
            f"<ch{r}>{chave}</ch{r}><dhRecbto>{_agora()}</dhRecbto>{prot}"
            f"<digVal>{digest}</digVal><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>"
            f"</infProt></prot{r}></ret{r}>"
        )

    def _evento(self, evento: etree._Element) -> bytes:
        perfil, ns, r = self.perfil, self.perfil.ns, self.perfil.radical

        def campo(tag: str) -> str:
            return evento.findtext(f".//{{{ns}}}{tag}") or ""

        chave, tipo, sequencia = campo(perfil.ch), campo("tpEvento"), campo("nSeqEvento")
        return _envelope(
            f'<retEvento{r} xmlns="{ns}" versao="{perfil.versao}"><infEvento><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><cOrgao>{chave[:2]}</cOrgao><cStat>135</cStat>"
            f"<xMotivo>SIMULACAO: Evento registrado e vinculado a {perfil.rotulo}</xMotivo>"
            f"<ch{r}>{chave}</ch{r}><tpEvento>{tipo}</tpEvento><xEvento>Cancelamento</xEvento>"
            f"<nSeqEvento>{sequencia}</nSeqEvento><dhRegEvento>{_agora()}</dhRegEvento>"
            f"<nProt>{protocolo(chave + tipo + sequencia)}</nProt></infEvento></retEvento{r}>"
        )

    def _consulta(self, consulta: etree._Element) -> bytes:
        perfil, ns, r = self.perfil, self.perfil.ns, self.perfil.radical
        chave = consulta.findtext(f"{{{ns}}}{perfil.ch}") or ""
        return _envelope(
            f'<retConsSit{r} xmlns="{ns}" versao="{perfil.versao}"><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><cStat>217</cStat>"
            f"<xMotivo>SIMULACAO: Rejeição: {perfil.rotulo} não consta na base de dados da SEFAZ</xMotivo>"
            f"<cUF>{chave[:2]}</cUF></retConsSit{r}>"
        )

    def _status(self) -> bytes:
        perfil, r = self.perfil, self.perfil.radical
        return _envelope(
            f'<retConsStatServ{r} xmlns="{perfil.ns}" versao="{perfil.versao}"><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><cStat>107</cStat>"
            "<xMotivo>SIMULACAO: Serviço em operação</xMotivo><cUF>43</cUF>"
            f"<dhRecbto>{_agora()}</dhRecbto></retConsStatServ{r}>"
        )


__all__ = ["CENARIOS", "SefazSimulada", "protocolo", "url_simulador"]
