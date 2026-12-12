"""Constantes do Sistema Nacional NFS-e (leiaute 1.01 e janela da NT 009).

Fonte das URLs e das rotas: implementação de referência em Python analisada em
`docs/REFERENCIAS.md` (seção 1). Não há, nesta execução, acesso à documentação
oficial — por isso cada fato carrega etiqueta e a URL base é sempre
sobrescrevível por variável de ambiente.

A janela temporal abaixo é a informação mais perigosa de errar: hoje a produção
usa um leiaute e a homologação já usa outro.
"""

from __future__ import annotations

import ipaddress
import logging
import re
from datetime import datetime, timedelta, timezone, tzinfo
from enum import StrEnum
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.db.models.enums import AmbienteFiscal

logger = logging.getLogger(__name__)

#: Namespace do XML da NFS-e nacional. [CONFIRMADO] na referência.
NS_NFSE = "http://www.sped.fazenda.gov.br/nfse"
NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"

#: Versão do leiaute. [CONFIRMADO] na referência.
VERSAO_LEIAUTE = "1.01"

#: Faixa de série permitida para emissão por API. Fora dela: rejeição E0010.
#: [CONFIRMADO] na referência.
SERIE_API_MIN = 1
SERIE_API_MAX = 49_999

#: Consulta pública de uma NFS-e pela chave (abre no navegador).
URL_CONSULTA_PUBLICA = "https://www.nfse.gov.br/ConsultaPublica/?tpc=1&chave={chave}"

#: Hosts oficiais concretos usados por SEFIN/ADN nos dois ambientes.
HOSTS_OFICIAIS = (
    "sefin.nfse.gov.br",
    "adn.nfse.gov.br",
    "sefin.producaorestrita.nfse.gov.br",
    "adn.producaorestrita.nfse.gov.br",
)

#: URLs da SEFIN Nacional. [CONFIRMADO] na referência; [A VALIDAR] contra
#: documentação oficial, porque a referência também não cita fonte primária.
SEFIN_PRODUCAO = "https://sefin.nfse.gov.br/SefinNacional"
SEFIN_HOMOLOGACAO = "https://sefin.producaorestrita.nfse.gov.br/SefinNacional"

#: URLs do ADN (Ambiente de Dados Nacional): distribuição e parametrização.
ADN_PRODUCAO = "https://adn.nfse.gov.br"
ADN_HOMOLOGACAO = "https://adn.producaorestrita.nfse.gov.br"


def _fuso_brasil() -> tzinfo:
    """Fuso de Brasília, com fallback explícito.

    O `zoneinfo` do Windows depende do pacote `tzdata` (dependência declarada em
    `pyproject.toml`). Se ele faltar mesmo assim, o fallback é UTC-3 fixo — que é
    exato na prática desde o fim do horário de verão brasileiro em 2019, mas não
    é a mesma coisa que um fuso IANA. O aviso no log evita que a diferença passe
    silenciosa.
    """
    try:
        return ZoneInfo("America/Sao_Paulo")
    except ZoneInfoNotFoundError:  # pragma: no cover - ambiente sem tzdata
        logger.warning(
            "tzdata ausente: usando UTC-3 fixo. Instale `tzdata` para fuso IANA correto."
        )
        return timezone(timedelta(hours=-3), "America/Sao_Paulo")


FUSO_BR = _fuso_brasil()


# O ``tpAmb`` da DPS e dos eventos (``TSTipoAmbiente``: 1 = produção, 2 = homologação/Produção Restrita) é o
# mesmo domínio dos DF-e: vem de ``app.core.ambiente.tp_amb``, sem cópia local.
_SEFIN = {AmbienteFiscal.PRODUCAO: SEFIN_PRODUCAO, AmbienteFiscal.HOMOLOGACAO: SEFIN_HOMOLOGACAO}
_ADN = {AmbienteFiscal.PRODUCAO: ADN_PRODUCAO, AmbienteFiscal.HOMOLOGACAO: ADN_HOMOLOGACAO}


def sefin_url(ambiente: AmbienteFiscal) -> str:
    """URL base da SEFIN Nacional para o ambiente; `ValueError` fora do enum (nunca homologação por omissão)."""
    return _SEFIN[AmbienteFiscal(ambiente)]


def adn_url(ambiente: AmbienteFiscal) -> str:
    """URL base do ADN para o ambiente; `ValueError` fora do enum (nunca homologação por omissão)."""
    return _ADN[AmbienteFiscal(ambiente)]


