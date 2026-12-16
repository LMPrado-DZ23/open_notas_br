"""Conector comum do Integra Contador (ADR 0042) contra o simulador em processo e transportes falsos.

O que se prova, sem rede:

- os ids, tipos de caminho e endereços do conector são os do catálogo, do OpenAPI e das páginas baixadas;
- autenticação (`Basic`, `Role-Type`, `grant_type`), token em cache com folga, renovação única no 401;
- envelope com `dados` em string JSON, números do motor como número JSON;
- leitura repete 429/500/503/504 e queda com espera crescente e para; escrita nunca repete depois do envio
  (resultado indeterminado), e conexão que não abriu não enviou nada;
- 400/403/404 e `EntradaIncorreta-*` são recusa definitiva; 403 por procuração tem código próprio;
- nenhum segredo (consumer key/secret, tokens) aparece em `repr` ou em mensagem de erro.
"""

from __future__ import annotations

import base64
import json
import re
from decimal import Decimal
from typing import Any

import httpx
import pytest
import yaml
from app.core.catalogo_erros import CodigoErro
from app.integra_contador import catalogo
from app.integra_contador.catalogo import (
    CONSULTAR_DECLARACOES,
    GERAR_DAS,
    TRANSMITIR_DECLARACAO,
    TipoCaminho,
)
from app.integra_contador.cliente import (
    CacheDeTokens,
    ClienteIntegraContador,
    Credencial,
    ErroIntegra,
    Identificacao,
    Inacessivel,
    RecusaDefinitiva,
    ResultadoIndeterminado,
    _Token,
    serializar_dados,
)
from app.integra_contador.simulador import SimuladorIntegraContador

from tests.test_matriz_integra_contador import DIR, _estrutura, _linhas_do_catalogo, _paginas

CONTRATANTE = "11222333000181"
CONTRIBUINTE = "11444777000161"
CHAVE = "chave-de-teste-nao-secreta"
SEGREDO = "segredo-de-teste-nao-secreto"


class Relogio:
    def __init__(self) -> None:
        self.agora = 1000.0

    def __call__(self) -> float:
        return self.agora


class Esperas:
    def __init__(self) -> None:
        self.feitas: list[float] = []

    async def __call__(self, segundos: float) -> None:
        self.feitas.append(segundos)


def _simulador(**extra: Any) -> SimuladorIntegraContador:
    return SimuladorIntegraContador(
        consumer_key=CHAVE,
        consumer_secret=SEGREDO,
        contratante=CONTRATANTE,
        procuracoes={(CONTRATANTE, CONTRIBUINTE)},
        **extra,
    )


def _cliente(
    transporte: httpx.AsyncBaseTransport,
    *,
    relogio: Relogio | None = None,
    esperas: Esperas | None = None,
    contratante: str = CONTRATANTE,
    chave: str = CHAVE,
) -> ClienteIntegraContador:
    return ClienteIntegraContador(
        Credencial(contratante, chave, SEGREDO),
        transporte=transporte,
        cache=CacheDeTokens(),
        relogio=relogio or Relogio(),
        esperar=esperas or Esperas(),
    )


def _declaracao(
    tipo: int = 1, *, valores: list[dict[str, object]] | None = None
) -> dict[str, object]:
    valores = [{"codigoTributo": 1001, "valor": Decimal("12.50")}] if valores is None else valores
    return {
        "cnpjCompleto": CONTRIBUINTE,
        "pa": 202610,
        "indicadorTransmissao": True,
        "indicadorComparacao": True,
        "declaracao": {
            "tipoDeclaracao": tipo,
            "receitaPaCompetenciaInterno": Decimal("1000.00"),
            "receitaPaCompetenciaExterno": Decimal("0.00"),
            "estabelecimentos": [
                {
                    "cnpjCompleto": CONTRIBUINTE,
                    "atividades": [
                        {
                            "idAtividade": 1,
                            "valorAtividade": Decimal("1000.00"),
                            "receitasAtividade": [{"valor": Decimal("1000.00")}],
                        }
                    ],
                }
            ],
        },
        "valoresParaComparacao": valores,
    }


CONTRIB = Identificacao(CONTRIBUINTE)


# -- contrato do conector contra as fontes baixadas -------------------------------------------------------------


