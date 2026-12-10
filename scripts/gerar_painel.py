"""Gera docs/PAINEL.md medindo o estado real.

Regra que este script existe para garantir: **se a medição falhar, abortar**. O bug
anterior gravou `Testes coletados: 0` num projeto com 1068 testes porque o regex não
casou e o script seguiu em frente. Um painel que se diz derivado não pode inventar zero
em silêncio.

Por que este arquivo mudou (2026-12-06)
---------------------------------------
O painel "voltava para o antigo" por dois motivos, e o segundo era o pior:

1. ninguém rodava a geração, e nada no gate reclamava — os números ficaram em 61 rotas e 2.541
   testes enquanto o projeto já tinha 113 rotas e 4.281 testes;
2. as seções "Lacunas do documento v10.0", "Fatias do plano original" e "Bloqueios externos" eram
   **texto literal** dentro de `montar()`, congelado em 27/11. Mesmo regerado, o painel continuaria
   dizendo "Admin auth — chave estática (ADR 0001)", "F9.5 Contingência ⬜" e "NFS-e multi-prefeitura
   bloqueado" — coisas que o código já superou há semanas.

Texto congelado dentro de um gerador é documento disfarçado de medição. As seções que descrevem
**julgamento** (o que falta, o que está bloqueado) passam a viver nas fontes que já são geradas e
conferidas no gate — `docs/ESTADO.md`, `docs/MATRIZ-CAPACIDADES.md`, `docs/RASTREABILIDADE.md`,
`docs/DEPENDENCIAS-DO-DONO.md`. Aqui fica só o que se mede, mais o ponteiro para o resto.

Uso:
    python -m scripts.gerar_painel            # mede tudo (roda a suíte) e grava
    python -m scripts.gerar_painel --check    # mede só a estrutura e compara (sem rodar a suíte)
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import subprocess
import sys
from datetime import date

RAIZ = pathlib.Path(__file__).resolve().parent.parent
PAINEL = RAIZ / "docs" / "PAINEL.md"
MUNICIPIOS = RAIZ / "data" / "ibge_municipios.json"
UFS = RAIZ / "data" / "ibge_ufs.json"


class ErroDeMedicao(Exception):
    """A medição não produziu número. Abortar é obrigatório: nunca gravar default."""


def medir_testes() -> int:
    """Conta testes pelo relatório JUnit, não por regex de texto.

    A primeira versão procurava "N passed" na saída do pytest e **não achava** — o que
    fez o gerador abortar (comportamento certo) em vez de gravar 0. O JUnit é
    determinístico: um `<testcase>` por teste, sem depender de formatação de resumo.
    """
    import tempfile
    import xml.etree.ElementTree as ET

    with tempfile.NamedTemporaryFile(suffix=".xml", delete=False) as arquivo:
        destino = pathlib.Path(arquivo.name)
    try:
        saida = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", f"--junit-xml={destino}"],
            cwd=RAIZ,
            capture_output=True,
            text=True,
            timeout=1800,
        )
        if not destino.is_file() or destino.stat().st_size == 0:
            raise ErroDeMedicao(
                f"pytest não gerou relatório (rc={saida.returncode}); abortando em vez de gravar 0"
            )
        raiz = ET.parse(destino).getroot()
        casos = raiz.findall(".//testcase")
        total = len(casos)
        if total <= 0:
            raise ErroDeMedicao(f"relatório sem casos de teste: {total}")
        return total
    finally:
        destino.unlink(missing_ok=True)


def medir_seed() -> tuple[int, int]:
    """Municípios e UFs do seed do IBGE, contados do arquivo — não de um número escrito à mão."""
    try:
        municipios = json.loads(MUNICIPIOS.read_text(encoding="utf-8"))
        ufs = json.loads(UFS.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ErroDeMedicao(f"seed do IBGE ilegível: {exc}") from exc
    if not municipios or not ufs:
        raise ErroDeMedicao("seed do IBGE vazio")
    return len(municipios), len(ufs)


def medir_estrutura() -> dict[str, int | str]:
    sys.path.insert(0, str(RAIZ))
    import app.db.models  # noqa: F401 - registra as tabelas
    from app.db.base import Base
    from app.main import criar_app

    from scripts import matriz

    rotas = len(criar_app().openapi()["paths"])
    migrations = sorted(p.name for p in (RAIZ / "alembic" / "versions").glob("*.py"))
    if not rotas or not migrations:
        raise ErroDeMedicao("rotas ou migrations não medidas")
    municipios, ufs = medir_seed()
    inventario_concluidas, inventario_aplicaveis, inaplicaveis = matriz.progresso_inventario()
    escopo = matriz.progresso_escopo()
    pendentes_mapeamento = matriz.escopos_pendentes()
    return {
        "rotas": rotas,
        "tabelas": len(Base.metadata.tables),
        "migrations": len(migrations),
        "head": migrations[-1].split("_")[0],
        "municipios": municipios,
        "ufs": ufs,
        "escopo_v7_concluidas": inventario_concluidas,
        "escopo_v7_aplicaveis": inventario_aplicaveis,
        "escopo_v7_na": inaplicaveis,
        "escopo_v7_percentual": (
            f"{escopo[0] / escopo[1]:.2%}" if escopo is not None else "NÃO CALCULÁVEL"
        ),
        "escopo_v7_mapeamento_pendente": pendentes_mapeamento,
    }


def montar(estrutura: dict[str, int | str], testes: int | None) -> str:
    testes_linha = (
        f"| Testes aprovados | {testes} |\n"
        if testes is not None
        else "| Testes aprovados | ver `docs/ESTADO.md` |\n"
    )
    return f"""# Painel (vista derivada)

