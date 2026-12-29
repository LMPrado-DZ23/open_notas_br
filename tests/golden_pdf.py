"""Apoio dos testes golden de representação impressa (DANFE, DANFCe, DACTE, DAMDFE).

O golden **não compara bytes do PDF**: data de criação e identificador mudam a cada geração. Ele
compara o **texto extraído** do PDF, normalizado (espaços colapsados, linhas vazias fora), contra um
arquivo `.txt` versionado em `tests/fixtures/golden/`.

A comparação ignora diferença de quebra de linha (`\\n` x espaço), porque a forma como o extrator
agrupa trechos da mesma linha pode variar entre versões do `pypdf`. A ordem das palavras, não.

Regeneração: desligada por padrão. Só com `NOTASBR_REGENERAR_GOLDEN=1` o arquivo é reescrito, e o
teste então é **pulado** (nunca passa em silêncio com o golden recém-gravado). Com `CI` definida a
regeneração é recusada: golden novo precisa nascer na máquina de quem revisa o diff.
"""

from __future__ import annotations

import difflib
import os
from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfReader

PASTA_GOLDEN = Path(__file__).parent / "fixtures" / "golden"
VARIAVEL_REGENERAR = "NOTASBR_REGENERAR_GOLDEN"


def texto_normalizado(pdf: bytes) -> str:
    """Texto do PDF, uma seção por página, linhas sem espaço sobrando e sem linha vazia."""
    paginas: list[str] = []
    for numero, pagina in enumerate(PdfReader(BytesIO(pdf)).pages, start=1):
        linhas = [" ".join(linha.split()) for linha in (pagina.extract_text() or "").splitlines()]
        corpo = "\n".join(linha for linha in linhas if linha)
        paginas.append(f"=== página {numero} ===\n{corpo}")
    return "\n".join(paginas) + "\n"


def colapsar(texto: str) -> str:
    """Forma de comparação: toda sequência de espaço/quebra vira um espaço."""
    return " ".join(texto.split())


def conferir_golden(nome: str, pdf: bytes) -> None:
    """Compara o texto do `pdf` com `tests/fixtures/golden/<nome>.txt`."""
    conferir_texto(nome, texto_normalizado(pdf))


def conferir_texto(nome: str, atual: str) -> None:
    """Compara `atual` com `tests/fixtures/golden/<nome>.txt`."""
    caminho = PASTA_GOLDEN / f"{nome}.txt"

    if os.environ.get(VARIAVEL_REGENERAR) == "1":
        if os.environ.get("CI"):
            pytest.fail(
                f"{VARIAVEL_REGENERAR}=1 recusado com CI definida: gere o golden localmente"
            )
        PASTA_GOLDEN.mkdir(parents=True, exist_ok=True)
        caminho.write_text(atual, encoding="utf-8", newline="\n")
        pytest.skip(f"golden regenerado em {caminho}: revise o diff e rode de novo sem a variável")

    if not caminho.exists():
        pytest.fail(f"golden ausente: {caminho}. Gere com {VARIAVEL_REGENERAR}=1 e revise o diff.")

    esperado = caminho.read_text(encoding="utf-8")
    assert esperado.strip(), f"golden vazio: {caminho}"
    if colapsar(esperado) != colapsar(atual):
        diferenca = "\n".join(
            difflib.unified_diff(
                esperado.splitlines(), atual.splitlines(), "golden", "atual", lineterm=""
            )
        )
        pytest.fail(
            f"texto do PDF difere do golden {caminho.name}. Se a mudança é intencional, regenere com "
            f"{VARIAVEL_REGENERAR}=1 e revise o diff.\n{diferenca}"
        )


def faixa_em_toda_folha(pdf: bytes) -> bool:
    """Toda folha tem a faixa "SEM VALOR FISCAL" da simulação: o texto inclinado, que só a marca d'água é.

    Os avisos dos manuais trazem as mesmas palavras, deitados.
    """
    from tests.impressos_comum import ler_paginas, marcas  # ele importa este módulo

    return all(any(m.texto == "SEM VALOR FISCAL" for m in marcas(p)) for p in ler_paginas(pdf))
