"""Constantes do Sistema Nacional NFS-e (leiautes 1.01 e 1.02 e janela da NT 009).

Fonte das URLs e das rotas: implementação de referência em Python analisada em
`docs/REFERENCIAS.md` (seção 1) e, para o leiaute 1.02, a página oficial de endereços das APIs
(`F-ADN-APIS-ENDERECOS-20261231` em `sources/manifest.yaml`). A URL base continua sobrescrevível por
variável de ambiente.

A janela temporal abaixo é a informação mais perigosa de errar: produção tem dois leiautes no ar (1.01 nos
endpoints antigos, 1.02 nos v2) e a Produção Restrita recebe o 1.02 nos endereços de sempre — ver ADR 0017.
"""

from __future__ import annotations

import ipaddress
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from enum import StrEnum
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.db.models.enums import AmbienteFiscal

logger = logging.getLogger(__name__)

#: Namespace do XML da NFS-e nacional. [CONFIRMADO] na referência.
NS_NFSE = "http://www.sped.fazenda.gov.br/nfse"
NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"


class VersaoLeiaute(StrEnum):
    """Versão do leiaute da NFS-e nacional (atributo `versao` da DPS, do pedido de evento e da NFS-e).

    Cada XSD aceita **uma** família: o `TSVer` de `tiposSimples_v1.01.xsd` casa `1\\.00|1\\.01` e o de
    `tiposSimples_v1.02.xsd` casa só `1\\.02`. Por isso a versão é decidida **por envio**, junto com o
    endereço que vai recebê-lo (ADR 0017): em produção, documento 1.02 só vai aos endpoints v2, e 1.01 só aos
    antigos; na Produção Restrita só sai documento 1.02.
    """

    V1_01 = "1.01"
    V1_02 = "1.02"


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

#: URLs da SEFIN Nacional. A de homologação não é a que as fontes oficiais mostram: a página de endereços e o manual do emissor
#: público v1.3 (`F-ADN-MANUAL-EMISSOR-PUBLICO-1.3`) listam `/API/SefinNacional/docs/index`, que é página de documentação. A
#: base usada aqui, `/SefinNacional`, respondeu com o envelope de erro da SEFIN em 25/11/2026 (`docs/REFERENCIAS.md`, §11).
#: A confirmar no primeiro teste real com o 1.02.
SEFIN_PRODUCAO = "https://sefin.nfse.gov.br/SefinNacional"
SEFIN_HOMOLOGACAO = "https://sefin.producaorestrita.nfse.gov.br/SefinNacional"

#: URLs do ADN (Ambiente de Dados Nacional): distribuição e parametrização.
ADN_PRODUCAO = "https://adn.nfse.gov.br"
ADN_HOMOLOGACAO = "https://adn.producaorestrita.nfse.gov.br"

#: Endpoints do leiaute 1.02 (Releases 1 a 3 da NT 009) em **produção**, "Ambiente 2 · v1.02": a página oficial
#: "APIs - Prod. Restrita e Produção" (fonte `F-ADN-APIS-ENDERECOS-20261231`, modificada em 18/12/2026) publica
#: o Swagger da SEFIN em `https://sefin.nfse.gov.br/v2/docs/index` e o do ADN em
#: `https://adn.nfse.gov.br/v2/docs/index.html`. A base de produção é o caminho antes de `/docs`, como em 1.01
#: (`/SefinNacional/docs` → `/SefinNacional`; `/contribuintes/docs` → `/contribuintes`). Na SEFIN de homologação essa regra não
#: vale (ver `SEFIN_HOMOLOGACAO`).
SEFIN_PRODUCAO_V2 = "https://sefin.nfse.gov.br/v2"
#: Prefixo da API dos contribuintes no ADN: `/v2` no leiaute 1.02 de produção, `/contribuintes` nos demais.
PREFIXO_ADN_CONTRIBUINTES_V1 = "/contribuintes"
PREFIXO_ADN_CONTRIBUINTES_V2 = "/v2"

#: Identificador da fonte em `sources/manifest.yaml` (a página fica no repositório, não na imagem de runtime).
FONTE_ENDERECOS = "F-ADN-APIS-ENDERECOS-20261231"

#: Rotas relativas sob `/v2` (`/nfse`, `/dps/{id}`, `/nfse/{chave}/eventos`, `/DFe/{nsu}`): inferidas das de 1.01.
#: O Swagger v2 exige certificado de cliente ICP-Brasil (o aperto de mão termina em `handshake failure` sem ele,
#: teste de 2026-12-13 registrado na fonte) e não foi lido. Pendência nomeada, não fato.
PENDENCIA_ROTAS_V2 = (
    "rotas relativas da API v2 inferidas das de 1.01: o Swagger https://sefin.nfse.gov.br/v2/docs/index exige "
    "certificado de cliente e não foi lido"
)


