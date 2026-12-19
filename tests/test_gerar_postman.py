"""Coleção Postman derivada do contrato (§63).

O que precisa ser provado:

1. a coleção versionada **não diverge** do `openapi.json` (`--check`);
2. toda requisição da coleção corresponde a uma rota que existe no contrato — nada de endpoint
   inventado, nada de rota removida que ficou na coleção;
3. o corpo é **esqueleto**, não exemplo de negócio inventado (CNPJ/valor fictício em coleção de
   gateway fiscal vira dado errado na mão de quem integra).
"""

from __future__ import annotations

import json

import pytest
from scripts import gerar_postman


@pytest.fixture
def contrato() -> dict:
    return json.loads(gerar_postman.OPENAPI.read_text(encoding="utf-8"))


class TestAntiDrift:
    def test_colecao_esta_em_dia_com_o_contrato(self) -> None:
        assert gerar_postman.main(["--check"]) == 0, (
            "docs/postman_collection.json divergiu do openapi.json. "
            "Rode: python -m scripts.gerar_postman"
        )

    def test_toda_requisicao_existe_no_contrato(self, contrato) -> None:
        colecao = json.loads(gerar_postman.DESTINO.read_text(encoding="utf-8"))
        caminhos = set(contrato["paths"])

        for pasta in colecao["item"]:
            for requisicao in pasta["item"]:
                caminho = "/" + "/".join(requisicao["request"]["url"]["path"])
                assert caminho in caminhos, f"rota inexistente na coleção: {caminho}"

    def test_contrato_nao_tem_rota_fora_da_colecao(self, contrato) -> None:
        colecao = json.loads(gerar_postman.DESTINO.read_text(encoding="utf-8"))
        na_colecao = {
            "/" + "/".join(req["request"]["url"]["path"])
            for pasta in colecao["item"]
            for req in pasta["item"]
        }
        metodos_ignorados = {"head", "options", "trace"}
        for caminho, operacoes in contrato["paths"].items():
            for metodo in operacoes:
                if metodo.lower() in metodos_ignorados:
                    continue
                assert caminho in na_colecao, f"rota fora da coleção: {metodo} {caminho}"


class TestCorpo:
    def test_corpo_e_esqueleto_e_nao_dado_inventado(self, contrato) -> None:
        colecao = json.loads(gerar_postman.DESTINO.read_text(encoding="utf-8"))

        corpos = [
            requisicao["request"]["body"]["raw"]
            for pasta in colecao["item"]
            for requisicao in pasta["item"]
            if "body" in requisicao["request"]
        ]
        assert corpos, "nenhuma requisição com corpo — a coleção não serve para testar POST"

        for corpo in corpos:
            # Esqueleto válido em JSON…
            json.loads(corpo)
            # …e sem dado de negócio inventado.
            for proibido in ("00000000000", "11.222.333", "12345678000199", "R$ "):
                assert proibido not in corpo, f"dado inventado no corpo: {proibido}"

    def test_api_key_usa_variavel_do_postman(self) -> None:
        colecao = json.loads(gerar_postman.DESTINO.read_text(encoding="utf-8"))
        requisicao = colecao["item"][0]["item"][0]

        cabecalhos = {c["key"]: c["value"] for c in requisicao["request"]["header"]}
        assert cabecalhos["X-API-Key"] == "{{api_key}}"


class TestEsqueleto:
    def test_string_vira_vazia_e_inteiro_vira_zero(self) -> None:
        assert gerar_postman._esqueleto({"type": "string"}) == ""
        assert gerar_postman._esqueleto({"type": "integer"}) == 0
        assert gerar_postman._esqueleto({"type": "boolean"}) is False

    def test_respeita_exemplo_do_schema_quando_existe(self) -> None:
        assert gerar_postman._esqueleto({"type": "string", "example": "abc"}) == "abc"

    def test_objeto_aninhado_e_derivado(self) -> None:
        schema = {
            "type": "object",
            "properties": {"nome": {"type": "string"}, "n": {"type": "integer"}},
        }
        assert gerar_postman._esqueleto(schema) == {"nome": "", "n": 0}


def _operacoes(contrato: dict):
    for caminho, operacoes in contrato["paths"].items():
        for metodo, operacao in operacoes.items():
            if metodo.lower() in {"get", "post", "put", "patch", "delete"}:
                yield metodo.upper(), caminho, operacao


def _cabecalhos_da_colecao() -> dict[tuple[str, str], dict]:
    colecao = json.loads(gerar_postman.DESTINO.read_text(encoding="utf-8"))
    return {
        (req["request"]["method"], "/" + "/".join(req["request"]["url"]["path"])): req
        for pasta in colecao["item"]
        for req in pasta["item"]
    }


def _parametros_de_cabecalho(contrato: dict, operacao: dict) -> list[dict]:
    achados = []
    for parametro in operacao.get("parameters", []):
        if "$ref" in parametro:
            parametro = contrato["components"]["parameters"][parametro["$ref"].rsplit("/", 1)[-1]]
        if parametro["in"] == "header" and parametro["name"].lower() not in {
            "x-api-key",
            "content-type",
        }:
            achados.append(parametro)
    return achados


