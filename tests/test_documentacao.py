"""`llms.txt` e a documentação em Markdown, gerados do OpenAPI vivo (V7 §10.7).

O que se prova:

- as rotas públicas entregam os arquivos versionados, iguais ao que `app.documentacao` gera do OpenAPI do código;
- as rotas entregam o arquivo lido na partida;
- toda rota do OpenAPI aparece nos dois textos (nenhuma lista à mão) e rota fora do esquema não aparece;
- os arquivos versionados (`llms.txt`, `docs/API.md`) conferem com a API e o `--check` reprova o defasado;
- a conversão de tipos, parâmetros e corpo cobre os formatos do OpenAPI.
"""

from __future__ import annotations

import asyncio

import fastapi.applications
import pytest
from app import documentacao
from app.main import criar_app, lifespan
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from scripts import gerar_llms

METODOS = ("get", "post", "put", "patch", "delete")


def _rotas() -> list[str]:
    return [
        f"`{metodo.upper()} {caminho}`"
        for caminho, item in criar_app().openapi()["paths"].items()
        for metodo in item
        if metodo in METODOS
    ]


PUBLICADAS = ("/openapi.json", "/llms.txt", "/api.md")


@pytest.fixture
def sem_gerador(monkeypatch):
    """Processo recém-subido em que gerar o esquema é erro."""

    def gerar(**_: object) -> dict[str, object]:
        raise AssertionError("esquema gerado fora dos scripts")

    monkeypatch.setattr(fastapi.applications, "get_openapi", gerar)
    documentacao.publicado.cache_clear()
    return criar_app()


def _http(app, **transporte) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app, **transporte), base_url="http://test")