class LeiauteIndisponivel(ValueError):
    """O par (ambiente, versão do leiaute) não tem endpoint cadastrado."""


@dataclass(frozen=True, slots=True)
class EnderecosNfse:
    """Bases da SEFIN e do ADN para um ambiente e uma versão de leiaute, com a fonte de cada uma."""

    ambiente: AmbienteFiscal
    versao: VersaoLeiaute
    sefin: str
    adn: str
    prefixo_adn_contribuintes: str
    fonte: str
    pendencia: str | None = None


#: Registro dos endpoints da NFS-e nacional por (ambiente, versão). Nenhuma chamada real: só cadastro.
#: Na página, os rótulos "Ambiente 1 · v1.01" e "Ambiente 2 · v1.02" são da coluna PRODUÇÃO. A coluna PRODUÇÃO RESTRITA
#: traz um endereço por serviço, sem versão e sem `/v2`: é nele que o 1.02 é testado. Não há entrada (homologação, 1.01):
#: nada sai nem é consultado nessa versão lá (`app.nfse.leiaute.versao_no_ambiente`).
ENDERECOS: dict[tuple[AmbienteFiscal, VersaoLeiaute], EnderecosNfse] = {
    (AmbienteFiscal.PRODUCAO, VersaoLeiaute.V1_01): EnderecosNfse(
        AmbienteFiscal.PRODUCAO,
        VersaoLeiaute.V1_01,
        SEFIN_PRODUCAO,
        ADN_PRODUCAO,
        PREFIXO_ADN_CONTRIBUINTES_V1,
        FONTE_ENDERECOS,
    ),
    (AmbienteFiscal.HOMOLOGACAO, VersaoLeiaute.V1_02): EnderecosNfse(
        AmbienteFiscal.HOMOLOGACAO,
        VersaoLeiaute.V1_02,
        SEFIN_HOMOLOGACAO,
        ADN_HOMOLOGACAO,
        PREFIXO_ADN_CONTRIBUINTES_V1,
        FONTE_ENDERECOS,
    ),
    (AmbienteFiscal.PRODUCAO, VersaoLeiaute.V1_02): EnderecosNfse(
        AmbienteFiscal.PRODUCAO,
        VersaoLeiaute.V1_02,
        SEFIN_PRODUCAO_V2,
        ADN_PRODUCAO,
        PREFIXO_ADN_CONTRIBUINTES_V2,
        FONTE_ENDERECOS,
        PENDENCIA_ROTAS_V2,
    ),
}


def enderecos(ambiente: AmbienteFiscal, versao: VersaoLeiaute) -> EnderecosNfse:
    """Endpoints do par (ambiente, versão); `LeiauteIndisponivel` se o par não está cadastrado."""
    chave = (AmbienteFiscal(ambiente), VersaoLeiaute(versao))
    try:
        return ENDERECOS[chave]
    except KeyError:
        raise LeiauteIndisponivel(
            f"não há endpoint cadastrado do leiaute {chave[1].value} da NFS-e para {chave[0].value} "
            f"(ADR 0017; fonte: {FONTE_ENDERECOS})"
        ) from None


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


def sefin_url(ambiente: AmbienteFiscal, versao: VersaoLeiaute) -> str:
    """URL base da SEFIN Nacional para o ambiente e a versão do leiaute.

    `ValueError` fora do enum (nunca homologação por omissão); `LeiauteIndisponivel` para par sem endpoint.
    """
    return enderecos(ambiente, versao).sefin


def adn_url(ambiente: AmbienteFiscal, versao: VersaoLeiaute) -> str:
    """URL base do ADN para o ambiente e a versão; mesmas recusas de `sefin_url`."""
    return enderecos(ambiente, versao).adn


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
    """Estrutura do **1.01** vigente no ambiente, na data informada: a anterior ou a da NT 009.

    Não diz a versão do documento, que é de `app.nfse.leiaute.versao_para_emissao`: o 1.02 é sempre a da NT 009.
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


#: Grupo da DPS em que está quem a emite, por `tpEmit`: 1 prestador, 2 tomador, 3 intermediário.
GRUPO_DO_EMITENTE = {"1": "prest", "2": "toma", "3": "interm"}
