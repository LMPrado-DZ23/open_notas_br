"""Rotas genéricas do Integra Contador (procurações, procurador, regime de apuração e DEFIS) contra o simulador.

PostgreSQL real e o simulador em processo (`app.integra_contador.simulador`). O que se prova:

- `POST /v1/integra-contador/consultas` valida o `dados` de cada serviço pela página oficial e devolve o `dados`
  da Receita; `POST /v1/integra-contador/transmissoes` exige confirmação e `Idempotency-Key`, nunca transmite duas
  vezes e reconcilia a resposta perdida pela consulta do serviço (opção do ano, índice da DEFIS);
- o preflight de procuração (`OBTERPROCURACAO41`) barra antes de gastar a chamada do serviço, conferindo o sistema
  e a validade; o termo do procurador é validado antes de sair, guardado selado e usado no cabeçalho;
- cada rota nova recusa ou isola o outro tenant.
"""

from __future__ import annotations

import base64
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from app.api.v1 import integra_contador as rotas
from app.contrato_v2.pedido import hash_canonico
from app.core.catalogo_erros import CodigoErro
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.integra_contador import OperacaoIntegraContador, ProcuradorIntegraContador
from app.db.models.tenant import Tenant
from app.integra_contador import catalogo, contratos
from app.integra_contador import servico as integra
from app.integra_contador.cliente import (
    CacheDeTokens,
    ClienteIntegraContador,
    Credencial,
    Identificacao,
    Inacessivel,
    Mensagem,
    RecusaDefinitiva,
    Resposta,
)
from app.integra_contador.simulador import SimuladorIntegraContador
from sqlalchemy import select, text

from tests.test_integra_contador_rotas import (
    CONTRATANTE,
    CONTRIBUINTE,
    _cab,
    _configurar,
    _envios,
    _simulador,
    _tenant,
    configuracao,
)

__all__ = ["configuracao"]

PROCURADOR = "52998224725"
OUTRO_PROCURADOR = "11144477735"
OPCAO = {
    "servico": "EFETUAROPCAOREGIME101",
    "anoOpcao": 2027,
    "tipoRegime": 1,
    "descritivoRegime": "CAIXA",
    "deAcordoResolucao": True,
}


def _defis(ano: int = 2026, participacao: str = "100.00", **extra: Any) -> dict[str, Any]:
    return {
        "servico": "TRANSDECLARACAO141",
        "ano": ano,
        "empresa": {
            "ganhoCapital": "0.00",
            "qtdEmpregadoInicial": 1,
            "qtdEmpregadoFinal": 1,
            "lucroContabil": "0.00",
            "receitaExportacaoDireta": "0.00",
            "socios": [
                {
                    "cpf": PROCURADOR,
                    "rendimentosIsentos": "1000.00",
                    "rendimentosTributaveis": "0.00",
                    "participacaoCapitalSocial": participacao,
                    "irRetidoFonte": "0.00",
                }
            ],
            "ganhoRendaVariavel": "0.00",
            "estabelecimentos": [
                {
                    "cnpjCompleto": CONTRIBUINTE,
                    "estoqueInicial": "0.00",
                    "estoqueFinal": "0.00",
                    "saldoCaixaInicial": "10.00",
                    "saldoCaixaFinal": "20.00",
                    "aquisicoesMercadoInterno": "5.00",
                    "importacoes": "0.00",
                    "totalEntradasPorTransferencia": "0.00",
                    "totalSaidasPorTransferencia": "0.00",
                    "totalDevolucoesVendas": "0.00",
                    "totalEntradas": "5.00",
                    "totalDevolucoesCompras": "0.00",
                    "totalDespesas": "1.00",
                }
            ],
        },
        **extra,
    }


def _termo(raiz: str = "termoDeAutorizacao") -> str:
    xml = f'<{raiz} xmlns="http://www.w3.org/2000/09/xmldsig#"><dados/></{raiz}>'
    return base64.b64encode(xml.encode()).decode()


async def _consultar(cliente, tenant, pedido: dict[str, Any], **extra: Any):
    return await cliente.post(
        "/v1/integra-contador/consultas",
        json={"ambiente": "simulacao", "contribuinte": CONTRIBUINTE, "pedido": pedido, **extra},
        headers=_cab(tenant),
    )


def _corpo_transmissao(
    pedido: dict[str, Any], referencia: str | None, **extra: Any
) -> dict[str, Any]:
    corpo: dict[str, Any] = {
        "ambiente": "simulacao",
        "contribuinte": CONTRIBUINTE,
        "pedido": pedido,
        **extra,
    }
    if referencia is not None:
        corpo["confirmacao"] = {"contribuinte": CONTRIBUINTE, "referencia": referencia}
    return corpo


async def _transmitir(
    cliente, tenant, chave: str, pedido: dict[str, Any], referencia: str | None, **extra: Any
):
    return await cliente.post(
        "/v1/integra-contador/transmissoes",
        json=_corpo_transmissao(pedido, referencia, **extra),
        headers=_cab(tenant, **{"Idempotency-Key": chave}),
    )


async def _reconciliar(cliente, tenant, operacao_id: str, **corpo: Any):
    return await cliente.post(
        f"/v1/integra-contador/operacoes/{operacao_id}/reconciliar",
        json=corpo or None,
        headers=_cab(tenant),
    )


