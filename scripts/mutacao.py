"""Teste de mutação sem dependência nova: muda o código de um módulo, roda os testes dele e conta quem morre.

Cada **mutante** é o módulo com uma única troca na árvore sintática (`ast`): operador de comparação (`==`↔`!=`,
`<`↔`<=`, `>`↔`>=`, `in`↔`not in`, `is`↔`is not`), `and`↔`or`, `not x`→`x`, `+`↔`-`, `*`↔`/`, `True`↔`False`,
inteiro `n`→`n + 1`, `return x`→`return None` e o corpo de um `if` trocado por `pass`. O mutante **morre** quando
algum teste do módulo falha (ou estoura o tempo); **sobrevive** quando todos passam, e aí o teste não protege
aquele ponto. Taxa = mortos / total.

O arquivo do módulo nunca é reescrito: o pytest roda em outro processo com este módulo como plugin
(`-p scripts.mutacao`), que instala um importador para o módulo-alvo e executa o código mutado no lugar do original.
Rodar a mutação em paralelo com outro trabalho no mesmo checkout é seguro.

Metas (V7 E15): **80%** nos módulos críticos (dinheiro, numeração, idempotência, assinatura, situação fiscal,
isolamento e travas de produção) e **60%** no resto. Mutante equivalente (a troca não muda o comportamento) conta
como sobrevivente; o relatório lista cada sobrevivente com linha e troca para a revisão decidir.

Uso:

    python -m scripts.mutacao --modulo app.core.transmissao           # um módulo, com os testes do mapa
    python -m scripts.mutacao --grupo criticos --json .cache/mutacao/criticos.json
    python -m scripts.mutacao --modulo app.x --testes tests/test_x.py  # testes escolhidos à mão

A rodada completa (`--grupo todos`) leva horas; rode com a máquina livre.
"""

from __future__ import annotations

import argparse
import ast
import importlib.abc
import importlib.machinery
import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

RAIZ = Path(__file__).resolve().parents[1]
VAR_MODULO = "NOTASBR_MUTACAO_MODULO"
VAR_INDICE = "NOTASBR_MUTACAO_INDICE"

META_CRITICOS = 0.80
META_RESTO = 0.60

#: Módulo crítico -> testes que o protegem. A taxa de um módulo só vale com os testes certos: teste de outro
#: módulo que não o importa não mata mutante nenhum e derruba a taxa sem dizer nada sobre a proteção.
CRITICOS: dict[str, tuple[str, ...]] = {
    # dinheiro
    "app.nfe.totais": ("tests/test_nfe_totais.py", "tests/test_propriedade_dinheiro_qrcode.py"),
    # numeração
    "app.nfe.numeracao": ("tests/test_numeracao_nfe.py", "tests/test_propriedade_concorrencia.py"),
    # idempotência
    "app.core.idempotencia": (
        "tests/test_concorrencia_numeracao.py",
        "tests/test_idempotencia_concorrencia.py",
        "tests/test_propriedade_ssrf_cursor_catalogo.py",
    ),
    # assinatura
    "app.webhooks.assinatura": ("tests/test_webhooks.py", "tests/test_webhook_rotacao.py"),
    "app.webhooks.standard": ("tests/test_webhooks_standard.py",),
    # situação fiscal
    "app.contrato_v2.prova": (
        "tests/test_contrato_v2_pedido.py",
        "tests/test_reconciliacao_corrida.py",
    ),
    "app.nfe.reconciliacao": (
        "tests/test_nfe_consulta.py",
        "tests/test_nfe_protocolo_resposta.py",
        "tests/test_reconciliacao_corrida.py",
    ),
    # isolamento
    "app.api.deps": ("tests/test_seguranca_bola.py", "tests/test_consumidores_isolamento.py"),
    # travas de produção
    "app.core.transmissao": ("tests/test_transmissao_regras.py",),
    "app.core.ambiente": (
        "tests/test_ambiente_fonte_unica.py",
        "tests/test_ambiente_contraprova.py",
    ),
}

