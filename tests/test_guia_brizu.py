"""O guia `docs/integrations/brizu.md` executado contra o motor, para não envelhecer.

Todo bloco de código do guia roda, na ordem, contra o app inteiro com PostgreSQL real, o dublê da SEFIN (o mesmo
para todos os pedidos, como a SEFIN é uma só) e a SEFAZ simulada do `/v2`. O comentário antes do bloco diz o que o
guia promete:

- `bash`: o comando do A1 de teste é executado, e a variável da raiz passa a valer;
- `python`: o bloco é executado e o nome que ele define é conferido contra o motor;
- `status=201`: o código HTTP;
- `guarda=nome` (ou `guarda=nome:campo`): guarda `campo` da resposta (padrão: o próprio `nome`) para os blocos
  seguintes, que o usam como `{nome}` no caminho ou no corpo. A `api_key` guardada passa a ser a dos pedidos;
- `espera=campo.sub:valor`: o valor de um campo da resposta JSON (índice numérico em lista); `espera=tipo:...` é o
  `Content-Type`;
- `queda=resposta`: a SEFIN gera a nota e a resposta do envio se perde;
- `queda=rede`: o mesmo, e a consulta que o motor faz em seguida também falha;
- `corpo=nome`: o corpo é o do primeiro bloco que guardou `nome`, com os campos deste por cima.
"""

from __future__ import annotations

import json
import re
import shlex
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from app.core.config import Settings, get_settings
from app.db.models.ops import WebhookDelivery
from app.nfse.adapter import SefinMockAdapter
from app.nfse.errors import ErroSefin, TipoErroFiscal
from app.nfse.resiliencia import registro_padrao
from app.webhooks import service as webhooks
from scripts import gerar_a1_de_teste
from sqlalchemy import select

from tests.test_emissoes_ramos import cabecalho, criar_tenant

GUIA = Path(__file__).resolve().parent.parent / "docs" / "integrations" / "brizu.md"
_BLOCO = re.compile(
    r"<!-- exemplo: (?P<regras>[^>]*?) -->\n```(?P<lingua>\w+)\n(?P<corpo>.*?)\n```", re.DOTALL
)


def exemplos(texto: str) -> list[dict[str, Any]]:
    """Os blocos do guia, com o que cada um promete."""
    saida: list[dict[str, Any]] = []
    for achado in _BLOCO.finditer(texto):
        if achado["lingua"] == "bash":
            saida.append({"comando": achado["corpo"]})
            continue
        if achado["lingua"] == "python":
            saida.append({"python": achado["corpo"]})
            continue
        regras = achado["regras"].split()
        cabeca, _, corpo = achado["corpo"].partition("\n\n")
        linhas = cabeca.strip().splitlines()
        metodo, caminho = linhas[0].split(" ", 1)
        opcoes = dict(r.split("=", 1) for r in regras if not r.startswith(("guarda=", "espera=")))
        saida.append(
            {
                "metodo": metodo,
                "caminho": caminho.strip(),
                "cabecalhos": dict(linha.split(": ", 1) for linha in linhas[1:]),
                "corpo": corpo.strip() or None,
                "status": int(opcoes["status"]),
                "queda": opcoes.get("queda"),
                "base": opcoes.get("corpo"),
                "guarda": [r[7:] for r in regras if r.startswith("guarda=")],
                "espera": [r[7:] for r in regras if r.startswith("espera=")],
            }
        )
    return saida


def _campo(resposta: Any, caminho: str) -> Any:
    for parte in caminho.split("."):
        resposta = resposta[int(parte) if isinstance(resposta, list) else parte]
    return resposta


def _preencher(texto: str, guardados: dict[str, str]) -> str:
    for nome, valor in guardados.items():
        texto = texto.replace(f"{{{nome}}}", valor)
    return texto


def _rodar(bloco: str, pasta: Path, monkeypatch) -> None:
    """As duas linhas de `bash` do guia: o comando que gera o A1 e a variável com a raiz dele."""
    comando, variavel = bloco.splitlines()
    argumentos = shlex.split(comando)
    assert argumentos[:3] == ["python", "-m", "scripts.gerar_a1_de_teste"], comando
    saida = argumentos[-1]
    assert gerar_a1_de_teste.main([*argumentos[3:-1], str(pasta / saida)]) == 0
    assert variavel == f'export CERTIFICADO_RAIZES_SINTETICAS_PEM="$(cat {saida}/raiz.pem)"'
    raiz = (pasta / saida / "raiz.pem").read_text("ascii")
    monkeypatch.setenv("CERTIFICADO_RAIZES_SINTETICAS_PEM", raiz)
    get_settings.cache_clear()


@pytest.fixture
def sefin(monkeypatch) -> SefinMockAdapter:
    duble = SefinMockAdapter()
    for alvo in (
        "app.api.v1.emissoes.SefinMockAdapter",
        "app.api.v1.emissoes_substituicao.SefinMockAdapter",
        "app.nfse.factory.SefinMockAdapter",
    ):
        monkeypatch.setattr(alvo, lambda *_a, **_k: duble)
    return duble


