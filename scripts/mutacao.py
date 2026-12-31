"""Teste de mutação sem dependência nova: muda o código de um módulo, roda os testes dele e conta quem morre.

Cada **mutante** é o módulo com uma única troca na árvore sintática (`ast`): operador de comparação (`==`↔`!=`,
`<`↔`<=`, `>`↔`>=`, `in`↔`not in`, `is`↔`is not`), `and`↔`or`, `not x`→`x`, `+`↔`-`, `*`↔`/`, `True`↔`False`,
inteiro `n`→`n + 1`, `return x`→`return None` e o corpo de um `if` trocado por `pass`. O mutante **morre** quando
algum teste do módulo falha (ou estoura o tempo); **sobrevive** quando todos passam, e aí o teste não protege
aquele ponto. Taxa = mortos / total.

O arquivo do módulo nunca é reescrito: o pytest roda em outro processo com este módulo como plugin
(`-p scripts.mutacao`), que instala um importador para o módulo-alvo e executa o código mutado no lugar do original.
Rodar a mutação em paralelo com outro trabalho no mesmo checkout é seguro.

Metas (V7 E15): **80%** em cada módulo crítico e **60%** nos demais. Mutante equivalente (a troca não muda o
comportamento) conta como sobrevivente; o relatório lista cada sobrevivente com linha e troca para a revisão decidir.

**Critério de crítico** (`CRITICOS`): o módulo decide, sozinho, uma destas coisas, e um erro nele sai num documento
fiscal, perde a prova dele ou abre segredo, sem que outro módulo o pegue depois:

1. quanto se paga: cálculo de tributo, alíquota, total e arredondamento;
2. qual documento é: chave de acesso, dígito verificador e número reservado;
3. se sai uma vez só: idempotência;
4. quem assinou: assinatura do XML e do webhook;
5. se vale: prova de autorização e situação fiscal;
6. quem pode: isolamento entre tenants e travas de produção;
7. o que está guardado: cofre do certificado, cifra e trilha de auditoria encadeada.

Camada que só traduz (rota, schema, PDF, modelo do banco) ou que repassa a decisão não é crítica: é **demais**. Como
os demais são centenas de módulos, a medição deles é por amostra (`--amostra N`): N mutantes sorteados com semente
fixa entre todos os pontos mutáveis de todos os módulos não críticos, cada um contra os testes que citam o módulo
(`testes_que_citam`). Teste que protege o módulo sem citá-lo não entra, então a taxa da amostra é um piso.

`modulo:funcao` restringe a medição a uma função: a reserva do número da DPS mora num módulo que, no resto, só conduz.

`--paralelo N` usa N bancos (`notasbr_mut_1`...) no mesmo PostgreSQL de teste e N índices do Redis: nunca dois pytest
no mesmo banco. Falha de conexão da máquina não mata mutante: a rodada dele é repetida.

Uso:

    python -m scripts.mutacao --modulo app.core.transmissao           # um módulo, com os testes do mapa
    python -m scripts.mutacao --grupo criticos --limite 60 --paralelo 3 --json docs/mutacao/criticos.json
    python -m scripts.mutacao --amostra 150 --paralelo 3 --json docs/mutacao/demais.json
    python -m scripts.mutacao --modulo app.x --testes tests/test_x.py  # testes escolhidos à mão

O JSON é gravado a cada módulo, e módulo já medido não é medido de novo só se tudo for igual: o código do módulo, os
testes, o grupo (crítico ou não), o `--limite` (e, sem limite, a medição tem de ter coberto todos os pontos) e este
próprio `scripts/mutacao.py`. Arquivo de `--amostra` não serve de `--json` para `--grupo`/`--modulo`, nem o contrário.
"""

from __future__ import annotations

