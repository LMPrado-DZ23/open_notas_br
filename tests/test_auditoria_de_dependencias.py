"""Aviso de segurança ignorado no `pip-audit` só com decisão escrita, e o motivo da exceção continua verdadeiro.

O `GHSA-rr9w-vmjp-9cg9`, que a base também lista como `CVE-2026-137940` (Pillow, `ImageMath`), não tem versão
corrigida; o motor não usa `ImageMath`. Se passar a usar, ou se alguém ignorar outro aviso sem registrar, este teste
reprova.
"""

from __future__ import annotations

import re
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
IGNORADOS = {"GHSA-rr9w-vmjp-9cg9", "CVE-2026-137940"}


def _ignorados_no_ci() -> list[str]:
    texto = (RAIZ / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    (linha,) = (x for x in texto.splitlines() if "python -m pip_audit" in x)
    return re.findall(r"--ignore-vuln[ =](\S+)", linha)


def test_todo_aviso_ignorado_tem_decisao_escrita() -> None:
    ignorados = _ignorados_no_ci()
    decisoes = (RAIZ / "docs" / "DECISOES.md").read_text(encoding="utf-8")
    assert sorted(ignorados) == sorted(IGNORADOS)
    for aviso in ignorados:
        assert f"`{aviso}`" in decisoes


def test_o_motor_nao_usa_a_funcao_do_aviso_ignorado() -> None:
    usos = [
        str(arquivo.relative_to(RAIZ))
        for pasta in ("app", "src", "scripts")
        for arquivo in (RAIZ / pasta).rglob("*.py")
        if "ImageMath" in arquivo.read_text(encoding="utf-8")
    ]
    assert usos == []
