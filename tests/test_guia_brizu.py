"""O guia `docs/integrations/brizu.md` executado contra o motor, para não envelhecer.

Cada bloco `http` precedido de `<!-- exemplo: ... -->` vira um pedido, na ordem do guia, contra o app inteiro com
PostgreSQL real e o dublê da SEFIN (o mesmo para todos os pedidos, como a SEFIN é uma só). O comentário diz o que o
guia promete:

- `status=201`: o código HTTP;
- `guarda=nome` (ou `guarda=nome:campo`): guarda `campo` da resposta (padrão: o próprio `nome`) para os blocos
  seguintes, que o usam como `{nome}` no caminho ou no corpo;
- `espera=campo.sub:valor`: o valor de um campo da resposta (JSON), com `{nome}` também substituído.

Um bloco sem comentário é só ilustração e não conta; o teste exige que o guia tenha exemplos de emissão, consulta,
cancelamento e substituição.
"""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any

import pytest
from app.core.config import Settings, get_settings
from app.db.models.tenant import Tenant
from app.nfse import substituicao
from app.nfse.adapter import SefinMockAdapter
from app.nfse.resiliencia import registro_padrao
from sqlalchemy import update

from tests.test_emissoes_ramos import cabecalho, configurar, criar_tenant, enviar_certificado
from tests.test_nfse_substituicao_nacional import AGORA

GUIA = Path(__file__).resolve().parent.parent / "docs" / "integrations" / "brizu.md"
_BLOCO = re.compile(r"<!-- exemplo: (?P<regras>[^>]*?) -->\s*```http\n(?P<corpo>.*?)```", re.DOTALL)


def exemplos(texto: str) -> list[dict[str, Any]]:
    """Os pedidos do guia, com o que cada um promete."""
    saida = []
    for achado in _BLOCO.finditer(texto):
        regras = achado["regras"].split()
        cabeca, _, corpo = achado["corpo"].partition("\n\n")
        linhas = cabeca.strip().splitlines()
        metodo, caminho = linhas[0].split(" ", 1)
        saida.append(
            {
                "metodo": metodo,
                "caminho": caminho.strip(),
                "cabecalhos": dict(linha.split(": ", 1) for linha in linhas[1:]),
                "corpo": corpo.strip() or None,
                "status": int(next(r for r in regras if r.startswith("status="))[7:]),
                "guarda": [r[7:] for r in regras if r.startswith("guarda=")],
                "espera": [r[7:] for r in regras if r.startswith("espera=")],
            }
        )
    return saida


def _campo(resposta: Any, caminho: str) -> Any:
    for parte in caminho.split("."):
        resposta = resposta[parte]
    return resposta


def _preencher(texto: str, guardados: dict[str, str]) -> str:
    for nome, valor in guardados.items():
        texto = texto.replace(f"{{{nome}}}", valor)
    return texto


@pytest.fixture
def sefin(monkeypatch) -> SefinMockAdapter:
    duble = SefinMockAdapter()
    for alvo in (
        "app.api.v1.emissoes.SefinMockAdapter",
        "app.api.v1.emissoes_substituicao.SefinMockAdapter",
        "app.nfse.factory.SefinMockAdapter",
    ):
        monkeypatch.setattr(alvo, lambda *_a, **_k: duble)
    monkeypatch.setattr(substituicao, "_agora", lambda: AGORA)
    return duble


@pytest.fixture
async def brizu(cliente, app_teste, sessao_db, sefin) -> dict[str, Any]:
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    registro_padrao.resetar()
    dados = await criar_tenant(cliente, "guia-brizu")
    await configurar(cliente, dados)
    await enviar_certificado(cliente, dados)
    await sessao_db.execute(
        update(Tenant)
        .where(Tenant.id == uuid.UUID(dados["id"]))
        .values(api_key_escopos=["leitura", "emissao"])
    )
    await sessao_db.commit()
    yield dados
    app_teste.dependency_overrides.clear()


def test_o_guia_tem_exemplo_de_cada_operacao() -> None:
    rotas = {(e["metodo"], e["caminho"]) for e in exemplos(GUIA.read_text(encoding="utf-8"))}

    assert ("POST", "/v1/integracoes/brizu/atendimentos") in rotas
    assert ("GET", "/v1/emissoes/{invoice_id}") in rotas
    assert ("POST", "/v1/emissoes/{invoice_id}/substituicao") in rotas
    assert ("POST", "/v1/emissoes/{substituta_id}/cancelamento") in rotas


async def test_os_exemplos_do_guia_rodam_contra_o_motor(cliente, brizu) -> None:
    guardados: dict[str, str] = {}

    for numero, exemplo in enumerate(exemplos(GUIA.read_text(encoding="utf-8")), start=1):
        corpo = exemplo["corpo"]
        resposta = await cliente.request(
            exemplo["metodo"],
            _preencher(exemplo["caminho"], guardados),
            headers={**cabecalho(brizu), **exemplo["cabecalhos"]},
            json=None if corpo is None else json.loads(_preencher(corpo, guardados)),
        )

        rotulo = f"exemplo {numero} ({exemplo['metodo']} {exemplo['caminho']})"
        assert resposta.status_code == exemplo["status"], f"{rotulo}: {resposta.text}"
        if resposta.headers["content-type"].startswith("application/json"):
            dados = resposta.json()
            for espera in exemplo["espera"]:
                campo, valor = espera.split(":", 1)
                assert str(_campo(dados, campo)).lower() == _preencher(valor, guardados).lower(), (
                    f"{rotulo}: {campo}"
                )
            for guarda in exemplo["guarda"]:
                nome, _, campo = guarda.partition(":")
                guardados[nome] = str(_campo(dados, campo or nome))
        else:
            assert not exemplo["espera"], f"{rotulo}: resposta sem JSON não tem campo a conferir"
