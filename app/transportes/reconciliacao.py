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

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ambiente import ambiente_fiscal
from app.core.rejeicoes import CSTAT_NAO_CONSTA
from app.core.retorno_de_evento import EM_VOO, RESERVA_DA_EMISSAO
from app.cte.consulta_situacao import EVENTO_SUBSTITUICAO
from app.db.documento_travado import reler_com_trava
from app.db.models.invoice import FiscalDocument
from app.nfe.reconciliacao import (
    CSTAT_ENCERRADO,
    MOTIVO_A_CONFIRMAR,
    anotar_consulta,
    autorizacao_vigente,
    consulta_registra,
    foi_cancelada,
    marca_da_consulta,
    retirar_marca,
)
from app.nfe.trilha_da_consulta import ORIGEM_INTERNA, Origem, cancelado_pela_consulta
from app.transportes import eventos_da_consulta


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
    cancelada: bool = False
    #: A consulta provou que outro documento o substituiu (240140).
    substituida: bool = False

    @property
    def desfecho_da_confirmacao(self) -> str:
        """O resultado que a confirmação pedida pelo emitente deixa na trilha."""
        if self.cancelada:
            return "cancelada"
        if self.substituida:
            return "substituida"
        return "marca_retirada" if self.autorizada else "marca_mantida"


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
    cancelada: bool = False,
    substituida: bool = False,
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
        cancelada=cancelada,
        substituida=substituida,
    )


async def marca_a_confirmar(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, tipo_documento: str, chave: str, ambiente: str
) -> tuple[str, str] | None:
    """O sinal que uma consulta deixou no documento, lido antes da rede; `None` se não há o que confirmar."""
    documento = await sessao.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant_id,
            FiscalDocument.tipo_documento == tipo_documento,
            FiscalDocument.chave == chave,
            FiscalDocument.ambiente == ambiente_fiscal(ambiente),
        )
    )
    if documento is None:
        raise DocumentoNaoEncontrado(chave)
    return marca_da_consulta(documento) if autorizacao_vigente(documento) else None


async def _levar_cancelamento(
    sessao: AsyncSession,
    documento: FiscalDocument,
    gravados: eventos_da_consulta.Gravados,
    origem: Origem,
) -> None:
    """O cancelamento que esta consulta gravou chega ao registro do `/v2`, com aviso, e à trilha. O documento já está
    travado: registro e trilha vêm depois dele, nessa ordem, como na NF-e (`evento_servico.aplicar_consulta`)."""
    if gravados.cancelamento is None:
        return
    # Importado na chamada: o `/v2` depende deste módulo.
    from app.api.v2.transportes import registro_acompanha_cancelamento

    await registro_acompanha_cancelamento(sessao, documento)
    await cancelado_pela_consulta(sessao, documento, gravados.cancelamento, origem)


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
    marca: tuple[str, str] | None = None,
    origem: Origem = ORIGEM_INTERNA,
) -> ResultadoReconciliacaoLocal:
    """Aplica um retorno já obtido, sem fazer qualquer chamada externa.

    O filtro de tenant, modelo e ambiente (o `tpAmb` consultado) é obrigatório: o que um ambiente responde não fala do
    documento do outro. A chave do protocolo também precisa coincidir
    com a consultada; isso impede gravar prova de outro documento em um ``SEM_CONF``.

    `marca` só vem na confirmação pedida pelo emitente (`marca_a_confirmar`, lida antes da rede): `retirar_marca` diz quando ela
    sai. Se fica, o resultado traz o `cStat` dela e `autorizada=False`.

    `origem` é quem perguntou e por qual rota, para a trilha do cancelamento que a consulta achar.
    """
    encerramentos = getattr(retorno, "encerramentos", ())
    if encerramentos:
        await eventos_da_consulta.travar_cancelamento(sessao, tenant_id, tipo_documento, chave)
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
        gravados = await eventos_da_consulta.gravar_eventos(sessao, documento, encerramentos)
        await _levar_cancelamento(sessao, documento, gravados, origem)
        anotou = anotar_consulta(documento, consultado)
        retirar_marca(
            documento,
            marca,
            cstat=consultado,
            protocolo=protocolo_retorno,
            encerramento_listado=bool(encerramentos),
        )
        # A marca retirada é confirmada com a linha da trilha, por quem pediu.
        if gravados.provados or anotou:
            await sessao.commit()
        cancelada = foi_cancelada(documento)
        substituida = EVENTO_SUBSTITUICAO in gravados.provados
        mantida = marca_da_consulta(documento) if marca is not None and not cancelada else None
        a_confirmar = mantida[0] if mantida and not substituida else None
        return _resultado(
            tenant_id=tenant_id,
            documento=documento,
            tipo_documento=tipo_documento,
            chave=chave,
            cstat=a_confirmar or (consultado if encerrada else retorno.cstat),
            motivo=MOTIVO_A_CONFIRMAR if a_confirmar else motivo,
            autorizada=not (encerrada or cancelada or mantida),
            cancelada=cancelada,
            substituida=substituida,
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
        gravados = await eventos_da_consulta.gravar_eventos(sessao, documento, encerramentos)
        anotar_consulta(documento, consultado)
        await _levar_cancelamento(sessao, documento, gravados, origem)
    await sessao.commit()

    return _resultado(
        tenant_id=tenant_id,
        documento=documento,
        tipo_documento=tipo_documento,
        chave=chave,
        cstat=consultado if encerrada else retorno.cstat,
        motivo=motivo,
        autorizada=xml_autorizado is not None and not encerrada and not foi_cancelada(documento),
        protocolo=retorno.protocolo if xml_autorizado else None,
        xml_autorizado=xml_autorizado,
    )


__all__ = [
    "DocumentoNaoEncontrado",
    "ResultadoReconciliacaoLocal",
    "RetornoInconsistente",
    "aplicar_retorno",
    "marca_a_confirmar",
]