def test_servicos_do_conector_estao_no_catalogo_oficial_com_o_mesmo_tipo() -> None:
    linhas = {(linha[2], linha[3]): linha[5] for linha in _linhas_do_catalogo()}
    sequenciais = {(linha[2], linha[3]): int(linha[0]) for linha in _linhas_do_catalogo()}
    for servico in catalogo.SERVICOS:
        if servico.id_servico in catalogo.FORA_DO_CATALOGO:
            # Página de especificação sem linha no catálogo baixado: tipo inferido dos serviços irmãos.
            assert (servico.id_sistema, servico.id_servico) not in linhas, servico
            continue
        assert linhas[(servico.id_sistema, servico.id_servico)] == servico.tipo.value, servico
        # O `sequencial` vai no `X-Request-Tag`: tem de ser o da coluna "Sequencial" do catálogo.
        assert sequenciais[(servico.id_sistema, servico.id_servico)] == servico.sequencial, servico


def test_cada_servico_aponta_a_pagina_oficial_com_id_e_versao() -> None:
    paginas = _paginas()
    for servico in catalogo.SERVICOS:
        texto = paginas[servico.pagina].decode("utf-8")
        assert servico.id_servico in texto, servico
        # Nós de texto colados e sem espaço: o exemplo em bloco de código vem partido em `<span>`.
        corrido = "".join(_estrutura(texto).textos).replace(" ", "")
        if servico.id_servico in catalogo.SEM_VERSAO_NA_PAGINA:
            # Página sem `versaoSistema` (nem no exemplo): vale o "1.0" dos outros serviços do sistema.
            assert "versaoSistema" not in corrido, servico
            assert servico.versao == "1.0"
        else:
            assert (
                f'versaoSistema:"{servico.versao}"' in corrido
                or f'"versaoSistema":"{servico.versao}"' in corrido
            ), servico


def test_enderecos_e_caminhos_sao_os_do_openapi_e_do_guia_rapido() -> None:
    especificacao = yaml.safe_load(
        (DIR / "api-integra-contador-sp.yaml").read_text(encoding="utf-8")
    )
    assert especificacao["servers"][0]["url"] == catalogo.URL_GATEWAY
    assert {caminho.lstrip("/") for caminho in especificacao["paths"]} == {
        t.value for t in TipoCaminho
    }
    assert catalogo.URL_AUTENTICACAO in _paginas()["pt__quick_start.html"].decode("utf-8")
    assert "30 segundos" in (DIR / "doc-timeout.html").read_text(encoding="utf-8")
    assert catalogo.TIMEOUT_S == 30.0


def test_so_declarar_e_emitir_mudam_estado() -> None:
    assert {t for t in TipoCaminho if t.muda_estado} == {TipoCaminho.DECLARAR, TipoCaminho.EMITIR}


# -- autenticação e envelope -------------------------------------------------------------------------------------


async def test_autentica_envia_envelope_com_dados_em_string_e_reusa_o_token() -> None:
    simulador = _simulador()
    vistos: list[httpx.Request] = []
    interno = simulador.transporte()

    async def espiar(pedido: httpx.Request) -> httpx.Response:
        vistos.append(pedido)
        return await interno.handle_async_request(pedido)

    cliente = _cliente(httpx.MockTransport(espiar))
    entregue = await cliente.chamar(
        TRANSMITIR_DECLARACAO, contribuinte=CONTRIB, dados=_declaracao()
    )
    indice = await cliente.chamar(
        CONSULTAR_DECLARACOES, contribuinte=CONTRIB, dados={"periodoApuracao": "202610"}
    )

    assert simulador.autenticacoes == 1  # o segundo pedido usou o token em cache
    autenticacao, envio = vistos[0], vistos[1]
    assert autenticacao.url == catalogo.URL_AUTENTICACAO
    assert autenticacao.headers["role-type"] == "TERCEIROS"
    assert autenticacao.content == b"grant_type=client_credentials"
    assert str(envio.url) == f"{catalogo.URL_GATEWAY}/Declarar"
    assert envio.headers["authorization"].startswith("Bearer ")
    assert envio.headers["jwt_token"]
    corpo = json.loads(envio.content)
    assert corpo["contratante"] == {"numero": CONTRATANTE, "tipo": 2}
    assert corpo["autorPedidoDados"] == {"numero": CONTRATANTE, "tipo": 2}
    assert corpo["pedidoDados"]["idServico"] == "TRANSDECLARACAO11"
    assert isinstance(corpo["pedidoDados"]["dados"], str)
    assert json.loads(corpo["pedidoDados"]["dados"])["valoresParaComparacao"] == [
        {"codigoTributo": 1001, "valor": 12.5}
    ]
    assert entregue.dados["idDeclaracao"] == f"{CONTRIBUINTE[:8]}202610001"
    assert entregue.dados["valoresDevidos"] == [{"codigoTributo": 1001, "valor": Decimal("12.5")}]
    assert [m.codigo for m in entregue.mensagens] == ["Sucesso-PGDASD", "Aviso-PGDASD-MSG_ISN_033"]
    assert len(entregue.corpo_sha256) == 64 and entregue.corpo
    assert indice.dados["periodo"]["operacoes"][0]["tipoOperacao"] == "Original"


