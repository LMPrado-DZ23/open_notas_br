"""Contrato do DZ23: o documento e o cliente TypeScript não podem prometer rota que não existe.

Três checagens, todas contra a fonte de verdade (o app):

1. **Toda rota citada** (`/v1` e `/v2`) em `docs/integrations/dz23.md` existe no OpenAPI.
2. **Todo código de erro citado** existe no catálogo (`app/core/catalogo_erros.py`).
3. **Todo caminho usado** pelo cliente TypeScript existe no OpenAPI, e `src/index.ts` não declara método de
   capacidade ausente (`emitirNfce`, `cartaCorrecao`, `inutilizar`, `manifestar`).

O teste falha quando alguém documenta uma rota futura, ou "esquece" de removê-la depois. Sem isso, o
contrato envelhece e o ERP programa contra algo que devolve 404.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from app.core.catalogo_erros import CodigoErro
from app.main import criar_app

RAIZ = Path(__file__).resolve().parent.parent
DOC = RAIZ / "docs" / "integrations" / "dz23.md"
CLIENTE = RAIZ / "clients" / "typescript" / "src" / "index.ts"
WEBHOOK_TS = RAIZ / "clients" / "typescript" / "src" / "webhook.ts"
EXEMPLO_PY = RAIZ / "examples" / "webhook_verificacao.py"

#: Nomes de método que não podem existir enquanto a rota não existir.
# `manifestar` saiu daqui quando a rota passou a existir (`POST /v1/nfe/{chave}/manifestar`). O que sobra
# continua proibido porque continua sem rota: declarar método que só falha é mentira de contrato.
# `emitirNfce` saiu daqui quando a rota passou a existir (F3): declarar método para rota que existe
# é obrigação, não proibição. O que sobra continua sem rota.
PROIBIDOS = ("cartaCorrecao", "inutilizar")


def _normalizar(caminho: str) -> str:
    """Converte `/v1/emissoes/${id}` e `/v1/emissoes/{id}` no mesmo formato do OpenAPI."""
    return re.sub(r"\$\{[^}]+\}", "{invoice_id}", caminho).rstrip("/")


@pytest.fixture(scope="module")
def caminhos() -> set[str]:
    return {rota.rstrip("/") for rota in criar_app().openapi()["paths"]}


def test_documento_cita_apenas_rotas_que_existem(caminhos: set[str]) -> None:
    texto = DOC.read_text(encoding="utf-8")
    citadas = {_normalizar(m) for m in re.findall(r"/v[12]/[A-Za-z0-9_{}$/.-]+", texto)}

    faltando = sorted(rota for rota in citadas if rota not in caminhos)
    assert not faltando, f"dz23.md cita rota que não existe: {faltando}"


@pytest.mark.parametrize("arquivo", [DOC, RAIZ / "docs" / "ENTREGA-DZ23.md"], ids=lambda c: c.name)
def test_onb_001_documento_a_mao_so_aponta_para_a_pagina_gerada(arquivo: Path) -> None:
    """ONB-001: estado, rota ausente e código de erro só nas páginas geradas; escrito à mão, divergiria calado."""
    texto = arquivo.read_text(encoding="utf-8")

    assert "contrato-v2.md" in texto
    assert not sorted(c for c in CodigoErro if re.search(rf"\b{c}\b", texto))
    afirmacoes = re.findall(
        r"(?i)\b(?:501|ainda não|não existem?|não está|BLOCKED|IN_PROGRESS|PASS|placar)\b", texto
    )
    assert not afirmacoes, f"{arquivo.name} afirma estado: {afirmacoes}"


def test_cliente_ts_usa_apenas_rotas_que_existem(caminhos: set[str]) -> None:
    texto = CLIENTE.read_text(encoding="utf-8")
    usadas = {_normalizar(m) for m in re.findall(r'"/v1/[A-Za-z0-9_{}$/.-]+"', texto)}
    usadas = {caminho.strip('"') for caminho in usadas}

    faltando = sorted(rota for rota in usadas if rota not in caminhos)
    assert not faltando, f"cliente TypeScript usa rota que não existe: {faltando}"


def test_cliente_ts_nao_declara_capacidade_ausente() -> None:
    """Procura **declaração de método**, não menção em prosa — o docstring pode (e deve) citar o que não
    existe, para explicar por quê."""
    texto = CLIENTE.read_text(encoding="utf-8")
    for nome in PROIBIDOS:
        declaracao = re.compile(rf"^\s{{2}}(?:async\s+)?{nome}\s*\(", re.MULTILINE)
        assert not declaracao.search(texto), (
            f"`{nome}` não pode ser membro do cliente: não há rota. Documente o bloqueio em vez de "
            "expor método que só falha."
        )


def test_documento_cita_apenas_codigos_do_catalogo() -> None:
    texto = DOC.read_text(encoding="utf-8")
    citados = set(re.findall(r"\b[A-Z][A-Z_]{6,}\b", texto))
    conhecidos = {str(codigo) for codigo in CodigoErro}

    # Só interessa o que aparece na seção de erros; siglas soltas (HMAC, HTTP, ADR) não são códigos.
    suspeitos = {
        item
        for item in citados
        if item.endswith(
            ("_INSUFICIENTE", "_AUSENTE", "_VENCIDO", "_SUPORTADA", "_SUPORTADO", "_INVALIDO")
        )
    }
    faltando = sorted(suspeitos - conhecidos)
    assert not faltando, f"dz23.md cita código que não está no catálogo: {faltando}"


def test_documento_diz_que_conector_emite_nfse_e_nao_nfe() -> None:
    texto = DOC.read_text(encoding="utf-8")
    assert "emite **NFS-e**, não NF-e" in texto
    assert "não transmitem" in texto


def test_exemplos_de_webhook_existem_e_cobrem_a_janela() -> None:
    for arquivo in (EXEMPLO_PY, WEBHOOK_TS):
        assert arquivo.is_file(), f"exemplo de webhook ausente: {arquivo}"

    python = EXEMPLO_PY.read_text(encoding="utf-8")
    typescript = WEBHOOK_TS.read_text(encoding="utf-8")
    for nome in ("TOLERANCIA_SEGUNDOS = 300", "compare_digest"):
        assert nome in python, f"exemplo Python sem `{nome}`"
    for nome in ("JANELA_PADRAO_SEGUNDOS = 300", "timingSafeEqual"):
        assert nome in typescript, f"exemplo TypeScript sem `{nome}`"
