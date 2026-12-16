"""Pedido mínimo de NFGás (modelo 76) usado pelos testes: um item de gás canalizado com ICMS00, IBS/CBS e taxa
regulatória, emitente no RS (SVRS).

Valores conferíveis à mão: 100 m³ a R$ 2,50 = R$ 250,00; ICMS 17 % sobre R$ 250,00 = R$ 42,50; IBS UF 0,10 %
(R$ 0,25), IBS municipal 0,00 %, CBS 0,90 % (R$ 2,25); PIS 0,65 % (R$ 1,625, empate para o par: R$ 1,62) e COFINS
3 % (R$ 7,50); taxa regulatória 0,50 % (R$ 1,25). O CNPJ do emitente é o do certificado de teste
(`tests.test_fase2_certificado.CNPJ`). Nenhum dado de pessoa real: nome, CPF e endereço são fictícios.
"""

from __future__ import annotations

import copy
from typing import Any

from tests.test_fase2_certificado import CNPJ

NS = "http://www.portalfiscal.inf.br/nfgas"
#: Porto Alegre (RS).
MUNICIPIO_RS = "4314902"

#: Emissão fixa (Brasília): as alíquotas do IBS/CBS do pedido de teste são as de 2026 (LC 214/25, art. 343 e 346), e
#: a regra da alíquota do ano (NT 2026.004 v1.02 §3) não pode depender do relógio de quem roda o teste.
DH_EMI = "2026-12-14T10:00:00-03:00"


def emitente(**extra: Any) -> dict[str, Any]:
    base = {
        "CNPJ": CNPJ,
        "IE": "0960012345",
        "xNome": "DISTRIBUIDORA DE GAS TESTE SA",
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
        "gTarif": [
            {
                "dIniTarif": "2026-11-01",
                "nAto": "0001",
                "anoAto": "2026",
                "tpFaixaCons": "1",
                "vTarifAplic_dec": "2.5",
            }
        ],
        "prod": {
            "indOrigemQtd": "1",
            "gMedicao": {"nMed": "01", "gMedida": {"uMed": "1", "vMed_dec": "100"}},
            "cProd": "GAS-RES",
            "xProd": "FORNECIMENTO DE GAS CANALIZADO",
            "cClass": "0100101",
            "CFOP": "5352",
            "uMed": "1",
            "qFaturada_dec": "100",
            "vItem_dec": "2.5",
            "vProd_cents": 25000,
        },
        "imposto": {
            "orig": "0",
            "ICMS00": {"CST": "00", "vBC_cents": 25000, "pICMS_ppm": 170000, "vICMS_cents": 4250},
            "IBSCBS": {
                "CST": "000",
                "cClassTrib": "000001",
                "gIBSCBS": {
                    "vBC_cents": 25000,
                    "gIBSUF": {"pIBSUF_ppm": 1000, "vIBSUF_cents": 25},
                    "gIBSMun": {"pIBSMun_ppm": 0, "vIBSMun_cents": 0},
                    "vIBS_cents": 25,
                    "gCBS": {"pCBS_ppm": 9000, "vCBS_cents": 225},
                },
            },
            "PIS": {"CST": "01", "vBC_cents": 25000, "pPIS_ppm": 6500, "vPIS_cents": 162},
            "COFINS": {"CST": "01", "vBC_cents": 25000, "pCOFINS_ppm": 30000, "vCOFINS_cents": 750},
            "TxReg": {"vBC_cents": 25000, "pTaxa_ppm": 5000, "vTaxa_cents": 125},
        },
    }
    base.update(extra)
    return base


