"""A conferência do PGDAS-D com a prévia do Simples é um ponto único e não sobrevive à apuração segregada.

Hoje `conferencia_simples.valores_devidos` soma a receita por anexo inteiro e liga a substituição tributária para o anexo
todo. O lote do Simples completo traz `POST /v1/tributario/simples/apuracao`, que segrega por atividade. Quando ele
entrar, manter a conferência por anexo inteiro tiraria o ICMS de toda a receita do anexo: o teste abaixo falha nesse dia.
Nada daquele lote é importado aqui.
"""

from __future__ import annotations

import importlib.util
from decimal import Decimal

import pytest
from app.integra_contador import conferencia_simples
from app.integra_contador.pgdasd import Declaracao
from app.main import criar_app
from app.tributario.simples import NaoSuportado

ROTA_SEGREGADA = "/v1/tributario/simples/apuracao"


def _apuracao_segregada_existe() -> bool:
    modulo = importlib.util.find_spec("app.tributario.simples_apuracao") is not None
    rota = ROTA_SEGREGADA in criar_app().openapi()["paths"]
    return modulo or rota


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


def test_hoje_a_estrategia_e_por_anexo_inteiro_e_a_previa_ainda_recusa_a_substituicao() -> None:
    assert conferencia_simples.ESTRATEGIA == "anexo_inteiro"
    declaracao = Declaracao.model_validate(
        {
            "receitaPaCompetenciaInterno": "1000.00",
            "receitaPaCompetenciaExterno": "0.00",
            "estabelecimentos": [
                {
                    "cnpjCompleto": "11222333000181",
                    "atividades": [
                        {
                            "idAtividade": 2,  # com substituição tributária
                            "valorAtividade": "400.00",
                            "receitasAtividade": [{"valor": "400.00"}],
                        },
                        {
                            "idAtividade": 1,  # sem substituição, mesmo anexo
                            "valorAtividade": "600.00",
                            "receitasAtividade": [{"valor": "600.00"}],
                        },
                    ],
                }
            ],
        }
    )
    # Hoje a prévia recusa a substituição tributária (sem fonte da segregação): o anexo inteiro vai à prévia com o
    # ST ligado e ela recusa. Quando a prévia passar a calcular o caso, o anexo inteiro tiraria o ICMS de toda a receita.
    with pytest.raises(NaoSuportado):
        conferencia_simples.valores_devidos(
            pa=202610, declaracao=declaracao, rbt12=Decimal("120000"), anexos={1: "I", 2: "I"}
        )
