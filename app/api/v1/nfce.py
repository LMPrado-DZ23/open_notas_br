"""`POST /v1/nfce/gerar` — gera e assina NFC-e localmente, sem transmissão."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_emissao import (
    NfeEmitidaOut,
    _exigir_escopo_de_transmissao,
    obter_cota,
    obter_transporte,
)
from app.certificates import service as certificados
from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.cota_emissao import CotaDeEmissaoExcedida, EmissaoCota, LimitadorIndisponivel
from app.core.idempotencia import travar
from app.core.metrics import registro as metricas
from app.core.resiliencia import chave_sefaz, executar, registro_padrao
from app.db.models.enums import AmbienteFiscal, StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import get_session
from app.nfe import numeracao
from app.nfe import servico as emissao
from app.nfe.pedido import NfeGeradaOut, PedidoNfceIn, gerar_nfce_assinado
from app.nfe.transporte import ErroTransporte, TransporteSOAP

router = APIRouter(prefix="/nfce", tags=["nfce"])

MODELO_NFCE = "65"


async def _url_do_autorizador_nfce(db: AsyncSession, *, uf: str, ambiente: AmbienteFiscal) -> str:
    """Busca o endpoint NFC-e da tabela oficial, nunca de um campo do pedido."""
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == MODELO_NFCE,
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.ambiente == ("1" if ambiente == AmbienteFiscal.PRODUCAO else "2"),
            WebserviceSefaz.servico == ServicoSefaz.NFE_AUTORIZACAO,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=f"sem endpoint de autorização de NFC-e para {uf.upper()} no ambiente {ambiente}",
        )
    return url


def _resposta_nfce_existente(documento: FiscalDocument) -> NfeEmitidaOut:
    """Converte um documento já associado à chave de idempotência em resposta estável."""
    return NfeEmitidaOut(
        chave=documento.chave or "",
        numero=int(documento.numero or 0),
        serie=int(documento.serie or 1),
        cstat=documento.codigo_status or "",
        autorizada=bool(documento.protocolo),
        protocolo=documento.protocolo,
        xml_autorizado=documento.xml_autorizado,
        ja_existia=True,
    )


@router.post(
    "/emitir",
    response_model=NfeEmitidaOut,
    status_code=201,
    summary="Emite NFC-e modelo 65 usando transporte injetável",
    responses={
        200: {"description": "Requisição repetida com a mesma Idempotency-Key"},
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
    _exigir_escopo_de_transmissao(tenant)
    await travar(db, tenant.id, idempotency_key)
    fatura_existente = await db.scalar(
        select(Invoice).where(
            Invoice.tenant_id == tenant.id, Invoice.idempotency_key == idempotency_key
        )
    )
    if fatura_existente is not None:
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
        if existente is not None:
            if existente.tipo_documento is not TipoDocumento.NFCE:
                raise ErroDeCliente(
                    CodigoErro.PEDIDO_INVALIDO,
                    detalhe="Idempotency-Key já está vinculada a outro modelo fiscal",
                )
            return _resposta_nfce_existente(existente)

    try:
        await cota.verificar(str(tenant.id))
    except CotaDeEmissaoExcedida as exc:
        raise ErroDeCliente(
            CodigoErro.COTA_EXCEDIDA,
            detalhe=f"cota de emissão excedida; tente de novo em {exc.retry_after_s}s",
        ) from exc
    except LimitadorIndisponivel as exc:
        raise ErroDeCliente(
            CodigoErro.LIMITADOR_INDISPONIVEL,
            detalhe=(
                "não foi possível contar a cota de emissão e a política é falhar fechada: "
                f"repita em {exc.retry_after_s}s"
            ),
        ) from exc

    registro = await certificados.ativo(db, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: a NFC-e precisa ser assinada pelo emitente",
        )

    ambiente = AmbienteFiscal.PRODUCAO if pedido.ambiente == "1" else AmbienteFiscal.HOMOLOGACAO
    url = await _url_do_autorizador_nfce(db, uf=pedido.emitente.uf, ambiente=ambiente)
    certificado = await certificados.abrir_para_uso(db, registro, operacao="assinatura")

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
        )
        db.add(fatura)
        await db.flush()

    chave_circuito = chave_sefaz(pedido.emitente.uf, "nfce-autorizacao")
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
            ),
            erros_transitorios=(ErroTransporte,),
        )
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
        ) from exc
    except ErroTransporte as exc:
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
        ) from exc

    await auditoria.registrar(
        db,
        acao="nfce.emitir",
        recurso_tipo="fiscal_document",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=resultado.chave,
        resultado="autorizada" if resultado.autorizada else "rejeitada",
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
    metricas.registrar_emissao(
        autorizador=pedido.emitente.uf.upper(),
        resultado="autorizada" if resultado.autorizada else "rejeitada",
    )
    await db.execute(
        update(FiscalDocument)
        .where(FiscalDocument.id == resultado.documento_id)
        .values(invoice_id=fatura.id)
    )
    fatura.status = (
        StatusFatura.AUTORIZADA
        if resultado.autorizada
        else (
            StatusFatura.PROCESSANDO
            if resultado.cstat in {"103", "105"}
            else StatusFatura.REJEITADA
        )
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
            if resultado.xml_autorizado
            else None
        ),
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
    registro = await certificados.ativo(db, tenant.id)
    if registro is None:
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe="nenhum certificado A1 ativo: a NFC-e precisa ser assinada pelo emitente",
        )
    certificado = await certificados.abrir_para_uso(db, registro, operacao="assinatura")
    numero = await numeracao.reservar(db, tenant.id, serie=pedido.serie, modelo=65)
    chave, xml = gerar_nfce_assinado(pedido, certificado, numero=numero, serie=pedido.serie)
    documento = FiscalDocument(
        tenant_id=tenant.id,
        tipo_documento=TipoDocumento.NFCE,
        ambiente=(
            AmbienteFiscal.PRODUCAO if pedido.ambiente == "1" else AmbienteFiscal.HOMOLOGACAO
        ),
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
