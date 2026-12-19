"""Fixtures compartilhadas.

Duas famílias convivem aqui:

- fixtures da biblioteca `notasbr` (auditoria de XML), que não tocam banco;
- fixtures da aplicação (Fase 1 em diante), que exigem PostgreSQL real.

O `PYTHONPATH` já é o `pyproject.toml` quem define (`pythonpath = ["src", "."]`).
"""

from __future__ import annotations

import os
import uuid

import pytest
from app.api.v1 import nfe_emissao
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

from tests import (
    propriedades,  # noqa: F401 - registra e carrega o perfil do hypothesis
    suporte,
)
from tests.construir import cte, nfe
from tests.icp_sintetica import PADRAO as ICP_SINTETICA
from tests.nfe_comum import retorno_nfe, tenant_com_escopo
from tests.rede_sem_trava import rede_sem_trava  # noqa: F401 - fixture automática: banco travado durante a rede
from tests.test_fase2_certificado import SENHA, gerar_pfx

# ---------------------------------------------------------------------------
# Ambiente da aplicação — precisa acontecer ANTES de importar `app.*`, porque a
# configuração é lida no import e fica em cache por processo.
# ---------------------------------------------------------------------------
os.environ["ENVIRONMENT"] = "test"
# As rotas sintéticas continuam disponíveis apenas no ambiente de teste; produção
# permanece bloqueada pela validação de boot e pela dependência das duas rotas.
os.environ.setdefault("SIMULACAO_FISCAL_HABILITADA", "true")
#: Cinto de segurança: **nenhum teste** pode falar com autorizador real. Sem isto, um teste que
#: esqueça o override de `Settings` emite contra a borda da SEFIN — aconteceu em 2026-11-27 e
#: voltou 403 (certificado autoassinado recusado), sem documento emitido, mas com requisição real
#: saindo da máquina (auditoria §72). O padrão do projeto é `sefin`, então o padrão do teste precisa
#: ser o dublê.
os.environ["NFSE_ADAPTER"] = "mock"
os.environ["DATABASE_URL"] = suporte.url_teste()
os.environ.setdefault("MASTER_ENCRYPTION_KEY", "")
os.environ["LOG_JSON"] = "false"
os.environ.setdefault("LOG_LEVEL", "WARNING")
os.environ.setdefault("ADMIN_API_TOKEN", "")
#: `POST /v1/tenants` é bootstrap: sem token e sem esta flag ele responde **404** (ADR-013).
#: Os testes precisam criar empresa, então ligam a flag **explicitamente** aqui — não há porta aberta
#: silenciosa em ambiente de teste: há uma decisão escrita, com aviso no log a cada uso.
os.environ.setdefault("ADMIN_BOOTSTRAP_ABERTO", "true")
#: Âncora sintética do cofre (ADR 0040): todo A1 de teste (`gerar_pfx`) é emitido pela AC desta raiz. Escrita aqui,
#: explicitamente — a aplicação só aceita raiz sintética por configuração, e nunca com ENVIRONMENT=production.
os.environ["CERTIFICADO_RAIZES_SINTETICAS_PEM"] = ICP_SINTETICA.raiz_pem


# ---------------------------------------------------------------------------
# Fixtures da biblioteca notasbr
# ---------------------------------------------------------------------------
@pytest.fixture
def xml_nfe() -> bytes:
    """NF-e 4.00 sintética e autoconsistente (só o aviso ASSIN-005 é esperado)."""
    return nfe()


@pytest.fixture
def xml_cte() -> bytes:
    """CT-e 4.00 sintético e autoconsistente."""
    return cte()


# ---------------------------------------------------------------------------
# Fixtures da aplicação
# ---------------------------------------------------------------------------
class SaidaDeRedeBloqueada(RuntimeError):
    """Um teste tentou sair da máquina (ou do banco e do Redis de teste)."""


def _hosts_locais() -> frozenset[str]:
    """Loopback e os hosts do banco e do Redis de teste, das próprias URLs da suíte."""
    from urllib.parse import urlsplit

    hosts = {"127.0.0.1", "::1", "localhost"}
    for variavel in ("TEST_DATABASE_URL", "DATABASE_URL", "REDIS_URL"):
        url = os.environ.get(variavel, "")
        if url and (host := urlsplit(url.replace("+asyncpg", "")).hostname):
            hosts.add(host)
    return frozenset(hosts)


