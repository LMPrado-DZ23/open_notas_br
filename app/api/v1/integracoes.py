"""Rotas de integração por parceiro.

Uma rota por parceiro, com o mesmo comportamento de emissão. O parceiro envia o
payload dele; o conector traduz; o serviço fiscal emite com a idempotência
derivada do `evento_id`.

Ambiente: sem `ambiente` no evento é homologação, sem efeito fiscal. `producao` só por extenso, e passa pela mesma
trava de `/v1/emissoes` (modelo habilitado pela operação e escopo `producao` na chave). O mesmo `evento_id` não muda
de ambiente.

Respostas:

- ``201`` nota autorizada (primeira vez do evento).
- ``200`` evento já processado — devolve a nota existente. Webhook repetido do
  parceiro é normal, não é erro, e não pode virar segunda nota.
- ``422`` payload inválido ou recusa certa: nenhuma nota existe. Com ``invoice_id`` quando a fatura ficou gravada.
- ``504`` desfecho desconhecido: o pedido saiu e a nota pode existir (``AUTORIZADOR_TIMEOUT``, ``invoice_id``,
  ``pode_ter_sido_processada``). O mesmo ``evento_id`` concilia e nunca emite outra.

A resposta de sucesso diz o ``ambiente`` em que a nota saiu, que num evento antigo pode não ser o do pedido.

Com a nota do evento em dúvida, **toda** falha sai marcada (`_falha_com_nota`): ``invoice_id``,
``pode_ter_sido_processada`` e a ação de repetir o mesmo evento; o que seria ``422`` ou ``500`` vira ``504``. Com a nota
já gravada, o que seria ``422`` ou ``500`` vira ``409``, marcado; o resto sai como sempre. Código e motivo são os da falha.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.certificates.service import ErroDeCertificadoDeTenant
from app.core import idempotencia_corpo
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.erro_seguro import descrever_erro
from app.core.idempotencia import travar
from app.core.marca_simulada import SobreDocumento
from app.core.transmissao import (
    MODELO_NFSE_MUNICIPAL,
    MODELO_NFSE_NACIONAL,
    exigir_producao_habilitada,
)
from app.db.models.enums import FATURA_ENCERRADA, AmbienteFiscal, StatusFatura, TipoDocumento
from app.db.models.invoice import Invoice
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.integrations.base import ErroDeIntegracao, PedidoEmissao, chave_do_evento
from app.integrations.brizu.conector import ConectorBrizu
from app.integrations.dz23.conector import ConectorDz23
from app.nfse import servico as emissao_service
from app.nfse import tentativa
from app.nfse.adapter import SefinAdapter
from app.nfse.competencia import CAMPO, conferir_ou_completar, mes
from app.nfse.emissao_municipal import ROTA_ABRASF
from app.nfse.errors import ErroSefin
from app.nfse.factory import montar_adapter

HTTP_200 = 200
HTTP_201 = 201
HTTP_409 = 409
HTTP_422 = 422
HTTP_500 = 500
HTTP_504 = 504

logger = logging.getLogger(__name__)

NAO_EMITA_OUTRA = "repita o mesmo `evento_id`; não emita outra"

# O catálogo manda usar chave nova; com a nota já gravada isso pediria uma segunda nota da mesma venda.
CONFLITO_COM_NOTA = "a nota deste evento já existe: repita o conteúdo do primeiro envio; `evento_id` novo só se for outra venda"

RESPOSTAS: dict[int | str, dict[str, Any]] = {
    200: {"description": "Evento já processado (idempotente)"},
    403: {
        "description": (
            "Com `ambiente=producao`: `AMBIENTE_PRODUCAO_NAO_HABILITADO` ou `ESCOPO_INSUFICIENTE` (chave sem "
            "`producao`); recusado antes de qualquer envio"
        )
    },
    409: {
        "description": (
            "`IDEMPOTENCIA_CONFLITO` (o `evento_id` já foi usado com outro conteúdo ou por outro tipo de documento), "
            "`IDEMPOTENCIA_EM_ANDAMENTO` (o envio deste evento ainda espera resposta; nada é reenviado) ou outra falha "
            "num evento cuja nota já existe. Com a nota gravada ou em dúvida: `invoice_id` e `pode_ter_sido_processada`"
        )
    },
    422: {
        "description": "Payload inválido ou recusa certa: nenhuma nota existe. Com `invoice_id` quando a fatura existe"
    },
    504: {
        "description": (
            "Desfecho desconhecido (`AUTORIZADOR_TIMEOUT`, ou o código da falha que impediu a consulta), com "
            "`invoice_id` e `pode_ter_sido_processada`; reenvie o mesmo `evento_id` ou reconcilie, nunca emita outra nota"
        )
    },
}

router = APIRouter(tags=["integracoes"])

CONECTORES: dict[str, Any] = {
    "dz23": ConectorDz23(),
    "brizu": ConectorBrizu(),
}


class EventoParceiroOut(SobreDocumento):
    """Resultado da integração."""

    parceiro: str
    evento_id: str
    idempotency_key: str
    status: str
    ja_existia: bool
    invoice_id: str
    chave: str | None = None
    ambiente: str = Field(
        description="em que a nota saiu: `homologacao` (sem efeito fiscal) ou `producao`"
    )


def _recusa(motivo: str, mensagem: str, invoice_id: str | None) -> HTTPException:
    """422 de recusa certa: nada ficou em dúvida. `invoice_id` só quando a fatura ficou gravada."""
    detalhe = {"motivo": motivo, "mensagem": mensagem}
    if invoice_id is not None:
        detalhe["invoice_id"] = invoice_id
    return HTTPException(status_code=HTTP_422, detail=detalhe)


def _desconhecido(motivo: str, invoice_id: str) -> ErroDeCliente:
    return ErroDeCliente(
        CodigoErro.AUTORIZADOR_TIMEOUT,
        detalhe=motivo,
        motivo="ambiguo",
        mensagem=motivo,
        invoice_id=invoice_id,
        pode_ter_sido_processada=True,
        proxima_acao=(
            "não emita outra nota: reenvie o mesmo `evento_id` (consulta e, só vencida a reserva de 10 minutos, repete "
            f"o mesmo documento) ou chame POST /v1/emissoes/{invoice_id}/reconciliar"
        ),
    )


async def _conciliar(
    db: AsyncSession, tenant: Tenant, invoice: Invoice, settings: Settings
) -> Invoice:
    """O reenvio dentro da reserva: só pergunta pela nota da tentativa anterior, sem transmitir nada."""
    try:
        invoice = await emissao_service.reconciliar_emissao(
            db,
            tenant=tenant,
            invoice_id=invoice.id,
            adapter=_montar_adapter(settings, invoice.ambiente),
            settings=settings,
        )
    except emissao_service.ReconciliacaoInvalida:
        # Outra requisição concluiu enquanto esta perguntava: vale o que está gravado.
        await db.refresh(invoice)
    except Exception as exc:
        # A consulta não saiu (certificado, rota municipal...) e a tentativa está na reserva: a resposta é a de quem
        # repete enquanto o envio espera.
        await db.rollback()
        logger.warning("atalho_conciliacao_falhou", extra={"erro": descrever_erro(exc, limite=200)})
        raise tentativa.em_andamento(
            "o envio deste evento ainda não tem desfecho e não foi possível consultá-lo agora; nada foi reenviado"
        ) from exc
    await db.commit()
    return invoice


def _montar_adapter(settings: Settings, ambiente: AmbienteFiscal) -> SefinAdapter | None:
    """Dublê quando configurado, `None` para o serviço montar o cliente real.

    Ver `app/nfse/factory.py`: montar o cliente aqui com `Settings` mandava a emissão
    para a SEFIN de **homologação** e sem certificado de cliente.
    """
    return montar_adapter(settings, ambiente)


async def _processar(
    parceiro: str,
    payload: dict[str, Any],
    tenant: Tenant,
    db: AsyncSession,
    settings: Settings,
    nota_possivel: dict[str, str],
) -> tuple[EventoParceiroOut, int]:
    """`nota_possivel` recebe a fatura que já pode ter nota, para o caso de o banco falhar depois."""
    conector = CONECTORES[parceiro]
    try:
        pedido: PedidoEmissao = conector.interpretar(payload)
    except ErroDeIntegracao as exc:
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc
    # O corpo do parceiro entra no `payload` da fatura: as chaves em que o contrato v2 guarda o conteúdo fiscal do pedido
    # (DPS nacional e RPS municipal) não podem vir dele, ou a emissão o leria como pedido do v2.
    reservadas = sorted(emissao_service.CHAVES_DO_CONTRATO_V2 & pedido.origem_payload.keys())
    if reservadas:
        raise HTTPException(
            status_code=HTTP_422,
            detail=f"campo reservado do contrato v2 no evento do parceiro: {', '.join(reservadas)}",
        )
    if len(pedido.idempotency_key) > Invoice.idempotency_key.type.length:
        raise HTTPException(status_code=HTTP_422, detail="campo evento_id longo demais")
    try:
        # O corpo vai inteiro para uma coluna JSON, que não aceita `NaN` nem infinito, em campo nenhum.
        json.dumps(pedido.origem_payload, allow_nan=False)
    except ValueError as exc:
        raise HTTPException(
            status_code=HTTP_422, detail="número inválido no corpo do evento"
        ) from exc

    # Trava por (tenant, chave) antes de consultar: sem isto, dois clientes simultâneos com o mesmo
    # `evento_id` passavam os dois pela consulta e o segundo morria na constraint única (erro para o
    # parceiro onde a resposta correta é "este documento já existe").
    await travar(db, tenant.id, pedido.idempotency_key)

    existente = await db.execute(
        select(Invoice).where(
            Invoice.tenant_id == tenant.id,
            Invoice.idempotency_key == pedido.idempotency_key,
        )
    )
    anterior = existente.scalars().first()
    # Só no evento novo: com fatura, o conteúdo diferente já é conflito, como sempre.
    if anterior is None:
        for campo, texto, coluna in (
            ("cliente.nome", pedido.tomador_nome, Invoice.tomador_nome),
            ("cliente.documento", pedido.tomador_documento, Invoice.tomador_documento),
            ("cliente.email", pedido.tomador_email, Invoice.tomador_email),
            ("de referência do pedido", pedido.referencia_externa, Invoice.referencia_externa),
        ):
            maximo = coluna.type.length
            if texto is not None and not (isinstance(texto, str) and len(texto) <= maximo):
                raise HTTPException(
                    status_code=HTTP_422,
                    detail=f"campo {campo} deve ser texto de até {maximo} caracteres",
                )
    if anterior is not None and anterior.status in _PODE_HAVER_NOTA:
        nota_possivel.update(invoice_id=str(anterior.id), status=anterior.status)
    if anterior is not None:
        # O mesmo `evento_id` com outro conteúdo (ou uma chave de outro tipo de documento) não é reenvio: é outro
        # pedido, e devolver a nota antiga o deixaria sem nota.
        # Antes de o atalho ler `ambiente`, o evento que pedia produção saía em homologação: o reenvio dele devolve
        # a nota que já existe, em vez de conflito.
        anterior_ao_ambiente = (
            anterior.ambiente == AmbienteFiscal.HOMOLOGACAO
            and (anterior.payload or {}).get("ambiente") == AmbienteFiscal.PRODUCAO
        )
        campos: dict[str, Any] = {
            "ambiente": anterior.ambiente if anterior_ao_ambiente else pedido.ambiente,
            "valor_servico": pedido.valor,
            "descricao_servico": pedido.descricao,
            "tomador_nome": pedido.tomador_nome,
            "tomador_documento": pedido.tomador_documento,
            "tomador_email": pedido.tomador_email,
            "referencia_externa": pedido.referencia_externa,
        }
        if pedido.competencia:
            # Sem ela no evento, a fatura guarda o mês da emissão.
            campos["competencia"] = pedido.competencia
        idempotencia_corpo.conferir_campos(anterior, tipo=TipoDocumento.NFSE, campos=campos)
        conferir_ou_completar(anterior, pedido.data_competencia)
    if anterior is not None and anterior.status in FATURA_ENCERRADA:
        await db.commit()
        return (
            EventoParceiroOut(
                parceiro=parceiro,
                evento_id=str(payload.get("evento_id")),
                idempotency_key=pedido.idempotency_key,
                status=anterior.status.value,
                ja_existia=True,
                invoice_id=str(anterior.id),
                chave=None,
                ambiente=anterior.ambiente,
            ),
            HTTP_200,
        )

    anterior_id = None if anterior is None else str(anterior.id)
    if anterior is not None and anterior.status is StatusFatura.PROCESSANDO:
        ultima = await tentativa.ultima(db, anterior.id)
        if ultima is not None and ultima.recente:
            if ultima.em_voo:
                tentativa.exigir_vencida(ultima)
            # A consulta em produção usa o certificado contra o autorizador real: a mesma trava do envio.
            exigir_producao_habilitada(
                tenant,
                modelo=MODELO_NFSE_MUNICIPAL
                if ultima.requisicao.get("rota") == ROTA_ABRASF
                else MODELO_NFSE_NACIONAL,
                ambiente=anterior.ambiente,
            )
            # Solta a trava da chave antes da rede.
            await db.commit()
            conciliada = await _conciliar(db, tenant, anterior, settings)
            if conciliada.status is StatusFatura.PROCESSANDO:
                raise _desconhecido(
                    "a tentativa anterior deste evento ainda não tem desfecho; nada foi reenviado",
                    str(conciliada.id),
                )
            documento = await emissao_service.documento_autorizado(db, conciliada)
            if documento is None:
                raise _recusa(
                    "pedido_recusado",
                    conciliada.erro or "a nota não foi gerada",
                    str(conciliada.id),
                )
            return (
                EventoParceiroOut(
                    parceiro=parceiro,
                    evento_id=str(payload.get("evento_id")),
                    idempotency_key=pedido.idempotency_key,
                    status=conciliada.status.value,
                    ja_existia=True,
                    invoice_id=str(conciliada.id),
                    chave=documento.chave,
                    ambiente=conciliada.ambiente,
                ),
                HTTP_200,
            )

    invoice = anterior or Invoice(
        tenant_id=tenant.id,
        idempotency_key=pedido.idempotency_key,
        status=StatusFatura.PENDENTE,
        ambiente=pedido.ambiente,
        valor_servico=str(pedido.valor),
        descricao_servico=pedido.descricao,
        # Vazia, a emissão grava o mês da competência com que a nota sai.
        competencia=pedido.competencia
        or (pedido.data_competencia and mes(pedido.data_competencia)),
        tomador_nome=pedido.tomador_nome,
        tomador_documento=pedido.tomador_documento,
        tomador_email=pedido.tomador_email,
        referencia_externa=pedido.referencia_externa,
        payload={
            "origem": pedido.parceiro,
            **pedido.origem_payload,
            CAMPO: pedido.data_competencia.isoformat() if pedido.data_competencia else None,
        },
    )
    retomada = anterior is not None and anterior.status is StatusFatura.PROCESSANDO
    if anterior is None:
        db.add(invoice)
        await db.flush()
    invoice_id = str(invoice.id)

    nota_possivel.update(invoice_id=invoice_id, status=StatusFatura.PROCESSANDO)
    # Erro de pré-requisito do tenant (sem config fiscal, sem certificado) precisa
    # chegar ao parceiro como 4xx com o motivo. Virar 500 faria o parceiro
    # retentar para sempre algo que só o dono do tenant resolve.
    try:
        documento = await emissao_service.emitir(
            db, tenant, invoice, adapter=_montar_adapter(settings, invoice.ambiente)
        )
    except emissao_service.CertificadoAusente as exc:
        await db.rollback()
        raise ErroDeCliente(CodigoErro.CERTIFICADO_AUSENTE, detalhe=str(exc)) from exc
    except emissao_service.IndicadorOperacaoRecusado as exc:
        await db.rollback()
        raise ErroDeCliente(
            CodigoErro.NFSE_CINDOP_INVALIDO,
            detalhe=str(exc),
            situacao=exc.situacao,
            c_ind_op=exc.c_ind_op,
            data_referencia=exc.data.isoformat(),
        ) from exc
    except emissao_service.ConfiguracaoFiscalAusente as exc:
        await db.rollback()
        raise _recusa("tenant_sem_pre_requisito", str(exc), anterior_id) from exc
    except ErroDeCertificadoDeTenant as exc:
        await db.rollback()
        raise _recusa("certificado_invalido", str(exc), anterior_id) from exc
    except emissao_service.ErroDeEmissao as exc:
        # Recusa local (rota, competência, regra da DPS): nada foi gravado, e o evento pode voltar corrigido.
        await db.rollback()
        raise _recusa("pedido_recusado", str(exc), anterior_id) from exc
    except ErroSefin as exc:
        # O documento saiu: a fatura, o número e o desfecho (recusa ou dúvida) ficam gravados. Na dúvida, o mesmo
        # evento reenviado pelo parceiro consulta antes de transmitir de novo.
        await db.commit()
        if exc.pode_ter_sido_processada:
            raise _desconhecido(str(exc), invoice_id) from exc
        raise _recusa(exc.tipo.value, str(exc), invoice_id) from exc
    await db.commit()

    return (
        EventoParceiroOut(
            parceiro=parceiro,
            evento_id=str(payload.get("evento_id")),
            idempotency_key=pedido.idempotency_key,
            status=invoice.status.value,
            ja_existia=retomada,
            invoice_id=str(invoice.id),
            chave=documento.chave,
            ambiente=invoice.ambiente,
        ),
        HTTP_200 if retomada else HTTP_201,
    )


#: Fatura nestes estados: a nota existe ou pode existir.
_PODE_HAVER_NOTA = FATURA_ENCERRADA | {StatusFatura.PROCESSANDO}


async def _nota_do_evento(
    db: AsyncSession, tenant_id: uuid.UUID, parceiro: str, payload: dict[str, Any]
) -> dict[str, str] | None:
    """A fatura deste evento que tem ou pode ter nota. Só da própria empresa, lida do que está gravado."""
    evento_id = payload.get("evento_id")
    if not isinstance(evento_id, str) or not evento_id:
        return None
    linha = (
        await db.execute(
            select(Invoice.id, Invoice.status).where(
                Invoice.tenant_id == tenant_id,
                Invoice.idempotency_key == chave_do_evento(parceiro, evento_id),
                Invoice.tipo_documento == TipoDocumento.NFSE,
            )
        )
    ).first()
    if linha is None or linha[1] not in _PODE_HAVER_NOTA:
        return None
    return {"invoice_id": str(linha[0]), "status": linha[1]}


async def _falha_com_nota(request: Request, exc: Exception, nota: dict[str, str]) -> Response:
    """A falha como o app a responderia, marcada: existe (ou pode existir) nota para este evento."""
    tratadores = request.app.exception_handlers
    tratar = next(tratadores[tipo] for tipo in type(exc).__mro__ if tipo in tratadores)
    resposta = await tratar(request, exc)
    corpo = json.loads(resposta.body)
    existe = nota["status"] in FATURA_ENCERRADA
    status = resposta.status_code
    if existe and status not in (HTTP_422, HTTP_500):
        # A nota está gravada e a resposta não a nega. O conflito de conteúdo só troca a ação, sem `invoice_id`.
        if corpo.get("codigo") != CodigoErro.IDEMPOTENCIA_CONFLITO:
            return resposta
        corpo["proxima_acao"] = CONFLITO_COM_NOTA
        return _reescrita(resposta, corpo, status)
    if status in (HTTP_422, HTTP_500):
        status = HTTP_409 if existe else HTTP_504
        corpo["title"] = "A nota deste evento já existe" if existe else "Desfecho desconhecido"
        logger.warning("atalho_falha_com_nota", extra={"erro": descrever_erro(exc, limite=200)})
    acao = (
        f"a nota já existe: consulte GET /v1/emissoes/{nota['invoice_id']}; não emita outra"
        if existe
        else NAO_EMITA_OUTRA
    )
    codigo = corpo.get("codigo", "")
    # Só o remédio de pré-requisito local acompanha: os outros mandam gerar referência nova ou trocar de ambiente.
    if codigo.startswith(("CERTIFICADO_", "NFSE_MUNICIPIO_")):
        acao = f"{acao}. Para a repetição passar: {corpo['proxima_acao']}"
    elif codigo == CodigoErro.IDEMPOTENCIA_CONFLITO:
        acao = f"{acao}. Envie o mesmo conteúdo do primeiro envio"
    elif "não emita outra" in corpo.get("proxima_acao", ""):
        acao = corpo["proxima_acao"]  # a do próprio atalho, que cita a reconciliação
    corpo.update(
        status=status,
        invoice_id=nota["invoice_id"],
        pode_ter_sido_processada=True,
        proxima_acao=acao,
        retryable=not existe,
    )
    return _reescrita(resposta, corpo, status)


def _reescrita(resposta: Response, corpo: dict[str, Any], status: int) -> Response:
    cabecalhos = {
        nome: valor
        for nome, valor in resposta.headers.items()
        if nome.lower() not in ("content-length", "content-type")
    }
    return JSONResponse(
        corpo, status_code=status, headers=cabecalhos, media_type=resposta.media_type
    )


async def _atender(
    parceiro: str,
    request: Request,
    payload: dict[str, Any],
    tenant: Tenant,
    db: AsyncSession,
    settings: Settings,
) -> Response:
    """O ponto único dos atalhos: toda falha passa por aqui antes de virar resposta."""
    tenant_id = tenant.id
    vista: dict[str, str] = {}
    try:
        saida, codigo = await _processar(parceiro, payload, tenant, db, settings, vista)
    except Exception as exc:
        try:
            await db.rollback()
            nota = await _nota_do_evento(db, tenant_id, parceiro, payload)
        except Exception:
            # Sem banco para conferir: vale o que foi visto antes da falha.
            logger.warning("atalho_sem_conferir_a_fatura")
            nota = vista or None
        if nota is None:
            raise
        return await _falha_com_nota(request, exc, nota)
    return Response(
        content=saida.model_dump_json(), status_code=codigo, media_type="application/json"
    )


@router.post(
    "/integracoes/dz23/vendas",
    response_model=EventoParceiroOut,
    status_code=HTTP_201,
    summary="DZ23: venda/fatura paga vira NFS-e",
    responses=RESPOSTAS,
)
async def dz23_venda(
    request: Request,
    payload: dict[str, Any],
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    return await _atender("dz23", request, payload, tenant, db, settings)


@router.post(
    "/integracoes/brizu/atendimentos",
    response_model=EventoParceiroOut,
    status_code=HTTP_201,
    summary="Brizu: atendimento pago vira NFS-e",
    responses=RESPOSTAS,
)
async def brizu_atendimento(
    request: Request,
    payload: dict[str, Any],
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
):
    return await _atender("brizu", request, payload, tenant, db, settings)
