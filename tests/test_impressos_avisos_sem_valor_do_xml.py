"""O cabeçalho `X-Representacao-Avisos` leva só o nome do campo: nunca texto do XML ou do pedido, só ASCII, com teto."""

from __future__ import annotations

import ast
from contextlib import suppress
from pathlib import Path

import pytest
from app.danfe import avisos_do_impresso, gerar
from lxml import etree

from tests.construir import nfe
from tests.impressos_comum import VARIANTES, XML_POR_REPRESENTACAO
from tests.test_representacoes_rota import cabecalho, tenant  # noqa: F401

APP = Path(__file__).resolve().parent.parent / "app"
#: Constantes do motor que entram na lista por nome.
CONSTANTES = {"QVOL_ILEGIVEL"}
#: O DANFSe anota o nome do campo tirado de uma tupla literal.
LACOS_LITERAIS = {("danfse/parser.py", "campo")}


def _e_ausentes(no: ast.AST) -> bool:
    return (isinstance(no, ast.Name) and no.id == "ausentes") or (
        isinstance(no, ast.Attribute) and no.attr == "ausentes"
    )


def _nomes_de_obrigatorios(no: ast.AST) -> bool:
    """`[nome for nome, valor in obrigatorios.items() if ...]`: só as chaves saem."""
    if not isinstance(no, ast.ListComp) or len(no.generators) != 1:
        return False
    laco = no.generators[0]
    return (
        ast.unparse(laco.iter) == "obrigatorios.items()"
        and isinstance(laco.target, ast.Tuple)
        and ast.unparse(no.elt) == ast.unparse(laco.target.elts[0])
    )


def _lista_permitida(no: ast.AST) -> bool:
    if isinstance(no, ast.List):
        return not no.elts
    if isinstance(no, ast.Call):
        return ast.unparse(no) == "campos_ausentes(obrigatorios)"
    if isinstance(no, ast.BinOp):
        return _e_ausentes(no.left) and _nomes_de_obrigatorios(no.right)
    return _nomes_de_obrigatorios(no)


def violacoes(fonte: str, arquivo: str) -> list[str]:
    """Onde um aviso de impresso poderia receber texto que não é o nome fixo de um campo."""
    achadas = []
    for no in ast.walk(ast.parse(fonte)):
        ruim = False
        if isinstance(no, ast.Call):
            funcao = no.func
            if isinstance(funcao, ast.Attribute) and _e_ausentes(funcao.value):
                (valor,) = no.args[-1:]
                ruim = funcao.attr != "get" and not (
                    (isinstance(valor, ast.Constant) and isinstance(valor.value, str))
                    or (isinstance(valor, ast.Name) and valor.id in CONSTANTES)
                    or (isinstance(valor, ast.Name) and (arquivo, valor.id) in LACOS_LITERAIS)
                )
            elif ast.unparse(funcao).endswith("registrar_ausentes"):
                valor = no.args[0]
                if isinstance(valor, ast.BoolOp):
                    valor = valor.values[0]
                ruim = not _e_ausentes(valor)
            ruim = ruim or any(
                k.arg == "ausentes" and not _lista_permitida(k.value) for k in no.keywords
            )
        elif isinstance(no, (ast.Assign, ast.AugAssign)):
            alvos = no.targets if isinstance(no, ast.Assign) else [no.target]
            for alvo in alvos:
                if isinstance(alvo, ast.Attribute) and alvo.attr == "ausentes":
                    ruim = not _lista_permitida(no.value)
                elif isinstance(alvo, ast.Name) and alvo.id == "obrigatorios":
                    ruim = not (
                        isinstance(no.value, ast.Dict)
                        and all(isinstance(chave, ast.Constant) for chave in no.value.keys)
                    )
                elif isinstance(alvo, ast.Subscript) and ast.unparse(alvo.value) == "obrigatorios":
                    ruim = True
        if ruim:
            achadas.append(f"{arquivo}:{no.lineno}: {ast.unparse(no)}")
    return achadas


