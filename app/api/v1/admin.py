"""Operações de plataforma (admin): DLQ, chave e produção do tenant, papéis da DC-e e auditoria.

ADR 0001, opção A. **Desligado por padrão**: `admin_habilitado=False` faz a rota
responder **404** (não 403) — quem não deve saber que ela existe não descobre pelo
código de erro.

A comparação da chave usa `secrets.compare_digest`: comparação com `==` vaza o tamanho
do prefixo correto pelo tempo de resposta.

`X-Admin-Key` é um header separado da API key de tenant, e **não** substitui a de tenant:
uma chave de admin nunca deve poder emitir nota, e uma de tenant nunca deve reprocessar
fila morta.
"""

from __future__ import annotations

import enum
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin_operador import (
    Operador,
    exigir_operador_da_plataforma,
    exigir_operador_ou_servico,
)
from app.api.deps import resposta_com_segredo
from app.consumidores import service as consumidores
from app.consumidores.escopos import ESCOPOS_DA_EMPRESA
from app.consumidores.schemas import AcessoRevogadoOut, VinculoOut
from app.contrato_v2.tipos import Estrito
from app.core import auditoria, auditoria_cadeia
from app.core.modelos_producao import MODELOS_HABILITAVEIS, ModeloHabilitavel
from app.db.empresa_travada import Reconferir
from app.db.models.dlq import ItemDLQ
from app.db.session import get_session
from app.dce.pedido import PapelDCe
from app.servicos import service as servicos
from app.tenants.schemas import ChaveEmitidaOut, EmitirChaveIn
from app.webhooks import service as webhook_service
from app.worker import dlq as dlq_service

router = APIRouter(prefix="/admin", tags=["admin"])


exigir_admin = exigir_operador_da_plataforma

#: Como o replay de cada fila de webhook devolve o aviso ao worker.
REENFILEIRAR = {
    webhook_service.FILA_DLQ: webhook_service.reenfileirar_entrega_esgotada,
    webhook_service.FILA_AVISO_VINCULADO: webhook_service.reenfileirar_aviso_do_vinculado,
}


def _item_out(item: ItemDLQ) -> dict:
    return {
        "id": str(item.id),
        "consumidor_id": str(item.consumidor_id) if item.consumidor_id else None,
        "fila": item.fila,
        "status": str(item.status),
        "tentativas": item.tentativas,
    }


@router.post("/dlq/{item_id}/replay")
async def reprocessar_dlq(
    item_id: uuid.UUID,
    tenant_id: uuid.UUID,
    consumidor_id: uuid.UUID | None = Query(
        default=None,
        description=(
            "Consumidor em nome de quem o replay é feito (ADR 0015). Informado, o item precisa ser dele: "
            "num tenant com vínculo, o item de um consumidor não é reprocessado em nome de outro"
        ),
    ),
    ator: str = Depends(exigir_admin),
    db: AsyncSession = Depends(get_session),
) -> dict:
    """Marca o item para replay.

    `tenant_id` é **explícito** e obrigatório: operação de admin atravessa tenants por
    natureza, e deixar implícito esconderia qual tenant está sendo afetado. O serviço
    continua exigindo o tenant certo, então o isolamento não é burlado — ele é declarado.

    Não executa a tarefa: quem reexecuta é o worker. Aqui se decide se o replay é
    legítimo (o serviço recusa replay duplo e item descartado) e o aviso de webhook volta para a fila do
    worker, com as tentativas do zero (outras 72 h). Aviso já entregue ou de vínculo revogado: `409`, e o item não muda;
    quem o encerra é `POST /v1/admin/dlq/{item_id}/descartar`.

    Item de outro tenant, de outro consumidor (quando `consumidor_id` vem) ou inexistente dão o **mesmo** 409, sem
    nada do item no corpo.
    """
    try:
        item = await dlq_service.preparar_replay(
            db, tenant_id=tenant_id, item_id=item_id, consumidor_id=consumidor_id
        )
    except dlq_service.ErroDLQ as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if (reenfileirar := REENFILEIRAR.get(item.fila)) is not None:
        try:
            await reenfileirar(db, item)
        except webhook_service.ErroWebhook as exc:
            await db.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    # Ação de plataforma atravessa tenant: sem trilha persistida, "quem reprocessou" só existe em log,
    # que rotaciona. A tabela de auditoria é append-only por trigger — é o lugar certo.
    await auditoria.registrar(
        db,
        acao="dlq.replay",
        recurso_tipo="dlq_item",
        recurso_id=str(item.id),
        tenant_id=tenant_id,
        ator=ator,
        resultado=str(item.status),
        consumidor_id=item.consumidor_id,
    )
    await db.commit()
    return _item_out(item)


