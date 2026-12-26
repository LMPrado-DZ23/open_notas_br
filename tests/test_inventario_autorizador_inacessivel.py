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

#: Corrigido no trem 1 (`pode_ter_sido_processada=True`, com próxima ação); o lote onb-fault-emissao não pode tocar o
#: arquivo, e a junção traz a versão de lá. Sai daqui na junção.
DO_TREM_1 = {("api/v1/nfe_manifestacao.py", "falha de transporte ao manifestar")}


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
    for arquivo, linha, no, trecho in chamadas:
        if any(k.arg in ("pode_ter_sido_processada", None) for k in no.keywords):
            # Constante, expressão ou `**extras` de quem já o recebeu: o campo está lá.
            continue
        if any(arquivo == do_arquivo and texto in trecho for do_arquivo, texto in DO_TREM_1):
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
