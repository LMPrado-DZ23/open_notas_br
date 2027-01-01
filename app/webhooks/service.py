"""Entrega de webhooks com assinatura, retry e backoff exponencial.

Regras que o código garante:

- **A entrega é um registro persistido**, não um `POST` no meio da requisição. Se
  o processo morrer, a entrega continua pendente e é retomada.
- **Espera crescente por até 72 h** (ONB-060) em 5xx, 408, 429 e falha de rede: 30 s, 2 min, 10 min, 30 min, 1 h,
  2 h, 4 h, 8 h, 12 h, 18 h e o que falta para 72 h da primeira tentativa. A espera está no registro
  (`proxima_tentativa`), nunca no worker, e um destino fora do ar custa no máximo um timeout por rodada.
- **Limite de tentativas.** Depois do limite a entrega fica `FALHOU` com o último
  erro — não desaparece, para o operador poder reprocessar.
- **Prazo total por entrega** (`WEBHOOK_TIMEOUT_SECONDS`): resolver o nome, conectar, enviar e receber o status cabem
  nele. O corpo da resposta não é lido.
- **A tentativa é gravada antes da rede.** Cancelamento ou queda do worker no meio gasta a tentativa: o aviso volta à
  fila depois da espera dela e, no limite, vai para a DLQ.
- **Nenhum tenant nem destino toma o worker**: cada um tem no máximo `ENTREGAS_SIMULTANEAS` por processo.
- **2xx é sucesso**; qualquer outro status é falha, inclusive 3xx (o cliente HTTP
  não segue redirecionamento, para não entregar payload assinado a outro host).

Webhook por consumidor (ADR 0015, 2ª fatia): o **titular** de um endpoint é o tenant (o de sempre) ou um
consumidor. O webhook do tenant recebe todo aviso do tenant, inclusive dos documentos que um vinculado criou — o dono
dos dados não perde a visão do que acontece nele. O webhook do consumidor vinculado recebe, **além** disso, só os
avisos dos documentos que **ele** criou pelo vínculo (`consumidor_id` do documento), enquanto o vínculo estiver
ativo: nunca o aviso de documento do dono, nem aviso do tenant (certificado vencendo, documento recebido). Cada
titular assina com o próprio segredo, selado com AAD próprio.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import socket
import time
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Collection
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx
from httpx._utils import URLPattern, get_environment_proxies
from sqlalchemy import ColumnElement, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.consumidores.service import vinculo_vigente
from app.contrato_v2.marca_simulada import aviso_marcado
from app.core.config import get_settings
from app.core.crypto import Cofre, ErroDeCriptografia
from app.core.erro_seguro import descrever_erro
from app.db.models.consumidor import Consumidor, StatusConsumidor, VinculoConsumidor
from app.db.models.dlq import ItemDLQ, StatusDLQ
from app.db.models.enums import StatusWebhook
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant
from app.webhooks import segredo, standard
from app.webhooks.assinatura import cabecalhos, gerar_segredo
from app.webhooks.segredo import Titular

logger = logging.getLogger(__name__)

#: Intervalos de retentativa, em segundos. Índice = tentativa já feita. Da primeira tentativa (índice 1) à última são
#: 72 h exatas (ONB-060).
BACKOFF_SEGUNDOS: tuple[int, ...] = (
    10,
    30,
    120,
    600,
    1800,
    3600,
    7200,
    14400,
    28800,
    43200,
    64800,
    94650,
)
MAX_TENTATIVAS = len(BACKOFF_SEGUNDOS)
#: Estados terminados sem entrega: só eles voltam para a fila (`reabrir_entrega`).
REPROCESSAVEIS = frozenset({StatusWebhook.FALHOU, StatusWebhook.ESGOTADO})
FALHA_DE_REDE = "falha de rede"
#: Quanto tempo um aviso em mãos fica fora da fila. Bem maior que uma entrega: só vence se o worker caiu no meio.
RESERVA_DE_ENTREGA = timedelta(minutes=5)
#: Entregas ao mesmo tempo, neste processo, do mesmo tenant ou para o mesmo destino.
ENTREGAS_SIMULTANEAS = 2
#: Depois disto a rodada não pega outro aviso: ela termina bem antes do `job_timeout` do worker.
DURACAO_DA_RODADA_S = 120.0
#: Entregas em curso neste processo, por tenant e por destino.
_em_voo: Counter[uuid.UUID | str] = Counter()
#: Relógio da rodada; o teste troca.
relogio: Callable[[], float] = time.monotonic


class ErroWebhook(Exception):
    """Falha ao configurar ou entregar webhook."""


#: Hosts e sufixos que nunca são destino legítimo de webhook de cliente.
_HOSTS_INTERNOS = frozenset({"localhost", "localhost.localdomain"})
_SUFIXOS_INTERNOS = (".local", ".internal", ".localhost", ".home.arpa")

#: Uma parte de endereço IPv4 na forma que o `inet_aton` aceita: hexadecimal, octal ou decimal.
_PARTE_IPV4 = re.compile(r"0[xX][0-9a-fA-F]*|0[0-7]*|[1-9][0-9]*")

Endereco = ipaddress.IPv4Address | ipaddress.IPv6Address


def _ipv4_legado(host: str) -> ipaddress.IPv4Address | None:
    """Lê `host` como o resolvedor do sistema leria um IPv4 "numérico".

    `ipaddress` só aceita a forma pontuada canônica, mas o `getaddrinfo` (usado pelo cliente HTTP)
    aceita `127.1`, `0x7f.0.0.1`, `0177.0.0.1` e `2130706433` — todos `127.0.0.1`. Sem esta leitura,
    esses hosts passavam como "nome DNS" e a conexão ia para o loopback.
    """
    partes = host.split(".")
    if not 1 <= len(partes) <= 4 or not all(_PARTE_IPV4.fullmatch(p) for p in partes):
        return None
    numeros = [
        int(p[2:] or "0", 16) if p[:2].lower() == "0x" else int(p, 8 if p.startswith("0") else 10)
        for p in partes
    ]
    *iniciais, ultimo = numeros
    livres = 5 - len(numeros)  # bytes que a última parte preenche
    if any(n > 0xFF for n in iniciais) or ultimo >= 256**livres:
        return None
    valor = 0
    for numero in iniciais:
        valor = (valor << 8) | numero
    return ipaddress.IPv4Address((valor << (8 * livres)) | ultimo)


def _endereco_literal(host: str) -> Endereco | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return _ipv4_legado(host)


#: Prefixo NAT64 público (RFC 6052): o IPv4 de destino são os 32 bits finais.
_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")
#: Faixas que `is_global` aceita e que só existem dentro de uma rede: IPv4 compatível (`::/96`) e site-local, obsoletas;
#: IPv4 traduzido (RFC 2765), NAT64 de uso local (RFC 8215) e SRv6 (RFC 9602).
_FAIXAS_IPV6_INTERNAS = tuple(
    ipaddress.IPv6Network(faixa)
    for faixa in ("::/96", "::ffff:0:0:0/96", "64:ff9b:1::/48", "fec0::/10", "5f00::/16")
)


def _ipv4_embutido(endereco: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    if endereco in _NAT64:
        return ipaddress.IPv4Address(int(endereco) & 0xFFFFFFFF)
    return endereco.ipv4_mapped or endereco.sixtofour


def _recusar_se_interno(endereco: Endereco, *, origem: str) -> None:
    """Só endereço **global** é destino de webhook.

    `is_global` cobre o que `is_private` não cobre — por exemplo `100.64.0.0/10` (CGNAT), onde
    provedores de nuvem põem serviço de metadata (`100.100.100.200`). IPv6 com IPv4 embutido
    (`::ffff:127.0.0.1`, NAT64, 6to4) é julgado pelo IPv4 de dentro; faixa de tradução local ou obsoleta é interna.
    """
    if isinstance(endereco, ipaddress.IPv6Address):
        embutido = _ipv4_embutido(endereco)
        if embutido is not None:
            endereco = embutido
    if (
        not endereco.is_global
        or endereco.is_multicast
        or any(endereco in faixa for faixa in _FAIXAS_IPV6_INTERNAS)
    ):
        raise ErroWebhook(
            f"destino de webhook não pode apontar para endereço interno ({endereco}{origem})"
        )


def _host(url: str) -> tuple[str, Endereco | None]:
    try:
        partes = urlsplit(url)
    except ValueError as exc:
        raise ErroWebhook("URL de webhook malformada") from exc
    if partes.scheme not in {"http", "https"}:
        raise ErroWebhook("URL de webhook deve começar com http:// ou https://")
    if not partes.hostname:
        raise ErroWebhook("URL de webhook sem host")

    host = partes.hostname.strip("[]").lower().rstrip(".")
    if host in _HOSTS_INTERNOS or host.endswith(_SUFIXOS_INTERNOS):
        raise ErroWebhook("destino de webhook não pode apontar para host interno")
    endereco = _endereco_literal(host)
    if endereco is not None:
        _recusar_se_interno(endereco, origem="")
    return host, endereco


def validar_destino(url: str) -> str:
    """Recusa destino interno escrito na própria URL — sem consultar DNS.

    Bloqueia esquema não-HTTP, host interno por nome e endereço IP literal (inclusive nas formas
    numéricas que o resolvedor do sistema aceita) que não seja global: privado, loopback,
    link-local (`169.254.169.254`, o metadata de nuvem), CGNAT, reservado, multicast ou não
    especificado. Serve onde não dá para esperar rede (validação de schema); quem vai **usar** a
    URL chama `validar_destino_resolvido`, que também olha para onde o nome aponta.
    """
    _host(url)
    return url


async def _resolver_dns(host: str) -> list[str]:
    """Endereços para onde `host` aponta. Nome que não resolve devolve lista vazia."""
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError):
        return []
    return [str(info[4][0]) for info in infos]


#: Resolução de nome usada na validação. Os testes trocam por um dublê: nenhum teste consulta DNS real.
resolver_nome: Callable[[str], Awaitable[list[str]]] = _resolver_dns


async def validar_destino_resolvido(url: str) -> str:
    """`validar_destino` + recusa nome DNS que resolve para endereço interno.

    Fecha o desvio "nome público que aponta para `127.0.0.1`" (ex.: serviços de DNS curinga),
    na configuração e de novo a cada entrega. Nome que não resolve passa aqui — a conexão falha
    sozinha. O nome pode trocar de endereço entre esta checagem e a conexão (DNS rebinding): quem conecta
    usa `transporte_de_saida`, que valida de novo e vai ao endereço que validou.
    """
    await _enderecos_validados(url)
    return url


async def _enderecos_validados(url: str) -> list[str]:
    """Endereços para onde a URL aponta, todos globais; um interno entre eles recusa o destino inteiro."""
    host, endereco = _host(url)
    if endereco is not None:
        return [str(endereco)]
    resolvidos = await resolver_nome(host)
    for resolvido in resolvidos:
        _recusar_se_interno(ipaddress.ip_address(resolvido), origem=f", resolvido de {host}")
    return resolvidos


class _TransporteFixado(httpx.AsyncHTTPTransport):
    """Conecta no endereço que acabou de validar, sem outra consulta de DNS no meio.

    O `Host` continua o do destino (o `httpx` o põe antes daqui), e o nome do destino vai no SNI, com o qual o
    certificado TLS é conferido. Destino recusado é `ConnectError`: nada saiu.
    """

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            enderecos = await _enderecos_validados(str(request.url))
        except ErroWebhook as exc:
            raise httpx.ConnectError("destino recusado", request=request) from exc
        falha: httpx.TransportError = httpx.ConnectError("destino não resolve", request=request)
        for endereco in enderecos:
            fixado = httpx.Request(
                request.method,
                request.url.copy_with(host=endereco),
                headers=request.headers,
                stream=request.stream,
                extensions={
                    **request.extensions,
                    "sni_hostname": request.url.raw_host.decode("ascii"),
                },
            )
            try:
                return await super().handle_async_request(fixado)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                falha = exc
        raise falha


def _vai_por_proxy(url: str) -> bool:
    """O `httpx` mandaria esta URL por um proxy do ambiente? A regra é a dele: as mesmas variáveis (e, no Windows, o
    mesmo registro), os mesmos padrões de `NO_PROXY` e a mesma precedência de `AsyncClient._transport_for_url`."""
    regras = get_environment_proxies()
    alvo = httpx.URL(url)
    for padrao in sorted(URLPattern(chave) for chave in regras):
        if padrao.matches(alvo):
            return regras[padrao.pattern] is not None
    return False


def transporte_de_saida(url: str) -> httpx.AsyncBaseTransport | None:
    """Transporte para URL escolhida por terceiro. `None` (o do `httpx`) só quando **esta** URL sai por proxy: quem
    resolve o nome e conecta é ele, e fixar o endereço aqui o contornaria. Conexão direta é sempre fixada."""
    try:
        por_proxy = _vai_por_proxy(url)
    except httpx.InvalidURL:
        por_proxy = False  # o envio recusa a URL com o mesmo erro
    return None if por_proxy else _TransporteFixado()


def _agora() -> datetime:
    return datetime.now(UTC)


def _cofre() -> Cofre:
    """Cofre com a chave-mestra vigente.

    A chave vem de `Settings.master_key()`, que falha em produção se a variável
    não existir — nunca cai em chave padrão.
    """
    return Cofre(get_settings().master_key())


def proxima_tentativa(tentativas: int, *, agora: datetime | None = None) -> datetime | None:
    """Quando retentar, ou ``None`` se esgotou."""
    if tentativas >= MAX_TENTATIVAS:
        return None
    atraso = BACKOFF_SEGUNDOS[tentativas]
    return (agora or _agora()) + timedelta(seconds=atraso)


async def configurar_endpoint(
    sessao: AsyncSession,
    tenant: Titular,
    url: str,
    *,
    origem: str | None = None,
    rotacionar: bool = False,
) -> str | None:
    """Define a URL de webhook e, se necessário, gera o segredo.

    O segredo é **selado** com AES-256-GCM antes de tocar o banco e só é devolvido
    em claro nesta chamada — depois disso, nem a API o mostra de novo. Perder o
    segredo exige rotacionar, que é justamente o caminho oferecido. `origem`: a da credencial que pede
    (`app.consumidores.origem`).
    """
    if not url.startswith(("https://", "http://")):
        raise ErroWebhook("URL de webhook deve começar com http:// ou https://")
    url = await validar_destino_resolvido(url)

    cofre = _cofre()
    tenant.webhook_url = url
    tenant.webhook_origem = origem

    segredo_novo: str | None = None
    if tenant.webhook_secret_selado is None or rotacionar:
        if tenant.webhook_secret_selado is not None:
            # Rotação com janela (ONB-060): o segredo atual continua valendo por `JANELA_ROTACAO`, ou até o
            # tenant confirmar a troca, para a integração não cair no minuto da rotação.
            tenant.webhook_secret_anterior_selado = tenant.webhook_secret_selado
            tenant.webhook_secret_rotacionado_em = _agora()
        segredo_novo = gerar_segredo()
        tenant.webhook_secret_selado = cofre.selar(
            segredo_novo.encode("utf-8"), aad=segredo.aad(tenant)
        )
    await sessao.flush()
    return segredo_novo


def obter_segredos(tenant: Titular, *, agora: datetime | None = None) -> tuple[bytes, ...]:
    """Segredos válidos para assinar agora, o anterior antes do atual.

    O anterior só entra dentro da janela de rotação (`standard.JANELA_ROTACAO`, 72 h) contada da rotação.
    """
    atual = obter_segredo(tenant)
    if atual is None:
        return ()
    anterior = tenant.webhook_secret_anterior_selado
    rotacionado = tenant.webhook_secret_rotacionado_em
    momento = agora or _agora()
    if anterior is None or rotacionado is None or momento - rotacionado >= standard.JANELA_ROTACAO:
        return (atual,)
    try:
        segredo_anterior = segredo.abrir(_cofre(), anterior, tenant)
    except ErroDeCriptografia:
        # O anterior ilegível não derruba a entrega: o atual assina, e o problema fica no log (sem o segredo).
        logger.warning("webhook_segredo_anterior_ilegivel", extra={"titular_id": str(tenant.id)})
        return (atual,)
    return (segredo_anterior, atual)


def confirmar_rotacao(tenant: Titular) -> bool:
    """O tenant já usa o segredo novo: o anterior deixa de valer antes do fim da janela."""
    tinha = tenant.webhook_secret_anterior_selado is not None
    tenant.webhook_secret_anterior_selado = None
    tenant.webhook_secret_rotacionado_em = None
    return tinha


def obter_segredo(tenant: Titular) -> bytes | None:
    """Segredo em claro, apenas em memória, para assinar a entrega."""
    if tenant.webhook_secret_selado is None:
        return None
    return segredo.abrir(_cofre(), tenant.webhook_secret_selado, tenant)


async def enfileirar(
    sessao: AsyncSession,
    tenant: Tenant,
    *,
    tipo_evento: str,
    payload: dict[str, Any],
    url: str | None = None,
    chave_evento: str | None = None,
    consumidor_origem: uuid.UUID | None = None,
) -> WebhookDelivery | None:
    """Registra a entrega pendente para o tenant e, se for o caso, para o consumidor vinculado que originou o fato.

    Devolve a entrega **do tenant** (o contrato de sempre), ou ``None`` quando o tenant não tem URL configurada —
    mesmo que o vinculado tenha recebido a dele. Devolver ``None`` em vez de levantar é deliberado: a emissão da
    nota não pode falhar porque o cliente não configurou webhook.

    O aviso que nomeia um documento de simulação (`chave` ou `invoice_id`) sai com `simulada: true`.

    `chave_evento` é a identidade do fato quando a chave fiscal do payload não basta para ele (a mesma chave
    recebida por dois interessados são dois fatos); omitida, sai do payload (`_chave_do_evento`).

    `consumidor_origem` é o consumidor que criou o documento do aviso (`Invoice`/`DocumentoV2.consumidor_id`). Quando
    é um vinculado com vínculo ativo e webhook próprio, ele recebe uma entrega **a mais**, assinada com o segredo
    dele (`_enfileirar_para_vinculado`, isolada em savepoint). Aviso sem documento (do tenant) não passa
    `consumidor_origem` e só vai para o tenant.
    """
    chave_evento = chave_evento or _chave_do_evento(tipo_evento, payload)
    payload = await aviso_marcado(sessao, tenant.id, payload)
    destino = url or tenant.webhook_url
    entrega_do_tenant: WebhookDelivery | None = None
    if destino:
        entrega_do_tenant = await _registrar(
            sessao,
            tenant_id=tenant.id,
            consumidor_id=None,
            tipo_evento=tipo_evento,
            payload=payload,
            destino=destino,
            chave_evento=chave_evento,
        )
    else:
        # `titular`: quem não tem endpoint é o tenant; a entrega do vinculado, se houver, tem log próprio abaixo.
        logger.info(
            "webhook_sem_endpoint", extra={"tenant_id": str(tenant.id), "titular": "tenant"}
        )
    if consumidor_origem is not None:
        await _enfileirar_para_vinculado(
            sessao,
            tenant,
            consumidor_origem,
            tipo_evento=tipo_evento,
            payload=payload,
            chave_evento=chave_evento,
        )
    return entrega_do_tenant


async def _enfileirar_para_vinculado(
    sessao: AsyncSession,
    tenant: Tenant,
    consumidor_origem: uuid.UUID,
    *,
    tipo_evento: str,
    payload: dict[str, Any],
    chave_evento: str | None,
) -> None:
    """A entrega a mais do vinculado, em savepoint: uma falha aqui **nunca** derruba a transação de quem avisa.

    É caminho novo (ADR 0015, 2ª fatia) dentro da transação da emissão. Sem o savepoint, um erro de banco aqui
    deixava a transação abortada: a NFS-e engole a exceção do aviso, mas o `commit` seguinte falhava e a nota
    autorizada não era gravada; no `/v2` a exceção subia e derrubava a requisição. O aviso do tenant (já registrado
    antes) e o documento ficam.

    O aviso do vinculado que falhou **não some**: vai para a DLQ (`FILA_AVISO_VINCULADO`, com o consumidor e o
    necessário para refazê-lo), e o replay da administração o reenfileira (`reenfileirar_aviso_do_vinculado`). Se até
    a DLQ falhar, sobra o log `webhook_vinculado_perdido` — a emissão continua não caindo.
    """
    try:
        async with sessao.begin_nested():
            await _registrar_para_vinculado(
                sessao,
                tenant,
                consumidor_origem,
                tipo_evento=tipo_evento,
                payload=payload,
                chave_evento=chave_evento,
            )
    except Exception as exc:
        logger.warning(
            "webhook_vinculado_nao_enfileirado",
            extra={"consumidor_id": str(consumidor_origem), "erro": type(exc).__name__},
        )
        await _guardar_aviso_do_vinculado_na_dlq(
            sessao,
            tenant,
            consumidor_origem,
            tipo_evento=tipo_evento,
            payload=payload,
            chave_evento=chave_evento,
            erro=exc,
        )


async def _registrar_para_vinculado(
    sessao: AsyncSession,
    tenant: Tenant,
    consumidor_origem: uuid.UUID | None,
    *,
    tipo_evento: str,
    payload: dict[str, Any],
    chave_evento: str | None,
) -> WebhookDelivery | None:
    """A entrega do vinculado, se ele ainda tem vínculo ativo e webhook próprio; senão `None` (também quando o
    consumidor foi apagado e a DLQ ficou sem ele). Sem tratar erro."""
    vinculado = await _consumidor_vinculado(sessao, tenant, consumidor_origem)
    if vinculado is None or not vinculado.webhook_url:
        return None
    return await _registrar(
        sessao,
        tenant_id=tenant.id,
        consumidor_id=vinculado.id,
        tipo_evento=tipo_evento,
        payload=payload,
        destino=vinculado.webhook_url,
        chave_evento=chave_evento,
    )


#: Fila da DLQ para o aviso do vinculado que nem chegou a virar entrega (falha ao enfileirar).
FILA_AVISO_VINCULADO = "webhook_vinculado"


async def _guardar_aviso_do_vinculado_na_dlq(
    sessao: AsyncSession,
    tenant: Tenant,
    consumidor_origem: uuid.UUID,
    *,
    tipo_evento: str,
    payload: dict[str, Any],
    chave_evento: str | None,
    erro: Exception,
) -> None:
    """Item de DLQ do consumidor com o aviso inteiro, em savepoint próprio.

    Diferente da entrega esgotada (`_guardar_na_dlq`, que guarda só o id da entrega), aqui não existe entrega: o
    item precisa levar o corpo do aviso para o replay refazê-la. O corpo é o mínimo de sempre (ONB-060), o mesmo que
    já está na entrega do tenant.
    """
    from app.worker import dlq as dlq_service

    try:
        async with sessao.begin_nested():
            await dlq_service.enfileirar(
                sessao,
                tenant_id=tenant.id,
                consumidor_id=consumidor_origem,
                fila=FILA_AVISO_VINCULADO,
                payload={
                    "tipo_evento": tipo_evento,
                    "chave_evento": chave_evento,
                    "aviso": payload,
                },
                erro=f"aviso ao vinculado não enfileirado ({type(erro).__name__})",
            )
    except Exception as exc:
        logger.error(
            "webhook_vinculado_perdido",
            extra={"consumidor_id": str(consumidor_origem), "erro": type(exc).__name__},
        )


async def reenfileirar_aviso_do_vinculado(sessao: AsyncSession, item: ItemDLQ) -> WebhookDelivery:
    """Replay de um item de `FILA_AVISO_VINCULADO`: refaz a entrega do vinculado (que o worker de webhook entrega).

    O vínculo é conferido de novo: revogado, ou consumidor sem webhook, recusa com `ErroWebhook` e nada é criado.
    """
    tenant = await sessao.get(Tenant, item.tenant_id)
    assert tenant is not None, "o item de DLQ pertence a um tenant que existe (FK)"
    dados = item.payload
    entrega = await _registrar_para_vinculado(
        sessao,
        tenant,
        item.consumidor_id,
        tipo_evento=str(dados["tipo_evento"]),
        payload=dict(dados["aviso"]),
        chave_evento=dados.get("chave_evento"),
    )
    if entrega is None:
        raise ErroWebhook(
            "o consumidor não tem mais vínculo ativo com o tenant, está suspenso ou não tem webhook"
        )
    # Nova, já nasce na fila. O mesmo fato pode ter virado entrega depois de o aviso falhar, e essa pode ter esgotado.
    return await _reabrir_ou_recusar(sessao, entrega)


async def reenfileirar_entrega_esgotada(sessao: AsyncSession, item: ItemDLQ) -> WebhookDelivery:
    """Replay de um item de `FILA_DLQ`: a mesma entrega volta para a fila do worker de webhook.

    Entrega já feita, apagada, de vínculo revogado ou de consumidor suspenso recusa com `ErroWebhook`, e nada muda.
    """
    entrega = await sessao.scalar(
        select(WebhookDelivery).where(
            WebhookDelivery.id == uuid.UUID(item.payload["entrega_id"]),
            WebhookDelivery.tenant_id == item.tenant_id,
        )
    )
    if entrega is None:
        raise ErroWebhook("a entrega deste item não existe mais")
    if entrega.consumidor_id is not None:
        tenant = await sessao.get(Tenant, item.tenant_id)
        assert tenant is not None, "o item de DLQ pertence a um tenant que existe (FK)"
        if await _consumidor_vinculado(sessao, tenant, entrega.consumidor_id) is None:
            if await _tem_vinculo(sessao, tenant, entrega.consumidor_id):
                raise ErroWebhook("o consumidor está suspenso: reative-o antes de reenviar o aviso")
            raise ErroWebhook("o consumidor não tem mais vínculo ativo com o tenant")
    return await _reabrir_ou_recusar(sessao, entrega)


async def _reabrir_ou_recusar(sessao: AsyncSession, entrega: WebhookDelivery) -> WebhookDelivery:
    await sessao.refresh(entrega, with_for_update=True)
    if entrega.status is StatusWebhook.ENTREGUE:
        raise ErroWebhook("o aviso já foi entregue ao destino")
    await reabrir_entrega(sessao, entrega)
    return entrega


async def reabrir_entrega(sessao: AsyncSession, entrega: WebhookDelivery) -> bool:
    """Reentrega pedida por uma pessoa: a mesma entrega (já travada) volta para a fila, com as tentativas do zero.

    São outras 72 h (ONB-060). Sem zerar, a esgotada seria só encerrada de novo, sem sair. O item dela na DLQ fecha junto: se
    esgotar outra vez, nasce outro. Devolve `False`, sem mudar nada, para a que está na fila ou já foi entregue. Todo
    caminho de reentrega passa por aqui.
    """
    if entrega.status not in REPROCESSAVEIS:
        return False
    entrega.status = StatusWebhook.PENDENTE
    entrega.tentativas = 0
    entrega.proxima_tentativa = _agora()
    await _fechar_item_da_entrega(sessao, entrega)
    return True


async def _consumidor_vinculado(
    sessao: AsyncSession, tenant: Tenant, consumidor_id: uuid.UUID | None
) -> Consumidor | None:
    """O consumidor que originou o fato, **se** ele não é o dono, está ativo e tem vínculo ativo com o tenant."""
    if consumidor_id is None or consumidor_id == tenant.consumidor_id:
        return None
    return await sessao.scalar(
        select(Consumidor)
        .join(VinculoConsumidor, VinculoConsumidor.consumidor_id == Consumidor.id)
        .where(
            Consumidor.id == consumidor_id,
            Consumidor.status == StatusConsumidor.ATIVO.value,
            VinculoConsumidor.tenant_id == tenant.id,
            vinculo_vigente(),
        )
    )


async def _tem_vinculo(sessao: AsyncSession, tenant: Tenant, consumidor_id: uuid.UUID) -> bool:
    """O vínculo segue de pé. Quem mesmo assim não recebe está suspenso, e a suspensão se desfaz; a revogação, não."""
    vinculo = await sessao.scalar(
        select(VinculoConsumidor.id)
        .where(
            VinculoConsumidor.consumidor_id == consumidor_id,
            VinculoConsumidor.tenant_id == tenant.id,
            vinculo_vigente(),
        )
        .limit(1)
    )
    return vinculo is not None


async def _registrar(
    sessao: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    consumidor_id: uuid.UUID | None,
    tipo_evento: str,
    payload: dict[str, Any],
    destino: str,
    chave_evento: str | None,
) -> WebhookDelivery:
    """Uma entrega para um destino (tenant ou consumidor), deduplicada pelo fato **naquele** destino."""
    if chave_evento is not None:
        # `ON CONFLICT DO NOTHING`: o mesmo fato não vira duas entregas para o mesmo destino. Se já existe, devolve
        # a linha existente — o chamador continua tendo o objeto, e o cliente não recebe duplicata.
        para_tenant = consumidor_id is None
        await sessao.execute(
            insert(WebhookDelivery)
            .values(
                tenant_id=tenant_id,
                consumidor_id=consumidor_id,
                tipo_evento=tipo_evento,
                chave_evento=chave_evento,
                url_destino=destino,
                payload=payload,
                status=StatusWebhook.PENDENTE,
                tentativas=0,
                proxima_tentativa=_agora(),
            )
            .on_conflict_do_nothing(
                index_elements=(
                    ["tenant_id", "chave_evento"]
                    if para_tenant
                    else ["tenant_id", "consumidor_id", "chave_evento"]
                ),
                index_where=(
                    WebhookDelivery.consumidor_id.is_(None)
                    if para_tenant
                    else WebhookDelivery.consumidor_id.is_not(None)
                ),
            )
        )
        existente = await sessao.scalar(
            select(WebhookDelivery).where(
                WebhookDelivery.tenant_id == tenant_id,
                WebhookDelivery.chave_evento == chave_evento,
                WebhookDelivery.consumidor_id.is_(None)
                if para_tenant
                else WebhookDelivery.consumidor_id == consumidor_id,
            )
        )
        assert existente is not None, "entrega deveria existir depois do conflito"
        return existente

    entrega = WebhookDelivery(
        tenant_id=tenant_id,
        consumidor_id=consumidor_id,
        tipo_evento=tipo_evento,
        chave_evento=chave_evento,
        url_destino=destino,
        payload=payload,
        status=StatusWebhook.PENDENTE,
        tentativas=0,
        proxima_tentativa=_agora(),
    )
    sessao.add(entrega)
    await sessao.flush()
    return entrega


def _chave_do_evento(tipo_evento: str, payload: dict[str, Any]) -> str | None:
    """Chave canônica do fato para deduplicar entrega.

    Formato decidido na auditoria (D16): `<familia>:<chave>:<tipo_evento>:<desfecho>`.
    Sem `chave` no payload não há identidade fiscal suficiente; nesse caso não deduplica.
    """
    chave = str(payload.get("chave") or "").strip()
    if not chave:
        return None
    familia = tipo_evento.split(".")[0] or "evento"
    desfecho = str(payload.get("cstat") or tipo_evento.split(".")[-1] or "").strip()
    return f"{familia}:{chave}:{tipo_evento}:{desfecho}"[:160]


async def entregar(
    sessao: AsyncSession,
    entrega: WebhookDelivery,
    *,
    cliente: httpx.AsyncClient | None = None,
) -> WebhookDelivery:
    """Tenta entregar uma vez e atualiza o registro. A tentativa é confirmada (commit) antes da rede."""
    resultado = await sessao.execute(select(Tenant).where(Tenant.id == entrega.tenant_id))
    tenant = resultado.scalar_one_or_none()
    if tenant is None:  # pragma: no cover - integridade referencial impede
        entrega.status = StatusWebhook.FALHOU
        entrega.ultimo_erro = "tenant da entrega não existe"
        await sessao.flush()
        return entrega

    titular: Titular = tenant
    rota_do_segredo = "POST /v1/me/webhook"
    if entrega.consumidor_id is not None:
        # Entrega para o vinculado só sai com o vínculo **ainda** ativo: revogar o vínculo ou suspender o consumidor corta
        # também os avisos que já estavam na fila — o documento continua do tenant, o consumidor é que perdeu o acesso.
        vinculado = await _consumidor_vinculado(sessao, tenant, entrega.consumidor_id)
        if vinculado is None:
            entrega.status = StatusWebhook.FALHOU
            entrega.proxima_tentativa = None
            if await _tem_vinculo(sessao, tenant, entrega.consumidor_id):
                entrega.ultimo_erro = (
                    "consumidor suspenso: o aviso não é entregue a ele enquanto durar a suspensão"
                )
                await _voltar_a_dlq(sessao, entrega, tenant)
                logger.warning("webhook_consumidor_suspenso", extra={"entrega_id": str(entrega.id)})
                return entrega
            entrega.ultimo_erro = (
                "vínculo do consumidor revogado: o aviso não é mais entregue a ele"
            )
            # Fim pretendido: ninguém mais pode receber o aviso. Não vai nem volta à DLQ, onde seria um alerta sem solução.
            await _fechar_item_da_entrega(sessao, entrega)
            logger.warning("webhook_vinculo_revogado", extra={"entrega_id": str(entrega.id)})
            return entrega
        titular = vinculado
        rota_do_segredo = "POST /v1/consumidor/webhook"

    # Revalida na entrega: linha antiga (gravada antes desta regra) não pode virar SSRF por replay. Aqui só o que está
    # escrito na URL; para onde o nome aponta, abaixo, dentro do prazo.
    try:
        validar_destino(entrega.url_destino)
    except ErroWebhook as exc:
        return await _recusar_destino(sessao, entrega, tenant, exc)

    try:
        segredos = obter_segredos(titular)
    except Exception as exc:
        # Segredo selado com outra chave-mestra (ex.: chave trocada, backup
        # restaurado em outro ambiente). Não há como recuperar: o caminho é
        # rotacionar. Marcar como falha evita retentativa infinita inútil.
        entrega.status = StatusWebhook.FALHOU
        entrega.ultimo_erro = (
            f"segredo de webhook ilegível ({type(exc).__name__}): "
            f"rotacione o segredo em {rota_do_segredo}"
        )
        await _voltar_a_dlq(sessao, entrega, tenant)
        await sessao.flush()
        logger.error("webhook_segredo_ilegivel", extra={"entrega_id": str(entrega.id)})
        return entrega

    if not segredos:
        entrega.status = StatusWebhook.FALHOU
        entrega.ultimo_erro = (
            "tenant sem segredo de webhook configurado"
            if entrega.consumidor_id is None
            else "consumidor sem segredo de webhook configurado"
        )
        await _voltar_a_dlq(sessao, entrega, tenant)
        await sessao.flush()
        return entrega

    if entrega.tentativas >= MAX_TENTATIVAS:
        # A última tentativa foi gravada e o worker parou antes do desfecho.
        _marcar_falha_definitiva(entrega, "última tentativa interrompida antes do desfecho")
        await _guardar_na_dlq(sessao, entrega, tenant)
        await sessao.flush()
        return entrega

    import json

    corpo = json.dumps(entrega.payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    # Dois conjuntos de cabeçalhos durante a transição: o padrão (novo) e o nosso (legado, ADR-012). O
    # integrador pode verificar com qualquer um, e o `webhook-signature` é o que fica gravado na entrega.
    # Na janela de rotação, uma assinatura por segredo válido nos dois cabeçalhos (o anterior antes do atual).
    legado = cabecalhos(segredos, corpo, evento=entrega.tipo_evento, entrega_id=str(entrega.id))
    padrao = standard.cabecalhos(
        tuple(standard.de_bytes(segredo) for segredo in segredos),
        corpo,
        entrega_id=str(entrega.id),
        evento=entrega.tipo_evento,
    )
    cabecalho = {**legado, **padrao}
    # Guarda a assinatura do segredo atual (a última): na janela de rotação o cabeçalho tem duas.
    entrega.assinatura = padrao[standard.CABECALHO_ASSINATURA].split(" ")[-1]

    prazo = get_settings().webhook_timeout_seconds
    entrega.tentativas += 1
    reserva = _agora() + RESERVA_DE_ENTREGA
    entrega.proxima_tentativa = max(proxima_tentativa(entrega.tentativas) or reserva, reserva)
    await sessao.commit()

    proprio = cliente is None
    http = cliente or httpx.AsyncClient(
        timeout=prazo,
        follow_redirects=False,
        transport=transporte_de_saida(entrega.url_destino),
    )
    try:
        async with asyncio.timeout(prazo):
            await validar_destino_resolvido(entrega.url_destino)
            async with http.stream(
                "POST", entrega.url_destino, content=corpo, headers=cabecalho
            ) as resposta:
                codigo = resposta.status_code
        entrega.codigo_http = codigo
        if 200 <= codigo < 300:
            entrega.status = StatusWebhook.ENTREGUE
            entrega.entregue_em = _agora()
            entrega.ultimo_erro = None
            entrega.proxima_tentativa = None
        else:
            if _recusa_permanente(codigo):
                # 4xx (exceto 408/429) recusa o **pedido**, não está fora do ar: repetir por 72 h não muda a
                # resposta e só atrasa a DLQ (§86).
                _marcar_falha_definitiva(
                    entrega, f"HTTP {codigo} (recusa permanente, não retentada)"
                )
            else:
                _registrar_falha(entrega, f"HTTP {codigo}")
    except ErroWebhook as exc:
        return await _recusar_destino(sessao, entrega, tenant, exc)
    except httpx.InvalidURL:
        # Passou na validação e o cliente HTTP não a aceita (porta que não é número, por exemplo): repetir não muda.
        _marcar_falha_definitiva(entrega, "URL de webhook malformada")
    except httpx.HTTPError as exc:
        _registrar_falha(entrega, f"{FALHA_DE_REDE}: {type(exc).__name__}")
    except TimeoutError:
        _registrar_falha(entrega, f"{FALHA_DE_REDE}: passou de {prazo} s no total")
    finally:
        if proprio:
            await http.aclose()

    # Esgotou as tentativas: o trabalho vai para a fila morta, onde o operador decide o que
    # fazer. Antes disto, a entrega ficava só como `FALHOU` na tabela — dado presente, ninguém
    # avisado, nenhum caminho de replay.
    if entrega.status is StatusWebhook.FALHOU:
        await _guardar_na_dlq(sessao, entrega, tenant)
    elif entrega.status is StatusWebhook.ENTREGUE:
        await _fechar_item_da_entrega(sessao, entrega)

    await sessao.flush()
    logger.info(
        "webhook_entrega",
        extra={
            "entrega_id": str(entrega.id),
            "status": entrega.status.value,
            "tentativas": entrega.tentativas,
            "codigo_http": entrega.codigo_http,
        },
    )
    return entrega


async def _recusar_destino(
    sessao: AsyncSession, entrega: WebhookDelivery, tenant: Tenant, motivo: ErroWebhook
) -> WebhookDelivery:
    entrega.status = StatusWebhook.FALHOU
    entrega.ultimo_erro = str(motivo)[:500]
    entrega.proxima_tentativa = None
    await _voltar_a_dlq(sessao, entrega, tenant)
    await sessao.flush()
    logger.error("webhook_destino_interno", extra={"entrega_id": str(entrega.id)})
    return entrega


def _recusa_permanente(codigo: int) -> bool:
    """`4xx` que não é "tente de novo": o destino recusou o pedido em si.

    Exceções deliberadas — `408` (timeout do servidor) e `429` (rate limit) são transitórias por
    definição e continuam no backoff. `3xx` **não** entra aqui: o cliente não segue redirecionamento,
    então 3xx é falha de configuração do destino e retentar não resolve; tratado como permanente.
    """
    if codigo in (408, 429):
        return False
    if 300 <= codigo < 400:
        return True
    return 400 <= codigo < 500


def _marcar_falha_definitiva(entrega: WebhookDelivery, motivo: str) -> None:
    """Encerra sem reagendar: fecha como falha, indo para a DLQ."""
    entrega.ultimo_erro = motivo[:500]
    entrega.status = StatusWebhook.FALHOU
    entrega.proxima_tentativa = None


def _registrar_falha(entrega: WebhookDelivery, motivo: str) -> None:
    entrega.ultimo_erro = motivo[:500]
    seguinte = proxima_tentativa(entrega.tentativas)
    if seguinte is None:
        entrega.status = StatusWebhook.FALHOU
        entrega.proxima_tentativa = None
    else:
        entrega.status = StatusWebhook.PENDENTE
        entrega.proxima_tentativa = seguinte


#: Fila usada na DLQ para entrega de webhook esgotada.
FILA_DLQ = "webhook"


def _itens_da_entrega(entrega: WebhookDelivery) -> tuple[ColumnElement[bool], ...]:
    return (
        ItemDLQ.tenant_id == entrega.tenant_id,
        ItemDLQ.fila == FILA_DLQ,
        ItemDLQ.payload["entrega_id"].astext == str(entrega.id),
    )


def _item_pendente(entrega: WebhookDelivery) -> tuple[ColumnElement[bool], ...]:
    return (*_itens_da_entrega(entrega), ItemDLQ.status == StatusDLQ.PENDENTE)


async def _fechar_item_da_entrega(sessao: AsyncSession, entrega: WebhookDelivery) -> None:
    """O aviso voltou para a fila, chegou ou não tem mais a quem ir: o item dele na DLQ deixa de estar pendente."""
    await sessao.flush()  # trava a entrega antes do item, na ordem de `dlq.travar_pendente`
    await sessao.execute(
        update(ItemDLQ)
        .where(*_item_pendente(entrega))
        .values(
            status=StatusDLQ.REPROCESSADO,
            tentativas=ItemDLQ.tentativas + 1,
            reprocessado_em=_agora(),
        )
        .execution_options(synchronize_session="fetch")
    )


async def _voltar_a_dlq(sessao: AsyncSession, entrega: WebhookDelivery, tenant: Tenant) -> None:
    """Aviso recusado antes de sair (destino, segredo ou consumidor suspenso) não vai para a DLQ, mas o que já esteve lá volta.

    O item dele fechou quando uma pessoa o reabriu: sem isto, a plataforma ficaria sem saber que ele não chegou.
    """
    if await sessao.scalar(select(ItemDLQ.id).where(*_itens_da_entrega(entrega)).limit(1)):
        await _guardar_na_dlq(sessao, entrega, tenant)


async def _guardar_na_dlq(sessao: AsyncSession, entrega: WebhookDelivery, tenant: Tenant) -> None:
    """Ao esgotar as tentativas, deixa o trabalho na fila morta.

    Sem isto, uma entrega que falhou N vezes ficava só como `FALHOU` na tabela: o dado estava
    lá, mas ninguém era avisado e não havia caminho de replay. O item guarda o **id da
    entrega**, não o payload do cliente — o payload já está em `webhook_deliveries`, e copiá-lo
    duplicaria dado fiscal.

    Idempotente: se já existe item pendente para esta entrega, não cria outro. Um reprocessamento
    manual de `entregar` não deve encher a fila morta de duplicatas.

    O item é do consumidor **dono do endpoint**: o vinculado, quando a entrega é dele; o dono do tenant, quando é do
    tenant. É o que a rota de replay da plataforma confere ao reprocessar por consumidor.
    """
    from app.worker import dlq as dlq_service

    await sessao.flush()  # trava a entrega antes do item, na ordem de `dlq.travar_pendente`
    if await sessao.scalar(select(ItemDLQ.id).where(*_item_pendente(entrega))) is not None:
        return

    await dlq_service.enfileirar(
        sessao,
        tenant_id=entrega.tenant_id,
        consumidor_id=entrega.consumidor_id or tenant.consumidor_id,
        fila=FILA_DLQ,
        payload={
            "entrega_id": str(entrega.id),
            "tipo_evento": entrega.tipo_evento,
            "url_destino": entrega.url_destino,
        },
        erro=entrega.ultimo_erro,
        tentativas=entrega.tentativas,
    )
    logger.error(
        "webhook_esgotou_tentativas",
        extra={
            "entrega_id": str(entrega.id),
            "tenant_id": str(entrega.tenant_id),
            "tentativas": entrega.tentativas,
        },
    )


#: O aviso de serviço vai depois dos de documento, mas tem uma vaga a cada `COTA_DO_SERVICO` da rodada: uma fila cheia
#: de avisos de documento não o deixa sem sair.
#: Vale para lote (`limite`) de `COTA_DO_SERVICO` ou mais; o worker usa 50.
COTA_DO_SERVICO = 10


async def pendentes_para_entrega(
    sessao: AsyncSession,
    *,
    limite: int = 50,
    agora: datetime | None = None,
    exceto: Collection[str] = (),
    exceto_tenants: Collection[uuid.UUID] = (),
    servico_primeiro: bool = False,
) -> list[WebhookDelivery]:
    """Entregas vencidas, prontas para nova tentativa, travadas (`SKIP LOCKED`) até o commit de quem chamou.

    Primeiro os demais avisos, depois `servico.degradado` (`servico_primeiro` inverte); em cada grupo, por ordem de
    vencimento. `exceto`: destinos que já não responderam nesta rodada ou estão no limite de entregas simultâneas;
    `exceto_tenants`: tenants nesse limite."""
    momento = agora or _agora()
    servico = WebhookDelivery.tipo_evento == "servico.degradado"
    achadas: list[WebhookDelivery] = []
    for grupo in (servico, ~servico) if servico_primeiro else (~servico, servico):
        if len(achadas) == limite:
            break
        resultado = await sessao.execute(
            select(WebhookDelivery)
            .where(
                WebhookDelivery.status == StatusWebhook.PENDENTE,
                WebhookDelivery.proxima_tentativa.is_not(None),
                WebhookDelivery.proxima_tentativa <= momento,
                WebhookDelivery.url_destino.not_in(exceto),
                WebhookDelivery.tenant_id.not_in(exceto_tenants),
                grupo,
            )
            .order_by(WebhookDelivery.proxima_tentativa)
            .limit(limite - len(achadas))
            .with_for_update(skip_locked=True)
        )
        achadas += resultado.scalars().all()
    return achadas


async def processar_pendentes(
    sessao: AsyncSession, *, limite: int = 50, cliente: httpx.AsyncClient | None = None
) -> dict[str, int]:
    """Entrega até `limite` avisos vencidos, com commit por aviso. Devolve contagem por desfecho.

    Com mais de um worker, o cron de cada um lia as mesmas linhas enquanto o outro ainda as entregava, e o integrador
    recebia o mesmo aviso duas vezes. Cada aviso é reservado antes da rede (`entregar`): a tentativa é contada,
    `proxima_tentativa` vai para depois da espera dela (no mínimo `RESERVA_DE_ENTREGA`) e o commit solta a trava. Se o
    worker cair no meio, o aviso volta à fila sozinho.

    Destino que não respondeu (falha de rede) sai desta rodada: os outros avisos dele ficam para a próxima, e a fila de
    um endpoint fora do ar não segura a dos outros. Tenant ou destino com `ENTREGAS_SIMULTANEAS` em curso neste processo
    espera, e a rodada para de pegar avisos depois de `DURACAO_DA_RODADA_S`.
    """
    fim = relogio() + DURACAO_DA_RODADA_S
    contagem = {"entregues": 0, "pendentes": 0, "falhas": 0}
    sem_resposta: set[str] = set()
    for posicao in range(limite):
        if relogio() >= fim:
            break
        cheios = {chave for chave, n in _em_voo.items() if n >= ENTREGAS_SIMULTANEAS}
        vencidas = await pendentes_para_entrega(
            sessao,
            limite=1,
            exceto=sem_resposta | {c for c in cheios if isinstance(c, str)},
            exceto_tenants=[c for c in cheios if isinstance(c, uuid.UUID)],
            servico_primeiro=posicao % COTA_DO_SERVICO == COTA_DO_SERVICO - 1,
        )
        if not vencidas:
            break
        entrega = vencidas[0]
        chaves = (entrega.tenant_id, entrega.url_destino)
        if any(_em_voo[chave] >= ENTREGAS_SIMULTANEAS for chave in chaves):
            # Outra rodada ocupou a vaga durante a consulta acima.
            await sessao.rollback()
            continue
        _em_voo.update(chaves)
        try:
            await entregar(sessao, entrega, cliente=cliente)
        except Exception as exc:
            # Isolamento por entrega: uma falha inesperada não pode travar a fila
            # de todo mundo. O registro fica com o motivo e o laço continua.
            logger.exception("webhook_entrega_inesperada", extra={"entrega_id": str(entrega.id)})
            entrega.status = StatusWebhook.FALHOU
            entrega.ultimo_erro = f"erro inesperado: {descrever_erro(exc)}"
        finally:
            for chave in chaves:
                _em_voo[chave] -= 1
                if not _em_voo[chave]:
                    del _em_voo[chave]
        await sessao.commit()
        if entrega.status == StatusWebhook.ENTREGUE:
            contagem["entregues"] += 1
        elif entrega.status == StatusWebhook.FALHOU:
            contagem["falhas"] += 1
        else:
            contagem["pendentes"] += 1
        if (entrega.ultimo_erro or "").startswith(FALHA_DE_REDE):
            sem_resposta.add(entrega.url_destino)
    return contagem
