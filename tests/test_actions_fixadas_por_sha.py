"""Toda Action de terceiro dos workflows vai fixada pelo SHA do commit, com a versão em comentário (A04).

Etiqueta (`@v7`, `@release/v1`) é ponteiro móvel: quem controla o repositório da Action troca o código que o CI roda,
inclusive no job que publica no PyPI. O SHA não se move. O Dependabot (ecossistema `github-actions`) segue abrindo os
PR de atualização, que trocam SHA e comentário juntos.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((RAIZ / ".github" / "workflows").glob("*.y*ml"))
USO = re.compile(r"^\s*(?:-\s+)?uses:\s*(?P<ref>\S+)(?P<resto>.*)$")
SHA = re.compile(r"^[0-9a-f]{40}$")
VERSAO = re.compile(r"^#\s*v\d+(\.\d+){0,2}(\b.*)?$")


def usos(texto: str) -> list[tuple[int, str, str]]:
    """`(linha, referência, resto da linha)` de cada `uses:` do workflow."""
    achados = []
    for numero, linha in enumerate(texto.splitlines(), start=1):
        correspondencia = USO.match(linha)
        if correspondencia:
            achados.append((numero, correspondencia["ref"], correspondencia["resto"].strip()))
    return achados


def problemas(texto: str) -> list[str]:
    """O que está fora da regra: sem SHA de 40 caracteres, ou sem a versão em comentário."""
    achados = []
    for numero, ref, resto in usos(texto):
        if ref.startswith(("./", "docker://")):
            continue  # ação local: é código deste repositório, não de terceiro
        _, _, fixacao = ref.partition("@")
        if not SHA.match(fixacao):
            achados.append(f"linha {numero}: `{ref}` não está fixada por SHA de 40 caracteres")
        elif not VERSAO.match(resto):
            achados.append(f"linha {numero}: `{ref}` sem a versão em comentário (`# v1.2.3`)")
    return achados


def test_ha_workflows_e_usos_para_conferir() -> None:
    assert [w.name for w in WORKFLOWS] == ["ci.yml", "release-please.yml"]
    assert sum(len(usos(w.read_text(encoding="utf-8"))) for w in WORKFLOWS) >= 20


@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda w: w.name)
def test_toda_action_de_terceiro_esta_fixada_por_sha_com_versao(workflow: Path) -> None:
    assert problemas(workflow.read_text(encoding="utf-8")) == []


def test_o_detector_pega_etiqueta_sha_curto_e_falta_de_versao() -> None:
    sha = "a" * 40
    texto = "\n".join(
        [
            "      - uses: actions/checkout@v7",
            "        uses: pypa/gh-action-pypi-publish@release/v1",
            f"      - uses: actions/setup-node@{'b' * 39}",
            f"      - uses: actions/setup-go@{sha}",
            f"      - uses: actions/setup-python@{sha} # tag antiga",
            f"      - uses: actions/upload-artifact@{sha} # v7.0.2",
            "      - uses: ./.github/actions/local",
            f"      - uses: actions/cache@{sha.upper()} # v4.0.0",
        ]
    )
    achados = problemas(texto)
    assert [a.split(":")[0] for a in achados] == [
        "linha 1",
        "linha 2",
        "linha 3",
        "linha 4",
        "linha 5",
        "linha 8",
    ]


def test_dependabot_segue_atualizando_as_actions() -> None:
    texto = (RAIZ / ".github" / "dependabot.yml").read_text(encoding="utf-8")
    assert re.search(r'package-ecosystem:\s*"github-actions"\s*\n\s*directory:\s*"/"', texto)
