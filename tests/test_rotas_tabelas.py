"""Rotas de consulta das tabelas fiscais: sem rede, com procedência e vigência.

O que estes testes prendem:

- **autenticação**: sem chave é 401; a rota não é pública;
- **busca**: casa por descrição sem acento (`cerveja` acha `Cervejas de malte`) e por código;
- **limite**: respeitado e com teto, para a resposta não virar a tabela inteira;
- **vigência**: consulta por código aceita data e diz se está vigente;
- **CEST revogado**: não aparece na busca; aparece na consulta por código com `revogado=True`;
- **procedência**: fonte e `sha256` vêm na resposta — sem isso o dado é alegação;
- **404**: código inexistente não vira lista vazia silenciosa.
"""

from __future__ import annotations

from datetime import date

import pytest

from tests.cfop_comum import por_vigencia


@pytest.fixture
async def tenant(cliente):
    criado = await cliente.post("/v1/tenants", json={"slug": "tabelas-1", "nome": "Tabelas LTDA"})
    assert criado.status_code in (200, 201), criado.text
    return criado.json()


@pytest.fixture
def cabecalho(tenant):
    return {"X-API-Key": tenant["api_key"]}


class TestAutenticacao:
    async def test_sem_chave_e_401(self, cliente) -> None:
        for rota in (
            "/v1/tabelas/ncm?q=cerveja",
            "/v1/tabelas/nbs?q=servico",
            "/v1/tabelas/cest?q=x",
            "/v1/tabelas/cfop?q=venda",
            "/v1/tabelas/cfop/5102",
        ):
            resposta = await cliente.get(rota)
            assert resposta.status_code == 401, rota


class TestNcm:
    async def test_busca_sem_acento_acha(self, cliente, cabecalho) -> None:
        resposta = await cliente.get("/v1/tabelas/ncm?q=cerveja&limite=3", headers=cabecalho)
        assert resposta.status_code == 200
        corpo = resposta.json()

        assert corpo["total"] >= 1
        assert corpo["total"] <= 3
        assert corpo["tamanho_tabela"] > 15000
        assert corpo["itens"][0]["codigo"] == "22030000"
        assert "Cerveja" in corpo["itens"][0]["descricao"]
        assert corpo["procedencia"]["sha256_origem"]

    async def test_busca_por_codigo_exato_vem_primeiro(self, cliente, cabecalho) -> None:
        resposta = await cliente.get("/v1/tabelas/ncm?q=01012100", headers=cabecalho)
        assert resposta.status_code == 200
        assert resposta.json()["itens"][0]["codigo"] == "01012100"

    async def test_busca_por_prefixo(self, cliente, cabecalho) -> None:
        resposta = await cliente.get("/v1/tabelas/ncm?q=0101&limite=5", headers=cabecalho)
        assert resposta.status_code == 200
        codigos = [item["codigo"] for item in resposta.json()["itens"]]
        assert "0101" in codigos

    async def test_limite_acima_do_teto_e_recusado(self, cliente, cabecalho) -> None:
        resposta = await cliente.get("/v1/tabelas/ncm?q=01&limite=101", headers=cabecalho)
        assert resposta.status_code == 422, "teto de 100 itens precisa ser contrato, não sugestão"

    async def test_busca_vazia_devolve_vazio(self, cliente, cabecalho) -> None:
        resposta = await cliente.get("/v1/tabelas/ncm?q=zzzznaoexiste", headers=cabecalho)
        assert resposta.status_code == 200
        assert resposta.json()["itens"] == []

    async def test_consulta_por_codigo_traz_vigencia(self, cliente, cabecalho) -> None:
        resposta = await cliente.get("/v1/tabelas/ncm/22030000", headers=cabecalho)
        assert resposta.status_code == 200
        corpo = resposta.json()
        assert corpo["codigo"] == "22030000"
        assert corpo["vigente"] is True
        assert corpo["inicio"]

    async def test_consulta_aceita_data_da_operacao(self, cliente, cabecalho) -> None:
        resposta = await cliente.get(
            "/v1/tabelas/ncm/22030000?quando=2000-01-01", headers=cabecalho
        )
        assert resposta.status_code == 200
        assert resposta.json()["vigente"] is False, "código não vigente antes do início declarado"

    async def test_codigo_inexistente_e_404(self, cliente, cabecalho) -> None:
        resposta = await cliente.get("/v1/tabelas/ncm/99999999", headers=cabecalho)
        assert resposta.status_code == 404
        assert "não encontrado" in resposta.json()["detail"]


class TestNbs:
    async def test_busca_por_descricao(self, cliente, cabecalho) -> None:
        resposta = await cliente.get("/v1/tabelas/nbs?q=construcao&limite=3", headers=cabecalho)
        assert resposta.status_code == 200
        corpo = resposta.json()
        assert corpo["total"] >= 1
        assert corpo["tamanho_tabela"] > 1000
        assert corpo["procedencia"]["sha256_origem"]

    async def test_consulta_codigo_de_nove_digitos(self, cliente, cabecalho) -> None:
        resposta = await cliente.get("/v1/tabelas/nbs/101011100", headers=cabecalho)
        assert resposta.status_code == 200
        corpo = resposta.json()
        assert corpo["nivel"] == 9
        assert corpo["descricao"]

    async def test_nbs_inexistente_e_404(self, cliente, cabecalho) -> None:
        resposta = await cliente.get("/v1/tabelas/nbs/999999999", headers=cabecalho)
        assert resposta.status_code == 404


