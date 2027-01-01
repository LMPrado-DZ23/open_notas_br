"""DANFSe com descrição no lugar do código e no formato brasileiro (NT 008 v1.03.01, item 2.4.5).

As tabelas são conferidas com o Anexo I da NFS-e nacional v1.02 guardado em `sources/`, linha a linha.
"""

from __future__ import annotations

import re
import unicodedata
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from app.danfe import ErroRepresentacao
from app.danfse import apresentacao as nt
from app.danfse.parser import parse_danfse
from app.danfse.render import gerar_danfse
from lxml import etree
from pypdf import PdfReader

from tests.impressos_comum import descricao_impressa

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


def _com_moeda(valor: str) -> str:
    return valor if valor == "-" else f"R$ {valor}"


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
    if campo == "tpSusp":
        # A NT 008 v1.03.01 dá o texto deste campo por extenso (2.4.5, página 19), sem o "do ISSQN" do Anexo I.
        opcoes = {
            c: d.replace("Exigibilidade do ISSQN", "Exigibilidade") for c, d in opcoes.items()
        }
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
    assert descricao_impressa(texto, TABELAS[campo][codigo])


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


FEDERAL = "<vRetCSLL>1.90</vRetCSLL>", "<vPis>1.24</vPis>", "<vCofins>5.70</vCofins>"


@pytest.mark.parametrize("codigo", ["", *nt.RETENCAO_PIS_COFINS])
def test_contribuicoes_retidas_e_debito_proprio_pelo_tp_ret_pis_cofins(codigo) -> None:
    """NT 008 v1.03.01, 2.4.5, página 20: só o 1 soma PIS e COFINS e zera o débito próprio; "nos demais casos", cada campo
    sai com o valor informado."""
    assert all(campo in PRE for campo in FEDERAL)
    xml = _trocar(PRE, "tpRetPisCofins", codigo)
    if not codigo:
        xml = xml.replace("<tpRetPisCofins></tpRetPisCofins>", "")
    retidas, pis, cofins = ("8,84", "0,00", "0,00") if codigo == "1" else ("1,90", "1,24", "5,70")
    texto = _texto(xml)
    assert f"Contribuições Sociais - Retidas R$ {retidas}" in texto
    assert f"PIS - Débito Apuração Própria R$ {pis}" in texto
    assert f"COFINS - Débito Apuração Própria R$ {cofins}" in texto
    descricao = nt.RETENCAO_PIS_COFINS.get(codigo, "-")
    assert f"Descrição Contrib. Sociais - Retidas {descricao}" in texto


@pytest.mark.parametrize(
    ("presentes", "soma"),
    [((0,), "1,90"), ((1, 2), "6,94"), ((), "-")],
    ids=["csll", "sem-csll", "nada"],
)
def test_retidos_somam_so_o_que_o_xml_informa(presentes, soma) -> None:
    xml = _trocar(PRE, "tpRetPisCofins", "1")
    for i, campo in enumerate(FEDERAL):
        if i not in presentes:
            xml = xml.replace(campo, "")
    assert f"Contribuições Sociais - Retidas {_com_moeda(soma)}" in _texto(xml)


INFORMADO = "<vAjusteBC><vAjusteBCISSQN>5.00</vAjusteBCISSQN></vAjusteBC>"
CALCULADO = "<vCalcAjusteBCISSQN>5.00</vCalcAjusteBCISSQN>"
IBS_CBS = "<vCalcAjusteBCIBSCBS>7.00</vCalcAjusteBCIBSCBS>"


def _com_ajustes(*, informado: str = "", calculado: str = "", ibs_cbs: str = "") -> str:
    assert INFORMADO in XML and CALCULADO in XML and "vCalcAjusteBCIBSCBS" not in XML
    xml = XML.replace(INFORMADO, informado).replace(CALCULADO, calculado)
    return re.sub(
        r"(<IBSCBS>.*?<valores>\s*<vBC>[^<]*</vBC>)", rf"\g<1>{ibs_cbs}", xml, count=1, flags=re.S
    )


@pytest.mark.parametrize(
    ("ajustes", "total"),
    [
        ({"informado": INFORMADO, "calculado": CALCULADO.replace("5.00", "3.10")}, "8,10"),
        (
            {
                "informado": INFORMADO,
                "calculado": CALCULADO.replace("5.00", "3.10"),
                "ibs_cbs": IBS_CBS,
            },
            "8,10",
        ),
        ({"informado": INFORMADO}, "5,00"),
        ({"calculado": CALCULADO.replace("5.00", "3.10")}, "3,10"),
        ({"calculado": CALCULADO.replace("5.00", "3.10"), "ibs_cbs": IBS_CBS}, "3,10"),
        ({"ibs_cbs": IBS_CBS}, "-"),
        ({}, "-"),
        ({"informado": INFORMADO.replace("5.00", "0.00")}, "0,00"),
    ],
    ids=[
        "informado-e-calculado",
        "os-tres",
        "so-informado",
        "so-calculado",
        "calculado-e-ibs-cbs",
        "so-ibs-cbs",
        "nenhum",
        "zero",
    ],
)
def test_total_de_ajustes_soma_so_as_parcelas_do_issqn(ajustes, total) -> None:
    """NT 008 v1.03.01, 2.4.5, página 20: `vAjusteBCISSQN` + `vCalcAjusteBCISSQN`; o ajuste do IBS/CBS não entra."""
    xml = _com_ajustes(**ajustes)
    assert ("vCalcAjusteBCIBSCBS" in xml) is ("ibs_cbs" in ajustes)
    esperado = f"Total de Ajustes (Deduções/Reduções) {_com_moeda(total)} "
    # Sem valor nenhum na linha, a NT 008 (nota 6) a deixa suprimir.
    assert esperado in _texto(xml) or (total == "-" and "Total de Ajustes" in _texto(xml))


