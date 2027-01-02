"""Montador dirigido pelo XSD (`app.nfe.leiaute`): o modelo vem do leiaute 4.00, não de lista escrita à mão."""

from __future__ import annotations

import re
from decimal import Decimal

import pytest
from app.nfe import leiaute
from app.nfe.leiaute import Elemento, Grupo, TipoSimples
from lxml import etree

NS = "{http://www.portalfiscal.inf.br/nfe}"


def _nomes(caminho: str) -> list[str]:
    return [f.nome for f in leiaute.filhos(leiaute.elemento(caminho).conteudo)]


# ------------------------------------------------------------------ modelo lido do XSD


def test_ordem_do_icms10_vem_do_xsd():
    assert _nomes("det/imposto/ICMS/ICMS10")[:8] == [
        "orig",
        "CST",
        "modBC",
        "vBC",
        "pICMS",
        "vICMS",
        "vBCFCP",
        "pFCP",
    ]


def test_enumeracoes_de_cst_por_grupo():
    assert leiaute.enumeracao("det/imposto/ICMS/ICMS40/CST") == {"40", "41", "50"}
    assert leiaute.enumeracao("det/imposto/ICMS/ICMSSN102/CSOSN") == {"102", "103", "300", "400"}
    assert leiaute.enumeracao("det/imposto/PIS/PISQtde/CST") == {"03"}


def test_enumeracao_vazia_para_grupo_e_para_tipo_sem_enumeracao():
    assert leiaute.enumeracao("det/imposto/ICMS") == frozenset()
    assert leiaute.enumeracao("det/prod/xProd") == frozenset()


def test_caminho_inexistente():
    with pytest.raises(KeyError, match="ICMS99"):
        leiaute.elemento("det/imposto/ICMS/ICMS99")


def test_raiz_tem_atributos_e_tipos_simples_com_tamanho():
    raiz = leiaute.elemento("")
    assert set(raiz.atributos) == {"versao", "Id"}
    x_nome = leiaute.elemento("emit/xNome").simples
    assert x_nome is not None and x_nome.tamanho_minimo == 2 and x_nome.tamanho_maximo == 60


def test_filhos_de_elemento_simples_e_vazio():
    assert list(leiaute.filhos(None)) == []


# ------------------------------------------------------------------ tipo simples e formatação


def test_tipo_simples_confere_enumeracao_tamanho_e_padrao():
    tipo = TipoSimples("T", frozenset({"ab", "abcd", "x"}), ((re.compile("a.*"),),), 2, 3)
    assert not tipo.aceita("zz")  # fora da enumeração
    assert not tipo.aceita("x")  # curto
    assert not tipo.aceita("abcd")  # longo
    assert tipo.aceita("ab")
    assert not TipoSimples("P", None, ((re.compile("a"),),), None, None).aceita("b")


@pytest.mark.parametrize(
    ("valor", "caminho", "esperado"),
    [
        (Decimal("4.0000"), "det/imposto/ICMSUFDest/pICMSInter", "4.00"),
        (Decimal("17.0000"), "det/imposto/ICMS/ICMS00/pICMS", "17.0000"),
        (Decimal("0.00"), "det/imposto/ICMS/ICMS00/vBC", "0.00"),
        (Decimal("12.3456"), "det/imposto/ICMS/ICMS15/pRedAdRem", None),
        (Decimal("0.00"), "total/ISSQNtot/vBC", None),
        ("SEM GTIN", "det/prod/cEAN", "SEM GTIN"),
        ("1", "det/imposto/ICMS/ICMS00/CST", None),
    ],
)
def test_formatar_sem_arredondar(valor, caminho, esperado):
    simples = leiaute.elemento(caminho).simples
    assert simples is not None
    assert leiaute.formatar(valor, simples) == esperado


# ------------------------------------------------------------------ conferência


def _icms00(**extra) -> dict:
    return {
        "orig": "0",
        "CST": "00",
        "modBC": "3",
        "vBC": Decimal("100.00"),
        "pICMS": Decimal("17.0000"),
        "vICMS": Decimal("17.00"),
        **extra,
    }