class MotivoDoDescarte(enum.StrEnum):
    """Lista fechada: o motivo fica na trilha, que não se apaga, e texto livre poderia levar dado pessoal."""

    JA_ENTREGUE = "ja_entregue"
    ENTREGA_APAGADA = "entrega_apagada"
    VINCULO_REVOGADO = "vinculo_revogado"
    DESTINO_DESATIVADO = "destino_desativado"
    REFEITO_NA_ORIGEM = "refeito_na_origem"
    SEM_EFEITO = "sem_efeito"


class DescartarDlqIn(Estrito):
    motivo: MotivoDoDescarte = Field(
        ...,
        description="Por que o trabalho não será refeito. Declarado por quem encerra; vai para a trilha de auditoria",
    )


@router.post(
    "/dlq/{item_id}/descartar",
    summary="Encerra um item da DLQ sem refazer o trabalho, com motivo",
    responses={409: {"description": "Item inexistente neste tenant, ou já encerrado"}},
)
async def descartar_dlq(
    item_id: uuid.UUID,
    tenant_id: uuid.UUID,
    corpo: DescartarDlqIn,
    consumidor_id: uuid.UUID | None = Query(
        default=None, description="Como no replay: informado, o item precisa ser dele"
    ),
    ator: str = Depends(exigir_admin),
    db: AsyncSession = Depends(get_session),
) -> dict:
    """A saída do item que o replay recusa (aviso já entregue, entrega apagada, vínculo revogado) ou que não vale refazer.

    Vale para qualquer fila. Nada é enviado e a entrega não muda. Item encerrado não volta: `409`, igual para o de outro
    tenant e para o inexistente.
    """
    try:
        item = await dlq_service.descartar(
            db, tenant_id=tenant_id, item_id=item_id, consumidor_id=consumidor_id
        )
    except dlq_service.ErroDLQ as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    await auditoria.registrar(
        db,
        acao="dlq.descartar",
        recurso_tipo="dlq_item",
        recurso_id=str(item.id),
        tenant_id=tenant_id,
        ator=ator,
        resultado=str(item.status),
        detalhe={"motivo": corpo.motivo.value},
        consumidor_id=item.consumidor_id,
    )
    await db.commit()
    return _item_out(item)


@router.get(
    "/auditoria/integridade",
    dependencies=[Depends(exigir_admin)],
    summary="Confere a trilha de auditoria encadeada e aponta o primeiro elo quebrado (ADR 0041)",
)
async def integridade_da_auditoria(
    cadeia_id: uuid.UUID | None = Query(
        default=None,
        description="Só esta cadeia (o `tenant_id`; eventos sem tenant estão na cadeia de UUID nulo)",
    ),
    db: AsyncSession = Depends(get_session),
) -> dict:
    """Recalcula o HMAC de cada elo e confere sequência, encadeamento, cabeça e o marco das linhas antigas.

    Operação de plataforma: atravessa tenants e por isso exige a chave de admin. Só lê. O `ultimo_hash` de cada
    cadeia no corpo é o valor a guardar fora do banco para detectar, depois, cauda apagada com cabeça acertada.
    """
    relatorio = await auditoria_cadeia.verificar(db, cadeia_id=cadeia_id)
    return relatorio.para_dict()


async def _empresa_administrada(
    db: AsyncSession, operador: Operador, tenant_id: uuid.UUID
) -> Reconferir | None:
    """A empresa está no alcance de quem pede? Devolve o que conferir de novo com ela travada: o alcance e a própria chave de
    serviço. Nulo para a plataforma, que alcança todas."""
    servico_id = operador.servico_id
    if servico_id is None:
        return None
    await _no_alcance(db, tenant_id, servico_id, travar=False)

    async def reconferir() -> None:
        await _no_alcance(db, tenant_id, servico_id, travar=True)
        await operador.reconferir()

    return reconferir