async def test_token_vencido_pelo_relogio_renova_antes_de_chamar() -> None:
    simulador = _simulador()
    relogio = Relogio()
    cliente = _cliente(simulador.transporte(), relogio=relogio)
    await cliente.chamar(TRANSMITIR_DECLARACAO, contribuinte=CONTRIB, dados=_declaracao())
    relogio.agora += 2008 - 60 - 1  # ainda dentro da validade menos a folga
    await cliente.chamar(
        CONSULTAR_DECLARACOES, contribuinte=CONTRIB, dados={"anoCalendario": "2026"}
    )
    assert simulador.autenticacoes == 1
    relogio.agora += 2  # passou da folga
    await cliente.chamar(
        CONSULTAR_DECLARACOES, contribuinte=CONTRIB, dados={"anoCalendario": "2026"}
    )
    assert simulador.autenticacoes == 2


async def test_401_renova_uma_vez_e_repete_ate_declaracao() -> None:
    simulador = _simulador()
    cliente = _cliente(simulador.transporte())
    await cliente.chamar(TRANSMITIR_DECLARACAO, contribuinte=CONTRIB, dados=_declaracao())
    simulador.expirar_tokens()  # o gateway passa a recusar o token em cache com 401
    resposta = await cliente.chamar(
        TRANSMITIR_DECLARACAO, contribuinte=CONTRIB, dados=_declaracao(tipo=2)
    )
    assert simulador.autenticacoes == 2
    assert resposta.dados["idDeclaracao"].endswith("002")
    assert [c for c in simulador.chamadas if c[1] == "TRANSDECLARACAO11"] == [
        ("Declarar", "TRANSDECLARACAO11")
    ] * 2  # o 401 é recusa na entrada: não conta como envio ao serviço


async def test_segundo_401_e_credencial_invalida_sem_vazar_token() -> None:
    autenticacoes = 0

    async def sempre_401(pedido: httpx.Request) -> httpx.Response:
        nonlocal autenticacoes
        if pedido.url == catalogo.URL_AUTENTICACAO:
            autenticacoes += 1
            return httpx.Response(
                200,
                json={
                    "access_token": "token-a-vazar",
                    "jwt_token": "jwt-a-vazar",
                    "expires_in": 100,
                },
            )
        return httpx.Response(401, json={"status": 401})

    cliente = _cliente(httpx.MockTransport(sempre_401))
    with pytest.raises(RecusaDefinitiva) as erro:
        await cliente.chamar(CONSULTAR_DECLARACOES, contribuinte=CONTRIB, dados={})
    assert erro.value.codigo is CodigoErro.INTEGRA_CONTADOR_CREDENCIAL_INVALIDA
    assert autenticacoes == 2
    assert "vazar" not in str(erro.value)


