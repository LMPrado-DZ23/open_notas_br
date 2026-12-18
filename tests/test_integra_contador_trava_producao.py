"""Trava de escrita em produção e inventário dos serviços que mudam estado.

O que se prova: toda rota que gera documento ou ato na Receita (`/Declarar` e `/Emitir`) recusa em produção, sem a
chave do operador (D38), antes de credencial, preflight e orçamento; um serviço novo que muda estado sem rota
guardada, ou sem sucesso só de 200, quebra a suíte; o cálculo do PGDAS-D sem transmissão com a rede caída segue
`INTEGRA_CONTADOR_INACESSIVEL` (nunca indeterminado); `Erro*` com 200 em `/Declarar` e `/Emitir` é indeterminado.
"""

from __future__ import annotations

import ast
import inspect
from typing import Any, get_args

import httpx
import pytest
from app.api.v1 import integra_contador as rotas
from app.core.catalogo_erros import CodigoErro
from app.integra_contador import catalogo, contratos
from app.integra_contador.cliente import (
    CacheDeTokens,
    ClienteIntegraContador,
    Credencial,
    Identificacao,
    ResultadoIndeterminado,
)
from app.integra_contador.simulador import SimuladorIntegraContador

from tests.test_integra_contador_cliente import CHAVE, CONTRATANTE, SEGREDO
from tests.test_integra_contador_pagamentos import DARF
from tests.test_integra_contador_rotas import (
    CONTRIBUINTE,
    _cab,
    _declaracao,
    _simulador,
    _tenant,
    configuracao,
)
from tests.test_integra_contador_servicos import _pronto

__all__ = ["configuracao"]

REF_DCTF = {"categoria": "GERAL_MENSAL", "anoPA": "2027", "mesPA": "11"}
#: Um corpo válido por serviço de emissão (o inventário abaixo exige um para cada classe de `contratos.Emissao`).
AMOSTRAS: dict[str, dict[str, Any]] = {
    "GERARDASPDF21": {"periodoApuracao": "202610"},
    "GERARDASCODBARRA22": {"periodoApuracao": "202610"},
    "EMITIRCCMEI121": {},
    "GERARDASEXCESSO153": {"anoCalendario": 2026},
    "COMPARRECADACAO72": {"numeroDocumento": "1" * 17},
    "CONSOLIDARGERARDARF51": DARF,
    "GERARDARFCODBARRA53": {**DARF, "servico": "GERARDARFCODBARRA53"},
    "GERARGUIA31": REF_DCTF,
    "GERARGUIAANDAMENTO313": REF_DCTF,
    **{f"GERARDAS{n}1": {"parcelaParaEmitir": 202701} for n in range(16, 24)},
}


def _classes_de(uniao: Any) -> list[type]:
    return list(get_args(get_args(uniao)[0]))


def test_todo_servico_de_emissao_tem_amostra_e_so_200_como_sucesso() -> None:
    emissao = _classes_de(contratos.Emissao)
    assert {c.SERVICO.id_servico for c in emissao} == set(AMOSTRAS)
    for classe in emissao:
        assert classe.SERVICO.sucessos == frozenset({200}), classe.SERVICO


def test_servico_que_muda_estado_so_existe_atras_de_rota_guardada() -> None:
    """Todo serviço `/Declarar` ou `/Emitir` do catálogo está em `Emissao`, em `Transmissao` ou é do PGDAS-D (rotas
    próprias); novo serviço de escrita sem isso quebra a suíte. 202, 204 e 304 (esperas e cache) nunca valem para
    escrita: ficam nas consultas."""
    guardados = {c.SERVICO.id_servico for c in _classes_de(contratos.Emissao)}
    guardados |= {c.SERVICO.id_servico for c in _classes_de(contratos.Transmissao)}
    guardados |= {
        catalogo.TRANSMITIR_DECLARACAO.id_servico,
        catalogo.GERAR_DAS.id_servico,
        catalogo.GERAR_DAS_COBRANCA.id_servico,
        catalogo.GERAR_DAS_PROCESSO.id_servico,
        catalogo.GERAR_DAS_AVULSO.id_servico,
    }
    mudam = {s.id_servico: s for s in catalogo.SERVICOS if s.tipo.muda_estado}
    # O relatório do SITFIS é `/Emitir` no catálogo, mas só devolve o PDF do protocolo (sem efeito na Receita): vai
    # pela consulta, e é o único com 202 e 204 (espera, não conclusão). Nunca passa por `escrever`/`_concluir`.
    consultas = {c.SERVICO.id_servico for c in _classes_de(contratos.Consulta)}
    sem_efeito = {i for i in mudam if i in consultas}
    assert sem_efeito == {"RELATORIOSITFIS92"}
    assert set(mudam) - guardados - sem_efeito == set()
    assert all(s.sucessos == frozenset({200}) for i, s in mudam.items() if i not in sem_efeito)
    assert mudam["RELATORIOSITFIS92"].sucessos == frozenset({200, 202, 204})


