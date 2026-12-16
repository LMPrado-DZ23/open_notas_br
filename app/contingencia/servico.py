"""Estado da regularização de cada documento emitido em contingência (`documentos_contingencia`).

Sempre por tenant + chave: nenhuma consulta procura chave global (isolamento entre tenants). A linha nasce junto
com o documento — no mesmo commit — para não existir documento em contingência sem prazo registrado.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contingencia import regras
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.contingencia import (
    STATUS_AUTORIZADA,
    STATUS_EPEC_RECUSADO,
    STATUS_PENDENTE,
    STATUS_REJEITADA,
    STATUS_SEM_CONFIRMACAO,
    DocumentoContingencia,
)
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz


class ContingenciaOut(BaseModel):
    """Estado da contingência de um documento. `status=autorizada` só existe com protocolo no documento."""

    #: CNPJ alfanumérico nas posições 7 a 20 (NT Conjunta 2025.001), como a chave da NF3e.
    chave: str = Field(min_length=44, max_length=44, pattern=r"^[0-9]{6}[A-Z0-9]{12}[0-9]{26}$")
    modelo: str
    tp_emis: str = Field(description="tpEmis do XML (faz parte da chave de acesso)")
    modalidade: str = Field(description="SVC-AN, SVC-RS, SVC-SP, EPEC, FS-DA ou off-line")
    autorizador: str = Field(
        description="quem autoriza: a SVC, ou `normal` (transmissão posterior)"
    )
    status: str = Field(
        description="pendente, autorizada, rejeitada, sem_confirmacao ou epec_recusado"
    )
    dh_cont: datetime | None = None
    justificativa: str | None = None
    emitido_em: datetime
    prazo_transmissao: datetime | None = Field(
        default=None, description="limite do manual para chegar ao autorizador normal"
    )
    prazo_regra: str = ""
    fora_do_prazo: bool = False
    tentativas: int = 0
    ultimo_cstat: str | None = None
    ultimo_motivo: str | None = None
    transmitido_em: datetime | None = None
    autorizado_em: datetime | None = None
    epec_cstat: str | None = None
    epec_motivo: str | None = None
    epec_protocolo: str | None = None
    epec_registrado_em: datetime | None = None
    fonte: str = Field(default="", description="seção do manual oficial da modalidade")


async def url_do_servico(
    sessao: AsyncSession, *, uf: str, modelo: str, ambiente: str, servico: ServicoSefaz, rotulo: str
) -> str:
    """Endpoint da tabela oficial (`webservices_sefaz`); sem linha, 501 `TRANSMISSAO_NAO_DISPONIVEL`."""
    url: str | None = await sessao.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.modelo == modelo,
            WebserviceSefaz.ambiente == ambiente,
            WebserviceSefaz.servico == servico,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de {rotulo} para {uf.upper()} (modelo {modelo}, tpAmb {ambiente})",
        )
    return url


def para_saida(linha: DocumentoContingencia, *, agora: datetime | None = None) -> ContingenciaOut:
    """Contrato estável da linha; `fora_do_prazo` é calculado na hora, nunca gravado."""
    regra = regras.modalidade(linha.modelo, linha.tp_emis)
    momento = agora or datetime.now(UTC)
    fora = (
        linha.status != STATUS_AUTORIZADA
        and linha.prazo_transmissao is not None
        and momento > linha.prazo_transmissao
    )
    return ContingenciaOut(
        chave=linha.chave,
        modelo=linha.modelo,
        tp_emis=linha.tp_emis,
        modalidade=regra.nome,
        autorizador=linha.autorizador,
        status=linha.status,
        dh_cont=linha.dh_cont,
        justificativa=linha.justificativa,
        emitido_em=linha.emitido_em,
        prazo_transmissao=linha.prazo_transmissao,
        prazo_regra=regra.prazo_regra,
        fora_do_prazo=fora,
        tentativas=linha.tentativas,
        ultimo_cstat=linha.ultimo_cstat,
        ultimo_motivo=linha.ultimo_motivo,
        transmitido_em=linha.transmitido_em,
        autorizado_em=linha.autorizado_em,
        epec_cstat=linha.epec_cstat,
        epec_motivo=linha.epec_motivo,
        epec_protocolo=linha.epec_protocolo,
        epec_registrado_em=linha.epec_registrado_em,
        fonte=regra.fonte,
    )


def registrar(
    sessao: AsyncSession,
    *,
    documento: FiscalDocument,
    modelo: str,
    tp_emis: str,
    uf: str,
    ambiente: str,
    emitido_em: datetime,
    autorizador: str = regras.AUTORIZADOR_NORMAL,
    dh_cont: datetime | None = None,
    justificativa: str | None = None,
) -> DocumentoContingencia:
    """Cria a linha do documento (sem commit: o chamador grava junto com o documento)."""
    regras.modalidade(modelo, tp_emis)  # recusa combinação que o manual não prevê
    linha = DocumentoContingencia(
        tenant_id=documento.tenant_id,
        fiscal_document_id=documento.id,
        modelo=modelo,
        chave=documento.chave or "",
        tp_emis=tp_emis,
        uf=uf.upper(),
        ambiente=ambiente,
        autorizador=autorizador,
        dh_cont=dh_cont,
        justificativa=justificativa,
        emitido_em=emitido_em,
        prazo_transmissao=regras.prazo_de(modelo, tp_emis, emitido_em),
        status=STATUS_PENDENTE,
        tentativas=0,
    )
    sessao.add(linha)
    return linha


async def obter(
    sessao: AsyncSession, *, tenant_id: uuid.UUID, chave: str, para_atualizar: bool = False
) -> DocumentoContingencia | None:
    consulta = select(DocumentoContingencia).where(
        DocumentoContingencia.tenant_id == tenant_id,
        DocumentoContingencia.chave == chave,
    )
    if para_atualizar:
        consulta = consulta.with_for_update()
    linha: DocumentoContingencia | None = await sessao.scalar(consulta)
    return linha


async def listar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    status: str | None = None,
    modelo: str | None = None,
) -> list[DocumentoContingencia]:
    consulta = select(DocumentoContingencia).where(DocumentoContingencia.tenant_id == tenant_id)
    if status is not None:
        consulta = consulta.where(DocumentoContingencia.status == status)
    if modelo is not None:
        consulta = consulta.where(DocumentoContingencia.modelo == modelo)
    consulta = consulta.order_by(
        DocumentoContingencia.prazo_transmissao.asc().nulls_last(),
        DocumentoContingencia.emitido_em.asc(),
        DocumentoContingencia.chave.asc(),  # desempate: a chave é única por tenant (ordem estável)
    )
    return list((await sessao.scalars(consulta)).all())


def anotar_tentativa(
    linha: DocumentoContingencia,
    *,
    cstat: str,
    motivo: str | None,
    autorizada: bool,
    agora: datetime | None = None,
) -> None:
    """Registra o desfecho de uma transmissão ao autorizador (normal ou SVC).

    Autorizada não regride: a prova já gravada (protocolo e `proc`) vale mais que um retorno posterior.
    """
    if linha.status == STATUS_AUTORIZADA:
        return
    momento = agora or datetime.now(UTC)
    linha.tentativas += 1
    linha.transmitido_em = momento
    linha.ultimo_cstat = cstat[:4] or None
    linha.ultimo_motivo = (motivo or "")[:500] or None
    if autorizada:
        linha.status = STATUS_AUTORIZADA
        linha.autorizado_em = momento
    else:
        linha.status = STATUS_REJEITADA


def anotar_duplicidade(linha: DocumentoContingencia, *, cstat: str, motivo: str | None) -> None:
    """O autorizador já tem a chave (204): desfecho por consulta, nunca `rejeitada`."""
    linha.tentativas += 1
    linha.transmitido_em = datetime.now(UTC)
    linha.status = STATUS_SEM_CONFIRMACAO
    linha.ultimo_cstat = cstat[:4] or None
    linha.ultimo_motivo = (motivo or "")[:500] or None


def anotar_autorizada_por_consulta(linha: DocumentoContingencia) -> None:
    """O documento recebeu protocolo por consulta/reconciliação: a linha passa a autorizada."""
    linha.status = STATUS_AUTORIZADA
    linha.autorizado_em = datetime.now(UTC)


def anotar_sem_confirmacao(linha: DocumentoContingencia, *, motivo: str) -> None:
    linha.tentativas += 1
    linha.transmitido_em = datetime.now(UTC)
    linha.status = STATUS_SEM_CONFIRMACAO
    linha.ultimo_cstat = None
    linha.ultimo_motivo = motivo[:500] or None


def instante_do_registro(valor: str | None) -> datetime | None:
    """`dhRegEvento` (AAAA-MM-DDThh:mm:ssTZD) como instante; sem fuso ou fora do formato, `None`."""
    try:
        instante = datetime.fromisoformat(valor or "")
    except ValueError:
        return None
    return instante if instante.tzinfo is not None else None


def epec_registro(linha: DocumentoContingencia) -> tuple[str, datetime] | None:
    """`(protocolo, data/hora do registro)` do EPEC; `None` sem os dois (o EPEC só conta registrado com ambos)."""
    if linha.epec_protocolo and linha.epec_registrado_em is not None:
        return linha.epec_protocolo, linha.epec_registrado_em
    return None


def anotar_epec(
    linha: DocumentoContingencia,
    *,
    aceito: bool,
    cstat: str | None,
    motivo: str | None,
    protocolo: str | None,
    registrado_em: datetime | None = None,
) -> None:
    """Resultado do registro do EPEC. Recusado: o documento não pode circular com DANFE de EPEC.

    `573` (duplicidade) também é aceite: o EPEC já estava registrado, e o retorno pode vir sem `nProt`. O que já
    está guardado não é apagado por uma resposta que não o repete.

    O DANFE de EPEC leva "número e data e hora do protocolo" (MOC 7.0 Anexo II §3.9.3): protocolo e data/hora do
    registro só são gravados juntos. Retorno com um sem o outro não grava nenhum e não inventa a hora.
    """
    linha.epec_cstat = (cstat or "")[:4] or None
    linha.epec_motivo = (motivo or "")[:500] or None
    if not aceito:
        linha.status = STATUS_EPEC_RECUSADO
        return
    if protocolo and registrado_em is not None:
        linha.epec_protocolo = protocolo[:20]
        linha.epec_registrado_em = registrado_em
    elif epec_registro(linha) is None:
        linha.epec_motivo = (
            f"EPEC não registrado: retorno sem protocolo ou sem data/hora do registro ({linha.epec_motivo or 'sem motivo'})"
        )[:500]
    linha.status = STATUS_PENDENTE


def anotar_epec_a_confirmar(
    linha: DocumentoContingencia, *, cstat: str | None, motivo: str | None, falta: str
) -> None:
    """Retorno de sucesso ou duplicidade que não identifica este EPEC: nada é afirmado, a consulta decide.

    A linha fica pendente, sem protocolo novo (o que já estava gravado fica) e sem virar recusa.
    """
    anotar_epec(
        linha,
        aceito=True,
        cstat=cstat,
        motivo=(
            f"retorno {cstat or ''} sem identificar este EPEC ({falta}); a confirmar pela consulta da situação "
            f"({motivo or 'sem motivo'})"
        ),
        protocolo=None,
    )


__all__ = [
    "ContingenciaOut",
    "anotar_autorizada_por_consulta",
    "anotar_duplicidade",
    "anotar_epec",
    "anotar_epec_a_confirmar",
    "anotar_sem_confirmacao",
    "anotar_tentativa",
    "epec_registro",
    "instante_do_registro",
    "listar",
    "obter",
    "para_saida",
    "registrar",
    "url_do_servico",
]
