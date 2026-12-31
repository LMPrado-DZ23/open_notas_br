"""NF3e (modelo 66) pela API v1: emissão, situação, XML, DANF3E, reconsulta e cancelamento.

- `POST /v1/nf3e/emitir` — exige `Idempotency-Key` (repetida, devolve a NF3e gravada); numera (tenant + CNPJ + série + ambiente), confere, monta, assina, valida no XSD,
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
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Path, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session, tenant_atual
from app.api.v1.nfe_emissao import MODO_DE_EMISSAO, obter_cota, obter_transporte
from app.api.v1.transportes import recusa_de_leiaute
from app.api.v1.transportes_transmissao import exigir_contingencia_so_no_offline
from app.cadastro.logos import logo_do_emitente
from app.contingencia import servico as contingencia
from app.contingencia.servico import ContingenciaOut
from app.contrato_v2.modelos import ModeloV2
from app.contrato_v2.repeticao import exigir_inteiros, tolerar_texto
from app.contrato_v2.tipos import Estrito
from app.core import idempotencia_corpo
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente, consulta_sem_resposta
from app.core.circuit import CircuitoAberto
from app.core.cota_emissao import EmissaoCota, exigir_cota
from app.core.idempotencia import travar
from app.core.identificadores import ChaveDeAcesso
from app.core.marca_simulada import SobreDocumento
from app.core.resiliencia import chave_sefaz
from app.core.retorno_de_evento import (
    EM_VOO,
    RESERVA_DA_EMISSAO,
    limite_da_ausencia,
    recusa_em_duvida,
)
from app.core.transmissao import (
    exigir_escopo_de_consulta,
    exigir_escopo_de_transmissao,
    exigir_producao_habilitada,
)
from app.danfe import ErroRepresentacao
from app.danfe.fora_do_laco import gerar_pdf
from app.danfe.nf3e import gerar_danf3e
from app.danfe.situacao import e_de_simulacao, situacao_do_documento
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz
from app.nf3e import ErroNF3e, servico
from app.nf3e.consulta import CSTAT_COM_AUTORIZACAO
from app.nf3e.pedido import NF3eIn
from app.nfe.pedido import ContingenciaIn
from app.nfe.reconciliacao import cstat_da_prova
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.tributario.aviso_total_dfe import ComAvisos, avisos_do_xml
from notasbr.chave import cnpj_da_chave

router = APIRouter(prefix="/nf3e", tags=["nf3e"])

MEDIA_XML = "application/xml"
ChaveNF3e = Annotated[ChaveDeAcesso, Path(description="chave de acesso da NF3e (44 posições)")]
#: Rota na impressão do corpo da `Idempotency-Key` (ver `app/core/idempotencia_corpo.py`).
ROTA_EMITIR = "POST /v1/nf3e/emitir"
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


class CancelamentoNF3eIn(Estrito):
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


class NF3eOut(ComAvisos, SobreDocumento):
    chave: str
    numero: str | None = None
    serie: str | None = None
    ambiente: str
    situacao: Situacao = Field(
        description=(
            "sem_confirmacao (enviada sem desfecho conhecido, ou duplicidade 204/539: reconsulte), autorizado (com protocolo e "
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
    proxima_acao: str | None = Field(
        default=None,
        description="como resolver: presente em sem_confirmacao e no número que é de outra nota (539)",
    )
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
    if servico.sem_desfecho(documento):
        return "sem_confirmacao"
    return "nao_autorizado"


def _proxima_acao(documento: FiscalDocument, situacao: Situacao) -> str | None:
    if situacao == "sem_confirmacao":
        return f"POST /v1/nf3e/{documento.chave}/consultar antes de reenviar"
    if situacao == "nao_autorizado" and servico.numero_de_outra_nota(documento):
        return servico.EMITIR_COM_NUMERO_NOVO
    return None


def cstat_publico(documento: FiscalDocument) -> str | None:
    """`cStat` da autoridade: o último código gravado ou, sob rótulo interno (`SEM_CONF`, `FAULT`, `CANCELADA`),
    o do protocolo de autorização; nunca o rótulo."""
    codigo = documento.codigo_status or ""
    return codigo if codigo.isascii() and codigo.isdigit() else (cstat_da_prova(documento) or None)


async def _saida(db: AsyncSession, documento: FiscalDocument) -> NF3eOut:
    eventos = (
        await db.scalars(
            select(NfeEvento)
            .where(NfeEvento.fiscal_document_id == documento.id)
            .order_by(NfeEvento.tipo_evento, NfeEvento.sequencia)
        )
    ).all()
    linha = await contingencia.obter(db, tenant_id=documento.tenant_id, chave=documento.chave or "")
    situacao = situacao_de(documento)
    return NF3eOut(
        chave=documento.chave or "",
        numero=documento.numero,
        serie=documento.serie,
        ambiente=AmbienteFiscal(documento.ambiente).value,
        situacao=situacao,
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
                # Sem desfecho, `motivo` guarda o retorno bruto que não serviu de prova: não é texto da autoridade.
                motivo=evento.motivo if evento.cstat else None,
                protocolo=evento.protocolo_evento,
                registrado=evento.proc_evento is not None,
            )
            for evento in eventos
        ],
        proxima_acao=_proxima_acao(documento, situacao),
        contingencia=contingencia.para_saida(linha) if linha is not None else None,
        avisos=avisos_do_xml(documento.xml_assinado),
    )


def _incerto(exc: Exception, chave: str) -> ErroDeCliente:
    # Texto de exceção de transporte (endereço, biblioteca) não vai na resposta; o do leiaute é mensagem nossa.
    motivo = str(exc) if isinstance(exc, servico.RespostaForaDoLeiaute) else "sem resposta"
    return ErroDeCliente(
        CodigoErro.AUTORIZADOR_INACESSIVEL,
        detalhe=f"sem resposta válida do autorizador ({motivo}); consulte a chave antes de qualquer reenvio",
        chave=chave,
        pode_ter_sido_processada=True,
        proxima_acao=f"POST /v1/nf3e/{chave}/consultar",
    )


async def _ja_emitida(
    db: AsyncSession, tenant: Tenant, idempotency_key: str, assinatura: str
) -> FiscalDocument | None:
    """A NF3e que esta `Idempotency-Key` já emitiu; 409 se o corpo é outro ou se o envio ainda está em voo."""
    fatura = await db.scalar(
        select(Invoice).where(
            Invoice.tenant_id == tenant.id, Invoice.idempotency_key == idempotency_key
        )
    )
    if fatura is None:
        return None
    idempotencia_corpo.conferir(fatura, tipo=TipoDocumento.NF3E, assinatura=assinatura)
    achado = (
        await db.execute(
            select(
                FiscalDocument, FiscalDocument.updated_at > func.now() - RESERVA_DA_EMISSAO
            ).where(FiscalDocument.tenant_id == tenant.id, FiscalDocument.invoice_id == fatura.id)
        )
    ).one_or_none()
    if achado is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe="a NF3e desta `Idempotency-Key` foi removida; nada foi reenviado",
        )
    documento, recente = achado
    if documento.mensagem_status == EM_VOO and recente:
        raise ErroDeCliente(
            CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
            detalhe="esta NF3e está sendo transmitida por outra requisição; nada foi reenviado",
        )
    return documento


async def _abrir_fatura(
    db: AsyncSession,
    tenant: Tenant,
    idempotency_key: str,
    assinatura: str,
    ambiente: AmbienteFiscal,
) -> UUID:
    """Registro da `Idempotency-Key`, como o da NF-e; sai no rollback se a emissão é recusada antes do envio."""
    fatura = Invoice(
        tenant_id=tenant.id,
        idempotency_key=idempotency_key,
        tipo_documento=TipoDocumento.NF3E,
        ambiente=ambiente,
        valor_servico=Decimal(0),
        descricao_servico="NF3e emitida por /v1/nf3e/emitir",
        payload=idempotencia_corpo.marca(ROTA_EMITIR, assinatura),
    )
    db.add(fatura)
    await db.flush()
    return fatura.id


@router.post(
    "/emitir",
    dependencies=[Depends(tolerar_texto)],
    response_model=NF3eOut,
    status_code=201,
    summary="Emite a NF3e: numera, confere, assina, valida no XSD, transmite e grava a prova",
    responses={
        200: {
            "model": NF3eOut,
            "description": "A `Idempotency-Key` já emitiu esta NF3e: a situação gravada, sem reenvio",
        },
        409: {"description": "Mesma `Idempotency-Key` em transmissão, ou usada com outro corpo"},
        422: {"description": "Pedido inválido, tributo ou total divergente, fora do leiaute"},
        501: {"description": "Sem endpoint da NF3e para a UF e o ambiente"},
        504: {
            "description": (
                "Sem resposta válida (queda, SOAP Fault ou retorno fora do leiaute): consulte antes de reenviar; com "
                "`pode_ter_sido_processada: false`, circuito aberto e nada foi enviado"
            )
        },
    },
)
async def emitir_nf3e(
    pedido: NF3eEmissaoIn,
    response: Response,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=120),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
    cota: EmissaoCota = Depends(obter_cota),
) -> NF3eOut:
    exigir_escopo_de_transmissao(tenant)
    assinatura = idempotencia_corpo.impressao(ROTA_EMITIR, pedido, fora=MODO_DE_EMISSAO)
    # A trava cai no commit que grava o documento, antes da rede: quem repete acha a linha em voo e não envia.
    await travar(db, tenant.id, idempotency_key)
    existente = await _ja_emitida(db, tenant, idempotency_key, assinatura)
    if existente is not None:
        response.status_code = 200
        return await _saida(db, existente)
    exigir_inteiros(pedido)
    await exigir_cota(cota, str(tenant.id))
    ambiente = AmbienteFiscal(pedido.ambiente)
    exigir_producao_habilitada(tenant, modelo=ModeloV2.NF3E, ambiente=ambiente)
    codigo_amb = tp_amb(ambiente)
    uf = pedido.emit.enderEmit.UF
    certificado = await servico.certificado_do_emitente(db, tenant.id, pedido.emit.CNPJ)
    conteudo = NF3eIn.model_validate(
        pedido.model_dump(exclude={"ambiente", "tipo_emissao", "contingencia"})
    )
    invoice_id = await _abrir_fatura(db, tenant, idempotency_key, assinatura, ambiente)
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
                invoice_id=invoice_id,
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
            chave_circuito=chave_sefaz(
                uf, "nf3e-autorizacao", ambiente=codigo_amb, modelo=str(servico.MODELO)
            ),
            ao_persistir=gravado.append,
            invoice_id=invoice_id,
        )
    except ErroNF3e as exc:
        raise recusa_de_leiaute(exc, regra=exc.regra) from exc
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {uf}; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
        ) from exc
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # SOAP Fault como a queda: o Fault não prova que o documento não foi recebido; o número fica preso até a consulta.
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
    xml = documento.xml_autorizado or documento.xml_assinado
    if not xml:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA, detalhe="não há XML guardado desta NF3e"
        )
    corpo = xml.encode("utf-8")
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
        pdf = await gerar_pdf(
            gerar_danf3e,
            xml.encode("utf-8"),
            simulacao=await e_de_simulacao(db, documento),
            situacao=await situacao_do_documento(db, documento),
            logo=await logo_do_emitente(db, tenant.id, xml),
        )
    except ErroRepresentacao as exc:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA, detalhe=f"não foi possível gerar o DANF3E: {exc}"
        ) from exc
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"X-Sha256": hashlib.sha256(pdf).hexdigest(), "Cache-Control": "no-store"},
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
    # Consulta em produção exige o escopo de emissão, como nas demais famílias.
    exigir_escopo_de_consulta(tenant, ambiente=documento.ambiente)
    url = await servico.url_do_servico(
        db,
        uf=servico.uf_da_chave(chave),
        tp_amb=tp_amb(documento.ambiente),
        servico=ServicoSefaz.NF3E_CONSULTA,
    )
    # Antes da pergunta: envio que começar deste instante em diante pode não estar na resposta.
    limite = await limite_da_ausencia(db)
    try:
        situacao = await servico.reconsultar(
            db, documento, transporte=transporte, url=url, ator=tenant.api_key_prefix
        )
    except ErroSefazDefinitivo as exc:
        # SOAP Fault na consulta: ela só lê e nada muda; repetir é seguro.
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe="a consulta recebeu SOAP Fault; nada foi gravado",
            motivo=str(exc),
            retryable=True,
            rota=f"POST /v1/nf3e/{chave}/consultar",
        ) from None
    except ErroTransporte as exc:
        # A queda da consulta: a mesma orientação das outras consultas, não a do envio (`_incerto`).
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="sem resposta válida do autorizador (sem resposta); nada foi gravado",
            chave=chave,
            rota=f"POST /v1/nf3e/{chave}/consultar",
        ) from exc
    except ErroNF3e as exc:
        # A consulta é leitura: resposta inválida não muda nada, nem lá nem aqui. Repetir é seguro.
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"resposta da consulta fora do leiaute ou de outra NF3e, nada gravado: {exc}",
            rota=f"POST /v1/nf3e/{chave}/consultar",
        ) from exc
    if situacao.cstat in CSTAT_COM_AUTORIZACAO and not situacao.ilegiveis:
        # Na chamada: o `/v2` importa esta rota.
        from app.api.v2.documentos import descartar_ausentes_da_consulta

        # A trava de cada evento pendente, como a de quem o envia: o cancelamento que relê a linha não a vê sumir no meio.
        # O commit antes solta a do documento: quem cancela trava o evento e depois o documento, nessa ordem.
        documento_id, tenant_id = documento.id, documento.tenant_id
        await db.commit()
        pendentes = await db.scalars(
            select(NfeEvento.tipo_evento)
            .where(NfeEvento.fiscal_document_id == documento_id, NfeEvento.cstat.is_(None))
            .distinct()
        )
        for tipo in sorted(pendentes.all()):
            await travar(db, tenant_id, servico.trava_do_evento(chave, tipo))
        # A NF3e autorizada, sem o evento listado e fora da janela: a intenção sem desfecho não chegou lá e sai.
        await descartar_ausentes_da_consulta(
            db,
            documento_id,
            listados={(item.tipo, item.sequencia) for item in situacao.eventos},
            limite=limite,
        )
        await db.commit()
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
    if documento.cancelado_em is not None:
        # Repetição: devolve o cancelamento gravado, sem transmitir e sem a trava de produção.
        return await _saida(db, documento)
    exigir_producao_habilitada(tenant, modelo=ModeloV2.NF3E, ambiente=documento.ambiente)
    uf = servico.uf_da_chave(chave)
    url = await servico.url_do_servico(
        db, uf=uf, tp_amb=tp_amb(documento.ambiente), servico=ServicoSefaz.NF3E_RECEPCAO_EVENTO
    )
    certificado = await servico.certificado_do_emitente(db, tenant.id, cnpj_da_chave(chave))
    try:
        resultado = await servico.cancelar(
            db,
            documento,
            justificativa=pedido.justificativa,
            certificado=certificado,
            transporte=transporte,
            url=url,
            chave_circuito=chave_sefaz(
                uf, "nf3e-evento", ambiente=documento.ambiente, modelo=str(servico.MODELO)
            ),
        )
    except ErroNF3e as exc:
        raise recusa_de_leiaute(exc, regra=exc.regra) from exc
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
        ) from exc
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # SOAP Fault como a queda: o Fault não prova que o evento ficou de fora; ele fica sem desfecho até a consulta.
        raise _incerto(exc, chave) from exc
    if resultado.desfecho_pendente:
        # A recusa da repetição não diz se o cancelamento sem resposta foi registrado: segue sem desfecho.
        raise recusa_em_duvida(
            resultado.cstat, resultado.motivo, consultar=f"POST /v1/nf3e/{chave}/consultar"
        )
    return await _saida(db, documento)


__all__ = ["router"]
