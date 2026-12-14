"""NFS-e municipal ABRASF 2.04: substituição e consultas de leitura.

- `POST /v1/emissoes/{invoice_id}/substituicao`: `SubstituirNfse` (cancela a NFS-e e gera a substituta,
  `app/nfse/substituicao_municipal.py`);
- `GET /v1/nfse/municipal/prestadas|tomadas|faixa`: `ConsultarNfseServicoPrestado`,
  `ConsultarNfseServicoTomado` e `ConsultarNfsePorFaixa` (`app/nfse/consulta_municipal.py`). Só leem, e quem
  consulta é sempre o próprio tenant.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.emissoes import (
    _buscar_por_idempotencia,
    _documento_da_fatura,
    _emissao_out,
    obter_transporte_municipal,
)
from app.certificates.service import CertificadoAmbiguo
from app.core.config import Settings, get_settings
from app.core.idempotencia import travar
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import Invoice
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfse import consulta_municipal, substituicao_municipal
from app.nfse.abrasf204.driver import DriverAbrasf204, TransporteSoapAbrasf
from app.nfse.abrasf204.modelo import FiltroNfse, IdentificacaoPessoa
from app.nfse.drivers import CategoriaErro, ResultadoDriver
from app.nfse.errors import ErroSefin
from app.nfse.rastro_emissao import contar_emissao
from app.nfse.schemas import (
    ConsultaNfseOut,
    EmissaoOut,
    MensagemMunicipioOut,
    NotaMunicipalOut,
    SubstituicaoIn,
)
from app.nfse.servico import (
    ConfiguracaoFiscalAmbigua,
    ErroDeEmissao,
    RepresentacaoNaoAutorizada,
)
from app.nfse.substituicao_municipal import payload_da_substituicao

HTTP_404 = 404
HTTP_409 = 409
HTTP_422 = 422
HTTP_502 = 502

router = APIRouter(tags=["nfse-municipal"])

Ambiente = Annotated[
    AmbienteFiscal,
    Query(
        description="Ambiente da configuração fiscal; sem padrão: nada consulta a produção por omissão"
    ),
]
MunicipioIbge = Annotated[
    str | None,
    Query(pattern=r"^[0-9]{7}$", description="Obrigatório com mais de um município configurado"),
]
Pagina = Annotated[int, Query(ge=1, le=999999)]


@router.post(
    "/emissoes/{invoice_id}/substituicao",
    response_model=EmissaoOut,
    status_code=status.HTTP_201_CREATED,
    summary="Substitui a NFS-e municipal por outra (SubstituirNfse), idempotente por Idempotency-Key",
    responses={
        200: {"description": "A Idempotency-Key já havia criado a substituta"},
        404: {"description": "Emissão inexistente ou de outro tenant"},
        409: {
            "description": "NFS-e não substituível, chave reutilizada com outro corpo ou sem procuração"
        },
        422: {"description": "Configuração, certificado ou RPS inválido"},
        502: {"description": "O município recusou ou não confirmou a substituição"},
    },
)
async def substituir_nfse(
    invoice_id: uuid.UUID,
    dados: SubstituicaoIn,
    idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=128),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte: TransporteSoapAbrasf = Depends(obter_transporte_municipal),
) -> EmissaoOut:
    """A substituta é uma fatura nova; a substituída só vira `cancelled` quando o município confirma."""
    await travar(db, tenant.id, idempotency_key)
    existente = await _buscar_por_idempotencia(db, tenant.id, idempotency_key)
    if existente is not None:
        if existente.payload != payload_da_substituicao(invoice_id, dados):
            raise HTTPException(
                status_code=HTTP_409,
                detail=(
                    "esta `Idempotency-Key` já foi usada em outra substituição (outra fatura ou outro "
                    "corpo). Reenvio idêntico devolve a original; para um pedido novo, use outra chave."
                ),
            )
        corpo = _emissao_out(existente, await _documento_da_fatura(db, existente), ja_existia=True)
        return JSONResponse(  # type: ignore[return-value]
            status_code=200, content=corpo.model_dump(mode="json")
        )

    # Trava a fatura antes de olhar o estado: duas substituições simultâneas da mesma NFS-e passam por aqui
    # em fila, e a segunda vê o resultado da primeira em vez de mandar um segundo `SubstituirNfse`.
    original = await db.scalar(
        select(Invoice)
        .where(Invoice.tenant_id == tenant.id, Invoice.id == invoice_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if original is None:
        raise HTTPException(status_code=HTTP_404, detail="emissão não encontrada")
    try:
        nova = await substituicao_municipal.substituir(
            db,
            tenant,
            original,
            dados,
            chave=idempotency_key,
            settings=settings,
            transporte=transporte,
        )
        await db.commit()
    except substituicao_municipal.SubstituicaoInvalida as exc:
        await db.rollback()
        raise HTTPException(status_code=HTTP_409, detail=str(exc)) from exc
    except ConfiguracaoFiscalAmbigua as exc:
        await db.rollback()
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc
    except CertificadoAmbiguo as exc:
        await db.rollback()
        raise HTTPException(status_code=HTTP_409, detail=str(exc)) from exc
    except RepresentacaoNaoAutorizada as exc:
        await db.rollback()
        contar_emissao("local")
        raise HTTPException(
            status_code=HTTP_409,
            detail=f"representação bloqueada ({exc.situacao}): {exc}",
            headers={"X-Codigo-Erro": "REPRESENTACAO_BLOQUEADA"},
        ) from exc
    except ErroDeEmissao as exc:
        await db.rollback()
        contar_emissao("local")
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc
    except ErroSefin as exc:
        await db.commit()  # a substituta fica REJEITADA ou PROCESSANDO, com o evento
        contar_emissao("ambigua" if exc.pode_ter_sido_processada else exc.tipo.value)
        raise HTTPException(status_code=HTTP_502, detail=exc.as_dict()) from exc

    contar_emissao("autorizada")
    await db.refresh(nova)
    return _emissao_out(nova, await _documento_da_fatura(db, nova), ja_existia=False)


def _saida(resultado: ResultadoDriver) -> ConsultaNfseOut:
    """O que o município respondeu no leiaute (notas ou mensagens); o resto é erro nosso ou dele."""
    retorno = resultado.extras.get("retorno")
    if retorno is None or (not resultado.sucesso and not retorno.erros):
        status_http = HTTP_422 if resultado.erro_categoria is CategoriaErro.VALIDACAO else HTTP_502
        raise HTTPException(status_code=status_http, detail=resultado.mensagem)
    return ConsultaNfseOut(
        pagina=None if retorno.pagina is None else int(retorno.pagina),
        notas=[
            NotaMunicipalOut(
                numero=nota.numero,
                codigo_verificacao=nota.codigo_verificacao,
                data_emissao=nota.data_emissao,
                cancelada=nota.cancelada,
                prestador=nota.prestador,
                rps_numero=None if nota.rps is None else int(nota.rps[0]),
                rps_serie=None if nota.rps is None else nota.rps[1],
            )
            for nota in retorno.nfses
        ],
        mensagens=[
            MensagemMunicipioOut(codigo=m.codigo, mensagem=m.mensagem, correcao=m.correcao)
            for m in retorno.erros
        ],
    )


async def _consultar(
    db: AsyncSession,
    tenant: Tenant,
    *,
    ambiente: AmbienteFiscal,
    municipio_ibge: str | None,
    settings: Settings,
    transporte: TransporteSoapAbrasf,
    chamada: Callable[[DriverAbrasf204, IdentificacaoPessoa], Awaitable[ResultadoDriver]],
) -> ConsultaNfseOut:
    try:
        driver, prestador = await consulta_municipal.preparar(
            db,
            tenant,
            ambiente=ambiente,
            municipio_ibge=municipio_ibge,
            settings=settings,
            transporte=transporte,
        )
        resultado = await chamada(driver, prestador)
        await db.commit()  # o uso do certificado que abriu o mTLS
    except RepresentacaoNaoAutorizada as exc:
        await db.rollback()
        raise HTTPException(
            status_code=HTTP_409,
            detail=f"representação bloqueada ({exc.situacao}): {exc}",
            headers={"X-Codigo-Erro": "REPRESENTACAO_BLOQUEADA"},
        ) from exc
    except ErroDeEmissao as exc:
        await db.rollback()
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc
    except CertificadoAmbiguo as exc:
        await db.rollback()
        raise HTTPException(status_code=HTTP_409, detail=str(exc)) from exc
    return _saida(resultado)


def _periodo(inicio: date | None, fim: date | None, nome: str) -> tuple[date, date] | None:
    if (inicio is None) != (fim is None):
        raise HTTPException(
            status_code=HTTP_422, detail=f"informe `{nome}_de` e `{nome}_ate` juntos"
        )
    return None if inicio is None or fim is None else (inicio, fim)


def _filtro(
    numero_nfse: int | None,
    emissao_de: date | None,
    emissao_ate: date | None,
    competencia_de: date | None,
    competencia_ate: date | None,
) -> FiltroNfse:
    return FiltroNfse(
        numero_nfse=numero_nfse,
        emissao=_periodo(emissao_de, emissao_ate, "emissao"),
        competencia=_periodo(competencia_de, competencia_ate, "competencia"),
    )


@router.get(
    "/nfse/municipal/prestadas",
    response_model=ConsultaNfseOut,
    summary="NFS-e prestadas pelo tenant no município (ConsultarNfseServicoPrestado)",
    responses={502: {"description": "O município não respondeu no leiaute"}},
)
async def consultar_prestadas(
    ambiente: Ambiente,
    municipio_ibge: MunicipioIbge = None,
    numero_nfse: Annotated[int | None, Query(ge=1)] = None,
    emissao_de: date | None = None,
    emissao_ate: date | None = None,
    competencia_de: date | None = None,
    competencia_ate: date | None = None,
    tomador_documento: Annotated[str | None, Query(max_length=20)] = None,
    intermediario_documento: Annotated[str | None, Query(max_length=20)] = None,
    pagina: Pagina = 1,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte: TransporteSoapAbrasf = Depends(obter_transporte_municipal),
) -> ConsultaNfseOut:
    """Exatamente um filtro: `numero_nfse`, o par `emissao_de`/`emissao_ate` ou o par de competência."""
    filtro = _filtro(numero_nfse, emissao_de, emissao_ate, competencia_de, competencia_ate)
    try:
        tomador = consulta_municipal.pessoa(tomador_documento, papel="tomador")
        intermediario = consulta_municipal.pessoa(intermediario_documento, papel="intermediário")
    except ErroDeEmissao as exc:
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc
    return await _consultar(
        db,
        tenant,
        ambiente=ambiente,
        municipio_ibge=municipio_ibge,
        settings=settings,
        transporte=transporte,
        chamada=lambda driver, prestador: driver.consultar_nfse_prestada(
            prestador, filtro, pagina=pagina, tomador=tomador, intermediario=intermediario
        ),
    )


@router.get(
    "/nfse/municipal/tomadas",
    response_model=ConsultaNfseOut,
    summary="NFS-e em que o tenant é tomador ou intermediário (ConsultarNfseServicoTomado)",
    responses={502: {"description": "O município não respondeu no leiaute"}},
)
async def consultar_tomadas(
    ambiente: Ambiente,
    municipio_ibge: MunicipioIbge = None,
    numero_nfse: Annotated[int | None, Query(ge=1)] = None,
    emissao_de: date | None = None,
    emissao_ate: date | None = None,
    competencia_de: date | None = None,
    competencia_ate: date | None = None,
    prestador_documento: Annotated[str | None, Query(max_length=20)] = None,
    pagina: Pagina = 1,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte: TransporteSoapAbrasf = Depends(obter_transporte_municipal),
) -> ConsultaNfseOut:
    """O consulente é o próprio tenant e cada nota devolvida tem de tê-lo como tomador ou intermediário.

    Só o prestador pode restringir o resultado: não há `tomador`/`intermediario` livres, porque o tomador
    desta consulta é, por construção, quem consulta.
    """
    filtro = _filtro(numero_nfse, emissao_de, emissao_ate, competencia_de, competencia_ate)
    try:
        origem = consulta_municipal.pessoa(prestador_documento, papel="prestador")
    except ErroDeEmissao as exc:
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc
    return await _consultar(
        db,
        tenant,
        ambiente=ambiente,
        municipio_ibge=municipio_ibge,
        settings=settings,
        transporte=transporte,
        chamada=lambda driver, consulente: driver.consultar_nfse_tomada(
            consulente, filtro, pagina=pagina, prestador=origem
        ),
    )


@router.get(
    "/nfse/municipal/faixa",
    response_model=ConsultaNfseOut,
    summary="NFS-e do tenant entre dois números (ConsultarNfsePorFaixa)",
    responses={502: {"description": "O município não respondeu no leiaute"}},
)
async def consultar_faixa(
    ambiente: Ambiente,
    numero_inicial: Annotated[int, Query(ge=1)],
    numero_final: Annotated[int, Query(ge=1)],
    municipio_ibge: MunicipioIbge = None,
    pagina: Pagina = 1,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte: TransporteSoapAbrasf = Depends(obter_transporte_municipal),
) -> ConsultaNfseOut:
    return await _consultar(
        db,
        tenant,
        ambiente=ambiente,
        municipio_ibge=municipio_ibge,
        settings=settings,
        transporte=transporte,
        chamada=lambda driver, prestador: driver.consultar_nfse_faixa(
            prestador, numero_inicial, numero_final, pagina=pagina
        ),
    )
