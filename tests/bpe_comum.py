"""Pedido mínimo de BP-e (modelo 63) usado pelos testes: viagem rodoviária intermunicipal no RS (autorizador SVRS).

Valores conferíveis à mão: tarifa R$ 80,00 + pedágio R$ 5,00 = R$ 85,00 de bilhete, ICMS 12 % sobre R$ 85,00
(R$ 10,20), pago em dinheiro (R$ 90,00) com R$ 5,00 de troco. O CNPJ do emitente é o do certificado de teste
(`tests.test_fase2_certificado.CNPJ`). O embarque é um dia depois de `MOMENTO`, a emissão dos testes.
"""

from __future__ import annotations

import base64
import copy
import gzip
from datetime import datetime, timedelta, timezone
from typing import Any

from lxml import etree

from tests.test_fase2_certificado import CNPJ

NS = "http://www.portalfiscal.inf.br/bpe"
#: Porto Alegre e Caxias do Sul (RS): a página oficial liga o RS à SVRS.
PORTO_ALEGRE = "4314902"
CAXIAS_DO_SUL = "4305108"
FLORIANOPOLIS = "4205407"
MOMENTO = datetime(2026, 12, 15, 10, 0, tzinfo=timezone(timedelta(hours=-3)))
EMBARQUE = MOMENTO + timedelta(days=1)


def emitente(**extra: Any) -> dict[str, Any]:
    base = {
        "CNPJ": CNPJ,
        "IE": "0960012345",
        "CRT": "3",
        "xNome": "VIACAO TESTE LTDA",
        "enderEmit": {
            "xLgr": "AVENIDA MAUA",
            "nro": "1000",
            "xBairro": "CENTRO",
            "cMun": PORTO_ALEGRE,
            "CEP": "90010000",
            "UF": "RS",
        },
        "TAR": "TAR-0001",
    }
    base.update(extra)
    return copy.deepcopy(base)


def viagem(**extra: Any) -> dict[str, Any]:
    base = {
        "cPercurso": "POA-CXS",
        "xPercurso": "PORTO ALEGRE - CAXIAS DO SUL",
        "tpViagem": "00",
        "tpServ": "1",
        "tpAcomodacao": "1",
        "tpTrecho": "1",
        "dhViagem": EMBARQUE.isoformat(),
        "poltrona": "12",
        "plataforma": "B3",
    }
    base.update(extra)
    return base


def documento(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "ide": {
            "mod": "63",
            "modal": "1",
            "tpBPe": "0",
            "indPres": "1",
            "UFIni": "RS",
            "cMunIni": PORTO_ALEGRE,
            "UFFim": "RS",
            "cMunFim": CAXIAS_DO_SUL,
        },
        "infPassagem": {
            "cLocOrig": "1",
            "xLocOrig": "RODOVIARIA DE PORTO ALEGRE",
            "cLocDest": "2",
            "xLocDest": "RODOVIARIA DE CAXIAS DO SUL",
            "dhEmb": EMBARQUE.isoformat(),
            "infPassageiro": {"xNome": "PASSAGEIRO TESTE", "tpDoc": "1", "nDoc": "1234567890"},
        },
        "infViagem": [viagem()],
        "infValorBPe": {
            "vBP_cents": 8500,
            "vDesconto_cents": 0,
            "vPgto_cents": 8500,
            "vTroco_cents": 500,
            "Comp": [
                {"tpComp": "01", "vComp_cents": 8000},
                {"tpComp": "02", "vComp_cents": 500},
            ],
        },
        "imp": {
            "ICMS00": {"CST": "00", "vBC_cents": 8500, "pICMS_ppm": 120000, "vICMS_cents": 1020}
        },
        "pag": [{"tPag": "01", "vPag_cents": 9000}],
    }
    base.update(extra)
    return copy.deepcopy(base)


def ibscbs() -> dict[str, Any]:
    """IBS 0,1 % e CBS 0,9 % (alíquotas de teste de 2026 das NTs; o motor nunca as presume) sobre R$ 85,00."""
    return {
        "CST": "000",
        "cClassTrib": "000001",
        "gIBSCBS": {
            "vBC_cents": 8500,
            "gIBSUF": {"pIBSUF_ppm": 1000, "vIBSUF_cents": 8},
            "gIBSMun": {"pIBSMun_ppm": 0, "vIBSMun_cents": 0},
            "vIBS_cents": 8,
            "gCBS": {"pCBS_ppm": 9000, "vCBS_cents": 76},
        },
    }