def _local(host: object, permitidos: frozenset[str]) -> bool:
    import ipaddress

    if host is None or host in permitidos:
        return True
    texto = host.decode() if isinstance(host, bytes) else str(host)
    try:
        return ipaddress.ip_address(texto.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def sem_rede_externa(monkeypatch):
    """Nenhum teste sai da máquina: socket (TCP e UDP: `sendto`, `sendmsg`), `create_connection` e DNS só para loopback e o banco e o Redis de teste.

    A tentativa ergue `SaidaDeRedeBloqueada` com o destino e, mesmo que o código engula a exceção (o transporte que
    traduz falha de conexão em erro de domínio), o teste falha no fim, com a lista do que tentou. Quem precisa de DNS
    falso (webhook) troca o resolvedor por cima desta trava.
    """
    import socket

    permitidos = _hosts_locais()
    tentativas: list[str] = []

    def recusar(destino: str) -> None:
        tentativas.append(destino)
        raise SaidaDeRedeBloqueada(f"teste tentou sair para a rede: {destino}")

    def conferir(endereco: object) -> None:
        if isinstance(endereco, tuple) and not _local(endereco[0], permitidos):
            recusar(f"{endereco[0]}:{endereco[1]}")

    connect, connect_ex = socket.socket.connect, socket.socket.connect_ex
    sendto = socket.socket.sendto
    sendmsg = getattr(socket.socket, "sendmsg", None)  # não existe no Windows
    create_connection, getaddrinfo = socket.create_connection, socket.getaddrinfo

    def _connect(self, endereco):
        conferir(endereco)
        return connect(self, endereco)

    def _connect_ex(self, endereco):
        conferir(endereco)
        return connect_ex(self, endereco)

    def _sendto(self, dados, *args):
        # `sendto(dados, endereco)` ou `sendto(dados, flags, endereco)`: o destino é o último argumento.
        conferir(args[-1])
        return sendto(self, dados, *args)

    def _sendmsg(self, buffers, *args):
        # `sendmsg(buffers[, ancdata[, flags[, endereco]]])`: sem endereço, vale o do `connect` (já conferido).
        if len(args) >= 3:
            conferir(args[2])
        return sendmsg(self, buffers, *args)

    def _create_connection(endereco, *args, **kwargs):
        conferir(endereco)
        return create_connection(endereco, *args, **kwargs)

    def _getaddrinfo(host, porta, *args, **kwargs):
        if not _local(host, permitidos):
            try:
                # Rótulo fora da regra do DNS (mais de 63 octetos) o próprio Python recusa, sem consultar ninguém.
                str(host).encode("idna")
            except UnicodeError:
                return getaddrinfo(host, porta, *args, **kwargs)
            try:
                import ipaddress

                ipaddress.ip_address(
                    str(host)
                )  # IP literal não consulta DNS; a conexão é que é barrada
            except ValueError:
                recusar(f"DNS {host}:{porta}")
        return getaddrinfo(host, porta, *args, **kwargs)

    # No Windows o laço do asyncio (proactor) conecta por `ConnectEx`, sem passar por `socket.connect`: a conexão
    # assíncrona é conferida na entrada do laço.
    import asyncio.base_events
    import asyncio.proactor_events
    import asyncio.selector_events

    criar = asyncio.base_events.BaseEventLoop.create_connection

    async def _create_connection_do_laco(self, protocolo, host=None, port=None, *args, **kwargs):
        if host is not None and kwargs.get("sock") is None:
            conferir((host, port))
        return await criar(self, protocolo, host, port, *args, **kwargs)

    monkeypatch.setattr(
        asyncio.base_events.BaseEventLoop, "create_connection", _create_connection_do_laco
    )
    for laco in (
        asyncio.proactor_events.BaseProactorEventLoop,
        asyncio.selector_events.BaseSelectorEventLoop,
    ):
        original = laco.sock_connect

        async def _sock_connect(self, sock, endereco, _original=original):
            conferir(endereco)
            return await _original(self, sock, endereco)

        monkeypatch.setattr(laco, "sock_connect", _sock_connect)
    monkeypatch.setattr(socket.socket, "connect", _connect)
    monkeypatch.setattr(socket.socket, "connect_ex", _connect_ex)
    monkeypatch.setattr(socket.socket, "sendto", _sendto)
    if sendmsg is not None:
        monkeypatch.setattr(socket.socket, "sendmsg", _sendmsg)
    monkeypatch.setattr(socket, "create_connection", _create_connection)
    monkeypatch.setattr(socket, "getaddrinfo", _getaddrinfo)
    yield tentativas
    if tentativas:
        pytest.fail(f"teste tentou sair para a rede: {', '.join(tentativas)}", pytrace=False)


@pytest.fixture
def cliente_real_com_rede_trocada(monkeypatch):
    """Libera **só a trava do código** (`app.core.rede_real`) para o teste que confere a montagem do cliente real.

    Para o teste que troca os métodos de rede do cliente real (`emitir`, `consultar_dps`, o `httpx` do transporte) e
    confere o que foi montado: endpoint, versão, certificado, fechamento. A trava de rede da suíte
    (`sem_rede_externa`) continua: se a troca falhar, a conexão é recusada e o teste reprova. Cada uso é uma exceção
    declarada; a lista está em `docs/DECISOES.md` (2026-12-19).
    """
    from app.core import rede_real

    monkeypatch.setattr(rede_real, "bloqueada", lambda conf: False)


@pytest.fixture(autouse=True)
def dns_sem_rede(monkeypatch):
    """Nenhum teste consulta DNS de verdade ao validar destino de webhook.

    O padrão é "nome não resolve" (lista vazia), o caminho neutro da validação; o teste de SSRF
    troca por um resolvedor que aponta o nome para onde o ataque precisa.
    """
    from app.webhooks import service

    async def _nao_resolve(host: str) -> list[str]:
        return []

    monkeypatch.setattr(service, "resolver_nome", _nao_resolve)


@pytest.fixture(autouse=True)
def integra_contador_sem_rede_real(request, monkeypatch):
    """Não há contrato com o Serpro (D30): nenhum teste do Integra Contador abre conexão de verdade.

    O transporte real (`httpx.AsyncHTTPTransport`, mTLS) até pode ser construído; qualquer envio por ele falha o
    teste. O simulador usa `httpx.MockTransport`, que não passa por aqui.
    """
    if not request.module.__name__.rsplit(".", 1)[-1].startswith("test_integra_contador"):
        return
    import httpx

    original = httpx.AsyncHTTPTransport.handle_async_request

    async def _proibido(self, pedido):
        if pedido.url.host in ("127.0.0.1", "localhost", "::1"):
            return await original(
                self, pedido
            )  # servidor local do próprio teste (mTLS), nunca o Serpro
        raise AssertionError(f"teste do Integra Contador tentou rede real: {pedido.url.host}")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _proibido)