def documento(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "ide": {"mod": "76", "cMunFG": MUNICIPIO_RS, "finNFGas": "0", "tpFat": "1"},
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
        "instalacao": {
            "idInstalacao": "INS-0001",
            "idCodCliente": "CLI-0001",
            "tpInstalacao": "1",
            "tpClasse": "01",
            "latGPS": "-30.027700",
            "longGPS": "-51.228700",
        },
        "gMed": [
            {
                "nMed": "01",
                "idEqp": "MED-0001",
                "dMedAnt": "2026-11-10",
                "vMedAnt_dec": "1000",
                "dMedAtu": "2026-12-10",
                "vMedAtu_dec": "1100",
                "tpEqp": "1",
                "tpMedidor": "1",
            }
        ],
        "det": [item()],
        "total": {
            "vProd_cents": 25000,
            "ICMSTot": {
                "vBC_cents": 25000,
                "vICMS_cents": 4250,
                "vICMSDeson_cents": 0,
                "vFCP_cents": 0,
            },
            "vCOFINS_cents": 750,
            "vPIS_cents": 162,
            "vTxReg_cents": 125,
            "vNF_cents": 25000,
            "IBSCBSTot": {
                "vBCIBSCBS_cents": 25000,
                "vIBSUF_cents": 25,
                "vIBSMun_cents": 0,
                "vIBS_cents": 25,
                "vCBS_cents": 225,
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
            "nomeAgenciaAtend": "AGENCIA REGULADORA TESTE",
            "enderAgenciaAtend": "RUA DA PRAIA 100, CENTRO, PORTO ALEGRE",
            "gHistCons": [
                {
                    "xHistorico": "CONSUMO DE GAS",
                    "gCons": [
                        {"CompetFat": "202611", "uMed": "1", "qtdDias": "30", "vFat_dec": "90"},
                        {"CompetFat": "202612", "uMed": "1", "qtdDias": "30", "vFat_dec": "100"},
                    ],
                    "medMensal_dec": "95",
                }
            ],
        },
    }
    base.update(extra)
    return copy.deepcopy(base)


PROTOCOLO = "3432600000000123"
PROTOCOLO_EVENTO = "3432600000000456"
DH_RECEBIMENTO = "2026-12-13T10:00:05-03:00"
URL_RECEPCAO = "https://nfgas-homologacao.svrs.rs.gov.br/WS/NFGasRecepcao/NFGasRecepcao.asmx"
URL_CONSULTA = "https://nfgas-homologacao.svrs.rs.gov.br/WS/NFGasConsulta/NFGasConsulta.asmx"
URL_EVENTO = (
    "https://nfgas-homologacao.svrs.rs.gov.br/WS/NFGasRecepcaoEvento/NFGasRecepcaoEvento.asmx"
)
URL_STATUS = (
    "https://nfgas-homologacao.svrs.rs.gov.br/WS/NFGasStatusServico/NFGasStatusServico.asmx"
)


def envelope(conteudo: str, servico: str = "NFGasRecepcao") -> bytes:
    """Resposta SOAP 1.2 com o retorno fiscal dentro de `nfgasResultMsg` (MOC NFGas §3.2.2)."""
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f'<nfgasResultMsg xmlns="http://www.portalfiscal.inf.br/NFGas/wsdl/{servico}">'
        f"{conteudo}</nfgasResultMsg></soap:Body></soap:Envelope>"
    ).encode()


def _nfgas_do_envio(corpo: bytes):
    """A NFGas que saiu no envelope de recepção (GZip + Base64 em `nfgasDadosMsg`)."""
    import base64
    import gzip

    from lxml import etree

    dados = etree.fromstring(corpo).find(".//{*}nfgasDadosMsg")
    assert dados is not None and dados.text
    return etree.fromstring(gzip.decompress(base64.b64decode(dados.text)))


def chave_do_envio(corpo: bytes) -> str:
    inf = _nfgas_do_envio(corpo).find(f"{{{NS}}}infNFGas")
    assert inf is not None
    return inf.attrib["Id"][5:]


def prot_nfgas(
    chave: str, *, cstat: str = "100", protocolo: str | None = PROTOCOLO, tp_amb: str = "2"
) -> str:
    nprot = f"<nProt>{protocolo}</nProt>" if protocolo else ""
    return (
        f'<protNFGas versao="1.00"><infProt><tpAmb>{tp_amb}</tpAmb><verAplic>SVRS</verAplic>'
        f"<chNFGas>{chave}</chNFGas><dhRecbto>{DH_RECEBIMENTO}</dhRecbto>{nprot}"
        f"<digVal>YWJjZA==</digVal><cStat>{cstat}</cStat><xMotivo>Autorizado o uso da NFGas</xMotivo>"
        "</infProt></protNFGas>"
    )


def ret_nfgas(chave: str, *, cstat: str = "100", com_protocolo: bool = True, **prot: Any) -> bytes:
    """`retNFGas` (MOC NFGas §4.2.2) com ou sem `protNFGas`."""
    grupo = prot_nfgas(chave, cstat=cstat, **prot) if com_protocolo else ""
    return envelope(
        f'<retNFGas xmlns="{NS}" versao="1.00"><tpAmb>2</tpAmb><cUF>43</cUF><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Motivo {cstat}</xMotivo>{grupo}</retNFGas>"
    )