import argparse
import ast
import functools
import hashlib
import importlib.abc
import importlib.machinery
import json
import os
import queue
import random
import re
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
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
    # 1. quanto se paga
    "app.nfe.totais": ("tests/test_nfe_totais.py", "tests/test_propriedade_dinheiro_qrcode.py"),
    "app.tributario.calculo": (
        "tests/test_tributario_calculo.py",
        "tests/test_tributario_simulacao.py",
    ),
    "app.tributario.codigos": ("tests/test_tributario_codigos.py",),
    "app.tributario.reforma": (
        "tests/test_tributario_reforma_aliquotas.py",
        "tests/test_motor_tributario_ibs_cbs.py",
    ),
    "app.tributario.regimes": (
        "tests/test_motor_tributario_regimes.py",
        "tests/test_motor_tributario_simples_mei.py",
        "tests/test_motor_tributario_fontes.py",
        "tests/test_motor_tributario_fecop.py",
        "tests/test_motor_tributario_ibs_cbs.py",
        "tests/test_motor_tributario_difal_cv153.py",
        "tests/test_motor_tributario_nao_aplicavel.py",
        "tests/test_simples_lc214.py",
    ),
    "app.tributario.simples": (
        "tests/test_tributario_simples.py",
        "tests/test_simples_lc214.py",
        "tests/test_tributario_simples_previa.py",
    ),
    "app.tributario.simples_previa": (
        "tests/test_tributario_simples_previa.py",
        "tests/test_simples_lc214.py",
    ),
    # 2. qual documento é
    "notasbr.chave": (
        "tests/test_chave.py",
        "tests/test_propriedade_chave_documentos.py",
        "tests/test_regras_chave.py",
    ),
    "notasbr.cadastros": ("tests/test_cadastros.py", "tests/test_propriedade_chave_documentos.py"),
    "app.nfe.numeracao": ("tests/test_numeracao_nfe.py", "tests/test_propriedade_concorrencia.py"),
    "app.nfse.servico:_reservar_numero_dps_no_banco": ("tests/test_concorrencia_numeracao.py",),
    # 3. se sai uma vez só
    "app.core.idempotencia": (
        "tests/test_concorrencia_numeracao.py",
        "tests/test_idempotencia_concorrencia.py",
        "tests/test_propriedade_ssrf_cursor_catalogo.py",
    ),
    # 4. quem assinou
    "app.nfe.assinatura": (
        "tests/test_assinatura_modulos.py",
        "tests/test_nfe_gerador.py",
        "tests/test_seguranca_xml_hostil.py",
    ),
    "app.nfse.signer": (
        "tests/test_assinatura_modulos.py",
        "tests/test_nfse_dps.py",
        "tests/test_signer_exigir.py",
        "tests/test_xml_seguro.py",
    ),
    "app.nfse.abrasf204.assinatura": ("tests/test_abrasf204_assinatura.py",),
    "app.webhooks.assinatura": ("tests/test_webhooks.py", "tests/test_webhook_rotacao.py"),
    "app.webhooks.standard": ("tests/test_webhooks_standard.py", "tests/test_webhook_rotacao.py"),
    # 5. se vale
    "app.contrato_v2.prova": (
        "tests/test_contrato_v2_pedido.py",
        "tests/test_reconciliacao_corrida.py",
    ),
    "app.nfe.recibo": ("tests/test_nfe_recibo.py",),
    "app.nfe.servico": (
        "tests/test_nfe_emissao_servico.py",
        "tests/test_nfe_protocolo_resposta.py",
        "tests/test_nfce_emissao_servico.py",
        "tests/test_reconciliacao_corrida.py",
    ),
    "app.nfe.reconciliacao": (
        "tests/test_nfe_consulta.py",
        "tests/test_nfe_protocolo_resposta.py",
        "tests/test_reconciliacao_corrida.py",
        "tests/test_nfe_recibo.py",
        "tests/test_nfce_consulta.py",
        "tests/test_respostas_repeticao.py",
    ),
    # 6. quem pode
    "app.api.deps": (
        "tests/test_correcoes_escopos.py",
        "tests/test_fase1_tenants.py",
        "tests/test_consumidores_suspensao.py",
        "tests/test_consumidores_vinculo.py",
        "tests/test_consumidores_isolamento.py",
        "tests/test_exportacao_delegacao.py",
        "tests/test_transporte_inventario.py",
    ),
    "app.core.transmissao": ("tests/test_transmissao_regras.py",),
    "app.core.ambiente": (
        "tests/test_ambiente_fonte_unica.py",
        "tests/test_ambiente_contraprova.py",
    ),
    # 7. o que está guardado
    "app.core.crypto": ("tests/test_fase1_crypto.py", "tests/test_cofre_envelope.py"),
    "app.core.vault": ("tests/test_fase1_crypto.py", "tests/test_servicos_ramos.py"),
    "app.certificates.cofre": (
        "tests/test_fase2_certificado.py",
        "tests/test_cofre_geradores_ramos.py",
        "tests/test_cofre_envelope.py",
        "tests/test_ramos_cofre.py",
        "tests/test_transporte_mtls.py",
        "tests/test_cofre_icp_brasil.py",
    ),
    "app.certificates.conferencia": ("tests/test_cofre_icp_brasil.py",),
    "app.certificates.icp_brasil": ("tests/test_cofre_icp_brasil.py",),
    "app.certificates.revogacao": ("tests/test_cofre_icp_brasil.py",),
    "app.certificates.titular": ("tests/test_cofre_icp_brasil.py",),
    "app.core.auditoria": (
        "tests/test_auditoria.py",
        "tests/test_auditoria_cadeia.py",
        "tests/test_trilha_nao_trava_a_rede.py",
    ),
    "app.core.auditoria_cadeia": ("tests/test_auditoria_cadeia.py",),
}

