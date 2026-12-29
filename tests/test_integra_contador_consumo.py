"""Teto de requisições e orçamento por tenant (D37), `X-Request-Tag` e classificação das mensagens no conector.

Produção pela rota real com a fábrica de transporte trocada pelo simulador (nenhuma rede), PostgreSQL real para o
uso por janela. O que se prova:

- sem teto e orçamento do dono, produção não chama nada; com eles, cada pedido ao gateway conta **antes** de sair,
  o aviso aparece a partir do percentual e o pedido que não cabe é recusado sem sair;
- o orçamento usa o preço por tipo de caminho (Apoiar e Monitorar 0) e devolve o custo do pedido não bilhetado;
- duas reservas concorrentes não passam juntas do teto;
- o `X-Request-Tag` segue o formato da página (o exemplo oficial é reproduzido);
- o código entre colchetes, a grafia "EntrataIncorreta" e o 304 do termo são lidos como a página os descreve.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest
from app.api.v1 import integra_contador as rotas
from app.core.catalogo_erros import CodigoErro
from app.db.models.integra_contador import (
    LimiteIntegraContador,
    ProcuradorIntegraContador,
    UsoIntegraContador,
)
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.integra_contador import catalogo, consumo
from app.integra_contador.cliente import (
    CACHE,
    CacheDeTokens,
    ClienteIntegraContador,
    Credencial,
    Identificacao,
    LimiteExcedido,
    RecusaDefinitiva,
    etiqueta,
)
from app.integra_contador.simulador import SimuladorIntegraContador
from app.tenants.service import TrocaPeloDono, revogar_chaves, trocar_pelo_dono
from sqlalchemy import select

from tests.test_integra_contador_rotas import (
    CHAVE,
    CHAVE_ADMIN,
    CONTRATANTE,
    CONTRIBUINTE,
    SEGREDO,
    _cab,
    _configurar,
    _envios,
    _tenant,
    configuracao,
)

__all__ = ["configuracao"]

PEDIDO = {"servico": "CONSULTAROPCAOREGIME103", "anoCalendario": 2027}


async def _producao(cliente, app_teste) -> tuple[dict[str, str], SimuladorIntegraContador]:
    tenant = await _tenant(cliente, ["leitura", "emissao", "producao"])
    await _configurar(cliente, tenant)
    habilitado = await cliente.put(
        f"/v1/admin/tenants/{tenant['id']}/producao",
        json={"modelos": ["integra-contador"]},
        headers={"X-Admin-Key": CHAVE_ADMIN},
    )
    assert habilitado.status_code == 200, habilitado.text
    real = SimuladorIntegraContador(
        consumer_key=CHAVE,
        consumer_secret=SEGREDO,
        contratante=CONTRATANTE,
        procuracao_universal=True,
    )

    async def fabrica(_db, _tenant, _credencial, _settings) -> httpx.AsyncBaseTransport:
        return real.transporte()

    app_teste.dependency_overrides[rotas.obter_fabrica_transporte] = lambda: fabrica
    # Token de outro teste com a mesma credencial daria um 401 (que também conta como requisição).
    CACHE.limpar()
    return tenant, real


async def _consultar(cliente, tenant, pedido: dict[str, Any] = PEDIDO):
    return await cliente.post(
        "/v1/integra-contador/consultas",
        json={"ambiente": "producao", "contribuinte": CONTRIBUINTE, "pedido": pedido},
        headers=_cab(tenant),
    )


async def _limites(cliente, tenant, **campos: Any):
    return await cliente.put(
        "/v1/me/integra-contador/limites",
        json={"janela": "dia", "teto_requisicoes": 100, "orcamento_centavos": 10_000, **campos},
        headers=_cab(tenant),
    )


async def test_sem_limite_do_dono_producao_nao_chama_nada(cliente, configuracao, app_teste) -> None:
    tenant, real = await _producao(cliente, app_teste)
    assert (await cliente.get("/v1/me/integra-contador/limites", headers=_cab(tenant))).json()[
        "configurado"
    ] is False
    consumido = await cliente.get("/v1/integra-contador/consumo", headers=_cab(tenant))
    assert consumido.json()["configurado"] is False
    assert consumido.json()["preco_centavos"] == {
        "Consultar": 24,
        "Emitir": 32,
        "Declarar": 40,
        "Apoiar": 0,
        "Monitorar": 0,
    }
    recusa = await _consultar(cliente, tenant)
    assert recusa.status_code == 403
    assert recusa.json()["codigo"] == "INTEGRA_CONTADOR_LIMITE_NAO_CONFIGURADO"
    assert real.chamadas == []


async def test_teto_conta_antes_de_sair_avisa_e_bloqueia(cliente, configuracao, app_teste) -> None:
    tenant, real = await _producao(cliente, app_teste)
    gravado = await _limites(cliente, tenant, teto_requisicoes=3, aviso_percentual=50)
    assert gravado.json() == {
        "configurado": True,
        "janela": "dia",
        "teto_requisicoes": 3,
        "orcamento_centavos": 10_000,
        "aviso_percentual": 50,
    }
    primeira = await _consultar(cliente, tenant)
    assert primeira.status_code == 200, primeira.text
    # Preflight da procuração + a consulta: 2 pedidos de 24 centavos.
    assert primeira.headers["X-Integra-Contador-Consumo"].startswith(
        "requisicoes=2/3; custo_centavos=48/10000"
    )
    assert "2 de 3 requisições" in primeira.headers["X-Integra-Contador-Aviso"]
    segunda = await _consultar(cliente, tenant)  # procuração guardada: só a consulta
    assert segunda.status_code == 200
    bloqueada = await _consultar(cliente, tenant)
    assert bloqueada.status_code == 429
    assert bloqueada.json()["codigo"] == "INTEGRA_CONTADOR_LIMITE_EXCEDIDO"
    assert _envios(real, "CONSULTAROPCAOREGIME103") == 2
    atual = (await cliente.get("/v1/integra-contador/consumo", headers=_cab(tenant))).json()
    assert (atual["requisicoes"], atual["custo_centavos"], atual["teto_requisicoes"]) == (3, 72, 3)
    assert atual["aviso"]
    # Ampliar o teto libera na mesma janela; o uso contado continua.
    await _limites(cliente, tenant, teto_requisicoes=10, aviso_percentual=90)
    liberada = await _consultar(cliente, tenant)
    assert liberada.status_code == 200
    assert "X-Integra-Contador-Aviso" not in liberada.headers


async def test_orcamento_usa_o_preco_do_caminho_e_apoiar_nao_custa(
    cliente, configuracao, app_teste
) -> None:
    tenant, real = await _producao(cliente, app_teste)
    await _limites(cliente, tenant, orcamento_centavos=30)
    # O preflight (24) cabe; a consulta (mais 24) não.
    sem_orcamento = await _consultar(cliente, tenant)
    assert sem_orcamento.json()["codigo"] == "INTEGRA_CONTADOR_LIMITE_EXCEDIDO"
    assert _envios(real, "OBTERPROCURACAO41") == 1
    assert _envios(real, "CONSULTAROPCAOREGIME103") == 0
    # /Apoiar não é bilhetado: o termo do procurador passa com o orçamento esgotado.
    termo = await cliente.post(
        "/v1/integra-contador/procuradores/termo",
        json={
            "ambiente": "producao",
            "procurador": "52998224725",
            "contribuinte": CONTRIBUINTE,
            "xml_base64": "PHRlcm1vRGVBdXRvcml6YWNhbz48L3Rlcm1vRGVBdXRvcml6YWNhbz4=",
        },
        headers=_cab(tenant),
    )
    assert termo.status_code == 200, termo.text
    atual = (await cliente.get("/v1/integra-contador/consumo", headers=_cab(tenant))).json()
    assert (atual["requisicoes"], atual["custo_centavos"]) == (2, 24)


@pytest.mark.parametrize(
    ("o_que", "recusa"),
    [("corte", 401), ("troca", 403), ("producao", 403), ("desligada", 403), ("prazo", 401)],
)
async def test_termo_de_quem_perde_o_acesso_durante_a_rede_nao_e_guardado(
    cliente, configuracao, app_teste, sessao_db, monkeypatch, o_que, recusa
) -> None:
    """Acesso cortado, chave trocada com sobreposição, escopo `producao` retirado ou produção do modelo desligada, prazo no fim."""
    tenant, _ = await _producao(cliente, app_teste)
    await _limites(cliente, tenant)
    original = ClienteIntegraContador.chamar

    async def chamar_e_cortar(*args: Any, **nomeados: Any) -> Any:
        resposta = await original(*args, **nomeados)
        async with obter_sessionmaker()() as outra:
            tenant_id = uuid.UUID(tenant["id"])
            if o_que == "corte":
                await revogar_chaves(outra, tenant_id, ator="operador")
            elif o_que == "troca":
                await trocar_pelo_dono(
                    outra,
                    tenant_id,
                    TrocaPeloDono(None, None, herdar_prazo=True, sobreposicao_segundos=600),
                    ator="dono",
                    expira_da_credencial=None,
                )
            else:
                registro = await outra.get_one(Tenant, tenant_id)
                if o_que == "producao":
                    registro.api_key_escopos = ["leitura", "emissao"]
                elif o_que == "desligada":
                    registro.producao_modelos = []
                else:
                    registro.api_key_expira_em = datetime.now(UTC)
            await outra.commit()
        return resposta

    monkeypatch.setattr(ClienteIntegraContador, "chamar", chamar_e_cortar)
    pedido = {
        "ambiente": "producao",
        "procurador": "52998224725",
        "contribuinte": CONTRIBUINTE,
        "xml_base64": "PHRlcm1vRGVBdXRvcml6YWNhbz48L3Rlcm1vRGVBdXRvcml6YWNhbz4=",
    }
    termo = await asyncio.wait_for(
        cliente.post("/v1/integra-contador/procuradores/termo", json=pedido, headers=_cab(tenant)),
        20,
    )
    assert termo.status_code == recusa, termo.text
    assert (await sessao_db.scalars(select(ProcuradorIntegraContador))).all() == []


async def test_pedido_nao_bilhetado_devolve_o_custo(cliente, configuracao, app_teste) -> None:
    tenant, real = await _producao(cliente, app_teste)
    await _limites(cliente, tenant)
    real.falhar("CONSULTAROPCAOREGIME103", 503)  # 503 não é bilhetado; a leitura repete
    assert (await _consultar(cliente, tenant)).status_code == 200
    atual = (await cliente.get("/v1/integra-contador/consumo", headers=_cab(tenant))).json()
    # preflight + 503 + repetição: 3 requisições, 2 cobradas.
    assert (atual["requisicoes"], atual["custo_centavos"]) == (3, 48)


async def test_limites_e_consumo_sao_do_tenant(cliente, configuracao, app_teste) -> None:
    tenant_a, _ = await _producao(cliente, app_teste)
    await _limites(cliente, tenant_a, teto_requisicoes=7)
    assert (await _consultar(cliente, tenant_a)).status_code == 200
    tenant_b = await _tenant(cliente)
    limites_b = await cliente.get("/v1/me/integra-contador/limites", headers=_cab(tenant_b))
    assert limites_b.json()["configurado"] is False
    consumo_b = await cliente.get("/v1/integra-contador/consumo", headers=_cab(tenant_b))
    assert consumo_b.json()["configurado"] is False
    await _limites(cliente, tenant_b, teto_requisicoes=1)
    consumo_b = await cliente.get("/v1/integra-contador/consumo", headers=_cab(tenant_b))
    assert (consumo_b.json()["requisicoes"], consumo_b.json()["teto_requisicoes"]) == (0, 1)
    consumo_a = await cliente.get("/v1/integra-contador/consumo", headers=_cab(tenant_a))
    assert (consumo_a.json()["requisicoes"], consumo_a.json()["teto_requisicoes"]) == (2, 7)


@pytest.mark.parametrize(
    "campos",
    [
        {"janela": "semana"},
        {"teto_requisicoes": -1},
        {"orcamento_centavos": -1},
        {"aviso_percentual": 0},
        {"aviso_percentual": 101},
        {"extra": 1},
    ],
)
async def test_limites_invalidos_sao_recusados(
    cliente, configuracao, campos: dict[str, Any]
) -> None:
    tenant = await _tenant(cliente)
    assert (await _limites(cliente, tenant, **campos)).status_code == 422


async def test_reservas_concorrentes_nao_passam_do_teto(sessao_db, cliente) -> None:
    tenant = await _tenant(cliente)
    tenant_id = uuid.UUID(tenant["id"])
    sessao_db.add(
        LimiteIntegraContador(
            tenant_id=tenant_id,
            janela="mes",
            teto_requisicoes=1,
            orcamento_centavos=1000,
            aviso_percentual=80,
        )
    )
    await sessao_db.commit()
    medidores = [
        consumo.MedidorDoTenant(tenant_id, obter_sessionmaker(), hoje=lambda: date(2027, 3, 15))
        for _ in range(2)
    ]
    resultados = await asyncio.gather(
        *(m.reservar(catalogo.CONSULTAR_OPCAO_REGIME) for m in medidores), return_exceptions=True
    )
    assert sorted(type(r).__name__ for r in resultados) == ["LimiteExcedido", "NoneType"]
    uso = await sessao_db.scalar(
        select(UsoIntegraContador).where(UsoIntegraContador.tenant_id == tenant_id)
    )
    assert uso is not None and (uso.inicio, uso.requisicoes, uso.custo_centavos) == (
        date(2027, 3, 1),
        1,
        24,
    )
    # Devolver sem nada reservado não faz nada; devolver o reservado zera o custo, nunca abaixo de zero.
    nunca = consumo.MedidorDoTenant(tenant_id, obter_sessionmaker())
    await nunca.devolver(catalogo.CONSULTAR_OPCAO_REGIME)
    reservou = next(m for m, r in zip(medidores, resultados, strict=True) if r is None)
    await reservou.devolver(catalogo.CONSULTAR_OPCAO_REGIME)
    await reservou.devolver(catalogo.CONSULTAR_OPCAO_REGIME)
    await reservou.devolver(catalogo.ENVIAR_TERMO_PROCURADOR)  # Apoiar: preço 0
    await sessao_db.refresh(uso)
    assert (uso.requisicoes, uso.custo_centavos) == (1, 0)
    assert reservou.ultimo is not None and reservou.ultimo.custo_centavos == 0


def test_janela_e_aviso() -> None:
    assert consumo.inicio_da_janela("dia", date(2027, 3, 15)) == date(2027, 3, 15)
    assert consumo.inicio_da_janela("mes", date(2027, 3, 15)) == date(2027, 3, 1)
    limite = LimiteIntegraContador(
        janela="dia", teto_requisicoes=10, orcamento_centavos=100, aviso_percentual=80
    )
    assert consumo.Consumo(date(2027, 1, 1), 7, 79, limite).aviso is None
    assert consumo.Consumo(date(2027, 1, 1), 8, 0, limite).aviso is not None
    assert consumo.Consumo(date(2027, 1, 1), 0, 80, limite).aviso is not None
    medidor = consumo.MedidorDoTenant(uuid.uuid4(), obter_sessionmaker())
    assert medidor.aviso is None
    assert isinstance(consumo.hoje_em_brasilia(), date)


# -- X-Request-Tag e leitura das mensagens --------------------------------------------------------------------------


def test_etiqueta_reproduz_o_exemplo_oficial() -> None:
    """`pt/identificador_requisicoes/`: TRANSDECLARACAO11 de 33683111000107 para 33683111000875."""
    assert (
        etiqueta(
            catalogo.TRANSMITIR_DECLARACAO,
            Identificacao("33683111000107"),
            Identificacao("33683111000875"),
        )
        == "23368311100010723368311100087501"
    )
    # CPF vai com 14 posições; sequencial acima de 99 não cabe nos 32 caracteres e fica de fora.
    sem_ff = etiqueta(
        catalogo.Servico("X", "Y", catalogo.TipoCaminho.CONSULTAR, "p", sequencial=104),
        Identificacao("52998224725", 1),
        Identificacao(CONTRIBUINTE),
    )
    assert sem_ff == f"100052998224725{2}{CONTRIBUINTE}"
    assert len(sem_ff) == 30


def _simulador() -> SimuladorIntegraContador:
    return SimuladorIntegraContador(
        consumer_key=CHAVE,
        consumer_secret=SEGREDO,
        contratante=CONTRATANTE,
        procuracao_universal=True,
    )


def _cliente(transporte: httpx.AsyncBaseTransport, **extra: Any) -> ClienteIntegraContador:
    return ClienteIntegraContador(
        Credencial(CONTRATANTE, CHAVE, SEGREDO),
        transporte=transporte,
        cache=CacheDeTokens(),
        **extra,
    )


async def test_cada_pedido_leva_o_x_request_tag() -> None:
    simulador = _simulador()
    # Período sem declaração: o que importa é o cabeçalho do pedido.
    with pytest.raises(RecusaDefinitiva):
        await _cliente(simulador.transporte()).chamar(
            catalogo.CONSULTAR_DECLARACOES,
            contribuinte=Identificacao(CONTRIBUINTE),
            dados={"periodoApuracao": "202610"},
        )
    assert simulador.cabecalhos[-1]["x-request-tag"] == f"2{CONTRATANTE}2{CONTRIBUINTE}03"


def test_servico_sem_parametro_vai_com_dados_vazio() -> None:
    cliente = _cliente(_simulador().transporte())
    envelope = cliente.envelope(
        catalogo.CONSULTAR_DECLARACOES_DEFIS,
        Identificacao(CONTRIBUINTE),
        Identificacao(CONTRATANTE),
        {},
    )
    assert envelope["pedidoDados"]["dados"] == ""


async def _responder(status: int, corpo: Any, servico: catalogo.Servico, **cabecalhos: str):
    simulador = _simulador()
    interno = simulador.transporte()

    async def responder(pedido: httpx.Request) -> httpx.Response:
        if pedido.url == catalogo.URL_AUTENTICACAO:
            return await interno.handle_async_request(pedido)
        return httpx.Response(status, json=corpo, headers=cabecalhos)

    return await _cliente(httpx.MockTransport(responder)).chamar(
        servico, contribuinte=Identificacao(CONTRIBUINTE), dados={"x": 1}
    )


@pytest.mark.parametrize(
    ("codigo", "esperado"),
    [
        ("[EntrataIncorreta-PROCURACOES-40007]", CodigoErro.INTEGRA_CONTADOR_RECUSA_SERPRO),
        ("[NãoAutorizado-DEFIS-MSG_0016]", CodigoErro.INTEGRA_CONTADOR_RECUSA_SERPRO),
        ("[AcessoNegado-PROCURACOES-40300]", CodigoErro.INTEGRA_CONTADOR_ACESSO_NEGADO),
        ("AcessoNegado-ICGERENCIADOR-022", CodigoErro.INTEGRA_CONTADOR_PROCURACAO_AUSENTE),
    ],
)
async def test_classe_da_mensagem_com_e_sem_colchetes(codigo: str, esperado: CodigoErro) -> None:
    with pytest.raises(RecusaDefinitiva) as erro:
        await _responder(
            200,
            {"status": 200, "mensagens": [{"codigo": codigo, "texto": "t"}], "dados": None},
            catalogo.OBTER_PROCURACAO,
        )
    assert erro.value.codigo is esperado


async def test_304_so_no_servico_que_o_descreve() -> None:
    resposta = await _responder(
        304, None, catalogo.ENVIAR_TERMO_PROCURADOR, etag='"autenticar_procurador_token:abc"'
    )
    assert (resposta.http_status, resposta.dados, resposta.cabecalhos["etag"]) == (
        304,
        None,
        '"autenticar_procurador_token:abc"',
    )
    with pytest.raises(Exception, match="fora do contrato"):
        await _responder(304, None, catalogo.CONSULTAR_OPCAO_REGIME)


async def test_medidor_que_recusa_impede_o_envio() -> None:
    simulador = _simulador()

    class SemSaldo:
        async def reservar(self, servico: catalogo.Servico) -> None:
            raise LimiteExcedido(CodigoErro.INTEGRA_CONTADOR_LIMITE_EXCEDIDO, "sem saldo")

        async def devolver(self, servico: catalogo.Servico) -> None:
            raise AssertionError("nada foi enviado para devolver")

    with pytest.raises(LimiteExcedido):
        await _cliente(simulador.transporte(), medidor=SemSaldo()).chamar(
            catalogo.CONSULTAR_OPCAO_REGIME,
            contribuinte=Identificacao(CONTRIBUINTE),
            dados={"anoCalendario": 2027},
        )
    assert simulador.chamadas == []


async def test_escrita_que_nao_cabe_fica_nao_enviada_e_a_chave_segue(
    cliente, configuracao, app_teste
) -> None:
    tenant, real = await _producao(cliente, app_teste)
    configuracao["transmissao"] = True
    await _limites(cliente, tenant, teto_requisicoes=2)  # preflight e índice cabem; o envio, não
    corpo = {
        "ambiente": "producao",
        "contribuinte": CONTRIBUINTE,
        "pedido": {
            "servico": "EFETUAROPCAOREGIME101",
            "anoOpcao": 2027,
            "tipoRegime": 0,
            "descritivoRegime": "COMPETENCIA",
            "deAcordoResolucao": True,
        },
        "confirmacao": {"contribuinte": CONTRIBUINTE, "referencia": "2027"},
    }
    cabecalhos = _cab(tenant, **{"Idempotency-Key": "lim-1"})
    barrada = await cliente.post(
        "/v1/integra-contador/transmissoes", json=corpo, headers=cabecalhos
    )
    assert barrada.status_code == 429
    assert _envios(real, "EFETUAROPCAOREGIME101") == 0
    lida = await cliente.get(
        f"/v1/integra-contador/operacoes/{barrada.json()['operacao_id']}", headers=_cab(tenant)
    )
    assert lida.json()["situacao"] == "nao_enviada"
    await _limites(cliente, tenant, teto_requisicoes=10)
    feita = await cliente.post("/v1/integra-contador/transmissoes", json=corpo, headers=cabecalhos)
    assert feita.json()["situacao"] == "concluida"
    assert _envios(real, "EFETUAROPCAOREGIME101") == 1


async def test_queda_depois_do_envio_mantem_o_custo_contado(
    cliente, configuracao, app_teste
) -> None:
    """Leitura que cai no meio (`ReadError`) pode ter chegado ao Serpro e ser bilhetada: o custo só volta quando é
    certo que o pedido não saiu."""
    tenant, real = await _producao(cliente, app_teste)
    await _limites(cliente, tenant)
    for _ in range(3):
        real.falhar("CONSULTAROPCAOREGIME103", None)  # `ReadError` nas 3 tentativas da leitura
    assert (await _consultar(cliente, tenant)).status_code == 503
    atual = (await cliente.get("/v1/integra-contador/consumo", headers=_cab(tenant))).json()
    # preflight + 3 tentativas, todas cobradas (nenhuma é prova de que nada saiu).
    assert (atual["requisicoes"], atual["custo_centavos"]) == (4, 96)


class _Medidor:
    def __init__(self) -> None:
        self.reservas = 0
        self.devolucoes = 0

    async def reservar(self, servico: catalogo.Servico) -> None:
        self.reservas += 1

    async def devolver(self, servico: catalogo.Servico) -> None:
        self.devolucoes += 1


@pytest.mark.parametrize(
    ("erro", "devolve"),
    [
        (httpx.ConnectError("x"), True),
        (httpx.ConnectTimeout("x"), True),
        (httpx.PoolTimeout("x"), True),
        (httpx.ReadTimeout("x"), False),
        (httpx.ReadError("x"), False),
        (httpx.WriteError("x"), False),
        (httpx.WriteTimeout("x"), False),
        (httpx.RemoteProtocolError("x"), False),
    ],
)
async def test_estorno_so_quando_e_certo_que_o_pedido_nao_saiu(
    erro: Exception, devolve: bool
) -> None:
    simulador = _simulador()
    interno = simulador.transporte()

    async def cai(pedido: httpx.Request) -> httpx.Response:
        if pedido.url == catalogo.URL_AUTENTICACAO:
            return await interno.handle_async_request(pedido)
        raise erro

    medidor = _Medidor()
    cliente_ic = _cliente(httpx.MockTransport(cai), medidor=medidor, tentativas_leitura=1)
    with pytest.raises(Exception, match=r"x|Inacessivel|conexão|falha"):
        await cliente_ic.chamar(
            catalogo.CONSULTAR_OPCAO_REGIME,
            contribuinte=Identificacao(CONTRIBUINTE),
            dados={"anoCalendario": 2027},
        )
    assert medidor.reservas == 1
    assert medidor.devolucoes == (1 if devolve else 0)