@pytest.mark.parametrize(
    ("status", "corpo", "classe", "codigo"),
    [
        (401, {}, RecusaDefinitiva, CodigoErro.INTEGRA_CONTADOR_CREDENCIAL_INVALIDA),
        (400, {}, RecusaDefinitiva, CodigoErro.INTEGRA_CONTADOR_CREDENCIAL_INVALIDA),
        (500, {}, Inacessivel, CodigoErro.INTEGRA_CONTADOR_INACESSIVEL),
        (
            200,
            {"access_token": "token-a-vazar"},
            Inacessivel,
            CodigoErro.INTEGRA_CONTADOR_INACESSIVEL,
        ),
        (200, ["fora", "do", "contrato"], Inacessivel, CodigoErro.INTEGRA_CONTADOR_INACESSIVEL),
    ],
)
async def test_autenticacao_recusada_ou_fora_do_contrato(
    status: int, corpo: object, classe: type[Exception], codigo: CodigoErro
) -> None:
    async def autenticacao(_: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=corpo)

    with pytest.raises(classe) as erro:
        await _cliente(httpx.MockTransport(autenticacao)).chamar(
            CONSULTAR_DECLARACOES, contribuinte=CONTRIB, dados={}
        )
    assert isinstance(erro.value, ErroIntegra)
    assert erro.value.codigo is codigo
    assert "vazar" not in str(erro.value)


async def test_chave_errada_e_recusada_pelo_simulador() -> None:
    with pytest.raises(RecusaDefinitiva) as erro:
        await _cliente(_simulador().transporte(), chave="outra").chamar(
            CONSULTAR_DECLARACOES, contribuinte=CONTRIB, dados={}
        )
    assert erro.value.codigo is CodigoErro.INTEGRA_CONTADOR_CREDENCIAL_INVALIDA


async def test_grant_type_errado_e_recusado_pelo_simulador() -> None:
    transporte = _simulador().transporte()
    pedido = httpx.Request(
        "POST",
        catalogo.URL_AUTENTICACAO,
        headers={
            "Authorization": "Basic " + base64.b64encode(f"{CHAVE}:{SEGREDO}".encode()).decode(),
            "Role-Type": "TERCEIROS",
        },
        content=b"grant_type=password",
    )
    resposta = await transporte.handle_async_request(pedido)
    assert resposta.status_code == 400


