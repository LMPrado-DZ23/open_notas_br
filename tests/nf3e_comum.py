"""Dados de teste compartilhados da NF3e (modelo 66): um pedido válido e os retornos do autorizador.

Os retornos seguem, campo a campo, a ordem dos XSD oficiais (`retNF3e`, `retConsSitNF3e`, `retEventoNF3e` do
pacote da NT 2026.004 v1.02) e são validados nesses XSD pelos testes que os usam. O emitente é do RS
(autorizador SVRS, com endpoint e QR Code publicados) e tem o CNPJ do certificado de TESTE.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any
from uuid import uuid4

NS = "http://www.portalfiscal.inf.br/nf3e"
CNPJ = "11222333000181"
PROTOCOLO = "1432600000000001"
PROTOCOLO_EVENTO = "1432600000000099"
URL_RECEPCAO = "https://nf3e-homologacao.svrs.invalido/ws/nf3eRecepcaoSinc/nf3eRecepcaoSinc.asmx"
URL_CONSULTA = "https://nf3e-homologacao.svrs.invalido/ws/nf3eConsulta/nf3eConsulta.asmx"
URL_EVENTO = "https://nf3e-homologacao.svrs.invalido/ws/nf3eRecepcaoEvento/nf3eRecepcaoEvento.asmx"
FONTE_ENDPOINT = "https://dfe-portal.svrs.rs.gov.br/NF3E/Servicos"


def _endereco(**extra: Any) -> dict[str, Any]:
    base = {
        "xLgr": "AVENIDA BORGES DE MEDEIROS",
        "nro": "1501",
        "xBairro": "CENTRO",
        "cMun": "4314902",
        "xMun": "PORTO ALEGRE",
        "CEP": "90110150",
        "UF": "RS",
    }
    base.update(extra)
    return base


def _historico() -> dict[str, Any]:
    meses = [f"2025{mes:02d}" for mes in range(11, 13)] + [f"2026{mes:02d}" for mes in range(1, 12)]
    return {
        "xGrandFat": "CONSUMO KWH",
        "gGrandFat": [
            {"CompetFat": comp, "vFat_dec": "150.00", "uMed": "2", "qtdDias": "30"}
            for comp in meses
        ],
    }


PEDIDO: dict[str, Any] = {
    "serie": 1,
    "dhEmi": "2026-12-10T10:00:00-03:00",
    "cMunFG": "4314902",
    "finNF3e": "1",
    "emit": {
        "CNPJ": CNPJ,
        "IE": "0960000001",
        "xNome": "DISTRIBUIDORA DE ENERGIA TESTE",
        "enderEmit": _endereco(),
    },
    "dest": {
        "xNome": "CONSUMIDOR TESTE",
        "CPF": "12345678909",
        "indIEDest": "9",
        "enderDest": _endereco(nro="20"),
    },
    "acessante": {
        "idAcesso": "UC123456",
        "tpAcesso": "1",
        "tpClasse": "01",
        "tpFase": "1",
        "tpGrpTensao": "12",
        "tpModTar": "01",
        "latGPS": "-30.034647",
        "longGPS": "-51.217658",
    },
    "gMed": [
        {"nMed": "01", "idMedidor": "MED0001", "dMedAnt": "2026-11-09", "dMedAtu": "2026-12-09"}
    ],
    "itens": [
        {
            "indOrigemQtd": "1",
            "cProd": "CONSUMO",
            "xProd": "CONSUMO DE ENERGIA ELETRICA",
            "cClass": "0100101",
            "CFOP": "5258",
            "uMed": "2",
            "qFaturada_dec": "150",
            "vItem_dec": "0.8",
            "vProd_cents": 12000,
            "ICMS": {"CST": "00", "vBC_cents": 12000, "pICMS_ppm": 170000, "vICMS_cents": 2040},
            "PIS": {"CST": "01", "vBC_cents": 12000, "pPIS_ppm": 16500, "vPIS_cents": 198},
            "COFINS": {"CST": "01", "vBC_cents": 12000, "pCOFINS_ppm": 76000, "vCOFINS_cents": 912},
            "IBSCBS": {
                "CST": "000",
                "cClassTrib": "000001",
                "gIBSCBS": {
                    "vBC_cents": 12000,
                    "pIBSUF_ppm": 1000,
                    "vIBSUF_cents": 12,
                    "pIBSMun_ppm": 0,
                    "vIBSMun_cents": 0,
                    "pCBS_ppm": 9000,
                    "vCBS_cents": 108,
                },
            },
        }
    ],
    "vNF_cents": 12000,
    "gFat": {
        "CompetFat": "202612",
        "dVencFat": "2026-12-28",
        "dProxLeitura": "2027-01-09",
        "nFat": "123456",
        "codBarras": "83600000001200000000000000000000000000000000",
        "codDebAuto": "998877",
    },
    "gHistFat": [_historico()],
    "infAdic": {"infCpl": ["CONTA DE TESTE"]},
}


def pedido(**extra: Any) -> dict[str, Any]:
    base = deepcopy(PEDIDO)
    base.update(extra)
    return base


def com_chave(cabecalho: dict[str, str]) -> dict[str, str]:
    """Cabeçalho de emissão do v1 com uma `Idempotency-Key` nova: cada chamada é outro pedido."""
    return {**cabecalho, "Idempotency-Key": uuid4().hex}


def item(**extra: Any) -> dict[str, Any]:
    base = deepcopy(PEDIDO["itens"][0])
    base.update(extra)
    return base


def envelope(retorno: str, *, resultado: str = "nf3eResultMsg", servico: str) -> bytes:
    """SOAP 1.2 com o elemento de resultado do serviço, como o transporte devolve."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f'<{resultado} xmlns="http://www.portalfiscal.inf.br/nf3e/wsdl/{servico}">{retorno}</{resultado}>'
        "</soap:Body></soap:Envelope>"
    ).encode()


