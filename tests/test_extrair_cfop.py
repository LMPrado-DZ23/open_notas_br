"""Tabela de CFOP conferida contra as fontes por outro caminho que não o do extrator.

O leitor daqui não usa `scripts/extrair_cfop.py`: a planilha do Portal é lida por expressão regular sobre o XML bruto e a
página do CONFAZ, pelo texto corrido, sem dividir em parágrafos.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import zipfile
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml
from scripts import extrair_cfop

RAIZ = Path(__file__).resolve().parent.parent
PASTA = RAIZ / "sources/oficiais/cfop-2026-12-26"
PORTAL = PASTA / "portal-nfe-cfop-v2.10-20260904.xlsx"
CONFAZ = PASTA / "confaz-cfop-cvsn-1-6-24.htm"
TABELA = json.loads((RAIZ / "app/tax/data/cfop.json").read_text(encoding="utf-8"))
ITENS = {item["codigo"]: item for item in TABELA["cfop"]}
UTILIZAVEIS = {c: i for c, i in ITENS.items() if not i["grupo"]}
GRUPOS = {c: i for c, i in ITENS.items() if i["grupo"]}


def _portal() -> dict[str, dict[str, str]]:
    with zipfile.ZipFile(PORTAL) as pacote:
        folha = pacote.read("xl/worksheets/sheet1.xml").decode("utf-8")
        textos = [
            html.unescape("".join(re.findall(r"<t(?: [^>]*)?>([^<]*)</t>", si)))
            for si in re.findall(
                r"<si>(.*?)</si>", pacote.read("xl/sharedStrings.xml").decode("utf-8"), re.S
            )
        ]
    linhas = []
    for linha in re.findall(r"<row [^>]*>(.*?)</row>", folha, re.S):
        celulas = {}
        for atributos, valor in re.findall(r"<c ([^>]*)><v>([^<]*)</v></c>", linha):
            coluna = re.search(r'r="([A-Z]+)', atributos)[1]
            celulas[coluna] = textos[int(valor)] if 't="s"' in atributos else valor
        linhas.append(celulas)
    cabecalho, *dados = linhas
    return {linha["A"]: {cabecalho[c]: v for c, v in linha.items()} for linha in dados}


def _confaz() -> str:
    """O Anexo II em texto corrido, sem marcação."""
    pagina = html.unescape(re.sub(r"<[^>]+>", " ", CONFAZ.read_text(encoding="utf-8")))
    texto = " ".join(pagina.split())
    return texto[texto.index("ANEXO II CÓDIGO FISCAL") : texto.index("Voltar para o topo")]


@pytest.fixture(scope="module")
def portal() -> dict[str, dict[str, str]]:
    return _portal()


@pytest.fixture(scope="module")
def confaz() -> str:
    return _confaz()


def test_a_tabela_diz_o_hash_das_duas_fontes_e_o_manifesto_confere() -> None:
    manifesto = yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))
    registrados = {f.get("arquivo"): f.get("sha256") for f in manifesto["fontes"]}
    for arquivo, campo in ((PORTAL, "sha256_origem"), (CONFAZ, "sha256_nota_explicativa")):
        sha = hashlib.sha256(arquivo.read_bytes()).hexdigest()
        assert TABELA[campo] == sha
        assert registrados[arquivo.relative_to(RAIZ).as_posix()] == sha


def test_os_codigos_utilizaveis_sao_os_do_portal(portal: dict[str, dict[str, str]]) -> None:
    assert set(UTILIZAVEIS) == set(portal)
    assert Counter(c[0] for c in UTILIZAVEIS) == {
        "1": 131,
        "2": 125,
        "3": 32,
        "5": 154,
        "6": 149,
        "7": 28,
    }


def test_os_grupos_sao_os_do_confaz_que_o_portal_nao_lista(
    portal: dict[str, dict[str, str]], confaz: str
) -> None:
    citados = {
        a + b for a, b in re.findall(r"(?<![“\"\d.])([1-7])\.(\d{3}) - (?=[A-ZÀ-Ú]{4})", confaz)
    }
    assert set(GRUPOS) == citados - set(portal)
    assert len(GRUPOS) == 76
    assert all(c.endswith(("00", "50")) for c in GRUPOS)


def test_vigencia_e_indicadores_sao_os_do_portal(portal: dict[str, dict[str, str]]) -> None:
    for codigo, item in UTILIZAVEIS.items():
        linha = portal[codigo]
        inicio = date(1899, 12, 30) + timedelta(days=int(linha["Início de vigência"]))
        assert item["inicio"] == inicio.isoformat(), codigo
        assert item["fim"] is None and "Fim de vigência" not in linha, codigo
        assert item["titulo"] == " ".join(linha["Título do CFOP"].split()), codigo
        for nome, valor in item["indicadores"].items():
            assert valor == int(linha[nome]), (codigo, nome)
        assert len(item["indicadores"]) == 9


def test_grupo_tem_vigencia_nula_porque_a_fonte_nao_a_traz() -> None:
    for codigo, item in GRUPOS.items():
        assert (item["inicio"], item["fim"], item["indicadores"]) == (None, None, None), codigo


@pytest.mark.parametrize(
    ("codigo", "inicio"),
    [
        ("1101", "2006-01-01"),
        ("1131", "2018-01-01"),
        ("7504", "2018-09-01"),
        ("1215", "2019-05-01"),
        ("6456", "2019-12-01"),
        ("2657", "2020-02-01"),
        ("7552", "2021-06-01"),
    ],
)
def test_codigo_acrescido_tem_o_inicio_do_acrescimo(codigo: str, inicio: str) -> None:
    assert ITENS[codigo]["inicio"] == inicio


@pytest.mark.parametrize("codigo", ["1000", "1102", "2556", "3127", "5102", "6108", "7101", "5250"])
def test_a_nota_de_cada_grupo_esta_no_texto_do_confaz(codigo: str, confaz: str) -> None:
    item = ITENS[codigo]
    nota = item["redacoes"][-1]["nota"]
    assert nota.startswith("Classificam-se")
    assert f"{codigo[0]}.{codigo[1:]} - {item['titulo']} {nota}" in confaz


def test_toda_nota_e_todo_titulo_vem_do_texto_do_confaz(confaz: str) -> None:
    for codigo, item in ITENS.items():
        for redacao in item["redacoes"]:
            assert redacao["nota"] in confaz, codigo
            assert redacao["titulo"] in confaz, codigo


def test_codigo_com_redacao_alterada_traz_as_duas_com_ato_e_efeitos() -> None:
    atual, anterior = ITENS["7667"]["redacoes"][::-1]
    assert (anterior["ato"], anterior["inicio"], anterior["fim"]) == (
        "Ajuste SINIEF 03/24",
        "2024-06-01",
        "2026-01-31",
    )
    assert (atual["ato"], atual["inicio"], atual["fim"]) == (
        "Ajuste SINIEF 39/25",
        "2026-02-01",
        None,
    )
    assert atual["nota"] != anterior["nota"]
    assert [c for c, i in ITENS.items() if len(i["redacoes"]) != 1] == ["7667"]


def test_demais_redacoes_sao_do_ajuste_03_24() -> None:
    atos = Counter((r["ato"], r["inicio"], r["fim"]) for i in ITENS.values() for r in i["redacoes"])
    assert atos[("Ajuste SINIEF 03/24", "2024-06-01", None)] == len(ITENS) - 1


@pytest.mark.parametrize(
    ("digito", "sentido", "destino"),
    [
        ("1", "entrada", "interna"),
        ("2", "entrada", "interestadual"),
        ("3", "entrada", "exterior"),
        ("5", "saida", "interna"),
        ("6", "saida", "interestadual"),
        ("7", "saida", "exterior"),
    ],
)
def test_sentido_e_o_do_titulo_do_grupo(digito: str, sentido: str, destino: str) -> None:
    titulo = ITENS[f"{digito}000"]["titulo"]
    assert titulo.startswith("ENTRADAS" if sentido == "entrada" else "SAÍDAS")
    assert ("EXTERIOR" in titulo, "OUTROS ESTADOS" in titulo) == (
        destino == "exterior",
        destino == "interestadual",
    )
    do_digito = {(i["sentido"], i["destino"]) for c, i in ITENS.items() if c[0] == digito}
    assert do_digito == {(sentido, destino)}


def test_divergencias_entre_as_fontes_ficam_declaradas(portal: dict[str, dict[str, str]]) -> None:
    titulos = {d["codigo"]: d for d in TABELA["divergencias"] if d["campo"] == "titulo"}
    assert len(TABELA["divergencias"]) == 16
    assert set(titulos) == {"1905", "5605", "5659", "6112", "6659"}
    assert " para outro estabelecimento" in titulos["5605"]["portal"]
    assert " de outro estabelecimento" in titulos["5605"]["confaz"]
    for divergencia in TABELA["divergencias"]:
        codigo, campo = divergencia["codigo"], divergencia["campo"]
        coluna = {"titulo": "Título do CFOP", "nota": "Descrição (nota explicativa)"}[campo]
        assert divergencia["portal"] == " ".join(portal[codigo][coluna].split())
        assert divergencia["confaz"] == ITENS[codigo]["redacoes"][-1][campo]
    declaradas = {(d["codigo"], d["campo"]) for d in TABELA["divergencias"]}
    for codigo, linha in portal.items():
        nota = " ".join(linha["Descrição (nota explicativa)"].split())
        assert (nota != ITENS[codigo]["redacoes"][-1]["nota"]) == ((codigo, "nota") in declaradas)


def test_check_aprova_o_versionado_e_reprova_o_alterado(tmp_path, monkeypatch, capsys) -> None:
    assert extrair_cfop.main(["--check"]) == 0
    destino = tmp_path / "cfop.json"
    monkeypatch.setattr(extrair_cfop, "SAIDA", destino)
    assert extrair_cfop.main(["--check"]) == 1
    assert "--apply" in capsys.readouterr().err
    assert extrair_cfop.main(["--apply"]) == 0
    assert destino.read_bytes() == extrair_cfop.VERSIONADO.read_bytes()
    destino.write_bytes(destino.read_bytes().replace(b"2006-01-01", b"2007-01-01", 1))
    assert extrair_cfop.main(["--check"]) == 1


def test_fonte_com_outro_hash_e_recusada(tmp_path, monkeypatch) -> None:
    trocada = tmp_path / "confaz.htm"
    trocada.write_bytes(CONFAZ.read_bytes() + b" ")
    monkeypatch.setattr(extrair_cfop, "CONFAZ", trocada)
    with pytest.raises(extrair_cfop.ErroExtracao, match="sha256"):
        extrair_cfop.gerar()


@pytest.mark.parametrize(
    ("de", "para", "motivo"),
    [
        ("ANEXO II", "ANEXO X", "Anexo II"),
        ("Voltar para o topo", "Fim", "rodapé"),
        ("Ajuste SINIEF 03/24, efeitos a partir de 01.06.24", "Ajuste SINIEF 03/24", "efeitos"),
        ("7.667 - ", "7667 ", "linha sem código"),
        ("7.930 - ", "7.949 - ", "repetido"),
        ("1.000 - ENTRADAS", "1.000 - SAÍDAS", "sentido"),
    ],
)
def test_pagina_fora_do_formato_nao_vira_tabela(de: str, para: str, motivo: str) -> None:
    linhas = extrair_cfop.linhas_da_pagina(CONFAZ.read_text(encoding="utf-8"))
    alteradas = [linha.replace(de, para) for linha in linhas]
    assert alteradas != linhas
    with pytest.raises(extrair_cfop.ErroExtracao, match=motivo):
        extrair_cfop.conferir_sentidos(extrair_cfop.extrair_confaz(alteradas))


@pytest.mark.parametrize(
    ("mudanca", "motivo"),
    [
        ({"CFOP": "110"}, "código"),
        ({"indNFe": "2"}, "indNFe"),
        ({"indComb": "3"}, "indComb"),
        ({"Início de vigência": ""}, "início"),
    ],
)
def test_linha_do_portal_fora_do_formato_e_recusada(mudanca: dict[str, str], motivo: str) -> None:
    boa = extrair_cfop.linhas_do_portal()[0]
    with pytest.raises(extrair_cfop.ErroExtracao, match=motivo):
        extrair_cfop.item_do_portal(boa | mudanca)


def test_fim_de_vigencia_do_portal_e_lido_quando_existir() -> None:
    boa = extrair_cfop.linhas_do_portal()[0]
    assert extrair_cfop.item_do_portal(boa | {"Fim de vigência": "46387"})["fim"] == "2026-12-31"


@pytest.mark.parametrize(
    "mudar",
    [
        lambda c: c | {"C": "Término de vigência"},
        lambda c: c | {"O": "indNovo"},
        lambda c: {k: v for k, v in c.items() if k != "C"},
        lambda c: c | {"B": c["C"], "C": c["B"]},
    ],
    ids=["renomeada", "a mais", "a menos", "trocadas"],
)
def test_cabecalho_do_portal_fora_do_esperado_e_recusado(mudar, monkeypatch) -> None:
    cabecalho, *linhas = extrair_cfop.ler_planilha(PORTAL, extrair_cfop.SHA256_PORTAL, "CFOP")
    monkeypatch.setattr(extrair_cfop, "ler_planilha", lambda *a: [mudar(cabecalho), *linhas])
    with pytest.raises(extrair_cfop.ErroExtracao, match="cabeçalho"):
        extrair_cfop.linhas_do_portal()


def test_codigo_repetido_no_portal_e_recusado() -> None:
    portal = extrair_cfop.linhas_do_portal()
    outra = next(linha for linha in portal if linha["CFOP"] == "5102")
    with pytest.raises(extrair_cfop.ErroExtracao, match=r"repetido.*5102"):
        extrair_cfop.juntar([*portal, outra | {"Início de vigência": "46388"}], {})


def test_codigo_em_uma_fonte_so_e_recusado() -> None:
    confaz = extrair_cfop.extrair_confaz(
        extrair_cfop.linhas_da_pagina(CONFAZ.read_text(encoding="utf-8"))
    )
    portal = extrair_cfop.linhas_do_portal()
    with pytest.raises(extrair_cfop.ErroExtracao, match="1101"):
        extrair_cfop.juntar(portal, {c: r for c, r in confaz.items() if c != "1101"})
    with pytest.raises(extrair_cfop.ErroExtracao, match="1101"):
        extrair_cfop.juntar([linha for linha in portal if linha["CFOP"] != "1101"], confaz)
