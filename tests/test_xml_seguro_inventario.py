"""Inventário das leituras de XML do motor (ADR 0013): toda entrada externa usa o parser endurecido.

Varre `app/` e `src/` pela AST e falha quando aparece:

1. `XMLParser(...)` do lxml sem `resolve_entities=False` e `no_network=True`, ou ligando `load_dtd`,
   `dtd_validation`, `huge_tree` ou `attribute_defaults`; `XMLParser` da stdlib em qualquer forma;
2. leitura (`fromstring`, `XML`, `parse`, `iterparse`, `fromstringlist`) **sem parser** explícito — o
   parser padrão do lxml resolve entidade interna — fora da lista de exceções abaixo;
3. recusa de DOCTYPE por busca de bytes (`b"<!DOCTYPE"`): UTF-16 passa por ela (ver
   `tests/test_xml_seguro.py`); a recusa é pelo `docinfo` do documento lido (`app.core.xml_seguro`);
4. import que tiraria a leitura do alcance dos itens 1 e 2: função de leitura ou `XMLParser` importada
   direto (`from lxml.etree import fromstring`, ou `*`) ou módulo XML com outro apelido (`import lxml.etree as x`).

A lista de exceções é de leituras **sem parser** de XML que não vem de fora: o próprio motor acabou de
gerar, assinar ou serializar o documento (ou é um XSD local do pacote). Cada entrada diz por quê, e entrada
que não corresponde mais a uma leitura real também falha — a lista não envelhece calada.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
PASTAS = ("app", "src")
MODULO_CENTRAL = "app/core/xml_seguro.py"

LEITURAS = frozenset({"fromstring", "XML", "parse", "iterparse", "fromstringlist"})
MODULOS_XML = frozenset({"etree", "ET", "ElementTree"})
OPCOES_PROIBIDAS = ("load_dtd", "dtd_validation", "huge_tree", "attribute_defaults")

_GERADO = "XML gerado/assinado pelo próprio motor nesta mesma chamada, nunca recebido de fora"
_GUARDADO = (
    "XML que o próprio motor montou e gravou (assinado ou serializado aqui), relido do banco"
)
_XSD = "XSD local do pacote (src/notasbr/schemas), com hash conferido no manifesto"
_COPIA = "cópia de um elemento já lido (`etree.tostring` de árvore em memória), não bytes de fora"

#: (arquivo, função) -> justificativa. Só leituras SEM parser explícito entram aqui.
EXCECOES: dict[tuple[str, str], str] = {
    ("app/api/v1/contingencia.py", "_embrulhar"): _GERADO,
    ("app/api/v1/nfe_eventos.py", "_emitente"): _GUARDADO,
    ("app/api/v1/transportes_transmissao.py", "_ide"): _GERADO,
    ("app/api/v2/documentos.py", "_url_consulta"): _GUARDADO,
    ("app/api/v2/documentos.py", "pedir_evento"): _GUARDADO,
    ("app/api/v2/documentos.py", "xml_evento"): (
        _GUARDADO
        + "; o `proc_evento` foi lido do autorizador com o parser endurecido e reserializado"
    ),
    ("app/contingencia/nfe.py", "emitir_sem_autorizacao"): _GERADO,
    ("app/contingencia/nfe.py", "montar_epec"): _GERADO,
    ("app/contingencia/nfe.py", "registrar_epec"): _GERADO,
    ("app/contingencia/transmissao.py", "_numero"): _GERADO,
    ("app/contingencia/transmissao.py", "_tp_amb"): _GERADO,
    ("app/contrato_v2/simulador.py", "enviar"): (
        "pedido montado pelo próprio motor e entregue ao simulador em processo (sem rede)"
    ),
    ("app/cte/__init__.py", "_validador"): _XSD,
    ("app/cte/__init__.py", "validar"): _GERADO,
    ("app/cte/autorizacao.py", "montar_proc"): _GERADO + "; o protocolo já foi lido por `_raiz`",
    ("app/cte/evento_registro.py", "_cnpj_do_documento"): _GUARDADO,
    ("app/cte/evento_retorno.py", "montar_proc"): _GERADO + "; o retorno já foi lido por `_raiz`",
    ("app/mdfe/__init__.py", "_validador"): _XSD,
    ("app/mdfe/__init__.py", "validar"): _GERADO,
    ("app/mdfe/autorizacao.py", "montar_proc"): _GERADO + "; o protocolo já foi lido por `_raiz`",
    ("app/mdfe/evento_retorno.py", "montar_proc"): _GERADO + "; o retorno já foi lido por `_raiz`",
    ("app/mdfe/evento_servico.py", "_cnpj_do_documento"): _GUARDADO,
    ("app/nfe/assinatura.py", "assinar_nfe"): _GERADO,
    ("app/nfe/epec.py", "assinar_env_evento"): _GERADO,
    ("app/nfe/evento.py", "montar_env_evento"): _GERADO,
    ("app/nfe/eventos_rtc.py", "assinar_env_evento"): _GERADO,
    ("app/nfe/leiaute.py", "__init__"): _XSD,
    ("app/nfe/lote.py", "montar_enviNFe"): _GERADO,
    ("app/nfe/manifestacao.py", "assinar_env_evento"): _GERADO,
    ("app/nfe/servico.py", "_montar_procnfe"): _GERADO,
    ("app/nfe/soap.py", "envelopar"): _GERADO,
    ("app/nfse/abrasf204/assinatura.py", "assinar"): _COPIA,
    ("app/nfse/assinatura_rps.py", "assinar_rps"): _GERADO,
    ("app/nfse/dps.py", "extrair_id"): _GERADO,
    ("app/nfse/drivers_abrasf.py", "envelopar"): _GERADO,
    ("app/nfse/signer.py", "assinar"): _COPIA,
    ("app/nfse/signer.py", "assinar_bytes"): _GERADO,
    ("app/nfse/signer.py", "assinatura_sem_prefixo"): _GERADO,
    ("src/notasbr/xml_util.py", "parse_seguro"): (
        "biblioteca sem lxml: o expat recusa DOCTYPE em qualquer codificação antes (`_recusar_dtd`)"
    ),
}


@dataclass(frozen=True)
class Achado:
    arquivo: str
    funcao: str
    linha: int
    motivo: str

    def __str__(self) -> str:
        return f"{self.arquivo}:{self.linha} ({self.funcao}): {self.motivo}"


def _modulo_xml(no: ast.expr) -> str | None:
    """`etree`, `ET` ou `ElementTree` como base de `X.fromstring(...)`."""
    if isinstance(no, ast.Name) and no.id in MODULOS_XML:
        return no.id
    if isinstance(no, ast.Attribute) and no.attr in MODULOS_XML:
        return no.attr
    return None


def _constante(no: ast.expr | None, valor: bool | None) -> bool:
    return isinstance(no, ast.Constant) and no.value is valor


def _problema_do_parser(chamada: ast.Call, modulo: str) -> str | None:
    if modulo != "etree":
        return "XMLParser da stdlib: use o parser endurecido (lxml) ou o expat com recusa de DTD"
    opcoes = {k.arg: k.value for k in chamada.keywords if k.arg}
    if not (_constante(opcoes.get("resolve_entities"), False)):
        return "XMLParser sem resolve_entities=False"
    if not (_constante(opcoes.get("no_network"), True)):
        return "XMLParser sem no_network=True"
    for nome in OPCOES_PROIBIDAS:
        if nome in opcoes and not _constante(opcoes[nome], False):
            return f"XMLParser com {nome} ligado"
    return None


def _tem_parser(chamada: ast.Call, leitura: str) -> bool:
    """Parser explícito e diferente de `None` (que é o parser padrão)."""
    for chave in chamada.keywords:
        if chave.arg == "parser":
            return not _constante(chave.value, None)
    # `fromstring(texto, parser)`, `XML(texto, parser)`, `parse(fonte, parser)`.
    posicional = leitura in {"fromstring", "XML", "parse"} and len(chamada.args) >= 2
    return posicional and not _constante(chamada.args[1], None)


class _Varredor(ast.NodeVisitor):
    def __init__(self, arquivo: str) -> None:
        self.arquivo = arquivo
        self.pilha: list[str] = ["<modulo>"]
        self.achados: list[Achado] = []
        self.leituras_sem_parser: list[Achado] = []

    def _funcao(self, no: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.pilha.append(no.name)
        self.generic_visit(no)
        self.pilha.pop()

    visit_FunctionDef = _funcao
    visit_AsyncFunctionDef = _funcao

    def _registrar(self, no: ast.AST, motivo: str, lista: list[Achado]) -> None:
        lista.append(Achado(self.arquivo, self.pilha[-1], getattr(no, "lineno", 0), motivo))

    def visit_Constant(self, no: ast.Constant) -> None:
        if isinstance(no.value, bytes) and b"<!DOCTYPE" in no.value.upper():
            self._registrar(no, "recusa de DOCTYPE por busca de bytes", self.achados)

    def visit_ImportFrom(self, no: ast.ImportFrom) -> None:
        do_modulo_xml = (no.module or "").rsplit(".", 1)[-1] in MODULOS_XML
        for nome in no.names:
            if do_modulo_xml and nome.name in LEITURAS | {"XMLParser", "*"}:
                self._registrar(
                    no, f"import direto de {nome.name}: chame pelo módulo", self.achados
                )
            elif nome.name in MODULOS_XML and nome.asname not in (None, *MODULOS_XML):
                self._registrar(no, f"{nome.name} importado como {nome.asname}", self.achados)

    def visit_Import(self, no: ast.Import) -> None:
        for nome in no.names:
            modulo = nome.name.rsplit(".", 1)[-1]
            if modulo in MODULOS_XML and nome.asname not in (None, *MODULOS_XML):
                self._registrar(no, f"{nome.name} importado como {nome.asname}", self.achados)

    def visit_Call(self, no: ast.Call) -> None:
        if isinstance(no.func, ast.Attribute):
            modulo = _modulo_xml(no.func.value)
            if modulo and no.func.attr == "XMLParser":
                motivo = _problema_do_parser(no, modulo)
                if motivo:
                    self._registrar(no, motivo, self.achados)
            elif modulo and no.func.attr in LEITURAS and not _tem_parser(no, no.func.attr):
                self._registrar(
                    no, f"{modulo}.{no.func.attr} sem parser explícito", self.leituras_sem_parser
                )
        self.generic_visit(no)


def _varrer() -> tuple[list[Achado], list[Achado]]:
    achados: list[Achado] = []
    sem_parser: list[Achado] = []
    for pasta in PASTAS:
        for caminho in sorted((RAIZ / pasta).rglob("*.py")):
            relativo = caminho.relative_to(RAIZ).as_posix()
            if relativo == MODULO_CENTRAL:
                continue
            varredor = _Varredor(relativo)
            varredor.visit(ast.parse(caminho.read_text(encoding="utf-8"), filename=relativo))
            achados += varredor.achados
            sem_parser += varredor.leituras_sem_parser
    return achados, sem_parser


def test_nenhum_parser_frouxo_nem_recusa_por_bytes() -> None:
    achados, _ = _varrer()
    assert not achados, "XML lido fora da política do ADR 0013:\n" + "\n".join(map(str, achados))


def test_leitura_sem_parser_so_nas_excecoes_justificadas() -> None:
    _, sem_parser = _varrer()
    fora = [a for a in sem_parser if (a.arquivo, a.funcao) not in EXCECOES]
    assert not fora, (
        "leitura de XML sem o parser endurecido; se o XML vem de fora, use "
        "`app.core.xml_seguro.ler_xml_externo`:\n" + "\n".join(map(str, fora))
    )


def test_excecao_sem_leitura_correspondente_sai_da_lista() -> None:
    _, sem_parser = _varrer()
    usadas = {(a.arquivo, a.funcao) for a in sem_parser}
    sobrando = sorted(set(EXCECOES) - usadas)
    assert not sobrando, f"exceções que não correspondem a nenhuma leitura: {sobrando}"


def test_varredor_pega_cada_forma_proibida() -> None:
    """O inventário só vale se o varredor enxerga o que proíbe: cada forma, isolada, vira achado."""
    codigo = """
