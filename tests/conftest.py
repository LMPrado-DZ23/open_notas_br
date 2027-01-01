"""Fixtures compartilhadas.

Duas famílias convivem aqui:

- fixtures da biblioteca `notasbr` (auditoria de XML), que não tocam banco;
- fixtures da aplicação (Fase 1 em diante), que exigem PostgreSQL real.

O `PYTHONPATH` já é o `pyproject.toml` quem define (`pythonpath = ["src", "."]`).
"""

from __future__ import annotations

import asyncio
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


#: Porta padrão do serviço quando a URL do banco ou do Redis não a traz.
_PORTA_PADRAO = {"postgresql": 5432, "postgres": 5432, "redis": 6379, "rediss": 6379}


def _servicos_locais(resolver) -> frozenset[tuple[str, int]]:
    """Pares `(host, porta)` do banco e do Redis de teste: o nome da URL e os endereços em que ele resolve.

    Os nomes de serviço do docker-compose (`postgres`, `redis`) resolvem para IP que não é loopback, e a conexão vai
    para esse IP: liberar só o nome não basta. Cada par vale só para a porta do serviço. Nome que não resolve não
    derruba a coleta e não libera nada além do próprio nome.
    """
    import socket
    from urllib.parse import urlsplit

    pares: set[tuple[str, int]] = set()
    for variavel in ("TEST_DATABASE_URL", "DATABASE_URL", "REDIS_URL"):
        url = os.environ.get(variavel, "")
        if not url:
            continue
        try:
            partes = urlsplit(url.split("+", 1)[0] + "://" + url.split("://", 1)[-1])
            host, porta = partes.hostname, partes.port or _PORTA_PADRAO.get(partes.scheme)
        except ValueError:
            continue
        if not host or porta is None:
            continue
        pares.add((host.lower(), porta))
        try:
            infos = resolver(host, porta, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError):
            continue
        pares.update((str(info[4][0]).split("%", 1)[0], porta) for info in infos)
    return frozenset(pares)


_LIBERADOS: frozenset[tuple[str, int]] | None = None
#: As funções de rede de verdade que a trava embrulha, por nome; o teste da própria trava as troca por dublês para
#: provar o que passa sem mandar um byte para fora.
_ORIGINAIS: dict[str, object] = {}


def _liberados() -> frozenset[tuple[str, int]]:
    """Resolvidos uma vez por processo, com o `getaddrinfo` de verdade, antes de a trava ser instalada."""
    global _LIBERADOS
    if _LIBERADOS is None:
        import socket

        _LIBERADOS = _servicos_locais(socket.getaddrinfo)
    return _LIBERADOS


def _porta(valor: object) -> int | None:
    try:
        return int(valor)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return None


def _local(host: object, porta: object = None) -> bool:
    """Loopback (qualquer porta) ou o par `(endereço ou nome, porta)` do banco e do Redis de teste."""
    import ipaddress

    if host is None:
        return True
    texto = (host.decode() if isinstance(host, bytes) else str(host)).split("%", 1)[0]
    if texto.lower() == "localhost":
        return True
    try:
        if ipaddress.ip_address(texto).is_loopback:
            return True
    except ValueError:
        pass
    return (texto.lower(), _porta(porta)) in _liberados()


def _instalar_trava(monkeypatch, originais: dict[str, object]) -> list[str]:
    """Embrulha as funções de rede e devolve a lista das tentativas barradas. `originais` guarda as de verdade."""
    import socket

    tentativas: list[str] = []

    def recusar(destino: str) -> None:
        tentativas.append(destino)
        raise SaidaDeRedeBloqueada(f"teste tentou sair para a rede: {destino}")

    def conferir(endereco: object) -> None:
        if isinstance(endereco, tuple) and not _local(endereco[0], endereco[1]):
            recusar(f"{endereco[0]}:{endereco[1]}")

    originais.clear()
    originais.update(
        connect=socket.socket.connect,
        connect_ex=socket.socket.connect_ex,
        sendto=socket.socket.sendto,
        sendmsg=getattr(socket.socket, "sendmsg", None),  # não existe no Windows
        create_connection=socket.create_connection,
        getaddrinfo=socket.getaddrinfo,
    )
    sendmsg = originais["sendmsg"]

    def _connect(self, endereco):
        conferir(endereco)
        return originais["connect"](self, endereco)

    def _connect_ex(self, endereco):
        conferir(endereco)
        return originais["connect_ex"](self, endereco)

    def _sendto(self, dados, *args):
        # `sendto(dados, endereco)` ou `sendto(dados, flags, endereco)`: o destino é o último argumento.
        conferir(args[-1])
        return originais["sendto"](self, dados, *args)

    def _sendmsg(self, buffers, *args):
        # `sendmsg(buffers[, ancdata[, flags[, endereco]]])`: sem endereço, vale o do `connect` (já conferido).
        if len(args) >= 3:
            conferir(args[2])
        return originais["sendmsg"](self, buffers, *args)

    def _create_connection(endereco, *args, **kwargs):
        conferir(endereco)
        return originais["create_connection"](endereco, *args, **kwargs)

    def _getaddrinfo(host, porta, *args, **kwargs):
        if not _local(host, porta):
            try:
                # Rótulo fora da regra do DNS (mais de 63 octetos) o próprio Python recusa, sem consultar ninguém.
                str(host).encode("idna")
            except UnicodeError:
                return originais["getaddrinfo"](host, porta, *args, **kwargs)
            try:
                import ipaddress

                ipaddress.ip_address(
                    str(host)
                )  # IP literal não consulta DNS; a conexão é que é barrada
            except ValueError:
                recusar(f"DNS {host}:{porta}")
        return originais["getaddrinfo"](host, porta, *args, **kwargs)

    # No Windows o laço do asyncio (proactor) conecta por `ConnectEx`, sem passar por `socket.connect`: a conexão
    # assíncrona é conferida na entrada do laço.
    import asyncio.base_events
    import asyncio.proactor_events
    import asyncio.selector_events

    originais["laco_create_connection"] = asyncio.base_events.BaseEventLoop.create_connection

    async def _create_connection_do_laco(self, protocolo, host=None, port=None, *args, **kwargs):
        if host is not None and kwargs.get("sock") is None:
            conferir((host, port))
        return await originais["laco_create_connection"](
            self, protocolo, host, port, *args, **kwargs
        )

    monkeypatch.setattr(
        asyncio.base_events.BaseEventLoop, "create_connection", _create_connection_do_laco
    )
    for laco in (
        asyncio.proactor_events.BaseProactorEventLoop,
        asyncio.selector_events.BaseSelectorEventLoop,
    ):
        chave = f"sock_connect:{laco.__name__}"
        originais[chave] = laco.sock_connect

        async def _sock_connect(self, sock, endereco, _chave=chave):
            conferir(endereco)
            return await originais[_chave](self, sock, endereco)

        monkeypatch.setattr(laco, "sock_connect", _sock_connect)
    monkeypatch.setattr(socket.socket, "connect", _connect)
    monkeypatch.setattr(socket.socket, "connect_ex", _connect_ex)
    monkeypatch.setattr(socket.socket, "sendto", _sendto)
    if sendmsg is not None:
        monkeypatch.setattr(socket.socket, "sendmsg", _sendmsg)
    monkeypatch.setattr(socket, "create_connection", _create_connection)
    monkeypatch.setattr(socket, "getaddrinfo", _getaddrinfo)
    return tentativas


