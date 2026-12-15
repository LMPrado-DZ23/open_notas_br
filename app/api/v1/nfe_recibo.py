"""Consulta de recibo do lote assíncrono — o desfecho do `105`.

`POST /v1/nfe/recibos/{recibo}` pergunta o resultado do lote e, quando a SEFAZ já processou, **aplica** o
desfecho nos documentos do tenant (protocolo + `procNFe` para quem foi autorizado). Sem isso, `105` seria
um beco sem saída e o emitente reenviaria o lote — cria duplicidade.

Consulta é idempotente: circuito + retentativa. Autorização continua sem retry.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.nfe_consulta import (
    AMBIENTE_CONSULTA,
    TpAmbConsulta,
    _protegido,
    ambiente_da_consulta,
    ambiente_gravado,
)
from app.api.v1.nfe_emissao import obter_transporte
from app.core import auditoria, servicos_soap
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.metrics import registro as metricas
from app.core.transmissao import exigir_escopo_de_transmissao
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import get_session
from app.nfe import reconciliacao
from app.nfe.recibo import (
    interpretar_retorno,
    montar_consReciNFe,
    validar_pedido,
    validar_retorno,
)
from app.nfe.transporte import ClienteSefaz, TransporteSOAP
from app.nfe.validacao import ErroValidacaoNFe

router = APIRouter(prefix="/nfe", tags=["nfe"])

MODELO_NFE = "55"
#: NF-e e NFC-e têm lote assíncrono no mesmo leiaute 4.00, cada uma no `NFeRetAutorizacao` do seu modelo.
TIPO_DO_MODELO = {"55": TipoDocumento.NFE, "65": TipoDocumento.NFCE}


class ResultadoReciboOut(BaseModel):
    recibo: str
    cstat: str
    motivo: str | None = None
    processado: bool
    em_processamento: bool
    autorizadas: int = 0
    documentos_atualizados: int = 0
    chaves: list[str] = Field(default_factory=list)


async def _url_recibo(
    db: AsyncSession, *, uf: str, ambiente: AmbienteFiscal, modelo: str = MODELO_NFE
) -> str:
    url = await db.scalar(
        select(WebserviceSefaz.url).where(
            WebserviceSefaz.modelo == modelo,
            WebserviceSefaz.uf == uf.upper(),
            WebserviceSefaz.ambiente == tp_amb(ambiente),
            WebserviceSefaz.servico == ServicoSefaz.NFE_RET_AUTORIZACAO,
        )
    )
    if url is None:
        raise ErroDeCliente(
            CodigoErro.TRANSMISSAO_NAO_DISPONIVEL,
            detalhe=(
                f"sem endpoint de consulta de recibo do modelo {modelo} para {uf.upper()} no ambiente "
                f"{ambiente}"
            ),
        )
    return url


@router.post(
    "/recibos/{recibo}",
    response_model=ResultadoReciboOut,
    summary="Consulta o recibo do lote assíncrono e aplica o desfecho nos documentos",
)
async def consultar_recibo(
    recibo: str,
    uf: str,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
    ambiente: TpAmbConsulta | None = AMBIENTE_CONSULTA,
    modelo: Literal["55", "65"] = Query(
        MODELO_NFE,
        description="Modelo do lote: 55 (NF-e, padrão) ou 65 (NFC-e emitida com sincrono=false)",
    ),
) -> ResultadoReciboOut:
    exigir_escopo_de_transmissao(tenant)
    if not recibo.isdigit() or not (1 <= len(recibo) <= 15):
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe="número do recibo deve ter de 1 a 15 dígitos",
        )

    efetivo = ambiente_da_consulta(
        tenant,
        gravado=await ambiente_gravado(
            db,
            FiscalDocument.tenant_id == tenant.id,
            FiscalDocument.recibo == recibo,
            FiscalDocument.tipo_documento == TIPO_DO_MODELO[modelo],
        ),
        pedido=ambiente,
    )
    url = await _url_recibo(db, uf=uf, ambiente=efetivo, modelo=modelo)

    pedido = montar_consReciNFe(recibo=recibo, ambiente=tp_amb(efetivo))
    validar_pedido(pedido)

    # Reaproveita a chamada protegida (circuito + retentativa) da consulta.
    bruto = await _protegido(
        uf_circuito=uf,
        transporte=transporte,
        chamada=lambda: ClienteSefaz(transporte).chamar(
            url=url,
            xml_fiscal=pedido,
            servico=servicos_soap.NFE_RET_AUTORIZACAO,
        ),
    )
    try:
        validar_retorno(bruto)
    except ErroValidacaoNFe as exc:
        # Resposta fora do leiaute é falha do autorizador ou de transporte corrompido: retentável.
        raise ErroDeCliente(
            CodigoErro.AUTORIZADOR_INACESSIVEL,
            detalhe=f"resposta do autorizador não valida no leiaute: {exc}",
        ) from exc

    resultado = interpretar_retorno(bruto)

    atualizados: list = []
    if resultado.processado and resultado.resultados:
        atualizados = await reconciliacao.aplicar_recibo(
            db, tenant_id=tenant.id, resultado=resultado, modelo=modelo
        )
        # Só conta autorização depois que o procNFe passou por XSD/XMLDSig e foi
        # persistido; o cStat do retorno, isoladamente, não é prova suficiente.
        autorizadas = len(atualizados)
        if autorizadas:
            metricas.registrar_emissao(autorizador=uf.upper(), resultado="autorizada")
    else:
        autorizadas = 0

    await auditoria.registrar(
        db,
        acao="nfe.consultar_recibo",
        recurso_tipo="lote_nfe",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=recibo,
        resultado="autorizada" if autorizadas else resultado.cstat,
        detalhe={"cstat": resultado.cstat, "uf": uf.upper(), "modelo": modelo},
    )
    await db.commit()

    return ResultadoReciboOut(
        recibo=recibo,
        cstat=resultado.cstat,
        motivo=resultado.motivo,
        processado=resultado.processado,
        em_processamento=resultado.em_processamento,
        autorizadas=autorizadas,
        documentos_atualizados=len(atualizados),
        chaves=[item.chave for item in resultado.resultados],
    )


__all__ = ["ResultadoReciboOut", "router"]
