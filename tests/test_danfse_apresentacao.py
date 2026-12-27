"""DANFSe com descrição no lugar do código e no formato brasileiro (NT 008 v1.03, item 2.4.5).

As tabelas são conferidas com o Anexo I da NFS-e nacional v1.02 guardado em `sources/`, linha a linha.
"""

from __future__ import annotations

import re
import unicodedata
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from app.danfse import apresentacao as nt
from app.danfse.parser import parse_danfse
from app.danfse.render import gerar_danfse
from lxml import etree
from pypdf import PdfReader

FIXTURES = Path(__file__).with_name("fixtures")
XML = (FIXTURES / "danfse_oracle.xml").read_text(encoding="utf-8")
PRE = (FIXTURES / "danfse_oracle_pre_nt009.xml").read_text(encoding="utf-8")
ANEXO_I = (
    Path(__file__).parents[1]
    / "sources/oficiais/nfse-nacional-v102-2026-12-14/anexo_i-sefin_adn-dps_nfse-snnfse-v1-02-20261210.xlsx"
)


def _texto(xml: str) -> str:
    paginas = PdfReader(BytesIO(gerar_danfse(parse_danfse(xml)))).pages
    return " ".join(" ".join((p.extract_text() or "") for p in paginas).split())


def _trocar(xml: str, tag: str, valor: str) -> str:
    novo, trocas = re.subn(rf"<{tag}>[^<]*</{tag}>", f"<{tag}>{valor}</{tag}>", xml)
    assert trocas, tag
    return novo


#: Campo do leiaute -> tabela.
TABELAS = {
    "cStat": nt.SITUACAO,
    "finNFSe": nt.FINALIDADE,
    "tpEmit": nt.EMITENTE,
    "ambGer": nt.AMBIENTE_GERADOR,
    "tpAmb": nt.TIPO_AMBIENTE,
    "opSimpNac": nt.SIMPLES_NACIONAL,
    "regApTribSN": nt.REGIME_DO_SIMPLES,
    "tribISSQN": nt.TRIBUTACAO_ISSQN,
    "regEspTrib": nt.REGIME_ESPECIAL,
    "tpSusp": nt.SUSPENSAO,
    "tpImunidade": nt.IMUNIDADE,
    "tpBM": nt.BENEFICIO_MUNICIPAL,
    "tpRetISSQN": nt.RETENCAO_ISSQN,
    "tpRetPisCofins": nt.RETENCAO_PIS_COFINS,
}


def _comparavel(texto: str) -> str:
    """Sem os marcadores do município (`'ppBM'`, `'vInfoBM'`, `de 'aliqDifBM' %`), que não estão no XML, sem pontuação
    final e sem acento: o leiaute escreve "Intermediario"."""
    texto = unicodedata.normalize("NFD", re.sub(r"(de )?'\w+'|%", "", texto))
    return " ".join(re.sub(r"[\u0300-\u036f]", "", texto).split()).rstrip(" ;.")


@pytest.fixture(scope="module")
def leiaute() -> dict[str, str]:
    """A linha do Anexo I que define cada campo (a primeira que o cita; as outras são regras de negócio)."""
    textos: dict[str, str] = {}
    for celulas in _linhas_da_planilha(ANEXO_I):
        for campo in TABELAS:
            if campo in celulas:
                textos.setdefault(campo, "\n".join(celulas))
    return textos


def _linhas_da_planilha(caminho: Path) -> list[list[str]]:
    """O texto de cada linha de cada aba do `.xlsx`, lido do próprio XML do pacote."""
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(caminho) as pacote:
        comuns = [
            "".join(t.text or "" for t in item.iter(f"{ns}t"))
            for item in etree.fromstring(pacote.read("xl/sharedStrings.xml"))
        ]
        abas = [
            etree.fromstring(pacote.read(nome))
            for nome in sorted(pacote.namelist())
            if nome.startswith("xl/worksheets/sheet")
        ]
    return [
        [
            comuns[int(celula.findtext(f"{ns}v") or 0)].strip()
            for celula in linha
            if celula.get("t") == "s"
        ]
        for aba in abas
        for linha in aba.iter(f"{ns}row")
    ]


