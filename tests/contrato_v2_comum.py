"""Pedidos e helpers do contrato v2 (ONB-NNN), compartilhados pelos testes do `/v2`."""

from __future__ import annotations

import copy
import uuid
from datetime import UTC, datetime, timedelta, timezone

from app.contrato_v2.complementos import (
    ComplementosDoDestinatario,
    ComplementosDoDocumento,
    ComplementosDoItem,
    EmitenteV2In,
)
from app.contrato_v2.numeracao import CAMPOS_SEMPRE_NO_HASH
from app.nfe.pedido import EmitenteIn
from httpx import Response
from lxml import etree
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

EMITENTE = {
    "cnpj": "11222333000181",
    "nome": "Emitente Teste",
    "ie": "1234567890",
    "crt": "3",
    "logradouro": "Rua A",
    "numero": "1",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000",
}
DESTINATARIO = {
    "documento": "11144477735",
    "indIEDest": "9",
    "nome": "Consumidor Teste",
    "logradouro": "Rua B",
    "numero": "2",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000",
}


def referencia() -> str:
    return uuid.uuid4().hex


async def envelhecer_envios(sessao: AsyncSession) -> None:
    """O último envio de cada evento foi há mais de dez minutos (quem chama confirma a transação)."""
    for tabela in ("nfe_eventos", "eventos_recebido"):
        await sessao.execute(
            text(f"UPDATE {tabela} SET ultimo_envio_em = ultimo_envio_em - interval '11 minutes'")
        )


def sem_campos_comuns(dados: dict) -> dict:
    """O `model_dump` do pedido como era antes de `app.contrato_v2.complementos`: tira os campos, que estão ausentes."""
    novos_do_emitente = set(EmitenteV2In.model_fields) - set(EmitenteIn.model_fields)
    for parte, campos in (
        (dados, {*ComplementosDoDocumento.model_fields, "cana", "cIndOp"} - CAMPOS_SEMPRE_NO_HASH),
        (dados["emitente"], novos_do_emitente),
        (dados["destinatario"], ComplementosDoDestinatario.model_fields),
        (dados["total"], {"retTrib"}),
        *(
            (i, {*ComplementosDoItem.model_fields, "infProdNFF"} - CAMPOS_SEMPRE_NO_HASH)
            for i in dados["itens"]
        ),
    ):
        for campo in campos:
            assert parte.pop(campo) is None
    return dados


def item(**extra) -> dict:
    """Item de R$ 100,00 com ICMS 17%, PIS 1,65% e COFINS 7,6%, calculados como o DZ23 manda."""
    base = {
        "cProd": "SKU1",
        "xProd": "Produto",
        "NCM": "22030000",
        "CFOP": "5102",
        "uCom": "UN",
        "qCom_dec": "2.0000",
        "vUnCom_cents": 5000,
        "vProd_cents": 10000,
        "indTot": "1",
        "ICMS": {
            "orig": "0",
            "CST": "00",
            "modBC": "3",
            "vBC_cents": 10000,
            "pICMS_ppm": 170000,
            "vICMS_cents": 1700,
        },
        "PIS": {"CST": "01", "vBC_cents": 10000, "pPIS_ppm": 16500, "vPIS_cents": 165},
        "COFINS": {"CST": "01", "vBC_cents": 10000, "pCOFINS_ppm": 76000, "vCOFINS_cents": 760},
    }
    base.update(extra)
    return base


def totais(itens: list[dict]) -> dict:
    def soma(f):
        return sum(f(i) or 0 for i in itens)

    v_prod = soma(lambda i: i["vProd_cents"])
    v_desc = soma(lambda i: i.get("vDesc_cents", 0))
    return {
        "vBC_cents": soma(lambda i: i["ICMS"].get("vBC_cents")),
        "vICMS_cents": soma(lambda i: i["ICMS"].get("vICMS_cents")),
        "vProd_cents": v_prod,
        "vDesc_cents": v_desc,
        "vPIS_cents": soma(lambda i: i["PIS"].get("vPIS_cents")),
        "vCOFINS_cents": soma(lambda i: i["COFINS"].get("vCOFINS_cents")),
        "vNF_cents": v_prod - v_desc,
    }


#: O que o pedido v2 exige que o emissor declare, além dos itens e das partes.
IDE_DECLARADO = {
    "natOp": "VENDA DE MERCADORIA",
    "tpNF": "1",
    "finNFe": "1",
    "indFinal": "1",
    "indPres": "1",
}


def dinheiro(centavos: int) -> dict:
    return {"detPag": [{"tPag": "01", "vPag_cents": centavos}]}


def pedido(*, ambiente: str = "simulacao", itens: list[dict] | None = None, **extra) -> dict:
    itens = itens if itens is not None else [item()]
    corpo = {
        "referencia": referencia(),
        "ambiente": ambiente,
        "calculo": {
            "id": str(uuid.uuid4()),
            "motor": "fiscal-engine:v1",
            "arredondamento": "nbr5891-half-even-v1",
        },
        **IDE_DECLARADO,
        "transp": {"modFrete": "9"},
        "emitente": copy.deepcopy(EMITENTE),
        "destinatario": copy.deepcopy(DESTINATARIO),
        "itens": itens,
        "total": totais(itens),
    }
    corpo.update(extra)
    corpo.setdefault("pag", dinheiro(corpo["total"]["vNF_cents"]))
    return corpo