class TestCabecalhosDaOperacao:
    """Quem importa a coleção não pode receber 422 por cabeçalho que o contrato exige."""

    def test_todo_cabecalho_obrigatorio_do_contrato_vai_ligado_e_com_valor(self, contrato) -> None:
        colecao = _cabecalhos_da_colecao()
        obrigatorios = 0
        for metodo, caminho, operacao in _operacoes(contrato):
            requisicao = colecao[(metodo, caminho)]["request"]
            na_colecao = {c["key"]: c for c in requisicao["header"]}
            for parametro in _parametros_de_cabecalho(contrato, operacao):
                item = na_colecao[parametro["name"]]
                if parametro.get("required"):
                    obrigatorios += 1
                    assert not item.get("disabled"), (metodo, caminho, parametro["name"])
                    assert item["value"], (metodo, caminho, parametro["name"])
                else:
                    assert item.get("disabled") is True, (metodo, caminho, parametro["name"])
        assert obrigatorios, "nenhum cabeçalho obrigatório no contrato: o teste não prova nada"

    def test_idempotency_key_cabe_nos_limites_do_parametro(self, contrato) -> None:
        colecao = _cabecalhos_da_colecao()
        vistos = 0
        for metodo, caminho, operacao in _operacoes(contrato):
            for parametro in _parametros_de_cabecalho(contrato, operacao):
                if parametro["name"] != "Idempotency-Key" or not parametro.get("required"):
                    continue
                vistos += 1
                item = {c["key"]: c for c in colecao[(metodo, caminho)]["request"]["header"]}
                valor = item["Idempotency-Key"]["value"]
                tamanho = (
                    36 if valor == "{{$guid}}" else 32
                )  # GUID, ou o GUID sem hífens da `referencia`
                assert valor in {"{{$guid}}", "{{idempotency_key}}"}, (metodo, caminho)
                assert parametro["schema"].get("minLength", 0) <= tamanho, (metodo, caminho)
                assert tamanho <= parametro["schema"].get("maxLength", tamanho), (metodo, caminho)
        assert vistos

    def test_v2_cabecalho_e_referencia_do_corpo_saem_iguais(self, contrato) -> None:
        """`IDEMPOTENCIA_CABECALHO_DIVERGENTE`: o cabeçalho tem de ser igual à `referencia` do corpo."""
        colecao = _cabecalhos_da_colecao()
        pareadas = 0
        for caminho in ("/v2/{modelo}/documentos", "/v2/vendas"):
            requisicao = colecao[("POST", caminho)]
            cabecalho = {c["key"]: c for c in requisicao["request"]["header"]}["Idempotency-Key"]
            corpo = json.loads(requisicao["request"]["body"]["raw"])
            assert cabecalho["value"] == corpo["referencia"] == "{{idempotency_key}}"
            (evento,) = requisicao["event"]
            script = "\n".join(evento["script"]["exec"])
            assert (
                evento["listen"] == "prerequest" and 'pm.variables.set("idempotency_key"' in script
            )
            pareadas += 1
        assert pareadas == 2

    def test_sem_referencia_no_corpo_o_cabecalho_e_o_guid_direto(self) -> None:
        colecao = _cabecalhos_da_colecao()
        nfe = colecao[("POST", "/v1/nfe/emitir")]
        cabecalho = {c["key"]: c for c in nfe["request"]["header"]}["Idempotency-Key"]
        assert cabecalho["value"] == "{{$guid}}" and not cabecalho.get("disabled")
        assert "event" not in nfe

    def test_rota_nova_com_cabecalho_sai_certa_sem_lista_fixa(self) -> None:
        contrato = {
            "paths": {
                "/v9/novo": {
                    "post": {
                        "tags": ["novo"],
                        "parameters": [
                            {
                                "name": "Idempotency-Key",
                                "in": "header",
                                "required": True,
                                "schema": {"type": "string", "minLength": 8, "maxLength": 120},
                            },
                            {"$ref": "#/components/parameters/Tenant"},
                            {"name": "X-Opcional", "in": "header", "schema": {"type": "string"}},
                        ],
                    }
                }
            },
            "components": {
                "parameters": {
                    "Tenant": {
                        "name": "X-Tenant",
                        "in": "header",
                        "required": True,
                        "schema": {"type": "string", "enum": ["a", "b"]},
                    }
                }
            },
        }
        colecao = gerar_postman.construir(contrato)
        cabecalhos = {c["key"]: c for c in colecao["item"][0]["item"][0]["request"]["header"]}
        assert cabecalhos["Idempotency-Key"]["value"] == "{{$guid}}"
        assert "disabled" not in cabecalhos["Idempotency-Key"]
        assert cabecalhos["X-Tenant"]["value"] == "a"
        assert cabecalhos["X-Opcional"] == {"key": "X-Opcional", "value": "", "disabled": True}

    def test_cabecalho_declarado_no_caminho_entra_e_o_da_operacao_prevalece(self) -> None:
        contrato = {
            "paths": {
                "/v9/novo": {
                    "parameters": [
                        {"name": "X-Do-Caminho", "in": "header", "schema": {"type": "string"}},
                        {"$ref": "#/components/parameters/Tenant"},
                        {
                            "name": "X-Dos-Dois",
                            "in": "header",
                            "description": "do caminho",
                            "schema": {"type": "string"},
                        },
                        {"name": "filtro", "in": "query", "schema": {"type": "string"}},
                        {"name": "X-Misto", "in": "header", "schema": {"type": "string"}},
                    ],
                    "post": {
                        "tags": ["novo"],
                        "parameters": [
                            {
                                "name": "X-Dos-Dois",
                                "in": "header",
                                "required": True,
                                "description": "da operação",
                                "schema": {"type": "string", "example": "op"},
                            },
                            # Mesmo nome, `in` diferente: não é o mesmo parâmetro, o cabeçalho do caminho fica.
                            {"name": "X-Misto", "in": "query", "schema": {"type": "string"}},
                            # O `$ref` do caminho e este são o mesmo (`X-Tenant`, header): vale o da operação.
                            {
                                "name": "X-Tenant",
                                "in": "header",
                                "required": True,
                                "schema": {"type": "string", "enum": ["b"]},
                            },
                        ],
                    },
                    "get": {"tags": ["novo"]},
                }
            },
            "components": {
                "parameters": {
                    "Tenant": {
                        "name": "X-Tenant",
                        "in": "header",
                        "required": True,
                        "schema": {"type": "string", "enum": ["a"]},
                    }
                }
            },
        }
        itens = {
            i["request"]["method"]: i for i in gerar_postman.construir(contrato)["item"][0]["item"]
        }
        post = {c["key"]: c for c in itens["POST"]["request"]["header"]}
        assert post["X-Do-Caminho"] == {"key": "X-Do-Caminho", "value": "", "disabled": True}
        assert post["X-Tenant"]["value"] == "b"
        assert post["X-Misto"] == {"key": "X-Misto", "value": "", "disabled": True}
        assert post["X-Dos-Dois"]["description"] == "da operação"
        assert post["X-Dos-Dois"]["value"] == "op" and not post["X-Dos-Dois"].get("disabled")
        assert "filtro" not in post
        chaves = [c["key"] for c in itens["POST"]["request"]["header"]]
        assert (
            chaves.count("X-Dos-Dois") == chaves.count("X-Tenant") == chaves.count("X-Misto") == 1
        )
        # Operação sem `parameters` próprios herda os do caminho.
        leitura = {c["key"] for c in itens["GET"]["request"]["header"]}
        assert {"X-Do-Caminho", "X-Tenant", "X-Dos-Dois", "X-Misto"} <= leitura