@pytest.mark.parametrize("campo", ["vAjusteBCISSQN", "vCalcAjusteBCISSQN"])
def test_ajuste_ilegivel_nao_vira_soma_errada(campo) -> None:
    with pytest.raises(ErroRepresentacao, match=f"{campo} ausente ou inválido no XML"):
        parse_danfse(_trocar(XML, campo, "1E+1000"))


def test_parcela_ilegivel_nao_vira_soma_errada() -> None:
    xml = _trocar(_trocar(PRE, "tpRetPisCofins", "1"), "vPis", "1E+1000")
    with pytest.raises(ErroRepresentacao, match="vPis ausente ou inválido no XML"):
        parse_danfse(xml)


def test_aliquota_do_simples_no_lugar_dos_totais_aproximados() -> None:
    """NT 008 v1.03.01, nota 12: os totais em valor ou percentual, "ou" a alíquota no Simples Nacional."""
    xml = re.sub(r"<vTotTrib>.*?</vTotTrib>", "<pTotTribSN>6.00</pTotTribSN>", XML, flags=re.S)
    assert xml != XML
    texto = _texto(xml)
    assert "Alíquota no Simples Nacional: 6,00%" in texto
    assert "Lei nº 12.741/2012" not in texto
    assert "Alíquota no Simples Nacional" not in _texto(XML)


def test_operacao_nao_sujeita_ao_issqn_sai_so_com_a_frase_da_nota_4() -> None:
    texto = _texto(_trocar(XML, "tribISSQN", "4"))
    assert texto.count("TRIBUTAÇÃO MUNICIPAL (ISSQN)") == 1
    assert (
        "TRIBUTAÇÃO MUNICIPAL (ISSQN) - OPERAÇÃO NÃO SUJEITA AO ISSQN TRIBUTAÇÃO FEDERAL" in texto
    )
    assert "Base de cálculo" not in texto.split("TRIBUTAÇÃO FEDERAL")[0]


# --------------------------------------------------------------------------- PIS e COFINS por competência

LINHA_PIS_COFINS = (
    "PIS - Débito Apuração Própria",
    "COFINS - Débito Apuração Própria",
    "Descrição Contrib. Sociais - Retidas",
)
#: Os campos do XML que as três células imprimem.
CAMPOS_PIS_COFINS = ("vPis", "vCofins", "tpRetPisCofins")


@pytest.mark.parametrize(
    ("competencia", "informa", "sai"),
    [
        ("2026-12-31", CAMPOS_PIS_COFINS, True),
        ("2026-12-31", (), True),
        ("2027-01-01", CAMPOS_PIS_COFINS, True),
        ("2027-01-01", ("vPis",), True),
        ("2027-01-01", ("vCofins",), True),
        ("2027-01-01", ("tpRetPisCofins",), True),
        ("2027-01-01", (), False),
        ("2027-02-28", CAMPOS_PIS_COFINS, True),
        ("2027-02-28", (), False),
        ("2027-03-01", CAMPOS_PIS_COFINS, False),
        ("2027-03-01", (), False),
        ("ilegível", (), True),
    ],
)
def test_linha_do_pis_e_da_cofins_segue_a_competencia(competencia, informa, sai) -> None:
    """NT 008 v1.03.01, 2.4.5, nota 7: até a competência de 2026. Em 01 e 02/2027 o devido (comunicado de 23/12/2026) não se
    esconde."""
    xml = _trocar(PRE, "dCompet", competencia)
    for campo in CAMPOS_PIS_COFINS:
        assert f"<{campo}>" in xml
        if campo not in informa:
            xml = re.sub(rf"<{campo}>[^<]*</{campo}>", "", xml)
    texto = _texto(xml)
    assert [rotulo in texto for rotulo in LINHA_PIS_COFINS] == [sai] * 3
    # A nota 7 não vale para as outras células da linha.
    for rotulo in (
        "IRRF",
        "Contribuição Previdenciária - Retida",
        "Contribuições Sociais - Retidas",
    ):
        assert rotulo in texto


def test_sem_a_linha_do_pis_o_total_retido_continua_o_mesmo() -> None:
    """`tpRetPisCofins` 1 soma as três contribuições na célula que fica (NT 008 v1.03.01, 2.4.5, página 20)."""
    depois = parse_danfse(_trocar(_trocar(PRE, "dCompet", "2027-03-01"), "tpRetPisCofins", "1"))
    antes = parse_danfse(_trocar(PRE, "tpRetPisCofins", "1"))
    assert depois.federal.contribuicoes_retidas == antes.federal.contribuicoes_retidas != ""
    assert (antes.federal.imprime_pis_cofins, depois.federal.imprime_pis_cofins) == (True, False)
