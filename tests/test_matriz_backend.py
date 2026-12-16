"""Células de backend da V7 §10 que este lote fechou: estado declarado, dependência nomeada e evidência real.

A matriz já recusa evidência inexistente (`validar()`); aqui se confere o que ela não confere: os arquivos que
a **nota** cita existem, o bloqueio da NFS-e tomada aponta a dependência D31 que consta do documento do dono, e
nenhuma célula foi marcada concluída sem a prova correspondente.
"""

from __future__ import annotations

import re
from pathlib import Path

from scripts import matriz

RAIZ = Path(__file__).resolve().parent.parent
DOCUMENTO = "Capacidades de backend (V7 §10)"
CITACAO = re.compile(r"(?:tests|scripts|data|docs|sources)/[\w./-]*[\w/]")
FECHADAS = ("V7 §10.4", "V7 §10.5", "V7 §10.6", "V7 §10.7", "V7 §10.8")


def _celulas() -> dict[str, matriz.Celula]:
    return {c.escopo.requisito: c for c in matriz.CELULAS if c.documento == DOCUMENTO}


def test_cinco_celulas_fechadas_com_evidencia_e_sem_dependencia() -> None:
    celulas = _celulas()
    for requisito in FECHADAS:
        celula = celulas[requisito]
        assert celula.implementacao is matriz.Implementacao.IMPLEMENTED, requisito
        assert celula.dependencia is matriz.Dependencia.NONE, requisito
        assert celula.validacao is not matriz.Validacao.NONE, requisito
        assert (RAIZ / celula.evidencia).is_file(), requisito


def test_recebimento_completo_continua_aberto_ate_o_adn_ter_fonte() -> None:
    celula = _celulas()["V7 §10.1"]
    assert celula.implementacao is matriz.Implementacao.IN_PROGRESS
    assert celula.dependencia is matriz.Dependencia.FONTE_OFICIAL_INDISPONIVEL
    assert "D31" in celula.nota and "NFS-e tomada via ADN" in celula.nota
    dependencias = (RAIZ / "docs/DEPENDENCIAS-DO-DONO.md").read_text(encoding="utf-8")
    assert re.search(
        r"^\| D31 \| \*\*Swagger oficial da API de contribuintes do ADN\*\*", dependencias, re.M
    )


def test_todo_arquivo_citado_nas_notas_existe() -> None:
    inexistentes = []
    for requisito, celula in _celulas().items():
        for citado in CITACAO.findall(celula.nota):
            if "{" not in citado and not (RAIZ / citado).exists():
                inexistentes.append(f"{requisito}: {citado}")
    assert not inexistentes, inexistentes
