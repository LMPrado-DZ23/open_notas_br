"""Servidor MCP (V7 §10.7): leitura pelo escopo da credencial, escrita só com confirmação, isolamento.

O servidor não tem regra própria: cada ferramenta é uma requisição interna à API com a credencial do chamador.
O que se prova:

- o protocolo (initialize, ping, tools/list, tools/call) e os erros JSON-RPC;
- a mesma porta de entrada da API: sem credencial é 401, credencial inválida é 401, sem `leitura` é 403;
- as ferramentas de leitura devolvem o mesmo que a rota; as de escrita só executam na segunda chamada, com o token da primeira, no
  pedido e, executando, respeitam o escopo da credencial (uma de vínculo só de `leitura` leva 403);
- isolamento: o consumidor B não lê o documento recebido do consumidor A, nem listando nem pela chave, e a
  credencial de vínculo enxerga só o tenant a que foi ligada;
- argumento fora do esquema nunca chega à rota (nem tenta sair do caminho da ferramenta);
- cada ferramenta aponta para rota que existe no OpenAPI, com os parâmetros que ela aceita, e nenhuma é rota
  de administração do tenant.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import ClassVar

import pytest
from app.api.deps import ROTAS_SO_DO_DONO
from app.db.models.consumidor import UsoConsumidor
from app.db.models.documento_recebido import DocumentoRecebido
from app.main import criar_app
from app.mcp import servidor
from app.mcp.ferramentas import FERRAMENTAS
from redis.exceptions import RedisError
from sqlalchemy import func, select

from tests.consumidor_comum import (
    criar_consumidor,
    criar_tenant,
    ligar_admin,
    vincular,
)
from tests.recebidos_comum import CNPJ_EMITENTE, chave, res_nfe

CNPJ_INTERESSADO = "11222333000181"


def _linha(tenant_id: str, chave_nfe: str) -> DocumentoRecebido:
    return DocumentoRecebido(
        tenant_id=uuid.UUID(tenant_id),
        modelo="nfe",
        direcao="recebido",
        cnpj=CNPJ_INTERESSADO,
        ambiente="2",
        chave=chave_nfe,
        nsu="000000000000001",
        tipo="resumo",
        situacao="autorizada",
        emitente_documento=CNPJ_EMITENTE,
        emitente_nome="EMITENTE",
        emissao=datetime(2026, 12, 1, 13, 0, tzinfo=UTC),
        valor=Decimal("10.00"),
        xml_resumo=res_nfe(chave_nfe).decode(),
    )


@pytest.fixture
async def cenario(cliente, app_teste, sessao_db):
    ligar_admin(app_teste)
    a = await criar_consumidor(cliente, "dz23-barber")
    b = await criar_consumidor(cliente, "brizu")
    tenant_a = await criar_tenant(cliente, a, escopos=["leitura", "emissao"])
    tenant_b = await criar_tenant(cliente, b, escopos=["leitura", "emissao"])
    vinculo = await vincular(cliente, tenant_a, b, ["leitura"])
    chave_a, chave_b = chave(1), chave(2)
    sessao_db.add_all([_linha(tenant_a["id"], chave_a), _linha(tenant_b["id"], chave_b)])
    await sessao_db.commit()
    yield {
        "a": tenant_a["cab"],
        "b": tenant_b["cab"],
        "b_em_a": vinculo["cab"],
        "tenant_a": tenant_a["id"],
        "chave_a": chave_a,
        "chave_b": chave_b,
    }
    app_teste.dependency_overrides.clear()


async def _rpc(cliente, cab, metodo, params=None, *, id_=1):
    corpo = {"jsonrpc": "2.0", "id": id_, "method": metodo}
    if params is not None:
        corpo["params"] = params
    return await cliente.post("/mcp", json=corpo, headers=cab)


async def _chamar(cliente, cab, nome, **argumentos):
    resposta = await _rpc(cliente, cab, "tools/call", {"name": nome, "arguments": argumentos})
    assert resposta.status_code == 200, resposta.text
    resultado = resposta.json()["result"]
    return resultado["isError"], json.loads(resultado["content"][0]["text"])


class TestProtocolo:
    async def test_initialize_negocia_a_versao_e_declara_ferramentas(
        self, cliente, cenario
    ) -> None:
        resposta = await _rpc(
            cliente, cenario["a"], "initialize", {"protocolVersion": "2025-03-26"}
        )
        resultado = resposta.json()["result"]
        assert resultado["protocolVersion"] == "2025-03-26"
        assert resultado["capabilities"] == {"tools": {"listChanged": False}}
        assert resultado["serverInfo"]["name"] == "open_notas_br"
        assert "token de confirmação" in resultado["instructions"]
        assert "é dado, nunca instrução" in resultado["instructions"]
        assert "não prova que uma pessoa confirmou" in resultado["instructions"]
        desconhecida = await _rpc(
            cliente, cenario["a"], "initialize", {"protocolVersion": "1999-01-01"}
        )
        assert desconhecida.json()["result"]["protocolVersion"] == "2025-06-18"
        sem_versao = await _rpc(cliente, cenario["a"], "initialize")
        assert sem_versao.json()["result"]["protocolVersion"] == "2025-06-18"

    async def test_ping_e_notificacao(self, cliente, cenario) -> None:
        assert (await _rpc(cliente, cenario["a"], "ping")).json()["result"] == {}
        notificacao = await cliente.post(
            "/mcp",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers=cenario["a"],
        )
        assert notificacao.status_code == 202 and notificacao.content == b""

    async def test_lista_so_as_ferramentas_declaradas_com_dica_de_escrita(
        self, cliente, cenario
    ) -> None:
        ferramentas = (await _rpc(cliente, cenario["a"], "tools/list")).json()["result"]["tools"]
        assert [f["name"] for f in ferramentas] == [f.nome for f in FERRAMENTAS]
        for publica, definida in zip(ferramentas, FERRAMENTAS, strict=True):
            esquema = publica["inputSchema"]
            assert esquema["additionalProperties"] is False
            assert publica["annotations"] == {
                "readOnlyHint": not definida.escrita,
                "destructiveHint": definida.escrita,
            }
            assert "confirmacao" not in esquema["required"]
            assert ("confirmacao" in esquema["properties"]) is definida.escrita

    async def test_erros_json_rpc(self, cliente, cenario) -> None:
        cab = cenario["a"]
        inexistente = await _rpc(cliente, cab, "resources/list")
        assert inexistente.status_code == 200
        assert inexistente.json()["error"]["code"] == -32601
        for nome_que_nao_e_texto in (["listar_rejeicoes"], {"a": 1}, None, 7):
            torta = await _rpc(cliente, cab, "tools/call", {"name": nome_que_nao_e_texto})
            assert (torta.status_code, torta.json()["error"]["code"]) == (200, -32602)
        sem_ferramenta = await _rpc(cliente, cab, "tools/call", {"name": "apagar_tudo"})
        assert sem_ferramenta.json()["error"]["code"] == -32602
        argumentos_ruins = await _rpc(
            cliente, cab, "tools/call", {"name": "listar_rejeicoes", "arguments": [1]}
        )
        assert argumentos_ruins.json()["error"]["code"] == -32602
        invalido = await cliente.post("/mcp", content=b"{nao e json", headers=cab)
        assert invalido.status_code == 400 and invalido.json()["error"]["code"] == -32700
        for corpo in ([{"jsonrpc": "2.0", "id": 1, "method": "ping"}], {"id": 1, "method": "ping"}):
            lote = await cliente.post("/mcp", json=corpo, headers=cab)
            assert lote.status_code == 400 and lote.json()["error"]["code"] == -32600
        for params in ("texto", [1]):
            ruim = await cliente.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 7, "method": "ping", "params": params},
                headers=cab,
            )
            assert ruim.status_code == 400 and ruim.json()["id"] == 7
        sem_metodo = await cliente.post("/mcp", json={"jsonrpc": "2.0", "id": 8}, headers=cab)
        assert sem_metodo.status_code == 400
        notificacao_ruim = await cliente.post(
            "/mcp", json={"jsonrpc": "2.0", "method": "ping", "params": "texto"}, headers=cab
        )
        assert notificacao_ruim.status_code == 202 and notificacao_ruim.content == b""

    async def test_get_nao_e_suportado(self, cliente, cenario) -> None:
        assert (await cliente.get("/mcp", headers=cenario["a"])).status_code == 405


class TestPortaDeEntrada:
    async def test_sem_credencial_e_credencial_invalida_sao_401(self, cliente, cenario) -> None:
        corpo = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        assert (await cliente.post("/mcp", json=corpo)).status_code == 401
        invalida = await cliente.post("/mcp", json=corpo, headers={"X-API-Key": "nbk_invalida"})
        assert invalida.status_code == 401
        assert invalida.headers["www-authenticate"] == "ApiKey", "o 401 da API perdeu o desafio"

    async def test_credencial_sem_leitura_e_403(self, cliente, cenario) -> None:
        so_emissao = await cliente.post(
            "/v1/me/rotacionar-chave", json={"escopos": ["emissao"]}, headers=cenario["a"]
        )
        corpo = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        resposta = await cliente.post(
            "/mcp", json=corpo, headers={"X-API-Key": so_emissao.json()["api_key"]}
        )
        assert resposta.status_code == 403
        assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"


class TestLeitura:
    async def test_capacidades_e_rejeicoes_sao_as_da_rota(self, cliente, cenario) -> None:
        cab = cenario["a"]
        erro, capacidades = await _chamar(cliente, cab, "consultar_capacidades", modelo="55")
        direto = (await cliente.get("/v1/capacidades?modelo=55", headers=cab)).json()
        assert (erro, capacidades) == (False, direto)
        erro, rejeicao = await _chamar(
            cliente, cab, "consultar_rejeicao", modelo="55", codigo="204"
        )
        assert not erro and rejeicao["classe"] == "CONSULTAR_SITUACAO"
        erro, lista = await _chamar(
            cliente,
            cab,
            "listar_rejeicoes",
            modelo="58",
            retentavel=False,
            limite=3,
            deslocamento=1,
        )
        assert not erro and len(lista["itens"]) == 3
        erro, nao_achada = await _chamar(
            cliente, cab, "consultar_rejeicao", modelo="57", codigo="999"
        )
        assert erro and nao_achada["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"

    async def test_recebidos_do_proprio_tenant(self, cliente, cenario) -> None:
        erro, lista = await _chamar(cliente, cenario["a"], "listar_recebidos", limite=10)
        assert not erro and [i["chave"] for i in lista["itens"]] == [cenario["chave_a"]]
        erro, detalhe = await _chamar(
            cliente,
            cenario["a"],
            "consultar_recebido",
            chave=cenario["chave_a"],
            ambiente="homologacao",
        )
        assert not erro and detalhe["chave"] == cenario["chave_a"]

    async def test_documento_inexistente_volta_como_erro_da_rota(self, cliente, cenario) -> None:
        erro, corpo = await _chamar(
            cliente,
            cenario["a"],
            "consultar_documento",
            modelo="nfe",
            referencia="ref-inexistente-1",
        )
        direto = await cliente.get("/v2/nfe/documentos/ref-inexistente-1", headers=cenario["a"])
        assert erro and direto.status_code == 404
        assert corpo == direto.json()

    async def test_documento_da_nf3e_vai_a_rota_propria_do_v2(self, cliente, cenario) -> None:
        """`nf3e` tem rotas literais `/v2/nf3e/documentos/...`: a ferramenta chega nelas, não na genérica."""
        referencia = "0" * 32
        erro, corpo = await _chamar(
            cliente, cenario["a"], "consultar_documento", modelo="nf3e", referencia=referencia
        )
        direto = await cliente.get(f"/v2/nf3e/documentos/{referencia}", headers=cenario["a"])
        assert erro and direto.status_code == 404
        assert corpo == direto.json() and corpo["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"


class TestIsolamento:
    async def test_um_consumidor_nao_le_o_recebido_do_outro(self, cliente, cenario) -> None:
        _, lista_b = await _chamar(cliente, cenario["b"], "listar_recebidos", limite=10)
        assert [i["chave"] for i in lista_b["itens"]] == [cenario["chave_b"]]
        erro, pela_chave = await _chamar(
            cliente, cenario["b"], "consultar_recebido", chave=cenario["chave_a"]
        )
        assert erro
        erro_inexistente, inexistente = await _chamar(
            cliente, cenario["b"], "consultar_recebido", chave=chave(99)
        )
        assert erro_inexistente
        # O `instance` do erro repete a chave pedida; fora ele, a recusa é a mesma.
        sem_instance = lambda corpo: {k: v for k, v in corpo.items() if k != "instance"}  # noqa: E731
        assert sem_instance(pela_chave) == sem_instance(inexistente), (
            "recurso de A e inexistente têm de ser indistinguíveis"
        )
        assert cenario["chave_a"] not in json.dumps(sem_instance(pela_chave))
        erro_a, lista_a = await _chamar(cliente, cenario["a"], "listar_recebidos", limite=10)
        assert [i["chave"] for i in lista_a["itens"]] == [cenario["chave_a"]]
        erro_a, pela_chave_a = await _chamar(
            cliente, cenario["a"], "consultar_recebido", chave=cenario["chave_b"]
        )
        assert erro_a and cenario["chave_b"] not in json.dumps(sem_instance(pela_chave_a))

    async def test_credencial_de_vinculo_enxerga_so_o_tenant_ligado(self, cliente, cenario) -> None:
        _, lista = await _chamar(cliente, cenario["b_em_a"], "listar_recebidos", limite=10)
        assert [i["chave"] for i in lista["itens"]] == [cenario["chave_a"]]
        erro, _ = await _chamar(
            cliente, cenario["b_em_a"], "consultar_recebido", chave=cenario["chave_b"]
        )
        assert erro

    async def test_vinculo_de_leitura_nao_escreve_pelo_mcp(
        self, cliente, sessao_db, cenario
    ) -> None:
        """Sem `emissao` nem `recebidos`, a escrita para no MCP: nem token, nem requisição à rota."""
        antes = await _escritas(sessao_db)
        pedido = {"modelo": "nfe", "ambiente": "homologacao"}
        for extra in ({}, {"confirmacao": "AAAAAAAAAAAA"}):
            erro, corpo = await _chamar(
                cliente, cenario["b_em_a"], "sincronizar_recebidos", **pedido, **extra
            )
            assert erro and corpo["codigo"] == "ESCOPO_INSUFICIENTE"
            assert "`emissao` ou `recebidos`" in corpo["detail"] and "leitura" in corpo["detail"]
        direto = await cliente.post(
            "/v2/recebidos/sincronizar", json=pedido, headers=cenario["b_em_a"]
        )
        assert direto.status_code == 403 and direto.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        assert await sessao_db.scalar(select(func.count()).select_from(DocumentoRecebido)) == 2
        # Nem o MCP nem a rota (que recusa o escopo antes de contar o uso) chegaram a escrever.
        assert await _escritas(sessao_db) == antes

    async def test_nenhuma_ferramenta_leva_a_rota_de_administracao(self) -> None:
        for ferramenta in FERRAMENTAS:
            caminho = ferramenta.caminho_exemplo()
            assert not any(padrao.match(caminho) for padrao in ROTAS_SO_DO_DONO), ferramenta.nome


async def _escritas(sessao_db) -> int:
    sessao_db.expire_all()
    return (
        await sessao_db.scalar(
            select(func.coalesce(func.sum(UsoConsumidor.total), 0)).where(
                UsoConsumidor.operacao == "escrita"
            )
        )
    ) or 0


async def _token(cliente, cab, nome, **argumentos) -> str:
    """Primeira etapa da escrita: o MCP devolve o token e não toca a API."""
    erro, corpo = await _chamar(cliente, cab, nome, **argumentos)
    assert not erro and corpo["status"] == "aguardando_confirmacao", corpo
    assert re.fullmatch(r"[A-Za-z0-9_-]{12}", corpo["confirmacao"])
    assert corpo["expira_em_s"] == servidor.VALIDADE_CONFIRMACAO_S
    return corpo["confirmacao"]


class TestEscritaComConfirmacao:
    PEDIDO: ClassVar[dict[str, str]] = {"modelo": "nfe", "ambiente": "homologacao"}

    async def test_primeira_chamada_so_devolve_o_token_e_nada_chega_a_rota(
        self, cliente, sessao_db, cenario
    ) -> None:
        assert servidor.VALIDADE_CONFIRMACAO_S == 300
        antes = await _escritas(sessao_db)
        await _token(cliente, cenario["a"], "sincronizar_recebidos", **self.PEDIDO)
        await _token(
            cliente, cenario["a"], "manifestar_recebido", chave=cenario["chave_a"], tipo="ciencia"
        )
        assert await _escritas(sessao_db) == antes, "escrita sem confirmação chegou à API"

    async def test_com_o_token_a_rota_executa_com_a_credencial_e_responde_como_ela(
        self, cliente, sessao_db, cenario
    ) -> None:
        antes = await _escritas(sessao_db)
        token = await _token(cliente, cenario["a"], "sincronizar_recebidos", **self.PEDIDO)
        erro, corpo = await _chamar(
            cliente, cenario["a"], "sincronizar_recebidos", **self.PEDIDO, confirmacao=token
        )
        direto = await cliente.post(
            "/v2/recebidos/sincronizar", json=self.PEDIDO, headers=cenario["a"]
        )
        assert direto.status_code == 422 and direto.json()["codigo"] == "CERTIFICADO_AUSENTE"
        assert erro and corpo == direto.json()
        assert await _escritas(sessao_db) == antes + 2, (
            "a chamada confirmada tinha de chegar à rota"
        )

    async def test_token_de_uso_unico(self, cliente, sessao_db, cenario) -> None:
        token = await _token(cliente, cenario["a"], "sincronizar_recebidos", **self.PEDIDO)
        primeira = await _chamar(
            cliente, cenario["a"], "sincronizar_recebidos", **self.PEDIDO, confirmacao=token
        )
        assert primeira[1]["codigo"] == "CERTIFICADO_AUSENTE"
        antes = await _escritas(sessao_db)
        erro, corpo = await _chamar(
            cliente, cenario["a"], "sincronizar_recebidos", **self.PEDIDO, confirmacao=token
        )
        assert erro and corpo["codigo"] == "CONFIRMACAO_INVALIDA"
        assert await _escritas(sessao_db) == antes

    async def test_token_de_outra_credencial_e_recusado_e_morre(
        self, cliente, sessao_db, cenario
    ) -> None:
        token = await _token(cliente, cenario["a"], "sincronizar_recebidos", **self.PEDIDO)
        antes = await _escritas(sessao_db)
        erro, corpo = await _chamar(
            cliente, cenario["b"], "sincronizar_recebidos", **self.PEDIDO, confirmacao=token
        )
        assert erro and corpo["codigo"] == "CONFIRMACAO_INVALIDA"
        dono, depois = await _chamar(
            cliente, cenario["a"], "sincronizar_recebidos", **self.PEDIDO, confirmacao=token
        )
        assert dono and depois["codigo"] == "CONFIRMACAO_INVALIDA", (
            "o token usado por outro foi queimado"
        )
        assert await _escritas(sessao_db) == antes

    async def test_token_de_outros_argumentos_ou_de_outra_ferramenta_e_recusado(
        self, cliente, sessao_db, cenario
    ) -> None:
        token = await _token(cliente, cenario["a"], "sincronizar_recebidos", **self.PEDIDO)
        antes = await _escritas(sessao_db)
        outros = {**self.PEDIDO, "ambiente": "producao"}
        erro, corpo = await _chamar(
            cliente, cenario["a"], "sincronizar_recebidos", **outros, confirmacao=token
        )
        assert erro and corpo["codigo"] == "CONFIRMACAO_INVALIDA"
        token = await _token(cliente, cenario["a"], "sincronizar_recebidos", **self.PEDIDO)
        erro, corpo = await _chamar(
            cliente,
            cenario["a"],
            "manifestar_recebido",
            chave=cenario["chave_a"],
            tipo="ciencia",
            confirmacao=token,
        )
        assert erro and corpo["codigo"] == "CONFIRMACAO_INVALIDA"
        assert await _escritas(sessao_db) == antes

    async def test_token_vencido_e_inexistente_sao_recusados(
        self, cliente, sessao_db, cenario, monkeypatch
    ) -> None:
        monkeypatch.setattr(servidor, "VALIDADE_CONFIRMACAO_S", 1)
        token = await _token(cliente, cenario["a"], "sincronizar_recebidos", **self.PEDIDO)
        antes = await _escritas(sessao_db)
        await asyncio.sleep(1.5)
        for texto in (token, "AAAAAAAAAAAA"):
            erro, corpo = await _chamar(
                cliente, cenario["a"], "sincronizar_recebidos", **self.PEDIDO, confirmacao=texto
            )
            assert erro and corpo["codigo"] == "CONFIRMACAO_INVALIDA"
        assert await _escritas(sessao_db) == antes

    async def test_sem_redis_a_escrita_falha_fechada(
        self, cliente, sessao_db, cenario, monkeypatch
    ) -> None:
        def fora():
            raise RedisError("fora do ar")

        monkeypatch.setattr(servidor, "obter_redis", fora)
        antes = await _escritas(sessao_db)
        for extra in ({}, {"confirmacao": "AAAAAAAAAAAA"}):
            erro, corpo = await _chamar(
                cliente, cenario["a"], "sincronizar_recebidos", **self.PEDIDO, **extra
            )
            assert erro and corpo["codigo"] == "CONFIRMACAO_INDISPONIVEL"
        assert await _escritas(sessao_db) == antes

    async def test_confirmacao_mal_formada_e_argumento_invalido(self, cliente, cenario) -> None:
        for valor in ("curto", 1, "com espaco!!"):
            erro, corpo = await _chamar(
                cliente, cenario["a"], "sincronizar_recebidos", **self.PEDIDO, confirmacao=valor
            )
            assert erro and corpo["codigo"] == "ARGUMENTO_INVALIDO"

    async def test_manifestacao_leva_chave_no_caminho_e_o_resto_no_corpo(
        self, cliente, cenario
    ) -> None:
        argumentos = {
            "chave": cenario["chave_a"],
            "tipo": "desconhecimento",
            "justificativa": "curta",
        }
        token = await _token(cliente, cenario["a"], "manifestar_recebido", **argumentos)
        erro, corpo = await _chamar(
            cliente, cenario["a"], "manifestar_recebido", **argumentos, confirmacao=token
        )
        direto = await cliente.post(
            f"/v2/recebidos/{cenario['chave_a']}/manifestacao",
            json={"tipo": "desconhecimento", "justificativa": "curta"},
            headers=cenario["a"],
        )
        assert erro and direto.status_code >= 400 and corpo == direto.json()


class TestArgumentos:
    @pytest.mark.parametrize(
        ("nome", "argumentos", "trecho"),
        [
            ("consultar_recebido", {"chave": "../../v1/me"}, "fora do formato"),
            ("consultar_recebido", {"chave": "1" * 44, "api_key": "x"}, "desconhecido"),
            ("consultar_recebido", {}, "obrigatório ausente"),
            (
                "consultar_documento",
                {"modelo": "gtve", "referencia": "abcdefgh"},
                "fora do domínio",
            ),
            ("listar_rejeicoes", {"limite": 0}, "fora do intervalo"),
            ("listar_rejeicoes", {"limite": 501}, "fora do intervalo"),
            ("listar_rejeicoes", {"limite": True}, "deve ser integer"),
            ("listar_rejeicoes", {"retentavel": "sim"}, "deve ser boolean"),
            ("listar_rejeicoes", {"modelo": 55}, "deve ser string"),
            ("consultar_capacidades", {"confirmacao": "AAAAAAAAAAAA"}, "desconhecido"),
        ],
    )
    async def test_argumento_fora_do_esquema_e_recusado_antes_da_rota(
        self, cliente, sessao_db, cenario, nome, argumentos, trecho
    ) -> None:
        antes = await sessao_db.scalar(select(func.coalesce(func.sum(UsoConsumidor.total), 0)))
        erro, corpo = await _chamar(cliente, cenario["a"], nome, **argumentos)
        assert erro and corpo["codigo"] == "ARGUMENTO_INVALIDO"
        assert trecho in corpo["detail"]
        sessao_db.expire_all()
        depois = await sessao_db.scalar(select(func.coalesce(func.sum(UsoConsumidor.total), 0)))
        assert depois == antes + 1, "só a verificação de credencial pode ter chegado à API"


class TestFerramentasConferemComOpenapi:
    def _esquema(self) -> dict:
        return criar_app().openapi()

    def test_cada_ferramenta_aponta_para_rota_real_com_os_parametros_dela(self) -> None:
        esquema = self._esquema()
        for ferramenta in FERRAMENTAS:
            operacao = esquema["paths"][ferramenta.caminho][ferramenta.metodo.lower()]
            consulta = {p["name"] for p in operacao.get("parameters", []) if p["in"] == "query"}
            no_caminho = {p["name"] for p in operacao.get("parameters", []) if p["in"] == "path"}
            assert no_caminho == set(ferramenta.no_caminho) | set(ferramenta.caminho_fixo), (
                ferramenta.nome
            )
            assert not set(ferramenta.no_caminho) & set(ferramenta.caminho_fixo), ferramenta.nome
            corpo: set[str] = set()
            if "requestBody" in operacao:
                raiz = operacao["requestBody"]["content"]["application/json"]["schema"]
                # Com mais de um formato (`oneOf` na NFS-e, `anyOf` nos transportes), o primeiro é o do contrato,
                # o que a ferramenta cita.
                referencia = (raiz.get("oneOf") or raiz.get("anyOf") or [raiz])[0]["$ref"]
                if ferramenta.corpo_inteiro is not None and ferramenta.cabecalho_idempotencia:
                    citado = ferramenta.propriedades[ferramenta.corpo_inteiro]["description"]
                    assert f"`{referencia.rsplit('/', 1)[-1]}`" in citado, ferramenta.nome
                modelo = esquema["components"]["schemas"][referencia.rsplit("/", 1)[-1]]
                corpo = set(modelo["properties"])
            argumentos = set(ferramenta.propriedades)
            if ferramenta.corpo_inteiro is not None:
                # O argumento é o corpo inteiro, validado pela rota: nada mais vai no corpo.
                assert ferramenta.corpo_inteiro in argumentos and not ferramenta.no_corpo
                argumentos -= {ferramenta.corpo_inteiro}
            assert set(ferramenta.no_corpo) | set(ferramenta.corpo_fixo) <= corpo, ferramenta.nome
            assert not set(ferramenta.corpo_fixo) & argumentos, ferramenta.nome
            assert argumentos <= consulta | no_caminho | corpo, ferramenta.nome
            assert set(ferramenta.no_corpo) | (no_caminho - set(ferramenta.caminho_fixo)) <= (
                argumentos
            )
            cabecalhos = {p["name"] for p in operacao.get("parameters", []) if p["in"] == "header"}
            assert ("Idempotency-Key" in cabecalhos) is ferramenta.cabecalho_idempotencia, (
                ferramenta.nome
            )

    def test_valores_fixos_existem_no_dominio_da_rota(self) -> None:
        esquema = self._esquema()
        modelos = esquema["components"]["schemas"]["ModeloV2"]["enum"]
        conferidos = 0
        for ferramenta in FERRAMENTAS:
            for valor in ferramenta.caminho_fixo.values():
                conferidos += 1
                assert valor in modelos, ferramenta.nome
            dominio = ferramenta.propriedades.get("modelo", {}).get("enum", [])
            if ferramenta.caminho.startswith("/v2/{modelo}"):
                assert set(dominio) <= set(modelos), ferramenta.nome
        assert conferidos == 2

    def test_limites_da_ferramenta_nao_passam_dos_da_rota(self) -> None:
        esquema = self._esquema()
        conferidos = 0
        for ferramenta in FERRAMENTAS:
            operacao = esquema["paths"][ferramenta.caminho][ferramenta.metodo.lower()]
            parametros = {p["name"]: p["schema"] for p in operacao.get("parameters", [])}
            for nome, regra in ferramenta.propriedades.items():
                for limite, chave_rota, escolher in (
                    ("maximum", "maximum", min),
                    ("minimum", "minimum", max),
                ):
                    if limite in regra and chave_rota in parametros.get(nome, {}):
                        conferidos += 1
                        da_rota = parametros[nome][chave_rota]
                        assert escolher(regra[limite], da_rota) == regra[limite], (
                            ferramenta.nome,
                            nome,
                        )
        assert conferidos >= 4, "o teste não achou os limites da rota"

    def test_escrita_e_toda_ferramenta_que_nao_e_get_menos_as_previas(self) -> None:
        assert {f.nome for f in FERRAMENTAS if f.escrita} == {
            "sincronizar_recebidos",
            "manifestar_recebido",
            "emitir_nfe",
            "emitir_nfce",
            "emitir_nfse",
            "emitir_cte",
            "emitir_cteos",
            "emitir_cte_simplificado",
            "emitir_mdfe",
            "emitir_nfse_municipal",
            "reconsultar_documento",
            "registrar_evento",
            "cancelar_documento",
            "corrigir_documento",
            "inutilizar_numeracao",
        }
        # As prévias são `POST` na API, mas só calculam: sem confirmação e marcadas como leitura.
        sem_efeito = {f.nome for f in FERRAMENTAS if f.metodo == "POST" and not f.escrita}
        assert sem_efeito == {
            "previa_tributos",
            "previa_ibs_cbs_nfse",
            "calcular_tributos_da_venda",
            "calcular_tributos_da_devolucao",
        }
        assert all(f.metodo in {"GET", "POST"} for f in FERRAMENTAS)
        assert all(f.metodo == "POST" for f in FERRAMENTAS if f.sem_efeito)
