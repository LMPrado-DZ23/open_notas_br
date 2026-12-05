"""Reconciliação de documento sem confirmação: perguntar antes de reenviar.

Fluxo que este módulo fecha (o item mais caro da F1):

1. o envio da NF-e estourou o tempo e o documento ficou em `SEM_CONF`;
2. reenviar às cegas pode duplicar (a SEFAZ talvez tenha autorizado);
3. então **consulta-se a chave**: `100/150` → recupera protocolo e monta o `procNFe` a partir do XML assinado
   que já está guardado; `217` → a chave não existe, o documento nunca foi autorizado e o número pode ser
   reutilizado/reemitido; qualquer outro `cStat` → registra o motivo e mantém o estado.

Regra A5 respeitada por construção: o documento só vira autorizado quando a consulta traz `protNFe`. Sem
protocolo não há autorização — nem otimismo.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.nfe.consulta import (
    CSTAT_NAO_CONSTA,
    SituacaoNFe,
    interpretar_retorno,
    modelo_da_chave,
    montar_consSitNFe,
    validar_pedido,
    validar_retorno,
)
from app.nfe.nfeproc_verificacao import NfeProcInvalido, verificar_nfeproc
from app.nfe.recibo import ResultadoRecibo
from app.nfe.transporte import ClienteSefaz, TransporteSOAP

NS = "http://www.portalfiscal.inf.br/nfe"


class DocumentoNaoEncontrado(Exception):
    """A chave não pertence a documento deste tenant."""


@dataclass(frozen=True, slots=True)
class ResultadoReconciliacao:
    chave: str
    cstat: str
    motivo: str | None
    autorizada: bool
    protocolo: str | None
    xml_autorizado: bytes | None
    documento_id: uuid.UUID


def montar_procnfe(nfe_assinada: bytes, protocolo_xml: bytes) -> bytes:
    """`nfeProc` = NFe assinada + `protNFe` da consulta, com a versão do leiaute."""
    raiz = etree.Element(f"{{{NS}}}nfeProc", nsmap={None: NS}, versao="4.00")
    raiz.append(etree.fromstring(nfe_assinada))
    raiz.append(etree.fromstring(protocolo_xml))
    return etree.tostring(raiz, encoding="utf-8", xml_declaration=True)


async def reconciliar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    chave: str,
    transporte: TransporteSOAP,
    url: str,
    ambiente: str = "2",
    modelo_esperado: str = "55",
) -> ResultadoReconciliacao:
    """Consulta a situação da chave e atualiza o documento.

    O certificado não é parâmetro porque a consulta de situação **não é assinada** pelo leiaute: quem assina é
    a autorização. Manter o parâmetro aqui só criaria a impressão de que a assinatura é usada.
    """
    if modelo_da_chave(chave) != modelo_esperado:
        raise DocumentoNaoEncontrado(chave)
    tipo_esperado = {
        "55": TipoDocumento.NFE,
        "65": TipoDocumento.NFCE,
    }.get(modelo_esperado)
    if tipo_esperado is None:
        raise ValueError(f"modelo fiscal não suportado para reconciliação: {modelo_esperado!r}")

    documento = await sessao.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.chave == chave,
            FiscalDocument.tipo_documento == tipo_esperado,
        )
    )
    if documento is None:
        raise DocumentoNaoEncontrado(chave)

    pedido = montar_consSitNFe(chave=chave, ambiente=ambiente)
    validar_pedido(pedido)

    resposta = await ClienteSefaz(transporte).chamar(url=url, xml_fiscal=pedido)
    validar_retorno(resposta.xml_fiscal)
    situacao: SituacaoNFe = interpretar_retorno(resposta.xml_fiscal)
    if situacao.chave != chave:
        raise ValueError("resposta de consulta pertence a outra chave")
    if situacao.protocolo_xml:
        protocolo_raiz = etree.fromstring(situacao.protocolo_xml)
        protocolo_chave = protocolo_raiz.findtext(f".//{{{NS}}}chNFe")
        if protocolo_chave != chave:
            raise ValueError("protocolo de consulta pertence a outra chave")

    xml_autorizado: bytes | None = None
    if situacao.autorizada and situacao.protocolo_xml and documento.xml_assinado:
        candidato = montar_procnfe(
            documento.xml_assinado.encode("utf-8"), situacao.protocolo_xml
        )
        xml_autorizado = verificar_nfeproc(
            candidato,
            chave_esperada=chave,
            tp_amb_esperado=ambiente,
        ).xml_original

    documento.codigo_status = (
        "AUTORIZADA"
        if xml_autorizado
        else ("NAO_CONSTA" if situacao.cstat == CSTAT_NAO_CONSTA else situacao.cstat[:10])
    )
    documento.mensagem_status = (situacao.motivo or "")[:500] or None
    if xml_autorizado:
        documento.protocolo = situacao.protocolo
        documento.xml_autorizado = xml_autorizado.decode("utf-8")
    await sessao.commit()

    return ResultadoReconciliacao(
        chave=chave,
        cstat=situacao.cstat,
        motivo=situacao.motivo,
        autorizada=xml_autorizado is not None,
        protocolo=situacao.protocolo if xml_autorizado else None,
        xml_autorizado=xml_autorizado,
        documento_id=documento.id,
    )


__all__ = [
    "DocumentoNaoEncontrado",
    "ResultadoReconciliacao",
    "aplicar_recibo",
    "montar_procnfe",
    "reconciliar",
]


async def aplicar_recibo(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, resultado: ResultadoRecibo
) -> list[uuid.UUID]:
    """Aplica o desfecho de um lote assíncrono aos documentos do tenant.

    Só atualiza chave que pertence ao tenant — o retorno da SEFAZ pode trazer chaves de outros emitentes
    quando o recibo é de lote compartilhado, e gravar isso seria escrever documento alheio.

    Devolve os ids dos documentos que passaram a autorizados.
    """
    autorizados: list[uuid.UUID] = []
    for item in resultado.resultados:
        documento = await sessao.scalar(
            select(FiscalDocument).where(
                FiscalDocument.tenant_id == tenant_id,
                FiscalDocument.chave == item.chave,
            )
        )
        if documento is None:
            continue

        xml_autorizado: bytes | None = None
        if item.autorizada and item.protocolo_xml and documento.xml_assinado:
            candidato = montar_procnfe(
                documento.xml_assinado.encode("utf-8"), item.protocolo_xml
            )
            try:
                xml_autorizado = verificar_nfeproc(
                    candidato,
                    chave_esperada=item.chave,
                    tp_amb_esperado=(
                        "2" if documento.ambiente == AmbienteFiscal.HOMOLOGACAO else "1"
                    ),
                ).xml_original
            except NfeProcInvalido:
                # Um item inválido do lote não pode alterar o documento nem virar
                # autorização por confiança no cStat do retorno.
                continue

        documento.codigo_status = (
            "AUTORIZADA" if xml_autorizado else (item.cstat[:10] if item.cstat else None)
        )
        documento.mensagem_status = (item.motivo or "")[:500] or None
        if xml_autorizado:
            documento.protocolo = item.protocolo
            documento.xml_autorizado = xml_autorizado.decode("utf-8")
            autorizados.append(documento.id)

    await sessao.commit()
    return autorizados
