"""O vigia de `tests/rede_sem_trava.py` enxerga o que deve e só o que deve.

Sem estes casos o vigia podia estar mudo (nunca acusando) e a suíte inteira passar. Cada caso usa um `Vigia` próprio,
isolado do automático da fixture, que falharia o teste no fim.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Iterator

import httpx
import pytest
from app.core import auditoria
from app.core.idempotencia import travar
from app.db.session import obter_sessionmaker
from sqlalchemy import event
from sqlalchemy.pool import Pool

from tests.rede_sem_trava import ConexoesDaTarefa, Vigia, caminho_em_app


@pytest.fixture
def vigia() -> Iterator[Vigia]:
    isolado = Vigia()
    event.listen(Pool, "checkout", isolado.conexoes.ao_pegar)
    event.listen(Pool, "checkin", isolado.conexoes.ao_devolver)
    yield isolado
    event.remove(Pool, "checkout", isolado.conexoes.ao_pegar)
    event.remove(Pool, "checkin", isolado.conexoes.ao_devolver)


async def _audita(sessao, tenant_id: uuid.UUID) -> None:
    await auditoria.registrar(
        sessao, acao="teste.vigia", recurso_tipo="teste", ator="teste", tenant_id=tenant_id
    )


async def test_cadeia_travada_por_quem_chama_e_grave(vigia: Vigia, sessao_db, tenant_id) -> None:
    await _audita(sessao_db, tenant_id)  # sem commit: a cabeça da cadeia fica travada

    await vigia.conferir("SOAP teste")

    assert len(vigia.graves) == 1 and vigia.avisos == {}
    texto = next(iter(vigia.graves.values()))
    assert "SOAP teste" in texto and "cabeça da cadeia de auditoria" in texto
    assert "caminho:" in texto and "teste:" in texto
    assert vigia.conferencias == 1


async def test_depois_do_commit_nao_acusa(vigia: Vigia, sessao_db, tenant_id) -> None:
    await _audita(sessao_db, tenant_id)
    await sessao_db.commit()

    await vigia.conferir("SOAP teste")

    assert vigia.graves == {} and vigia.avisos == {}


async def test_cadeia_travada_por_outra_tarefa_nao_e_de_quem_chama(vigia: Vigia, tenant_id) -> None:
    """Outra requisição entre o INSERT da trilha e o COMMIT não está esperando a rede: não é acusada."""
    travada, solta = asyncio.Event(), asyncio.Event()

    async def outra_requisicao() -> None:
        async with obter_sessionmaker()() as sessao:
            await _audita(sessao, tenant_id)
            travada.set()
            await solta.wait()
            await sessao.rollback()

    tarefa = asyncio.create_task(outra_requisicao())
    try:
        await travada.wait()
        await vigia.conferir("SOAP teste")
    finally:
        solta.set()
        await tarefa

    assert vigia.graves == {} and vigia.avisos == {}
    assert vigia.conferencias == 0, "sem conexão do chamador em mãos, nem abre a segunda conexão"


async def test_trava_advisory_e_de_linha_sao_aviso(vigia: Vigia, sessao_db, tenant_id) -> None:
    await travar(sessao_db, tenant_id, "vigia-teste")

    await vigia.conferir("HTTP POST destino")

    assert vigia.graves == {}
    assert len(vigia.avisos) == 1
    assert "advisory" in next(iter(vigia.avisos.values()))


async def test_conexao_devolvida_ao_pool_deixa_de_contar(
    vigia: Vigia, sessao_db, tenant_id
) -> None:
    await _audita(sessao_db, tenant_id)
    await sessao_db.rollback()  # devolve a conexão ao pool

    await vigia.conferir("SOAP teste")

    assert vigia.graves == {} and vigia.conferencias == 0


async def test_cliente_do_teste_por_asgi_nao_e_rede() -> None:
    from tests.rede_sem_trava import _pedido_http

    cliente = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=lambda *a: None), base_url="http://test"
    )
    real = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(204)))
    pedido = httpx.Request("POST", "https://destino.exemplo/hook")
    try:
        assert _pedido_http(cliente, httpx.Request("GET", "http://test/x")) is None
        assert _pedido_http(real, pedido) == "HTTP POST destino.exemplo"
    finally:
        await cliente.aclose()
        await real.aclose()


def test_caminho_so_tem_quadros_de_app() -> None:
    assert caminho_em_app() == "(fora de app/: chamada direta do teste)"


def test_conexoes_da_tarefa_sem_tarefa_corrente_nao_guarda_nada() -> None:
    conexoes = ConexoesDaTarefa()
    conexoes.ao_pegar(object(), object(), None)
    assert conexoes.pids_da_tarefa_atual() == []


# ---------------------------------------------------------------------------------------------------------------------
# A fiação: cada ponto de rede aciona o vigia, e o vigia respeita os modos.
# ---------------------------------------------------------------------------------------------------------------------


class _TransporteSemRede:
    async def enviar(self, **_: object) -> bytes:
        raise OSError("teste sem rede")


async def _soap() -> None:
    from app.core import servicos_soap
    from app.nfe.transporte import ClienteSefaz

    await ClienteSefaz(_TransporteSemRede()).chamar(
        url="https://sefaz.invalida/ws", xml_fiscal=b"<x/>", servico=servicos_soap.NFE_STATUS
    )


async def _abrasf() -> None:
    from types import SimpleNamespace

    from app.nfse.abrasf204.driver import DriverAbrasf204

    falso = SimpleNamespace(_conf=SimpleNamespace(url="https://municipio.invalida/ws"))
    await DriverAbrasf204._executar(falso, SimpleNamespace(value="GerarNfse"), None, None)  # type: ignore[arg-type]


async def _sefin() -> None:
    from app.nfse import executor

    await executor.em_thread(lambda: None)


async def _sefin_no_modulo_que_importou() -> None:
    from app.nfse import servico

    await servico.em_thread(lambda: None)


async def _http() -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(204))
    ) as http:
        await http.post("https://destino.exemplo/hook", content=b"{}")


async def _integra_contador() -> None:
    """O conector do Serpro abre o `httpx.AsyncClient` com o transporte injetado: tem de passar pelo mesmo ponto."""
    from app.integra_contador.catalogo import CONSULTAR_DECLARACOES
    from app.integra_contador.cliente import ClienteIntegraContador, Credencial, Identificacao

    cliente = ClienteIntegraContador(
        Credencial("00000000000191", "chave-de-teste", "segredo-de-teste"),
        transporte=httpx.MockTransport(lambda r: httpx.Response(500)),
    )
    await cliente.chamar(
        CONSULTAR_DECLARACOES, contribuinte=Identificacao("00000000000191"), dados={}
    )


async def _lcr() -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from app.certificates import revogacao

    emissor = SimpleNamespace(fingerprint=lambda algoritmo: b"\x01" * 32)
    await revogacao._lcr("https://lcr.invalida/x.crl", emissor, None, datetime.now(UTC))  # type: ignore[arg-type]


PONTOS_DE_REDE = [
    ("SOAP", _soap),
    ("ABRASF", _abrasf),
    ("SEFIN", _sefin),
    ("SEFIN no módulo", _sefin_no_modulo_que_importou),
    ("HTTP", _http),
    ("HTTP Integra Contador", _integra_contador),
    ("LCR", _lcr),
]


@pytest.mark.parametrize(("nome", "ponto"), PONTOS_DE_REDE, ids=[p[0] for p in PONTOS_DE_REDE])
async def test_cada_ponto_de_rede_aciona_o_vigia(
    nome: str, ponto, rede_sem_trava: Vigia, sessao_db, tenant_id
) -> None:
    await _audita(sessao_db, tenant_id)  # a transação do teste segura a cadeia

    with contextlib.suppress(
        Exception
    ):  # o ponto de rede em si não interessa: só que o vigia olhou antes
        await ponto()

    assert len(rede_sem_trava.graves) == 1, nome
    assert next(iter(rede_sem_trava.graves.values())).startswith(
        f"rede chamada com a transação aberta: {nome.split(' ')[0]} "
    )
    rede_sem_trava.graves.clear()  # o vigia automático não falha este teste: a violação era a pedida
    await sessao_db.rollback()


async def test_lcr_em_cache_nao_chama_a_rede_nem_o_vigia(
    rede_sem_trava: Vigia, sessao_db, tenant_id
) -> None:
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from app.certificates import revogacao

    url = "https://lcr.invalida/guardada.crl"
    revogacao._cache[f"{url}|{('01' * 32)}"] = (
        None,
        "guardada",
        datetime.now(UTC) + timedelta(hours=1),
    )
    await _audita(sessao_db, tenant_id)
    emissor = SimpleNamespace(fingerprint=lambda algoritmo: b"\x01" * 32)

    with contextlib.suppress(Exception):
        await revogacao._lcr(url, emissor, None, datetime.now(UTC))  # type: ignore[arg-type]

    assert rede_sem_trava.graves == {} and rede_sem_trava.conferencias == 0
    await sessao_db.rollback()


def test_modo_desligado_nao_liga_nada(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.rede_sem_trava import ligar

    isolado = Vigia()
    ligar(monkeypatch, isolado, {"desligado"})
    assert not event.contains(Pool, "checkout", isolado.conexoes.ao_pegar)


def test_ligar_e_desligar_registram_e_tiram_o_ouvinte_do_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.rede_sem_trava import desligar, ligar

    isolado = Vigia()
    ligar(monkeypatch, isolado, set())
    assert event.contains(Pool, "checkout", isolado.conexoes.ao_pegar)
    assert event.contains(Pool, "checkin", isolado.conexoes.ao_devolver)
    desligar(isolado)
    assert not event.contains(Pool, "checkout", isolado.conexoes.ao_pegar)
    assert not event.contains(Pool, "checkin", isolado.conexoes.ao_devolver)


def test_ligar_que_falha_depois_de_registrar_nao_deixa_ouvinte_no_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Se um nome interno mudar e `ligar` falhar depois do `event.listen`, os ouvintes saem do `Pool` do mesmo jeito."""
    from app.nfe import transporte as transporte_sefaz

    from tests.rede_sem_trava import instalado

    isolado = Vigia()
    monkeypatch.delattr(transporte_sefaz.ClienteSefaz, "chamar")
    with pytest.raises(AttributeError), instalado(monkeypatch, isolado, set()):
        pytest.fail("não devia chegar aqui: `ligar` falha antes")
    assert not event.contains(Pool, "checkout", isolado.conexoes.ao_pegar)
    assert not event.contains(Pool, "checkin", isolado.conexoes.ao_devolver)


