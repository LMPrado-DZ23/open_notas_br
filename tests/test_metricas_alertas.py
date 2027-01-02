"""Séries que os alertas usam precisam existir e mudar de valor.

Um alerta escrito sobre métrica que ninguém incrementa é pior que alerta nenhum: parece cobertura e
nunca dispara. Estes testes fixam as quatro séries que o `ops/observability/alerts.yml` consulta:

    opennotas_emissao_total{autorizador,resultado}
    opennotas_dlq_itens{status}
    opennotas_emissao_pendentes
    opennotas_circuito_estado{circuito}   (já existia; teste garante que continua)

E fixam também o caminho de falha: banco fora não pode derrubar o scrape.
"""

from __future__ import annotations

from app.core.metrics import Registro, renderizar_estado


class TestContadorDeEmissao:
    def test_conta_por_autorizador_e_resultado(self) -> None:
        registro_local = Registro()

        registro_local.registrar_emissao(autorizador="sefinnacional", resultado="autorizada")
        registro_local.registrar_emissao(autorizador="sefinnacional", resultado="autorizada")
        registro_local.registrar_emissao(autorizador="sefinnacional", resultado="rejeitada")

        texto = registro_local.renderizar()
        assert (
            'opennotas_emissao_total{autorizador="sefinnacional",resultado="autorizada"} 2' in texto
        )
        assert (
            'opennotas_emissao_total{autorizador="sefinnacional",resultado="rejeitada"} 1' in texto
        )

    def test_declara_help_e_type(self) -> None:
        texto = Registro().renderizar()

        assert "# HELP opennotas_emissao_total" in texto
        assert "# TYPE opennotas_emissao_total counter" in texto

    def test_limpar_zera_o_contador(self) -> None:
        registro_local = Registro()
        registro_local.registrar_emissao(autorizador="a", resultado="autorizada")
        registro_local.limpar()

        assert registro_local.emissoes() == {}

    def test_rotulos_ausentes_viram_desconhecido(self) -> None:
        registro_local = Registro()
        registro_local.registrar_emissao(autorizador="", resultado="")

        assert ("desconhecido", "desconhecido") in registro_local.emissoes()


class TestGaugesDeEstado:
    def test_renderiza_dlq_e_pendentes(self) -> None:
        texto = renderizar_estado(
            dlq={"pendente": 3, "descartado": 1}, pendentes=7, revogacoes_por_registrar=2
        )

        assert 'opennotas_dlq_itens{status="pendente"} 3' in texto
        assert 'opennotas_dlq_itens{status="descartado"} 1' in texto
        assert "opennotas_emissao_pendentes 7" in texto
        assert "opennotas_revogacoes_por_registrar 2" in texto
        assert "# TYPE opennotas_dlq_itens gauge" in texto
        assert "# TYPE opennotas_emissao_pendentes gauge" in texto

    def test_sem_dlq_ainda_declara_a_serie(self) -> None:
        """Série ausente faz `sum(...) > 0` virar "sem dados", não "zero": o alerta nunca abriria."""
        texto = renderizar_estado(dlq={}, pendentes=0, revogacoes_por_registrar=0)

        assert "opennotas_emissao_pendentes 0" in texto
        assert "# HELP opennotas_dlq_itens" in texto


class TestEndpointMetrics:
    async def test_metrics_traz_as_series_novas(self, monkeypatch) -> None:
        from app.main import criar_app
        from httpx import ASGITransport, AsyncClient

        app = criar_app()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as cliente:
            resposta = await cliente.get("/metrics")

        assert resposta.status_code == 200
        for serie in (
            "opennotas_emissao_total",
            "opennotas_dlq_itens",
            "opennotas_emissao_pendentes",
            "opennotas_worker_batimento",
            "opennotas_circuito_estado",
            "opennotas_circuito_empresas_paradas",
        ):
            assert serie in resposta.text, f"série ausente no /metrics: {serie}"

    async def test_banco_fora_nao_derruba_o_scrape(self, monkeypatch) -> None:
        """Alerta de worker parado não pode depender de o banco estar de pé."""
        from contextlib import asynccontextmanager

        from app.main import criar_app
        from httpx import ASGITransport, AsyncClient

        @asynccontextmanager
        async def sessao_que_falha():
            raise RuntimeError("banco fora")
            yield  # pragma: no cover

        monkeypatch.setattr("app.db.session.obter_sessionmaker", lambda: sessao_que_falha)
        app = criar_app()

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as cliente:
            resposta = await cliente.get("/metrics")

        assert resposta.status_code == 200
        assert "opennotas_worker_batimento" in resposta.text
        assert "opennotas_emissao_pendentes" in resposta.text

    async def test_segundo_scrape_usa_cache(self, monkeypatch) -> None:
        """O scrape de 15 s não pode virar duas agregações por requisição."""
        from app.main import criar_app
        from httpx import ASGITransport, AsyncClient

        chamadas = {"n": 0}
        original = None

        def contar():
            chamadas["n"] += 1
            return original()

        from app.db import session as modulo_sessao

        original = modulo_sessao.obter_sessionmaker
        monkeypatch.setattr(modulo_sessao, "obter_sessionmaker", contar)

        app = criar_app()
        monkeypatch.setattr("app.db.session.obter_sessionmaker", contar)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as cliente:
            await cliente.get("/metrics")
            primeiro = chamadas["n"]
            await cliente.get("/metrics")
            segundo = chamadas["n"]

        assert segundo == primeiro, "o segundo scrape dentro de 5 s deve usar o cache"


def test_eventos_conta_por_tipo_e_cstat() -> None:
    """Rótulos fechados: código do evento e `cStat`, sem tenant e sem chave de acesso."""
    from app.core.metrics import Registro

    metricas = Registro()
    metricas.registrar_evento(tipo="110111", cstat="135")
    metricas.registrar_evento(tipo="110111", cstat="135")
    metricas.registrar_evento(tipo="110110", cstat="573")

    assert metricas.eventos() == {("110111", "135"): 2, ("110110", "573"): 1}
