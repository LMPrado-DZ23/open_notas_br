"""Simulador do Integra Contador: as regras do gerenciador e do PGDAS-D que ele reproduz das páginas oficiais.

Cada recusa leva o código da página de mensagens (`MSG_ISN_*` do PGDAS-D, `ICGERENCIADOR-*` do gerenciador), e o
estado (declarações e DAS) só muda quando o serviço aceita.
"""

from __future__ import annotations

import base64
import json
from decimal import Decimal
from typing import Any

import httpx
import pytest
from app.integra_contador import catalogo
from app.integra_contador.cliente import (
    CacheDeTokens,
    ClienteIntegraContador,
    Credencial,
    Identificacao,
    RecusaDefinitiva,
)
from app.integra_contador.simulador import PDF_SIMULADO, SimuladorIntegraContador

from tests.test_integra_contador_cliente import (
    CHAVE,
    CONTRATANTE,
    CONTRIBUINTE,
    SEGREDO,
    _declaracao,
    _simulador,
)

CONTRIB = Identificacao(CONTRIBUINTE)


def _cliente(simulador: SimuladorIntegraContador) -> ClienteIntegraContador:
    return ClienteIntegraContador(
        Credencial(CONTRATANTE, CHAVE, SEGREDO),
        transporte=simulador.transporte(),
        cache=CacheDeTokens(),
    )


async def _recusa(
    simulador: SimuladorIntegraContador, servico: catalogo.Servico, dados: Any
) -> str:
    with pytest.raises(RecusaDefinitiva) as erro:
        await _cliente(simulador).chamar(servico, contribuinte=CONTRIB, dados=dados)
    return erro.value.mensagens[0].codigo.rsplit("-", 1)[-1]


async def _bruto(
    simulador: SimuladorIntegraContador,
    caminho: str,
    corpo: dict[str, Any],
    *,
    jwt: str | None = None,
) -> httpx.Response:
    """Pedido montado à mão (envelope fora do que o cliente gera), já autenticado."""
    async with httpx.AsyncClient(transport=simulador.transporte()) as http:
        par = base64.b64encode(f"{CHAVE}:{SEGREDO}".encode()).decode()
        token = (
            await http.post(
                catalogo.URL_AUTENTICACAO,
                headers={"Authorization": f"Basic {par}", "Role-Type": "TERCEIROS"},
                content=b"grant_type=client_credentials",
            )
        ).json()
        return await http.post(
            f"{catalogo.URL_GATEWAY}/{caminho}",
            json=corpo,
            headers={
                "Authorization": f"Bearer {token['access_token']}",
                "jwt_token": jwt or token["jwt_token"],
            },
        )


def _envelope(
    id_servico: str = "CONSDECLARACAO13", *, tipo: int = 2, dados: str = "{}"
) -> dict[str, Any]:
    ni = {"numero": CONTRATANTE, "tipo": 2}
    return {
        "contratante": ni,
        "autorPedidoDados": ni,
        "contribuinte": {"numero": CONTRATANTE, "tipo": tipo},
        "pedidoDados": {
            "idSistema": "PGDASD",
            "idServico": id_servico,
            "versaoSistema": "1.0",
            "dados": dados,
        },
    }


def _codigo(resposta: httpx.Response) -> str:
    return str(resposta.json()["mensagens"][0]["codigo"])


@pytest.mark.parametrize(
    ("caminho", "envelope", "jwt", "status", "codigo"),
    [
        ("Consultar", _envelope(), "jwt-errado", 403, "AcessoNegado-ICGERENCIADOR-041"),
        ("Consultar", _envelope("INVENTADO99"), None, 400, "EntradaIncorreta-ICGERENCIADOR-052"),
        ("Declarar", _envelope(), None, 400, "EntradaIncorreta-ICGERENCIADOR-017"),
        ("Consultar", _envelope(tipo=1), None, 400, "EntradaIncorreta-ICGERENCIADOR-043"),
        (
            "Consultar",
            _envelope(dados="{não é json"),
            None,
            400,
            "EntradaIncorreta-PGDASD-MSG_ISN_046",
        ),
    ],
)
async def test_gerenciador_recusa_envelope_fora_do_contrato(
    caminho: str, envelope: dict[str, Any], jwt: str | None, status: int, codigo: str
) -> None:
    resposta = await _bruto(_simulador(), caminho, envelope, jwt=jwt)
    assert resposta.status_code == status
    assert _codigo(resposta) == codigo


