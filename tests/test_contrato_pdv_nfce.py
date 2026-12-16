"""Contrato para PDV (`docs/integrations/pdv-nfce.md`) conferido contra o app.

1. Toda rota citada com método (`POST /v1/...`) existe no OpenAPI com esse método.
2. Todo código de erro da tabela existe no catálogo, com o mesmo status HTTP.
3. Todo exemplo JSON marcado `<!-- exemplo: Modelo -->` é aceito pelo modelo da API desse nome, e o modelo é um
   componente do OpenAPI (o que o PDV vê é o que a API valida).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from app.api.v1.contingencia import TransmissaoContingenciaOut
from app.api.v1.nfce import CancelamentoNfceIn, CancelamentoNfceOut
from app.api.v1.nfce_substituicao import CancelamentoSubstituicaoIn
from app.api.v1.nfe_emissao import NfeEmitidaOut
from app.core.catalogo_erros import CATALOGO, CodigoErro
from app.main import criar_app
from app.nfe.pedido import PedidoNfceIn

DOC = Path(__file__).resolve().parent.parent / "docs" / "integrations" / "pdv-nfce.md"
MODELOS = {
    modelo.__name__: modelo
    for modelo in (
        PedidoNfceIn,
        NfeEmitidaOut,
        TransmissaoContingenciaOut,
        CancelamentoSubstituicaoIn,
        CancelamentoNfceIn,
        CancelamentoNfceOut,
    )
}


@pytest.fixture(scope="module")
def openapi() -> dict:
    return criar_app().openapi()


def _texto() -> str:
    return DOC.read_text(encoding="utf-8")


def test_rotas_citadas_existem_com_o_metodo(openapi) -> None:
    citadas = set(re.findall(r"\b(GET|POST|PUT|DELETE) (/v[12]/[A-Za-z0-9_{}/.-]+)", _texto()))
    assert len(citadas) >= 10
    faltando = sorted(
        f"{metodo} {rota}"
        for metodo, rota in citadas
        if metodo.lower() not in openapi["paths"].get(rota.rstrip("."), {})
    )
    assert not faltando, f"pdv-nfce.md cita rota que não existe: {faltando}"


def test_tabela_de_erros_bate_com_o_catalogo() -> None:
    linhas = re.findall(r"^\| `([A-Z_]+)` \| (\d{3}) \|", _texto(), re.MULTILINE)
    assert len(linhas) >= 10
    for codigo, status in linhas:
        assert int(status) == CATALOGO[CodigoErro(codigo)].status, codigo


def test_codigos_citados_existem() -> None:
    citados = set(re.findall(r"`([A-Z][A-Z_]{6,})`", _texto()))
    assert citados <= {str(codigo) for codigo in CodigoErro}


def test_exemplos_sao_aceitos_pelos_modelos_da_api(openapi) -> None:
    exemplos = re.findall(r"<!-- exemplo: (\w+) -->\n```json\n(.*?)\n```", _texto(), re.DOTALL)
    assert {nome for nome, _ in exemplos} == set(MODELOS)
    for nome, corpo in exemplos:
        assert nome in openapi["components"]["schemas"], nome
        MODELOS[nome].model_validate(json.loads(corpo))
