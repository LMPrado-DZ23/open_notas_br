"""Guarda contra divergência entre o `openapi.json` versionado e o app real.

O contrato publicado é o que o parceiro integra. Se o código muda e o arquivo não,
alguém implementa contra um schema que não existe — e o erro aparece só em runtime,
do lado de quem integrou.

Este teste falha quando os dois divergem; a correção é regenerar o arquivo.
"""

from __future__ import annotations

import ast
import json
import os
import pathlib
import subprocess
import sys

import pytest
from app.main import criar_app

RAIZ = pathlib.Path(__file__).resolve().parent.parent


class TestOpenApiVersionado:
    def test_arquivo_existe(self) -> None:
        assert (RAIZ / "openapi.json").is_file()

    def test_esta_sincronizado_com_o_app(self) -> None:
        versionado = json.loads((RAIZ / "openapi.json").read_text(encoding="utf-8"))
        atual = criar_app().openapi()
        assert versionado.get("paths") == atual.get("paths"), (
            "openapi.json divergiu do app. Regenere com:\n"
            '  python -c "import json,pathlib; from app.main import criar_app; '
            "pathlib.Path('openapi.json').write_text("
            "json.dumps(criar_app().openapi(), ensure_ascii=False, indent=2) + chr(10), "
            'encoding="utf-8")\\"'
        )

    def test_schemas_tambem_estao_sincronizados(self) -> None:
        """Comparar só `paths` deixava passar mudança de **schema** — o contrato que o
        integrador lê. Foi assim que um campo novo em `/health` sobreviveu sem regenerar o
        arquivo (a resposta ganhou `worker` e o `openapi.json` ficou sem `EstadoWorker`).
        """
        versionado = json.loads((RAIZ / "openapi.json").read_text(encoding="utf-8"))
        atual = criar_app().openapi()
        assert versionado.get("components") == atual.get("components"), (
            "openapi.json divergiu nos schemas. Regenere (mesmo comando de cima)."
        )

    def test_o_documento_inteiro_esta_sincronizado(self) -> None:
        """O arquivo é o que `GET /openapi.json` entrega: título, versão e áreas também têm de ser os do código."""
        versionado = json.loads((RAIZ / "openapi.json").read_text(encoding="utf-8"))
        assert versionado == criar_app().openapi()

    def test_cobre_todas_as_rotas(self) -> None:
        versionado = json.loads((RAIZ / "openapi.json").read_text(encoding="utf-8"))
        rotas_app = set(criar_app().openapi()["paths"])
        assert set(versionado["paths"]) == rotas_app
        assert len(rotas_app) >= 35


#: Os dois módulos que divergiam: quem é importado primeiro fixava a ordem do enum de `ambiente` nos dois.
PRIMEIRO_IMPORT = ("app.api.v2.recebidos", "app.api.v1.capacidades")


class TestIndependeDaOrdemDeImportacao:
    """`Literal["a", "b"] == Literal["b", "a"]`, e o `typing` guarda em cache `X | None` por igualdade: o primeiro
    módulo importado decide a ordem do enum em todo lugar que usa o mesmo par. Era assim que este teste falhava
    depois de `test_transporte_inventario.py` (que importa `app.api.v2.recebidos` antes de `app.main`).
    """

    @pytest.mark.parametrize("modulo", PRIMEIRO_IMPORT)
    def test_openapi_igual_com_qualquer_modulo_importado_primeiro(self, modulo) -> None:
        programa = (
            f"import json, sys; import {modulo}; from app.main import criar_app; "
            "json.dump(criar_app().openapi()['paths'], sys.stdout, ensure_ascii=False)"
        )
        saida = subprocess.run(
            [sys.executable, "-c", programa],
            cwd=RAIZ,
            capture_output=True,
            check=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONUTF8": "1"},
        )
        versionado = json.loads((RAIZ / "openapi.json").read_text(encoding="utf-8"))
        assert json.loads(saida.stdout) == versionado["paths"]

    def test_literal_com_os_mesmos_valores_tem_uma_ordem_so(self) -> None:
        """A causa, travada no código: o mesmo conjunto de valores em `Literal` aparece sempre na mesma ordem."""
        ordens: dict[frozenset[object], dict[tuple[object, ...], list[str]]] = {}
        for arquivo in sorted((RAIZ / "app").rglob("*.py")):
            for no in ast.walk(ast.parse(arquivo.read_text(encoding="utf-8"))):
                if not (
                    isinstance(no, ast.Subscript)
                    and isinstance(no.value, ast.Name | ast.Attribute)
                    and (no.value.id if isinstance(no.value, ast.Name) else no.value.attr)
                    == "Literal"
                ):
                    continue
                elementos = no.slice.elts if isinstance(no.slice, ast.Tuple) else [no.slice]
                valores = tuple(e.value for e in elementos if isinstance(e, ast.Constant))
                if len(valores) < 2 or len(valores) != len(elementos):
                    continue
                local = f"{arquivo.relative_to(RAIZ).as_posix()}:{no.lineno}"
                ordens.setdefault(frozenset(valores), {}).setdefault(valores, []).append(local)
        divergentes = {
            str(sorted(map(str, chave))): variantes
            for chave, variantes in ordens.items()
            if len(variantes) > 1
        }
        assert not divergentes, divergentes
