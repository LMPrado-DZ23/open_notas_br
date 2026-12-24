"""Rota `POST /v1/tributario/simples/previa`: o contrato HTTP da prévia do Simples.

O que se prova:

- caso calculado à mão (Anexo I, RBT12 300.000, mês 25.000): efetiva 5,32%, valor 1.330,00 e a partilha
  com o centavo do resíduo no PIS (fração 0,008 contra 0,002 da Cofins); soma igual ao total;
- a resposta traz memória (passos), fórmula, regra de arredondamento, versão da regra, vigência e fontes
  com sha256;
- cada recusa é 422 com código do catálogo e `motivo` estável: entrada inválida é `PEDIDO_INVALIDO`,
  combinação sem regra é `SIMPLES_NAO_SUPORTADO`, competência fora da tabela é
  `SIMPLES_SEM_TABELA_VIGENTE`;
- sem credencial é 401.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

ROTA = "/v1/tributario/simples/previa"
PEDIDO = {
    "anexo": "I",
    "competencia": "2026-11",
    "rbt12": "300000.00",
    "receita_mes": "25000.00",
}


class TestPrevia:
    async def test_caso_calculado_a_mao(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(ROTA, json=PEDIDO, headers=tenant_pronto["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["faixa"]["numero"] == 2
        assert corpo["faixa"]["texto_original"][1] == "De 180.000,01 a 360.000,00"
        assert corpo["aliquota_efetiva"] == "5.3200"
        assert corpo["valor_devido"] == "1330.00"
        partes = {parte["tributo"]: parte for parte in corpo["partilha"]}
        assert partes["PIS/Pasep"]["valor"] == "36.71"
        assert partes["PIS/Pasep"]["ajuste_residuo"] == "0.01"
        assert partes["Cofins"]["valor"] == "169.44"
        assert sum(Decimal(parte["valor"]) for parte in corpo["partilha"]) == Decimal("1330.00")
        assert corpo["versao_regra"] == "LC123-LC155-2018"
        assert corpo["vigencia_inicio"] == "2018-01-01"
        assert corpo["vigencia_fim_exclusivo"] == "2027-01-01"
        assert "art. 18" in corpo["fonte_formula"]
        assert "maior resto" in corpo["regra_arredondamento"]
        assert any("5.3200%" in passo for passo in corpo["passos"])
        hashes = {fonte["arquivo"]: fonte["sha256"] for fonte in corpo["fontes"]}
        assert hashes["sources/oficiais/lc123/lcp123.htm"].startswith("5f5869f4")

    @pytest.mark.parametrize(
        ("mudanca", "codigo", "motivo"),
        [
            ({"anexo": "VI"}, "PEDIDO_INVALIDO", "SIMPLES_ANEXO_INEXISTENTE"),
            ({"competencia": "2026-13"}, "PEDIDO_INVALIDO", "SIMPLES_COMPETENCIA_INVALIDA"),
            ({"rbt12": "0"}, "PEDIDO_INVALIDO", "SIMPLES_ENTRADA_INVALIDA"),
            (
                {"competencia": "2017-12"},
                "SIMPLES_SEM_TABELA_VIGENTE",
                "SIMPLES_COMPETENCIA_SEM_TABELA",
            ),
            ({"rbt12": "4800000.01"}, "SIMPLES_NAO_SUPORTADO", "SIMPLES_ACIMA_DO_TETO"),
            ({"rbt12": "4000000.00"}, "PEDIDO_INVALIDO", "SIMPLES_SUBLIMITE_NAO_INFORMADO"),
            (
                {"rbt12": "4000000.00", "sublimite_excedido": True},
                "SIMPLES_NAO_SUPORTADO",
                "SIMPLES_SUBLIMITE_EXCEDIDO_NAO_SUPORTADO",
            ),
            (
                {
                    "rbt12": "4000000.00",
                    "sublimite_excedido": False,
                    "sublimite_estadual": "3600000",
                    "receita_acumulada_ano": "25000.00",
                },
                "PEDIDO_INVALIDO",
                "SIMPLES_SUBLIMITE_INVALIDO",
            ),
            ({"fator_r": "0.28"}, "SIMPLES_NAO_SUPORTADO", "SIMPLES_FATOR_R_NAO_SUPORTADO"),
            (
                {"sublimite_estadual": "1800000"},
                "SIMPLES_NAO_SUPORTADO",
                "SIMPLES_SUBLIMITE_NAO_SUPORTADO",
            ),
            (
                {"anexo": "III", "substituicao_tributaria": True},
                "SIMPLES_NAO_SUPORTADO",
                "SIMPLES_ST_NAO_SUPORTADA",
            ),
            (
                {"anexo": "III", "monofasico": True},
                "SIMPLES_NAO_SUPORTADO",
                "SIMPLES_MONOFASICO_NAO_SUPORTADO",
            ),
        ],
    )
    async def test_recusas_tem_codigo_e_motivo(
        self, cliente, tenant_pronto, mudanca: dict[str, object], codigo: str, motivo: str
    ) -> None:
        resposta = await cliente.post(
            ROTA, json={**PEDIDO, **mudanca}, headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 422, resposta.text
        corpo = resposta.json()
        assert corpo["codigo"] == codigo
        assert corpo["motivo"] == motivo
        assert corpo["retryable"] is False
        if codigo != "PEDIDO_INVALIDO":
            assert corpo["fonte_faltante"]

    async def test_sexta_faixa_com_sublimite_nao_excedido_calcula(
        self, cliente, tenant_pronto
    ) -> None:
        """O mesmo caso de `test_sexta_faixa_icms_pela_quinta_faixa`, pela rota: ICMS 405,94 de 1.360,94."""
        resposta = await cliente.post(
            ROTA,
            json={
                **PEDIDO,
                "rbt12": "4000000.00",
                "receita_mes": "10000.00",
                "sublimite_excedido": False,
            },
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["valor_devido"] == "1360.94"
        partes = {parte["tributo"]: parte["valor"] for parte in corpo["partilha"]}
        assert partes["ICMS"] == "405.94"
        assert any("21, III, b" in passo for passo in corpo["passos"])

    async def test_sexta_faixa_de_2027_com_sublimite_nao_excedido_calcula(
        self, cliente, tenant_pronto
    ) -> None:
        """Ponto de encontro: o campo `sublimite_excedido` (prévia da LC 123) com as tabelas de 2027 da Resolução
        CGSN 196/2026. Na 6ª faixa do Anexo I o ICMS e o IBS são traço; com o sublimite não excedido saem da 5ª
        faixa (Res. CGSN 140/2018, art. 21, IV, redação da 190/2026), e a rota devolve o mesmo que a função."""
        from app.tributario.simples_previa import calcular_previa

        pedido = {
            **PEDIDO,
            "competencia": "2027-01",
            "rbt12": "4000000.00",
            "sublimite_excedido": False,
        }
        resposta = await cliente.post(ROTA, json=pedido, headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        esperado = calcular_previa(**{k: v for k, v in pedido.items()})
        assert corpo["valor_devido"] == str(esperado.valor_devido)
        partes = {parte["tributo"]: Decimal(parte["valor"]) for parte in corpo["partilha"]}
        assert partes == {parte.tributo: parte.valor for parte in esperado.partilha}
        assert partes["ICMS"] > 0 and partes["IBS"] > 0
        assert sum(partes.values()) == Decimal(corpo["valor_devido"])
        assert any("21, III, b" in passo and "IV" in passo for passo in corpo["passos"])

    @pytest.mark.parametrize(
        "mudanca",
        [
            {"competencia": "0000-01"},
            {"receita_mes": "1E+999999"},
            {"rbt12": "1E+30"},
            {"receita_mes": "1000.001"},
        ],
    )
    async def test_valor_que_passa_no_modelo_nao_vira_500(
        self, cliente, tenant_pronto, mudanca: dict[str, object]
    ) -> None:
        """Antes: `0000-01` levantava ValueError e `1E+999999` InvalidOperation, ambos 500."""
        resposta = await cliente.post(
            ROTA, json={**PEDIDO, **mudanca}, headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 422, resposta.text
        corpo = resposta.json()
        assert corpo["codigo"] == "PEDIDO_INVALIDO"
        assert corpo["motivo"] in ("SIMPLES_COMPETENCIA_INVALIDA", "SIMPLES_ENTRADA_INVALIDA")

    @pytest.mark.parametrize("mudanca", [{"rbt12": "NaN"}, {"receita_mes": "Infinity"}])
    async def test_nan_e_infinito_param_no_modelo(
        self, cliente, tenant_pronto, mudanca: dict[str, object]
    ) -> None:
        """O modelo HTTP já recusa NaN e infinito (validação do Pydantic, 422): nem chega ao cálculo."""
        resposta = await cliente.post(
            ROTA, json={**PEDIDO, **mudanca}, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422, resposta.text

    async def test_sem_chave_e_401(self, cliente) -> None:
        assert (await cliente.post(ROTA, json=PEDIDO)).status_code == 401
