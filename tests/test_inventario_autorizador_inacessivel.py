"""Inventário: todo `AUTORIZADOR_INACESSIVEL` diz se o pedido pode ter sido processado.

O 504 é a mesma resposta para "nada saiu" (circuito aberto, leitura que não respondeu) e para "pode estar no autorizador"
(envio sem resposta, SOAP Fault, retorno que não prova). Só `pode_ter_sido_processada` separa os dois, e o cliente decide
por ele se repete, consulta ou emite outra nota. Sem o campo, a resposta é ambígua: a revisão fault1a achou quatro rotas
de transmissão assim.
"""

from __future__ import annotations

import ast
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1] / "app"


def _chamadas() -> list[tuple[str, int, ast.Call, str]]:
    achadas = []
    for arquivo in sorted(RAIZ.rglob("*.py")):
        fonte = arquivo.read_text(encoding="utf-8")
        for no in ast.walk(ast.parse(fonte)):
            if isinstance(no, ast.Call) and any(
                isinstance(arg, ast.Attribute) and arg.attr == "AUTORIZADOR_INACESSIVEL"
                for arg in no.args
            ):
                trecho = ast.get_source_segment(fonte, no) or ""
                achadas.append((arquivo.relative_to(RAIZ).as_posix(), no.lineno, no, trecho))
    return achadas


def test_todo_autorizador_inacessivel_diz_se_pode_ter_sido_processado() -> None:
    chamadas = _chamadas()
    assert len(chamadas) > 100, "o inventário não achou as chamadas: a busca quebrou"
    sem_campo = []
    for arquivo, linha, no, _trecho in chamadas:
        if any(k.arg == "pode_ter_sido_processada" for k in no.keywords):
            # O campo explícito, constante ou expressão. `**extras` não conta: o mapeamento pode não trazer o campo
            # (revisão fault3, Codex), e hoje nenhuma chamada depende dele.
            continue
        sem_campo.append(f"app/{arquivo}:{linha}")
    assert sem_campo == []


def test_circuito_aberto_diz_que_nada_saiu() -> None:
    """No circuito aberto nada foi enviado: o campo é falso, nunca verdadeiro."""
    erradas = []
    for arquivo, linha, no, trecho in _chamadas():
        if "circuito aberto" not in trecho:
            continue
        valores = [k.value for k in no.keywords if k.arg == "pode_ter_sido_processada"]
        if not (
            len(valores) == 1 and isinstance(valores[0], ast.Constant) and valores[0].value is False
        ):
            erradas.append(f"app/{arquivo}:{linha}")
    assert erradas == []


def _nomes(tipo: ast.expr | None) -> set[str]:
    if isinstance(tipo, ast.Tuple):
        return set().union(*(_nomes(elemento) for elemento in tipo.elts))
    if isinstance(tipo, ast.Name):
        return {tipo.id}
    if isinstance(tipo, ast.Attribute):
        return {tipo.attr}
    return set()


def test_toda_rota_que_trata_a_queda_trata_tambem_o_soap_fault() -> None:
    """`ErroSefazDefinitivo` não é subclasse de `ErroTransporte` nem tem tratador global: o `try` de rota que trata só a
    queda deixa o Fault sair cru (500). A revisão dfe6 achou a distribuição da NF-e na v1; a varredura, a emissão da NFC-e,
    o status da NF-e e a inutilização e o status do `/v2`."""
    sem_fault = []
    for pasta in ("api", "dfe_servicos"):
        for arquivo in sorted((RAIZ / pasta).rglob("*.py")):
            for no in ast.walk(ast.parse(arquivo.read_text(encoding="utf-8"))):
                if isinstance(no, ast.Try):
                    tratados = set().union(*(_nomes(h.type) for h in no.handlers))
                    if "ErroTransporte" in tratados and not tratados & {
                        "ErroSefazDefinitivo",
                        "Exception",
                    }:
                        sem_fault.append(f"app/{arquivo.relative_to(RAIZ).as_posix()}:{no.lineno}")
    assert sem_fault == []
