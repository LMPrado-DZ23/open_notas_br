"""`llms.txt` e a documentação em Markdown, gerados do OpenAPI vivo (V7 §10.7).

O que se prova:

- as duas rotas públicas servem exatamente o que `app.documentacao` gera do OpenAPI;
- toda rota do OpenAPI aparece nos dois textos (nenhuma lista à mão) e rota fora do esquema não aparece;
- os arquivos versionados (`llms.txt`, `docs/API.md`) conferem com a API e o `--check` reprova o defasado;
- a conversão de tipos, parâmetros e corpo cobre os formatos do OpenAPI.
"""

from __future__ import annotations

import pytest
from app import documentacao
from app.main import criar_app
from scripts import gerar_llms

METODOS = ("get", "post", "put", "patch", "delete")


def _rotas() -> list[str]:
    return [
        f"`{metodo.upper()} {caminho}`"
        for caminho, item in criar_app().openapi()["paths"].items()
        for metodo in item
        if metodo in METODOS
    ]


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