def pedido_nfce(**extra) -> dict:
    return pedido(
        nfce={
            "url_qrcode": "https://nfewebhomolog.sefaz.go.gov.br/nfeweb/sites/nfce/danfeNFCe",
            "url_consulta": "www.sefaz.go.gov.br/nfce/consulta",
        },
        **extra,
    )


def cabecalho(base: dict, corpo: dict) -> dict:
    return {**base, "Idempotency-Key": corpo["referencia"]}


NS = "http://www.portalfiscal.inf.br/nfe"
NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"
#: Agora, no fuso de Brasília: o prazo de 24 h do cancelamento conta a partir do `dhRecbto`.
DH = datetime.now(UTC).astimezone(timezone(timedelta(hours=-3))).isoformat(timespec="seconds")


#: O que a falha mostra da resposta. Fora ficam a chave, a prova e o que o pedido trouxe de pessoas.
CAMPOS_DA_FALHA = (
    "estado",
    "codigo",
    "title",
    "detail",
    "origem",
    "pode_ter_sido_processada",
    "rejeicao",
)


def exigir_estado(resposta: Response, estado: str) -> None:
    """A emissão respondeu `estado`; senão, a falha diz o status HTTP e a recusa que veio no lugar."""
    corpo = resposta.json()
    visto = {campo: corpo[campo] for campo in CAMPOS_DA_FALHA if campo in corpo}
    assert corpo.get("estado") == estado, f"esperado {estado}; HTTP {resposta.status_code}: {visto}"


def _envelope(conteudo: str) -> bytes:
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        + conteudo.encode()
        + b"</soap:Body></soap:Envelope>"
    )


def prot_nfe(
    chave: str, digest: str, *, nprot: str = "152260000000001", completo: bool = True
) -> str:
    """`protNFe` no leiaute 4.00. `completo=False` devolve `tpAmb` de produção: passa no XSD, mas não é prova
    de homologação (ONB-031)."""
    tp_amb = "2" if completo else "1"
    protocolo = f"<nProt>{nprot}</nProt>" if nprot else ""
    return (
        f'<protNFe versao="4.00"><infProt><tpAmb>{tp_amb}</tpAmb><verAplic>SVRS</verAplic>'
        f"<chNFe>{chave}</chNFe><dhRecbto>{DH}</dhRecbto>{protocolo}"
        f"<digVal>{digest}</digVal><cStat>100</cStat>"
        "<xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe>"
    )


def resposta_homologacao(corpo_enviado: bytes) -> bytes:
    """`retEnviNFe` autorizando a NF-e enviada, com prova completa (homologação)."""
    raiz = etree.fromstring(corpo_enviado)
    chave = raiz.find(f".//{{{NS}}}infNFe").attrib["Id"][3:]
    digest = raiz.findtext(f".//{{{NS_DSIG}}}DigestValue")
    return _envelope(
        f'<retEnviNFe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<cStat>104</cStat><xMotivo>Lote processado</xMotivo><cUF>52</cUF><dhRecbto>{DH}</dhRecbto>"
        f"{prot_nfe(chave, digest)}</retEnviNFe>"
    )


def ret_evento(
    chave: str,
    *,
    tipo: str = "110111",
    sequencia: int = 1,
    nprot: str | None = None,
    registrado_em: str = DH,
) -> str:
    """`retEvento` como o autorizador devolve. `nprot=None` = retorno sem protocolo (sem prova)."""
    protocolo = f"<nProt>{nprot}</nProt>" if nprot else ""
    return (
        '<retEvento versao="1.00"><infEvento><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        "<cOrgao>52</cOrgao><cStat>135</cStat><xMotivo>Evento registrado e vinculado a NF-e</xMotivo>"
        f"<chNFe>{chave}</chNFe><tpEvento>{tipo}</tpEvento><nSeqEvento>{sequencia}</nSeqEvento>"
        f"<dhRegEvento>{registrado_em}</dhRegEvento>{protocolo}</infEvento></retEvento>"
    )


def situacao(
    chave: str, *, cstat: str = "100", protocolo: str = "", eventos: tuple[str, ...] = ()
) -> bytes:
    """`retConsSitNFe` com o `protNFe` e os `procEventoNFe` dados (strings já montadas)."""
    procs = "".join(f'<procEventoNFe versao="1.00">{e}</procEventoNFe>' for e in eventos)
    return _envelope(
        f'<retConsSitNFe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>Situacao</xMotivo><cUF>52</cUF><dhRecbto>{DH}</dhRecbto>"
        f"<chNFe>{chave}</chNFe>{protocolo}{procs}</retConsSitNFe>"
    )


def evento_enviado(corpo_enviado: bytes) -> str:
    """O `evento` assinado que saiu no `envEvento`, como o autorizador o devolveria na consulta."""
    evento = etree.fromstring(corpo_enviado).find(f".//{{{NS}}}evento")
    return etree.tostring(evento, encoding="unicode")