async def test_sem_token_o_gateway_responde_401() -> None:
    async with httpx.AsyncClient(transport=_simulador().transporte()) as http:
        resposta = await http.post(f"{catalogo.URL_GATEWAY}/Consultar", json=_envelope())
    assert resposta.status_code == 401


@pytest.mark.parametrize(
    ("ajuste", "codigo"),
    [
        (lambda d: d.update(pa=None), "MSG_ISN_009"),
        (lambda d: d.update(cnpjCompleto="99888777000100"), "MSG_ISN_015"),
        (lambda d: d.update(pa=202611), "MSG_ISN_071"),
        (lambda d: d["declaracao"].update(tipoDeclaracao=2), "MSG_ISN_041"),
        (
            lambda d: d["declaracao"]["estabelecimentos"][0]["atividades"][0].update(
                idAtividade=44
            ),
            "MSG_ISN_020",
        ),
        (
            lambda d: d["declaracao"]["estabelecimentos"][0]["atividades"][0].update(
                valorAtividade=0
            ),
            "MSG_ISN_023",
        ),
        (lambda d: d["declaracao"].update(receitaPaCompetenciaExterno="1"), "MSG_ISN_021"),
    ],
)
async def test_entrega_recusa_com_a_mensagem_oficial_e_nao_grava(ajuste: Any, codigo: str) -> None:
    simulador = _simulador()
    dados = json.loads(json.dumps(_declaracao(), default=str))
    ajuste(dados)
    assert await _recusa(simulador, catalogo.TRANSMITIR_DECLARACAO, dados) == codigo
    assert not simulador.declaracoes


async def test_folha_de_salarios_a_partir_de_11_2026_e_sem_comparacao() -> None:
    simulador = _simulador(calcular=lambda _: [{"codigoTributo": 1006, "valor": Decimal("50.00")}])
    dados = json.loads(json.dumps(_declaracao(), default=str))
    dados.update(pa=202611, indicadorComparacao=False, valoresParaComparacao=None)
    dados["declaracao"]["folhasSalario"] = [{"pa": 202610, "valor": 100}]
    resposta = await _cliente(simulador).chamar(
        catalogo.TRANSMITIR_DECLARACAO, contribuinte=CONTRIB, dados=dados
    )
    assert resposta.dados["idDeclaracao"] == f"{CONTRIBUINTE[:8]}202611001"
    assert resposta.dados["valoresDevidos"] == [{"codigoTributo": 1006, "valor": Decimal("50.00")}]
    assert resposta.dados["recibo"] == PDF_SIMULADO


async def test_calculo_sem_transmissao_nao_grava_e_estabelecimento_sem_atividade() -> None:
    simulador = _simulador()
    dados = json.loads(json.dumps(_declaracao(valores=[]), default=str))
    dados["indicadorTransmissao"] = False
    dados["declaracao"].update(
        receitaPaCompetenciaInterno=0, estabelecimentos=[{"cnpjCompleto": CONTRIBUINTE}]
    )
    resposta = await _cliente(simulador).chamar(
        catalogo.TRANSMITIR_DECLARACAO, contribuinte=CONTRIB, dados=dados
    )
    assert resposta.dados["idDeclaracao"] is None
    assert resposta.dados["valoresDevidos"] == []
    assert not simulador.declaracoes