from lxml import etree
from xml.etree import ElementTree as ET

def frouxo(dados):
    if b"<!doctype" in dados.upper():
        raise ValueError
    etree.XMLParser(no_network=True)
    etree.XMLParser(resolve_entities=False)
    etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)
    ET.XMLParser()
    etree.fromstring(dados)
    ET.fromstring(dados)
    etree.fromstring(dados, etree.XMLParser(resolve_entities=False, no_network=True))
    etree.parse("x.xsd", parser=None)
    etree.XML(dados, None)
    obj.etree.iterparse(dados)
    outro.fromstring(dados)
"""
    varredor = _Varredor("exemplo.py")
    varredor.visit(ast.parse(codigo))
    motivos = sorted(a.motivo for a in varredor.achados)
    assert motivos == [
        "XMLParser com huge_tree ligado",
        "XMLParser da stdlib: use o parser endurecido (lxml) ou o expat com recusa de DTD",
        "XMLParser sem no_network=True",
        "XMLParser sem resolve_entities=False",
        "recusa de DOCTYPE por busca de bytes",
    ]
    assert [a.motivo for a in varredor.leituras_sem_parser] == [
        "etree.fromstring sem parser explícito",
        "ET.fromstring sem parser explícito",
        "etree.parse sem parser explícito",
        "etree.XML sem parser explícito",
        "etree.iterparse sem parser explícito",
    ]
    assert {a.funcao for a in varredor.achados} == {"frouxo"}


def test_varredor_pega_import_que_escaparia_da_varredura() -> None:
    """Leitura chamada por nome solto ou por apelido estranho não passaria pelos itens 1 e 2."""
    codigo = """
