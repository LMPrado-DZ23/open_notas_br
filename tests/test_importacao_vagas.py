"""Vagas do envio de arquivo da importação, com uvicorn, PostgreSQL e conexões de verdade.

A empresa é autenticada pelos cabeçalhos antes de o corpo ser lido, e só então ocupa uma vaga.
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import uvicorn
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.tenant import Tenant
from app.importacao import vagas
from app.importacao.vagas import POR_EMPRESA, VAGAS
from sqlalchemy import text, update

from tests.consumidor_comum import vincular
from tests.importacao_comum import EMITENTE, NACIONAL, arquivo, cab, nota
from tests.nfe_comum import tenant_com_escopo
from tests.test_contrato_v2_nfse import _circuitos_limpos, _estrito, pronto, sefin, tenant
from tests.test_importacao_emissao import _vinculado

__all__ = ["_circuitos_limpos", "_estrito", "pronto", "sefin", "tenant", "vincular"]


@pytest.fixture(params=["h11", "httptools"])
async def porta(app_teste, request) -> AsyncIterator[int]:
    """A aplicação inteira num uvicorn, no mesmo laço do teste (o pool do banco é dele)."""
    escuta = socket.socket()
    escuta.bind(("127.0.0.1", 0))
    servidor = uvicorn.Server(
        uvicorn.Config(
            app_teste,
            http=request.param,
            lifespan="off",
            log_config=None,
            timeout_graceful_shutdown=1,
        )
    )
    tarefa = asyncio.create_task(servidor.serve(sockets=[escuta]))
    async with asyncio.timeout(20):
        while not servidor.started:
            await asyncio.sleep(0.01)
    yield escuta.getsockname()[1]
    servidor.should_exit = True
    await asyncio.wait_for(tarefa, 20)
    assert VAGAS.ocupadas == 0


def _pedido(quem: dict[str, Any] | None, porta: int) -> httpx.Request:
    pedido = httpx.Request(
        "POST",
        f"http://127.0.0.1:{porta}{NACIONAL}",
        files={"arquivo": ("notas.csv", arquivo(nota()), "text/csv")},
        data=EMITENTE,
        headers=cab(quem) if quem else {},
    )
    pedido.read()
    return pedido


class _Conexao:
    """Um envio cru: os cabeçalhos e metade do corpo saem; o resto, só se o teste mandar."""

    def __init__(
        self, leitor: asyncio.StreamReader, escritor: asyncio.StreamWriter, resto: bytes
    ) -> None:
        self.leitor, self.escritor, self.resto = leitor, escritor, resto

    @classmethod
    async def abrir(cls, quem: dict[str, Any] | None, porta: int) -> _Conexao:
        pedido = _pedido(quem, porta)
        leitor, escritor = await asyncio.open_connection("127.0.0.1", porta)
        cabecalhos = "".join(f"{nome}: {valor}\r\n" for nome, valor in pedido.headers.items())
        meio = len(pedido.content) // 2
        escritor.write(
            f"POST {NACIONAL} HTTP/1.1\r\n{cabecalhos}\r\n".encode() + pedido.content[:meio]
        )
        await escritor.drain()
        return cls(leitor, escritor, pedido.content[meio:])

    async def resposta(self) -> tuple[int, dict[str, str], dict[str, Any]]:
        async with asyncio.timeout(20):
            topo = (await self.leitor.readuntil(b"\r\n\r\n")).decode().split("\r\n")
            cabecalhos = dict(linha.lower().split(": ", 1) for linha in topo[1:] if linha)
            corpo = await self.leitor.readexactly(int(cabecalhos["content-length"]))
        return int(topo[0].split()[1]), cabecalhos, json.loads(corpo)

    async def terminar(self) -> int:
        self.escritor.write(self.resto)
        status, _, _ = await self.resposta()
        await self.fechar()
        return status

    async def fechar(self) -> None:
        self.escritor.close()
        await asyncio.gather(self.escritor.wait_closed(), return_exceptions=True)


async def _ocupadas(quantas: int) -> None:
    async with asyncio.timeout(20):
        while VAGAS.ocupadas != quantas:
            await asyncio.sleep(0.01)


async def _enviar(quem: dict[str, Any], porta: int) -> httpx.Response:
    async with httpx.AsyncClient(timeout=20) as http:
        return await http.send(_pedido(quem, porta))


async def test_credencial_recusada_nao_ocupa_vaga_nem_espera_o_corpo(
    porta, pronto, sessao_db
) -> None:
    """A resposta vem com o corpo pela metade, igual à das outras rotas sem documento, e o envio válido passa com todas abertas."""
    so_leitura = await _outra_empresa(porta)
    await sessao_db.execute(
        update(Tenant).where(Tenant.slug == so_leitura["slug"]).values(api_key_escopos=["leitura"])
    )
    await sessao_db.commit()
    casos: list[tuple[dict[str, Any] | None, int]] = [
        *(({"api_key": f"chave-{n}"}, 401) for n in range(3 * vagas.NO_PROCESSO)),
        (None, 401),
        *((so_leitura, 403) for _ in range(POR_EMPRESA + 1)),
    ]
    abertas = [await _Conexao.abrir(quem, porta) for quem, _ in casos]
    respostas = [await conexao.resposta() for conexao in abertas]
    assert [status for status, _, _ in respostas] == [esperado for _, esperado in casos]
    assert VAGAS.ocupadas == 0
    async with httpx.AsyncClient() as http:
        vizinha = await http.get(
            f"http://127.0.0.1:{porta}/v2/pendentes",
            headers={"X-API-Key": "chave-0"},
        )
    assert vizinha.json() == respostas[0][2]
    assert (await _enviar(pronto, porta)).status_code == 201
    for conexao in abertas:
        await conexao.fechar()


async def test_quem_manda_o_arquivo_inteiro_recebe_a_recusa(porta, pronto, monkeypatch) -> None:
    """A resposta sai antes do corpo, e o servidor descarta o resto sem derrubar quem ainda o envia."""
    grande = {"arquivo": ("notas.csv", b"x" * 5 * 1024 * 1024, "text/csv")}
    url = f"http://127.0.0.1:{porta}{NACIONAL}"
    monkeypatch.setattr(vagas, "NO_PROCESSO", 0)
    async with httpx.AsyncClient(timeout=20) as http:
        for cabecalhos, esperado in (({"X-API-Key": "chave"}, 401), (cab(pronto), 429)):
            resposta = await http.post(url, files=grande, data=EMITENTE, headers=cabecalhos)
            assert resposta.status_code == esperado


async def test_chave_sem_escopo_declarado_nao_ocupa_vaga(porta, pronto, sessao_db) -> None:
    await sessao_db.execute(update(Tenant).values(api_key_escopos=None))
    await sessao_db.commit()
    conexao = await _Conexao.abrir(pronto, porta)
    status, _, corpo = await conexao.resposta()
    assert (status, corpo["codigo"]) == (403, "ESCOPO_INSUFICIENTE")
    await conexao.fechar()


async def _outra_empresa(porta: int) -> dict[str, Any]:
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{porta}", timeout=20) as http:
        dados = await tenant_com_escopo(http)
    return {"slug": dados["tenant"]["slug"], "cab": dados["cabecalho"]}


async def test_empresa_no_teto_nao_atrapalha_a_outra(
    porta, cliente, app_teste, pronto, sessao_db
) -> None:
    """O teto é da empresa: a credencial do vinculado conta nele. Quem espera o corpo não segura conexão do banco."""
    outra = await _outra_empresa(porta)
    vinculado = await _vinculado(cliente, app_teste, pronto)
    abertas = [await _Conexao.abrir(pronto, porta) for _ in range(POR_EMPRESA)]
    await _ocupadas(POR_EMPRESA)
    presas = text(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
        "AND state = 'idle in transaction' AND pid <> pg_backend_pid()"
    )
    assert await sessao_db.scalar(presas) == 0
    for credencial in (pronto, vinculado):
        a_mais = await _Conexao.abrir(credencial, porta)
        status, cabecalhos, corpo = await a_mais.resposta()
        assert (status, corpo["codigo"]) == (429, "IMPORTACAO_FILA_CHEIA")
        assert cabecalhos["retry-after"] == str(vagas.REPETIR_EM_S)
        await a_mais.fechar()
    assert (await _enviar(outra, porta)).status_code == 201
    assert [await conexao.terminar() for conexao in abertas] == [201] * POR_EMPRESA
    assert (await _enviar(vinculado, porta)).status_code == 201


async def test_processo_cheio_recusa_a_outra_empresa(porta, pronto, monkeypatch) -> None:
    monkeypatch.setattr(vagas, "NO_PROCESSO", 1)
    outra = await _outra_empresa(porta)
    aberta = await _Conexao.abrir(pronto, porta)
    await _ocupadas(1)
    assert (await _enviar(outra, porta)).json()["codigo"] == "IMPORTACAO_FILA_CHEIA"
    assert await aberta.terminar() == 201
    assert (await _enviar(outra, porta)).status_code == 201


async def test_corpo_em_gotas_perde_a_vaga_no_prazo(porta, pronto, monkeypatch) -> None:
    """O prazo é do corpo inteiro: mandar um byte de vez em quando não o renova."""
    monkeypatch.setattr(vagas, "PRAZO_DO_ENVIO_S", 0.6)
    conexao = await _Conexao.abrir(pronto, porta)

    async def gotas() -> None:
        for byte in conexao.resto:
            conexao.escritor.write(bytes([byte]))
            await asyncio.sleep(0.05)

    pingando = asyncio.create_task(gotas())
    status, _, corpo = await conexao.resposta()
    pingando.cancel()
    assert (status, corpo["codigo"], corpo["retryable"]) == (408, "IMPORTACAO_ENVIO_LENTO", True)
    assert "0.6 s" in corpo["detail"] and VAGAS.ocupadas == 0
    await conexao.fechar()
    assert (await _enviar(pronto, porta)).status_code == 201


async def test_conexao_que_cai_no_meio_devolve_a_vaga(porta, pronto, caplog) -> None:
    abertas = [await _Conexao.abrir(pronto, porta) for _ in range(POR_EMPRESA)]
    await _ocupadas(POR_EMPRESA)
    for conexao in abertas:
        conexao.escritor.transport.abort()
    await _ocupadas(0)
    assert (await _enviar(pronto, porta)).status_code == 201
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


async def test_erro_da_rota_devolve_a_vaga(cliente, pronto) -> None:
    resposta = await cliente.post(
        NACIONAL, files={"arquivo": ("notas.pdf", b"x")}, data=EMITENTE, headers=cab(pronto)
    )
    assert resposta.status_code == 422 and VAGAS.ocupadas == 0


# ------------------------------------------------------------------------------------------- o formulário


async def test_corpo_acima_do_teto_e_recusado_enquanto_chega(cliente, pronto) -> None:
    """Sem `Content-Length`, quem conta é a leitura: o resto não é pedido ao cliente."""
    pedido = _pedido(pronto, 80)
    mandados = 0

    async def pedacos() -> AsyncIterator[bytes]:
        nonlocal mandados
        inicio, _, fim = pedido.content.partition(b"referencia")
        yield inicio
        for _ in range(12):
            mandados += 1
            yield b"x" * 1024 * 1024
        yield fim

    resposta = await cliente.post(
        NACIONAL,
        content=pedacos(),
        headers={**cab(pronto), "Content-Type": pedido.headers["content-type"]},
    )
    assert (resposta.status_code, resposta.json()["codigo"]) == (413, "CORPO_GRANDE_DEMAIS")
    assert mandados == 6
    declarado = await cliente.post(NACIONAL, content=b"x" * (6 * 1024 * 1024 + 1))
    assert declarado.status_code == 413


async def test_formulario_errado_responde_como_o_das_outras_rotas(cliente, pronto) -> None:
    parte = {"arquivo": ("notas.csv", arquivo(nota()), "text/csv")}

    async def enviar(dados: dict[str, str], **opcoes: Any) -> httpx.Response:
        return await cliente.post(NACIONAL, data=dados, headers=cab(pronto), **opcoes)

    sem_arquivo = await enviar(EMITENTE)
    assert sem_arquivo.status_code == 422
    assert [(e["loc"], e["type"]) for e in sem_arquivo.json()["errors"]] == [
        (["body", "arquivo"], "missing")
    ]
    texto = await enviar({**EMITENTE, "arquivo": "não é arquivo"})
    assert texto.json()["errors"][0]["loc"] == ["body", "arquivo"]
    vazio = await enviar({**EMITENTE, "ambiente": "", "emitente_municipio": "1"}, files=parte)
    assert [(e["loc"][1], e["type"]) for e in vazio.json()["errors"]] == [
        ("ambiente", "missing"),
        ("emitente_municipio", "string_pattern_mismatch"),
    ]
    opcional = await enviar({**EMITENTE, "emitente_inscricao_municipal": ""}, files=parte)
    assert opcional.status_code == 201, opcional.text
    invalido = await enviar({**EMITENTE, "emitente_cnpj": "1\x01"}, files=parte)
    assert (invalido.status_code, invalido.json()["codigo"]) == (422, "PEDIDO_INVALIDO")
    assert "formulario.emitente_cnpj" in invalido.json()["detail"]


async def test_formulario_ilegivel_e_recusa_e_devolve_a_vaga(porta, pronto, caplog) -> None:
    """O leitor levanta erros diferentes para cada defeito; nenhum pode sair como falha interna."""
    pedido = _pedido(pronto, porta)
    certo = pedido.headers["content-type"]
    # O `charset` do cabeçalho: o starlette 1.10 o aplica (e recusa o que não decodifica); o 1.11 o ignora. As duas
    # saídas servem; o que não pode é falha interna nem vaga presa.
    casos = {
        "multipart/form-data": {400},
        "multipart/form-data; boundary=outro": {400},
        f"{certo}; charset=undefined": {201, 400},
        f"{certo}; charset=punycode": {201, 400},
        f"{certo}; charset=nao-existe": {201},  # nome desconhecido não derruba a leitura
    }
    async with httpx.AsyncClient(timeout=20) as http:
        for tipo, esperados in casos.items():
            cabecalhos = {**cab(pronto), "Content-Type": tipo}
            resposta = await http.post(pedido.url, content=pedido.content, headers=cabecalhos)
            assert resposta.status_code in esperados, (tipo, resposta.text)
            if resposta.status_code == 400:
                assert resposta.json()["codigo"] == "IMPORTACAO_ENVIO_ILEGIVEL"
            assert VAGAS.ocupadas == 0
        for tamanho in (0, 60, len(pedido.content) // 2, len(pedido.content) - 8):
            cortado = await http.post(
                pedido.url,
                content=pedido.content[:tamanho],
                headers={**cab(pronto), "Content-Type": certo},
            )
            assert cortado.status_code == 422, (tamanho, cortado.text)
            assert VAGAS.ocupadas == 0
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.parametrize("erro", [LookupError, UnicodeError, ValueError, KeyError])
async def test_qualquer_erro_do_leitor_vira_envio_ilegivel_sem_citar_o_conteudo(erro) -> None:
    """Vale para qualquer versão do leitor: o que ele levantar sai como recusa do envio, sem a mensagem dele."""

    class Quebrado:
        async def form(self) -> None:
            raise erro("conteúdo do envio")

    with pytest.raises(ErroDeCliente) as recusa:
        await vagas.receber_formulario(Quebrado())  # type: ignore[arg-type]
    assert recusa.value.codigo == CodigoErro.IMPORTACAO_ENVIO_ILEGIVEL
    assert "conteúdo do envio" not in str(recusa.value.detalhe)


async def test_defeito_do_servidor_ao_ler_nao_vira_culpa_do_cliente() -> None:
    class SemDisco:
        async def form(self) -> None:
            raise OSError("disco cheio")

    with pytest.raises(OSError, match="disco cheio"):
        await vagas.receber_formulario(SemDisco())  # type: ignore[arg-type]


def test_openapi_documenta_o_formulario(app_teste) -> None:
    for _ in range(2):  # o esquema fica em cache e é complementado a cada leitura
        esquema = app_teste.openapi()
    operacao = esquema["paths"]["/v2/{modelo}/importacoes"]["post"]
    assert operacao["requestBody"] == {
        "required": True,
        "content": {
            "multipart/form-data": {"schema": {"$ref": "#/components/schemas/EnvioDaImportacaoIn"}}
        },
    }
    assert operacao["operationId"] == "criar_importacao_v2_importacoes_post"
    assert {"400", "408", "413", "422", "429"} <= set(operacao["responses"])
    envio = esquema["components"]["schemas"]["EnvioDaImportacaoIn"]
    assert envio["properties"]["arquivo"]["type"] == "string"
    assert set(envio["required"]) == {
        "arquivo",
        "ambiente",
        "emitente_cnpj",
        "emitente_municipio",
        "emitente_simples",
        "emitente_regime_especial",
    }
