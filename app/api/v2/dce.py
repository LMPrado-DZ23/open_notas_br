"""`/v2/dce/documentos` — a DC-e (modelo 99) no envelope único do contrato v2 (ONB-003, ONB-190/191).

Mesmas rotas e mesmo vocabulário do `/v2/{modelo}/documentos` da NF-e; o corpo é o da DC-e (`app.dce.pedido`). Este
router é incluído **antes** do genérico, e as rotas genéricas que ele não define (inutilização, séries, status,
contingência) respondem `409 CAPACIDADE_INDISPONIVEL` para a DC-e. A contingência off-line da DC-e é só do `/v1`
(como nos demais modelos, nenhum caminho do v2 grava `em_contingencia`).

**Quando usar**: declaração de conteúdo do transporte de bens por quem não é contribuinte do ICMS (Ajuste SINIEF
05/2021; Manual DC-e, Visão Geral §2.2.2). Não é documento de venda (§2.3.1).

ONB atendidos, cada um com teste que cita o id (`tests/test_dce_v2.py`):

- **ONB-010 a 013**: valores vêm prontos; o serviço confere (I06-20, W16-20, regras do Anexo I) e recusa, nunca corrige;
- **ONB-020/021**: idempotência por `referencia` com hash canônico do pedido; tentativa nova de pedido que terminou
  sem DC-e (`rejeitado`, `erro_envio`) usa outra referência com `substitui_referencia`;
- **ONB-022/023**: número do emissor, por CNPJ de quem assina, série e ambiente; a tentativa nova reaproveita o
  número da rejeitada (Visão Geral §5.1.4: a rejeitada "podendo ser corrigida e novamente transmitida");
- **ONB-030 a 033**: `autorizado` só com prova completa — cStat 100, `nProt` de **16** dígitos, a chave deste
  documento, `tpAmb` igual ao pedido e `dhRecbto`; sem prova, `situacao_incerta`;
- **ONB-040/041/052**: cancelamento 110111 idempotente por `idempotencia`, com o `procEventoDCe` por rota;
- **ONB-050/051**: `dceProc` com `ETag`/`X-Sha256` e DACE em PDF;
- **ONB-060**: aviso de webhook a cada mudança de estado;
- **ONB-070/074**: `simulacao` (autorizador em processo), `homologacao`, e `producao` recusada até a homologação
  real (habilitação do modelo e escopo `producao` conferidos antes).
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Response
from lxml import etree
from pydantic import AwareDatetime, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import dce
from app.api.deps import tenant_atual
from app.api.v1 import nfe_emissao
from app.api.v2.documentos import (
    A_RECONSULTAR,
    COM_XML,
    SUBSTITUIVEIS,
    DocumentoV2Out,
    EventoV2In,
    EventoV2Out,
    ProvaEventoOut,
    ProvaOut,
    avisar,
    buscar_registro,
    emissao_pode_estar_ativa,
    estado_com_prova,
    exigir_ambiente,
    fechado_por_outra_requisicao,
    registro_obrigatorio,
    verificar_cota,
)
from app.contrato_v2 import prova as provas
from app.contrato_v2.grupos import Estrito
from app.contrato_v2.modelos import MODELOS, ModeloV2
from app.contrato_v2.pedido import REFERENCIA, CalculoIn, hash_canonico
from app.core import auditoria
from app.core.ambiente import ambiente_do_contrato_v2, tp_amb_do_contrato_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.config import Settings, get_settings
from app.core.cota_emissao import EmissaoCota
from app.core.fiscal import FUSO_BRASILIA
from app.core.idempotencia import travar
from app.core.rejeicoes import com_orientacao
from app.core.transmissao import exigir_escopo_de_transmissao
from app.danfe import gerar as gerar_representacao
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.dce import evento, servico, servicos
from app.dce.autorizacao import CSTAT_AUTORIZADA, CSTAT_INCERTA
from app.dce.consulta import CSTAT_NAO_CONSTA
from app.dce.pedido import DocumentoDCeIn, EmissorDCeIn, cnpj_assinante, conferir
from app.dce.simulador import URL_SIMULADOR, SefazSimuladaDCe
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP

router = APIRouter(prefix="/dce", tags=["contrato-v2"])

MODELO = ModeloV2.DCE
NS = dce.NS
HTTP_200 = 200
HTTP_201 = 201
_PARSER = provas.PARSER_SEGURO


class PedidoDCeV2In(Estrito):
    """Pedido de emissão da DC-e no contrato v2 (envelope do DZ23: tags do leiaute + sufixo de unidade)."""

    referencia: str = Field(
        pattern=REFERENCIA, description="32 caracteres [A-Za-z0-9] gerados pelo cliente"
    )
    substitui_referencia: str | None = Field(
        default=None,
        pattern=REFERENCIA,
        description="tentativa anterior que terminou sem DC-e (rejeitada ou erro de envio)",
    )
    ambiente: Literal["simulacao", "homologacao", "producao"]
    calculo: CalculoIn
    dhEmi: AwareDatetime | None = Field(default=None, description="ISO 8601 com fuso")
    serie: int = Field(default=1, ge=0, le=909, description="0 a 909 (NT 2024.001 §8.1)")
    emissor: EmissorDCeIn
    documento: DocumentoDCeIn
    cenario_simulacao: Literal["autorizar", "rejeitar", "sem_resposta"] | None = None


# ----------------------------------------------------------------------------------- prova


def extrair_prova(xml_autorizado: str | None) -> dict[str, str | None]:
    """`infProt` do `dceProc`; campo ausente vira `None` (ONB-032)."""
    prova = provas.prova_vazia()
    if not xml_autorizado:
        return prova
    inf = etree.fromstring(xml_autorizado.encode("utf-8"), _PARSER).find(f".//{{{NS}}}infProt")
    assert (
        inf is not None
    )  # só se grava `dceProc` validado no procDCe_v1.00.xsd, que exige o infProt
    for campo, tag in (
        ("cStat", "cStat"),
        ("xMotivo", "xMotivo"),
        ("nProt", "nProt"),
        ("chave", "chDCe"),
        ("tpAmb", "tpAmb"),
        ("dhRecbto", "dhRecbto"),
        ("digVal", "digVal"),
    ):
        prova[campo] = (inf.findtext(f"{{{NS}}}{tag}") or "").strip() or None
    return prova


def prova_completa(prova: dict[str, str | None], *, tp_amb: str, chave: str | None) -> bool:
    """ONB-031 para a DC-e: cStat 100, `nProt` de 16 dígitos, a chave **deste** documento, `tpAmb` e `dhRecbto`."""
    return (
        prova["cStat"] in CSTAT_AUTORIZADA
        and bool(re.fullmatch(r"[0-9]{16}", prova["nProt"] or ""))
        and prova["chave"] == chave
        and prova["tpAmb"] == tp_amb
        and provas.instante(prova["dhRecbto"]) is not None
    )


def _estado(documento: FiscalDocument, registro: DocumentoV2) -> str:
    """Desfecho da transmissão no vocabulário da ONB-030 (a DC-e não tem denegação nem lote em processamento).

    Com prova completa, a DC-e cancelada (`cancelado_em`, gravado pelo evento ou pela consulta 101) é `cancelado`: o
    protocolo de autorização que ela guarda não a faz autorizada.
    """
    if documento.xml_autorizado:
        prova = extrair_prova(documento.xml_autorizado)
        return estado_com_prova(
            cancelada=documento.cancelado_em is not None,
            prova_ok=prova_completa(prova, tp_amb=_tp(registro), chave=documento.chave),
        )
    if documento.codigo_status in CSTAT_INCERTA | {servico.SEM_CONFIRMACAO}:
        return "situacao_incerta"
    return "rejeitado"


def _tp(registro: DocumentoV2) -> str:
    return tp_amb_do_contrato_v2(registro.ambiente)


async def _documento(db: AsyncSession, registro: DocumentoV2) -> FiscalDocument | None:
    if registro.fiscal_document_id is None:
        return None
    return await db.get(FiscalDocument, registro.fiscal_document_id)


def _saida(
    registro: DocumentoV2, documento: FiscalDocument | None, *, ja_existia: bool = False
) -> DocumentoV2Out:
    prova = extrair_prova(documento.xml_autorizado if documento else None)
    return DocumentoV2Out(
        modelo=registro.modelo,
        referencia=registro.referencia,
        estado=registro.estado,
        ja_existia=ja_existia,
        ambiente=registro.ambiente,
        autoridade="simulador" if registro.ambiente == "simulacao" else "sefaz",
        numero=int(documento.numero) if documento and documento.numero else None,
        serie=int(documento.serie) if documento and documento.serie else None,
        chave=documento.chave if documento else None,
        prova=ProvaOut(**prova),
        rejeicao=com_orientacao(dce.MODELO, registro.rejeicao),
        leiaute=dce.LEIAUTE,
        calculo=registro.calculo,
        substitui_referencia=registro.substitui_referencia,
        sequencia_aviso=registro.sequencia_aviso,
    )


async def _fechado(db: AsyncSession, registro: DocumentoV2, documento: FiscalDocument) -> bool:
    """Depois da rede: relê o documento fiscal e o registro com trava (nessa ordem) e diz se outra requisição
    já gravou estado com prova (autorizado ou cancelado), que nenhuma resposta atrasada troca."""
    await servico.reler(db, documento)
    return await fechado_por_outra_requisicao(db, registro)


def _simulacao(registro: DocumentoV2) -> bool:
    return registro.ambiente == "simulacao"


def _url(registro: DocumentoV2, servico_ws: str) -> str:
    if _simulacao(registro):
        return URL_SIMULADOR
    return servicos.url(servico_ws, tp_amb=_tp(registro))


def _circuito(registro: DocumentoV2) -> str:
    # A simulação não abre (nem fecha) o circuito do autorizador real.
    return "simulador:dce" if _simulacao(registro) else servico.CIRCUITO


# ----------------------------------------------------------------------------------- emissão


async def _numero_reaproveitado(
    db: AsyncSession, tenant: Tenant, pedido: PedidoDCeV2In
) -> int | None:
    """ONB-021/022: confere a tentativa anterior e devolve o número dela, se ainda puder ser usado."""
    if pedido.substitui_referencia is None:
        return None
    await travar(db, tenant.id, f"v2:{MODELO}:{pedido.substitui_referencia}")
    anterior = await buscar_registro(db, tenant, MODELO, pedido.substitui_referencia)
    if anterior is None:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"substitui_referencia {pedido.substitui_referencia} não existe",
        )
    if anterior.estado not in SUBSTITUIVEIS:
        raise ErroDeCliente(
            CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL,
            detalhe=f"a referência anterior está em {anterior.estado}",
        )
    documento = await _documento(db, anterior)
    ja_reaproveitado = await db.scalar(
        select(DocumentoV2.id).where(
            DocumentoV2.tenant_id == tenant.id,
            DocumentoV2.modelo == str(MODELO),
            DocumentoV2.substitui_referencia == anterior.referencia,
        )
    )
    # Rejeição não consome o número (Visão Geral §5.1.4); a mesma série, o mesmo ambiente e o mesmo assinante.
    if (
        documento is None
        or ja_reaproveitado is not None
        or documento.protocolo
        or documento.serie != str(pedido.serie)
        or anterior.ambiente != pedido.ambiente
        or (documento.chave or "")[6:20] != cnpj_assinante(pedido.emissor, pedido.documento.emit)
    ):
        return None
    return int(documento.numero or 0) or None


@router.post(
    "/documentos",
    response_model=DocumentoV2Out,
    status_code=HTTP_201,
    summary="Emite a DC-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-190)",
    description=dce.APLICABILIDADE,
    responses={
        200: {"description": "Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir"},
        409: {"description": "Referência com outro corpo, emissor fora desta entrega"},
        422: {
            "description": "Pedido inválido, regra do leiaute (inclusive C02-30) ou total divergente"
        },
        504: {"description": "Autorizador sem resposta: reconsulte antes de qualquer reenvio"},
    },
)
async def emitir(
    pedido: PedidoDCeV2In,
    response: Response,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=120),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
    cota: EmissaoCota = Depends(nfe_emissao.obter_cota),
) -> DocumentoV2Out:
    if idempotency_key != pedido.referencia:
        raise ErroDeCliente(CodigoErro.IDEMPOTENCIA_CABECALHO_DIVERGENTE)
    exigir_ambiente(pedido.ambiente, settings, tenant, MODELO)
    exigir_escopo_de_transmissao(tenant)

    dados = pedido.model_dump(mode="json", exclude_none=True)
    hash_pedido = hash_canonico(dados)
    await travar(db, tenant.id, f"v2:{MODELO}:{pedido.referencia}")
    existente = await buscar_registro(db, tenant, MODELO, pedido.referencia)
    if existente is not None:
        if existente.hash_pedido != hash_pedido:
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_CONFLITO,
                hash_guardado=existente.hash_pedido,
                hash_recebido=hash_pedido,
            )
        response.status_code = HTTP_200
        return _saida(existente, await _documento(db, existente), ja_existia=True)

    # A data do leiaute é a de Brasília: AAMM da chave e `dhEmi`.
    momento = (pedido.dhEmi or datetime.now(UTC)).astimezone(FUSO_BRASILIA)
    totais = conferir(
        pedido.emissor, pedido.documento, dh_emissao=momento, ambiente=_tp_do_pedido(pedido)
    )
    numero = await _numero_reaproveitado(db, tenant, pedido)
    await verificar_cota(cota, tenant)
    certificado = await servico.certificado_do_assinante(
        db, tenant, cnpj_assinante(pedido.emissor, pedido.documento.emit)
    )
    registro = DocumentoV2(
        tenant_id=tenant.id,
        modelo=str(MODELO),
        referencia=pedido.referencia,
        hash_pedido=hash_pedido,
        substitui_referencia=pedido.substitui_referencia,
        ambiente=pedido.ambiente,
        estado="recebido",
        calculo=dados["calculo"],
        sequencia_aviso=0,
    )
    url = _url(registro, servicos.AUTORIZACAO)
    db.add(registro)
    await db.flush()
    documento = await servico.gerar_documento(
        db,
        tenant=tenant,
        emissor=pedido.emissor,
        documento=pedido.documento,
        totais=totais,
        serie=pedido.serie,
        ambiente=ambiente_do_contrato_v2(pedido.ambiente),
        dh_emissao=momento,
        certificado=certificado,
        numero=numero,
    )
    registro.fiscal_document_id = documento.id
    registro.estado = "processando"
    # Gravado antes do envio: um timeout vira `situacao_incerta` reconsultável, nunca "autorizado" sem prova.
    await db.commit()

    transporte = (
        SefazSimuladaDCe(pedido.cenario_simulacao or "autorizar")
        if _simulacao(registro)
        else transporte_real
    )
    try:
        await servico.transmitir(
            db, documento, transporte=transporte, url=url, circuito=_circuito(registro)
        )
    except CircuitoAberto as exc:
        registro.estado = "erro_envio"
        await avisar(db, tenant, registro)
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
            referencia=pedido.referencia,
        ) from exc
    except ErroSefazDefinitivo as exc:
        if not await _fechado(db, registro, documento):
            registro.estado = "erro_envio"
            registro.rejeicao = {"cStat": None, "xMotivo": str(exc)[:255]}
            await avisar(db, tenant, registro)
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"o autorizador recusou o envelope da DC-e ({exc}); a DC-e não foi recebida",
            motivo=str(exc),
        ) from exc
    except ErroTransporte as exc:
        await servico.anotar_falha(db, documento, codigo=servico.SEM_CONFIRMACAO, mensagem=str(exc))
        if not await fechado_por_outra_requisicao(db, registro):
            registro.estado = "situacao_incerta"
            await avisar(db, tenant, registro)
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_TIMEOUT,
            detalhe=str(exc) or "o autorizador não respondeu depois do envio",
            pode_ter_sido_processada=True,
            referencia=pedido.referencia,
        ) from exc

    fechado = await _fechado(db, registro, documento)
    if not fechado:
        registro.estado = _estado(documento, registro)
        if registro.estado == "rejeitado":
            registro.rejeicao = {
                "cStat": documento.codigo_status,
                "xMotivo": documento.mensagem_status,
            }
    await auditoria.registrar(
        db,
        acao=f"v2.{MODELO}.emitir",
        recurso_tipo="documento_v2",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=documento.chave,
        resultado=registro.estado,
        detalhe={
            "idempotency_key": pedido.referencia,
            "cstat": documento.codigo_status,
            "ambiente": pedido.ambiente,
            "modelo": str(MODELO),
        },
    )
    if not fechado:
        await avisar(db, tenant, registro)
    await db.commit()
    return _saida(registro, documento)


def _tp_do_pedido(pedido: PedidoDCeV2In) -> str:
    return tp_amb_do_contrato_v2(pedido.ambiente)


# ----------------------------------------------------------------------------------- consulta


@router.get(
    "/documentos/{referencia}",
    response_model=DocumentoV2Out,
    summary="Estado da DC-e com prova, sem ir à autoridade",
)
async def consultar(
    referencia: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> DocumentoV2Out:
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    return _saida(registro, await _documento(db, registro))


@router.post(
    "/documentos/{referencia}/reconsultar",
    response_model=DocumentoV2Out,
    summary="Consulta a autoridade agora e grava o veredito (nunca reenvia)",
)
async def reconsultar(
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
) -> DocumentoV2Out:
    await travar(db, tenant.id, f"v2:{MODELO}:{referencia}")
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    documento = await _documento(db, registro)
    if registro.estado not in A_RECONSULTAR or documento is None:
        return _saida(registro, documento)
    url = _url(registro, servicos.CONSULTA)
    transporte = SefazSimuladaDCe() if _simulacao(registro) else transporte_real
    # Vale o estado de quando a pergunta sai: a emissão pode terminar antes de a resposta chegar.
    emissao_ativa = emissao_pode_estar_ativa(registro)
    try:
        situacao = await servico.consultar(db, documento, transporte=transporte, url=url)
    except ErroSefazDefinitivo as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"o autorizador recusou a consulta ({exc}); nada foi gravado",
            motivo=str(exc),
            referencia=referencia,
        ) from exc
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"consulta sem resposta válida: {exc}",
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from exc
    # `servico.consultar` já releu o documento com trava; agora o registro.
    fechado = await fechado_por_outra_requisicao(db, registro)
    anterior = registro.estado
    if not fechado and documento.xml_autorizado:
        registro.estado = _estado(documento, registro)
        registro.rejeicao = None
    elif not fechado and situacao.cstat == CSTAT_NAO_CONSTA and not emissao_ativa:
        # "Não consta" depois que a emissão terminou: nada chegou à autoridade; a tentativa pode ser substituída.
        registro.estado = "erro_envio"
        registro.rejeicao = {"cStat": situacao.cstat, "xMotivo": situacao.motivo}
    if registro.estado != anterior:
        await avisar(db, tenant, registro)
    await auditoria.registrar(
        db,
        acao=f"v2.{MODELO}.reconsultar",
        recurso_tipo="documento_v2",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=documento.chave,
        resultado=registro.estado,
        detalhe={"chave": documento.chave, "cstat": situacao.cstat, "idempotency_key": referencia},
    )
    await db.commit()
    return _saida(registro, documento)


@router.get(
    "/documentos/{referencia}/xml",
    summary="XML autorizado com o protocolo (dceProc)",
    responses={200: {"content": {"application/xml": {}}}, 409: {"description": "Sem prova"}},
)
async def xml_documento(
    referencia: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> Response:
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    documento = await _documento(db, registro)
    if registro.estado not in COM_XML or documento is None or not documento.xml_autorizado:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO, detalhe=f"estado atual: {registro.estado}"
        )
    return _xml(documento.xml_autorizado.encode("utf-8"))


def _xml(corpo: bytes) -> Response:
    resumo = hashlib.sha256(corpo).hexdigest()
    return Response(
        content=corpo,
        media_type="application/xml",
        headers={"ETag": f'"{resumo}"', "X-Sha256": resumo},
    )


@router.get(
    "/documentos/{referencia}/pdf",
    summary="DACE gerada do XML; sem prova, com a marca de sem valor fiscal (ONB-051)",
    response_class=Response,
    responses={
        200: {"content": {"application/pdf": {}}, "description": "PDF"},
        304: {"description": "If-None-Match igual ao ETag: o PDF não mudou"},
        409: {"description": "Documento sem XML gerado"},
    },
)
async def pdf_documento(
    referencia: str,
    formato: Literal["dace", "dace_resumida"] | None = Query(
        default=None, description="dace (completa, padrão) ou dace_resumida (Anexo II §2.5)"
    ),
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    documento = await _documento(db, registro)
    xml = (documento.xml_autorizado or documento.xml_assinado) if documento else None
    if not xml:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
            detalhe=f"nenhum XML foi gerado para o documento (estado: {registro.estado})",
        )
    pdf = gerar_representacao(
        "dce", xml.encode("utf-8"), formato=formato or "dace", simulacao=_simulacao(registro)
    )
    resumo = hashlib.sha256(pdf).hexdigest()
    cabecalhos = {"ETag": f'"{resumo}"', "X-Sha256": resumo, "Cache-Control": "no-cache"}
    if if_none_match == cabecalhos["ETag"]:
        return Response(status_code=304, headers=cabecalhos)
    return Response(content=pdf, media_type="application/pdf", headers=cabecalhos)


# ----------------------------------------------------------------------------------- eventos


def _prova_evento(proc: str | None) -> ProvaEventoOut:
    if not proc:
        return ProvaEventoOut()
    raiz = etree.fromstring(proc.encode("utf-8"), _PARSER)

    def campo(caminho: str) -> str | None:
        return (raiz.findtext(caminho) or "").strip() or None

    retorno = f"{{{NS}}}retEventoDCe/{{{NS}}}infEvento/{{{NS}}}"
    return ProvaEventoOut(
        cStat=campo(f"{retorno}cStat"),
        xMotivo=campo(f"{retorno}xMotivo"),
        nProt=campo(f"{retorno}nProt"),
        tpEvento=campo(f"{{{NS}}}eventoDCe/{{{NS}}}infEvento/{{{NS}}}tpEvento"),
        nSeqEvento=campo(f"{{{NS}}}eventoDCe/{{{NS}}}infEvento/{{{NS}}}nSeqEvento"),
        dhRegEvento=campo(f"{retorno}dhRegEvento"),
    )


async def _saida_evento(db: AsyncSession, item: EventoV2, *, ja_existia: bool) -> EventoV2Out:
    registrado = await db.get(NfeEvento, item.nfe_evento_id) if item.nfe_evento_id else None
    return EventoV2Out(
        tipo=item.tipo,
        idempotencia=item.idempotencia,
        estado=item.estado,
        ja_existia=ja_existia,
        sequencia=registrado.sequencia if registrado else None,
        prova_evento=_prova_evento(registrado.proc_evento if registrado else None),
        rejeicao=com_orientacao(dce.MODELO, item.rejeicao),
    )


def _justificativa(dados: dict[str, str]) -> str:
    texto = (dados.get("justificativa") or "").strip()
    if not evento.MIN_JUSTIFICATIVA <= len(texto) <= evento.MAX_JUSTIFICATIVA:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                f"`dados.justificativa` precisa ter {evento.MIN_JUSTIFICATIVA} a "
                f"{evento.MAX_JUSTIFICATIVA} caracteres (xJust, Manual DC-e, Visão Geral §5.5.1)"
            ),
            detalhes=[{"campo": "dados.justificativa", "recebido": len(texto)}],
        )
    return texto


@router.post(
    "/documentos/{referencia}/eventos",
    response_model=EventoV2Out,
    status_code=HTTP_201,
    summary="Cancela a DC-e (110111) com prova; idempotente por `idempotencia` (ONB-040/041)",
)
async def pedir_evento(
    referencia: str,
    pedido: EventoV2In,
    response: Response,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
) -> EventoV2Out:
    exigir_escopo_de_transmissao(tenant)
    definicao = MODELOS[MODELO].evento(pedido.tipo)
    if definicao is None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_INEXISTENTE_NO_MODELO,
            detalhe=f"a DC-e não tem o evento {pedido.tipo!r} (Manual DC-e, Visão Geral §3.1: só o cancelamento)",
        )
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    hash_pedido = hash_canonico(pedido.model_dump(mode="json"))
    await travar(db, tenant.id, f"v2ev:{registro.id}:{pedido.idempotencia}")
    item = await db.scalar(
        select(EventoV2).where(
            EventoV2.documento_id == registro.id, EventoV2.idempotencia == pedido.idempotencia
        )
    )
    if item is not None:
        if item.hash_pedido != hash_pedido:
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_CONFLITO,
                hash_guardado=item.hash_pedido,
                hash_recebido=hash_pedido,
            )
        if item.estado != "situacao_incerta":
            response.status_code = HTTP_200
            return await _saida_evento(db, item, ja_existia=True)
        # Sem desfecho: o mesmo pedido reenvia a mesma intenção (um 573 depois dela vale como aceite).
    elif registro.estado != "autorizado":
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"{pedido.tipo} pede DC-e autorizada; estado atual: {registro.estado}",
        )
    justificativa = _justificativa(pedido.dados)
    documento = await _documento(db, registro)
    assert documento is not None  # `autorizado` (ou evento já pedido) só existe com documento
    url = _url(registro, servicos.EVENTO)
    #: Primeira tentativa deste pedido: nenhuma transmissão anterior pode ter registrado o evento.
    primeira = item is None
    if item is None:
        item = EventoV2(
            tenant_id=tenant.id,
            documento_id=registro.id,
            tipo=pedido.tipo,
            idempotencia=pedido.idempotencia,
            hash_pedido=hash_pedido,
            estado="situacao_incerta",
        )
        db.add(item)
        await db.commit()
    transporte = SefazSimuladaDCe() if _simulacao(registro) else transporte_real
    try:
        resultado = await servico.cancelar(
            db,
            tenant=tenant,
            documento=documento,
            justificativa=justificativa,
            transporte=transporte,
            url=url,
        )
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
            referencia=referencia,
        ) from exc
    except ErroSefazDefinitivo as exc:
        # SOAP Fault na primeira tentativa: o autorizador respondeu e nada registrou. Numa repetição, a tentativa
        # anterior pode ter registrado: o evento continua sem desfecho.
        if primeira:
            await _fechado(db, registro, documento)
            item.estado = "rejeitado"
            item.rejeicao = {"cStat": None, "xMotivo": str(exc)[:255]}
            await avisar(db, tenant, registro, tipo_evento="evento.rejeitado", evento=pedido.tipo)
            await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe=f"o autorizador recusou o envelope do evento ({exc}); nada foi registrado",
            motivo=str(exc),
        ) from exc
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_TIMEOUT,
            detalhe=f"{exc}; o evento ficou sem desfecho. Repita o MESMO pedido",
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from exc
    # `servico.cancelar` gravou e confirmou o evento; o registro do v2 é relido com trava antes do aviso.
    await _fechado(db, registro, documento)
    if resultado.aceito:
        item.estado = "registrado"
        item.nfe_evento_id = resultado.registro.id
        if resultado.cancelou:
            registro.estado = "cancelado"
        await avisar(db, tenant, registro, tipo_evento="evento.registrado", evento=pedido.tipo)
        await avisar(db, tenant, registro)
    else:
        item.estado = "rejeitado"
        item.rejeicao = {"cStat": resultado.registro.cstat, "xMotivo": resultado.registro.motivo}
        await avisar(db, tenant, registro, tipo_evento="evento.rejeitado", evento=pedido.tipo)
    await db.commit()
    return await _saida_evento(db, item, ja_existia=False)


@router.get(
    "/documentos/{referencia}/eventos",
    response_model=list[EventoV2Out],
    summary="Linha do tempo de eventos da DC-e com prova",
)
async def listar_eventos(
    referencia: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> list[EventoV2Out]:
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    itens = (
        await db.scalars(
            select(EventoV2)
            .where(EventoV2.documento_id == registro.id)
            .order_by(EventoV2.created_at, EventoV2.id)
        )
    ).all()
    return [await _saida_evento(db, item, ja_existia=False) for item in itens]


@router.get(
    "/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
    summary="XML do evento com o protocolo (procEventoDCe, ONB-052)",
    responses={200: {"content": {"application/xml": {}}}},
)
async def xml_evento(
    referencia: str,
    tipo: str,
    sequencia: int,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    definicao = MODELOS[MODELO].evento(tipo)
    gravado = None
    if definicao is not None and registro.fiscal_document_id is not None:
        gravado = await db.scalar(
            select(NfeEvento).where(
                NfeEvento.fiscal_document_id == registro.fiscal_document_id,
                NfeEvento.tipo_evento == definicao.codigo,
                NfeEvento.sequencia == sequencia,
            )
        )
    if gravado is None or not gravado.proc_evento:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
            detalhe=f"não há evento {tipo} sequência {sequencia} registrado com prova",
        )
    return _xml(gravado.proc_evento.encode("utf-8"))


__all__ = ["PedidoDCeV2In", "extrair_prova", "prova_completa", "router"]
