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
import uuid

import httpx
import pytest
from app.core.config import Settings
from app.db.models.integra_contador import OperacaoIntegraContador
from app.db.session import obter_sessionmaker
from app.integra_contador.cliente import CACHE, ClienteIntegraContador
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
    """Transações abertas e travas de aconselhamento (advisory) de outras conexões do banco de teste (só dele: a trava
    é por banco, e o servidor pode atender outros bancos de teste ao mesmo tempo)."""
    async with obter_sessionmaker()() as sessao:
        linha = (
            await sessao.execute(
                text(
                    "select (select count(*) from pg_stat_activity where datname = current_database() "
                    "and pid <> pg_backend_pid() and state like 'idle in transaction%'), "
                    "(select count(*) from pg_locks where locktype = 'advisory' and pid <> pg_backend_pid() "
                    "and database = (select oid from pg_database where datname = current_database()))"
                )
            )
        ).one()
    return int(linha[0]), int(linha[1])


def _com_medida(
    simulador,
    medidas: list[tuple[int, int]],
    *servicos: str,
    antes=None,
    todas: list[tuple[int, int]] | None = None,
) -> None:
    """Troca o transporte do simulador por um que mede o banco a cada pedido de serviço (a rede, para o motor).

    `todas`, se dada, recebe a medida de **todo** pedido que sai do processo, inclusive o token do Serpro.
    """
    interno = simulador.transporte()

    async def handler(pedido: httpx.Request) -> httpx.Response:
        if todas is not None:
            todas.append(await _abertos())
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
    CACHE.limpar()  # sem token guardado por outro teste: o pedido de token também sai e é medido
    medidas: list[tuple[int, int]] = []
    todas: list[tuple[int, int]] = []
    _com_medida(
        simulador,
        medidas,
        "INNOVAMSG63",
        "GERARDASPDF21",
        "TRANSDECLARACAO151",
        "CONSULTIMADECREC152",
        todas=todas,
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
    # Todo pedido que sai do processo, o do token inclusive (o primeiro, com o cache limpo), sem transação nem trava.
    assert len(todas) > len(medidas), "o pedido de token não foi medido"
    assert todas == [(0, 0)] * len(todas)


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

DOCUMENTO_SENSIVEL = "07123456789012345"
SEGREDO = f"CNPJ {CONTRIBUINTE} documento {DOCUMENTO_SENSIVEL} xml <ProcDctf>"


def _quebrar(monkeypatch, *servicos: str) -> None:
    original = ClienteIntegraContador._interpretar

    def interpretar(self, servico, resposta):
        if servico.id_servico in servicos:
            raise ValueError(SEGREDO)
        return original(self, servico, resposta)

    monkeypatch.setattr(ClienteIntegraContador, "_interpretar", interpretar)


def _sem_segredo(resposta: httpx.Response, caplog) -> None:
    assert CONTRIBUINTE not in resposta.text and DOCUMENTO_SENSIVEL not in resposta.text
    assert "ProcDctf" not in resposta.text
    assert DOCUMENTO_SENSIVEL not in caplog.text and "ProcDctf" not in caplog.text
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
    assert CONTRIBUINTE not in resposta.text
    assert DOCUMENTO_SENSIVEL not in resposta.text
    assert "ProcDctf" not in resposta.text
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


# -- número do envelope: forma canônica, CPF continua CPF ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("bruto", "canonico", "tipo"),
    [
        ("111.444.777-35", "11144477735", 1),
        (" 11144477735 ", "11144477735", 1),
        ("11.444.777/0001-61", "11444777000161", 2),
        (" 11444777000161", "11444777000161", 2),
    ],
)
def test_identificacao_do_envelope_vem_na_forma_canonica_e_cpf_nao_vira_cnpj(
    bruto: str, canonico: str, tipo: int
) -> None:
    from app.api.v1.integra_contador import _identificacao

    identificacao = _identificacao(bruto)
    assert (identificacao.numero, identificacao.tipo) == (canonico, tipo)


