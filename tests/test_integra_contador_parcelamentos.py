"""Parcelamentos do Simples Nacional e do MEI pelo Integra Contador (oito sistemas) contra o simulador.

O que se prova, em cada sistema: pedidos, parcelamento, parcelas disponíveis e detalhe de pagamento pela rota de
consultas, com o `dados` da página (a consolidação muda de nome por sistema); o DAS do parcelamento por
`POST /v1/integra-contador/emissoes`, uma vez por `Idempotency-Key`, travando por parcela e sem consulta que prove o DAS
emitido (resposta perdida só sai pela decisão de quem opera); o limite de 6 parcelas onde a página o tem; entrada
fora da página não sai; o outro tenant não vê nada.
"""

from __future__ import annotations

from typing import Any

import pytest
from app.integra_contador import catalogo
from app.integra_contador.simulador import SimuladorIntegraContador
from app.integra_contador.simulador_base import Recusa
from app.integra_contador.simulador_parcelamentos import (
    CODIGO_DO_LIMITE,
    FORMA_DA_CONSULTA,
    LIMITE_DE_PARCELAS,
)

from tests.test_integra_contador_cliente import CHAVE, CONTRATANTE, SEGREDO
from tests.test_integra_contador_mei import _emitir
from tests.test_integra_contador_rotas import (
    CONTRIBUINTE,
    _envios,
    _simulador,
    _tenant,
    configuracao,
)
from tests.test_integra_contador_servicos import _consultar, _pronto, _reconciliar

__all__ = ["configuracao"]

SISTEMAS = [
    ("PARCSN", 16),
    ("PARCSN-ESP", 17),
    ("PERTSN", 18),
    ("RELPSN", 19),
    ("PARCMEI", 20),
    ("PARCMEI-ESP", 21),
    ("PERTMEI", 22),
    ("RELPMEI", 23),
]
PARCELAS = ((202701, 441.83), (202702, 441.83))


def _ids(n: int) -> dict[str, str]:
    return {
        "gerar": f"GERARDAS{n}1",
        "parcelas": f"PARCELASPARAGERAR{n}2",
        "pedidos": f"PEDIDOSPARC{n}3",
        "obter": f"OBTERPARC{n}4",
        "detalhe": f"DETPAGTOPARC{n}5",
    }


def _semear(tenant, sistema: str, **extra: Any) -> None:
    estado = _simulador(tenant).servicos.parcelamentos
    estado.semear(sistema, CONTRIBUINTE, 1, ativo=False)
    estado.semear(sistema, CONTRIBUINTE, 2, parcelas=PARCELAS, pagamentos=(202612,), **extra)


@pytest.mark.parametrize(("sistema", "n"), SISTEMAS)
async def test_consultas_e_das_de_cada_sistema(cliente, configuracao, sistema: str, n: int) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    ids = _ids(n)
    _semear(tenant, sistema)

    pedidos = await _consultar(cliente, tenant, {"servico": ids["pedidos"]})
    assert pedidos.status_code == 200, pedidos.text
    assert [p["numero"] for p in pedidos.json()["dados"]["parcelamentos"]] == [1, 2]
    assert pedidos.json()["mensagens"][0]["codigo"] == f"[Sucesso-{sistema}]"

    obtido = await _consultar(cliente, tenant, {"servico": ids["obter"], "numeroParcelamento": 2})
    chave_alteracoes, campos = FORMA_DA_CONSULTA[sistema]
    dados = obtido.json()["dados"]
    assert set(dados["consolidacaoOriginal"]) == set(campos)
    assert dados[chave_alteracoes] == []
    assert dados["demonstrativoPagamentos"][0]["mesDaParcela"] == 202612

    parcelas = await _consultar(cliente, tenant, {"servico": ids["parcelas"]})
    assert [p["parcela"] for p in parcelas.json()["dados"]["listaParcela"]] == [202701, 202702]

    detalhe = await _consultar(
        cliente,
        tenant,
        {"servico": ids["detalhe"], "numeroParcelamento": 2, "anoMesParcela": 202612},
    )
    assert detalhe.json()["dados"]["paDasGerado"] == 202612
    assert detalhe.json()["dados"]["pagamentoDebitos"][0]["discriminacoesDebito"]

    pedido = {"servico": ids["gerar"], "parcelaParaEmitir": 202701}
    das = await _emitir(cliente, tenant, f"das-{n}", pedido)
    assert das.status_code == 200, das.text
    assert das.json()["dados"]["docArrecadacaoPdfB64"]
    assert das.json()["periodo_apuracao"] == "202701"
    repetido = await _emitir(cliente, tenant, f"das-{n}", pedido)
    assert repetido.json()["operacao_id"] == das.json()["operacao_id"]
    assert _envios(simulador, ids["gerar"]) == 1
    # `/Consultar` para as consultas e `/Emitir` para o DAS.
    assert ("Emitir", ids["gerar"]) in simulador.chamadas
    assert ("Consultar", ids["pedidos"]) in simulador.chamadas


