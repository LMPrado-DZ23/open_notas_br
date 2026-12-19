"""Revogação do A1 e das ACs da cadeia por LCR, a partir dos endereços do próprio certificado (ADR 0040).

Por que só LCR: no pacote oficial das ACs credenciadas (`ACcompactado.zip`, 186 certificados), **todos** publicam
ponto de distribuição de LCR por `http://` e **nenhum** declara OCSP. Consultar OCSP seria código sem caminho real
na cadeia ICP-Brasil que temos como fonte.

Garantias desta consulta:

- endereço vem da extensão `cRLDistributionPoints` do certificado conferido, nunca do cliente;
- o destino passa pela mesma proteção contra SSRF dos webhooks (`validar_destino_resolvido`): endereço interno,
  loopback, link-local e afins são recusados antes de qualquer conexão, e ela vai ao endereço validado;
- tamanho e tempo têm teto (`CERTIFICADO_REVOGACAO_LIMITE_BYTES`, `CERTIFICADO_REVOGACAO_TIMEOUT_S`), sem seguir
  redirecionamento;
- a LCR só vale se a assinatura bater com a chave da AC emissora e se ainda estiver dentro do `nextUpdate`;
- LCR válida fica em cache até o `nextUpdate` (com teto); falha fica em cache curto, para a indisponibilidade de
  um terceiro não pesar em toda emissão.

Indisponibilidade **não** vira "revogado" nem "bom": vira `INDETERMINADA`, com o motivo — a política do que fazer
com isso é de quem chama (`app/certificates/service.py`).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from itertools import pairwise
from typing import cast

import httpx
from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.types import CertificateIssuerPublicKeyTypes

from app.core.config import Settings
from app.webhooks import service as destino

logger = logging.getLogger(__name__)

#: Teto de entradas no cache. Cada AC tem uma ou duas LCRs; o teto só impede crescimento sem limite.
MAXIMO_NO_CACHE = 512


#: O que a `cryptography` levanta com algoritmo, tipo de chave ou extensão que ela não lê. O arquivo é de terceiro: não
#: conseguir conferir é não ter prova, não erro do motor.
NAO_VERIFICAVEL = (
    UnsupportedAlgorithm,
    ValueError,
    TypeError,
    x509.DuplicateExtension,
    x509.UnsupportedGeneralNameType,
)


class SituacaoRevogacao(StrEnum):
    BOA = "BOA"
    REVOGADA = "REVOGADA"
    INDETERMINADA = "INDETERMINADA"


class ErroDeConsulta(Exception):
    """A LCR não pôde ser obtida ou não serve. A mensagem é o motivo, curto e sem dado do cliente."""


@dataclass(frozen=True)
class Resultado:
    situacao: SituacaoRevogacao
    #: Motivo curto, sem dado do cliente: vai para log e para a trilha de auditoria.
    motivo: str
    #: Até quando o resultado pode ser reaproveitado.
    valido_ate: datetime


@dataclass(frozen=True)
class Pedido:
    url: str
    limite_bytes: int
    timeout_s: float


Transporte = Callable[[Pedido], Awaitable[bytes]]


async def baixar_http(
    pedido: Pedido, *, transporte_httpx: httpx.AsyncBaseTransport | None = None
) -> bytes:
    """GET sem redirecionamento, que aborta ao passar do limite de bytes ou do tempo **total**.

    O tempo do `httpx` é por espera de rede: servidor que pinga um pedaço por vez nunca o estoura. O teto daqui vale
    para o download inteiro.
    """
    try:
        async with asyncio.timeout(pedido.timeout_s):
            return await _baixar(pedido, transporte_httpx)
    except TimeoutError as exc:
        raise ErroDeConsulta("tempo_esgotado") from exc


async def _baixar(pedido: Pedido, transporte_httpx: httpx.AsyncBaseTransport | None) -> bytes:
    async with (
        httpx.AsyncClient(
            timeout=pedido.timeout_s,
            follow_redirects=False,
            transport=transporte_httpx or destino.transporte_de_saida(pedido.url),
        ) as cliente,
        cliente.stream("GET", pedido.url) as resposta,
    ):
        if resposta.status_code != 200:
            raise ErroDeConsulta(f"status_{resposta.status_code}")
        corpo = bytearray()
        async for pedaco in resposta.aiter_bytes():
            corpo.extend(pedaco)
            if len(corpo) > pedido.limite_bytes:
                raise ErroDeConsulta("lcr_grande_demais")
        return bytes(corpo)


#: Transporte usado de fato. Os testes trocam por um dublê: nenhum teste fala com a rede externa.
transporte: Transporte = baixar_http

#: (url, emissor) → (LCR já conferida, motivo da falha, até quando vale). Falha guarda `None`. O emissor entra na
#: chave porque a LCR só foi conferida contra ele.
_cache: dict[str, tuple[x509.CertificateRevocationList | None, str, datetime]] = {}


def limpar_cache() -> None:
    _cache.clear()


def _guardar(
    chave: str, lcr: x509.CertificateRevocationList | None, motivo: str, ate: datetime
) -> None:
    if len(_cache) >= MAXIMO_NO_CACHE:
        _cache.pop(next(iter(_cache)))
    _cache[chave] = (lcr, motivo, ate)


def enderecos_de_lcr(certificado: x509.Certificate) -> list[str]:
    try:
        pontos = certificado.extensions.get_extension_for_class(x509.CRLDistributionPoints).value
    except x509.ExtensionNotFound:
        return []
    return [
        nome.value
        for ponto in pontos
        for nome in (ponto.full_name or [])
        if isinstance(nome, x509.UniformResourceIdentifier)
        and nome.value.lower().startswith(("http://", "https://"))
    ]


def _ler_lcr(bruto: bytes) -> x509.CertificateRevocationList:
    try:
        if bruto.lstrip().startswith(b"-----BEGIN"):
            return x509.load_pem_x509_crl(bruto)
        return x509.load_der_x509_crl(bruto)
    except ValueError as exc:
        raise ErroDeConsulta("lcr_ilegivel") from exc


def _conferir_lcr(
    lcr: x509.CertificateRevocationList, emissor: x509.Certificate, agora: datetime
) -> datetime:
    """Confere emissor, assinatura e vigência. Devolve o `nextUpdate`."""
    if lcr.issuer != emissor.subject:
        raise ErroDeConsulta("lcr_de_outro_emissor")
    # O emissor já assinou o elo de baixo (`icp_brasil.construir_cadeia`): a chave dele é de assinatura, não de
    # acordo de chaves — o `cast` registra isso para o verificador de tipos.
    chave = cast(CertificateIssuerPublicKeyTypes, emissor.public_key())
    if not lcr.is_signature_valid(chave):
        raise ErroDeConsulta("lcr_assinatura_invalida")
    proxima = lcr.next_update_utc
    if proxima is None or agora >= proxima:
        raise ErroDeConsulta("lcr_desatualizada")
    if agora < lcr.last_update_utc:
        raise ErroDeConsulta("lcr_do_futuro")
    for extensao in lcr.extensions:
        if isinstance(extensao.value, x509.DeltaCRLIndicator):
            # Delta só lista o que mudou desde a LCR base: ausência nela não é "não revogado".
            raise ErroDeConsulta("lcr_delta")
        if extensao.critical and not isinstance(extensao.value, x509.IssuingDistributionPoint):
            raise ErroDeConsulta("lcr_extensao_critica_desconhecida")
    return proxima


def _ca(certificado: x509.Certificate) -> bool:
    try:
        return certificado.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    except x509.ExtensionNotFound:
        return False


def _fora_do_escopo(
    lcr: x509.CertificateRevocationList, certificado: x509.Certificate, url: str
) -> str | None:
    """Motivo pelo qual esta LCR não fala sobre `certificado` (issuingDistributionPoint), ou `None`."""
    try:
        escopo = lcr.extensions.get_extension_for_class(x509.IssuingDistributionPoint).value
    except x509.ExtensionNotFound:
        return None
    if escopo.indirect_crl:
        return "lcr_indireta"
    if escopo.only_some_reasons is not None:
        return "lcr_parcial_por_motivo"
    if (
        escopo.only_contains_attribute_certs
        or (escopo.only_contains_ca_certs and not _ca(certificado))
        or (escopo.only_contains_user_certs and _ca(certificado))
        # Nome relativo ao emissor não se compara com a URL consultada: sem prova de que cobre este ponto.
        or escopo.relative_name is not None
        or (escopo.full_name is not None and url not in [n.value for n in escopo.full_name])
    ):
        return "lcr_fora_do_escopo"
    return None


async def _lcr(
    url: str, emissor: x509.Certificate, conf: Settings, agora: datetime
) -> x509.CertificateRevocationList:
    chave = f"{url}|{emissor.fingerprint(hashes.SHA256()).hex()}"
    guardado = _cache.get(chave)
    if guardado is not None and agora < guardado[2]:
        lcr, motivo, _ = guardado
        if lcr is None:
            raise ErroDeConsulta(motivo)
        return lcr
    try:
        try:
            await destino.validar_destino_resolvido(url)
        except destino.ErroWebhook as exc:
            raise ErroDeConsulta("endereco_recusado") from exc
        try:
            bruto = await transporte(
                Pedido(
                    url=url,
                    limite_bytes=conf.certificado_revogacao_limite_bytes,
                    timeout_s=conf.certificado_revogacao_timeout_s,
                )
            )
        except httpx.HTTPError as exc:
            raise ErroDeConsulta("indisponivel") from exc
        except httpx.InvalidURL as exc:
            raise ErroDeConsulta("endereco_invalido") from exc
        lcr = _ler_lcr(bruto)
        try:
            proxima = _conferir_lcr(lcr, emissor, agora)
        except NAO_VERIFICAVEL as exc:
            raise ErroDeConsulta("lcr_nao_verificavel") from exc
    except ErroDeConsulta as exc:
        _guardar(
            chave,
            None,
            str(exc),
            agora + timedelta(seconds=conf.certificado_revogacao_cache_falha_s),
        )
        raise
    _guardar(
        chave,
        lcr,
        "",
        min(proxima, agora + timedelta(seconds=conf.certificado_revogacao_cache_max_s)),
    )
    return lcr


async def consultar(
    certificado: x509.Certificate, emissor: x509.Certificate, *, conf: Settings, agora: datetime
) -> Resultado:
    """Situação de `certificado` na LCR de `emissor`. Tenta cada endereço até um responder."""
    urls = enderecos_de_lcr(certificado)
    falha_ate = agora + timedelta(seconds=conf.certificado_revogacao_cache_falha_s)
    if not urls:
        return Resultado(SituacaoRevogacao.INDETERMINADA, "sem_endereco_de_lcr", falha_ate)
    motivos: list[str] = []
    for url in urls:
        try:
            lcr = await _lcr(url, emissor, conf, agora)
        except ErroDeConsulta as exc:
            motivos.append(str(exc))
            continue
        if (motivo := _fora_do_escopo(lcr, certificado, url)) is not None:
            motivos.append(motivo)
            continue
        ate = min(
            lcr.next_update_utc or agora,
            agora + timedelta(seconds=conf.certificado_revogacao_cache_max_s),
        )
        if lcr.get_revoked_certificate_by_serial_number(certificado.serial_number) is not None:
            return Resultado(SituacaoRevogacao.REVOGADA, "consta_na_lcr", ate)
        return Resultado(SituacaoRevogacao.BOA, "fora_da_lcr", ate)
    return Resultado(SituacaoRevogacao.INDETERMINADA, ",".join(sorted(set(motivos))), falha_ate)


async def consultar_cadeia(
    cadeia: tuple[x509.Certificate, ...], *, conf: Settings, agora: datetime
) -> Resultado:
    """Revogação de cada elo que não é a raiz, cada um na LCR do elo de cima.

    Um elo revogado decide (`REVOGADA`); senão, um elo indeterminado decide (`INDETERMINADA`); senão, `BOA`. O
    resultado vale até o menor prazo entre os elos.
    """
    resultados = [
        await consultar(elo, emissor, conf=conf, agora=agora) for elo, emissor in pairwise(cadeia)
    ]
    ate = min(r.valido_ate for r in resultados)
    for situacao in (SituacaoRevogacao.REVOGADA, SituacaoRevogacao.INDETERMINADA):
        motivos = [r.motivo for r in resultados if r.situacao is situacao]
        if motivos:
            return Resultado(situacao, ",".join(sorted(set(motivos))), ate)
    return Resultado(SituacaoRevogacao.BOA, "fora_da_lcr", ate)


__all__ = [
    "ErroDeConsulta",
    "Pedido",
    "Resultado",
    "SituacaoRevogacao",
    "baixar_http",
    "consultar",
    "consultar_cadeia",
    "enderecos_de_lcr",
    "limpar_cache",
]
