"""Rotas do motor tributário: cálculo e catálogo pela API.

O que se prova:

- `POST /calcular` devolve valor com 2 casas **e** a memória (modo, fontes) — quem integra vê o critério;
- **alíquota é percentual**: 18 = 18%, e o teste fixa isso com valor exato;
- 0% e base pequena não estouram; arredondamento de metade está fixado;
- entrada inválida é 422 `PEDIDO_INVALIDO`, não 500 — inclusive alíquota > 100 e grupo inexistente;
- `GET /codigos/{grupo}` devolve só os códigos daquele grupo (grupo errado não vaza código de outro);
- `GET /grupos` lista os grupos da tag;
- sem credencial é 401 em todas.
"""

from __future__ import annotations

import pytest


class TestCalcular:
    async def test_icms_dezoito_por_cento(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            "/v1/tributario/calcular",
            json={"tributo": "ICMS", "base": "1000.00", "aliquota": "18"},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["valor"] == "180.00"
        assert corpo["casas"] == 2
        assert corpo["modo"] == "ROUND_HALF_UP"
        assert "leiaute NF-e 4.00" in corpo["fonte_casas"]
        assert "ADR-009" in corpo["fonte_modo"]

    async def test_aliquota_e_percentual(self, cliente, tenant_pronto) -> None:
        """Se fosse fração, 18% de 1000 daria 18000 — o teste fixa o contrato."""
        resposta = await cliente.post(
            "/v1/tributario/calcular",
            json={"tributo": "PIS", "base": "1000.00", "aliquota": "1.65"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.json()["valor"] == "16.50"

    async def test_metade_sobe(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            "/v1/tributario/calcular",
            json={"tributo": "COFINS", "base": "1.00", "aliquota": "0.5"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.json()["valor"] == "0.01"

    @pytest.mark.parametrize(
        "tributo", ["ICMS", "ICMS_ST", "FCP", "DIFAL", "IPI", "ISS", "IBS", "CBS", "IS"]
    )
    async def test_todos_os_tributos(self, cliente, tenant_pronto, tributo: str) -> None:
        resposta = await cliente.post(
            "/v1/tributario/calcular",
            json={"tributo": tributo, "base": "200.00", "aliquota": "10"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["valor"] == "20.00"

    @pytest.mark.parametrize(
        "corpo",
        [
            {"tributo": "ICMS", "base": "0", "aliquota": "18"},
            {"tributo": "ICMS", "base": "1000.00", "aliquota": "101"},
            {"tributo": "NAOEXISTE", "base": "1000.00", "aliquota": "18"},
            {"tributo": "ICMS", "base": "abc", "aliquota": "18"},
            {"tributo": "ICMS", "base": "1000.00"},
        ],
    )
    async def test_entrada_invalida_e_422(self, cliente, tenant_pronto, corpo: dict) -> None:
        resposta = await cliente.post(
            "/v1/tributario/calcular", json=corpo, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422

    async def test_aliquota_com_casas_demais_e_422(self, cliente, tenant_pronto) -> None:
        """O limitador está no schema (string→Decimal); aqui garantimos o código estável."""
        resposta = await cliente.post(
            "/v1/tributario/calcular",
            json={"tributo": "ICMS", "base": "1000.00", "aliquota": "18.123456"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"

    async def test_sem_chave_e_401(self, cliente) -> None:
        resposta = await cliente.post(
            "/v1/tributario/calcular",
            json={"tributo": "ICMS", "base": "1.00", "aliquota": "1"},
        )
        assert resposta.status_code == 401


class TestSimulacao:
    async def test_previa_com_dois_itens(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            "/v1/tributario/simular",
            json={
                "itens": [
                    {"descricao": "A", "quantidade": "2", "valor_unitario": "100.00"},
                    {"quantidade": "1", "valor_unitario": "50.50"},
                ],
                "tributos": [
                    {"tributo": "ICMS", "aliquota": "18"},
                    {"tributo": "PIS", "aliquota": "1.65"},
                ],
            },
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["valor_produtos"] == "250.50"
        assert corpo["total_tributos"] == "49.22"
        assert corpo["total_documento"] == "299.72"
        assert corpo["itens"][0]["total_tributos"] == "39.30"
        assert corpo["itens"][0]["tributos"][0]["modo"] == "ROUND_HALF_UP"
        assert "ADR-009" in corpo["memoria"]["arredondamento"]

    async def test_base_alternativa(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            "/v1/tributario/simular",
            json={
                "itens": [{"quantidade": "1", "valor_unitario": "100.00", "base": "80.00"}],
                "tributos": [{"tributo": "ICMS", "aliquota": "18"}],
            },
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.json()["itens"][0]["base"] == "80.00"
        assert resposta.json()["total_tributos"] == "14.40"

    async def test_sem_tributo_e_422(self, cliente, tenant_pronto) -> None:
        """Sem alíquota a prévia mentiria por omissão."""
        resposta = await cliente.post(
            "/v1/tributario/simular",
            json={
                "itens": [{"quantidade": "1", "valor_unitario": "10.00"}],
                "tributos": [],
            },
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422

    async def test_quantidade_zero_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            "/v1/tributario/simular",
            json={
                "itens": [{"quantidade": "0", "valor_unitario": "10.00"}],
                "tributos": [{"tributo": "ICMS", "aliquota": "18"}],
            },
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422

    async def test_aliquota_acima_de_cem_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            "/v1/tributario/simular",
            json={
                "itens": [{"quantidade": "1", "valor_unitario": "10.00"}],
                "tributos": [{"tributo": "ICMS", "aliquota": "150"}],
            },
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422

    async def test_sem_chave_e_401(self, cliente) -> None:
        resposta = await cliente.post(
            "/v1/tributario/simular",
            json={
                "itens": [{"quantidade": "1", "valor_unitario": "1.00"}],
                "tributos": [{"tributo": "ICMS", "aliquota": "1"}],
            },
        )
        assert resposta.status_code == 401


class TestCodigos:
    async def test_grupo_de_icms(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/tributario/codigos/ICMS40", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200
        assert resposta.json() == {"tag": "CST", "grupo": "ICMS40", "codigos": ["40", "41", "50"]}

    async def test_grupo_de_csosn(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/tributario/codigos/ICMSSN900?tag=CSOSN", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200
        assert "900" in resposta.json()["codigos"]

    async def test_grupo_inexistente_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/tributario/codigos/NAOEXISTE", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"

    async def test_tag_inexistente_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/tributario/codigos/ICMS00?tag=CFOP", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422

    async def test_grupos_da_tag(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get("/v1/tributario/grupos", headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 200
        assert "ICMS00" in resposta.json()

    async def test_grupos_de_tag_invalida_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/tributario/grupos?tag=NCM", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422

    async def test_sem_chave_e_401(self, cliente) -> None:
        assert (await cliente.get("/v1/tributario/codigos/ICMS00")).status_code == 401
        assert (await cliente.get("/v1/tributario/grupos")).status_code == 401
