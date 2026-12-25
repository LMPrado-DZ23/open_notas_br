"""Rota `POST /v1/tributario/simples/apuracao`: o contrato HTTP da apuração segregada.

Cálculo sem gravação: nada do pedido fica no banco, então não há dado de outro tenant a alcançar. O que se prova aqui
é o exemplo oficial pela rota, a memória com fonte e hash, a recusa com código e motivo, a pendência sem zero e a
credencial obrigatória.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from app.tributario.simples_receita import SUBITENS_SEM_PISO, TipoQualificacao
from app.tributario.simples_schemas import NomeTributo, ParcelaReceitaIn
from scripts import matriz

from tests.test_previa_com_memoria import _fonte_confere

ROTA = "/v1/tributario/simples/apuracao"
ZERO_FOLHA = {
    "pro_labore": "0",
    "decimo_terceiro": "0",
    "cpp_recolhida": "0",
    "fgts_recolhido": "0",
}


def _meses(
    primeiro_ano: int, quantos: int, receita: str, folha: str | None
) -> list[dict[str, Any]]:
    linhas = []
    for i in range(quantos):
        linha: dict[str, Any] = {
            "competencia": f"{primeiro_ano + i // 12}-{i % 12 + 1:02d}",
            "receita_interna": receita,
            "receita_externa": "0",
        }
        if folha is not None:
            linha["folha"] = {"remuneracoes": folha, **ZERO_FOLHA}
        linhas.append(linha)
    return linhas


def _pedido(folha: str | None = "7000.00") -> dict[str, Any]:
    return {
        "competencia": "2026-11",
        "inicio_atividade": "2015-03-02",
        "receita_interna": "150000.00",
        "receita_externa": "0",
        "estabelecimentos": [
            {
                "identificador": "matriz",
                "uf": "SP",
                "municipio": "3509502",
                "parcelas": [
                    {
                        "atividade": "revenda",
                        "receita": "100000.00",
                        "qualificacoes": [{"tributo": "ICMS", "tipo": "substituicao_tributaria"}],
                    },
                    {"atividade": "servico_fator_r", "receita": "50000.00"},
                ],
            }
        ],
        "historico": _meses(2025, 22, "25000.00", folha),
    }


async def test_apuracao_com_memoria_fundamento_e_fontes(cliente, tenant_pronto) -> None:
    resposta = await cliente.post(ROTA, json=_pedido(), headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert corpo["situacao"] == "calculada"
    # revenda sem ICMS: 5.320 x 66% = 3.511,20; serviço no Anexo III: 50.000 x 8,08% = 4.040,00
    assert corpo["valor_devido"] == "7551.20"
    assert corpo["fator_r"] == {
        "folha": "84000.00",
        "receita": "300000.00",
        "fator": "0.280000",
        "anexo": "III",
        "regra": "folha / receita (art. 26, §6º, III, e §7º, III)",
    }
    revenda, servico = corpo["parcelas"]
    icms = next(t for t in revenda["tributos"] if t["tributo"] == "ICMS")
    assert (icms["situacao"], icms["valor"]) == ("fora_do_das", None)
    assert "art. 25, §6º e §8º, I" in icms["fundamento"]
    assert servico["passos"] and servico["anexo"] == "III"
    assert corpo["destinos"] == [
        {"tributo": "ISS", "uf": "SP", "municipio": "3509502", "valor": "1292.80"}
    ]
    assert corpo["receita_por_estabelecimento"] == {"matriz": "150000.00"}
    assert corpo["receitas"][0]["rbt12"] == "300000.00"
    assert corpo["limites"][0]["inicio_efeito"] is None
    assert (corpo["vigencia_inicio"], corpo["vigencia_fim_exclusivo"]) == (
        "2018-01-01",
        "2027-03-01",
    )
    assert corpo["regra_arredondamento"].strip() and corpo["versao_regra"].strip()
    assert len(corpo["fontes"]) >= 6
    for fonte in corpo["fontes"]:
        assert fonte["referencia"].strip()
        _fonte_confere(fonte)


async def test_fontes_de_2027_conferem_com_o_manifesto(cliente, tenant_pronto) -> None:
    pedido = _pedido()
    pedido.update(competencia="2027-03", historico=_meses(2026, 14, "25000.00", "7000.00"))
    resposta = await cliente.post(ROTA, json=pedido, headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    assert {t["tributo"] for t in resposta.json()["total_por_tributo"]} >= {"CBS", "IBS"}
    for fonte in resposta.json()["fontes"]:
        _fonte_confere(fonte)


async def test_sem_folha_fica_pendente_com_totais_nulos(cliente, tenant_pronto) -> None:
    resposta = await cliente.post(
        ROTA, json=_pedido(folha=None), headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert (corpo["situacao"], corpo["valor_devido"], corpo["fator_r"]) == ("pendente", None, None)
    assert corpo["pendencias"][0]["codigo"] == "SIMPLES_FOLHA_AUSENTE"
    assert corpo["parcelas"][1]["anexo"] is None


async def test_folha_do_mes_no_inicio_de_atividade(cliente, tenant_pronto) -> None:
    pedido = _pedido()
    pedido.update(
        inicio_atividade="2026-11-03",
        historico=[],
        folha_do_mes={"remuneracoes": "1", **ZERO_FOLHA},
    )
    resposta = await cliente.post(ROTA, json=pedido, headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["fator_r"]["anexo"] == "V"


@pytest.mark.parametrize(
    ("mudanca", "codigo", "motivo"),
    [
        ({"receita_interna": "150000.01"}, "PEDIDO_INVALIDO", "SIMPLES_SEGREGACAO_NAO_FECHA"),
        ({"historico": []}, "PEDIDO_INVALIDO", "SIMPLES_HISTORICO_INCOMPLETO"),
        (
            {"competencia": "2017-11"},
            "SIMPLES_SEM_TABELA_VIGENTE",
            "SIMPLES_COMPETENCIA_SEM_TABELA",
        ),
        (
            {"competencia": "2024-11", "historico": _meses(2023, 22, "25000.00", "7000.00")},
            "SIMPLES_NAO_SUPORTADO",
            "SIMPLES_SUBLIMITE_SEM_FONTE",
        ),
    ],
)
async def test_recusa_com_codigo_e_motivo(
    cliente, tenant_pronto, mudanca: dict[str, Any], codigo: str, motivo: str
) -> None:
    resposta = await cliente.post(
        ROTA, json={**_pedido(), **mudanca}, headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 422, resposta.text
    corpo = resposta.json()
    assert (corpo["codigo"], corpo["motivo"]) == (codigo, motivo)
    if codigo != "PEDIDO_INVALIDO":
        assert corpo["fonte_faltante"]


@pytest.mark.parametrize("onde", ["pedido", "parcela", "qualificacao"])
async def test_campo_desconhecido_nao_passa_calado(cliente, tenant_pronto, onde: str) -> None:
    pedido = copy.deepcopy(_pedido())
    parcela = pedido["estabelecimentos"][0]["parcelas"][0]
    alvo = {"pedido": pedido, "parcela": parcela, "qualificacao": parcela["qualificacoes"][0]}[onde]
    alvo["isento"] = True
    resposta = await cliente.post(ROTA, json=pedido, headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 422, resposta.text


# -------------------------------------------------------------- uma prova pela rota por célula da matriz


def _mes(
    quando: str, *parcelas: dict[str, Any], mensal: str = "25000.00", **extras: Any
) -> dict[str, Any]:
    """Mês com histórico constante desde janeiro do ano anterior e folha de 28% da receita."""
    ano, mes = map(int, quando.split("-"))
    pedido = _pedido()
    pedido["estabelecimentos"][0]["parcelas"] = list(parcelas)
    externas = [p for p in parcelas if p.get("exportacao")]
    total = sum(Decimal(p["receita"]) for p in parcelas)
    externa = sum((Decimal(p["receita"]) for p in externas), Decimal(0))
    pedido.update(
        competencia=quando,
        receita_interna=str(total - externa),
        receita_externa=str(externa),
        historico=_meses(ano - 1, 12 + mes - 1, mensal, "7000.00"),
    )
    pedido.update(extras)
    return pedido


def _p(
    atividade: str, *quals: tuple[str, str], receita: str = "1000.00", **extras: Any
) -> dict[str, Any]:
    return {
        "atividade": atividade,
        "receita": receita,
        "qualificacoes": [{"tributo": t, "tipo": tipo} for t, tipo in quals],
        **extras,
    }


def _tributos(corpo: dict[str, Any], indice: int = 0) -> dict[str, str]:
    linhas = corpo["parcelas"][indice]["tributos"]
    return {t["tributo"]: t["valor"] for t in linhas if t["valor"] is not None}


def _limite(corpo: dict[str, Any], teto: str) -> dict[str, Any]:
    return next(x for x in corpo["limites"] if (x["teto"], x["mercado"]) == (teto, "interno"))


ANTES, DEPOIS = "2026-11", "2027-04"
INICIO_2026 = {"inicio_atividade": "2026-11-03", "historico": []}
INICIO_2027 = {"inicio_atividade": "2027-04-03", "historico": []}
FOLHA_DO_MES = {"folha_do_mes": {"remuneracoes": "280.00", **ZERO_FOLHA}}
ISS_EXCEDENTE = {"mensal": "175000.00"}
CAIXA = {"regime": "caixa", "recebida_interna": "1000.00", "recebida_externa": "0"}
REDUCAO = _p("revenda")
REDUCAO["qualificacoes"] = [{"tributo": "ICMS", "tipo": "reducao", "percentual_reducao": "50"}]

#: (regra, 0 = até 02/2027 ou 1 = 03/2027 em diante) -> pedido e o que a resposta 200 tem de mostrar.
CALCULADAS: dict[tuple[str, int], tuple[dict[str, Any], Callable[[dict[str, Any]], bool]]] = {
    ("anexo por atividade e soma da segregação", 0): (
        _mes(ANTES, _p("industria"), _p("servico_anexo_iv")),
        lambda c: [p["anexo"] for p in c["parcelas"]] == ["II", "IV"],
    ),
    ("anexo por atividade e soma da segregação", 1): (
        _mes(DEPOIS, _p("industria"), _p("industria", ipi_mantido=True)),
        lambda c: [p["anexo"] for p in c["parcelas"]] == ["I", "II"],
    ),
    ("Fator R", 0): (
        _mes(ANTES, _p("servico_fator_r")),
        lambda c: (c["fator_r"]["fator"], c["fator_r"]["anexo"]) == ("0.280000", "III"),
    ),
    ("Fator R", 1): (
        _mes(DEPOIS, _p("servico_fator_r"), mensal="25000.01"),
        lambda c: c["fator_r"]["anexo"] == "V",
    ),
    ("Fator R no início de atividade", 0): (
        _mes(ANTES, _p("servico_fator_r"), **INICIO_2026, **FOLHA_DO_MES),
        lambda c: c["fator_r"]["anexo"] == "III",
    ),
    ("Fator R no início de atividade", 1): (
        _mes(DEPOIS, _p("servico_fator_r"), **INICIO_2027),
        lambda c: (c["fator_r"]["fator"], c["valor_devido"]) == ("0.280000", "60.00"),
    ),
    ("atividades só com IBS e CBS", 1): (
        _mes(DEPOIS, _p("bens_sem_icms"), _p("servico_sem_iss")),
        lambda c: "ICMS" not in _tributos(c) and "ISS" not in _tributos(c, 1),
    ),
    ("receita acumulada e início de atividade", 0): (
        _mes(ANTES, _p("revenda"), **INICIO_2026),
        lambda c: c["receitas"][0]["rbt12"] == "12000.00",
    ),
    ("receita acumulada e início de atividade", 1): (
        _mes(DEPOIS, _p("revenda"), **INICIO_2027),
        lambda c: (c["receitas"][0]["rbt12"], c["valor_devido"]) == (None, "40.00"),
    ),
    ("exportação", 0): (
        _mes(ANTES, _p("industria", exportacao=True)),
        lambda c: set(_tributos(c)) == {"IRPJ", "CSLL", "CPP"},
    ),
    ("exportação", 1): (
        _mes(DEPOIS, _p("industria", exportacao=True)),
        lambda c: set(_tributos(c)) == {"IRPJ", "CSLL", "CPP"},
    ),
    ("substituição tributária, antecipação e monofásica", 0): (
        _mes(
            ANTES,
            _p("revenda", ("ICMS", "antecipacao_encerramento"), ("Cofins", "monofasica")),
        ),
        lambda c: set(_tributos(c)) == {"IRPJ", "CSLL", "PIS/Pasep", "CPP"},
    ),
    ("substituição tributária, antecipação e monofásica", 1): (
        _mes(DEPOIS, _p("revenda", ("CBS", "monofasica"), ("IBS", "monofasica"))),
        lambda c: set(_tributos(c)) == {"IRPJ", "CSLL", "CPP", "ICMS"},
    ),
    **{
        ("ISS retido, de outro município e em valor fixo", i): (
            _mes(
                quando,
                _p("servico_anexo_iii", ("ISS", "retencao")),
                _p("servico_anexo_iii", municipio_iss="5208707"),
            ),
            lambda c: "ISS" not in _tributos(c) and [x["uf"] for x in c["destinos"]] == ["GO"],
        )
        for i, quando in enumerate((ANTES, DEPOIS))
    },
    **{
        ("imunidade, isenção e redução", i): (
            _mes(quando, _p("revenda", ("ICMS", "imunidade")), REDUCAO, _p("revenda")),
            lambda c: (
                "ICMS" not in _tributos(c)
                and abs(Decimal(_tributos(c, 1)["ICMS"]) * 2 - Decimal(_tributos(c, 2)["ICMS"]))
                <= Decimal("0.01")
            ),
        )
        for i, quando in enumerate((ANTES, DEPOIS))
    },
    **{
        ("cesta básica", i): (
            _mes(quando, _p("revenda", ("ICMS", "isencao_cesta_basica"))),
            lambda c: "ICMS" not in _tributos(c),
        )
        for i, quando in enumerate((ANTES, DEPOIS))
    },
    **{
        ("IPI e ISS simultâneos", i): (
            _mes(quando, _p("ipi_e_iss")),
            lambda c: {"IPI", "ISS"} <= set(_tributos(c)) and "ICMS" not in _tributos(c),
        )
        for i, quando in enumerate((ANTES, DEPOIS))
    },
    **{
        ("ISS acima do teto com o ISS fora do DAS", i): (
            _mes(quando, _p("servico_anexo_iii", ("ISS", "retencao")), **ISS_EXCEDENTE),
            lambda c: (
                "ISS" not in _tributos(c)
                and len(c["avisos"]) == 1
                and "confira com o PGDAS-D" in c["avisos"][0]
            ),
        )
        for i, quando in enumerate((ANTES, DEPOIS))
    },
    ("sublimite por UF e ano", 0): (
        _mes(ANTES, _p("revenda", receita="3350000.01")),
        lambda c: _limite(c, "sublimite")["excesso_no_mes"] == "0.01",
    ),
    ("sublimite por UF e ano", 1): (
        _mes(DEPOIS, _p("revenda", receita="4245000.01")),
        lambda c: _limite(c, "sublimite")["inicio_efeito"] == "2027-05-01",
    ),
    ("RBT12 na 6ª faixa sem sublimite excedido", 0): (
        _mes("2026-02", _p("revenda"), mensal="300000.00", historico=None),
        lambda c: c["parcelas"][0]["faixa"] == 6 and "ICMS" in _tributos(c),
    ),
    ("RBT12 na 6ª faixa sem sublimite excedido", 1): (
        _mes("2027-07", _p("revenda"), historico=None),
        lambda c: c["parcelas"][0]["faixa"] == 6 and {"ICMS", "IBS"} <= set(_tributos(c)),
    ),
    ("limite anual e exclusão", 0): (
        _mes(ANTES, _p("revenda", receita="4550000.01")),
        lambda c: _limite(c, "limite")["inicio_efeito"] == "2027-01-01",
    ),
    ("limite anual e exclusão", 1): (
        _mes(DEPOIS, _p("revenda", receita="5685000.01")),
        lambda c: _limite(c, "limite")["inicio_efeito"] == "2027-05-01",
    ),
    ("ISS acima do teto na partilha", 0): (
        _mes(ANTES, _p("servico_anexo_iii"), **ISS_EXCEDENTE),
        lambda c: _tributos(c)["ISS"] == "50.00",
    ),
    ("ISS acima do teto na partilha", 1): (
        _mes(DEPOIS, _p("servico_anexo_iii"), **ISS_EXCEDENTE),
        lambda c: _tributos(c)["ISS"] == "50.00" and "IBS" in _tributos(c),
    ),
    ("regime de caixa", 0): (
        _mes(ANTES, _p("revenda"), **{**CAIXA, "receita_interna": "9000.00"}),
        lambda c: (
            c["receitas"][0]["rba"] == "259000.00" and c["parcelas"][0]["receita"] == "1000.00"
        ),
    ),
}
# 18 meses que somam 3,6 milhões no ano anterior e mais em janeiro: RBT12 acima de 3,6 milhões, ano dentro do sublimite.
_sexta = CALCULADAS[("RBT12 na 6ª faixa sem sublimite excedido", 0)][0]
_sexta["historico"] = [
    {**m, "receita_interna": "0" if m["competencia"] == "2025-01" else "327272.72"}
    for m in _meses(2025, 13, "0", None)
]

# 2026 com 500 mil por mês no segundo semestre e 350 mil em 2027: RBT12 na 6ª faixa, ano dentro do sublimite.
CALCULADAS[("RBT12 na 6ª faixa sem sublimite excedido", 1)][0]["historico"] = [
    {**m, "receita_interna": "0" if i < 6 else "500000.00" if i < 12 else "350000.00"}
    for i, m in enumerate(_meses(2026, 18, "0", None))
]

#: O que não calcula: motivo da recusa e trecho da fonte que falta (vazio quando a lei é que não admite).
NAO_CALCULADAS: dict[tuple[str, int], tuple[dict[str, Any], str, str]] = {
    **{
        ("IPI e ISS com ISS acima do teto", i): (
            _mes(quando, _p("ipi_e_iss"), **ISS_EXCEDENTE),
            "SIMPLES_ISS_EXCEDENTE_IPI_E_ISS",
            "regra de redistribuição",
        )
        for i, quando in enumerate((ANTES, DEPOIS))
    },
    ("atividades só com IBS e CBS", 0): (
        _mes(ANTES, _p("bens_sem_icms")),
        "SIMPLES_CAMPO_DE_2027",
        "",
    ),
    ("IPI e ISS simultâneos", 2): (
        _mes("2033-02", _p("ipi_e_iss")),
        "SIMPLES_ATIVIDADE_EXTINTA",
        "",
    ),
    ("regime de caixa", 1): (_mes(DEPOIS, _p("revenda"), **CAIXA), "SIMPLES_CAIXA_EXTINTO", ""),
    # Lei e resolução divergem (19,00% x 18,90%): pendente com dependência externa, recusada (ADR 0044).
    ("Anexo I, 6ª faixa, alíquota nominal", 1): (
        _mes("2029-02", _p("revenda"), mensal="330000.00"),
        "SIMPLES_DIVERGENCIA_LEI_RESOLUCAO",
        "aguarda correção do CGSN ou da lei",
    ),
}


@pytest.mark.parametrize("celula", CALCULADAS, ids=str)
async def test_regra_calculada_pela_rota(cliente, tenant_pronto, celula: tuple[str, int]) -> None:
    pedido, confere = CALCULADAS[celula]
    resposta = await cliente.post(ROTA, json=pedido, headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert corpo["situacao"] == "calculada"
    assert confere(corpo), corpo
    soma = sum(Decimal(t["devido"]) for t in corpo["total_por_tributo"])
    assert soma == Decimal(corpo["valor_devido"])


@pytest.mark.parametrize("celula", NAO_CALCULADAS, ids=str)
async def test_regra_sem_fonte_pela_rota(cliente, tenant_pronto, celula: tuple[str, int]) -> None:
    pedido, motivo, falta = NAO_CALCULADAS[celula]
    resposta = await cliente.post(ROTA, json=pedido, headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 422, resposta.text
    corpo = resposta.json()
    assert corpo["motivo"] == motivo
    assert falta in (corpo.get("fonte_faltante") or "")


def test_toda_celula_da_matriz_tem_a_prova_pela_rota() -> None:
    """Célula implementada está em CALCULADAS; pendente de fonte e não aplicável, em NAO_CALCULADAS."""
    do_dominio = [c for c in matriz.CELULAS if c.documento.startswith("Simples completo")]
    implementadas, outras = set(), set()
    for celula in do_dominio:
        chave = (
            celula.capacidade.removeprefix("regra do Simples: "),
            # 0 até 02/2027; 1 de 03/2027 (ou 01/2029); 2 de 01/2033 em diante
            int(celula.escopo.vigencia.startswith("de ")) + ("01/2033" in celula.escopo.vigencia),
        )
        (implementadas if celula.implementacao == "IMPLEMENTED" else outras).add(chave)
    assert implementadas == set(CALCULADAS)
    assert outras == set(NAO_CALCULADAS)


async def test_sem_chave_e_401(cliente) -> None:
    assert (await cliente.post(ROTA, json=_pedido())).status_code == 401


def test_enums_do_contrato_cobrem_as_tabelas() -> None:
    from app.tributario.simples_previa import partilhas, tabelas_de_2027
    from app.tributario.simples_receita import QUALIFICACOES

    colunas = {
        c
        for t in (partilhas(), *(x.partilhas for x in tabelas_de_2027()))
        for p in t.values()
        for c in p.colunas
    }
    assert colunas == set(NomeTributo.__args__)  # type: ignore[attr-defined]
    assert set(QUALIFICACOES) == set(TipoQualificacao)
    for subitem in SUBITENS_SEM_PISO:
        ParcelaReceitaIn(atividade="servico_anexo_iii", receita="1", subitem_lc116=subitem)
