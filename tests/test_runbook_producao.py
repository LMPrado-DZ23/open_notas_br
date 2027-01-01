"""O runbook da primeira emissão em produção é executado: os blocos `http` dele, na ordem, contra o motor.

O autorizador é o dublê (`NFSE_ADAPTER=mock`): nada vai à rede. Também se confere que toda rota citada existe no contrato
publicado e que todo arquivo citado existe no repositório.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from app.core.config import Settings, get_settings
from app.db.models.tenant import TenantFiscalConfig
from app.nfse.adapter import SefinMockAdapter
from sqlalchemy import select

from tests.test_fase2_certificado import CNPJ, SENHA, gerar_pfx

RAIZ = Path(__file__).resolve().parent.parent
RUNBOOK = RAIZ / "docs" / "runbooks" / "primeira-emissao-producao.md"
CHECKLIST = RAIZ / "docs" / "NFSE-PRODUCAO-CHECKLIST.md"
_CHAMADA = re.compile(r"(?:`|^)(GET|POST|PUT|PATCH|DELETE) (/[^`?\s]+)", re.MULTILINE)
_BLOCO = re.compile(r"^```http\n(.*?)^```$", re.MULTILINE | re.DOTALL)
_CABECALHO = re.compile(r"^([A-Za-z][\w-]*): (.+)$")
_ADMIN = "admin-runbook-producao-0123456789"


def _passos() -> list[tuple[str, str, dict[str, str], str]]:
    """(método, rota, cabeçalhos ou campos, corpo) de cada bloco, na ordem do documento."""
    passos = []
    for bloco in _BLOCO.findall(RUNBOOK.read_text(encoding="utf-8")):
        primeira, *linhas = bloco.strip().split("\n")
        metodo, rota = primeira.split(" ", 1)
        campos = {}
        while linhas and (achado := _CABECALHO.match(linhas[0])):
            campos[achado[1]] = achado[2]
            linhas.pop(0)
        passos.append((metodo, rota, campos, "\n".join(linhas)))
    return passos


def test_toda_rota_citada_existe_com_o_metodo() -> None:
    caminhos = json.loads((RAIZ / "openapi.json").read_text(encoding="utf-8"))["paths"]
    citadas = _CHAMADA.findall(RUNBOOK.read_text(encoding="utf-8"))

    assert len(citadas) > 30, "o padrão parou de achar as rotas"
    # O bloco `http` traz o valor de exemplo onde o contrato traz o parâmetro.
    faltam = [
        f"{m} {c}"
        for m, c in citadas
        if m.lower() not in caminhos.get(c.replace("5208707", "{codigo_ibge}"), {})
    ]
    assert not faltam
    # Rota escrita sem o método escaparia da conferência.
    soltas = re.findall(r"`(/v[12]/[^`]*)`", RUNBOOK.read_text(encoding="utf-8"))
    assert soltas == ["/v1/admin/"]


@pytest.mark.parametrize("documento", [RUNBOOK, CHECKLIST], ids=lambda d: d.name)
def test_todo_arquivo_citado_existe(documento: Path) -> None:
    citados = re.findall(r"`((?:docs|scripts|tests|app)/[\w./-]+)`", documento.read_text("utf-8"))

    assert citados
    assert not [c for c in citados if not (RAIZ / c).is_file()]


@pytest.fixture
def plataforma(app_teste, monkeypatch):
    """Dublê da SEFIN e a administração ligada, como o operador a tem."""
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock", admin_habilitado=True, admin_api_key=_ADMIN
    )
    yield
    app_teste.dependency_overrides.pop(get_settings)


async def test_os_passos_do_runbook_chegam_a_nota_consulta_e_cancelamento(
    cliente, sessao_db, plataforma, monkeypatch
) -> None:
    ambientes: list[str] = []
    original = SefinMockAdapter.emitir

    def emitir(self, *args: Any, **kwargs: Any):
        ambientes.append("enviada")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(SefinMockAdapter, "emitir", emitir)
    criado = (
        await cliente.post(
            "/v1/tenants", json={"slug": f"runbook-{uuid.uuid4().hex[:8]}", "nome": "Prestador"}
        )
    ).json()
    principal, integracao, invoice_id = criado["api_key"], None, ""
    situacoes: list[str] = []
    confirmada = False

    for metodo, rota, campos, corpo in _passos():
        url = (
            rota.replace("{tenant_id}", criado["id"])
            .replace("{invoice_id}", invoice_id)
            .replace("<CNPJ_DO_EMITENTE>", CNPJ)
        )
        cabecalhos = {"X-Admin-Key": _ADMIN} if "/admin/" in url else {"X-API-Key": principal}
        pedido: dict[str, Any] = {"headers": cabecalhos}
        if "arquivo" in campos:
            pedido["files"] = {"arquivo": ("a1.pfx", gerar_pfx(), "application/x-pkcs12")}
            pedido["data"] = {"senha": SENHA.decode(), "apelido": campos["apelido"]}
        else:
            cabecalhos |= campos
        if campos.get("X-API-Key") == "<CHAVE_DA_INTEGRACAO>":
            cabecalhos["X-API-Key"] = integracao
            confirmada = True
        if corpo:
            pedido["json"] = json.loads(corpo)

        resposta = await cliente.request(metodo, url, **pedido)

        passo = f"{metodo} {rota}"
        assert resposta.status_code in (200, 201), f"{passo}: {resposta.text}"
        if passo == "GET /v1/municipios/5208707":
            assert resposta.json()["emissao"] == "nacional"
        if rota.startswith("/v2/preflight"):
            sobra = [
                item
                for item in resposta.json()["itens"]
                if item["situacao"] in ("falta", "pendente_confirmacao_oficial")
            ]
            assert not sobra, f"{passo}: {sobra}"
        if passo == "POST /v1/emissoes":
            invoice_id = resposta.json()["invoice_id"]
        if passo == "GET /v1/emissoes/{invoice_id}":
            situacoes.append(resposta.json()["status"])
        if passo == "POST /v1/admin/tenants/{tenant_id}/chaves":
            integracao = resposta.json()["api_key"]
        if passo == "POST /v1/admin/tenants/{tenant_id}/chave":
            anterior, principal = principal, resposta.json()["api_key"]
        if passo == "PUT /v1/me/config-fiscal" and pedido["json"]["ambiente"] == "producao":
            await _conferir_parametro(sessao_db)

    assert confirmada, "o passo 3.1 não confirma a chave adicional"
    assert len(ambientes) == 2
    assert situacoes[0] == situacoes[1] != situacoes[2], situacoes
    # O aviso e a saída segura do passo 3.1: a principal antiga cai, a chave da integração segue.
    assert (await cliente.get("/v1/me", headers={"X-API-Key": anterior})).status_code == 401
    segue = await cliente.post(
        "/v1/emissoes",
        json={"valor": "1.00", "descricao": "Integração", "ambiente": "homologacao"},
        headers={"X-API-Key": integracao, "Idempotency-Key": "integracao-depois-0001"},
    )
    assert segue.status_code == 201, segue.text


async def _conferir_parametro(sessao) -> None:
    """O ato do operador que não tem rota (passo 3.3)."""
    sessao.expire_all()
    config = (
        await sessao.execute(
            select(TenantFiscalConfig).where(TenantFiscalConfig.ambiente == "producao")
        )
    ).scalar_one()
    config.aderente_confirmado_em = datetime.now(UTC)
    config.aderente_fonte = "https://municipio.exemplo.com.br/parametros"
    # Só do dublê: a chave dele sai da série e do número, sem o ambiente, e repetiria a da nota de homologação. A do
    # autorizador de verdade tem código próprio.
    config.proximo_numero_dps = 1000
    await sessao.commit()
