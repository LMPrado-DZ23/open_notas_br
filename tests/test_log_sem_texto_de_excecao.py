"""Log de exceção: tipo e pilha, sem o texto da exceção de biblioteca (nem o da causa encadeada).

`logger.exception` e `exc_info=True` gravam `str(exc)` pelo traceback. O texto de exceção de biblioteca leva dado de quem
chamou (parâmetro de SQL, trecho de XML, CPF). Uma regra só, no formatador do log (`app.core.logging`), cobre as
chamadas do `app`, as das bibliotecas (uvicorn, arq, signxml) e `exc_info=True`: o do próprio `app` mantém a mensagem
(`descrever_erro`), o resto sai pelo tipo. Aqui se prova pela rota, pela tarefa do worker e por exceção encadeada.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from app.core.erro_seguro import formatar_excecao
from app.core.logging import FormatadorJSON, FormatadorTexto, configurar_logging
from app.db.session import obter_sessionmaker
from app.webhooks import service as webhook_service
from fastapi import FastAPI

MARCADOR = "MARCADOR-CPF-123.456.789-09"
PROPRIOS = ("uvicorn", "uvicorn.error", "arq", "arq.worker", "arq.jobs")


@pytest.fixture
def destino(capsys: pytest.CaptureFixture[str]) -> Iterator[Any]:
    """Log configurado como em produção (JSON em stdout), com o estado global do `logging` restaurado no fim.

    Devolve `ativar()`, que o teste chama no começo: o `capsys` troca o `sys.stdout` a cada fase do pytest, e o destino
    precisa pegar o da fase em que o teste roda.
    """
    raiz = logging.getLogger()
    nivel, manipuladores = raiz.level, list(raiz.handlers)
    antes = {
        n: (list(logging.getLogger(n).handlers), logging.getLogger(n).propagate) for n in PROPRIOS
    }

    def ativar() -> Any:
        for (
            nome
        ) in PROPRIOS:  # como o uvicorn e o arq deixam: destino e formato próprios, sem subir
            registro = logging.getLogger(nome)
            registro.addHandler(logging.StreamHandler())
            registro.propagate = False
        configurar_logging("DEBUG", json_output=True)
        capsys.readouterr()
        return lambda: capsys.readouterr().out

    try:
        yield ativar
    finally:
        raiz.handlers[:] = manipuladores
        raiz.setLevel(nivel)
        for nome, (handlers, propaga) in antes.items():
            registro = logging.getLogger(nome)
            registro.handlers[:] = handlers
            registro.propagate = propaga


def _levanta_encadeada() -> None:
    try:
        try:
            raise ValueError(MARCADOR)
        except ValueError as causa:
            raise RuntimeError(f"cpf {MARCADOR}") from causa
    except RuntimeError:
        logging.getLogger("teste.encadeada").exception("falhou")


class TestFormatarExcecao:
    def _exc(self, fabrica: Any) -> BaseException:
        try:
            fabrica()
        except BaseException as exc:
            return exc
        raise AssertionError("não levantou")

    def test_biblioteca_sai_pelo_tipo_e_com_a_pilha(self) -> None:
        def levantar() -> None:
            raise RuntimeError(MARCADOR)

        texto = formatar_excecao(self._exc(levantar))
        assert MARCADOR not in texto
        assert texto.startswith("Traceback (most recent call last):\n")
        assert "in levantar" in texto and texto.rstrip().endswith("RuntimeError")

    def test_excecao_do_app_mantem_a_mensagem(self) -> None:
        from app.batches.service import ErroDeLote

        def levantar() -> None:
            raise ErroDeLote("lote não encontrado")

        assert (
            formatar_excecao(self._exc(levantar))
            .rstrip()
            .endswith("ErroDeLote: lote não encontrado")
        )

    def test_causa_e_contexto_encadeados_tambem_sem_texto(self) -> None:
        def com_causa() -> None:
            try:
                raise ValueError(MARCADOR)
            except ValueError as causa:
                raise RuntimeError(MARCADOR) from causa

        def com_contexto() -> None:
            try:
                raise ValueError(MARCADOR)
            except ValueError:
                raise KeyError(MARCADOR) from None

        def com_contexto_implicito() -> None:
            try:
                raise ValueError(MARCADOR)
            except ValueError:
                raise KeyError(MARCADOR)  # noqa: B904 - o encadeamento implícito é o caso testado

        causa = formatar_excecao(self._exc(com_causa))
        assert MARCADOR not in causa
        assert "direct cause" in causa and causa.index("ValueError") < causa.index("RuntimeError")
        suprimido = formatar_excecao(self._exc(com_contexto))
        assert MARCADOR not in suprimido and "ValueError" not in suprimido, (
            "`from None` esconde o contexto"
        )
        implicito = formatar_excecao(self._exc(com_contexto_implicito))
        assert (
            MARCADOR not in implicito
            and "During handling" in implicito
            and "ValueError" in implicito
        )

    def test_ciclo_de_causas_nao_prende(self) -> None:
        a, b = RuntimeError("a"), RuntimeError("b")
        a.__cause__, b.__cause__ = b, a
        assert formatar_excecao(a).count("RuntimeError") == 2

    def test_excecao_sem_pilha_nao_tem_cabecalho_de_traceback(self) -> None:
        assert formatar_excecao(ValueError(MARCADOR)) == "ValueError\n"

    def test_limite_da_mensagem_do_app(self) -> None:
        from app.batches.service import ErroDeLote

        assert formatar_excecao(ErroDeLote("x" * 50), limite=5) == "ErroDeLote: xxxxx\n"


class TestFormatadores:
    def _registro(self, exc_info: Any) -> logging.LogRecord:
        return logging.LogRecord("t", logging.ERROR, __file__, 1, "falhou", (), exc_info)

    def test_json_traz_a_excecao_sem_o_texto(self) -> None:
        try:
            raise RuntimeError(MARCADOR)
        except RuntimeError:
            import sys

            saida = FormatadorJSON().format(self._registro(sys.exc_info()))
        assert MARCADOR not in saida
        assert "RuntimeError" in json.loads(saida)["excecao"]

    def test_texto_traz_a_excecao_sem_o_texto_mesmo_com_exc_text_de_outro_destino(self) -> None:
        import sys

        try:
            raise RuntimeError(MARCADOR)
        except RuntimeError:
            registro = self._registro(sys.exc_info())
        registro.exc_text = (
            f"Traceback ...\nRuntimeError: {MARCADOR}"  # o formatador de outro destino já passou
        )
        saida = FormatadorTexto().format(registro)
        assert MARCADOR not in saida and "RuntimeError" in saida

    def test_exc_info_sem_excecao_ativa_nao_quebra(self) -> None:
        registro = self._registro((None, None, None))
        assert FormatadorJSON().format(registro)
        assert FormatadorTexto().format(registro).endswith("falhou")


class TestNoDestinoDeProducao:
    def test_logger_exception_encadeada(self, destino: Any) -> None:
        lido = destino()
        _levanta_encadeada()
        saida = lido()
        assert MARCADOR not in saida
        linha = json.loads(saida.strip().splitlines()[-1])
        assert "ValueError" in linha["excecao"] and "RuntimeError" in linha["excecao"]
        assert "_levanta_encadeada" in linha["excecao"], "a pilha segue"

    def test_exc_info_true(self, destino: Any) -> None:
        lido = destino()
        try:
            raise RuntimeError(MARCADOR)
        except RuntimeError:
            logging.getLogger("teste.cep").warning("cache_falhou", exc_info=True)
        saida = lido()
        assert MARCADOR not in saida and "RuntimeError" in saida

    def test_uvicorn_e_arq_sobem_para_o_destino_unico(self, destino: Any) -> None:
        lido = destino()
        for nome in PROPRIOS:
            registro = logging.getLogger(nome)
            assert registro.propagate is True and registro.handlers == [], nome
        for nome in ("uvicorn.error", "arq.worker"):
            try:
                raise RuntimeError(MARCADOR)
            except RuntimeError:
                logging.getLogger(nome).exception("Exception in ASGI application")
        saida = lido()
        assert MARCADOR not in saida
        assert saida.count("RuntimeError") >= 2

    async def test_requisicao_falhou_pela_rota_com_excecao_encadeada(
        self, app_teste: FastAPI, banco_limpo: str, destino: Any
    ) -> None:
        lido = destino()

        @app_teste.get("/_falha-encadeada")
        async def _falha() -> dict[str, str]:
            try:
                raise ValueError(MARCADOR)
            except ValueError as causa:
                raise RuntimeError(f"cpf {MARCADOR}") from causa

        transporte = httpx.ASGITransport(app=app_teste, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transporte, base_url="http://test") as http:
            resposta = await http.get("/_falha-encadeada")

        saida = lido()
        assert resposta.status_code == 500 and MARCADOR not in resposta.text
        assert "requisicao_falhou" in saida
        assert MARCADOR not in saida, "nem a mensagem nem a da causa vão ao log"
        assert "RuntimeError" in saida and "ValueError" in saida

    async def test_tarefa_do_worker_com_erro_inesperado(
        self, cliente: httpx.AsyncClient, sessao_db: Any, destino: Any
    ) -> None:
        from tests.test_webhook_dois_workers import _enfileirar

        lido = destino()
        await _enfileirar(cliente, sessao_db)

        async def receptor(_: httpx.Request) -> httpx.Response:
            raise RuntimeError(f"cpf {MARCADOR}") from ValueError(MARCADOR)

        async with (
            obter_sessionmaker()() as sessao,
            httpx.AsyncClient(transport=httpx.MockTransport(receptor)) as http,
        ):
            await webhook_service.processar_pendentes(sessao, limite=1, cliente=http)

        saida = lido()
        assert "webhook_entrega_inesperada" in saida
        assert MARCADOR not in saida
        assert "RuntimeError" in saida
