"""Aplicação local do resultado de consulta de CT-e/MDF-e.

Este módulo não abre conexão, não carrega certificado e não transmite. Ele é a fronteira
de persistência para o dia em que uma consulta por chave devolver um ``protCTe`` ou
``protMDFe``. Separar a aplicação do retorno do transporte permite testar o caminho de
reconciliação hoje, com respostas sanitizadas/sintéticas, sem tocar a SEFAZ.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ambiente import ambiente_fiscal
from app.core.rejeicoes import CSTAT_NAO_CONSTA
from app.core.retorno_de_evento import EM_VOO, RESERVA_DA_EMISSAO
from app.cte.substituicao import gravar_substituicao
from app.db.documento_travado import reler_com_trava
from app.db.models.invoice import FiscalDocument
from app.nfe.reconciliacao import CSTAT_ENCERRADO, anotar_consulta, consulta_registra


class DocumentoNaoEncontrado(Exception):
    """A chave não pertence ao tenant, ao tipo de documento e ao ambiente informados."""


class RetornoInconsistente(Exception):
    """O retorno diz autorizado, mas não traz prova suficiente para persistir autorização."""


@dataclass(frozen=True, slots=True)
class ResultadoReconciliacaoLocal:
    tenant_id: uuid.UUID
    documento_id: uuid.UUID
    tipo_documento: str
    chave: str
    cstat: str
    motivo: str | None
    autorizada: bool
    protocolo: str | None
    xml_autorizado: bytes | None


def _resultado(
    *,
    tenant_id: uuid.UUID,
    documento: FiscalDocument,
    tipo_documento: str,
    chave: str,
    cstat: str,
    motivo: str | None,
    autorizada: bool,
    protocolo: str | None,
    xml_autorizado: bytes | None,
) -> ResultadoReconciliacaoLocal:
    """Constrói a saída local em um único ponto para os dois caminhos de retorno."""
    return ResultadoReconciliacaoLocal(
        tenant_id=tenant_id,
        documento_id=documento.id,
        tipo_documento=tipo_documento,
        chave=chave,
        cstat=cstat,
        motivo=motivo,
        autorizada=autorizada,
        protocolo=protocolo,
        xml_autorizado=xml_autorizado,
    )


async def aplicar_retorno(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    tipo_documento: str,
    chave: str,
    ambiente: str,
    retorno: Any,
    montar_proc: Callable[[bytes, bytes], bytes],
    validar_proc: Callable[[bytes], None],
) -> ResultadoReconciliacaoLocal:
    """Aplica um retorno já obtido, sem fazer qualquer chamada externa.

    O filtro de tenant, modelo e ambiente (o `tpAmb` consultado) é obrigatório: o que um ambiente responde não fala do
    documento do outro. A chave do protocolo também precisa coincidir
    com a consultada; isso impede gravar prova de outro documento em um ``SEM_CONF``.
    """
    # A consulta já voltou: daqui até o commit a linha fica travada, e a autorização que outra transação gravou
    # enquanto a rede respondia é vista aqui, não sobrescrita.
    documento = await reler_com_trava(
        sessao,
        tenant_id,
        FiscalDocument.tipo_documento == tipo_documento,
        FiscalDocument.chave == chave,
        FiscalDocument.ambiente == ambiente_fiscal(ambiente),
    )
    if documento is None:
        raise DocumentoNaoEncontrado(chave)

    chave_retorno = getattr(retorno, "chave", None)
    if chave_retorno and chave_retorno != chave:
        raise RetornoInconsistente("retorno de consulta pertence a outra chave")

    consultado = str(getattr(retorno, "cstat_consulta", ""))
    encerrada = consultado in CSTAT_ENCERRADO
    motivo = getattr(retorno, "motivo_consulta" if encerrada else "motivo", None)
    # Só o XML é prova aqui: a autorização grava XML e protocolo juntos, e protocolo sem XML é de rejeição que
    # veio com `nProt` (a emissão já gravou o protocolo de qualquer resposta). Esse documento pode ser atualizado.
    if documento.xml_autorizado is not None:
        protocolo_retorno = getattr(retorno, "protocolo", None)
        if not (encerrada or getattr(retorno, "autorizada", False)):
            raise RetornoInconsistente("documento já autorizado não pode ser degradado")
        if protocolo_retorno != documento.protocolo and not (encerrada and not protocolo_retorno):
            raise RetornoInconsistente("protocolo divergente da prova persistida")
        xml_existente = documento.xml_autorizado.encode("utf-8")
        anotou = anotar_consulta(documento, consultado)
        listados = getattr(retorno, "substituicoes", ())
        if await gravar_substituicao(sessao, documento, listados) or anotou:
            await sessao.commit()
        return _resultado(
            tenant_id=tenant_id,
            documento=documento,
            tipo_documento=tipo_documento,
            chave=chave,
            cstat=consultado if encerrada else retorno.cstat,
            motivo=motivo,
            autorizada=not encerrada,
            protocolo=documento.protocolo,
            xml_autorizado=xml_existente,
        )

    protocolo_xml = getattr(retorno, "protocolo_xml", None)
    xml_autorizado: bytes | None = None
    if getattr(retorno, "autorizada", False):
        if (
            not protocolo_xml
            or not documento.xml_assinado
            or not getattr(retorno, "protocolo", None)
        ):
            raise RetornoInconsistente(
                "retorno autorizado sem protocolo XML, protocolo ou XML assinado"
            )
        xml_autorizado = montar_proc(documento.xml_assinado.encode("utf-8"), protocolo_xml)
        validar_proc(xml_autorizado)

    # "Não consta" com o envio ainda na rede é a fotografia de antes da chegada: gravá-lo liberaria o reenvio.
    na_rede = (
        str(retorno.cstat) == CSTAT_NAO_CONSTA
        and documento.mensagem_status == EM_VOO
        and documento.updated_at > datetime.now(UTC) - RESERVA_DA_EMISSAO
    )
    if xml_autorizado or (not na_rede and consulta_registra(tipo_documento, str(retorno.cstat))):
        documento.codigo_status = "AUTORIZADA" if xml_autorizado else str(retorno.cstat)[:10]
        documento.mensagem_status = (getattr(retorno, "motivo", None) or "")[:500] or None
    if xml_autorizado:
        documento.protocolo = retorno.protocolo
        documento.xml_autorizado = xml_autorizado.decode("utf-8")
        anotar_consulta(documento, consultado)
        await gravar_substituicao(sessao, documento, getattr(retorno, "substituicoes", ()))
    await sessao.commit()

    return _resultado(
        tenant_id=tenant_id,
        documento=documento,
        tipo_documento=tipo_documento,
        chave=chave,
        cstat=consultado if encerrada else retorno.cstat,
        motivo=motivo,
        autorizada=xml_autorizado is not None and not encerrada,
        protocolo=retorno.protocolo if xml_autorizado else None,
        xml_autorizado=xml_autorizado,
    )


__all__ = [
    "DocumentoNaoEncontrado",
    "ResultadoReconciliacaoLocal",
    "RetornoInconsistente",
    "aplicar_retorno",
]
