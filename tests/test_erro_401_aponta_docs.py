"""A mensagem de 401 precisa dizer onde está a documentação.

O primeiro erro de quem integra é esquecer o header. A resposta dizia apenas "header X-API-Key ausente":
correto e inútil. Este teste prende o comportamento — 401 com `detail` em texto (contrato) que **aponta o
caminho da documentação** — sem fixar a frase inteira, que muda sem quebrar contrato.
"""

from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_sem_chave_aponta_a_documentacao(cliente) -> None:
    resposta = await cliente.get("/v1/emissoes")

    assert resposta.status_code == 401
    detalhe = resposta.json()["detail"]
    assert isinstance(detalhe, str), "o contrato exige detail como texto, não dicionário"
    assert "X-API-Key" in detalhe
    assert "docs/integrations" in detalhe


@pytest.mark.asyncio
async def test_chave_invalida_aponta_a_documentacao(cliente) -> None:
    resposta = await cliente.get("/v1/emissoes", headers={"X-API-Key": "chave-que-nao-existe"})

    assert resposta.status_code == 401
    detalhe = resposta.json()["detail"]
    assert isinstance(detalhe, str)
    assert "docs/integrations" in detalhe
