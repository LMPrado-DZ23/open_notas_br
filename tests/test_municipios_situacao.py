"""Por onde cada cidade emite e o que foi provado nela, na consulta pública `GET /v1/municipios`."""

from __future__ import annotations

import json
from datetime import date

import pytest
from app.api.v1 import municipios as rota
from app.db.models.municipio import MunicipioNFSe, ProvedorNFSe
from app.nfse import cidade

#: Águas Lindas de Goiás: aderente, com a autorização real de `docs/REFERENCIAS.md` §15.
PROVADA = "5200258"
#: Goiânia: aderente, sem autorização real.
ADERENTE = "5208707"
#: Acrelândia/AC: não aderente na planilha de adesão.
PROPRIA = "1200013"
FONTE = "https://servicodados.ibge.gov.br/api/v1/localidades/municipios"


async def _registrar(sessao, codigo: str, provedor: ProvedorNFSe, **campos) -> None:
    sessao.add(
        MunicipioNFSe(
            codigo_ibge=codigo,
            nome=f"Cidade {codigo}",
            uf="AC",
            provedor=provedor,
            fonte_url=FONTE,
            **campos,
        )
    )
    await sessao.commit()


async def _obter(cliente, codigo: str) -> dict:
    resposta = await cliente.get(f"/v1/municipios/{codigo}")
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


class TestSemRegistro:
    async def test_cidade_do_ibge_responde_200_com_a_situacao(self, cliente) -> None:
        corpo = await _obter(cliente, ADERENTE)

        assert (corpo["nome"], corpo["uf"], corpo["emissao"]) == ("Goiânia", "GO", "nacional")
        assert corpo["registrado"] is False
        assert "Em produção, o operador ainda precisa conferir" in corpo["motivo"]
        for campo in ("provedor", "exige_credencial_municipal", "fonte_url", "encoding"):
            assert corpo[campo] is None, campo
        assert corpo["homologado"] is False
        assert corpo["fonte"] == {"nome": cidade.FONTE_ADESAO, "data": "2026-11-24"}
        assert "GET /v2/capacidades" in corpo["regra_por_empresa"]

    async def test_sistema_proprio_sem_cadastro_nao_e_atendida(self, cliente) -> None:
        corpo = await _obter(cliente, PROPRIA)

        assert corpo["emissao"] == "nao_atendida"
        assert "prefeitura" in corpo["motivo"]
        assert "municipios_nfse" not in corpo["motivo"]
        assert corpo["comprovacao"]["nivel"] is None

    async def test_codigo_fora_do_ibge_segue_404(self, cliente) -> None:
        assert (await cliente.get("/v1/municipios/9999999")).status_code == 404


class TestVigencia:
    async def test_antes_do_inicio_da_adesao_e_indefinida(self, cliente, monkeypatch) -> None:
        monkeypatch.setattr(rota, "hoje_em_brasilia", lambda: date(2020, 1, 1))

        corpo = await _obter(cliente, PROVADA)

        assert corpo["emissao"] == "indefinida"
        assert corpo["motivo"].startswith("A planilha de adesão")
        assert corpo["comprovacao"]["nivel"] is None


