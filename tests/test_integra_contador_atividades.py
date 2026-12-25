"""Cada `idAtividade` do PGDAS-D na conferência: anexo, tributos e valor, com conta feita à mão.

PA 10/2026, RBT12 300.000,00 (2ª faixa) e receita de 10.000,00. Alíquota efetiva da 2ª faixa, art. 18, §1º-A:

| Anexo | Conta | Efetiva | DAS |
|---|---|---|---|
| I | 7,30% - 5.940 / 300.000 | 5,32% | 532,00 |
| II | 7,80% - 5.940 / 300.000 | 5,82% | 582,00 |
| III | 11,20% - 9.360 / 300.000 | 8,08% | 808,00 |
| IV | 9,00% - 8.100 / 300.000 | 6,30% | 630,00 |
| V | 18,00% - 4.500 / 300.000 | 16,50% | 1.650,00 |

Cada tributo é o DAS x a repartição da 2ª faixa (LC 123/2006, Anexos I a V), arredondado ao centavo. O que sai e o que
vem de outro anexo é do manual do PGDAS-D (p. 64 a 67) e da Res. CGSN 140/2018, art. 25.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

import pytest
from app.integra_contador import conferencia_simples
from app.integra_contador.pgdasd import CODIGO_DO_TRIBUTO, ConferenciaNaoSuportada, Declaracao
from app.tributario.simples import ErroSimples, SimplesInvalido
from app.tributario.simples_apuracao import apurar

from tests.simples_comum import apuracao, estabelecimento, parcela, q, serie

ANEXO_I = {
    "IRPJ": "29.26",
    "CSLL": "18.62",
    "Cofins": "67.78",
    "PIS/Pasep": "14.68",
    "CPP": "220.78",
    "ICMS": "180.88",
}
ANEXO_II = {
    "IRPJ": "32.01",
    "CSLL": "20.37",
    "Cofins": "66.99",
    "PIS/Pasep": "14.49",
    "CPP": "218.25",
    "IPI": "43.65",
    "ICMS": "186.24",
}
ANEXO_III = {
    "IRPJ": "32.32",
    "CSLL": "28.28",
    "Cofins": "113.52",
    "PIS/Pasep": "24.64",
    "CPP": "350.67",
    "ISS": "258.56",
}
ANEXO_IV = {
    "IRPJ": "124.74",
    "CSLL": "95.76",
    "Cofins": "129.47",
    "PIS/Pasep": "28.04",
    "ISS": "252.00",
}
ANEXO_V = {
    "IRPJ": "379.50",
    "CSLL": "247.50",
    "Cofins": "232.65",
    "PIS/Pasep": "50.33",
    "CPP": "459.53",
    "ISS": "280.50",
}


def _sem(valores: dict[str, str], nome: str) -> dict[str, str]:
    return {tributo: valor for tributo, valor in valores.items() if tributo != nome}


SEM_ISS = _sem(ANEXO_III, "ISS")
#: Transporte e comunicação: Anexo III sem o ISS, com o ICMS do Anexo I (10.000 x 5,32% x 34%).
COM_ICMS = {**SEM_ISS, "ICMS": "180.88"}
#: IPI e ISS: Anexo II sem o ICMS, com o ISS do Anexo III (10.000 x 8,08% x 32%).
IPI_ISS = {**_sem(ANEXO_II, "ICMS"), "ISS": "258.56"}

#: (idAtividade, anexo) -> valor por tributo.
CALCULADAS: dict[tuple[int, str], dict[str, str]] = {
    (1, "I"): ANEXO_I,
    (4, "II"): ANEXO_II,
    (7, "III"): SEM_ISS,
    (9, "III"): SEM_ISS,
    **{(i, "III"): ANEXO_III for i in (10, 11, 13, 14, 19, 20, 25, 26)},
    **{(i, "V"): ANEXO_V for i in (10, 11)},
    **{(i, "IV"): ANEXO_IV for i in (16, 17, 22, 23)},
    **{(i, "III"): SEM_ISS for i in (12, 15, 21, 27)},
    (12, "V"): _sem(ANEXO_V, "ISS"),
    **{(i, "IV"): _sem(ANEXO_IV, "ISS") for i in (18, 24)},
    **{(i, "III"): COM_ICMS for i in (34, 36)},
    **{(i, "III"): SEM_ISS for i in (35, 37)},
    **{(i, "II"): IPI_ISS for i in (40, 41)},
    (42, "II"): _sem(ANEXO_II, "ICMS"),
}
#: A conferência responde que não confere: a fonte exige um dado que não vem no pedido. Com a qualificação, as atividades
#: 2 e 5 conferem (`test_integra_contador_qualificacao.py`).
EXTERIOR = {
    3: "I",
    6: "II",
    8: "III",
    28: "III",
    29: "V",
    30: "III",
    31: "IV",
    32: "III",
    33: "IV",
    38: "III",
    39: "III",
    43: "II",
}
SEM_QUALIFICACAO = {2: "I", 5: "II"}


def _declaracao(atividade: int, valor: str, **receita: Any) -> Declaracao:
    return Declaracao.model_validate(
        {
            "receitaPaCompetenciaInterno": valor,
            "receitaPaCompetenciaExterno": "0.00",
            "estabelecimentos": [
                {
                    "cnpjCompleto": "11222333000181",
                    "atividades": [
                        {
                            "idAtividade": atividade,
                            "valorAtividade": valor,
                            "receitasAtividade": [{"valor": valor, **receita}],
                        }
                    ],
                }
            ],
        }
    )


def _conferir(
    atividade: int,
    anexo: str,
    *,
    pa: int = 202610,
    rbt12: str = "300000.00",
    valor: str = "10000.00",
    **receita: Any,
) -> dict[str, str]:
    codigos = {codigo: nome for nome, codigo in CODIGO_DO_TRIBUTO.items()}
    valores = conferencia_simples.valores_devidos(
        pa=pa,
        declaracao=_declaracao(atividade, valor, **receita),
        sublimite_excedido=False,
        rbt12=Decimal(rbt12),
        anexos={atividade: anexo},  # type: ignore[dict-item]
    )
    return {codigos[devido.codigoTributo]: str(devido.valor) for devido in valores}


@pytest.mark.parametrize(("atividade", "anexo"), CALCULADAS)
def test_valor_de_cada_atividade_calculado_a_mao(atividade: int, anexo: str) -> None:
    assert _conferir(atividade, anexo) == CALCULADAS[(atividade, anexo)]


@pytest.mark.parametrize(("atividade", "anexo"), EXTERIOR.items())
def test_exterior_nao_confere(atividade: int, anexo: str) -> None:
    """A exportação usa RBT12 própria do mercado externo (manual, exemplo 6), que o pedido não traz."""
    with pytest.raises(ConferenciaNaoSuportada) as erro:
        _conferir(atividade, anexo)
    assert erro.value.motivo == "RECEITA_EXTERNA"


@pytest.mark.parametrize(("atividade", "anexo"), SEM_QUALIFICACAO.items())
def test_com_substituicao_ou_monofasica_nao_confere(atividade: int, anexo: str) -> None:
    """Pode sair ICMS, PIS ou Cofins, conforme a qualificação de cada um (manual, p. 26): não há o que supor."""
    with pytest.raises(ErroSimples) as erro:
        _conferir(atividade, anexo)
    assert erro.value.codigo == "SIMPLES_ST_NAO_SUPORTADA"


# ------------------------------------------------------------------------------ anexo informado por quem declara

#: Anexo que não é o da atividade, para cada uma delas.
TROCADOS = [
    (atividade, outro)
    for atividade in sorted({i for i, _ in CALCULADAS})
    for outro in ("I", "II", "III", "IV", "V")
    if (atividade, outro) not in CALCULADAS
]


@pytest.mark.parametrize(("atividade", "outro"), TROCADOS)
def test_anexo_que_nao_e_o_da_atividade_nao_confere(atividade: int, outro: str) -> None:
    with pytest.raises(ConferenciaNaoSuportada) as erro:
        _conferir(atividade, outro)
    assert erro.value.motivo == "ANEXO_DIVERGENTE"


# ------------------------------------------------------------------------------ ISS acima do teto e 6ª faixa


@pytest.mark.parametrize("atividade", [7, 9, 12, 15, 21, 27, 34, 35, 36, 37])
def test_excedente_do_iss_com_o_iss_fora_do_das_nao_confere(atividade: int) -> None:
    """RBT12 2.100.000: o ISS do Anexo III passa de 5%, e nenhuma fonte mostra para onde vai o excedente quando o ISS
    não está no DAS (ADR 0044, decisão 3). Abaixo do teto a mesma atividade confere."""
    with pytest.raises(ConferenciaNaoSuportada) as erro:
        _conferir(atividade, "III", rbt12="2100000.00")
    assert erro.value.motivo == "ISS_EXCEDENTE_FORA_DO_DAS"
    assert _conferir(atividade, "III", rbt12="1800000.00")


@pytest.mark.parametrize("atividade", [18, 24])
def test_excedente_do_iss_retido_no_anexo_iv_nao_confere(atividade: int) -> None:
    with pytest.raises(ConferenciaNaoSuportada) as erro:
        _conferir(atividade, "IV", rbt12="2500000.00")
    assert erro.value.motivo == "ISS_EXCEDENTE_FORA_DO_DAS"


@pytest.mark.parametrize("atividade", [40, 41])
def test_ipi_e_iss_com_iss_acima_do_teto_nao_confere(atividade: int) -> None:
    with pytest.raises(ErroSimples) as erro:
        _conferir(atividade, "II", rbt12="2100000.00")
    assert erro.value.codigo == "SIMPLES_ISS_EXCEDENTE_IPI_E_ISS"


# ------------------------------------------------------------------------------ uma regra só com a apuração


def _da_apuracao(atividade: str, quals: tuple[Any, ...], rbt12: int, folha: int) -> dict[str, str]:
    """A apuração completa, com histórico: 12 meses de 2025 somando a RBT12."""
    historico = serie("2025-12", [rbt12 // 12] * 12, folhas=[folha] * 12)
    resultado = apurar(
        apuracao("2026-01", historico, estabelecimento(parcela(atividade, "7777.77", *quals)))
    )
    return {t.tributo: str(t.devido) for t in resultado.total_por_tributo if t.devido > 0}


EQUIVALENTES = {
    (1, "I"): ("revenda", ()),
    (4, "II"): ("industria", ()),
    (7, "III"): ("locacao_bens_moveis", ()),
    (9, "III"): ("escritorio_contabil_iss_fixo", ()),
    (11, "III"): ("servico_fator_r", ()),
    (11, "V"): ("servico_fator_r", ()),
    (12, "V"): ("servico_fator_r", (q("ISS", "retencao"),)),
    (14, "III"): ("servico_anexo_iii", ()),
    (15, "III"): ("servico_anexo_iii", (q("ISS", "retencao"),)),
    (17, "IV"): ("servico_anexo_iv", ()),
    (18, "IV"): ("servico_anexo_iv", (q("ISS", "retencao"),)),
    (34, "III"): ("transporte_intermunicipal", ()),
    (35, "III"): ("transporte_intermunicipal", (q("ICMS", "substituicao_tributaria"),)),
    (36, "III"): ("comunicacao", ()),
    (37, "III"): ("comunicacao", (q("ICMS", "substituicao_tributaria"),)),
    (41, "II"): ("ipi_e_iss", ()),
    (42, "II"): ("ipi_e_iss", (q("ISS", "retencao"),)),
}


@pytest.mark.parametrize("rbt12", [120_000, 660_000, 1_200_000])
@pytest.mark.parametrize(("atividade", "anexo"), EQUIVALENTES)
def test_conferencia_e_apuracao_dao_o_mesmo_valor(atividade: int, anexo: str, rbt12: int) -> None:
    nome, quals = EQUIVALENTES[(atividade, anexo)]
    folha = rbt12 // 24 if anexo == "III" else rbt12 // 240
    assert _conferir(
        atividade, anexo, pa=202601, rbt12=f"{rbt12}.00", valor="7777.77"
    ) == _da_apuracao(nome, quals, rbt12, folha)


# ------------------------------------------------------------------------------ qualificação que repete a atividade


@pytest.mark.parametrize(
    ("atividade", "anexo", "codigo", "tipo"),
    [(15, "III", 1010, 11), (42, "II", 1010, 11), (35, "III", 1007, 8), (37, "III", 1007, 8)],
)
def test_qualificacao_que_repete_a_atividade_nao_muda_o_valor(
    atividade: int, anexo: str, codigo: int, tipo: int
) -> None:
    igual = [{"codigoTributo": codigo, "id": tipo}]
    assert (
        _conferir(atividade, anexo, qualificacoesTributarias=igual)
        == CALCULADAS[(atividade, anexo)]
    )
    for outra in (
        [{"codigoTributo": codigo, "id": 1}],
        [{"codigoTributo": 1001, "id": tipo}],
        [*igual, {"codigoTributo": 1004, "id": 3}],
    ):
        with pytest.raises(ConferenciaNaoSuportada) as erro:
            _conferir(atividade, anexo, qualificacoesTributarias=outra)
        assert erro.value.motivo == "QUALIFICACAO_TRIBUTARIA"


# ------------------------------------------------------------------------------ 2027 e 2033 em diante


@pytest.mark.parametrize("pa", [202703, 203003, 203303])
@pytest.mark.parametrize(("atividade", "anexo"), CALCULADAS)
def test_de_2027_em_diante_nunca_sai_valor(atividade: int, anexo: str, pa: int) -> None:
    """CBS e IBS não têm código no domínio do PGDAS-D; em 2033 acabam o ISS e a atividade com IPI e ISS."""
    with pytest.raises((ConferenciaNaoSuportada, SimplesInvalido)) as erro:
        _conferir(atividade, anexo, pa=pa)
    motivo = getattr(erro.value, "motivo", None) or getattr(erro.value, "codigo", None)
    if pa == 203303 and atividade in (40, 41, 42):
        assert motivo == "SIMPLES_ATIVIDADE_EXTINTA"
    elif pa == 203303 and atividade in (12, 15, 18, 21, 24, 27, 35, 37):
        assert motivo == "SIMPLES_QUALIFICACAO_INCOMPATIVEL"
    else:
        assert motivo == "TRIBUTO_SEM_CODIGO_NO_PGDASD"


@pytest.mark.parametrize("pa", [202703, 202712])
@pytest.mark.parametrize(("anexo", "confere"), [("I", True), ("II", True), ("III", False)])
def test_industria_de_2027_em_diante_vai_ao_anexo_i_ou_ao_ii_com_ipi_mantido(
    anexo: str, confere: bool, pa: int
) -> None:
    with pytest.raises(ConferenciaNaoSuportada) as erro:
        _conferir(4, anexo, pa=pa)
    assert erro.value.motivo == ("TRIBUTO_SEM_CODIGO_NO_PGDASD" if confere else "ANEXO_DIVERGENTE")


@pytest.mark.parametrize("pa", [202701, 202702])
def test_industria_em_janeiro_e_fevereiro_de_2027_segue_a_regra_de_2026(pa: int) -> None:
    """A incidência da CBS e do IBS começa em 01/03/2027 (`app.tributario.incidencia`): antes dela, só o Anexo II."""
    assert _conferir(4, "II", pa=pa) == _conferir(4, "II", pa=202612)
    for anexo in ("I", "III"):
        with pytest.raises(ConferenciaNaoSuportada) as erro:
            _conferir(4, anexo, pa=pa)
        assert erro.value.motivo == "ANEXO_DIVERGENTE"


# ------------------------------------------------------------------------------ inventário contra o catálogo oficial


def _catalogo() -> dict[int, tuple[str, str]]:
    """idAtividade -> (grupo, descrição) da página oficial versionada `dados_de_dominio`."""
    from tests.test_integra_contador_pgdasd import PAGINA, _estrutura, _paginas

    estrutura = _estrutura(_paginas()[PAGINA.format("dados_de_dominio")].decode("utf-8"))
    tabela = next(t for _, t in estrutura.tabelas if any(linha[:1] == ["43"] for linha in t))
    catalogo: dict[int, tuple[str, str]] = {}
    grupo = ""
    for numero, texto in tabela[1:]:
        if numero.isascii() and numero.isdigit():
            catalogo[int(numero)] = (grupo, texto)
        else:
            grupo = texto
    return catalogo


def test_toda_atividade_do_catalogo_esta_na_tabela_e_tem_caso() -> None:
    from app.integra_contador.atividades_pgdasd import ATIVIDADES

    catalogo = _catalogo()
    assert set(catalogo) == set(ATIVIDADES) == set(range(1, 44))
    com_caso = {i for i, _ in CALCULADAS} | set(EXTERIOR) | set(SEM_QUALIFICACAO)
    assert com_caso == set(catalogo)
    assert (
        len(CALCULADAS) + len(EXTERIOR) + len(SEM_QUALIFICACAO) == 43 + 3
    )  # fator R: dois anexos em três


def _atividade_da_descricao(grupo: str, texto: str) -> str:
    """Atividade do motor que a descrição oficial nomeia (a linha primeiro; sem nome nela, o grupo)."""
    for trecho, atividade in (
        ("tributados pelo Anexo IV", "servico_anexo_iv"),
        ("Sujeitos ao Anexo IV", "servico_anexo_iv"),
        ("tributados pelo Anexo III", "servico_anexo_iii"),
        ("Serviços de transporte coletivo municipal", "servico_anexo_iii"),
        ("Escritórios de serviços contábeis", "escritorio_contabil_iss_fixo"),
        ("Sujeitos ao fator", "servico_fator_r"),
        ("Transporte", "transporte_intermunicipal"),
        ("Comunicação", "comunicacao"),
        ("Revenda de mercadorias", "revenda"),
        ("Venda de mercadorias industrializadas", "industria"),
        ("Locação de bens móveis", "locacao_bens_moveis"),
        ("Atividades com incidência simultânea de IPI e de ISS", "ipi_e_iss"),
    ):
        # A linha que só diz "Sem ..." ou "Com ..." herda o nome do grupo; as outras se nomeiam.
        if trecho in (grupo if texto.startswith(("Sem ", "Com ")) else texto):
            return atividade
    raise AssertionError((grupo, texto))


def test_tabela_diz_o_mesmo_que_a_descricao_oficial() -> None:
    from app.integra_contador.atividades_pgdasd import ATIVIDADES

    for numero, (grupo, texto) in _catalogo().items():
        regra = ATIVIDADES[numero]
        dito = f"{grupo} {texto}"
        individual = re.match(r"(Revenda|Venda|Locação|Atividades com)", texto) is not None
        exterior = "para o exterior" in (
            texto if individual else grupo
        ) and "exceto para o exterior" not in (texto if individual else grupo)
        assert regra.exterior is exterior, (numero, dito)
        assert (regra.sai == "ISS") is ("com retenção" in texto.lower()), (numero, dito)
        assert (regra.sai == "ICMS") is ("com substituição tributária de ICMS" in texto), (
            numero,
            dito,
        )
        assert regra.depende_da_qualificacao is texto.startswith("Com substituição tributária/"), (
            numero
        )
        assert regra.atividade == _atividade_da_descricao(grupo, texto), (numero, dito)
        assert regra.fonte, numero


def test_toda_fonte_da_tabela_esta_no_manual_versionado() -> None:
    """O manual diz o ajuste de cada grupo especial com estas palavras (p. 65 a 67)."""
    from pathlib import Path

    from pypdf import PdfReader

    pasta = Path(__file__).resolve().parents[1] / "sources/oficiais/simples-completo-2026-12-17"
    manual = PdfReader(next(pasta.glob("manual-pgdas-d*.pdf")))
    paginas = " ".join(
        " ".join((manual.pages[i].extract_text() or "").split()) for i in range(63, 67)
    )
    for trecho in (
        "A receita decorrente da locação de bens móveis é tão-somente aquela oriunda da exploração de atividade não "
        "definida na lista de serviços anexa à Lei Complementar nº 116/2003. O enquadramento é realizado no Anexo III, "
        "desconsiderando o percentual de ISS.",
        "O enquadramento é realizado no Anexo III, desconsiderando o percentual de ISS.",
        "são enquadrados no Anexo III, desconsiderando o percentual de ISS e acrescentando o percentual de ICMS do Anexo I.",
        "são tributadas pelo Anexo II, desconsiderando o percentual de distribuição do ICMS e acrescentando o percentual "
        "de distribuição do ISS sobre alíquota efetiva do Anexo III.",
        "já os serviços do subitem 16.01 são enquadrados no Anexo III",
    ):
        assert trecho in paginas, trecho
