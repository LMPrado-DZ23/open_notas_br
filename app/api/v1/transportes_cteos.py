"""CT-e OS (modelo 67): geração assinada e emissão, no mesmo desenho das rotas do CT-e 57.

- `POST /v1/transportes/cte-os` **gera e assina**, não transmite. Reserva o número pela numeração transacional
  do projeto (tenant + série + modelo 67) quando número e chave são omitidos, como `POST /cte`.
- `POST /v1/transportes/cte-os/emitir` passa pelo fluxo comum de transmissão de transporte
  (`transportes_transmissao._fluxo`): escopo, trava por chave (idempotência), certificado do emitente,
  geração validada no XSD, endpoint da tabela oficial, circuito por UF, protocolo e `cteOSProc` validado.
  Contingência: off-line (`tipo_emissao` 2 com `contingencia`, NT CT-e 2026.004 v1.02 §6) e SVC (7 SVC-RS e 8
  SVC-SP, MOC CT-e 4.00 §11.2 c) e §11.3.3), com a linha em `/v1/contingencia`. EPEC nunca existiu no modelo 67
  (§11.2 d) e §11.3.4: "Apenas modelo 57").

**Endpoint.** A URL do `CTeRecepcaoOSV4` vem da tabela `webservices_sefaz` com `modelo='67'` (CHECK ampliado
na migration 0035), importada por `app.catalogo` do catálogo versionado: `data/endpoints_cte_oficial.json` para
as UFs que a página oficial da SVRS identifica (https://dfe-portal.svrs.rs.gov.br/cte/Servicos, extraída por
`scripts/extrair_servicos_cte_svrs.py`) e `data/endpoints_nfe_acbr.json` (terceiro, ACBr) para as demais, com a
procedência em `fonte_url`.
UF/ambiente sem linha recusa com `TRANSMISSAO_NAO_DISPONIVEL` (501) antes de qualquer chamada externa — o mesmo
erro estável de quando falta endpoint para o CT-e 57.

O tenant vem da API key. Não há `tenant_id` no corpo.

**Depois da emissão** (ciclo de vida, MOC CT-e 4.00):

- `POST /cte-os/{chave}/cancelar` (110111) e `POST /cte-os/{chave}/carta-correcao` (110110) — eventos pelo
  serviço `app.cteos.evento_servico`, com o mesmo XML, assinatura e envio do CT-e 57 (§3.7.1 define os dois
  eventos para os modelos 57 e 67);
- `GET /cte-os/{chave}` e `GET /cte-os/{chave}/xml` — o CT-e OS gravado, lido por chave **e tenant**: situação
  com os eventos, e o XML guardado (`cteOSProc` quando autorizado; o assinado quando não);
- a consulta por chave no autorizador é a rota comum `GET /v1/transportes/consulta?documento=cteos`.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session, tenant_atual
from app.api.v1 import transportes_idempotencia as idempotencia
from app.api.v1.nfe_emissao import obter_cota, obter_transporte
from app.api.v1.transportes import (
    MEDIA_XML,
    _certificado_do_tenant,
    _identidade_documento,
    com_dados_do_tenant,
    exigir_certificado_do_emitente,
    recusa_de_leiaute,
)
from app.api.v1.transportes_eventos import (
    AVISOS_DO_CANCELAMENTO,
    CancelamentoIn,
    CartaCorrecaoIn,
    GTVIn,
)
from app.api.v1.transportes_idempotencia import ChaveOpcional, Idempotencia
from app.api.v1.transportes_transmissao import (
    DocumentoEmitidoOut,
    Montagem,
    _ambiente,
    _fluxo,
    _Perfil,
    com_contingencia,
    exigir_contingencia_so_no_offline,
)
from app.contrato_v2.modelos import GTV_REVOGADA
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.cota_emissao import EmissaoCota
from app.core.identificadores import ChaveDeAcesso
from app.core.marca_simulada import SobreDocumento
from app.core.retorno_de_evento import recusa_em_duvida
from app.core.transmissao import exigir_escopo_de_transmissao
from app.cte import evento as evento_cte
from app.cte import ibscbs_pedido
from app.cte.evento_registro import ultimo_registrado
from app.cte.eventos_prestacao import TIPO_GTV
from app.cteos import MODELO, REGRA_XSD, ErroCTeOS, evento_servico, grupo_h
from app.cteos import autorizacao as cteos_autorizacao
from app.cteos.gerador import gerar_assinado
from app.cteos.schemas import CTeOSIn
from app.cteos.transmissao import enviar
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz
from app.nfe.pedido import ContingenciaIn
from app.nfe.reconciliacao import (
    autorizacao_vigente,
    cstat_gravado,
    motivo_gravado,
    tem_autorizacao,
)
from app.nfe.transporte import TransporteSOAP
from app.tributario.aviso_total_dfe import (
    CABECALHO_OPENAPI,
    AvisoOut,
    ComAvisos,
    avisos_do_xml,
    cabecalho_do_xml,
)
from notasbr.cadastros import CnpjAlfanumericoNaoAceito

logger = logging.getLogger(__name__)

HTTP_422 = 422
router = APIRouter(prefix="/transportes", tags=["transporte"])

PERFIL_CTE_OS = _Perfil(
    tipo=TipoDocumento.CTE_OS.value,
    modelo=str(MODELO),
    servico=ServicoSefaz.CTE_RECEPCAO_OS,
    rotulo="CT-e OS",
    erros_de_leiaute=(ErroCTeOS,),
    regra_leiaute=REGRA_XSD,
    erros_de_geracao=(ValueError,),
)


class CTeOSTransmissaoIn(CTeOSIn):
    numero: int = Field(ge=1, le=999_999_999)
    chave: ChaveDeAcesso
    ambiente: str = Field(
        default="homologacao",
        pattern="^(homologacao|producao)$",
        description="produção exige autorização escrita do dono (A6)",
    )
    tipo_emissao: Literal["1", "2", "7", "8"] = Field(
        default="1",
        description=(
            "tpEmis: 1 normal; 2 contingência off-line (NT CT-e 2026.004 v1.02 §6): emite sem transmitir, com "
            "contingencia (dhCont/xJust) e sign no QR Code, e transmite por POST /v1/contingencia/{chave}/transmitir; "
            "7 SVC-RS e 8 SVC-SP (MOC CT-e 4.00 §11.3.3): a SVC da UF, em operação (113), autoriza. Sem EPEC no "
            "CT-e OS (§11.3.4, 'Apenas modelo 57'). A chave tem de trazer o mesmo tpEmis"
        ),
    )
    contingencia: ContingenciaIn | None = Field(
        default=None,
        description="dhCont/xJust: obrigatório com tipo_emissao 2 e só nele (NT CT-e 2026.004 §6, H004/H005)",
    )

    @model_validator(mode="after")
    def _contingencia_so_no_offline(self) -> CTeOSTransmissaoIn:
        exigir_contingencia_so_no_offline(self.tipo_emissao, self.contingencia)
        return self


def _conferir_pedido(pedido: CTeOSIn, ambiente: AmbienteFiscal) -> None:
    """O que se recusa antes do certificado, do número e da rede: as regras do grupo H que só dependem do pedido
    (`app.cteos.grupo_h`) e CST, `cClassTrib` e alíquotas pelas tabelas oficiais (`app.cte.ibscbs_pedido`)."""
    tomador = pedido.tomador
    detalhes = grupo_h.recusas(
        grupo_h.PedidoH(
            tipo_servico=pedido.tipo_servico,
            emissao=pedido.data_emissao,
            homologacao=ambiente is AmbienteFiscal.HOMOLOGACAO,
            cfop=pedido.cfop,
            ind_ie_tomador=pedido.ind_ie_tomador,
            emitente=pedido.emitente.endereco.para_dominio(),
            tomador=(
                grupo_h.TomadorH(
                    tomador.endereco.para_dominio(), tomador.cnpj, tomador.cpf, tomador.ie
                )
                if tomador is not None
                else None
            ),
            inicio=pedido.inicio.para_dominio() if pedido.inicio is not None else None,
            fim=pedido.fim.para_dominio() if pedido.fim is not None else None,
            chaves_bpe=[d.chave_bpe for d in pedido.documentos_referenciados if d.chave_bpe],
        )
    )
    if detalhes:
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe=f"{len(detalhes)} regra(s) do grupo H do CT-e OS; veja `detalhes`",
            detalhes=detalhes,
        )
    ibscbs_pedido.conferir(
        [(None, pedido.ibscbs)],
        emitente=pedido.emitente,
        data_emissao=pedido.data_emissao,
        ambiente=ambiente,
        modelo="cteos",
    )


@router.post(
    "/cte-os",
    summary="Gera e assina um CT-e OS (modelo 67; não transmite)",
    response_class=Response,
    responses={
        200: {
            "content": {MEDIA_XML: {}},
            "headers": CABECALHO_OPENAPI,
            "description": "XML do CT-e OS assinado e validado",
        },
        HTTP_422: {
            "description": (
                "Dados inválidos, certificado ausente ou CT-e OS fora do leiaute (`REGRA_LEIAUTE`: XSD do "
                "documento ou do modal rodoviário)"
            )
        },
    },
)
async def gerar_cteos_assinado(
    payload: CTeOSIn,
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    conf: Annotated[Settings, Depends(get_settings)],
    idempotency_key: ChaveOpcional = None,
) -> Response:
    idem = await idempotencia.abrir(
        sessao,
        tenant,
        idempotency_key,
        tipo=TipoDocumento.CTE_OS,
        rota="POST /v1/transportes/cte-os",
        corpo=payload,
    )
    if idem is not None and idem.existente is not None:
        return Response(
            content=(idem.existente.xml_assinado or "").encode("utf-8"),
            media_type=MEDIA_XML,
            headers=cabecalho_do_xml(idem.existente.xml_assinado),
        )
    # Geração local, sem transmissão: o documento sai e fica em homologação (`tpAmb=2`).
    ambiente = AmbienteFiscal.HOMOLOGACAO
    _conferir_pedido(payload, ambiente)
    certificado = await _certificado_do_tenant(sessao, tenant, conf)
    # Antes de reservar número: assinar com A1 de outro CNPJ queimaria a sequência.
    exigir_certificado_do_emitente(certificado, payload.emitente.cnpj)
    payload = await _identidade_documento(payload, tenant=tenant, sessao=sessao, modelo=MODELO)
    try:
        dados = await com_dados_do_tenant(
            payload.para_dominio(ambiente=tp_amb(ambiente)), sessao=sessao, tenant=tenant
        )
        xml = gerar_assinado(dados, certificado)
    except ErroCTeOS as exc:
        # XSD do documento ou do modal recusou: `REGRA_LEIAUTE`, e o número reservado volta com o rollback.
        raise recusa_de_leiaute(exc, regra=REGRA_XSD) from exc
    except CnpjAlfanumericoNaoAceito as exc:
        raise recusa_de_leiaute(exc, regra=REGRA_XSD) from exc
    except ValueError as exc:
        # Regra local recusou: é erro do pedido, e o número reservado volta com o rollback.
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc

    documento = FiscalDocument(
        tenant_id=tenant.id,
        tipo_documento=TipoDocumento.CTE_OS,
        ambiente=ambiente,
        chave=payload.chave,
        numero=str(payload.numero),
        serie=str(payload.serie),
        xml_assinado=xml.decode("utf-8"),
        emitido_em=datetime.now(UTC),
    )
    sessao.add(documento)
    if idem is not None:
        idem.vincular(documento)
    # Só gera localmente: sem transmissão não há protocolo nem status de autorização.
    await sessao.commit()
    logger.info(
        "CT-e OS gerado e assinado",
        extra={"tenant_id": str(tenant.id), "chave": payload.chave},
    )
    return Response(content=xml, media_type=MEDIA_XML, headers=cabecalho_do_xml(xml.decode()))


@router.post(
    "/cte-os/emitir",
    response_model=DocumentoEmitidoOut,
    summary="Emite CT-e OS: gera, assina, valida, transmite (CTeRecepcaoOSV4) e persiste o protocolo",
)
async def emitir_cteos(
    pedido: CTeOSTransmissaoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
    cota: EmissaoCota = Depends(obter_cota),
    idempotency_key: ChaveOpcional = None,
) -> DocumentoEmitidoOut:
    idem = await idempotencia.abrir(
        db,
        tenant,
        idempotency_key,
        tipo=TipoDocumento.CTE_OS,
        rota="POST /v1/transportes/cte-os/emitir",
        corpo=pedido,
    )
    return await transmitir_cteos(
        pedido, db=db, tenant=tenant, transporte=transporte, cota=cota, idem=idem
    )


def montagem_cteos(pedido: CTeOSTransmissaoIn, ambiente: AmbienteFiscal) -> Montagem:
    return Montagem(
        perfil=PERFIL_CTE_OS,
        uf=pedido.emitente.endereco.uf,
        tp_emis=pedido.tipo_emissao,
        assinar=gerar_assinado,
        conferir=lambda: _conferir_pedido(pedido, ambiente),
        para_dominio=com_contingencia(
            pedido.para_dominio(ambiente=tp_amb(ambiente)), pedido.tipo_emissao, pedido.contingencia
        ),
    )


async def transmitir_cteos(
    pedido: CTeOSTransmissaoIn,
    *,
    db: AsyncSession,
    tenant: Tenant,
    transporte: TransporteSOAP,
    cota: EmissaoCota,
    idem: Idempotencia | None = None,
    simulado: bool = False,
    antes_de_enviar: Callable[[], Awaitable[None]] | None = None,
) -> DocumentoEmitidoOut:
    """Transmite o CT-e OS com número e chave já decididos: o que a rota v1 e o v2 têm em comum."""
    ambiente = _ambiente(pedido.ambiente)
    return await _fluxo(
        db=db,
        tenant=tenant,
        transporte=transporte,
        **montagem_cteos(pedido, ambiente),
        chave=pedido.chave,
        cnpj_emitente=pedido.emitente.cnpj,
        numero=pedido.numero,
        serie=pedido.serie,
        ambiente=ambiente,
        transmitir=lambda assinado, url: enviar(transporte, url=url, cteos_assinado=assinado),
        interpretar=cteos_autorizacao.interpretar_retorno,
        montar_proc=lambda resultado, assinado: resultado.proc(assinado),
        validar_proc=cteos_autorizacao.validar_proc,
        cota=cota,
        idem=idem,
        simulado=simulado,
        antes_de_enviar=antes_de_enviar,
    )


#: Chave de acesso do CT-e OS no caminho (44 posições, CNPJ alfanumérico aceito, como na emissão).
ChaveCTeOS = Annotated[ChaveDeAcesso, Path(description="chave de acesso do CT-e OS (44 posições)")]


class EventoCTeOSOut(SobreDocumento):
    chave: str
    tipo_evento: str
    sequencia: int
    cstat: str
    motivo: str | None = None
    protocolo: str | None = None
    aceito: bool = Field(
        description=(
            "true para 135, 134 e 136 (registrado) e para 631 (duplicidade) quando ele responde ao pedido: "
            "cancelamento, que é único, ou repetição de tentativa pendente de mesmo conteúdo"
        )
    )
    duplicado: bool = Field(
        default=False,
        description="true quando o evento já existia: 631 do autorizador ou evento igual já aceito aqui",
    )
    comprovado: bool = Field(
        default=False,
        description=(
            "true quando há protocolo de registro e procEventoCTe (validado no XSD) gravados. Cancelamento aceito sem "
            "prova (631) não cancela o documento aqui: chame GET /v1/transportes/consulta, que grava o evento com o "
            "protocolo desta autorização"
        ),
    )
    avisos: list[AvisoOut] = Field(default_factory=list, description=AVISOS_DO_CANCELAMENTO)


async def _registrar_evento(
    *,
    chave: str,
    pedido: evento_servico.Pedido,
    ambiente: str | None,
    tenant: Tenant,
    db: AsyncSession,
    transporte: TransporteSOAP,
) -> EventoCTeOSOut:
    exigir_escopo_de_transmissao(tenant)
    try:
        resultado = await evento_servico.registrar(
            db, tenant=tenant, transporte=transporte, chave=chave, pedido=pedido, ambiente=ambiente
        )
    except evento_cte.ErroLeiauteEventoCTe as exc:
        # Fora do XSD do evento: nada foi gravado nem transmitido.
        raise recusa_de_leiaute(exc, regra=evento_cte.REGRA_XSD) from exc
    if resultado.desfecho_pendente:
        raise recusa_em_duvida(resultado.cstat, resultado.motivo)
    return EventoCTeOSOut(**asdict(resultado))


@router.post(
    "/cte-os/{chave}/cancelar",
    response_model=EventoCTeOSOut,
    summary="Cancela um CT-e OS autorizado (evento 110111)",
)
async def cancelar_cteos(
    chave: ChaveCTeOS,
    pedido: CancelamentoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoCTeOSOut:
    return await _registrar_evento(
        chave=chave,
        pedido=pedido.para_servico(),
        ambiente=pedido.ambiente,
        tenant=tenant,
        db=db,
        transporte=transporte,
    )


@router.post(
    "/cte-os/{chave}/carta-correcao",
    response_model=EventoCTeOSOut,
    summary="Registra carta de correção de um CT-e OS autorizado (evento 110110)",
)
async def carta_correcao_cteos(
    chave: ChaveCTeOS,
    pedido: CartaCorrecaoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> EventoCTeOSOut:
    return await _registrar_evento(
        chave=chave,
        pedido=pedido.para_servico(),
        ambiente=pedido.ambiente,
        tenant=tenant,
        db=db,
        transporte=transporte,
    )


@router.post(
    "/cte-os/{chave}/gtv",
    response_model=EventoCTeOSOut,
    deprecated=True,
    summary=(
        "Evento 110170 (informações da GTV), revogado pela NT CT-e 2023.001: EVENTO_REVOGADO; só a repetição do "
        "que já foi registrado devolve o gravado"
    ),
)
async def gtv_cteos(
    chave: ChaveCTeOS,
    pedido: GTVIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> EventoCTeOSOut:
    exigir_escopo_de_transmissao(tenant)
    gravado = await ultimo_registrado(
        db,
        perfil=evento_servico.PERFIL,
        tenant_id=tenant.id,
        chave=chave,
        tipo=TIPO_GTV,
        ambiente=pedido.ambiente,
        repete=pedido.repete,
    )
    if gravado is not None:
        return EventoCTeOSOut(**asdict(gravado))
    raise ErroDeCliente(CodigoErro.EVENTO_REVOGADO, detalhe=GTV_REVOGADA)


SituacaoCTeOS = Literal["gerado", "sem_confirmacao", "autorizado", "nao_autorizado", "cancelado"]
SituacaoEvento = Literal["registrado", "duplicado", "recusado", "pendente"]


class EventoGravadoOut(BaseModel):
    tipo_evento: str
    sequencia: int
    situacao: SituacaoEvento = Field(
        description=(
            "registrado (135/134/136), duplicado (631), recusado (outro cStat) ou pendente (enviado sem "
            "desfecho conhecido)"
        )
    )
    cstat: str | None = None
    motivo: str | None = None
    protocolo: str | None = None
    comprovado: bool = Field(description="há procEventoCTe gravado")


class CTeOSGravadoOut(ComAvisos, SobreDocumento):
    chave: str
    numero: str | None = None
    serie: str | None = None
    ambiente: str
    situacao: SituacaoCTeOS = Field(
        description=(
            "gerado (assinado, não transmitido), sem_confirmacao (enviado sem resposta), autorizado, "
            "nao_autorizado (rejeitado ou sem autorização na consulta) ou cancelado"
        )
    )
    cstat: str | None = None
    motivo: str | None = None
    protocolo: str | None = None
    autorizado: bool = Field(description="true só com protocolo e cteOSProc gravados")
    cancelado_em: datetime | None = None
    eventos: list[EventoGravadoOut]


async def _gravado(db: AsyncSession, *, tenant: Tenant, chave: str) -> FiscalDocument:
    documento = await db.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant.id,
            FiscalDocument.tipo_documento == TipoDocumento.CTE_OS,
            FiscalDocument.chave == chave,
        )
    )
    if documento is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe=f"CT-e OS {chave} não encontrado para este tenant",
        )
    return documento


def _situacao(documento: FiscalDocument) -> SituacaoCTeOS:
    if documento.cancelado_em is not None:
        return "cancelado"
    if tem_autorizacao(documento):
        return "autorizado"
    if documento.codigo_status is None:
        return "gerado"
    if documento.codigo_status == "SEM_CONF":
        return "sem_confirmacao"
    return "nao_autorizado"


def _situacao_evento(evento: NfeEvento) -> SituacaoEvento:
    if evento.cstat is None:
        return "pendente"
    if evento.cstat in evento_servico.CSTAT_REGISTRADO:
        return "registrado"
    if evento.cstat in evento_servico.CSTAT_DUPLICADO:
        return "duplicado"
    return "recusado"


@router.get(
    "/cte-os/{chave}",
    response_model=CTeOSGravadoOut,
    summary="Situação do CT-e OS gravado neste tenant, com os eventos",
)
async def obter_cteos(
    chave: ChaveCTeOS,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> CTeOSGravadoOut:
    documento = await _gravado(db, tenant=tenant, chave=chave)
    eventos = (
        (
            await db.execute(
                select(NfeEvento)
                .where(NfeEvento.fiscal_document_id == documento.id)
                .order_by(NfeEvento.tipo_evento, NfeEvento.sequencia)
            )
        )
        .scalars()
        .all()
    )
    return CTeOSGravadoOut(
        chave=chave,
        numero=documento.numero,
        serie=documento.serie,
        ambiente=AmbienteFiscal(documento.ambiente).value,
        situacao=_situacao(documento),
        cstat=cstat_gravado(documento) or None,
        motivo=motivo_gravado(documento),
        protocolo=documento.protocolo if tem_autorizacao(documento) else None,
        autorizado=autorizacao_vigente(documento),
        cancelado_em=documento.cancelado_em,
        eventos=[
            EventoGravadoOut(
                tipo_evento=evento.tipo_evento,
                sequencia=evento.sequencia,
                situacao=_situacao_evento(evento),
                cstat=evento.cstat,
                motivo=evento.motivo,
                protocolo=evento.protocolo_evento,
                comprovado=evento.proc_evento is not None,
            )
            for evento in eventos
        ],
        avisos=avisos_do_xml(documento.xml_assinado),
    )


@router.get(
    "/cte-os/{chave}/xml",
    response_class=Response,
    summary="XML do CT-e OS gravado neste tenant (cteOSProc quando autorizado)",
    responses={
        200: {
            "content": {MEDIA_XML: {}},
            "description": "cteOSProc (CT-e OS assinado + protCTe) quando autorizado; senão, o CT-e OS assinado",
        },
        404: {"description": "chave sem CT-e OS neste tenant (`DOCUMENTO_NAO_ENCONTRADO`)"},
        409: {"description": "CT-e OS gravado sem XML nenhum (`DOCUMENTO_SEM_XML_AUTORIZADO`)"},
    },
)
async def xml_cteos(
    chave: ChaveCTeOS,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    documento = await _gravado(db, tenant=tenant, chave=chave)
    # O guardado, byte a byte: o autorizado quando há prova, senão o assinado que foi gerado ou enviado.
    conteudo = documento.xml_autorizado or documento.xml_assinado
    if not conteudo:
        # As rotas deste módulo sempre gravam o assinado, mas a coluna aceita nulo: 200 vazio nunca sai.
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
            detalhe=f"o CT-e OS {chave} está gravado sem XML (nem autorizado, nem assinado)",
        )
    return Response(content=conteudo.encode("utf-8"), media_type=MEDIA_XML)


__all__ = ["PERFIL_CTE_OS", "router"]
