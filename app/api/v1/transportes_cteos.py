"""CT-e OS (modelo 67): geração assinada e emissão, no mesmo desenho das rotas do CT-e 57.

- `POST /v1/transportes/cte-os` **gera e assina**, não transmite. Reserva o número pela numeração transacional
  do projeto (tenant + série + modelo 67) quando número e chave são omitidos, como `POST /cte`.
- `POST /v1/transportes/cte-os/emitir` passa pelo fluxo comum de transmissão de transporte
  (`transportes_transmissao._fluxo`): escopo, trava por chave (idempotência), certificado do emitente,
  geração validada no XSD, endpoint da tabela oficial, circuito por UF, protocolo e `cteOSProc` validado.

**Endpoint.** A URL do `CTeRecepcaoOSV4` vem da tabela `webservices_sefaz` com `modelo='67'`. Hoje a tabela não
pode ter essa linha: o CHECK `ck_webservices_sefaz_modelo` só aceita 55, 65, 57 e 58, e ampliá-lo é migration.
Sem linha, a emissão recusa com `TRANSMISSAO_NAO_DISPONIVEL` (501) antes de qualquer chamada externa — o mesmo
erro estável de quando falta endpoint para o CT-e 57.

O tenant vem da API key. Não há `tenant_id` no corpo.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session, tenant_atual
from app.api.v1.nfe_emissao import obter_transporte
from app.api.v1.transportes import MEDIA_XML, _certificado_do_tenant, _identidade_documento
from app.api.v1.transportes_transmissao import DocumentoEmitidoOut, _ambiente, _fluxo, _Perfil
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.cteos import MODELO, ErroCTeOS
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

#: Homologação (`tpAmb=2`): a geração local não transmite, então não emite em produção.
TP_AMB_HOMOLOGACAO = "2"

PERFIL_CTE_OS = _Perfil(
    tipo=TipoDocumento.CTE_OS.value,
    modelo=str(MODELO),
    servico=ServicoSefaz.CTE_RECEPCAO_OS,
    rotulo="CT-e OS",
    erros_de_geracao=(ErroCTeOS, ValueError),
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
            "description": "Dados inválidos, certificado ausente ou XML recusado pelo schema"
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
    # Antes de reservar número: assinar com A1 de outro CNPJ queimaria a sequência e gravaria um documento
    # que o autorizador recusa. É a mesma guarda que `_fluxo` aplica na emissão.
    cnpj_certificado = re.sub(r"\D", "", getattr(certificado, "cnpj", None) or "")
    if cnpj_certificado != payload.emitente.cnpj:
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                "o certificado ativo não pertence ao CNPJ do emitente: "
                f"certificado {cnpj_certificado or 'sem CNPJ'}, emitente {payload.emitente.cnpj}"
            ),
            proxima_acao="envie o certificado do CNPJ emitente em POST /v1/me/certificados",
        )
    payload = await _identidade_documento(payload, tenant=tenant, sessao=sessao, modelo=MODELO)
    try:
        xml = gerar_assinado(payload.para_dominio(ambiente=TP_AMB_HOMOLOGACAO), certificado)
    except (ErroCTeOS, ValueError) as exc:
        # Regra local ou schema recusou: é erro do pedido, e o número reservado volta com o rollback.
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc

    sessao.add(
        FiscalDocument(
            tenant_id=tenant.id,
            tipo_documento=TipoDocumento.CTE_OS,
            ambiente=AmbienteFiscal.HOMOLOGACAO,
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
    tp_amb = "1" if ambiente == AmbienteFiscal.PRODUCAO else TP_AMB_HOMOLOGACAO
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
        para_dominio=pedido.para_dominio(ambiente=tp_amb),
        transmitir=lambda assinado, url: enviar(transporte, url=url, cteos_assinado=assinado),
        interpretar=cteos_autorizacao.interpretar_retorno,
        montar_proc=lambda resultado, assinado: resultado.proc(assinado),
        validar_proc=cteos_autorizacao.validar_proc,
    )


__all__ = ["PERFIL_CTE_OS", "router"]