@pytest.fixture(autouse=True)
def lcr_sem_rede(monkeypatch):
    """Nenhum teste baixa LCR de verdade, e nenhum herda conferência em cache de outro.

    O dublê padrão responde como rede fora do ar (a política trata como revogação indeterminada); o teste de
    revogação troca por um que devolve a LCR que ele precisa.
    """
    import httpx
    from app.certificates import conferencia, revogacao

    async def _sem_rede(pedido):
        raise httpx.ConnectError(f"teste sem rede: {pedido.url}")

    monkeypatch.setattr(revogacao, "transporte", _sem_rede)
    revogacao.limpar_cache()
    conferencia.limpar_cache()
    yield
    revogacao.limpar_cache()
    conferencia.limpar_cache()


@pytest.fixture(scope="session")
def banco_teste() -> str:
    """Banco de teste criado e migrado. Pula a suíte se não houver PostgreSQL."""
    if not suporte.banco_disponivel():
        pytest.skip(
            "PostgreSQL indisponível em "
            f"{suporte.url_admin()!r}; suba com `docker compose up -d postgres` "
            "ou aponte TEST_DATABASE_URL para um banco acessível"
        )
    suporte.provisionar_banco()
    return suporte.url_teste()


@pytest.fixture
async def banco_limpo(banco_teste: str) -> str:
    """Garante schema migrado e tabelas vazias antes de cada teste.

    O engine é descartado **antes e depois** do teste, no mesmo event loop que o
    usou. Sem isso, o pool do teste anterior fica ligado a um loop já fechado e o
    asyncpg estoura `RuntimeError: Event loop is closed` no teardown — cada teste
    tem o próprio loop.
    """
    from app.db.session import dispose_engine, reset_engine

    await dispose_engine()
    reset_engine()
    await suporte.limpar_tabelas(banco_teste)
    yield banco_teste
    await dispose_engine()
    reset_engine()


