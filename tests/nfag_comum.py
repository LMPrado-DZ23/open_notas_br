"""Pedido mínimo de NFAg (modelo 75) usado pelos testes: um item de água com IBS/CBS, emitente no RS (SVRS).

Valores conferíveis à mão: 10 m³ a R$ 5,00 = R$ 50,00; IBS UF 0,10 % (R$ 0,05), IBS municipal 0,00 %, CBS 0,90 %
(R$ 0,45); PIS 0,65 % (R$ 0,33) e COFINS 3 % (R$ 1,50). O CNPJ do emitente é o do certificado de teste
(`tests.test_fase2_certificado.CNPJ`). Nenhum dado de pessoa real: nome, CPF e endereço são fictícios.
"""

from __future__ import annotations

import copy
from typing import Any

from tests.test_fase2_certificado import CNPJ

NS = "http://www.portalfiscal.inf.br/nfag"
#: Porto Alegre (RS).
MUNICIPIO_RS = "4314902"

#: Emissão fixa (Brasília): as alíquotas do IBS/CBS do pedido de teste são as de 2026 (LC 214/25, art. 343 e 346), e
#: a regra da alíquota do ano (NT 2026.004 v1.02 §3) não pode depender do relógio de quem roda o teste.
DH_EMI = "2026-12-14T10:00:00-03:00"


def emitente(**extra: Any) -> dict[str, Any]:
    base = {
        "CNPJ": CNPJ,
        "IE": "0960012345",
        "xNome": "SANEAMENTO TESTE SA",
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
            "indOrigemQtd": "1",
            "gMedicao": {
                "nMed": "01",
                "gMedida": {
                    "tpGrMed": "01",
                    "uMed": "1",
                    "vMedAnt_dec": "100",
                    "vMedAtu_dec": "110",
                    "vMed_dec": "10",
                },
            },
            "cProd": "AGUA-RES",
            "xProd": "FORNECIMENTO DE AGUA TRATADA",
            "cClass": "0601001",
            "uMed": "1",
            "qFaturada_dec": "10",
            "vItem_dec": "5",
            "vProd_cents": 5000,
        },
        "imposto": {
            "IBSCBS": {
                "CST": "000",
                "cClassTrib": "000001",
                "gIBSCBS": {
                    "vBC_cents": 5000,
                    "gIBSUF": {"pIBSUF_ppm": 1000, "vIBSUF_cents": 5},
                    "gIBSMun": {"pIBSMun_ppm": 0, "vIBSMun_cents": 0},
                    "vIBS_cents": 5,
                    "gCBS": {"pCBS_ppm": 9000, "vCBS_cents": 45},
                },
            },
            "PIS": {"CST": "01", "vBC_cents": 5000, "pPIS_ppm": 6500, "vPIS_cents": 32},
            "COFINS": {"CST": "01", "vBC_cents": 5000, "pCOFINS_ppm": 30000, "vCOFINS_cents": 150},
        },
    }
    base.update(extra)
    return base


def documento(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "ide": {"mod": "75", "cMunFG": MUNICIPIO_RS, "finNFAg": "0", "tpFat": "1"},
        "dest": {
            "xNome": "CONSUMIDOR DE TESTE",
            "CPF": "12345678909",
            "enderDest": {
                "xLgr": "RUA DOS ANDRADAS",
                "nro": "50",
                "xBairro": "CENTRO",
                "cMun": MUNICIPIO_RS,
                "CEP": "90020000",
                "UF": "RS",
            },
        },
        "ligacao": {
            "idLigacao": "LIG-0001",
            "idCodCliente": "CLI-0001",
            "tpLigacao": "1",
            "latGPS": "-30.027700",
            "longGPS": "-51.228700",
        },
        "gMed": [
            {
                "nMed": "01",
                "idMedidor": "HID-0001",
                "dMedAnt": "2026-11-10",
                "dMedAtu": "2026-12-10",
            }
        ],
        "det": [item()],
        "total": {
            "vProd_cents": 5000,
            "vCOFINS_cents": 150,
            "vPIS_cents": 32,
            "vTFS_cents": 0,
            "vTFU_cents": 0,
            "vNF_cents": 5000,
            "IBSCBSTot": {
                "vBCIBSCBS_cents": 5000,
                "vIBSUF_cents": 5,
                "vIBSMun_cents": 0,
                "vIBS_cents": 5,
                "vCBS_cents": 45,
            },
        },
        "gFat": {
            "CompetFat": "202612",
            "dVencFat": "2026-12-28",
            "dProxLeitura": "2027-01-10",
            "codBarras": "83620000000500000000000000000000000000000000",
            "codDebAuto": "123456",
        },
        "gAgencia": {
            "nAgenciaAtend": "AG-CENTRO",
            "enderAgenciaAtend": "RUA DA PRAIA 100, CENTRO, PORTO ALEGRE",
            "gHistCons": [
                {
                    "xHistorico": "CONSUMO DE AGUA",
                    "gCons": [
                        {
                            "CompetFat": "202611",
                            "uMed": "1",
                            "qtdDias": "00030",
                            "volFat_cents": 900,
                        },
                        {
                            "CompetFat": "202612",
                            "uMed": "1",
                            "qtdDias": "00030",
                            "volFat_cents": 1000,
                        },
                    ],
                    "medMensal_dec": "9.5",
                }
            ],
        },
    }
    base.update(extra)
    return copy.deepcopy(base)


