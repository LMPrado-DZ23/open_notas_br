"""A ação sobre documento emitido em simulação é respondida pelo simulador, venha de que rota ou tarefa vier (ONB-070).

O documento simulado é gravado com `tpAmb` 2, como o de homologação, e a rota do `/v1` não sabe distingui-lo. Quem decide
é o **registro do documento**, lido no ponto único por onde todo envelope SOAP sai (`TransporteDoTenant.enviar`); o
ambiente que o pedido informa não muda a resposta.

Critério único, pelo assunto da mensagem (a chave do evento, da consulta ou do documento transmitido):

- **assunto simulado**: evento e transmissão são respondidos pelo simulador do modelo, o mesmo do `/v2`. A consulta de
  documento sem autorização também: nada foi registrado, e o 217 do simulador é verdade. O simulador não guarda estado;
  a consulta de documento **autorizado** é recusada antes da rede, porque o 217 dele negaria a autorização gravada;
- **assunto real, ou chave que o tenant não tem**: segue ao autorizador, sem mudança. A simulação de outro tenant não é
  revelada: a chave dela é desconhecida aqui;
- **substituto e substituído de naturezas diferentes**, ou `tpAmb` 1 para documento simulado: recusa antes da rede.

Toda recusa é `CodigoErro.DOCUMENTO_DE_SIMULACAO`, com a ação que cabe.

Documento citado que não é o assunto (a NF-e do MDF-e, `refNFe`) não decide nada. A NFS-e não passa por aqui: a decisão dela
está em `app.nfse.simulada`.
"""

from __future__ import annotations

import base64
import gzip
import re
import uuid
from collections.abc import Iterator
from dataclasses import dataclass

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2.simulador import SefazSimulada
from app.contrato_v2.simulador_contingencia import autorizador_simulado
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import recusa_de_simulacao
from app.core.xml_seguro import ler_xml_externo
from app.danfe.marca_dagua import xml_do_simulador
from app.danfe.situacao import e_de_simulacao
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument
from app.nfe.entrega import recusas_da_simulacao
from app.nfe.transporte import TransporteSOAP
from notasbr.chave import PADRAO_CHAVE, forma_chave, modelo_da_chave

_PORTAL = "http://www.portalfiscal.inf.br/"
#: `Id` do grupo do documento transmitido: o prefixo do leiaute e a chave (`NFe3526...`).
_ID_DO_DOCUMENTO = re.compile(rf"[A-Za-z0-9]{{3,5}}?({PADRAO_CHAVE})")


@dataclass(frozen=True, slots=True)
class Assunto:
    """De que documento a mensagem trata."""

    chave: str
    consulta: bool = False
    #: Chave do documento que este substitui (`gSub`, `infCteSub`), ou da nota que substitui este (`chNFeRef`).
    substituicao: str | None = None
    ambiente: str = ""


def ler_assunto(corpo: bytes) -> Assunto | None:
    """O assunto do envelope; `None` na mensagem que não trata de um documento (status, distribuição por NSU)."""
    raiz = _mensagem_fiscal(corpo)
    if raiz is None:
        return None
    ambiente = raiz.findtext(".//{*}tpAmb") or ""
    evento = next(raiz.iter("{*}infEvento"), None)
    if evento is not None:
        chave = next(_chaves(evento), None)
        referida = evento.findtext("{*}detEvento/{*}chNFeRef")
        return Assunto(chave, substituicao=referida, ambiente=ambiente) if chave else None
    # Uma passada só, pelo texto da tag: a nota de 990 itens passa por aqui a cada envio.
    documento = substituida = None
    for no in _elementos(raiz):
        nome = _local(no)
        if nome.startswith(("consSit", "consCh")):
            chave = next(_chaves(no), None)
            return Assunto(chave, consulta=True, ambiente=ambiente) if chave else None
        if documento is None:
            documento = _ID_DO_DOCUMENTO.fullmatch(no.get("Id") or "")
        if substituida is None and nome.endswith("Sub"):
            substituida = next(_chaves(no), None)
    if documento is None:
        return None
    return Assunto(documento[1], substituicao=substituida, ambiente=ambiente)