@pytest.fixture(autouse=True)
def sem_rede_externa(monkeypatch):
    """Nenhum teste sai da máquina.

    Socket (TCP e UDP: `connect`, `sendto`, `sendmsg`), `create_connection`, o laço do asyncio e o DNS só vão para
    loopback e para o banco e o Redis de teste. Estes valem pelo par endereço e porta do serviço: o nome da URL e os
    IPs em que ele resolve (resolvidos uma vez, antes da trava), cada um só na porta da URL. Outra porta do mesmo host
    ou outro IP é barrado.

    A tentativa ergue `SaidaDeRedeBloqueada` com o destino e, mesmo que o código engula a exceção (o transporte que
    traduz falha de conexão em erro de domínio), o teste falha no fim, com a lista do que tentou. Quem precisa de DNS
    falso (webhook) troca o resolvedor por cima desta trava.
    """
    _liberados()  # resolve os nomes do banco e do Redis antes de instalar a trava
    tentativas = _instalar_trava(monkeypatch, _ORIGINAIS)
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
def pdf_em_thread(monkeypatch):
    """O PDF sai numa thread deste processo: o dublê do gerador vale e a cobertura enxerga o desenho.

    O processo à parte da produção é conferido em `tests/test_pdf_fora_do_laco.py`, que devolve o original.
    """
    from app.danfe import fora_do_laco

    monkeypatch.setattr(fora_do_laco, "executar", asyncio.to_thread)


@pytest.fixture(autouse=True)
def prova_sem_relogio(monkeypatch):
    """`pode_ter_sido_processada` não depende da carga da máquina: a consulta da prova tem tempo de sobra.

    Com o prazo da produção, a máquina ocupada estourava a consulta e a resposta virava dúvida (`true`) ao acaso.
    Quem testa a demora encurta o prazo no próprio teste.
    """
    from app.contrato_v2 import processamento

    monkeypatch.setattr(processamento, "PRAZO_DA_PROVA_S", 60.0)


@pytest.fixture(autouse=True)
def redis_sem_relogio(monkeypatch):
    """A resposta do Redis não depende da carga da máquina: o prazo de cada comando tem folga.

    O prazo da produção conta o relógio do processo. Com o laço parado além dele, o comando estoura mesmo com o Redis
    respondendo na hora, e a cota, que falha fechada, recusa a emissão com 503. Quem testa a demora encurta o prazo no
    próprio teste; o valor da produção é conferido em `tests/test_core_redis.py`.
    """
    from app.core import redis

    monkeypatch.setattr(redis, "PRAZO_S", 60.0)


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
    from app.webhooks.avisos import esperar_avisos, reiniciar

    reiniciar()
    await dispose_engine()
    reset_engine()
    await suporte.limpar_tabelas(banco_teste)
    yield banco_teste
    await esperar_avisos()
    reiniciar()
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
    from app.webhooks.avisos import esperar_avisos
    from httpx import ASGITransport, AsyncClient

    async def avisos_gravados(_resposta: object) -> None:
        # O aviso de serviço é gravado fora do caminho da resposta; o teste que lê o banco espera por ele.
        await esperar_avisos()

    transporte = ASGITransport(app=app_teste)
    async with AsyncClient(
        transport=transporte, base_url="http://test", event_hooks={"response": [avisos_gravados]}
    ) as http:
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