def test_toda_rota_que_escreve_aplica_a_trava_de_producao() -> None:
    """Análise estática: função de rota que chama `integra.escrever` chama também `_exigir_escrita_habilitada`."""
    arvore = ast.parse(inspect.getsource(rotas))
    escritoras = []
    for no in ast.walk(arvore):
        if isinstance(no, ast.AsyncFunctionDef):
            chamadas = {
                (n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", ""))
                for n in ast.walk(no)
                if isinstance(n, ast.Call)
            }
            if "escrever" in chamadas:
                escritoras.append(no.name)
                assert "_exigir_escrita_habilitada" in chamadas, no.name
    assert sorted(escritoras) == ["declarar", "emitir", "gerar_das", "transmitir"]


@pytest.mark.parametrize("id_servico", sorted(AMOSTRAS))
async def test_emissao_em_producao_sem_a_chave_do_operador_recusa_antes_de_tudo(
    cliente, configuracao, id_servico: str
) -> None:
    sem_credencial = await _tenant(cliente)  # nem credencial: a trava vem antes
    corpo = {
        "ambiente": "producao",
        "contribuinte": CONTRIBUINTE,
        "pedido": {"servico": id_servico, **AMOSTRAS[id_servico]},
    }
    resposta = await cliente.post(
        "/v1/integra-contador/emissoes",
        json=corpo,
        headers=_cab(sem_credencial, **{"Idempotency-Key": "p-1"}),
    )
    assert resposta.status_code == 403, resposta.text
    assert resposta.json()["codigo"] == "INTEGRA_CONTADOR_TRANSMISSAO_DESLIGADA"


async def test_das_do_pgdasd_em_producao_sem_a_chave_recusa(cliente, configuracao) -> None:
    sem_credencial = await _tenant(cliente)
    resposta = await cliente.post(
        "/v1/integra-contador/pgdasd/das",
        json={
            "ambiente": "producao",
            "contribuinte": CONTRIBUINTE,
            "tipo": "mensal",
            "periodo_apuracao": "202610",
        },
        headers=_cab(sem_credencial, **{"Idempotency-Key": "p-2"}),
    )
    assert resposta.status_code == 403
    assert resposta.json()["codigo"] == "INTEGRA_CONTADOR_TRANSMISSAO_DESLIGADA"


async def test_emissao_em_producao_com_a_chave_segue_para_credencial(cliente, configuracao) -> None:
    configuracao["transmissao"] = True
    sem_credencial = await _tenant(cliente)
    resposta = await cliente.post(
        "/v1/integra-contador/emissoes",
        json={
            "ambiente": "producao",
            "contribuinte": CONTRIBUINTE,
            "pedido": {"servico": "GERARDASPDF21", "periodoApuracao": "202610"},
        },
        headers=_cab(sem_credencial, **{"Idempotency-Key": "p-3"}),
    )
    assert resposta.json()["codigo"] != "INTEGRA_CONTADOR_TRANSMISSAO_DESLIGADA"


async def test_calculo_sem_transmissao_com_rede_caida_e_inacessivel_e_nao_indeterminado(
    cliente, configuracao
) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    for _ in range(3):
        simulador.falhar("TRANSDECLARACAO11", None)
    resposta = await cliente.post(
        "/v1/integra-contador/pgdasd/declaracoes/calculo",
        json=_declaracao(confirmar=False),
        headers=_cab(tenant),
    )
    assert resposta.status_code == 503
    assert resposta.json()["codigo"] == CodigoErro.INTEGRA_CONTADOR_INACESSIVEL.value


# -- Erro* com 200 -----------------------------------------------------------------------------------------------


def _cliente_que_responde(corpo: dict[str, Any]) -> ClienteIntegraContador:
    simulador = SimuladorIntegraContador(
        consumer_key=CHAVE, consumer_secret=SEGREDO, contratante=CONTRATANTE
    )
    interno = simulador.transporte()

    async def responder(pedido: httpx.Request) -> httpx.Response:
        if str(pedido.url) == catalogo.URL_AUTENTICACAO:
            return await interno.handle_async_request(pedido)
        return httpx.Response(200, json=corpo)

    return ClienteIntegraContador(
        Credencial(CONTRATANTE, CHAVE, SEGREDO),
        transporte=httpx.MockTransport(responder),
        cache=CacheDeTokens(),
        tentativas_leitura=1,
    )


@pytest.mark.parametrize(
    "servico",
    [catalogo.TRANSMITIR_DASNSIMEI, catalogo.GERAR_DAS_MEI, catalogo.EFETUAR_OPCAO_REGIME],
)
async def test_erro_com_http_200_em_declarar_e_emitir_e_indeterminado(servico) -> None:
    """A página do DASN-SIMEI traz `Erro-DASNSIMEI-23007` e o motor não tem como saber se algo foi gravado: consultar."""
    cliente_ic = _cliente_que_responde(
        {
            "status": 200,
            "mensagens": [{"codigo": "Erro-X-1", "texto": "falha interna"}],
            "dados": None,
        }
    )
    with pytest.raises(ResultadoIndeterminado):
        await cliente_ic.chamar(servico, contribuinte=Identificacao(CONTRIBUINTE), dados={"a": 1})


async def test_erro_com_http_200_em_consulta_e_so_inacessivel() -> None:
    from app.integra_contador.cliente import Inacessivel

    cliente_ic = _cliente_que_responde(
        {
            "status": 200,
            "mensagens": [{"codigo": "Erro-X-1", "texto": "falha interna"}],
            "dados": None,
        }
    )
    with pytest.raises(Inacessivel):
        await cliente_ic.chamar(
            catalogo.CONSULTAR_OPCAO_REGIME,
            contribuinte=Identificacao(CONTRIBUINTE),
            dados={"anoCalendario": 2027},
        )