def _mensagem_fiscal(corpo: bytes) -> etree._Element | None:
    """O XML fiscal do envelope: em claro na área de dados ou, na recepção compactada, GZip em Base64."""
    try:
        raiz = ler_xml_externo(corpo)
    except etree.XMLSyntaxError:
        return None
    for no in _elementos(raiz):
        ns = etree.QName(no).namespace or ""
        if not ns.startswith(_PORTAL):
            continue
        if "/wsdl/" not in ns:
            return no
        if len(no) == 0 and no.text:
            return ler_xml_externo(gzip.decompress(base64.b64decode(no.text)))
    return None


def _elementos(raiz: etree._Element) -> Iterator[etree._Element]:
    return raiz.iter("{*}*")


def _local(no: etree._Element) -> str:
    """O nome local, sem montar um `QName` por elemento."""
    return str(no.tag).rpartition("}")[2]


def _chaves(pai: etree._Element) -> Iterator[str]:
    """As chaves nos filhos `ch*` diretos (`chNFe`, `chCTe`, `chCte`...)."""
    for filho in pai.iterchildren("{*}*"):
        texto = (filho.text or "").strip()
        if _local(filho).startswith("ch") and forma_chave(texto):
            yield texto


async def simulador_do_assunto(
    sessao: AsyncSession, tenant_id: uuid.UUID, corpo: bytes
) -> TransporteSOAP | None:
    """O simulador que responde a esta mensagem; `None` quando ela vai ao autorizador. Recusa o que não pode ir a nenhum."""
    assunto = ler_assunto(corpo)
    if assunto is None:
        return None
    with sessao.no_autoflush:
        documento = await _documento(sessao, tenant_id, assunto.chave)
        simulado = documento is not None and await documento_simulado(sessao, documento)
        if assunto.substituicao is not None:
            outro = await _documento(sessao, tenant_id, assunto.substituicao)
            if outro is not None and await documento_simulado(sessao, outro) != simulado:
                raise recusa_de_simulacao(
                    "um documento de simulação e um real não se substituem: a troca só vale entre documentos do "
                    "mesmo ambiente",
                    "use como substituto e substituído documentos emitidos no mesmo ambiente",
                )
        if documento is None or not simulado:
            return None
        if assunto.ambiente == tp_amb(AmbienteFiscal.PRODUCAO):
            raise recusa_de_simulacao(
                "o documento foi emitido em simulação; o pedido informou produção",
                "repita sem informar produção: o ambiente é o do documento",
            )
        if assunto.consulta and documento.xml_autorizado:
            raise recusa_de_simulacao(
                "o documento foi autorizado em simulação, e nenhum autorizador o conhece",
                await _onde_consultar(sessao, documento),
            )
        modelo = modelo_da_chave(assunto.chave)
        if modelo in ("55", "65"):
            return SefazSimulada(recusas=await recusas_da_simulacao(sessao, documento.id))
        return autorizador_simulado(modelo)


async def _documento(
    sessao: AsyncSession, tenant_id: uuid.UUID, chave: str
) -> FiscalDocument | None:
    documento: FiscalDocument | None = await sessao.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant_id, FiscalDocument.chave == chave
        )
    )
    return documento


async def documento_simulado(sessao: AsyncSession, documento: FiscalDocument) -> bool:
    """O registro do `/v2` diz; sem ele, o protocolo gravado (o mesmo critério da faixa do impresso)."""
    registrado = await e_de_simulacao(sessao, documento)
    if registrado is not None:
        return registrado
    return xml_do_simulador((documento.xml_autorizado or "").encode())


async def _onde_consultar(sessao: AsyncSession, documento: FiscalDocument) -> str:
    registro = await sessao.scalar(
        select(DocumentoV2)
        .where(
            DocumentoV2.tenant_id == documento.tenant_id,
            DocumentoV2.fiscal_document_id == documento.id,
        )
        .limit(1)
    )
    if registro is None:
        return "a situação do documento simulado é a que está gravada aqui"
    return f"leia a situação gravada em GET /v2/{registro.modelo}/documentos/{registro.referencia}"


__all__ = ["Assunto", "documento_simulado", "ler_assunto", "simulador_do_assunto"]
