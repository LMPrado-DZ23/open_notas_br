"""Gerador de `docs/MAPA.md`: o que o `--check` reprova, provado numa árvore temporária."""

from __future__ import annotations

import runpy
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from scripts import gerar_mapa
from scripts.mapa_dados import DADOS, Area, Dados, Documento, Nao

ARVORE = {
    "app/__init__.py": '"""Raiz do serviço."""\n',
    "app/main.py": '"""Aplicação."""\nfrom app.nfe import gerador\n',
    "app/nfe/__init__.py": '"""NF-e."""\n',
    "app/nfe/gerador.py": (
        '"""Gera o XML.\n\nMais texto.\n"""\n'
        "from app.db.models.invoice import Nota, Outra\n"
        "from . import base\n"
    ),
    "app/nfe/base.py": '"""Base."""\n',
    "app/api/__init__.py": '"""HTTP."""\n',
    "app/api/nfe.py": '"""Rota da NF-e."""\nimport app.nfe.gerador\nfrom app.nfe import X\n',
    "app/db/__init__.py": '"""Banco."""\n',
    "app/db/models/__init__.py": '"""Modelos."""\n',
    "app/db/models/invoice.py": (
        '"""Fatura."""\n\n'
        "class Base:\n    pass\n\n"
        'class Nota(Base):\n    __tablename__ = "notas"\n    x: int = 1\n    y = z = 2\n\n'
        'class Outra(Base):\n    __tablename__: str = "outras"\n'
    ),
    "app/painel/index.html": "<html></html>\n",
    "scripts/__init__.py": '"""Scripts."""\n',
    "scripts/faz.sh": "#!/usr/bin/env bash\n# Faz algo.\n",
    "docs/GUIA.md": "---\n\n# Guia de uso\n",
    "docs/dados/a.json": "{}\n",
    "tests/test_gerador.py": "from app.nfe import gerador\nfrom app import nfe\nimport os\n",
    "tests/apoio.py": "from app.api import nfe\n",
    "README.md": "# x\n",
}

ROTAS = [
    gerar_mapa.Rota("/v1/nfe/emitir", "POST", "app.api.nfe"),
    gerar_mapa.Rota("/v2/{modelo}/documentos", "POST", "app.api.nfe"),
    gerar_mapa.Rota("/health", "GET", "app.main"),
]

BASE = Dados(
    raiz={
        "app": "serviço",
        "scripts": "scripts",
        "docs": "documentos",
        "tests": "testes",
        "README.md": "apresentação",
    },
    pastas={"app/painel": "tela"},
    descricoes={"docs/dados/*.json": "medição"},
    documentos=(
        Documento(
            nome="NF-e",
            slug="nfe",
            prefixos=("/v1/nfe",),
            contrato=("app/nfe/base.py",),
            regras=Nao("sem regra própria"),
            gerador=("app/nfe/gerador.py",),
            transporte=("app/nfe/base.py",),
            eventos=Nao("não há"),
            contingencia=Nao("não há"),
            impresso=Nao("não há"),
            tabelas=("notas",),
            testes=("tests/test_gerador.py",),
        ),
    ),
    areas=(
        Area("Plataforma", ("/health",)),
        Area("Genéricas do v2", ("/v2/{modelo}",)),
    ),
)


def plantar(raiz: Path, arvore: dict[str, str]) -> list[str]:
    for caminho, texto in arvore.items():
        arquivo = raiz / caminho
        arquivo.parent.mkdir(parents=True, exist_ok=True)
        arquivo.write_text(texto, encoding="utf-8")
    return sorted(arvore)


def problemas(raiz: Path, *, extra=None, sem=(), dados=BASE, rotas=ROTAS) -> list[str]:
    arvore = {**ARVORE, **(extra or {})}
    for caminho in sem:
        del arvore[caminho]
    return gerar_mapa.montar(raiz, plantar(raiz, arvore), rotas, dados)[1]


