"""Pedido mínimo de NFCom (modelo 62) usado pelos testes: um item tributado, emitente no RS (autorizador SVRS).

Valores conferíveis à mão: R$ 100,00 de serviço, ICMS 18 % (R$ 18,00), PIS 0,65 % (R$ 0,65) e COFINS 3 % (R$ 3,00).
O CNPJ do emitente é o do certificado de teste (`tests.test_fase2_certificado.CNPJ`).
"""

from __future__ import annotations

import copy
from typing import Any

from tests.test_fase2_certificado import CNPJ

NS = "http://www.portalfiscal.inf.br/nfcom"
#: Porto Alegre (RS): a página oficial liga o RS à SVRS.
MUNICIPIO_RS = "4314902"


def emitente(**extra: Any) -> dict[str, Any]:
    base = {
        "CNPJ": CNPJ,
        "IE": "0960012345",
        "CRT": "3",
        "xNome": "TELECOM TESTE LTDA",
        "enderEmit": {
            "xLgr": "AVENIDA BORGES DE MEDEIROS",
            "nro": "1000",
            "xBairro": "CENTRO",
            "cMun": MUNICIPIO_RS,
            "CEP": "90020025",
            "UF": "RS",
        },
    }
    base.update(extra)
    return base


def item(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "prod": {
            "cProd": "PLANO-100",
            "xProd": "ASSINATURA BANDA LARGA 100 MEGA",
            "cClass": "0100101",
            "CFOP": "5307",
            "uMed": "4",
            "qFaturada_dec": "1",
            "vItem_cents": 10000,
            "vProd_cents": 10000,
        },
        "imposto": {
            "ICMS00": {"CST": "00", "vBC_cents": 10000, "pICMS_ppm": 180000, "vICMS_cents": 1800},
            "PIS": {"CST": "01", "vBC_cents": 10000, "pPIS_ppm": 6500, "vPIS_cents": 65},
            "COFINS": {"CST": "01", "vBC_cents": 10000, "pCOFINS_ppm": 30000, "vCOFINS_cents": 300},
        },
    }
    base.update(extra)
    return base


def documento(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "ide": {"mod": "62", "cMunFG": MUNICIPIO_RS, "finNFCom": "0", "tpFat": "0"},
        "dest": {
            "xNome": "ASSINANTE DE TESTE",
            "CPF": "12345678909",
            "indIEDest": "9",
            "enderDest": {
                "xLgr": "RUA DOS ANDRADAS",
                "nro": "50",
                "xBairro": "CENTRO",
                "cMun": MUNICIPIO_RS,
                "CEP": "90020000",
                "UF": "RS",
            },
        },
        "assinante": {
            "iCodAssinante": "ASS-0001",
            "tpAssinante": "3",
            "tpServUtil": "1",
            "nContrato": "CT-2025-1",
            "dContratoIni": "2025-01-01",
        },
        "det": [item()],
        "total": {
            "vProd_cents": 10000,
            "ICMSTot": {"vBC_cents": 10000, "vICMS_cents": 1800},
            "vCOFINS_cents": 300,
            "vPIS_cents": 65,
            "vNF_cents": 10000,
        },
        "gFat": {
            "CompetFat": "202612",
            "dVencFat": "2026-12-28",
            "codBarras": "83620000001100000000000000000000000000000000",
        },
    }
    base.update(extra)
    return copy.deepcopy(base)


PROTOCOLO = "3432600000000123"
PROTOCOLO_EVENTO = "3432600000000456"
DH_RECEBIMENTO = "2026-12-13T10:00:05-03:00"
URL_RECEPCAO = "https://nfcom-homologacao.svrs.rs.gov.br/WS/NFComRecepcao/NFComRecepcao.asmx"
URL_CONSULTA = "https://nfcom-homologacao.svrs.rs.gov.br/WS/NFComConsulta/NFComConsulta.asmx"
URL_STATUS = (
    "https://nfcom-homologacao.svrs.rs.gov.br/WS/NFComStatusServico/NFComStatusServico.asmx"
)
URL_EVENTO = (
    "https://nfcom-homologacao.svrs.rs.gov.br/WS/NFComRecepcaoEvento/NFComRecepcaoEvento.asmx"
)