def prot_nf3e(
    chave: str,
    *,
    cstat: str = "100",
    motivo: str = "Autorizado o uso da NF3e",
    protocolo: str | None = PROTOCOLO,
    tp_amb: str = "2",
) -> str:
    nprot = f"<nProt>{protocolo}</nProt>" if protocolo else ""
    return (
        f'<protNF3e versao="1.00"><infProt><tpAmb>{tp_amb}</tpAmb><verAplic>SVRS-TESTE</verAplic>'
        f"<chNF3e>{chave}</chNF3e><dhRecbto>2026-12-10T10:00:05-03:00</dhRecbto>{nprot}"
        f"<digVal>YWJjZGVmZ2hpamtsbW5vcHFyc3Q=</digVal><cStat>{cstat}</cStat>"
        f"<xMotivo>{motivo}</xMotivo></infProt></protNF3e>"
    )


def ret_nf3e(
    chave: str,
    cstat: str = "100",
    *,
    motivo: str = "Autorizado o uso da NF3e",
    com_protocolo: bool = True,
    protocolo: str | None = PROTOCOLO,
    soap: bool = True,
) -> bytes:
    """`retNF3e` (tpAmb, cUF, verAplic, cStat, xMotivo, protNF3e)."""
    prot = (
        prot_nf3e(chave, cstat=cstat, motivo=motivo, protocolo=protocolo) if com_protocolo else ""
    )
    retorno = (
        f'<retNF3e xmlns="{NS}" versao="1.00"><tpAmb>2</tpAmb><cUF>43</cUF>'
        f"<verAplic>SVRS-TESTE</verAplic><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>"
        f"{prot}</retNF3e>"
    )
    return envelope(retorno, servico="NF3eRecepcaoSinc") if soap else retorno.encode()


def ret_cons_sit(
    chave: str,
    cstat: str = "100",
    *,
    motivo: str = "Autorizado o uso da NF3e",
    com_protocolo: bool = True,
    eventos: str = "",
    soap: bool = True,
) -> bytes:
    """`retConsSitNF3e` (tpAmb, verAplic, cStat, xMotivo, cUF, protNF3e, procEventoNF3e*)."""
    prot = prot_nf3e(chave) if com_protocolo else ""
    retorno = (
        f'<retConsSitNF3e xmlns="{NS}" versao="1.00"><tpAmb>2</tpAmb><verAplic>SVRS-TESTE</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo><cUF>43</cUF>{prot}{eventos}"
        "</retConsSitNF3e>"
    )
    return envelope(retorno, servico="NF3eConsulta") if soap else retorno.encode()


