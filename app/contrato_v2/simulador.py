"""SEFAZ simulada: o ambiente `simulacao` do contrato v2 (ONB-070).

É um **transporte** (`TransporteSOAP`) que responde em processo, sem rede: o caminho inteiro do serviço
real roda (reserva de número, geração, assinatura, XSD, persistência antes do envio, interpretação do
retorno), e só a autoridade é trocada. Por isso um cliente pode testar contra este modo sem mudar o contrato
que usa em homologação.

Marcas de simulação, para nenhuma prova sintética passar por real:

- a resposta da API diz `autoridade: "simulador"` e `ambiente: "simulacao"`;
- `tpAmb` é sempre `2` (nunca `1`);
- `verAplic` é `SIMULADOR-ONB` e todo `xMotivo` começa com `SIMULACAO:`;
- o `nProt` sintético começa com `9`.

Cenários (`cenario_simulacao` do pedido): `autorizar` (cStat 100), `autorizar_com_alerta` (cStat 120, com dois alertas
no grupo PR13 da NT 2026.002 v1.11, p. 6), `rejeitar` (cStat 999, "erro não catalogado"), `denegar` (cStat 302, uso denegado) e `sem_resposta` (o envio estoura; nada é registrado, e
a consulta posterior responde 217, "não consta").

Inutilização (`inutNFe`) é sempre homologada (cStat 102, protocolo sintético). `cenario` vale só para a
autorização: a rota de inutilização não recebe cenário, e o simulador não finge desfecho que o pedido não pediu.
O status do serviço simulado é de `status_servico.AutorizadorSimulado`, o mesmo para todos os modelos.

O simulador não guarda estado: a consulta de situação sempre responde 217. Isso é coerente com os
cenários, porque o único desfecho que pede reconsulta é `sem_resposta`, em que nada chegou à "autoridade".
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import UTC, datetime

from lxml import etree

from app.core.ambiente import tp_amb
from app.core.fiscal import FUSO_BRASILIA
from app.db.models.enums import AmbienteFiscal

NS = "http://www.portalfiscal.inf.br/nfe"
NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"
VER_APLIC = "SIMULADOR-ONB"
#: O simulador só existe como homologação (prova sintética, nunca produção): o `tpAmb` vem da fonte única.
TP_AMB = tp_amb(AmbienteFiscal.HOMOLOGACAO)
URL_SIMULADOR = "https://simulador.sefaz.invalid/nfe"

CENARIOS = {
    "autorizar": ("100", "SIMULACAO: Autorizado o uso da NF-e"),
    "autorizar_com_alerta": ("120", "SIMULACAO: Autorizado o uso da NF-e, com alerta"),
    "rejeitar": ("999", "SIMULACAO: Rejeição: Erro não catalogado"),
    "denegar": ("302", "SIMULACAO: Uso Denegado: Irregularidade fiscal do destinatário"),
}
#: Os alertas do cenário `autorizar_com_alerta`: a mensagem da regra 5E17-65 (NT 2026.002 v1.11, p. 24) e uma sem `cMsg`,
#: que a nota deixa opcional (PR14, p. 6).
ALERTAS = (
    "<cMsg>172</cMsg><xMsg>SIMULACAO: Alerta: Situação do CNPJ destinatário inabilitado no momento da "
    "autorização</xMsg><xMsg>SIMULACAO: Alerta sem código</xMsg>"
)


def _agora() -> str:
    return datetime.now(UTC).astimezone(FUSO_BRASILIA).isoformat(timespec="seconds")


def _protocolo(semente: str) -> str:
    """15 dígitos determinísticos por semente, prefixo `9` (sintético)."""
    numero = int(hashlib.sha256(semente.encode()).hexdigest(), 16) % 10**14
    return f"9{numero:014d}"


def _envelope(conteudo: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f"{conteudo}</soap:Body></soap:Envelope>"
    ).encode()


class SefazSimulada:
    """Transporte em processo. `cenario` vale para a autorização; o evento é registrado, salvo o `tpEvento` em `recusas`
    (cStat e motivo), que quem chama leu dos eventos já gravados da nota."""

    def __init__(
        self, cenario: str = "autorizar", *, recusas: Mapping[str, tuple[str, str]] | None = None
    ) -> None:
        self.cenario = cenario
        self.recusas = recusas or {}

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        raiz = etree.fromstring(corpo)
        if raiz.find(f".//{{{NS}}}enviNFe") is not None:
            return self._autorizar(raiz)
        if raiz.find(f".//{{{NS}}}envEvento") is not None:
            return self._evento(raiz)
        if raiz.find(f".//{{{NS}}}inutNFe") is not None:
            return self._inutilizar(raiz)
        return self._consulta(raiz)

    def _inutilizar(self, raiz: etree._Element) -> bytes:
        """Inutilização sempre homologada (cStat 102), com protocolo sintético."""
        inf = raiz.find(f".//{{{NS}}}infInut")
        assert inf is not None  # validado no XSD antes do envio
        # Só os campos que o pedido trouxe: campo ausente não vira texto "None" no retorno.
        campos = "".join(
            f"<{tag}>{valor}</{tag}>"
            for tag in ("cUF", "ano", "CNPJ", "mod", "serie", "nNFIni", "nNFFin")
            if (valor := inf.findtext(f"{{{NS}}}{tag}")) is not None
        )
        return _envelope(
            f'<retInutNFe xmlns="{NS}" versao="4.00"><infInut><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><cStat>102</cStat>"
            "<xMotivo>SIMULACAO: Inutilizacao de numero homologado</xMotivo>"
            f"{campos}<dhRecbto>{_agora()}</dhRecbto>"
            f"<nProt>{_protocolo(inf.attrib.get('Id', ''))}</nProt></infInut></retInutNFe>"
        )

    def _autorizar(self, raiz: etree._Element) -> bytes:
        if self.cenario == "sem_resposta":
            raise TimeoutError("SIMULACAO: autorizador sem resposta")
        inf = raiz.find(f".//{{{NS}}}infNFe")
        assert inf is not None  # o envelope sai do gerador, que sempre escreve infNFe
        chave = inf.attrib["Id"][3:]
        digest = raiz.findtext(f".//{{{NS_DSIG}}}DigestValue") or ""
        cstat, motivo = CENARIOS[self.cenario]
        alertas = ALERTAS if cstat == "120" else ""
        protocolo = "" if cstat == "999" else f"<nProt>{_protocolo(chave)}</nProt>"
        momento = _agora()
        return _envelope(
            f'<retEnviNFe xmlns="{NS}" versao="4.00"><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><cStat>104</cStat>"
            f"<xMotivo>SIMULACAO: Lote processado</xMotivo><cUF>{chave[:2]}</cUF>"
            f"<dhRecbto>{momento}</dhRecbto>"
            f'<protNFe versao="4.00"><infProt><tpAmb>{TP_AMB}</tpAmb><verAplic>{VER_APLIC}</verAplic>'
            f"<chNFe>{chave}</chNFe><dhRecbto>{momento}</dhRecbto>{protocolo}"
            f"<digVal>{digest}</digVal><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>"
            f"{alertas}</infProt></protNFe></retEnviNFe>"
        )

    def _evento(self, raiz: etree._Element) -> bytes:
        inf = raiz.find(f".//{{{NS}}}infEvento")
        assert inf is not None  # validado no XSD antes do envio
        chave = inf.findtext(f"{{{NS}}}chNFe") or ""
        tipo = inf.findtext(f"{{{NS}}}tpEvento") or ""
        sequencia = inf.findtext(f"{{{NS}}}nSeqEvento") or "1"
        orgao = inf.findtext(f"{{{NS}}}cOrgao") or chave[:2]
        # O EPEC só é registrado sem NF-e: sempre 136, nunca 135 (MOC 7.0 §5.12.4).
        cstat, texto = (
            ("136", "Evento registrado, mas nao vinculado a NF-e")
            if tipo == "110140"
            else ("135", "Evento registrado e vinculado a NF-e")
        )
        cstat, texto = self.recusas.get(tipo, (cstat, texto))
        protocolo = _protocolo(chave + tipo + sequencia)
        prova = "" if tipo in self.recusas else f"<nProt>{protocolo}</nProt>"
        momento = _agora()
        return _envelope(
            f'<retEnvEvento xmlns="{NS}" versao="1.00"><idLote>1</idLote><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><cOrgao>{orgao}</cOrgao><cStat>128</cStat>"
            "<xMotivo>SIMULACAO: Lote de evento processado</xMotivo>"
            f'<retEvento versao="1.00"><infEvento><tpAmb>{TP_AMB}</tpAmb><verAplic>{VER_APLIC}</verAplic>'
            f"<cOrgao>{orgao}</cOrgao><cStat>{cstat}</cStat>"
            f"<xMotivo>SIMULACAO: {texto}</xMotivo>"
            f"<chNFe>{chave}</chNFe><tpEvento>{tipo}</tpEvento><nSeqEvento>{sequencia}</nSeqEvento>"
            f"<dhRegEvento>{momento}</dhRegEvento>{prova}"
            "</infEvento></retEvento></retEnvEvento>"
        )

    def _consulta(self, raiz: etree._Element) -> bytes:
        chave = raiz.findtext(f".//{{{NS}}}chNFe") or ""
        return _envelope(
            f'<retConsSitNFe xmlns="{NS}" versao="4.00"><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><cStat>217</cStat>"
            "<xMotivo>SIMULACAO: Rejeição: NF-e não consta na base de dados da SEFAZ</xMotivo>"
            f"<cUF>{chave[:2]}</cUF><dhRecbto>{_agora()}</dhRecbto><chNFe>{chave}</chNFe>"
            "</retConsSitNFe>"
        )


__all__ = ["CENARIOS", "URL_SIMULADOR", "SefazSimulada"]
