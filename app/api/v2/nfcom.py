"""`/v2/nfcom/documentos` — a NFCom (modelo 62) no envelope único do contrato v2 (ONB-003, ONB-190/191).

Mesmas rotas e mesmo vocabulário do `/v2/{modelo}/documentos` da NF-e; o corpo é o da NFCom
(`app.nfcom.pedido`). Este router é incluído **antes** do genérico, e as rotas genéricas que ele não define
(inutilização, séries, status, contingência) respondem `409 CAPACIDADE_INDISPONIVEL` para a NFCom.

ONB atendidos, cada um com teste que cita o id (`tests/test_nfcom_v2.py`):

- **ONB-010 a 013**: tributos e totais vêm prontos; o serviço confere (NBR 5891, soma dos itens com o sinal do
  `cClass`, regras do Anexo I) e recusa, nunca corrige;
- **ONB-020/021**: idempotência por `referencia` com hash canônico do pedido; tentativa nova de pedido que terminou
  sem nota (`rejeitado`, `erro_envio`) usa outra referência com `substitui_referencia`;
- **ONB-022/023**: número do emissor, por identidade, modelo, série e ambiente; a tentativa nova reaproveita o
  número da rejeitada (MOC NFCom 1.00a §4.2.6: a rejeitada "podendo ser corrigida e novamente transmitida");
- **ONB-030 a 033**: `autorizado` só com prova completa — cStat 100/150, `nProt` de **16** dígitos (§7.4), chave
  de 44 com DV e modelo 62, `tpAmb` igual ao pedido e `dhRecbto`; sem prova, `situacao_incerta`;
- **ONB-040/041/052**: cancelamento 110111 idempotente por `idempotencia`, com o `procEventoNFCom` por rota;
- **ONB-050/051**: `nfcomProc` com `ETag`/`X-Sha256` e DANFE-COM em PDF;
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

from app import nfcom
from app.api.deps import tenant_atual
from app.api.v1 import nfe_emissao
from app.api.v1.nfcom import EventoFiscoOut, eventos_fisco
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
from app.db.models.webservice_sefaz import ServicoSefaz
from app.db.session import get_session
from app.nfcom import evento, servico
from app.nfcom.autorizacao import CSTAT_AUTORIZADA, CSTAT_INCERTA
from app.nfcom.consulta import CSTAT_NAO_CONSTA
from app.nfcom.pedido import DocumentoNFComIn, EmitenteNFComIn, conferir
from app.nfcom.simulador import URL_SIMULADOR, SefazSimuladaNFCom
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from notasbr.cadastros import cnpj_valido

router = APIRouter(prefix="/nfcom", tags=["contrato-v2"])

MODELO = ModeloV2.NFCOM
NS = nfcom.NS
HTTP_200 = 200
HTTP_201 = 201
_PARSER = provas.PARSER_SEGURO


class PedidoNFComV2In(Estrito):
    """Pedido de emissão da NFCom no contrato v2 (envelope do DZ23: tags do leiaute + sufixo de unidade)."""

    referencia: str = Field(
        pattern=REFERENCIA, description="32 caracteres [A-Za-z0-9] gerados pelo cliente"
    )
    substitui_referencia: str | None = Field(
        default=None,
        pattern=REFERENCIA,
        description="tentativa anterior que terminou sem nota (rejeitada ou erro de envio)",
    )
    ambiente: Literal["simulacao", "homologacao", "producao"]
    calculo: CalculoIn
    dhEmi: AwareDatetime | None = Field(default=None, description="ISO 8601 com fuso")
    serie: int = Field(default=1, ge=0, le=999)
    emitente: EmitenteNFComIn
    documento: DocumentoNFComIn
    cenario_simulacao: Literal["autorizar", "rejeitar", "sem_resposta"] | None = None


# ----------------------------------------------------------------------------------- prova


def extrair_prova(xml_autorizado: str | None) -> dict[str, str | None]:
    """`infProt` do `nfcomProc`; campo ausente vira `None` (ONB-032)."""
    prova = provas.prova_vazia()
    if not xml_autorizado:
        return prova
    inf = etree.fromstring(xml_autorizado.encode("utf-8"), _PARSER).find(f".//{{{NS}}}infProt")
    assert (
        inf is not None
    )  # só se grava `nfcomProc` validado no procNFCom_v1.00.xsd, que exige o infProt
    for campo, tag in (
        ("cStat", "cStat"),
        ("xMotivo", "xMotivo"),
        ("nProt", "nProt"),
        ("chave", "chNFCom"),
        ("tpAmb", "tpAmb"),
        ("dhRecbto", "dhRecbto"),
        ("digVal", "digVal"),
    ):
        prova[campo] = (inf.findtext(f"{{{NS}}}{tag}") or "").strip() or None
    return prova


def prova_completa(prova: dict[str, str | None], *, tp_amb: str, chave: str | None) -> bool:
    """ONB-031 para a NFCom: cStat 100/150, `nProt` de 16 dígitos, a chave **deste** documento, `tpAmb` e `dhRecbto`."""
    return (
        prova["cStat"] in CSTAT_AUTORIZADA
        and bool(re.fullmatch(r"[0-9]{16}", prova["nProt"] or ""))
        and prova["chave"] == chave
        and prova["tpAmb"] == tp_amb
        and provas.instante(prova["dhRecbto"]) is not None
    )


def _estado(documento: FiscalDocument, registro: DocumentoV2) -> str:
    """Desfecho da transmissão no vocabulário da ONB-030 (a NFCom não tem denegação nem lote em processamento).

    Com prova completa, a NFCom cancelada (`cancelado_em`, gravado só com o `procEventoNFCom` do cancelamento) é
    `cancelado`: o protocolo de autorização que ela guarda não a faz autorizada. O 101 da consulta sem esse evento
    deixa a situação incerta.
    """
    if documento.xml_autorizado:
        prova = extrair_prova(documento.xml_autorizado)
        return estado_com_prova(
            cancelada=documento.cancelado_em is not None,
            prova_ok=prova_completa(prova, tp_amb=_tp(registro), chave=documento.chave)
            and not servico.encerrada_sem_prova(documento),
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
        rejeicao=com_orientacao(nfcom.MODELO, registro.rejeicao),
        leiaute=nfcom.LEIAUTE,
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


async def _url(
    db: AsyncSession, registro: DocumentoV2, uf: str, servico_sefaz: ServicoSefaz
) -> str:
    if _simulacao(registro):
        return URL_SIMULADOR
    return await servico.url_servico(db, uf=uf, ambiente=_tp(registro), servico=servico_sefaz)


def _circuito(registro: DocumentoV2, uf: str, operacao: str) -> str:
    # A simulação não abre (nem fecha) o circuito do autorizador real da UF.
    return f"simulador:{operacao}" if _simulacao(registro) else servico.circuito(uf)


# ----------------------------------------------------------------------------------- emissão


async def _numero_reaproveitado(
    db: AsyncSession, tenant: Tenant, pedido: PedidoNFComV2In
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
    # Rejeição não consome o número no autorizador (MOC NFCom 1.00a §4.2.6); o mesmo emitente (a numeração é por
    # CNPJ: o número de outra filial sairia de novo na sequência desta), a mesma série e o mesmo ambiente.
    if (
        documento is None
        or ja_reaproveitado is not None
        or documento.protocolo
        or (documento.chave or "")[6:20] != pedido.emitente.CNPJ
        or documento.serie != str(pedido.serie)
        or anterior.ambiente != pedido.ambiente
    ):
        return None
    return int(documento.numero or 0) or None


@router.post(
    "/documentos",
    response_model=DocumentoV2Out,
    status_code=HTTP_201,
    summary="Emite a NFCom: confere, numera, monta, assina, valida no XSD e transmite (ONB-190)",
    responses={
        200: {"description": "Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir"},
        409: {"description": "Referência com outro corpo, capacidade fora desta entrega"},
        422: {"description": "Pedido inválido, regra do leiaute, tributo ou total divergente"},
        504: {"description": "Autorizador sem resposta: reconsulte antes de qualquer reenvio"},
    },
)
async def emitir(
    pedido: PedidoNFComV2In,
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

    # A data do leiaute é a de Brasília: AAMM da chave, `dhEmi` e o ano do `vTotDFe` (NT 2026.004 §4).
    momento = (pedido.dhEmi or datetime.now(UTC)).astimezone(FUSO_BRASILIA)
    totais = conferir(pedido.emitente, pedido.documento, dh_emissao=momento)
    numero = await _numero_reaproveitado(db, tenant, pedido)
    await verificar_cota(cota, tenant)
    certificado = await servico.certificado_do_emitente(db, tenant, pedido.emitente.CNPJ)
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
    uf = pedido.emitente.enderEmit.UF
    url = await _url(db, registro, uf, ServicoSefaz.NFCOM_RECEPCAO)
    db.add(registro)
    await db.flush()
    documento = await servico.gerar_documento(
        db,
        tenant=tenant,
        emitente=pedido.emitente,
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
        SefazSimuladaNFCom(pedido.cenario_simulacao or "autorizar")
        if _simulacao(registro)
        else transporte_real
    )
    try:
        await servico.transmitir(
            db,
            documento,
            transporte=transporte,
            url=url,
            circuito=_circuito(registro, uf, "nfcom"),
        )
    except CircuitoAberto as exc:
        registro.estado = "erro_envio"
        await avisar(db, tenant, registro)
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {uf}; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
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
            detalhe=f"o autorizador recusou o envelope da NFCom ({exc}); a NFCom não foi recebida",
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


# ----------------------------------------------------------------------------------- consulta


@router.get(
    "/documentos/{referencia}",
    response_model=DocumentoV2Out,
    summary="Estado da NFCom com prova, sem ir à autoridade",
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
    # Autorizada também é consultada: a consulta traz os eventos de marcação do Fisco (MOC §3.6.2, ONB-191).
    if (
        registro.estado not in A_RECONSULTAR and registro.estado != "autorizado"
    ) or documento is None:
        return _saida(registro, documento)
    uf = servico.uf_do_documento(documento)
    url = await _url(db, registro, uf, ServicoSefaz.NFCOM_CONSULTA)
    transporte = SefazSimuladaNFCom() if _simulacao(registro) else transporte_real
    # Vale o estado de quando a pergunta sai: a emissão pode terminar antes de a resposta chegar.
    emissao_ativa = emissao_pode_estar_ativa(registro)
    try:
        situacao = await servico.consultar(db, documento, transporte=transporte, url=url)
    except ErroSefazDefinitivo as exc:
        # SOAP Fault: o autorizador respondeu e recusou a consulta; o estado não muda.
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
    if documento.xml_autorizado and registro.estado in A_RECONSULTAR | {"autorizado"}:
        # Também a autorizada: a consulta pode ter trazido o cancelamento com prova, ou o 101 sem ela.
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
    "/documentos/{referencia}/eventos-fisco",
    response_model=list[EventoFiscoOut],
    summary="Eventos de marcação do Fisco gravados com prova pela reconsulta (ONB-191; MOC NFCom §3.6.2)",
)
async def listar_eventos_fisco(
    referencia: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> list[EventoFiscoOut]:
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    documento = await _documento(db, registro)
    if documento is None:
        return []
    return eventos_fisco(await servico.situacao_fiscal(db, documento))


@router.get(
    "/documentos/{referencia}/xml",
    summary="XML autorizado com o protocolo (nfcomProc)",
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
    summary="DANFE-COM gerado do XML; sem prova, com a marca de sem valor fiscal (ONB-051)",
    response_class=Response,
    responses={
        200: {"content": {"application/pdf": {}}, "description": "PDF"},
        304: {"description": "If-None-Match igual ao ETag: o PDF não mudou"},
        409: {"description": "Documento sem XML gerado"},
    },
)
async def pdf_documento(
    referencia: str,
    formato: Literal["danfecom"] | None = Query(default=None, description="só danfecom"),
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
        "nfcom", xml.encode("utf-8"), formato=formato or "danfecom", simulacao=_simulacao(registro)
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

    retorno = f"{{{NS}}}retEventoNFCom/{{{NS}}}infEvento/{{{NS}}}"
    return ProvaEventoOut(
        cStat=campo(f"{retorno}cStat"),
        xMotivo=campo(f"{retorno}xMotivo"),
        nProt=campo(f"{retorno}nProt"),
        tpEvento=campo(f"{{{NS}}}eventoNFCom/{{{NS}}}infEvento/{{{NS}}}tpEvento"),
        nSeqEvento=campo(f"{{{NS}}}eventoNFCom/{{{NS}}}infEvento/{{{NS}}}nSeqEvento"),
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
        rejeicao=com_orientacao(nfcom.MODELO, item.rejeicao),
    )


def _justificativa(dados: dict[str, str]) -> str:
    texto = (dados.get("justificativa") or "").strip()
    if not evento.MIN_JUSTIFICATIVA <= len(texto) <= evento.MAX_JUSTIFICATIVA:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                f"`dados.justificativa` precisa ter {evento.MIN_JUSTIFICATIVA} a "
                f"{evento.MAX_JUSTIFICATIVA} caracteres (xJust, MOC NFCom 1.00a §6.1)"
            ),
            detalhes=[{"campo": "dados.justificativa", "recebido": len(texto)}],
        )
    return texto


#: `dados` de cada evento do emitente: chaves aceitas (as demais são recusadas, nada é ignorado em silêncio). Os
#: nomes são as tags da NT 2026.001 v1.01 §3 (`pgto`) e o elo do 110301 com a vinculação pela idempotência dela.
_DADOS_EVENTO = {
    "cancelamento": frozenset({"justificativa"}),
    "vinculacao_pagamento": frozenset(
        {"nPag", "idTransacao", "tpMeioPgto", "CNPJReceb", "CNPJBasePSP"}
    ),
    "cancelamento_vinculacao": frozenset({"idempotencia_vinculacao"}),
}


def _conferir_dados(tipo: str, dados: dict[str, str]) -> None:
    sobra = sorted(set(dados) - _DADOS_EVENTO[tipo])
    if sobra:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO, detalhe=f"`dados` do evento {tipo} não aceita {sobra}"
        )
    if tipo == "cancelamento":
        _justificativa(dados)
        return
    faltam = sorted(_DADOS_EVENTO[tipo] - {"nPag"} - set(dados))
    if faltam:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO, detalhe=f"`dados` do evento {tipo} sem {faltam}"
        )
    if tipo == "vinculacao_pagamento" and not cnpj_valido(dados["CNPJReceb"]):
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                f"CNPJ do recebedor do pagamento inválido [nPag: {dados.get('nPag', '1')}] "
                "(NT NFCom 2026.001 v1.01 §3, L11, 1001)"
            ),
        )


async def _protocolo_da_vinculacao(
    db: AsyncSession, registro: DocumentoV2, idempotencia: str
) -> str:
    """`nProtVincPgto` do 110301: o protocolo do 110300 registrado com esta `idempotencia` (Q05)."""
    vinculacao = await db.scalar(
        select(EventoV2).where(
            EventoV2.documento_id == registro.id,
            EventoV2.tipo == "vinculacao_pagamento",
            EventoV2.idempotencia == idempotencia,
            EventoV2.estado == "registrado",
        )
    )
    gravado = await db.get(NfeEvento, vinculacao.nfe_evento_id) if vinculacao else None
    if gravado is None or not gravado.protocolo_evento:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=(
                f"não há vinculação de pagamento registrada com a idempotência {idempotencia} nesta NFCom "
                "(NT NFCom 2026.001 v1.01 §4, Q05)"
            ),
        )
    return gravado.protocolo_evento


def _montador(pedido: EventoV2In, documento: FiscalDocument, tp_amb: str, vinculo: str | None):
    """Monta o 110300 ou o 110301 do pedido com o CNPJ, o protocolo, a sequência e o `dhEvento` do serviço."""
    chave = documento.chave or ""
    if pedido.tipo == "vinculacao_pagamento":
        pagamento = evento.Pagamento(
            n_pag=pedido.dados.get("nPag", "1"),
            id_transacao=pedido.dados["idTransacao"],
            tp_meio_pgto=pedido.dados["tpMeioPgto"],
            cnpj_receb=pedido.dados["CNPJReceb"],
            cnpj_base_psp=pedido.dados["CNPJBasePSP"],
        )
        return lambda cnpj, protocolo, sequencia, momento: evento.montar_vinculacao(
            chave=chave,
            cnpj=cnpj,
            protocolo=protocolo,
            pagamento=pagamento,
            sequencia=sequencia,
            tp_amb=tp_amb,
            momento=momento,
        )
    return lambda cnpj, protocolo, sequencia, momento: evento.montar_cancelamento_vinculacao(
        chave=chave,
        cnpj=cnpj,
        protocolo=protocolo,
        protocolo_vinculacao=vinculo or "",
        sequencia=sequencia,
        tp_amb=tp_amb,
        momento=momento,
    )


@router.post(
    "/documentos/{referencia}/eventos",
    response_model=EventoV2Out,
    status_code=HTTP_201,
    summary=(
        "Eventos do emitente da NFCom com prova: cancelamento (110111), vinculação do pagamento (110300) e "
        "cancelamento da vinculação (110301); idempotente por `idempotencia` (ONB-040/041)"
    ),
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
            detalhe=(
                f"a NFCom não tem o evento {pedido.tipo!r} do emitente (MOC NFCom 1.00a §3.6.1 e "
                "NT 2026.001 v1.01)"
            ),
        )
    _conferir_dados(pedido.tipo, pedido.dados)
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
        # Sem desfecho: o mesmo pedido reenvia a mesma intenção (um 631 depois dela vale como aceite).
    elif registro.estado != "autorizado":
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"{pedido.tipo} pede NFCom autorizada; estado atual: {registro.estado}",
        )
    documento = await _documento(db, registro)
    assert documento is not None  # `autorizado` (ou evento já pedido) só existe com documento
    if item is None and pedido.tipo == "cancelamento":
        # Antes de gravar a intenção: a recusa conferível aqui (L06 a L09) não deixa evento incerto na linha do tempo.
        await servico.conferir_cancelamento(db, documento)
    vinculo = (
        await _protocolo_da_vinculacao(db, registro, pedido.dados["idempotencia_vinculacao"])
        if pedido.tipo == "cancelamento_vinculacao"
        else None
    )
    uf = servico.uf_do_documento(documento)
    url = await _url(db, registro, uf, ServicoSefaz.NFCOM_RECEPCAO_EVENTO)
    url_consulta = await _url(db, registro, uf, ServicoSefaz.NFCOM_CONSULTA)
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
    transporte = SefazSimuladaNFCom() if _simulacao(registro) else transporte_real
    anterior = await db.get(NfeEvento, item.nfe_evento_id) if item.nfe_evento_id else None

    def ligar(intencao: NfeEvento) -> None:
        item.nfe_evento_id = intencao.id

    try:
        if pedido.tipo == "cancelamento":
            cancelamento = await servico.cancelar(
                db,
                tenant=tenant,
                documento=documento,
                justificativa=_justificativa(pedido.dados),
                transporte=transporte,
                url=url,
                url_consulta=url_consulta,
            )
            gravado, aceito, cancelou = (
                cancelamento.registro,
                cancelamento.aceito,
                cancelamento.cancelou,
            )
            incerto = cancelamento.duplicado and not aceito
        else:
            vinculacao = await servico.registrar_de_pagamento(
                db,
                tenant=tenant,
                documento=documento,
                tipo=str(definicao.codigo),
                montar=_montador(pedido, documento, _tp(registro), vinculo),
                transporte=transporte,
                url=url,
                url_consulta=url_consulta,
                anterior=anterior,
                ao_registrar_intencao=ligar,
            )
            gravado, aceito, cancelou = vinculacao.registro, vinculacao.aceito, False
            incerto = vinculacao.incerto
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
            referencia=referencia,
        ) from exc
    except ErroSefazDefinitivo as exc:
        # SOAP Fault na primeira tentativa: o autorizador respondeu e nada registrou (o pedido é rejeitado). Numa
        # repetição, a tentativa anterior pode ter registrado: o evento continua sem desfecho.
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
    # O serviço gravou e confirmou o evento; o registro do v2 é relido com trava antes do aviso.
    await _fechado(db, registro, documento)
    if aceito:
        item.estado = "registrado"
        item.nfe_evento_id = gravado.id
        await avisar(db, tenant, registro, tipo_evento="evento.registrado", evento=pedido.tipo)
        if cancelou:
            registro.estado = "cancelado"
            await avisar(db, tenant, registro)
    elif not incerto:
        # O 631 sem a prova que a consulta traria deixa o evento sem desfecho (`situacao_incerta`): o mesmo pedido
        # volta a consultar, nunca reenvia.
        item.estado = "rejeitado"
        item.rejeicao = {"cStat": gravado.cstat, "xMotivo": gravado.motivo}
        await avisar(db, tenant, registro, tipo_evento="evento.rejeitado", evento=pedido.tipo)
    await db.commit()
    return await _saida_evento(db, item, ja_existia=False)


@router.get(
    "/documentos/{referencia}/eventos",
    response_model=list[EventoV2Out],
    summary="Linha do tempo de eventos da NFCom com prova",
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
    summary="XML do evento com o protocolo (procEventoNFCom, ONB-052)",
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


__all__ = ["PedidoNFComV2In", "extrair_prova", "prova_completa", "router"]
