"""A linha do cClassTrib no ESTADO sai do próprio catálogo, não de número escrito à mão.

Quando o catálogo for regenerado de uma calculadora nova, `gerar_estado --check` precisa acusar a
diferença sozinho: contagens, versão, migração e commit vêm do JSON.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.tax import classificacoes
from scripts import gerar_estado


def _catalogo(tmp_path: Path, linhas: list[dict[str, str]], **extra: object) -> Path:
    arquivo = tmp_path / "catalogo.json"
    conteudo = {
        "procedencia": {
            "versao": "9.9.9",
            "commit": "abcdef0123456789abcdef0123456789abcdef01",
            "ultima_migracao": "V0123__qualquer.sql",
        },
        "total": len(linhas),
        "codigos_distintos": len({r["codigo"] for r in linhas}),
        "classificacoes": linhas,
        **extra,
    }
    arquivo.write_text(json.dumps(conteudo), encoding="utf-8")
    return arquivo


def test_texto_derivado_do_json(tmp_path: Path) -> None:
    linhas = [
        {"codigo": "000001", "inicio_vigencia": "2026-01-01", "fim_vigencia": ""},
        {"codigo": "000001", "inicio_vigencia": "2028-01-01", "fim_vigencia": ""},
        {"codigo": "220001", "inicio_vigencia": "2026-01-01", "fim_vigencia": "2026-01-01"},
    ]
    texto = gerar_estado.procedencia_cclasstrib(_catalogo(tmp_path, linhas))
    assert texto == (
        "3 linhas / 2 códigos; versões com início em 2026 e 2028, 1 com fim de vigência — "
        "calculadora RTC 9.9.9 (B0001 + migrações até V0123, commit `abcdef0`)"
    )


def test_um_unico_ano_e_milhar_com_ponto(tmp_path: Path) -> None:
    linhas = [
        {"codigo": f"{n:06d}", "inicio_vigencia": "2026-01-01", "fim_vigencia": ""}
        for n in range(1200)
    ]
    texto = gerar_estado.procedencia_cclasstrib(_catalogo(tmp_path, linhas))
    assert texto.startswith(
        "1.200 linhas / 1.200 códigos; versões com início em 2026, 0 com fim de vigência"
    )


def test_celula_do_estado_vem_do_catalogo_real() -> None:
    _, texto = gerar_estado.TABELAS["cClassTrib (IBS/CBS)"]
    assert texto == gerar_estado.procedencia_cclasstrib(classificacoes.CAMINHO_DADOS)
    assert texto.startswith("202 linhas / 187 códigos; versões com início em 2026 e 2027, 3 com")
