"""Rotas de emissão de NFS-e.

`POST /v1/emissoes` é síncrono de propósito nesta fase: o parceiro recebe a chave
ou a rejeição na mesma chamada. A Fase 5 acrescenta o caminho assíncrono por fila
para lote; a semântica de idempotência é a mesma e já está implementada.

A mesma rota atende a NFS-e municipal ABRASF 2.04 quando a decisão de rota do tenant é municipal
(`app/nfse/emissao_municipal.py`): emissão, reconciliação e cancelamento usam o transporte mTLS do
tenant (`obter_transporte_municipal`). DANFSe e eventos do leiaute nacional não existem para essa nota.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Response,
    status,
)
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import tenant_atual
from app.api.limites import Deslocamento
from app.cadastro.logos import logo_do_emitente
from app.certificates.service import CertificadoAmbiguo
from app.contrato_v2 import marca_simulada
from app.contrato_v2.tipos import Estrito
from app.core import idempotencia_corpo
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.fiscal import hoje_em_brasilia
from app.core.idempotencia import travar
from app.core.idempotencia_corpo import sem_nulos
from app.core.marca_simulada import SobreDocumento
from app.core.metrics import registro
from app.danfe import ErroRepresentacao
from app.danfe import gerar as gerar_representacao
from app.danfe.fora_do_laco import gerar_pdf
from app.danfe.nfce_desenho import DESCRICAO_DA_LARGURA, LarguraDaBobina
from app.danfe.nfe import registrar_todas as registrar_representacoes
from app.danfe.situacao import e_de_simulacao, situacao_do_documento
from app.danfse.service import ErroDanfse, gerar_do_xml, obter_danfse
from app.db.models.enums import StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import Tenant
from app.db.session import get_session
from app.nfse import cancelamento as cancelamento_service
from app.nfse import danfse_adn, recusa, tentativa
from app.nfse import eventos as eventos_service
from app.nfse import servico as emissao_service
from app.nfse import substituicao as substituicao_service
from app.nfse.abrasf204.driver import TransporteSoapAbrasf
from app.nfse.abrasf204.transporte import TransporteAbrasfDoTenant
from app.nfse.adapter import SefinMockAdapter
from app.nfse.competencia import CAMPO, ErroCompetencia, data_da_nota, mes_pedido
from app.nfse.emissao_municipal import eh_municipal
from app.nfse.errors import ErroSefin
from app.nfse.evento import MOTIVOS_CANCELAMENTO
from app.nfse.eventos_tipos import TIPOS_DO_CONTRIBUINTE, TIPOS_EVENTO, ErroDeEventoCatalogo
from app.nfse.factory import duble_da_nota
from app.nfse.injecao import (
    OPERACAO_CANCELAMENTO,
    OPERACAO_EVENTO,
    UF_NACIONAL,
    emitir_com_circuito,
    executar_com_circuito,
)
from app.nfse.rastro_emissao import registrar_laudo
from app.nfse.resiliencia import registro_padrao
from app.nfse.schemas import (
    DocumentoOut,
    EmissaoDetalheOut,
    EmissaoIn,
    EmissaoOut,
    VinculoSubstituicaoOut,
)
from app.nfse.servico import (
    CertificadoAusente,
    ConfiguracaoFiscalAusente,
    ErroDeEmissao,
    IndicadorOperacaoRecusado,
    RepresentacaoNaoAutorizada,
)
from app.tributario.aviso_total_dfe import aviso_sem_tributos

HTTP_409 = 409
HTTP_422 = 422
HTTP_502 = 502

router = APIRouter(tags=["emissao"])
registrar_representacoes()


def obter_transporte_municipal(
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> TransporteSoapAbrasf:
    """Transporte do webservice municipal com o A1 do tenant (mTLS), aberto só se houver envio."""
    return TransporteAbrasfDoTenant(db, tenant.id)


def _recusar_representacao_municipal(documento: FiscalDocument) -> None:
    """O DANFSe é do leiaute nacional: com o XML ABRASF ele sairia em branco, com cara de válido."""
    if eh_municipal(documento):
        raise HTTPException(
            status_code=HTTP_422,
            detail=(
                "NFS-e municipal ABRASF 2.04: o DANFSe do padrão nacional não representa esta nota; "
                "a representação é a do município (código de verificação no XML autorizado)"
            ),
        )


def _documento_out(documento: FiscalDocument | None) -> DocumentoOut | None:
    if documento is None:
        return None
    return DocumentoOut(
        id=documento.id,
        tipo_documento=documento.tipo_documento.value,
        ambiente=documento.ambiente.value,
        chave=documento.chave,
        emitido_em=documento.emitido_em,
        tem_xml_autorizado=bool(documento.xml_autorizado),
    )


def _emissao_out(
    invoice: Invoice,
    documento: FiscalDocument | None,
    *,
    ja_existia: bool,
    recusada_em: datetime | None = None,
) -> EmissaoOut:
    return EmissaoOut(
        invoice_id=invoice.id,
        status=invoice.status,
        valor=invoice.valor_servico,
        idempotency_key=invoice.idempotency_key,
        documento=_documento_out(documento),
        chave=documento.chave if documento else None,
        erro=invoice.erro,
        ja_existia=ja_existia,
        recusada_em=recusada_em,
        avisos=aviso_sem_tributos(documento.xml_autorizado if documento else None, invoice.payload),
    )


async def _recusas(
    db: AsyncSession, tenant_id: uuid.UUID, faturas: Sequence[Invoice]
) -> dict[uuid.UUID, datetime]:
    """A data da recusa das faturas que estão recusadas; a que voltou a ser enviada não a mostra."""
    return await recusa.datas_de_recusa(
        db, tenant_id, [f.id for f in faturas if f.status is StatusFatura.REJEITADA]
    )


async def _ja_existente(
    db: AsyncSession, fatura: Invoice, documento: FiscalDocument | None
) -> JSONResponse:
    """A resposta do POST repetido: 200, no mesmo formato da consulta."""
    recusadas = await _recusas(db, fatura.tenant_id, [fatura])
    corpo = _emissao_out(fatura, documento, ja_existia=True, recusada_em=recusadas.get(fatura.id))
    return JSONResponse(status_code=200, content=corpo.model_dump(mode="json"))


def _payload_comparavel(payload: dict) -> dict:
    """Payload sem a chave de idempotência e sem campo nulo.

    A chave viaja no header `Idempotency-Key` **ou** no campo do body, e os dois são contratos
    válidos. Comparar o dump inteiro fazia o mesmo pedido, enviado uma vez de cada forma, parecer
    divergente e devolver 409 — recusa falsa de um reenvio legítimo.

    Sem tirar o nulo, um campo opcional novo no contrato (os grupos da NT 009) fazia o reenvio de um pedido gravado
    antes dele parecer outro corpo.
    """
    return {k: v for k, v in sem_nulos(payload).items() if k != "idempotency_key"}


def _recusar_payload_divergente(existente: Invoice, dados: BaseModel) -> None:
    """Mesma `Idempotency-Key` com corpo diferente é **409**, não 200 silencioso.

    Reutilizar a chave com outro pedido e receber de volta a nota anterior é o pior desfecho
    possível: o cliente acha que emitiu R$ 100 e o documento que existe é de R$ 50 — e num
    documento fiscal isso é divergência de escrituração, não bug cosmético.

    A comparação usa o `payload` que a própria fatura guardou na criação (`model_dump(mode="json")`),
    então não precisa de coluna nova nem de migração. Corpo idêntico continua devolvendo **200** com
    `ja_existia: true`, que é o comportamento que o cliente que repete espera.
    """
    original = _payload_comparavel(existente.payload or {})
    atual = _payload_comparavel(dados.model_dump(mode="json"))
    if original == atual:
        return
    raise HTTPException(
        status_code=HTTP_409,
        detail={
            "codigo": CodigoErro.IDEMPOTENCIA_CONFLITO.value,
            "mensagem": (
                "esta `Idempotency-Key` já foi usada com um corpo diferente. "
                "Reenvio idêntico devolve a emissão original; para um documento novo, use outra chave."
            ),
        },
    )


async def _buscar_por_idempotencia(
    db: AsyncSession, tenant_id: uuid.UUID, chave: str
) -> Invoice | None:
    resultado = await db.execute(
        select(Invoice).where(Invoice.tenant_id == tenant_id, Invoice.idempotency_key == chave)
    )
    return resultado.scalar_one_or_none()


async def conferir_chave_do_cliente(db: AsyncSession, tenant: Tenant, chave: str) -> None:
    """Só nas rotas do `/v1`: a chave do `/v2` só é aceita na repetição, e a resposta diz se a nota é de simulação."""
    if chave.startswith(idempotencia_corpo.PREFIXO_DO_V2):
        gravada = await _buscar_por_idempotencia(db, tenant.id, chave)
        idempotencia_corpo.recusar_chave_do_v2(chave, gravada=gravada is not None)
        await marca_simulada.anotar(db, tenant.id, faturas=[gravada.id] if gravada else [])


async def _documento_da_fatura(db: AsyncSession, invoice: Invoice) -> FiscalDocument | None:
    resultado = await db.execute(
        select(FiscalDocument)
        .where(
            FiscalDocument.tenant_id == invoice.tenant_id, FiscalDocument.invoice_id == invoice.id
        )
        .order_by(FiscalDocument.created_at.desc())
    )
    return resultado.scalars().first()


@router.post(
    "/emissoes",
    response_model=EmissaoOut,
    status_code=status.HTTP_201_CREATED,
    summary="Emite a NFS-e de um serviço (idempotente por idempotency_key)",
    responses={
        200: {"description": "A idempotency_key já havia sido processada"},
        403: {
            "description": (
                "AMBIENTE_PRODUCAO_NAO_HABILITADO (produção da NFS-e nacional/municipal não habilitada para o "
                "tenant) ou ESCOPO_INSUFICIENTE (chave sem o escopo `producao`); recusado antes de qualquer envio"
            )
        },
        409: {
            "description": (
                "IDEMPOTENCIA_EM_ANDAMENTO (a mesma chave já foi enviada e a resposta da SEFIN ou do município ainda não "
                "chegou: nada é reenviado), a chave com outro corpo, ou representação bloqueada"
            )
        },
        422: {
            "description": (
                "Configuração fiscal ou certificado ausente, ou NFSE_CINDOP_INVALIDO (`c_ind_op` fora "
                "do catálogo do Anexo VII ou fora de vigência na data da DPS)"
            )
        },
        502: {"description": "A SEFIN recusou ou está indisponível"},
    },
)
async def emitir(
    dados: EmissaoIn,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description="Chave idempotente por tenant. Precede o campo do body.",
    ),
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte_municipal: TransporteSoapAbrasf = Depends(obter_transporte_municipal),
) -> EmissaoOut:
    """Emite a NFS-e de forma idempotente.

    A chave aceita dois lugares por compatibilidade: o header `Idempotency-Key`
    (contrato novo, recomendado) e o campo `idempotency_key` do body (clientes
    existentes). Se os dois vierem e divergirem, **o header vence** — header é o
    contrato explícito, e escolher o body permitiria que um cliente com proxy que
    injeta header mudasse a chave sem perceber. Se nenhum vier, 422: sem chave não
    há como garantir que um reenvio não duplique a nota.
    """
    chave = idempotency_key or dados.idempotency_key
    if not chave:
        raise HTTPException(
            status_code=HTTP_422,
            detail=(
                "informe a chave de idempotência no header `Idempotency-Key` "
                "(recomendado) ou no campo `idempotency_key` do body"
            ),
        )
    await conferir_chave_do_cliente(db, tenant, chave)
    return await emitir_nfse(
        dados,
        chave,
        tenant=tenant,
        db=db,
        settings=settings,
        transporte_municipal=transporte_municipal,
        confirmar_falha_local=True,
    )


async def _encerrar_falha_local(db: AsyncSession, *, confirmar: bool) -> None:
    """Recusa local (nada foi transmitido): confirma a fatura e o evento de erro, ou desfaz tudo."""
    if confirmar:
        await db.commit()
    else:
        await db.rollback()


async def emitir_nfse(
    dados: EmissaoIn,
    chave: str,
    *,
    tenant: Tenant,
    db: AsyncSession,
    settings: Settings,
    transporte_municipal: TransporteSoapAbrasf,
    confirmar_falha_local: bool,
) -> EmissaoOut:
    """A emissão de `POST /v1/emissoes`, com a chave já resolvida.

    `confirmar_falha_local` decide o que acontece na recusa local (configuração, certificado, rota, cIndOp,
    representação, leiaute — tudo antes de transmitir): a rota direta confirma a fatura `PENDENTE` com o evento
    de erro; quem chama dentro de uma transação maior (a venda, `app/api/v2/vendas.py`) passa `False` e a
    transação inteira volta, para o mesmo pedido poder ser repetido. Recusa ou falha do autorizador
    (`ErroSefin`) é sempre confirmada: o documento pode ter saído.

    A emissão confirma a transação **antes** de transmitir (fatura, número e documento assinado, com a venda junto):
    nada fica travado durante a rede, e a queda do processo não apaga o registro. Repetição com a tentativa em voo é
    `IDEMPOTENCIA_EM_ANDAMENTO`; com a tentativa vencida, consulta antes de qualquer reenvio
    (`app/nfse/tentativa.py`).
    """
    if len(chave) < 8 or len(chave) > 128:
        raise HTTPException(
            status_code=HTTP_422,
            detail="a chave de idempotência deve ter de 8 a 128 caracteres",
        )

    # Serializa o par (tenant, chave) DENTRO da transação, antes de olhar se a fatura existe.
    #
    # Sem isto, duas requisições simultâneas com a mesma `Idempotency-Key` passam as duas pela
    # checagem (nenhuma vê a outra ainda), as duas tentam inserir, e a segunda bate na constraint
    # `uq_invoices_tenant_idempotency_key`. O tratamento de `IntegrityError` existe, mas o erro
    # chega embrulhado pelo driver e a recuperação estourava com `MissingGreenlet` — o cliente
    # recebia 500 num caminho que deveria ser 200 (auditoria §55). Segurar o par antes da leitura
    # evita a corrida em vez de remendar o estrago.
    #
    # `pg_advisory_xact_lock` é liberado no commit/rollback e o escopo é a chave, não a tabela:
    # duas emissões de tenants diferentes (ou de chaves diferentes) seguem em paralelo.
    await travar(db, tenant.id, chave)

    existente = await _buscar_por_idempotencia(db, tenant.id, chave)
    anterior: tentativa.Tentativa | None = None
    if existente is not None:
        if existente.tipo_documento is not TipoDocumento.NFSE:
            # Chave de NF-e, NFC-e, CT-e...: nunca é "a mesma NFS-e". Sem dado do outro documento na resposta.
            raise idempotencia_corpo.conflito()
        _recusar_payload_divergente(existente, dados)
        if existente.status is StatusFatura.PROCESSANDO:
            anterior = await tentativa.ultima(db, existente.id)
            if anterior is not None and anterior.em_voo:
                tentativa.exigir_vencida(anterior)
    if existente is not None and (anterior is None or anterior.recente):
        documento = await _documento_da_fatura(db, existente)
        if existente.status is StatusFatura.AUTORIZADA and documento is not None:
            return await _ja_existente(db, existente, documento)  # type: ignore[return-value]
        # Fatura existe mas não está autorizada: reprocessar seria duplicar tentativa sem o
        # parceiro saber. Devolve o estado atual — com **200**, porque nada foi criado agora
        # (herdar o 201 da rota anunciava "criado" para uma fatura que já existia).
        return await _ja_existente(db, existente, documento)  # type: ignore[return-value]
    if existente is not None:
        # Tentativa vencida sem desfecho: o serviço consulta e só reenvia o que o autorizador não conhece.
        saida = await _transmitir(
            dados,
            existente,
            tenant=tenant,
            db=db,
            settings=settings,
            transporte_municipal=transporte_municipal,
            confirmar_falha_local=confirmar_falha_local,
            retomada=True,
        )
        return JSONResponse(  # type: ignore[return-value]
            status_code=200, content=saida.model_dump(mode="json")
        )

    try:
        invoice = fatura_da_emissao(dados, chave, tenant.id)
    except ErroDeCliente:
        registro.registrar_emissao(autorizador=UF_NACIONAL, resultado="local")
        raise
    db.add(invoice)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        await db.refresh(tenant)  # o rollback expira a sessão inteira
        existente = await _buscar_por_idempotencia(db, tenant.id, chave)
        if existente is None:
            raise HTTPException(
                status_code=HTTP_409, detail="conflito de idempotência ao criar a fatura"
            ) from None
        return await _ja_existente(db, existente, await _documento_da_fatura(db, existente))  # type: ignore[return-value]

    # Laudo do cálculo na MESMA transação da fatura. Commitado à parte, uma emissão
    # que falhasse depois deixaria laudo de um cálculo que nunca virou nota — prova
    # de algo que não existiu.
    await registrar_laudo(db, tenant, invoice, municipio_ibge=dados.municipio_ibge)
    return await _transmitir(
        dados,
        invoice,
        tenant=tenant,
        db=db,
        settings=settings,
        transporte_municipal=transporte_municipal,
        confirmar_falha_local=confirmar_falha_local,
        retomada=False,
    )


def fatura_da_emissao(dados: EmissaoIn, chave: str, tenant_id: uuid.UUID) -> Invoice:
    """A fatura do pedido, ainda fora da sessão: quem emite a grava; a prévia do `/v2` só a lê."""
    hoje = hoje_em_brasilia()
    try:
        # Antes de criar a fatura: a chave continua livre para o mesmo pedido com a data.
        data_da_nota(dados.competencia, dados.data_competencia, hoje)
    except ErroCompetencia as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc), campo=CAMPO) from exc

    return Invoice(
        tenant_id=tenant_id,
        idempotency_key=chave,
        status=StatusFatura.PENDENTE,
        tipo_documento=TipoDocumento.NFSE,
        origem=dados.origem,
        ambiente=dados.ambiente,
        valor_servico=dados.valor,
        valor_desconto=dados.desconto(),
        descricao_servico=dados.descricao,
        # Sem competência explícita, usa o mês corrente: apuração consolida
        # por competência e fatura sem essa informação ficaria fora da apuração.
        competencia=mes_pedido(dados.competencia, dados.data_competencia, hoje),
        tomador_documento=dados.tomador_documento,
        tomador_nome=dados.tomador_nome,
        tomador_email=str(dados.tomador_email) if dados.tomador_email else None,
        referencia_externa=dados.referencia_externa,
        payload=_payload_comparavel(dados.model_dump(mode="json")),
    )


async def _transmitir(
    dados: EmissaoIn,
    invoice: Invoice,
    *,
    tenant: Tenant,
    db: AsyncSession,
    settings: Settings,
    transporte_municipal: TransporteSoapAbrasf,
    confirmar_falha_local: bool,
    retomada: bool,
) -> EmissaoOut:
    """Emite a fatura (nova ou com tentativa vencida) sob o circuito e traduz cada recusa para a resposta da API.

    Na retomada, desfecho ainda desconhecido é o estado da fatura (200, `processing`), como em toda repetição.
    """
    adaptador = SefinMockAdapter(dados.ambiente) if settings.nfse_adapter == "mock" else None

    try:
        documento = await emitir_com_circuito(
            registro_padrao,
            # Hoje a NFS-e é só padrão nacional: um circuito. Quando houver driver
            # municipal, a chave passa a ser por município e a queda de uma prefeitura
            # não para as outras.
            uf=UF_NACIONAL,
            ambiente=dados.ambiente,
            acao=lambda: emissao_service.emitir(
                db,
                tenant,
                invoice,
                municipio_ibge=dados.municipio_ibge,
                prestador_cnpj=dados.prestador_cnpj,
                adapter=adaptador,
                settings=settings,
                transporte_municipal=transporte_municipal,
            ),
        )
        await db.commit()
        registro.registrar_emissao(autorizador=UF_NACIONAL, resultado="autorizada")
    # `ConfiguracaoFiscalAmbigua` herda de `ErroDeEmissao`: precisa vir ANTES, senão
    # o `except` genérico abaixo a captura e o 422 perde a instrução específica
    # (informar o município). Ordem de `except` é semântica, não estilo.
    except emissao_service.ConfiguracaoFiscalAmbigua as exc:
        await db.rollback()
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc
    # Mesma razão da linha acima: `RotaNaoPermitida` herda de `ErroDeEmissao`, e o genérico
    # descartaria a `pendencia` — que é justamente o que o operador precisa ler (§77).
    except emissao_service.RotaNaoPermitida as exc:
        await _encerrar_falha_local(db, confirmar=confirmar_falha_local)
        detalhe = str(exc)
        if exc.pendencia:
            detalhe = f"{detalhe}. Pendência: {exc.pendencia}"
        raise HTTPException(status_code=HTTP_422, detail=detalhe) from exc
    # Conflito, não validação: dois certificados ativos é estado a resolver pelo operador. 409
    # diz "resolva o estado" e 422 diria "corrija o payload", que é o diagnóstico errado (§80).
    except CertificadoAmbiguo as exc:
        await db.rollback()
        raise HTTPException(status_code=HTTP_409, detail=str(exc)) from exc
    except RepresentacaoNaoAutorizada as exc:
        # 409, e não 422: o pedido está correto, falta AUTORIZAÇÃO — e o motivo diz qual
        # (ausente, vencida, revogada). Sem isso o operador não sabe se concede, renova ou investiga revogação.
        await _encerrar_falha_local(db, confirmar=confirmar_falha_local)
        registro.registrar_emissao(autorizador=UF_NACIONAL, resultado="local")
        # Texto, não dicionário: o handler de erro da aplicação achata `detail` e um dict perderia a situação.
        raise HTTPException(
            status_code=HTTP_409,
            detail=f"representação bloqueada ({exc.situacao}): {exc}",
            headers={"X-Codigo-Erro": "REPRESENTACAO_BLOQUEADA"},
        ) from exc
    # Também herda de `ErroDeEmissao`: vem antes do genérico para sair com o código do catálogo e a
    # `situacao` (inexistente ou fora de vigência), não com 422 sem código.
    except IndicadorOperacaoRecusado as exc:
        await _encerrar_falha_local(db, confirmar=confirmar_falha_local)
        registro.registrar_emissao(autorizador=UF_NACIONAL, resultado="local")
        raise ErroDeCliente(
            CodigoErro.NFSE_CINDOP_INVALIDO,
            detalhe=str(exc),
            situacao=exc.situacao,
            c_ind_op=exc.c_ind_op,
            data_referencia=exc.data.isoformat(),
        ) from exc
    except CertificadoAusente as exc:
        await _encerrar_falha_local(db, confirmar=confirmar_falha_local)
        registro.registrar_emissao(autorizador=UF_NACIONAL, resultado="local")
        raise ErroDeCliente(CodigoErro.CERTIFICADO_AUSENTE, detalhe=str(exc)) from exc
    except (ConfiguracaoFiscalAusente, ErroDeEmissao) as exc:
        await _encerrar_falha_local(db, confirmar=confirmar_falha_local)
        registro.registrar_emissao(autorizador=UF_NACIONAL, resultado="local")
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc
    except ErroSefin as exc:
        await db.commit()  # preserva status e evento de rejeição
        registro.registrar_emissao(
            autorizador=UF_NACIONAL,
            resultado="ambigua" if exc.pode_ter_sido_processada else exc.tipo.value,
        )
        if retomada and exc.pode_ter_sido_processada:
            await db.refresh(invoice)
            return _emissao_out(invoice, None, ja_existia=True)
        raise HTTPException(status_code=HTTP_502, detail=exc.as_dict()) from exc

    await db.refresh(invoice)
    await db.refresh(documento)
    return _emissao_out(invoice, documento, ja_existia=retomada)


async def _detalhe(db: AsyncSession, invoice: Invoice) -> EmissaoDetalheOut:
    """A emissão com o XML autorizado e, se houver, as duas pontas da substituição."""
    documento = await _documento_da_fatura(db, invoice)
    recusadas = await _recusas(db, invoice.tenant_id, [invoice])
    base = _emissao_out(invoice, documento, ja_existia=False, recusada_em=recusadas.get(invoice.id))
    vinculo = await substituicao_service.vinculo(db, invoice)
    return EmissaoDetalheOut(
        **base.model_dump(),
        xml_autorizado=documento.xml_autorizado if documento else None,
        substituicao=None if vinculo is None else VinculoSubstituicaoOut(**vinculo),
    )


@router.get(
    "/emissoes/{invoice_id}",
    response_model=EmissaoDetalheOut,
    summary="Consulta uma emissão, com o XML autorizado",
)
async def consultar_emissao(
    invoice_id: uuid.UUID,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> EmissaoDetalheOut:
    resultado = await db.execute(
        select(Invoice).where(Invoice.tenant_id == tenant.id, Invoice.id == invoice_id)
    )
    invoice = resultado.scalar_one_or_none()
    if invoice is None:
        raise HTTPException(status_code=404, detail="emissão não encontrada")

    return await _detalhe(db, invoice)


@router.post(
    "/emissoes/{invoice_id}/reconciliar",
    response_model=EmissaoDetalheOut,
    summary="Consulta a DPS persistida e conclui a emissão travada em PROCESSANDO",
    responses={
        409: {"description": "Fatura em outro estado ou sem o identificador da DPS"},
        422: {"description": "Sem certificado ativo ou configuração fiscal para o ambiente"},
    },
)
async def reconciliar_emissao(
    invoice_id: uuid.UUID,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte_municipal: TransporteSoapAbrasf = Depends(obter_transporte_municipal),
) -> EmissaoDetalheOut:
    """Fecha a fatura que ficou em `PROCESSANDO` depois de um timeout ambíguo.

    A DPS foi enviada e a SEFAZ pode tê-la processado: aqui se pergunta pelo `id_dps` gravado no
    evento, em vez de reenviar às cegas. Se a nota existe, ela é persistida; se não, a fatura
    continua `PROCESSANDO` e o desfecho é o mesmo estado de antes. A DPS assinada em leiaute que o
    ambiente não recebe mais, ou a da substituição, que não gerou nota termina a fatura em `ERRO`,
    com o motivo; a nota original da substituição continua autorizada.
    """
    resultado = await db.execute(
        select(Invoice).where(Invoice.tenant_id == tenant.id, Invoice.id == invoice_id)
    )
    invoice = resultado.scalar_one_or_none()
    if invoice is None:
        raise HTTPException(status_code=404, detail="emissão não encontrada")

    adaptador = SefinMockAdapter(invoice.ambiente) if settings.nfse_adapter == "mock" else None
    try:
        invoice = await emissao_service.reconciliar_emissao(
            db,
            tenant=tenant,
            invoice_id=invoice_id,
            adapter=adaptador,
            settings=settings,
            transporte_municipal=transporte_municipal,
        )
        await db.commit()
        await db.refresh(invoice)
    except emissao_service.ReconciliacaoInvalida as exc:
        await db.rollback()
        raise HTTPException(status_code=HTTP_409, detail=str(exc)) from exc
    except emissao_service.CertificadoAusente as exc:
        await db.rollback()
        # Só fatura sem desfecho chega à consulta: a nota pode existir.
        raise ErroDeCliente(
            CodigoErro.CERTIFICADO_AUSENTE,
            detalhe=str(exc),
            invoice_id=str(invoice_id),
            pode_ter_sido_processada=True,
        ) from exc
    except emissao_service.ConfiguracaoFiscalAusente as exc:
        await db.rollback()
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc

    return await _detalhe(db, invoice)


@router.get(
    "/emissoes",
    response_model=list[EmissaoOut],
    summary="Lista as emissões do tenant",
)
async def listar_emissoes(
    limite: int = Query(default=50, ge=1, le=200),
    deslocamento: Deslocamento = 0,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> list[EmissaoOut]:
    resultado = await db.execute(
        select(Invoice)
        .where(Invoice.tenant_id == tenant.id)
        .order_by(Invoice.created_at.desc())
        .limit(limite)
        .offset(deslocamento)
    )
    saida: list[EmissaoOut] = []
    faturas = resultado.scalars().all()
    await marca_simulada.anotar(db, tenant.id, faturas=[f.id for f in faturas])
    recusadas = await _recusas(db, tenant.id, faturas)
    for invoice in faturas:
        saida.append(
            _emissao_out(
                invoice,
                await _documento_da_fatura(db, invoice),
                ja_existia=False,
                recusada_em=recusadas.get(invoice.id),
            )
        )
    return saida


@router.get(
    "/emissoes/{invoice_id}/danfse",
    summary="DANFSe (PDF) gerado do XML autorizado",
    response_class=Response,
    responses={
        200: {
            "content": {"application/pdf": {}},
            "description": (
                "PDF do DANFSe, gerado aqui do XML autorizado (`X-DANFSe-Origem: propria`). `X-DANFSe-Reserva` traz o "
                "motivo de não ser o do ADN; o padrão é `rota-sem-fonte`: a documentação oficial disponível não publica "
                "o endereço dessa API, e a consulta fica desligada. Só numa instalação cujo operador configurou o "
                "endereço a origem pode ser `adn`."
            ),
        },
        404: {"description": "Emissão não encontrada"},
        422: {"description": "Emissão sem XML autorizado"},
    },
)
async def baixar_danfse(
    invoice_id: uuid.UUID,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    resultado = await db.execute(
        select(Invoice).where(Invoice.tenant_id == tenant.id, Invoice.id == invoice_id)
    )
    invoice = resultado.scalar_one_or_none()
    if invoice is None:
        raise HTTPException(status_code=404, detail="emissão não encontrada")

    documento = await _documento_da_fatura(db, invoice)
    if documento is None:
        raise HTTPException(status_code=HTTP_422, detail="emissão sem documento fiscal")

    _recusar_representacao_municipal(documento)
    situacao = await situacao_do_documento(db, documento)
    simulacao = await e_de_simulacao(db, documento)
    # O ADN nunca recebeu a nota de simulação: nada a consultar.
    fonte = (
        danfse_adn.FonteDoAdn(None, "simulacao")
        if simulacao
        else await danfse_adn.fonte_do_adn(
            db, tenant, invoice, documento, settings, situacao=situacao
        )
    )
    try:
        obtido = await obter_danfse(
            documento,
            fonte.cliente,
            sem_fonte=fonte.motivo,
            situacao=situacao,
            simulacao=bool(simulacao),
            logo=await logo_do_emitente(db, tenant.id, documento.xml_autorizado),
        )
    except (ErroDanfse, ErroRepresentacao) as exc:
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc
    finally:
        if fonte.cliente is not None:
            fonte.cliente.fechar()

    nome = f"danfse-{documento.chave or invoice.id}.pdf"
    cabecalhos = {
        "Content-Disposition": f'inline; filename="{nome}"',
        "X-DANFSe-Origem": obtido.origem,
        "Cache-Control": "no-store",
    }
    if obtido.motivo_reserva is not None:
        cabecalhos["X-DANFSe-Reserva"] = obtido.motivo_reserva
    return Response(content=obtido.pdf, media_type="application/pdf", headers=cabecalhos)


@router.get(
    "/emissoes/{invoice_id}/representacao",
    summary="Representação impressa do documento (DANFE simplificado, DANFSe)",
    response_class=Response,
    responses={
        200: {"content": {"application/pdf": {}}, "description": "PDF da representação"},
        404: {"description": "Emissão não encontrada"},
        422: {"description": "Representação não existe para este documento"},
    },
)
async def baixar_representacao(
    invoice_id: uuid.UUID,
    formato: str = Query(
        default="danfe_simplificado",
        description="danfe_simplificado (NF-e), cupom (NFC-e) ou danfse (NFS-e)",
    ),
    # `Annotated`: quem chama a função direto recebe `None`, e não o objeto `Query`.
    largura: Annotated[LarguraDaBobina | None, Query(description=DESCRICAO_DA_LARGURA)] = None,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Response:
    """Escolhe a representação pelo tipo do documento.

    Pedir representação inexistente devolve 422 com a lista do que existe — nunca
    um PDF incompleto, que pareceria válido.
    """
    if largura and formato != "cupom":
        raise HTTPException(status_code=HTTP_422, detail="`largura` é só do formato cupom")
    resultado = await db.execute(
        select(Invoice).where(Invoice.tenant_id == tenant.id, Invoice.id == invoice_id)
    )
    invoice = resultado.scalar_one_or_none()
    if invoice is None:
        raise HTTPException(status_code=404, detail="emissão não encontrada")

    documento = await _documento_da_fatura(db, invoice)
    if documento is None or not documento.xml_autorizado:
        raise HTTPException(
            status_code=HTTP_422, detail="emissão sem XML autorizado para representar"
        )
    _recusar_representacao_municipal(documento)

    situacao = await situacao_do_documento(db, documento)
    simulacao = await e_de_simulacao(db, documento)
    try:
        if formato == "danfse" and documento.tipo_documento is TipoDocumento.NFSE:
            pdf = await gerar_pdf(
                gerar_do_xml,
                documento.xml_autorizado,
                situacao=situacao,
                simulacao=bool(simulacao),
                logo=await logo_do_emitente(db, tenant.id, documento.xml_autorizado),
            )
        else:
            pdf = await gerar_pdf(
                gerar_representacao,
                documento.tipo_documento.value,
                documento.xml_autorizado.encode("utf-8"),
                formato=formato,
                simulacao=simulacao,
                situacao=situacao,
                largura_mm=int(largura or 80),
                logo=await logo_do_emitente(db, tenant.id, documento.xml_autorizado),
            )
    except (ErroDanfse, ErroRepresentacao) as exc:
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc

    nome = f"{formato}-{documento.chave or invoice.id}.pdf"
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{nome}"',
            "Cache-Control": "no-store",
        },
    )


class CancelamentoIn(Estrito):
    """Pedido de cancelamento da NFS-e."""

    c_motivo: str = Field(
        ...,
        description=(
            "Código do motivo conforme o leiaute da nota: NFS-e nacional 1, 2 ou 9; NFS-e municipal "
            "ABRASF 2.04 1 a 5 (tsCodigoCancelamentoNfse)"
        ),
        examples=["1"],
    )
    x_motivo: str = Field(
        ...,
        min_length=15,
        max_length=255,
        description="Descrição do motivo (15 a 255 caracteres, exigido pelo schema)",
    )


class CancelamentoOut(SobreDocumento):
    invoice_id: uuid.UUID
    status: str
    chave: str
    data_processamento: str | None = None
    motivos: dict[str, str] = Field(default_factory=dict)


@router.get(
    "/emissoes/cancelamento/motivos",
    summary="Motivos de cancelamento aceitos pelo leiaute",
)
async def motivos_de_cancelamento() -> dict[str, str]:
    return MOTIVOS_CANCELAMENTO


@router.post(
    "/emissoes/{invoice_id}/cancelamento",
    response_model=CancelamentoOut,
    summary="Cancela a NFS-e autorizada",
    responses={
        403: {
            "description": (
                "AMBIENTE_PRODUCAO_NAO_HABILITADO (produção da NFS-e nacional/municipal não habilitada para o "
                "tenant) ou ESCOPO_INSUFICIENTE (chave sem o escopo `producao`); recusado antes de qualquer envio"
            )
        },
        404: {"description": "Emissão não encontrada"},
        409: {
            "description": (
                "Emissão não está autorizada ou já está cancelada; ou IDEMPOTENCIA_EM_ANDAMENTO: outro pedido de "
                "cancelamento desta nota está na rede, e nada foi reenviado"
            )
        },
        422: {"description": "Motivo inválido"},
    },
)
async def cancelar_emissao(
    invoice_id: uuid.UUID,
    dados: CancelamentoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    transporte_municipal: TransporteSoapAbrasf = Depends(obter_transporte_municipal),
) -> CancelamentoOut:
    """Cancela emitindo evento assinado.

    Só documento autorizado pode ser cancelado, e o autor do evento é o CNPJ do
    certificado ativo — quem assina responde pelo pedido.
    """
    resultado = await db.execute(
        select(Invoice).where(Invoice.tenant_id == tenant.id, Invoice.id == invoice_id)
    )
    invoice = resultado.scalar_one_or_none()
    if invoice is None:
        raise HTTPException(status_code=404, detail="emissão não encontrada")

    adaptador = SefinMockAdapter(invoice.ambiente) if settings.nfse_adapter == "mock" else None

    try:
        resposta = await executar_com_circuito(
            registro_padrao,
            uf=UF_NACIONAL,
            operacao=OPERACAO_CANCELAMENTO,
            ambiente=invoice.ambiente,
            acao=lambda: cancelamento_service.cancelar(
                db,
                tenant,
                invoice,
                c_motivo=dados.c_motivo,
                x_motivo=dados.x_motivo,
                adapter=adaptador,
                settings=settings,
                transporte_municipal=transporte_municipal,
            ),
        )
        await db.commit()
    except cancelamento_service.DocumentoNaoAutorizado as exc:
        await db.rollback()
        raise HTTPException(status_code=HTTP_409, detail=str(exc)) from exc
    except cancelamento_service.CertificadoAusenteNoCancelamento as exc:
        await db.rollback()
        raise ErroDeCliente(CodigoErro.CERTIFICADO_AUSENTE, detalhe=str(exc)) from exc
    except cancelamento_service.MotivoInvalido as exc:
        await db.rollback()
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc
    except cancelamento_service.FalhaLocalDeCancelamento as exc:
        await db.commit()  # preserva o `cancelamento_falhou` da tentativa que não saiu
        raise HTTPException(status_code=HTTP_409, detail=str(exc)) from exc
    except cancelamento_service.ErroDeCancelamento as exc:
        await db.rollback()
        raise HTTPException(status_code=HTTP_409, detail=str(exc)) from exc
    except ErroSefin as exc:
        await db.commit()
        raise HTTPException(status_code=502, detail=exc.as_dict()) from exc

    documento = await _documento_da_fatura(db, invoice)
    await db.refresh(invoice)
    return CancelamentoOut(
        invoice_id=invoice.id,
        status=invoice.status.value,
        chave=documento.chave if documento else "",
        data_processamento=resposta.data_processamento,
        motivos=MOTIVOS_CANCELAMENTO,
    )


@router.get(
    "/emissoes/eventos/tipos",
    summary="Catálogo dos 16 tipos de evento da NFS-e (do XSD oficial)",
)
async def tipos_de_evento() -> list[dict[str, object]]:
    """Estrutura de cada tipo de evento, com os campos que o schema exige.

    A descrição fixa (`xDesc`) é do leiaute, não sugestão: quem monta evento com
    texto próprio tem o pedido recusado. Aqui ela vem pronta.
    """
    from app.nfse.eventos_tipos import X_DESC

    return [
        {
            "codigo": tipo.codigo,
            "grupo": tipo.grupo,
            "descricao": X_DESC[tipo.codigo],
            "operavel_pelo_contribuinte": tipo.codigo in TIPOS_DO_CONTRIBUINTE,
            "campos": [
                {"nome": c.nome, "tipo": c.tipo, "obrigatorio": c.obrigatorio} for c in tipo.campos
            ],
        }
        for tipo in sorted(TIPOS_EVENTO.values(), key=lambda t: t.codigo)
    ]


class EventoIn(Estrito):
    """Registro de evento do catálogo do leiaute."""

    codigo: str = Field(
        ...,
        description="Código do tipo (6 dígitos). Cancelamento (101101) tem rota própria.",
        examples=["202201"],
    )
    campos: dict[str, str] = Field(
        default_factory=dict,
        description="Campos exigidos pelo tipo. `xDesc` é gerado pelo catálogo.",
    )


class EventoRegistradoOut(SobreDocumento):
    invoice_id: uuid.UUID
    codigo: str
    status: str
    data_processamento: str | None = None


@router.get(
    "/emissoes/eventos/disponiveis",
    summary="Tipos de evento que o contribuinte pode registrar",
)
async def eventos_disponiveis(
    incluir_oficio: bool = Query(default=False),
) -> dict[str, object]:
    return {
        "tipos": eventos_service.tipos_disponiveis(incluir_oficio=incluir_oficio),
        "observacao": (
            "Cancelamento (101101) não aparece: use POST /v1/emissoes/{id}/cancelamento. "
            "Cancelamento por substituição (105102) também não: o Sistema Nacional o registra ao gerar a "
            "substituta de POST /v1/emissoes/{id}/substituicao. "
            "Os tipos de ofício só aparecem com incluir_oficio=true e são disparados "
            "pelo fisco, não pelo contribuinte."
        ),
    }


@router.post(
    "/emissoes/{invoice_id}/eventos",
    response_model=EventoRegistradoOut,
    summary="Registra um evento do catálogo na NFS-e",
    responses={
        403: {
            "description": (
                "AMBIENTE_PRODUCAO_NAO_HABILITADO (produção da NFS-e nacional/municipal não habilitada para o "
                "tenant) ou ESCOPO_INSUFICIENTE (chave sem o escopo `producao`); recusado antes de qualquer envio"
            )
        },
        404: {"description": "Emissão não encontrada"},
        409: {"description": "Emissão sem documento autorizado"},
        422: {"description": "Tipo reservado, de ofício ou campo inválido"},
    },
)
async def registrar_evento(
    invoice_id: uuid.UUID,
    dados: EventoIn,
    tenant: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> EventoRegistradoOut:
    resultado = await db.execute(
        select(Invoice).where(Invoice.tenant_id == tenant.id, Invoice.id == invoice_id)
    )
    invoice = resultado.scalar_one_or_none()
    if invoice is None:
        raise HTTPException(status_code=404, detail="emissão não encontrada")

    adaptador = await duble_da_nota(db, invoice) if settings.nfse_adapter == "mock" else None

    try:
        resposta = await executar_com_circuito(
            registro_padrao,
            uf=UF_NACIONAL,
            operacao=OPERACAO_EVENTO,
            ambiente=invoice.ambiente,
            acao=lambda: eventos_service.registrar(
                db,
                tenant,
                invoice,
                codigo=dados.codigo,
                campos=dados.campos,
                adapter=adaptador,
                settings=settings,
            ),
        )
        await db.commit()
    except eventos_service.TipoReservado as exc:
        await db.rollback()
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc
    except eventos_service.EventoNaoAplicavel as exc:
        await db.rollback()
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc
    except ErroDeEventoCatalogo as exc:
        # Tipo fora do catálogo é erro de requisição, não falha do servidor.
        await db.rollback()
        raise HTTPException(status_code=HTTP_422, detail=str(exc)) from exc
    except eventos_service.ErroDeEvento as exc:
        await db.rollback()
        raise HTTPException(status_code=HTTP_409, detail=str(exc)) from exc
    except ErroSefin as exc:
        await db.commit()
        raise HTTPException(status_code=502, detail=exc.as_dict()) from exc

    return EventoRegistradoOut(
        invoice_id=invoice.id,
        codigo=dados.codigo,
        status=invoice.status.value,
        data_processamento=resposta.data_processamento,
    )
