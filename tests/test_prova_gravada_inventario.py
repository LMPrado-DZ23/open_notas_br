"""Inventário: quem grava a prova de autorização (o processado) no documento fiscal.

A regra "uma venda, uma nota" do `/v2` da NF-e e da NFC-e lê a prova no documento fiscal, e o registro do `/v2` que
terminara sem nota acompanha a prova na mesma transação em que ela é gravada. Por isso a NF-e e a NFC-e gravam a prova
num ponto só, `app.nfe.reconciliacao.registrar_autorizacao`, que leva o registro junto. Este teste varre `app/` pela
árvore sintática e falha quando aparece outro ponto que grava `xml_autorizado` (atribuição, `setattr` ou `.values(...)`)
ou outro chamador do ponto único sem estar listado aqui, com o motivo.
"""

from __future__ import annotations

import ast
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent

PONTO_UNICO = ("app/nfe/reconciliacao.py", "registrar_autorizacao")

#: Cada caminho da NF-e e da NFC-e que grava a prova, um a um, e a regularização da contingência de todo modelo.
CHAMADORES: dict[tuple[str, str], str] = {
    (
        "app/nfe/servico.py",
        "emitir",
    ): "retorno do envio da NF-e e da NFC-e, pelo autorizador normal ou pela SVC",
    (
        "app/nfe/reconciliacao.py",
        "reconciliar",
    ): "consulta da situação: reconsulta do /v2 e reconciliação da v1",
    ("app/nfe/reconciliacao.py", "aplicar_recibo"): "consulta do recibo do lote (v1)",
    (
        "app/nfe/reconciliacao.py",
        "gravar_autorizacao",
    ): "devolução da chave à tentativa anterior que chegou tarde",
    ("app/api/v2/documentos.py", "_completar_prova"): "reconsulta que completa a prova incompleta",
    (
        "app/contingencia/desfecho.py",
        "gravar_retorno",
    ): "transmissão posterior da contingência (todo modelo)",
}

#: Os outros modelos gravam a prova nos próprios serviços. Não têm a cadeia de substituição com chave cedida da NF-e, e
#: cada um tem a leitura do `/v2` própria (os transportes derivam o estado do documento na leitura).
OUTROS_MODELOS: dict[tuple[str, str], str] = {
    (
        "app/api/v1/transportes_transmissao.py",
        "_fluxo",
    ): "CT-e, CT-e OS, CT-e Simplificado e MDF-e pela v1",
    ("app/transportes/reconciliacao.py", "aplicar_retorno"): "consulta dos transportes",
    ("app/bpe/servico.py", "transmitir"): "BP-e",
    ("app/bpe/servico.py", "consultar"): "BP-e",
    ("app/dce/servico.py", "transmitir"): "DC-e",
    ("app/dce/servico.py", "consultar"): "DC-e",
    ("app/dfe_servicos/servico.py", "transmitir"): "NFCom, NFAg e NFGás",
    ("app/dfe_servicos/servico.py", "consultar"): "NFCom, NFAg e NFGás",
    ("app/nf3e/servico.py", "emitir"): "NF3e",
    ("app/nf3e/servico.py", "reconsultar"): "NF3e",
}


def _varrer_fonte(arquivo: str, fonte: str) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """(quem grava `xml_autorizado`, quem chama o ponto único) num arquivo, por função."""
    gravam: set[tuple[str, str]] = set()
    chamam: set[tuple[str, str]] = set()
    pilha: list[str] = []

    class Visitante(ast.NodeVisitor):
        def visit_FunctionDef(self, no: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
            pilha.append(no.name)
            self.generic_visit(no)
            pilha.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Assign(self, no: ast.Assign) -> None:
            if any(
                isinstance(alvo, ast.Attribute) and alvo.attr == "xml_autorizado"
                for alvo in no.targets
            ):
                gravam.add((arquivo, pilha[-1] if pilha else "<módulo>"))
            self.generic_visit(no)

        def visit_Call(self, no: ast.Call) -> None:
            funcao = no.func
            nome = funcao.attr if isinstance(funcao, ast.Attribute) else getattr(funcao, "id", "")
            por_setattr = nome == "setattr" and any(
                isinstance(arg, ast.Constant) and arg.value == "xml_autorizado" for arg in no.args
            )
            por_values = nome == "values" and any(k.arg == "xml_autorizado" for k in no.keywords)
            if por_setattr or por_values:
                gravam.add((arquivo, pilha[-1] if pilha else "<módulo>"))
            if nome == PONTO_UNICO[1]:
                chamam.add((arquivo, pilha[-1] if pilha else "<módulo>"))
            self.generic_visit(no)

    Visitante().visit(ast.parse(fonte))
    return gravam, chamam


def _varrer() -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    gravam: set[tuple[str, str]] = set()
    chamam: set[tuple[str, str]] = set()
    for caminho in sorted((RAIZ / "app").rglob("*.py")):
        arquivo = caminho.relative_to(RAIZ).as_posix()
        g, c = _varrer_fonte(arquivo, caminho.read_text(encoding="utf-8"))
        gravam |= g
        chamam |= c
    return gravam, chamam


def test_so_o_ponto_unico_e_os_servicos_dos_outros_modelos_gravam_a_prova() -> None:
    gravam, _ = _varrer()
    assert gravam == {PONTO_UNICO, *OUTROS_MODELOS}, (
        "ponto novo que grava a prova de autorização: na NF-e e na NFC-e, use "
        "app.nfe.reconciliacao.registrar_autorizacao; em outro modelo, liste-o em OUTROS_MODELOS com o motivo"
    )


def test_cada_caminho_da_nfe_e_da_nfce_passa_pelo_ponto_unico() -> None:
    _, chamam = _varrer()
    assert chamam == set(CHAMADORES), (
        "chamador do ponto único fora do inventário (ou listado e sumido)"
    )


def test_a_varredura_ve_cada_forma_de_gravar_e_de_chamar() -> None:
    fonte = """
def a(doc):
    doc.xml_autorizado = "x"
def b(doc):
    setattr(doc, "xml_autorizado", "x")
def c(tabela):
    update(tabela).values(xml_autorizado="x")
async def d(sessao, doc):
    await reconciliacao.registrar_autorizacao(sessao, doc, protocolo="1", xml_autorizado="x")
def e(doc):
    doc.protocolo = "1"
"""
    gravam, chamam = _varrer_fonte("x.py", fonte)
    assert gravam == {("x.py", "a"), ("x.py", "b"), ("x.py", "c")}
    assert chamam == {("x.py", "d")}