> Gerado por `python -m scripts.gerar_painel` em {date.today().isoformat()}. **Não editar à mão.**
> Fonte de verdade da intenção: `PLANO.md`. Do estado: código + testes medidos agora.

## Baseline medida

| Métrica | Valor |
|---|---|
| Rotas | {estrutura["rotas"]} |
| Tabelas ORM | {estrutura["tabelas"]} |
| Migrations | {estrutura["migrations"]} (head `{estrutura["head"]}`) |
{testes_linha}| Municípios no seed | {estrutura["municipios"]} (IBGE, {estrutura["ufs"]} UFs) |
| Cobertura fiscal universal V7 | {estrutura["escopo_v7_percentual"]}; {estrutura["escopo_v7_mapeamento_pendente"]} células sem escopo enumerado; inventário provisório {estrutura["escopo_v7_concluidas"]}/{estrutura["escopo_v7_aplicaveis"]}, {estrutura["escopo_v7_na"]} N/A oficiais |
| Postgres de teste | porta 55434, db `notasbr` |

## Onde está o resto (e por que não está aqui)

Este painel já teve tabelas de "lacunas", "fatias do plano" e "bloqueios externos" escritas como
**texto literal** dentro do gerador. Congeladas em 27/11, continuaram afirmando coisas que o código
já havia superado — "admin auth por chave estática (ADR 0001)", "contingência ⬜", "NFS-e
multi-prefeitura bloqueado". Um documento que se diz derivado não pode carregar julgamento escrito à
mão: ou mede, ou aponta para quem mede.

| Assunto | Fonte única | Gerador |
|---|---|---|
| Estado por documento/capacidade/UF e dependência | `docs/ESTADO.md` | `scripts.gerar_estado.py` |
| Matriz de três dimensões (implementação, validação, dependência) | `docs/MATRIZ-CAPACIDADES.md` | `scripts.gerar_matriz.py` |
| Requisito → fonte oficial → código → teste → evidência | `docs/RASTREABILIDADE.md` | `scripts.gerar_rastreabilidade.py` |
| Cobertura em três eixos (linha/ramo, funcional, fiscal) | `docs/COBERTURA.md` | `scripts.gerar_cobertura.py` |
| O que depende de decisão ou credencial do proprietário | `docs/DEPENDENCIAS-DO-DONO.md` | manual, por natureza |
| Decisões de arquitetura e escopo | `docs/DECISOES.md` (ADRs) | manual, por natureza |

