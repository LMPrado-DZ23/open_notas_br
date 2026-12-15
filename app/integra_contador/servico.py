"""Operações do Integra Contador com o banco: credencial do cofre, travas, idempotência, prova e reconciliação.

Ciclo de uma escrita (`/Declarar` ou `/Emitir`), ADR 0018 item 5:

1. **sob trava** da chave de idempotência e do par (contribuinte, período): chave repetida com o mesmo corpo
   devolve a operação gravada; com outro corpo é `IDEMPOTENCIA_CONFLITO`; operação sem desfecho do mesmo
   contribuinte e período é `INTEGRA_CONTADOR_OPERACAO_EM_ABERTO`. A linha nasce `enviando` e é commitada
   **antes** de qualquer chamada;
2. leitura do índice do período (`CONSDECLARACAO13`): os números de declaração e DAS que a Receita já tem ficam em
   `antes` e decidem se a entrega é original ou retificadora;
3. o envio. O desfecho é gravado relendo a linha **com trava** (`reler_linha_com_trava`): se a reconciliação já
   decidiu enquanto a resposta viajava, o que ela gravou fica. Recusa → `recusada`; não saiu → `nao_enviada`
   (repetir a mesma chave envia de novo); resposta perdida → `indeterminada`;
4. `indeterminada` só sai pela **consulta** (`reconciliar`): número novo no índice do período = concluída, com a
   prova lida da Receita; nenhum número novo = `nao_enviada`. Nunca reenvia às cegas.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, Literal

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import auditoria
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings
from app.core.idempotencia import travar
from app.core.transmissao import exigir_producao_habilitada
from app.core.vault import ErroDeCriptografia, obter_cofre
from app.db.documento_travado import reler_linha_com_trava
from app.db.models.enums import AmbienteFiscal
from app.db.models.integra_contador import CredencialIntegraContador, OperacaoIntegraContador
from app.db.models.tenant import Tenant
from app.integra_contador import catalogo, pgdasd
from app.integra_contador.cliente import (
    ClienteIntegraContador,
    Credencial,
    ErroIntegra,
    Identificacao,
    Inacessivel,
    RecusaDefinitiva,
    Resposta,
    ResultadoIndeterminado,
)
from app.integra_contador.simulador import SimuladorIntegraContador
from app.nfe.transporte_tenant import certificado_para_conexao, contexto_tls

Ambiente = Literal["simulacao", "producao"]
#: Slug em `tenant.producao_modelos` que habilita chamada ao Integra Contador real.
MODELO_PRODUCAO: Final = "integra-contador"
OPERACAO_CERTIFICADO: Final = "integra_contador"
ABERTAS: Final = ("enviando", "indeterminada")
#: Mensagens do PGDAS-D que dizem "não há declaração no período" (`MSG_ISN_005` e `MSG_ISN_027`).
SEM_DECLARACAO: Final = ("MSG_ISN_005", "MSG_ISN_027")


def aad(tenant_id: uuid.UUID, contratante: str) -> bytes:
    return f"integra-contador:{tenant_id}:{contratante}".encode()


def selar_credencial(
    settings: Settings, tenant_id: uuid.UUID, contratante: str, chave: str, segredo: str
) -> bytes:
    conteudo = json.dumps({"consumer_key": chave, "consumer_secret": segredo}).encode()
    return obter_cofre(settings).selar(conteudo, aad=aad(tenant_id, contratante))


async def credencial_do_tenant(db: AsyncSession, tenant: Tenant, settings: Settings) -> Credencial:
    registro = await db.scalar(
        select(CredencialIntegraContador).where(CredencialIntegraContador.tenant_id == tenant.id)
    )
    if registro is None:
        raise ErroDeCliente(CodigoErro.INTEGRA_CONTADOR_CREDENCIAL_AUSENTE)
    try:
        aberto = json.loads(
            obter_cofre(settings).abrir(
                registro.credencial_selada, aad=aad(tenant.id, registro.contratante_cnpj)
            )
        )
    except ErroDeCriptografia as exc:
        raise ErroDeCliente(CodigoErro.INTEGRA_CONTADOR_CREDENCIAL_ILEGIVEL) from exc
    return Credencial(registro.contratante_cnpj, aberto["consumer_key"], aberto["consumer_secret"])


# -- transporte ---------------------------------------------------------------------------------------------------

FabricaTransporte = Callable[
    [AsyncSession, Tenant, Credencial, Settings], Awaitable[httpx.AsyncBaseTransport]
]

#: Um simulador por tenant e credencial, vivo enquanto o processo viver (é estado de teste, não de produção).
_SIMULADORES: dict[tuple[uuid.UUID, str], SimuladorIntegraContador] = {}


def simulador_do_tenant(tenant_id: uuid.UUID, credencial: Credencial) -> SimuladorIntegraContador:
    """No `ambiente=simulacao` o contratante tem procuração de todo contribuinte (no real, D36)."""
    chave = (tenant_id, credencial.chave_do_cache())
    if chave not in _SIMULADORES:
        _SIMULADORES[chave] = SimuladorIntegraContador(
            consumer_key=credencial.consumer_key,
            consumer_secret=credencial.consumer_secret,
            contratante=credencial.contratante,
            procuracao_universal=True,
        )
    return _SIMULADORES[chave]


async def transporte_real(
    db: AsyncSession, tenant: Tenant, credencial: Credencial, settings: Settings
) -> httpx.AsyncBaseTransport:
    """Transporte com o e-CNPJ do contratante em mTLS (guia rápido: o mesmo certificado da contratação).

    O CNPJ do certificado tem de ser o do contratante: o gerenciador recusa a diferença (`ICGERENCIADOR-016`) e o
    403 é cobrado, então a conferência é aqui, antes de abrir conexão.
    """
    certificado = await certificado_para_conexao(
        db, tenant.id, operacao=OPERACAO_CERTIFICADO, ambiente="producao", settings=settings
    )
    if certificado.cnpj != credencial.contratante:
        raise ErroDeCliente(CodigoErro.INTEGRA_CONTADOR_CONTRATANTE_DIVERGENTE)
    return httpx.AsyncHTTPTransport(verify=contexto_tls(certificado))


def exigir_ambiente(ambiente: Ambiente, tenant: Tenant, settings: Settings) -> None:
    if ambiente == "simulacao":
        if settings.is_production or not settings.simulacao_fiscal_habilitada:
            raise ErroDeCliente(CodigoErro.SIMULACAO_FISCAL_DESABILITADA)
        return
    exigir_producao_habilitada(tenant, modelo=MODELO_PRODUCAO, ambiente=AmbienteFiscal.PRODUCAO)


async def cliente_para(
    db: AsyncSession,
    tenant: Tenant,
    ambiente: Ambiente,
    settings: Settings,
    fabrica: FabricaTransporte,
) -> ClienteIntegraContador:
    """Cliente do tenant no ambiente pedido. Recusa sem credencial, sem habilitação ou sem simulação permitida."""
    exigir_ambiente(ambiente, tenant, settings)
    credencial = await credencial_do_tenant(db, tenant, settings)
    if ambiente == "simulacao":
        transporte: httpx.AsyncBaseTransport = simulador_do_tenant(
            tenant.id, credencial
        ).transporte()
    else:
        transporte = await fabrica(db, tenant, credencial, settings)
    return ClienteIntegraContador(credencial, transporte=transporte)


# -- erros ----------------------------------------------------------------------------------------------------


def _mensagens(erro: ErroIntegra) -> list[dict[str, str]]:
    return [{"codigo": m.codigo, "texto": m.texto} for m in erro.mensagens]


def erro_de_cliente(erro: ErroIntegra, **extras: Any) -> ErroDeCliente:
    return ErroDeCliente(
        erro.codigo,
        detalhe=erro.detalhe,
        http_status_serpro=erro.http_status,
        mensagens=_mensagens(erro),
        **extras,
    )


async def ler(
    cliente: ClienteIntegraContador,
    servico: catalogo.Servico,
    contribuinte: str,
    dados: dict[str, Any],
) -> Resposta:
    """Leitura simples: o erro do conector vira o erro do catálogo."""
    try:
        return await cliente.chamar(servico, contribuinte=Identificacao(contribuinte), dados=dados)
    except ErroIntegra as erro:
        raise erro_de_cliente(erro) from erro


async def _indice(
    cliente: ClienteIntegraContador, contribuinte: str, periodo: str
) -> dict[str, list[str]]:
    """Declarações e DAS que a Receita já tem no período; "não há declaração" é índice vazio."""
    try:
        resposta = await cliente.chamar(
            catalogo.CONSULTAR_DECLARACOES,
            contribuinte=Identificacao(contribuinte),
            dados={"periodoApuracao": periodo},
        )
    except RecusaDefinitiva as erro:
        if any(m.codigo.endswith(SEM_DECLARACAO) for m in erro.mensagens):
            return {"declaracoes": [], "das": []}
        raise
    declaracoes, das = pgdasd.numeros_do_indice(resposta.dados)
    return {"declaracoes": sorted(declaracoes), "das": sorted(das)}


# -- escrita --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PedidoDeEscrita:
    ambiente: Ambiente
    chave: str
    hash_pedido: str
    servico: catalogo.Servico
    contribuinte: str
    periodo: str | None
    dados: dict[str, Any]
    #: Só a entrega: "original" exige período sem declaração; "retificadora", com.
    tipo_declaracao: Literal["original", "retificadora"] | None = None
    confirmado: bool = False


def _agora() -> datetime:
    return datetime.now(UTC)


async def _travar_e_registrar(
    db: AsyncSession, tenant: Tenant, pedido: PedidoDeEscrita
) -> tuple[OperacaoIntegraContador, bool]:
    """Operação desta chave (nova ou existente) e se é para enviar agora."""
    await travar(db, tenant.id, f"integra-contador:{pedido.chave}")
    existente = await db.scalar(
        select(OperacaoIntegraContador).where(
            OperacaoIntegraContador.tenant_id == tenant.id,
            OperacaoIntegraContador.chave_idempotencia == pedido.chave,
        )
    )
    if existente is not None:
        if existente.hash_pedido != pedido.hash_pedido:
            raise ErroDeCliente(
                CodigoErro.IDEMPOTENCIA_CONFLITO,
                detalhe="esta `Idempotency-Key` já foi usada com outro corpo",
                operacao_id=str(existente.id),
            )
        if existente.situacao != "nao_enviada":
            return existente, False
    await travar(db, tenant.id, f"integra-contador:{pedido.contribuinte}:{pedido.periodo}")
    aberta = await db.scalar(
        select(OperacaoIntegraContador).where(
            OperacaoIntegraContador.tenant_id == tenant.id,
            OperacaoIntegraContador.contribuinte == pedido.contribuinte,
            OperacaoIntegraContador.periodo_apuracao == pedido.periodo,
            OperacaoIntegraContador.situacao.in_(ABERTAS),
        )
    )
    if aberta is not None:
        raise ErroDeCliente(
            CodigoErro.INTEGRA_CONTADOR_OPERACAO_EM_ABERTO, operacao_id=str(aberta.id)
        )
    operacao = existente or OperacaoIntegraContador(
        tenant_id=tenant.id,
        chave_idempotencia=pedido.chave,
        hash_pedido=pedido.hash_pedido,
        ambiente=pedido.ambiente,
        id_servico=pedido.servico.id_servico,
        contribuinte=pedido.contribuinte,
        periodo_apuracao=pedido.periodo,
        pedido=json.loads(json.dumps(pedido.dados, default=str)),
        antes={},
    )
    operacao.situacao = "enviando"
    if pedido.confirmado:
        operacao.confirmado_por = tenant.api_key_prefix
        operacao.confirmado_em = _agora()
    db.add(operacao)
    await auditoria.registrar(
        db,
        acao=f"integra_contador.{pedido.servico.id_servico.lower()}",
        recurso_tipo="integra_contador_operacao",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=pedido.chave,
        resultado="enviando",
        detalhe={"ambiente": pedido.ambiente},
    )
    await db.commit()
    return operacao, True


async def _gravar(
    db: AsyncSession,
    tenant: Tenant,
    operacao_id: uuid.UUID,
    atualizar: Callable[[OperacaoIntegraContador], None],
) -> OperacaoIntegraContador:
    """Relê com trava e só muda o que ainda está aberto: a reconciliação pode ter decidido antes."""
    linha = await reler_linha_com_trava(
        db, OperacaoIntegraContador, tenant.id, OperacaoIntegraContador.id == operacao_id
    )
    assert linha is not None  # a linha é do tenant e nunca é apagada pelo fluxo
    if linha.situacao in ABERTAS:
        atualizar(linha)
    await db.commit()
    return linha


def _desfecho(situacao: str, erro: ErroIntegra) -> Callable[[OperacaoIntegraContador], None]:
    def aplicar(linha: OperacaoIntegraContador) -> None:
        linha.situacao = situacao
        linha.codigo_erro = erro.codigo.value
        linha.http_status = erro.http_status
        linha.mensagens = _mensagens(erro)

    return aplicar


def _concluir(
    resposta: Resposta, servico: catalogo.Servico
) -> Callable[[OperacaoIntegraContador], None]:
    def aplicar(linha: OperacaoIntegraContador) -> None:
        linha.situacao = "concluida"
        linha.http_status = resposta.http_status
        linha.codigo_erro = None
        linha.mensagens = [{"codigo": m.codigo, "texto": m.texto} for m in resposta.mensagens]
        linha.resposta = resposta.corpo
        linha.resposta_sha256 = resposta.corpo_sha256
        linha.concluido_em = _agora()
        if servico is catalogo.TRANSMITIR_DECLARACAO:
            linha.numero_declaracao = str(resposta.dados["idDeclaracao"])
        else:
            linha.numero_das = pgdasd.numero_do_das(resposta.dados)

    return aplicar


async def escrever(
    db: AsyncSession, tenant: Tenant, cliente: ClienteIntegraContador, pedido: PedidoDeEscrita
) -> OperacaoIntegraContador:
    """Executa (ou devolve, se já executada) a escrita da chave. Erro do Serpro sobe já como `ErroDeCliente`."""
    operacao, enviar = await _travar_e_registrar(db, tenant, pedido)
    if not enviar:
        return operacao
    operacao_id = operacao.id
    try:
        antes = (
            await _indice(cliente, pedido.contribuinte, pedido.periodo) if pedido.periodo else {}
        )
    except ErroIntegra as erro:
        await _gravar(db, tenant, operacao_id, _desfecho("nao_enviada", erro))
        raise erro_de_cliente(erro, operacao_id=str(operacao_id)) from erro
    if pedido.tipo_declaracao is not None:
        esperado = "retificadora" if antes["declaracoes"] else "original"
        if esperado != pedido.tipo_declaracao:
            recusa = RecusaDefinitiva(
                CodigoErro.INTEGRA_CONTADOR_TIPO_DECLARACAO_DIVERGENTE,
                f"o período {pedido.periodo} pede declaração {esperado}",
            )
            await _gravar(db, tenant, operacao_id, _desfecho("recusada", recusa))
            raise erro_de_cliente(recusa, operacao_id=str(operacao_id), tipo_esperado=esperado)

    def guardar_antes(linha: OperacaoIntegraContador) -> None:
        linha.antes = antes

    await _gravar(db, tenant, operacao_id, guardar_antes)
    try:
        resposta = await cliente.chamar(
            pedido.servico, contribuinte=Identificacao(pedido.contribuinte), dados=pedido.dados
        )
    except ErroIntegra as erro:
        situacao = {
            RecusaDefinitiva: "recusada",
            Inacessivel: "nao_enviada",
            ResultadoIndeterminado: "indeterminada",
        }[type(erro)]
        await _gravar(db, tenant, operacao_id, _desfecho(situacao, erro))
        raise erro_de_cliente(erro, operacao_id=str(operacao_id)) from erro
    return await _gravar(db, tenant, operacao_id, _concluir(resposta, pedido.servico))


async def operacao_do_tenant(
    db: AsyncSession, tenant: Tenant, operacao_id: uuid.UUID
) -> OperacaoIntegraContador:
    operacao = await db.scalar(
        select(OperacaoIntegraContador).where(
            OperacaoIntegraContador.tenant_id == tenant.id,
            OperacaoIntegraContador.id == operacao_id,
        )
    )
    if operacao is None:
        raise ErroDeCliente(CodigoErro.INTEGRA_CONTADOR_OPERACAO_NAO_ENCONTRADA)
    return operacao


async def reconciliar(
    db: AsyncSession,
    tenant: Tenant,
    cliente: ClienteIntegraContador,
    operacao: OperacaoIntegraContador,
    *,
    liberar_reenvio: bool = False,
) -> OperacaoIntegraContador:
    """Decide a operação sem desfecho pela consulta à Receita; nunca reenvia.

    Número novo no índice do período prova o envio: a operação conclui com a prova lida da Receita. A
    **ausência** não prova o contrário — a política de timeout (`F-IC-TIMEOUT`) avisa que "pode haver persistência
    tardia de dados na RFB" e manda reenviar "apenas se for confirmado que a solicitação não foi recebida". Sem
    número novo a operação continua aberta; só `liberar_reenvio=True`, decisão explícita de quem opera e auditada,
    a passa a `nao_enviada`, e só a partir de `indeterminada`: `enviando` pode ser a chamada original em andamento.
    """
    if operacao.situacao not in ABERTAS:
        return operacao
    if operacao.periodo_apuracao is None:
        raise ErroDeCliente(
            CodigoErro.INTEGRA_CONTADOR_RESULTADO_INDETERMINADO,
            detalhe=(
                "DAS de processo não tem consulta por período no Integra Contador: confira no Portal do "
                "Simples Nacional antes de pedir outro"
            ),
            operacao_id=str(operacao.id),
        )
    servico = next(s for s in catalogo.SERVICOS if s.id_servico == operacao.id_servico)
    declaracao = servico is catalogo.TRANSMITIR_DECLARACAO
    campo = "declaracoes" if declaracao else "das"
    try:
        agora = await _indice(cliente, operacao.contribuinte, operacao.periodo_apuracao)
        novos = sorted(set(agora[campo]) - set(operacao.antes.get(campo, [])))
        prova = None
        if novos:
            prova = await cliente.chamar(
                catalogo.CONSULTAR_DECLARACAO if declaracao else catalogo.CONSULTAR_EXTRATO_DAS,
                contribuinte=Identificacao(operacao.contribuinte),
                dados={"numeroDeclaracao" if declaracao else "numeroDas": novos[-1]},
            )
    except ErroIntegra as erro:
        raise erro_de_cliente(erro, operacao_id=str(operacao.id)) from erro

    enviando: list[bool] = []

    def decidir(linha: OperacaoIntegraContador) -> None:
        if prova is None:
            if liberar_reenvio and linha.situacao == "indeterminada":
                linha.situacao = "nao_enviada"
            elif liberar_reenvio:
                enviando.append(True)
            return
        linha.situacao = "concluida"
        linha.resposta = prova.corpo
        linha.resposta_sha256 = prova.corpo_sha256
        linha.concluido_em = _agora()
        if declaracao:
            linha.numero_declaracao = novos[-1]
        else:
            linha.numero_das = novos[-1]

    resultado = await _gravar(db, tenant, operacao.id, decidir)
    if enviando:
        raise ErroDeCliente(
            CodigoErro.INTEGRA_CONTADOR_OPERACAO_EM_ABERTO,
            detalhe=(
                "a operação ainda está enviando (a chamada original pode estar em andamento): o reenvio não "
                "pode ser liberado"
            ),
            operacao_id=str(operacao.id),
        )
    liberada = liberar_reenvio and resultado.situacao == "nao_enviada"
    await auditoria.registrar(
        db,
        acao="integra_contador.liberar_reenvio" if liberada else "integra_contador.reconciliar",
        recurso_tipo="integra_contador_operacao",
        ator=tenant.api_key_prefix,
        tenant_id=tenant.id,
        recurso_id=resultado.chave_idempotencia,
        resultado=resultado.situacao,
    )
    await db.commit()
    return resultado


__all__ = [
    "MODELO_PRODUCAO",
    "PedidoDeEscrita",
    "cliente_para",
    "credencial_do_tenant",
    "escrever",
    "ler",
    "operacao_do_tenant",
    "reconciliar",
    "selar_credencial",
    "transporte_real",
]