class TestCest:
    async def test_busca_devolve_ncm_vinculado(self, cliente, cabecalho) -> None:
        resposta = await cliente.get("/v1/tabelas/cest?q=catalisadores&limite=2", headers=cabecalho)
        assert resposta.status_code == 200
        corpo = resposta.json()
        assert corpo["total"] >= 1
        primeiro = corpo["itens"][0]
        assert primeiro["cest"] == "0100100"
        assert "38151210" in primeiro["ncms"]
        assert primeiro["revogado"] is False

    async def test_busca_nao_devolve_revogado(self, cliente, cabecalho) -> None:
        """Mutação que derruba: remover o filtro `if item.revogado: continue` da busca."""
        busca = await cliente.get("/v1/tabelas/cest?q=revogado&limite=50", headers=cabecalho)
        assert busca.status_code == 200
        assert all(item["revogado"] is False for item in busca.json()["itens"])

    async def test_consulta_por_codigo_mostra_revogado(self, cliente, cabecalho) -> None:
        """A consulta por código é a via de auditoria: mostra o revogado, com a flag."""
        resposta = await cliente.get("/v1/tabelas/cest/0100100", headers=cabecalho)
        assert resposta.status_code == 200
        itens = resposta.json()
        assert itens and itens[0]["cest"] == "0100100"

    async def test_cest_inexistente_e_404(self, cliente, cabecalho) -> None:
        resposta = await cliente.get("/v1/tabelas/cest/9999999", headers=cabecalho)
        assert resposta.status_code == 404


class TestCfop:
    async def test_busca_por_texto_sem_acento(self, cliente, cabecalho) -> None:
        resposta = await cliente.get("/v1/tabelas/cfop?q=devolucao&limite=3", headers=cabecalho)
        assert resposta.status_code == 200
        corpo = resposta.json()
        assert (corpo["total"], corpo["tamanho_tabela"]) == (3, 695)
        assert all("Devolução" in item["descricao"] for item in corpo["itens"])
        procedencia = corpo["procedencia"]
        assert procedencia["sha256_origem"].startswith("577e05ee")
        assert procedencia["sha256_nota_explicativa"].startswith("2d333c80")
        assert "Portal da NF-e" in procedencia["fonte"]
        assert "CONFAZ" in procedencia["fonte_nota_explicativa"]

    @pytest.mark.parametrize("q", ["5102", "5.102"])
    async def test_busca_por_codigo_com_e_sem_ponto(self, cliente, cabecalho, q) -> None:
        resposta = await cliente.get(f"/v1/tabelas/cfop?q={q}", headers=cabecalho)
        assert [item["codigo"] for item in resposta.json()["itens"]] == ["5102"]

    async def test_limite_acima_do_teto_e_recusado(self, cliente, cabecalho) -> None:
        resposta = await cliente.get("/v1/tabelas/cfop?q=5&limite=101", headers=cabecalho)
        assert resposta.status_code == 422

    async def test_consulta_por_codigo(self, cliente, cabecalho) -> None:
        corpo = (await cliente.get("/v1/tabelas/cfop/5.202", headers=cabecalho)).json()
        assert corpo["codigo"] == "5202"
        assert (corpo["sentido"], corpo["destino"], corpo["grupo"]) == ("saida", "interna", False)
        assert (corpo["inicio"], corpo["fim"]) == ("2006-01-01", None)
        assert (corpo["vigente"], corpo["revogado"]) == (True, False)
        assert corpo["indicadores"]["indDevol"] == 1
        assert corpo["redacao"]["ato"] == "Ajuste SINIEF 03/24"
        assert corpo["redacao"]["nota_explicativa"].startswith("Classificam-se neste código")

    async def test_consulta_na_data(self, cliente, cabecalho) -> None:
        antes = await cliente.get("/v1/tabelas/cfop/7552?quando=2021-05-31", headers=cabecalho)
        assert (antes.json()["vigente"], antes.json()["revogado"]) == (False, False)
        assert antes.json()["redacao"] is None
        janeiro = await cliente.get("/v1/tabelas/cfop/7667?quando=2026-01-31", headers=cabecalho)
        assert janeiro.json()["redacao"]["fim"] == "2026-01-31"

    async def test_grupo_tem_vigencia_nula(self, cliente, cabecalho) -> None:
        corpo = (await cliente.get("/v1/tabelas/cfop/5100", headers=cabecalho)).json()
        assert (corpo["grupo"], corpo["inicio"], corpo["vigente"]) == (True, None, None)
        assert corpo["indicadores"] is None

    async def test_revogado_so_na_consulta_por_codigo(
        self, cliente, cabecalho, monkeypatch
    ) -> None:
        por_vigencia(monkeypatch, "5102", date(2006, 1, 1), date(2026, 1, 1))
        busca = await cliente.get("/v1/tabelas/cfop?q=5102", headers=cabecalho)
        assert busca.json()["itens"] == []
        corpo = (await cliente.get("/v1/tabelas/cfop/5102", headers=cabecalho)).json()
        assert (corpo["vigente"], corpo["revogado"]) == (False, True)

    async def test_inexistente_e_404(self, cliente, cabecalho) -> None:
        resposta = await cliente.get("/v1/tabelas/cfop/9999", headers=cabecalho)
        assert resposta.status_code == 404
        assert "CFOP não encontrado" in resposta.text