Todas as quatro primeiras são conferidas no gate (`--check`): se o código mudar e o documento não,
o gate reprova. Este painel entrou na mesma lista em 2026-12-06.
"""


#: Linhas da baseline que o `--check` confere sem rodar a suíte. A contagem de testes fica de fora:
#: medi-la exige `pytest` inteiro, e o gate já roda a suíte numa checagem própria.
_ESTRUTURAIS = (
    ("Rotas", r"^\| Rotas \| (?P<valor>\d+) \|$"),
    ("Tabelas ORM", r"^\| Tabelas ORM \| (?P<valor>\d+) \|$"),
    ("Migrations", r"^\| Migrations \| (?P<valor>\d+) \(head `(?P<head>[0-9A-Za-z]+)`\) \|$"),
    (
        "Municípios no seed",
        r"^\| Municípios no seed \| (?P<valor>\d+) \(IBGE, (?P<ufs>\d+) UFs\) \|$",
    ),
)


def conferir(conteudo: str, estrutura: dict[str, int | str]) -> str | None:
    """Divergência encontrada no texto do painel, ou `None` se está em dia."""
    for nome, padrao in _ESTRUTURAIS:
        achado = re.search(padrao, conteudo, re.MULTILINE)
        if achado is None:
            return f"linha '{nome}' ausente ou em formato desconhecido no painel"
        if int(achado.group("valor")) != int(estrutura[_chave(nome)]):
            return f"'{nome}': painel diz {achado.group('valor')}, medido {estrutura[_chave(nome)]}"
        if nome == "Migrations" and achado.group("head") != estrutura["head"]:
            return f"head: painel diz {achado.group('head')}, medido {estrutura['head']}"
        if nome == "Municípios no seed" and int(achado.group("ufs")) != int(estrutura["ufs"]):
            return f"UFs: painel diz {achado.group('ufs')}, medido {estrutura['ufs']}"
    esperado = (
        f"| Cobertura fiscal universal V7 | {estrutura['escopo_v7_percentual']}; "
        f"{estrutura['escopo_v7_mapeamento_pendente']} células sem escopo enumerado; "
        f"inventário provisório {estrutura['escopo_v7_concluidas']}/"
        f"{estrutura['escopo_v7_aplicaveis']}, {estrutura['escopo_v7_na']} N/A oficiais |"
    )
    if esperado not in conteudo.splitlines():
        return "'Cobertura fiscal universal V7' ausente ou diferente da matriz"
    return None


def _chave(nome: str) -> str:
    return {
        "Rotas": "rotas",
        "Tabelas ORM": "tabelas",
        "Migrations": "migrations",
        "Municípios no seed": "municipios",
    }[nome]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gera o painel medindo o estado real.")
    parser.add_argument("--check", action="store_true", help="compara sem gravar")
    parser.add_argument(
        "--no-tests",
        action="store_true",
        help="atualiza os dados estruturais sem reexecutar a suíte; testes vêm de docs/ESTADO.md",
    )
    args = parser.parse_args(argv)

    try:
        estrutura = medir_estrutura()
        testes = None if args.check or args.no_tests else medir_testes()
    except ErroDeMedicao as exc:
        print(f"erro de medição: {exc}", file=sys.stderr)
        return 2

    if args.check:
        atual = PAINEL.read_text(encoding="utf-8") if PAINEL.is_file() else ""
        divergencia = conferir(atual, estrutura)
        if divergencia is not None:
            print(
                f"painel divergiu do estado medido: {divergencia}\n"
                "Rode: python -m scripts.gerar_painel",
                file=sys.stderr,
            )
            return 1
        print("painel em dia (estrutura)")
        return 0

    conteudo = montar(estrutura, testes)
    PAINEL.parent.mkdir(parents=True, exist_ok=True)
    PAINEL.write_text(conteudo, encoding="utf-8")
    print(
        f"painel gravado | rotas {estrutura['rotas']} | tabelas {estrutura['tabelas']} "
        f"| migrations {estrutura['migrations']} | testes {testes}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