def test_nenhum_aviso_de_impresso_leva_texto_do_documento() -> None:
    achadas = []
    for caminho in sorted(APP.rglob("*.py")):
        arquivo = caminho.relative_to(APP).as_posix()
        # O coletor é quem junta as listas que os outros registram.
        if arquivo != "danfe/avisos_do_impresso.py":
            achadas += violacoes(caminho.read_text(encoding="utf-8"), arquivo)
    assert not achadas, "\n".join(achadas)


@pytest.mark.parametrize(
    "fonte",
    [
        'ausentes.append(f"qVol {declarado!r}")',
        "nota.ausentes.append(declarado)",
        "registrar_ausentes([declarado])",
        "dados.ausentes = list(obrigatorios.values())",
        'obrigatorios = {declarado: ""}',
        "obrigatorios[declarado] = None",
    ],
)
def test_o_inventario_reprova_texto_do_documento(fonte) -> None:
    assert violacoes(fonte, "danfe/novo.py")


SENTINELA = "\u03a9\u20acSEGREDO"
REPRESENTACOES = [*XML_POR_REPRESENTACAO.items(), *VARIANTES.items()]


@pytest.mark.parametrize(
    ("alvo", "fabrica"),
    REPRESENTACOES,
    ids=[f"{d}-{f}-{i}" for i, ((d, f), _) in enumerate(REPRESENTACOES)],
)
def test_xml_com_todo_campo_trocado_nao_chega_ao_aviso(alvo, fabrica) -> None:
    documento, formato = alvo
    xml = fabrica()
    folhas = {
        etree.QName(e).localname
        for e in etree.fromstring(xml).iter("*")
        if len(e) == 0 and (e.text or "").strip()
    }
    # Um campo de cada vez e todos de uma vez: o valor ilegível de um não esconde o do outro.
    for nome in [*sorted(folhas), None]:
        raiz = etree.fromstring(xml)
        for elemento in raiz.iter("*"):
            if len(elemento) == 0 and (nome is None or etree.QName(elemento).localname == nome):
                elemento.text = SENTINELA
        with avisos_do_impresso.coletar() as avisos, suppress(Exception):
            gerar(documento, etree.tostring(raiz), formato=formato)
        assert not [a for a in avisos if "SEGREDO" in a], (nome, avisos)


def test_cabecalho_e_ascii_e_tem_teto() -> None:
    assert avisos_do_impresso.valor_do_cabecalho(["qVol ilegível\r\n"]) == (
        "campos ausentes no XML: qVol ilegivel"
    )
    longo = avisos_do_impresso.valor_do_cabecalho([f"campo_{n:04d}" for n in range(900)])
    assert len(longo) <= avisos_do_impresso.TETO
    assert longo.endswith(", ...")
    assert longo.split(", ")[-2].startswith("campo_")
    assert len(longo.split(", ")[-2]) == len("campo_0000")


@pytest.mark.parametrize(
    "quantidades",
    [
        ["5\u20ac"],
        ["\uff11"],
        ["\u03a9"],
        ["CPF 111.444.777-35 Fulano"],
        [f"x{n}" for n in range(300)],
    ],
    ids=["euro", "largura-total", "omega", "dado-pessoal", "muitos-grupos"],
)
async def test_etiqueta_com_volume_ilegivel_pela_rota(cliente, tenant, quantidades) -> None:  # noqa: F811
    resposta = await cliente.post(
        "/v1/representacoes?formato=etiquetas",
        files={
            "arquivo": (
                "nfe.xml",
                nfe(volumes=[{"qVol": q} for q in quantidades]),
                "application/xml",
            )
        },
        headers=cabecalho(tenant),
    )
    assert resposta.status_code == 200, resposta.text
    avisos = resposta.headers["x-representacao-avisos"]
    assert avisos.isascii()
    assert len(avisos) <= avisos_do_impresso.TETO
    assert avisos.count("transp/vol/qVol ilegivel: 1 etiqueta por grupo") == 1
    assert not any(q in avisos for q in quantidades)