def test_instalado_registra_dentro_e_tira_ao_sair(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.rede_sem_trava import instalado

    isolado = Vigia()
    with instalado(monkeypatch, isolado, set()):
        assert event.contains(Pool, "checkout", isolado.conexoes.ao_pegar)
        assert event.contains(Pool, "checkin", isolado.conexoes.ao_devolver)
    assert not event.contains(Pool, "checkout", isolado.conexoes.ao_pegar)
    assert not event.contains(Pool, "checkin", isolado.conexoes.ao_devolver)


def test_desligar_sem_nada_registrado_nao_falha() -> None:
    from tests.rede_sem_trava import desligar

    desligar(Vigia())


def test_modo_sensivel_tira_o_cache_da_conferencia_icp(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.certificates import conferencia

    from tests.rede_sem_trava import desligar, ligar

    isolado = Vigia()
    ligar(monkeypatch, isolado, {"sensivel"})
    try:
        conferencia._cache["fp"] = object()  # type: ignore[assignment]
        assert conferencia._cache.get("fp") is None
        assert conferencia._cache.get("fp", "padrão") == "padrão"
        assert len(conferencia._cache) == 0
    finally:
        desligar(isolado)


def test_modos_vem_do_ambiente(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.rede_sem_trava import modos_do_ambiente

    monkeypatch.delenv("REDE_SEM_TRAVA", raising=False)
    assert modos_do_ambiente() == set()
    monkeypatch.setenv("REDE_SEM_TRAVA", "lista,,sensivel")
    assert modos_do_ambiente() == {"lista", "sensivel"}


class TestConclusao:
    """O que o fim do teste faz com o que o vigia viu, em cada modo."""

    def _vigia(self, *, grave: bool = False, aviso: bool = False, conferencias: int = 0) -> Vigia:
        vigia = Vigia(conferencias=conferencias, segundos=0.25)
        if grave:
            vigia.graves["g"] = "GRAVE: cabeça da cadeia"
        if aviso:
            vigia.avisos["a"] = "AVISO: advisory"
        return vigia

    @pytest.fixture(autouse=True)
    def _arquivos(self, tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
        import tests.rede_sem_trava as modulo

        monkeypatch.setattr(modulo, "ARQUIVO_DA_LISTA", tmp_path / "lista" / "l.txt")
        monkeypatch.setattr(modulo, "ARQUIVO_DO_CUSTO", tmp_path / "custo" / "c.txt")

    def test_grave_falha_o_teste_com_a_mensagem(self) -> None:
        from tests.rede_sem_trava import _concluir

        with pytest.raises(pytest.fail.Exception, match="GRAVE: cabeça da cadeia"):
            _concluir(self._vigia(grave=True, aviso=True), set())

    def test_aviso_so_falha_no_modo_estrito(self) -> None:
        from tests.rede_sem_trava import _concluir

        _concluir(self._vigia(aviso=True), set())
        with pytest.raises(pytest.fail.Exception, match="AVISO: advisory"):
            _concluir(self._vigia(aviso=True), {"estrito"})

    def test_sem_nada_a_dizer_nao_falha(self) -> None:
        from tests.rede_sem_trava import _concluir

        _concluir(self._vigia(), {"estrito"})

    def test_lista_grava_tudo_e_o_custo_sem_falhar(self, tmp_path) -> None:
        from tests.rede_sem_trava import _concluir

        _concluir(self._vigia(grave=True, aviso=True, conferencias=3), {"lista"})
        _concluir(self._vigia(aviso=True), {"lista"})

        lista = (tmp_path / "lista" / "l.txt").read_text(encoding="utf-8")
        assert lista.count("GRAVE") == 1 and lista.count("AVISO") == 2
        custo = (tmp_path / "custo" / "c.txt").read_text(encoding="utf-8")
        conferencias, segundos, teste = custo.rstrip("\n").split("\t")
        assert (conferencias, segundos) == ("3", "0.2500") and custo.endswith("\n")
        assert teste.endswith("::test_lista_grava_tudo_e_o_custo_sem_falhar")

    def test_lista_sem_conferencia_nao_grava_custo(self, tmp_path) -> None:
        from tests.rede_sem_trava import _concluir

        _concluir(self._vigia(), {"lista"})
        assert not (tmp_path / "custo").exists()


async def test_o_vigia_devolve_o_que_o_ponto_de_rede_devolve() -> None:
    """O vigia observa e deixa passar: a resposta (e a exceção) são as do ponto de rede de verdade."""
    from app.nfse import executor

    assert await executor.em_thread(lambda: 42) == 42
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(204))
    ) as http:
        resposta = await http.post("https://destino.exemplo/hook")
    assert resposta.status_code == 204
    from app.nfe.transporte import ErroTransporte

    with pytest.raises(ErroTransporte, match="sem rede"):
        await _soap()
