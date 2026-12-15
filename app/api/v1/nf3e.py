"""NF3e (modelo 66) pela API v1: emissão, situação, XML, DANF3E, reconsulta e cancelamento.

- `POST /v1/nf3e/emitir` — numera (tenant + CNPJ + série + ambiente), confere, monta, assina, valida no XSD,
  transmite (`NF3eRecepcaoSinc`) e grava o `nf3eProc` com prova. Produção só com a habilitação do modelo
  `nf3e` pelo operador **e** o escopo `producao` na chave (desligada por padrão, por tenant e ambiente). Com
  `tipo_emissao` 2 (contingência off-line, Visão Geral §11) emite e assina **sem transmitir**, com `dhCont`/`xJust`
  e o `sign` no QR Code; a transmissão é a de `POST /v1/contingencia/{chave}/transmitir`.
- `GET /v1/nf3e/{chave}` e `GET /v1/nf3e/{chave}/xml` — o documento gravado, lido por chave **e tenant**;
- `GET /v1/nf3e/{chave}/pdf` — DANF3E gerado do XML guardado (MOC NF3e 1.00a, Anexo II);
- `POST /v1/nf3e/{chave}/consultar` — pergunta ao `NF3eConsulta` e grava o veredito com prova; nunca reenvia;
- `POST /v1/nf3e/{chave}/cancelar` — evento 110111.

O tenant vem da API key; o endpoint vem da tabela `webservices_sefaz` (modelo 66), e o transporte é o do tenant
(mTLS com o A1 do cofre), substituído por dublê nos testes.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session, tenant_atual
from app.api.v1.nfe_emissao import obter_transporte
from app.api.v1.transportes import recusa_de_leiaute
from app.api.v1.transportes_transmissao import exigir_contingencia_so_no_offline
from app.contingencia import servico as contingencia
from app.contingencia.servico import ContingenciaOut
from app.contrato_v2.modelos import ModeloV2
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.resiliencia import chave_sefaz
from app.core.transmissao import exigir_escopo_de_transmissao, exigir_producao_habilitada
from app.danfe import ErroRepresentacao
from app.danfe.nf3e import gerar_danf3e
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz
from app.nf3e import ErroNF3e, servico
from app.nf3e.pedido import NF3eIn
from app.nfe.pedido import ContingenciaIn
from app.nfe.reconciliacao import cstat_da_prova
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP

router = APIRouter(prefix="/nf3e", tags=["nf3e"])

MEDIA_XML = "application/xml"
ChaveNF3e = Annotated[
    str,
    Path(
        pattern=r"^[0-9]{6}[A-Z0-9]{12}[0-9]{26}$",
        description="chave de acesso da NF3e (44 posições)",
    ),
]
Situacao = Literal["sem_confirmacao", "autorizado", "nao_autorizado", "cancelado", "contingencia"]


class NF3eEmissaoIn(NF3eIn):
    ambiente: Literal["homologacao", "producao"] = Field(
        default="homologacao",
        description="produção exige a habilitação do modelo nf3e no tenant e o escopo `producao` na chave",
    )
    tipo_emissao: Literal["1", "2"] = Field(
        default="1",
        description=(
            "tpEmis: 1 normal (transmite agora); 2 contingência off-line (MOC NF3e 1.00a, Visão Geral §11): emite "
            "e assina sem transmitir, com contingencia (dhCont/xJust) e sign no QR Code; transmita até o fim do "
            "primeiro dia útil seguinte à emissão por POST /v1/contingencia/{chave}/transmitir"
        ),
    )
    contingencia: ContingenciaIn | None = Field(
        default=None,
        description="dhCont/xJust: obrigatório com tipo_emissao 2 e só nele (Anexo I, G04 e G05)",
    )

    @model_validator(mode="after")
    def _contingencia_so_no_offline(self) -> NF3eEmissaoIn:
        exigir_contingencia_so_no_offline(self.tipo_emissao, self.contingencia)
        return self


class CancelamentoNF3eIn(BaseModel):
    #: `TJust` do `evCancNF3e`: 15 a 255 caracteres.
    justificativa: str = Field(min_length=15, max_length=255)


class EventoNF3eOut(BaseModel):
    tipo_evento: str
    sequencia: int
    cstat: str | None = None
    motivo: str | None = None
    protocolo: str | None = None
    registrado: bool = Field(
        description="135/134/136 com protocolo e procEventoNF3e validado no XSD"
    )


class NF3eOut(BaseModel):
    chave: str
    numero: str | None = None
    serie: str | None = None
    ambiente: str
    situacao: Situacao = Field(
        description=(
            "sem_confirmacao (enviada sem desfecho conhecido: reconsulte), autorizado (com protocolo e "
            "nf3eProc), nao_autorizado (rejeitada, recusada no envelope ou não consta), cancelado ou "
            "contingencia (emitida off-line, pendente de transmissão)"
        )
    )
    cstat: str | None = None
    motivo: str | None = None
    protocolo: str | None = None
    autorizado: bool = Field(description="true só com protocolo e nf3eProc validado gravados")
    cancelado_em: datetime | None = None
    eventos: list[EventoNF3eOut] = Field(default_factory=list)
    contingencia: ContingenciaOut | None = Field(
        default=None, description="presente quando a NF3e foi emitida em contingência off-line"
    )


def situacao_de(documento: FiscalDocument) -> Situacao:
    if documento.cancelado_em is not None:
        return "cancelado"
    if servico.em_contingencia(documento):
        return "contingencia"
    if servico.encerrada_sem_prova(documento):
        # 101/102 na consulta sem o evento com prova: nem autorizada, nem cancelada. A reconsulta decide.
        return "sem_confirmacao"
    if documento.xml_autorizado:
        return "autorizado"
    if documento.codigo_status == servico.SEM_CONFIRMACAO:
        return "sem_confirmacao"
    return "nao_autorizado"


def cstat_publico(documento: FiscalDocument) -> str | None:
    """`cStat` da autoridade: o último código gravado ou, sob rótulo interno (`SEM_CONF`, `FAULT`, `CANCELADA`),
    o do protocolo de autorização; nunca o rótulo."""
    codigo = documento.codigo_status or ""
    return codigo if codigo.isdigit() else (cstat_da_prova(documento) or None)


async def _saida(db: AsyncSession, documento: FiscalDocument) -> NF3eOut:
    eventos = (
        await db.scalars(
            select(NfeEvento)
            .where(NfeEvento.fiscal_document_id == documento.id)
            .order_by(NfeEvento.tipo_evento, NfeEvento.sequencia)
        )
    ).all()
    linha = await contingencia.obter(db, tenant_id=documento.tenant_id, chave=documento.chave or "")
    return NF3eOut(
        chave=documento.chave or "",
        numero=documento.numero,
        serie=documento.serie,
        ambiente=AmbienteFiscal(documento.ambiente).value,
        situacao=situacao_de(documento),
        cstat=cstat_publico(documento),
        motivo=documento.mensagem_status,
        protocolo=documento.protocolo,
        autorizado=bool(documento.xml_autorizado),
        cancelado_em=documento.cancelado_em,
        eventos=[
            EventoNF3eOut(
                tipo_evento=evento.tipo_evento,
                sequencia=evento.sequencia,
                cstat=evento.cstat,
                motivo=evento.motivo,
                protocolo=evento.protocolo_evento,
                registrado=evento.proc_evento is not None,
            )
            for evento in eventos
        ],
        contingencia=contingencia.para_saida(linha) if linha is not None else None,
    )


def _incerto(exc: Exception, chave: str) -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.AUTORIZADOR_INACESSIVEL,
        detalhe=f"sem resposta válida do autorizador ({exc}); consulte a chave antes de qualquer reenvio",
        pode_ter_sido_processada=True,
        proxima_acao=f"POST /v1/nf3e/{chave}/consultar",
    )


@router.post(
    "/emitir",
    response_model=NF3eOut,
    status_code=201,
    summary="Emite a NF3e: numera, confere, assina, valida no XSD, transmite e grava a prova",
    responses={
        422: {"description": "Pedido inválido, tributo ou total divergente, fora do leiaute"},
        501: {"description": "Sem endpoint da NF3e para a UF e o ambiente"},
        502: {
            "description": "O autorizador recusou o envelope (SOAP Fault): o documento não foi recebido"
        },
        504: {
            "description": (
                "Sem resposta válida (queda ou retorno fora do leiaute): consulte antes de reenviar; com "
                "`pode_ter_sido_processada: false`, circuito aberto e nada foi enviado"
            )
        },
    },
)
async def emitir_nf3e(
    pedido: NF3eEmissaoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> NF3eOut:
    exigir_escopo_de_transmissao(tenant)
    ambiente = AmbienteFiscal(pedido.ambiente)
    exigir_producao_habilitada(tenant, modelo=ModeloV2.NF3E, ambiente=ambiente)
    codigo_amb = tp_amb(ambiente)
    uf = pedido.emit.enderEmit.UF
    certificado = await servico.certificado_do_emitente(db, tenant.id, pedido.emit.CNPJ)
    conteudo = NF3eIn.model_validate(
        pedido.model_dump(exclude={"ambiente", "tipo_emissao", "contingencia"})
    )
    if pedido.contingencia is not None:
        try:
            documento, _ = await servico.emitir_em_contingencia(
                db,
                tenant_id=tenant.id,
                pedido=conteudo,
                tp_amb_emissao=codigo_amb,
                certificado=certificado,
                dh_cont=pedido.contingencia.dh_cont,
                justificativa=pedido.contingencia.justificativa.strip(),
            )
        except ErroNF3e as exc:
            raise recusa_de_leiaute(exc, regra=exc.regra) from exc
        return await _saida(db, documento)
    url = await servico.url_do_servico(
        db, uf=uf, tp_amb=codigo_amb, servico=ServicoSefaz.NF3E_RECEPCAO_SINC
    )
    gravado: list[FiscalDocument] = []
    # `ao_persistir` roda antes do commit e de qualquer envio: `ErroTransporte` só existe depois dele.
    try:
        documento = await servico.emitir(
            db,
            tenant_id=tenant.id,
            pedido=conteudo,
            tp_amb_emissao=codigo_amb,
            certificado=certificado,
            transporte=transporte,
            url=url,
            chave_circuito=chave_sefaz(uf, "nf3e-autorizacao"),
            ao_persistir=gravado.append,
        )
    except ErroNF3e as exc:
        raise recusa_de_leiaute(exc, regra=exc.regra) from exc
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {uf}; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
        ) from exc
    except ErroSefazDefinitivo as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"o autorizador recusou a NF3e no envelope ({exc}); o documento não foi recebido",
            motivo=str(exc),
        ) from exc
    except ErroTransporte as exc:
        raise _incerto(exc, gravado[0].chave or "") from exc
    return await _saida(db, documento)


@router.get("/{chave}", response_model=NF3eOut, summary="Situação da NF3e gravada neste tenant")
async def obter_nf3e(
    chave: ChaveNF3e,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> NF3eOut:
    documento = await servico.documento_da_chave(db, tenant_id=tenant.id, chave=chave)
    return await _saida(db, documento)


@router.get(
    "/{chave}/xml",
    response_class=Response,
    summary="XML da NF3e gravada (nf3eProc quando autorizada; o assinado quando não)",
    responses={200: {"content": {MEDIA_XML: {}}}},
)
async def xml_nf3e(
    chave: ChaveNF3e,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    documento = await servico.documento_da_chave(db, tenant_id=tenant.id, chave=chave)
    corpo = (documento.xml_autorizado or documento.xml_assinado or "").encode("utf-8")
    resumo = hashlib.sha256(corpo).hexdigest()
    return Response(content=corpo, media_type=MEDIA_XML, headers={"X-Sha256": resumo})


@router.get(
    "/{chave}/pdf",
    response_class=Response,
    summary="DANF3E gerado do XML guardado (sem prova, com a marca de sem valor fiscal)",
    responses={200: {"content": {"application/pdf": {}}}},
)
async def pdf_nf3e(
    chave: ChaveNF3e,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    documento = await servico.documento_da_chave(db, tenant_id=tenant.id, chave=chave)
    xml = documento.xml_autorizado or documento.xml_assinado or ""
    try:
        pdf = gerar_danf3e(xml.encode("utf-8"))
    except ErroRepresentacao as exc:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA, detalhe=f"não foi possível gerar o DANF3E: {exc}"
        ) from exc
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"X-Sha256": hashlib.sha256(pdf).hexdigest()},
    )


@router.post(
    "/{chave}/consultar",
    response_model=NF3eOut,
    summary="Consulta a NF3e no autorizador (NF3eConsulta) e grava o veredito com prova; nunca reenvia",
)
async def consultar_nf3e(
    chave: ChaveNF3e,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> NF3eOut:
    documento = await servico.documento_da_chave(db, tenant_id=tenant.id, chave=chave)
    url = await servico.url_do_servico(
        db,
        uf=servico.uf_da_chave(chave),
        tp_amb=tp_amb(documento.ambiente),
        servico=ServicoSefaz.NF3E_CONSULTA,
    )
    try:
        await servico.reconsultar(db, documento, transporte=transporte, url=url)
    except ErroTransporte as exc:
        raise _incerto(exc, chave) from exc
    except ErroNF3e as exc:
        # A consulta é leitura: resposta inválida não muda nada, nem lá nem aqui. Repetir é seguro.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"resposta da consulta fora do leiaute ou de outra NF3e, nada gravado: {exc}",
            proxima_acao=f"repita POST /v1/nf3e/{chave}/consultar",
        ) from exc
    return await _saida(db, documento)


@router.post(
    "/{chave}/cancelar",
    response_model=NF3eOut,
    summary="Cancela a NF3e autorizada (evento 110111)",
)
async def cancelar_nf3e(
    chave: ChaveNF3e,
    pedido: CancelamentoNF3eIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> NF3eOut:
    exigir_escopo_de_transmissao(tenant)
    documento = await servico.documento_da_chave(db, tenant_id=tenant.id, chave=chave)
    uf = servico.uf_da_chave(chave)
    url = await servico.url_do_servico(
        db, uf=uf, tp_amb=tp_amb(documento.ambiente), servico=ServicoSefaz.NF3E_RECEPCAO_EVENTO
    )
    certificado = await servico.certificado_do_emitente(db, tenant.id, chave[6:20])
    try:
        await servico.cancelar(
            db,
            documento,
            justificativa=pedido.justificativa,
            certificado=certificado,
            transporte=transporte,
            url=url,
            chave_circuito=chave_sefaz(uf, "nf3e-evento"),
        )
    except ErroNF3e as exc:
        raise recusa_de_leiaute(exc, regra=exc.regra) from exc
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
        ) from exc
    except ErroTransporte as exc:
        raise _incerto(exc, chave) from exc
    return await _saida(db, documento)


__all__ = ["router"]