async def _pronto(cliente) -> dict[str, str]:
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    return tenant


# -- regime de apuração -----------------------------------------------------------------------------------------


async def test_regime_consulta_opta_uma_vez_e_prova(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    vazio = await _consultar(cliente, tenant, {"servico": "CONSULTARANOSCALENDARIOS102"})
    assert vazio.status_code == 200, vazio.text
    assert vazio.json()["dados"] is None
    assert vazio.json()["mensagens"][0]["codigo"] == "[Aviso-REGIME-MSG_ISN_055]"

    opcao = await _transmitir(cliente, tenant, "r-1", OPCAO, "2027")
    assert opcao.status_code == 200, opcao.text
    corpo = opcao.json()
    assert corpo["situacao"] == "concluida"
    assert corpo["id_servico"] == "EFETUAROPCAOREGIME101"
    assert corpo["periodo_apuracao"] == "2027"
    assert corpo["dados"]["regimeEscolhido"] == "CAIXA"
    assert corpo["numero_declaracao"] == str(corpo["dados"]["dataHoraOpcao"])
    assert corpo["confirmado_em"] is not None
    repetida = await _transmitir(cliente, tenant, "r-1", OPCAO, "2027")
    assert repetida.json()["operacao_id"] == corpo["operacao_id"]
    assert _envios(simulador, "EFETUAROPCAOREGIME101") == 1

    lida = await _consultar(
        cliente, tenant, {"servico": "CONSULTAROPCAOREGIME103", "anoCalendario": 2027}
    )
    assert lida.json()["dados"]["regimeEscolhido"] == "CAIXA"
    anos = await _consultar(cliente, tenant, {"servico": "CONSULTARANOSCALENDARIOS102"})
    assert anos.json()["dados"] == [{"anoCalendario": 2027, "regimeApurado": "CAIXA"}]
    resolucao = await _consultar(
        cliente, tenant, {"servico": "CONSULTARRESOLUCAO104", "anoCalendario": 2027}
    )
    assert resolucao.json()["dados"]["textoResolucao"]


@pytest.mark.parametrize(
    "campos",
    [
        {"tipoRegime": 0},  # descritivo CAIXA com tipo 0: MSG_ISN_053
        {"deAcordoResolucao": False},  # MSG_ISN_051
        {"tipoRegime": 2},  # MSG_ISN_060
        {"campoQueNaoExiste": 1},
    ],
)
async def test_regime_fora_da_pagina_e_recusado_antes_de_gastar(
    cliente, configuracao, campos: dict[str, Any]
) -> None:
    tenant = await _pronto(cliente)
    resposta = await _transmitir(cliente, tenant, "x-1", {**OPCAO, **campos}, "2027")
    assert resposta.status_code == 422
    assert _simulador(tenant).chamadas == []


async def test_recusa_na_consulta_previa_nao_envia_a_opcao(cliente, configuracao) -> None:
    """O índice (opção do ano) é lido antes do envio: a recusa dele para tudo e a operação fica não enviada."""
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    recusada = await _transmitir(cliente, tenant, "a-1", {**OPCAO, "anoOpcao": 2005}, "2005")
    assert recusada.status_code == 422
    assert recusada.json()["mensagens"][0]["codigo"] == "[EntradaIncorreta-REGIME-MSG_ISN_056]"
    de_novo = await _transmitir(cliente, tenant, "a-1", {**OPCAO, "anoOpcao": 2005}, "2005")
    assert de_novo.json()["codigo"] == recusada.json()["codigo"]
    assert _envios(simulador, "CONSULTAROPCAOREGIME103") == 2
    assert _envios(simulador, "EFETUAROPCAOREGIME101") == 0


async def test_recusa_da_receita_no_envio_fica_recusada(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.falhar("EFETUAROPCAOREGIME101", 400)
    recusada = await _transmitir(cliente, tenant, "b-1", OPCAO, "2027")
    assert recusada.status_code == 422
    assert recusada.json()["codigo"] == "INTEGRA_CONTADOR_ENTRADA_INVALIDA"
    lida = await cliente.get(
        f"/v1/integra-contador/operacoes/{recusada.json()['operacao_id']}", headers=_cab(tenant)
    )
    assert lida.json()["situacao"] == "recusada"
    assert (await _transmitir(cliente, tenant, "b-1", OPCAO, "2027")).status_code == 422
    assert _envios(simulador, "EFETUAROPCAOREGIME101") == 1


@pytest.mark.parametrize(
    "confirmacao",
    [
        None,
        {"contribuinte": CONTRIBUINTE, "referencia": "2026"},
        {"contribuinte": CONTRATANTE, "referencia": "2027"},
    ],
)
async def test_transmissao_exige_confirmacao_do_proprio_ato(
    cliente, configuracao, confirmacao: dict[str, str] | None
) -> None:
    tenant = await _pronto(cliente)
    corpo = _corpo_transmissao(OPCAO, None)
    if confirmacao is not None:
        corpo["confirmacao"] = confirmacao
    resposta = await cliente.post(
        "/v1/integra-contador/transmissoes",
        json=corpo,
        headers=_cab(tenant, **{"Idempotency-Key": "c-1"}),
    )
    assert resposta.json()["codigo"] == "INTEGRA_CONTADOR_CONFIRMACAO_AUSENTE"
    assert _simulador(tenant).chamadas == []


async def test_transmissao_em_producao_fica_desligada(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    resposta = await _transmitir(cliente, tenant, "p-1", OPCAO, "2027", ambiente="producao")
    assert resposta.status_code == 403
    assert resposta.json()["codigo"] == "INTEGRA_CONTADOR_TRANSMISSAO_DESLIGADA"


async def test_opcao_perdida_depois_do_efeito_conclui_pela_consulta(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.falhar("EFETUAROPCAOREGIME101", 504, depois=True)
    perdida = await _transmitir(cliente, tenant, "l-1", OPCAO, "2027")
    assert perdida.status_code == 504
    operacao_id = perdida.json()["operacao_id"]
    assert (await _transmitir(cliente, tenant, "l-2", OPCAO, "2027")).status_code == 409
    reconciliada = await _reconciliar(cliente, tenant, operacao_id)
    assert reconciliada.json()["situacao"] == "concluida"
    assert reconciliada.json()["dados"]["regimeEscolhido"] == "CAIXA"
    assert reconciliada.json()["numero_declaracao"]
    assert _envios(simulador, "EFETUAROPCAOREGIME101") == 1


async def test_opcao_perdida_sem_efeito_so_reenvia_com_a_decisao_de_quem_opera(
    cliente, configuracao, sessao_db
) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.falhar("EFETUAROPCAOREGIME101", 503)
    operacao_id = (await _transmitir(cliente, tenant, "s-1", OPCAO, "2027")).json()["operacao_id"]
    aberta = await _reconciliar(cliente, tenant, operacao_id)
    assert aberta.json()["situacao"] == "indeterminada"
    assert aberta.json()["aviso"]
    assert (await _transmitir(cliente, tenant, "s-1", OPCAO, "2027")).status_code == 504
    liberada = await _reconciliar(cliente, tenant, operacao_id, liberar_reenvio=True)
    assert liberada.json()["situacao"] == "nao_enviada"
    assert (await _transmitir(cliente, tenant, "s-1", OPCAO, "2027")).json()["situacao"] == (
        "concluida"
    )
    assert _envios(simulador, "EFETUAROPCAOREGIME101") == 2
    acoes = (
        await sessao_db.scalars(
            select(AuditoriaEvento.acao).where(AuditoriaEvento.tenant_id == uuid.UUID(tenant["id"]))
        )
    ).all()
    assert "integra_contador.liberar_reenvio" in acoes


# -- DEFIS --------------------------------------------------------------------------------------------------------


async def test_defis_transmite_retifica_e_consulta(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    nada = await _consultar(cliente, tenant, {"servico": "CONSDECLARACAO142"})
    assert nada.json()["mensagens"][0]["codigo"] == "[Aviso-DEFIS-MSG_0044]"

    original = await _transmitir(cliente, tenant, "d-1", _defis(), "2026")
    assert original.status_code == 200, original.text
    assert original.json()["numero_declaracao"] == f"{CONTRIBUINTE[:8]}2026001"
    assert original.json()["dados"]["reciboPdf"]
    retificadora = await _transmitir(cliente, tenant, "d-2", _defis(), "2026")
    assert retificadora.json()["numero_declaracao"] == f"{CONTRIBUINTE[:8]}2026002"

    todas = (await _consultar(cliente, tenant, {"servico": "CONSDECLARACAO142"})).json()["dados"]
    assert [(d["idDefis"], d["tipo"]) for d in todas] == [
        (f"{CONTRIBUINTE[:8]}2026001", 1),
        (f"{CONTRIBUINTE[:8]}2026002", 2),
    ]
    ultima = await _consultar(cliente, tenant, {"servico": "CONSULTIMADECREC143", "ano": 2026})
    assert ultima.json()["dados"]["idDefis"] == f"{CONTRIBUINTE[:8]}2026002"
    por_id = await _consultar(
        cliente, tenant, {"servico": "CONSDECREC144", "idDefis": f"{CONTRIBUINTE[:8]}2026001"}
    )
    assert por_id.json()["dados"]["declaracaoPdf"]
    sem = await _consultar(cliente, tenant, {"servico": "CONSDECREC144", "idDefis": "1" * 15})
    assert sem.json()["mensagens"][0]["codigo"] == "[Aviso-DEFIS-MSG_0045]"


async def test_defis_recusada_nao_grava_e_de_outro_contribuinte_e_recusa(
    cliente, configuracao
) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    recusada = await _transmitir(cliente, tenant, "e-1", _defis(participacao="90.00"), "2026")
    assert recusada.status_code == 422
    assert recusada.json()["mensagens"][0]["codigo"] == "[EntradaIncorreta-DEFIS-MSG_0026]"
    assert simulador.servicos.defis == {}
    # A DEFIS de outro contribuinte do mesmo contratante não é lida por este (MSG_0016).
    simulador.servicos.defis["99888777000166"] = [
        {"anoCalendario": 2026, "idDefis": "998887772026001", "tipo": 1, "dataHora": "0"}
    ]
    alheia = await _consultar(
        cliente, tenant, {"servico": "CONSDECREC144", "idDefis": "998887772026001"}
    )
    assert alheia.status_code == 422
    assert alheia.json()["mensagens"][0]["codigo"] == "[NãoAutorizado-DEFIS-MSG_0016]"


async def test_defis_perdida_conclui_pelo_indice_do_ano(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.servicos.defis[CONTRIBUINTE] = [
        {"anoCalendario": 2025, "idDefis": f"{CONTRIBUINTE[:8]}2025001", "tipo": 1, "dataHora": "0"}
    ]
    simulador.falhar("TRANSDECLARACAO141", None, depois=True)
    perdida = await _transmitir(cliente, tenant, "f-1", _defis(), "2026")
    assert perdida.status_code == 504
    reconciliada = await _reconciliar(cliente, tenant, perdida.json()["operacao_id"])
    assert reconciliada.json()["situacao"] == "concluida"
    assert reconciliada.json()["numero_declaracao"] == f"{CONTRIBUINTE[:8]}2026001"
    assert reconciliada.json()["dados"]["reciboPdf"]


async def test_defis_antes_de_2025_exige_inatividade(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    sem = await _transmitir(cliente, tenant, "g-1", _defis(ano=2024), "2024")
    assert sem.status_code == 422
    com = await _transmitir(cliente, tenant, "g-2", _defis(ano=2024, inatividade=2), "2024")
    assert com.status_code == 200, com.text


# -- procurações (preflight) --------------------------------------------------------------------------------------


async def test_consulta_de_procuracoes_pelo_contribuinte(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    lida = await _consultar(
        cliente, tenant, {"servico": "OBTERPROCURACAO41", "outorgado": CONTRATANTE}
    )
    assert lida.status_code == 200, lida.text
    assert "PGDAS-D - a partir de 01/2018" in lida.json()["dados"][0]["sistemas"]


async def test_sem_procuracao_o_servico_nao_e_chamado(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.procuracao_universal = False
    pedido = {"servico": "CONSULTAROPCAOREGIME103", "anoCalendario": 2027}
    recusada = await _consultar(cliente, tenant, pedido)
    assert recusada.json()["codigo"] == "INTEGRA_CONTADOR_PROCURACAO_AUSENTE"
    assert "OBTERPROCURACAO41" in recusada.json()["detail"]
    assert _envios(simulador, "CONSULTAROPCAOREGIME103") == 0
    # Procuração só de outro sistema, ou vencida: também não chama.
    simulador.servicos.procuracoes_ecac[(CONTRIBUINTE, CONTRATANTE)] = (
        "20991231",
        ("Caixa Postal - Mensagens",),
    )
    assert (await _consultar(cliente, tenant, pedido)).json()["codigo"] == (
        "INTEGRA_CONTADOR_PROCURACAO_AUSENTE"
    )
    simulador.servicos.procuracoes_ecac[(CONTRIBUINTE, CONTRATANTE)] = (
        "20000101",
        ("Simples Nacional - Opção pelo Regime de Apuração de Receitas",),
    )
    assert (await _consultar(cliente, tenant, pedido)).json()["codigo"] == (
        "INTEGRA_CONTADOR_PROCURACAO_AUSENTE"
    )
    assert _envios(simulador, "CONSULTAROPCAOREGIME103") == 0
    # Outorgada no e-CAC: a próxima consulta segue, e a procuração confirmada fica guardada.
    simulador.servicos.procuracoes_ecac[(CONTRIBUINTE, CONTRATANTE)] = (
        "20991231",
        ("Simples Nacional - Opção pelo Regime de Apuração de Receitas",),
    )
    primeira = await _consultar(cliente, tenant, pedido)
    assert primeira.status_code == 200, primeira.text
    assert (await _consultar(cliente, tenant, pedido)).status_code == 200
    assert _envios(simulador, "OBTERPROCURACAO41") == 4
    assert _envios(simulador, "CONSULTAROPCAOREGIME103") == 2


async def test_contribuinte_que_e_o_proprio_contratante_dispensa_procuracao(
    cliente, configuracao
) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.procuracao_universal = False
    resposta = await _consultar(
        cliente,
        tenant,
        {"servico": "CONSULTARANOSCALENDARIOS102"},
        contribuinte=CONTRATANTE,
    )
    assert resposta.status_code == 200
    assert _envios(simulador, "OBTERPROCURACAO41") == 0


# -- procurador (Autentica Procurador) ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "xml",
    [
        "isto não é base64!",
        base64.b64encode(b"<<<nao xml").decode(),
        _termo("outraRaiz"),
        base64.b64encode(b'<!DOCTYPE x [<!ENTITY e "x">]><termoDeAutorizacao/>').decode(),
    ],
)
async def test_termo_invalido_nao_sai(cliente, configuracao, xml: str) -> None:
    tenant = await _pronto(cliente)
    resposta = await cliente.post(
        "/v1/integra-contador/procuradores/termo",
        json={
            "ambiente": "simulacao",
            "procurador": PROCURADOR,
            "contribuinte": CONTRIBUINTE,
            "xml_base64": xml,
        },
        headers=_cab(tenant),
    )
    assert resposta.json()["codigo"] == "INTEGRA_CONTADOR_TERMO_INVALIDO"
    assert _simulador(tenant).chamadas == []


async def test_termo_guarda_token_selado_e_o_pedido_do_procurador_o_usa(
    cliente, configuracao, sessao_db
) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    termo = {
        "ambiente": "simulacao",
        "procurador": PROCURADOR,
        "contribuinte": CONTRIBUINTE,
        "xml_base64": _termo(),
    }
    enviado = await cliente.post(
        "/v1/integra-contador/procuradores/termo", json=termo, headers=_cab(tenant)
    )
    assert enviado.status_code == 200, enviado.text
    # Meia-noite de Brasília do dia seguinte que o Serpro informou (aqui, a data sintética do simulador).
    assert datetime.fromisoformat(enviado.json()["expira_em"]) == datetime(
        2099, 1, 2, 3, tzinfo=UTC
    )
    token = next(iter(simulador.tokens_procurador))
    assert token not in enviado.text
    registro = await sessao_db.scalar(
        select(ProcuradorIntegraContador).where(
            ProcuradorIntegraContador.tenant_id == uuid.UUID(tenant["id"])
        )
    )
    assert registro is not None and token.encode() not in registro.token_selado
    assert token not in repr(registro)
    # O mesmo termo de novo: o Serpro responde 304 com o token no `etag`; a validade vem do `expires`.
    em_cache = await cliente.post(
        "/v1/integra-contador/procuradores/termo", json=termo, headers=_cab(tenant)
    )
    assert em_cache.status_code == 200, em_cache.text
    # Mesmo instante: meia-noite de Brasília (200) = 03:00 GMT do `expires` (304).
    assert datetime.fromisoformat(em_cache.json()["expira_em"]) == datetime.fromisoformat(
        enviado.json()["expira_em"]
    )
    assert len(simulador.tokens_procurador) == 1

    pedido = {"servico": "CONSULTAROPCAOREGIME103", "anoCalendario": 2027}
    lida = await _consultar(cliente, tenant, pedido, autor=PROCURADOR)
    assert lida.status_code == 200, lida.text
    assert simulador.cabecalhos[-1]["autenticar_procurador_token"] == token
    # Preflight com o procurador como outorgado.
    sem_termo = await _consultar(cliente, tenant, pedido, autor=OUTRO_PROCURADOR)
    assert sem_termo.json()["codigo"] == "INTEGRA_CONTADOR_PROCURADOR_SEM_TERMO"
    chamadas = len(simulador.chamadas)

    opcao = await _transmitir(cliente, tenant, "t-1", OPCAO, "2027", autor=PROCURADOR)
    assert opcao.json()["situacao"] == "concluida"
    operacao = await sessao_db.get(OperacaoIntegraContador, uuid.UUID(opcao.json()["operacao_id"]))
    assert operacao is not None and operacao.autor == PROCURADOR
    assert len(simulador.chamadas) > chamadas


async def test_token_do_procurador_e_do_tenant(cliente, configuracao) -> None:
    tenant_a = await _pronto(cliente)
    tenant_b = await _pronto(cliente)
    termo = {
        "ambiente": "simulacao",
        "procurador": PROCURADOR,
        "contribuinte": CONTRIBUINTE,
        "xml_base64": _termo(),
    }
    assert (
        await cliente.post(
            "/v1/integra-contador/procuradores/termo", json=termo, headers=_cab(tenant_a)
        )
    ).status_code == 200
    de_b = await _consultar(
        cliente, tenant_b, {"servico": "CONSULTARANOSCALENDARIOS102"}, autor=PROCURADOR
    )
    assert de_b.json()["codigo"] == "INTEGRA_CONTADOR_PROCURADOR_SEM_TERMO"
    assert _simulador(tenant_b).chamadas == []


async def test_termo_recusado_pelo_servico_nao_guarda_nada(
    cliente, configuracao, sessao_db
) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.falhar("ENVIOXMLASSINADO81", 500)
    simulador.falhar("ENVIOXMLASSINADO81", 500)
    simulador.falhar("ENVIOXMLASSINADO81", 500)
    falhou = await cliente.post(
        "/v1/integra-contador/procuradores/termo",
        json={
            "ambiente": "simulacao",
            "procurador": PROCURADOR,
            "contribuinte": CONTRIBUINTE,
            "xml_base64": _termo(),
        },
        headers=_cab(tenant),
    )
    assert falhou.status_code == 503
    assert await sessao_db.scalar(select(ProcuradorIntegraContador)) is None


# -- isolamento das rotas novas -------------------------------------------------------------------------------------


async def test_rotas_genericas_isolam_o_outro_tenant(cliente, configuracao) -> None:
    tenant_a = await _pronto(cliente)
    sem_credencial = await _tenant(cliente)
    assert (await _transmitir(cliente, tenant_a, "k-1", OPCAO, "2027")).status_code == 200
    # B sem credencial: recusa antes de qualquer chamada, mesma chave de idempotência sem colisão com A.
    consulta = await _consultar(cliente, sem_credencial, {"servico": "CONSULTARANOSCALENDARIOS102"})
    assert consulta.json()["codigo"] == "INTEGRA_CONTADOR_CREDENCIAL_AUSENTE"
    transmissao = await _transmitir(cliente, sem_credencial, "k-1", OPCAO, "2027")
    assert transmissao.json()["codigo"] == "INTEGRA_CONTADOR_CREDENCIAL_AUSENTE"
    termo = await cliente.post(
        "/v1/integra-contador/procuradores/termo",
        json={
            "ambiente": "simulacao",
            "procurador": PROCURADOR,
            "contribuinte": CONTRIBUINTE,
            "xml_base64": _termo(),
        },
        headers=_cab(sem_credencial),
    )
    assert termo.json()["codigo"] == "INTEGRA_CONTADOR_CREDENCIAL_AUSENTE"
    # B com credencial própria: a opção de A não existe no simulador de B.
    tenant_b = await _pronto(cliente)
    lida = await _consultar(
        cliente, tenant_b, {"servico": "CONSULTAROPCAOREGIME103", "anoCalendario": 2027}
    )
    assert lida.json()["dados"] is None
    repetida = await _transmitir(cliente, tenant_b, "k-1", OPCAO, "2027")
    assert repetida.json()["situacao"] == "concluida"
    assert _envios(_simulador(tenant_b), "EFETUAROPCAOREGIME101") == 1


# -- operação presa em `enviando` -----------------------------------------------------------------------------------


async def test_enviando_parada_alem_do_prazo_so_sai_pela_consulta_e_pela_decisao(
    cliente, configuracao, sessao_db
) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    corpo = _corpo_transmissao(OPCAO, "2027")
    operacao = OperacaoIntegraContador(
        tenant_id=uuid.UUID(tenant["id"]),
        chave_idempotencia="caiu-1",
        hash_pedido=hash_canonico(
            rotas.TransmissaoIn.model_validate(corpo).model_dump(mode="json")
        ),
        ambiente="simulacao",
        id_servico="EFETUAROPCAOREGIME101",
        contribuinte=CONTRIBUINTE,
        periodo_apuracao="2027",
        situacao="enviando",
        pedido={},
        antes={"opcoes": []},
    )
    sessao_db.add(operacao)
    await sessao_db.commit()
    operacao_id = str(operacao.id)

    # Dentro do prazo: pode ser a chamada original; nada a libera.
    assert (
        await _reconciliar(cliente, tenant, operacao_id, liberar_reenvio=True)
    ).status_code == 409

    # O processo caiu: a linha não muda há mais que o prazo (o relógio é o do banco).
    await sessao_db.execute(
        text(
            "update integra_contador_operacoes set updated_at = now() - make_interval(secs => :s) "
            "where id = :id"
        ),
        {"s": integra.PRAZO_ENVIANDO.total_seconds() + 60, "id": operacao.id},
    )
    await sessao_db.commit()
    consultada = await _reconciliar(cliente, tenant, operacao_id)
    assert consultada.json()["situacao"] == "indeterminada"
    assert consultada.json()["aviso"]
    # A consulta é obrigatória: feita na tentativa dentro do prazo e de novo depois dele.
    assert _envios(simulador, "CONSULTAROPCAOREGIME103") == 2
    assert (await _transmitir(cliente, tenant, "caiu-1", OPCAO, "2027")).status_code == 504
    liberada = await _reconciliar(cliente, tenant, operacao_id, liberar_reenvio=True)
    assert liberada.json()["situacao"] == "nao_enviada"
    reenviada = await _transmitir(cliente, tenant, "caiu-1", OPCAO, "2027")
    assert reenviada.json()["situacao"] == "concluida"
    assert _envios(simulador, "EFETUAROPCAOREGIME101") == 1
    acoes = (
        await sessao_db.scalars(
            select(AuditoriaEvento.acao).where(AuditoriaEvento.tenant_id == uuid.UUID(tenant["id"]))
        )
    ).all()
    assert "integra_contador.enviando_expirada" in acoes
    assert "integra_contador.liberar_reenvio" in acoes


async def test_enviando_expirada_com_efeito_conclui_sem_segunda_transmissao(
    cliente, configuracao, sessao_db
) -> None:
    """A Receita recebeu antes de o processo cair: a consulta acha a opção e conclui; nada é reenviado."""
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    assert (await _transmitir(cliente, tenant, "z-0", OPCAO, "2027")).status_code == 200
    operacao = OperacaoIntegraContador(
        tenant_id=uuid.UUID(tenant["id"]),
        chave_idempotencia="z-1",
        hash_pedido="0" * 64,
        ambiente="simulacao",
        id_servico="EFETUAROPCAOREGIME101",
        contribuinte=CONTRIBUINTE,
        periodo_apuracao="2028",
        situacao="enviando",
        pedido={},
        antes={"opcoes": []},
    )
    sessao_db.add(operacao)
    await sessao_db.commit()
    simulador.servicos.regimes[(CONTRIBUINTE, 2028)] = {
        "anoCalendario": 2028,
        "regimeEscolhido": "COMPETENCIA",
        "dataHoraOpcao": 20280101000001,
    }
    await sessao_db.execute(
        text(
            "update integra_contador_operacoes set updated_at = now() - interval '1 day' where id = :id"
        ),
        {"id": operacao.id},
    )
    await sessao_db.commit()
    concluida = await _reconciliar(cliente, tenant, str(operacao.id))
    assert concluida.json()["situacao"] == "concluida"
    assert concluida.json()["numero_declaracao"] == "20280101000001"
    assert _envios(simulador, "EFETUAROPCAOREGIME101") == 1


def test_prazo_de_enviando_excede_com_folga_a_chamada_mais_longa() -> None:
    assert integra.PIOR_CASO_ESCRITA_S >= integra.PEDIDOS_POR_ESCRITA * 4 * 30
    assert integra.PRAZO_ENVIANDO.total_seconds() >= 4 * integra.PIOR_CASO_ESCRITA_S


async def test_das_de_processo_sem_consulta_so_sai_pela_decisao(cliente, configuracao) -> None:
    from tests.test_integra_contador_rotas import _das

    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.processos[7] = __import__("decimal").Decimal("50.00")
    simulador.falhar("GERARDASPROCESSO18", 504, depois=True)
    perdido = await _das(cliente, tenant, "dp-1", tipo="processo", numero_processo=7)
    operacao_id = perdido.json()["operacao_id"]
    liberada = await _reconciliar(cliente, tenant, operacao_id, liberar_reenvio=True)
    assert liberada.json()["situacao"] == "nao_enviada"
    assert (await _das(cliente, tenant, "dp-1", tipo="processo", numero_processo=7)).json()[
        "situacao"
    ] == "concluida"


# -- ramos sem caminho pela rota feliz ------------------------------------------------------------------------------


def _recusa(codigo: str) -> RecusaDefinitiva:
    return RecusaDefinitiva(
        CodigoErro.INTEGRA_CONTADOR_ENTRADA_INVALIDA, "x", mensagens=(Mensagem(codigo, "t"),)
    )


class _Falha:
    """Chamada que recusa com a mensagem dada (o 404 com `Aviso-*` que a página não descarta)."""

    def __init__(self, codigo: str) -> None:
        self.codigo = codigo

    async def __call__(self, servico: Any, dados: dict[str, Any]) -> Any:
        raise _recusa(self.codigo)


@pytest.mark.parametrize(
    ("indice", "aviso", "vazio"),
    [
        (contratos._indice_regime, "[Aviso-REGIME-MSG_ISN_057]", {"opcoes": []}),
        (contratos._indice_defis, "[Aviso-DEFIS-MSG_0044]", {"declaracoes": []}),
    ],
)
async def test_indice_le_o_aviso_de_nada_encontrado_tambem_como_recusa(
    indice: Any, aviso: str, vazio: dict[str, list[str]]
) -> None:
    assert await indice(_Falha(aviso), "2027") == vazio
    with pytest.raises(RecusaDefinitiva):
        await indice(_Falha("[EntradaIncorreta-X-1]"), "2027")


def test_resposta_do_termo_sem_token_e_inacessivel() -> None:
    sem = Resposta(200, (), {"data_hora_expiracao": "2099-01-02T00:00:00"}, "{}", "0" * 64)
    with pytest.raises(Inacessivel):
        integra._token_do_termo(sem)


async def test_token_do_procurador_que_nao_abre_e_sem_termo(
    cliente, configuracao, sessao_db
) -> None:
    tenant = await _pronto(cliente)
    enviado = await cliente.post(
        "/v1/integra-contador/procuradores/termo",
        json={
            "ambiente": "simulacao",
            "procurador": PROCURADOR,
            "contribuinte": CONTRIBUINTE,
            "xml_base64": _termo(),
        },
        headers=_cab(tenant),
    )
    assert enviado.status_code == 200
    await sessao_db.execute(
        text("update integra_contador_procuradores set token_selado = '\\x00'::bytea")
    )
    await sessao_db.commit()
    lida = await _consultar(
        cliente, tenant, {"servico": "CONSULTARANOSCALENDARIOS102"}, autor=PROCURADOR
    )
    assert lida.json()["codigo"] == "INTEGRA_CONTADOR_PROCURADOR_SEM_TERMO"


async def test_preflight_le_404_sem_procuracao_e_propaga_outra_recusa() -> None:
    from tests.test_integra_contador_cliente import CHAVE as CHAVE_CLIENTE
    from tests.test_integra_contador_cliente import SEGREDO as SEGREDO_CLIENTE

    simulador = SimuladorIntegraContador(
        consumer_key=CHAVE_CLIENTE,
        consumer_secret=SEGREDO_CLIENTE,
        contratante=CONTRATANTE,
        procuracao_universal=True,
    )
    interno = simulador.transporte()
    respostas: list[tuple[int, str]] = []

    async def responder(pedido: httpx.Request) -> httpx.Response:
        if pedido.url == catalogo.URL_AUTENTICACAO:
            return await interno.handle_async_request(pedido)
        status, codigo = respostas.pop(0)
        return httpx.Response(
            status, json={"status": status, "mensagens": [{"codigo": codigo, "texto": "t"}]}
        )

    cliente_ic = ClienteIntegraContador(
        Credencial(CONTRATANTE, CHAVE_CLIENTE, SEGREDO_CLIENTE),
        transporte=httpx.MockTransport(responder),
        cache=CacheDeTokens(),
    )
    tenant = Tenant(id=uuid.uuid4(), slug="t", nome="t", api_key_prefix="p", api_key_hash="h")
    chamada = integra.Chamada(tenant, cliente_ic, Identificacao(CONTRIBUINTE))
    respostas.append((404, "[Aviso-PROCURACOES-40400]"))
    with pytest.raises(RecusaDefinitiva) as sem:
        await chamada(catalogo.CONSULTAR_OPCAO_REGIME, {"anoCalendario": 2027})
    assert sem.value.codigo is CodigoErro.INTEGRA_CONTADOR_PROCURACAO_AUSENTE
    respostas.append((403, "[AcessoNegado-PROCURACOES-40300]"))
    with pytest.raises(RecusaDefinitiva) as negado:
        await chamada(catalogo.CONSULTAR_OPCAO_REGIME, {"anoCalendario": 2027})
    assert negado.value.codigo is CodigoErro.INTEGRA_CONTADOR_ACESSO_NEGADO


async def test_operacao_aberta_so_trava_o_proprio_grupo(cliente, configuracao) -> None:
    """Opção de regime de 2027 sem desfecho não trava a DEFIS de 2027 do mesmo contribuinte (outro serviço)."""
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.falhar("EFETUAROPCAOREGIME101", 504, depois=True)
    assert (await _transmitir(cliente, tenant, "gr-1", OPCAO, "2027")).status_code == 504
    assert (await _transmitir(cliente, tenant, "gr-2", OPCAO, "2027")).status_code == 409
    defis = await _transmitir(cliente, tenant, "gr-3", _defis(ano=2027), "2027")
    assert defis.status_code == 200, defis.text


async def _enviar_termo(cliente, tenant):
    return await cliente.post(
        "/v1/integra-contador/procuradores/termo",
        json={
            "ambiente": "simulacao",
            "procurador": PROCURADOR,
            "contribuinte": CONTRIBUINTE,
            "xml_base64": _termo(),
        },
        headers=_cab(tenant),
    )


@pytest.mark.parametrize(
    ("campo", "valor"),
    [
        ("EXPIRACAO_TERMO", ""),
        ("EXPIRACAO_TERMO", "amanhã"),
        ("EXPIRES_TERMO", ""),
        ("EXPIRES_TERMO", "ontem"),
    ],
)
async def test_termo_sem_validade_legivel_e_inacessivel_e_nao_500(
    cliente, configuracao, monkeypatch, campo: str, valor: str
) -> None:
    """O 200 sem `data_hora_expiracao` e o 304 sem `Expires` (ou ilegíveis) são resposta sem validade."""
    from app.integra_contador import simulador_servicos

    tenant = await _pronto(cliente)
    monkeypatch.setattr(simulador_servicos, campo, valor)
    if campo == "EXPIRES_TERMO":
        assert (await _enviar_termo(cliente, tenant)).status_code == 200  # o 200 grava
    resposta = await _enviar_termo(cliente, tenant)  # o mesmo termo outra vez: 304 (cache)
    if campo == "EXPIRACAO_TERMO":
        assert resposta.status_code == 503, resposta.text
    else:
        assert resposta.status_code == 503, resposta.text
    assert resposta.json()["codigo"] == "INTEGRA_CONTADOR_INACESSIVEL"
    assert "validade" in resposta.json()["detail"]


@pytest.mark.parametrize(
    ("texto", "esperado_utc"),
    [
        ("2099-01-02T00:00:00", datetime(2099, 1, 2, 3, tzinfo=UTC)),  # sem fuso: Brasília (UTC-3)
        ("2099-01-02T00:00:00-03:00", datetime(2099, 1, 2, 3, tzinfo=UTC)),
        (
            "2099-01-02T00:00:00+00:00",
            datetime(2099, 1, 2, 0, tzinfo=UTC),
        ),  # com fuso: converte, não troca
    ],
)
async def test_validade_do_termo_respeita_o_fuso_da_string(
    cliente, configuracao, sessao_db, monkeypatch, texto: str, esperado_utc: datetime
) -> None:
    from app.integra_contador import simulador_servicos

    tenant = await _pronto(cliente)
    monkeypatch.setattr(simulador_servicos, "EXPIRACAO_TERMO", texto)
    assert (await _enviar_termo(cliente, tenant)).status_code == 200
    registro = await sessao_db.scalar(
        select(ProcuradorIntegraContador).where(
            ProcuradorIntegraContador.tenant_id == uuid.UUID(tenant["id"])
        )
    )
    assert registro.expira_em == esperado_utc


async def test_indice_da_dasn_le_lista_vazia_e_aviso_200_e_nao_engole_recusa_de_entrada() -> None:
    """A consulta 152 não tem recusa de "sem declaração": os `Aviso-DASNSIMEI-*` vêm com HTTP 200 e sem `dados`;
    `EntradaIncorreta-DASNSIMEI-10000` (400) é entrada inválida e sobe."""

    class _Resp:
        def __init__(self, dados: Any) -> None:
            self.dados = dados

        async def __call__(self, servico: Any, dados: dict[str, Any]) -> Resposta:
            return Resposta(200, (), self.dados, "{}", "0" * 64)

        contribuinte = type("C", (), {"numero": CONTRIBUINTE})()

    assert await contratos._indice_dasn(_Resp(None), "2026") == {"declaracoes": []}
    assert await contratos._indice_dasn(_Resp([]), "2026") == {"declaracoes": []}
    lista = [{"idDeclaracao": "111111112026002"}, {"idDeclaracao": "111111112026001"}]
    assert await contratos._indice_dasn(_Resp(lista), "2026") == {
        "declaracoes": ["111111112026001", "111111112026002"]
    }
    falha = _Falha("EntradaIncorreta-DASNSIMEI-10000")
    falha.contribuinte = _Resp(None).contribuinte
    with pytest.raises(RecusaDefinitiva):
        await contratos._indice_dasn(falha, "2026")