def ret_cons_sit(
    chave: str, *, cstat: str = "100", com_protocolo: bool = True, eventos: str = ""
) -> bytes:
    grupo = prot_nfgas(chave) if com_protocolo else ""
    return envelope(
        f'<retConsSitNFGas xmlns="{NS}" versao="1.00"><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Situacao {cstat}</xMotivo><cUF>43</cUF>{grupo}{eventos}"
        "</retConsSitNFGas>",
        "NFGasConsulta",
    )


def ret_status(cstat: str = "107") -> bytes:
    return envelope(
        f'<retConsStatServNFGas xmlns="{NS}" versao="1.00"><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Servico {cstat}</xMotivo><cUF>43</cUF>"
        f"<dhRecbto>{DH_RECEBIMENTO}</dhRecbto><tMed>1</tMed></retConsStatServNFGas>",
        "NFGasStatusServico",
    )


def ret_evento(
    chave: str,
    *,
    cstat: str = "135",
    protocolo: str | None = PROTOCOLO_EVENTO,
    tp_amb: str = "2",
    **campos: str,
) -> bytes:
    """`retEventoNFGas`; `campos` troca chNFGas, tpEvento ou nSeqEvento (`None` os tira)."""
    valores = {"chNFGas": chave, "tpEvento": "110111", "nSeqEvento": "1", **campos}

    def opcional(tag: str) -> str:
        # `chNFGas`, `tpEvento` e `nSeqEvento` são 0-1 no TRetEvento: `None` tira o campo do retorno.
        return "" if valores[tag] is None else f"<{tag}>{valores[tag]}</{tag}>"

    nprot = f"<nProt>{protocolo}</nProt>" if protocolo else ""
    return envelope(
        f'<retEventoNFGas xmlns="{NS}" versao="1.00"><infEvento><tpAmb>{tp_amb}</tpAmb>'
        f"<verAplic>SVRS</verAplic><cOrgao>43</cOrgao><cStat>{cstat}</cStat><xMotivo>Evento {cstat}</xMotivo>"
        f"{opcional('chNFGas')}{opcional('tpEvento')}"
        f"<xEvento>Evento</xEvento>{opcional('nSeqEvento')}"
        f"<dhRegEvento>{DH_RECEBIMENTO}</dhRegEvento>{nprot}</infEvento></retEventoNFGas>",
        "NFGasRecepcaoEvento",
    )


def ret_do_evento_enviado(
    corpo: bytes, *, cstat: str = "135", protocolo: str = PROTOCOLO_EVENTO
) -> bytes:
    """Retorno do evento que saiu no envelope: mesma chave, tipo e sequência."""
    from lxml import etree

    inf = etree.fromstring(corpo).find(f".//{{{NS}}}infEvento")
    assert inf is not None
    return ret_evento(
        inf.findtext(f"{{{NS}}}chNFGas"),
        cstat=cstat,
        protocolo=protocolo,
        tpEvento=inf.findtext(f"{{{NS}}}tpEvento"),
        nSeqEvento=inf.findtext(f"{{{NS}}}nSeqEvento"),
    )


async def cadastrar_endpoints(sessao_db, *, ambiente: str = "2") -> None:
    """Os quatro endpoints da NFGás do RS (modelo 75), como o importador do catálogo grava."""
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    for servico, url in (
        (ServicoSefaz.NFGAS_RECEPCAO, URL_RECEPCAO),
        (ServicoSefaz.NFGAS_CONSULTA, URL_CONSULTA),
        (ServicoSefaz.NFGAS_RECEPCAO_EVENTO, URL_EVENTO),
        (ServicoSefaz.NFGAS_STATUS, URL_STATUS),
    ):
        sessao_db.add(
            WebserviceSefaz(
                modelo="76",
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


async def tenant_nfgas(
    cliente, sessao_db, *, escopos: tuple[str, ...] = ("leitura", "emissao")
) -> dict:
    """Tenant com o A1 de teste do CNPJ emitente e chave de escopo explícito."""
    import uuid

    from app.certificates import service as certificados

    from tests.test_fase2_certificado import SENHA, gerar_pfx
    from tests.verificacao_xmldsig import certificado_der

    criado = await cliente.post(
        "/v1/tenants", json={"slug": f"nfgas-{uuid.uuid4().hex[:8]}", "nome": "NFGas"}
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