#: Módulos fora dos críticos com testes mapeados. A rodada `todos` mede estes com a meta de 60%.
RESTO: dict[str, tuple[str, ...]] = {
    "app.nfe.qrcode": ("tests/test_nfce_qrcode.py", "tests/test_propriedade_dinheiro_qrcode.py"),
    "app.core.rejeicoes": (
        "tests/test_rejeicoes.py",
        "tests/test_propriedade_ssrf_cursor_catalogo.py",
    ),
    "app.core.xml_seguro": ("tests/test_xml_seguro.py", "tests/test_propriedade_xml_hostil.py"),
    "notasbr.cadastros": ("tests/test_cadastros.py", "tests/test_propriedade_chave_documentos.py"),
    "notasbr.chave": ("tests/test_chave.py", "tests/test_propriedade_chave_documentos.py"),
}

_TROCA_COMPARACAO: dict[type[ast.cmpop], type[ast.cmpop]] = {
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
    ast.Is: ast.IsNot,
    ast.IsNot: ast.Is,
}
_TROCA_ARITMETICA: dict[type[ast.operator], type[ast.operator]] = {
    ast.Add: ast.Sub,
    ast.Sub: ast.Add,
    ast.Mult: ast.Div,
    ast.Div: ast.Mult,
}


@dataclass(frozen=True, slots=True)
class Ponto:
    indice: int
    linha: int
    troca: str


