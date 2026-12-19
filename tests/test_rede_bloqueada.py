"""As duas travas contra autorizador real e rede externa nos testes (incidente de 2026-12-18, `docs/DECISOES.md`).

- No código (`app.core.rede_real`): com `ENVIRONMENT=test` ou `NFSE_ADAPTER=mock`, nenhum cliente real de autorizador
  é montado ou usado — SEFIN/ADN (`criar_cliente`), SOAP da SEFAZ, do AN e do município (`TransporteHTTP.enviar`, fora
  do loopback) e Integra Contador (`transporte_real`). E quem montava o cliente da SEFIN direto passa pela fábrica, que entrega o dublê com `mock`.
- Na suíte (`tests/conftest.py::sem_rede_externa`): socket, conexão do asyncio e DNS só para loopback e o banco e o
  Redis de teste.

Os destinos dos testes são de documentação (RFC 5737, `192.0.2.1`) e nomes `.invalid` (RFC 6761): nem sem a trava
chegariam a um serviço.
"""

from __future__ import annotations

import asyncio
import re
import socket
from types import SimpleNamespace

import httpx
import pytest
from app.core import rede_real
from app.core.rede_real import RedeRealBloqueada, exigir_rede_real
from app.db.models.invoice import Invoice
from app.integra_contador import servico as servico_integra
from app.nfe.transporte import TransporteHTTP
from app.nfse import servico as servico_nfse
from app.nfse.adapter import SefinMockAdapter
from app.nfse.transport import criar_cliente
from sqlalchemy import select

from tests.conftest import SaidaDeRedeBloqueada
from tests.test_contrato_v2_nfse import _ambiguo, _envelhecer, sefin, tenant
from tests.test_contrato_v2_nfse import emitir as emitir_nfse
from tests.test_contrato_v2_nfse import pedido as pedido_nfse
from tests.test_integracoes import pronto

__all__ = ["pronto", "sefin", "tenant"]

DOCUMENTACAO = "192.0.2.1"  # TEST-NET-1: nunca roteado


# ------------------------------------------------------------------------------------- rede da suíte


def test_socket_para_ip_publico_e_recusado(sem_rede_externa) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as conexao:
        conexao.settimeout(0.5)
        with pytest.raises(SaidaDeRedeBloqueada, match=f"{DOCUMENTACAO}:443"):
            conexao.connect((DOCUMENTACAO, 443))
        with pytest.raises(SaidaDeRedeBloqueada):
            conexao.connect_ex((DOCUMENTACAO, 443))
    with pytest.raises(SaidaDeRedeBloqueada):
        socket.create_connection((DOCUMENTACAO, 443), timeout=0.5)
    assert sem_rede_externa == [f"{DOCUMENTACAO}:443"] * 3
    sem_rede_externa.clear()  # a recusa era o que se queria provar


