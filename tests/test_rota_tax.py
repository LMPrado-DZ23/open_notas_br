"""Rotas de simulação tributária: catálogo e recusas de cálculo.

Simulação não é emissão: não toca a SEFIN nem grava documento. Mas as recusas importam — 422 com a
lista de erros quando a base é inválida, e **404** quando não há alíquota de referência para o ano, com
a instrução de informar as alíquotas explicitamente.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from app.api.v1 import tax as rota
from app.core.catalogo_erros import CATALOGO, CodigoErro, ErroDeCliente
from app.tax.rtc import TABELA_ALIQUOTAS
from app.tax.schemas import SimulacaoIn
from fastapi import HTTPException


def _simulacao(**overrides) -> SimulacaoIn:
    """Entrada válida mínima; `overrides` usa Decimal, como o schema exige."""
    base = dict(valor_servico=Decimal("100.00"), ano_fato_gerador=2026)
    base.update(overrides)
    return SimulacaoIn(**base)


class TestAliquotas:
    async def test_lista_ordenada_por_ano(self) -> None:
        saida = await rota.listar_aliquotas()

        anos = [int(a.ano) for a in saida]
        assert anos == sorted(anos)
        assert len(saida) == len(TABELA_ALIQUOTAS)

    async def test_ano_sem_referencia_vira_404_com_instrucao(self) -> None:
        with pytest.raises(HTTPException) as erro:
            await rota.aliquota_do_ano(1900)

        assert erro.value.status_code == 404
        assert "explicitamente" in erro.value.detail

    async def test_ano_com_referencia_devolve(self) -> None:
        ano = min(t.ano for t in TABELA_ALIQUOTAS.values())

        saida = await rota.aliquota_do_ano(ano)

        assert int(saida.ano) == ano


class TestSimulacao:
    async def test_simulacao_valida_devolve_valores(self) -> None:
        saida = await rota.simular(_simulacao())

        assert saida.valido is True
        assert Decimal(saida.base_calculo) == Decimal("100.00")

    async def test_base_negativa_vira_422_com_erros(self) -> None:
        """A rota não escolhe o que mostrar: devolve os erros do motor e a base."""
        with pytest.raises(HTTPException) as erro:
            await rota.simular(_simulacao(desconto_incondicional=Decimal("200.00")))

        assert erro.value.status_code == 422
        assert "erros" in erro.value.detail
        assert "base_calculo" in erro.value.detail

    @pytest.mark.parametrize("ano", [2027, 2100])
    async def test_ano_sem_tabela_e_erro_do_catalogo(self, ano: int) -> None:
        # 2027 saiu da calculadora (V0053): nada de alíquota "padrão" no lugar.
        with pytest.raises(ErroDeCliente) as erro:
            await rota.simular(_simulacao(ano_fato_gerador=ano))

        assert erro.value.codigo is CodigoErro.ALIQUOTA_REFERENCIA_AUSENTE
        assert str(ano) in str(erro.value)
        definicao = CATALOGO[CodigoErro.ALIQUOTA_REFERENCIA_AUSENTE]
        assert (definicao.status, definicao.retryable) == (422, False)

    async def test_outro_erro_de_calculo_continua_422_generico(self) -> None:
        # Só a falta de referência vira código de catálogo; entrada incoerente segue 422 com detail.
        with pytest.raises(HTTPException) as erro:
            await rota.simular(_simulacao(aliquota_cbs=Decimal("0.01")))

        assert erro.value.status_code == 422
        assert "informe as duas alíquotas" in erro.value.detail

    async def test_ano_sem_tabela_com_aliquota_informada_calcula(self) -> None:
        saida = await rota.simular(
            _simulacao(
                ano_fato_gerador=2027,
                aliquota_cbs=Decimal("0.088"),
                aliquota_ibs=Decimal("0.001"),
            )
        )

        assert saida.valido is True
        assert saida.fonte_aliquota == "parâmetro explícito"
        assert Decimal(saida.valor_total) == Decimal("8.90")
        assert saida.aliquota_ibs_uf is None and saida.aliquota_ibs_mun is None


class TestSimulacaoHttp:
    """De ponta a ponta: o corpo do erro é o do catálogo, não um 422 genérico."""

    async def test_2027_sem_aliquota_devolve_codigo_do_catalogo(
        self, cliente, tenant_pronto
    ) -> None:
        resposta = await cliente.post(
            "/v1/tax/simular",
            json={"valor_servico": "1000.00", "ano_fato_gerador": 2027},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 422, resposta.text
        corpo = resposta.json()
        assert corpo["codigo"] == "ALIQUOTA_REFERENCIA_AUSENTE"
        assert corpo["retryable"] is False
        assert "2027" in corpo["detail"]
        assert resposta.headers["content-type"].startswith("application/problem+json")

    async def test_2027_com_aliquota_calcula(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            "/v1/tax/simular",
            json={
                "valor_servico": "1000.00",
                "ano_fato_gerador": 2027,
                "aliquota_cbs": "0.088",
                "aliquota_ibs": "0.001",
            },
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["valor_total"] == "89.00"


class TestClassificacoes:
    async def test_catalogo_sem_filtro_respeita_limite(self) -> None:
        saida = await rota.listar_classificacoes(None, None, 5)

        assert len(saida) <= 5

    async def test_catalogo_com_busca(self) -> None:
        saida = await rota.listar_classificacoes(None, "servi", 5)

        assert isinstance(saida, list)

    async def test_catalogo_com_ano_usa_vigencia(self) -> None:
        saida = await rota.listar_classificacoes(2026, None, 5)

        assert len(saida) <= 5

    async def test_metadados_do_catalogo(self) -> None:
        saida = await rota.catalogo_classificacoes()

        assert saida.total is not None

    async def test_codigo_inexistente_vira_404(self) -> None:
        with pytest.raises(HTTPException) as erro:
            await rota.obter_classificacao("000000", None)

        assert erro.value.status_code == 404

    async def test_codigo_existente_devolve(self) -> None:
        catalogo = await rota.listar_classificacoes(None, None, 1)
        assert catalogo, "catálogo vazio: nada a consultar"

        saida = await rota.obter_classificacao(catalogo[0].codigo, None)

        assert saida.codigo == catalogo[0].codigo