def test_arvore_certa_nao_tem_problema_e_o_mapa_diz_onde_mexer(tmp_path: Path) -> None:
    arquivos = plantar(tmp_path, ARVORE)
    texto, erros = gerar_mapa.montar(tmp_path, arquivos, ROTAS, BASE)
    assert erros == []
    assert "[app/nfe/gerador.py](../app/nfe/gerador.py)" in texto
    assert "[app/api/nfe.py](../app/api/nfe.py)" in texto
    assert "`notas`" in texto
    assert "`POST /v1/nfe/emitir`" in texto
    assert "Gera o XML." in texto and "Mais texto" not in texto
    assert "Tabelas que usa: `notas`, `outras`" in texto
    assert "Chamado pelas rotas de: [app/api/nfe.py]" in texto
    assert "Arquivos de teste que o importam: 1" in texto
    assert "[GUIA.md](GUIA.md) — Guia de uso" in texto
    assert "[faz.sh](../scripts/faz.sh) — Faz algo." in texto
    assert "sem regra própria" in texto
    assert texto == gerar_mapa.montar(tmp_path, list(reversed(arquivos)), ROTAS, BASE)[0]


def test_documento_com_rota_propria_no_v2_nao_lista_as_genericas(tmp_path: Path) -> None:
    rotas = [*ROTAS, gerar_mapa.Rota("/v2/nfe/documentos", "GET", "app.main")]
    doc = replace(BASE.documentos[0], prefixos=("/v1/nfe", "/v2/nfe"))
    texto, erros = gerar_mapa.montar(
        tmp_path, plantar(tmp_path, ARVORE), rotas, replace(BASE, documentos=(doc,))
    )
    assert erros == []
    linha = next(linha for linha in texto.splitlines() if linha.startswith("| Rota /v2 "))
    assert "app/main.py" in linha and "app/api/nfe.py" not in linha


@pytest.mark.parametrize(
    ("extra", "sem", "trecho"),
    [
        ({"app/nfe/mudo.py": "x = 1\n"}, (), "app/nfe/mudo.py sem docstring"),
        ({"app/nfe/__init__.py": ""}, (), "app/nfe/__init__.py sem docstring"),
        ({"app/novo/a.py": '"""A."""\n'}, (), "app/novo sem __init__.py"),
        ({"app/solta/x.txt": "x"}, (), "app/solta sem descrição"),
        ({"nova/x.txt": "x"}, (), "nova sem descrição na raiz"),
        ({"SOLTO.md": "# x"}, (), "SOLTO.md sem descrição na raiz"),
        ({"docs/x.yaml": "a: 1"}, (), "docs/x.yaml sem descrição"),
        ({"docs/SEM.md": "texto\n"}, (), "docs/SEM.md sem descrição"),
        ({"scripts/mudo.sh": "#!/bin/sh\necho\n"}, (), "scripts/mudo.sh sem descrição"),
        ({"scripts/mudo.py": "x = 1\n"}, (), "scripts/mudo.py sem docstring"),
        ({}, ("app/nfe/base.py",), "caminho declarado não existe: app/nfe/base.py"),
        ({}, ("docs/dados/a.json",), "padrão declarado sem arquivo: docs/dados/*.json"),
        ({}, ("app/painel/index.html",), "pasta declarada não existe: app/painel"),
        ({}, ("README.md",), "entrada declarada não existe na raiz: README.md"),
    ],
)
def test_check_reprova_cada_falha(tmp_path: Path, extra, sem, trecho) -> None:
    assert trecho in "\n".join(problemas(tmp_path, extra=extra, sem=sem))


@pytest.mark.parametrize(
    "caminho",
    [
        "app/nfe/gerador.py.bak",
        "app/nfe/gerador.py.orig",
        "docs/GUIA.md~",
        "scripts/saida.log",
        "notas.tmp",
        "banco.dump",
        "app/nfe/__pycache__/a.pyc",
        ".ruff_cache/x",
        "docs/GUIA - Copia.md",
        "docs/GUIA (1).md",
        "Thumbs.db",
        ".coverage.maquina.1",
    ],
)
def test_check_reprova_lixo_rastreado(tmp_path: Path, caminho: str) -> None:
    assert f"arquivo de lixo no repositório: {caminho}" in problemas(tmp_path, extra={caminho: "x"})