def host_permitido(
    url: str,
    *,
    permitir_override: bool = False,
    hosts_allowlist: tuple[str, ...] = (),
) -> bool:
    """Valida destino HTTPS oficial ou host de override explicitamente autorizado."""
    from urllib.parse import urlsplit

    try:
        partes = urlsplit(url)
        host = partes.hostname
        porta = partes.port
    except ValueError:
        return False
    if (
        partes.scheme.lower() != "https"
        or host is None
        or partes.username is not None
        or partes.password is not None
        or partes.netloc.rsplit("@", 1)[-1].endswith(":")
        or porta not in (None, 443)
        or host.endswith(".")
        or "%" in host
        or any(ord(caractere) < 32 for caractere in url)
    ):
        return False

    host = host.lower()
    if host in HOSTS_OFICIAIS:
        return True
    if not permitir_override:
        return False
    # Reject Unicode hostnames: stdlib IDNA 2003 may produce a different host
    # than HTTPX's IDNA 2008 handling. Require explicit ASCII A-labels instead.
    if not host.isascii():
        return False

    allowlist: set[str] = set()
    for item in hosts_allowlist:
        candidato = item.strip().lower()
        if not candidato or not candidato.isascii() or candidato.endswith(".") or "%" in candidato:
            continue
        try:
            ip = ipaddress.ip_address(candidato)
        except ValueError:
            if (
                "/" in candidato
                or ":" in candidato
                or "@" in candidato
                or re.fullmatch(r"[0-9.]+", candidato)
            ):
                continue
            try:
                candidato_ascii = candidato.encode("idna").decode("ascii")
            except UnicodeError:
                continue
            if len(candidato_ascii) > 253 or any(
                not label
                or len(label) > 63
                or re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label) is None
                for label in candidato_ascii.split(".")
            ):
                continue
            allowlist.add(candidato_ascii)
        else:
            if not isinstance(ip, ipaddress.IPv6Address) or ip.ipv4_mapped is None:
                allowlist.add(ip.compressed)

    try:
        ip_destino = ipaddress.ip_address(host)
    except ValueError:
        try:
            host_ascii = host.encode("idna").decode("ascii")
        except UnicodeError:
            return False
        if len(host_ascii) > 253 or any(
            not label
            or len(label) > 63
            or re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label) is None
            for label in host_ascii.split(".")
        ):
            return False
        return host_ascii in allowlist
    if isinstance(ip_destino, ipaddress.IPv6Address) and ip_destino.ipv4_mapped is not None:
        return False
    return ip_destino.is_global and ip_destino.compressed in allowlist


# ---------------------------------------------------------------------------
# Janela de leiaute (NT 009)
# ---------------------------------------------------------------------------
# A NT 009 acrescenta `finNFSe` em `infDPS`, CST/cClassTrib em
# `IBSCBS/valores/trib` e `vAjusteBC`. Entrou na Produção Restrita (homologação)
# em 20/10/2026 e entra na Produção em 01/12/2026; o leiaute anterior vale na
# produção até 30/11/2026. [CONFIRMADO] na referência (comunicado CGNFS-e de
# 20/10/2026 citado lá); [A VALIDAR] contra o comunicado oficial.
LEIAUTE_ANTERIOR = "v1_01"
LEIAUTE_NT009 = "v1_01_nt009"
INICIO_NT009_PRODUCAO = datetime(2026, 12, 1, tzinfo=FUSO_BR)


def leiaute(ambiente: AmbienteFiscal, quando: datetime | None = None) -> str:
    """Identificador do leiaute vigente no ambiente, na data informada.

    Homologação já está inteira na NT 009. Produção muda em 01/12/2026. Sem data,
    usa agora — e é por isso que o `quando` é explícito no teste: a resposta muda
    de acordo com o dia.
    """
    if ambiente is AmbienteFiscal.HOMOLOGACAO:
        return LEIAUTE_NT009
    momento = quando or datetime.now(FUSO_BR)
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=FUSO_BR)
    return LEIAUTE_NT009 if momento >= INICIO_NT009_PRODUCAO else LEIAUTE_ANTERIOR


class TipoEvento(StrEnum):
    """Tipos de evento da NFS-e nacional.

    [INFERIDO] a partir da nomenclatura usada na referência; os códigos exatos
    aceitos pela SEFIN precisam de confirmação em homologação.
    """

    CANCELAMENTO = "CANCELAMENTO"
    CANCELAMENTO_POR_SUBSTITUICAO = "CANCELAMENTO_POR_SUBSTITUICAO"
    CONFIRMACAO = "CONFIRMACAO"
    REJEICAO = "REJEICAO"
    ANULACAO_REJEICAO = "ANULACAO_REJEICAO"