class TestSistemaProprio:
    async def test_so_homologacao_avisa_que_producao_nao(self, cliente, sessao_db) -> None:
        await _registrar(
            sessao_db,
            PROPRIA,
            ProvedorNFSe.ABRASF_2_04,
            url_homologacao="https://nfse.exemplo.com.br/ws",
        )

        corpo = await _obter(cliente, PROPRIA)

        assert corpo["emissao"] == "municipal"
        assert corpo["registrado"] is True
        assert "Em produção ainda não" in corpo["motivo"]
        assert corpo["comprovacao"]["nivel"] == "simulador"

    async def test_so_endereco_de_producao_e_municipal_e_avisa(self, cliente, sessao_db) -> None:
        """`/v2/capacidades` em produção atende este registro: a consulta não pode dizer que não."""
        await _registrar(
            sessao_db,
            PROPRIA,
            ProvedorNFSe.ABRASF_2_04,
            url_producao="https://nfse.exemplo.com.br/ws",
            homologado=True,
        )

        corpo = await _obter(cliente, PROPRIA)

        assert corpo["emissao"] == "municipal"
        assert "não há como testar em homologação" in corpo["motivo"]
        assert "Em produção ainda não" not in corpo["motivo"]

    @pytest.mark.parametrize("homologado", [True, False])
    async def test_so_producao_com_credencial_diz_o_motivo_da_credencial(
        self, cliente, sessao_db, homologado
    ) -> None:
        await _registrar(
            sessao_db,
            PROPRIA,
            ProvedorNFSe.ABRASF_2_04,
            url_producao="https://nfse.exemplo.com.br/ws",
            homologado=homologado,
            exige_credencial_municipal=True,
        )

        corpo = await _obter(cliente, PROPRIA)

        assert corpo["emissao"] == "nao_atendida"
        assert "exige usuário e senha" in corpo["motivo"]

    async def test_habilitada_em_producao_nao_avisa(self, cliente, sessao_db) -> None:
        await _registrar(
            sessao_db,
            PROPRIA,
            ProvedorNFSe.ABRASF_2_04,
            url_homologacao="https://nfse.exemplo.com.br/ws",
            url_producao="https://nfse.exemplo.com.br/ws",
            homologado=True,
        )

        corpo = await _obter(cliente, PROPRIA)

        assert corpo["emissao"] == "municipal"
        assert "Em produção ainda não" not in corpo["motivo"]
        # `homologado` do registro não é prova: a prova sai do arquivo versionado.
        assert corpo["comprovacao"]["nivel"] == "simulador"

    @pytest.mark.parametrize(
        ("provedor", "campos", "trecho"),
        [
            (ProvedorNFSe.GINFES, {}, "não tem driver"),
            (ProvedorNFSe.GINFES, {"exige_credencial_municipal": True}, "não tem driver"),
            (
                ProvedorNFSe.ABRASF_2_04,
                {"url_homologacao": "https://a.exemplo.com.br", "exige_credencial_municipal": True},
                "usuário e senha",
            ),
            (ProvedorNFSe.ABRASF_2_04, {}, "incompleto"),
        ],
    )
    async def test_sem_caminho_diz_por_que(
        self, cliente, sessao_db, provedor, campos, trecho
    ) -> None:
        await _registrar(sessao_db, PROPRIA, provedor, **campos)

        corpo = await _obter(cliente, PROPRIA)

        assert corpo["emissao"] == "nao_atendida"
        assert trecho in corpo["motivo"]
        assert corpo["comprovacao"]["nivel"] is None


class TestComprovacao:
    async def test_so_a_cidade_autorizada_tem_homologacao_real(self, cliente) -> None:
        provada = await _obter(cliente, PROVADA)
        outra = await _obter(cliente, ADERENTE)

        assert provada["comprovacao"]["nivel"] == "homologacao_real"
        assert "1.01" in provada["comprovacao"]["detalhe"]
        assert provada["comprovacao"]["data"] == "2026-11-25"
        assert "§15" in provada["comprovacao"]["fonte"]
        assert outra["comprovacao"]["nivel"] == "simulador"

    def test_o_arquivo_versionado_so_declara_o_que_existe(self) -> None:
        dados = cidade.comprovacoes()

        assert [c["codigo_ibge"] for c in dados["cidades"]] == [PROVADA]
        for prova in dados["simulador"].values():
            assert (cidade.RAIZ / prova).is_file(), prova
        assert "## 15." in (cidade.RAIZ / "docs/REFERENCIAS.md").read_text(encoding="utf-8")

    def test_sem_teste_registrado_o_simulador_nao_e_declarado(self, monkeypatch) -> None:
        dados = {"simulador": {}, "cidades": []}
        monkeypatch.setattr(cidade, "comprovacoes", lambda: dados)

        prova = cidade.comprovacao(ADERENTE, "nacional", "nacional")

        assert prova["nivel"] is None