def test_fonte_oficial_nao_e_julgada_como_lixo(tmp_path: Path) -> None:
    dados = replace(BASE, raiz={**BASE.raiz, "sources": "fontes"})
    erros = problemas(tmp_path, extra={"sources/oficiais/x/pagina (1).html": "x"}, dados=dados)
    assert erros == []


def test_rota_sem_dono_e_prefixo_sem_rota(tmp_path: Path) -> None:
    rotas = [*ROTAS, gerar_mapa.Rota("/v1/nfe-nova", "GET", "app.main")]
    assert "rota sem dono: /v1/nfe-nova (app.main)" in problemas(tmp_path, rotas=rotas)
    assert "prefixo declarado sem rota: /health" in problemas(tmp_path, rotas=ROTAS[:2])


def test_tabela_declarada_que_nao_existe(tmp_path: Path) -> None:
    doc = replace(BASE.documentos[0], tabelas=("sumiu",))
    assert "NF-e: tabela que não existe: sumiu" in problemas(
        tmp_path, dados=replace(BASE, documentos=(doc,))
    )


def test_main_grava_confere_e_reprova_desatualizado(tmp_path: Path, capsys) -> None:
    arquivos = plantar(tmp_path, ARVORE)
    args = {"raiz": tmp_path, "rotas": ROTAS, "dados": BASE, "arquivos": arquivos}
    assert gerar_mapa.main(["--check"], **args) == 1
    assert gerar_mapa.main([], **args) == 0
    assert gerar_mapa.main(["--check"], **args) == 0
    plantar(tmp_path, {"docs/NOVO.md": "# Novo\n", "scripts/novo.py": '"""Novo."""\n'})
    args["arquivos"] = [*arquivos, "docs/NOVO.md", "scripts/novo.py"]
    capsys.readouterr()
    assert gerar_mapa.main(["--check"], **args) == 1
    saida = capsys.readouterr().out
    assert "fora do índice: docs/NOVO.md" in saida and "fora do índice: scripts/novo.py" in saida
    assert "desatualizado" in saida


def test_main_reprova_problema_mesmo_gravando(tmp_path: Path, capsys) -> None:
    arquivos = plantar(tmp_path, {**ARVORE, "lixo.tmp": "x"})
    args = {"raiz": tmp_path, "rotas": ROTAS, "dados": BASE, "arquivos": arquivos}
    assert gerar_mapa.main([], **args) == 1
    assert gerar_mapa.main(["--check"], **args) == 1
    assert "lixo.tmp" in capsys.readouterr().out


def test_listar_usa_o_git(tmp_path: Path) -> None:
    """Versionado em qualquer lugar; novo, só nas pastas de código e documento; ignorado e apagado ficam de fora."""
    plantar(
        tmp_path,
        {
            ".gitignore": "*.ignorado\n",
            "versionado": "v",
            "apagado": "a",
            "solto-na-raiz.txt": "s",
            "docs/novo.md": "# n",
            "docs/x.ignorado": "i",
        },
    )
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "versionado", "apagado"], cwd=tmp_path, check=True)
    (tmp_path / "apagado").unlink()
    assert gerar_mapa.listar(tmp_path) == ["docs/novo.md", "versionado"]


def test_rota_de_fora_do_repositorio_aparece_pelo_nome_do_modulo(tmp_path: Path) -> None:
    rotas = [*ROTAS, gerar_mapa.Rota("/health/x", "GET", "outra.biblioteca")]
    texto, erros = gerar_mapa.montar(tmp_path, plantar(tmp_path, ARVORE), rotas, BASE)
    assert erros == []
    assert "outra.biblioteca" in texto


def test_executavel_pela_linha_de_comando(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["gerar_mapa", "--help"])
    monkeypatch.delitem(sys.modules, "scripts.gerar_mapa")
    with pytest.raises(SystemExit) as saida:
        runpy.run_module("scripts.gerar_mapa", run_name="__main__")
    assert saida.value.code == 0


def test_o_mapa_versionado_esta_em_dia() -> None:
    assert gerar_mapa.main(["--check"]) == 0
    assert DADOS.documentos
