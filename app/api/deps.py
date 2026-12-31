"""Dependências HTTP: sessão de banco, tenant autenticado e acesso administrativo.

Autenticação por API key no header `X-API-Key`. O tenant resolvido é a **única**
fonte de `tenant_id` usada pelas rotas — nenhuma rota aceita `tenant_id` vindo do
corpo ou da query, porque isso permitiria a um tenant operar sobre outro.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Depends, Header, HTTPException, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.consumidores import contexto as contexto_consumidor
from app.consumidores import cota as cota_consumidor
from app.consumidores import criacao
from app.consumidores import service as consumidor_service
from app.contrato_v2 import marca_simulada
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.core.security import hash_api_key
from app.db.empresa_travada import travar_empresa
from app.db.models.consumidor import Consumidor, StatusConsumidor, VinculoConsumidor
from app.db.models.enums import StatusTenant
from app.db.models.tenant import ChaveDeTenant, Tenant
from app.db.session import get_session
from app.tenants import chaves as chaves_da_empresa
from app.tenants import repository as tenant_repo
from app.tenants import service as tenant_service
from app.tenants.service import (
    CredencialExpirada,
    CredencialInvalida,
    CredencialRevogada,
    TenantSuspenso,
)

logger = logging.getLogger(__name__)

HTTP_401 = 401
HTTP_403 = 403
HTTP_503 = 503

#: Métodos que só leem. Tudo o mais é tratado como escrita.
METODOS_DE_LEITURA = frozenset({"GET", "HEAD", "OPTIONS"})
#: Escritas que aceitam, além de `emissao`, um escopo mais estreito (ONB-074): uma chave só de `eventos`
#: pede cancelamento e carta de correção sem poder emitir; uma só de `recebidos` manifesta e busca DF-e.
ESCOPOS_ALTERNATIVOS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^/v2/[^/]+/documentos/[^/]+/eventos(/.*)?$"), "eventos"),
    (re.compile(r"^/v1/nfe/[^/]+/manifestar$"), "recebidos"),
    (re.compile(r"^/v1/nfe/dfe/consultar$"), "recebidos"),
    (re.compile(r"^/v2/recebidos/(sincronizar|configurar)$"), "recebidos"),
    (re.compile(r"^/v2/recebidos/[^/]+/manifestacao$"), "recebidos"),
    # Exportação em lote (ADR 0025): o acesso delegado do contador pede e cancela com `exportacao`, sem `emissao`.
    (re.compile(r"^/v1/exportacoes(/[^/]+)?$"), "exportacao"),
)


def escopos_aceitos(metodo: str, caminho: str) -> tuple[str, ...]:
    """Escopos que autorizam o método no caminho; qualquer um deles basta (§75, ONB-074).

    `GET`/`HEAD`/`OPTIONS` pedem `leitura`; o resto pede `emissao` ou, nas escritas de `ESCOPOS_ALTERNATIVOS`, o
    escopo mais estreito da rota. É a regra de `_exigir_escopo`, exposta para quem precisa saber **antes** de
    chamar a rota (o servidor MCP mostra a cada credencial só as ferramentas que ela pode usar).
    """
    if metodo.upper() in METODOS_DE_LEITURA:
        return ("leitura",)
    alternativo = next((e for padrao, e in ESCOPOS_ALTERNATIVOS if padrao.match(caminho)), None)
    return ("emissao",) if alternativo is None else ("emissao", alternativo)


def escopo_permite(escopos: list[str] | tuple[str, ...] | None, metodo: str, caminho: str) -> bool:
    """A credencial com estes escopos passa pela checagem de escopo da rota? `None` = chave sem restrição."""
    return escopos is None or any(e in escopos for e in escopos_aceitos(metodo, caminho))


def _exigir_escopo(tenant: Tenant, metodo: str, caminho: str = "") -> None:
    """Aplica o escopo da chave ao método HTTP (§75).

    Regra: `GET`/`HEAD`/`OPTIONS` exigem `leitura`; o resto exige `emissao`. É grosseiro de
    propósito — escopo por rota exigiria anotar 60 handlers e manter essa anotação sincronizada, e o
    ganho sobre leitura/escrita não paga o risco de uma rota esquecida ficar sem exigência.

    **`api_key_escopos = None` significa sem restrição.** É o que mantém as chaves já emitidas
    funcionando: tratar ausência como "nenhum escopo" transformaria a migração em negação de acesso
    geral.
    """
    escopos = tenant.api_key_escopos
    if escopos is None or escopo_permite(escopos, metodo, caminho):
        return
    exigido = escopos_aceitos(metodo, caminho)[0]
    raise ErroDeCliente(
        CodigoErro.ESCOPO_INSUFICIENTE,
        detalhe=(
            f"a chave não tem o escopo `{exigido}`. "
            f"Escopos desta chave: {', '.join(sorted(escopos)) or 'nenhum'}"
        ),
        escopo_exigido=exigido,
        escopos=sorted(escopos),
    )


#: Rotas que administram o tenant — credencial, cofre, webhook, configuração. São do **dono**: uma
#: credencial de vínculo (outro consumidor) opera documentos com o certificado e a numeração do tenant, mas não
#: troca a chave do dono, não lê nem grava cofre, não muda para onde vão os webhooks e não autoriza um terceiro
#: (ADR 0015). Lista de bloqueio por prefixo: rota nova debaixo destes caminhos já nasce protegida.
#: `/v1/me` inteiro (inclusive o `GET /v1/me`, que mostra o webhook do dono), a situação da credencial de frete
#: e as visões de administração de RBAC. A classificação de cada rota com chave de tenant está no inventário
#: `tests/test_consumidores_vinculo.py::TestInventarioDoVinculado`, que falha para rota nova sem decisão.
ROTAS_SO_DO_DONO: tuple[re.Pattern[str], ...] = (
    re.compile(r"^/v1/me(/|$)"),
    re.compile(r"^/v1/admin/"),
    re.compile(r"^/v1/credenciais-municipais(/|$)"),
    re.compile(r"^/v1/fretes/(oauth|credencial|status)(/|$)"),
    re.compile(r"^/v2/nfce/credenciais(/|$)"),
    re.compile(r"^/v2/transportador/credenciais(/|$)"),
    re.compile(r"^/v2/webhooks(/|$)"),
    # NSU inicial da distribuição DF-e: informado errado, faz pular documentos.
    re.compile(r"^/v2/recebidos/configurar$"),
    # Integra Contador (ADR 0042): credencial do contrato e atos perante a Receita em nome do contratante.
    re.compile(r"^/v1/integra-contador(/|$)"),
)


#: As únicas rotas de administração que uma chave adicional da empresa alcança, cada uma com escopo próprio, que ela só tem
#: se foi pedido na criação. Vale para a leitura também. Certificado, CSC, vínculo, troca de chave e o resto de
#: `ROTAS_SO_DO_DONO` ficam fora de qualquer chave adicional.
ESCOPOS_DE_ADMINISTRACAO: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^/v1/me/webhook(/|$)"), "webhook"),
    (re.compile(r"^/v2/webhooks(/|$)"), "webhook"),
    (re.compile(r"^/v1/me/config-fiscal$"), "cadastro_fiscal"),
)


#: Únicas rotas do **acesso delegado** (vínculo com `delegacao`, ADR 0025). Lista de permissão, não de bloqueio: rota
#: nova não abre para o contador sem decisão. Fora dela, o delegado não emite, não cancela, não transmite e não vê
#: certificado, CSC, credencial nem documento fora da exportação (que aplica documentos, direções e período dele).
ROTAS_DO_DELEGADO: tuple[re.Pattern[str], ...] = (re.compile(r"^/v1/exportacoes(/|$)"),)


async def consumidor_ativo(db: AsyncSession, consumidor_id: uuid.UUID) -> Consumidor:
    """O consumidor que vai agir, se ativo. Suspenso (ou inexistente) recusa como conta suspensa (ADR 0015).

    Vale para toda credencial que age por um consumidor: a chave do tenant age pelo dono, a de vínculo pelo
    vinculado, o token de pessoa pelo dono. Suspender o consumidor desliga **todas** as chaves dos tenants dele —
    antes elas continuavam valendo, e a suspensão só alcançava a credencial `nbc_`.
    """
    # Relido, aqui e na busca da chave adicional e do vínculo: na reconferência, a sessão devolveria o que leu na entrada.
    consumidor = await db.get(Consumidor, consumidor_id, populate_existing=True)
    # `consumidores.status` é texto e `StatusConsumidor` é `StrEnum`: o membro é igual ao valor gravado.
    if consumidor is None or consumidor.status != StatusConsumidor.ATIVO:
        raise TenantSuspenso("consumidor suspenso")
    return consumidor


async def _autenticar_chave_de_tenant(
    db: AsyncSession, chave: str
) -> tuple[Tenant, VinculoConsumidor | ChaveDeTenant | None, Consumidor]:
    """Chave principal do tenant, chave adicional dele ou credencial de vínculo de outro consumidor (ADR 0015).

    A principal é procurada primeiro, pelo caminho de sempre: quem já usa `X-API-Key` não passa por nada novo. Só a que não
    casa com nenhum tenant é procurada entre as adicionais e, depois, entre os vínculos **ativos**. Devolve também o
    consumidor que age (o dono, também na adicional, ou o vinculado), já conferido como ativo.
    """
    adicional: ChaveDeTenant | None = None
    vinculo: VinculoConsumidor | None = None
    try:
        tenant = await tenant_service.autenticar(db, chave)
    except CredencialInvalida:
        chave_hash = hash_api_key(chave)
        adicional = await chaves_da_empresa.por_hash(db, chave_hash)
        if adicional is None:
            vinculo = await consumidor_service.vinculo_por_hash(db, chave_hash)
        if adicional is None and vinculo is None:
            raise
    else:
        return tenant, None, await consumidor_ativo(db, tenant.consumidor_id)
    if adicional is not None:
        tenant = await _tenant_ativo(db, adicional.tenant_id)
        if adicional.expira_em is not None and adicional.expira_em <= datetime.now(UTC):
            raise CredencialExpirada("API key expirada")
        agir_com(tenant, escopos=adicional.escopos, prefixo=adicional.prefixo)
        return tenant, adicional, await consumidor_ativo(db, tenant.consumidor_id)
    # `vinculo_por_hash` só acha o que tem chave emitida, e só consumidor que existe emite.
    assert vinculo is not None and vinculo.consumidor_id is not None
    tenant = await _tenant_ativo(db, vinculo.tenant_id)
    consumidor = await consumidor_ativo(db, vinculo.consumidor_id)
    agir_com(tenant, escopos=vinculo.escopos, prefixo=vinculo.chave_prefixo)
    return tenant, vinculo, consumidor


async def _tenant_ativo(db: AsyncSession, tenant_id: uuid.UUID) -> Tenant:
    tenant = await tenant_repo.por_id(db, tenant_id)
    if tenant is None or tenant.status is not StatusTenant.ATIVO:
        raise TenantSuspenso("conta suspensa")
    return tenant


def agir_com(tenant: Tenant, *, escopos: list[str] | None, prefixo: str | None) -> None:
    """Escopo e identificação passam a ser os da credencial usada, **nesta requisição**.

    Toda checagem que lê `tenant.api_key_escopos` (método, transmissão, produção) e toda trilha que grava
    `tenant.api_key_prefix` como ator enxergam a credencial usada, e não a principal. `set_committed_value` muda o objeto
    em memória sem marcá-lo como alterado: nada disso é gravado na linha do tenant.
    """
    set_committed_value(tenant, "api_key_escopos", None if escopos is None else list(escopos))
    set_committed_value(tenant, "api_key_prefix", prefixo)


@dataclass(frozen=True, slots=True)
class Credencial:
    """Quem a chave é, sem segredo: o tenant em que age, o consumidor que age, os escopos e o prefixo (ator)."""

    tenant_id: uuid.UUID
    consumidor_id: uuid.UUID
    #: `None` = chave sem restrição de escopo (ver `_exigir_escopo`).
    escopos: tuple[str, ...] | None
    ator: str


async def credencial_da_chave(db: AsyncSession, chave: str) -> Credencial:
    """A credencial pela mesma autenticação de `tenant_atual`, sem contar uso nem aplicar escopo de rota.

    Para quem precisa dos escopos e da identidade da chave **além** da requisição que já a autenticou (o servidor
    MCP filtra as ferramentas e grava a trilha com o tenant e o consumidor). Levanta as mesmas exceções do serviço.
    """
    tenant, _, consumidor = await _autenticar_chave_de_tenant(db, chave)
    escopos = tenant.api_key_escopos
    return Credencial(
        tenant_id=tenant.id,
        consumidor_id=consumidor.id,
        escopos=None if escopos is None else tuple(escopos),
        ator=tenant.api_key_prefix,
    )


def _recusar_rota_do_dono(caminho: str) -> None:
    if any(padrao.match(caminho) for padrao in ROTAS_SO_DO_DONO):
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe=(
                "credencial de vínculo não administra o tenant (chave, cofre, webhook, configuração e "
                "procuração são do consumidor dono)"
            ),
        )


def _administra_com_escopo_proprio(chave: ChaveDeTenant, caminho: str) -> bool:
    """A chave adicional alcança esta rota de administração? `False` = rota de operação, que segue a regra do método."""
    if not any(padrao.match(caminho) for padrao in ROTAS_SO_DO_DONO):
        return False
    exigido = next((e for padrao, e in ESCOPOS_DE_ADMINISTRACAO if padrao.match(caminho)), None)
    escopos = chave.escopos or []
    if exigido is None:
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe=(
                "chave adicional não administra a empresa (chave, certificado, credencial e vínculo são da chave "
                "principal ou do consumidor dono)"
            ),
        )
    if exigido not in escopos:
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe=f"a chave adicional não tem o escopo `{exigido}`, que só entra quando pedido na criação dela",
            escopo_exigido=exigido,
            escopos=sorted(escopos),
        )
    return True


def _recusar_fora_da_delegacao(vinculo: VinculoConsumidor, caminho: str) -> None:
    if vinculo.delegacao is not None and not any(p.match(caminho) for p in ROTAS_DO_DELEGADO):
        raise ErroDeCliente(
            CodigoErro.ESCOPO_INSUFICIENTE,
            detalhe="acesso delegado só lê e exporta XML pelas rotas /v1/exportacoes",
        )


def vinculo_da_requisicao(request: Request) -> VinculoConsumidor | None:
    """Vínculo cuja credencial autenticou a requisição, ou `None` (chave do próprio tenant)."""
    vinculo = getattr(request.state, "vinculo", None)
    return vinculo if isinstance(vinculo, VinculoConsumidor) else None


def chave_adicional_da_requisicao(request: Request) -> ChaveDeTenant | None:
    """Chave adicional que autenticou a requisição, ou `None` (principal ou vínculo)."""
    chave = getattr(request.state, "chave_adicional", None)
    return chave if isinstance(chave, ChaveDeTenant) else None


async def marcar_consumidor(
    request: Request,
    db: AsyncSession,
    consumidor: Consumidor,
    tenant: Tenant | None,
    settings: Settings,
) -> None:
    """Grava o consumidor que agiu (estado da requisição, trilha e log), aplica a cota dele e soma a requisição
    ao relatório de uso.

    Ordem: contexto primeiro (a recusa por cota também sai no log com o consumidor), cota depois (requisição
    recusada não executa e não entra no uso), marca de simulação, contador por último: ele trava a linha do dia até o
    commit, e nada é lido com ela presa. O commit fecha só o contador: a autenticação é a
    primeira coisa da requisição, não há escrita de rota pendente na sessão. Contar antes da rota é deliberado —
    uso é requisição autenticada, com ou sem sucesso.
    """
    request.state.consumidor_id = consumidor.id
    # Ids, não objetos: a linha de log da requisição é escrita depois que a sessão fechou.
    tenant_id = tenant.id if tenant is not None else None
    request.state.tenant_id = tenant_id
    contexto_consumidor.definir(
        consumidor.id, tenant_id, tenant.consumidor_id if tenant is not None else None
    )
    await cota_consumidor.verificar(request, consumidor, settings)
    await marca_simulada.definir_da_requisicao(request, db, tenant_id)
    await consumidor_service.registrar_uso(db, consumidor.id, tenant_id, request.method)
    await db.commit()


def resposta_com_segredo(response: Response) -> None:
    """Dependência de toda rota que mostra chave ou segredo na resposta: nada no caminho deve guardá-la."""
    response.headers["Cache-Control"] = "no-store"


def registrar_tenant_autenticado(request: Request, tenant: Tenant) -> None:
    """Guarda o tenant já autenticado na requisição, para dependências que não autenticam por conta própria."""
    request.state.tenant_autenticado = tenant


def tenant_autenticado(request: Request) -> Tenant:
    """Tenant que **a rota** já autenticou (API key ou token), sem declarar header nenhum.

    Existe para a dependência de transporte: ela precisa do tenant para abrir o certificado, mas não pode
    escolher o esquema de autenticação — umas rotas usam `tenant_atual` (API key), outras `sujeito_atual`
    (token ou API key). Autenticar de novo aqui exigiria declarar os headers de um dos dois e quebraria o
    outro (e o contrato OpenAPI). A rota autentica primeiro; isto só lê o resultado.

    Sem tenant registrado é erro de programação (dependência declarada antes da autenticação), não do
    cliente: falha fechada, sem abrir certificado de ninguém.
    """
    tenant = getattr(request.state, "tenant_autenticado", None)
    if not isinstance(tenant, Tenant):
        raise RuntimeError("transporte pedido antes da autenticação da rota")
    return tenant


_QUEM_EMITE_OUTRA = (
    "peça outra a quem administra a empresa: o consumidor dono ou a administração da plataforma"
)


@contextmanager
def _recusa_da_credencial(request: Request) -> Iterator[None]:
    """401 ou 403 para a chave que não vale, com o que o portador precisa saber."""
    try:
        yield
    except TenantSuspenso as exc:
        raise HTTPException(status_code=HTTP_403, detail="conta suspensa") from exc
    except (CredencialInvalida, CredencialRevogada, CredencialExpirada) as exc:
        cota_consumidor.recusar_se_ip_esgotado(request)
        # O portador da chave precisa saber que ela foi revogada: sem isso ele insiste em retry
        # eterno com credencial morta. Não é pista para quem sonda — quem tem a chave já a tem.
        if isinstance(exc, CredencialRevogada):
            detalhe = f"credencial revogada; {_QUEM_EMITE_OUTRA}"
        elif isinstance(exc, CredencialExpirada):
            detalhe = f"credencial expirada; {_QUEM_EMITE_OUTRA}"
        else:
            detalhe = "credencial inválida — ver docs/integrations/README.md"
        raise HTTPException(
            status_code=HTTP_401, detail=detalhe, headers={"WWW-Authenticate": "ApiKey"}
        ) from exc


def _exigir_permissao_na_rota(
    request: Request, tenant: Tenant, outra: VinculoConsumidor | ChaveDeTenant | None
) -> None:
    """O que a credencial, já autenticada, pode nesta rota: o tipo dela, a delegação e o escopo.

    A entrada e a reconferência passam por aqui, para a segunda nunca aceitar o que a primeira recusaria.
    """
    # Id, não objeto: a recusa daqui em diante (escopo, cota) ainda responde se a referência já chegou (ONB-080).
    request.state.tenant_da_credencial = tenant.id
    administra = False
    if isinstance(outra, VinculoConsumidor):
        _recusar_rota_do_dono(request.url.path)
        _recusar_fora_da_delegacao(outra, request.url.path)
        request.state.vinculo = outra
    elif outra is not None:
        administra = _administra_com_escopo_proprio(outra, request.url.path)
        request.state.chave_adicional = outra
    if not administra:
        _exigir_escopo(tenant, request.method, request.url.path)


async def tenant_atual(
    request: Request,
    x_api_key: str | None = Header(
        default=None, alias="X-API-Key", description="API key do tenant"
    ),
    db: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Tenant:
    """Resolve o tenant dono da API key ou interrompe com 401/403/403 de escopo (e 429 da cota do consumidor)."""
    if not x_api_key:
        raise HTTPException(
            status_code=HTTP_401,
            detail="header X-API-Key ausente — ver docs/integrations/README.md",
            headers={"WWW-Authenticate": "ApiKey"},
        )
    with _recusa_da_credencial(request):
        tenant, outra, consumidor = await _autenticar_chave_de_tenant(db, x_api_key)
    try:
        _exigir_permissao_na_rota(request, tenant, outra)
        registrar_tenant_autenticado(request, tenant)
        await marcar_consumidor(request, db, consumidor, tenant, settings)
        return tenant
    except (ErroDeCliente, cota_consumidor.LimiteDoConsumidor):
        # Recusada por escopo ou cota, a chave não entra no contador, mas alguém a tem: a repetição da criação não a anula.
        await criacao.marcar_em_uso(db, tenant.id, tenant.api_key_prefix)
        await db.commit()
        raise


async def reconferir_credencial(request: Request, db: AsyncSession) -> Tenant:
    """A credencial da requisição ainda vale e ainda pode esta rota? Trava a empresa até o fim da transação e confere de novo, com as
    regras da entrada; senão, 401 ou 403. A chave trocada com sobreposição, por exemplo, ainda autentica e já não administra. A
    cota não: a requisição já foi contada.

    Para a rota que trabalha entre conferir a chave e gravar, ou que deixa serviço para depois: sem isto, a revogação que passa
    nesse intervalo não vê o que ela ainda vai gravar, e o serviço continua. Com a trava, um dos dois vem inteiro antes do
    outro. Chame depois da rede e da leitura do arquivo, que não podem segurar quem revoga, e antes de qualquer registro na
    trilha (a ordem das travas, em `app/db/empresa_travada.py`). O que ainda não foi enviado ao banco no próprio tenant se perde.
    """
    await travar_empresa(db, tenant_autenticado(request).id)
    with _recusa_da_credencial(request):
        tenant, outra, _ = await _autenticar_chave_de_tenant(db, request.headers["X-API-Key"])
    _exigir_permissao_na_rota(request, tenant, outra)
    return tenant


async def tenant_reconferido(
    request: Request,
    _autenticado: Tenant = Depends(tenant_atual),
    db: AsyncSession = Depends(get_session),
) -> Tenant:
    """`tenant_atual` já travado e reconferido, para a rota curta: nada de rede nem de arquivo até o commit."""
    return await reconferir_credencial(request, db)