PROTOCOLO = "3432600000000123"
PROTOCOLO_EVENTO = "3432600000000456"
DH_RECEBIMENTO = "2026-12-13T10:00:05-03:00"
URL_RECEPCAO = "https://nfag-homologacao.svrs.rs.gov.br/WS/NFAgRecepcao/NFAgRecepcao.asmx"
URL_CONSULTA = "https://nfag-homologacao.svrs.rs.gov.br/WS/NFAgConsulta/NFAgConsulta.asmx"
URL_EVENTO = "https://nfag-homologacao.svrs.rs.gov.br/WS/NFAgRecepcaoEvento/NFAgRecepcaoEvento.asmx"
URL_STATUS = "https://nfag-homologacao.svrs.rs.gov.br/WS/NFAgStatusServico/NFAgStatusServico.asmx"


def envelope(conteudo: str, servico: str = "NFAgRecepcao") -> bytes:
    """Resposta SOAP 1.2 com o retorno fiscal dentro de `nfagResultMsg` (MOC NFAg §3.2.2)."""
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f'<nfagResultMsg xmlns="http://www.portalfiscal.inf.br/NFAg/wsdl/{servico}">'
        f"{conteudo}</nfagResultMsg></soap:Body></soap:Envelope>"
    ).encode()


def _nfag_do_envio(corpo: bytes):
    """A NFAg que saiu no envelope de recepção (GZip + Base64 em `nfagDadosMsg`)."""
    import base64
    import gzip

    from lxml import etree

    dados = etree.fromstring(corpo).find(".//{*}nfagDadosMsg")
    assert dados is not None and dados.text
    return etree.fromstring(gzip.decompress(base64.b64decode(dados.text)))


def chave_do_envio(corpo: bytes) -> str:
    inf = _nfag_do_envio(corpo).find(f"{{{NS}}}infNFAg")
    assert inf is not None
    return inf.attrib["Id"][4:]


def prot_nfag(
    chave: str, *, cstat: str = "100", protocolo: str | None = PROTOCOLO, tp_amb: str = "2"
) -> str:
    nprot = f"<nProt>{protocolo}</nProt>" if protocolo else ""
    return (
        f'<protNFAg versao="1.00"><infProt><tpAmb>{tp_amb}</tpAmb><verAplic>SVRS</verAplic>'
        f"<chNFAg>{chave}</chNFAg><dhRecbto>{DH_RECEBIMENTO}</dhRecbto>{nprot}"
        f"<digVal>YWJjZA==</digVal><cStat>{cstat}</cStat><xMotivo>Autorizado o uso da NFAg</xMotivo>"
        "</infProt></protNFAg>"
    )


def ret_nfag(chave: str, *, cstat: str = "100", com_protocolo: bool = True, **prot: Any) -> bytes:
    """`retNFAg` (MOC NFAg §4.2.2) com ou sem `protNFAg`."""
    grupo = prot_nfag(chave, cstat=cstat, **prot) if com_protocolo else ""
    return envelope(
        f'<retNFAg xmlns="{NS}" versao="1.00"><tpAmb>2</tpAmb><cUF>43</cUF><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Motivo {cstat}</xMotivo>{grupo}</retNFAg>"
    )