def ibscbs_de_2027() -> dict[str, Any]:
    """Alíquotas de 2027 sobre R$ 85,00: 0,05 % do estado e do município (0,0425, R$ 0,04 cada) e CBS de 10,4 % (R$ 8,84)."""
    grupo = ibscbs()
    grupo["gIBSCBS"] |= {
        "gIBSUF": {"pIBSUF_ppm": 500, "vIBSUF_cents": 4},
        "gIBSMun": {"pIBSMun_ppm": 500, "vIBSMun_cents": 4},
        "gCBS": {"pCBS_ppm": 104000, "vCBS_cents": 884},
    }
    return grupo


PROTOCOLO = "343260000000123"
PROTOCOLO_EVENTO = "343260000000456"
DH_RECEBIMENTO = "2026-12-15T10:00:05-03:00"
URL_RECEPCAO = "https://bpe-homologacao.svrs.rs.gov.br/ws/bpeRecepcao/bpeRecepcao.asmx"
URL_CONSULTA = "https://bpe-homologacao.svrs.rs.gov.br/ws/bpeConsulta/bpeConsulta.asmx"
URL_EVENTO = "https://bpe-homologacao.svrs.rs.gov.br/ws/bpeRecepcaoEvento/bpeRecepcaoEvento.asmx"
URL_STATUS = "https://bpe-homologacao.svrs.rs.gov.br/ws/bpeStatusServico/bpeStatusServico.asmx"


def envelope(conteudo: str, servico: str = "BPeRecepcao") -> bytes:
    """Resposta SOAP 1.2 do autorizador, com o retorno fiscal dentro de `bpeResultMsg` (MOC §3.2)."""
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f'<bpeResultMsg xmlns="http://www.portalfiscal.inf.br/bpe/wsdl/{servico}">'
        f"{conteudo}</bpeResultMsg></soap:Body></soap:Envelope>"
    ).encode()


def bpe_do_envio(corpo: bytes) -> etree._Element:
    """O BP-e que saiu no envelope de recepção (GZip + Base64 em `bpeDadosMsg`)."""
    dados = etree.fromstring(corpo).find(".//{*}bpeDadosMsg")
    assert dados is not None and dados.text
    return etree.fromstring(gzip.decompress(base64.b64decode(dados.text)))


def chave_do_envio(corpo: bytes) -> str:
    inf = bpe_do_envio(corpo).find(f"{{{NS}}}infBPe")
    assert inf is not None
    return inf.attrib["Id"][3:]


def pedido_do_envio(corpo: bytes) -> etree._Element:
    """O XML puro que saiu em `bpeDadosMsg` (consulta, status e evento)."""
    dados = etree.fromstring(corpo).find(".//{*}bpeDadosMsg")
    assert dados is not None and len(dados)
    return dados[0]


def prot_bpe(
    chave: str, *, cstat: str = "100", protocolo: str | None = PROTOCOLO, tp_amb: str = "2"
) -> str:
    nprot = f"<nProt>{protocolo}</nProt>" if protocolo else ""
    return (
        f'<protBPe versao="1.00"><infProt><tpAmb>{tp_amb}</tpAmb><verAplic>SVRS</verAplic>'
        f"<chBPe>{chave}</chBPe><dhRecbto>{DH_RECEBIMENTO}</dhRecbto>{nprot}"
        f"<digVal>YWJjZGVmZ2hpamtsbW5vcHFyc3Q=</digVal><cStat>{cstat}</cStat>"
        "<xMotivo>Autorizado o uso do BP-e</xMotivo></infProt></protBPe>"
    )


def ret_bpe(chave: str, *, cstat: str = "100", com_protocolo: bool = True, **prot: Any) -> bytes:
    """`retBPe` (MOC §4.1) com ou sem `protBPe`."""
    grupo = prot_bpe(chave, cstat=cstat, **prot) if com_protocolo else ""
    return envelope(
        f'<retBPe xmlns="{NS}" versao="1.00"><tpAmb>2</tpAmb><cUF>43</cUF><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Motivo {cstat}</xMotivo>{grupo}</retBPe>"
    )


def ret_cons_sit(
    chave: str,
    *,
    cstat: str = "100",
    com_protocolo: bool = True,
    eventos: str = "",
    tp_amb_protocolo: str = "2",
) -> bytes:
    """`retConsSitBPe` (MOC §4.2) com o protocolo e os `procEventoBPe` dados."""
    grupo = prot_bpe(chave, tp_amb=tp_amb_protocolo) if com_protocolo else ""
    return envelope(
        f'<retConsSitBPe xmlns="{NS}" versao="1.00"><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Situacao {cstat}</xMotivo><cUF>43</cUF>{grupo}{eventos}"
        "</retConsSitBPe>",
        "BPeConsulta",
    )


def ret_evento(
    chave: str,
    *,
    cstat: str = "135",
    protocolo: str | None = PROTOCOLO_EVENTO,
    tp_amb: str = "2",
    **campos: str | None,
) -> bytes:
    """`retEventoBPe` (MOC §6); `campos` troca chBPe, tpEvento ou nSeqEvento."""
    return envelope(
        inf_ret_evento(chave, cstat=cstat, protocolo=protocolo, tp_amb=tp_amb, **campos),
        "BPeRecepcaoEvento",
    )


