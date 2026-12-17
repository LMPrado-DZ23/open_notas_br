"""Regras transversais do Integra Contador que nasceram depois do lote (ADR 0042), provadas pela rota.

- nada fica aberto nem travado no banco durante a rede;
- chamada com custo ou efeito grava a intenção antes, e a linha `enviando` é a reserva: duas requisições iguais
  chamam uma vez só;
- resposta tardia não sobrescreve o desfecho já decidido;
- texto de exceção não vai à resposta nem ao log (pode trazer CNPJ, número de documento, XML);
- corpo de 422 não é ecoado (dado do contribuinte);
- produção e contratação desligadas por padrão, e nenhum teste abre conexão real (não há contrato com o Serpro).
"""

from __future__ import annotations

import asyncio
import logging
import pathlib

import httpx
import pytest
from app.core.config import Settings
from app.db.models.integra_contador import OperacaoIntegraContador
from app.db.session import obter_sessionmaker
from app.integra_contador.cliente import ClienteIntegraContador
from sqlalchemy import select, text, update

from tests.test_integra_contador_mei import DASN, _emitir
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

GUIA = {"servico": "GERARDASPDF21", "periodoApuracao": "202610"}


def _envelope_de(pedido: httpx.Request, *ids: str) -> bool:
    return any(f'"idServico":"{i}"'.encode() in pedido.content for i in ids)


async def _abertos() -> tuple[int, int]:
    """Transações abertas e travas de aconselhamento (advisory) de outras conexões do banco de teste."""
    async with obter_sessionmaker()() as sessao:
        linha = (
            await sessao.execute(
                text(
                    "select (select count(*) from pg_stat_activity where datname = current_database() "
                    "and pid <> pg_backend_pid() and state like 'idle in transaction%'), "
                    "(select count(*) from pg_locks where locktype = 'advisory' and pid <> pg_backend_pid())"
                )
            )
        ).one()
    return int(linha[0]), int(linha[1])


def _com_medida(simulador, medidas: list[tuple[int, int]], *servicos: str, antes=None) -> None:
    """Troca o transporte do simulador por um que mede o banco a cada pedido de serviço (a rede, para o motor)."""
    interno = simulador.transporte()

    async def handler(pedido: httpx.Request) -> httpx.Response:
        if _envelope_de(pedido, *servicos):
            medidas.append(await _abertos())
            if antes is not None:
                await antes(pedido)
        return await interno.handle_async_request(pedido)

    simulador.transporte = lambda: httpx.MockTransport(handler)


@pytest.mark.parametrize("via", ["consulta", "emissao", "transmissao"])
async def test_nada_fica_aberto_nem_travado_no_banco_durante_a_rede(
    cliente, configuracao, via: str
) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    medidas: list[tuple[int, int]] = []
    _com_medida(
        simulador,
        medidas,
        "INNOVAMSG63",
        "GERARDASPDF21",
        "TRANSDECLARACAO151",
        "CONSULTIMADECREC152",
    )
    if via == "consulta":
        resposta = await _consultar(cliente, tenant, {"servico": "INNOVAMSG63"})
    elif via == "emissao":
        resposta = await _emitir(cliente, tenant, "r-1", GUIA)
    else:
        resposta = await _transmitir(cliente, tenant, "r-1", DASN, "2026")
    assert resposta.status_code == 200, resposta.text
    assert medidas, "o simulador não foi chamado"
    # Na transmissão são ao menos duas idas à rede (índice e envio; o token em cache de outro teste pode somar uma
    # repetição pelo 401): em todas, nada aberto e nenhuma trava.
    assert len(medidas) >= (2 if via == "transmissao" else 1)
    assert medidas == [(0, 0)] * len(medidas)


async def test_duas_requisicoes_iguais_chamam_uma_vez_so(cliente, configuracao) -> None:
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    chegou, liberar = asyncio.Event(), asyncio.Event()
    interno = simulador.transporte()

    async def handler(pedido: httpx.Request) -> httpx.Response:
        if _envelope_de(pedido, "GERARDASPDF21"):
            chegou.set()
            await liberar.wait()
        return await interno.handle_async_request(pedido)

    simulador.transporte = lambda: httpx.MockTransport(handler)
    primeira = asyncio.create_task(_emitir(cliente, tenant, "k-1", GUIA))
    await asyncio.wait_for(chegou.wait(), 30)
    # A primeira está na rede, com a intenção gravada (`enviando`): a igual não envia.
    segunda = await _emitir(cliente, tenant, "k-1", GUIA)
    assert segunda.status_code == 409
    assert segunda.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    assert segunda.json()["operacao_id"]
    liberar.set()
    concluida = await primeira
    assert concluida.status_code == 200, concluida.text
    assert _envios(simulador, "GERARDASPDF21") == 1
    repetida = await _emitir(cliente, tenant, "k-1", GUIA)
    assert repetida.json()["operacao_id"] == concluida.json()["operacao_id"]
    assert _envios(simulador, "GERARDASPDF21") == 1


