"""`POST /v1/emissoes/{invoice_id}/substituicao`: substituição de NFS-e.

Mesma rota e mesmo contrato (`SubstituicaoIn` -> `EmissaoOut`, `Idempotency-Key` obrigatória, 201 nova, 200
repetida) para a NFS-e nacional (`app/nfse/substituicao.py`, DPS com `subst`) e a municipal ABRASF 2.04
(`SubstituirNfse`, `app/api/v1/nfse_municipal.py::substituir_municipal`). Quem decide o caminho é o documento da
fatura substituída. `codigo_cancelamento` aceita a união dos dois domínios no schema, e cada caminho confere o seu:
"01" a "05" e "99" no nacional, "1" a "5" no municipal, sem conversão de um para o outro.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.v1.emissoes import (
    _buscar_por_idempotencia,
    _documento_da_fatura,
    _emissao_out,
    conferir_chave_do_cliente,
    obter_transporte_municipal,
)
from app.api.v1.nfse_municipal import substituir_municipal
from app.certificates.service import CertificadoAmbiguo
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.idempotencia import travar
from app.core.idempotencia_corpo import sem_nulos
from app.core.metrics import registro
from app.db.models.invoice import Invoice
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfse import substituicao
from app.nfse.abrasf204.driver import TransporteSoapAbrasf
from app.nfse.adapter import SefinMockAdapter
from app.nfse.emissao_municipal import eh_municipal
from app.nfse.errors import ErroSefin
from app.nfse.injecao import UF_NACIONAL, emitir_com_circuito
from app.nfse.resiliencia import registro_padrao
from app.nfse.schemas import EmissaoOut, SubstituicaoIn
from app.nfse.servico import (
    CertificadoAusente,
    ErroDeEmissao,
    IndicadorOperacaoRecusado,
    RepresentacaoNaoAutorizada,
    RotaNaoPermitida,
)

HTTP_404 = 404
HTTP_409 = 409
HTTP_422 = 422
HTTP_502 = 502

router = APIRouter(tags=["emissao"])


async def _conferir_chave(
    request: Request,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> None:
    """Dependência da rota, e não do corpo dela: o `/v2` chama `substituir_nfse` com a chave dele."""
    await conferir_chave_do_cliente(db, tenant, request.headers.get("Idempotency-Key", ""))


@router.post(
    "/emissoes/{invoice_id}/substituicao",
    dependencies=[Depends(_conferir_chave)],
    response_model=EmissaoOut,
    status_code=status.HTTP_201_CREATED,
    summary=(
        "Substitui a NFS-e por outra (DPS com `subst` no nacional, SubstituirNfse no municipal), idempotente por "
        "Idempotency-Key"
    ),
    responses={
        200: {"description": "A Idempotency-Key já havia criado a substituta"},
        403: {
            "description": (
                "AMBIENTE_PRODUCAO_NAO_HABILITADO ou ESCOPO_INSUFICIENTE; recusado antes de qualquer envio"
            )
        },
        404: {"description": "Emissão inexistente ou de outro tenant"},
        409: {
            "description": (
                "NFS-e não substituível (cancelada, já substituída, com substituta sem desfecho, fora do prazo, "
                "com confirmação registrada), chave reutilizada com outro corpo ou sem procuração"
            )
        },
        422: {
            "description": (
                "Configuração, certificado, DPS ou RPS inválido, `codigo_cancelamento` fora do domínio do caminho "
                "(nacional ou municipal) ou campo que a regra do Anexo I não deixa mudar (E0059 a E0064)"
            )
        },
        502: {"description": "A SEFIN ou o município recusou ou não confirmou a substituição"},
    },
)
async def substituir_nfse(
    invoice_id: uuid.UUID,
    dados: SubstituicaoIn,
    idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=8, max_length=128),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte_municipal: TransporteSoapAbrasf = Depends(obter_transporte_municipal),
) -> EmissaoOut:
    """A substituta é uma fatura nova; a substituída só vira `cancelled` quando o autorizador confirma a troca."""
    await travar(db, tenant.id, idempotency_key)
    existente = await _buscar_por_idempotencia(db, tenant.id, idempotency_key)
    if existente is not None:
        pedido = substituicao.payload_da_substituicao(invoice_id, dados)
        if sem_nulos(existente.payload) != sem_nulos(pedido):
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

    # Trava a substituída antes de olhar o estado: duas substituições simultâneas da mesma NFS-e passam por aqui em
    # fila, e a segunda vê a substituta da primeira (gravada antes da rede) em vez de mandar uma segunda DPS.
    original = await db.scalar(
        select(Invoice)
        .where(Invoice.tenant_id == tenant.id, Invoice.id == invoice_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if original is None:
        raise HTTPException(status_code=HTTP_404, detail="emissão não encontrada")
    documento = await _documento_da_fatura(db, original)
    if documento is not None and eh_municipal(documento):
        return await substituir_municipal(
            db,
            tenant,
            original,
            documento,
            dados,
            chave=idempotency_key,
            settings=settings,
            transporte=transporte_municipal,
        )
    adaptador = SefinMockAdapter(original.ambiente) if settings.nfse_adapter == "mock" else None
    try:
        nova = await emitir_com_circuito(
            registro_padrao,
            uf=UF_NACIONAL,
            ambiente=original.ambiente,
            acao=lambda: substituicao.substituir(
                db,
                tenant,
                original,
                dados,
                chave=idempotency_key,
                settings=settings,
                adapter=adaptador,
            ),
        )
        await db.commit()
    except (substituicao.SubstituicaoInvalida, CertificadoAmbiguo) as exc:
        await db.rollback()
        raise HTTPException(status_code=HTTP_409, detail=str(exc)) from exc
    except RepresentacaoNaoAutorizada as exc:
        await db.rollback()
        raise HTTPException(
            status_code=HTTP_409,
            detail=f"representação bloqueada ({exc.situacao}): {exc}",
            headers={"X-Codigo-Erro": "REPRESENTACAO_BLOQUEADA"},
        ) from exc
    except IndicadorOperacaoRecusado as exc:
        await db.rollback()
        raise ErroDeCliente(
            CodigoErro.NFSE_CINDOP_INVALIDO,
            detalhe=str(exc),
            situacao=exc.situacao,
            c_ind_op=exc.c_ind_op,
            data_referencia=exc.data.isoformat(),
        ) from exc
    except RotaNaoPermitida as exc:
        await db.rollback()
        detalhe = str(exc) if not exc.pendencia else f"{exc}. Pendência: {exc.pendencia}"
        raise HTTPException(status_code=HTTP_422, detail=detalhe) from exc
    except CertificadoAusente as exc:
        await db.rollback()
        registro.registrar_emissao(autorizador=UF_NACIONAL, resultado="local")
        raise ErroDeCliente(CodigoErro.CERTIFICADO_AUSENTE, detalhe=str(exc)) from exc
    except ErroDeEmissao as exc:
        await db.rollback()
        registro.registrar_emissao(autorizador=UF_NACIONAL, resultado="local")
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc
    except ErroSefin as exc:
        await db.commit()  # a substituta fica REJEITADA ou PROCESSANDO, com o evento
        registro.registrar_emissao(
            autorizador=UF_NACIONAL,
            resultado="ambigua" if exc.pode_ter_sido_processada else exc.tipo.value,
        )
        raise HTTPException(status_code=HTTP_502, detail=exc.as_dict()) from exc

    registro.registrar_emissao(autorizador=UF_NACIONAL, resultado="autorizada")
    await db.refresh(nova)
    return _emissao_out(nova, await _documento_da_fatura(db, nova), ja_existia=False)