from lxml import etree
from lxml import etree as lx
from lxml.etree import fromstring, XMLParser
from xml.etree.ElementTree import iterparse
from lxml.etree import *
from xml.etree import ElementTree as ET
import lxml.etree as arvore
import xml.etree.ElementTree
"""
    varredor = _Varredor("exemplo.py")
    varredor.visit(ast.parse(codigo))
    assert [a.motivo for a in varredor.achados] == [
        "etree importado como lx",
        "import direto de fromstring: chame pelo módulo",
        "import direto de XMLParser: chame pelo módulo",
        "import direto de iterparse: chame pelo módulo",
        "import direto de *: chame pelo módulo",
        "lxml.etree importado como arvore",
    ]


def _textos_de_doctype() -> list[tuple[str, int, str]]:
    """Strings (mensagens e docstrings) do código que falam da recusa de DOCTYPE/DTD."""
    achados: list[tuple[str, int, str]] = []
    for pasta in PASTAS:
        for caminho in sorted((RAIZ / pasta).rglob("*.py")):
            relativo = caminho.relative_to(RAIZ).as_posix()
            for no in ast.walk(ast.parse(caminho.read_text(encoding="utf-8"))):
                eh_texto = isinstance(no, ast.Constant) and isinstance(no.value, str)
                if eh_texto and ("DOCTYPE" in no.value or "sem DTD" in no.value):
                    achados.append((relativo, no.lineno, no.value))
    return achados


def test_recusa_de_doctype_cita_uma_adr_so() -> None:
    """A regra é a do parser endurecido (ADR 0013, que referencia a ADR-005): uma citação só no código."""
    textos = _textos_de_doctype()
    antiga = [f"{a}:{n}" for a, n, v in textos if "ADR-005" in v]
    assert not antiga, f"citação antiga da regra de DOCTYPE: {antiga}"
    sem_citacao = [
        f"{a}:{n}" for a, n, v in textos if "DOCTYPE: recusad" in v and "ADR 0013" not in v
    ]
    assert not sem_citacao, f"mensagem de recusa sem a ADR 0013: {sem_citacao}"