async def test_nada_encontrado_e_parcela_indisponivel(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)

    async def aviso(pedido: dict[str, Any]) -> str:
        resposta = await _consultar(cliente, tenant, pedido)
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["dados"] is None
        return resposta.json()["mensagens"][0]["codigo"]

    assert await aviso({"servico": "PEDIDOSPARC163"}) == "[Aviso-PARCSN-ER_E001]"
    assert await aviso({"servico": "PARCELASPARAGERAR162"}) == "[Aviso-PARCSN-ER_E001]"
    assert await aviso({"servico": "OBTERPARC164", "numeroParcelamento": 9}) == (
        "[Aviso-PARCSN-ER_N009]"
    )
    assert await aviso(
        {"servico": "DETPAGTOPARC165", "numeroParcelamento": 9, "anoMesParcela": 202612}
    ) == ("[Aviso-PARCSN-ER_N011]")
    sem_ativo = await _emitir(
        cliente, tenant, "e-0", {"servico": "GERARDAS161", "parcelaParaEmitir": 202701}
    )
    assert sem_ativo.json()["mensagens"][0]["codigo"] == "[Aviso-PARCSN-ER_E001]"

    estado = _simulador(tenant).servicos.parcelamentos
    estado.semear("PARCSN", CONTRIBUINTE, 3, parcelas=((202701, 10.0),), pagamentos=(202612,))
    assert await aviso(
        {"servico": "DETPAGTOPARC165", "numeroParcelamento": 3, "anoMesParcela": 202701}
    ) == ("[Aviso-PARCSN-ER_N012]")
    assert await aviso(
        {"servico": "DETPAGTOPARC165", "numeroParcelamento": 3, "anoMesParcela": 202601}
    ) == ("[Aviso-PARCSN-ER_N010]")
    indisponivel = await _emitir(
        cliente, tenant, "e-1", {"servico": "GERARDAS161", "parcelaParaEmitir": 202705}
    )
    assert indisponivel.json()["mensagens"][0]["codigo"] == "[Aviso-PARCSN-ER_N006]"
    assert "202705" in indisponivel.json()["mensagens"][0]["texto"]
    assert indisponivel.json()["dados"] is None

    estado.semear("PERTSN", CONTRIBUINTE, 4, ativo=False)
    assert await aviso({"servico": "PARCELASPARAGERAR182"}) == "[Aviso-PERTSN-ER_E001]"
    estado.semear("PERTSN", CONTRIBUINTE, 5, parcelas=())
    assert await aviso({"servico": "PARCELASPARAGERAR182"}) == "[Aviso-PERTSN-ER_N008]"


