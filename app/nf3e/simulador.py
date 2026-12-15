"""Autorizador de NF3e simulado: o ambiente `simulacao` do contrato v2 (ONB-070) para o modelo 66.

Mesmo desenho do simulador da NF-e (`app.contrato_v2.simulador`): é um **transporte**, sem rede; o caminho
real inteiro roda (numeração, geração, assinatura, XSD, compactação, envelope, gravação antes do envio,
leitura do retorno no XSD) e só a autoridade é trocada. As respostas seguem os XSD oficiais (`retNF3e`,
`retConsSitNF3e`, `retEventoNF3e`) e levam as marcas de simulação: `tpAmb` 2, `verAplic` `SIMULADOR-ONB`,
`xMotivo` começando com `SIMULACAO:` e `nProt` sintético de 16 posições começando com `9`.

Cenários (`cenario_simulacao`): `autorizar` (100), `rejeitar` (cStat 999, sem protocolo) e `sem_resposta` (o
envio estoura; nada é registrado e a consulta responde 217). O cancelamento é sempre registrado (135).

**Não reconsulta o que respondeu.** É uma instância por requisição, sem memória: a consulta responde sempre 217,
e isso só é verdade para `sem_resposta`, onde nada foi registrado. Por isso o simulador não serve para
reconsultar o que ele mesmo autorizou ou cancelou, e nada o usa assim: as rotas `/v2/nf3e` só reconsultam
`processando`/`situacao_incerta` (que na simulação só nascem de `sem_resposta`, salvo queda do processo entre a
resposta e o commit) e evento incerto (que a simulação não produz: o 135 sai sempre), e nenhum teste reconsulta
pelo simulador documento autorizado ou cancelado.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
from datetime import UTC, datetime

from lxml import etree

from app.core.ambiente import tp_amb
from app.core.fiscal import FUSO_BRASILIA
from app.core.servicos_soap import NF3E_RECEPCAO_SINC
from app.core.xml_seguro import parser_endurecido
from app.db.models.enums import AmbienteFiscal
from app.nf3e import NS

VER_APLIC = "SIMULADOR-ONB"
#: Só existe como homologação (prova sintética, nunca produção): o `tpAmb` vem da fonte única.
TP_AMB = tp_amb(AmbienteFiscal.HOMOLOGACAO)
URL_SIMULADOR = "https://simulador.sefaz.invalid/nf3e"
NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"

#: `xEvento` do retorno por tipo (descrições do MOC, §6.1, e da NT 2026.001 v1.01, §3 e §4, sem acento).
DESCRICOES_EVENTO = {
    "110111": "Cancelamento",
    "110300": "Vinculacao do Pagamento",
    "110301": "Cancelamento da vinculacao do pagamento",
}

CENARIOS = {
    "autorizar": ("100", "SIMULACAO: Autorizado o uso da NF3e"),
    "rejeitar": ("999", "SIMULACAO: Rejeicao: Erro nao catalogado"),
}


def _agora() -> str:
    return datetime.now(UTC).astimezone(FUSO_BRASILIA).isoformat(timespec="seconds")


def _protocolo(semente: str) -> str:
    """16 posições determinísticas por semente, prefixo `9` (sintético)."""
    numero = int(hashlib.sha256(semente.encode()).hexdigest(), 16) % 10**15
    return f"9{numero:015d}"


def _envelope(conteudo: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f"{conteudo}</soap:Body></soap:Envelope>"
    ).encode()


class AutorizadorSimulado:
    def __init__(self, cenario: str = "autorizar") -> None:
        self.cenario = cenario

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        raiz = etree.fromstring(corpo, parser_endurecido())
        recepcao = NF3E_RECEPCAO_SINC
        dados = raiz.find(f".//{{{recepcao.ns_servico}}}{recepcao.elemento_dados}")
        if dados is not None:
            return self._autorizar(
                etree.fromstring(
                    gzip.decompress(base64.b64decode(dados.text or "")), parser_endurecido()
                )
            )
        evento = raiz.find(f".//{{{NS}}}eventoNF3e")
        if evento is not None:
            return self._evento(evento)
        return self._consulta(raiz)

    def _autorizar(self, nf3e: etree._Element) -> bytes:
        if self.cenario == "sem_resposta":
            raise TimeoutError("SIMULACAO: autorizador sem resposta")
        chave = (nf3e.find(f"{{{NS}}}infNF3e").get("Id") or "")[4:]
        digest = nf3e.findtext(f".//{{{NS_DSIG}}}DigestValue") or ""
        cstat, motivo = CENARIOS[self.cenario]
        protocolo = "" if cstat == "999" else f"<nProt>{_protocolo(chave)}</nProt>"
        return _envelope(
            f'<retNF3e xmlns="{NS}" versao="1.00"><tpAmb>{TP_AMB}</tpAmb><cUF>{chave[:2]}</cUF>'
            f"<verAplic>{VER_APLIC}</verAplic><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>"
            f'<protNF3e versao="1.00"><infProt><tpAmb>{TP_AMB}</tpAmb><verAplic>{VER_APLIC}</verAplic>'
            f"<chNF3e>{chave}</chNF3e><dhRecbto>{_agora()}</dhRecbto>{protocolo}"
            f"<digVal>{digest}</digVal><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>"
            "</infProt></protNF3e></retNF3e>"
        )

    def _evento(self, evento: etree._Element) -> bytes:
        inf = evento.find(f"{{{NS}}}infEvento")
        assert inf is not None  # validado no XSD antes do envio
        chave = inf.findtext(f"{{{NS}}}chNF3e") or ""
        tipo = inf.findtext(f"{{{NS}}}tpEvento") or ""
        sequencia = inf.findtext(f"{{{NS}}}nSeqEvento") or ""
        return _envelope(
            f'<retEventoNF3e xmlns="{NS}" versao="1.00"><infEvento><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><cOrgao>{chave[:2]}</cOrgao><cStat>135</cStat>"
            "<xMotivo>SIMULACAO: Evento registrado e vinculado a NF3e</xMotivo>"
            f"<chNF3e>{chave}</chNF3e><tpEvento>{tipo}</tpEvento><xEvento>{DESCRICOES_EVENTO[tipo]}</xEvento>"
            f"<nSeqEvento>{sequencia}</nSeqEvento><dhRegEvento>{_agora()}</dhRegEvento>"
            f"<nProt>{_protocolo(chave + tipo + sequencia)}</nProt></infEvento></retEventoNF3e>"
        )

    def _consulta(self, raiz: etree._Element) -> bytes:
        chave = raiz.findtext(f".//{{{NS}}}chNF3e") or ""
        return _envelope(
            f'<retConsSitNF3e xmlns="{NS}" versao="1.00"><tpAmb>{TP_AMB}</tpAmb>'
            f"<verAplic>{VER_APLIC}</verAplic><cStat>217</cStat>"
            "<xMotivo>SIMULACAO: Rejeicao: NF3e nao consta na base de dados da SEFAZ</xMotivo>"
            f"<cUF>{chave[:2]}</cUF></retConsSitNF3e>"
        )


__all__ = ["CENARIOS", "URL_SIMULADOR", "AutorizadorSimulado"]
