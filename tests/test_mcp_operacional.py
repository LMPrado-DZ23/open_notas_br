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
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest
from app.api import mcp as rota_mcp
from app.core import auditoria_cadeia
from app.core.config import Settings
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.consumidor import UsoConsumidor
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.tenant import Tenant
from app.mcp import servidor
from app.mcp.contrato import VERSAO_CONTRATO, contrato
from app.mcp.ferramentas import FERRAMENTAS, POR_NOME, Ferramenta
from app.tenants.service import CredencialRevogada
from app.versao import APP_VERSION
from redis.exceptions import RedisError
from scripts import gerar_contrato_mcp
from sqlalchemy import func, select, text, update

from tests import seguranca_inventario as inventario
from tests import seguranca_sonda as sonda
from tests.consumidor_comum import criar_consumidor, criar_tenant, ligar_admin, vincular
from tests.contrato_v2_comum import pedido, referencia
from tests.recebidos_comum import chave
from tests.seguranca_rotas import cenario
from tests.test_apuracao import COMPETENCIA, preparar
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_seguranca_bola import (
    ROTAS_PUBLICAS,
    TABELAS_DA_CREDENCIAL,
    _foto_de_a,
    _normalizar,
    _pedido_v2,
)
from tests.tributos_devolucao_comum import devolucao
from tests.tributos_venda_comum import pedido_v2, venda

__all__ = ["cenario"]

#: Escritas cuja rota não tem chave de idempotência (a reconsulta só pergunta; as de recebidos, ver o relatório).
SEM_CHAVE_NA_ROTA = {"reconsultar_documento", "sincronizar_recebidos", "manifestar_recebido"}
JUSTIFICATIVA = "Numeracao pulada por falha no sistema do emissor"
_SIMULACAO = {
    "itens": [{"descricao": "Produto", "quantidade": "2", "valor_unitario": "50.00"}],
    "tributos": [{"tributo": "ICMS", "aliquota": "18"}],
}
_IBS_CBS = {
    "valor_servico": "1000.00",
    "ano_fato_gerador": 2027,
    "aliquota_cbs": "0.088",
    "aliquota_ibs": "0.001",
}
LEITURA = {f.nome for f in FERRAMENTAS if f.metodo == "GET"}
EVENTOS = {"cancelar_documento", "corrigir_documento", "registrar_evento"}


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
    tenant_a = await criar_tenant(cliente, dono_a, escopos=["leitura", "emissao", "eventos"])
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

    async def test_cliente_que_pede_versao_que_o_servidor_nao_fala_recebe_a_do_servidor(
        self, cliente, mundo
    ) -> None:
        """Especificação MCP, ciclo de vida: versão pedida que o servidor não suporta → ele responde com a dele,
        e o cliente decide se continua."""
        assert "2025-11-25" not in servidor.VERSOES
        resultado = (
            await _rpc(cliente, mundo["a"], "initialize", {"protocolVersion": "2025-11-25"})
        )["result"]
        assert resultado["protocolVersion"] == servidor.VERSOES[0] == "2025-06-18"
        for suportada in servidor.VERSOES:
            pedida = {"protocolVersion": suportada}
            resposta = (await _rpc(cliente, mundo["a"], "initialize", pedida))["result"]
            assert resposta["protocolVersion"] == suportada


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
        erro, previa = await _chamar(cliente, mundo["a"], "previa_tributos", pedido=_SIMULACAO)
        direto = await cliente.post("/v1/tributario/simular", json=_SIMULACAO, headers=mundo["a"])
        assert direto.status_code == 200 and (erro, previa) == (False, direto.json())
        erro, previa = await _chamar(cliente, mundo["a"], "previa_ibs_cbs_nfse", pedido=_IBS_CBS)
        direto = await cliente.post("/v1/tax/simular", json=_IBS_CBS, headers=mundo["a"])
        assert direto.status_code == 200 and (erro, previa) == (False, direto.json())
        da_loja = venda()
        erro, previa = await _chamar(
            cliente, mundo["a"], "calcular_tributos_da_venda", pedido=da_loja
        )
        direto = await cliente.post(
            "/v1/tributario/venda/calcular", json=da_loja, headers=mundo["a"]
        )
        assert direto.status_code == 200 and (erro, previa) == (False, direto.json())
        assert previa["situacao"] == "calculado"
        volta = devolucao(pedido_v2(da_loja, direto.json()))
        erro, previa = await _chamar(
            cliente, mundo["a"], "calcular_tributos_da_devolucao", pedido=volta
        )
        direto = await cliente.post(
            "/v1/tributario/devolucao/calcular", json=volta, headers=mundo["a"]
        )
        assert direto.status_code == 200 and (erro, previa) == (False, direto.json())
        assert previa["situacao"] == "calculado"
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