#: Módulos fora dos críticos com testes escolhidos à mão. Entram também no sorteio da amostra, com estes testes.
RESTO: dict[str, tuple[str, ...]] = {
    "app.nfe.qrcode": ("tests/test_nfce_qrcode.py", "tests/test_propriedade_dinheiro_qrcode.py"),
    "app.core.rejeicoes": (
        "tests/test_rejeicoes.py",
        "tests/test_propriedade_ssrf_cursor_catalogo.py",
    ),
    "app.core.xml_seguro": ("tests/test_xml_seguro.py", "tests/test_propriedade_xml_hostil.py"),
    # Importados por caminho relativo ou só por quem os usa: a busca por citação não os acha.
    "app.api.v1.aliquotas_ibscbs": ("tests/test_aliquotas_ibscbs.py",),
    "app.consumidores.escopos": (
        "tests/test_consumidores.py",
        "tests/test_consumidores_isolamento.py",
    ),
    "app.danfe.fatura_desenho": (
        "tests/test_danf3e_modelo.py",
        "tests/test_danfag_modelo.py",
        "tests/test_danfecom_modelo.py",
        "tests/test_danfgas_modelo.py",
    ),
    "notasbr.regras.chave_regras": ("tests/test_regras_chave.py",),
    "notasbr.regras.estrutura": ("tests/test_regras_chave.py", "tests/test_regras_totais.py"),
    "notasbr.regras.totais": ("tests/test_regras_totais.py",),
    "notasbr.regras.tributos": ("tests/test_regras_tributos.py",),
}