class TestValorDoCabecalho:
    def _valor(self, schema: dict, **extra) -> str:
        argumentos = {"obrigatorio": True, "pareado": False, "variaveis": {}} | extra
        return gerar_postman._valor_do_cabecalho("X-Qualquer", schema, **argumentos)

    def test_exemplo_padrao_e_enum_do_schema(self) -> None:
        assert self._valor({"type": "string", "example": "abc"}) == "abc"
        assert self._valor({"type": "string", "default": "padrao"}) == "padrao"
        assert (
            self._valor({"anyOf": [{"type": "string", "enum": ["x", "y"]}, {"type": "null"}]})
            == "x"
        )

    def test_obrigatorio_sem_valor_vira_variavel_da_colecao(self) -> None:
        variaveis: dict[str, str] = {}
        valor = self._valor({"type": "string"}, variaveis=variaveis)
        assert valor == "{{x_qualquer}}" and variaveis == {"x_qualquer": ""}

    def test_opcional_sem_valor_vai_vazio_e_sem_variavel(self) -> None:
        variaveis: dict[str, str] = {}
        assert self._valor({"type": "string"}, obrigatorio=False, variaveis=variaveis) == ""
        assert variaveis == {}

    def test_idempotency_key_fora_dos_limites_do_guid_reprova_a_geracao(self) -> None:
        chamar = gerar_postman._valor_do_cabecalho
        base = {"obrigatorio": True, "variaveis": {}}
        with pytest.raises(AssertionError, match="fora dos limites"):
            chamar("Idempotency-Key", {"type": "string", "maxLength": 20}, pareado=False, **base)
        with pytest.raises(AssertionError, match="fora dos limites"):
            chamar("Idempotency-Key", {"type": "string", "minLength": 40}, pareado=True, **base)
        assert chamar("Idempotency-Key", {"type": "string"}, pareado=False, **base) == "{{$guid}}"
        assert (
            chamar(
                "Idempotency-Key",
                {"anyOf": [{"type": "string", "maxLength": 120}]},
                pareado=True,
                **base,
            )
            == "{{idempotency_key}}"
        )
