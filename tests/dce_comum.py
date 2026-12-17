"""Pedido mínimo de DC-e (modelo 99) usado pelos testes: um bem, remetente pessoa física via marketplace.

O CNPJ de quem assina é o do certificado de teste (`tests.test_fase2_certificado.CNPJ`). CPF, nomes e endereços são
**sintéticos** (CPF de teste conhecido, DV válido; nenhum dado de pessoa real), e as provas de que eles não aparecem em
log, métrica ou mensagem de erro procuram exatamente estes valores.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from tests.test_fase2_certificado import CNPJ

NS = "http://www.portalfiscal.inf.br/dce"
#: Curitiba (PR) e Porto Alegre (RS), da tabela do IBGE versionada.
MUNICIPIO_PR = "4106902"
MUNICIPIO_RS = "4314902"
#: Valores pessoais sintéticos; os testes de privacidade procuram estes textos nas saídas.
CPF_REMETENTE = "11144477735"
CPF_DESTINATARIO = "52998224725"
NOME_REMETENTE = "REMETENTE SINTETICO DE TESTE"
NOME_DESTINATARIO = "DESTINATARIO SINTETICO DE TESTE"
RUA_REMETENTE = "RUA SINTETICA DO REMETENTE"
DADOS_PESSOAIS = (
    CPF_REMETENTE,
    CPF_DESTINATARIO,
    NOME_REMETENTE,
    NOME_DESTINATARIO,
    RUA_REMETENTE,
)
#: CNPJ de não contribuinte (DV válido) para a emissão própria com certificado de outro CNPJ-base.
CNPJ_OUTRO = "11444777000161"


def emissor(tipo: str = "marketplace", **extra: Any) -> dict[str, Any]:
    if tipo == "emissao_propria":
        base: dict[str, Any] = {"tipo": tipo}
    elif tipo == "transportadora":
        base = {"tipo": tipo, "CNPJ": CNPJ, "xNome": "TRANSPORTADORA TESTE LTDA"}
    else:
        base = {
            "tipo": tipo,
            "CNPJ": CNPJ,
            "xNome": "MARKETPLACE TESTE LTDA",
            "Site": "https://marketplace.teste.invalid",
        }
    base.update(extra)
    return base


def item(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "prod": {
            "xProd": "LIVRO USADO",
            "NCM": "49",
            "qCom_dec": "2",
            "vUnCom_dec": "25.00",
            "vProd_cents": 5000,
        }
    }
    base.update(extra)
    return base


def documento(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "emit": {
            "CPF": CPF_REMETENTE,
            "xNome": NOME_REMETENTE,
            "condicao": "nao_contribuinte",
            "enderEmit": {
                "xLgr": RUA_REMETENTE,
                "nro": "10",
                "xBairro": "CENTRO",
                "cMun": MUNICIPIO_PR,
                "UF": "PR",
                "CEP": "80010000",
            },
        },
        "dest": {
            "CPF": CPF_DESTINATARIO,
            "xNome": NOME_DESTINATARIO,
            "enderDest": {
                "xLgr": "AVENIDA SINTETICA",
                "nro": "200",
                "xBairro": "CENTRO",
                "cMun": MUNICIPIO_RS,
                "UF": "RS",
                "CEP": "90020000",
            },
        },
        "det": [item()],
        "total": {"vDC_cents": 5000},
        "transp": {"modTrans": "0"},
    }
    base.update(extra)
    return copy.deepcopy(base)


PROTOCOLO = "3412600000000123"
PROTOCOLO_EVENTO = "3412600000000456"
DH_RECEBIMENTO = "2026-12-15T10:00:05-03:00"


def com_idempotencia(cabecalho: dict, chave: str | None = None) -> dict:
    """Cabeçalho com a `Idempotency-Key` que `POST /v1/dce/emitir` exige (nova a cada chamada, se não dada)."""
    import uuid

    return {**cabecalho, "Idempotency-Key": chave or uuid.uuid4().hex}


def envelope(conteudo: str, servico: str = "DCeAutorizacao") -> bytes:
    """Resposta SOAP 1.2 com o retorno fiscal dentro de `dceResultMsg` (forma do registro, não confirmada)."""
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f'<dceResultMsg xmlns="http://www.portalfiscal.inf.br/dce/wsdl/{servico}">'
        f"{conteudo}</dceResultMsg></soap:Body></soap:Envelope>"
    ).encode()


def dce_do_envio(corpo: bytes):
    """A DC-e que saiu no envelope de autorização (XML puro em `dceDadosMsg`)."""
    from lxml import etree

    dados = etree.fromstring(corpo).find(".//{*}dceDadosMsg")
    assert dados is not None and len(dados)
    return dados[0]


def chave_do_envio(corpo: bytes) -> str:
    inf = dce_do_envio(corpo).find(f"{{{NS}}}infDCe")
    assert inf is not None
    return inf.attrib["Id"][3:]


def outra_chave(chave: str) -> str:
    """Chave válida no leiaute, de outra DC-e."""
    return f"{chave[:43]}{(int(chave[43]) + 1) % 10}"


def prot_dce(
    chave: str, *, cstat: str = "100", protocolo: str | None = PROTOCOLO, tp_amb: str = "2"
) -> str:
    nprot = f"<nProt>{protocolo}</nProt>" if protocolo else ""
    return (
        f'<protDCe versao="1.00"><infProt><tpAmb>{tp_amb}</tpAmb><verAplic>PR</verAplic>'
        f"<chDCe>{chave}</chDCe><dhRecbto>{DH_RECEBIMENTO}</dhRecbto>{nprot}"
        f"<digVal>YWJjZA==</digVal><cStat>{cstat}</cStat><xMotivo>Autorizado o Uso</xMotivo>"
        "</infProt></protDCe>"
    )


def ret_dce(chave: str, *, cstat: str = "100", com_protocolo: bool = True, **prot: Any) -> bytes:
    """`retDCe` (Visão Geral §5.1.2) com ou sem `protDCe`."""
    grupo = prot_dce(chave, cstat=cstat, **prot) if com_protocolo else ""
    return envelope(
        f'<retDCe xmlns="{NS}" versao="1.00"><tpAmb>2</tpAmb><verAplic>PR</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Motivo {cstat}</xMotivo><cUF>41</cUF>"
        f"<dhRecbto>{DH_RECEBIMENTO}</dhRecbto>{grupo}</retDCe>"
    )


def ret_cons_sit(
    chave: str,
    *,
    cstat: str = "100",
    com_protocolo: bool = True,
    eventos: str = "",
    crus: str = "",
    tp_amb_protocolo: str = "2",
) -> bytes:
    """`retConsSitDCe` (Visão Geral §5.2.2) com o protocolo e os `procEventoDCe` dados; `crus` vão como estão, antes deles."""
    grupo = prot_dce(chave, tp_amb=tp_amb_protocolo) if com_protocolo else ""
    # Cada evento vem no invólucro `procEventoDCe` do `consSitDCeTiposBasico_v1.00.xsd` (um `xs:any`).
    eventos = "".join(
        f'<procEventoDCe versao="1.00">{proc}</procEventoDCe>'
        for proc in re.findall(r"<procEventoDCe .*?</procEventoDCe>", eventos, flags=re.S)
    )
    return envelope(
        f'<retConsSitDCe xmlns="{NS}" versao="1.00"><tpAmb>2</tpAmb><verAplic>PR</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Situacao {cstat}</xMotivo><cUF>41</cUF>"
        f"<dhRecbto>{DH_RECEBIMENTO}</dhRecbto><chDCe>{chave}</chDCe>{grupo}{crus}{eventos}"
        "</retConsSitDCe>",
        "DCeConsulta",
    )


def ret_evento(
    chave: str,
    *,
    cstat: str = "135",
    protocolo: str | None = PROTOCOLO_EVENTO,
    tp_amb: str = "2",
    **campos: str | None,
) -> bytes:
    """`retEventoDCe` (Visão Geral §5.4.2); `campos` troca chDCe, tpEvento ou nSeqEvento (`None` omite a tag,
    o que o `TRetEvento` permite)."""
    valores = {"chDCe": chave, "tpEvento": "110111", "nSeqEvento": "1", **campos}

    def tag(nome: str) -> str:
        return "" if valores[nome] is None else f"<{nome}>{valores[nome]}</{nome}>"

    nprot = f"<nProt>{protocolo}</nProt>" if protocolo else ""
    return envelope(
        f'<retEventoDCe xmlns="{NS}" versao="1.00"><infEvento><tpAmb>{tp_amb}</tpAmb>'
        f"<verAplic>PR</verAplic><cOrgao>41</cOrgao><cStat>{cstat}</cStat><xMotivo>Evento {cstat}</xMotivo>"
        f"{tag('chDCe')}{tag('tpEvento')}"
        f"<xEvento>Cancelamento homologado</xEvento>{tag('nSeqEvento')}"
        f"<dhRegEvento>{DH_RECEBIMENTO}</dhRegEvento>{nprot}</infEvento></retEventoDCe>",
        "DCeRecepcaoEvento",
    )


async def tenant_dce(
    cliente, sessao_db, *, escopos: tuple[str, ...] = ("leitura", "emissao")
) -> dict:
    """Tenant com o A1 de teste do CNPJ assinante e chave de escopo explícito."""
    import uuid

    from app.certificates import service as certificados

    from tests.test_fase2_certificado import SENHA, gerar_pfx
    from tests.verificacao_xmldsig import certificado_der

    criado = await cliente.post(
        "/v1/tenants", json={"slug": f"dce-{uuid.uuid4().hex[:8]}", "nome": "DCe"}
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
    "CNPJ",
    "CNPJ_OUTRO",
    "CPF_DESTINATARIO",
    "CPF_REMETENTE",
    "DADOS_PESSOAIS",
    "MUNICIPIO_PR",
    "MUNICIPIO_RS",
    "NS",
    "chave_do_envio",
    "com_idempotencia",
    "dce_do_envio",
    "documento",
    "emissor",
    "envelope",
    "item",
    "ret_cons_sit",
    "ret_dce",
    "ret_evento",
    "tenant_dce",
]


def proc_evento(xml_evento: str, chave: str, **campos: Any) -> str:
    """`procEventoDCe` completo (evento gravado + retorno com chave, tipo e sequência), como a consulta o traz."""
    from lxml import etree

    retorno = etree.fromstring(ret_evento(chave, **campos)).find(f".//{{{NS}}}retEventoDCe")
    return (
        f'<procEventoDCe xmlns="{NS}" versao="1.00">'
        + etree.tostring(etree.fromstring(xml_evento.encode())).decode()
        + etree.tostring(retorno).decode()
        + "</procEventoDCe>"
    )


def proc_cancelamento(documento) -> str:
    """`procEventoDCe` de um cancelamento pedido fora daqui: evento montado e assinado para o documento gravado."""
    from datetime import UTC, datetime

    from app.certificates.cofre import CertificadoA1
    from app.dce import evento

    from tests.test_fase2_certificado import SENHA, gerar_pfx

    assinado = evento.assinar(
        evento.montar_cancelamento(
            chave=documento.chave,
            autor=evento.autor_da_dce(documento.xml_assinado.encode()),
            protocolo=PROTOCOLO,
            justificativa="cancelada em outro sistema",
            tp_amb="2",
            momento=datetime.now(UTC),
        ),
        CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode()),
    )
    return proc_evento(assinado.decode(), documento.chave)