class TestArquivoLidoNaPartida:
    async def test_primeiras_leituras_juntas_entregam_o_arquivo(self, sem_gerador) -> None:
        async with _http(sem_gerador) as http:
            respostas = await asyncio.gather(*(http.get(c) for c in PUBLICADAS * 3))
        assert {r.status_code for r in respostas} == {200}
        assert documentacao.publicado.cache_info().misses == len(PUBLICADAS)

    @pytest.mark.parametrize("caminho", PUBLICADAS)
    async def test_health_responde_durante_a_primeira_leitura(self, sem_gerador, caminho) -> None:
        """A entrega não depende de outro pedido."""
        entregando, liberado = asyncio.Event(), asyncio.Event()
        enviados: list[dict] = []

        async def enviar(mensagem: dict) -> None:
            enviados.append(mensagem)
            entregando.set()
            await liberado.wait()

        async def receber() -> dict:
            return {"type": "http.request", "body": b"", "more_body": False}

        escopo = {
            "type": "http",
            "method": "GET",
            "path": caminho,
            "raw_path": caminho.encode(),
            "query_string": b"",
            "headers": [],
        }
        leitura = asyncio.create_task(sem_gerador(escopo, receber, enviar))
        await entregando.wait()
        async with _http(sem_gerador) as http:
            assert (await http.get("/health/live")).status_code == 200
        assert not leitura.done()
        liberado.set()
        await leitura
        assert enviados[0]["status"] == 200

    async def test_a_partida_ja_deixa_o_contrato_lido(self, monkeypatch) -> None:
        # O encerramento fecha o cliente do processo: o que outro teste abriu é de outro laço.
        monkeypatch.setattr("app.core.redis._redis", None)
        documentacao.publicado.cache_clear()
        async with lifespan(FastAPI()):
            assert documentacao.publicado.cache_info().currsize == len(PUBLICADAS)

    async def test_sem_o_arquivo_o_processo_nao_sobe(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setattr(documentacao, "RAIZ", tmp_path)
        documentacao.publicado.cache_clear()
        with pytest.raises(FileNotFoundError):
            async with lifespan(FastAPI()):
                pass


class TestOpenApiEntregue:
    async def test_e_o_contrato_do_codigo(self, cliente) -> None:
        resposta = await cliente.get("/openapi.json")
        assert resposta.headers["content-type"] == "application/json"
        assert resposta.json() == criar_app().openapi()

    async def test_atras_de_proxy_aponta_o_prefixo(self) -> None:
        async with _http(criar_app(), root_path="/fiscal/") as http:
            contrato = (await http.get("/openapi.json")).json()
            paginas = [(await http.get(p)).text for p in ("/docs", "/redoc")]
        assert contrato.pop("servers") == [{"url": "/fiscal"}]
        assert contrato == criar_app().openapi()
        assert all("/fiscal/openapi.json" in pagina for pagina in paginas)

    async def test_paginas_leem_o_contrato_da_mesma_origem(self, cliente) -> None:
        for pagina in ("/docs", "/redoc"):
            resposta = await cliente.get(pagina)
            assert resposta.status_code == 200
            assert "/openapi.json" in resposta.text and "open_notas_br" in resposta.text
        for caminho in ("/openapi.json", "/docs", "/redoc"):
            assert (await cliente.head(caminho)).status_code == 200


class TestRotas:
    async def test_servem_o_que_o_gerador_produz_sem_credencial(self, cliente) -> None:
        esquema = criar_app().openapi()
        llms = await cliente.get("/llms.txt")
        assert llms.status_code == 200
        assert llms.headers["content-type"].startswith("text/plain")
        assert llms.text == documentacao.llms_txt(esquema)
        markdown = await cliente.get("/api.md")
        assert markdown.status_code == 200
        assert markdown.headers["content-type"].startswith("text/markdown")
        assert markdown.text == documentacao.markdown_da_api(esquema)

    def test_toda_rota_do_openapi_aparece_nos_dois_textos(self) -> None:
        esquema = criar_app().openapi()
        llms, markdown = documentacao.llms_txt(esquema), documentacao.markdown_da_api(esquema)
        rotas = _rotas()
        assert len(rotas) > 150
        faltando = [r for r in rotas if r not in llms or f"### {r}" not in markdown]
        assert not faltando, faltando
        novas = ("`GET /v1/capacidades`", "`GET /v1/rejeicoes`", "`POST /mcp`", "`GET /llms.txt`")
        for nova in novas:
            assert nova in rotas and nova in llms

    def test_llms_txt_segue_o_formato_e_aponta_a_autenticacao_e_o_mcp(self) -> None:
        texto = documentacao.llms_txt(criar_app().openapi())
        linhas = texto.splitlines()
        assert linhas[0] == "# open_notas_br" and linhas[2].startswith("> ")
        assert "`X-API-Key`" in texto and "token de confirmação" in texto
        assert "[Referência da API em Markdown](/api.md)" in texto


class TestArquivosVersionados:
    def test_conferem_com_a_api(self) -> None:
        assert gerar_llms.principal(["--check"]) == 0

    def test_check_reprova_o_defasado_e_a_geracao_corrige(
        self, tmp_path, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(gerar_llms, "RAIZ", tmp_path)
        (tmp_path / "docs").mkdir()
        assert gerar_llms.principal(["--check"]) == 1
        assert "defasados: llms.txt, docs/API.md" in capsys.readouterr().err
        assert gerar_llms.principal([]) == 0
        assert gerar_llms.principal(["--check"]) == 0
        (tmp_path / "docs" / "API.md").write_text("antigo", encoding="utf-8")
        assert gerar_llms.principal(["--check"]) == 1
        assert "defasados: docs/API.md" in capsys.readouterr().err


ESQUEMA = {
    "info": {"title": "Demo", "version": "9.9", "description": "Resumo curto.\n\nResto."},
    "paths": {
        "/a": {
            "get": {
                "tags": ["zeta"],
                "summary": "Sem parâmetro",
                "responses": {"200": {"description": "ok"}},
            },
            "parameters": [],
        },
        "/b/{id}": {
            "post": {
                "tags": ["alfa"],
                "summary": "Com tudo | barra",
                "parameters": [
                    {"name": "X-API-Key", "in": "header", "schema": {"type": "string"}},
                    {"name": "id", "in": "path", "required": True, "schema": {"type": "string"}},
                    {
                        "name": "modo",
                        "in": "query",
                        "schema": {"enum": ["a", "b"]},
                        "description": "um\ndois",
                    },
                    {"name": "q", "in": "query", "schema": {"anyOf": [{"type": "null"}]}},
                    {
                        "name": "r",
                        "in": "query",
                        "schema": {"anyOf": [{"$ref": "#/c/Modelo"}, {"type": "null"}]},
                    },
                    {
                        "name": "l",
                        "in": "query",
                        "schema": {"type": "array", "items": {"type": "integer"}},
                    },
                    {"name": "o", "in": "query", "schema": {}},
                ],
                "requestBody": {"content": {"application/json": {"schema": {"$ref": "#/c/Corpo"}}}},
                "responses": {"201": {"description": "criado"}, "422": {}},
            }
        },
        "/c": {"get": {"summary": "Sem tag", "responses": {}}},
    },
}


class TestConversao:
    def test_markdown_cobre_os_formatos_do_openapi(self) -> None:
        texto = documentacao.markdown_da_api(ESQUEMA)
        assert texto.startswith("# Demo — referência da API 9.9")
        assert texto.index("## alfa") < texto.index("## geral") < texto.index("## zeta")
        assert "### `POST /b/{id}`" in texto and "Com tudo \\| barra" in texto
        assert "| `id` | path | sim | string |  |" in texto
        assert "| `modo` | query | não | a\\|b | um dois |" in texto
        assert "| `q` | query | não | null |  |" in texto
        assert "| `r` | query | não | Modelo |  |" in texto
        assert "| `l` | query | não | lista de integer |  |" in texto
        assert "| `o` | query | não | objeto |  |" in texto
        assert "X-API-Key" not in texto.split("### `POST /b/{id}`")[1]
        assert "Corpo: `application/json`: Corpo" in texto
        assert "- `201`: criado" in texto and "- `422`: " in texto
        assert texto.count("Corpo:") == 1
        assert texto.endswith("\n") and not texto.endswith("\n\n")

    def test_rota_sem_parametro_nem_corpo_nao_ganha_tabela(self) -> None:
        trecho = documentacao.markdown_da_api(ESQUEMA).split("### `GET /a`")[1].split("###")[0]
        assert "| Parâmetro" not in trecho and "Corpo:" not in trecho
        assert "- `200`: ok" in trecho

    def test_llms_txt_resume_a_descricao_e_lista_as_rotas_por_area(self) -> None:
        texto = documentacao.llms_txt(ESQUEMA)
        assert texto.splitlines()[:3] == ["# Demo", "", "> Resumo curto."]
        assert "## alfa\n\n- `POST /b/{id}`: Com tudo \\| barra" in texto
        assert "- `GET /c`: Sem tag" in texto

    @pytest.mark.parametrize("area", ["geral", "zeta"])
    def test_area_sem_tag_vai_para_geral(self, area) -> None:
        assert f"## {area}" in documentacao.llms_txt(ESQUEMA)