def test_grupo_completo_nao_diverge():
    assert leiaute.conferir(leiaute.elemento("det/imposto/ICMS/ICMS00"), _icms00()) == []


def test_sequencia_opcional_e_tudo_ou_nada():
    divergencias = leiaute.conferir(
        leiaute.elemento("det/imposto/ICMS/ICMS00"), _icms00(pFCP=Decimal("2.0000")), onde="ICMS00"
    )
    assert [(d.caminho, d.problema) for d in divergencias] == [("ICMS00/vFCP", "ausente")]


def test_tag_desconhecida_atributo_desconhecido_e_formato():
    divergencias = leiaute.conferir(
        leiaute.elemento("det/imposto/ICMS/ICMS00"),
        {**_icms00(CST="99"), "xx": "1", "@nItem": "1"},
    )
    problemas = {(d.caminho, d.problema) for d in divergencias}
    assert ("xx", "desconhecido") in problemas
    assert ("/@nItem", "desconhecido") in problemas
    assert ("CST", "formato") in problemas


def test_grupo_onde_se_espera_texto_e_texto_onde_se_espera_grupo():
    divergencias = leiaute.conferir(
        leiaute.elemento("det/imposto"),
        {"vTotTrib": {"x": "1"}, "ICMS": "texto"},
    )
    assert {(d.caminho, d.problema) for d in divergencias} == {
        ("vTotTrib", "formato"),
        ("ICMS", "formato"),
    }


def test_repeticao_acima_do_maximo_e_lista_vazia():
    excesso = leiaute.conferir(
        leiaute.elemento("transp"),
        {"modFrete": "0", "reboque": [{"placa": "ABC1234"}] * 6},
    )
    assert any(d.problema == "excesso" for d in excesso)
    vazia = leiaute.conferir(leiaute.elemento("pag"), {"detPag": []})
    assert [(d.caminho, d.problema) for d in vazia] == [("detPag", "ausente")]


def test_ocorrencias_repetidas_numeradas():
    divergencias = leiaute.conferir(
        leiaute.elemento("pag"),
        {"detPag": [{"tPag": "01", "vPag": Decimal("1.00")}, {"tPag": "01"}]},
    )
    assert [(d.caminho, d.problema) for d in divergencias] == [("detPag[2]/vPag", "ausente")]


def test_escolha_com_duas_alternativas_e_conflito():
    divergencias = leiaute.conferir(
        leiaute.elemento("det/imposto/PIS"),
        {"PISNT": {"CST": "07"}, "PISAliq": {"CST": "01"}},
        onde="PIS",
    )
    assert divergencias[0].problema == "conflito"
    assert "PISNT" in divergencias[0].detalhe


def test_conflito_entre_grupos_e_tag_solta_diz_os_nomes_de_cada_alternativa():
    dados = {"ICMS": {}, "ISSQN": {}}
    (divergencia,) = leiaute.conferir(leiaute.elemento("det/imposto"), dados)
    assert divergencia.problema == "conflito"
    assert divergencia.detalhe.endswith("ICMS | IPI | II; IPI | ISSQN")


def test_escolha_obrigatoria_ausente_e_raiz():
    divergencias = leiaute.conferir(leiaute.elemento("det/imposto/PIS"), {})
    assert [(d.caminho, d.problema) for d in divergencias] == [("/", "ausente")]


def test_escolha_com_alternativa_opcional_pode_ficar_vazia():
    # `gIBSCBSMono`: a escolha entre `gIBSMonoAdRem` e `gIBSMonoAdValorem` aceita os dois ausentes.
    mono = leiaute.elemento("det/imposto/IBSCBS/gIBSCBSMono")
    dados = {"vTotIBSMonoItem": Decimal("0.00"), "vTotCBSMonoItem": Decimal("0.00")}
    assert leiaute.conferir(mono, dados) == []


