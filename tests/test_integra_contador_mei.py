"""MEI pelo Integra Contador (PGMEI, CCMEI e DASN-SIMEI) contra o simulador e PostgreSQL real.

O que se prova: as leituras devolvem o `dados` oficial; DAS do MEI, CCMEI e DAS de excesso saem por
`POST /v1/integra-contador/emissoes` com `Idempotency-Key` (a mesma chave nunca gera outro documento, e a resposta
perdida só sai pela decisão de quem opera, porque o PGMEI não tem consulta do DAS emitido); a DASN-SIMEI e o
benefício do MEI são atos com confirmação; a DASN-SIMEI perdida conclui pela consulta da declaração do ano.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.test_integra_contador_rotas import (
    CONTRIBUINTE,
    _cab,
    _envios,
    _simulador,
    _tenant,
    configuracao,
)
from tests.test_integra_contador_servicos import (
    _consultar,
    _pronto,
    _reconciliar,
    _transmitir,
)

__all__ = ["configuracao"]

CPF = "52998224725"
DASN = {
    "servico": "TRANSDECLARACAO151",
    "anoCalendario": 2026,
    "declaracao": {
        "valorReceitaComercio": "50000.00",
        "valorReceitaServico": "0.00",
        "indicadorEmpregado": False,
    },
}
BENEFICIO = {
    "servico": "ATUBENEFICIO23",
    "anoCalendario": 2026,
    "infoBeneficio": [{"periodoApuracao": "202603", "indicadorBeneficio": True}],
}


async def _emitir(cliente, tenant, chave: str, pedido: dict[str, Any], **extra: Any):
    return await cliente.post(
        "/v1/integra-contador/emissoes",
        json={"ambiente": "simulacao", "contribuinte": CONTRIBUINTE, "pedido": pedido, **extra},
        headers=_cab(tenant, **{"Idempotency-Key": chave}),
    )


async def test_das_do_mei_em_pdf_e_codigo_de_barras_uma_vez_por_chave(
    cliente, configuracao
) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    pdf = await _emitir(
        cliente, tenant, "m-1", {"servico": "GERARDASPDF21", "periodoApuracao": "202610"}
    )
    assert pdf.status_code == 200, pdf.text
    assert pdf.json()["situacao"] == "concluida"
    assert pdf.json()["dados"][0]["pdf"]
    repetida = await _emitir(
        cliente, tenant, "m-1", {"servico": "GERARDASPDF21", "periodoApuracao": "202610"}
    )
    assert repetida.json()["operacao_id"] == pdf.json()["operacao_id"]
    barras = await _emitir(
        cliente,
        tenant,
        "m-2",
        {
            "servico": "GERARDASCODBARRA22",
            "periodoApuracao": "202611",
            "dataConsolidacao": "20261130",
        },
    )
    assert barras.json()["dados"][0]["detalhamento"]["codigoDeBarras"]
    assert _envios(simulador, "GERARDASPDF21") == 1
    # Período já pago: o PGMEI avisa e não gera (200 com Aviso), a operação conclui sem documento.
    simulador.servicos.pagos_mei.add((CONTRIBUINTE, "202609"))
    pago = await _emitir(
        cliente, tenant, "m-3", {"servico": "GERARDASPDF21", "periodoApuracao": "202609"}
    )
    assert pago.json()["mensagens"][0]["codigo"] == "[Aviso-PGMEI-MSG_23018]"
    assert pago.json()["dados"] is None


@pytest.mark.parametrize(
    "pedido",
    [
        {"servico": "GERARDASPDF21", "periodoApuracao": "202613"},
        {"servico": "GERARDASPDF21", "periodoApuracao": "202610", "dataConsolidacao": "3010"},
        {"servico": "GERARDASCODBARRA22"},
        {"servico": "TRANSDECLARACAO151", "anoCalendario": 2026},
    ],
)
async def test_emissao_fora_da_pagina_nao_sai(
    cliente, configuracao, pedido: dict[str, Any]
) -> None:
    tenant = await _pronto(cliente)
    assert (await _emitir(cliente, tenant, "x-1", pedido)).status_code == 422
    assert _simulador(tenant).chamadas == []


async def test_das_do_mei_perdido_so_sai_pela_decisao_de_quem_opera(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.falhar("GERARDASPDF21", 504, depois=True)
    pedido = {"servico": "GERARDASPDF21", "periodoApuracao": "202610"}
    perdido = await _emitir(cliente, tenant, "p-1", pedido)
    assert perdido.status_code == 504
    operacao_id = perdido.json()["operacao_id"]
    # Outro DAS do mesmo período (PDF ou código de barras) fica travado enquanto este não tiver desfecho.
    outro = await _emitir(
        cliente, tenant, "p-2", {"servico": "GERARDASCODBARRA22", "periodoApuracao": "202610"}
    )
    assert outro.status_code == 409
    sem_consulta = await _reconciliar(cliente, tenant, operacao_id)
    assert sem_consulta.status_code == 504
    assert "PGMEI" in sem_consulta.json()["detail"]
    liberada = await _reconciliar(cliente, tenant, operacao_id, liberar_reenvio=True)
    assert liberada.json()["situacao"] == "nao_enviada"
    assert (await _emitir(cliente, tenant, "p-1", pedido)).json()["situacao"] == "concluida"
    assert _envios(simulador, "GERARDASPDF21") == 2


async def test_leituras_do_mei(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    sem_divida = await _consultar(
        cliente, tenant, {"servico": "DIVIDAATIVA24", "anoCalendario": "2026"}
    )
    assert sem_divida.json()["mensagens"][0]["codigo"] == "[Aviso-PGMEI-25001]"
    simulador.servicos.divida_ativa[CONTRIBUINTE] = [
        {"periodoApuracao": "202601", "tributo": "INSS", "valor": 70.6, "enteFederado": "União"}
    ]
    divida = await _consultar(
        cliente, tenant, {"servico": "DIVIDAATIVA24", "anoCalendario": "2026"}
    )
    assert divida.json()["dados"][0]["tributo"] == "INSS"
    dados = await _consultar(cliente, tenant, {"servico": "DADOSCCMEI122"})
    assert dados.json()["dados"]["cnpj"] == CONTRIBUINTE
    situacao = await _consultar(
        cliente, tenant, {"servico": "CCMEISITCADASTRAL123"}, contribuinte=CPF
    )
    assert situacao.status_code == 200, situacao.text
    assert situacao.json()["mensagens"][0]["codigo"] == "[Aviso-CCMEI-BSN-0100]"
    por_cnpj = await _consultar(cliente, tenant, {"servico": "CCMEISITCADASTRAL123"})
    assert por_cnpj.json()["mensagens"][0]["codigo"] == "[EntradaIncorreta-CCMEI-CRT-5010]"
    certificado = await _emitir(cliente, tenant, "c-1", {"servico": "EMITIRCCMEI121"})
    assert certificado.json()["dados"]["pdf"]
    assert certificado.json()["periodo_apuracao"] is None


async def test_dasn_simei_transmite_consulta_e_reconcilia(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    original = await _transmitir(cliente, tenant, "d-1", DASN, "2026")
    assert original.status_code == 200, original.text
    assert original.json()["numero_declaracao"] == f"{CONTRIBUINTE[:8]}2026001"
    assert original.json()["mensagens"][0]["codigo"] == "[Aviso-DASNSIMEI-00000]"
    lida = await _consultar(
        cliente, tenant, {"servico": "CONSULTIMADECREC152", "anoCalendario": 2026}
    )
    assert [d["idDeclaracao"] for d in lida.json()["dados"]] == [f"{CONTRIBUINTE[:8]}2026001"]

    simulador.falhar("TRANSDECLARACAO151", None, depois=True)
    perdida = await _transmitir(cliente, tenant, "d-2", DASN, "2026")
    assert perdida.status_code == 504
    reconciliada = await _reconciliar(cliente, tenant, perdida.json()["operacao_id"])
    assert reconciliada.json()["situacao"] == "concluida"
    assert reconciliada.json()["numero_declaracao"] == f"{CONTRIBUINTE[:8]}2026002"
    assert _envios(simulador, "TRANSDECLARACAO151") == 2


async def test_das_de_excesso_e_beneficio(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    pedido = {"servico": "GERARDASEXCESSO153", "anoCalendario": 2026}
    sem_estouro = await _emitir(cliente, tenant, "e-1", pedido)
    assert sem_estouro.json()["mensagens"][0]["codigo"] == "Aviso-DASNSIMEI-33101"
    simulador.servicos.excessos.add((CONTRIBUINTE, 2026))
    com_estouro = await _emitir(cliente, tenant, "e-2", pedido)
    assert com_estouro.json()["dados"]["documento"]["pdf"]

    sem_confirmar = await _transmitir(cliente, tenant, "b-1", BENEFICIO, None)
    assert sem_confirmar.json()["codigo"] == "INTEGRA_CONTADOR_CONFIRMACAO_AUSENTE"
    beneficio = await _transmitir(cliente, tenant, "b-1", BENEFICIO, "2026")
    assert beneficio.json()["situacao"] == "concluida"
    assert simulador.servicos.beneficios == {(CONTRIBUINTE, "202603"): True}


async def test_emissoes_isolam_o_outro_tenant(cliente, configuracao) -> None:
    tenant_a = await _pronto(cliente)
    pedido = {"servico": "GERARDASPDF21", "periodoApuracao": "202610"}
    feita = await _emitir(cliente, tenant_a, "iso-1", pedido)
    assert feita.status_code == 200
    sem_credencial = await _tenant(cliente)
    recusa = await _emitir(cliente, sem_credencial, "iso-1", pedido)
    assert recusa.json()["codigo"] == "INTEGRA_CONTADOR_CREDENCIAL_AUSENTE"
    tenant_b = await _pronto(cliente)
    propria = await _emitir(cliente, tenant_b, "iso-1", pedido)
    assert propria.json()["operacao_id"] != feita.json()["operacao_id"]
    alheia = await cliente.get(
        f"/v1/integra-contador/operacoes/{feita.json()['operacao_id']}", headers=_cab(tenant_b)
    )
    assert alheia.status_code == 404


async def test_dasn_aviso_com_http_200_sem_declaracao_nao_conclui(cliente, configuracao) -> None:
    """`Aviso-DASNSIMEI-10006` e irmãs vêm com HTTP 200 e sem declaração (página de mensagens): não é `concluida`."""
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.servicos.dasn_avisos[(CONTRIBUINTE, 2026)] = (
        "Aviso-DASNSIMEI-10006",
        "Não foi gerado DAS para o ano-calendário 2026.",
    )
    sem_numero = await _transmitir(cliente, tenant, "av-1", DASN, "2026")
    assert sem_numero.status_code == 504
    assert sem_numero.json()["codigo"] == "INTEGRA_CONTADOR_RESULTADO_INDETERMINADO"
    assert sem_numero.json()["mensagens"][0]["codigo"] == "Aviso-DASNSIMEI-10006"
    # A consulta da declaração do ano (200, lista vazia) não acha número novo: segue aberta, nada reenvia.
    ainda = await _reconciliar(cliente, tenant, sem_numero.json()["operacao_id"])
    assert ainda.json()["situacao"] == "indeterminada"
    assert (await _transmitir(cliente, tenant, "av-2", DASN, "2026")).status_code == 409
    assert _envios(simulador, "TRANSDECLARACAO151") == 1