def test_udp_para_ip_publico_e_recusado_e_loopback_segue(sem_rede_externa) -> None:
    """`sendto` e `sendmsg` (DNS por UDP, por exemplo) também não saem da máquina; o loopback continua."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.settimeout(0.5)
        with pytest.raises(SaidaDeRedeBloqueada, match=f"{DOCUMENTACAO}:53"):
            udp.sendto(b"x", (DOCUMENTACAO, 53))
        with pytest.raises(SaidaDeRedeBloqueada):
            udp.sendto(b"x", 0, (DOCUMENTACAO, 53))
        com_sendmsg = hasattr(udp, "sendmsg")  # o Windows não tem
        if com_sendmsg:
            with pytest.raises(SaidaDeRedeBloqueada):
                udp.sendmsg([b"x"], [], 0, (DOCUMENTACAO, 53))
        assert sem_rede_externa == [f"{DOCUMENTACAO}:53"] * (3 if com_sendmsg else 2)
        sem_rede_externa.clear()  # a recusa era o que se queria provar
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as destino:
            destino.bind(("127.0.0.1", 0))
            porta = destino.getsockname()[1]
            assert udp.sendto(b"ab", ("127.0.0.1", porta)) == 2
            if com_sendmsg:
                assert udp.sendmsg([b"cd"], [], 0, ("127.0.0.1", porta)) == 2
            destino.settimeout(1)
            assert destino.recv(10) == b"ab"
    assert sem_rede_externa == []


# Banco e Redis de teste com nome de serviço do docker-compose: o nome resolve para IP que não é loopback e a conexão vai
# para o IP. A liberação vale para o par endereço e porta do serviço. Resolução trocada: nenhum byte sai da máquina.
IP_DO_BANCO = "192.0.2.10"
OUTRO_IP = "192.0.2.77"


def _resolucao_falsa(nome: str, porta: int, **_):
    tabela = {"banco-teste": IP_DO_BANCO}
    if nome not in tabela:
        raise socket.gaierror("nome que não resolve")
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (tabela[nome], porta))]


@pytest.fixture
def servicos_resolvidos(monkeypatch, sem_rede_externa):
    """Banco `banco-teste:5432` e Redis `cache-teste:6380` (que não resolve), com os originais de rede trocados."""
    from tests import conftest

    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+asyncpg://u:s@banco-teste/db")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:s@banco-teste/db")
    monkeypatch.setenv("REDIS_URL", "redis://cache-teste:6380/0")
    liberados = conftest._servicos_locais(_resolucao_falsa)
    monkeypatch.setattr(conftest, "_LIBERADOS", liberados)
    chamadas: list[tuple] = []

    def dublê(nome):
        def chamar(*args, **kwargs):
            chamadas.append((nome, args[1:] if nome.startswith(("connect", "send")) else args))
            return 0

        return chamar

    def trocar_originais() -> None:
        """Só dentro do teste: o laço do asyncio (criado depois da fixture) conecta em loopback com os originais."""
        for nome in (
            "connect",
            "connect_ex",
            "sendto",
            "sendmsg",
            "create_connection",
            "getaddrinfo",
        ):
            monkeypatch.setitem(conftest._ORIGINAIS, nome, dublê(nome))

    return SimpleNamespace(
        liberados=liberados,
        chamadas=chamadas,
        tentativas=sem_rede_externa,
        trocar_originais=trocar_originais,
    )


def test_servicos_locais_sao_o_nome_e_os_ips_so_na_porta_do_servico(monkeypatch) -> None:
    from tests import conftest

    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+asyncpg://u:s@banco-teste/db")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:s@banco-teste:5433/db")
    monkeypatch.setenv("REDIS_URL", "redis://cache-teste:6380/0")

    assert conftest._servicos_locais(_resolucao_falsa) == {
        ("banco-teste", 5432),
        (IP_DO_BANCO, 5432),
        ("banco-teste", 5433),
        (IP_DO_BANCO, 5433),
        ("cache-teste", 6380),  # não resolve: só o nome, a coleta não cai
    }


@pytest.mark.parametrize(
    "url", ["postgresql://u:s@/db", "redis://h:porta-ruim/0", "sem-esquema", ""]
)
def test_url_sem_host_ou_com_porta_invalida_nao_derruba_a_coleta(monkeypatch, url) -> None:
    from tests import conftest

    for variavel in ("TEST_DATABASE_URL", "DATABASE_URL", "REDIS_URL"):
        monkeypatch.setenv(variavel, url)

    assert conftest._servicos_locais(_resolucao_falsa) == frozenset()


def test_socket_o_par_do_servico_passa_outra_porta_e_outro_ip_sao_barrados(
    servicos_resolvidos,
) -> None:
    servicos_resolvidos.trocar_originais()
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        for destino in ((IP_DO_BANCO, 5432), ("banco-teste", 5432), ("cache-teste", 6380)):
            tcp.connect(destino)
            tcp.connect_ex(destino)
            udp.sendto(b"x", destino)
            udp.sendto(b"x", 0, destino)
            socket.create_connection(destino)
        tcp.connect(("localhost", 9))  # loopback por nome: qualquer porta
        assert servicos_resolvidos.tentativas == []
        assert len(servicos_resolvidos.chamadas) == 3 * 5 + 1
        for barrado in (
            (IP_DO_BANCO, 5433),
            ("banco-teste", 22),
            (OUTRO_IP, 5432),
            (OUTRO_IP, 6380),
        ):
            for chamada in (
                lambda d=barrado: tcp.connect(d),
                lambda d=barrado: tcp.connect_ex(d),
                lambda d=barrado: udp.sendto(b"x", d),
                lambda d=barrado: socket.create_connection(d),
            ):
                with pytest.raises(SaidaDeRedeBloqueada):
                    chamada()
    finally:
        tcp.close()
        udp.close()
    assert len(servicos_resolvidos.chamadas) == 3 * 5 + 1, "o barrado não chegou à rede"
    servicos_resolvidos.tentativas.clear()


def _trava_propria(monkeypatch, liberados):
    """Monta uma trava nova (com os originais em dicionário próprio) por cima de `socket.socket` como está agora."""
    from tests import conftest

    monkeypatch.setattr(conftest, "_LIBERADOS", liberados)
    originais: dict[str, object] = {}
    return conftest._instalar_trava(monkeypatch, originais), originais


def test_sendmsg_dublado_e_embrulhado_confere_o_endereco_e_deixa_passar_o_liberado(
    servicos_resolvidos,
) -> None:
    """O `sendmsg` não existe no Windows: aqui ele é instalado antes de a trava ser montada, nos dois sistemas."""
    feitas: list[tuple] = []

    def sendmsg(self, buffers, *args):
        feitas.append(args)
        return 1

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(socket.socket, "sendmsg", sendmsg, raising=False)
        tentativas, originais = _trava_propria(mp, servicos_resolvidos.liberados)
        assert originais["sendmsg"] is sendmsg
        assert socket.socket.sendmsg is not sendmsg, "a trava embrulhou o `sendmsg`"
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.sendmsg([b"x"], [], 0, (IP_DO_BANCO, 5432))
            udp.sendmsg([b"x"], [], 0, ("banco-teste", 5432))
            udp.sendmsg([b"x"], [], 0, ("127.0.0.1", 9))
            udp.sendmsg([b"x"])  # sem endereço: vale o do `connect`, que já foi conferido
            assert len(feitas) == 4
            for barrado in ((IP_DO_BANCO, 5433), (OUTRO_IP, 5432), ("banco-teste", 22)):
                with pytest.raises(SaidaDeRedeBloqueada):
                    udp.sendmsg([b"x"], [], 0, barrado)
        assert len(feitas) == 4, "o barrado não chegou ao `sendmsg` de verdade"
        assert tentativas == [f"{IP_DO_BANCO}:5433", f"{OUTRO_IP}:5432", "banco-teste:22"]


def test_sem_sendmsg_a_trava_e_montada_sem_erro(servicos_resolvidos) -> None:
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(socket.socket, "sendmsg", None, raising=False)  # como no Windows: sem o método
        tentativas, originais = _trava_propria(mp, servicos_resolvidos.liberados)
        assert originais["sendmsg"] is None
        assert socket.socket.sendmsg is None, "nada a embrulhar"
        assert tentativas == []


def test_dns_o_nome_do_servico_so_na_porta_dele(servicos_resolvidos) -> None:
    servicos_resolvidos.trocar_originais()
    socket.getaddrinfo("banco-teste", 5432)
    socket.getaddrinfo("banco-teste", "5432")
    socket.getaddrinfo("localhost", 80)  # loopback: qualquer porta
    assert [c[0] for c in servicos_resolvidos.chamadas] == ["getaddrinfo"] * 3
    for nome, porta in (
        ("banco-teste", 22),
        ("banco-teste", None),
        ("banco-teste", "http"),
        ("outro-nome", 5432),
    ):
        with pytest.raises(SaidaDeRedeBloqueada, match=f"DNS {nome}:{porta}"):
            socket.getaddrinfo(nome, porta)
    assert len(servicos_resolvidos.chamadas) == 3
    servicos_resolvidos.tentativas.clear()


async def test_asyncio_o_par_do_servico_passa_outra_porta_e_outro_ip_sao_barrados(
    servicos_resolvidos, monkeypatch
) -> None:
    from tests import conftest

    laco = asyncio.get_running_loop()
    feitas: list[tuple] = []

    async def conectar(self, sock, endereco):
        feitas.append(("sock_connect", endereco))

    async def criar(self, protocolo, host=None, port=None, *args, **kwargs):
        feitas.append(("create_connection", (host, port)))

    # O laço concreto herda `sock_connect` de uma das duas bases embrulhadas pela trava.
    base = next(
        c.__name__
        for c in type(laco).__mro__
        if f"sock_connect:{c.__name__}" in conftest._ORIGINAIS
    )
    monkeypatch.setitem(conftest._ORIGINAIS, f"sock_connect:{base}", conectar)
    monkeypatch.setitem(conftest._ORIGINAIS, "laco_create_connection", criar)

    for destino in ((IP_DO_BANCO, 5432), ("banco-teste", 5432)):
        await laco.sock_connect(socket.socket(), destino)
        await laco.create_connection(asyncio.Protocol, *destino)
    assert len(feitas) == 4 and servicos_resolvidos.tentativas == []
    for barrado in ((IP_DO_BANCO, 5433), (OUTRO_IP, 5432), ("banco-teste", 22)):
        with pytest.raises(SaidaDeRedeBloqueada):
            await laco.sock_connect(socket.socket(), barrado)
        with pytest.raises(SaidaDeRedeBloqueada):
            await laco.create_connection(asyncio.Protocol, *barrado)
    assert len(feitas) == 4
    servicos_resolvidos.tentativas.clear()


async def test_conexao_assincrona_e_dns_externos_sao_recusados(sem_rede_externa) -> None:
    with pytest.raises(SaidaDeRedeBloqueada):
        await asyncio.open_connection(DOCUMENTACAO, 443)
    with pytest.raises(SaidaDeRedeBloqueada, match=re.escape("DNS sefin.exemplo.invalid")):
        socket.getaddrinfo("sefin.exemplo.invalid", 443)
    with pytest.raises(SaidaDeRedeBloqueada):
        await asyncio.open_connection("sefin.exemplo.invalid", 443)
    # Loopback continua: o banco e o Redis da suíte são locais.
    assert socket.getaddrinfo("127.0.0.1", 5432)
    assert sem_rede_externa == [
        f"{DOCUMENTACAO}:443",
        "DNS sefin.exemplo.invalid:443",
        "sefin.exemplo.invalid:443",
    ]
    sem_rede_externa.clear()


async def test_tentativa_engolida_pelo_codigo_ainda_reprova_o_teste(sem_rede_externa) -> None:
    """O transporte do `httpx` traduz a recusa em erro de conexão; a lista da fixture continua com o destino."""
    async with httpx.AsyncClient() as http:
        # O httpx embrulha a recusa (grupo de exceções do anyio, ou erro de conexão dele).
        with pytest.raises((BaseExceptionGroup, httpx.TransportError, SaidaDeRedeBloqueada)):
            await http.get(f"https://{DOCUMENTACAO}/")
    assert sem_rede_externa == [f"{DOCUMENTACAO}:443"]
    sem_rede_externa.clear()


# ------------------------------------------------------------------------------------- trava do código


def test_cliente_real_da_sefin_e_recusado_com_a_origem() -> None:
    with pytest.raises(RedeRealBloqueada) as erro:
        criar_cliente()
    assert "SEFIN Nacional/ADN" in str(erro.value) and "NFSE_ADAPTER=mock" in str(erro.value)
    assert "app/nfse/transport.py" in str(erro.value), "o erro diz quem montou o cliente real"
    assert isinstance(
        criar_cliente(transport=httpx.MockTransport(lambda r: httpx.Response(200))), httpx.Client
    )


async def test_transporte_soap_real_e_recusado_fora_do_loopback(sem_rede_externa) -> None:
    """O SOAP sem cliente injetado é recusado no envio para fora; o loopback (servidor do próprio teste) passa."""
    transporte = TransporteHTTP(soap_action="x")
    with pytest.raises(RedeRealBloqueada, match=re.escape(f"https://{DOCUMENTACAO}/ws")):
        await transporte.enviar(url=f"https://{DOCUMENTACAO}/ws", corpo=b"<x/>", timeout_s=0.5)
    # Para o loopback a trava do código deixa passar; sem servidor ouvindo, a conexão é recusada pelo sistema.
    with pytest.raises(Exception, match="falha de conexão"):
        await transporte.enviar(url="https://127.0.0.1:9/ws", corpo=b"<x/>", timeout_s=0.5)
    assert sem_rede_externa == []


async def test_transporte_real_do_integra_contador_e_recusado() -> None:
    with pytest.raises(RedeRealBloqueada, match="Integra Contador"):
        await servico_integra.transporte_real(None, None, None, None)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("destino", "passa"),
    [
        ("https://127.0.0.1:8443/ws", True),
        ("https://[::1]:8443/ws", True),
        ("https://localhost:8443/ws", True),
        (f"https://{DOCUMENTACAO}/ws", False),
        ("https://sefin.exemplo.invalid/ws", False),
        ("sem-host", False),
    ],
)
def test_so_o_loopback_passa_pela_trava_com_destino(destino, passa) -> None:
    if passa:
        exigir_rede_real("SOAP", destino=destino)
    else:
        with pytest.raises(RedeRealBloqueada, match=re.escape(destino)):
            exigir_rede_real("SOAP", destino=destino)


@pytest.mark.parametrize(
    ("ambiente", "adaptador", "recusa"),
    [
        ("test", "sefin", True),
        ("test", "mock", True),
        ("development", "mock", True),
        ("production", "mock", True),
        ("development", "sefin", False),
        ("production", "sefin", False),
    ],
)
def test_so_teste_e_dubles_travam_producao_monta_o_real(
    monkeypatch, ambiente, adaptador, recusa
) -> None:
    monkeypatch.setattr(
        rede_real,
        "get_settings",
        lambda: SimpleNamespace(environment=ambiente, nfse_adapter=adaptador),
    )
    if recusa:
        with pytest.raises(RedeRealBloqueada):
            exigir_rede_real("SEFIN Nacional/ADN")
        with pytest.raises(RedeRealBloqueada):
            criar_cliente()  # nem o cliente real nem um dublê disfarçado: não é montado
    else:
        exigir_rede_real("SEFIN Nacional/ADN")
        cliente = criar_cliente()  # construção não abre conexão
        try:
            # O cliente real: `httpx.Client` com o transporte de rede do httpx, nunca `MockTransport` nem o dublê.
            assert type(cliente) is httpx.Client
            assert type(cliente._transport) is httpx.HTTPTransport
            assert not isinstance(cliente._transport, httpx.MockTransport)
            assert not isinstance(cliente, SefinMockAdapter)
        finally:
            cliente.close()


async def test_varredor_sem_adaptador_usa_o_duble_configurado(
    cliente, sessao_db, pronto, sefin
) -> None:
    """O caminho do incidente: `reconciliar_pendentes` sem adaptador, com `NFSE_ADAPTER=mock`, nunca monta o real."""
    sefin.erro, sefin.erro_da_consulta = _ambiguo(), _ambiguo()
    corpo = pedido_nfse()
    assert (await emitir_nfse(cliente, pronto, corpo)).status_code == 504
    sefin.erro_da_consulta = None
    await _envelhecer()
    fatura = await sessao_db.scalar(
        select(Invoice.id).where(
            Invoice.idempotency_key == f"v2:nfse-nacional:{corpo['referencia']}"
        )
    )
    concluidas = await servico_nfse.reconciliar_pendentes(sessao_db, idade_min=-1)
    assert concluidas == [fatura]