def ret_cons_sit(
    chave: str, *, cstat: str = "100", com_protocolo: bool = True, eventos: str = ""
) -> bytes:
    grupo = prot_nfag(chave) if com_protocolo else ""
    return envelope(
        f'<retConsSitNFAg xmlns="{NS}" versao="1.00"><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Situacao {cstat}</xMotivo><cUF>43</cUF>{grupo}{eventos}"
        "</retConsSitNFAg>",
        "NFAgConsulta",
    )


def ret_status(cstat: str = "107") -> bytes:
    return envelope(
        f'<retConsStatServNFAg xmlns="{NS}" versao="1.00"><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Servico {cstat}</xMotivo><cUF>43</cUF>"
        f"<dhRecbto>{DH_RECEBIMENTO}</dhRecbto><tMed>1</tMed></retConsStatServNFAg>",
        "NFAgStatusServico",
    )


def ret_evento(
    chave: str,
    *,
    cstat: str = "135",
    protocolo: str | None = PROTOCOLO_EVENTO,
    tp_amb: str = "2",
    **campos: str,
) -> bytes:
    """`retEventoNFAg`; `campos` troca chNFAg, tpEvento ou nSeqEvento (`None` os tira)."""
    valores = {"chNFAg": chave, "tpEvento": "110111", "nSeqEvento": "1", **campos}

    def opcional(tag: str) -> str:
        # `chNFAg`, `tpEvento` e `nSeqEvento` são 0-1 no TRetEvento: `None` tira o campo do retorno.
        return "" if valores[tag] is None else f"<{tag}>{valores[tag]}</{tag}>"

    nprot = f"<nProt>{protocolo}</nProt>" if protocolo else ""
    return envelope(
        f'<retEventoNFAg xmlns="{NS}" versao="1.00"><infEvento><tpAmb>{tp_amb}</tpAmb>'
        f"<verAplic>SVRS</verAplic><cOrgao>43</cOrgao><cStat>{cstat}</cStat><xMotivo>Evento {cstat}</xMotivo>"
        f"{opcional('chNFAg')}{opcional('tpEvento')}"
        f"<xEvento>Evento</xEvento>{opcional('nSeqEvento')}"
        f"<dhRegEvento>{DH_RECEBIMENTO}</dhRegEvento>{nprot}</infEvento></retEventoNFAg>",
        "NFAgRecepcaoEvento",
    )


def ret_do_evento_enviado(
    corpo: bytes, *, cstat: str = "135", protocolo: str = PROTOCOLO_EVENTO
) -> bytes:
    """Retorno do evento que saiu no envelope: mesma chave, tipo e sequência."""
    from lxml import etree

    inf = etree.fromstring(corpo).find(f".//{{{NS}}}infEvento")
    assert inf is not None
    return ret_evento(
        inf.findtext(f"{{{NS}}}chNFAg"),
        cstat=cstat,
        protocolo=protocolo,
        tpEvento=inf.findtext(f"{{{NS}}}tpEvento"),
        nSeqEvento=inf.findtext(f"{{{NS}}}nSeqEvento"),
    )


async def cadastrar_endpoints(sessao_db, *, ambiente: str = "2") -> None:
    """Os quatro endpoints da NFAg do RS (modelo 75), como o importador do catálogo grava."""
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    for servico, url in (
        (ServicoSefaz.NFAG_RECEPCAO, URL_RECEPCAO),
        (ServicoSefaz.NFAG_CONSULTA, URL_CONSULTA),
        (ServicoSefaz.NFAG_RECEPCAO_EVENTO, URL_EVENTO),
        (ServicoSefaz.NFAG_STATUS, URL_STATUS),
    ):
        sessao_db.add(
            WebserviceSefaz(
                modelo="75",
                uf="RS",
                ambiente=ambiente,
                servico=servico,
                url=url,
                versao_layout="1.00",
                versao_soap="1.2",
                fonte_url="https://dfe-portal.svrs.rs.gov.br/Nfag/Servicos",
                autorizador="SVRS",
            )
        )
    await sessao_db.commit()


async def tenant_nfag(
    cliente, sessao_db, *, escopos: tuple[str, ...] = ("leitura", "emissao")
) -> dict:
    """Tenant com o A1 de teste do CNPJ emitente e chave de escopo explícito."""
    import uuid

    from app.certificates import service as certificados

    from tests.test_fase2_certificado import SENHA, gerar_pfx
    from tests.verificacao_xmldsig import certificado_der

    criado = await cliente.post(
        "/v1/tenants", json={"slug": f"nfag-{uuid.uuid4().hex[:8]}", "nome": "NFAg"}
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