class TestPendentes:
    """`GET /v2/pendentes` e `listar_pendentes`: o que o motor não fechou, só do tenant da credencial."""

    async def _contingencia(
        self, sessao_db, tenant_id, referencia_v2: str, linhas, base: int
    ) -> None:
        fiscal = await sessao_db.scalar(
            select(DocumentoV2.fiscal_document_id).where(
                DocumentoV2.tenant_id == tenant_id, DocumentoV2.referencia == referencia_v2
            )
        )
        for numero, (status, modelo, ambiente) in enumerate(linhas, start=1):
            sessao_db.add(
                DocumentoContingencia(
                    tenant_id=tenant_id,
                    fiscal_document_id=fiscal,
                    modelo=modelo,
                    chave=chave(base + numero),
                    tp_emis="9",
                    uf="GO",
                    ambiente=ambiente,
                    autorizador="normal",
                    emitido_em=datetime(2026, 12, numero, 10, 0, tzinfo=UTC),
                    prazo_transmissao=datetime(2026, 12, numero + 1, 10, 0, tzinfo=UTC),
                    status=status,
                )
            )
        await sessao_db.commit()

    async def _pendencias(self, cliente, sessao_db, cab, tenant_id, base: int = 100) -> dict:
        incerto = pedido(cenario_simulacao="sem_resposta")
        erro, timeout = await _confirmado(cliente, cab, "emitir_nfe", pedido=incerto)
        assert erro and timeout["codigo"] == "AUTORIZADOR_TIMEOUT"
        erro, rejeitado = await _confirmado(
            cliente, cab, "emitir_nfe", pedido=pedido(cenario_simulacao="rejeitar")
        )
        assert not erro and rejeitado["estado"] == "rejeitado"
        await _emitida(cliente, cab)
        # As linhas de contingência apontam para o documento ainda sem autorização (o incerto): com a autorização
        # gravada, a regra da contingência já as daria por autorizadas.
        await self._contingencia(
            sessao_db,
            tenant_id,
            incerto["referencia"],
            [
                ("pendente", "55", "2"),
                ("sem_confirmacao", "57", "2"),
                ("epec_recusado", "55", "1"),
                ("autorizada", "55", "2"),
                ("rejeitada", "65", "2"),
            ],
            base,
        )
        return {"incerto": incerto["referencia"]}

    async def test_lista_o_que_nao_fechou_so_do_proprio_tenant(
        self, cliente, sessao_db, mundo
    ) -> None:
        de_a = await self._pendencias(cliente, sessao_db, mundo["a"], mundo["tenant_a"])
        de_b = await self._pendencias(cliente, sessao_db, mundo["b"], mundo["tenant_b"], 200)
        resposta = await cliente.get("/v2/pendentes", headers=mundo["a"])
        assert resposta.status_code == 200, resposta.text
        lista = resposta.json()
        assert (lista["total"], lista["limite"], lista["deslocamento"]) == (4, 50, 0)
        estados = [(i["origem"], i["estado"]) for i in lista["itens"]]
        assert estados == [
            ("contingencia", "pendente"),
            ("contingencia", "sem_confirmacao"),
            ("contingencia", "epec_recusado"),
            ("documento_v2", "situacao_incerta"),
        ], "o mais antigo primeiro; desfechos (autorizado, rejeitado, autorizada, rejeitada) fora"
        incerto = lista["itens"][-1]
        assert incerto["referencia"] == de_a["incerto"] and incerto["modelo"] == "nfe"
        assert (
            incerto["codigo_modelo"] == "55"
            and incerto["chave"]
            and incerto["ambiente"] == "simulacao"
        )
        assert [i["ambiente"] for i in lista["itens"][:3]] == [
            "homologacao",
            "homologacao",
            "producao",
        ]
        assert lista["itens"][0]["prazo_transmissao"] and lista["itens"][0]["referencia"] is None
        assert de_b["incerto"] not in resposta.text, "pendência de B na lista de A"
        # O vínculo de leitura de A vê a mesma lista; B vê só a dele.
        do_leitor = await cliente.get("/v2/pendentes", headers=mundo["leitor"])
        assert do_leitor.json() == lista
        de_b_lista = (await cliente.get("/v2/pendentes", headers=mundo["b"])).json()
        assert de_b_lista["total"] == 4 and de_a["incerto"] not in json.dumps(de_b_lista)
        # Identidade de cada linha: a referência no v2 (a chave do mesmo emitente de teste coincide entre tenants) e
        # a chave na contingência.
        identidade = lambda item: item["referencia"] or item["chave"]  # noqa: E731
        assert {identidade(i) for i in de_b_lista["itens"]}.isdisjoint(
            {identidade(i) for i in lista["itens"]}
        )

    async def test_filtro_por_modelo_paginacao_e_ferramenta(
        self, cliente, sessao_db, mundo
    ) -> None:
        await self._pendencias(cliente, sessao_db, mundo["a"], mundo["tenant_a"])
        cab = mundo["a"]
        so_nfe = (await cliente.get("/v2/pendentes?modelo=nfe", headers=cab)).json()
        assert [(i["origem"], i["codigo_modelo"]) for i in so_nfe["itens"]] == [
            ("contingencia", "55"),
            ("contingencia", "55"),
            ("documento_v2", "55"),
        ]
        so_cte = (await cliente.get("/v2/pendentes?modelo=cte", headers=cab)).json()
        assert [i["estado"] for i in so_cte["itens"]] == ["sem_confirmacao"]
        nfse = (await cliente.get("/v2/pendentes?modelo=nfse-nacional", headers=cab)).json()
        assert nfse == {"total": 0, "limite": 50, "deslocamento": 0, "itens": []}
        pagina = (await cliente.get("/v2/pendentes?limite=2&deslocamento=1", headers=cab)).json()
        tudo = (await cliente.get("/v2/pendentes", headers=cab)).json()
        assert pagina["total"] == 4 and pagina["itens"] == tudo["itens"][1:3]
        for errado in ("limite=0", "limite=201", "deslocamento=-1", "modelo=nf-x"):
            assert (await cliente.get(f"/v2/pendentes?{errado}", headers=cab)).status_code == 422
        erro, pela_ferramenta = await _chamar(
            cliente, mundo["leitor"], "listar_pendentes", modelo="nfe", limite=2, deslocamento=1
        )
        direto = await cliente.get(
            "/v2/pendentes?modelo=nfe&limite=2&deslocamento=1", headers=mundo["leitor"]
        )
        assert (erro, pela_ferramenta) == (False, direto.json())
        assert pela_ferramenta["itens"] == so_nfe["itens"][1:3]

    async def test_sem_leitura_nao_lista(self, cliente, mundo) -> None:
        so_emissao = await cliente.post(
            "/v1/me/rotacionar-chave", json={"escopos": ["emissao"]}, headers=mundo["b"]
        )
        resposta = await cliente.get(
            "/v2/pendentes", headers={"X-API-Key": so_emissao.json()["api_key"]}
        )
        assert resposta.status_code == 403 and resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        assert (await cliente.get("/v2/pendentes")).status_code == 401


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


