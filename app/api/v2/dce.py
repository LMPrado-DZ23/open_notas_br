"""`/v2/dce/documentos` — a DC-e (modelo 99) no envelope único do contrato v2 (ONB-003, ONB-180).

Mesmas rotas e mesmo vocabulário do `/v2/{modelo}/documentos` da NF-e; o corpo é o da DC-e (`app.dce.pedido`). Este
router é incluído **antes** do genérico, e as rotas genéricas que ele não define (inutilização, séries, status)
respondem `409 CAPACIDADE_INDISPONIVEL` para a DC-e. Contingência off-line (ONB-180, `tpEmis` 2, Visão Geral §7): a DC-e nasce
`em_contingencia`, sem transmitir, e a regularização (worker ou `POST .../regularizar`) a transmite com a mesma chave.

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
- **ONB-040/041/052**: cancelamento 110111 idempotente por `idempotencia`, com o `procEventoDCe` por rota; a
  duplicidade (573) sem prova fica `situacao_incerta`, e a reconsulta do evento traz a prova;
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
    SUBSTITUIVEIS,
    DocumentoV2Out,
    EventoV2In,
    EventoV2Out,
    ProvaEventoOut,
    ProvaOut,
    avisar,
    buscar_registro,
    descartar_intencao_ausente,
    desfazer_tentativa,
    emissao_pode_estar_ativa,
    emitido_offline,
    estado_com_prova,
    evento_cabe,
    evento_de_outro_pedido,
    exigir_ambiente,
    fechado_por_outra_requisicao,
    fechar_cancelamento,
    linha_do_pedido,
    nao_consta_a_confirmar,
    pedido_anterior,
    reconferir_no_envio,
    reconsultar_cancelamentos,
    refletir_cancelamento,
    registro_da_emissao,
    registro_obrigatorio,
    reler_pedido,
    rotas_de_contingencia,
    verificar_cota,
    xml_servido,
)
from app.cadastro.logos import logo_do_emitente
from app.certificates.cofre import ErroCertificado
from app.contrato_v2 import contingencia as contingencia_v2
from app.contrato_v2 import prova as provas
from app.contrato_v2.grupos import Estrito
from app.contrato_v2.modelos import MODELOS, ModeloV2
from app.contrato_v2.pedido import REFERENCIA, CalculoIn, hash_canonico
from app.contrato_v2.reconsulta import DESCRICAO_RECONSULTAR
from app.contrato_v2.repeticao import exigir_inteiros, tolerar_texto
from app.contrato_v2.venda import (
    conferir_venda,
    outra_nota_da_venda,
    reconferir_antes_do_envio,
    travar_anterior,
)
from app.core import auditoria
from app.core.ambiente import ambiente_do_contrato_v2, tp_amb_do_contrato_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente, consulta_sem_resposta
from app.core.circuit import CircuitoAberto
from app.core.config import Settings, get_settings
from app.core.cota_emissao import EmissaoCota
from app.core.fiscal import FUSO_BRASILIA
from app.core.idempotencia import travar
from app.core.rejeicoes import com_orientacao
from app.core.retorno_de_evento import ligar_pedido, limite_da_ausencia, registrar_pedido
from app.core.transmissao import (
    exigir_escopo_de_consulta,
    exigir_escopo_de_transmissao,
    exigir_producao_habilitada,
)
from app.danfe import ErroRepresentacao
from app.danfe import gerar as gerar_representacao
from app.danfe.fora_do_laco import gerar_pdf
from app.danfe.situacao import situacao_do_documento
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.dce import evento, servico, servicos
from app.dce.autorizacao import CSTAT_AUTORIZADA, CSTAT_INCERTA
from app.dce.consulta import CSTAT_CANCELADA, CSTAT_NAO_CONSTA
from app.dce.gerador import TP_EMIS_OFFLINE
from app.dce.pedido import DocumentoDCeIn, EmissorDCeIn, cnpj_assinante, conferir
from app.dce.simulador import URL_SIMULADOR, SefazSimuladaDCe
from app.nfe.reconciliacao import foi_cancelada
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
    tpEmis: Literal["1", "2"] = Field(
        default="1",
        description=(
            "1 normal; 2 contingência off-line (Manual DC-e, Visão Geral §7): gera com o sign no QR Code e não transmite "
            "(estado `em_contingencia`); o serviço transmite até o fim do primeiro dia útil seguinte. O leiaute não tem "
            "dhCont nem xJust"
        ),
    )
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


def estado(documento: FiscalDocument, registro: DocumentoV2) -> str:
    """Desfecho da transmissão no vocabulário da ONB-030 (a DC-e não tem denegação nem lote em processamento).

    Com prova completa, a DC-e com o cancelamento provado é `cancelado`: o protocolo de autorização que ela guarda não
    a faz autorizada. Na consulta 101 sem o evento com prova, nem uma coisa nem outra (`situacao_incerta`).
    """
    if servico.sem_confirmacao(documento):
        return "situacao_incerta"
    if documento.xml_autorizado:
        prova = extrair_prova(documento.xml_autorizado)
        return estado_com_prova(
            cancelada=foi_cancelada(documento),
            prova_ok=prova_completa(prova, tp_amb=_tp(registro), chave=documento.chave),
        )
    return "rejeitado"


def _tp(registro: DocumentoV2) -> str:
    return tp_amb_do_contrato_v2(registro.ambiente)


async def _documento(db: AsyncSession, registro: DocumentoV2) -> FiscalDocument | None:
    if registro.fiscal_document_id is None:
        return None
    return await db.get(FiscalDocument, registro.fiscal_document_id)


async def _saida(
    db: AsyncSession,
    registro: DocumentoV2,
    documento: FiscalDocument | None,
    *,
    ja_existia: bool = False,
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
        contingencia=contingencia_v2.bloco(await contingencia_v2.linha_de(db, registro)),
        leiaute=dce.LEIAUTE,
        calculo=registro.calculo,
        substitui_referencia=registro.substitui_referencia,
        outra_nota_da_venda=await outra_nota_da_venda(db, registro, documento),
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
    if _simulacao(registro):
        return "simulador:dce"
    return servico.circuito_nacional("dce", ambiente=registro.ambiente)


# ----------------------------------------------------------------------------------- emissão


async def _numero_reaproveitado(
    db: AsyncSession, tenant: Tenant, pedido: PedidoDCeV2In
) -> int | None:
    """ONB-021/022: confere a tentativa anterior e devolve o número dela, se ainda puder ser usado.

    Tentativa que pode estar no autorizador (SOAP Fault, sem desfecho) não é substituída: reconsulte antes."""
    if pedido.substitui_referencia is None:
        return None
    raiz = await travar_anterior(db, tenant, MODELO, pedido.substitui_referencia)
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
    # Uma venda, uma nota: a cadeia inteira, não só a anterior direta.
    await conferir_venda(db, tenant, MODELO, raiz, ambiente=pedido.ambiente)
    documento = await _documento(db, anterior)
    await contingencia_v2.linha_da_anterior(db, tenant.id, documento, tp_emis=pedido.tpEmis)
    ja_reaproveitado = await db.scalar(
        select(DocumentoV2.id).where(
            DocumentoV2.tenant_id == tenant.id,
            DocumentoV2.modelo == str(MODELO),
            DocumentoV2.substitui_referencia == anterior.referencia,
        )
    )
    # Rejeição não consome o número (Visão Geral §5.1.4), e ele volta uma vez só, na mesma identidade.
    if (
        documento is None
        or ja_reaproveitado is not None
        or not contingencia_v2.numero_volta(documento, tp_emis=pedido.tpEmis)
    ):
        return None
    reaproveitavel = servico.numero_reaproveitavel(
        documento,
        cnpj=cnpj_assinante(pedido.emissor, pedido.documento.emit),
        serie=pedido.serie,
        ambiente=ambiente_do_contrato_v2(pedido.ambiente),
    )
    return None if _numero_ocupado(anterior) else reaproveitavel


def _numero_ocupado(registro: DocumentoV2) -> bool:
    """O autorizador respondeu que já guarda uma DC-e com o número desta tentativa (451, 452 ou 453)."""
    return (registro.rejeicao or {}).get("cStat") in CSTAT_INCERTA


@router.post(
    "/documentos",
    dependencies=[Depends(tolerar_texto)],
    response_model=DocumentoV2Out,
    status_code=HTTP_201,
    summary="Emite a DC-e: confere, numera, monta, assina, valida no XSD e transmite (ONB-180)",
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
    hash_pedido = hash_canonico(contingencia_v2.sem_campos_de_contingencia(dados))
    await travar(db, tenant.id, f"v2:{MODELO}:{pedido.referencia}")
    existente = await registro_da_emissao(db, tenant, MODELO, pedido.referencia)
    if existente is not None:
        if existente.hash_pedido != hash_pedido:
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_CONFLITO,
                hash_guardado=existente.hash_pedido,
                hash_recebido=hash_pedido,
            )
        response.status_code = HTTP_200
        return await _saida(db, existente, await _documento(db, existente), ja_existia=True)
    exigir_inteiros(pedido)

    # A data do leiaute é a de Brasília: AAMM da chave e `dhEmi`.
    momento = (pedido.dhEmi or datetime.now(UTC)).astimezone(FUSO_BRASILIA)
    totais = conferir(
        pedido.emissor,
        pedido.documento,
        dh_emissao=momento,
        ambiente=_tp_do_pedido(pedido),
        papeis=tenant.papeis_dce,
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
        contingencia=pedido.tpEmis == TP_EMIS_OFFLINE,
    )
    registro.fiscal_document_id = documento.id
    if pedido.tpEmis == TP_EMIS_OFFLINE:
        # A linha da regularização, com o prazo, já nasceu com o documento (`servico.gerar_documento`).
        # Off-line não há envio agora: a venda é conferida de novo, com os documentos travados, antes do commit que grava.
        await reconferir_antes_do_envio(db, tenant, registro)
        await emitido_offline(db, tenant, registro, documento)
        return await _saida(db, registro, documento)
    # Gravado (commit em `servico.transmitir`) antes do envio: um timeout vira `situacao_incerta` reconsultável.
    registro.estado = "processando"

    transporte = (
        SefazSimuladaDCe(pedido.cenario_simulacao or "autorizar")
        if _simulacao(registro)
        else transporte_real
    )
    try:
        await servico.transmitir(
            db,
            documento,
            transporte=transporte,
            url=url,
            circuito=_circuito(registro),
            antes_de_enviar=lambda: reconferir_no_envio(db, tenant, registro, documento),
        )
    except CircuitoAberto as exc:
        # Nada saiu: a tentativa fica registrada, e o número dela volta numa `substitui_referencia`.
        registro.estado = "erro_envio"
        await avisar(db, tenant, registro)
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
            referencia=pedido.referencia,
        ) from exc
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # SOAP Fault como a queda: o Fault não prova que o documento não foi recebido; o número fica preso até a consulta.
        if not await _fechado(db, registro, documento):
            registro.estado = "situacao_incerta"
            await avisar(db, tenant, registro)
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_TIMEOUT,
            detalhe="sem resposta válida do autorizador depois do envio; reconsulte antes de reenviar",
            pode_ter_sido_processada=True,
            referencia=pedido.referencia,
        ) from exc

    fechado = await _fechado(db, registro, documento)
    if not fechado:
        registro.estado = estado(documento, registro)
        # Na duplicidade o código também fica: a substituição precisa saber que o número está ocupado lá.
        if registro.estado == "rejeitado" or documento.codigo_status in CSTAT_INCERTA:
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
    return await _saida(db, registro, documento)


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
    return await _saida(db, registro, await _documento(db, registro))


@router.post(
    "/documentos/{referencia}/reconsultar",
    response_model=DocumentoV2Out,
    summary="Consulta a autoridade agora e grava o veredito (nunca reenvia)",
    description=DESCRICAO_RECONSULTAR,
)
async def reconsultar(
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
) -> DocumentoV2Out:
    await travar(db, tenant.id, f"v2:{MODELO}:{referencia}")
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    if await rotas_de_contingencia().reconsultar(db, tenant, registro, transporte=transporte_real):
        return await _saida(db, registro, await _documento(db, registro))
    documento = await _documento(db, registro)
    if registro.estado == "cancelamento_pendente":
        await reconsultar_cancelamentos(
            db,
            tenant,
            registro,
            lambda pendente: reconsultar_evento(referencia, pendente, tenant, db, transporte_real),
        )
        return await _saida(db, registro, await _documento(db, registro))
    # SOAP Fault e envio sem desfecho não provam que a DC-e ficou de fora: a reconsulta decide (217 libera o número).
    if documento is None or not (
        registro.estado in A_RECONSULTAR
        or nao_consta_a_confirmar(registro)
        or documento.codigo_status in (servico.RECUSA_ENVELOPE, servico.SEM_CONFIRMACAO)
    ):
        return await _saida(db, registro, documento)
    exigir_escopo_de_consulta(tenant, ambiente=ambiente_do_contrato_v2(registro.ambiente))
    url = _url(registro, servicos.CONSULTA)
    transporte = SefazSimuladaDCe() if _simulacao(registro) else transporte_real
    # Vale o estado de quando a pergunta sai: a emissão pode terminar antes de a resposta chegar.
    emissao_ativa = emissao_pode_estar_ativa(registro)
    # A trava da referência não atravessa a rede: o que a consulta prova é gravado sobre o relido.
    await db.commit()
    try:
        situacao = await servico.consultar(db, documento, transporte=transporte, url=url)
    except ErroSefazDefinitivo as exc:
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe="o autorizador recusou a consulta (SOAP Fault); nada foi gravado",
            motivo=str(exc),
            referencia=referencia,
            retryable=True,
        ) from None
    except ErroTransporte as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="consulta sem resposta válida do autorizador; nada foi gravado",
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from exc
    # `servico.consultar` já releu o documento com trava; agora o registro.
    fechado = await fechado_por_outra_requisicao(db, registro)
    anterior = registro.estado
    if not fechado and documento.xml_autorizado:
        registro.estado = estado(documento, registro)
        registro.rejeicao = None
    elif not fechado and situacao.cstat == CSTAT_NAO_CONSTA and not emissao_ativa:
        # "Não consta" depois que a emissão terminou: nada chegou à autoridade; a tentativa pode ser substituída.
        registro.estado = "erro_envio"
        if not _numero_ocupado(registro):
            registro.rejeicao = {"cStat": situacao.cstat, "xMotivo": situacao.motivo}
    elif nao_consta_a_confirmar(registro) and situacao.cstat in CSTAT_AUTORIZADA | {
        CSTAT_CANCELADA
    }:
        # O "não consta" foi desmentido, mas a prova ainda não veio: a DC-e existe.
        registro.estado, registro.rejeicao = "situacao_incerta", None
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
    return await _saida(db, registro, documento)


@router.get(
    "/documentos/{referencia}/xml",
    summary="XML autorizado com o protocolo (dceProc); em contingência, o assinado",
    responses={200: {"content": {"application/xml": {}}}, 409: {"description": "Sem prova"}},
)
async def xml_documento(
    referencia: str, tenant: Tenant = Depends(tenant_atual), db: AsyncSession = Depends(get_session)
) -> Response:
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    documento = await _documento(db, registro)
    return _xml(xml_servido(registro, documento))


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
    if documento is None or not xml:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
            detalhe=f"nenhum XML foi gerado para o documento (estado: {registro.estado})",
        )
    try:
        pdf = await gerar_pdf(
            gerar_representacao,
            "dce",
            xml.encode("utf-8"),
            formato=formato or "dace",
            simulacao=_simulacao(registro),
            situacao=await situacao_do_documento(db, documento),
            logo=await logo_do_emitente(db, tenant.id, xml),
        )
    except ErroRepresentacao as exc:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA, detalhe=f"não foi possível gerar o PDF: {exc}"
        ) from exc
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
    registrado = await linha_do_pedido(db, item)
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
    sobra = sorted(set(dados) - {"justificativa"})
    if sobra:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"`dados` do cancelamento não aceita {sobra}; aceita ['justificativa']",
        )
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
    # `fullmatch`: o `$` aceitaria uma quebra de linha no fim.
    if not re.fullmatch(evento.FORMA_JUSTIFICATIVA, texto):
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="`dados.justificativa` tem caractere fora do leiaute (TJust, evCancDCe_v1.00.xsd)",
            detalhes=[{"campo": "dados.justificativa", "esperado": evento.FORMA_JUSTIFICATIVA}],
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
        if item.estado not in ("situacao_incerta", "nao_registrado"):
            response.status_code = HTTP_200
            return await _saida_evento(db, item, ja_existia=True)
        # Sem desfecho: o mesmo pedido reenvia a mesma intenção (o 573 depois dela não é aceite: falta a prova).
    # Depois da repetição (que só devolve o gravado) e antes de certificado e rede.
    exigir_producao_habilitada(
        tenant, modelo=str(MODELO), ambiente=ambiente_do_contrato_v2(registro.ambiente)
    )
    antes = registro.estado
    anterior = pedido_anterior(item)
    #: Nenhuma transmissão anterior pode ter registrado o evento: é a primeira, ou a consulta provou que ele não está lá.
    primeira = item is None or item.estado == "nao_registrado"
    if primeira and not evento_cabe(antes, pedido.tipo):
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"{pedido.tipo} pede DC-e autorizada; estado atual: {registro.estado}",
        )
    justificativa = _justificativa(pedido.dados)
    documento = await _documento(db, registro)
    assert documento is not None  # `autorizado` (ou evento já pedido) só existe com documento
    url = _url(registro, servicos.EVENTO)
    # As travas antes do pedido: gravá-lo já trava a linha do registro (chave estrangeira), e dois pedidos se esperariam. A do
    # evento, que o serviço toma de novo, vem antes das linhas, e o documento fiscal antes do registro
    # (`app.contrato_v2.venda.ORDEM_DAS_TRAVAS`).
    await travar(db, tenant.id, servico.trava_do_cancelamento(documento.chave))
    await _fechado(db, registro, documento)
    if item is None:
        item = EventoV2(
            tenant_id=tenant.id,
            documento_id=registro.id,
            tipo=pedido.tipo,
            idempotencia=pedido.idempotencia,
            hash_pedido=hash_pedido,
        )
        db.add(item)
    item.estado = "situacao_incerta"
    item.created_at = datetime.now(UTC)
    # Persistente antes do serviço; o commit é o da intenção, na mesma transação.
    await refletir_cancelamento(db, registro)
    gravado_v2 = item
    tentativa = item.created_at
    ja_existia = False

    def ligar(intencao: NfeEvento) -> None:
        nonlocal ja_existia
        ja_existia = evento_de_outro_pedido(gravado_v2, intencao)
        ligar_pedido(gravado_v2, intencao)

    transporte = SefazSimuladaDCe() if _simulacao(registro) else transporte_real
    try:
        resultado = await servico.cancelar(
            db,
            tenant=tenant,
            documento=documento,
            justificativa=justificativa,
            transporte=transporte,
            url=url,
            circuito=_circuito_evento(registro),
            ao_registrar_intencao=ligar,
        )
    except ErroCertificado:
        # O A1 não abriu a conexão mTLS: nada saiu, como no circuito aberto.
        if primeira:
            await desfazer_tentativa(db, tenant, registro, item, anterior, tentativa=tentativa)
        await fechar_cancelamento(db, tenant, registro, antes=antes)
        await db.commit()
        raise
    except CircuitoAberto as exc:
        if primeira:
            await desfazer_tentativa(db, tenant, registro, item, anterior, tentativa=tentativa)
        await fechar_cancelamento(db, tenant, registro, antes=antes)
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
            referencia=referencia,
        ) from exc
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # SOAP Fault como a queda: o Fault não prova que o autorizador não registrou (`soap:Receiver`), e o evento fica sem desfecho até a consulta.
        await db.refresh(documento)
        await _fechado(db, registro, documento)
        await fechar_cancelamento(db, tenant, registro, antes=antes)
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_TIMEOUT,
            detalhe="o autorizador não respondeu ao evento; reconsulte o evento ou repita o MESMO pedido",
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from exc
    # `servico.cancelar` gravou e confirmou o evento; documento, registro e evento do v2 são relidos com trava.
    await _fechado(db, registro, documento)
    await db.refresh(item, with_for_update=True)
    gravado = resultado.registro
    if item.estado != "situacao_incerta":
        # A reconsulta do evento decidiu enquanto esta resposta vinha (e já avisou): nada a regravar.
        pass
    elif resultado.aceito:
        await _marcar_registrado(db, tenant, registro, item, gravado)
    elif resultado.desfecho_pendente:
        # A recusa da repetição não decide a tentativa sem resposta: o pedido segue incerto, até a reconsulta.
        item.rejeicao = {"cStat": resultado.cstat, "xMotivo": resultado.motivo}
        await fechar_cancelamento(db, tenant, registro, antes=antes)
    elif not resultado.duplicado:
        item.estado = "rejeitado"
        item.rejeicao = {"cStat": gravado.cstat, "xMotivo": gravado.motivo}
        await fechar_cancelamento(db, tenant, registro, antes=antes)
        await avisar(db, tenant, registro, tipo_evento="evento.rejeitado", evento=pedido.tipo)
    else:
        await fechar_cancelamento(db, tenant, registro, antes=antes)
    await db.commit()
    return await _saida_evento(db, item, ja_existia=ja_existia)


def _circuito_evento(registro: DocumentoV2) -> str:
    if _simulacao(registro):
        return "simulador:dce-evento"
    return servico.circuito_nacional("dce-evento", ambiente=registro.ambiente)


async def _marcar_registrado(
    db: AsyncSession, tenant: Tenant, registro: DocumentoV2, item: EventoV2, gravado: NfeEvento
) -> None:
    registrar_pedido(item, gravado, duplicidade=evento.CSTAT_DUPLICADO)
    await avisar(db, tenant, registro, tipo_evento="evento.registrado", evento=item.tipo)
    registro.estado = "cancelado"
    await avisar(db, tenant, registro)


@router.post(
    "/documentos/{referencia}/eventos/{idempotencia}/reconsultar",
    response_model=EventoV2Out,
    summary="Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia)",
)
async def reconsultar_evento(
    referencia: str,
    idempotencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
) -> EventoV2Out:
    """ONB-040: a consulta lista o cancelamento com prova → `registrado`; a DC-e consta autorizada, sem evento listado, e a
    transmissão original já terminou → `nao_registrado` (a mesma `idempotencia` pode ir de novo); qualquer outra
    resposta mantém `situacao_incerta`."""
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    item = await db.scalar(
        select(EventoV2).where(
            EventoV2.documento_id == registro.id, EventoV2.idempotencia == idempotencia
        )
    )
    if item is None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_ENCONTRADO,
            detalhe=f"não há evento com idempotência {idempotencia} na referência {referencia}",
        )
    if item.estado != "situacao_incerta":
        return await _saida_evento(db, item, ja_existia=True)
    exigir_escopo_de_consulta(tenant, ambiente=ambiente_do_contrato_v2(registro.ambiente))
    documento = await _documento(db, registro)
    assert documento is not None  # evento só é gravado para documento autorizado
    url = _url(registro, servicos.CONSULTA)
    transporte = SefazSimuladaDCe() if _simulacao(registro) else transporte_real
    limite = await limite_da_ausencia(db)
    try:
        situacao = await servico.consultar(db, documento, transporte=transporte, url=url)
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="consulta sem resposta válida do autorizador; nada foi gravado",
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from exc
    # `servico.consultar` já releu o documento com trava; agora o registro e o evento, nessa ordem.
    await db.refresh(registro, with_for_update=True)
    await reler_pedido(db, item)
    if item.estado != "situacao_incerta":
        await db.commit()
        return await _saida_evento(db, item, ja_existia=True)
    gravado = await db.scalar(
        select(NfeEvento).where(
            NfeEvento.fiscal_document_id == documento.id,
            NfeEvento.tipo_evento == evento.TIPO_CANCELAMENTO,
        )
    )
    if gravado is not None and gravado.proc_evento is not None:
        await _marcar_registrado(db, tenant, registro, item, gravado)
    elif (
        situacao.cstat in CSTAT_AUTORIZADA
        # Listado sem prova não é ausente (o cancelamento é o único evento da DC-e): a mesma `idempotencia` não vai de novo.
        and not situacao.eventos
        and item.created_at < limite
        # O 573 sem prova também cai aqui: o cancelamento é único, e a consulta diz que a DC-e segue autorizada.
        and await descartar_intencao_ausente(
            db,
            gravado.id if gravado else None,
            limite=limite,
            duplicidade=evento.CSTAT_DUPLICADO,
        )
    ):
        item.estado = "nao_registrado"
        await fechar_cancelamento(db, tenant, registro, antes=registro.estado)
    elif situacao.cstat == CSTAT_CANCELADA and registro.estado in (
        "autorizado",
        "cancelamento_pendente",
    ):
        registro.estado = estado(documento, registro)
        await avisar(db, tenant, registro)
    await auditoria.registrar(
        db,
        acao=f"v2.{MODELO}.evento.reconsultar",
        recurso_tipo="evento_v2",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=documento.chave,
        resultado=item.estado,
        detalhe={
            "chave": documento.chave,
            "cstat": situacao.cstat,
            "idempotency_key": idempotencia,
        },
    )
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