#: Fora do sorteio dos demais: declaração sem decisão (modelo do banco, `__init__`) e arquivo gerado.
SEM_DECISAO = re.compile(r"(^|/)__init__\.py$|^app/db/models/|^src/notasbr/rotas\.py$")
#: Testes por módulo da amostra: os que mais citam o módulo.
TESTES_POR_MODULO = 5
#: Sinal de que a máquina falhou, não o teste.
#: Prazo do baseline, sem mutação.
PRAZO_BASELINE_S = 1800.0
_FALHA_DA_MAQUINA = re.compile(
    r"WinError (121|10054|10055|10061)|ConnectionDoesNotExistError|TooManyConnections|CannotConnectNow|"
    r"could not connect to server|MemoryError"
)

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
    #: SHA-256 do arquivo medido: o relatório diz de que código fala.
    sha256: str = ""
    #: Pontos mutáveis do módulo. Maior que `total` quando `--limite` mediu uma amostra espalhada por ele.
    pontos: int = 0
    #: `--limite` com que foi medido (`None`: sem limite) e o SHA-256 deste script: outra configuração, outro resultado.
    limite: int | None = None
    versao: str = ""

    @property
    def taxa(self) -> float:
        return self.mortos / self.total if self.total else 1.0

    @property
    def meta(self) -> float:
        return META_CRITICOS if self.critico else META_RESTO


class Bancadas:
    """N bancadas de teste: cada uma com o seu banco e o seu índice do Redis, usada por um pytest de cada vez."""

    def __init__(self, quantas: int) -> None:
        if quantas < 1:
            raise ValueError("é preciso ao menos uma bancada")
        self.quantas = quantas
        self._livres: queue.SimpleQueue[dict[str, str]] = queue.SimpleQueue()
        base = {**os.environ, "PYTHONUTF8": "1", "HYPOTHESIS_PROFILE": "ci"}
        redis = base.get("REDIS_URL", "redis://127.0.0.1:56379/0").rsplit("/", 1)[0]
        for k in range(1, quantas + 1):
            proprio = {
                "TEST_DATABASE_NAME": f"notasbr_mut_{k}",
                "BANCO_MIGRACOES": f"notasbr_mut_{k}_migracoes",
                "REDIS_URL": f"{redis}/{k}",
            }
            self._livres.put({**base, **(proprio if quantas > 1 else {})})

    def rodar(self, testes: list[str], *, prazo_s: float, **variaveis: str) -> int:
        ambiente = self._livres.get()
        try:
            return _rodar_testes(testes, {**ambiente, **variaveis}, prazo_s)
        finally:
            self._livres.put(ambiente)


#: `_rodar_testes` devolve isto quando o pytest estoura o prazo: um mutante assim foi notado, mas um baseline assim
#: só é lento, e não "já falha".
PRAZO_ESGOTADO = -1000