@pytest.mark.parametrize(("sistema", "n"), SISTEMAS)
async def test_limite_de_seis_parcelas_so_onde_a_pagina_o_tem(
    cliente, configuracao, sistema: str, n: int
) -> None:
    tenant = await _pronto(cliente)
    sete = tuple((202701 + i, 100.0) for i in range(LIMITE_DE_PARCELAS + 1))
    _simulador(tenant).servicos.parcelamentos.semear(sistema, CONTRIBUINTE, 1, parcelas=sete)
    ids = _ids(n)
    parcelas = await _consultar(cliente, tenant, {"servico": ids["parcelas"]})
    das = await _emitir(
        cliente, tenant, f"l-{n}", {"servico": ids["gerar"], "parcelaParaEmitir": 202701}
    )
    codigo = CODIGO_DO_LIMITE[sistema]
    if codigo is None:
        assert parcelas.status_code == 200 and das.status_code == 200
        return
    assert parcelas.status_code == 422
    assert parcelas.json()["mensagens"][0]["codigo"] == f"[EntradaIncorreta-{sistema}-{codigo}]"
    assert "possui 7 parcelas" in parcelas.json()["mensagens"][0]["texto"]
    assert das.status_code == 422
    assert das.json()["mensagens"][0]["codigo"] == f"[EntradaIncorreta-{sistema}-{codigo}]"