@dataclass(frozen=True, slots=True)
class DeUmRecurso:
    """A ferramenta recebe o identificador: para B, o de A responde como o que não existe."""

    recurso: str
    argumento: str
    fixos: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Lista:
    """A ferramenta lista: o que é de A está na lista dele e não está na de B."""

    recurso: str
    fixos: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Emite:
    """A ferramenta emite pelo modelo: a tentativa de A não é substituída por B, nem revelada a ele."""

    modelo: str
    recurso: str


@dataclass(frozen=True, slots=True)
class Catalogo:
    """Tabela pública ou cálculo sobre o próprio pedido: a chamada não consulta tabela de empresa."""

    argumentos: dict[str, Any]


@dataclass(frozen=True, slots=True)
class NoTeste:
    """A prova não cabe na tabela: está no teste de mesmo nome, nesta classe."""

    teste: str


Linha = Catalogo | DeUmRecurso | Lista | Emite | NoTeste
_CANCELAR = {"dados": {"justificativa": "Cancelamento por erro de digitacao no pedido"}}
_EVENTO = {"idempotencia": "mcp-isolamento-1"}
#: Toda ferramenta tem a sua linha: a nova sem linha reprova.
ISOLAMENTO: dict[str, Linha] = {
    "consultar_capacidades": Catalogo({}),
    "listar_rejeicoes": Catalogo({"modelo": "55"}),
    "consultar_rejeicao": Catalogo({"modelo": "55", "codigo": "204"}),
    "previa_tributos": Catalogo({"pedido": _SIMULACAO}),
    "previa_ibs_cbs_nfse": Catalogo({"pedido": _IBS_CBS}),
    "listar_recebidos": Lista("recebido", {"modelo": "nfe", "ambiente": "homologacao"}),
    "listar_contingencia": Lista("nfce", {}),
    "listar_pendentes": Lista("referencia_pendente", {}),
    "listar_lotes": Lista("lote", {}),
    "consultar_recebido": DeUmRecurso("recebido", "chave", {}),
    "consultar_contingencia": DeUmRecurso("nfce", "chave", {}),
    "consultar_lote": DeUmRecurso("lote", "lote_id", {}),
    "consultar_documento": DeUmRecurso("referencia_v2", "referencia", {"modelo": "nfe"}),
    "listar_eventos_documento": DeUmRecurso("referencia_v2", "referencia", {"modelo": "nfe"}),
    "gerar_representacao": DeUmRecurso(
        "referencia_nfse-nacional", "referencia", {"modelo": "nfse-nacional"}
    ),
    "manifestar_recebido": DeUmRecurso("recebido", "chave", {"tipo": "ciencia"}),
    "reconsultar_documento": DeUmRecurso("referencia_v2", "referencia", {"modelo": "nfe"}),
    "cancelar_documento": DeUmRecurso(
        "referencia_v2", "referencia", {"modelo": "nfe", **_EVENTO, **_CANCELAR}
    ),
    "corrigir_documento": DeUmRecurso(
        "referencia_v2",
        "referencia",
        {"modelo": "nfe", **_EVENTO, "dados": {"correcao": "Corrigir o endereco do destinatario"}},
    ),
    "registrar_evento": DeUmRecurso(
        "referencia_mdfe",
        "referencia",
        {
            "modelo": "mdfe",
            "tipo": "encerramento",
            **_EVENTO,
            "dados": {"municipio_ibge": "5208707"},
        },
    ),
    "emitir_nfe": Emite("nfe", "referencia_v2"),
    "emitir_nfce": Emite("nfce", "referencia_nfce"),
    "emitir_nfse": Emite("nfse-nacional", "referencia_nfse-nacional"),
    "emitir_cte": Emite("cte", "referencia_cte"),
    "emitir_cteos": Emite("cteos", "referencia_cteos"),
    "emitir_cte_simplificado": Emite("cte-simplificado", "referencia_cte-simplificado"),
    "emitir_mdfe": Emite("mdfe", "referencia_mdfe"),
    "emitir_nfse_municipal": NoTeste("test_chave_de_idempotencia_de_a_e_nova_para_b"),
    "inutilizar_numeracao": NoTeste("test_chave_de_idempotencia_de_a_e_nova_para_b"),
    "sincronizar_recebidos": NoTeste("test_sincronizar_grava_so_na_empresa_da_credencial"),
}
_COM_ATAQUE = sorted(
    nome for nome, linha in ISOLAMENTO.items() if not isinstance(linha, Catalogo | NoTeste)
)
_CATALOGOS = sorted(nome for nome, linha in ISOLAMENTO.items() if isinstance(linha, Catalogo))


