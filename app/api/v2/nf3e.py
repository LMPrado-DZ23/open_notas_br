"""`/v2/nf3e/documentos` — o envelope único (ONB-003) com o motor próprio da NF3e (modelo 66).

As rotas têm a mesma forma das genéricas de `app.api.v2.documentos` e são incluídas **antes** delas: para
`nf3e` respondem estas; operação que o motor da NF3e não tem (inutilização, séries, status) cai na genérica, que
responde `409 CAPACIDADE_INDISPONIVEL` (`documentos.MOTORES_PROPRIOS`). O que cada rota garante, com a ONB que cita:

- **emitir** — ONB-020/021: idempotente por `referencia` (mesmo corpo → 200 com o mesmo documento, sem
  retransmitir; corpo diferente → 409); tentativa nova só com outra referência e `substitui_referencia` de uma
  tentativa terminada sem nota, que reaproveita o número (MOC NF3e, Visão Geral §4.3: a NF3e rejeitada "não
  sendo armazenada no Banco de Dados podendo ser corrigida e novamente transmitida"; ONB-022). ONB-010/011/
  012/013: tributos prontos em centavos e ppm, conferidos e recusados, nunca corrigidos. ONB-023: numeração do
  serviço por CNPJ, série e ambiente. ONB-070/074: `simulacao`, `homologacao` e `producao` (esta recusada até a
  homologação real, ONB-106);
- **consultar / reconsultar** — ONB-030/031/032: estado com prova separada; `autorizado` só com cStat 100/150,
  `nProt` de 16 posições, chave 66 com DV, `tpAmb` e `dhRecbto`; a reconsulta nunca reenvia;
- **xml / pdf** — ONB-050/051: `nf3eProc` com `ETag` e `X-Sha256`; DANF3E do XML guardado;
- **eventos** — ONB-040/041/052: cancelamento (110111), vinculação do pagamento (110300) e cancelamento da
  vinculação (110301, NT NF3e 2026.001 v1.01 §3 e §4), idempotentes por `idempotencia`, com o `procEventoNF3e`
  por rota; incerto é reconsultado pela consulta de situação;
- **avisos** — ONB-060: toda mudança de estado gera `documento.estado_alterado` com `sequencia_aviso`.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, Response
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1 import nfe_emissao
from app.api.v1.transportes import recusa_de_leiaute
from app.api.v2.documentos import (
    A_RECONSULTAR,
    COM_XML,
    SUBSTITUIVEIS,
    DocumentoV2Out,
    EventoV2In,
    EventoV2Out,
    ProvaEventoOut,
    ProvaOut,
    _documento,
    avisar,
    buscar_registro,
    descartar_intencao_ausente,
    desde_o_pedido,
    desfazer_tentativa,
    emissao_pode_estar_ativa,
    envio_recente,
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
    reproduz_o_hash,
    verificar_cota,
)
from app.cadastro.logos import logo_do_emitente
from app.certificates.cofre import CertificadoA1, ErroCertificado
from app.contrato_v2.modelos import MODELOS, ModeloV2
from app.contrato_v2.pedido import CalculoIn, hash_canonico
from app.contrato_v2.reconsulta import DESCRICAO_RECONSULTAR
from app.contrato_v2.repeticao import exigir_inteiros, tolerar_texto
from app.contrato_v2.venda import conferir_venda, outra_nota_da_venda, travar_anterior
from app.core import auditoria
from app.core.ambiente import ambiente_do_contrato_v2, tp_amb_do_contrato_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente, consulta_sem_resposta
from app.core.circuit import CircuitoAberto
from app.core.config import Settings, get_settings
from app.core.cota_emissao import EmissaoCota
from app.core.idempotencia import travar
from app.core.resiliencia import chave_sefaz
from app.core.retorno_de_evento import (
    enviado_desde,
    ligar_pedido,
    limite_da_ausencia,
    registrar_pedido,
)
from app.core.transmissao import (
    exigir_escopo_de_consulta,
    exigir_escopo_de_transmissao,
    exigir_producao_habilitada,
)
from app.danfe import ErroRepresentacao
from app.danfe.fora_do_laco import gerar_pdf
from app.danfe.nf3e import gerar_danf3e
from app.danfe.situacao import situacao_do_documento
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz
from app.db.session import get_session
from app.nf3e import LEIAUTE, NS, ErroNF3e, ler_xml, servico
from app.nf3e import evento as evento_nf3e
from app.nf3e.autorizacao import extrair_prova, prova_completa
from app.nf3e.consulta import CSTAT_COM_AUTORIZACAO, CSTAT_NAO_CONSTA
from app.nf3e.pedido import NF3eIn
from app.nf3e.simulador import URL_SIMULADOR, AutorizadorSimulado
from app.nfe.reconciliacao import foi_cancelada
from app.nfe.transporte import ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.tributario.aviso_total_dfe import avisos_do_xml
from notasbr.cadastros import cnpj_valido, normalizar_cnpj
from notasbr.chave import cnpj_da_chave

router = APIRouter(prefix="/nf3e", tags=["contrato-v2"])

MODELO = ModeloV2.NF3E
CONFIG = MODELOS[MODELO]
REFERENCIA = r"^[A-Za-z0-9]{32}$"
#: Campos que o item ganhou com a NT 2027.001. Ausentes, não entram no hash de idempotência.
CAMPOS_OPCIONAIS_DO_ITEM = ("indDevolucao", "indSemCST")


class NF3eV2In(NF3eIn):
    referencia: str = Field(pattern=REFERENCIA)
    ambiente: Literal["simulacao", "homologacao", "producao"]
    calculo: CalculoIn
    substitui_referencia: str | None = Field(default=None, pattern=REFERENCIA)
    cenario_simulacao: Literal["autorizar", "rejeitar", "sem_resposta"] | None = None


async def _saida(
    db: AsyncSession,
    registro: DocumentoV2,
    documento: FiscalDocument | None,
    *,
    ja_existia: bool = False,
) -> DocumentoV2Out:
    prova = extrair_prova(documento.xml_autorizado if documento else None)
    estado = registro.estado
    if (
        estado in ("autorizado", "cancelamento_pendente")
        and documento is not None
        and foi_cancelada(documento)
    ):
        # Cancelada por fora do v2 (`/v1/nf3e/{chave}/cancelar`): a nota não está mais viva.
        estado = "cancelado"
    return DocumentoV2Out(
        modelo=registro.modelo,
        referencia=registro.referencia,
        estado=estado,
        ja_existia=ja_existia,
        ambiente=registro.ambiente,
        autoridade="simulador" if registro.ambiente == "simulacao" else "sefaz",
        numero=int(documento.numero) if documento and documento.numero else None,
        serie=int(documento.serie) if documento and documento.serie else None,
        chave=documento.chave if documento else None,
        prova=ProvaOut(**prova),
        rejeicao=registro.rejeicao,
        leiaute=LEIAUTE,
        calculo=registro.calculo,
        substitui_referencia=registro.substitui_referencia,
        outra_nota_da_venda=await outra_nota_da_venda(db, registro, documento),
        sequencia_aviso=registro.sequencia_aviso,
        avisos=avisos_do_xml(documento.xml_assinado if documento else None),
    )


def _simulado(registro_ambiente: str, real: TransporteSOAP, cenario: str | None = None):
    if registro_ambiente == "simulacao":
        return AutorizadorSimulado(cenario or "autorizar")
    return real


async def _url(db: AsyncSession, *, ambiente: str, uf: str, servico_sefaz: ServicoSefaz) -> str:
    if ambiente == "simulacao":
        return URL_SIMULADOR
    return await servico.url_do_servico(
        db, uf=uf, tp_amb=tp_amb_do_contrato_v2(ambiente), servico=servico_sefaz
    )


def _circuito(ambiente: str, uf: str, operacao: str) -> str:
    # A simulação não pode abrir (nem fechar) o circuito do autorizador real da UF.
    return (
        f"simulador:nf3e-{operacao}"
        if ambiente == "simulacao"
        else chave_sefaz(uf, f"nf3e-{operacao}", ambiente=ambiente, modelo=str(servico.MODELO))
    )


def _estado_da_emissao(documento: FiscalDocument, ambiente: str) -> str:
    if documento.xml_autorizado:
        prova = extrair_prova(documento.xml_autorizado)
        completa = prova_completa(prova, tp_amb=tp_amb_do_contrato_v2(ambiente))
        if not completa or servico.encerrada_sem_prova(documento):
            return "situacao_incerta"
        return "cancelado" if foi_cancelada(documento) else "autorizado"
    if servico.sem_desfecho(documento):
        return "situacao_incerta"
    return "rejeitado"


# ---------------------------------------------------------------------------- emissão


def _representacao_canonica(dados: dict[str, Any]) -> dict[str, Any]:
    """O pedido como entra no hash: a referência gravada antes dos campos novos do item continua a mesma."""
    itens = [
        {c: v for c, v in item.items() if not (c in CAMPOS_OPCIONAIS_DO_ITEM and v is None)}
        for item in dados["itens"]
    ]
    return {**dados, "itens": itens}


@router.post(
    "/documentos",
    dependencies=[Depends(tolerar_texto)],
    response_model=DocumentoV2Out,
    status_code=201,
    summary="Emite a NF3e: confere, monta, assina, valida no XSD e transmite",
    responses={
        200: {"description": "Mesma referência e mesmo corpo: o mesmo documento, sem retransmitir"},
        409: {"description": "Referência com outro corpo, ou tentativa anterior não final"},
        422: {"description": "Pedido inválido, total ou tributo divergente, fora do leiaute"},
        504: {"description": "Autorizador sem resposta: reconsulte antes de qualquer reenvio"},
    },
)
async def emitir_nf3e(
    pedido: NF3eV2In,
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
    dados = pedido.model_dump(mode="json")
    hash_pedido = hash_canonico(_representacao_canonica(dados))
    await travar(db, tenant.id, f"v2:{MODELO}:{pedido.referencia}")
    existente = await registro_da_emissao(db, tenant, MODELO, pedido.referencia)
    if existente is not None:
        if existente.hash_pedido != hash_pedido:
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_CONFLITO,
                hash_guardado=existente.hash_pedido,
                hash_recebido=hash_pedido,
            )
        response.status_code = 200
        return await _saida(db, existente, await _documento(db, existente), ja_existia=True)
    exigir_inteiros(pedido)

    anterior: FiscalDocument | None = None
    if pedido.substitui_referencia is not None:
        anterior = await _tentativa_anterior(
            db, tenant, pedido.substitui_referencia, ambiente=pedido.ambiente
        )

    await verificar_cota(cota, tenant)
    certificado = await servico.certificado_do_emitente(db, tenant.id, pedido.emit.CNPJ)
    uf = pedido.emit.enderEmit.UF
    url = await _url(
        db, ambiente=pedido.ambiente, uf=uf, servico_sefaz=ServicoSefaz.NF3E_RECEPCAO_SINC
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
    db.add(registro)
    await db.flush()

    def ao_persistir(documento: FiscalDocument) -> None:
        registro.fiscal_document_id = documento.id
        registro.estado = "processando"

    conteudo = NF3eIn.model_validate(
        pedido.model_dump(
            exclude={
                "referencia",
                "ambiente",
                "calculo",
                "substitui_referencia",
                "cenario_simulacao",
            }
        )
    )
    try:
        documento = await servico.emitir(
            db,
            tenant_id=tenant.id,
            pedido=conteudo,
            tp_amb_emissao=tp_amb_do_contrato_v2(pedido.ambiente),
            certificado=certificado,
            transporte=_simulado(pedido.ambiente, transporte_real, pedido.cenario_simulacao),
            url=url,
            chave_circuito=_circuito(pedido.ambiente, uf, "autorizacao"),
            reaproveitar=anterior,
            ao_persistir=ao_persistir,
            antes_de_enviar=lambda gravado: reconferir_no_envio(db, tenant, registro, gravado),
        )
    except ErroNF3e as exc:
        # XSD oficial recusou o XML montado: nada saiu, a transação é desfeita (registro e número voltam).
        raise recusa_de_leiaute(exc, regra=exc.regra) from exc
    except CircuitoAberto as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"circuito aberto para {uf}; nada foi enviado. Tente em {exc.retry_after_s:.0f}s",
            pode_ter_sido_processada=False,
            referencia=pedido.referencia,
        ) from exc
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # SOAP Fault como a queda: o Fault não prova que o documento não foi recebido; o número fica preso até a consulta.
        await _travar_documento_e_registro(db, registro, await _documento_gravado(db, registro))
        registro.estado = "situacao_incerta"
        await avisar(db, tenant, registro)
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_TIMEOUT,
            detalhe="o autorizador não respondeu depois do envio; reconsulte antes de reenviar",
            pode_ter_sido_processada=True,
            referencia=pedido.referencia,
        ) from exc

    documento = await servico.relido(db, documento)
    # Outra requisição pode ter autorizado (reconsulta) e cancelado enquanto a resposta vinha: prevalece.
    fechado = await fechado_por_outra_requisicao(db, registro)
    if not fechado:
        registro.estado = _estado_da_emissao(documento, pedido.ambiente)
        if registro.estado == "rejeitado":
            registro.rejeicao = {
                "cStat": documento.codigo_status,
                "xMotivo": documento.mensagem_status,
            }
        await avisar(db, tenant, registro)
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
    await db.commit()
    return await _saida(db, registro, documento)


async def _travar_documento_e_registro(
    db: AsyncSession, registro: DocumentoV2, documento: FiscalDocument
) -> FiscalDocument:
    """Relê os dois com trava depois da rede, na ordem do v2: documento fiscal, depois o registro."""
    atual = await servico.relido(db, documento)
    await db.refresh(registro, with_for_update=True)
    return atual


async def _documento_gravado(db: AsyncSession, registro: DocumentoV2) -> FiscalDocument:
    documento = await _documento(db, registro)
    assert (
        documento is not None
    )  # `ao_persistir` liga o registro antes do commit que precede a rede
    return documento


async def _tentativa_anterior(
    db: AsyncSession, tenant: Tenant, substitui: str, *, ambiente: str
) -> FiscalDocument | None:
    """ONB-021/022: só tentativa terminada sem nota, numa venda sem outra nota. O número dela é reaproveitado uma vez só,
    com a prova de que não foi consumido no autorizador (`servico.numero_reaproveitavel`)."""
    raiz = await travar_anterior(db, tenant, MODELO, substitui)
    anterior = await buscar_registro(db, tenant, MODELO, substitui)
    if anterior is None:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO, detalhe=f"substitui_referencia {substitui} não existe"
        )
    if anterior.estado not in SUBSTITUIVEIS:
        raise ErroDeCliente(
            CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL,
            detalhe=f"a referência anterior está em {anterior.estado}",
        )
    # Uma venda, uma nota: a cadeia inteira, não só a anterior direta.
    await conferir_venda(db, tenant, MODELO, raiz, ambiente=ambiente)
    ja_substituida = await db.scalar(
        select(DocumentoV2.referencia).where(
            DocumentoV2.tenant_id == tenant.id,
            DocumentoV2.modelo == str(MODELO),
            DocumentoV2.substitui_referencia == substitui,
        )
    )
    # O número já foi para a outra substituta (que terminou sem nota): esta recebe um novo.
    return None if ja_substituida is not None else await _documento(db, anterior)


# ---------------------------------------------------------------------------- consulta


@router.get(
    "/documentos/{referencia}",
    response_model=DocumentoV2Out,
    summary="Estado da NF3e com prova, sem ir à autoridade",
)
async def consultar_nf3e(
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> DocumentoV2Out:
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    return await _saida(db, registro, await _documento(db, registro))


@router.post(
    "/documentos/{referencia}/reconsultar",
    response_model=DocumentoV2Out,
    summary="Consulta a autoridade (NF3eConsulta) e grava o veredito com prova (nunca reenvia)",
    description=DESCRICAO_RECONSULTAR,
)
async def reconsultar_nf3e(
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
) -> DocumentoV2Out:
    await travar(db, tenant.id, f"v2:{MODELO}:{referencia}")
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    documento = await _documento(db, registro)
    if registro.estado == "cancelamento_pendente":
        await reconsultar_cancelamentos(
            db,
            tenant,
            registro,
            lambda pendente: reconsultar_evento_nf3e(
                referencia, pendente, tenant, db, transporte_real
            ),
        )
        return await _saida(db, registro, await _documento(db, registro))
    # SOAP Fault não prova que a NF3e ficou de fora: a reconsulta decide (e libera o número com 217).
    if documento is None or not (
        registro.estado in A_RECONSULTAR
        or nao_consta_a_confirmar(registro)
        or documento.codigo_status == servico.RECUSA_ENVELOPE
    ):
        return await _saida(db, registro, documento)
    exigir_escopo_de_consulta(tenant, ambiente=ambiente_do_contrato_v2(registro.ambiente))
    url = await _url(
        db,
        ambiente=registro.ambiente,
        uf=servico.uf_da_chave(documento.chave or ""),
        servico_sefaz=ServicoSefaz.NF3E_CONSULTA,
    )
    # A trava da referência não atravessa a rede: a consulta é leitura, e o que ela prova é gravado sobre o relido.
    await db.commit()
    try:
        situacao = await servico.reconsultar(
            db,
            documento,
            transporte=_simulado(registro.ambiente, transporte_real),
            url=url,
            ator=tenant.api_key_prefix,
        )
    except ErroSefazDefinitivo as exc:
        # SOAP Fault na consulta: ela só lê, nada é gravado, e a reconsulta seguinte decide (502, como nos outros
        # modelos).
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe="a consulta recebeu SOAP Fault; nada foi gravado. Repita a reconsulta",
            motivo=str(exc),
            referencia=referencia,
            retryable=True,
        ) from None
    except (ErroTransporte, ErroNF3e) as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="consulta sem resposta válida do autorizador; nada foi gravado",
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from exc
    # A trava da referência caiu no commit da reconsulta: vale o que está gravado agora nos dois.
    documento = await _travar_documento_e_registro(db, registro, documento)
    anterior = registro.estado
    if documento.xml_autorizado:
        # Derivado do documento travado agora: o que outra requisição gravou no meio já está nele.
        registro.estado = _estado_da_emissao(documento, registro.ambiente)
        registro.rejeicao = None
    elif situacao.cstat == CSTAT_NAO_CONSTA and not emissao_pode_estar_ativa(registro):
        # "Não consta" depois que a emissão terminou: nada chegou à autoridade; pode ser substituída.
        registro.estado = "erro_envio"
        registro.rejeicao = {"cStat": situacao.cstat, "xMotivo": situacao.motivo}
        if servico.numero_de_outra_nota(documento):
            registro.rejeicao["proxima_acao"] = servico.EMITIR_COM_NUMERO_NOVO
    elif registro.estado == "erro_envio" and servico.sem_desfecho(documento):
        # SOAP Fault desmentido pela consulta: a nota existe no autorizador, mas a prova ainda não veio.
        registro.estado = "situacao_incerta"
        registro.rejeicao = None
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


def _com_sha(corpo: bytes, media: str) -> Response:
    resumo = hashlib.sha256(corpo).hexdigest()
    return Response(
        content=corpo,
        media_type=media,
        headers={"ETag": f'"{resumo}"', "X-Sha256": resumo, "Cache-Control": "no-cache"},
    )


@router.get(
    "/documentos/{referencia}/xml",
    summary="XML autorizado com o protocolo (nf3eProc)",
    responses={200: {"content": {"application/xml": {}}}, 409: {"description": "Sem prova"}},
)
async def xml_nf3e(
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    documento = await _documento(db, registro)
    if registro.estado not in COM_XML or documento is None or not documento.xml_autorizado:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO, detalhe=f"estado atual: {registro.estado}"
        )
    return _com_sha(documento.xml_autorizado.encode("utf-8"), "application/xml")


@router.get(
    "/documentos/{referencia}/pdf",
    summary="DANF3E gerado do XML; sem prova, com a marca de sem valor fiscal",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}, 409: {"description": "Sem XML"}},
)
async def pdf_nf3e(
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    documento = await _documento(db, registro)
    if documento is None or not documento.xml_assinado:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO,
            detalhe=f"nenhum XML foi gerado para o documento (estado: {registro.estado})",
        )
    com_prova = registro.estado in COM_XML and documento.xml_autorizado
    xml = documento.xml_autorizado if com_prova else documento.xml_assinado
    try:
        pdf = await gerar_pdf(
            gerar_danf3e,
            (xml or "").encode("utf-8"),
            simulacao=registro.ambiente == "simulacao",
            situacao=await situacao_do_documento(db, documento),
            logo=await logo_do_emitente(db, tenant.id, xml),
        )
    except ErroRepresentacao as exc:
        raise ErroDeCliente(
            CodigoErro.REPRESENTACAO_BLOQUEADA, detalhe=f"não foi possível gerar o PDF: {exc}"
        ) from exc
    return _com_sha(pdf, "application/pdf")


# ---------------------------------------------------------------------------- eventos


def _prova_evento(proc: str | None) -> ProvaEventoOut:
    if not proc:
        return ProvaEventoOut()
    inf = ler_xml(proc.encode("utf-8")).find(f"{{{NS}}}retEventoNF3e/{{{NS}}}infEvento")
    if inf is None:
        return ProvaEventoOut()

    def campo(tag: str) -> str | None:
        return (inf.findtext(f"{{{NS}}}{tag}") or "").strip() or None

    return ProvaEventoOut(
        cStat=campo("cStat"),
        xMotivo=campo("xMotivo"),
        nProt=campo("nProt"),
        tpEvento=campo("tpEvento"),
        nSeqEvento=campo("nSeqEvento"),
        dhRegEvento=campo("dhRegEvento"),
    )


async def _saida_evento(db: AsyncSession, evento: EventoV2, *, ja_existia: bool) -> EventoV2Out:
    registrado = await linha_do_pedido(db, evento)
    return EventoV2Out(
        tipo=evento.tipo,
        idempotencia=evento.idempotencia,
        estado=evento.estado,
        ja_existia=ja_existia,
        sequencia=registrado.sequencia if registrado else None,
        prova_evento=_prova_evento(registrado.proc_evento if registrado else None),
        rejeicao=evento.rejeicao,
    )


async def _marcar_registrado(
    db: AsyncSession, tenant: Tenant, registro: DocumentoV2, evento: EventoV2, gravado: NfeEvento
) -> None:
    if not registrar_pedido(evento, gravado, duplicidade=evento_nf3e.CSTAT_DUPLICADO):
        return
    await avisar(db, tenant, registro, tipo_evento="evento.registrado", evento=evento.tipo)
    if gravado.tipo_evento == evento_nf3e.TIPO_CANCELAMENTO:
        registro.estado = "cancelado"
        await avisar(db, tenant, registro)


#: `dados` de cada evento do emitente: chaves aceitas (as demais são recusadas, nada é ignorado em silêncio).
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
        if not 15 <= len(dados.get("justificativa", "").strip()) <= 255:
            raise ErroDeCliente(
                CodigoErro.PEDIDO_INVALIDO,
                detalhe="`dados.justificativa` precisa ter 15 a 255 caracteres (xJust, MOC NF3e §6.1, GP04)",
            )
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
                "(NT NF3e 2026.001 v1.01 §3, L11, 1001)"
            ),
        )


async def _protocolo_da_vinculacao(
    db: AsyncSession, registro: DocumentoV2, idempotencia: str
) -> str:
    """`nProtVincPgto` do 110301: o protocolo do 110300 registrado com esta `idempotencia` (Q05, 1002)."""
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
                f"não há vinculação de pagamento registrada com a idempotência {idempotencia} nesta NF3e "
                "(NT NF3e 2026.001 v1.01 §4, Q05, 1002)"
            ),
        )
    return gravado.protocolo_evento


@router.post(
    "/documentos/{referencia}/eventos",
    response_model=EventoV2Out,
    status_code=201,
    summary="Pede o cancelamento (110111) da NF3e, com prova",
)
async def pedir_evento_nf3e(
    referencia: str,
    pedido: EventoV2In,
    response: Response,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
) -> EventoV2Out:
    exigir_escopo_de_transmissao(tenant)
    definicao = CONFIG.evento(pedido.tipo)
    if definicao is None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_INEXISTENTE_NO_MODELO,
            detalhe=f"o modelo {MODELO} não tem o evento {pedido.tipo!r}",
        )
    # Os três eventos do emitente estão implementados (`MODELOS`); os do Fisco não constam do catálogo.
    _conferir_dados(pedido.tipo, pedido.dados)
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    hash_pedido = hash_canonico(pedido.model_dump(mode="json"))
    await travar(db, tenant.id, f"v2ev:{registro.id}:{pedido.idempotencia}")
    existente = await db.scalar(
        select(EventoV2).where(
            EventoV2.documento_id == registro.id, EventoV2.idempotencia == pedido.idempotencia
        )
    )
    if existente is not None:
        if existente.hash_pedido != hash_pedido:
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_CONFLITO,
                hash_guardado=existente.hash_pedido,
                hash_recebido=hash_pedido,
            )
        if existente.estado != "nao_registrado":
            response.status_code = 200
            return await _saida_evento(db, existente, ja_existia=True)
    # Depois da repetição (que só devolve o gravado) e antes de certificado, número e rede.
    exigir_producao_habilitada(
        tenant, modelo=str(MODELO), ambiente=ambiente_do_contrato_v2(registro.ambiente)
    )
    antes = registro.estado
    antes_do_pedido = pedido_anterior(existente)
    if not evento_cabe(antes, pedido.tipo):
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
            detalhe=f"{pedido.tipo} pede documento autorizado; estado atual: {registro.estado}",
        )
    documento = await _documento(db, registro)
    assert documento is not None and documento.chave  # `autorizado` só existe com documento e prova
    uf = servico.uf_da_chave(documento.chave)
    url = await _url(
        db, ambiente=registro.ambiente, uf=uf, servico_sefaz=ServicoSefaz.NF3E_RECEPCAO_EVENTO
    )
    certificado = await servico.certificado_do_emitente(
        db, tenant.id, cnpj_da_chave(documento.chave)
    )
    # As travas antes do pedido: gravá-lo já trava a linha do registro (chave estrangeira), e dois pedidos se esperariam. A do
    # evento, que o serviço toma de novo, vem antes das linhas (`app.contrato_v2.venda.ORDEM_DAS_TRAVAS`).
    await travar(db, tenant.id, servico.trava_do_evento(documento.chave, definicao.codigo))
    await _travar_documento_e_registro(db, registro, documento)
    evento = existente or EventoV2(
        tenant_id=tenant.id,
        documento_id=registro.id,
        tipo=pedido.tipo,
        idempotencia=pedido.idempotencia,
        hash_pedido=hash_pedido,
    )
    # Repetição de um pedido que a reconsulta provou não registrado: a intenção sem prova dele é reaproveitada.
    anterior = await db.get(NfeEvento, existente.nfe_evento_id) if existente else None
    evento.estado = "situacao_incerta"
    evento.created_at = tentativa = datetime.now(UTC)
    db.add(evento)
    # Persistente antes do serviço: o cancelamento já registrado (pelo v1) volta sem commit, e o evento é relido.
    await refletir_cancelamento(db, registro)

    ja_existia = False

    def ligar(intencao: NfeEvento) -> None:
        nonlocal ja_existia
        ja_existia = evento_de_outro_pedido(evento, intencao)
        ligar_pedido(evento, intencao)

    transporte = _simulado(registro.ambiente, transporte_real)
    chave_circuito = _circuito(registro.ambiente, uf, "evento")
    try:
        if definicao.codigo == evento_nf3e.TIPO_CANCELAMENTO:
            resultado = await servico.cancelar(
                db,
                documento,
                justificativa=pedido.dados["justificativa"],
                certificado=certificado,
                transporte=transporte,
                url=url,
                chave_circuito=chave_circuito,
                ao_registrar_intencao=ligar,
            )
        else:
            resultado = await servico.registrar_de_pagamento(
                db,
                documento,
                tipo=str(definicao.codigo),
                montar=await _montador(db, registro, documento, pedido, certificado),
                transporte=transporte,
                url=url,
                chave_circuito=chave_circuito,
                ao_registrar_intencao=ligar,
                reaproveitar=anterior,
            )
    except ErroNF3e as exc:
        raise recusa_de_leiaute(exc, regra=exc.regra) from exc
    except ErroCertificado:
        # O A1 não abriu a conexão mTLS: nada saiu, como no circuito aberto.
        await desfazer_tentativa(db, tenant, registro, evento, antes_do_pedido, tentativa=tentativa)
        await fechar_cancelamento(db, tenant, registro, antes=antes)
        await db.commit()
        raise
    except CircuitoAberto as exc:
        await desfazer_tentativa(db, tenant, registro, evento, antes_do_pedido, tentativa=tentativa)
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
        await _travar_documento_e_registro(db, registro, documento)
        await fechar_cancelamento(db, tenant, registro, antes=antes)
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_TIMEOUT,
            detalhe="o autorizador não respondeu ao evento; reconsulte o evento antes de repetir",
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from exc
    gravado = resultado.evento
    if resultado.ja_registrado:
        # Outra requisição concluiu o evento no meio do envio: o rollback do serviço expirou os objetos da sessão.
        # O registro e o documento são relidos logo abaixo.
        await db.refresh(tenant)
    await _travar_documento_e_registro(db, registro, documento)
    await db.refresh(evento, with_for_update=True)
    if evento.estado != "situacao_incerta":
        # A reconsulta do evento decidiu enquanto esta resposta vinha (e já avisou): nada a regravar.
        pass
    elif gravado.proc_evento:
        await _marcar_registrado(db, tenant, registro, evento, gravado)
    elif resultado.desfecho_pendente:
        # A recusa da repetição não decide a tentativa sem resposta: o pedido segue incerto, até a reconsulta.
        evento.rejeicao = {"cStat": resultado.cstat, "xMotivo": resultado.motivo}
        await fechar_cancelamento(db, tenant, registro, antes=antes)
    elif gravado.cstat != evento_nf3e.CSTAT_DUPLICADO:
        # 631 (duplicidade) fica incerto: o evento existe no autorizador e a reconsulta traz a prova.
        evento.estado = "rejeitado"
        evento.rejeicao = {"cStat": gravado.cstat, "xMotivo": gravado.motivo}
        await fechar_cancelamento(db, tenant, registro, antes=antes)
        await avisar(db, tenant, registro, tipo_evento="evento.rejeitado", evento=pedido.tipo)
    else:
        await fechar_cancelamento(db, tenant, registro, antes=antes)
    await auditoria.registrar(
        db,
        acao=f"v2.{MODELO}.evento",
        recurso_tipo="evento_v2",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=documento.chave,
        resultado=evento.estado,
        detalhe={
            "chave": documento.chave,
            "tipo_evento": str(definicao.codigo),
            "cstat": gravado.cstat,
            "idempotency_key": pedido.idempotencia,
        },
    )
    await db.commit()
    return await _saida_evento(db, evento, ja_existia=ja_existia)


async def _montador(
    db: AsyncSession,
    registro: DocumentoV2,
    documento: FiscalDocument,
    pedido: EventoV2In,
    certificado: CertificadoA1,
) -> Callable[[str, int, datetime], bytes]:
    """Quem monta e assina o 110300 ou o 110301 do pedido, com a sequência que o serviço reservar."""
    chave = documento.chave or ""
    ambiente = tp_amb_do_contrato_v2(registro.ambiente)
    if pedido.tipo == "vinculacao_pagamento":
        pagamento = evento_nf3e.Pagamento(
            n_pag=pedido.dados.get("nPag", "1"),
            id_transacao=pedido.dados["idTransacao"],
            tp_meio_pgto=pedido.dados["tpMeioPgto"],
            cnpj_receb=normalizar_cnpj(pedido.dados["CNPJReceb"]),
            cnpj_base_psp=pedido.dados["CNPJBasePSP"],
        )
        return lambda protocolo, sequencia, dh_evento: evento_nf3e.montar_vinculacao(
            chave=chave,
            tp_amb=ambiente,
            protocolo=protocolo,
            pagamento=pagamento,
            sequencia=sequencia,
            dh_evento=dh_evento,
            certificado=certificado,
        )
    vinculo = await _protocolo_da_vinculacao(db, registro, pedido.dados["idempotencia_vinculacao"])
    return lambda protocolo, sequencia, dh_evento: evento_nf3e.montar_cancelamento_vinculacao(
        chave=chave,
        tp_amb=ambiente,
        protocolo=protocolo,
        protocolo_vinculacao=vinculo,
        sequencia=sequencia,
        dh_evento=dh_evento,
        certificado=certificado,
    )


@router.post(
    "/documentos/{referencia}/eventos/{idempotencia}/reconsultar",
    response_model=EventoV2Out,
    summary="Reconsulta um evento incerto no autorizador e grava o veredito com prova (nunca reenvia)",
)
async def reconsultar_evento_nf3e(
    referencia: str,
    idempotencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte_real: TransporteSOAP = Depends(nfe_emissao.obter_transporte),
) -> EventoV2Out:
    """ONB-040: a consulta de situação lista os eventos com prova → `registrado`; a NF3e consta sem o evento e
    a transmissão original já terminou → `nao_registrado` (a mesma `idempotencia` pode ir de novo); qualquer
    outra resposta mantém `situacao_incerta`."""
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    await travar(db, tenant.id, f"v2ev:{registro.id}:{idempotencia}")
    evento = await db.scalar(
        select(EventoV2).where(
            EventoV2.documento_id == registro.id, EventoV2.idempotencia == idempotencia
        )
    )
    if evento is None:
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_ENCONTRADO,
            detalhe=f"não há evento com idempotência {idempotencia} na referência {referencia}",
        )
    if evento.estado != "situacao_incerta":
        return await _saida_evento(db, evento, ja_existia=True)
    exigir_escopo_de_consulta(tenant, ambiente=ambiente_do_contrato_v2(registro.ambiente))
    documento = await _documento(db, registro)
    assert (
        documento is not None and documento.chave
    )  # evento só é gravado para documento autorizado
    definicao = CONFIG.evento(evento.tipo)
    assert definicao is not None  # evento só é gravado com tipo do catálogo do modelo
    chave_do_documento, tenant_id = documento.chave, tenant.id
    url = await _url(
        db,
        ambiente=registro.ambiente,
        uf=servico.uf_da_chave(documento.chave),
        servico_sefaz=ServicoSefaz.NF3E_CONSULTA,
    )
    limite = await limite_da_ausencia(db)
    # A trava do evento não atravessa a rede (ver `reconsultar_nf3e`).
    await db.commit()
    try:
        situacao = await servico.reconsultar(
            db,
            documento,
            transporte=_simulado(registro.ambiente, transporte_real),
            url=url,
            ator=tenant.api_key_prefix,
        )
    except ErroSefazDefinitivo as exc:
        # SOAP Fault na consulta: ela só lê, nada é gravado, e a reconsulta seguinte decide (502, como nos outros
        # modelos).
        raise consulta_sem_resposta(
            CodigoErro.AUTORIZADOR_RECUSOU,
            detalhe="a consulta recebeu SOAP Fault; nada foi gravado. Repita a reconsulta",
            motivo=str(exc),
            referencia=referencia,
            retryable=True,
        ) from None
    except (ErroTransporte, ErroNF3e) as exc:
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe="consulta sem resposta válida do autorizador; nada foi gravado",
            pode_ter_sido_processada=True,
            referencia=referencia,
        ) from exc
    # A trava de quem envia o evento (a mesma do serviço), antes do documento, como nos transportes: o cancelamento pela
    # v1, que relê a linha sem travar o documento, não a vê sumir no meio.
    await travar(db, tenant_id, servico.trava_do_evento(chave_do_documento, definicao.codigo))
    # A trava do evento caiu no commit da reconsulta: relidos documento, registro e evento, nessa ordem.
    documento = await _travar_documento_e_registro(db, registro, documento)
    await reler_pedido(db, evento)
    if evento.estado != "situacao_incerta":
        await db.commit()
        # A sequência é de evento de outro sistema: o serviço soltou este pedido, com a trilha, ao gravar esta consulta.
        solto = evento.estado == "nao_registrado" and evento.id in situacao.pedidos_soltos
        return await _saida_evento(db, evento, ja_existia=not solto)
    # Toda intenção é ligada ao `EventoV2` antes da rede (`ligar` em `pedir_evento_nf3e`). Sem ligação, o serviço a apagou
    # porque nada saiu, e o processo caiu antes de desfazer o pedido.
    gravado = (
        await db.get(NfeEvento, evento.nfe_evento_id, populate_existing=True)
        if evento.nfe_evento_id
        else None
    )
    if gravado is None and evento.created_at < limite:
        gravado = await _registro_que_reproduz(
            db, registro, documento, evento, str(definicao.codigo)
        )
        if gravado is not None:
            ligar_pedido(evento, gravado)
    if gravado is not None and gravado.proc_evento is not None:
        await _marcar_registrado(db, tenant, registro, evento, gravado)
    elif (
        situacao.cstat in CSTAT_COM_AUTORIZACAO
        and evento.created_at < limite
        # Listado sem prova não é ausente: continua incerto, e a mesma `idempotencia` não vai de novo.
        and not situacao.pode_listar(str(definicao.codigo), gravado.sequencia if gravado else None)
        and (
            # Sem linha deste pedido, conta o envio de qualquer outro do mesmo tipo.
            not await envio_recente(db, documento.id, str(definicao.codigo), limite)
            if gravado is None
            else (
                await _ninguem_enviando(db, gravado.id, limite)
                # A intenção do cancelamento não chegou lá: sai, com os pedidos ligados a ela, como nos outros modelos.
                # Ficando, o pedido seguinte a reenviava como dúvida, e a recusa dele voltava a ficar incerta.
                and (
                    gravado.tipo_evento != evento_nf3e.TIPO_CANCELAMENTO
                    or await descartar_intencao_ausente(
                        db, gravado.id, limite=limite, duplicidade=evento_nf3e.CSTAT_DUPLICADO
                    )
                )
            )
        )
    ):
        evento.estado = "nao_registrado"
        await fechar_cancelamento(db, tenant, registro, antes=registro.estado)
    await auditoria.registrar(
        db,
        acao=f"v2.{MODELO}.evento.reconsultar",
        recurso_tipo="evento_v2",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=documento.chave,
        resultado=evento.estado,
        detalhe={
            "chave": documento.chave,
            "cstat": situacao.cstat,
            "idempotency_key": idempotencia,
        },
    )
    await db.commit()
    return await _saida_evento(db, evento, ja_existia=False)


async def _registro_que_reproduz(
    db: AsyncSession,
    registro: DocumentoV2,
    documento: FiscalDocument,
    evento: EventoV2,
    tipo_evento: str,
) -> NfeEvento | None:
    """Para o pedido sem linha: o evento com prova que tem o conteúdo dele e não é de antes dele. Os que a consulta lista já
    estão gravados (`servico.reconsultar`). A vinculação cancelada não prova pedido nenhum."""
    desfeitas = {
        ler_xml((xml or "").encode("utf-8")).findtext(f".//{{{NS}}}nProtVincPgto")
        for xml in await db.scalars(
            select(NfeEvento.xml_evento).where(
                NfeEvento.fiscal_document_id == documento.id,
                NfeEvento.tipo_evento == evento_nf3e.TIPO_CANCELAMENTO_VINCULACAO,
                NfeEvento.proc_evento.is_not(None),
            )
        )
    }
    for linha in await db.scalars(
        select(NfeEvento)
        .where(
            NfeEvento.fiscal_document_id == documento.id,
            NfeEvento.tipo_evento == tipo_evento,
            NfeEvento.proc_evento.is_not(None),
        )
        .order_by(NfeEvento.sequencia)
    ):
        if not desde_o_pedido(evento, linha) or (
            tipo_evento == evento_nf3e.TIPO_VINCULACAO and linha.protocolo_evento in desfeitas
        ):
            continue
        for dados in await _dados_do_evento(db, registro, evento.tipo, linha.xml_evento or ""):
            if reproduz_o_hash(evento, dados):
                return linha
    return None


async def _dados_do_evento(
    db: AsyncSession, registro: DocumentoV2, tipo: str, xml: str
) -> list[dict[str, Any]]:
    """O evento registrado de volta aos `dados` da rota (`_DADOS_EVENTO`), em cada forma em que o pedido pode tê-los."""
    raiz = ler_xml(xml.encode("utf-8"))

    def campo(tag: str) -> str:
        return raiz.findtext(f".//{{{NS}}}{tag}") or ""

    if tipo == "cancelamento":
        return [{"justificativa": campo("xJust")}]
    if tipo == "cancelamento_vinculacao":
        # O pedido aponta a vinculação pela `idempotencia`; o evento, pelo protocolo.
        vinculadas = await db.scalars(
            select(EventoV2.idempotencia)
            .join(NfeEvento, NfeEvento.id == EventoV2.nfe_evento_id)
            .where(
                EventoV2.documento_id == registro.id,
                EventoV2.tipo == "vinculacao_pagamento",
                NfeEvento.protocolo_evento == campo("nProtVincPgto"),
            )
        )
        return [{"idempotencia_vinculacao": idempotencia} for idempotencia in vinculadas]
    pagamento = raiz.find(f".//{{{NS}}}pgto")
    # Obrigatório no 110300 (`TPagamentoRTC`), que só é gravado depois do XSD.
    assert pagamento is not None
    dados = {
        "idTransacao": pagamento.get("idTransacao"),
        **{tag: campo(tag) for tag in ("tpMeioPgto", "CNPJReceb", "CNPJBasePSP")},
    }
    com_numero = {**dados, "nPag": pagamento.get("nPag")}
    # `nPag` é opcional no pedido, e vale 1.
    return [com_numero, dados] if com_numero["nPag"] == "1" else [com_numero]


async def _ninguem_enviando(db: AsyncSession, evento_id: uuid.UUID, limite: datetime) -> bool:
    """A v1 também envia o evento desta linha. Linha travada é de quem a está gravando agora: esperar por ela inverteria a
    ordem das travas (quem grava o desfecho leva a linha e depois o documento, que esta já tem)."""
    linha = await db.scalar(
        select(NfeEvento)
        .where(NfeEvento.id == evento_id)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    return linha is not None and not enviado_desde(linha, limite)


@router.get(
    "/documentos/{referencia}/eventos",
    response_model=list[EventoV2Out],
    summary="Linha do tempo de eventos com prova",
)
async def listar_eventos_nf3e(
    referencia: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> list[EventoV2Out]:
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    eventos = (
        await db.scalars(
            select(EventoV2)
            .where(EventoV2.documento_id == registro.id)
            .order_by(EventoV2.created_at, EventoV2.id)
        )
    ).all()
    return [await _saida_evento(db, evento, ja_existia=False) for evento in eventos]


@router.get(
    "/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml",
    summary="XML do evento com o protocolo (procEventoNF3e)",
    responses={200: {"content": {"application/xml": {}}}},
)
async def xml_evento_nf3e(
    referencia: str,
    tipo: str,
    sequencia: int,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    registro = await registro_obrigatorio(db, tenant, MODELO, referencia)
    definicao = CONFIG.evento(tipo)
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
    return _com_sha(gravado.proc_evento.encode("utf-8"), "application/xml")


__all__ = ["router"]
