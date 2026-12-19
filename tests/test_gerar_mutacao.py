"""`docs/MUTACAO.md` sai das medições versionadas, e meta não atingida (ou crítico sem medição) reprova."""

from __future__ import annotations

from scripts import gerar_mutacao, mutacao


def _critico(modulo: str, mortos: int, total: int, **extra) -> dict:
    return {
        "modulo": modulo,
        "mortos": mortos,
        "total": total,
        "pontos": total,
        "sha256": mutacao._sha(modulo.partition(":")[0]),
        "sobreviventes": [],
        **extra,
    }


DEMAIS = {
    "modulos_no_sorteio": 346,
    "mutantes_no_sorteio": 20000,
    "modulos_sorteados": 2,
    "total": 10,
    "mortos": 7,
    "taxa": 0.7,
    "intervalo_95": [0.397, 0.892],
    "sobreviventes": [{"modulo": "app.main", "linha": 9, "troca": "Eq -> NotEq"}],
}


def test_pagina_das_medicoes_versionadas_esta_em_dia_e_as_metas_foram_atingidas() -> None:
    assert gerar_mutacao.main(["--check"]) == 0


def test_pagina_diz_amostra_codigo_mudado_e_sobreviventes() -> None:
    vivo = [{"linha": 7, "troca": "Add -> Sub"}]
    criticos = [
        _critico("notasbr.chave", 54, 60, pontos=97, sobreviventes=vivo),
        _critico("app.core.vault", 4, 4, sha256="outro"),
    ]
    pagina = gerar_mutacao.render(criticos, DEMAIS, "## Notas")
    assert (
        "| `notasbr.chave` | 54 / 60 (de 97 pontos) | 90,0% | o atual | 7 (`Add -> Sub`) |"
        in pagina
    )
    assert "| `app.core.vault` | 4 / 4 | 100,0% | código mudou | nenhum |" in pagina
    assert "**7 de 10 mortos: 70,0%**, intervalo de 95% de 39,7% a 89,2%" in pagina
    assert "| `app.main` | 9 | `Eq -> NotEq` |" in pagina and pagina.endswith("## Notas\n")


def test_critico_sem_medicao_abaixo_de_80_e_amostra_abaixo_de_60_reprovam(monkeypatch) -> None:
    monkeypatch.setattr(mutacao, "CRITICOS", {"a": (), "b": (), "c": ()})
    criticos = [
        {"modulo": "a", "mortos": 8, "total": 10},
        {"modulo": "b", "mortos": 79, "total": 100},
    ]
    assert gerar_mutacao.abaixo_da_meta(criticos, DEMAIS) == ["c: sem medição", "b: 79%"]
    assert gerar_mutacao.abaixo_da_meta(criticos, {**DEMAIS, "taxa": 0.59})[-1] == "demais: 59%"
