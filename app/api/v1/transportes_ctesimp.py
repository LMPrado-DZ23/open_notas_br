"""CT-e Simplificado (modelo 57, `tpCTe` 5 e 6): geração assinada e emissão, no mesmo desenho das rotas do CT-e.

- `POST /v1/transportes/cte-simplificado` **gera e assina**, não transmite. Reserva o número pela numeração
  transacional do **modelo 57** (tenant + série + modelo): o simplificado é CT-e e divide a série com ele (NT CT-e
  2024.002 v1.05 §2.1.3; duplicidade por UF, CNPJ, modelo, série e número, G093/G094).
- `POST /v1/transportes/cte-simplificado/emitir` passa pelo fluxo comum de transmissão de transporte
  (`transportes_transmissao._fluxo`): escopo, trava por chave e reserva antes da rede (idempotência sem trava
  durante a chamada), produção recusada antes de certificado e rede, certificado do emitente, geração validada no
  XSD, endpoint `CTeRecepcaoSimp` da tabela oficial, circuito por UF, protocolo da mesma chave e `tpAmb`, e
  `cteSimpProc` validado no `procCTeSimp_v4.00.xsd`. Contingência: off-line (`tipo_emissao` 2, NT CT-e 2026.004
  v1.02 §6, regularizada por `/v1/contingencia`) e SVC (7 SVC-RS e 8 SVC-SP), esta só para o `tpCTe` 5 (G009, 940).
  EPEC não existe mais (NT 2026.004 §6).

**Depois da emissão** o documento é um CT-e modelo 57 gravado como `cte`: consulta (`GET /v1/transportes/consulta?
documento=cte`), cancelamento, carta de correção, comprovante e insucesso de entrega pelas rotas
`/v1/transportes/cte/{chave}/...`, transmissão da contingência e DACTE (`formato=dacte`) são os do CT-e.

O tenant vem da API key. Não há `tenant_id` no corpo.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import Field, model_validator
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
from app.api.v1.transportes_idempotencia import ChaveObrigatoria, Idempotencia
from app.api.v1.transportes_transmissao import (
    DocumentoEmitidoOut,
    Montagem,
    _ambiente,
    _fluxo,
    _Perfil,
    com_contingencia,
    exigir_contingencia_so_no_offline,
)
from app.core.ambiente import tp_amb
from app.core.config import Settings, get_settings
from app.core.cota_emissao import EmissaoCota
from app.core.identificadores import ChaveDeAcesso
from app.cte import autorizacao as cte_autorizacao
from app.cte import ibscbs_pedido
from app.ctesimp import MODELO, REGRA_XSD, ErroCTeSimp
from app.ctesimp.gerador import gerar_assinado
from app.ctesimp.schemas import CTeSimplificadoIn
from app.ctesimp.transmissao import enviar
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz
from app.nfe import numeracao
from app.nfe.pedido import ContingenciaIn
from app.nfe.transporte import TransporteSOAP
from app.tributario.aviso_total_dfe import CABECALHO_OPENAPI, cabecalho_do_xml

logger = logging.getLogger(__name__)

HTTP_422 = 422
router = APIRouter(prefix="/transportes", tags=["transporte"])

#: Mesmo tipo e modelo do CT-e (a chave é do 57 e a trava, a repetição e a consulta são as dele); só o serviço de
#: recepção e o gerador mudam.
PERFIL_CTE_SIMPLIFICADO = _Perfil(
    tipo=TipoDocumento.CTE.value,
    modelo=MODELO,
    servico=ServicoSefaz.CTE_RECEPCAO_SIMP,
    rotulo="CT-e Simplificado",
    erros_de_leiaute=(ErroCTeSimp,),
    regra_leiaute=REGRA_XSD,
    erros_de_geracao=(ValueError,),
)


class CTeSimplificadoTransmissaoIn(CTeSimplificadoIn):
    numero: int = Field(ge=1, le=999_999_999)
    chave: ChaveDeAcesso
    ambiente: str = Field(
        default="homologacao",
        pattern="^(homologacao|producao)$",
        description="produção exige o modelo `cte` habilitado e o escopo `producao` na chave (A6)",
    )
    tipo_emissao: Literal["1", "2", "7", "8"] = Field(
        default="1",
        description=(
            "tpEmis: 1 normal; 2 contingência off-line (NT CT-e 2026.004 v1.02 §6): emite sem transmitir, com "
            "contingencia (dhCont/xJust) e sign no QR Code, e transmite por POST /v1/contingencia/{chave}/transmitir; "
            "7 SVC-RS e 8 SVC-SP (MOC CT-e 4.00 §11.3.3): a SVC da UF, em operação (113), autoriza, só o tpCTe 5 "
            "(NT 2024.002 G009, 940). A substituição (tpCTe 6) é só normal (G048, 503). A chave tem de trazer o "
            "mesmo tpEmis"
        ),
    )
    contingencia: ContingenciaIn | None = Field(
        default=None,
        description="dhCont/xJust: obrigatório com tipo_emissao 2 e só nele (NT CT-e 2026.004 §6, G008/G009)",
    )

    @model_validator(mode="after")
    def _contingencia_so_no_offline(self) -> CTeSimplificadoTransmissaoIn:
        exigir_contingencia_so_no_offline(self.tipo_emissao, self.contingencia)
        return self


def _conferir_ibscbs(pedido: CTeSimplificadoIn, ambiente: AmbienteFiscal) -> None:
    """CST, `cClassTrib` e alíquotas de cada entrega pelas tabelas oficiais (`app.cte.ibscbs_pedido`)."""
    ibscbs_pedido.conferir(
        [(n, entrega.ibscbs) for n, entrega in enumerate(pedido.entregas, start=1)],
        emitente=pedido.emitente,
        data_emissao=pedido.data_emissao,
        ambiente=ambiente,
    )


@router.post(
    "/cte-simplificado",
    summary="Gera e assina um CT-e Simplificado (modelo 57, tpCTe 5 ou 6; não transmite)",
    response_class=Response,
    responses={
        200: {
            "content": {MEDIA_XML: {}},
            "headers": CABECALHO_OPENAPI,
            "description": "XML do CTeSimp assinado e validado",
        },
        HTTP_422: {
            "description": (
                "Dados inválidos (regra da NT CT-e 2024.002 com o código de rejeição), certificado ausente ou "
                "CT-e Simplificado fora do leiaute (`REGRA_LEIAUTE`: XSD do documento ou do modal)"
            )
        },
    },
)
async def gerar_cte_simplificado(
    payload: CTeSimplificadoIn,
    tenant: Annotated[Tenant, Depends(tenant_atual)],
    sessao: Annotated[AsyncSession, Depends(get_session)],
    conf: Annotated[Settings, Depends(get_settings)],
    idempotency_key: ChaveObrigatoria,
) -> Response:
    idem = await idempotencia.abrir(
        sessao,
        tenant,
        idempotency_key,
        tipo=TipoDocumento.CTE,
        rota="POST /v1/transportes/cte-simplificado",
        corpo=payload,
    )
    if idem.existente is not None:
        return Response(
            content=(idem.existente.xml_assinado or "").encode("utf-8"),
            media_type=MEDIA_XML,
            headers=cabecalho_do_xml(idem.existente.xml_assinado),
        )
    # Geração local, sem transmissão: o documento sai e fica em homologação (`tpAmb=2`).
    ambiente = AmbienteFiscal.HOMOLOGACAO
    _conferir_ibscbs(payload, ambiente)
    certificado = await _certificado_do_tenant(sessao, tenant, conf)
    # Antes de reservar número: assinar com A1 de outro CNPJ queimaria a sequência.
    exigir_certificado_do_emitente(certificado, payload.emitente.cnpj)
    payload = await _identidade_documento(
        payload, tenant=tenant, sessao=sessao, modelo=numeracao.MODELO_CTE
    )
    try:
        dados = await com_dados_do_tenant(
            payload.para_dominio(ambiente=tp_amb(ambiente)), sessao=sessao, tenant=tenant
        )
        xml = gerar_assinado(dados, certificado)
    except ErroCTeSimp as exc:
        # XSD do documento ou do modal recusou: `REGRA_LEIAUTE`, e o número reservado volta com o rollback.
        raise recusa_de_leiaute(exc, regra=REGRA_XSD) from exc
    except ValueError as exc:
        # Regra local recusou: é erro do pedido, e o número reservado volta com o rollback.
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc

    documento = FiscalDocument(
        tenant_id=tenant.id,
        tipo_documento=TipoDocumento.CTE,
        ambiente=ambiente,
        chave=payload.chave,
        numero=str(payload.numero),
        serie=str(payload.serie),
        xml_assinado=xml.decode("utf-8"),
        emitido_em=datetime.now(UTC),
    )
    sessao.add(documento)
    idem.vincular(documento)
    await sessao.commit()
    logger.info(
        "CT-e Simplificado gerado e assinado",
        extra={"tenant_id": str(tenant.id), "chave": payload.chave},
    )
    return Response(content=xml, media_type=MEDIA_XML, headers=cabecalho_do_xml(xml.decode()))


@router.post(
    "/cte-simplificado/emitir",
    response_model=DocumentoEmitidoOut,
    summary=(
        "Emite CT-e Simplificado: gera, assina, valida, transmite (CTeRecepcaoSimpV4) e persiste o protocolo"
    ),
)
async def emitir_cte_simplificado(
    pedido: CTeSimplificadoTransmissaoIn,
    idempotency_key: ChaveObrigatoria,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    transporte: TransporteSOAP = Depends(obter_transporte),
    cota: EmissaoCota = Depends(obter_cota),
) -> DocumentoEmitidoOut:
    idem = await idempotencia.abrir(
        db,
        tenant,
        idempotency_key,
        tipo=TipoDocumento.CTE,
        rota="POST /v1/transportes/cte-simplificado/emitir",
        corpo=pedido,
    )
    return await transmitir_cte_simplificado(
        pedido, db=db, tenant=tenant, transporte=transporte, cota=cota, idem=idem
    )


def montagem_ctesimp(pedido: CTeSimplificadoTransmissaoIn, ambiente: AmbienteFiscal) -> Montagem:
    return Montagem(
        perfil=PERFIL_CTE_SIMPLIFICADO,
        uf=pedido.emitente.uf,
        tp_emis=pedido.tipo_emissao,
        assinar=gerar_assinado,
        conferir=lambda: _conferir_ibscbs(pedido, ambiente),
        para_dominio=com_contingencia(
            pedido.para_dominio(ambiente=tp_amb(ambiente)), pedido.tipo_emissao, pedido.contingencia
        ),
    )


async def transmitir_cte_simplificado(
    pedido: CTeSimplificadoTransmissaoIn,
    *,
    db: AsyncSession,
    tenant: Tenant,
    transporte: TransporteSOAP,
    cota: EmissaoCota,
    idem: Idempotencia | None = None,
    simulado: bool = False,
    antes_de_enviar: Callable[[], Awaitable[None]] | None = None,
) -> DocumentoEmitidoOut:
    """Transmite o CT-e Simplificado com número e chave já decididos: o que a rota v1 e o v2 têm em comum."""
    ambiente = _ambiente(pedido.ambiente)
    return await _fluxo(
        db=db,
        tenant=tenant,
        transporte=transporte,
        **montagem_ctesimp(pedido, ambiente),
        chave=pedido.chave,
        cnpj_emitente=pedido.emitente.cnpj,
        numero=pedido.numero,
        serie=pedido.serie,
        ambiente=ambiente,
        transmitir=lambda assinado, url: enviar(transporte, url=url, ctesimp_assinado=assinado),
        interpretar=cte_autorizacao.interpretar_retorno,
        montar_proc=lambda resultado, assinado: resultado.procnfe(assinado),
        validar_proc=cte_autorizacao.validar_proc,
        cota=cota,
        idem=idem,
        simulado=simulado,
        antes_de_enviar=antes_de_enviar,
    )


__all__ = ["PERFIL_CTE_SIMPLIFICADO", "router"]