def test_tag_repetida_em_duas_alternativas_escolhe_a_que_cobre_tudo():
    imposto = {
        "ICMS": {"ICMS00": _icms00()},
        "IPI": {"cEnq": "999", "IPINT": {"CST": "53"}},
        "II": {
            "vBC": Decimal("1.00"),
            "vDespAdu": Decimal("0.00"),
            "vII": Decimal("0.00"),
            "vIOF": Decimal("0.00"),
        },
    }
    assert leiaute.conferir(leiaute.elemento("det/imposto"), imposto) == []
    pai = etree.Element("raiz")
    leiaute.montar(pai, leiaute.elemento("det/imposto"), imposto, ns=NS)
    assert [etree.QName(e).localname for e in pai[0]] == ["ICMS", "IPI", "II"]


def test_pode_ficar_vazio_cobre_os_quatro_casos():
    folha = Elemento("a", 0, 1, None, None)
    obrigatoria = Elemento("b", 1, 1, None, None)
    assert leiaute._pode_ficar_vazio(folha)
    assert leiaute._pode_ficar_vazio(Grupo(False, 0, 1, (obrigatoria,)))
    assert leiaute._pode_ficar_vazio(Grupo(True, 1, 1, (obrigatoria, folha)))
    assert not leiaute._pode_ficar_vazio(Grupo(True, 1, 1, (obrigatoria,)))
    assert not leiaute._pode_ficar_vazio(Grupo(False, 1, 1, (folha, obrigatoria)))


# ------------------------------------------------------------------ montagem


def test_montar_na_ordem_do_xsd_com_atributo():
    pai = etree.Element("raiz")
    dados = {"@nItem": "1", "infAdProd": "texto", "imposto": {"ICMS": {"ICMS00": _icms00()}}}
    det = leiaute.montar(pai, leiaute.elemento("det"), dados, ns=NS)
    assert det.get("nItem") == "1"
    assert [etree.QName(e).localname for e in det] == ["imposto", "infAdProd"]
    icms = det.find(f"{NS}imposto/{NS}ICMS/{NS}ICMS00")
    assert icms is not None and icms.findtext(f"{NS}pICMS") == "17.0000"


# ------------------------------------------------------------------ escolha de grupo pelo código


def test_folha_numerica_com_texto_e_sem_unidade():
    divergencias = leiaute.conferir(
        leiaute.elemento("det/imposto/ICMS/ICMS00"), _icms00(vBC="100.00")
    )
    assert [(d.caminho, d.problema) for d in divergencias] == [("vBC", "unidade")]
    achados = leiaute.sem_unidade(
        leiaute.elemento("total"),
        {
            "ICMSTot": {"vBC": "1.00", "vICMS": Decimal("0.00")},
            "naoexiste": "1",
            "IBSCBSTot": {"gIBS": [{"vIBS": "2"}]},
        },
    )
    assert achados == ["ICMSTot/vBC", "IBSCBSTot/gIBS/vIBS"]


def test_atributo_conhecido_e_elemento_simples():
    assert leiaute.conferir(leiaute.elemento("det"), {"@nItem": "1", "prod": {}})[0].caminho == (
        "prod/cProd"
    )
    assert leiaute.conferir(leiaute.elemento("ide/natOp"), {}) == []
    pai = etree.Element("raiz")
    assert leiaute.montar(pai, leiaute.elemento("ide/natOp"), {}, ns=NS).text is None


@pytest.mark.parametrize(
    ("codigo", "tags", "grupo"),
    [
        ("10", ("orig", "CST"), "ICMS10"),
        ("10", ("UFST",), "ICMSPart"),
        ("41", ("orig",), "ICMS40"),
        ("41", ("vBCSTDest",), "ICMSST"),
        ("10", ("naoexiste",), "ICMS10"),
        ("99", (), None),
    ],
)
def test_escolher_grupo_pelo_codigo_e_pelas_tags(codigo, tags, grupo):
    nome, _ = leiaute.escolher_grupo("det/imposto/ICMS", "CST", codigo, tags)
    assert nome == grupo


def test_montar_sem_conferir_escreve_o_valor_fora_do_tipo_como_veio():
    pai = etree.Element("raiz")
    dest = leiaute.montar(pai, leiaute.elemento("dest"), {"CPF": "123", "xNome": "X"}, ns=NS)
    assert dest.findtext(f"{NS}CPF") == "123"  # o XSD oficial recusa depois, não o montador
