"""`scripts/teste-restrita.cmd` de verdade, numa pasta com nome difícil: instalação incompleta se conserta sozinha."""

from __future__ import annotations

import os
import subprocess
import sys
import venv
from dataclasses import dataclass
from pathlib import Path

import pytest
from scripts.teste_restrita import partida
from scripts.teste_restrita.relatorio import RAIZ

UV = r"""@echo off
echo %*>> "%REGISTRO%"
if not exist "%REDE%" (
  echo error: Failed to download distributions
  exit /b 2
)
> ".venv\Lib\site-packages\biblioteca.py" echo RESPOSTA = 7
exit /b 0
"""
PROGRAMA = """import sys
import biblioteca


def main():
    print("rodou", sys.argv[1:])
    return biblioteca.RESPOSTA
"""


@dataclass
class Projeto:
    raiz: Path
    ambiente: dict[str, str]

    def rodar(self, *argumentos: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["cmd", "/d", "/c", "scripts\\teste-restrita.cmd", *argumentos],
            cwd=self.raiz,
            env=self.ambiente,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    @property
    def downloads(self) -> list[str]:
        registro = Path(self.ambiente["REGISTRO"])
        return registro.read_text().splitlines() if registro.exists() else []


@pytest.fixture
def projeto(tmp_path) -> Projeto:
    raiz = tmp_path / "pasta do (projeto) é & 100% !"
    pacote = raiz / "scripts" / "teste_restrita"
    pacote.mkdir(parents=True)
    for nome in ("teste-restrita.cmd", "teste_restrita/partida.py"):
        (raiz / "scripts" / nome).write_bytes((RAIZ / "scripts" / nome).read_bytes())
    (pacote / "__main__.py").write_text(PROGRAMA, encoding="utf-8")
    rota = raiz / "app" / "api" / "v2"
    rota.mkdir(parents=True)
    (rota / "nfse.py").write_text("", encoding="utf-8")
    # Como o `uv` deixa quando a internet cai: o Python está lá, as bibliotecas não.
    venv.create(raiz / ".venv", with_pip=False)
    falso = tmp_path / "bin"
    falso.mkdir()
    (falso / "uv.cmd").write_bytes(UV.replace("\n", "\r\n").encode())
    sistema = Path(os.environ["SYSTEMROOT"]) / "System32"
    ambiente = {k: v for k, v in os.environ.items() if k.upper() not in ("PATH", "PYTHONPATH")}
    ambiente |= {
        "PATH": f"{falso};{sistema}",
        "REGISTRO": str(tmp_path / "uv.txt"),
        "REDE": str(tmp_path / "rede"),
    }
    return Projeto(raiz, ambiente)


@pytest.mark.skipif(sys.platform != "win32", reason="o .cmd só roda no Windows")
def test_falha_de_internet_explica_e_a_execucao_seguinte_se_recupera(projeto: Projeto) -> None:
    for vez in (1, 2):
        sem_rede = projeto.rodar()
        assert sem_rede.returncode == 1
        assert len(projeto.downloads) == 3 * vez
        assert sem_rede.stdout.count("O download falhou. Confira a internet") == 2
        assert "Nada foi enviado" in sem_rede.stdout
        assert "Traceback" not in sem_rede.stdout + sem_rede.stderr

    Path(projeto.ambiente["REDE"]).touch()
    recuperada = projeto.rodar("--enviar")
    assert "rodou ['--enviar']" in recuperada.stdout
    assert recuperada.returncode == 7
    assert projeto.downloads[-1].split() == ["sync", "--frozen", "--inexact"]

    # Completa, a instalação não chama mais o `uv`.
    feitos = len(projeto.downloads)
    assert projeto.rodar().returncode == 7
    assert len(projeto.downloads) == feitos


@pytest.mark.skipif(sys.platform != "win32", reason="o .cmd só roda no Windows")
def test_biblioteca_que_continua_faltando_e_reinstalada_e_nao_repete_sem_fim(
    projeto: Projeto,
) -> None:
    Path(projeto.ambiente["REDE"]).touch()
    (projeto.raiz / "scripts" / "teste_restrita" / "__main__.py").write_text("import nao_existe\n")
    quebrada = projeto.rodar()
    assert quebrada.returncode == 1
    assert "Nada foi enviado" in quebrada.stdout
    assert [linha.split()[-1] for linha in projeto.downloads] == [
        "--inexact",
        "--reinstall",
        "--reinstall",
    ]


@pytest.mark.skipif(sys.platform != "win32", reason="o .cmd só roda no Windows")
def test_sem_uv_ensina_a_instalar(projeto: Projeto) -> None:
    projeto.ambiente["PATH"] = projeto.ambiente["PATH"].partition(";")[2]
    falta = projeto.rodar()
    assert falta.returncode == 1
    assert "winget install astral-sh.uv" in falta.stdout


@pytest.mark.parametrize("argumentos", [[], ["--enviar"]])
def test_partida_entrega_o_resultado_do_roteiro(monkeypatch, argumentos: list[str]) -> None:
    monkeypatch.setattr(sys, "argv", ["partida", *argumentos])
    monkeypatch.setattr("scripts.teste_restrita.__main__.main", lambda: 5)
    assert partida.main() == 5


@pytest.mark.parametrize(
    ("argumentos", "falta"),
    [([], "scripts.teste_restrita.__main__"), (["--enviar"], "app.api.v2.nfse")],
)
def test_partida_reconhece_biblioteca_que_falta(
    monkeypatch, argumentos: list[str], falta: str
) -> None:
    monkeypatch.setattr(sys, "argv", ["partida", *argumentos])
    monkeypatch.setitem(sys.modules, falta, None)
    assert partida.main() == partida.INCOMPLETO
