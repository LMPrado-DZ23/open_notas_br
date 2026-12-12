"""CT-e OS (modelo 67): geração assinada e emissão, no mesmo desenho das rotas do CT-e 57.

- `POST /v1/transportes/cte-os` **gera e assina**, não transmite. Reserva o número pela numeração transacional
  do projeto (tenant + série + modelo 67) quando número e chave são omitidos, como `POST /cte`.
- `POST /v1/transportes/cte-os/emitir` passa pelo fluxo comum de transmissão de transporte
  (`transportes_transmissao._fluxo`): escopo, trava por chave (idempotência), certificado do emitente,
  geração validada no XSD, endpoint da tabela oficial, circuito por UF, protocolo e `cteOSProc` validado.

**Endpoint.** A URL do `CTeRecepcaoOSV4` vem da tabela `webservices_sefaz` com `modelo='67'` (CHECK ampliado
na migration 0035), importada por `app.catalogo` do catálogo versionado: `data/endpoints_cte_oficial.json` para
as UFs que a página oficial da SVRS identifica (https://dfe-portal.svrs.rs.gov.br/cte/Servicos, extraída por
`scripts/extrair_servicos_cte_svrs.py`) e `data/endpoints_nfe_acbr.json` (terceiro, ACBr) para as demais, com a
procedência em `fonte_url`.
UF/ambiente sem linha recusa com `TRANSMISSAO_NAO_DISPONIVEL` (501) antes de qualquer chamada externa — o mesmo
erro estável de quando falta endpoint para o CT-e 57.

O tenant vem da API key. Não há `tenant_id` no corpo.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session, tenant_atual
from app.api.v1.nfe_emissao import obter_transporte
from app.api.v1.transportes import (
    MEDIA_XML,
    _certificado_do_tenant,
    _identidade_documento,
    exigir_certificado_do_emitente,
    recusa_de_leiaute,
)
from app.api.v1.transportes_transmissao import DocumentoEmitidoOut, _ambiente, _fluxo, _Perfil
from app.core.ambiente import tp_amb
from app.core.config import Settings, get_settings
from app.cteos import MODELO, REGRA_XSD, ErroCTeOS
from app.cteos import autorizacao as cteos_autorizacao
from app.cteos.gerador import gerar_assinado
from app.cteos.schemas import CTeOSIn
from app.cteos.transmissao import enviar
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz
from app.nfe.transporte import TransporteSOAP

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
    chave: str = Field(pattern=r"^\d{44}$")
    ambiente: str = Field(
        default="homologacao",
        pattern="^(homologacao|producao)$",
        description="produção exige autorização escrita do dono (A6)",
    )


@router.post(
    "/cte-os",
    summary="Gera e assina um CT-e OS (modelo 67; não transmite)",
    response_class=Response,
    responses={
        200: {"content": {MEDIA_XML: {}}, "description": "XML do CT-e OS assinado e validado"},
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
) -> Response:
    certificado = await _certificado_do_tenant(sessao, tenant, conf)
    # Antes de reservar número: assinar com A1 de outro CNPJ queimaria a sequência.
    exigir_certificado_do_emitente(certificado, payload.emitente.cnpj)
    payload = await _identidade_documento(payload, tenant=tenant, sessao=sessao, modelo=MODELO)
    # Geração local, sem transmissão: o documento sai e fica em homologação (`tpAmb=2`).
    ambiente = AmbienteFiscal.HOMOLOGACAO
    try:
        xml = gerar_assinado(payload.para_dominio(ambiente=tp_amb(ambiente)), certificado)
    except ErroCTeOS as exc:
        # XSD do documento ou do modal recusou: `REGRA_LEIAUTE`, e o número reservado volta com o rollback.
        raise recusa_de_leiaute(exc, regra=REGRA_XSD) from exc
    except ValueError as exc:
        # Regra local recusou: é erro do pedido, e o número reservado volta com o rollback.
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc

    sessao.add(
        FiscalDocument(
            tenant_id=tenant.id,
            tipo_documento=TipoDocumento.CTE_OS,
            ambiente=ambiente,
            chave=payload.chave,
            numero=str(payload.numero),
            serie=str(payload.serie),
            xml_assinado=xml.decode("utf-8"),
            emitido_em=datetime.now(UTC),
        )
    )
    # Só gera localmente: sem transmissão não há protocolo nem status de autorização.
    await sessao.commit()
    logger.info(
        "CT-e OS gerado e assinado",
        extra={"tenant_id": str(tenant.id), "chave": payload.chave},
    )
    return Response(content=xml, media_type=MEDIA_XML)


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
) -> DocumentoEmitidoOut:
    ambiente = _ambiente(pedido.ambiente)
    return await _fluxo(
        db=db,
        tenant=tenant,
        transporte=transporte,
        perfil=PERFIL_CTE_OS,
        chave=pedido.chave,
        cnpj_emitente=pedido.emitente.cnpj,
        numero=pedido.numero,
        serie=pedido.serie,
        uf=pedido.emitente.endereco.uf,
        ambiente=ambiente,
        assinar=gerar_assinado,
        para_dominio=pedido.para_dominio(ambiente=tp_amb(ambiente)),
        transmitir=lambda assinado, url: enviar(transporte, url=url, cteos_assinado=assinado),
        interpretar=cteos_autorizacao.interpretar_retorno,
        montar_proc=lambda resultado, assinado: resultado.proc(assinado),
        validar_proc=cteos_autorizacao.validar_proc,
    )


__all__ = ["PERFIL_CTE_OS", "router"]
