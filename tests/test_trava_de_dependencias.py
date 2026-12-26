"""Versões travadas: CI e imagem instalam só o que está em `uv.lock`, com hash.

Em 19/12/2026 uma publicação do `signxml` deixou o main vermelho sem commit nosso: o CI resolvia as versões na hora. Aqui
se confere, sem rede e sem o `uv`, que a trava corresponde ao `pyproject.toml`, que todo pacote tem hash e que nenhum
workflow nem o `Dockerfile` instala pacote Python fora dela. O `uv sync --locked` repete a primeira parte na instalação.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections import Counter
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement

RAIZ = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((RAIZ / ".github" / "workflows").glob("*.y*ml"))
UV_COM_HASH = "pip install --require-hashes -r ops/uv-requirements.txt"
HASH = re.compile(r"^sha256:[0-9a-f]{64}$")


def _texto(relativo: str) -> str:
    return (RAIZ / relativo).read_text(encoding="utf-8")


PROJETO = tomllib.loads(_texto("pyproject.toml"))
TRAVA = tomllib.loads(_texto("uv.lock"))


def _nome(nome: str) -> str:
    return re.sub(r"[-_.]+", "-", nome).lower()


def _faixa(texto: str) -> frozenset[str]:
    return frozenset(parte.strip() for parte in texto.split(",") if parte.strip())


Declarado = tuple[str, str, frozenset[str], frozenset[str]]


def declarados(projeto: dict) -> Counter[Declarado]:
    """`(grupo, pacote, extras, faixa)` de cada requisito do `pyproject.toml`."""
    secao = projeto["project"]
    grupos = {
        "": secao["dependencies"],
        **{f"extra {nome}": reqs for nome, reqs in secao["optional-dependencies"].items()},
        **{f"grupo {nome}": reqs for nome, reqs in projeto["dependency-groups"].items()},
    }
    return Counter(
        (grupo, _nome(req.name), frozenset(req.extras), _faixa(str(req.specifier)))
        for grupo, textos in grupos.items()
        for req in map(Requirement, textos)
    )


def _raiz_da_trava(trava: dict) -> dict:
    (raiz,) = (p for p in trava["package"] if p["name"] == "notasbr")
    return raiz


def travados(trava: dict) -> Counter[Declarado]:
    """O mesmo, como o `uv` anotou na trava ao resolver."""
    meta = _raiz_da_trava(trava)["metadata"]
    itens = []
    for req in meta["requires-dist"]:
        extra = re.fullmatch(r"extra == '([^']+)'", req.get("marker", ""))
        itens.append((f"extra {extra[1]}" if extra else "", req))
    for grupo, reqs in meta["requires-dev"].items():
        itens += [(f"grupo {grupo}", req) for req in reqs]
    return Counter(
        (grupo, req["name"], frozenset(req.get("extras", ())), _faixa(req.get("specifier", "")))
        for grupo, req in itens
    )


def sem_hash(trava: dict) -> list[str]:
    """Pacote que não vem do PyPI ou com arquivo sem SHA-256."""
    achados = []
    for pacote in trava["package"]:
        if pacote["name"] == "notasbr":
            continue
        arquivos = [*pacote.get("wheels", []), *([pacote["sdist"]] if "sdist" in pacote else [])]
        if (
            pacote["source"] != {"registry": "https://pypi.org/simple"}
            or not arquivos
            or not all(HASH.match(a.get("hash", "")) for a in arquivos)
        ):
            achados.append(pacote["name"])
    return achados


GERENCIADOR = re.compile(
    r"(?<![\w./-])(pip3?|pip-(sync|compile)|pipx|uvx?|hatch|poetry|pdm|conda|easy_install)(?![\w./-])|-m build\b"
)
PERMITIDOS = re.compile(
    r"(python -m )?pip install --require-hashes -r ops/uv-requirements\.txt"
    r"|(UV_PROJECT_ENVIRONMENT=\S+ )?uv sync --locked"
    r"( --(inexact|no-editable|no-install-project)| --(extra|group|only-group) \w+)+"
    r"|python -m pip check|pip uninstall --yes uv|python -m build --no-isolation"
)


def instalacoes_fora_da_trava(comandos: str) -> list[str]:
    """Todo uso de gerenciador de pacote Python que não seja um dos comandos permitidos, inteiro."""
    achados = []
    for linha in re.sub(r"\\\n\s*", " ", comandos).splitlines():
        for comando in re.split(r"&&|;|\|", re.sub(r"^\s*(#.*|RUN\s+)", "", linha)):
            comando = " ".join(comando.split())
            if GERENCIADOR.search(comando) and not PERMITIDOS.fullmatch(comando):
                achados.append(comando)
    return achados


# ------------------------------------------------------------------ a trava corresponde ao pyproject
def test_trava_em_sincronia_com_o_pyproject() -> None:
    assert travados(TRAVA) == declarados(PROJETO), "rode `uv lock` (docs/OPERACAO.md, seção 10)"
    assert TRAVA["requires-python"] == PROJETO["project"]["requires-python"]
    assert _raiz_da_trava(TRAVA)["version"] == PROJETO["project"]["version"]


def test_nada_no_pyproject_escapa_da_comparacao() -> None:
    """O que muda a resolução e a comparação acima não vê: marcador, ajuste do `uv` e dependência de construção."""
    secao = PROJETO["project"]
    textos = [*secao["dependencies"]]
    for extra in secao["optional-dependencies"].values():
        textos += extra
    assert [t for t in textos if Requirement(t).marker] == []
    assert set(PROJETO["tool"]["uv"]) == {"default-groups", "no-build-isolation-package"}
    construcao = PROJETO["dependency-groups"]["construcao"]
    assert set(PROJETO["build-system"]["requires"]) <= set(construcao)


def orfas(trava: dict) -> set[str]:
    """Dependência citada por um pacote e ausente da trava."""
    citadas = {
        dep["name"]
        for pacote in trava["package"]
        for deps in (
            pacote.get("dependencies", []),
            *pacote.get("optional-dependencies", {}).values(),
            *pacote.get("dev-dependencies", {}).values(),
        )
        for dep in deps
    }
    return citadas - {pacote["name"] for pacote in trava["package"]}


def test_toda_dependencia_transitiva_esta_na_trava() -> None:
    assert orfas(TRAVA) == set()
    sem_starlette = {"package": [p for p in TRAVA["package"] if p["name"] != "starlette"]}
    assert orfas(sem_starlette) == {"starlette"}


def test_versao_travada_cabe_na_faixa_declarada() -> None:
    versoes: dict[str, list[str]] = {}
    for pacote in TRAVA["package"]:
        versoes.setdefault(pacote["name"], []).append(pacote["version"])
    for _, nome, _, faixa in declarados(PROJETO):
        requisito = Requirement(f"{nome}{','.join(sorted(faixa))}")
        assert versoes.get(nome), nome
        assert all(requisito.specifier.contains(v) for v in versoes[nome]), (nome, versoes[nome])


@pytest.mark.parametrize(
    "mudanca",
    [
        lambda p: p["project"]["optional-dependencies"]["app"].append("pacote-novo>=1"),
        lambda p: p["project"]["optional-dependencies"]["app"].remove("segno>=1.6"),
        lambda p: p["project"]["optional-dependencies"]["dev"].append("segno>=1.6"),
        lambda p: p["dependency-groups"].update(construcao=["hatchling>=1.25"]),
    ],
    ids=["pacote_novo", "pacote_removido", "outro_extra", "faixa_mudou"],
)
def test_o_detector_ve_o_pyproject_mudar_sem_a_trava(mudanca) -> None:
    projeto = tomllib.loads(_texto("pyproject.toml"))
    mudanca(projeto)
    assert travados(TRAVA) != declarados(projeto)


def test_todo_pacote_vem_do_pypi_com_sha256() -> None:
    assert len(TRAVA["package"]) > 100
    assert sem_hash(TRAVA) == []


def test_o_detector_ve_pacote_sem_hash_ou_de_outra_origem() -> None:
    pypi = {"registry": "https://pypi.org/simple"}
    certo = {"hash": "sha256:" + "a" * 64}
    trava = {
        "package": [
            {"name": "bom", "source": pypi, "wheels": [certo]},
            {"name": "sem-hash", "source": pypi, "wheels": [certo], "sdist": {"url": "x"}},
            {"name": "sem-arquivo", "source": pypi},
            {"name": "do-git", "source": {"git": "https://exemplo.invalid/x"}, "wheels": [certo]},
        ]
    }
    assert sem_hash(trava) == ["sem-hash", "sem-arquivo", "do-git"]


def test_faixa_do_signxml_e_a_das_versoes_provadas() -> None:
    """A assinatura foi provada da 5.4.0 à 5.5.2 (docs/DECISOES.md); a 5.6 só entra com a prova refeita."""
    faixas = {
        str(req.specifier)
        for reqs in PROJETO["project"]["optional-dependencies"].values()
        for req in map(Requirement, reqs)
        if req.name == "signxml"
    }
    assert len(faixas) == 1
    faixa = Requirement(f"signxml{faixas.pop()}").specifier
    assert all(v in faixa for v in ("5.4.0", "5.5.0", "5.5.1", "5.5.2"))
    assert not any(v in faixa for v in ("5.3.0", "5.6.0", "6.0.0"))


# ------------------------------------------------------------------ CI e imagem usam a trava
@pytest.mark.parametrize("workflow", WORKFLOWS, ids=lambda w: w.name)
def test_workflow_so_instala_pela_trava(workflow: Path) -> None:
    jobs = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]
    for nome, job in jobs.items():
        comandos = "\n".join(str(passo.get("run", "")) for passo in job["steps"])
        assert instalacoes_fora_da_trava(comandos) == [], nome


def test_jobs_da_suite_instalam_app_e_dev_da_trava() -> None:
    jobs = yaml.safe_load(_texto(".github/workflows/ci.yml"))["jobs"]
    for nome in ("checagens", "testes", "testes-e-lint", "contrato"):
        (passo,) = (p for p in jobs[nome]["steps"] if p.get("name") == "Instalar dependências")
        assert UV_COM_HASH in passo["run"], nome
        assert "uv sync --locked --inexact --extra app --extra dev" in passo["run"], nome


def test_bootstrap_instala_pela_trava() -> None:
    """Só a instalação: a atualização do próprio `pip` é opcional (`--atualizar-pip`)."""
    linhas = [
        linha
        for linha in re.sub(r"\\\n\s*", " ", _texto("scripts/bootstrap_dev.sh")).splitlines()
        if not linha.lstrip().startswith("#") and re.search(r"pip install|\buv ", linha)
    ]
    instala = [x for x in linhas if "--upgrade pip" not in x and not x.lstrip().startswith("ok ")]
    assert len(instala) == 1
    assert UV_COM_HASH in instala[0]
    assert "uv sync --locked --inexact --extra app --extra dev" in instala[0]


def test_imagens_que_montam_a_nossa_vao_por_digest() -> None:
    fontes = re.findall(
        r"image[:=]\s*(mirror\.gcr\.io/(?:tonistiigi|moby)/\S+)", _texto(".github/workflows/ci.yml")
    )
    assert len(fontes) == 2
    assert all(re.search(r"@sha256:[0-9a-f]{64}$", fonte) for fonte in fontes)


def _dockerfile() -> str:
    linhas = _texto("Dockerfile").splitlines()
    return "\n".join(linha for linha in linhas if not linha.lstrip().startswith("#"))


def test_dockerfile_so_instala_pela_trava() -> None:
    comandos = _dockerfile()
    assert instalacoes_fora_da_trava(comandos) == []
    assert UV_COM_HASH in comandos
    assert "uv sync --locked --no-editable --extra app --extra otel" in comandos


def test_imagem_base_fixada_por_digest() -> None:
    bases = re.findall(r"^FROM\s+(\S+)", _dockerfile(), flags=re.MULTILINE)
    assert bases
    assert all(re.fullmatch(r"python:3\.12-slim@sha256:[0-9a-f]{64}", base) for base in bases)


def test_uv_fixado_com_hash() -> None:
    linhas = [
        linha.strip(" \\")
        for linha in _texto("ops/uv-requirements.txt").splitlines()
        if not linha.startswith("#")
    ]
    assert re.fullmatch(r"uv==\d+\.\d+\.\d+", linhas[0])
    assert linhas[1:] and all(re.fullmatch(r"--hash=sha256:[0-9a-f]{64}", h) for h in linhas[1:])


@pytest.mark.parametrize(
    "comando",
    [
        "python -m pip install --upgrade pip",
        'pip install -e ".[app,dev]"',
        'pip install --no-cache-dir asyncpg "sqlalchemy>=2"',
        "true && pip install ruff",
        "pip install \\\n    ruff",
        "pipx run ruff",
        "uvx ruff",
        "uv pip install ruff",
        "uv sync --extra app",
        "python -m build",
        "uv add x",
        "uv run --locked --with x pytest",
        "uv sync --locked --upgrade",
        "uv --quiet sync",
        "pip wheel x",
        "pip download x",
        "pip-sync",
        "hatch build",
        f"{UV_COM_HASH} ruff",
    ],
)
def test_o_detector_pega_instalacao_fora_da_trava(comando: str) -> None:
    assert len(instalacoes_fora_da_trava(comando)) == 1


def test_dependabot_e_release_please_mantem_a_trava() -> None:
    ecossistemas = [
        (u["package-ecosystem"], u["directory"])
        for u in yaml.safe_load(_texto(".github/dependabot.yml"))["updates"]
    ]
    assert ecossistemas == [
        ("uv", "/"),
        ("npm", "/clients/typescript"),
        ("github-actions", "/"),
        ("docker", "/"),
    ]
    # A versão do projeto também está na trava: sem isto o PR de release a deixaria fora de sincronia.
    pacote = json.loads(_texto("release-please-config.json"))["packages"]["."]
    assert pacote["extra-files"] == [
        {
            "type": "toml",
            "path": "uv.lock",
            "jsonpath": "$.package[?(@.name.value=='notasbr')].version",
        }
    ]


# ------------------------------------------------------------------ commit da imagem (ONB-002)
def test_onb_002_imagem_recebe_o_commit_do_build() -> None:
    """`GET /v2/version` devolve `GIT_COMMIT`; sem o `ARG` e o build da CI passando, sairia nulo na imagem."""
    dockerfile = _dockerfile()
    argumento = dockerfile.index('ARG GIT_COMMIT=""\nENV GIT_COMMIT=$GIT_COMMIT\n')
    assert argumento > dockerfile.rindex("\nRUN "), "commit novo não pode invalidar as camadas"
    assert "FROM" not in dockerfile[argumento:], "tem de valer no estágio final"

    passos = yaml.safe_load(_texto(".github/workflows/ci.yml"))["jobs"]["imagem-docker"]["steps"]
    (build,) = (p["run"] for p in passos if "docker buildx build" in str(p.get("run", "")))
    assert '--build-arg GIT_COMMIT="${{ github.sha }}"' in build
    assert "s/^GIT_COMMIT=//p" in build, "o passo confere o valor dentro da imagem"

    servicos = yaml.safe_load(_texto("docker-compose.yml"))["services"]
    construidos = {n: s["build"].get("args") for n, s in servicos.items() if "build" in s}
    assert set(construidos) == {"migrate", "api", "worker"}
    assert all(args == {"GIT_COMMIT": "${GIT_COMMIT:-}"} for args in construidos.values())
