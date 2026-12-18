"""O BP-e (63) nos filtros, nas listas de modelos e nos nomes do contrato publicado.

Cada filtro ou lista que enumera modelos é exercitado pela rota: o esquecimento do 63 era 422 no filtro de
`GET /v1/contingencia`, ausência em `GET /v1/capacidades` e recusa na ferramenta de rejeições do MCP. O OpenAPI não
publica esquema com nome interno (`app__...`, `..._locals_...`) que o main não publicasse já.
"""

from __future__ import annotations

import pytest

from tests import bpe_comum as c
from tests.test_mcp import _chamar

#: Esquemas com `__` no nome que `origin/main` já publica (colisão de nome entre módulos): renomeá-los mudaria o
#: contrato dos clientes. Congelado: nome novo com `__` reprova; os daqui para baixo só podem sair da lista.
NOMES_INTERNOS_DO_MAIN = frozenset(
    {
        "app__api__v1__emissoes__CancelamentoIn",
        "app__api__v1__identidade__CatalogoOut",
        "app__api__v1__nfe_documentos__DocumentoOut",
        "app__api__v1__nfe_eventos__CancelamentoIn",
        "app__api__v1__nfe_eventos__CartaCorrecaoIn",
        "app__api__v1__nfe_eventos__EventoOut",
        "app__api__v1__transportes_eventos__CancelamentoIn",
        "app__api__v1__transportes_eventos__CartaCorrecaoIn",
        "app__api__v1__transportes_eventos__EventoOut",
        "app__api__v1__tributario__CalculoIn",
        "app__api__v1__tributario__IbsCbsIn",
        "app__api__v1__tributario__RegraIn",
        "app__api__v1__tributario__SimulacaoIn",
        "app__api__v1__tributario__SimulacaoOut",
        "app__api__v2__operacoes__ContingenciaOut",
        "app__contingencia__servico__ContingenciaOut",
        "app__contrato_v2__grupos__CbsIn",
        "app__contrato_v2__grupos__IbsCbsIn",
        "app__contrato_v2__grupos__ValoresIbsCbsIn",
        "app__contrato_v2__grupos__VeiculoIn",
        "app__contrato_v2__pedido__CalculoIn",
        "app__contrato_v2__vendas__RegraIn",
        "app__cte__pedido_comum__ComponenteIn",
        "app__cte__pedido_comum__EnderecoIn",
        "app__cte__pedido_comum__Icms00In",
        "app__cte__pedido_comum__Icms20In",
        "app__cte__pedido_comum__Icms45In",
        "app__cte__pedido_comum__Icms90In",
        "app__cte__schemas__EmitenteIn",
        "app__cte__schemas__IbsCbsIn",
        "app__cte__schemas__ParcelaIn",
        "app__cte__schemas__SubstituicaoIn",
        "app__cte__schemas__ValoresIbsCbsIn",
        "app__cteos__schemas__VeiculoIn",
        "app__mdfe__schemas__EmitenteIn",
        "app__mdfe__schemas__PagamentoIn",
        "app__mdfe__schemas__ParcelaIn",
        "app__nfe__pedido__EmitenteIn",
        "app__nfse__schemas__DocumentoOut",
        "app__nfse__schemas__SubstituicaoIn",
        "app__rtc__grupos__IbsMunIn",
        "app__rtc__grupos__IbsUfIn",
        "app__tax__schemas__CatalogoOut",
        "app__tax__schemas__SimulacaoIn",
        "app__tax__schemas__SimulacaoOut",
    }
)


def test_openapi_nao_publica_nome_interno_novo(app_teste) -> None:
    nomes = set(app_teste.openapi()["components"]["schemas"])
    internos = {nome for nome in nomes if "__" in nome}
    assert internos <= NOMES_INTERNOS_DO_MAIN, sorted(internos - NOMES_INTERNOS_DO_MAIN)


def test_esquemas_do_bpe_tem_nome_proprio_e_estavel(app_teste) -> None:
    nomes = set(app_teste.openapi()["components"]["schemas"])
    assert {
        "PedidoBpeTmIn",
        "PedidoBpeTaIn",
        "EmitirBpeTmIn",
        "EmitirBpeTaIn",
        "PedidoBPeV2In",
        "PedidoBPeTMV2In",
        "PedidoBPeTAV2In",
    } <= nomes
    assert not [n for n in nomes if "locals" in n]


class TestContingencia:
    async def test_filtro_por_modelo_63_e_aceito(self, cliente, sessao_db) -> None:
        tenant = await c.tenant_bpe(cliente, sessao_db)
        resposta = await cliente.get(
            "/v1/contingencia", params={"modelo": "63"}, headers=tenant["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        assert resposta.json() == []
        fora = await cliente.get(
            "/v1/contingencia", params={"modelo": "99"}, headers=tenant["cabecalho"]
        )
        assert fora.status_code == 422


class TestCapacidades:
    @pytest.mark.parametrize(
        ("modelo", "nome"),
        [("63", "BP-e (63)"), ("bpe-tm", "BP-e TM (63)"), ("bpe-ta", "BP-e TA (63)")],
    )
    async def test_modelo_do_bpe_e_documento_de_sefaz_com_os_servicos_do_catalogo(
        self, cliente, sessao_db, modelo, nome
    ) -> None:
        tenant = await c.tenant_bpe(cliente, sessao_db)
        await c.cadastrar_endpoints(sessao_db)
        resposta = await cliente.get(
            "/v1/capacidades",
            params={"modelo": modelo, "uf": "RS", "ambiente": "homologacao"},
            headers=tenant["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        documento = resposta.json()["documentos"][0]
        assert documento["nome"] == nome and documento["operacoes"]
        assert documento["servicos_registrados"] == [
            "BPeConsulta",
            "BPeRecepcao",
            "BPeRecepcaoEvento",
            "BPeStatusServico",
        ]

    async def test_sem_filtro_lista_os_tres(self, cliente, sessao_db) -> None:
        tenant = await c.tenant_bpe(cliente, sessao_db)
        resposta = await cliente.get("/v1/capacidades", headers=tenant["cabecalho"])
        modelos = [d["modelo"] for d in resposta.json()["documentos"]]
        assert {"63", "bpe-tm", "bpe-ta"} <= set(modelos)

    async def test_a_descricao_do_filtro_cita_o_bpe(self, app_teste) -> None:
        parametros = app_teste.openapi()["paths"]["/v1/capacidades"]["get"]["parameters"]
        descricao = next(p for p in parametros if p["name"] == "modelo")["description"]
        assert "63" in descricao and "bpe-tm" in descricao and "bpe-ta" in descricao


class TestMcp:
    async def test_capacidades_do_63_pela_ferramenta_sao_as_da_rota(
        self, cliente, sessao_db
    ) -> None:
        tenant = await c.tenant_bpe(cliente, sessao_db)
        cab = tenant["cabecalho"]
        erro, pela_ferramenta = await _chamar(cliente, cab, "consultar_capacidades", modelo="63")
        direto = (await cliente.get("/v1/capacidades?modelo=63", headers=cab)).json()
        assert (erro, pela_ferramenta) == (False, direto)

    async def test_rejeicao_do_63_pela_ferramenta(self, cliente, sessao_db) -> None:
        tenant = await c.tenant_bpe(cliente, sessao_db)
        erro, rejeicao = await _chamar(
            cliente, tenant["cabecalho"], "consultar_rejeicao", modelo="63", codigo="218"
        )
        assert not erro and rejeicao["codigo"] == "218", rejeicao