def _derrubar(sefin: SefinMockAdapter, monkeypatch, queda: str) -> None:
    """Só o próximo envio: a SEFIN gera a nota e a resposta não chega. Em `rede`, a consulta seguinte também não.

    Em `recusa`, a SEFIN responde que não: nada é gerado."""

    def uma_vez(nome: str, antes: bool) -> None:
        original = getattr(sefin, nome)

        def falhar(argumento: Any) -> Any:
            if antes:
                original(argumento)
            monkeypatch.setattr(sefin, nome, original)
            raise ErroSefin(TipoErroFiscal.AMBIGUO, "a conexão caiu antes da resposta")

        monkeypatch.setattr(sefin, nome, falhar)

    if queda == "recusa":
        sefin.falhar_emissao = ErroSefin(TipoErroFiscal.REJEICAO, "recusada")
        emitir = sefin.emitir

        def recusar(dps: bytes) -> Any:
            monkeypatch.setattr(sefin, "emitir", emitir)
            try:
                return emitir(dps)
            finally:
                sefin.falhar_emissao = None

        monkeypatch.setattr(sefin, "emitir", recusar)
        return
    uma_vez("emitir", antes=True)
    if queda == "rede":
        uma_vez("consultar_dps", antes=False)


@pytest.fixture
async def brizu(cliente, app_teste, sefin, monkeypatch) -> dict[str, Any]:
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    registro_padrao.resetar()

    async def endereco_publico(_host: str) -> list[str]:
        return ["93.184.216.34"]

    monkeypatch.setattr(webhooks, "resolver_nome", endereco_publico)
    # A operação da instalação cria a conta; o resto está no guia.
    dados = await criar_tenant(cliente, "guia-brizu")
    yield dados
    app_teste.dependency_overrides.clear()
    get_settings.cache_clear()


def test_todo_bloco_de_codigo_do_guia_e_executado() -> None:
    texto = GUIA.read_text(encoding="utf-8")

    assert len(exemplos(texto)) == len(re.findall(r"^```\w+$", texto, re.MULTILINE))
    rotas = {(e["metodo"], e["caminho"]) for e in exemplos(texto) if "metodo" in e}
    assert {
        ("POST", "/v1/emissoes"),
        ("POST", "/v1/integracoes/brizu/atendimentos"),
        ("POST", "/v1/tributario/venda/calcular"),
        ("POST", "/v2/nfce/documentos"),
        ("POST", "/v2/nfe/documentos"),
        ("POST", "/v1/emissoes/{invoice_id}/substituicao"),
        ("POST", "/v1/emissoes/{substituta_id}/cancelamento"),
        ("POST", "/v2/nfce/documentos/{nfce}/eventos"),
        ("POST", "/v2/nfe/documentos/{nfe}/eventos"),
    } <= rotas


async def _entregas(sessao_db) -> list[tuple[dict[str, str], bytes]]:
    """O que chegaria à URL do Brizu: cabeçalhos e corpo de cada aviso, assinados pelo motor."""
    recebidos: list[tuple[dict[str, str], bytes]] = []

    def receber(pedido: httpx.Request) -> httpx.Response:
        recebidos.append((dict(pedido.headers), pedido.content))
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(receber)) as destino:
        for entrega in (await sessao_db.scalars(select(WebhookDelivery))).all():
            await webhooks.entregar(sessao_db, entrega, cliente=destino)
    return recebidos


async def _a_nota_com_os_impostos_calculados(
    cliente, chave: dict[str, str], nfce: dict[str, Any], calculado: dict[str, Any], juntar: Any
) -> None:
    """A NFC-e do guia sem imposto nenhum, mais a resposta do cálculo, é a mesma nota e sai autorizada."""
    de_imposto = {"ICMS", "PIS", "COFINS", "vProd_cents", "indTot"}
    crua = {k: v for k, v in nfce.items() if k not in ("total", "calculo")} | {
        "referencia": "c" * 32,
        "itens": [{k: v for k, v in i.items() if k not in de_imposto} for i in nfce["itens"]],
    }
    pronta = juntar(crua, calculado)
    assert pronta["itens"] == nfce["itens"]
    assert nfce["total"].items() <= pronta["total"].items()
    resposta = await cliente.post(
        "/v2/nfce/documentos",
        json=pronta,
        headers={**chave, "Idempotency-Key": pronta["referencia"]},
    )
    assert (resposta.status_code, resposta.json().get("estado")) == (201, "autorizado"), (
        resposta.text
    )


