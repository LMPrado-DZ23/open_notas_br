"""Carga com várias instâncias da API e do worker contra PostgreSQL e Redis locais e autorizador simulado.

Sobe `--apps` processos uvicorn e `--workers` processos ARQ, todos no mesmo banco e no mesmo Redis, e dispara
emissões de NFS-e nacional (`POST /v1/emissoes`, adaptador `mock`: o dublê oficial do projeto, que nunca abre rede) e de
NF-e (`POST /v1/nfe/emitir`, transporte trocado por um autorizador falso no próprio processo), repartidas entre as
instâncias e todas na **mesma série** de cada empresa. O autorizador falso demora `--latencia-ms` por nota nos dois
documentos e, na NF-e, deixa sem resposta um número a cada `--queda-a-cada` (queda depois do envio). Mede p50, p95 e
p99 de:

- **emissao** (NFS-e) e **emissao_nfe**: do `POST` até a resposta;
- **consulta**: `GET /v1/emissoes/{id}` logo depois, em outra instância;
- **webhook**: da resposta da emissão até o aviso `nfse.autorizada` chegar ao receptor local. Inclui a espera do
  cron de entrega do worker (a cada 15 s), que é o que o integrador sente.

E prova, no banco, depois da carga:

- **zero número duplicado**: o número de cada documento assinado é único por empresa e série, na NFS-e e na NF-e.
  A conta é feita duas vezes: em Python sobre os documentos e em SQL puro no banco (`CONSULTAS`);
- **autorizada é a que tem estado e prova**: fatura `authorized` com protocolo ou XML autorizado gravado; XML assinado
  sozinho não conta, e o documento assim aparece em `nao_autorizados` com a situação real;
- **zero lacuna sem explicação**: todo número de `1` até o último reservado tem NFS-e autorizada, documento ou evento
  (erro local, timeout ambíguo, rejeição) **daquele número**; qualquer outro buraco reprova;
- **idempotência entre instâncias**: uma parte dos pedidos é repetida com a mesma `Idempotency-Key` em outra
  instância ao mesmo tempo; cada chave tem um documento só;
- **cada aviso entregue uma vez** ao receptor.

Nunca fala com SEFAZ, SEFIN nem prefeitura: recusa rodar com `NFSE_ADAPTER` diferente de `mock`, com
`ENVIRONMENT=production` ou com banco ou Redis fora da máquina local. O banco usado é o de **teste**
(`tests.suporte`), limpo antes.

Três desvios do código de produção, e só nos processos desta carga: o autorizador falso, acima; a cota de emissão por
minuto, com teto alto (a padrão recusaria a própria carga com 429); e o receptor de webhook escuta em `127.0.0.1`,
que a proteção de SSRF recusa (e deve recusar). Os processos sobem com a validação do destino trocada por uma que
aceita **só** a URL exata do receptor; qualquer outro destino continua validado pela regra normal.

Uso (versão longa, manual, com a máquina livre):

    python -m scripts.carga_multi_instancia --apps 3 --workers 2 --emissoes 2000 --concorrencia 32 \\
        --relatorio docs/CARGA.md

A versão curta roda na suíte (`tests/test_carga_multi_instancia.py`).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import re
import socket
import statistics
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

RAIZ = Path(__file__).resolve().parents[1]
HOSTS_LOCAIS = {"127.0.0.1", "localhost", "::1"}
VARIAVEL_RECEPTOR = "CARGA_RECEPTOR_URL"
VARIAVEL_LATENCIA = "CARGA_LATENCIA_MS"
VARIAVEL_QUEDA = "CARGA_QUEDA_A_CADA"
COTA_DA_CARGA = 1_000_000
#: Repetições de um 409 `retryable` antes de contar o erro: servidor que o devolve sempre não pendura a carga.
TENTATIVAS_409 = 50
URL_NFE = "https://homologacao.sefaz.invalida/nfe/ws"

#: Conferência em SQL puro, independente do código do projeto. Toda consulta devolve uma linha por problema.
CONSULTAS: dict[str, str] = {
    "nfe_numero_repetido": """
SELECT tenant_id, substr(chave, 7, 14) AS emitente, ambiente, serie, numero, count(*) FROM fiscal_documents
 WHERE tipo_documento = 'nfe' GROUP BY 1, 2, 3, 4, 5 HAVING count(*) > 1""",
    "nfe_numero_diferente_do_da_chave": """
SELECT chave, numero FROM fiscal_documents
 WHERE tipo_documento = 'nfe' AND substr(chave, 26, 9)::bigint <> numero::bigint""",
    "nfe_numero_sem_documento": """
SELECT n.tenant_id, n.serie, g.numero FROM numeracao_identidade n
 CROSS JOIN LATERAL generate_series(1, n.proximo_numero - 1) AS g(numero)
  LEFT JOIN fiscal_documents d ON d.tenant_id = n.tenant_id AND d.tipo_documento = 'nfe'
       AND d.serie = n.serie::text AND d.numero = g.numero::text AND substr(d.chave, 7, 14) = n.cnpj_emitente
       AND d.ambiente = CASE n.ambiente WHEN '1' THEN 'producao' ELSE 'homologacao' END
 WHERE n.modelo = 55 AND d.id IS NULL""",
    "nfse_numero_repetido": """
