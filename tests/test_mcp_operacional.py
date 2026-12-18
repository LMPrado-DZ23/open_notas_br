"""Servidor MCP operacional (V7 §10.7): emitir, acompanhar, cancelar, corrigir, inutilizar, imprimir e prever.

Cada ferramenta nova é uma rota que já existe; o que se prova aqui:

- a operação do dia a dia pelo MCP, em `simulacao` (SEFAZ simulada em processo; nada sai para autoridade nenhuma):
  emitir NF-e, consultar o andamento, gerar o PDF (base64 com o media type), carta de correção, cancelamento,
  inutilização e prévia de tributos; os demais documentos chegam à rota própria com a chave de idempotência;
- idempotência pela chave da rota: repetir a mesma chave não emite duas vezes;
- escopo: `tools/list` mostra a cada credencial só o que os escopos dela alcançam, e `tools/call` fora do escopo é
  recusado no MCP, sem chegar à rota;
- isolamento: o tenant B não lê nem altera nada do tenant A por nenhuma ferramenta, nem com o token de confirmação
  de A, e a chave de idempotência de A não devolve a B o documento de A;
- trilha: toda chamada de escrita (inclusive o pedido de confirmação e a recusa) fica na auditoria encadeada, com o
  tenant e o consumidor que agiram;
- contrato: `docs/MCP-CONTRATO.json` confere com o código (`scripts/gerar_contrato_mcp.py --check`).
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import uuid
from typing import Any

import pytest
from app.api import mcp as rota_mcp
from app.core import auditoria_cadeia
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.consumidor import UsoConsumidor
from app.db.models.contrato_v2 import DocumentoV2
from app.mcp import servidor
from app.mcp.contrato import VERSAO_CONTRATO, contrato
from app.mcp.ferramentas import FERRAMENTAS, POR_NOME
from app.tenants.service import CredencialRevogada
from app.versao import APP_VERSION
from redis.exceptions import RedisError
from scripts import gerar_contrato_mcp
from sqlalchemy import func, select

from tests.consumidor_comum import criar_consumidor, criar_tenant, ligar_admin, vincular
from tests.contrato_v2_comum import pedido, referencia
from tests.recebidos_comum import chave
from tests.test_fase2_certificado import SENHA, gerar_pfx

JUSTIFICATIVA = "Numeracao pulada por falha no sistema do emissor"
LEITURA = {f.nome for f in FERRAMENTAS if f.metodo == "GET"}
EVENTOS = {"cancelar_documento", "corrigir_documento"}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    yield
    registro_padrao.resetar()


async def _com_certificado(cliente, cab: dict) -> None:
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=cab,
    )
    assert enviado.status_code in (200, 201), enviado.text


@pytest.fixture
async def mundo(cliente, app_teste, transporte_falso):
    """Dois tenants que emitem (A e B, de consumidores diferentes) e credenciais de vínculo no tenant A."""
    ligar_admin(app_teste)
    dono_a, dono_b, terceiro = [await criar_consumidor(cliente) for _ in range(3)]
    tenant_a = await criar_tenant(cliente, dono_a, escopos=["leitura", "emissao"])
    tenant_b = await criar_tenant(cliente, dono_b, escopos=["leitura", "emissao"])
    for tenant in (tenant_a, tenant_b):
        await _com_certificado(cliente, tenant["cab"])
    leitor = await vincular(cliente, tenant_a, dono_b, ["leitura"])
    eventos = await vincular(cliente, tenant_a, terceiro, ["leitura", "eventos"])
    yield {
        "a": tenant_a["cab"],
        "b": tenant_b["cab"],
        "leitor": leitor["cab"],
        "eventos": eventos["cab"],
        "tenant_a": uuid.UUID(tenant_a["id"]),
        "tenant_b": uuid.UUID(tenant_b["id"]),
        "dono_a": uuid.UUID(dono_a["id"]),
        "dono_b": uuid.UUID(dono_b["id"]),
    }
    app_teste.dependency_overrides.clear()


async def _rpc(cliente, cab, metodo, params=None):
    corpo: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": metodo}
    if params is not None:
        corpo["params"] = params
    resposta = await cliente.post("/mcp", json=corpo, headers=cab)
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


async def _resultado(cliente, cab, nome, **argumentos) -> dict:
    return (await _rpc(cliente, cab, "tools/call", {"name": nome, "arguments": argumentos}))[
        "result"
    ]


async def _chamar(cliente, cab, nome, **argumentos) -> tuple[bool, Any]:
    resultado = await _resultado(cliente, cab, nome, **argumentos)
    return resultado["isError"], json.loads(resultado["content"][0]["text"])


async def _token(cliente, cab, nome, **argumentos) -> str:
    erro, corpo = await _chamar(cliente, cab, nome, **argumentos)
    assert not erro and corpo["status"] == "aguardando_confirmacao", corpo
    return corpo["confirmacao"]


async def _confirmado(cliente, cab, nome, **argumentos) -> tuple[bool, Any]:
    """As duas etapas da escrita: pede o token e repete com ele."""
    token = await _token(cliente, cab, nome, **argumentos)
    return await _chamar(cliente, cab, nome, **argumentos, confirmacao=token)


async def _emitida(cliente, cab, **extra) -> tuple[dict, dict]:
    corpo = pedido(**extra)
    erro, doc = await _confirmado(cliente, cab, "emitir_nfe", pedido=corpo)
    assert not erro and doc["estado"] == "autorizado", doc
    return corpo, doc


async def _nomes(cliente, cab) -> set[str]:
    return {f["name"] for f in (await _rpc(cliente, cab, "tools/list"))["result"]["tools"]}


async def _documentos(sessao_db) -> list[tuple[uuid.UUID, str]]:
    sessao_db.expire_all()
    linhas = await sessao_db.execute(select(DocumentoV2.tenant_id, DocumentoV2.referencia))
    return sorted((linha.tenant_id, linha.referencia) for linha in linhas)


async def _escritas(sessao_db) -> int:
    sessao_db.expire_all()
    total = await sessao_db.scalar(
        select(func.coalesce(func.sum(UsoConsumidor.total), 0)).where(
            UsoConsumidor.operacao == "escrita"
        )
    )
    return int(total or 0)


async def _trilha(sessao_db) -> list[AuditoriaEvento]:
    sessao_db.expire_all()
    eventos = await sessao_db.scalars(
        select(AuditoriaEvento)
        .where(AuditoriaEvento.recurso_tipo == "mcp")
        .order_by(AuditoriaEvento.criado_em, AuditoriaEvento.seq)
    )
    return list(eventos)


def _sem_instance(corpo: dict) -> dict:
    return {k: v for k, v in corpo.items() if k != "instance"}


class TestProtocolo:
    async def test_initialize_declara_versao_oficial_servidor_e_capacidades(
        self, cliente, mundo
    ) -> None:
        resultado = (await _rpc(cliente, mundo["a"], "initialize"))["result"]
        assert resultado["protocolVersion"] == "2025-06-18"
        assert resultado["protocolVersion"] in servidor.VERSOES
        assert resultado["serverInfo"] == {"name": "open_notas_br", "version": APP_VERSION}
        assert (
            resultado["capabilities"] == servidor.CAPACIDADES == {"tools": {"listChanged": False}}
        )
        assert "idempotentes" in resultado["instructions"]


class TestOperacaoPeloMcp:
    async def test_emitir_nfe_so_na_segunda_etapa_e_idempotente_pela_referencia(
        self, cliente, sessao_db, mundo
    ) -> None:
        corpo = pedido()
        token = await _token(cliente, mundo["a"], "emitir_nfe", pedido=corpo)
        assert await _documentos(sessao_db) == [], "o pedido de confirmação emitiu"
        erro, doc = await _chamar(
            cliente, mundo["a"], "emitir_nfe", pedido=corpo, confirmacao=token
        )
        assert not erro and doc["estado"] == "autorizado" and doc["ja_existia"] is False
        assert doc["autoridade"] == "simulador" and doc["ambiente"] == "simulacao"
        # O agente repete a mesma chave (outro token, mesma referência): o mesmo documento, sem emitir de novo.
        erro, repetido = await _confirmado(cliente, mundo["a"], "emitir_nfe", pedido=corpo)
        assert not erro and repetido["ja_existia"] is True and repetido["chave"] == doc["chave"]
        assert await _documentos(sessao_db) == [(mundo["tenant_a"], corpo["referencia"])]
        # Mesma chave com outro corpo: o conflito da rota, nada novo.
        outro = {**corpo, "destinatario": {**corpo["destinatario"], "nome": "Outro Nome"}}
        erro, conflito = await _confirmado(cliente, mundo["a"], "emitir_nfe", pedido=outro)
        assert erro and conflito["codigo"] == "IDEMPOTENCIA_CONFLITO"
        assert len(await _documentos(sessao_db)) == 1

    async def test_chave_de_idempotencia_ausente_nao_chega_a_rota(
        self, cliente, sessao_db, mundo
    ) -> None:
        antes = await _escritas(sessao_db)
        sem_referencia = {k: v for k, v in pedido().items() if k != "referencia"}
        for corpo in (sem_referencia, {**sem_referencia, "referencia": 123}, {"referencia": ""}):
            erro, recusa = await _chamar(cliente, mundo["a"], "emitir_nfe", pedido=corpo)
            assert erro and recusa["codigo"] == "ARGUMENTO_INVALIDO"
            assert "`pedido.referencia`" in recusa["detail"]
        erro, recusa = await _chamar(cliente, mundo["a"], "emitir_nfe", pedido="texto")
        assert erro and recusa["detail"] == "`pedido` deve ser object"
        assert await _escritas(sessao_db) == antes
        assert await _documentos(sessao_db) == []

    async def test_andamento_pdf_carta_de_correcao_e_cancelamento(self, cliente, mundo) -> None:
        cab = mundo["a"]
        corpo, doc = await _emitida(cliente, cab)
        ref = corpo["referencia"]
        erro, andamento = await _chamar(
            cliente, cab, "consultar_documento", modelo="nfe", referencia=ref
        )
        direto = await cliente.get(f"/v2/nfe/documentos/{ref}", headers=cab)
        assert not erro and andamento == direto.json() and andamento["chave"] == doc["chave"]

        resultado = await _resultado(
            cliente, cab, "gerar_representacao", modelo="nfe", referencia=ref, formato="a4"
        )
        pdf_direto = await cliente.get(f"/v2/nfe/documentos/{ref}/pdf?formato=a4", headers=cab)
        assert resultado["isError"] is False and pdf_direto.status_code == 200
        resumo, recurso = resultado["content"]
        recurso = recurso["resource"]
        pdf = base64.b64decode(recurso["blob"])
        assert pdf == pdf_direto.content and pdf.startswith(b"%PDF")
        assert recurso["mimeType"] == "application/pdf"
        assert recurso["uri"] == f"open-notas-br://v2/nfe/documentos/{ref}/pdf"
        assert json.loads(resumo["text"]) == {
            "media_type": "application/pdf",
            "bytes": len(pdf),
            "sha256": hashlib.sha256(pdf).hexdigest(),
        }

        correcao = {
            "modelo": "nfe",
            "referencia": ref,
            "idempotencia": referencia(),
            "dados": {"correcao": "Corrigir o endereco do destinatario para Rua C"},
        }
        erro, evento = await _confirmado(cliente, cab, "corrigir_documento", **correcao)
        assert not erro and evento["estado"] == "registrado" and evento["tipo"] == "carta_correcao"
        erro, repetido = await _confirmado(cliente, cab, "corrigir_documento", **correcao)
        assert not erro and repetido["ja_existia"] is True, "a mesma idempotência registrou de novo"

        cancelamento = {
            "modelo": "nfe",
            "referencia": ref,
            "idempotencia": referencia(),
            "dados": {"justificativa": "Cancelamento por erro de digitacao no pedido"},
        }
        erro, evento = await _confirmado(cliente, cab, "cancelar_documento", **cancelamento)
        assert not erro and evento["estado"] == "registrado" and evento["tipo"] == "cancelamento"
        _, andamento = await _chamar(
            cliente, cab, "consultar_documento", modelo="nfe", referencia=ref
        )
        assert andamento["estado"] == "cancelado"
        erro, linha = await _chamar(
            cliente, cab, "listar_eventos_documento", modelo="nfe", referencia=ref
        )
        direto = await cliente.get(f"/v2/nfe/documentos/{ref}/eventos", headers=cab)
        assert not erro and linha == direto.json()
        assert [e["tipo"] for e in linha] == ["carta_correcao", "cancelamento"]

    async def test_inutilizacao_e_idempotente_pela_referencia(self, cliente, mundo) -> None:
        argumentos = {
            "modelo": "nfe",
            "referencia": uuid.uuid4().hex,
            "ambiente": "simulacao",
            "uf": "GO",
            "serie": 40,
            "numero_inicial": 10,
            "numero_final": 12,
            "justificativa": JUSTIFICATIVA,
            "ano": "26",
        }
        erro, inutilizacao = await _confirmado(
            cliente, mundo["a"], "inutilizar_numeracao", **argumentos
        )
        assert not erro and inutilizacao["estado"] == "homologada"
        assert inutilizacao["ja_existia"] is False
        erro, repetida = await _confirmado(
            cliente, mundo["a"], "inutilizar_numeracao", **argumentos
        )
        assert not erro and repetida["ja_existia"] is True
        assert repetida["prova"] == inutilizacao["prova"]

    async def test_previas_calculam_sem_confirmacao_e_sem_trilha(
        self, cliente, sessao_db, mundo
    ) -> None:
        simulacao = {
            "itens": [{"descricao": "Produto", "quantidade": "2", "valor_unitario": "50.00"}],
            "tributos": [{"tributo": "ICMS", "aliquota": "18"}],
        }
        erro, previa = await _chamar(cliente, mundo["a"], "previa_tributos", pedido=simulacao)
        direto = await cliente.post("/v1/tributario/simular", json=simulacao, headers=mundo["a"])
        assert direto.status_code == 200 and (erro, previa) == (False, direto.json())
        ibs_cbs = {
            "valor_servico": "1000.00",
            "ano_fato_gerador": 2027,
            "aliquota_cbs": "0.088",
            "aliquota_ibs": "0.001",
        }
        erro, previa = await _chamar(cliente, mundo["a"], "previa_ibs_cbs_nfse", pedido=ibs_cbs)
        direto = await cliente.post("/v1/tax/simular", json=ibs_cbs, headers=mundo["a"])
        assert direto.status_code == 200 and (erro, previa) == (False, direto.json())
        assert await _trilha(sessao_db) == []

    @pytest.mark.parametrize(
        ("nome", "rota"),
        [
            ("emitir_nfce", "/v2/nfce/documentos"),
            ("emitir_nfse", "/v2/nfse-nacional/documentos"),
            ("emitir_cte", "/v2/cte/documentos"),
            ("emitir_cteos", "/v2/cteos/documentos"),
            ("emitir_cte_simplificado", "/v2/cte-simplificado/documentos"),
            ("emitir_mdfe", "/v2/mdfe/documentos"),
        ],
    )
    async def test_emissao_chega_a_rota_do_documento_com_a_chave_no_cabecalho(
        self, cliente, sessao_db, mundo, nome, rota
    ) -> None:
        """Pedido incompleto: a resposta é a da rota do documento (a validação dela), não a de outra."""
        corpo = {"referencia": referencia(), "ambiente": "simulacao"}
        erro, resposta = await _confirmado(cliente, mundo["a"], nome, pedido=corpo)
        direto = await cliente.post(
            rota, json=corpo, headers={**mundo["a"], "Idempotency-Key": corpo["referencia"]}
        )
        assert direto.status_code == 422 and erro and resposta == direto.json()
        sem_cabecalho = await cliente.post(rota, json=corpo, headers=mundo["a"])
        assert sem_cabecalho.status_code == 422 and sem_cabecalho.json() != resposta, (
            "sem o Idempotency-Key a rota responderia outra coisa: o MCP tinha de mandá-lo"
        )
        assert await _documentos(sessao_db) == []

    async def test_reconsulta_contingencia_e_lotes_respondem_como_a_rota(
        self, cliente, mundo
    ) -> None:
        cab = mundo["a"]
        erro, corpo = await _confirmado(
            cliente, cab, "reconsultar_documento", modelo="cte", referencia="ref-inexistente-1"
        )
        direto = await cliente.post("/v2/cte/documentos/ref-inexistente-1/reconsultar", headers=cab)
        assert direto.status_code == 404 and erro and corpo == direto.json()
        for nome, argumentos, caminho in (
            (
                "listar_contingencia",
                {"status": "pendente", "modelo": "55"},
                "/v1/contingencia?status=pendente&modelo=55",
            ),
            ("consultar_contingencia", {"chave": chave(1)}, f"/v1/contingencia/{chave(1)}"),
            ("listar_lotes", {"limite": 5, "deslocamento": 0}, "/v1/lotes?limite=5&deslocamento=0"),
            ("consultar_lote", {"lote_id": str(uuid.UUID(int=1))}, f"/v1/lotes/{uuid.UUID(int=1)}"),
        ):
            erro, corpo = await _chamar(cliente, cab, nome, **argumentos)
            direto = await cliente.get(caminho, headers=cab)
            assert (erro, corpo) == (direto.status_code >= 400, direto.json()), nome


class TestEscopos:
    async def test_lista_mostra_so_o_que_os_escopos_alcancam(self, cliente, mundo) -> None:
        todas = {f.nome for f in FERRAMENTAS}
        assert await _nomes(cliente, mundo["a"]) == todas
        assert await _nomes(cliente, mundo["leitor"]) == LEITURA
        assert await _nomes(cliente, mundo["eventos"]) == LEITURA | EVENTOS
        # Chave anterior ao conceito de escopo (sem lista): sem restrição na lista, como na rota.
        legado = await cliente.post(
            "/v1/tenants", json={"slug": f"legado-{uuid.uuid4().hex[:8]}", "nome": "Legado"}
        )
        assert legado.status_code in (200, 201), legado.text
        sem_restricao = {"X-API-Key": legado.json()["api_key"]}
        assert await _nomes(cliente, sem_restricao) == todas

    @pytest.mark.parametrize(
        ("nome", "argumentos"),
        [
            ("emitir_nfe", {"pedido": {"referencia": "a" * 32}}),
            ("previa_tributos", {"pedido": {}}),
            ("inutilizar_numeracao", {"modelo": "nfe"}),
            (
                "cancelar_documento",
                {
                    "modelo": "nfe",
                    "referencia": "ref-qualquer-1",
                    "idempotencia": "idem-qualquer-1",
                },
            ),
        ],
    )
    async def test_chamada_fora_do_escopo_e_recusada_antes_da_rota(
        self, cliente, sessao_db, mundo, nome, argumentos
    ) -> None:
        antes = await _escritas(sessao_db)
        for extra in ({}, {"confirmacao": "AAAAAAAAAAAA"}):
            erro, recusa = await _chamar(cliente, mundo["leitor"], nome, **argumentos, **extra)
            assert erro and recusa["codigo"] == "ESCOPO_INSUFICIENTE"
            assert f"`{nome}` exige o escopo `emissao`" in recusa["detail"]
            assert recusa["detail"].endswith("escopos desta credencial: leitura")
        assert await _escritas(sessao_db) == antes
        assert await _documentos(sessao_db) == []

    async def test_credencial_de_eventos_cancela_mas_nao_emite(
        self, cliente, sessao_db, mundo
    ) -> None:
        erro, recusa = await _chamar(cliente, mundo["eventos"], "emitir_nfe", pedido=pedido())
        assert erro and recusa["codigo"] == "ESCOPO_INSUFICIENTE"
        corpo, _ = await _emitida(cliente, mundo["a"])
        erro, evento = await _confirmado(
            cliente,
            mundo["eventos"],
            "cancelar_documento",
            modelo="nfe",
            referencia=corpo["referencia"],
            idempotencia=referencia(),
            dados={"justificativa": "Cancelamento por erro de digitacao no pedido"},
        )
        assert not erro and evento["estado"] == "registrado"


class TestIsolamento:
    """O tenant B nunca lê nem altera nada do tenant A, por nenhuma ferramenta."""

    async def test_b_nao_le_o_documento_de_a_por_nenhuma_ferramenta(self, cliente, mundo) -> None:
        corpo, _ = await _emitida(cliente, mundo["a"])
        inexistente = referencia()
        for nome, extra in (
            ("consultar_documento", {}),
            ("listar_eventos_documento", {}),
            ("gerar_representacao", {"formato": "a4"}),
        ):
            de_a = await _resultado(
                cliente, mundo["b"], nome, modelo="nfe", referencia=corpo["referencia"], **extra
            )
            nada = await _resultado(
                cliente, mundo["b"], nome, modelo="nfe", referencia=inexistente, **extra
            )
            assert de_a["isError"] and nada["isError"], nome
            assert len(de_a["content"]) == 1, "B recebeu o PDF de A"
            # A recusa repete a referência pedida; fora ela, é a mesma.
            corpo_de_a = json.loads(de_a["content"][0]["text"].replace(corpo["referencia"], "REF"))
            corpo_nada = json.loads(nada["content"][0]["text"].replace(inexistente, "REF"))
            assert corpo_de_a["codigo"] == "DOCUMENTO_NAO_ENCONTRADO", nome
            assert _sem_instance(corpo_de_a) == _sem_instance(corpo_nada), (
                f"{nome}: documento de A e inexistente têm de ser indistinguíveis para B"
            )

    async def test_b_nao_altera_o_documento_de_a(self, cliente, sessao_db, mundo) -> None:
        corpo, doc = await _emitida(cliente, mundo["a"])
        ref = corpo["referencia"]
        for nome, argumentos in (
            (
                "cancelar_documento",
                {"dados": {"justificativa": "Cancelamento por erro de digitacao no pedido"}},
            ),
            ("corrigir_documento", {"dados": {"correcao": "Corrigir o endereco do destinatario"}}),
        ):
            erro, recusa = await _confirmado(
                cliente,
                mundo["b"],
                nome,
                modelo="nfe",
                referencia=ref,
                idempotencia=referencia(),
                **argumentos,
            )
            assert erro and recusa["codigo"] == "DOCUMENTO_NAO_ENCONTRADO", nome
        erro, recusa = await _confirmado(
            cliente, mundo["b"], "reconsultar_documento", modelo="nfe", referencia=ref
        )
        assert erro and recusa["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"
        _, andamento = await _chamar(
            cliente, mundo["a"], "consultar_documento", modelo="nfe", referencia=ref
        )
        assert andamento["estado"] == "autorizado" and andamento["chave"] == doc["chave"]
        _, linha = await _chamar(
            cliente, mundo["a"], "listar_eventos_documento", modelo="nfe", referencia=ref
        )
        assert linha == []

    async def test_b_nao_usa_o_token_de_confirmacao_de_a(self, cliente, sessao_db, mundo) -> None:
        corpo, _ = await _emitida(cliente, mundo["a"])
        cancelamento = {
            "modelo": "nfe",
            "referencia": corpo["referencia"],
            "idempotencia": referencia(),
            "dados": {"justificativa": "Cancelamento por erro de digitacao no pedido"},
        }
        token_de_a = await _token(cliente, mundo["a"], "cancelar_documento", **cancelamento)
        erro, recusa = await _chamar(
            cliente, mundo["b"], "cancelar_documento", **cancelamento, confirmacao=token_de_a
        )
        assert erro and recusa["codigo"] == "CONFIRMACAO_INVALIDA"
        erro, depois = await _chamar(
            cliente, mundo["a"], "cancelar_documento", **cancelamento, confirmacao=token_de_a
        )
        assert erro and depois["codigo"] == "CONFIRMACAO_INVALIDA", (
            "o token tentado por B tinha de morrer"
        )
        # E o contrário: o token de B (para a emissão dele) não confirma a emissão de A.
        de_b = pedido()
        token_de_b = await _token(cliente, mundo["b"], "emitir_nfe", pedido=de_b)
        erro, recusa = await _chamar(
            cliente, mundo["a"], "emitir_nfe", pedido=de_b, confirmacao=token_de_b
        )
        assert erro and recusa["codigo"] == "CONFIRMACAO_INVALIDA"
        _, andamento = await _chamar(
            cliente, mundo["a"], "consultar_documento", modelo="nfe", referencia=corpo["referencia"]
        )
        assert andamento["estado"] == "autorizado"
        assert await _documentos(sessao_db) == [(mundo["tenant_a"], corpo["referencia"])]

    async def test_a_chave_de_idempotencia_de_a_nao_devolve_a_b_o_documento_de_a(
        self, cliente, sessao_db, mundo
    ) -> None:
        corpo, doc_a = await _emitida(cliente, mundo["a"])
        erro, doc_b = await _confirmado(cliente, mundo["b"], "emitir_nfe", pedido=corpo)
        # Mesmo emitente e mesma série nos dois tenants de teste: a chave pode coincidir, o documento não.
        assert not erro and doc_b["ja_existia"] is False and doc_a["ja_existia"] is False
        assert await _documentos(sessao_db) == sorted(
            [(mundo["tenant_a"], corpo["referencia"]), (mundo["tenant_b"], corpo["referencia"])]
        )

    async def test_leitor_de_a_nao_escreve_em_a(self, cliente, sessao_db, mundo) -> None:
        corpo, _ = await _emitida(cliente, mundo["a"])
        antes = await _escritas(sessao_db)
        for nome, argumentos in (
            (
                "cancelar_documento",
                {
                    "modelo": "nfe",
                    "referencia": corpo["referencia"],
                    "idempotencia": referencia(),
                    "dados": {"justificativa": "Cancelamento por erro de digitacao no pedido"},
                },
            ),
            ("emitir_nfe", {"pedido": pedido()}),
        ):
            erro, recusa = await _chamar(cliente, mundo["leitor"], nome, **argumentos)
            assert erro and recusa["codigo"] == "ESCOPO_INSUFICIENTE", nome
        assert await _escritas(sessao_db) == antes
        _, andamento = await _chamar(
            cliente,
            mundo["leitor"],
            "consultar_documento",
            modelo="nfe",
            referencia=corpo["referencia"],
        )
        assert andamento["estado"] == "autorizado", "o leitor lê o tenant ao qual foi ligado"


class TestTrilha:
    async def test_toda_escrita_fica_na_trilha_com_tenant_e_consumidor(
        self, cliente, sessao_db, mundo, monkeypatch
    ) -> None:
        corpo, _ = await _emitida(cliente, mundo["a"])
        await _chamar(
            cliente, mundo["a"], "consultar_documento", modelo="nfe", referencia=corpo["referencia"]
        )
        await _chamar(cliente, mundo["leitor"], "emitir_nfe", pedido=pedido())
        await _chamar(cliente, mundo["a"], "emitir_nfe", pedido={"sem": "referencia"})
        await _chamar(cliente, mundo["a"], "emitir_nfe", pedido=corpo, confirmacao="AAAAAAAAAAAA")

        def fora():
            raise RedisError("fora do ar")

        monkeypatch.setattr(servidor, "obter_redis", fora)
        await _chamar(cliente, mundo["a"], "emitir_nfe", pedido=corpo)

        trilha = await _trilha(sessao_db)
        assert [(e.acao, e.resultado) for e in trilha] == [
            ("mcp.emitir_nfe", "confirmacao_pedida"),
            ("mcp.emitir_nfe", "http_201"),
            ("mcp.emitir_nfe", "escopo_insuficiente"),
            ("mcp.emitir_nfe", "argumento_invalido"),
            ("mcp.emitir_nfe", "confirmacao_invalida"),
            ("mcp.emitir_nfe", "confirmacao_indisponivel"),
        ]
        assert all(e.tenant_id == mundo["tenant_a"] for e in trilha), (
            "a leitura não entra; tudo é do tenant A"
        )
        consumidores = [e.consumidor_id for e in trilha]
        assert consumidores == [mundo["dono_a"]] * 2 + [mundo["dono_b"]] + [mundo["dono_a"]] * 3
        assert all(e.ator for e in trilha)
        assert trilha[0].ator != trilha[2].ator, "o ator é a credencial que agiu (dono ou vínculo)"
        assert trilha[1].recurso_id == corpo["referencia"]
        assert trilha[1].detalhe == {
            "ferramenta": "emitir_nfe",
            "modelo": "nfe",
            "idempotency_key": corpo["referencia"],
        }
        assert trilha[3].recurso_id is None and trilha[3].detalhe == {
            "ferramenta": "emitir_nfe",
            "modelo": "nfe",
        }
        texto = json.dumps([e.detalhe for e in trilha])
        assert "Consumidor Teste" not in texto and "11144477735" not in texto, (
            "dado do pedido na trilha"
        )
        relatorio = await auditoria_cadeia.verificar(sessao_db, cadeia_id=mundo["tenant_a"])
        assert all(cadeia.integra for cadeia in relatorio.cadeias)

    async def test_trilha_do_evento_guarda_o_modelo_do_argumento(
        self, cliente, sessao_db, mundo
    ) -> None:
        await _chamar(
            cliente,
            mundo["a"],
            "cancelar_documento",
            modelo="cte",
            referencia="ref-qualquer-1",
            idempotencia="idem-qualquer-1",
        )
        (evento,) = await _trilha(sessao_db)
        assert evento.acao == "mcp.cancelar_documento" and evento.resultado == "confirmacao_pedida"
        assert evento.detalhe == {
            "ferramenta": "cancelar_documento",
            "modelo": "cte",
            "idempotency_key": "idem-qualquer-1",
        }


class TestPortaDeEntrada:
    async def test_credencial_que_cai_entre_as_duas_leituras_e_401(
        self, cliente, mundo, monkeypatch
    ) -> None:
        async def revogada(db, chave):
            raise CredencialRevogada("revogada agora")

        monkeypatch.setattr(rota_mcp, "credencial_da_chave", revogada)
        resposta = await cliente.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=mundo["a"]
        )
        assert resposta.status_code == 401
        assert resposta.headers["www-authenticate"] == "ApiKey"


class TestContrato:
    async def test_contrato_versionado_confere_com_o_codigo(self) -> None:
        assert gerar_contrato_mcp.principal(["--check"]) == 0

    async def test_contrato_divergente_reprova_e_o_gerador_corrige(
        self, tmp_path, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(gerar_contrato_mcp, "RAIZ", tmp_path)
        (tmp_path / "docs").mkdir()
        assert gerar_contrato_mcp.principal(["--check"]) == 1, "arquivo ausente passou"
        assert gerar_contrato_mcp.principal([]) == 0
        assert gerar_contrato_mcp.principal(["--check"]) == 0
        arquivo = tmp_path / gerar_contrato_mcp.DESTINO
        arquivo.write_text(arquivo.read_text(encoding="utf-8").replace("emitir_nfe", "emitir_x"))
        assert gerar_contrato_mcp.principal(["--check"]) == 1
        assert "gerar_contrato_mcp" in capsys.readouterr().err

    async def test_contrato_e_o_que_o_servidor_anuncia(self, cliente, app_teste, mundo) -> None:
        documento = contrato(app_teste.openapi())
        assert documento["contrato"] == VERSAO_CONTRATO
        assert documento["protocolVersion"]["aceitas"] == list(servidor.VERSOES)
        anunciadas = (await _rpc(cliente, mundo["a"], "tools/list"))["result"]["tools"]
        por_nome = {f["nome"]: f for f in documento["ferramentas"]}
        assert [f["name"] for f in anunciadas] == list(por_nome)
        for publica in anunciadas:
            descrita = por_nome[publica["name"]]
            assert descrita["inputSchema"] == publica["inputSchema"]
            assert descrita["annotations"] == publica["annotations"]
            assert descrita["escopos"] == list(POR_NOME[publica["name"]].escopos())
        escrita = [f for f in documento["ferramentas"] if f["escrita"]]
        assert all(f["confirmacao_em_duas_etapas"] for f in escrita)
        emissoes = [f for f in escrita if f["nome"].startswith("emitir_")]
        assert len(emissoes) == 7 and all(
            f["idempotencia"] == {"argumento": "pedido.referencia", "cabecalho": "Idempotency-Key"}
            for f in emissoes
        )
        assert por_nome["gerar_representacao"]["resposta"] == {
            "formato": "pdf",
            "rota": {"status": 200, "media_type": "application/pdf", "esquema": None},
        }
        assert re.fullmatch(
            r"lista de \w+", por_nome["listar_eventos_documento"]["resposta"]["rota"]["esquema"]
        )