def envelope(conteudo: str, servico: str = "NFComRecepcao") -> bytes:
    """Resposta SOAP 1.2 do autorizador, com o retorno fiscal dentro de `NFComResultMsg` (MOC §3.2.2)."""
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f'<NFComResultMsg xmlns="http://www.portalfiscal.inf.br/NFCom/wsdl/{servico}">'
        f"{conteudo}</NFComResultMsg></soap:Body></soap:Envelope>"
    ).encode()


def _nfcom_do_envio(corpo: bytes):
    """A NFCom que saiu no envelope de recepção (GZip + Base64 em `NFComDadosMsg`)."""
    import base64
    import gzip

    from lxml import etree

    dados = etree.fromstring(corpo).find(".//{*}NFComDadosMsg")
    assert dados is not None and dados.text
    return etree.fromstring(gzip.decompress(base64.b64decode(dados.text)))


def chave_do_envio(corpo: bytes) -> str:
    inf = _nfcom_do_envio(corpo).find(f"{{{NS}}}infNFCom")
    assert inf is not None
    return inf.attrib["Id"][5:]


def prot_nfcom(
    chave: str, *, cstat: str = "100", protocolo: str | None = PROTOCOLO, tp_amb: str = "2"
) -> str:
    nprot = f"<nProt>{protocolo}</nProt>" if protocolo else ""
    return (
        f'<protNFCom versao="1.00"><infProt><tpAmb>{tp_amb}</tpAmb><verAplic>SVRS</verAplic>'
        f"<chNFCom>{chave}</chNFCom><dhRecbto>{DH_RECEBIMENTO}</dhRecbto>{nprot}"
        f"<digVal>YWJjZA==</digVal><cStat>{cstat}</cStat><xMotivo>Autorizado o uso da NFCom</xMotivo>"
        "</infProt></protNFCom>"
    )


def ret_nfcom(chave: str, *, cstat: str = "100", com_protocolo: bool = True, **prot: Any) -> bytes:
    """`retNFCom` (MOC §4.2.2) com ou sem `protNFCom`."""
    grupo = prot_nfcom(chave, cstat=cstat, **prot) if com_protocolo else ""
    return envelope(
        f'<retNFCom xmlns="{NS}" versao="1.00"><tpAmb>2</tpAmb><cUF>43</cUF><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Motivo {cstat}</xMotivo>{grupo}</retNFCom>"
    )


def ret_cons_sit(
    chave: str,
    *,
    cstat: str = "100",
    com_protocolo: bool = True,
    eventos: str = "",
    tp_amb_protocolo: str = "2",
) -> bytes:
    """`retConsSitNFCom` (MOC §4.3.2) com o protocolo e os `procEventoNFCom` dados."""
    grupo = prot_nfcom(chave, tp_amb=tp_amb_protocolo) if com_protocolo else ""
    return envelope(
        f'<retConsSitNFCom xmlns="{NS}" versao="1.00"><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Situacao {cstat}</xMotivo><cUF>43</cUF>{grupo}{eventos}"
        "</retConsSitNFCom>",
        "NFComConsulta",
    )


def ret_cons_stat_serv(*, cstat: str = "107", tp_amb: str = "2", extras: str = "") -> bytes:
    """`retConsStatServNFCom` (MOC §4.4.2)."""
    return envelope(
        f'<retConsStatServNFCom xmlns="{NS}" versao="1.00"><tpAmb>{tp_amb}</tpAmb><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Status {cstat}</xMotivo><cUF>43</cUF>"
        f"<dhRecbto>{DH_RECEBIMENTO}</dhRecbto>{extras}</retConsStatServNFCom>",
        "NFComStatusServico",
    )