async def _no_alcance(
    db: AsyncSession, tenant_id: uuid.UUID, servico_id: uuid.UUID, *, travar: bool
) -> None:
    try:
        await consumidores.tenant_administrado(db, tenant_id, servico_id=servico_id, travar=travar)
    except consumidores.RecursoNaoEncontrado as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/tenants/{tenant_id}/revogar-chave",
    response_model=AcessoRevogadoOut,
    summary="Revoga todas as chaves de um tenant e, se pedido, os vínculos dele (operação de plataforma)",
)
async def revogar_chave_do_tenant(
    tenant_id: uuid.UUID,
    encerrar_vinculos: bool = Query(
        default=False,
        description="Encerra também as autorizações a outros consumidores. Sem isso, elas continuam valendo",
    ),
    operador: Operador = Depends(exigir_operador_ou_servico),
    db: AsyncSession = Depends(get_session),
) -> AcessoRevogadoOut:
    """Mata as chaves da empresa sem emitir outra (adendo §5), diante de vazamento ou desligamento.

    Caem na mesma transação a principal, as anteriores em sobreposição e **todas** as adicionais. Nenhuma chave da empresa
    vale até que a plataforma ou o consumidor dono emita outra; para impedir também o dono, suspenda o consumidor.

    **O vínculo não cai sozinho:** é a credencial de outro consumidor, que continua acessando a empresa. A resposta lista
    os que seguem ativos, e `encerrar_vinculos=true` os encerra junto. Repetir com o parâmetro encerra os que ficaram.

    **O corte vale na hora, com qualquer volume de uso:** é confirmado antes do registro na trilha, e nenhum pedido que chegue
    depois da resposta é aceito. O que já tinha sido aceito termina, menos o lote: as linhas que ele ainda não emitiu param. Se
    a trilha não responder a tempo, `registro_pendente` vem verdadeiro (também na lista de chaves da empresa); repetir completa o registro sem duplicar.

    `404` quando o admin não está habilitado (ADR 0001: quem não deve saber que a rota existe não
    descobre pelo código de erro).
    """
    from app.tenants import revogacao
    from app.tenants import service as tenant_service

    reconferir = await _empresa_administrada(db, operador, tenant_id)
    try:
        feito = await consumidores.revogar_acesso(
            db,
            tenant_id,
            ator=operador.ator,
            encerrar_vinculos=encerrar_vinculos,
            reconferir=reconferir,
        )
        await db.commit()
    except tenant_service.ErroDeTenant as exc:
        await db.rollback()
        raise HTTPException(status_code=404, detail="tenant não encontrado") from exc
    registrado = await revogacao.registrar_a_parte(tenant_id)
    vinculos = [VinculoOut.model_validate(vinculo) for vinculo, _slug in feito.vinculos]
    for saida, (_vinculo, slug) in zip(vinculos, feito.vinculos, strict=True):
        saida.consumidor = slug
    return AcessoRevogadoOut(
        tenant_id=tenant_id,
        chaves_encerradas=feito.chaves_encerradas,
        vinculos_encerrados=vinculos if encerrar_vinculos else [],
        vinculos_ativos=[] if encerrar_vinculos else vinculos,
        lotes_interrompidos=feito.lotes_interrompidos,
        producao_retirada=feito.producao_retirada,
        registro_pendente=not registrado,
    )


@router.post(
    "/tenants/{tenant_id}/chave",
    response_model=ChaveEmitidaOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(resposta_com_segredo)],
    summary="Emite uma API key nova para um tenant que já existe (operação de plataforma)",
    responses={404: {"description": "Tenant inexistente, ou administração desligada"}},
)
async def emitir_chave_do_tenant(
    tenant_id: uuid.UUID,
    corpo: EmitirChaveIn,
    operador: Operador = Depends(exigir_operador_ou_servico),
    db: AsyncSession = Depends(get_session),
) -> ChaveEmitidaOut:
    """A saída de quem não consegue mais trocar a própria chave: vencida, revogada, ou sem o escopo de que precisa.

    A anterior deixa de valer na hora e a nova aparece só nesta resposta. O escopo `producao` não basta para emitir em
    produção: o modelo ainda precisa estar habilitado (`PUT /v1/admin/tenants/{tenant_id}/producao`).

    A chave de serviço só dá `leitura`, `emissao`, `eventos` e `recebidos`. Se a chave em vigor tem `producao`, ela precisa de
    `confirmar_perda_de_producao`: a empresa para de emitir em produção até a plataforma dar outra chave.
    """
    from app.tenants import service as tenant_service

    reconferir = await _empresa_administrada(db, operador, tenant_id)
    if reconferir is not None:
        servicos.exigir_escopos(corpo.escopos, ESCOPOS_DA_EMPRESA)
    try:
        feita = await tenant_service.emitir_chave(
            db,
            tenant_id,
            ator=operador.ator,
            dias_validade=corpo.dias_validade,
            escopos=None if corpo.escopos is None else [str(e) for e in corpo.escopos],
            origem=operador.origem,
            reconferir=reconferir,
            confirmar_perda_de_producao=reconferir is None or corpo.confirmar_perda_de_producao,
        )
    except tenant_service.ErroDeTenant as exc:
        raise HTTPException(status_code=404, detail="tenant não encontrado") from exc
    await db.commit()
    return ChaveEmitidaOut(
        tenant_id=feita.tenant.id,
        api_key=feita.chave,
        api_key_prefix=feita.tenant.api_key_prefix,
        api_key_expira_em=feita.tenant.api_key_expira_em,
        api_key_escopos=feita.tenant.api_key_escopos,
        producao_retirada=feita.producao_retirada,
    )