@pytest.mark.parametrize("campo", TABELAS)
def test_descricao_e_a_do_anexo_i(leiaute, campo) -> None:
    opcoes: dict[str, str] = {}
    for codigo, descricao in re.findall(
        r"^\s*(\d+)\s*[-\u2013]\s*([^\W\d].+)$", leiaute[campo], re.M
    ):
        # Depois da lista, a mesma célula pode numerar observações: vale a primeira ocorrência.
        opcoes.setdefault(codigo, _comparavel(descricao))
    assert {c: _comparavel(d) for c, d in TABELAS[campo].items()} == opcoes


CAMPO_NO_XML = {
    "cStat": XML,
    "tpEmit": XML,
    "ambGer": XML,
    "tpAmb": XML,
    "opSimpNac": XML,
    "regApTribSN": XML,
    "tribISSQN": XML,
    "regEspTrib": XML,
    "tpRetISSQN": XML,
    "tpSusp": XML,
    "tpBM": XML,
    "tpImunidade": PRE,
    "tpRetPisCofins": PRE,
    "finNFSe": PRE,
}


@pytest.mark.parametrize(
    ("campo", "codigo"),
    [
        (campo, codigo)
        for campo, tabela in TABELAS.items()
        for codigo in tabela
        # Não incidência troca o quadro do ISSQN inteiro pela mensagem da NT (nota 4).
        if (campo, codigo) != ("tribISSQN", "4")
    ],
)
def test_todo_codigo_do_leiaute_sai_com_a_descricao(campo, codigo) -> None:
    texto = _texto(_trocar(CAMPO_NO_XML[campo], campo, codigo))
    assert TABELAS[campo][codigo] in texto


@pytest.mark.parametrize("campo", sorted(set(TABELAS) - {"tpAmb"}))
def test_codigo_sem_descricao_sai_com_o_codigo(campo) -> None:
    texto = _texto(_trocar(CAMPO_NO_XML[campo], campo, "88"))
    assert re.search(r"(?<![\d,./-])88(?![\d,./-])", texto)
    assert not any(d in texto for d in TABELAS[campo].values() if len(d) > 12)


def test_formatos_brasileiros_no_pdf() -> None:
    xml = _trocar(_trocar(XML, "vServ", "1234567.8"), "vLiq", "1234566.5")
    texto = _texto(xml)
    for trecho in (
        "1.234.567,80",
        "1.234.566,50",
        "25/11/2026 13:12:43",
        "25/11/2026 13:12:40",
        "11.222.333/0001-81",
        "111.444.777-35",
        "(11) 3333-4444",
        "(11) 95555-4444",
        "3550308 / 01.001-000",
        "06.01.01",
        "1.2602.11.00",
        "5,00%",
    ):
        assert trecho in texto, trecho
    assert "2026-11-25" not in texto


def test_cnpj_alfanumerico_formatado_e_nif_como_veio() -> None:
    alfa = XML.replace("<CNPJ>11222333000181</CNPJ>", "<CNPJ>12ABC34501DE35</CNPJ>")
    assert "12.ABC.345/01DE-35" in _texto(alfa)
    # Um NIF de onze dígitos não é CPF.
    nif = XML.replace("<CPF>11144477735</CPF>", "<NIF>11144477735</NIF>")
    assert nif != XML
    texto = _texto(nif)
    assert "11144477735" in texto and "111.444.777-35" not in texto


@pytest.mark.parametrize(
    ("funcao", "valor", "esperado"),
    [
        (nt.data, "2026-11-25", "25/11/2026"),
        (nt.data, "2026-11", "2026-11"),
        (nt.data, "", ""),
        (nt.data_hora, "2026-11-25T13:12:43-03:00", "25/11/2026 13:12:43"),
        (nt.data_hora, "ontem", "ontem"),
        (nt.documento, "11222333000181", "11.222.333/0001-81"),
        (nt.documento, "11144477735", "111.444.777-35"),
        (nt.cep, "1001000", "1001000"),
        (nt.tributacao_nacional, "0601", "0601"),
        (nt.nbs, "12602", "12602"),
        (nt.telefone, "33334444", "33334444"),
        (nt.telefone, "551133334444", "551133334444"),
        (nt.percentual, "5", "5,00%"),
        (nt.percentual, "0.125", "0,125%"),
        (nt.percentual, "", ""),
        (nt.percentual, "n/d", "n/d"),
        (nt.percentual, "NaN", "NaN"),
        (nt.percentual, "Infinity", "Infinity"),
    ],
)
def test_mascara_so_no_formato_esperado(funcao, valor, esperado) -> None:
    assert funcao(valor) == esperado
