"""NFC-e (`/v1/nfce`): gerar sem transmitir, emitir, cancelar, consultar recibo e regularizar."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1 import nfe_eventos
from app.api.v1.nfe_consulta import (
    AMBIENTE_CONSULTA,
    ReconciliacaoOut,
    SituacaoOut,
    TpAmbConsulta,
    _protegido,
    _url_consulta,
    _validar_chave,
    _validar_consulta,
    ambiente_da_consulta,
    ambiente_gravado,
    falha_da_consulta,
)
from app.api.v1.nfe_emissao import (
    NfeEmitidaOut,
    _ambiente_do_pedido,
    _emitir_com_epec,
    desfecho_da_emissao,
    desfecho_na_metrica,
    obter_cota,
    obter_transporte,
    status_da_fatura,
)
from app.certificates import service as certificados
from app.contingencia import nfe as contingencia_nfe
from app.contingencia import regularizacao_nfce
from app.contingencia import servico as contingencia
from app.contrato_v2.tipos import Estrito
from app.core import auditoria, idempotencia_corpo, servicos_soap
from app.core.ambiente import ambiente_fiscal, tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.config import get_settings
from app.core.cota_emissao import EmissaoCota, exigir_cota
from app.core.fiscal import FUSO_BRASILIA
from app.core.idempotencia import travar
from app.core.marca_simulada import Marcada, simulado
from app.core.metrics import registro as metricas
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.core.simulacao import exigir_simulacao_fiscal_habilitada
from app.core.transmissao import MODELO_NFCE as SLUG_NFCE
from app.core.transmissao import (
    exigir_escopo_de_transmissao,
    exigir_producao_habilitada,
)
from app.db.documento_travado import reler_com_trava
from app.db.models import contingencia as contingencia_modelo
from app.db.models.contingencia import STATUS_AUTORIZADA, STATUS_PENDENTE
from app.db.models.enums import (
    AmbienteFiscal,
    StatusCancelamentoNfce,
    StatusConsultaReciboNfce,
    StatusFatura,
    TipoDocumento,
)
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import Tenant, TenantCertificate
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import get_session
from app.nfe import (
    cancelamento_nfce_offline,
    consulta_recibo_nfce_offline,
    evento_servico,
    numeracao,
    qrcode_uf,
    reconciliacao,
    regularizacao_offline,
    responsavel_tecnico_servico,
)
from app.nfe import csc as csc_nfce
from app.nfe import servico as emissao
from app.nfe.consulta import montar_consSitNFe, validar_pedido
from app.nfe.csc import CscAberto
from app.nfe.evento import TP_CANCELAMENTO
from app.nfe.identidade import exigir_certificado_do_cpf, exigir_emitente_pf, exigir_tpemis_do_cpf
from app.nfe.pedido import (
    NfeGeradaOut,
    PedidoNfceIn,
    erro_de_leiaute,
    gerar_nfce_assinado,
)
from app.nfe.transporte import ClienteSefaz, ErroSefazDefinitivo, ErroTransporte, TransporteSOAP
from app.nfe.trilha_da_consulta import Origem
from app.nfe.validacao import ErroValidacaoNFe
from app.webhooks import service as webhooks

router = APIRouter(prefix="/nfce", tags=["nfce"])
#: Rota na impressão do corpo da `Idempotency-Key` (ver `app/core/idempotencia_corpo.py`).
ROTA_EMITIR = "POST /v1/nfce/emitir"
#: Como emitir (normal, EPEC, off-line) e o que o servidor completa (QR Code) não mudam a venda: a mesma chave refeita
#: em contingência, ou com a URL do QR Code que o servidor teria escolhido, vale.
MODO_DE_EMISSAO = (
    "tipo_emissao",
    "contingencia",
    "assinatura_qrcode",
    "versao_qrcode",
    "url_qrcode",
    "url_consulta",
)

MODELO_NFCE = "65"
#: Contingência off-line da NFC-e (MOC 7.0 Anexo IV §3).
TPEMIS_OFFLINE = "9"
#: EPEC da NFC-e, só em SP (NT 2014.003 v1.01 da SEFAZ-SP; `app.contingencia.nfce_epec`).
TPEMIS_EPEC = "4"


def _exigir_simulacao_fiscal_habilitada() -> None:
    """Compatibilidade para os handlers que também validam antes de persistir."""
    exigir_simulacao_fiscal_habilitada(get_settings())


class RegularizacaoOut(Marcada):
    """Estado da regularização da NFC-e off-line; `autorizada` só com o protocolo gravado no documento."""

    chave: str = Field(min_length=44, max_length=44)
    status: Literal[
        "pending", "processing", "simulated", "not_found", "rejected", "error", "authorized"
    ] = Field(
        description=(
            "pending: na fila; processing: enviada sem desfecho (o worker consulta antes de reenviar); rejected; "
            "authorized: autorizada com prova; simulated/not_found/error: só no retorno sintético (/simular)"
        )
    )
    cstat: str = ""
    motivo: str | None = None
    tentativas: int = Field(ge=0)
    simulada: bool
    autorizada: bool = False
    protocolo: str | None = None


class RegularizacaoSimuladaIn(Estrito):
    cstat: str = Field(pattern=r"^[0-9]{3}$")
    motivo: str | None = Field(default=None, max_length=500)


class CancelamentoNfceIn(BaseModel):
    # A identidade da solicitação é atribuída pela credencial autenticada no
    # servidor; campos extras não podem ser aceitos silenciosamente como se
    # fossem parte do contrato público.
    model_config = ConfigDict(extra="forbid")

    justificativa: str = Field(
        min_length=15,
        max_length=255,
        description="15 a 255 caracteres (MOC 7.0 §4.9.1); vai inteira no xJust do evento 110111",
    )


class CancelamentoNfceOut(Marcada):
    """Cancelamento da NFC-e. `autorizada` e `registrado` só com o evento registrado e a prova gravada."""

    chave: str = Field(min_length=44, max_length=44)
    justificativa: str
    solicitado_por: str
    origem: str
    status: StatusCancelamentoNfce
    cstat: str = ""
    motivo: str | None = None
    simulada: bool
    aceito_sinteticamente: bool = False
    autorizada: bool = False
    protocolo: str | None = None
    evento_preparado: bool = False
    evento_preparado_em: datetime | None = None
    tipo_evento: str | None = Field(
        default=None, description="110111 quando o evento foi transmitido"
    )
    sequencia: int | None = Field(default=None, description="nSeqEvento do evento transmitido")
    registrado: bool = Field(
        default=False,
        description="true quando o cancelamento está registrado no autorizador, com prova",
    )
    ja_estava_registrado: bool = Field(
        default=False,
        description="true quando nada foi enviado agora (repetição) ou o autorizador respondeu 573 com a prova",
    )
    cancelamento_a_confirmar: bool = Field(
        default=False,
        description=(
            "true quando o autorizador respondeu 573, ou 135 ou 155 sem a prova completa, e a consulta não a trouxe: a nota não foi marcada como "
            "cancelada. Repita o pedido para consultar de novo"
        ),
    )


class CancelamentoNfceSimuladaIn(Estrito):
    cstat: str = Field(pattern=r"^[0-9]{3}$")
    motivo: str | None = Field(default=None, max_length=500)


class ConsultaReciboNfceIn(Estrito):
    recibo: str = Field(min_length=1, max_length=15, pattern=r"^[0-9]+$")


class ConsultaReciboNfceOut(Marcada):
    """Estado local; nunca afirma autorização obtida da SEFAZ."""

    chave: str = Field(min_length=44, max_length=44)
    recibo: str = Field(min_length=1, max_length=15)
    status: StatusConsultaReciboNfce
    cstat: str = ""
    motivo: str | None = None
    tentativas: int = Field(ge=0)
    simulada: bool
    autorizada: bool = False
    protocolo: str | None = None


class ConsultaReciboNfceSimuladaIn(Estrito):
    cstat: str = Field(pattern=r"^[0-9]{3}$")
    motivo: str | None = Field(default=None, max_length=500)


def _regularizacao_out(linha: regularizacao_offline.NfceRegularizacao) -> RegularizacaoOut:
    resultado = regularizacao_offline.resultado(linha)
    return RegularizacaoOut(
        chave=resultado.chave,
        status=resultado.status,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        tentativas=resultado.tentativas,
        simulada=resultado.simulada,
        autorizada=resultado.autorizada,
        protocolo=resultado.protocolo,
    )


def _cancelamento_out(linha: cancelamento_nfce_offline.NfceCancelamento) -> CancelamentoNfceOut:
    resultado = cancelamento_nfce_offline.resultado(linha)
    return CancelamentoNfceOut(
        chave=resultado.chave,
        justificativa=resultado.justificativa,
        solicitado_por=resultado.solicitado_por,
        origem=resultado.origem,
        status=resultado.status,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        simulada=resultado.simulada,
        aceito_sinteticamente=resultado.aceito_sinteticamente,
        autorizada=resultado.autorizada,
        protocolo=resultado.protocolo,
        evento_preparado=linha.xml_evento_preparado is not None,
        evento_preparado_em=resultado.evento_preparado_em,
    )


def _cancelamento_transmitido(
    linha: cancelamento_nfce_offline.NfceCancelamento | None,
    *,
    chave: str,
    justificativa: str,
    solicitado_por: str,
    evento: nfe_eventos.EventoOut,
) -> CancelamentoNfceOut:
    """Contrato antigo do cancelamento (campos da intenção local) com o desfecho do evento transmitido."""
    return CancelamentoNfceOut(
        chave=chave,
        justificativa=linha.justificativa if linha is not None else justificativa,
        solicitado_por=linha.solicitado_por if linha is not None else solicitado_por,
        origem=linha.origem if linha is not None else "api_key",
        status=linha.status if linha is not None else StatusCancelamentoNfce.PENDENTE,
        cstat=evento.cstat,
        motivo=evento.motivo,
        simulada=simulado(chave),
        # Cancelamento aceito só com prova (`registrado` já exclui o 573 sem ela).
        autorizada=evento.registrado,
        protocolo=evento.protocolo,
        evento_preparado=linha is not None and linha.xml_evento_preparado is not None,
        evento_preparado_em=linha.evento_preparado_em if linha is not None else None,
        tipo_evento=evento.tipo_evento,
        sequencia=evento.sequencia,
        registrado=evento.registrado,
        ja_estava_registrado=evento.ja_estava_registrado,
        cancelamento_a_confirmar=evento.cancelamento_a_confirmar,
    )


def _consulta_recibo_out(
    linha: consulta_recibo_nfce_offline.NfceConsultaRecibo,
) -> ConsultaReciboNfceOut:
    resultado = consulta_recibo_nfce_offline.resultado(linha)
    return ConsultaReciboNfceOut(
        chave=resultado.chave,
        recibo=resultado.recibo,
        status=resultado.status,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        tentativas=resultado.tentativas,
        simulada=resultado.simulada,
        autorizada=resultado.autorizada,
        protocolo=resultado.protocolo,
    )


async def _url_do_autorizador_nfce(db: AsyncSession, *, uf: str, ambiente: AmbienteFiscal) -> str:
    """Busca o endpoint NFC-e da tabela oficial, nunca de um campo do pedido."""
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == MODELO_NFCE,
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.ambiente == tp_amb(ambiente),
            WebserviceSefaz.servico == ServicoSefaz.NFE_AUTORIZACAO,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de autorização de NFC-e para {uf.upper()} no ambiente {ambiente}",
        )
    return url


async def _resposta_nfce_existente(db: AsyncSession, documento: FiscalDocument) -> NfeEmitidaOut:
    """Converte um documento já associado à chave de idempotência em resposta estável.

    Só com desfecho conhecido: autorizada (ou cancelada), veredito do autorizador ou off-line à espera da
    transmissão. Sem ele, a nota pode existir no autorizador, e a resposta manda consultar, como na NF-e.
    """
    linha = await contingencia.obter(db, tenant_id=documento.tenant_id, chave=documento.chave or "")
    pendente = linha is not None and linha.status == STATUS_PENDENTE
    if not (
        reconciliacao.tem_autorizacao(documento)
        or pendente
        or reconciliacao.veredito_gravado(documento)
    ):
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                "o desfecho da tentativa anterior desta NFC-e não está confirmado "
                f"(status gravado: {documento.codigo_status or 'SEM_CONF'}); reemitir pode duplicar"
            ),
            proxima_acao=f"consulte /v1/nfce/{documento.chave}/situacao antes de repetir",
            pode_ter_sido_processada=True,
        )
    vigente = reconciliacao.autorizacao_vigente(documento)
    return NfeEmitidaOut(
        chave=documento.chave or "",
        numero=int(documento.numero or 0),
        serie=int(documento.serie or 1),
        cstat=reconciliacao.cstat_gravado(documento),
        autorizada=vigente,
        protocolo=documento.protocolo,
        # Sem autorização, o motivo é o que diz a situação (cancelada, rejeitada, sem confirmação).
        motivo=None if vigente else reconciliacao.motivo_gravado(documento),
        xml_autorizado=documento.xml_autorizado if vigente else None,
        ja_existia=True,
        contingencia=contingencia.para_saida(linha) if linha is not None else None,
    )


async def _qrcode_do_pedido(
    db: AsyncSession, tenant: Tenant, pedido: PedidoNfceIn, ambiente: AmbienteFiscal
) -> tuple[PedidoNfceIn, CscAberto | None]:
    """Versão e URLs do QR Code conferidas no registry da UF (e preenchidas pela fonte quando o pedido não as traz) e,
    no v2, o CSC aberto do cofre.

    Antes de reservar número: recusa (422 `PEDIDO_INVALIDO`, com a fonte) ou `CSC_AUSENTE` não queimam a sequência.
    """
    codigo = tp_amb(ambiente)
    try:
        urls = qrcode_uf.resolver(
            uf=pedido.emitente.uf,
            tp_amb=codigo,
            versao=pedido.versao_qrcode,
            url_qrcode=pedido.url_qrcode,
            url_consulta=pedido.url_consulta,
            tp_emis=pedido.tipo_emissao,
            # Emitente pessoa física (NT 2023.002 v1.00 da NFC-e) só no QR Code v3.
            pessoa_fisica=pedido.emitente.cpf is not None,
            hoje=datetime.now(FUSO_BRASILIA).date(),
        )
    except qrcode_uf.QrCodeRecusado as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    pedido = pedido.model_copy(
        update={"url_qrcode": urls.url_qrcode, "url_consulta": urls.url_consulta}
    )
    if pedido.versao_qrcode != "2":
        return pedido, None
    csc = await csc_nfce.do_cofre(db, tenant_id=tenant.id, uf=pedido.emitente.uf, tp_amb=codigo)
    return pedido, csc


async def _exigir_titular_do_cpf(
    db: AsyncSession, tenant: Tenant, pedido: PedidoNfceIn, certificado: object
) -> None:
    """Emitente pessoa física: série cadastrada para ele (com a trava da numeração) e e-CPF do mesmo CPF.

    Depois de abrir o certificado: a abertura pode esperar a LCR pela rede, e a trava não fica segura nessa espera."""
    await exigir_emitente_pf(
        db,
        tenant.id,
        cpf=pedido.emitente.cpf,
        uf=pedido.emitente.uf,
        ie=pedido.emitente.ie,
        serie=pedido.serie,
        tipo_emissao=pedido.tipo_emissao,
        modelo=65,
    )
    exigir_certificado_do_cpf(certificado, pedido.emitente.cpf)


@router.post(
    "/emitir",
    response_model=NfeEmitidaOut,
    status_code=201,
    summary="Emite NFC-e modelo 65 usando transporte injetável",
    responses={
        200: {"description": "Requisição repetida com a mesma Idempotency-Key"},
        409: {
            "description": "`IDEMPOTENCIA_CONFLITO`: a Idempotency-Key já foi usada com outro corpo ou por outro tipo de documento; nada foi gravado nem enviado"
        },
        403: {"description": "Chave sem escopo explícito de emissão"},
        422: {"description": "Pedido inválido ou certificado ausente"},
        501: {"description": "Sem endpoint de autorização para a UF/ambiente"},
        504: {"description": "Autorizador inacessível — repetir a mesma chave"},
    },
)
async def emitir_nfce(
    pedido: PedidoNfceIn,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=120),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
    cota: EmissaoCota = Depends(obter_cota),
) -> NfeEmitidaOut:
    """Emite NFC-e com contrato próprio, sem permitir que NF-e 55 atravesse o caminho."""
    exigir_escopo_de_transmissao(tenant)
    exigir_tpemis_do_cpf(pedido.emitente.cpf, tipo_emissao=pedido.tipo_emissao, modelo=65)
    await travar(db, tenant.id, idempotency_key)
    # Impressão do pedido **como veio**: a URL do QR Code e o CSC que o servidor acrescenta depois não entram.
    assinatura = idempotencia_corpo.impressao(ROTA_EMITIR, pedido, fora=MODO_DE_EMISSAO)
    fatura_existente = await db.scalar(
        select(Invoice).where(
            Invoice.tenant_id == tenant.id, Invoice.idempotency_key == idempotency_key
        )
    )
    if fatura_existente is not None:
        # Outro corpo ou outro tipo de documento com a mesma chave é conflito, inclusive na retomada.
        idempotencia_corpo.conferir(
            fatura_existente, tipo=TipoDocumento.NFCE, assinatura=assinatura
        )
        existente = await db.scalar(
            select(FiscalDocument).where(FiscalDocument.invoice_id == fatura_existente.id)
        )
        if existente is None:
            if fatura_existente.status is not StatusFatura.ERRO:
                raise ErroDeCliente(
                    CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO,
                    detalhe="a emissão desta Idempotency-Key ainda não tem documento associado",
                )
            # Falha antes de qualquer tentativa externa (por exemplo, circuito aberto): a
            # intenção pode ser retomada com a mesma Invoice, sem criar uma segunda chave.
            fatura = fatura_existente
            fatura.status = StatusFatura.PENDENTE
            fatura.erro = None
        if existente is not None:
            return await _resposta_nfce_existente(db, existente)

    # Cota depois da repetição: devolver o gravado (ou recusar o corpo diferente) não gasta cota nem leva 429.
    await exigir_cota(cota, str(tenant.id))
    # Produção é flag por tenant e modelo (E9). Depois da repetição (devolver o gravado não transmite nada) e
    # antes do número, do certificado e da rede.
    exigir_producao_habilitada(
        tenant, modelo=SLUG_NFCE, ambiente=_ambiente_do_pedido(pedido.ambiente)
    )
    pedido, csc = await _qrcode_do_pedido(db, tenant, pedido, _ambiente_do_pedido(pedido.ambiente))
    registro = await certificados.ativo(db, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: a NFC-e precisa ser assinada pelo emitente",
        )

    ambiente = _ambiente_do_pedido(pedido.ambiente)
    if pedido.tipo_emissao == TPEMIS_EPEC:
        # Mesmo caminho do EPEC da NF-e: recusa sem serviço antes do número, grava, registra o evento.
        if fatura_existente is None:
            fatura = Invoice(
                tenant_id=tenant.id,
                idempotency_key=idempotency_key,
                status=StatusFatura.PENDENTE,
                tipo_documento=TipoDocumento.NFCE,
                ambiente=ambiente,
                valor_servico="0",
                descricao_servico="NFC-e emitida em contingência EPEC por /v1/nfce/emitir",
                competencia=None,
                payload=idempotencia_corpo.marca(ROTA_EMITIR, assinatura),
            )
            db.add(fatura)
            await db.flush()
        return await _emitir_com_epec(
            db,
            tenant=tenant,
            pedido=pedido,
            certificado=await certificados.abrir_para_uso(db, registro, operacao="assinatura"),
            transporte=transporte,
            ambiente=ambiente,
            fatura=fatura,
        )
    if pedido.tipo_emissao == TPEMIS_OFFLINE:
        return await _emitir_offline(
            db,
            tenant=tenant,
            pedido=pedido,
            registro=registro,
            ambiente=ambiente,
            idempotency_key=idempotency_key,
            fatura=fatura_existente,
            assinatura=assinatura,
        )
    url = await _url_do_autorizador_nfce(db, uf=pedido.emitente.uf, ambiente=ambiente)
    certificado = await certificados.abrir_para_uso(db, registro, operacao="assinatura")
    await _exigir_titular_do_cpf(db, tenant, pedido, certificado)

    if fatura_existente is None:
        fatura = Invoice(
            tenant_id=tenant.id,
            idempotency_key=idempotency_key,
            status=StatusFatura.PENDENTE,
            tipo_documento=TipoDocumento.NFCE,
            ambiente=ambiente,
            valor_servico="0",
            descricao_servico="NFC-e emitida por /v1/nfce/emitir",
            competencia=None,
            payload=idempotencia_corpo.marca(ROTA_EMITIR, assinatura),
        )
        db.add(fatura)
        await db.flush()

    chave_circuito = chave_sefaz(
        pedido.emitente.uf, "autorizacao", ambiente=ambiente, modelo=MODELO_NFCE
    )
    try:
        resultado = await executar(
            registro_padrao,
            chave_circuito,
            lambda: emissao.emitir(
                db,
                tenant_id=tenant.id,
                invoice_id=fatura.id,
                pedido=pedido,
                certificado=certificado,
                transporte=transporte,
                url=url,
                ambiente=ambiente,
                serie=pedido.serie,
                ajustar_nota=lambda nota: setattr(nota, "csc", csc),
            ),
            erros_transitorios=(ErroTransporte,),
        )
    except ErroValidacaoNFe as exc:
        # XSD oficial recusou o XML montado antes do envio: nada saiu e a sessão é desfeita (número, fatura).
        raise erro_de_leiaute(exc) from exc
    except CircuitoAberto as exc:
        metricas.registrar_emissao(autorizador=pedido.emitente.uf.upper(), resultado="indisponivel")
        await auditoria.registrar(
            db,
            acao="nfce.emitir",
            recurso_tipo="fiscal_document",
            ator=tenant.api_key_prefix,
            tenant_id=tenant.id,
            resultado="indisponivel",
            detalhe={"uf": pedido.emitente.uf.upper(), "serie": pedido.serie},
        )
        fatura.status = StatusFatura.ERRO
        fatura.erro = "circuito do autorizador aberto; nenhuma tentativa externa realizada"
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=(
                f"circuito aberto para {pedido.emitente.uf.upper()}: falhas transitórias recentes; "
                f"tente em {exc.retry_after_s:.0f}s"
            ),
            pode_ter_sido_processada=False,
        ) from exc
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        # SOAP Fault como a queda: o Fault não prova que a NFC-e ficou de fora.
        metricas.registrar_emissao(autorizador=pedido.emitente.uf.upper(), resultado="ambigua")
        await auditoria.registrar(
            db,
            acao="nfce.emitir",
            recurso_tipo="fiscal_document",
            ator=tenant.api_key_prefix,
            tenant_id=tenant.id,
            resultado="ambigua",
            detalhe={"uf": pedido.emitente.uf.upper(), "serie": pedido.serie},
        )
        fatura.status = StatusFatura.PROCESSANDO
        fatura.erro = str(exc)[:500] or "envio sem confirmação"
        await db.commit()
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=str(exc) or "o autorizador não respondeu",
            pode_ter_sido_processada=True,
        ) from exc

    await auditoria.registrar(
        db,
        acao="nfce.emitir",
        recurso_tipo="fiscal_document",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=resultado.chave,
        resultado=desfecho_da_emissao(resultado),
        detalhe={
            "chave": resultado.chave,
            "cstat": resultado.cstat,
            "uf": pedido.emitente.uf.upper(),
            "serie": resultado.serie,
            "numero": resultado.numero,
            "protocolo": resultado.protocolo,
            "recibo": resultado.recibo,
            "idempotency_key": idempotency_key,
        },
    )
    if not resultado.cancelada:
        metricas.registrar_emissao(
            autorizador=pedido.emitente.uf.upper(),
            resultado=desfecho_na_metrica(resultado),
        )
    await db.execute(
        update(FiscalDocument)
        .where(FiscalDocument.id == resultado.documento_id)
        .values(invoice_id=fatura.id)
    )
    fatura.status = status_da_fatura(
        resultado,
        sem_autorizacao=(
            StatusFatura.PROCESSANDO
            if resultado.cstat in {"103", "105"}
            else StatusFatura.REJEITADA
        ),
    )
    await db.commit()

    return NfeEmitidaOut(
        chave=resultado.chave,
        numero=resultado.numero,
        serie=resultado.serie,
        cstat=resultado.cstat,
        autorizada=resultado.autorizada,
        protocolo=resultado.protocolo,
        recibo=resultado.recibo,
        motivo=resultado.motivo,
        xml_autorizado=(
            resultado.xml_autorizado.decode("utf-8", errors="replace")
            if resultado.xml_autorizado and resultado.autorizada
            else None
        ),
    )


async def _emitir_offline(
    db: AsyncSession,
    *,
    tenant: Tenant,
    pedido: PedidoNfceIn,
    registro: TenantCertificate,
    ambiente: AmbienteFiscal,
    idempotency_key: str,
    fatura: Invoice | None,
    assinatura: str,
) -> NfeEmitidaOut:
    """NFC-e em contingência off-line (tpEmis 9): emitida e assinada sem autorização prévia, sem transmitir.

    Número novo da sequência (Anexo IV §5: é vedado reutilizar número transmitido em emissão normal), `dhCont` e
    `xJust` no XML (Anexo IV §3), prazo de transmissão até o fim do primeiro dia útil seguinte. A transmissão é
    `POST /v1/contingencia/{chave}/transmitir`, com a mesma chave.
    """
    certificado = await certificados.abrir_para_uso(db, registro, operacao="assinatura")
    await _exigir_titular_do_cpf(db, tenant, pedido, certificado)
    if fatura is None:
        fatura = Invoice(
            tenant_id=tenant.id,
            idempotency_key=idempotency_key,
            status=StatusFatura.PENDENTE,
            tipo_documento=TipoDocumento.NFCE,
            ambiente=ambiente,
            valor_servico="0",
            descricao_servico="NFC-e emitida em contingência off-line por /v1/nfce/emitir",
            competencia=None,
            payload=idempotencia_corpo.marca(ROTA_EMITIR, assinatura),
        )
        db.add(fatura)
        await db.flush()
    try:
        emitido = await contingencia_nfe.emitir_sem_autorizacao(
            db,
            tenant_id=tenant.id,
            invoice_id=fatura.id,
            pedido=pedido,
            certificado=certificado,
            ambiente=ambiente,
            ator=tenant.api_key_prefix,
        )
    except ErroValidacaoNFe as exc:
        raise erro_de_leiaute(exc) from exc
    fatura.status = StatusFatura.PROCESSANDO
    await auditoria.registrar(
        db,
        acao="nfce.emitir",
        recurso_tipo="fiscal_document",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=emitido.documento.chave,
        resultado="contingencia_offline",
        detalhe={
            "chave": emitido.documento.chave,
            "uf": pedido.emitente.uf.upper(),
            "serie": pedido.serie,
            "numero": emitido.numero,
            "idempotency_key": idempotency_key,
        },
    )
    await db.commit()
    return NfeEmitidaOut(
        chave=emitido.documento.chave or "",
        numero=emitido.numero,
        serie=pedido.serie,
        cstat="",
        autorizada=False,
        motivo="emitida em contingência off-line: transmita até o prazo",
        contingencia=contingencia.para_saida(emitido.linha),
    )


@router.post(
    "/gerar",
    response_model=NfeGeradaOut,
    status_code=201,
    summary="Gera e assina NFC-e (não transmite)",
    responses={
        422: {"description": "Pedido NFC-e inválido"},
        409: {"description": "Pré-requisito do tenant (certificado)"},
    },
)
async def gerar_nfce_assinada(
    pedido: PedidoNfceIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> NfeGeradaOut:
    """Devolve o XML NFC-e assinado; não há chamada a autorizador."""
    # Antes de reservar número: ambiente fora do leiaute é 422, sem queimar a sequência.
    ambiente = _ambiente_do_pedido(pedido.ambiente)
    exigir_tpemis_do_cpf(pedido.emitente.cpf, tipo_emissao=pedido.tipo_emissao, modelo=65)
    if pedido.tipo_emissao == TPEMIS_EPEC:
        # O DANFE do EPEC só existe com o protocolo do evento (NT 2014.003 §03.1a D): gerar sem registrar não serve.
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="NFC-e em EPEC (tipo_emissao 4) exige o registro do evento: use POST /v1/nfce/emitir",
        )
    # Gera documento de produção (número reservado; off-line já tem efeito fiscal): mesma trava da emissão.
    exigir_producao_habilitada(tenant, modelo=SLUG_NFCE, ambiente=ambiente)
    pedido, csc = await _qrcode_do_pedido(db, tenant, pedido, ambiente)
    registro = await certificados.ativo(db, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: a NFC-e precisa ser assinada pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro, operacao="assinatura")
    await _exigir_titular_do_cpf(db, tenant, pedido, certificado)
    if pedido.tipo_emissao == TPEMIS_OFFLINE:
        # Off-line: além de gerar, registra a contingência (prazo) para a transmissão posterior.
        try:
            emitido = await contingencia_nfe.emitir_sem_autorizacao(
                db,
                tenant_id=tenant.id,
                invoice_id=None,
                pedido=pedido,
                certificado=certificado,
                ambiente=ambiente,
                ator=tenant.api_key_prefix,
            )
        except ErroValidacaoNFe as exc:
            raise erro_de_leiaute(exc) from exc
        await db.commit()
        return NfeGeradaOut(
            chave=emitido.documento.chave or "",
            xml=emitido.assinada.decode("utf-8"),
            assinado=True,
            transmitido=False,
            contingencia=contingencia.para_saida(emitido.linha),
        )
    numero = await numeracao.reservar(
        db,
        tenant.id,
        emitente=pedido.emitente.identificador,
        ambiente=tp_amb(ambiente),
        serie=pedido.serie,
        modelo=65,
    )
    responsavel = await responsavel_tecnico_servico.do_tenant(db, tenant.id, uf=pedido.emitente.uf)
    chave, xml = gerar_nfce_assinado(
        pedido,
        certificado,
        numero=numero,
        serie=pedido.serie,
        responsavel_tecnico=responsavel,
        csc=csc,
    )
    documento = FiscalDocument(
        tenant_id=tenant.id,
        tipo_documento=TipoDocumento.NFCE,
        ambiente=ambiente,
        chave=chave,
        numero=str(numero),
        serie=str(pedido.serie),
        xml_assinado=xml,
        emitido_em=datetime.now(UTC),
    )
    db.add(documento)
    # A numeração e o XML assinado são persistidos juntos. Não há protocolo porque
    # esta rota não autoriza nem transmite; o documento permanece sem status fiscal.
    await db.commit()
    return NfeGeradaOut(chave=chave, xml=xml, assinado=True, transmitido=False)


#: Situação da linha de contingência -> `status` do contrato da regularização (`StatusRegularizacao` mais o
#: `authorized`, que a fila local não tinha porque não transmitia).
_STATUS_DA_LINHA = {
    "pendente": "pending",
    "sem_confirmacao": "processing",
    "rejeitada": "rejected",
    "autorizada": "authorized",
}


async def _regularizacao_da_linha(
    db: AsyncSession, linha: contingencia_modelo.DocumentoContingencia
) -> RegularizacaoOut:
    documento = await db.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == linha.tenant_id,
            FiscalDocument.id == linha.fiscal_document_id,
        )
    )
    # Inalcançável sem documento: a linha tem chave estrangeira composta com CASCADE para ele.
    assert documento is not None
    autorizada = linha.status == STATUS_AUTORIZADA and reconciliacao.tem_autorizacao(documento)
    return RegularizacaoOut(
        chave=linha.chave,
        status=_STATUS_DA_LINHA[contingencia.status_vigente(linha)],
        cstat=linha.ultimo_cstat or "",
        motivo=linha.ultimo_motivo,
        tentativas=linha.tentativas,
        simulada=simulado(linha.chave),
        autorizada=autorizada,
        protocolo=documento.protocolo if autorizada else None,
    )


async def _linha_offline(
    db: AsyncSession, tenant: Tenant, chave: str
) -> contingencia_modelo.DocumentoContingencia:
    linha = await contingencia.obter(db, tenant_id=tenant.id, chave=chave)
    if linha is None or linha.modelo != MODELO_NFCE or linha.tp_emis != TPEMIS_OFFLINE:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe="não há NFC-e emitida em contingência off-line com esta chave para o tenant",
        )
    return linha


@router.post(
    "/{chave}/regularizacao",
    response_model=RegularizacaoOut,
    summary="Regulariza agora a NFC-e off-line, pelo mesmo caminho do worker (transmite com a mesma chave)",
    responses={
        403: {"description": "Produção não habilitada para o tenant"},
        404: {"description": "Não há NFC-e off-line com esta chave para o tenant"},
    },
)
async def regularizar_nfce(
    chave: str,
    uf: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> RegularizacaoOut:
    """Uma operação só com o worker (`app.contingencia.regularizacao_nfce.regularizar_agora`).

    Até 15/12/2026 esta rota gravava uma intenção local, sem transmitir, ao lado do worker. Agora ela dá o passo do
    worker para esta chave: reserva por prazo (item com outro worker ou na espera não sai de novo), consulta antes de
    reenviar o que ficou sem desfecho, trava de produção e escopo. A resposta mantém o contrato: `status` `pending`,
    `processing` (enviada sem desfecho), `rejected` ou `authorized`; `autorizada` e `protocolo` só com a prova gravada.
    """
    exigir_escopo_de_transmissao(tenant)
    chave = _validar_chave(chave, modelo=MODELO_NFCE, rotulo="NFC-e")
    linha = await _linha_offline(db, tenant, chave)
    if uf.upper() != linha.uf:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=f"a NFC-e {chave} é da UF {linha.uf}, não de {uf.upper()}",
        )
    if contingencia.status_vigente(linha) not in (STATUS_AUTORIZADA, "rejeitada"):
        # Repetição de quem já tem desfecho não transmite; o resto passa pela trava antes da rede.
        exigir_producao_habilitada(
            tenant, modelo=SLUG_NFCE, ambiente=ambiente_fiscal(linha.ambiente)
        )
        atual = await regularizacao_nfce.regularizar_agora(
            db, tenant_id=tenant.id, chave=chave, transporte=transporte
        )
        # Inalcançável: a linha acabou de ser lida para este tenant e só sai em cascata com o documento.
        assert atual is not None
        linha = atual
    return await _regularizacao_da_linha(db, linha)


@router.get(
    "/{chave}/regularizacao",
    response_model=RegularizacaoOut,
    summary="Estado da regularização da NFC-e off-line (a linha que o worker e a rota de transmissão atualizam)",
)
async def consultar_regularizacao_nfce(
    chave: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> RegularizacaoOut:
    chave = _validar_chave(chave, modelo=MODELO_NFCE, rotulo="NFC-e")
    return await _regularizacao_da_linha(db, await _linha_offline(db, tenant, chave))


@router.post(
    "/{chave}/regularizacao/simular",
    response_model=RegularizacaoOut,
    summary="Registra retorno sintético da regularização, sem autorização fiscal",
    dependencies=[Depends(exigir_simulacao_fiscal_habilitada)],
)
async def simular_regularizacao_nfce(
    chave: str,
    pedido: RegularizacaoSimuladaIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> RegularizacaoOut:
    """Endpoint de teste de integração: nunca grava protocolo no documento."""
    _exigir_simulacao_fiscal_habilitada()
    exigir_escopo_de_transmissao(tenant)
    chave = _validar_chave(chave, modelo=MODELO_NFCE, rotulo="NFC-e")
    linha_offline = await _linha_offline(db, tenant, chave)
    try:
        # A intenção local (sandbox) só existe aqui: a rota de regularização transmite pelo worker.
        await regularizacao_offline.enfileirar(
            db, tenant_id=tenant.id, chave=chave, uf=linha_offline.uf
        )
        await regularizacao_offline.simular_retorno(
            db,
            tenant_id=tenant.id,
            chave=chave,
            cstat=pedido.cstat,
            motivo=pedido.motivo,
        )
    except regularizacao_offline.DocumentoNaoElegivel as exc:
        raise ErroDeCliente(CodigoErro.DOCUMENTO_NAO_ENCONTRADO, detalhe=str(exc)) from exc
    except regularizacao_offline.RegularizacaoInvalida as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    linha = await regularizacao_offline.obter(db, tenant_id=tenant.id, chave=chave)
    if linha is None:  # pragma: no cover - a transação confirmada sempre deixa uma linha
        raise RuntimeError("retorno de regularização não foi persistido")
    return _regularizacao_out(linha)


@router.post(
    "/{chave}/cancelamento",
    response_model=CancelamentoNfceOut,
    summary="Cancela a NFC-e (evento 110111) — transmite ao autorizador, com a prova gravada",
    responses={
        404: {"description": "NFC-e inexistente para este tenant"},
        409: {
            "description": "Outra justificativa já pedida, ou NFC-e cancelada por outro evento (110112)"
        },
        422: {
            "description": "NFC-e sem autorização, ou evento recusado pela autoridade (cStat literal)"
        },
        504: {"description": "Autorizador inacessível; repetir o mesmo pedido é seguro"},
    },
)
async def cancelar_nfce(
    chave: str,
    pedido: CancelamentoNfceIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> CancelamentoNfceOut:
    """Mesmo serviço do `/v1/nfe/{chave}/cancelar` e do `/v2` (`app.nfe.evento_servico.registrar`).

    Até 15/12/2026 esta rota só gravava a intenção local, sem transmitir. Agora ela grava a intenção (quem pediu,
    com que justificativa) e transmite o 110111 com o endereço de evento do modelo 65 da UF do emitente:

    - 135: `registrado` e `autorizada` true, `cstat` e `protocolo` do evento, a nota fica cancelada e o webhook
      `nfce.cancelada` sai;
    - 573: a consulta de situação busca a prova; sem ela, `cancelamento_a_confirmar` e a nota não muda;
    - rejeição: 422 com o `cStat` literal; queda: 504, e repetir o mesmo pedido é seguro;
    - repetição depois do cancelamento: o evento gravado volta (`ja_estava_registrado`), nada é enviado;
    - NFC-e cancelada por substituição (110112): 409, nada é enviado.
    """
    exigir_escopo_de_transmissao(tenant)
    chave = _validar_chave(chave, modelo=MODELO_NFCE, rotulo="NFC-e")
    documento = await db.scalar(
        select(FiscalDocument).where(
            FiscalDocument.tenant_id == tenant.id,
            FiscalDocument.chave == chave,
            FiscalDocument.tipo_documento == TipoDocumento.NFCE,
        )
    )
    if documento is None:
        raise ErroDeCliente(CodigoErro.DOCUMENTO_NAO_ENCONTRADO, detalhe=f"NFC-e {chave}")
    if reconciliacao.foi_cancelada(documento):
        # Repetição: devolve o 110111 gravado com prova, antes da trava de produção e sem rede.
        gravado = await evento_servico.cancelamento_com_prova(db, documento.id, TP_CANCELAMENTO)
        if gravado is None:
            raise ErroDeCliente(
                CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
                detalhe=f"a NFC-e {chave} já foi cancelada por outro evento; nada foi enviado",
            )
        linha = await cancelamento_nfce_offline.obter(db, tenant_id=tenant.id, chave=chave)
        return _cancelamento_transmitido(
            linha,
            chave=chave,
            justificativa=pedido.justificativa,
            solicitado_por=tenant.api_key_prefix,
            evento=nfe_eventos.EventoOut(
                chave=chave,
                tipo_evento=TP_CANCELAMENTO,
                sequencia=gravado.sequencia,
                cstat=gravado.cstat or "",
                motivo=gravado.motivo,
                protocolo=gravado.protocolo_evento,
                registrado=True,
                ja_estava_registrado=True,
            ),
        )
    # Produção (E9): depois da repetição (que não transmite) e antes de gravar a intenção e de qualquer rede.
    exigir_producao_habilitada(tenant, modelo=SLUG_NFCE, ambiente=documento.ambiente)
    documento_id = documento.id  # o registro concorrente desfaz a transação e expira `documento`
    try:
        linha = await cancelamento_nfce_offline.enfileirar(
            db,
            tenant_id=tenant.id,
            chave=chave,
            justificativa=pedido.justificativa,
            solicitado_por=tenant.api_key_prefix,
            origem="api_key",
        )
    except cancelamento_nfce_offline.DocumentoNaoCancelavel as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    except cancelamento_nfce_offline.ConflitoCancelamento as exc:
        raise ErroDeCliente(CodigoErro.CANCELAMENTO_NFCE_CONFLITO) from exc
    except cancelamento_nfce_offline.CancelamentoNfceInvalido as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    evento = await nfe_eventos.registrar_evento(
        chave=chave,
        tipo=TP_CANCELAMENTO,
        texto=linha.justificativa,
        tenant=tenant,
        ator=tenant.api_key_prefix,
        db=db,
        transporte=transporte,
        modelo=MODELO_NFCE,
    )
    linha = await cancelamento_nfce_offline.obter(db, tenant_id=tenant.id, chave=chave)
    assert linha is not None  # gravada por `enfileirar` acima, na mesma credencial
    linha.ultimo_cstat = evento.cstat[:4]
    linha.ultimo_motivo = (evento.motivo or "")[:500] or None
    linha.simulada = simulado(chave)
    # O aviso segue a nota gravada (relida com trava), não o cStat: cancelada agora, pelo 135 ou pela prova do 573.
    # Repetição concorrente (o outro pedido cancelou e avisou) devolve o 135 gravado com `ja_estava_registrado`.
    gravada = await reler_com_trava(db, tenant.id, FiscalDocument.id == documento_id)
    assert (
        gravada is not None
    )  # o `NfeEvento` gravado tem chave estrangeira com CASCADE para a nota
    if reconciliacao.foi_cancelada(gravada) and (
        not evento.ja_estava_registrado or evento.cstat in evento_servico.CSTAT_JA_REGISTRADO
    ):
        await webhooks.enfileirar(
            db,
            tenant,
            tipo_evento="nfce.cancelada",
            payload={
                "chave": chave,
                "tipo_evento": TP_CANCELAMENTO,
                "protocolo": evento.protocolo,
                "cstat": evento.cstat,
            },
        )
    await db.commit()
    return _cancelamento_transmitido(
        linha,
        chave=chave,
        justificativa=linha.justificativa,
        solicitado_por=linha.solicitado_por,
        evento=evento,
    )


@router.get(
    "/{chave}/cancelamento",
    response_model=CancelamentoNfceOut,
    summary="Cancelamento da NFC-e: o pedido e a situação real do evento 110111 (prova gravada)",
)
async def consultar_cancelamento_nfce(
    chave: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> CancelamentoNfceOut:
    """Os mesmos campos do `POST`, pela situação gravada: `registrado` e `autorizada` só com o 110111 registrado com
    prova; `cancelamento_a_confirmar` quando o último retorno foi 573 e a prova ainda não veio."""
    chave = _validar_chave(chave, modelo=MODELO_NFCE, rotulo="NFC-e")
    linha = await cancelamento_nfce_offline.obter(db, tenant_id=tenant.id, chave=chave)
    if linha is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe="não existe pedido de cancelamento desta NFC-e para o tenant",
        )
    saida = _cancelamento_out(linha)
    if linha.simulada and not simulado(chave):
        # Retorno sintético (/simular) da nota real: nunca afirma registro. Na nota de simulação, o evento é o gravado.
        return saida
    gravado = await evento_servico.cancelamento_com_prova(
        db, linha.fiscal_document_id, TP_CANCELAMENTO
    )
    if gravado is None:
        return saida.model_copy(
            update={
                "tipo_evento": TP_CANCELAMENTO if linha.ultimo_cstat else None,
                "cancelamento_a_confirmar": linha.ultimo_cstat
                in evento_servico.CSTAT_JA_REGISTRADO,
            }
        )
    return saida.model_copy(
        update={
            "cstat": gravado.cstat or "",
            "motivo": gravado.motivo,
            "protocolo": gravado.protocolo_evento,
            "autorizada": True,
            "registrado": True,
            "tipo_evento": TP_CANCELAMENTO,
            "sequencia": gravado.sequencia,
        }
    )


@router.post(
    "/{chave}/cancelamento/preparar",
    response_model=CancelamentoNfceOut,
    summary="Prepara e assina localmente o evento de cancelamento NFC-e, sem transmissão",
)
async def preparar_cancelamento_nfce(
    chave: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> CancelamentoNfceOut:
    """Gera o artefato assinado localmente; não chama SEFAZ nem altera o estado fiscal."""
    exigir_escopo_de_transmissao(tenant)
    chave = _validar_chave(chave, modelo=MODELO_NFCE, rotulo="NFC-e")
    registro = await certificados.ativo(db, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo para assinar o evento de cancelamento",
        )
    certificado = await certificados.abrir_para_uso(
        db, registro, operacao="nfce_cancelamento_preparar"
    )
    try:
        linha = await cancelamento_nfce_offline.preparar_evento(
            db, tenant_id=tenant.id, chave=chave, certificado=certificado
        )
    except cancelamento_nfce_offline.DocumentoNaoEncontrado as exc:
        raise ErroDeCliente(CodigoErro.DOCUMENTO_NAO_ENCONTRADO, detalhe=str(exc)) from exc
    except (
        cancelamento_nfce_offline.DocumentoNaoCancelavel,
        cancelamento_nfce_offline.CancelamentoNfceInvalido,
        cancelamento_nfce_offline.CertificadoEmitenteDivergente,
    ) as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    return _cancelamento_out(linha)


@router.post(
    "/{chave}/cancelamento/simular",
    response_model=CancelamentoNfceOut,
    summary="Registra retorno sintético do cancelamento NFC-e, sem autorização fiscal",
    dependencies=[Depends(exigir_simulacao_fiscal_habilitada)],
)
async def simular_cancelamento_nfce(
    chave: str,
    pedido: CancelamentoNfceSimuladaIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> CancelamentoNfceOut:
    """Endpoint de teste: nunca grava protocolo nem marca FiscalDocument como cancelado."""
    _exigir_simulacao_fiscal_habilitada()
    exigir_escopo_de_transmissao(tenant)
    chave = _validar_chave(chave, modelo=MODELO_NFCE, rotulo="NFC-e")
    try:
        linha = await cancelamento_nfce_offline.simular_retorno(
            db,
            tenant_id=tenant.id,
            chave=chave,
            cstat=pedido.cstat,
            motivo=pedido.motivo,
        )
    except cancelamento_nfce_offline.DocumentoNaoEncontrado as exc:
        raise ErroDeCliente(CodigoErro.DOCUMENTO_NAO_ENCONTRADO, detalhe=str(exc)) from exc
    except cancelamento_nfce_offline.CancelamentoNfceInvalido as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    return _cancelamento_out(linha)


@router.post(
    "/{chave}/recibo",
    response_model=ConsultaReciboNfceOut,
    summary="Enfileira consulta local do recibo NFC-e, sem transmissão",
)
async def enfileirar_consulta_recibo_nfce(
    chave: str,
    pedido: ConsultaReciboNfceIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> ConsultaReciboNfceOut:
    """Vincula o `nRec` persistido à NFC-e sem abrir o webservice."""
    exigir_escopo_de_transmissao(tenant)
    chave = _validar_chave(chave, modelo=MODELO_NFCE, rotulo="NFC-e")
    try:
        linha = await consulta_recibo_nfce_offline.enfileirar(
            db,
            tenant_id=tenant.id,
            chave=chave,
            recibo=pedido.recibo,
        )
    except consulta_recibo_nfce_offline.DocumentoNaoEncontrado as exc:
        raise ErroDeCliente(CodigoErro.DOCUMENTO_NAO_ENCONTRADO, detalhe=str(exc)) from exc
    except (
        consulta_recibo_nfce_offline.ConsultaReciboInvalida,
        consulta_recibo_nfce_offline.ConflitoConsultaRecibo,
    ) as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    return _consulta_recibo_out(linha)


@router.get(
    "/{chave}/recibo",
    response_model=ConsultaReciboNfceOut,
    summary="Consulta o estado local do recibo NFC-e",
)
async def consultar_recibo_nfce(
    chave: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> ConsultaReciboNfceOut:
    chave = _validar_chave(chave, modelo=MODELO_NFCE, rotulo="NFC-e")
    linha = await consulta_recibo_nfce_offline.obter(db, tenant_id=tenant.id, chave=chave)
    if linha is None:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe="não existe consulta de recibo desta NFC-e para o tenant",
        )
    return _consulta_recibo_out(linha)


@router.post(
    "/{chave}/recibo/simular",
    response_model=ConsultaReciboNfceOut,
    summary="Registra retorno sintético do recibo NFC-e, sem autorização fiscal",
)
async def simular_recibo_nfce(
    chave: str,
    pedido: ConsultaReciboNfceSimuladaIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> ConsultaReciboNfceOut:
    """Aplica cStat localmente sem gravar protocolo ou XML autorizado."""
    _exigir_simulacao_fiscal_habilitada()
    exigir_escopo_de_transmissao(tenant)
    chave = _validar_chave(chave, modelo=MODELO_NFCE, rotulo="NFC-e")
    try:
        resultado = await consulta_recibo_nfce_offline.simular_retorno(
            db,
            tenant_id=tenant.id,
            chave=chave,
            cstat=pedido.cstat,
            motivo=pedido.motivo,
        )
    except consulta_recibo_nfce_offline.DocumentoNaoEncontrado as exc:
        raise ErroDeCliente(CodigoErro.DOCUMENTO_NAO_ENCONTRADO, detalhe=str(exc)) from exc
    except (
        consulta_recibo_nfce_offline.ConsultaReciboInvalida,
        consulta_recibo_nfce_offline.ConflitoConsultaRecibo,
    ) as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    return ConsultaReciboNfceOut(
        chave=resultado.chave,
        recibo=resultado.recibo,
        status=resultado.status,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        tentativas=resultado.tentativas,
        simulada=resultado.simulada,
        autorizada=resultado.autorizada,
        protocolo=resultado.protocolo,
    )


@router.get(
    "/{chave}/situacao",
    response_model=SituacaoOut,
    summary="Consulta a situação da NFC-e modelo 65 na SEFAZ",
)
async def situacao_nfce(
    chave: str,
    uf: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
    ambiente: TpAmbConsulta | None = AMBIENTE_CONSULTA,
) -> SituacaoOut:
    """Se a chave é de uma NFC-e sua, já autorizada aqui, a consulta que lista o cancelamento registrado grava a prova dele: a
    nota passa a cancelada, como no cancelamento pedido aqui. O 101, 102, 151 ou 155 sem o evento não muda o estado: o PDF
    passa a sair com "SITUAÇÃO A CONFIRMAR", e o 100 de outra consulta não tira a marca. Para a nota válida marcada por
    engano, `POST /v1/nfce/{chave}/reconciliar`. Resposta com o protocolo de outra autorização não grava nada."""
    chave = _validar_chave(chave, modelo=MODELO_NFCE, rotulo="NFC-e")
    efetivo = ambiente_da_consulta(
        tenant,
        gravado=await ambiente_gravado(
            db,
            FiscalDocument.tenant_id == tenant.id,
            FiscalDocument.chave == chave,
            FiscalDocument.tipo_documento == TipoDocumento.NFCE,
        ),
        pedido=ambiente,
    )
    url = await _url_consulta(db, uf=uf, ambiente=efetivo, modelo=MODELO_NFCE)
    pedido = montar_consSitNFe(chave=chave, ambiente=tp_amb(efetivo))
    validar_pedido(pedido)
    bruto = await _protegido(
        uf_circuito=uf,
        ambiente=efetivo,
        modelo=MODELO_NFCE,
        transporte=transporte,
        chamada=lambda: ClienteSefaz(transporte).chamar(
            url=url,
            xml_fiscal=pedido,
            servico=servicos_soap.NFE_CONSULTA_PROTOCOLO,
        ),
    )
    situacao = _validar_consulta(chave, bruto, ambiente=efetivo)
    await evento_servico.registrar_consulta(
        db,
        tenant_id=tenant.id,
        chave=chave,
        ambiente=efetivo,
        resposta=bruto,
        origem=Origem(tenant.api_key_prefix, "nfce.situacao"),
    )
    return SituacaoOut(
        chave=chave,
        cstat=situacao.cstat,
        motivo=situacao.motivo,
        autorizada=situacao.autorizada,
        protocolo=situacao.protocolo,
    )


@router.post(
    "/{chave}/reconciliar",
    response_model=ReconciliacaoOut,
    summary="Reconcilia NFC-e sem confirmação: consulta a chave e grava o veredito",
)
async def reconciliar_nfce(
    chave: str,
    uf: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
) -> ReconciliacaoOut:
    """Também é por aqui que o emitente confirma a NFC-e autorizada que uma consulta disse encerrada (101, 102, 151 ou 155) e
    cujo PDF sai com "SITUAÇÃO A CONFIRMAR". A marca só sai se a consulta nova responde 100 ou 150 com o protocolo gravado e não
    lista nenhum cancelamento; se ela lista o cancelamento registrado, a nota passa a cancelada; em qualquer outro caso a
    marca fica, e a resposta traz o código dela com `autorizada` falso. O pedido fica na trilha de auditoria. Nota
    autorizada sem a marca é 422.

    Nota sem resposta que o Fisco já cancelou (101, 151 ou 155): termina cancelada, se a resposta traz o protocolo da autorização
    e o evento de cancelamento. Faltando um dos dois, nada é gravado; consulte de novo mais tarde, sem reenviar a nota.
    """
    exigir_escopo_de_transmissao(tenant)
    chave = _validar_chave(chave, modelo=MODELO_NFCE, rotulo="NFC-e")
    try:
        # O ambiente é o do documento gravado: NFC-e de produção consulta produção.
        ambiente = await reconciliacao.ambiente_do_documento(
            db, tenant_id=tenant.id, chave=chave, modelo_esperado=MODELO_NFCE
        )
        url = await _url_consulta(db, uf=uf, ambiente=ambiente, modelo=MODELO_NFCE)
        resultado = await reconciliacao.reconciliar(
            db,
            tenant_id=tenant.id,
            chave=chave,
            transporte=transporte,
            url=url,
            ambiente=tp_amb(ambiente),
            modelo_esperado=MODELO_NFCE,
            confirmar=True,
            origem=Origem(tenant.api_key_prefix, "nfce.reconciliar"),
        )
    except reconciliacao.DocumentoNaoEncontrado as exc:
        raise ErroDeCliente(
            CodigoErro.DOCUMENTO_NAO_ENCONTRADO,
            detalhe="a chave não pertence a uma NFC-e deste tenant",
        ) from exc
    except (ErroSefazDefinitivo, ErroTransporte) as exc:
        raise falha_da_consulta(exc, consultar=f"POST /v1/nfce/{chave}/reconciliar") from None
    except ValueError as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc

    if not (resultado.cancelada or resultado.confirmacao):
        metricas.registrar_emissao(
            autorizador=uf.upper(),
            resultado="autorizada" if resultado.autorizada else "rejeitada",
        )
    await auditoria.registrar(
        db,
        acao="nfce.reconciliar",
        recurso_tipo="fiscal_document",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=chave,
        resultado=resultado.desfecho,
        detalhe={"chave": chave, "cstat": resultado.cstat, "uf": uf.upper()},
    )
    await db.commit()
    return ReconciliacaoOut(
        chave=chave,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        autorizada=resultado.autorizada,
        protocolo=resultado.protocolo,
        xml_autorizado=(
            resultado.xml_autorizado.decode("utf-8") if resultado.xml_autorizado else None
        ),
        documento_autorizado=resultado.autorizada,
    )