@pytest.mark.parametrize(
    ("campo", "bruto", "canonico", "tipo"),
    [
        ("contribuinte", "111.444.777-35", "11144477735", 1),
        ("contribuinte", "11.444.777/0001-61", "11444777000161", 2),
    ],
)
async def test_numero_mascarado_chega_ao_envelope_canonico_com_o_tipo_certo(
    cliente, configuracao, monkeypatch, campo: str, bruto: str, canonico: str, tipo: int
) -> None:
    from tests.test_integra_contador_rotas import _cab, _configurar, _tenant

    enviados: list[tuple[str, int, str | None, int | None]] = []
    original = ClienteIntegraContador.envelope

    def espiao(self, servico, contribuinte, autor, dados):  # type: ignore[no-untyped-def]
        enviados.append((contribuinte.numero, contribuinte.tipo, autor.numero, autor.tipo))
        return original(self, servico, contribuinte, autor, dados)

    monkeypatch.setattr(ClienteIntegraContador, "envelope", espiao)
    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    corpo = {
        "ambiente": "simulacao",
        "contribuinte": "11.444.777/0001-61",
        "pedido": {"servico": "CONSULTARANOSCALENDARIOS102"},
    }
    corpo[campo] = bruto
    resposta = await cliente.post(
        "/v1/integra-contador/consultas", json=corpo, headers=_cab(tenant)
    )
    assert enviados, (
        resposta.text
    )  # a chamada chegou a montar o envelope (o termo do procurador pode recusar depois)
    contribuinte_numero, contribuinte_tipo, autor_numero, autor_tipo = enviados[0]
    if campo == "contribuinte":
        assert (contribuinte_numero, contribuinte_tipo) == (canonico, tipo)
    else:
        assert (autor_numero, autor_tipo) == (canonico, tipo)


def test_tipo_ni_do_corpo_normaliza_cpf_e_cnpj_mascarados() -> None:
    from app.integra_contador.identificadores import Ni
    from pydantic import TypeAdapter

    ni = TypeAdapter(Ni)
    assert ni.validate_python("111.444.777-35") == "11144477735"
    assert ni.validate_python("11.444.777/0001-61") == "11444777000161"


# -- linha de base: sem índice capturado antes do envio, a conciliação não conclui pelo índice -----------------------------


async def _declaracao_que_nao_saiu(cliente, tenant, sessao_db, chave: str, tipo: str):
    """Uma declaração que existe na Receita (outra) e uma operação que ficou `indeterminada` sem envio."""
    from tests.test_integra_contador_rotas import (
        _declaracao,
        _declarar,
        _simulador,
    )

    simulador = _simulador(tenant)
    assert (await _declarar(cliente, tenant, "base-1")).status_code == 200  # a de outro pedido
    simulador.falhar("TRANSDECLARACAO11", 504)  # esta não chega à Receita
    perdida = await _declarar(
        cliente,
        tenant,
        chave,
        _declaracao(tipo="retificadora" if tipo == "retificadora" else "original"),
    )
    return simulador, perdida.json()["operacao_id"]


async def test_conciliacao_sem_linha_de_base_nao_conclui_com_a_prova_de_outro_documento(
    cliente, configuracao, sessao_db
) -> None:
    from tests.test_integra_contador_rotas import _cab, _configurar, _tenant

    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    _, operacao_id = await _declaracao_que_nao_saiu(
        cliente, tenant, sessao_db, "perdida-1", "retificadora"
    )
    # A janela: a operação foi registrada e o índice inicial nunca foi gravado (`antes` vazio, sem a chave).
    await sessao_db.execute(
        update(OperacaoIntegraContador)
        .where(OperacaoIntegraContador.id == uuid.UUID(operacao_id))
        .values(antes={}, situacao="indeterminada")
    )
    await sessao_db.commit()

    resposta = await cliente.post(
        f"/v1/integra-contador/operacoes/{operacao_id}/reconciliar", headers=_cab(tenant)
    )

    assert resposta.status_code != 200, resposta.text
    lida = (
        await cliente.get(f"/v1/integra-contador/operacoes/{operacao_id}", headers=_cab(tenant))
    ).json()
    assert lida["situacao"] == "indeterminada"
    assert lida["prova"] is None and lida["numero_declaracao"] is None

    # Quem opera decide: sem a linha de base, nada foi enviado, e o reenvio pode ser liberado.
    liberada = await cliente.post(
        f"/v1/integra-contador/operacoes/{operacao_id}/reconciliar",
        json={"liberar_reenvio": True},
        headers=_cab(tenant),
    )
    assert liberada.status_code == 200, liberada.text
    assert liberada.json()["situacao"] == "nao_enviada"


async def test_conciliacao_com_indice_vazio_capturado_conclui_quando_aparece_documento_novo(
    cliente, configuracao
) -> None:
    from tests.test_integra_contador_rotas import _cab, _configurar, _declarar, _simulador, _tenant

    tenant = await _tenant(cliente)
    await _configurar(cliente, tenant)
    _simulador(tenant).falhar(
        "TRANSDECLARACAO11", 504, depois=True
    )  # a Receita grava, a resposta se perde
    perdida = await _declarar(cliente, tenant, "vazio-1")
    reconciliada = await cliente.post(
        f"/v1/integra-contador/operacoes/{perdida.json()['operacao_id']}/reconciliar",
        headers=_cab(tenant),
    )
    assert reconciliada.status_code == 200, reconciliada.text
    assert reconciliada.json()["situacao"] == "concluida"
    assert reconciliada.json()["numero_declaracao"]