def inf_ret_evento(
    chave: str,
    *,
    cstat: str = "135",
    protocolo: str | None = PROTOCOLO_EVENTO,
    tp_amb: str = "2",
    **campos: str | None,
) -> str:
    valores = {"chBPe": chave, "tpEvento": "110111", "nSeqEvento": "1", **campos}

    def tag(nome: str) -> str:
        # `None` omite o campo (o TRetEvento os deixa 0-1).
        return "" if valores[nome] is None else f"<{nome}>{valores[nome]}</{nome}>"

    nprot = f"<nProt>{protocolo}</nProt>" if protocolo else ""
    return (
        f'<retEventoBPe xmlns="{NS}" versao="1.00"><infEvento><tpAmb>{tp_amb}</tpAmb>'
        f"<verAplic>SVRS</verAplic><cOrgao>43</cOrgao><cStat>{cstat}</cStat><xMotivo>Evento {cstat}</xMotivo>"
        f"{tag('chBPe')}{tag('tpEvento')}<xEvento>Cancelamento</xEvento>{tag('nSeqEvento')}"
        f"<dhRegEvento>{DH_RECEBIMENTO}</dhRegEvento>{nprot}</infEvento></retEventoBPe>"
    )


def ret_status(cstat: str = "107", *, tp_amb: str = "2") -> bytes:
    return envelope(
        f'<retConsStatServBPe xmlns="{NS}" versao="1.00"><tpAmb>{tp_amb}</tpAmb><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Servico em Operacao</xMotivo><cUF>43</cUF>"
        f"<dhRecbto>{DH_RECEBIMENTO}</dhRecbto><tMed>1</tMed></retConsStatServBPe>",
        "BPeStatusServico",
    )


async def cadastrar_endpoints(sessao_db, *, ambiente: str = "2", uf: str = "RS") -> None:
    """Os quatro endpoints do BP-e (modelo 63) no ambiente dado, como o importador do catálogo grava."""
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

    for servico, url in (
        (ServicoSefaz.BPE_RECEPCAO, URL_RECEPCAO),
        (ServicoSefaz.BPE_CONSULTA, URL_CONSULTA),
        (ServicoSefaz.BPE_RECEPCAO_EVENTO, URL_EVENTO),
        (ServicoSefaz.BPE_STATUS, URL_STATUS),
    ):
        sessao_db.add(
            WebserviceSefaz(
                modelo="63",
                uf=uf,
                ambiente=ambiente,
                servico=servico,
                url=url,
                versao_layout="1.00",
                versao_soap="1.2",
                fonte_url="https://dfe-portal.svrs.rs.gov.br/Bpe/Servicos",
                autorizador="SVRS",
            )
        )
    await sessao_db.commit()


def idem(chave: str | None = None) -> dict[str, str]:
    """`Idempotency-Key` das rotas de emissão do `/v1`: uma nova por chamada, a menos que o teste a fixe."""
    import uuid

    return {"Idempotency-Key": chave or uuid.uuid4().hex}


def numeracao_bpe():
    """Consulta da numeração do BP-e (modelo 63) na tabela comum `numeracao_identidade`."""
    from app.db.models.numeracao import NumeracaoIdentidade
    from sqlalchemy import select

    return select(NumeracaoIdentidade).where(NumeracaoIdentidade.modelo == 63)


async def tenant_bpe(
    cliente,
    sessao_db,
    *,
    escopos: tuple[str, ...] = ("leitura", "emissao"),
    cnpj: str | None = None,
) -> dict:
    """Tenant com o A1 de teste do CNPJ emitente e chave de escopo explícito."""
    import uuid

    from app.certificates import service as certificados

    from tests.test_fase2_certificado import SENHA, gerar_pfx

    criado = await cliente.post(
        "/v1/tenants", json={"slug": f"bpe-{uuid.uuid4().hex[:8]}", "nome": "BP-e"}
    )
    assert criado.status_code == 201, criado.text
    rotacao = await cliente.post(
        "/v1/me/rotacionar-chave",
        json={"escopos": list(escopos)},
        headers={"X-API-Key": criado.json()["api_key"]},
    )
    assert rotacao.status_code == 200, rotacao.text
    pfx = gerar_pfx() if cnpj is None else gerar_pfx(cnpj=cnpj)
    await certificados.registrar(
        sessao_db, uuid.UUID(criado.json()["id"]), apelido="a1", pfx=pfx, senha=SENHA.decode()
    )
    await sessao_db.commit()
    return {
        "id": criado.json()["id"],
        "cabecalho": {"X-API-Key": rotacao.json()["api_key"]},
        "pfx": pfx,
    }