def _ignorados(arvore: ast.Module) -> set[int]:
    """Nós que não mudam comportamento ao mutar: docstrings, anotações de tipo e `__all__`."""
    ids: set[int] = set()

    def marcar(no: ast.AST | None) -> None:
        if no is not None:
            ids.update(id(filho) for filho in ast.walk(no))

    for no in ast.walk(arvore):
        corpo = getattr(no, "body", None)
        if (
            isinstance(no, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            and isinstance(corpo, list)
            and corpo
            and isinstance(corpo[0], ast.Expr)
            and isinstance(corpo[0].value, ast.Constant)
            and isinstance(corpo[0].value.value, str)
        ):
            marcar(corpo[0])
        if isinstance(no, ast.AnnAssign):
            marcar(no.annotation)
        if isinstance(no, ast.arg):
            marcar(no.annotation)
        if isinstance(no, ast.FunctionDef | ast.AsyncFunctionDef):
            marcar(no.returns)
        if isinstance(no, ast.If) and _so_em_tempo_de_tipo_ou_execucao_direta(no.test):
            # `if TYPE_CHECKING:` e `if __name__ == "__main__":` não rodam nos testes: mutar é sempre equivalente.
            marcar(no)
        if isinstance(no, ast.Assign) and any(
            isinstance(alvo, ast.Name) and alvo.id == "__all__" for alvo in no.targets
        ):
            marcar(no)
    return ids


def _so_em_tempo_de_tipo_ou_execucao_direta(teste: ast.expr) -> bool:
    if isinstance(teste, ast.Name | ast.Attribute):
        return (teste.id if isinstance(teste, ast.Name) else teste.attr) == "TYPE_CHECKING"
    return (
        isinstance(teste, ast.Compare)
        and isinstance(teste.left, ast.Name)
        and teste.left.id == "__name__"
    )


def _candidatos(arvore: ast.Module) -> Iterator[tuple[ast.AST, str, int]]:
    """Cada ponto mutável, em ordem determinística: (nó, descrição da troca, posição dentro do nó)."""
    ignorados = _ignorados(arvore)
    for no in ast.walk(arvore):
        if id(no) in ignorados:
            continue
        if isinstance(no, ast.Compare):
            for posicao, operador in enumerate(no.ops):
                novo = _TROCA_COMPARACAO.get(type(operador))
                if novo is not None:
                    yield no, f"{type(operador).__name__} -> {novo.__name__}", posicao
        elif isinstance(no, ast.BoolOp):
            yield (
                no,
                f"{type(no.op).__name__} -> {'Or' if isinstance(no.op, ast.And) else 'And'}",
                0,
            )
        elif isinstance(no, ast.UnaryOp) and isinstance(no.op, ast.Not):
            yield no, "not x -> x", 0
        elif isinstance(no, ast.BinOp) and type(no.op) in _TROCA_ARITMETICA:
            yield no, f"{type(no.op).__name__} -> {_TROCA_ARITMETICA[type(no.op)].__name__}", 0
        elif isinstance(no, ast.Constant) and isinstance(no.value, bool):
            yield no, f"{no.value} -> {not no.value}", 0
        elif isinstance(no, ast.Constant) and type(no.value) is int:
            yield no, f"{no.value} -> {no.value + 1}", 0
        elif isinstance(no, ast.Return) and no.value is not None:
            if not (isinstance(no.value, ast.Constant) and no.value.value is None):
                yield no, "return x -> return None", 0
        elif isinstance(no, ast.If):
            yield no, "corpo do if -> pass", 0


def pontos(fonte: str) -> list[Ponto]:
    arvore = ast.parse(fonte)
    return [
        Ponto(indice=i, linha=getattr(no, "lineno", 0), troca=troca)
        for i, (no, troca, _posicao) in enumerate(_candidatos(arvore))
    ]


def mutar(fonte: str, indice: int) -> ast.Module:
    """A árvore do módulo com só o ponto `indice` trocado."""
    arvore = ast.parse(fonte)
    for i, (no, _troca, posicao) in enumerate(_candidatos(arvore)):
        if i != indice:
            continue
        if isinstance(no, ast.Compare):
            no.ops[posicao] = _TROCA_COMPARACAO[type(no.ops[posicao])]()
        elif isinstance(no, ast.BoolOp):
            no.op = ast.Or() if isinstance(no.op, ast.And) else ast.And()
        elif isinstance(no, ast.UnaryOp):
            # `not x` -> `x`: troca o nó inteiro pelo operando, mantendo a posição no pai.
            _substituir(arvore, no, no.operand)
        elif isinstance(no, ast.BinOp):
            no.op = _TROCA_ARITMETICA[type(no.op)]()
        elif isinstance(no, ast.Constant) and isinstance(no.value, bool):
            no.value = not no.value
        elif isinstance(no, ast.Constant):
            no.value = no.value + 1
        elif isinstance(no, ast.Return):
            no.value = ast.Constant(value=None)
        elif isinstance(no, ast.If):
            no.body = [ast.Pass()]
        return ast.fix_missing_locations(arvore)
    raise IndexError(f"mutante {indice} não existe")


def _substituir(arvore: ast.AST, antigo: ast.AST, novo: ast.AST) -> None:
    for pai in ast.walk(arvore):
        for campo, valor in ast.iter_fields(pai):
            if valor is antigo:
                setattr(pai, campo, novo)
                return
            if isinstance(valor, list):
                for posicao, item in enumerate(valor):
                    if item is antigo:
                        valor[posicao] = novo
                        return


# ------------------------------------------------------------------------------------------------------------
# Plugin do pytest: carregado no processo filho com `-p scripts.mutacao`, antes do conftest importar o app.
# ------------------------------------------------------------------------------------------------------------
class _Carregador(importlib.abc.Loader):
    def __init__(self, origem: str, codigo: Any) -> None:
        self._origem = origem
        self._codigo = codigo

    def create_module(self, spec: importlib.machinery.ModuleSpec) -> ModuleType | None:
        return None

    def exec_module(self, modulo: ModuleType) -> None:
        exec(self._codigo, modulo.__dict__)  # nosec B102 - código do próprio repositório, mutado


class _Importador(importlib.abc.MetaPathFinder):
    def __init__(self, alvo: str, codigo: Any) -> None:
        self._alvo = alvo
        self._codigo = codigo

    def find_spec(
        self, nome: str, caminho: Any, alvo: ModuleType | None = None
    ) -> importlib.machinery.ModuleSpec | None:
        if nome != self._alvo:
            return None
        spec = importlib.machinery.PathFinder.find_spec(nome, caminho)
        if spec is None or spec.origin is None:
            return None
        spec.loader = _Carregador(spec.origin, self._codigo)
        return spec


def _instalar_mutante() -> None:
    alvo = os.environ.get(VAR_MODULO)
    if not alvo:
        return
    origem = _arquivo_sem_importar(alvo)
    arvore = mutar(origem.read_text(encoding="utf-8"), int(os.environ[VAR_INDICE]))
    sys.meta_path.insert(0, _Importador(alvo, compile(arvore, str(origem), "exec")))


def _arquivo_sem_importar(modulo: str) -> Path:
    """Caminho do módulo sem importar o pacote dele (importar o pacote já carregaria o original)."""
    partes = modulo.split(".")
    for base in (RAIZ, RAIZ / "src"):
        candidato = base.joinpath(*partes).with_suffix(".py")
        if candidato.is_file():
            return candidato
    raise SystemExit(f"módulo não encontrado: {modulo}")


_instalar_mutante()


# ------------------------------------------------------------------------------------------------------------
# Orquestração.
# ------------------------------------------------------------------------------------------------------------
@dataclass
class Resultado:
    modulo: str
    critico: bool
    total: int
    mortos: int
    sobreviventes: list[dict[str, Any]]
    testes: list[str]
    segundos: float

    @property
    def taxa(self) -> float:
        return self.mortos / self.total if self.total else 1.0

    @property
    def meta(self) -> float:
        return META_CRITICOS if self.critico else META_RESTO


def _rodar_testes(testes: list[str], ambiente: dict[str, str], prazo_s: float) -> int:
    comando = [
        sys.executable,
        "-m",
        "pytest",
        *testes,
        "-x",
        "-q",
        "--no-cov",
        "-p",
        "no:cacheprovider",
        "-p",
        "scripts.mutacao",
    ]
    try:
        return subprocess.run(
            comando,
            cwd=RAIZ,
            env=ambiente,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=prazo_s,
            check=False,
        ).returncode
    except subprocess.TimeoutExpired:
        return -1  # laço infinito ou espera sem fim: o mutante foi notado


def medir(modulo: str, testes: list[str], *, critico: bool, limite: int | None = None) -> Resultado:
    fonte = _arquivo_sem_importar(modulo).read_text(encoding="utf-8")
    lista = pontos(fonte)
    if limite is not None and len(lista) > limite:
        # Amostra determinística e espalhada pelo arquivo, não os primeiros N.
        passo = len(lista) / limite
        lista = [lista[int(i * passo)] for i in range(limite)]
    base = {**os.environ, "PYTHONUTF8": "1", "HYPOTHESIS_PROFILE": "ci"}
    inicio = time.monotonic()
    original = _rodar_testes(testes, base, prazo_s=1800)
    if original != 0:
        raise SystemExit(f"os testes de {modulo} já falham sem mutação: corrija antes de medir")
    duracao_original = time.monotonic() - inicio
    sobreviventes: list[dict[str, Any]] = []
    for ponto in lista:
        ambiente = {**base, VAR_MODULO: modulo, VAR_INDICE: str(ponto.indice)}
        if _rodar_testes(testes, ambiente, prazo_s=max(60.0, duracao_original * 5)) == 0:
            sobreviventes.append(asdict(ponto))
    return Resultado(
        modulo=modulo,
        critico=critico,
        total=len(lista),
        mortos=len(lista) - len(sobreviventes),
        sobreviventes=sobreviventes,
        testes=testes,
        segundos=round(time.monotonic() - inicio, 1),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    alvo = parser.add_mutually_exclusive_group(required=True)
    alvo.add_argument("--modulo", help="módulo pontilhado, ex.: app.core.transmissao")
    alvo.add_argument("--grupo", choices=["criticos", "resto", "todos"])
    parser.add_argument(
        "--testes", nargs="+", help="testes do módulo (padrão: o mapa deste script)"
    )
    parser.add_argument(
        "--limite", type=int, help="máximo de mutantes por módulo (amostra espalhada)"
    )
    parser.add_argument("--json", type=Path, help="grava o resultado completo")
    args = parser.parse_args(argv)

    mapa = {
        **{m: (t, True) for m, t in CRITICOS.items()},
        **{m: (t, False) for m, t in RESTO.items()},
    }
    if args.modulo:
        testes, critico = mapa.get(args.modulo, ((), False))
        alvos = [(args.modulo, list(args.testes or testes), critico)]
        if not alvos[0][1]:
            raise SystemExit(f"{args.modulo} não está no mapa: passe --testes")
    else:
        escolhidos = {
            "criticos": CRITICOS,
            "resto": RESTO,
            "todos": {**CRITICOS, **RESTO},
        }[args.grupo]
        alvos = [(m, list(t), m in CRITICOS) for m, t in escolhidos.items()]

    resultados = [medir(m, t, critico=c, limite=args.limite) for m, t, c in alvos]
    reprovados = 0
    for r in resultados:
        situacao = "ok" if r.taxa >= r.meta else "ABAIXO DA META"
        reprovados += r.taxa < r.meta
        print(
            f"{r.modulo}: {r.mortos}/{r.total} mortos = {r.taxa:.0%} "
            f"(meta {r.meta:.0%}, {'crítico' if r.critico else 'resto'}) {situacao} em {r.segundos} s"
        )
        for s in r.sobreviventes:
            print(f"    sobreviveu: linha {s['linha']}: {s['troca']}")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(
                [{**asdict(r), "taxa": r.taxa, "meta": r.meta} for r in resultados],
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    return 1 if reprovados else 0


if __name__ == "__main__":
    sys.exit(main())