async def test_resposta_tardia_nao_sobrescreve_o_desfecho(cliente, configuracao, sessao_db) -> None:
    """A resposta que chega depois de a reconciliação ter concluído a operação não a desfaz."""
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    chegou, liberar = asyncio.Event(), asyncio.Event()
    interno = simulador.transporte()
    usada: list[bool] = []

    async def handler(pedido: httpx.Request) -> httpx.Response:
        if _envelope_de(pedido, "TRANSDECLARACAO151") and not usada:
            usada.append(True)
            await interno.handle_async_request(pedido)  # a Receita grava...
            chegou.set()
            await liberar.wait()
            raise httpx.ReadError("resposta perdida e tardia")  # ...e a resposta chega como queda
        return await interno.handle_async_request(pedido)

    simulador.transporte = lambda: httpx.MockTransport(handler)
    voo = asyncio.create_task(_transmitir(cliente, tenant, "t-1", DASN, "2026"))
    await asyncio.wait_for(chegou.wait(), 30)
    operacao = await sessao_db.scalar(select(OperacaoIntegraContador))
    assert operacao is not None and operacao.situacao == "enviando"
    # Passado o prazo, a consulta decide: a declaração está lá.
    await sessao_db.execute(
        update(OperacaoIntegraContador).values(updated_at=text("now() - interval '3 days'"))
    )
    await sessao_db.commit()
    reconciliada = await _reconciliar(cliente, tenant, str(operacao.id))
    assert reconciliada.json()["situacao"] == "concluida", reconciliada.text
    liberar.set()
    tardia = await voo
    assert tardia.status_code == 504  # a requisição original só soube da queda
    await sessao_db.refresh(operacao)
    assert operacao.situacao == "concluida"
    assert operacao.numero_declaracao == reconciliada.json()["numero_declaracao"]
    assert _envios(simulador, "TRANSDECLARACAO151") == 1


# -- texto de exceção -------------------------------------------------------------------------------------------

SEGREDO = f"CNPJ {CONTRIBUINTE} documento 07123456789012345 xml <ProcDctf>"


def _quebrar(monkeypatch, *servicos: str) -> None:
    original = ClienteIntegraContador._interpretar

    def interpretar(self, servico, resposta):
        if servico.id_servico in servicos:
            raise ValueError(SEGREDO)
        return original(self, servico, resposta)

    monkeypatch.setattr(ClienteIntegraContador, "_interpretar", interpretar)


def _sem_segredo(resposta: httpx.Response, caplog) -> None:
    assert CONTRIBUINTE not in resposta.text and "07123456789012345" not in resposta.text
    assert "ProcDctf" not in resposta.text
    assert "07123456789012345" not in caplog.text and "ProcDctf" not in caplog.text
    assert "ValueError" in resposta.text  # só o tipo, para quem investiga


@pytest.mark.parametrize(
    ("alvo", "status", "situacao"),
    [
        (("CONSULTIMADECREC152",), 503, "nao_enviada"),  # o índice antes do envio
        (("TRANSDECLARACAO151",), 504, "indeterminada"),  # a resposta do envio
    ],
)
async def test_excecao_na_escrita_nao_leva_o_texto_nem_a_resposta_nem_ao_log(
    cliente, configuracao, sessao_db, monkeypatch, caplog, alvo, status: int, situacao: str
) -> None:
    caplog.set_level(logging.DEBUG)
    tenant = await _pronto(cliente)
    _quebrar(monkeypatch, *alvo)
    resposta = await _transmitir(cliente, tenant, "x-1", DASN, "2026")
    assert resposta.status_code == status, resposta.text
    _sem_segredo(resposta, caplog)
    operacao = await sessao_db.scalar(select(OperacaoIntegraContador))
    assert operacao is not None and operacao.situacao == situacao


async def test_excecao_na_leitura_e_na_reconciliacao_nao_leva_o_texto(
    cliente, configuracao, monkeypatch, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    tenant = await _pronto(cliente)
    simulador = _simulador(tenant)
    simulador.falhar("TRANSDECLARACAO151", None, depois=True)
    perdida = await _transmitir(cliente, tenant, "x-2", DASN, "2026")
    assert perdida.status_code == 504
    _quebrar(monkeypatch, "CONSULTIMADECREC152")
    lida = await _consultar(
        cliente, tenant, {"servico": "CONSULTIMADECREC152", "anoCalendario": 2026}
    )
    assert lida.status_code == 503
    _sem_segredo(lida, caplog)
    reconciliada = await _reconciliar(cliente, tenant, perdida.json()["operacao_id"])
    assert reconciliada.status_code == 503
    _sem_segredo(reconciliada, caplog)


# -- corpo não ecoado -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("metodo", "caminho"),
    [
        ("POST", "/v1/integra-contador/consultas"),
        ("POST", "/v1/integra-contador/emissoes"),
        ("POST", "/v1/integra-contador/transmissoes"),
        ("POST", "/v1/integra-contador/procuradores/termo"),
        ("POST", "/v1/integra-contador/pgdasd/declaracoes"),
        ("POST", "/v1/integra-contador/pgdasd/declaracoes/calculo"),
        ("POST", "/v1/integra-contador/pgdasd/das"),
        ("PUT", "/v1/me/integra-contador/credencial"),
        ("PUT", "/v1/me/integra-contador/limites"),
    ],
)
async def test_422_do_integra_contador_nao_ecoa_o_corpo(
    cliente, configuracao, metodo, caminho
) -> None:
    tenant = await _tenant(cliente)
    corpo = {"contribuinte": CONTRIBUINTE, "xml_base64": SEGREDO, "campo_que_nao_existe": SEGREDO}
    resposta = await cliente.request(
        metodo, caminho, json=corpo, headers=_cab(tenant, **{"Idempotency-Key": "e-1"})
    )
    assert resposta.status_code == 422, resposta.text
    assert CONTRIBUINTE not in resposta.text and "ProcDctf" not in resposta.text
    assert resposta.json()["errors"]  # o motivo continua lá, sem o valor