def _sem_prova(ferramenta: Ferramenta, linha: Linha | None) -> list[str]:
    """O que falta para a ferramenta: a rota no inventário, a linha na tabela e a linha certa para o que ela recebe."""
    nome, rota = ferramenta.nome, f"{ferramenta.metodo} {ferramenta.caminho}"
    if rota not in inventario.DECLARADAS:
        return [f"{nome}: a rota {rota} está fora do inventário"]
    if not isinstance(linha, Linha):
        return [f"{nome}: sem linha na tabela de isolamento"]
    if isinstance(linha, NoTeste) and not hasattr(TestTabelaDeIsolamento, linha.teste):
        return [f"{nome}: {linha.teste} não existe"]
    escolhem = {
        argumento
        for argumento in ferramenta.propriedades
        if argumento in set(ferramenta.no_caminho) - {"modelo"}
        or any(d.startswith("recurso: ") for d in inventario.decisoes(rota, argumento))
    }
    if (
        isinstance(linha, Catalogo)
        and rota not in ROTAS_PUBLICAS
        and (ferramenta.escrita or escolhem)
    ):
        return [f"{nome}: grava ou escolhe recurso ({sorted(escolhem)}), e a linha diz catálogo"]
    if isinstance(linha, DeUmRecurso) and linha.argumento not in escolhem:
        return [f"{nome}: `{linha.argumento}` não escolhe recurso em {rota}"]
    return []