async def test_ciclo_do_pgdasd_no_simulador() -> None:
    simulador = _simulador(processos={12345678901234567: Decimal("80.00")})
    cliente = _cliente(simulador)
    chamar = cliente.chamar

    async def consultar(servico: catalogo.Servico, dados: dict[str, Any]) -> Any:
        return (await chamar(servico, contribuinte=CONTRIB, dados=dados)).dados

    # Sem declaração: cada serviço recusa com a sua mensagem.
    assert (
        await _recusa(simulador, catalogo.CONSULTAR_DECLARACOES, {"anoCalendario": "2026"})
        == "MSG_ISN_027"
    )
    assert (
        await _recusa(
            simulador, catalogo.CONSULTAR_ULTIMA_DECLARACAO, {"periodoApuracao": "202610"}
        )
        == "MSG_ISN_005"
    )
    assert (
        await _recusa(simulador, catalogo.GERAR_DAS, {"periodoApuracao": "202610"}) == "MSG_ISN_005"
    )
    assert (
        await _recusa(simulador, catalogo.GERAR_DAS_COBRANCA, {"periodoApuracao": 202610})
        == "MSG_ISN_070"
    )
    assert (
        await _recusa(simulador, catalogo.GERAR_DAS_AVULSO, {"periodoApuracao": "202610"})
        == "MSG_ISN_069"
    )
    assert (
        await _recusa(simulador, catalogo.GERAR_DAS_PROCESSO, {"numeroProcesso": 1})
        == "MSG_ISN_067"
    )
    assert await _recusa(simulador, catalogo.CONSULTAR_DECLARACOES, {}) == "MSG_ISN_007"
    assert (
        await _recusa(
            simulador,
            catalogo.CONSULTAR_DECLARACOES,
            {"anoCalendario": "2026", "periodoApuracao": "202610"},
        )
        == "MSG_ISN_006"
    )

    await chamar(catalogo.TRANSMITIR_DECLARACAO, contribuinte=CONTRIB, dados=_declaracao())
    await chamar(catalogo.TRANSMITIR_DECLARACAO, contribuinte=CONTRIB, dados=_declaracao(tipo=2))
    # Débito abaixo de R$ 10,00 não gera DAS (MSG_ISN_066).
    pequeno = [{"codigoTributo": 1001, "valor": Decimal("5.00")}]
    assert (
        await _recusa(
            simulador,
            catalogo.GERAR_DAS_AVULSO,
            {"periodoApuracao": "202610", "listaTributos": pequeno},
        )
        == "MSG_ISN_066"
    )

    das = await consultar(catalogo.GERAR_DAS, {"periodoApuracao": "202610"})
    numero_das = das[0]["detalhamento"]["numeroDocumento"]
    assert len(numero_das) == 17 and das[0]["detalhamento"]["valores"]["total"] == Decimal("12.5")
    await consultar(catalogo.GERAR_DAS_COBRANCA, {"periodoApuracao": 202610})
    lista = [{"codigo": 1001, "valor": Decimal("15.00")}]
    await consultar(
        catalogo.GERAR_DAS_AVULSO, {"periodoApuracao": "202610", "listaTributos": lista}
    )
    processo = await consultar(catalogo.GERAR_DAS_PROCESSO, {"numeroProcesso": 12345678901234567})
    assert processo[0]["detalhamento"]["periodoApuracao"] == "Diversos"

    indice = await consultar(catalogo.CONSULTAR_DECLARACOES, {"anoCalendario": "2026"})
    operacoes = indice["periodos"][0]["operacoes"]
    assert [o["tipoOperacao"] for o in operacoes] == [
        "Original",
        "Retificadora",
        "Geração de DAS",
        "DAS Cobrança",
        "DAS Avulso",
    ]
    ultima = await consultar(catalogo.CONSULTAR_ULTIMA_DECLARACAO, {"periodoApuracao": "202610"})
    assert ultima["numeroDeclaracao"].endswith("002")
    primeira = operacoes[0]["indiceDeclaracao"]["numeroDeclaracao"]
    recibo = await consultar(catalogo.CONSULTAR_DECLARACAO, {"numeroDeclaracao": primeira})
    assert recibo["recibo"]["nomeArquivo"] == f"PGDASD-RECIBO-{primeira}.pdf"
    assert (
        await _recusa(simulador, catalogo.CONSULTAR_DECLARACAO, {"numeroDeclaracao": "0"})
        == "MSG_ISN_003"
    )
    extrato = await consultar(catalogo.CONSULTAR_EXTRATO_DAS, {"numeroDas": numero_das})
    assert extrato["extrato"]["pdf"] == PDF_SIMULADO
    assert (
        await _recusa(simulador, catalogo.CONSULTAR_EXTRATO_DAS, {"numeroDas": "0"})
        == "MSG_ISN_028"
    )