class TestListagem:
    @pytest.fixture
    async def registradas(self, sessao_db):
        for codigo in (PROVADA, ADERENTE, PROPRIA):
            await _registrar(sessao_db, codigo, ProvedorNFSe.NACIONAL_REST)

    async def test_traz_os_mesmos_campos_do_detalhe(self, cliente, registradas) -> None:
        itens = (await cliente.get("/v1/municipios")).json()["itens"]

        por_codigo = {item["codigo_ibge"]: item for item in itens}
        assert por_codigo[PROVADA] == await _obter(cliente, PROVADA)

    async def test_filtra_por_emissao_com_paginacao(self, cliente, registradas) -> None:
        url = "/v1/municipios?emissao=nacional&limite=1&deslocamento=1"
        corpo = (await cliente.get(url)).json()

        assert corpo["total"] == 2
        assert [item["codigo_ibge"] for item in corpo["itens"]] == [ADERENTE]
        proprias = (await cliente.get("/v1/municipios?emissao=nao_atendida&uf=ac")).json()
        assert [item["codigo_ibge"] for item in proprias["itens"]] == [PROPRIA]

    async def test_emissao_desconhecida_da_422(self, cliente) -> None:
        assert (await cliente.get("/v1/municipios?emissao=sim")).status_code == 422

    async def test_registro_fora_do_ibge_fica_indefinido(self, cliente, sessao_db) -> None:
        await _registrar(sessao_db, "9999950", ProvedorNFSe.ABRASF_2_04)

        corpo = await _obter(cliente, "9999950")

        assert corpo["emissao"] == "indefinida"
        assert "IBGE" in corpo["motivo"]


class TestTodasAsCidades:
    async def _listar(self, cliente, **params) -> dict:
        resposta = await cliente.get("/v1/municipios", params={"abrangencia": "todas", **params})
        assert resposta.status_code == 200, resposta.text
        return resposta.json()

    async def test_traz_as_cidades_do_ibge_sem_registro(self, cliente) -> None:
        corpo = await self._listar(cliente, uf="go", nome="goiân")

        assert corpo["abrangencia"] == "todas"
        por_codigo = {item["codigo_ibge"]: item for item in corpo["itens"]}
        assert por_codigo[ADERENTE] == await _obter(cliente, ADERENTE)
        assert corpo["total"] == len(corpo["itens"])
        assert all(item["uf"] == "GO" for item in corpo["itens"])

    async def test_o_padrao_segue_so_as_registradas(self, cliente, sessao_db) -> None:
        await _registrar(sessao_db, PROPRIA, ProvedorNFSe.ABRASF_2_04)

        corpo = (await cliente.get("/v1/municipios?uf=ac")).json()

        assert corpo["abrangencia"] == "registradas"
        assert [item["codigo_ibge"] for item in corpo["itens"]] == [PROPRIA]
        assert (await self._listar(cliente, uf="ac"))["total"] == 22

    async def test_paginacao_estavel_e_sem_repeticao(self, cliente) -> None:
        paginas = [
            await self._listar(cliente, uf="ac", limite=10, deslocamento=salto)
            for salto in (0, 10, 20)
        ]
        codigos = [item["codigo_ibge"] for pagina in paginas for item in pagina["itens"]]

        assert len(codigos) == len(set(codigos)) == paginas[0]["total"] == 22
        nomes = [item["nome"] for item in paginas[0]["itens"]]
        assert nomes[:2] == ["Acrelândia", "Assis Brasil"]

    async def test_filtra_por_emissao_antes_de_paginar(self, cliente) -> None:
        nacional = await self._listar(cliente, uf="ac", emissao="nacional", limite=1)
        fora = await self._listar(cliente, uf="ac", emissao="nao_atendida", limite=1)

        assert (nacional["itens"][0]["emissao"], fora["itens"][0]["emissao"]) == (
            "nacional",
            "nao_atendida",
        )
        assert nacional["total"] + fora["total"] == 22

    async def test_filtros_do_registro(self, cliente, sessao_db) -> None:
        await _registrar(sessao_db, PROPRIA, ProvedorNFSe.ABRASF_2_04, homologado=False)
        await _registrar(sessao_db, ADERENTE, ProvedorNFSe.NACIONAL_REST, homologado=True)

        por_provedor = await self._listar(cliente, provedor="abrasf_2_04")
        homologadas = await self._listar(cliente, homologado=True)
        demais = await self._listar(cliente, homologado=False, uf="ac")

        assert [i["codigo_ibge"] for i in por_provedor["itens"]] == [PROPRIA]
        assert [i["codigo_ibge"] for i in homologadas["itens"]] == [ADERENTE]
        assert demais["total"] == 22

    async def test_abrangencia_desconhecida_da_422(self, cliente) -> None:
        assert (await cliente.get("/v1/municipios?abrangencia=tudo")).status_code == 422


def test_arquivo_de_comprovacao_e_json_com_as_regras() -> None:
    bruto = json.loads(cidade.ARQUIVO.read_text(encoding="utf-8"))

    assert set(bruto) == {"descricao", "regra", "simulador", "cidades"}