SELECT tenant_id, substring(xml_assinado from '<nDPS>([0-9]+)</nDPS>') AS ndps, count(*) FROM fiscal_documents
 WHERE tipo_documento = 'nfse' AND xml_assinado IS NOT NULL GROUP BY 1, 2 HAVING count(*) > 1""",
    "nfse_numero_sem_documento_nem_evento": """
SELECT c.tenant_id, g.numero FROM tenant_fiscal_configs c
 CROSS JOIN LATERAL generate_series(1, c.proximo_numero_dps - 1) AS g(numero)
 WHERE NOT EXISTS (SELECT 1 FROM fiscal_documents d WHERE d.tenant_id = c.tenant_id AND d.tipo_documento = 'nfse'
                      AND substring(d.xml_assinado from '<nDPS>([0-9]+)</nDPS>')::bigint = g.numero)
   AND NOT EXISTS (SELECT 1 FROM invoice_events e WHERE e.tenant_id = c.tenant_id
                      AND e.requisicao->>'numero_dps' = g.numero::text)""",
}
MUNICIPIO = "5200258"


# --------------------------------------------------------------------------------------------------------------
# Processos filhos: API e worker com a validação de destino aceitando só o receptor da carga.
# --------------------------------------------------------------------------------------------------------------
def _liberar_so_o_receptor() -> None:
    from app.webhooks import service

    receptor = os.environ[VARIAVEL_RECEPTOR]
    na_url, na_rede = service.validar_destino, service._enderecos_validados

    # Os dois pontos da entrega: o que está escrito na URL e, depois, para onde ela conecta.
    def destino(url: str) -> str:
        return url if url == receptor else na_url(url)

    async def enderecos(url: str) -> list[str]:
        return ["127.0.0.1"] if url == receptor else await na_rede(url)

    service.validar_destino = destino
    service._enderecos_validados = enderecos


def _lcr_sem_rede() -> None:
    """Nenhum processo da carga baixa LCR: responde como rede fora do ar, o mesmo dublê da suíte."""
    import httpx
    from app.certificates import revogacao

    async def sem_rede(pedido: Any) -> Any:
        raise httpx.ConnectError(f"carga sem rede: {pedido.url}")

    revogacao.transporte = sem_rede


class AutorizadorFalso:
    """Transporte da NF-e sem rede: espera a latência e autoriza a chave recebida, ou cai depois de "receber"."""

    def __init__(self, *, latencia_s: float, queda_a_cada: int) -> None:
        self._latencia_s = latencia_s
        self._queda_a_cada = queda_a_cada

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        from tests.nfe_comum import autorizar_enviado

        await asyncio.sleep(self._latencia_s)
        achado = re.search(rb"<nNF>([0-9]+)</nNF>", corpo)
        if self._queda_a_cada and achado and int(achado.group(1)) % self._queda_a_cada == 0:
            raise TimeoutError("queda simulada depois do envio")
        return await autorizar_enviado(url=url, corpo=corpo, timeout_s=timeout_s)


def _nfse_com_latencia(latencia_s: float) -> None:
    """O dublê da SEFIN responde na hora; aqui ele demora como um autorizador (a chamada já roda em thread)."""
    from app.nfse.adapter import SefinMockAdapter

    original = SefinMockAdapter.emitir

    def emitir(self: Any, dps_assinada: bytes) -> Any:
        time.sleep(latencia_s)
        return original(self, dps_assinada)

    SefinMockAdapter.emitir = emitir


def _servir_api(porta: int) -> None:
    import uvicorn

    _liberar_so_o_receptor()
    _lcr_sem_rede()
    from app.api.v1 import nfe_emissao
    from app.core.cota_emissao import EmissaoCota
    from app.core.ratelimit import ArmazenamentoRedis
    from app.main import criar_app

    latencia_s = float(os.environ[VARIAVEL_LATENCIA]) / 1000
    falso = AutorizadorFalso(latencia_s=latencia_s, queda_a_cada=int(os.environ[VARIAVEL_QUEDA]))
    _nfse_com_latencia(latencia_s)
    aplicacao = criar_app()
    aplicacao.dependency_overrides[nfe_emissao.obter_transporte] = lambda: falso
    # A cota padrão (por minuto e empresa) recusaria a carga com 429; o contador no Redis continua valendo, com outro teto.
    cota = EmissaoCota.padrao(limite=COTA_DA_CARGA, armazenamento=ArmazenamentoRedis())
    aplicacao.dependency_overrides[nfe_emissao.obter_cota] = lambda: cota
    uvicorn.run(aplicacao, host="127.0.0.1", port=porta, log_level="warning")


def _servir_worker() -> None:
    from arq import run_worker

    _liberar_so_o_receptor()
    _lcr_sem_rede()
    from app.worker.main import WorkerSettings

    run_worker(WorkerSettings)


# --------------------------------------------------------------------------------------------------------------
# Receptor de webhook (no processo do orquestrador).
# --------------------------------------------------------------------------------------------------------------
@dataclass
class Receptor:
    recebidos: list[dict[str, Any]] = field(default_factory=list)
    trava: threading.Lock = field(default_factory=threading.Lock)

    def iniciar(self) -> tuple[ThreadingHTTPServer, str]:
        receptor = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                corpo = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                with receptor.trava:
                    receptor.recebidos.append(
                        {
                            "instante": time.monotonic(),
                            "entrega": self.headers.get("X-Notasbr-Delivery", ""),
                            "evento": self.headers.get("X-Notasbr-Event", ""),
                            "payload": json.loads(corpo or b"{}"),
                        }
                    )
                self.send_response(204)
                self.end_headers()

            def log_message(self, *_args: object) -> None:
                return

        servidor = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=servidor.serve_forever, daemon=True).start()
        return servidor, f"http://127.0.0.1:{servidor.server_address[1]}/aviso"


# --------------------------------------------------------------------------------------------------------------
# Orquestração.
# --------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Parametros:
    apps: int = 2
    workers: int = 2
    emissoes: int = 40
    concorrencia: int = 8
    empresas: int = 2
    #: Fração das emissões repetidas com a mesma `Idempotency-Key` em outra instância, ao mesmo tempo.
    repeticao: float = 0.25
    #: Teto para todos os avisos chegarem (o cron de entrega roda a cada 15 s).
    espera_webhook_s: float = 120.0
    #: NF-e emitidas além das NFS-e, na mesma série 1 de cada empresa.
    emissoes_nfe: int = 0
    latencia_ms: float = 0.0
    #: Na NF-e, um número a cada N fica sem resposta do autorizador (0: nenhum).
    queda_a_cada: int = 0


def recusar_ambiente_inseguro(ambiente: dict[str, str]) -> None:
    """Aborta se a carga puder sair da máquina ou tocar autorizador real."""
    if ambiente.get("NFSE_ADAPTER", "") != "mock":
        raise SystemExit("carga só roda com NFSE_ADAPTER=mock (autorizador simulado)")
    if ambiente.get("ENVIRONMENT", "") == "production":
        raise SystemExit("carga não roda com ENVIRONMENT=production")
    for variavel in ("TEST_DATABASE_URL", "REDIS_URL"):
        host = urlsplit(ambiente.get(variavel, "")).hostname
        if host not in HOSTS_LOCAIS:
            raise SystemExit(f"{variavel} precisa apontar para a máquina local (achei {host!r})")


def _porta_livre() -> int:
    with socket.socket() as sonda:
        sonda.bind(("127.0.0.1", 0))
        return int(sonda.getsockname()[1])


def percentis(valores: list[float]) -> dict[str, float | int]:
    """p50, p95 e p99 em milissegundos (método inclusivo), com a contagem."""
    if not valores:
        return {"n": 0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0}
    if len(valores) == 1:
        unico = round(valores[0] * 1000, 1)
        return {"n": 1, "p50_ms": unico, "p95_ms": unico, "p99_ms": unico}
    cortes = statistics.quantiles(valores, n=100, method="inclusive")
    return {
        "n": len(valores),
        "p50_ms": round(cortes[49] * 1000, 1),
        "p95_ms": round(cortes[94] * 1000, 1),
        "p99_ms": round(cortes[98] * 1000, 1),
    }


async def _esperar_api(url: str, processo: subprocess.Popen[bytes], prazo_s: float = 120) -> None:
    import httpx

    limite = time.monotonic() + prazo_s
    async with httpx.AsyncClient(timeout=2) as cliente:
        while True:
            if processo.poll() is not None:
                raise RuntimeError(
                    f"instância {url} terminou ao subir (código {processo.returncode})"
                )
            try:
                if (await cliente.get(f"{url}/health/live")).status_code == 200:
                    return
            except httpx.TransportError:
                pass
            if time.monotonic() > limite:
                raise RuntimeError(f"instância {url} não respondeu em {prazo_s:.0f} s")
            await asyncio.sleep(0.2)


async def _preparar_empresa(cliente: Any, url: str, receptor: str, indice: int) -> dict[str, str]:
    from tests.test_fase2_certificado import SENHA, gerar_pfx

    slug = f"carga-{indice}-{uuid.uuid4().hex[:6]}"
    criado = await cliente.post(f"{url}/v1/tenants", json={"slug": slug, "nome": f"Carga {indice}"})
    criado.raise_for_status()
    dados = criado.json()
    cabecalho = {"X-API-Key": dados["api_key"]}
    passos = [
        await cliente.put(
            f"{url}/v1/me/config-fiscal",
            json={
                "municipio_ibge": MUNICIPIO,
                "uf": "GO",
                "ambiente": "homologacao",
                "codigo_tributacao_nacional": "010501",
                "serie_dps": "1",
                "aliquota_iss": 0.05,
                "simples_nacional": False,
                "regime_inicio": "2020-01-01",
                "regime_tributario": 3,
            },
            headers=cabecalho,
        ),
        await cliente.post(
            f"{url}/v1/me/certificados",
            files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
            data={"senha": SENHA.decode(), "apelido": "a1"},
            headers=cabecalho,
        ),
        await cliente.post(f"{url}/v1/me/webhook", json={"url": receptor}, headers=cabecalho),
        # A NF-e só transmite com escopo explícito, e o escopo se define na rotação da chave.
        await cliente.post(
            f"{url}/v1/me/rotacionar-chave",
            json={"escopos": ["leitura", "emissao"]},
            headers=cabecalho,
        ),
    ]
    for passo in passos:
        passo.raise_for_status()
    return {"id": dados["id"], "chave": passos[-1].json()["api_key"]}


async def _cadastrar_endpoint_da_nfe() -> None:
    """Uma linha de `webservices_sefaz` com host inválido: o que escapasse do autorizador falso não iria a lugar nenhum."""
    from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from tests import suporte

    motor = create_async_engine(suporte.url_teste(), hide_parameters=True)
    try:
        async with AsyncSession(motor) as sessao:
            sessao.add(
                WebserviceSefaz(
                    uf="GO",
                    ambiente="2",
                    servico=ServicoSefaz.NFE_AUTORIZACAO,
                    url=URL_NFE,
                    versao_soap="1.2",
                    versao_layout="4.00",
                    fonte_url="https://www.nfe.fazenda.gov.br/portal/",
                )
            )
            await sessao.commit()
    finally:
        await motor.dispose()


@dataclass
class Medicao:
    emissao: list[float] = field(default_factory=list)
    emissao_nfe: list[float] = field(default_factory=list)
    consulta: list[float] = field(default_factory=list)
    webhook: list[float] = field(default_factory=list)
    respondidas: dict[str, float] = field(
        default_factory=dict
    )  # invoice_id -> instante da resposta
    por_chave: dict[tuple[str, str], set[str]] = field(default_factory=lambda: defaultdict(set))
    chaves_nfe: dict[tuple[str, str], set[str]] = field(default_factory=lambda: defaultdict(set))
    quedas_nfe: int = 0
    erros: Counter[str] = field(default_factory=Counter)


async def repetir_se_ocupada(resposta: Any, duracao: float, repetir: Any) -> tuple[Any, float]:
    """Repete o pedido enquanto a resposta for 409 `retryable`, no máximo `TENTATIVAS_409` vezes.

    Esgotadas, devolve o 409: o chamador o conta como erro em vez de esperar para sempre.
    """
    for _ in range(TENTATIVAS_409):
        if not (resposta.status_code == 409 and resposta.json().get("retryable")):
            break
        await asyncio.sleep(0.2)
        resposta, duracao = await repetir()
    return resposta, duracao


async def _disparar(
    parametros: Parametros, urls: list[str], empresas: list[dict[str, str]], medicao: Medicao
) -> None:
    import httpx
    from tests.test_nfe_emissao_servico import PEDIDO

    # NFS-e e NF-e intercaladas, para as duas séries disputarem banco e processo ao mesmo tempo.
    pedidos = [(i / max(parametros.emissoes, 1), i, "nfse") for i in range(parametros.emissoes)]
    pedidos += [
        (i / max(parametros.emissoes_nfe, 1), i, "nfe") for i in range(parametros.emissoes_nfe)
    ]
    fila: asyncio.Queue[tuple[int, str]] = asyncio.Queue()
    for _, indice, documento in sorted(pedidos):
        fila.put_nowait((indice, documento))
    repetir_a_cada = round(1 / parametros.repeticao) if parametros.repeticao > 0 else 0

    async def emitir(cliente: httpx.AsyncClient, url: str, empresa: dict[str, str], chave: str):
        inicio = time.monotonic()
        resposta = await cliente.post(
            f"{url}/v1/emissoes",
            json={
                "valor": "10.00",
                "descricao": "Servico da carga multi-instancia",
                "data_competencia": "2026-11-28",
                "municipio_ibge": MUNICIPIO,
            },
            headers={"X-API-Key": empresa["chave"], "Idempotency-Key": chave},
        )
        return resposta, time.monotonic() - inicio

    async def emitir_nfe(cliente: httpx.AsyncClient, url: str, empresa: dict[str, str], chave: str):
        inicio = time.monotonic()
        resposta = await cliente.post(
            f"{url}/v1/nfe/emitir",
            json=PEDIDO,
            headers={"X-API-Key": empresa["chave"], "Idempotency-Key": chave},
        )
        return resposta, time.monotonic() - inicio

    async def conduzir_nfe(
        cliente: httpx.AsyncClient, indice: int, numero: int, empresa: dict[str, str]
    ) -> None:
        chave = f"carga-nfe-{uuid.uuid4().hex}"
        url = urls[(indice + numero) % len(urls)]
        simultaneos = [emitir_nfe(cliente, url, empresa, chave)]
        if repetir_a_cada and indice % repetir_a_cada == 0 and len(urls) > 1:
            outra = urls[(indice + numero + 1) % len(urls)]
            simultaneos.append(emitir_nfe(cliente, outra, empresa, chave))
        caiu = False
        for resposta, duracao in await asyncio.gather(*simultaneos):
            resposta, duracao = await repetir_se_ocupada(
                resposta, duracao, partial(emitir_nfe, cliente, url, empresa, chave)
            )
            if resposta.status_code == 504 and parametros.queda_a_cada:
                caiu = True
                continue
            if resposta.status_code not in (200, 201) or not resposta.json()["autorizada"]:
                medicao.erros[f"emissao_nfe {resposta.status_code}"] += 1
                continue
            medicao.emissao_nfe.append(duracao)
            medicao.chaves_nfe[(empresa["id"], chave)].add(resposta.json()["chave"])
        # A repetição que chega com o original ainda na rede também recebe 504 (tentativa sem desfecho): só é queda se
        # nenhum dos dois pedidos trouxe a autorização.
        medicao.quedas_nfe += caiu and (empresa["id"], chave) not in medicao.chaves_nfe

    async def trabalhador(numero: int) -> None:
        async with httpx.AsyncClient(timeout=120) as cliente:
            while not fila.empty():
                indice, documento = fila.get_nowait()
                empresa = empresas[indice % len(empresas)]
                if documento == "nfe":
                    await conduzir_nfe(cliente, indice, numero, empresa)
                    continue
                url = urls[(indice + numero) % len(urls)]
                chave = f"carga-{uuid.uuid4().hex}"
                pedidos = [emitir(cliente, url, empresa, chave)]
                if repetir_a_cada and indice % repetir_a_cada == 0 and len(urls) > 1:
                    pedidos.append(
                        emitir(cliente, urls[(indice + numero + 1) % len(urls)], empresa, chave)
                    )
                for resposta, duracao in await asyncio.gather(*pedidos):
                    # Trava ocupada pela repetição na outra instância: o cliente repete, como manda o contrato.
                    resposta, duracao = await repetir_se_ocupada(
                        resposta, duracao, partial(emitir, cliente, url, empresa, chave)
                    )
                    if resposta.status_code not in (200, 201):
                        medicao.erros[f"emissao {resposta.status_code}"] += 1
                        continue
                    corpo = resposta.json()
                    medicao.emissao.append(duracao)
                    medicao.por_chave[(empresa["id"], chave)].add(corpo["invoice_id"])
                    medicao.respondidas.setdefault(corpo["invoice_id"], time.monotonic())
                outra = urls[(indice + numero + 1) % len(urls)]
                for invoice_id in medicao.por_chave[(empresa["id"], chave)]:
                    inicio = time.monotonic()
                    consulta = await cliente.get(
                        f"{outra}/v1/emissoes/{invoice_id}", headers={"X-API-Key": empresa["chave"]}
                    )
                    if consulta.status_code != 200:
                        medicao.erros[f"consulta {consulta.status_code}"] += 1
                        continue
                    medicao.consulta.append(time.monotonic() - inicio)

    await asyncio.gather(*(trabalhador(n) for n in range(parametros.concorrencia)))


@dataclass(frozen=True, slots=True)
class DocumentoDaCarga:
    """Documento com XML assinado: o número da DPS, a situação da fatura e se há prova de autorização gravada."""

    numero: int
    situacao: str
    prova: bool


@dataclass(frozen=True, slots=True)
class EventoDaCarga:
    """Evento que gasta número sem autorizar (erro local, timeout ambíguo, rejeição) e o número a que se refere."""

    tipo: str
    numero: int | None


def numero_do_evento(requisicao: dict[str, Any] | None) -> int | None:
    """Número da DPS de um evento: `numero_dps` (rota nacional) ou o número do RPS (rota municipal). Sem ele, `None`."""
    if not isinstance(requisicao, dict):
        return None
    bruto: Any = requisicao.get("numero_dps")
    if bruto is None:
        rps = requisicao.get("rps")
        bruto = rps.get("numero") if isinstance(rps, dict) else None
    try:
        return int(bruto)
    except (TypeError, ValueError):
        return None


def conferir_numeracao(
    documentos: list[DocumentoDaCarga], eventos: list[EventoDaCarga], *, proximo: int
) -> dict[str, Any]:
    """Duplicados, autorizadas, não autorizadas e a explicação de cada lacuna da série `1 .. proximo - 1`.

    Autorizada é a fatura em `authorized` **com** prova de autorização gravada; XML assinado sozinho não conta. O resto
    aparece em `nao_autorizados` com a situação real. Lacuna é número sem autorizada; só tem explicação se um documento
    ou um evento **daquele número** a dá. Evento sem número (ou de outro) não explica nada, e `authorized` sem prova
    também não: a lacuna dele fica sem explicação.
    """
    contagem = Counter(d.numero for d in documentos)
    autorizadas = {d.numero for d in documentos if d.situacao == "authorized" and d.prova}
    nao_autorizados = [
        {"nDPS": d.numero, "situacao": d.situacao, "prova": d.prova}
        for d in sorted(documentos, key=lambda d: d.numero)
        if not (d.situacao == "authorized" and d.prova)
    ]
    # `authorized` sem prova não é autorização: não explica a lacuna, fica à vista como sem explicação.
    por_documento = {
        d.numero: f"documento {d.situacao}"
        for d in documentos
        if not (d.situacao == "authorized" and not d.prova)
    }
    por_evento: dict[int, str] = {}
    for evento in eventos:
        if evento.numero is not None:
            por_evento.setdefault(evento.numero, f"evento {evento.tipo}")
    explicadas: list[dict[str, Any]] = []
    sem_explicacao: list[dict[str, Any]] = []
    for numero in range(1, proximo):
        if numero in autorizadas:
            continue
        dono = por_documento.get(numero) or por_evento.get(numero)
        if dono is None:
            sem_explicacao.append({"nDPS": numero})
        else:
            explicadas.append({"nDPS": numero, "por": dono})
    return {
        "duplicados": [{"nDPS": n} for n, vezes in sorted(contagem.items()) if vezes > 1],
        "autorizadas": len(autorizadas),
        "ultimo_reservado": proximo - 1,
        "nao_autorizados": nao_autorizados,
        "lacunas_explicadas": explicadas,
        "lacunas_sem_explicacao": sem_explicacao,
    }


async def _conferir_nfe(sessao: Any, tenant_id: str) -> dict[str, Any]:
    """A mesma conferência na série 1 da NF-e. Todo número tem documento: ele é gravado antes de a rede ser chamada."""
    from app.db.models import FiscalDocument, Invoice
    from app.db.models.enums import TipoDocumento
    from app.nfe import numeracao
    from app.nfe.reconciliacao import tem_autorizacao
    from sqlalchemy import select

    linhas = (
        await sessao.execute(
            select(FiscalDocument, Invoice.status)
            .join(Invoice, Invoice.id == FiscalDocument.invoice_id)
            .where(
                FiscalDocument.tenant_id == tenant_id,
                FiscalDocument.tipo_documento == TipoDocumento.NFE,
            )
        )
    ).all()
    documentos = [
        DocumentoDaCarga(
            numero=int(documento.numero or 0),
            situacao=str(status.value),
            prova=tem_autorizacao(documento),
        )
        for documento, status in linhas
    ]
    proximo = await numeracao.proximo(
        sessao, uuid.UUID(tenant_id), emitente="11222333000181", ambiente="2"
    )
    return conferir_numeracao(documentos, [], proximo=proximo)


async def _conferir_banco(empresas: list[dict[str, str]]) -> dict[str, Any]:
    """Números de DPS por empresa: duplicados, autorizadas de verdade, lacunas e o dono de cada lacuna."""
    from app.db.models import FiscalDocument, Invoice, InvoiceEvent
    from app.db.models.enums import TipoDocumento
    from app.nfe.reconciliacao import tem_autorizacao
    from sqlalchemy import select, text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from tests import suporte

    motor = create_async_engine(suporte.url_teste(), hide_parameters=True)
    resultado: dict[str, Any] = {
        "duplicados": [],
        "lacunas_sem_explicacao": [],
        "lacunas_explicadas": [],
        "nao_autorizados": [],
        "numeros": {},
        "nfe": {},
        "sql": {},
    }
    try:
        async with AsyncSession(motor) as sessao:
            for empresa in empresas:
                linhas = (
                    await sessao.execute(
                        select(FiscalDocument, Invoice.status)
                        .join(Invoice, Invoice.id == FiscalDocument.invoice_id)
                        .where(
                            FiscalDocument.tenant_id == empresa["id"],
                            FiscalDocument.tipo_documento == TipoDocumento.NFSE,
                            FiscalDocument.xml_assinado.is_not(None),
                        )
                    )
                ).all()
                documentos = [
                    DocumentoDaCarga(
                        numero=int(m.group(1)),
                        situacao=str(status.value),
                        prova=tem_autorizacao(documento),
                    )
                    for documento, status in linhas
                    if (m := re.search(r"<nDPS>(\d+)</nDPS>", documento.xml_assinado or ""))
                ]
                proximo = (
                    await sessao.execute(
                        text(
                            "select proximo_numero_dps from tenant_fiscal_configs where tenant_id = :t"
                        ),
                        {"t": empresa["id"]},
                    )
                ).scalar_one()
                eventos = [
                    EventoDaCarga(tipo=tipo, numero=numero_do_evento(requisicao))
                    for tipo, requisicao in (
                        await sessao.execute(
                            select(InvoiceEvent.tipo, InvoiceEvent.requisicao).where(
                                InvoiceEvent.tenant_id == empresa["id"],
                                InvoiceEvent.tipo.in_(
                                    ("erro_local", "timeout_ambiguo", "rejeitada")
                                ),
                            )
                        )
                    ).all()
                ]
                conferido = conferir_numeracao(documentos, eventos, proximo=int(proximo))
                for chave in (
                    "duplicados",
                    "lacunas_sem_explicacao",
                    "lacunas_explicadas",
                    "nao_autorizados",
                ):
                    resultado[chave] += [
                        {"empresa": empresa["id"], **item} for item in conferido[chave]
                    ]
                resultado["numeros"][empresa["id"]] = {
                    "autorizadas": conferido["autorizadas"],
                    "ultimo_reservado": conferido["ultimo_reservado"],
                }
                resultado["nfe"][empresa["id"]] = await _conferir_nfe(sessao, empresa["id"])
            resultado["sql"] = {
                nome: [[str(v) for v in linha] for linha in await sessao.execute(text(consulta))]
                for nome, consulta in CONSULTAS.items()
            }
    finally:
        await motor.dispose()
    return resultado


async def executar(parametros: Parametros) -> dict[str, Any]:
    """Roda a carga e devolve o resultado (números, provas e erros). Encerra todos os processos que subiu.

    O banco de teste precisa estar migrado (`tests.suporte.provisionar_banco`); `main` cuida disso e limpa as tabelas.
    """
    import httpx

    recusar_ambiente_inseguro(dict(os.environ))
    from tests import suporte
    from tests.icp_sintetica import PADRAO

    receptor = Receptor()
    servidor, url_receptor = receptor.iniciar()
    ambiente = {
        **os.environ,
        "DATABASE_URL": suporte.url_teste(),
        "ENVIRONMENT": "test",
        "NFSE_ADAPTER": "mock",
        "ADMIN_BOOTSTRAP_ABERTO": "true",
        # A raiz da ICP sintética que emite o A1 de teste desta execução (ADR 0040).
        "CERTIFICADO_RAIZES_SINTETICAS_PEM": PADRAO.raiz_pem,
        "LOG_LEVEL": "WARNING",
        "LOG_JSON": "false",
        VARIAVEL_RECEPTOR: url_receptor,
        VARIAVEL_LATENCIA: str(parametros.latencia_ms),
        VARIAVEL_QUEDA: str(parametros.queda_a_cada),
    }
    processos: list[subprocess.Popen[bytes]] = []
    urls: list[str] = []
    try:
        for _ in range(parametros.apps):
            porta = _porta_livre()
            processos.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "scripts.carga_multi_instancia",
                        "--servir-api",
                        str(porta),
                    ],
                    cwd=RAIZ,
                    env=ambiente,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            )
            urls.append(f"http://127.0.0.1:{porta}")
        for _ in range(parametros.workers):
            processos.append(
                subprocess.Popen(
                    [sys.executable, "-m", "scripts.carga_multi_instancia", "--servir-worker"],
                    cwd=RAIZ,
                    env=ambiente,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            )
        await asyncio.gather(*(_esperar_api(u, p) for u, p in zip(urls, processos, strict=False)))

        async with httpx.AsyncClient(timeout=60) as cliente:
            empresas = [
                await _preparar_empresa(cliente, urls[i % len(urls)], url_receptor, i)
                for i in range(parametros.empresas)
            ]

        await _cadastrar_endpoint_da_nfe()

        medicao = Medicao()
        inicio = time.monotonic()
        await _disparar(parametros, urls, empresas, medicao)
        duracao_carga = time.monotonic() - inicio

        limite = time.monotonic() + parametros.espera_webhook_s
        while True:
            with receptor.trava:
                chegados = {r["payload"].get("invoice_id") for r in receptor.recebidos}
            if set(medicao.respondidas) <= chegados or time.monotonic() > limite:
                break
            await asyncio.sleep(0.25)
        with receptor.trava:
            recebidos = list(receptor.recebidos)
        primeiro: dict[str, float] = {}
        for aviso in recebidos:
            invoice_id = aviso["payload"].get("invoice_id")
            if invoice_id in medicao.respondidas and invoice_id not in primeiro:
                primeiro[invoice_id] = aviso["instante"]
                medicao.webhook.append(aviso["instante"] - medicao.respondidas[invoice_id])
        entregas = Counter(a["entrega"] for a in recebidos)

        banco = await _conferir_banco(empresas)
    finally:
        for processo in processos:
            processo.terminate()
        for processo in processos:
            try:
                processo.wait(timeout=30)
            except subprocess.TimeoutExpired:
                processo.kill()
                processo.wait()
        servidor.shutdown()
        servidor.server_close()

    nfse = contagem_nfse(banco["numeros"], respondidas=len(medicao.respondidas))
    autorizadas_nfse = nfse["documentos"]
    return {
        "parametros": parametros.__dict__,
        "maquina": {
            "sistema": f"{platform.system()} {platform.release()}",
            "processador": platform.processor() or platform.machine(),
            "nucleos_logicos": os.cpu_count(),
            "python": platform.python_version(),
        },
        "medido_em": datetime.now(UTC).isoformat(timespec="seconds"),
        "duracao_carga_s": round(duracao_carga, 2),
        "vazao_emissoes_s": round((autorizadas_nfse + len(medicao.chaves_nfe)) / duracao_carga, 2)
        if duracao_carga
        else 0,
        "latencia": {
            "emissao": percentis(medicao.emissao),
            "emissao_nfe": percentis(medicao.emissao_nfe),
            "consulta": percentis(medicao.consulta),
            "webhook": percentis(medicao.webhook),
        },
        **nfse,
        "documentos_nfe": len(medicao.chaves_nfe),
        "quedas_nfe": medicao.quedas_nfe,
        "chaves_com_mais_de_um_documento": sum(
            1 for ids in (*medicao.por_chave.values(), *medicao.chaves_nfe.values()) if len(ids) > 1
        ),
        "avisos_sem_chegar": sorted(set(medicao.respondidas) - set(primeiro)),
        "entregas_repetidas": sum(1 for vezes in entregas.values() if vezes > 1),
        "erros": dict(medicao.erros),
        **banco,
    }


def contagem_nfse(numeros: dict[str, dict[str, int]], *, respondidas: int) -> dict[str, int]:
    """Sucesso de NFS-e é a autorizada com prova no banco (`conferir_numeracao`), somada por empresa; a resposta
    200/201 da API conta à parte, porque a emissão responde também com a fatura em processamento ou recusada."""
    return {
        "documentos": sum(n["autorizadas"] for n in numeros.values()),
        "documentos_respondidos": respondidas,
    }


def problemas(resultado: dict[str, Any]) -> list[str]:
    """Tudo o que reprova a execução, pelo nome. Lista vazia: nenhum número repetido, nenhuma lacuna sem dono e toda
    NFS-e respondida autorizada com prova (`nao_autorizados` reprova; queda simulada só é aceita na NF-e)."""
    achados = [
        nome
        for nome in (
            "duplicados",
            "lacunas_sem_explicacao",
            "nao_autorizados",
            "chaves_com_mais_de_um_documento",
            "avisos_sem_chegar",
            "entregas_repetidas",
            "erros",
        )
        if resultado[nome]
    ]
    for conferido in resultado["nfe"].values():
        achados += [
            f"nfe {nome}" for nome in ("duplicados", "lacunas_sem_explicacao") if conferido[nome]
        ]
    achados += [f"sql {nome}" for nome, linhas in resultado["sql"].items() if linhas]
    # Toda fatura que a API devolveu tem de ter virado NFS-e autorizada com prova.
    if resultado["documentos_respondidos"] != resultado["documentos"]:
        achados.append(
            f"nfse respondidas: {resultado['documentos_respondidos']}, autorizadas: {resultado['documentos']}"
        )
    # Queda simulada é a única razão aceita para NF-e sem autorização.
    sem_prova = sum(len(c["nao_autorizados"]) for c in resultado["nfe"].values())
    if sem_prova != resultado["quedas_nfe"]:
        achados.append(f"nfe sem autorização: {sem_prova}, quedas: {resultado['quedas_nfe']}")
    return achados


def relatorio_markdown(resultado: dict[str, Any]) -> str:
    """Seção do `docs/CARGA.md` com a máquina, os parâmetros, os percentis e as provas."""
    linhas = [
        f"### Medição de {resultado['medido_em']}",
        "",
        f"- Máquina: {resultado['maquina']['sistema']}, {resultado['maquina']['processador']}, "
        f"{resultado['maquina']['nucleos_logicos']} núcleos lógicos, Python {resultado['maquina']['python']}.",
        "- Parâmetros: "
        + ", ".join(f"`{chave}={valor}`" for chave, valor in resultado["parametros"].items())
        + ".",
        f"- {resultado['documentos']} NFS-e (de {resultado['documentos_respondidos']} respondidas) e "
        f"{resultado['documentos_nfe']} NF-e autorizadas em "
        f"{resultado['duracao_carga_s']} s ({resultado['vazao_emissoes_s']} por segundo, as duas somadas).",
        "",
        "| Operação | n | p50 (ms) | p95 (ms) | p99 (ms) |",
        "|---|---|---|---|---|",
    ]
    for nome, valores in resultado["latencia"].items():
        linhas.append(
            f"| {nome} | {valores['n']} | {valores['p50_ms']} | {valores['p95_ms']} | {valores['p99_ms']} |"
        )
    linhas += [
        "",
        "- SQL (linhas com problema, por consulta): "
        + ", ".join(f"`{nome}` {len(achadas)}" for nome, achadas in resultado["sql"].items())
        + ".",
        "- NF-e por empresa (série 1): "
        + "; ".join(
            f"{c['autorizadas']} autorizadas até o nº {c['ultimo_reservado']}, {len(c['duplicados'])} repetidos, "
            f"{len(c['lacunas_sem_explicacao'])} lacunas sem explicação, {len(c['nao_autorizados'])} sem autorização"
            for c in resultado["nfe"].values()
        )
        + f". Quedas simuladas do autorizador: {resultado['quedas_nfe']}.",
        f"- NFS-e. Números duplicados: {len(resultado['duplicados'])}. Lacunas sem explicação: "
        f"{len(resultado['lacunas_sem_explicacao'])} (explicadas por documento ou evento do número: "
        f"{len(resultado['lacunas_explicadas'])}).",
        f"- Documentos assinados sem autorização: {len(resultado['nao_autorizados'])}"
        + "".join(
            f" (nDPS {x['nDPS']}: {x['situacao']})" for x in resultado["nao_autorizados"][:10]
        )
        + ".",
        f"- Chaves de idempotência com mais de um documento: {resultado['chaves_com_mais_de_um_documento']}.",
        f"- Avisos que não chegaram: {len(resultado['avisos_sem_chegar'])}. Entregas repetidas: "
        f"{resultado['entregas_repetidas']}. Erros: {resultado['erros'] or 'nenhum'}.",
        "",
    ]
    return "\n".join(linhas)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--apps", type=int, default=Parametros.apps)
    parser.add_argument("--workers", type=int, default=Parametros.workers)
    parser.add_argument("--emissoes", type=int, default=Parametros.emissoes)
    parser.add_argument("--concorrencia", type=int, default=Parametros.concorrencia)
    parser.add_argument("--empresas", type=int, default=Parametros.empresas)
    parser.add_argument("--repeticao", type=float, default=Parametros.repeticao)
    parser.add_argument("--emissoes-nfe", type=int, default=Parametros.emissoes_nfe)
    parser.add_argument("--latencia-ms", type=float, default=Parametros.latencia_ms)
    parser.add_argument("--queda-a-cada", type=int, default=Parametros.queda_a_cada)
    parser.add_argument("--espera-webhook", type=float, default=Parametros.espera_webhook_s)
    parser.add_argument("--json", type=Path, help="grava o resultado completo em JSON")
    parser.add_argument("--relatorio", type=Path, help="acrescenta a medição a este Markdown")
    parser.add_argument("--servir-api", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--servir-worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.servir_api:
        _servir_api(args.servir_api)
        return 0
    if args.servir_worker:
        _servir_worker()
        return 0

    parametros = Parametros(
        apps=args.apps,
        workers=args.workers,
        emissoes=args.emissoes,
        concorrencia=args.concorrencia,
        empresas=args.empresas,
        repeticao=args.repeticao,
        espera_webhook_s=args.espera_webhook,
        emissoes_nfe=args.emissoes_nfe,
        latencia_ms=args.latencia_ms,
        queda_a_cada=args.queda_a_cada,
    )
    recusar_ambiente_inseguro(dict(os.environ))
    from tests import suporte

    suporte.provisionar_banco()
    asyncio.run(suporte.limpar_tabelas(suporte.url_teste()))
    resultado = asyncio.run(executar(parametros))
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(resultado, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.relatorio:
        with args.relatorio.open("a", encoding="utf-8") as saida:
            saida.write("\n" + relatorio_markdown(resultado))
    print(relatorio_markdown(resultado))
    achados = problemas(resultado)
    if achados:
        print("REPROVADA: " + ", ".join(achados), file=sys.stderr)
    return 1 if achados else 0


if __name__ == "__main__":
    sys.exit(main())
