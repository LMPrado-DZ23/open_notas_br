"""Simulador dos serviços além do PGDAS-D: cada recusa com o código da página de mensagens do serviço.

O estado (opções de regime, DEFIS, termos) só muda quando o serviço aceita.
"""

from __future__ import annotations

import base64
from typing import Any

import pytest
from app.integra_contador import catalogo
from app.integra_contador.cliente import (
    CacheDeTokens,
    ClienteIntegraContador,
    Credencial,
    Identificacao,
    RecusaDefinitiva,
)
from app.integra_contador.simulador import SimuladorIntegraContador
from app.integra_contador.simulador_base import Recusa
from app.integra_contador.simulador_servicos import SISTEMAS_ECAC

from tests.test_integra_contador_cliente import CHAVE, CONTRATANTE, CONTRIBUINTE, SEGREDO

OPCAO = {
    "anoOpcao": 2027,
    "tipoRegime": 0,
    "descritivoRegime": "COMPETENCIA",
    "deAcordoResolucao": True,
}


def _sim() -> SimuladorIntegraContador:
    return SimuladorIntegraContador(
        consumer_key=CHAVE, consumer_secret=SEGREDO, contratante=CONTRATANTE
    )


def _codigo(acao: Any) -> str:
    with pytest.raises(Recusa) as erro:
        acao()
    return erro.value.codigo


def test_termo_recusas_da_pagina_de_mensagens() -> None:
    sim = _sim()
    assert _codigo(lambda: sim.enviar_termo(CONTRATANTE, {})) == (
        "[EntradaIncorreta-AUTENTICAPROCURADOR-002]"
    )
    assert _codigo(lambda: sim.enviar_termo(CONTRATANTE, {"xml": "@@"})) == (
        "[EntradaIncorreta-AUTENTICAPROCURADOR-020]"
    )
    outro = base64.b64encode(b"<outro/>").decode()
    assert _codigo(lambda: sim.enviar_termo(CONTRATANTE, {"xml": outro})) == (
        "[EntradaIncorreta-AUTENTICAPROCURADOR-019]"
    )
    assert sim.tokens_procurador == set()


def test_procuracoes_validam_par_e_outorgante() -> None:
    sim = _sim()
    sem_tipo = {"outorgante": CONTRIBUINTE, "outorgado": CONTRATANTE, "tipoOutorgado": "2"}
    assert _codigo(lambda: sim._obter_procuracao(CONTRIBUINTE, sem_tipo)) == (
        "[EntrataIncorreta-PROCURACOES-40007]"
    )
    outro = {**sem_tipo, "tipoOutorgante": "2", "outorgante": "99888777000166"}
    with pytest.raises(Recusa) as negado:
        sim._obter_procuracao(CONTRIBUINTE, outro)
    assert (negado.value.status, negado.value.codigo) == (403, "[AcessoNegado-PROCURACOES-40300]")
    sem = sim._obter_procuracao(CONTRIBUINTE, {**sem_tipo, "tipoOutorgante": "2"})
    assert sem == (
        [{"codigo": "[Aviso-PROCURACOES-40400]", "texto": "Não possui procuração ativa."}],
        None,
    )
    sim.procuracoes.add((CONTRATANTE, CONTRIBUINTE))
    _, dados = sim._obter_procuracao(CONTRIBUINTE, {**sem_tipo, "tipoOutorgante": "2"})
    assert dados[0]["sistemas"] == list(SISTEMAS_ECAC)
    assert dados[0]["nrsistemas"] == len(SISTEMAS_ECAC)


@pytest.mark.parametrize(
    ("dados", "codigo"),
    [
        ({**OPCAO, "anoOpcao": None}, "MSG_ISN_058"),
        ({**OPCAO, "anoOpcao": 1999}, "MSG_ISN_056"),
        ({**OPCAO, "tipoRegime": 5}, "MSG_ISN_060"),
        ({**OPCAO, "descritivoRegime": "OUTRO"}, "MSG_ISN_049"),
        ({**OPCAO, "tipoRegime": 1}, "MSG_ISN_053"),
        ({**OPCAO, "deAcordoResolucao": False}, "MSG_ISN_051"),
    ],
)
def test_regime_recusas_e_nada_e_gravado(dados: dict[str, Any], codigo: str) -> None:
    sim = _sim()
    assert _codigo(lambda: sim._regime_efetuar(CONTRIBUINTE, dados)) == (
        f"[EntradaIncorreta-REGIME-{codigo}]"
    )
    assert sim.servicos.regimes == {}


def test_regime_competencia_sem_resolucao_e_segunda_opcao_e_aviso() -> None:
    sim = _sim()
    mensagens, opcao = sim._regime_efetuar(CONTRIBUINTE, OPCAO)
    assert mensagens[0]["codigo"] == "[Sucesso-REGIME-MSG_ISN_054]"
    assert opcao["textoResolucao"] is None
    de_novo, mesma = sim._regime_efetuar(CONTRIBUINTE, OPCAO)
    assert de_novo[0]["codigo"] == "[Aviso-REGIME-MSG_ISN_052]"
    assert mesma is opcao
    assert _codigo(lambda: sim._regime_resolucao(CONTRIBUINTE, {})) == (
        "[EntradaIncorreta-REGIME-MSG_ISN_058]"
    )


