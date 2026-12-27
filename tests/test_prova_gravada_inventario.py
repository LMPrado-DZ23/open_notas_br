"""Inventário: quem grava a prova de autorização (o processado) no documento fiscal.

A regra "uma venda, uma nota" do `/v2` da NF-e e da NFC-e lê a prova no documento fiscal, e o registro do `/v2` que
terminara sem nota acompanha a prova na mesma transação em que ela é gravada. Por isso a NF-e e a NFC-e gravam a prova
num ponto só, `app.nfe.reconciliacao.registrar_autorizacao`, que leva o registro junto. Este teste varre `app/` pela
árvore sintática e falha quando aparece outro ponto que grava `xml_autorizado` (atribuição simples, em tupla, anotada ou
aumentada, `setattr`, `.values(...)` com argumento nomeado ou dicionário, `FiscalDocument(xml_autorizado=...)`) ou outro
chamador do ponto único sem estar listado aqui, com o motivo. O `setattr` com nome de atributo variável pode gravar
qualquer coluna: cada um fica listado em `SETATTR_VARIAVEL`, com o motivo de não gravar a prova.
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
    (
        "app/nfse/servico.py",
        "_persistir_autorizacao",
    ): "NFS-e nacional: o documento nasce com a NFS-e que a SEFIN devolveu",
    (
        "app/nfse/emissao_municipal.py",
        "_persistir",
    ): "NFS-e municipal: o documento nasce com a NFS-e que a prefeitura devolveu",
}


#: `setattr` com nome de atributo variável: nenhum alcança `FiscalDocument.xml_autorizado`.
SETATTR_VARIAVEL: dict[tuple[str, str], str] = {
    (
        "app/core/config.py",
        "_limites_de_pdf_coerentes",
    ): "limites de PDF da própria configuração (`Settings`)",
    (
        "app/core/retorno_de_evento.py",
        "_soltar",
    ): "colunas do desfecho da linha do evento (`NfeEvento`, `EventoRecebido` ou `NfeManifestacao`)",
    ("app/danfse/parser.py", "parse_danfse"): "campos do DANFSe lido do XML (objeto de leitura)",
    (
        "app/integra_contador/servico.py",
        "aplicar",
    ): "coluna de número da operação do Integra Contador",
    (
        "app/integra_contador/servico.py",
        "decidir",
    ): "coluna de número da operação do Integra Contador",
    (
        "app/nfe/evento_servico.py",
        "desistir",
    ): "colunas do desfecho da linha do evento (`NfeEvento`)",
    (
        "app/nfe/evento_servico.py",
        "manter_duvida",
    ): "colunas do desfecho da linha do evento (`NfeEvento`)",
    (
        "app/nfe/evento_servico.py",
        "registrar",
    ): "colunas do desfecho da linha do evento (`NfeEvento`)",
    (
        "app/nfe/evento_servico.py",
        "soltar",
    ): "colunas do desfecho da linha do evento (`NfeEvento`)",
    ("app/tenants/repository.py", "upsert_config"): "campos da configuração do tenant",
}


def _alvos(alvo: ast.expr) -> list[ast.expr]:
    """O alvo de uma atribuição, com as tuplas e listas abertas (`a.x, b = ...`)."""
    if isinstance(alvo, ast.Tuple | ast.List):
        return [folha for item in alvo.elts for folha in _alvos(item)]
    if isinstance(alvo, ast.Starred):
        return _alvos(alvo.value)
    return [alvo]


def _grava_a_prova(alvo: ast.expr) -> bool:
    return any(
        isinstance(folha, ast.Attribute) and folha.attr == "xml_autorizado"
        for folha in _alvos(alvo)
    )


def _varrer_fonte(
    arquivo: str, fonte: str
) -> tuple[set[tuple[str, str]], set[tuple[str, str]], set[tuple[str, str]]]:
    """(quem grava `xml_autorizado`, quem chama o ponto único, quem usa `setattr` com nome variável) num arquivo, por
    função."""
    gravam: set[tuple[str, str]] = set()
    chamam: set[tuple[str, str]] = set()
    variaveis: set[tuple[str, str]] = set()
    pilha: list[str] = []

    def aqui() -> tuple[str, str]:
        return (arquivo, pilha[-1] if pilha else "<módulo>")

    class Visitante(ast.NodeVisitor):
        def visit_FunctionDef(self, no: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
            pilha.append(no.name)
            self.generic_visit(no)
            pilha.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Assign(self, no: ast.Assign) -> None:
            if any(_grava_a_prova(alvo) for alvo in no.targets):
                gravam.add(aqui())
            self.generic_visit(no)

        def visit_AnnAssign(self, no: ast.AnnAssign) -> None:
            if no.value is not None and _grava_a_prova(no.target):
                gravam.add(aqui())
            self.generic_visit(no)

        def visit_AugAssign(self, no: ast.AugAssign) -> None:
            if _grava_a_prova(no.target):
                gravam.add(aqui())
            self.generic_visit(no)

        def visit_Call(self, no: ast.Call) -> None:
            funcao = no.func
            nome = funcao.attr if isinstance(funcao, ast.Attribute) else getattr(funcao, "id", "")
            nomeado = any(k.arg == "xml_autorizado" for k in no.keywords)
            por_setattr = nome == "setattr" and len(no.args) > 1
            if por_setattr and not isinstance(no.args[1], ast.Constant):
                variaveis.add(aqui())
            por_setattr = por_setattr and getattr(no.args[1], "value", None) == "xml_autorizado"
            por_values = nome == "values" and (
                nomeado
                or any(
                    isinstance(arg, ast.Dict)
                    and any(getattr(k, "value", None) == "xml_autorizado" for k in arg.keys)
                    for arg in no.args
                )
            )
            if por_setattr or por_values or (nome == "FiscalDocument" and nomeado):
                gravam.add(aqui())
            if nome == PONTO_UNICO[1]:
                chamam.add(aqui())
            self.generic_visit(no)

    Visitante().visit(ast.parse(fonte))
    return gravam, chamam, variaveis


def _varrer() -> tuple[set[tuple[str, str]], set[tuple[str, str]], set[tuple[str, str]]]:
    gravam: set[tuple[str, str]] = set()
    chamam: set[tuple[str, str]] = set()
    variaveis: set[tuple[str, str]] = set()
    for caminho in sorted((RAIZ / "app").rglob("*.py")):
        arquivo = caminho.relative_to(RAIZ).as_posix()
        g, c, v = _varrer_fonte(arquivo, caminho.read_text(encoding="utf-8"))
        gravam |= g
        chamam |= c
        variaveis |= v
    return gravam, chamam, variaveis


def test_so_o_ponto_unico_e_os_servicos_dos_outros_modelos_gravam_a_prova() -> None:
    gravam, _, _ = _varrer()
    assert gravam == {PONTO_UNICO, *OUTROS_MODELOS}, (
        "ponto novo que grava a prova de autorização: na NF-e e na NFC-e, use "
        "app.nfe.reconciliacao.registrar_autorizacao; em outro modelo, liste-o em OUTROS_MODELOS com o motivo"
    )


def test_cada_caminho_da_nfe_e_da_nfce_passa_pelo_ponto_unico() -> None:
    _, chamam, _ = _varrer()
    assert chamam == set(CHAMADORES), (
        "chamador do ponto único fora do inventário (ou listado e sumido)"
    )


def test_setattr_com_nome_variavel_so_onde_nao_alcanca_a_prova() -> None:
    _, _, variaveis = _varrer()
    assert variaveis == set(SETATTR_VARIAVEL), (
        "setattr com nome de atributo variável fora do inventário: ele pode gravar a prova sem passar pelo ponto único"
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
def f(doc, outro):
    doc.xml_autorizado, outro.protocolo = "x", "1"
def g(doc):
    doc.xml_autorizado: str = "x"
def h(doc):
    doc.xml_autorizado += "x"
def i(tabela):
    update(tabela).values({"xml_autorizado": "x"})
def j(tenant_id):
    return FiscalDocument(tenant_id=tenant_id, xml_autorizado="x")
def k(doc, campo):
    setattr(doc, campo, "x")
def l(doc):
    doc.xml_autorizado: str
    (*_, doc.protocolo) = ("1",)
    update(tabela).values({"protocolo": "1"}, outro=1)
    setattr(doc)
"""
    gravam, chamam, variaveis = _varrer_fonte("x.py", fonte)
    assert gravam == {("x.py", nome) for nome in "abcfghij"}
    assert chamam == {("x.py", "d")}
    assert variaveis == {("x.py", "k")}
