"""Pagamentos (PAGTOWEB), Sicalc e situação fiscal (SITFIS) pelo Integra Contador, contra o simulador.

O que se prova: a consulta paginada e a contagem de pagamentos; o comprovante e o DARF por
`POST /v1/integra-contador/emissoes`, uma vez por `Idempotency-Key` e com `cota`/`vencimento` exclusivos; o
relatório de situação fiscal em dois passos (protocolo pelo `/Apoiar`, com o 304 do protocolo em cache, e o
relatório, com 202 e 204 enquanto processa), sem nada a reconciliar porque não muda a Receita.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.test_integra_contador_mei import _emitir
from tests.test_integra_contador_rotas import CONTRIBUINTE, _envios, _simulador, configuracao
from tests.test_integra_contador_servicos import _consultar, _pronto, _reconciliar

__all__ = ["configuracao"]


def _pagamento(numero: str, receita: str = "0190") -> dict[str, Any]:
    return {
        "numeroDocumento": numero,
        "tipo": {"codigo": "4", "descricao": "DARF", "descricaoAbreviada": "DARF"},
        "receitaPrincipal": {"codigo": receita, "descricao": "RECEITA"},
        "valorTotal": 100.0,
    }


DARF = {
    "servico": "CONSOLIDARGERARDARF51",
    "uf": "SP",
    "municipio": "7107",
    "codigoReceita": "0190",
    "codigoReceitaExtensao": "01",
    "tipoPA": "ME",
    "dataPA": "12/2026",
    "vencimento": "2027-01-29T00:00:00",
    "valorImposto": "1000.00",
    "dataConsolidacao": "2027-01-20T00:00:00",
}


async def test_pagamentos_paginados_contagem_e_comprovante(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.servicos.pagamentos[CONTRIBUINTE] = [
        _pagamento("11111111111111111"),
        _pagamento("22222222222222222", "1162"),
        _pagamento("33333333333333333"),
    ]
    pagina = await _consultar(
        cliente,
        tenant,
        {
            "servico": "PAGAMENTOS71",
            "codigoReceitaLista": ["0190"],
            "intervaloDataArrecadacao": {"dataInicial": "2026-01-01", "dataFinal": "2026-12-31"},
            "tamanhoDaPagina": 1,
            "primeiroDaPagina": 1,
        },
    )
    assert pagina.status_code == 200, pagina.text
    assert [p["numeroDocumento"] for p in pagina.json()["dados"]] == ["33333333333333333"]
    contagem = await _consultar(
        cliente, tenant, {"servico": "CONTACONSDOCARRPG73", "codigoReceitaLista": ["0190"]}
    )
    assert contagem.json()["dados"] == 2
    comprovante = await _emitir(
        cliente, tenant, "cp-1", {"servico": "COMPARRECADACAO72", "numeroDocumento": "1" * 17}
    )
    assert comprovante.json()["situacao"] == "concluida"
    assert comprovante.json()["dados"]
    alheio = await _emitir(
        cliente, tenant, "cp-2", {"servico": "COMPARRECADACAO72", "numeroDocumento": "9" * 17}
    )
    assert alheio.status_code == 422
    assert alheio.json()["mensagens"][0]["codigo"] == "EntradaIncorreta-PAGTOWEB-00002"


@pytest.mark.parametrize(
    "pedido",
    [
        {"servico": "PAGAMENTOS71", "tamanhoDaPagina": 101, "primeiroDaPagina": 0},
        {"servico": "PAGAMENTOS71", "primeiroDaPagina": 0},
        {
            "servico": "CONTACONSDOCARRPG73",
            "intervaloDataArrecadacao": {"dataInicial": "01/01/2026"},
        },
        {"servico": "CONSULTAAPOIORECEITAS52", "codigoReceita": "01900"},
    ],
)
async def test_consulta_fora_da_pagina_nao_sai(
    cliente, configuracao, pedido: dict[str, Any]
) -> None:
    tenant = await _pronto(cliente)
    assert (await _consultar(cliente, tenant, pedido)).status_code == 422
    assert _simulador(tenant).chamadas == []


async def test_receita_do_sicalc_e_darf_uma_vez_por_chave(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    receita = await _consultar(
        cliente, tenant, {"servico": "CONSULTAAPOIORECEITAS52", "codigoReceita": "0190"}
    )
    assert receita.json()["dados"]["descricaoReceita"]
    inexistente = await _consultar(
        cliente, tenant, {"servico": "CONSULTAAPOIORECEITAS52", "codigoReceita": "9999"}
    )
    assert inexistente.status_code == 422  # 404: a receita consultada não existe
    darf = await _emitir(cliente, tenant, "df-1", DARF)
    assert darf.status_code == 200, darf.text
    assert darf.json()["dados"]["darf"] and darf.json()["dados"]["numeroDocumento"]
    assert (await _emitir(cliente, tenant, "df-1", DARF)).json()["operacao_id"] == darf.json()[
        "operacao_id"
    ]
    barras = await _emitir(
        cliente, tenant, "df-2", {**DARF, "servico": "GERARDARFCODBARRA53", "vencimento": None}
    )
    assert barras.json()["dados"]["codigoDeBarras"]
    assert _envios(simulador, "CONSOLIDARGERARDARF51") == 1
    baixo = await _emitir(cliente, tenant, "df-3", {**DARF, "valorImposto": "5.00"})
    assert baixo.json()["mensagens"][0]["texto"].startswith("O valor total não pode")


async def test_darf_com_cota_e_vencimento_nao_sai(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    assert (await _emitir(cliente, tenant, "dc-1", {**DARF, "cota": "1"})).status_code == 422
    assert _simulador(tenant).chamadas == []


async def test_darf_perdido_trava_o_proximo_ate_a_decisao(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.falhar("CONSOLIDARGERARDARF51", 504, depois=True)
    perdido = await _emitir(cliente, tenant, "dp-1", DARF)
    assert perdido.status_code == 504
    assert (await _emitir(cliente, tenant, "dp-2", DARF)).status_code == 409
    sem_consulta = await _reconciliar(cliente, tenant, perdido.json()["operacao_id"])
    assert "Sicalc" in sem_consulta.json()["detail"]
    liberado = await _reconciliar(
        cliente, tenant, perdido.json()["operacao_id"], liberar_reenvio=True
    )
    assert liberado.json()["situacao"] == "nao_enviada"
    assert (await _emitir(cliente, tenant, "dp-2", DARF)).json()["situacao"] == "concluida"


async def test_situacao_fiscal_em_dois_passos(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    protocolo = await _consultar(cliente, tenant, {"servico": "SOLICITARPROTOCOLO91"})
    assert protocolo.status_code == 200, protocolo.text
    assert protocolo.json()["mensagens"][1]["codigo"] == "[Aviso-Sitfis-AV01]"
    numero = protocolo.json()["dados"]["protocoloRelatorio"]
    # Protocolo ainda não usado: 304, com o protocolo só no `etag`.
    em_cache = await _consultar(cliente, tenant, {"servico": "SOLICITARPROTOCOLO91"})
    assert em_cache.json()["http_status"] == 304
    assert em_cache.json()["cabecalhos"]["etag"] == f'"protocoloRelatorio:{numero}"'

    simulador.servicos.sitfis_em_processamento = 2
    pedido = {"servico": "RELATORIOSITFIS92", "protocoloRelatorio": numero}
    processando = await _consultar(cliente, tenant, pedido)
    assert processando.json()["http_status"] == 202
    assert processando.json()["dados"]["tempoEspera"] == 4000
    simulador.servicos.sitfis_204 = True
    de_novo = await _consultar(cliente, tenant, pedido)
    assert de_novo.json()["http_status"] == 204
    assert de_novo.json()["cabecalhos"]["etag"] == '"tempoEspera:4000"'
    pronto = await _consultar(cliente, tenant, pedido)
    assert pronto.json()["http_status"] == 200
    assert pronto.json()["dados"]["pdf"]
    usado = await _consultar(cliente, tenant, pedido)
    assert usado.json()["mensagens"][0]["codigo"] == "[EntradaIncorreta-Sitfis-EI01]"


async def test_relatorio_perdido_e_so_falha_de_rede(cliente, configuracao) -> None:
    """O relatório não muda a Receita: a resposta perdida não vira operação a reconciliar."""
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    numero = (await _consultar(cliente, tenant, {"servico": "SOLICITARPROTOCOLO91"})).json()[
        "dados"
    ]["protocoloRelatorio"]
    simulador.falhar("RELATORIOSITFIS92", 504)
    perdido = await _consultar(
        cliente, tenant, {"servico": "RELATORIOSITFIS92", "protocoloRelatorio": numero}
    )
    assert perdido.status_code == 503
    assert perdido.json()["codigo"] == "INTEGRA_CONTADOR_INACESSIVEL"
    assert perdido.json()["retryable"] is True