def ret_evento(
    chave: str,
    cstat: str = "135",
    *,
    motivo: str = "Evento registrado e vinculado a NF3e",
    protocolo: str | None = PROTOCOLO_EVENTO,
    soap: bool = True,
    tipo: str = "110111",
    sequencia: int = 1,
) -> bytes:
    """`retEventoNF3e` (infEvento: tpAmb, verAplic, cOrgao, cStat, xMotivo, chNF3e, tpEvento, ...)."""
    vinculo = ""
    if protocolo:
        vinculo = (
            f"<chNF3e>{chave}</chNF3e><tpEvento>{tipo}</tpEvento><xEvento>Evento da NF3e</xEvento>"
            f"<nSeqEvento>{sequencia}</nSeqEvento><dhRegEvento>2026-12-10T11:00:00-03:00</dhRegEvento>"
            f"<nProt>{protocolo}</nProt>"
        )
    retorno = (
        f'<retEventoNF3e xmlns="{NS}" versao="1.00"><infEvento><tpAmb>2</tpAmb>'
        f"<verAplic>SVRS-TESTE</verAplic><cOrgao>43</cOrgao><cStat>{cstat}</cStat>"
        f"<xMotivo>{motivo}</xMotivo>{vinculo}</infEvento></retEventoNF3e>"
    )
    return envelope(retorno, servico="NF3eRecepcaoEvento") if soap else retorno.encode()


def endpoints(*, uf: str = "RS", ambiente: str = "2") -> list[Any]:
    """Linhas de `webservices_sefaz` do modelo 66: recepção, consulta e evento (URLs inválidas de propósito)."""
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    return [
        WebserviceSefaz(
            modelo="66",
            uf=uf,
            ambiente=ambiente,
            servico=servico,
            url=url,
            versao_layout="1.00",
            versao_soap="1.2",
            fonte_url=FONTE_ENDPOINT,
            autorizador="SVRS",
        )
        for servico, url in (
            (ServicoSefaz.NF3E_RECEPCAO_SINC, URL_RECEPCAO),
            (ServicoSefaz.NF3E_CONSULTA, URL_CONSULTA),
            (ServicoSefaz.NF3E_RECEPCAO_EVENTO, URL_EVENTO),
        )
    ]


def chave_enviada(corpo: bytes) -> str:
    """Chave da NF3e dentro do envelope compactado da recepção."""
    import base64
    import gzip

    from lxml import etree

    envelope = etree.fromstring(corpo)
    dados = next(e for e in envelope.iter() if etree.QName(e).localname == "nf3eDadosMsg")
    nf3e = etree.fromstring(gzip.decompress(base64.b64decode(dados.text or "")))
    return (nf3e.find(f"{{{NS}}}infNF3e").get("Id") or "")[4:]


class AutorizadorFalso:
    """Transporte dublê: responde por serviço (recepção, consulta, evento), sem rede.

    Cada resposta é `bytes`, uma exceção (levantada) ou uma função da chave enviada que devolve `bytes` (ou uma
    corrotina que os devolve, para simular outra requisição durante a espera da rede).
    """

    def __init__(self, **respostas: Any) -> None:
        self.respostas = respostas
        self.chamadas: list[tuple[str, bytes]] = []

    def _servico(self, corpo: bytes) -> str:
        if b"NF3eRecepcaoSinc" in corpo:
            return "recepcao"
        if b"NF3eRecepcaoEvento" in corpo:
            return "evento"
        return "consulta"

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        servico = self._servico(corpo)
        self.chamadas.append((servico, corpo))
        resposta = self.respostas[servico]
        if isinstance(resposta, Exception):
            raise resposta
        if callable(resposta):
            import inspect

            from lxml import etree

            if servico == "recepcao":
                chave = chave_enviada(corpo)
            else:
                raiz = etree.fromstring(corpo)
                chave = next(e.text for e in raiz.iter() if etree.QName(e).localname == "chNF3e")
            saida = resposta(chave)
            # Resposta assíncrona: o dublê "espera a rede" enquanto outra requisição age no meio.
            return await saida if inspect.isawaitable(saida) else saida
        return resposta

    def servicos(self) -> list[str]:
        return [servico for servico, _ in self.chamadas]