async def test_das_perdido_trava_a_parcela_ate_a_decisao(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    _semear(tenant, "PARCSN")
    pedido = {"servico": "GERARDAS161", "parcelaParaEmitir": 202701}
    simulador.falhar("GERARDAS161", 504, depois=True)
    perdido = await _emitir(cliente, tenant, "p-1", pedido)
    assert perdido.status_code == 504
    assert (await _emitir(cliente, tenant, "p-2", pedido)).status_code == 409
    # Outra parcela não fica presa: o período da trava é a parcela.
    outra = await _emitir(
        cliente, tenant, "p-3", {"servico": "GERARDAS161", "parcelaParaEmitir": 202702}
    )
    assert outra.status_code == 200, outra.text
    sem_consulta = await _reconciliar(cliente, tenant, perdido.json()["operacao_id"])
    assert sem_consulta.status_code == 504
    assert "parcelamento" in sem_consulta.json()["detail"]
    liberado = await _reconciliar(
        cliente, tenant, perdido.json()["operacao_id"], liberar_reenvio=True
    )
    assert liberado.json()["situacao"] == "nao_enviada"
    assert (await _emitir(cliente, tenant, "p-1", pedido)).json()["situacao"] == "concluida"


@pytest.mark.parametrize(
    "pedido",
    [
        {"servico": "OBTERPARC164"},
        {"servico": "OBTERPARC164", "numeroParcelamento": -1},
        {"servico": "OBTERPARC164", "numeroParcelamento": "x"},
        {"servico": "DETPAGTOPARC165", "numeroParcelamento": 1},
        {"servico": "DETPAGTOPARC165", "numeroParcelamento": 1, "anoMesParcela": 202613},
        {"servico": "DETPAGTOPARC165", "numeroParcelamento": 1, "anoMesParcela": 202600},
        {"servico": "DETPAGTOPARC165", "numeroParcelamento": 1, "anoMesParcela": 1999},
        {"servico": "PEDIDOSPARC163", "numeroParcelamento": 1},
        {"servico": "PARCELASPARAGERAR162", "parcelaParaEmitir": 202701},
        {"servico": "OBTERPARC174", "numeroParcelamento": 1, "outro": 1},
    ],
)
async def test_consulta_fora_da_pagina_nao_sai(
    cliente, configuracao, pedido: dict[str, Any]
) -> None:
    tenant = await _pronto(cliente)
    assert (await _consultar(cliente, tenant, pedido)).status_code == 422
    assert _simulador(tenant).chamadas == []


@pytest.mark.parametrize(
    "pedido",
    [
        {"servico": "GERARDAS161"},
        {"servico": "GERARDAS161", "parcelaParaEmitir": 202713},
        {"servico": "GERARDAS161", "parcelaParaEmitir": 20271},
        {"servico": "GERARDAS231", "parcelaParaEmitir": 202701, "numeroParcelamento": 1},
    ],
)
async def test_das_fora_da_pagina_nao_sai(cliente, configuracao, pedido: dict[str, Any]) -> None:
    tenant = await _pronto(cliente)
    assert (await _emitir(cliente, tenant, "x-1", pedido)).status_code == 422
    assert _simulador(tenant).chamadas == []


async def test_parcelamentos_so_de_pessoa_juridica(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    por_cpf = await _consultar(
        cliente, tenant, {"servico": "PEDIDOSPARC163"}, contribuinte="52998224725"
    )
    assert por_cpf.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-ICGERENCIADOR-043"


async def test_parcelamentos_isolam_o_outro_tenant(cliente, configuracao) -> None:
    tenant_a = await _pronto(cliente)
    _semear(tenant_a, "PARCSN")
    pedido = {"servico": "GERARDAS161", "parcelaParaEmitir": 202701}
    feito = await _emitir(cliente, tenant_a, "iso-1", pedido)
    assert feito.status_code == 200
    sem_credencial = await _tenant(cliente)
    recusa = await _emitir(cliente, sem_credencial, "iso-1", pedido)
    assert recusa.json()["codigo"] == "INTEGRA_CONTADOR_CREDENCIAL_AUSENTE"
    tenant_b = await _pronto(cliente)
    pedidos = await _consultar(cliente, tenant_b, {"servico": "PEDIDOSPARC163"})
    assert pedidos.json()["mensagens"][0]["codigo"] == "[Aviso-PARCSN-ER_E001]"
    propria = await _emitir(cliente, tenant_b, "iso-1", pedido)
    assert propria.json()["operacao_id"] != feito.json()["operacao_id"]
    assert propria.json()["dados"] is None


# -- simulador e catálogo, direto ------------------------------------------------------------------------------


def _sim() -> SimuladorIntegraContador:
    return SimuladorIntegraContador(
        consumer_key=CHAVE, consumer_secret=SEGREDO, contratante=CONTRATANTE
    )


def test_simulador_recusa_dados_onde_a_pagina_nao_pede_entrada() -> None:
    sim = _sim()
    for metodo in (sim._parc_pedidos, sim._parc_parcelas):
        with pytest.raises(Recusa) as erro:
            metodo("PARCSN", CONTRIBUINTE, {"x": 1})
        assert erro.value.codigo == "[EntradaIncorreta-PARCSN-ER_N007]"


def test_catalogo_dos_parcelamentos_confere_com_o_catalogo_oficial() -> None:
    assert set(catalogo.PARCELAMENTOS) == {s for s, _ in SISTEMAS}
    for sistema, n in SISTEMAS:
        servicos = catalogo.PARCELAMENTOS[sistema]
        ids = _ids(n)
        assert servicos.gerar_das.id_servico == ids["gerar"]
        assert servicos.gerar_das.tipo is catalogo.TipoCaminho.EMITIR
        assert servicos.parcelas.id_servico == ids["parcelas"]
        assert servicos.pedidos.id_servico == ids["pedidos"]
        assert servicos.obter.id_servico == ids["obter"]
        assert servicos.detalhe.id_servico == ids["detalhe"]
        assert servicos.obter.tipo is catalogo.TipoCaminho.CONSULTAR
        assert all(s.procuracao for s in servicos.todos())


def test_resposta_de_exemplo_nao_e_usada_como_contrato() -> None:
    # O exemplo de PARCELASPARAGERAR traz `listaParcelas`; a tabela, `listaParcela`: vale a tabela.
    sim = _sim()
    sim.servicos.parcelamentos.semear("PARCSN", CONTRIBUINTE, 1, parcelas=PARCELAS)
    _, dados = sim._parc_parcelas("PARCSN", CONTRIBUINTE, {})
    assert "listaParcela" in dados and "listaParcelas" not in dados
