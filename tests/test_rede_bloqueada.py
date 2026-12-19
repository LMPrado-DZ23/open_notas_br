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