class ProducaoIn(Estrito):
    """Modelos com produção habilitada (ONB-070). Lista vazia desliga a produção.

    Vale para toda transmissão com efeito fiscal em produção, no `/v1` e no `/v2`: emissão, eventos,
    cancelamento, inutilização, contingência (EPEC, transmissão posterior) e manifestação. `nfe`, `nfce`,
    `cte`, `cteos`, `mdfe`, `nf3e` e `dce` para os documentos da SEFAZ; `nfse-nacional`/`nfse-municipal` para a NFS-e
    (`/v1/emissoes`, integrações, lotes, cancelamento e eventos); `integra-contador` para toda chamada ao
    Integra Contador real (`ambiente=producao` em `/v1/integra-contador`; ADR 0042). Sem o modelo aqui, a produção dele é recusada
    com `AMBIENTE_PRODUCAO_NAO_HABILITADO` antes de reservar número, abrir o certificado ou conectar.
    """

    modelos: list[ModeloHabilitavel] = Field(max_length=len(MODELOS_HABILITAVEIS))


@router.put(
    "/tenants/{tenant_id}/producao",
    summary="Habilita (ou desliga) a produção por modelo para um tenant (operador): contrato v2 e NFS-e",
)
async def habilitar_producao(
    tenant_id: uuid.UUID,
    corpo: ProducaoIn,
    ator: str = Depends(exigir_admin),
    db: AsyncSession = Depends(get_session),
) -> dict:
    """Ato do dono (ONB-070), executado pelo operador. Não basta: a chave do tenant ainda precisa do escopo
    `producao` (ONB-074; `POST /v1/admin/tenants/{tenant_id}/chave` se a atual não tem), e o v2 só transmite produção depois da homologação real (ONB-106). Para a NFS-e
    (`nfse-nacional`, `nfse-municipal`) as duas chaves bastam."""
    from app.db.models.tenant import Tenant

    tenant = await db.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="tenant não encontrado")
    tenant.producao_modelos = sorted(set(corpo.modelos)) or None
    await auditoria.registrar(
        db,
        acao="tenant.producao",
        recurso_tipo="tenant",
        recurso_id=str(tenant_id),
        tenant_id=tenant_id,
        ator=ator,
        resultado=",".join(tenant.producao_modelos or []) or "nenhum",
    )
    await db.commit()
    return {"tenant_id": str(tenant_id), "producao_modelos": tenant.producao_modelos or []}


class PapeisDCeIn(Estrito):
    """Papéis em que o tenant assina DC-e (ONB-181; Manual DC-e, Anexo III v1.10, §§1.2 a 1.4).

    - `marketplace` e `transportadora`: assina pelos clientes dele, não contribuintes do ICMS;
    - `emissao_propria`: assina a própria DC-e, com CNPJ de não contribuinte.

    A transportadora precisa estar habilitada a emitir CT-e no Cadastro Centralizado de Contribuinte (§1.4; D13-30,
    rejeição 266): confira antes de declarar. Lista vazia recusa toda DC-e do tenant; `null` volta a não declarado.
    """

    papeis: list[PapelDCe] | None = Field(max_length=3)


@router.put(
    "/tenants/{tenant_id}/papeis-dce",
    summary="Declara em que papéis o tenant emite DC-e (operador); sai em GET /v2/capacidades e vale na emissão",
)
async def declarar_papeis_dce(
    tenant_id: uuid.UUID,
    corpo: PapeisDCeIn,
    ator: str = Depends(exigir_admin),
    db: AsyncSession = Depends(get_session),
) -> dict:
    """O manual não exige credenciamento formal: o papel é declaração do operador, não consulta ao fisco."""
    from app.db.models.tenant import Tenant

    tenant = await db.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(status_code=404, detail="tenant não encontrado")
    tenant.papeis_dce = None if corpo.papeis is None else sorted(set(corpo.papeis))
    await auditoria.registrar(
        db,
        acao="tenant.papeis_dce",
        recurso_tipo="tenant",
        recurso_id=str(tenant_id),
        tenant_id=tenant_id,
        ator=ator,
        resultado="nao_declarado"
        if tenant.papeis_dce is None
        else ",".join(tenant.papeis_dce) or "nenhum",
    )
    await db.commit()
    return {"tenant_id": str(tenant_id), "papeis": tenant.papeis_dce}