def _empresa(**extra: Any) -> dict[str, Any]:
    return {
        "socios": [{"participacaoCapitalSocial": 60}],
        "participacaoCotasTesouraria": 40,
        "estabelecimentos": [{"aquisicoesMercadoInterno": 10, "totalEntradas": 10}],
        **extra,
    }


def test_defis_recusas_da_pagina() -> None:
    sim = _sim()
    assert _codigo(lambda: sim._defis_transmitir(CONTRIBUINTE, {"ano": "2026"})) == (
        "[EntradaIncorreta-DEFIS-MSG_0038]"
    )
    curta = _empresa(estabelecimentos=[{"aquisicoesMercadoInterno": 10, "totalEntradas": 9}])
    assert (
        _codigo(lambda: sim._defis_transmitir(CONTRIBUINTE, {"ano": 2026, "empresa": curta}))
        == "[EntradaIncorreta-DEFIS-MSG_0028]"
    )
    assert _codigo(lambda: sim._defis_declaracoes(CONTRIBUINTE, {"ano": 2026})) == (
        "[EntradaIncorreta-DEFIS-MSG_0043]"
    )
    assert sim._defis_ultima(CONTRIBUINTE, {"ano": 2026})[0][0]["codigo"] == (
        "[Aviso-DEFIS-MSG_0042]"
    )
    assert sim.servicos.defis == {}


def test_defis_de_situacao_especial_tem_tipo_3_e_4() -> None:
    sim = _sim()
    especial = {"ano": 2026, "empresa": _empresa(), "situacaoEspecial": {"tipoEvento": 1}}
    sim._defis_transmitir(CONTRIBUINTE, especial)
    sim._defis_transmitir(CONTRIBUINTE, especial)
    assert [d["tipo"] for d in sim.servicos.defis[CONTRIBUINTE]] == [3, 4]


async def test_contribuinte_cpf_so_nos_sistemas_que_o_aceitam() -> None:
    sim = _sim()
    sim.procuracao_universal = True
    cliente = ClienteIntegraContador(
        Credencial(CONTRATANTE, CHAVE, SEGREDO), transporte=sim.transporte(), cache=CacheDeTokens()
    )
    pessoa = Identificacao("52998224725", 1)
    resposta = await cliente.chamar(
        catalogo.OBTER_PROCURACAO,
        contribuinte=pessoa,
        dados={
            "outorgante": "52998224725",
            "tipoOutorgante": "1",
            "outorgado": CONTRATANTE,
            "tipoOutorgado": "2",
        },
    )
    assert resposta.dados[0]["dtexpiracao"] == "20991231"
    with pytest.raises(RecusaDefinitiva) as cnpj_apenas:
        await cliente.chamar(
            catalogo.CONSULTAR_OPCAO_REGIME, contribuinte=pessoa, dados={"anoCalendario": 2027}
        )
    assert cnpj_apenas.value.mensagens[0].codigo.endswith("ICGERENCIADOR-043")


def test_mei_pagamentos_e_sicalc_recusas_da_pagina() -> None:
    sim = _sim()
    assert _codigo(lambda: sim._das_mei(CONTRIBUINTE, {"periodoApuracao": "2026"})) == (
        "[EntradaIncorreta-PGMEI-MSG_23030]"
    )
    assert _codigo(lambda: sim._beneficio_mei(CONTRIBUINTE, {"anoCalendario": 2026})) == (
        "[EntradaIncorreta-PGMEI-MSG_23030]"
    )
    sim.servicos.pagos_mei.add((CONTRIBUINTE, "202601"))
    mensagens, dados = sim._das_mei_codigo_barras(CONTRIBUINTE, {"periodoApuracao": "202601"})
    assert (mensagens[0]["codigo"], dados) == ("[Aviso-PGMEI-MSG_23018]", None)
    for dados_dasn in (
        {"cnpjCompleto": "1", "anoCalendario": 2026},
        {"cnpjCompleto": CONTRIBUINTE},
    ):
        assert _codigo(lambda d=dados_dasn: sim._dasn_consultar(CONTRIBUINTE, d)) == (
            "EntradaIncorreta-DASNSIMEI-10000"
        )
    sem_declaracao = {"cnpjCompleto": CONTRIBUINTE, "anoCalendario": 2026}
    assert _codigo(lambda: sim._dasn_transmitir(CONTRIBUINTE, sem_declaracao)) == (
        "EntradaIncorreta-DASNSIMEI-10000"
    )
    assert _codigo(lambda: sim._pagamentos(CONTRIBUINTE, {"tamanhoDaPagina": 0})) == (
        "EntradaIncorreta-PAGTOWEB-00001"
    )
    assert _codigo(lambda: sim._darf(CONTRIBUINTE, {"codigoReceita": "9999"})) == (
        "[EntradaIncorreta-SICALC]"
    )
    assert sim.servicos.darfs == {}
    assert sim.servicos.dasn == {}
