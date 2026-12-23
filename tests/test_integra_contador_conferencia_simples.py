"""A conferência do PGDAS-D é um ponto único, e depois da junção com o Simples completo é a apuração segregada.

Antes, `conferencia_simples.valores_devidos` somava a receita por anexo inteiro e ligava a substituição tributária para
o anexo todo. O lote do Simples completo trouxe `POST /v1/tributario/simples/apuracao`, que segrega por atividade, e a
prévia passou a calcular a substituição: por anexo inteiro o ICMS de toda a receita do anexo sairia. Aqui se prova que
a estratégia mudou, que a conferência dá o mesmo que a apuração segregada e que a substituição não sai do anexo inteiro.
"""

from __future__ import annotations

import importlib.util
from decimal import Decimal
from typing import Any

import pytest
from app.integra_contador import conferencia_simples
from app.integra_contador.pgdasd import CODIGO_DO_TRIBUTO, ConferenciaNaoSuportada, Declaracao
from app.main import criar_app
from app.tributario.simples import NaoSuportado
from app.tributario.simples_apuracao import apurar
from app.tributario.simples_previa import calcular_previa

from tests.simples_comum import apuracao, estabelecimento, parcela, serie

ROTA_SEGREGADA = "/v1/tributario/simples/apuracao"


def _apuracao_segregada_existe() -> bool:
    modulo = importlib.util.find_spec("app.tributario.simples_apuracao") is not None
    rota = ROTA_SEGREGADA in criar_app().openapi()["paths"]
    return modulo or rota


def _declaracao(*atividades: tuple[int, str]) -> Declaracao:
    total = sum((Decimal(valor) for _, valor in atividades), Decimal("0.00"))
    return Declaracao.model_validate(
        {
            "receitaPaCompetenciaInterno": str(total),
            "receitaPaCompetenciaExterno": "0.00",
            "estabelecimentos": [
                {
                    "cnpjCompleto": "11222333000181",
                    "atividades": [
                        {
                            "idAtividade": id_atividade,
                            "valorAtividade": valor,
                            "receitasAtividade": [{"valor": valor}],
                        }
                        for id_atividade, valor in atividades
                    ],
                }
            ],
        }
    )


def test_conferencia_por_anexo_inteiro_nao_sobrevive_a_apuracao_segregada() -> None:
    if _apuracao_segregada_existe():
        assert conferencia_simples.ESTRATEGIA != "anexo_inteiro", (
            "a apuração segregada do Simples existe: troque `conferencia_simples.valores_devidos` por ela; por "
            "anexo inteiro o ICMS de toda a receita do anexo sairia"
        )


def test_o_ponto_unico_e_o_que_a_rota_chama() -> None:
    import inspect

    from app.api.v1 import integra_contador as rotas

    fonte = inspect.getsource(rotas)
    assert "conferencia_simples.valores_devidos(" in fonte
    assert "calcular_previa" not in fonte  # a rota não chama a prévia por fora do ponto único


@pytest.mark.parametrize(
    ("atividades", "anexos", "parcelas"),
    [
        # Revenda (I) e indústria (II) no mesmo mês: cada uma é uma parcela, arredondada por tributo.
        (
            [(1, "600.00"), (4, "400.00")],
            {1: "I", 4: "II"},
            [("revenda", "600.00"), ("industria", "400.00")],
        ),
        # Duas atividades do mesmo anexo: soma das parcelas, e não o anexo inteiro de uma vez.
        (
            [(16, "333.33"), (17, "666.67")],
            {16: "IV", 17: "IV"},
            [("servico_anexo_iv", "333.33"), ("servico_anexo_iv", "666.67")],
        ),
        # Anexo III na 5ª faixa: ISS acima do teto, nota (*) aplicada pela mesma regra da apuração.
        ([(14, "100000.00")], {14: "III"}, [("servico_anexo_iii", "100000.00")]),
    ],
)
@pytest.mark.parametrize("rbt12", ["120000.00", "2100000.00"])
def test_ponto_de_encontro_a_conferencia_e_a_apuracao_segregada(
    atividades: list[tuple[int, str]],
    anexos: dict[int, Any],
    parcelas: list[tuple[str, str]],
    rbt12: str,
) -> None:
    """A conferência (Integra Contador) e `apurar` (Simples completo) dão o mesmo valor por tributo.

    A apuração recebe 12 meses do ano anterior cuja soma é o RBT12 da conferência, e nada no ano: sem sublimite nem
    limite em jogo, só a faixa decide, como na conferência.
    """
    assert conferencia_simples.ESTRATEGIA == "segregada_por_atividade"
    mensal = Decimal(rbt12) / 12
    resultado = apurar(
        apuracao(
            "2026-01",
            serie("2025-12", [mensal] * 12),
            estabelecimento(*(parcela(atividade, valor) for atividade, valor in parcelas)),
        )
    )
    esperado = {
        CODIGO_DO_TRIBUTO[total.tributo]: total.devido
        for total in resultado.total_por_tributo
        if total.devido > 0
    }
    conferidos = conferencia_simples.valores_devidos(
        pa=202601,
        declaracao=_declaracao(*atividades),
        sublimite_excedido=False,
        rbt12=Decimal(rbt12),
        anexos=anexos,
    )
    assert {valor.codigoTributo: valor.valor for valor in conferidos} == esperado
    assert sum(esperado.values(), Decimal("0")) == resultado.valor_devido


def test_substituicao_nao_tira_o_icms_do_anexo_inteiro() -> None:
    """Contraprova do perigo: a prévia agora calcula a substituição (ICMS fora) para a receita que receber; mandar o
    anexo inteiro com ST ligada tiraria o ICMS também da atividade 1, sem ST. A conferência recusa tudo, sem valor
    parcial, quando a receita da atividade 2 não traz a qualificação por tributo."""
    sem_icms = calcular_previa(
        anexo="I",
        competencia="2026-10",
        rbt12="120000",
        receita_mes="1000.00",
        substituicao_tributaria=True,
    )
    assert "ICMS" not in {parte.tributo for parte in sem_icms.partilha}
    with pytest.raises(NaoSuportado) as erro:
        conferencia_simples.valores_devidos(
            pa=202610,
            declaracao=_declaracao((2, "400.00"), (1, "600.00")),
            sublimite_excedido=False,
            rbt12=Decimal("120000"),
            anexos={1: "I", 2: "I"},
        )
    assert erro.value.codigo == "SIMPLES_ST_NAO_SUPORTADA"
    assert erro.value.fonte_faltante is not None
    assert "/simples/apuracao" in erro.value.fonte_faltante


def test_sexta_faixa_e_recusa_porque_o_sublimite_nao_vem_na_conferencia() -> None:
    with pytest.raises(ConferenciaNaoSuportada) as erro:
        conferencia_simples.valores_devidos(
            pa=202610,
            declaracao=_declaracao((1, "1000.00")),
            sublimite_excedido=False,
            rbt12=Decimal("4000000.00"),
            anexos={1: "I"},
        )
    assert erro.value.motivo == "SEXTA_FAIXA"
    assert "21, III, b" in str(erro.value)
