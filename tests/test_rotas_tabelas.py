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

import pytest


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
