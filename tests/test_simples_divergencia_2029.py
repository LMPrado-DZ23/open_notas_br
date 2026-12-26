"""Anexo I, 6ª faixa, de 2029 em diante: a lei e a resolução divergem, e o motor recusa só essa célula.

A LC 214/2025 (Anexo XVIII, redação do Anexo I da LC 123/2006) traz 19,00%; a Resolução CGSN 196/2026, 18,90%
(`test_simples_cgsn196.py` e `test_simples_lc214.py` provam que as fontes divergem nesse número). Resolução do CGSN não
altera lei complementar, e o PGDAS-D segue a resolução: o motor não escolhe nenhum dos dois em silêncio. A recusa vale
na prévia, na apuração e na conferência do PGDAS-D, com `SIMPLES_DIVERGENCIA_DE_FONTES`; a 5ª faixa do Anexo I em 2029,
a 6ª faixa dos outros anexos em 2029 e o Anexo I em 2027 e 2028 continuam calculados.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from app.api.v1.tributario import erro_do_simples
from app.core.catalogo_erros import CodigoErro
from app.integra_contador import conferencia_simples
from app.integra_contador.pgdasd import ConferenciaNaoSuportada, Declaracao
from app.tributario.simples import DivergenciaDeFontes
from app.tributario.simples_apuracao import apurar
from app.tributario.simples_previa import calcular_previa, competencia_de, tabela_vigente
from app.tributario.simples_regras import (
    DIVERGENCIA_ANEXO_I,
    INICIO_DIVERGENCIA_ANEXO_I,
    recusar_divergencia,
)

from tests.simples_comum import apuracao, estabelecimento, parcela, serie

SEXTA = "4000000.00"
QUINTA = "3000000.00"


def _previa(anexo: str, competencia: str, rbt12: str) -> Decimal:
    return calcular_previa(
        anexo=anexo,
        competencia=competencia,
        rbt12=rbt12,
        receita_mes="10000.00",
        sublimite_excedido=False if rbt12 == SEXTA else None,
    ).valor_devido


def _apurar(atividade: str, pa: str, mensal: int) -> Decimal | None:
    """Dois anos de histórico: os 12 meses da RBT12 (de 2027 em diante, os que antecedem o mês anterior ao PA)."""
    ano, mes = map(int, pa.split("-"))
    anterior = f"{ano - (mes == 1)}-{(mes - 2) % 12 + 1:02d}"
    return apurar(
        apuracao(pa, serie(anterior, [mensal] * 25), estabelecimento(parcela(atividade, 10_000)))
    ).valor_devido


def _declaracao(id_atividade: int) -> Declaracao:
    return Declaracao.model_validate(
        {
            "receitaPaCompetenciaInterno": "10000.00",
            "receitaPaCompetenciaExterno": "0.00",
            "estabelecimentos": [
                {
                    "cnpjCompleto": "11222333000181",
                    "atividades": [
                        {
                            "idAtividade": id_atividade,
                            "valorAtividade": "10000.00",
                            "receitasAtividade": [{"valor": "10000.00"}],
                        }
                    ],
                }
            ],
        }
    )


def _confere_a_recusa(erro: DivergenciaDeFontes) -> None:
    assert erro.codigo == "SIMPLES_DIVERGENCIA_LEI_RESOLUCAO"
    texto = f"{erro} {erro.fonte_faltante}"
    for trecho in (
        "LC 214/2025",
        "Anexo XVIII",
        "Res. CGSN 196/2026",
        "19,00%",
        "18,90%",
        "Anexo I, 6ª faixa",
    ):
        assert trecho in texto, trecho
    assert "aguarda correção do CGSN ou da lei" in texto
    assert "O cálculo volta quando as duas trouxerem o mesmo número" in texto
    assert erro_do_simples(erro).codigo is CodigoErro.SIMPLES_DIVERGENCIA_DE_FONTES


# -- as três entradas recusam -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "competencia", ["2029-01", "2030-06", "2031-01", "2032-12", "2033-01", "2040-01"]
)
def test_previa_recusa(competencia: str) -> None:
    with pytest.raises(DivergenciaDeFontes) as erro:
        _previa("I", competencia, SEXTA)
    _confere_a_recusa(erro.value)


def test_previa_recusa_antes_de_pedir_o_sublimite() -> None:
    """Sem `sublimite_excedido` a 6ª faixa pediria o dado; aqui não adianta pedir, a célula não é calculada."""
    with pytest.raises(DivergenciaDeFontes):
        calcular_previa(anexo="I", competencia="2029-01", rbt12=SEXTA, receita_mes="1.00")


def test_previa_com_receita_acumulada_recusa() -> None:
    with pytest.raises(DivergenciaDeFontes):
        calcular_previa(
            anexo="I",
            competencia="2029-03",
            rbt12=SEXTA,
            receita_mes="1000.00",
            receita_acumulada_ano="3000.00",
            sublimite_estadual="3600000",
        )


@pytest.mark.parametrize("atividade", ["revenda", "industria"])
def test_apuracao_recusa(atividade: str) -> None:
    """A indústria também: de 2027 em diante ela vai ao Anexo I (salvo IPI mantido)."""
    with pytest.raises(DivergenciaDeFontes) as erro:
        _apurar(atividade, "2029-02", 330_000)
    _confere_a_recusa(erro.value)


def test_conferencia_do_pgdasd_recusa_com_o_erro_proprio_e_nao_com_sexta_faixa() -> None:
    with pytest.raises(DivergenciaDeFontes) as erro:
        conferencia_simples.valores_devidos(
            pa=202901,
            declaracao=_declaracao(1),
            sublimite_excedido=False,
            rbt12=Decimal(SEXTA),
            anexos={1: "I"},
        )
    _confere_a_recusa(erro.value)


async def test_rotas_devolvem_o_codigo_do_catalogo(cliente, tenant_pronto) -> None:
    cabecalho = tenant_pronto["cabecalho"]
    previa = await cliente.post(
        "/v1/tributario/simples/previa",
        json={
            "anexo": "I",
            "competencia": "2029-01",
            "rbt12": SEXTA,
            "receita_mes": "10000.00",
            "sublimite_excedido": False,
        },
        headers=cabecalho,
    )
    assert previa.status_code == 422, previa.text
    corpo = previa.json()
    assert (corpo["codigo"], corpo["motivo"]) == (
        "SIMPLES_DIVERGENCIA_DE_FONTES",
        "SIMPLES_DIVERGENCIA_LEI_RESOLUCAO",
    )
    assert "18,90%" in corpo["fonte_faltante"] and "19,00%" in corpo["fonte_faltante"]
    assert corpo["retryable"] is False


# -- o resto continua calculado ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("anexo", "competencia", "rbt12"),
    [
        ("I", "2029-01", QUINTA),  # 5ª faixa do Anexo I em 2029
        ("II", "2029-01", SEXTA),  # 6ª faixa de outro anexo em 2029
        ("III", "2031-05", SEXTA),
        ("V", "2033-01", SEXTA),
        ("I", "2028-12", SEXTA),  # Anexo I, 6ª faixa, 2027-2028: lei e resolução iguais (18,90%)
        ("I", "2027-03", SEXTA),
        ("I", "2026-12", SEXTA),
    ],
)
def test_previa_continua_calculando(anexo: str, competencia: str, rbt12: str) -> None:
    assert _previa(anexo, competencia, rbt12) > 0


@pytest.mark.parametrize(
    ("atividade", "pa", "mensal"),
    [
        ("revenda", "2029-02", 250_000),  # Anexo I, 5ª faixa (RBT12 3.000.000)
        ("servico_anexo_iii", "2029-02", 330_000),  # Anexo III, 6ª faixa (RBT12 3.960.000)
        ("revenda", "2028-12", 330_000),  # Anexo I, 6ª faixa, antes de 2029
    ],
)
def test_apuracao_continua_calculando(atividade: str, pa: str, mensal: int) -> None:
    valor = _apurar(atividade, pa, mensal)
    assert valor is not None and valor > 0


def test_conferencia_continua_calculando_a_quinta_faixa_e_recusa_a_sexta_de_outro_anexo_pelo_sublimite() -> (
    None
):
    """Na conferência a 5ª faixa do Anexo I em 2029 chega à partilha (e para no CBS, sem código no PGDAS-D); a 6ª
    faixa de outro anexo segue com a recusa de sempre, `SEXTA_FAIXA`, e não com a da divergência."""
    with pytest.raises(ConferenciaNaoSuportada) as quinta:
        conferencia_simples.valores_devidos(
            pa=202901,
            declaracao=_declaracao(1),
            sublimite_excedido=False,
            rbt12=Decimal(QUINTA),
            anexos={1: "I"},
        )
    assert quinta.value.motivo == "TRIBUTO_SEM_CODIGO_NO_PGDASD"
    with pytest.raises(ConferenciaNaoSuportada) as sexta:
        conferencia_simples.valores_devidos(
            pa=202901,
            declaracao=_declaracao(4),
            sublimite_excedido=False,
            rbt12=Decimal(SEXTA),
            anexos={4: "II"},
        )
    assert sexta.value.motivo == "SEXTA_FAIXA"


# -- a condição, termo a termo (cada mutante tem um caso que o mata) --------------------------------------------


@pytest.mark.parametrize(
    ("competencia", "anexo", "faixa", "recusa"),
    [
        ("2029-01", "I", 6, True),
        ("2028-12", "I", 6, False),  # mata `>` no lugar de `>=` e a data trocada
        ("2029-01", "I", 5, False),  # mata a faixa removida ou trocada
        ("2029-01", "II", 6, False),  # mata o anexo removido ou trocado
        ("2029-01", "IV", 6, False),
        ("2033-01", "I", 6, True),
    ],
)
def test_condicao_da_recusa(competencia: str, anexo: str, faixa: int, recusa: bool) -> None:
    tabela = tabela_vigente(competencia_de(competencia))
    alvo = tabela.faixas[anexo][faixa - 1]
    assert alvo.numero == faixa
    if recusa:
        with pytest.raises(DivergenciaDeFontes):
            recusar_divergencia(tabela, anexo, alvo)
    else:
        recusar_divergencia(tabela, anexo, alvo)
    assert INICIO_DIVERGENCIA_ANEXO_I.isoformat() == "2029-01-01"
    assert DIVERGENCIA_ANEXO_I.startswith(
        "divergência LC 214/2025 Anexo XVIII x Res. CGSN 196/2026, Anexo I, 6ª faixa, 2029+; aguarda correção do "
        "CGSN ou da lei"
    )


def test_a_divergencia_ainda_existe_nas_tabelas_carregadas() -> None:
    """Se o CGSN corrigir e a tabela nova chegar com 19,00%, este teste avisa que a recusa já pode sair."""
    nominal = tabela_vigente(competencia_de("2029-01")).faixas["I"][5].aliquota_nominal
    assert nominal == Decimal("18.90")