async def test_os_exemplos_do_guia_rodam_contra_o_motor(
    cliente, brizu, sefin, sessao_db, monkeypatch, tmp_path
) -> None:
    texto = GUIA.read_text(encoding="utf-8")
    guardados: dict[str, str] = {}
    bases: dict[str, dict[str, Any]] = {}
    funcoes: dict[str, Any] = {}
    calculados: list[dict[str, Any]] = []
    chave = cabecalho(brizu)

    for numero, exemplo in enumerate(exemplos(texto), start=1):
        if "comando" in exemplo:
            _rodar(exemplo["comando"], tmp_path, monkeypatch)
            continue
        if "python" in exemplo:
            exec(exemplo["python"], funcoes)  # o código é o do guia versionado
            continue
        rotulo = f"exemplo {numero} ({exemplo['metodo']} {exemplo['caminho']})"
        corpo = exemplo["corpo"] and json.loads(_preencher(exemplo["corpo"], guardados))
        if exemplo["base"]:
            corpo = {**bases[exemplo["base"]], **corpo}
        envio: dict[str, Any] = {"json": corpo}
        cabecalhos = dict(exemplo["cabecalhos"])
        if cabecalhos.get("Content-Type") == "multipart/form-data":
            del cabecalhos["Content-Type"]
            arquivo = tmp_path / corpo.pop("arquivo").removeprefix("@")
            pfx = (arquivo.name, arquivo.read_bytes(), "application/x-pkcs12")
            guardados["senha_do_certificado"] = (arquivo.parent / "senha.txt").read_text("ascii")
            corpo["senha"] = guardados["senha_do_certificado"]
            envio = {"data": corpo, "files": {"arquivo": pfx}}
        if exemplo["queda"]:
            _derrubar(sefin, monkeypatch, exemplo["queda"])
        resposta = await cliente.request(
            exemplo["metodo"],
            _preencher(exemplo["caminho"], guardados),
            headers={**chave, **cabecalhos},
            **envio,
        )

        assert resposta.status_code == exemplo["status"], f"{rotulo}: {resposta.text}"
        tipo = resposta.headers.get("content-type", "").split(";")[0]
        dados = resposta.json() if tipo.endswith("json") else {"tipo": tipo}
        for espera in exemplo["espera"]:
            campo, valor = espera.split(":", 1)
            assert str(_campo(dados, campo)).lower() == _preencher(valor, guardados).lower(), (
                f"{rotulo}: {campo} em {dados}"
            )
        if exemplo["caminho"] == "/v1/tributario/venda/calcular":
            calculados.append(dados)
        for guarda in exemplo["guarda"]:
            nome, _, campo = guarda.partition(":")
            guardados[nome] = str(_campo(dados, campo or nome))
            if isinstance(corpo, dict):
                bases.setdefault(nome, corpo)
            if nome == "api_key":
                chave = {"X-API-Key": guardados[nome]}

    # A função de referência do guia dá as referências que os blocos usam.
    assert funcoes["referencia"]("ag-9876") == guardados["nfce"]
    assert funcoes["referencia"]("ag-9877") == guardados["nfe"]

    avisos = await _entregas(sessao_db)
    await _a_nota_com_os_impostos_calculados(
        cliente, chave, bases["nfce"], calculados[0], funcoes["com_tributos"]
    )
    # A tabela de avisos do guia é exatamente o que este percurso entrega, com os campos que ela cita.
    linhas = re.findall(r"^\| `([a-z]+\.[a-z_]+)` \|.*\| (.+) \|$", texto, re.MULTILINE)
    prometidos = {evento: set(re.findall(r"`([a-z_]+)`", campos)) for evento, campos in linhas}
    assert {c["webhook-event"] for c, _ in avisos} == set(prometidos)
    for cabecalhos_do_aviso, corpo_do_aviso in avisos:
        evento = cabecalhos_do_aviso["webhook-event"]
        recebido = json.loads(corpo_do_aviso)
        recebido = recebido.get("data", recebido.get("dados", recebido))
        assert prometidos[evento] <= set(recebido), f"{evento}: {json.loads(corpo_do_aviso)}"
    verificar, segredo = funcoes["verificar_webhook"], guardados["segredo"]
    for cabecalhos_do_aviso, corpo_do_aviso in avisos:
        assert verificar(segredo, cabecalhos_do_aviso, corpo_do_aviso)
    primeiro, bruto = avisos[0]
    # O verificador da página de webhooks confere os mesmos avisos.
    pagina = (GUIA.parent.parent / "WEBHOOKS.md").read_text(encoding="utf-8")
    geral: dict[str, Any] = {}
    exec(re.findall(r"^```python\n(.*?)^```", pagina, re.MULTILINE | re.DOTALL)[0], geral)
    assert geral["confere"](segredo, bruto, primeiro)
    assert not verificar(segredo, primeiro, bruto + b" ")
    assert not verificar("outro-segredo", primeiro, bruto)
    assert not verificar(segredo, {}, bruto)
    depois = time.time() + 301
    monkeypatch.setattr(time, "time", lambda: depois)
    assert not verificar(segredo, primeiro, bruto)