async def test_autenticacao_sem_rede_e_inacessivel() -> None:
    async def caiu(pedido: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("sem rota", request=pedido)

    with pytest.raises(Inacessivel) as erro:
        await _cliente(httpx.MockTransport(caiu)).chamar(
            CONSULTAR_DECLARACOES, contribuinte=CONTRIB, dados={}
        )
    assert "ConnectError" in str(erro.value)


def test_segredos_fora_do_repr() -> None:
    credencial = Credencial(CONTRATANTE, CHAVE, SEGREDO)
    token = _Token("token-secreto", "jwt-secreto", 1.0)
    assert CHAVE not in repr(credencial) and SEGREDO not in repr(credencial)
    assert CHAVE not in credencial.chave_do_cache()
    assert "secreto" not in repr(token)


def test_cache_so_descarta_o_token_que_ainda_e_o_mesmo() -> None:
    cache = CacheDeTokens()
    antigo, novo = _Token("a", "a", 10.0), _Token("b", "b", 10.0)
    cache.guardar("k", novo)
    cache.descartar("k", antigo)  # outra corrotina já renovou: o novo fica
    assert cache.valido("k", 0.0) is novo
    cache.descartar("k", novo)
    assert cache.valido("k", 0.0) is None
    cache.guardar("k", novo)
    cache.limpar()
    assert cache.valido("k", 0.0) is None


def test_serializar_dados_usa_numero_json_e_recusa_tipo_desconhecido() -> None:
    assert (
        serializar_dados({"valor": Decimal("10.50"), "texto": "ç"}) == '{"valor":10.5,"texto":"ç"}'
    )
    with pytest.raises(TypeError, match="object"):
        serializar_dados({"x": object()})


# -- repetição: leitura sim, escrita nunca depois do envio --------------------------------------------------------


async def test_leitura_repete_transitorio_com_espera_crescente_e_conclui() -> None:
    simulador = _simulador()
    esperas = Esperas()
    cliente = _cliente(simulador.transporte(), esperas=esperas)
    await cliente.chamar(TRANSMITIR_DECLARACAO, contribuinte=CONTRIB, dados=_declaracao())
    simulador.falhar("CONSDECLARACAO13", 503)
    simulador.falhar("CONSDECLARACAO13", None)  # queda de rede
    resposta = await cliente.chamar(
        CONSULTAR_DECLARACOES, contribuinte=CONTRIB, dados={"periodoApuracao": "202610"}
    )
    assert resposta.http_status == 200
    assert esperas.feitas == [0.5, 1.0]


@pytest.mark.parametrize("status", [429, 500, 503, 504, None])
async def test_leitura_esgota_tentativas_e_fica_inacessivel(status: int | None) -> None:
    simulador = _simulador()
    esperas = Esperas()
    for _ in range(3):
        simulador.falhar("CONSDECLARACAO13", status)
    with pytest.raises(Inacessivel) as erro:
        await _cliente(simulador.transporte(), esperas=esperas).chamar(
            CONSULTAR_DECLARACOES, contribuinte=CONTRIB, dados={"anoCalendario": "2026"}
        )
    assert erro.value.codigo is CodigoErro.INTEGRA_CONTADOR_INACESSIVEL
    assert esperas.feitas == [0.5, 1.0]
    assert len(simulador.chamadas) == 3


async def test_leitura_sem_conexao_repete_e_desiste() -> None:
    simulador = _simulador()
    interno = simulador.transporte()

    async def gateway_fora(pedido: httpx.Request) -> httpx.Response:
        if pedido.url == catalogo.URL_AUTENTICACAO:
            return await interno.handle_async_request(pedido)
        raise httpx.ConnectTimeout("sem resposta", request=pedido)

    esperas = Esperas()
    with pytest.raises(Inacessivel):
        await _cliente(httpx.MockTransport(gateway_fora), esperas=esperas).chamar(
            CONSULTAR_DECLARACOES, contribuinte=CONTRIB, dados={}
        )
    assert esperas.feitas == [0.5, 1.0]


@pytest.mark.parametrize("status", [429, 500, 503, 504, None])
@pytest.mark.parametrize("depois", [False, True])
async def test_declarar_com_falha_depois_do_envio_e_indeterminado_e_nao_repete(
    status: int | None, depois: bool
) -> None:
    simulador = _simulador()
    esperas = Esperas()
    simulador.falhar("TRANSDECLARACAO11", status, depois=depois)
    with pytest.raises(ResultadoIndeterminado) as erro:
        await _cliente(simulador.transporte(), esperas=esperas).chamar(
            TRANSMITIR_DECLARACAO, contribuinte=CONTRIB, dados=_declaracao()
        )
    assert erro.value.codigo is CodigoErro.INTEGRA_CONTADOR_RESULTADO_INDETERMINADO
    assert esperas.feitas == []
    assert len(simulador.chamadas) == 1
    # "depois" = a Receita gravou e a resposta se perdeu; "antes" = nada gravado. O cliente não sabe qual.
    assert bool(simulador.declaracoes) is depois


async def test_emitir_com_504_tambem_e_indeterminado() -> None:
    simulador = _simulador()
    cliente = _cliente(simulador.transporte())
    await cliente.chamar(TRANSMITIR_DECLARACAO, contribuinte=CONTRIB, dados=_declaracao())
    simulador.falhar("GERARDAS12", 504, depois=True)
    with pytest.raises(ResultadoIndeterminado):
        await cliente.chamar(GERAR_DAS, contribuinte=CONTRIB, dados={"periodoApuracao": "202610"})
    assert len(simulador.das) == 1


async def test_declarar_sem_conexao_nao_enviou_nada() -> None:
    simulador = _simulador()
    interno = simulador.transporte()

    async def gateway_fora(pedido: httpx.Request) -> httpx.Response:
        if pedido.url == catalogo.URL_AUTENTICACAO:
            return await interno.handle_async_request(pedido)
        raise httpx.ConnectError("recusada", request=pedido)

    with pytest.raises(Inacessivel) as erro:
        await _cliente(httpx.MockTransport(gateway_fora)).chamar(
            TRANSMITIR_DECLARACAO, contribuinte=CONTRIB, dados=_declaracao()
        )
    assert "nada foi enviado" in str(erro.value)
    assert not simulador.declaracoes


# -- recusas -------------------------------------------------------------------------------------------------


async def test_recusa_de_negocio_preserva_codigo_e_texto_oficiais() -> None:
    simulador = _simulador(calcular=lambda _: [{"codigoTributo": 1001, "valor": Decimal("99.00")}])
    with pytest.raises(RecusaDefinitiva) as erro:
        await _cliente(simulador.transporte()).chamar(
            TRANSMITIR_DECLARACAO, contribuinte=CONTRIB, dados=_declaracao()
        )
    assert erro.value.codigo is CodigoErro.INTEGRA_CONTADOR_ENTRADA_INVALIDA
    assert erro.value.http_status == 400
    assert erro.value.mensagens[0].codigo == "EntradaIncorreta-PGDASD-MSG_ISN_035"
    assert "1001:99.00" in erro.value.mensagens[0].texto
    assert not simulador.declaracoes


async def test_sem_procuracao_no_ecac_e_procuracao_ausente() -> None:
    simulador = SimuladorIntegraContador(
        consumer_key=CHAVE, consumer_secret=SEGREDO, contratante=CONTRATANTE
    )
    with pytest.raises(RecusaDefinitiva) as erro:
        await _cliente(simulador.transporte()).chamar(
            CONSULTAR_DECLARACOES, contribuinte=CONTRIB, dados={"anoCalendario": "2026"}
        )
    assert erro.value.codigo is CodigoErro.INTEGRA_CONTADOR_PROCURACAO_AUSENTE
    assert erro.value.mensagens[0].codigo == "AcessoNegado-ICGERENCIADOR-022"


async def test_autor_diferente_do_contratante_exige_token_do_procurador() -> None:
    simulador = _simulador(procuracao_universal=True)
    cliente = _cliente(simulador.transporte())
    autor = Identificacao("99888777000100")
    for token, esperado in ((None, "019"), ("token-desconhecido", "020")):
        with pytest.raises(RecusaDefinitiva) as erro:
            await cliente.chamar(
                CONSULTAR_DECLARACOES,
                contribuinte=CONTRIB,
                dados={"anoCalendario": "2026"},
                autor=autor,
                token_procurador=token,
            )
        assert erro.value.codigo is CodigoErro.INTEGRA_CONTADOR_PROCURACAO_AUSENTE
        assert erro.value.mensagens[0].codigo.endswith(esperado)
    simulador.tokens_procurador.add("token-do-procurador")
    await cliente.chamar(TRANSMITIR_DECLARACAO, contribuinte=CONTRIB, dados=_declaracao())
    resposta = await cliente.chamar(
        CONSULTAR_DECLARACOES,
        contribuinte=CONTRIB,
        dados={"anoCalendario": "2026"},
        autor=autor,
        token_procurador="token-do-procurador",
    )
    assert resposta.dados["anoCalendario"] == 2026


async def test_contratante_diferente_e_acesso_negado() -> None:
    with pytest.raises(RecusaDefinitiva) as erro:
        await _cliente(_simulador().transporte(), contratante="99888777000100").chamar(
            CONSULTAR_DECLARACOES, contribuinte=CONTRIB, dados={}
        )
    assert erro.value.codigo is CodigoErro.INTEGRA_CONTADOR_ACESSO_NEGADO
    assert erro.value.mensagens[0].codigo == "AcessoNegado-ICGERENCIADOR-018"


async def _gateway(status: int, corpo: object, servico: catalogo.Servico) -> Exception:
    simulador = _simulador()
    interno = simulador.transporte()

    async def responder(pedido: httpx.Request) -> httpx.Response:
        if pedido.url == catalogo.URL_AUTENTICACAO:
            return await interno.handle_async_request(pedido)
        if isinstance(corpo, str):
            return httpx.Response(status, text=corpo)
        return httpx.Response(status, json=corpo)

    with pytest.raises(Exception) as erro:
        await _cliente(httpx.MockTransport(responder)).chamar(
            servico, contribuinte=CONTRIB, dados={}
        )
    return erro.value


def _msg(codigo: str) -> dict[str, object]:
    return {"status": 200, "mensagens": [{"codigo": codigo, "texto": "t"}, "lixo"], "dados": None}


@pytest.mark.parametrize(
    ("status", "corpo", "servico", "classe", "codigo"),
    [
        (404, "não encontrado", CONSULTAR_DECLARACOES, RecusaDefinitiva, "ENTRADA_INVALIDA"),
        (
            403,
            {"mensagens": "não é lista"},
            CONSULTAR_DECLARACOES,
            RecusaDefinitiva,
            "ACESSO_NEGADO",
        ),
        (
            200,
            _msg("EntradaIncorreta-PGDASD-MSG_ISN_002"),
            GERAR_DAS,
            RecusaDefinitiva,
            "RECUSA_SERPRO",
        ),
        # Erro com 200 numa escrita: a fonte não garante ausência de efeito (MSG_ISN_031, "problema na
        # transmissão"), então é indeterminado; numa leitura, só falha transitória.
        (
            200,
            _msg("Erro-PGDASD-MSG_ISN_031"),
            TRANSMITIR_DECLARACAO,
            ResultadoIndeterminado,
            "RESULTADO_INDETERMINADO",
        ),
        (
            200,
            _msg("Erro-PGDASD-MSG_ISN_012"),
            GERAR_DAS,
            ResultadoIndeterminado,
            "RESULTADO_INDETERMINADO",
        ),
        (200, _msg("Erro-PGDASD-MSG_ISN_001"), CONSULTAR_DECLARACOES, Inacessivel, "INACESSIVEL"),
        (202, _msg("Sucesso-PGDASD"), CONSULTAR_DECLARACOES, Inacessivel, "INACESSIVEL"),
        (202, _msg("Sucesso-PGDASD"), GERAR_DAS, ResultadoIndeterminado, "RESULTADO_INDETERMINADO"),
        (200, "<html>", TRANSMITIR_DECLARACAO, ResultadoIndeterminado, "RESULTADO_INDETERMINADO"),
    ],
)
async def test_classificacao_das_respostas_fora_do_caminho_feliz(
    status: int, corpo: object, servico: catalogo.Servico, classe: type[Exception], codigo: str
) -> None:
    erro = await _gateway(status, corpo, servico)
    assert type(erro) is classe
    assert isinstance(erro, ErroIntegra)
    assert erro.codigo is CodigoErro(f"INTEGRA_CONTADOR_{codigo}")


async def test_dados_que_nao_sao_string_passam_como_vieram() -> None:
    simulador = _simulador()
    interno = simulador.transporte()

    async def responder(pedido: httpx.Request) -> httpx.Response:
        if pedido.url == catalogo.URL_AUTENTICACAO:
            return await interno.handle_async_request(pedido)
        return httpx.Response(200, json={"status": 200, "mensagens": [], "dados": {"ja": "objeto"}})

    resposta = await _cliente(httpx.MockTransport(responder)).chamar(
        CONSULTAR_DECLARACOES, contribuinte=CONTRIB, dados={}
    )
    assert resposta.dados == {"ja": "objeto"}
    assert resposta.mensagens == ()


def _nomes_da_procuracao(celula: str) -> list[str]:
    """Nomes de uma célula da tabela: "00076 - Nome A; 00188 - Nome B" vira `["Nome A", "Nome B"]`; sem código, a
    própria célula."""
    partes = re.split(r"\d{5}\s*-\s*", celula)
    return [p.strip(" ;\xa0\n") for p in partes if p.strip(" ;\xa0\n")]


def test_procuracao_de_cada_servico_esta_na_tabela_servicos_x_procuracao() -> None:
    """O nome conferido no `OBTERPROCURACAO41` é um dos nomes da tabela oficial para o serviço. Serviço sem linha
    própria na tabela (os DAS 17 a 19 do PGDAS-D, `FORA_DO_CATALOGO`) herda os nomes do sistema."""
    html = (DIR / "doc-servicos-x-procuracoes.html").read_text(encoding="utf-8")
    linhas = {
        (linha[2], linha[3]): linha
        for _, tabela in _estrutura(html).tabelas
        for linha in tabela
        if len(linha) >= 6
    }
    por_sistema: dict[str, list[str]] = {}
    for (sistema, _), linha in linhas.items():
        por_sistema.setdefault(sistema, []).extend(_nomes_da_procuracao(linha[-1]))
    for servico in catalogo.SERVICOS:
        chave = (servico.id_sistema, servico.id_servico)
        propria = linhas.get(chave)
        nomes = (
            _nomes_da_procuracao(propria[-1])
            if propria
            else por_sistema.get(servico.id_sistema, [])
        )
        for nome in servico.procuracao:
            assert nome in nomes, servico
        if propria is not None and not servico.procuracao:
            assert "n/a" in " ".join(propria), servico
