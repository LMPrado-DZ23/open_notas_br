"""Conferência do PGDAS-D por receita e qualificação: atividades 2 e 5, e a que mistura receitas.

PA 10/2026, RBT12 300.000,00 (2ª faixa). Alíquota efetiva (LC 123/2006, art. 18, §1º-A): Anexo I, 7,30% - 5.940 /
300.000 = 5,32%; Anexo II, 7,80% - 5.940 / 300.000 = 5,82%. Percentual de cada tributo = efetiva x repartição da 2ª faixa:

| Tributo | Anexo I | Anexo II |
|---|---|---|
| IRPJ | 5,50% -> 0,2926% | 5,50% -> 0,3201% |
| CSLL | 3,50% -> 0,1862% | 3,50% -> 0,2037% |
| Cofins | 12,74% -> 0,677768% | 11,51% -> 0,669882% |
| PIS/Pasep | 2,76% -> 0,146832% | 2,49% -> 0,144918% |
| CPP | 41,50% -> 2,2078% | 37,50% -> 2,1825% |
| IPI | | 7,50% -> 0,4365% |
| ICMS | 34,00% -> 1,8088% | 32,00% -> 1,8624% |

A qualificação tira só o percentual do seu tributo (manual do PGDAS-D v20261113, 6.6.2 a 6.6.7; Res. CGSN 140/2018, art.
25, §§6º a 8º). Ids da lista: `dados_de_dominio`, "Qualificação Tributária".
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from app.integra_contador import conferencia_simples
from app.integra_contador.pgdasd import CODIGO_DO_TRIBUTO, ConferenciaNaoSuportada, Declaracao
from app.tributario.simples import ErroSimples
from app.tributario.simples_apuracao import apurar

from tests.simples_comum import apuracao, estabelecimento, parcela, q, serie

IMUNIDADE, LANCAMENTO, ST, MONOFASICA, ANTECIPACAO, RETENCAO = 1, 3, 8, 9, 10, 11
NOME = {codigo: nome for nome, codigo in CODIGO_DO_TRIBUTO.items()}
Receita = tuple[str, dict[str, int] | None]

#: Receita de 10.000,00: 10.000 x o percentual da tabela do docstring.
INTEIRA = {
    2: {
        "IRPJ": "29.26",
        "CSLL": "18.62",
        "Cofins": "67.78",
        "PIS/Pasep": "14.68",
        "CPP": "220.78",
        "ICMS": "180.88",
    },
    5: {
        "IRPJ": "32.01",
        "CSLL": "20.37",
        "Cofins": "66.99",
        "PIS/Pasep": "14.49",
        "CPP": "218.25",
        "IPI": "43.65",
        "ICMS": "186.24",
    },
}
ANEXO = {1: "I", 2: "I", 5: "II", 15: "III", 35: "III"}


def _lista(qualificacoes: dict[str, int]) -> list[dict[str, int]]:
    return [
        {"codigoTributo": CODIGO_DO_TRIBUTO[nome], "id": tipo}
        for nome, tipo in qualificacoes.items()
    ]


def _conferir(
    atividade: int,
    *receitas: Receita,
    anexo: str | None = None,
    pa: int = 202610,
    rbt12: str = "300000.00",
    total: str | None = None,
    **extra: Any,
) -> dict[str, str]:
    soma = total or str(sum(Decimal(valor) for valor, _ in receitas))
    declaracao = Declaracao.model_validate(
        {
            "receitaPaCompetenciaInterno": soma,
            "receitaPaCompetenciaExterno": "0.00",
            "estabelecimentos": [
                {
                    "cnpjCompleto": "11222333000181",
                    "atividades": [
                        {
                            "idAtividade": atividade,
                            "valorAtividade": soma,
                            "receitasAtividade": [
                                {
                                    "valor": valor,
                                    "qualificacoesTributarias": None
                                    if quals is None
                                    else _lista(quals),
                                    **extra,
                                }
                                for valor, quals in receitas
                            ],
                        }
                    ],
                }
            ],
        }
    )
    devidos = conferencia_simples.valores_devidos(
        pa=pa,
        declaracao=declaracao,
        rbt12=Decimal(rbt12),
        anexos={atividade: anexo or ANEXO[atividade]},  # type: ignore[dict-item]
    )
    return {NOME[devido.codigoTributo]: str(devido.valor) for devido in devidos}


def _motivo(*args: Any, **kwargs: Any) -> str:
    with pytest.raises((ConferenciaNaoSuportada, ErroSimples)) as erro:
        _conferir(*args, **kwargs)
    return str(getattr(erro.value, "motivo", None) or getattr(erro.value, "codigo", None))


# ------------------------------------------------------------------------------ atividades 2 e 5, tributo a tributo


@pytest.mark.parametrize("atividade", [2, 5])
@pytest.mark.parametrize(
    "qualificacoes",
    [
        {"ICMS": ST},
        {"ICMS": ANTECIPACAO},
        {"PIS/Pasep": MONOFASICA, "Cofins": MONOFASICA},
        {"PIS/Pasep": ST, "Cofins": ST},
        {"Cofins": MONOFASICA},
        {"PIS/Pasep": ST},
        {"ICMS": ST, "PIS/Pasep": MONOFASICA, "Cofins": MONOFASICA},
        {"ICMS": ANTECIPACAO, "PIS/Pasep": MONOFASICA, "Cofins": MONOFASICA},
        {"ICMS": IMUNIDADE, "PIS/Pasep": MONOFASICA, "Cofins": MONOFASICA},
        {"ICMS": ST, "CPP": LANCAMENTO, "IRPJ": LANCAMENTO},
    ],
)
def test_qualificacao_tira_do_das_so_o_tributo_dela(
    atividade: int, qualificacoes: dict[str, int]
) -> None:
    esperado = {nome: v for nome, v in INTEIRA[atividade].items() if nome not in qualificacoes}
    assert _conferir(atividade, ("10000.00", qualificacoes)) == esperado


def test_ipi_imune_so_onde_a_atividade_tem_ipi() -> None:
    quals = {"ICMS": ST, "IPI": IMUNIDADE}
    esperado = {nome: v for nome, v in INTEIRA[5].items() if nome not in quals}
    assert _conferir(5, ("10000.00", quals)) == esperado
    assert _motivo(2, ("10000.00", quals)) == "SIMPLES_QUALIFICACAO_INCOMPATIVEL"


@pytest.mark.parametrize("atividade", [2, 5])
@pytest.mark.parametrize(
    ("tributo", "tipo"),
    [
        ("ICMS", MONOFASICA),
        ("ICMS", RETENCAO),
        ("ICMS", 2),
        ("PIS/Pasep", ANTECIPACAO),
        ("Cofins", IMUNIDADE),
        ("IRPJ", ST),
        ("CPP", MONOFASICA),
    ],
)
def test_combinacao_fora_do_manual_e_recusa(atividade: int, tributo: str, tipo: int) -> None:
    """Manual 6.6.1: cada qualificação só alcança os tributos listados; fora deles não há fonte."""
    certa = {"Cofins": ST} if tributo != "Cofins" else {"ICMS": ST}
    assert _motivo(atividade, ("10000.00", {**certa, tributo: tipo})) == "QUALIFICACAO_TRIBUTARIA"


@pytest.mark.parametrize("codigo", [1010, 9999])
def test_tributo_fora_da_mercadoria_ou_do_dominio_e_recusa(codigo: int) -> None:
    lista = {"qualificacoesTributarias": [{"codigoTributo": codigo, "id": ST}]}
    assert _motivo(2, ("10000.00", None), **lista) == "QUALIFICACAO_TRIBUTARIA"


@pytest.mark.parametrize("segunda", [ST, ANTECIPACAO])
def test_duas_qualificacoes_no_mesmo_tributo_e_recusa(segunda: int) -> None:
    """`MSG_ISN_065`: não há duas qualificações para o mesmo tributo na mesma receita."""
    duas = {
        "qualificacoesTributarias": [
            {"codigoTributo": 1007, "id": ST},
            {"codigoTributo": 1007, "id": segunda},
        ]
    }
    assert _motivo(2, ("10000.00", None), **duas) == "QUALIFICACAO_TRIBUTARIA"


@pytest.mark.parametrize("atividade", [2, 5])
@pytest.mark.parametrize("quals", [None, {}, {"ICMS": IMUNIDADE}, {"IRPJ": LANCAMENTO}])
def test_sem_st_monofasica_nem_antecipacao_nao_confere(
    atividade: int, quals: dict[str, int] | None
) -> None:
    """`MSG_E0044`: a atividade "com substituição" exige ao menos uma das três; a receita sem nenhuma é da 1 ou da 4."""
    assert _motivo(atividade, ("10000.00", quals)) == "SIMPLES_ST_NAO_SUPORTADA"
    mista = (("6000.00", {"ICMS": ST}), ("4000.00", quals))
    assert _motivo(atividade, *mista) == "SIMPLES_ST_NAO_SUPORTADA"
    assert _motivo(atividade, *reversed(mista)) == "SIMPLES_ST_NAO_SUPORTADA"


@pytest.mark.parametrize(
    "extra",
    [
        {"isencoes": [{"codTributo": 1007, "valor": "1.00", "identificador": 1}]},
        {
            "reducoes": [
                {
                    "codTributo": 1007,
                    "valor": "1.00",
                    "percentualReducao": "50.00",
                    "identificador": 1,
                }
            ]
        },
        {
            "exigibilidadesSuspensas": [
                {
                    "codTributo": 1007,
                    "numeroProcesso": 1,
                    "uf": "GO",
                    "vara": "1",
                    "existeDeposito": False,
                    "motivo": 1,
                }
            ]
        },
    ],
)
def test_isencao_reducao_e_suspensa_continuam_fora(extra: dict[str, Any]) -> None:
    quals = {"PIS/Pasep": MONOFASICA, "Cofins": MONOFASICA}
    assert _motivo(2, ("10000.00", quals), **extra) == "QUALIFICACAO_TRIBUTARIA"


@pytest.mark.parametrize(("atividade", "outro"), [(2, "II"), (5, "I"), (2, "III"), (5, "V")])
def test_anexo_que_nao_e_o_da_mercadoria(atividade: int, outro: str) -> None:
    assert _motivo(atividade, ("10000.00", {"ICMS": ST}), anexo=outro) == "ANEXO_DIVERGENTE"


@pytest.mark.parametrize("atividade", [2, 5])
def test_de_2027_em_diante_a_mercadoria_qualificada_nao_tem_valor(atividade: int) -> None:
    """CBS e IBS sem código no domínio; PIS e Cofins já não existem na partilha."""
    icms = ("10000.00", {"ICMS": ST})
    assert _motivo(atividade, icms, pa=202703) == "TRIBUTO_SEM_CODIGO_NO_PGDASD"
    cofins = ("10000.00", {"Cofins": MONOFASICA})
    assert _motivo(atividade, cofins, pa=202703) == "SIMPLES_QUALIFICACAO_INCOMPATIVEL"


# ------------------------------------------------------------------------------ uma parcela por receita


def test_receitas_mistas_da_revenda_cada_uma_com_a_sua_qualificacao() -> None:
    """Manual, p. 26: parte com ST do ICMS e parte monofásica. ICMS só sobre 4.000; PIS e Cofins só sobre 6.000.

    IRPJ 17,56 + 11,70; CSLL 11,17 + 7,45; Cofins 6.000 x 0,677768% = 40,67; PIS 6.000 x 0,146832% = 8,81; CPP 132,47 +
    88,31; ICMS 4.000 x 1,8088% = 72,35.
    """
    assert _conferir(
        2, ("6000.00", {"ICMS": ST}), ("4000.00", {"PIS/Pasep": MONOFASICA, "Cofins": MONOFASICA})
    ) == {
        "IRPJ": "29.26",
        "CSLL": "18.62",
        "Cofins": "40.67",
        "PIS/Pasep": "8.81",
        "CPP": "220.78",
        "ICMS": "72.35",
    }


def test_receitas_mistas_da_industria_cada_uma_com_a_sua_qualificacao() -> None:
    """IRPJ 19,21 + 12,80; CSLL 12,22 + 8,15; Cofins 6.000 x 0,669882% = 40,19; PIS 6.000 x 0,144918% = 8,70; CPP
    130,95 + 87,30; IPI 26,19 + 17,46; ICMS 4.000 x 1,8624% = 74,50."""
    assert _conferir(
        5, ("6000.00", {"ICMS": ANTECIPACAO}), ("4000.00", {"PIS/Pasep": ST, "Cofins": ST})
    ) == {
        "IRPJ": "32.01",
        "CSLL": "20.37",
        "Cofins": "40.19",
        "PIS/Pasep": "8.70",
        "CPP": "218.25",
        "IPI": "43.65",
        "ICMS": "74.50",
    }


@pytest.mark.parametrize(("atividade", "declarada"), [(15, {"ISS": RETENCAO}), (35, {"ICMS": ST})])
def test_atividade_com_receita_que_declara_e_receita_que_nao_declara_e_recusa(
    atividade: int, declarada: dict[str, int]
) -> None:
    """O achado da revisão: o ISS (ou ICMS) de toda a atividade saía do DAS, inclusive o da receita sem a qualificação."""
    com, sem = ("6000.00", declarada), ("4000.00", None)
    assert _motivo(atividade, com, sem) == "QUALIFICACAO_TRIBUTARIA"
    assert _motivo(atividade, sem, com) == "QUALIFICACAO_TRIBUTARIA"
    # Todas declaram, ou nenhuma (a própria atividade diz "com retenção"): a mesma conta.
    assert _conferir(atividade, com, ("4000.00", declarada)) == _conferir(
        atividade, ("6000.00", None), ("4000.00", None)
    )


def test_cada_receita_e_uma_parcela_arredondada_por_tributo() -> None:
    """Duas de 100,00: IRPJ 0,2926 -> 0,29 cada (0,58; sobre 200,00 daria 0,59); CSLL 0,1862 -> 0,19 (0,38; daria 0,37)."""
    assert _conferir(1, ("100.00", None), ("100.00", None)) == {
        "IRPJ": "0.58",
        "CSLL": "0.38",
        "Cofins": "1.36",
        "PIS/Pasep": "0.30",
        "CPP": "4.42",
        "ICMS": "3.62",
    }


@pytest.mark.parametrize("total", ["9999.99", "10000.01"])
def test_receitas_que_nao_somam_a_atividade_nao_conferem(total: str) -> None:
    receitas = (("6000.00", {"ICMS": ST}), ("4000.00", {"ICMS": ST}))
    assert _motivo(2, *receitas, total=total) == "RECEITAS_NAO_FECHAM"
    assert _motivo(1, ("10000.00", None), total=total) == "RECEITAS_NAO_FECHAM"


@pytest.mark.parametrize("rbt12", [120_000, 660_000, 2_100_000])
@pytest.mark.parametrize(("atividade", "nome"), [(2, "revenda"), (5, "industria")])
def test_conferencia_da_mercadoria_qualificada_e_a_da_apuracao(
    atividade: int, nome: str, rbt12: int
) -> None:
    resultado = apurar(
        apuracao(
            "2026-01",
            serie("2025-12", [rbt12 // 12] * 12),
            estabelecimento(
                parcela(nome, "7777.77", q("ICMS", "antecipacao_encerramento")),
                parcela(nome, "3333.33", q("PIS/Pasep", "monofasica"), q("Cofins", "monofasica")),
            ),
        )
    )
    assert _conferir(
        atividade,
        ("7777.77", {"ICMS": ANTECIPACAO}),
        ("3333.33", {"PIS/Pasep": MONOFASICA, "Cofins": MONOFASICA}),
        pa=202601,
        rbt12=f"{rbt12}.00",
    ) == {t.tributo: str(t.devido) for t in resultado.total_por_tributo if t.devido > 0}


# ------------------------------------------------------------------------------ fontes versionadas


def test_dominio_e_manual_dizem_o_que_a_tabela_diz() -> None:
    from pypdf import PdfReader

    from tests.test_integra_contador_pgdasd import PAGINA, _estrutura, _paginas

    dominio = _estrutura(_paginas()[PAGINA.format("dados_de_dominio")].decode("utf-8"))
    tabela = next(t for _, t in dominio.tabelas if ["9", "Tributação Monofásica"] in t)
    assert {int(n): texto for n, texto in tabela if n.isdigit()} == {
        IMUNIDADE: "Imunidade",
        LANCAMENTO: "Lançamento de Ofício",
        ST: "Substituição Tributária",
        MONOFASICA: "Tributação Monofásica",
        ANTECIPACAO: "Antecipação com Encerramento de Tributação",
        RETENCAO: "Retenção de ISS",
    }
    pasta = Path(__file__).resolve().parents[1] / "sources/oficiais/simples-completo-2026-12-17"
    manual = PdfReader(next(pasta.glob("manual-pgdas-d*.pdf")))
    texto = " ".join(
        " ".join((manual.pages[i].extract_text() or "").split()) for i in range(25, 28)
    )
    for trecho in (
        "pelo menos uma das opções abaixo deverá ser selecionada",
        "Antecipação com Encerramento de Tributação: ICMS",
        "Substituição Tributária: ICMS, PIS, Cofins",
        "Tributação Monofásica: PIS e Cofins",
        "Imunidade: ICMS, IPI e ISS",
        "Lançamento de Ofício: IRPJ, CSLL, PIS, Cofins, ICMS, ISS, IPI e CPP",
    ):
        assert trecho in texto, trecho
