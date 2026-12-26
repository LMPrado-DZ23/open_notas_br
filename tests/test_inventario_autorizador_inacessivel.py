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
    """No circuito aberto de um envio nada foi enviado: o campo é falso, nunca verdadeiro. Na consulta de um documento,
    o circuito aberto não prova nada sobre a nota, e o campo é verdadeiro (revisão fault4, R2)."""
    erradas = []
    for arquivo in sorted(RAIZ.rglob("*.py")):
        fonte = arquivo.read_text(encoding="utf-8")
        for funcao in ast.walk(ast.parse(fonte)):
            if not isinstance(funcao, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            consulta = any(p in funcao.name.lower() for p in _CONSULTA_DE_DOCUMENTO) and not any(
                p in funcao.name.lower() or p in arquivo.name for p in _LEITURAS_SEM_DOCUMENTO
            )
            for no in ast.walk(funcao):
                if not (
                    isinstance(no, ast.Call)
                    and any(
                        isinstance(arg, ast.Attribute) and arg.attr == "AUTORIZADOR_INACESSIVEL"
                        for arg in no.args
                    )
                    and "circuito aberto" in (ast.get_source_segment(fonte, no) or "")
                ):
                    continue
                valores = [k.value for k in no.keywords if k.arg == "pode_ter_sido_processada"]
                esperado = consulta
                if not (
                    len(valores) == 1
                    and isinstance(valores[0], ast.Constant)
                    and valores[0].value is esperado
                ):
                    erradas.append(f"app/{arquivo.relative_to(RAIZ).as_posix()}:{no.lineno}")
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


#: Consultas que não falam de um documento nosso que possa estar no autorizador: o status do serviço, a distribuição
#: DF-e e os MDF-e não encerrados do emitente. Nelas não há operação fiscal em dúvida.
_LEITURAS_SEM_DOCUMENTO = ("status", "distrib", "nao_encerrad", "nfe_dfe")
_CONSULTA_DE_DOCUMENTO = ("consult", "reconcil", "situacao", "protegido", "falha_da_consulta")


def test_consulta_de_documento_nunca_diz_que_nada_foi_processado() -> None:
    """`pode_ter_sido_processada` fala da operação fiscal da nota, e só é falso com prova de que nada foi enviado. Uma
    consulta (situação, reconciliação, reconsulta) que fica sem resposta não prova nada sobre a nota: o campo é
    verdadeiro, em toda versão e todo modelo (decisão da revisão fault4, R2)."""
    falsos = []
    for pasta in ("api", "dfe_servicos"):
        for arquivo in sorted((RAIZ / pasta).rglob("*.py")):
            if any(parte in arquivo.name for parte in _LEITURAS_SEM_DOCUMENTO):
                continue
            for funcao in ast.walk(ast.parse(arquivo.read_text(encoding="utf-8"))):
                if not isinstance(funcao, ast.FunctionDef | ast.AsyncFunctionDef):
                    continue
                nome = funcao.name.lower()
                if not any(p in nome for p in _CONSULTA_DE_DOCUMENTO) or any(
                    p in nome for p in _LEITURAS_SEM_DOCUMENTO
                ):
                    continue
                for no in ast.walk(funcao):
                    if not (
                        isinstance(no, ast.Call)
                        and any(
                            isinstance(arg, ast.Attribute)
                            and arg.attr in ("AUTORIZADOR_INACESSIVEL", "AUTORIZADOR_RECUSOU")
                            for arg in no.args
                        )
                    ):
                        continue
                    valores = [k.value for k in no.keywords if k.arg == "pode_ter_sido_processada"]
                    if not valores or (
                        isinstance(valores[0], ast.Constant) and valores[0].value is False
                    ):
                        falsos.append(
                            f"app/{arquivo.relative_to(RAIZ).as_posix()}:{no.lineno} {funcao.name}"
                        )
    assert falsos == []