@pytest.fixture
async def sessao_db(banco_limpo: str):
    """Sessão assíncrona direta, para testes de repositório e serviço."""
    from app.db.session import obter_sessionmaker

    fabrica = obter_sessionmaker()
    async with fabrica() as sessao:
        yield sessao


@pytest.fixture
def app_teste(banco_limpo: str):
    """Instância do app por teste, permitindo `dependency_overrides` isolado."""
    from app.main import criar_app

    yield criar_app()
    suporte.soltar_aplicacoes()


@pytest.fixture(autouse=True, scope="module")
def _aplicacoes_soltas():
    """Os testes que chamam `criar_app()` direto: o cache do FastAPI é esvaziado ao fim de cada arquivo."""
    yield
    suporte.soltar_aplicacoes()


@pytest.fixture
async def cliente(app_teste):
    """Cliente HTTP ligado ao app ASGI, sem abrir porta."""
    from httpx import ASGITransport, AsyncClient

    transporte = ASGITransport(app=app_teste)
    async with AsyncClient(transport=transporte, base_url="http://test") as http:
        yield http


# --- Fixtures compartilhadas de NF-e -------------------------------------------------
# Nasceram em `test_nfe_emitir_rota.py`; a auditoria também precisa delas. Ficam aqui para não
# duplicar: fixture duplicada em dois módulos diverge com o tempo.


@pytest.fixture
def transporte_falso(app_teste):
    """Sobrescreve a dependência do transporte: nenhuma chamada de rede no teste."""
    estado = {
        "resposta": retorno_nfe("<cStat>999</cStat><xMotivo>sonda</xMotivo>"),
        #: Substitui o comportamento inteiro (capturar o envelope, simular queda). `None` = devolve `resposta`.
        "impl": None,
    }

    class Dublê:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            if estado["impl"] is not None:
                return await estado["impl"](url=url, corpo=corpo, timeout_s=timeout_s)
            return estado["resposta"]

    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: Dublê()
    yield estado
    app_teste.dependency_overrides.pop(nfe_emissao.obter_transporte, None)


@pytest.fixture
async def tenant_pronto(cliente, sessao_db, transporte_falso):
    dados = await tenant_com_escopo(cliente)
    tenant = dados["tenant"]
    cabecalho = dados["cabecalho"]

    # Falha de upload aqui tem de estourar no fixture: engolir o status fazia o teste falhar depois com
    # "certificado ausente", escondendo a causa real.
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=cabecalho,
    )
    assert enviado.status_code in (200, 201), enviado.text

    # Endpoint oficial: uma linha da tabela `webservices_sefaz`, como em produção.
    for servico in (
        ServicoSefaz.NFE_AUTORIZACAO,
        ServicoSefaz.NFE_STATUS,
        ServicoSefaz.NFE_RECEPCAO_EVENTO,
        ServicoSefaz.NFE_INUTILIZACAO,
    ):
        sessao_db.add(
            WebserviceSefaz(
                uf="GO",
                ambiente="2",
                servico=servico,
                url="https://homologacao.sefaz.invalida/nfe/ws",
                versao_soap="1.2",
                versao_layout="4.00",
                fonte_url="https://www.nfe.fazenda.gov.br/portal/",
            )
        )
    await sessao_db.commit()
    return {"tenant": tenant, "cabecalho": cabecalho}


@pytest.fixture
async def endpoint_an_manifestacao(sessao_db):
    """Linha do Ambiente Nacional de homologação: a manifestação (`cOrgao` 90) vai a ela, não à UF da chave."""
    sessao_db.add(
        WebserviceSefaz(
            uf="AN",
            ambiente="2",
            servico=ServicoSefaz.NFE_RECEPCAO_EVENTO,
            url="https://homologacao.an.invalida/nfe/evento",
            versao_soap="1.2",
            versao_layout="1.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/",
        )
    )
    await sessao_db.commit()


@pytest.fixture
async def tenant_id(sessao_db):
    """Tenant persistido, só o id. Para testes de serviço que não passam por HTTP."""
    from app.db.models.tenant import Tenant

    tenant = Tenant(
        slug=f"tenant-servico-{uuid.uuid4().hex[:8]}",
        nome="Tenant de serviço",
        api_key_hash="hash",
        api_key_prefix="prefixo",
    )
    sessao_db.add(tenant)
    await sessao_db.commit()
    return tenant.id