def ret_evento(
    chave: str,
    *,
    cstat: str = "135",
    protocolo: str | None = PROTOCOLO_EVENTO,
    tp_amb: str = "2",
    **campos: str,
) -> bytes:
    """`retEventoNFCom` (MOC §5.1.2); `campos` troca chNFCom, tpEvento ou nSeqEvento."""
    valores = {"chNFCom": chave, "tpEvento": "110111", "nSeqEvento": "1", **campos}
    nprot = f"<nProt>{protocolo}</nProt>" if protocolo else ""
    return envelope(
        f'<retEventoNFCom xmlns="{NS}" versao="1.00"><infEvento><tpAmb>{tp_amb}</tpAmb>'
        f"<verAplic>SVRS</verAplic><cOrgao>43</cOrgao><cStat>{cstat}</cStat><xMotivo>Evento {cstat}</xMotivo>"
        f"<chNFCom>{valores['chNFCom']}</chNFCom><tpEvento>{valores['tpEvento']}</tpEvento>"
        f"<xEvento>Cancelamento</xEvento><nSeqEvento>{valores['nSeqEvento']}</nSeqEvento>"
        f"<dhRegEvento>{DH_RECEBIMENTO}</dhRegEvento>{nprot}</infEvento></retEventoNFCom>",
        "NFComRecepcaoEvento",
    )


async def cadastrar_endpoints(sessao_db, *, ambiente: str = "2") -> None:
    """Os quatro endpoints da NFCom do RS (modelo 62) no ambiente dado, como o importador do catálogo grava."""
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    for servico, url in (
        (ServicoSefaz.NFCOM_RECEPCAO, URL_RECEPCAO),
        (ServicoSefaz.NFCOM_CONSULTA, URL_CONSULTA),
        (ServicoSefaz.NFCOM_RECEPCAO_EVENTO, URL_EVENTO),
        (ServicoSefaz.NFCOM_STATUS, URL_STATUS),
    ):
        sessao_db.add(
            WebserviceSefaz(
                modelo="62",
                uf="RS",
                ambiente=ambiente,
                servico=servico,
                url=url,
                versao_layout="1.00",
                versao_soap="1.2",
                fonte_url="https://dfe-portal.svrs.rs.gov.br/NFCOM/Servicos",
                autorizador="SVRS",
            )
        )
    await sessao_db.commit()


async def tenant_nfcom(
    cliente, sessao_db, *, escopos: tuple[str, ...] = ("leitura", "emissao")
) -> dict:
    """Tenant com o A1 de teste do CNPJ emitente e chave de escopo explícito."""
    import uuid

    from app.certificates import service as certificados

    from tests.test_fase2_certificado import SENHA, gerar_pfx
    from tests.verificacao_xmldsig import certificado_der

    criado = await cliente.post(
        "/v1/tenants", json={"slug": f"nfcom-{uuid.uuid4().hex[:8]}", "nome": "NFCom"}
    )
    assert criado.status_code == 201, criado.text
    rotacao = await cliente.post(
        "/v1/me/rotacionar-chave",
        json={"escopos": list(escopos)},
        headers={"X-API-Key": criado.json()["api_key"]},
    )
    assert rotacao.status_code == 200, rotacao.text
    pfx = gerar_pfx()
    await certificados.registrar(
        sessao_db, uuid.UUID(criado.json()["id"]), apelido="a1", pfx=pfx, senha=SENHA.decode()
    )
    await sessao_db.commit()
    return {
        "id": criado.json()["id"],
        "cabecalho": {"X-API-Key": rotacao.json()["api_key"]},
        "cert_der": certificado_der(pfx, SENHA.decode()),
    }


__all__ = [
    "MUNICIPIO_RS",
    "NS",
    "chave_do_envio",
    "documento",
    "emitente",
    "envelope",
    "item",
    "ret_cons_sit",
    "ret_evento",
    "ret_nfcom",
    "tenant_nfcom",
]
