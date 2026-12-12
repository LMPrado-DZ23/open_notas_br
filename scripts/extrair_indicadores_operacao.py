"""Extrai o catálogo do indicador de operação do IBS/CBS (`cIndOp`) da calculadora oficial.

Fonte: `calculadora-rtc-regime-regular` (Receita Federal, licença MIT), tabela
`INDICADOR_OPERACAO_IBS_CBS` **no estado final do banco** — a tabela nem existe no arquivo-base: nasce
na migração `V0020` e muda de vigência em várias outras (`V0043`, `V0054`, `V0058`, `V0065`, `V0074`).
A reconstrução do banco e a procedência vêm de `scripts/calculadora_rtc.py`, a mesma do catálogo
`cClassTrib`.

O catálogo é **versionado por vigência** e **reusa códigos**: a tabela do Anexo VII que vale até
2026-12-06 e a que vale desde 2026-12-07 têm códigos em comum (às vezes com outro local de incidência,
como `030102`), códigos que só existem na primeira (`030103`) e códigos novos (`010101`). Por isso o
extrator:

- não deduplica por código;
- recusa duas linhas com o mesmo (código, início) e duas versões do mesmo código com vigências que se
  sobrepõem — a calculadora consulta `:data BETWEEN início AND COALESCE(fim, :data)`, e com sobreposição
  a mesma data teria duas respostas.

Uso::

    python -m scripts.extrair_indicadores_operacao <raiz-da-calculadora> <saida.json>
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

from scripts import calculadora_rtc
from scripts.calculadora_rtc import ErroExtracao

TABELA = "INDICADOR_OPERACAO_IBS_CBS"

#: Coluna do banco -> campo do JSON. Os códigos numéricos de local (`IOIC_CD_LOCAL_*`) ficam de fora:
#: são chaves internas da calculadora, sem correspondência no leiaute da DPS.
COLUNAS = {
    "IOIC_ID": "id",
    "IOIC_CD": "codigo",
    "IOIC_TIPO_OPERACAO": "tipo_operacao",
    "IOIC_LOCAL_INCIDENCIA": "local_incidencia",
    "IOIC_INICIO_VIGENCIA": "inicio_vigencia",
    "IOIC_FIM_VIGENCIA": "fim_vigencia",
}


def _sem_sobreposicao(registros: list[dict[str, str]]) -> None:
    """Versões do mesmo código, em ordem de início, precisam terminar antes da seguinte começar."""
    anterior: dict[str, str] | None = None
    for registro in registros:  # já ordenados por (código, início)
        if anterior is not None and anterior["codigo"] == registro["codigo"]:
            fim = anterior["fim_vigencia"]
            if not fim or fim >= registro["inicio_vigencia"]:
                raise ErroExtracao(
                    f"código {registro['codigo']} com vigências sobrepostas "
                    f"(ids {anterior['id']} e {registro['id']}): a mesma data teria duas versões"
                )
        anterior = registro


def extrair(conexao: sqlite3.Connection) -> list[dict[str, str]]:
    """Lê a tabela final, já com todas as migrações aplicadas."""
    registros: list[dict[str, str]] = []
    vistos: dict[tuple[str, str], str] = {}
    for registro in calculadora_rtc.ler_tabela(conexao, TABELA, COLUNAS):
        if not registro["id"].isdigit():
            raise ErroExtracao(f"id não numérico em {TABELA}: {registro}")
        if not calculadora_rtc.RE_CODIGO_6.match(registro["codigo"]):
            raise ErroExtracao(f"código fora do padrão de 6 dígitos: {registro}")
        if not registro["inicio_vigencia"]:
            raise ErroExtracao(f"linha sem início de vigência: {registro}")
        calculadora_rtc.exigir_datas_iso(registro, "inicio_vigencia", "fim_vigencia")
        chave = (registro["codigo"], registro["inicio_vigencia"])
        if chave in vistos:
            raise ErroExtracao(
                f"código {chave[0]} com início {chave[1]} em mais de uma linha "
                f"(ids {vistos[chave]} e {registro['id']})"
            )
        vistos[chave] = registro["id"]
        registros.append(registro)

    ordenados = sorted(registros, key=lambda r: (r["codigo"], r["inicio_vigencia"]))
    _sem_sobreposicao(ordenados)
    return ordenados


def principal(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    raiz = Path(argv[1])
    destino = Path(argv[2])

    try:
        conexao, aplicadas = calculadora_rtc.reconstruir(raiz)
        registros = extrair(conexao)
        origem = calculadora_rtc.procedencia(raiz, aplicadas)
    except ErroExtracao as exc:
        print(f"extração recusada: {exc}", file=sys.stderr)
        return 1
    if not registros:
        print("nenhum indicador extraído: verifique a versão da calculadora", file=sys.stderr)
        return 1

    conteudo = {
        "fonte": "calculadora-rtc-regime-regular — INDICADOR_OPERACAO_IBS_CBS (B0001 + migrações V*)",
        "gerado_por": "scripts/extrair_indicadores_operacao.py",
        "aviso": (
            "Dados de referência oficial: estado final da tabela do indicador de operação (cIndOp, "
            "Anexo VII da NFS-e) depois de aplicar o arquivo-base e todas as migrações da calculadora "
            "publicada pela Receita. Versão nova da calculadora exige reexecutar o script."
        ),
        "procedencia": origem,
        "total": len(registros),
        "codigos_distintos": len({r["codigo"] for r in registros}),
        "indicadores": registros,
    }
    calculadora_rtc.gravar_json(destino, conteudo)
    print(f"{len(registros)} indicadores ({origem['versao']}, {origem['commit'][:7]}) -> {destino}")
    return 0


if __name__ == "__main__":
    raise SystemExit(principal(sys.argv))