def _uma_rodada(comando: list[str], ambiente: dict[str, str], prazo_s: float) -> tuple[int, bool]:
    """(código de saída, a saída é de falha da máquina)."""
    try:
        feito = subprocess.run(
            comando,
            cwd=RAIZ,
            env=ambiente,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=prazo_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return PRAZO_ESGOTADO, False  # laço infinito ou espera sem fim: o mutante foi notado
    maquina = feito.returncode != 0 and bool(
        _FALHA_DA_MAQUINA.search(feito.stdout.decode("utf-8", errors="replace"))
    )
    return feito.returncode, maquina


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
    codigo = 0
    for _tentativa in range(3):
        codigo, maquina = _uma_rodada(comando, ambiente, prazo_s)
        if not maquina:
            return codigo
    if VAR_MODULO in ambiente:
        # O mutante pode ser quem provoca a "falha da máquina" (quebrou a conexão ou a alocação): o controle, o mesmo
        # pytest sem a mutação, diz se a máquina está bem. Se está, o mutante morreu.
        sem_mutacao = {k: v for k, v in ambiente.items() if k not in (VAR_MODULO, VAR_INDICE)}
        if _uma_rodada(comando, sem_mutacao, prazo_s) == (0, False):
            return codigo
    raise SystemExit(
        "a máquina falhou três vezes seguidas (conexão ou memória): meça de novo depois"
    )


def _baseline_passa(alvo: str, bancadas: Bancadas, testes: list[str]) -> None:
    """Os testes sem mutação passam, ou a medição para: prazo estourado e falha dizem coisas diferentes."""
    codigo = bancadas.rodar(testes, prazo_s=PRAZO_BASELINE_S)
    if codigo == PRAZO_ESGOTADO:
        raise SystemExit(
            f"os testes de {alvo} passaram de {PRAZO_BASELINE_S:.0f} s sem mutação: "
            "são lentos demais para medir, não necessariamente falham"
        )
    if codigo != 0:
        raise SystemExit(f"os testes de {alvo} já falham sem mutação: corrija antes de medir")


def _da_funcao(fonte: str, lista: list[Ponto], funcao: str) -> list[Ponto]:
    for no in ast.walk(ast.parse(fonte)):
        if isinstance(no, ast.FunctionDef | ast.AsyncFunctionDef) and no.name == funcao:
            return [p for p in lista if no.lineno <= p.linha <= (no.end_lineno or no.lineno)]
    raise SystemExit(f"função não encontrada: {funcao}")


def _versao_do_mutador() -> str:
    """O próprio `mutacao.py`: mudar a lógica das trocas invalida o que foi medido antes."""
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _sha(modulo: str) -> str:
    return hashlib.sha256(
        _arquivo_sem_importar(modulo).read_text(encoding="utf-8").encode()
    ).hexdigest()


def medir(
    alvo: str,
    testes: list[str],
    *,
    critico: bool,
    limite: int | None = None,
    bancadas: Bancadas | None = None,
) -> Resultado:
    """Mede um módulo (`pacote.modulo`) ou uma função dele (`pacote.modulo:funcao`)."""
    modulo, _, funcao = alvo.partition(":")
    fonte = _arquivo_sem_importar(modulo).read_text(encoding="utf-8")
    lista = pontos(fonte)
    if funcao:
        lista = _da_funcao(fonte, lista, funcao)
    existentes = len(lista)
    if limite is not None and len(lista) > limite:
        # Amostra determinística e espalhada pelo arquivo, não os primeiros N.
        passo = len(lista) / limite
        lista = [lista[int(i * passo)] for i in range(limite)]
    bancadas = bancadas or Bancadas(1)
    inicio = time.monotonic()
    _baseline_passa(alvo, bancadas, testes)
    prazo = max(60.0, (time.monotonic() - inicio) * 5)

    def sobrevive(ponto: Ponto) -> bool:
        variaveis = {VAR_MODULO: modulo, VAR_INDICE: str(ponto.indice)}
        return bancadas.rodar(testes, prazo_s=prazo, **variaveis) == 0

    with ThreadPoolExecutor(bancadas.quantas) as executor:
        vivos = list(executor.map(sobrevive, lista))
    sobreviventes = [asdict(p) for p, vivo in zip(lista, vivos, strict=True) if vivo]
    return Resultado(
        modulo=alvo,
        critico=critico,
        total=len(lista),
        mortos=len(lista) - len(sobreviventes),
        sobreviventes=sobreviventes,
        testes=testes,
        segundos=round(time.monotonic() - inicio, 1),
        sha256=_sha(modulo),
        pontos=existentes,
        limite=limite,
        versao=_versao_do_mutador(),
    )


# ------------------------------------------------------------------------------------------------------------
# Amostra dos demais módulos.
# ------------------------------------------------------------------------------------------------------------
def modulos_demais() -> dict[str, Path]:
    """Todo módulo de `app` e `notasbr` com decisão e fora de `CRITICOS` (o crítico só por uma função também entra)."""
    criticos = {m for m in CRITICOS if ":" not in m}
    achados: dict[str, Path] = {}
    for base, pacote in ((RAIZ, "app"), (RAIZ / "src", "notasbr")):
        for arquivo in sorted(base.joinpath(pacote).rglob("*.py")):
            modulo = ".".join(arquivo.relative_to(base).with_suffix("").parts)
            if (
                not SEM_DECISAO.search(arquivo.relative_to(RAIZ).as_posix())
                and modulo not in criticos
            ):
                achados[modulo] = arquivo
    return achados


@functools.cache
def _textos_dos_testes() -> dict[str, str]:
    return {
        f"tests/{f.name}": f.read_text(encoding="utf-8")
        for f in sorted(RAIZ.joinpath("tests").glob("test_*.py"))
        # A carga sobe processos próprios e a execução do SDK precisa do Node: nenhuma das duas serve de prova aqui.
        if f.name not in ("test_carga_multi_instancia.py", "test_sdk_typescript_execucao.py")
    }


def _caminho_literal(no: ast.expr, constantes: dict[str, str]) -> str | None:
    """O caminho de um decorador: texto fixo, ou f-string com constante do módulo (`f"{ROTA}/{{serie}}"`)."""
    if isinstance(no, ast.Constant) and isinstance(no.value, str):
        return no.value
    if not isinstance(no, ast.JoinedStr):
        return None
    partes: list[str] = []
    for parte in no.values:
        if isinstance(parte, ast.Constant):
            partes.append(str(parte.value))
        elif isinstance(parte, ast.FormattedValue) and isinstance(parte.value, ast.Name):
            partes.append(constantes.get(parte.value.id, "{}"))
        else:
            partes.append("{}")
    return "".join(partes)


def _rotas_do_modulo(arvore: ast.Module) -> list[str]:
    """Trechos fixos dos caminhos que o módulo serve (`/nfe/emitir`): prefixo do roteador e decoradores de rota."""
    constantes = {
        alvo.id: no.value.value
        for no in arvore.body
        if isinstance(no, ast.Assign)
        and isinstance(no.value, ast.Constant)
        and isinstance(no.value.value, str)
        for alvo in no.targets
        if isinstance(alvo, ast.Name)
    }
    rotas: list[str] = []
    for no in ast.walk(arvore):
        if isinstance(no, ast.Call):
            rotas += [
                k.value.value
                for k in no.keywords
                if k.arg == "prefix"
                and isinstance(k.value, ast.Constant)
                and isinstance(k.value.value, str)
            ]
        for d in getattr(no, "decorator_list", []):
            if isinstance(d, ast.Call) and d.args:
                caminho = _caminho_literal(d.args[0], constantes)
                if caminho and caminho.startswith("/"):
                    rotas += [p for p in re.split(r"\{[^}]*\}", caminho) if len(p) > 3]
    return rotas


def _importados(texto: str) -> dict[str, int]:
    """Módulos que o código importa, inclusive `from pacote import modulo`, com quantas vezes o nome aparece."""
    achados: set[str] = set()
    for no in ast.walk(ast.parse(texto)):
        if isinstance(no, ast.Import):
            achados |= {a.name for a in no.names}
        elif isinstance(no, ast.ImportFrom) and no.module and not no.level:
            achados |= {no.module, *(f"{no.module}.{a.name}" for a in no.names)}
    palavras = Counter(re.findall(r"\w+", texto))
    return {m: palavras[m.rpartition(".")[2]] for m in achados}


@functools.cache
def _importados_pelos_testes() -> dict[str, dict[str, int]]:
    return {teste: _importados(texto) for teste, texto in _textos_dos_testes().items()}


@functools.cache
def _importados_pelos_modulos() -> dict[str, dict[str, int]]:
    return {m: _importados(f.read_text(encoding="utf-8")) for m, f in modulos_demais().items()}


def _citacoes(modulo: str, arquivo: Path) -> dict[str, int]:
    rotas = _rotas_do_modulo(ast.parse(arquivo.read_text(encoding="utf-8")))
    pontuacao: dict[str, int] = {}
    for teste, texto in _textos_dos_testes().items():
        valor = sum(texto.count(r) for r in rotas)
        importados = _importados_pelos_testes()[teste]
        if modulo in importados:
            valor += 10 + importados[modulo]
        if valor:
            pontuacao[teste] = valor
    return pontuacao


def testes_que_citam(modulo: str, arquivo: Path) -> list[str]:
    """Os testes que importam o módulo ou chamam as rotas dele; os que mais citam antes.

    Módulo que nenhum teste cita é exercitado por quem o usa: valem então os testes que citam os módulos que o importam.
    """
    pontuacao = _citacoes(modulo, arquivo)
    if not pontuacao:
        demais = modulos_demais()
        for outro, importados in _importados_pelos_modulos().items():
            if outro != modulo and modulo in importados:
                for teste, valor in _citacoes(outro, demais[outro]).items():
                    pontuacao[teste] = pontuacao.get(teste, 0) + valor
    return sorted(pontuacao, key=lambda f: (-pontuacao[f], f))[:TESTES_POR_MODULO]


def sortear(quantos: int, *, semente: int = 20261217) -> list[tuple[str, Ponto]]:
    """Mutantes sorteados entre **todos** os pontos dos demais módulos: módulo maior pesa mais, como no código."""
    todos = [
        (modulo, ponto)
        for modulo, arquivo in modulos_demais().items()
        for ponto in pontos(arquivo.read_text(encoding="utf-8"))
    ]
    sorteio = random.Random(semente)  # nosec B311 - sorteio reproduzível, não segredo
    return sorted(
        sorteio.sample(todos, min(quantos, len(todos))), key=lambda x: (x[0], x[1].indice)
    )


def medir_amostra(quantos: int, bancadas: Bancadas) -> dict[str, Any]:
    inicio = time.monotonic()
    arquivos = modulos_demais()
    sorteados = sortear(quantos)
    testes = {
        m: list(RESTO.get(m) or testes_que_citam(m, arquivos[m])) for m in {m for m, _ in sorteados}
    }

    def original(modulo: str) -> float:
        comeco = time.monotonic()
        if testes[modulo]:
            _baseline_passa(modulo, bancadas, testes[modulo])
        return time.monotonic() - comeco

    def sobrevive(item: tuple[str, Ponto]) -> bool:
        modulo, ponto = item
        if not testes[modulo]:
            return True  # nenhum teste cita o módulo: conta contra a taxa
        variaveis = {VAR_MODULO: modulo, VAR_INDICE: str(ponto.indice)}
        prazo = max(120.0, duracao[modulo] * 5)
        return bancadas.rodar(testes[modulo], prazo_s=prazo, **variaveis) == 0

    with ThreadPoolExecutor(bancadas.quantas) as executor:
        duracao = dict(zip(testes, executor.map(original, testes), strict=True))
        vivos = list(executor.map(sobrevive, sorteados))
    sobreviventes = [
        {"modulo": m, **asdict(p), "testes": testes[m]}
        for (m, p), vivo in zip(sorteados, vivos, strict=True)
        if vivo
    ]
    mortos = len(sorteados) - len(sobreviventes)
    return {
        "modulos_no_sorteio": len(arquivos),
        "mutantes_no_sorteio": sum(
            len(pontos(a.read_text(encoding="utf-8"))) for a in arquivos.values()
        ),
        "modulos_sorteados": len(testes),
        "total": len(sorteados),
        "mortos": mortos,
        "taxa": mortos / len(sorteados),
        "intervalo_95": intervalo_95(mortos, len(sorteados)),
        "meta": META_RESTO,
        "sobreviventes": sobreviventes,
        "segundos": round(time.monotonic() - inicio, 1),
    }


def intervalo_95(mortos: int, total: int) -> tuple[float, float]:
    """Intervalo de Wilson: quanto a taxa do código inteiro pode diferir da taxa da amostra."""
    z = 1.96
    p = mortos / total
    centro = (p + z * z / (2 * total)) / (1 + z * z / total)
    meia = z * ((p * (1 - p) + z * z / (4 * total)) / total) ** 0.5 / (1 + z * z / total)
    return round(centro - meia, 3), round(centro + meia, 3)


def _gravar(destino: Path, dados: Any) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(
        json.dumps(dados, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )


def _ler_json(destino: Path | None) -> Any:
    if destino is None or not destino.is_file():
        return None
    return json.loads(destino.read_text(encoding="utf-8"))


def _ja_medidos(destino: Path | None) -> dict[str, dict[str, Any]]:
    dados = _ler_json(destino)
    if dados is None:
        return {}
    if not isinstance(dados, list):
        raise SystemExit(
            f"{destino} guarda uma amostra (`--amostra`), não resultados por módulo: use outro arquivo em --json"
        )
    return {r["modulo"]: r for r in dados}


def _reaproveita(
    anterior: dict[str, Any], nome: str, testes: list[str], critico: bool, limite: int | None
) -> bool:
    """O resultado guardado vale para esta rodada: mesmo código, testes, grupo, limite e mutador, e sem amostra."""
    return (
        anterior.get("sha256") == _sha(nome.partition(":")[0])
        and anterior.get("testes") == testes
        and anterior.get("critico") == critico
        and anterior.get("limite") == limite
        and anterior.get("versao") == _versao_do_mutador()
        and (limite is not None or anterior.get("total") == anterior.get("pontos"))
    )


def _inteiro_positivo(texto: str) -> int:
    valor = int(texto)
    if valor < 1:
        raise argparse.ArgumentTypeError("precisa ser um inteiro maior que zero")
    return valor


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    alvo = parser.add_mutually_exclusive_group(required=True)
    alvo.add_argument("--modulo", help="módulo pontilhado, ex.: app.core.transmissao")
    alvo.add_argument("--grupo", choices=["criticos", "resto", "todos"])
    alvo.add_argument(
        "--amostra", type=_inteiro_positivo, help="N mutantes sorteados entre os demais módulos"
    )
    parser.add_argument(
        "--testes", nargs="+", help="testes do módulo (padrão: o mapa deste script)"
    )
    parser.add_argument(
        "--limite", type=_inteiro_positivo, help="máximo de mutantes por módulo (amostra espalhada)"
    )
    parser.add_argument(
        "--paralelo", type=_inteiro_positivo, default=1, help="bancadas (bancos) simultâneas"
    )
    parser.add_argument("--json", type=Path, help="grava o resultado completo e retoma dele")
    args = parser.parse_args(argv)
    bancadas = Bancadas(args.paralelo)

    if args.amostra:
        amostra = medir_amostra(args.amostra, bancadas)
        if args.json:
            if isinstance(_ler_json(args.json), list):
                raise SystemExit(
                    f"{args.json} guarda resultados por módulo: a amostra não o sobrescreve, use outro arquivo"
                )
            _gravar(args.json, amostra)
        print(json.dumps(amostra, indent=1, ensure_ascii=False))
        return 1 if amostra["taxa"] < META_RESTO else 0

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

    guardados = _ja_medidos(args.json)
    reprovados = 0
    for nome, testes_do_alvo, critico in alvos:
        anterior = guardados.get(nome)
        if (
            anterior
            and not args.modulo
            and _reaproveita(anterior, nome, testes_do_alvo, critico, args.limite)
        ):
            r = Resultado(**{k: anterior[k] for k in Resultado.__dataclass_fields__})
        else:
            r = medir(nome, testes_do_alvo, critico=critico, limite=args.limite, bancadas=bancadas)
        guardados[nome] = {**asdict(r), "taxa": round(r.taxa, 4), "meta": r.meta}
        if args.json:
            _gravar(args.json, list(guardados.values()))
        reprovados += r.taxa < r.meta
        print(
            f"{r.modulo}: {r.mortos}/{r.total} mortos = {r.taxa:.0%} "
            f"(meta {r.meta:.0%}, {'crítico' if r.critico else 'resto'}) "
            f"{'ok' if r.taxa >= r.meta else 'ABAIXO DA META'} em {r.segundos} s",
            flush=True,
        )
        for s in r.sobreviventes:
            print(f"    sobreviveu: linha {s['linha']}: {s['troca']}", flush=True)
    return 1 if reprovados else 0


if __name__ == "__main__":
    sys.exit(main())
