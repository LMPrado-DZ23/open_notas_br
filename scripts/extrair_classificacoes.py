"""Extrai o catálogo de classificação tributária do IBS/CBS da calculadora oficial.

Fonte: `calculadora-rtc-regime-regular` (Receita Federal, licença MIT), tabela
`CLASSIFICACAO_TRIBUTARIA` **no estado final do banco**.

O arquivo-base `B0001` é só o ponto de partida: as migrações `V*.sql` incluem, renumeram,
excluem e reabrem classificações. Ler só o arquivo-base devolvia um catálogo parado em setembro
de 2025 — com códigos que a Receita já excluiu e sem os que ela criou depois. Por isso o script
**reconstrói o banco** como o Flyway da calculadora faz e lê a tabela no fim. A reconstrução (ordem
das migrações, transação por script, `PRAGMA foreign_key_check` no fim) e a procedência ficam em
`scripts/calculadora_rtc.py`, compartilhadas com os outros extratores da calculadora.

A saída registra a procedência (repositório, commit, versão do `pom.xml` e última
migração aplicada), para que qualquer um refaça a extração e chegue ao mesmo arquivo.

Uso::

    python -m scripts.extrair_classificacoes <raiz-da-calculadora> <saida.json>
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path
from typing import Any

from scripts import calculadora_rtc

TABELA = "CLASSIFICACAO_TRIBUTARIA"

#: Coluna do banco -> campo do JSON. As demais colunas (memória de cálculo,
#: indicadores de monofasia e de grupos) ficam de fora para não inflar o arquivo.
COLUNAS = {
    "CLTR_ID": "id",
    "CLTR_CD": "codigo",
    "CLTR_DESCRICAO": "descricao",
    "CLTR_TIPO_ALIQUOTA": "tipo_aliquota",
    "CLTR_NOMENCLATURA": "nomenclatura",
    "CLTR_SITR_ID": "situacao_tributaria_id",
    "CLTR_INICIO_VIGENCIA": "inicio_vigencia",
    "CLTR_FIM_VIGENCIA": "fim_vigencia",
    "CLTR_ANEXO": "anexo",
}

# Nomes que este módulo sempre expôs continuam aqui, agora vindos do módulo comum: quem importava
# `extrair_classificacoes` (e os testes dele) acha as mesmas funções, com o mesmo comportamento.
REPOSITORIO = calculadora_rtc.REPOSITORIO
ErroExtracao = calculadora_rtc.ErroExtracao
migracoes = calculadora_rtc.migracoes
reconstruir = calculadora_rtc.reconstruir
subprocess = calculadora_rtc.subprocess
_commit = calculadora_rtc.commit
_versao = calculadora_rtc.versao


def extrair(conexao: sqlite3.Connection) -> list[dict[str, str]]:
    """Lê a tabela final, já com todas as migrações aplicadas."""
    registros: list[dict[str, str]] = []
    vistos: dict[tuple[str, str], str] = {}
    for registro in calculadora_rtc.ler_tabela(conexao, TABELA, COLUNAS):
        if not registro["id"].isdigit():
            raise ErroExtracao(f"id não numérico em {TABELA}: {registro}")
        if not calculadora_rtc.RE_CODIGO_6.match(registro["codigo"]):
            raise ErroExtracao(f"código fora do padrão de 6 dígitos: {registro}")
        chave = (registro["codigo"], registro["inicio_vigencia"])
        if chave in vistos:
            # Duas versões com o mesmo início não têm ordem: o catálogo escolheria uma ao acaso.
            raise ErroExtracao(
                f"código {chave[0]} com início {chave[1]} em mais de uma linha "
                f"(ids {vistos[chave]} e {registro['id']})"
            )
        vistos[chave] = registro["id"]
        calculadora_rtc.exigir_datas_iso(registro, "inicio_vigencia", "fim_vigencia")
        registros.append(registro)

    # NÃO deduplicar por código: o catálogo oficial é versionado e REUSA códigos
    # entre versões (000001 existe com descrição diferente em 2026 e em 2027).
    return sorted(registros, key=lambda r: (r["codigo"], r["inicio_vigencia"], int(r["id"])))


def procedencia(raiz: Path, aplicadas: list[Path]) -> dict[str, Any]:
    """De onde veio o catálogo: repositório, commit, versão e migrações aplicadas."""
    return calculadora_rtc.procedencia(raiz, aplicadas, ler_commit=_commit, ler_versao=_versao)


def principal(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    raiz = Path(argv[1])
    destino = Path(argv[2])

    try:
        conexao, aplicadas = reconstruir(raiz)
        registros = extrair(conexao)
        origem = procedencia(raiz, aplicadas)
    except ErroExtracao as exc:
        print(f"extração recusada: {exc}", file=sys.stderr)
        return 1
    if not registros:
        print("nenhuma classificação extraída: verifique a versão da calculadora", file=sys.stderr)
        return 1

    conteudo = {
        "fonte": "calculadora-rtc-regime-regular — CLASSIFICACAO_TRIBUTARIA (B0001 + migrações V*)",
        "gerado_por": "scripts/extrair_classificacoes.py",
        "aviso": (
            "Dados de referência oficial: estado final da tabela depois de aplicar o arquivo-base e "
            "todas as migrações da calculadora publicada pela Receita. Versão nova da calculadora "
            "exige reexecutar o script."
        ),
        "procedencia": origem,
        "total": len(registros),
        "codigos_distintos": len({r["codigo"] for r in registros}),
        "classificacoes": registros,
    }
    calculadora_rtc.gravar_json(destino, conteudo)
    print(
        f"{len(registros)} classificações ({origem['versao']}, {origem['commit'][:7]}) -> {destino}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(principal(sys.argv))