class TestTabelaDeIsolamento:
    """Cada ferramenta, atacada pelo tenant de outro consumidor."""

    @pytest.fixture
    async def cenario(self, cliente, sessao_db, app_teste, cenario):
        ligar_admin(app_teste)
        for quem in ("tenant_a", "tenant_b"):
            dono = await criar_consumidor(cliente)
            await sessao_db.execute(
                update(Tenant)
                .where(Tenant.id == cenario[quem])
                .values(consumidor_id=uuid.UUID(dono["id"]))
            )
        await sessao_db.commit()
        return cenario

    def test_toda_ferramenta_tem_a_sua_linha(self) -> None:
        assert set(ISOLAMENTO) == {f.nome for f in FERRAMENTAS}
        assert [f for x in FERRAMENTAS for f in _sem_prova(x, ISOLAMENTO[x.nome])] == []

    def test_ferramenta_nova_com_documento_e_acusada(self, monkeypatch) -> None:
        """A consulta por documento não passa sem rota declarada, sem linha, nem com a linha de catálogo."""
        nova = Ferramenta("achar_nota", "", "GET", "/v1/notas", {"documento": {"type": "string"}})
        catalogo = Catalogo({"documento": "52998224725"})
        assert "fora do inventário" in _sem_prova(nova, catalogo)[0]
        monkeypatch.setitem(inventario.DECLARADAS, "GET /v1/notas", inventario.EMPRESA)
        monkeypatch.setitem(inventario.QUERY, "GET /v1/notas", {"documento": "recurso: filtro"})
        assert "sem linha" in _sem_prova(nova, None)[0]
        assert "sem linha" in _sem_prova(nova, "catálogo")[0]
        assert "a linha diz catálogo" in _sem_prova(nova, catalogo)[0]
        assert "não existe" in _sem_prova(nova, NoTeste("test_que_ninguem_escreveu"))[0]
        assert _sem_prova(nova, DeUmRecurso("invoice", "documento", {})) == []

    @pytest.mark.parametrize("nome", _CATALOGOS)
    async def test_catalogo_nao_consulta_tabela_de_empresa(
        self, cliente, cenario, nome: str
    ) -> None:
        linha = ISOLAMENTO[nome]
        assert isinstance(linha, Catalogo)
        with sonda.ouvindo() as escuta:
            resposta = await self._pedir(cliente, cenario["cab_b"], nome, **linha.argumentos)
        assert not resposta["isError"], resposta
        assert escuta.lidas - TABELAS_DA_CREDENCIAL == set()

    async def test_linha_de_catalogo_falsa_aparece_no_banco(self, cliente, cenario) -> None:
        with sonda.ouvindo() as escuta:
            await self._pedir(cliente, cenario["cab_b"], "listar_lotes")
        assert escuta.lidas - TABELAS_DA_CREDENCIAL == {"batch_jobs"}

    @staticmethod
    async def _pedir(cliente, cab, nome: str, **argumentos) -> dict:
        """O resultado da ferramenta; a escrita vai com o token da primeira chamada."""
        if POR_NOME[nome].escrita:
            argumentos["confirmacao"] = await _token(cliente, cab, nome, **argumentos)
        return await _resultado(cliente, cab, nome, **argumentos)

    @pytest.mark.parametrize("nome", _COM_ATAQUE)
    async def test_o_que_e_de_a_nao_existe_para_b(
        self, cliente, sessao_db, cenario, nome: str
    ) -> None:
        linha = ISOLAMENTO[nome]
        assert isinstance(linha, DeUmRecurso | Lista | Emite)
        de_a, inexistente = cenario["ids"][linha.recurso]

        async def pedir(cab, identificador: str) -> dict:
            if isinstance(linha, Lista):
                argumentos = linha.fixos
            elif isinstance(linha, Emite):
                campos = {"ambiente": "homologacao", "substitui_referencia": identificador}
                argumentos = {"pedido": _pedido_v2(linha.modelo, **campos)}
            else:
                argumentos = {**linha.fixos, linha.argumento: identificador}
            return await self._pedir(cliente, cab, nome, **argumentos)

        if nome == "emitir_nfse":
            await preparar(cliente, {"api_key": cenario["cab_b"]["X-API-Key"]})
        antes = await _foto_de_a(sessao_db, cenario["tenant_a"])
        alheio, nada = [await pedir(cenario["cab_b"], i) for i in (de_a, inexistente)]
        assert await _foto_de_a(sessao_db, cenario["tenant_a"]) == antes
        do_dono = await pedir(cenario["cab_a"], de_a)

        def texto(resultado: dict) -> Any:
            return _normalizar(resultado["content"][0]["text"], de_a, inexistente)

        if isinstance(linha, Lista):
            assert not alheio["isError"] and de_a not in json.dumps(alheio)
            assert de_a in json.dumps(do_dono)
        else:
            assert alheio["isError"] and nada["isError"], alheio
            assert len(alheio["content"]) == len(nada["content"]) == 1
            assert texto(do_dono) != texto(alheio), do_dono
        assert texto(alheio) == texto(nada)

    async def test_chave_de_idempotencia_de_a_e_nova_para_b(self, cliente, cenario) -> None:
        cab_a, cab_b = cenario["cab_a"], cenario["cab_b"]
        faixa = {
            "modelo": "nfe",
            "referencia": uuid.uuid4().hex,
            "ambiente": "simulacao",
            "uf": "GO",
            "serie": 7,
            "numero_inicial": 1,
            "numero_final": 2,
            "justificativa": JUSTIFICATIVA,
        }
        for cab in (cab_a, cab_b):
            erro, resposta = await _confirmado(cliente, cab, "inutilizar_numeracao", **faixa)
            assert not erro and resposta["ja_existia"] is False, resposta

        await preparar(cliente, {"api_key": cab_b["X-API-Key"]})
        emissao = {
            "idempotency_key": "bola-0001",
            "valor": "10.00",
            "descricao": "Servico de teste",
            "competencia": COMPETENCIA,
            "data_competencia": f"{COMPETENCIA}-28",
        }
        notas = []
        for cab in (cab_a, cab_b):
            erro, nota = await _confirmado(cliente, cab, "emitir_nfse_municipal", pedido=emissao)
            assert not erro, nota
            notas.append(nota["invoice_id"])
        assert notas[0] == cenario["ids"]["invoice"][0] != notas[1]

    async def test_sincronizar_grava_so_na_empresa_da_credencial(
        self, cliente, sessao_db, cenario
    ) -> None:
        antes = await _foto_de_a(sessao_db, cenario["tenant_a"])
        resultado = await self._pedir(
            cliente,
            cenario["cab_b"],
            "sincronizar_recebidos",
            modelo="nfe",
            ambiente="homologacao",
        )
        assert cenario["ids"]["recebido"][0] not in json.dumps(resultado)
        assert await _foto_de_a(sessao_db, cenario["tenant_a"]) == antes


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
        assert trilha[1].recurso_id == auditoria_cadeia.resumo_do_chamador(
            mundo["tenant_a"], corpo["referencia"]
        )
        assert trilha[1].detalhe == {
            "ferramenta": "emitir_nfe",
            "modelo": "nfe",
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
        }
        assert evento.recurso_id == auditoria_cadeia.resumo_do_chamador(
            mundo["tenant_a"], "idem-qualquer-1"
        )

    async def test_texto_do_chamador_nao_aparece_em_coluna_nenhuma_da_trilha(
        self, cliente, sessao_db, mundo, monkeypatch
    ) -> None:
        """M634(a): a trilha é gravada antes de a rota validar o formato; nome e CPF na chave não podem entrar nela,
        em nenhum desfecho (pedido de confirmação, execução e cada recusa), nem pelo `modelo`."""
        a = mundo["a"]
        chave = "Maria Silva 123.456.789-09"
        corpo = {**pedido(), "referencia": chave}
        erro, recusa = await _confirmado(cliente, a, "emitir_nfe", pedido=corpo)
        assert erro and recusa["status"] == 422, (
            "a rota recusa o formato, depois de a trilha gravar o pedido"
        )
        await _chamar(cliente, mundo["leitor"], "emitir_nfe", pedido=corpo)
        await _chamar(cliente, a, "emitir_nfe", pedido=corpo, confirmacao="AAAAAAAAAAAA")
        await _chamar(cliente, a, "emitir_nfe", pedido=corpo, outro="x")
        await _chamar(
            cliente,
            a,
            "cancelar_documento",
            modelo=chave,
            referencia="ref-qualquer-1",
            idempotencia="idem-qualquer-1",
        )

        def fora():
            raise RedisError("fora do ar")

        monkeypatch.setattr(servidor, "obter_redis", fora)
        await _chamar(cliente, a, "emitir_nfe", pedido=corpo)

        assert [e.resultado for e in await _trilha(sessao_db)] == [
            "confirmacao_pedida",
            "http_422",
            "escopo_insuficiente",
            "confirmacao_invalida",
            "argumento_invalido",
            "argumento_invalido",
            "confirmacao_indisponivel",
        ]
        # A tabela inteira, coluna a coluna, como o banco a guarda (e não só os campos que o teste conhece).
        linhas = list(
            await sessao_db.scalars(text("SELECT row_to_json(a)::text FROM auditoria_eventos a"))
        )
        assert linhas
        for trecho in ("Maria", "Silva", "123.456.789-09", "12345678909", "123.456"):
            assert not [linha for linha in linhas if trecho in linha], f"{trecho} na trilha"

    async def test_mesma_chave_se_correlaciona_no_tenant_e_nao_entre_tenants(
        self, cliente, sessao_db, mundo
    ) -> None:
        corpo = pedido()
        await _confirmado(cliente, mundo["a"], "emitir_nfe", pedido=corpo)
        await _confirmado(cliente, mundo["a"], "emitir_nfe", pedido=corpo)
        await _token(cliente, mundo["a"], "emitir_nfe", pedido=pedido())
        await _confirmado(cliente, mundo["b"], "emitir_nfe", pedido=corpo)
        por_tenant: dict[uuid.UUID, list[str | None]] = {
            mundo["tenant_a"]: [],
            mundo["tenant_b"]: [],
        }
        for evento in await _trilha(sessao_db):
            assert evento.tenant_id is not None
            por_tenant[evento.tenant_id].append(evento.recurso_id)
        de_a, de_b = por_tenant[mundo["tenant_a"]], por_tenant[mundo["tenant_b"]]
        assert len(de_a) == 5 and len(set(de_a[:4])) == 1, (
            "as quatro etapas da mesma chave se correlacionam"
        )
        assert de_a[4] != de_a[0], "outra chave, outro resumo"
        assert len(de_b) == 2 and len(set(de_b)) == 1
        assert not set(de_a) & set(de_b), (
            "a mesma chave em A e em B não pode ser ligada pela trilha"
        )

    def test_resumo_depende_do_segredo_e_nao_se_refaz_por_forca_bruta_sem_ele(
        self, monkeypatch
    ) -> None:
        """O resumo de um CPF não é nenhum hash que se calcule sem a chave-mestra, e muda com ela."""
        tenant, cpf = uuid.uuid4(), "12345678909"
        resumo = auditoria_cadeia.resumo_do_chamador(tenant, cpf)
        assert resumo == auditoria_cadeia.resumo_do_chamador(tenant, cpf)
        conhecidos = (b"", tenant.bytes, str(tenant).encode(), tenant.hex.encode())
        assert resumo[3:] not in {hashlib.sha256(p + cpf.encode()).hexdigest() for p in conhecidos}
        outra = Settings(
            environment="test", master_encryption_key=base64.b64encode(b"o" * 32).decode()
        )
        monkeypatch.setattr(auditoria_cadeia, "get_settings", lambda: outra)
        assert auditoria_cadeia.resumo_do_chamador(tenant, cpf) != resumo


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
        emissoes = {
            f["nome"]: f["idempotencia"] for f in escrita if f["nome"].startswith("emitir_")
        }
        municipal = emissoes.pop("emitir_nfse_municipal")
        assert municipal == {"argumento": "pedido.idempotency_key", "cabecalho": "Idempotency-Key"}
        assert len(emissoes) == 7 and all(
            chave == {"argumento": "pedido.referencia", "cabecalho": "Idempotency-Key"}
            for chave in emissoes.values()
        )
        assert all(f["idempotencia"] for f in escrita if f["nome"] not in SEM_CHAVE_NA_ROTA)
        assert por_nome["gerar_representacao"]["resposta"] == {
            "formato": "pdf",
            "rota": {"status": 200, "media_type": "application/pdf", "esquema": None},
        }
        assert re.fullmatch(
            r"lista de \w+", por_nome["listar_eventos_documento"]["resposta"]["rota"]["esquema"]
        )