# -- produção e contratação desligadas, e nenhuma rede real ----------------------------------------------------


def test_contratacao_e_producao_desligadas_por_padrao() -> None:
    padrao = Settings(_env_file=None)
    assert padrao.integra_contador_transmissao_habilitada is False
    exemplo = pathlib.Path(".env.example").read_text(encoding="utf-8").splitlines()
    assert "INTEGRA_CONTADOR_TRANSMISSAO_HABILITADA=false" in exemplo
    assert not any(
        linha.startswith(("INTEGRA_CONTADOR_CONSUMER", "INTEGRA_CONTADOR_SECRET"))
        for linha in exemplo
    )


async def test_producao_sem_o_operador_nao_chama_ninguem(cliente, configuracao) -> None:
    """Sem habilitação do modelo pelo operador, nenhuma rota do Integra Contador sai da casa, com a chave ligada ou não."""
    configuracao["transmissao"] = True
    tenant = await _pronto(cliente)
    pedidos = [
        ("/v1/integra-contador/consultas", {"pedido": {"servico": "INNOVAMSG63"}}),
        ("/v1/integra-contador/emissoes", {"pedido": GUIA}),
        ("/v1/integra-contador/transmissoes", {"pedido": DASN}),
    ]
    for caminho, corpo in pedidos:
        if "transmissoes" in caminho:
            corpo = {**corpo, "confirmacao": {"contribuinte": CONTRIBUINTE, "referencia": "2026"}}
        resposta = await cliente.post(
            caminho,
            json={"ambiente": "producao", "contribuinte": CONTRIBUINTE, **corpo},
            headers=_cab(tenant, **{"Idempotency-Key": "p-1"}),
        )
        assert resposta.status_code == 403, (caminho, resposta.text)
        assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO", caminho
    assert _simulador(tenant).chamadas == []


async def test_teste_nenhum_abre_conexao_real() -> None:
    """O guarda do `conftest` faz o envio pelo transporte real falhar o teste."""
    async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport()) as http:
        with pytest.raises(AssertionError, match="rede real"):
            await http.get("https://gateway.apiserpro.serpro.gov.br/integra-contador/v1")


# -- CNPJ alfanumérico: sem fonte versionada para o Serpro, recusa com motivo ------------------------------------------


async def test_cnpj_alfanumerico_do_contribuinte_e_recusado_com_motivo_sem_chamar(
    cliente, configuracao
) -> None:
    from tests.test_integra_contador_rotas import _cab, _configurar, _simulador, _tenant

    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    resposta = await cliente.get(
        "/v1/integra-contador/pgdasd/declaracoes",
        params={
            "ambiente": "simulacao",
            "contribuinte": "12ABC34501DE35",
            "ano_calendario": "2026",
        },
        headers=_cab(tenant),
    )
    assert resposta.status_code == 422
    assert "CNPJ alfanumérico não aceito" in resposta.json()["detail"]
    assert _simulador(tenant).chamadas == []


async def test_cnpj_alfanumerico_no_corpo_e_recusado_pelo_contrato(cliente, configuracao) -> None:
    from tests.test_integra_contador_rotas import _cab, _declaracao, _tenant

    tenant = await _tenant(cliente)
    corpo = _declaracao()
    corpo["contribuinte"] = "12ABC34501DE35"
    resposta = await cliente.post(
        "/v1/integra-contador/pgdasd/declaracoes",
        json=corpo,
        headers=_cab(tenant, **{"Idempotency-Key": "alfa-1"}),
    )
    assert resposta.status_code == 422


def test_tipo_cnpj_recusa_valor_que_nao_e_texto() -> None:
    from app.integra_contador.identificadores import Cnpj
    from pydantic import TypeAdapter, ValidationError

    with pytest.raises(ValidationError):
        TypeAdapter(Cnpj).validate_python(11222333000181)
    assert TypeAdapter(Cnpj).validate_python("11.222.333/0001-81") == "11222333000181"
