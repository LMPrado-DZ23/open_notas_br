"""Avisos da resposta de emissão: o que não impede o documento e quem integra precisa saber.

- `TOTAL_COM_CBS_IBS_DE_TESTE`: o total da NF-e, da NFC-e e da NFS-e nacional que soma IBS e CBS de 01/01/2027 até a
  incidência. A norma manda somar e nada disso é cobrado: quem integra precisa saber que o total não é o valor a cobrar;
- `CBS_ZERO_SEM_REGRA`: a CBS zero de 2027 em diante na NFAg e na NFGás, que o autorizador pode rejeitar;
- `SIMPLES_SEM_GTRIBSN`: o item do Simples sem o grupo `IBSCBS` na NFCom e no BP-e, idem;
- `SIMPLES_REGRA_ADIADA`: em produção, até a incidência, o grupo do Simples que quebra uma regra da NT 2026.005 v1.02 que
  ainda não vale e passa a rejeitar o documento em 01/03/2027.

O `vTotDFe` dos outros documentos não tem aviso do total: desde a NT 2027.001 v1.00 (p. 3 e regra 365) ele só soma IBS e CBS a partir da incidência.

E `TRIBUTOS_APROXIMADOS_NAO_INFORMADOS`: a NFS-e nacional de ME/EPP ou de não optante cuja DPS saiu com 0,00 por esfera
porque o pedido não trouxe os tributos aproximados (Lei 12.741/2012). Este olha também o pedido gravado, porque um 0,00
informado pelo cliente não é falta de dado.

O aviso sai do XML gravado, então a emissão, a consulta e a repetição da mesma chave respondem igual.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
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

CODIGO_TOTAL = "TOTAL_COM_CBS_IBS_DE_TESTE"
CODIGO_CBS_ZERO = "CBS_ZERO_SEM_REGRA"
CODIGO_SEM_GTRIBSN = "SIMPLES_SEM_GTRIBSN"
CODIGO_REGRA_ADIADA = "SIMPLES_REGRA_ADIADA"
CODIGO_SEM_TRIBUTOS = "TRIBUTOS_APROXIMADOS_NAO_INFORMADOS"
#: `totTrib/pTotTrib` da DPS com as três esferas em zero.
_RE_TRIBUTOS_ZERADOS = re.compile(
    r"<pTotTrib>\s*"
    + r"\s*".join(rf"<pTotTrib{ente}>0(?:\.0+)?</pTotTrib{ente}>" for ente in ("Fed", "Est", "Mun"))
)
#: Cabeçalho com o código, nas rotas que devolvem só o XML (o corpo é o documento assinado).
CABECALHO = "X-Aviso"
#: O cabeçalho no OpenAPI das rotas que o emitem (`responses[200]["headers"]`).
CABECALHO_OPENAPI: Final[dict[str, Any]] = {
    CABECALHO: {
        "description": (
            "só quando há aviso: os códigos do campo `avisos` das respostas em JSON, separados por vírgula. "
            "`CBS_ZERO_SEM_REGRA` (NFAg e NFGás, de 2027 em diante) e `SIMPLES_SEM_GTRIBSN` (NFCom e BP-e): o autorizador pode "
            "rejeitar o documento. `SIMPLES_REGRA_ADIADA` (NFCom, BP-e, CT-e e CT-e OS, em produção até 28/02/2027): o grupo do "
            "Simples quebra uma regra que passa a rejeitar em 01/03/2027"
        ),
        "schema": {"type": "string", "example": CODIGO_REGRA_ADIADA},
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
    a_cobrar: str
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
        achado = re.search(rf"<{self.a_cobrar}>([^<]+)<", xml)
        valor = f", R$ {achado[1].replace('.', ',')}" if achado else ""
        texto = f"o valor a cobrar, sem eles, é o {self.a_cobrar}{valor}"
        return texto + (_PAGAMENTO_DA_NFCE if "<mod>65</mod>" in xml else "")


_TOTAIS = (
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
#: NFAg (75) e NFGás (76): o leiaute não traz o CRT do emitente.
_RE_SEM_CRT = re.compile(r"<mod>7[56]</mod>")
#: NFCom (62) e BP-e (63) de emitente do Simples Nacional.
_RE_CRT_SIMPLES = re.compile(r"<mod>6[23]</mod>.*<CRT>[12]</CRT>", re.DOTALL)
#: Modelos com a NT 2026.005 do Simples no motor: CT-e e CT-e Simplificado (57), NFCom (62), BP-e (63) e CT-e OS (67).
_RE_COM_NT_DO_SIMPLES = re.compile(r"<mod>(?:57|62|63|67)</mod>")
_GRUPOS_SN = ("gIBSCBS", "gTribSN", "gIBSSN", "gCBSSN")


class AvisoOut(BaseModel):
    codigo: str = Field(description="identificador estável do aviso")
    mensagem: str
    fonte: str = Field(description="ato oficial que sustenta o aviso")


class ComAvisos(BaseModel):
    """Campo comum às respostas de documento e de evento."""

    avisos: list[AvisoOut] = Field(
        default_factory=list,
        description=(
            "não impedem a emissão. `TOTAL_COM_CBS_IBS_DE_TESTE`: NF-e, NFC-e ou NFS-e nacional emitida de 01/01 a 28/02/2027 "
            "(na NFS-e, com essa competência) em que o total (vNFTot ou vTotNF) soma IBS ou CBS, que ainda não são cobrados. "
            "`CBS_ZERO_SEM_REGRA`: NFAg ou NFGás de 2027 em diante com CBS zero em "
            "cClassTrib de alíquota padrão, que o autorizador pode rejeitar (326). `SIMPLES_SEM_GTRIBSN`: NFCom ou BP-e do "
            "Simples sem regime regular com item sem o grupo IBSCBS, e portanto sem o gTribSN. `SIMPLES_REGRA_ADIADA`: NFCom, "
            "BP-e, CT-e ou CT-e OS em produção, até 28/02/2027, com o grupo do Simples fora de uma regra que passa a rejeitar o "
            "documento em 01/03/2027. `TRIBUTOS_APROXIMADOS_NAO_INFORMADOS`: NFS-e nacional de ME/EPP ou de não optante que saiu "
            "com os tributos aproximados em 0,00 porque o pedido não os informou. `ALERTA_SEFAZ_<cMsg>` (ou `ALERTA_SEFAZ`, sem código): alerta que a SEFAZ mandou com a "
            "autorização (cStat 120) ou com a rejeição da NF-e ou da NFC-e, com o texto dela em `mensagem`. "
            "`OUTRA_NOTA_SEM_RESPOSTA`: NF-e ou NFC-e que saiu no fim do prazo da contingência sem a resposta sobre outra "
            "tentativa da mesma venda, que pode estar autorizada e precisar ser cancelada"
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


def _total_de_teste(xml: str) -> list[AvisoOut]:
    """O aviso, quando o total soma IBS ou CBS maior que zero e o fato é da transição (data de Brasília)."""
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
            codigo=CODIGO_TOTAL,
            mensagem=(
                f"o {total.tag} soma o IBS e a CBS porque a nota técnica vigente manda, mas esse destaque é de teste: não "
                f"há cobrança de CBS e IBS até {vespera:%d/%m/%Y}, e {total.valor_a_cobrar(xml)}{ressalva}"
            ),
            fonte=f"{incidencia.DOCUMENTO}, itens 1 e 3.2 (sem cobrança até lá){norma}",
        )
    ]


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
            fonte="NT 2026.004 v1.02, §3 (rejeição 326); analogia com a NT NFCom 2026.005 v1.02, §6",
        )
    ]


def _simples_sem_gtribsn(xml: str, dia: date) -> list[AvisoOut]:
    """NFCom e BP-e do Simples sem regime regular com item sem o grupo `IBSCBS`: nenhuma regra o recusa, mas falta o
    `gTribSN` que a NT 2026.005 pede."""
    if _RE_CRT_SIMPLES.search(xml) is None or "<tpRegimeIBSCBS>" in xml:
        return []
    raiz = etree.fromstring(xml.encode(), PARSER_SEGURO)
    ambiente = ambiente_fiscal(raiz.findtext(".//{*}tpAmb"))
    if not simples.vigente("1101", dia, homologacao=ambiente is AmbienteFiscal.HOMOLOGACAO):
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
            fonte="NT 2026.005 v1.02 (Simples Nacional), §2.2 e §6",
        )
    ]


def _regra_adiada(xml: str, dia: date) -> list[AvisoOut]:
    """O grupo do Simples quebra regra que a v1.02 só liga em produção na data da incidência."""
    if incidencia.ha_incidencia(dia) or _RE_COM_NT_DO_SIMPLES.search(xml) is None:
        return []
    raiz = etree.fromstring(xml.encode(), PARSER_SEGURO)
    if ambiente_fiscal(raiz.findtext(".//{*}tpAmb")) is AmbienteFiscal.HOMOLOGACAO:
        return []
    crt, regime = raiz.findtext(".//{*}emit/{*}CRT"), raiz.findtext(".//{*}tpRegimeIBSCBS")
    rejeicoes = sorted(
        {
            rejeicao
            for grupo in raiz.iter("{*}IBSCBS")
            for _tag, rejeicao in simples.violacoes(
                crt or "",
                regime,
                [tag for tag in _GRUPOS_SN if grupo.find(f".//{{*}}{tag}") is not None],
            )
            if rejeicao in simples.ADIADAS
        }
    )
    if not rejeicoes:
        return []
    return [
        AvisoOut(
            codigo=CODIGO_REGRA_ADIADA,
            mensagem=(
                f"o grupo do Simples Nacional não segue a nota técnica: {'; '.join(map(simples.texto, rejeicoes))}. A regra já "
                f"vale em homologação e, em produção, a partir de {incidencia.inicio_por_extenso()}: até lá o documento é "
                "montado como veio; depois será recusado"
            ),
            fonte="NT 2026.005 v1.02 (Simples Nacional), histórico (p. 3) e §6 (pp. 6 a 8)",
        )
    ]


def avisos_do_xml(xml: str | None) -> list[AvisoOut]:
    """Os avisos do documento ou do evento, na data de Brasília."""
    if xml is None:
        return []
    avisos = _total_de_teste(xml)
    if (dia := _momento(xml)) is None:
        return avisos
    return [
        *avisos,
        *_cbs_zero_sem_regra(xml, dia),
        *_simples_sem_gtribsn(xml, dia),
        *_regra_adiada(xml, dia),
    ]


def aviso_sem_tributos(xml: str | None, pedido: Mapping[str, Any] | None) -> list[AvisoOut]:
    """O aviso da DPS que saiu com 0,00 por falta do dado; `pedido` é o `payload` da fatura.

    Não há como omitir: `totTrib` é obrigatório e é uma escolha sem ramo vazio no XSD (1.01 e 1.02), e o Anexo I v1.02
    veda o `indTotTrib` à ME/EPP (E0712) e ao não optante (E0713).
    """
    if xml is None or _RE_TRIBUTOS_ZERADOS.search(xml) is None:
        return []
    documento = ((pedido or {}).get("dps") or {}).get("documento") or {}
    informado = ((documento.get("valores") or {}).get("trib") or {}).get("totTrib") or {}
    if informado.get("pTotTrib"):
        return []
    return [
        AvisoOut(
            codigo=CODIGO_SEM_TRIBUTOS,
            mensagem=(
                "a NFS-e saiu com os tributos aproximados em 0,00 (federal, estadual e municipal) porque o pedido não os "
                "informou e o leiaute não permite omitir: a nota diz ao consumidor que a carga é zero. Informe, no /v2, "
                "documento.valores.trib.totTrib (vTotTrib, pTotTrib ou, na ME/EPP, pTotTribSN_ppm); no /v1, a ME/EPP grava "
                "p_tot_trib_sn na configuração fiscal"
            ),
            fonte=(
                "Lei 12.741/2012, art. 1º; XSD da DPS, totTrib obrigatório; Anexo I v1.02 da NFS-e, E0712 e E0713"
            ),
        )
    ]


def cabecalho_do_xml(xml: str | None) -> dict[str, str]:
    """`X-Aviso` com os códigos, para a resposta que é o próprio XML; vazio sem aviso."""
    avisos = avisos_do_xml(xml)
    return {CABECALHO: ",".join(aviso.codigo for aviso in avisos)} if avisos else {}


__all__ = [
    "CABECALHO",
    "CABECALHO_OPENAPI",
    "CODIGO_CBS_ZERO",
    "CODIGO_REGRA_ADIADA",
    "CODIGO_SEM_GTRIBSN",
    "CODIGO_SEM_TRIBUTOS",
    "CODIGO_TOTAL",
    "AvisoOut",
    "ComAvisos",
    "aviso_sem_tributos",
    "avisos_do_xml",
    "cabecalho_do_xml",
    "ressalva_do_vnftot",
]
