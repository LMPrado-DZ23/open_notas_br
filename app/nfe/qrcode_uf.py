"""Registry do QR Code da NFC-e por UF: versão aceita (com vigência) e URL pública, cada linha com a fonte.

Versões, iguais para as 27 UFs:

- **v3** (sem CSC; off-line com assinatura RSA-SHA1 do A1): aceita em todas as UFs. Fonte: NT 2025.001 v1.03,
  "Histórico de Alterações / Cronograma" (p. 2), versão 1.01: "Removida RV ZX02-220, considerando que todas as UF
  irão disponibilizar o layout do qrCode v3", implantação "Até 02/06/2025" (teste) e "Até 01/09/2025" (produção).
  Antes dessas datas a RV ZX02-220 (rejeição 407, "Parâmetro por UF") podia recusar o v3: o registry não aceita o
  v3 antes delas.
- **v2** (CSC + hash SHA-1): continua aceito, sem data de fim. Fonte: NT 2025.001 v1.03 §02.1 (p. 5), "Futuramente
  (sem data definida) está prevista a eliminação do CSC"; §02.2: para emitente CNPJ "é opção da empresa adotar esse
  novo leiaute do QR-Code, ou não". Recusado para emitente pessoa física: RV ZX02-224 (p. 11), rejeição 444.
  O motor monta o v2 só na emissão normal (tpEmis 1): a off-line sai sempre em v3, assinada pelo A1 do cofre (§02.1: o
  controle por assinatura é "unicamente para as NFC-e emitidas em Contingência").

URL pública do QR Code e da consulta pela chave (`urlChave`), por UF e ambiente:

- **Portal Nacional da NFC-e** (`data/nfce_qrcode_uf.json`, gerado por `scripts.extrair_qrcode_nfce` das páginas
  versionadas em `sources/oficiais/nfce-qrcode-uf-2026-12-15/`), com a vigência que a página publica ("até" e
  "a partir de": GO, MG, PB, RJ e RN). No período em que dois endereços valem, os dois são aceitos;
- **SP**: a página da própria SEFAZ-SP (`URLS_SP`); a conferência com o Portal Nacional está no JSON;
- **linha não utilizável** (endereço sem esquema, com espaço, truncado ou com parâmetro de exemplo: AM e MA): o motor
  não conserta nem adivinha; usa a URL do pedido como veio, e sem ela recusa.

Com a fonte, a URL do pedido tem de estar entre as vigentes na data de emissão (recusa antes de numerar); sem URL no
pedido, o motor preenche com a primeira vigente. A `urlChave` sai como a página mostra (com ou sem esquema) e é
conferida sem o esquema.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from functools import cache
from pathlib import Path
from urllib.parse import SplitResult, urlsplit

from app.core.ufs import siglas

ARQUIVO = Path(__file__).resolve().parents[2] / "data" / "nfce_qrcode_uf.json"

FONTE_V3 = (
    "NT 2025.001 v1.03, Histórico de Alterações (p. 2), versão 1.01: RV ZX02-220 removida, v3 em todas as UF; "
    "implantação até 02/06/2025 (teste) e 01/09/2025 (produção)"
)
FONTE_V2 = (
    "NT 2025.001 v1.03 §02.1 e §02.2 (p. 5): eliminação do CSC 'sem data definida'; v2 opcional para CNPJ; "
    "RV ZX02-224 (p. 11, rejeição 444): v2 recusado para pessoa física"
)
FONTE_URL_SP = (
    "SEFAZ-SP, Portal NFC-e, URL WebServices (sources/oficiais/nfce-epec-sp-2026-12-15/URLWebServices.html), "
    "itens 2 (URL QR Code) e 3 (Consulta Pública)"
)
FONTE_URL_NACIONAL = (
    "Portal Nacional da NFC-e: URL por UF utilizada no QR Code e Consulte sua Nota "
    "(sources/oficiais/nfce-qrcode-uf-2026-12-15, data/nfce_qrcode_uf.json)"
)


class QrCodeRecusado(ValueError):
    """Versão ou URL do QR Code que a fonte não permite para a UF; a mensagem cita a fonte."""


@dataclass(frozen=True, slots=True)
class VersaoQr:
    versao: str
    #: Primeiro dia em que a fonte garante a versão: `tpAmb` "1" (produção) e "2" (homologação).
    desde: dict[str, date]
    #: Último dia de aceite; `None` quando a fonte não traz data de fim.
    ate: date | None
    fonte: str
    aceita_pessoa_fisica: bool


@dataclass(frozen=True, slots=True)
class UrlVigente:
    url: str
    desde: date | None = None
    ate: date | None = None

    def vale_em(self, dia: date) -> bool:
        return (self.desde is None or dia >= self.desde) and (self.ate is None or dia <= self.ate)


@dataclass(frozen=True, slots=True)
class RegraQrUf:
    uf: str
    versoes: tuple[VersaoQr, ...]
    #: Endereços do QR Code por `tpAmb`; ausente quando a linha da fonte não é utilizável (`motivos`).
    urls_qrcode: dict[str, tuple[UrlVigente, ...]] = field(default_factory=dict)
    #: `urlChave` por `tpAmb`, como a fonte mostra.
    urls_consulta: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: Por que a linha do QR Code de um ambiente não é utilizável (texto da fonte e motivo).
    motivos: dict[str, str] = field(default_factory=dict)
    fonte_url: str = FONTE_URL_NACIONAL


@dataclass(frozen=True, slots=True)
class UrlsDoQr:
    url_qrcode: str
    url_consulta: str


V3 = VersaoQr(
    versao="3",
    desde={"1": date(2025, 9, 1), "2": date(2025, 6, 2)},
    ate=None,
    fonte=FONTE_V3,
    aceita_pessoa_fisica=True,
)
V2 = VersaoQr(
    versao="2",
    desde={"1": date.min, "2": date.min},
    ate=None,
    fonte=FONTE_V2,
    aceita_pessoa_fisica=False,
)

#: Página da SEFAZ-SP: URL QR Code (item 2) e Consulta Pública (item 3), por `tpAmb`.
URLS_SP: dict[str, dict[str, tuple[str, ...]]] = {
    "qrcode": {
        "1": (
            "https://www.nfce.fazenda.sp.gov.br/NFCeConsultaPublica/Paginas/ConsultaQRCode.aspx",
            "https://www.nfce.fazenda.sp.gov.br/qrcode",
        ),
        "2": (
            "https://www.homologacao.nfce.fazenda.sp.gov.br/NFCeConsultaPublica/Paginas/ConsultaQRCode.aspx",
            "https://www.homologacao.nfce.fazenda.sp.gov.br/qrcode",
        ),
    },
    "consulta": {
        "1": ("https://www.nfce.fazenda.sp.gov.br/NFCeConsultaPublica",),
        "2": (
            "https://www.homologacao.nfce.fazenda.sp.gov.br/NFCeConsultaPublica",
            "https://www.homologacao.nfce.fazenda.sp.gov.br/consulta",
        ),
    },
}


def _dia(valor: str | None) -> date | None:
    return date.fromisoformat(valor) if valor else None


def _da_fonte(uf: str, dado: dict) -> RegraQrUf:
    qrcode: dict[str, tuple[UrlVigente, ...]] = {}
    motivos: dict[str, str] = {}
    for ambiente, linha in dado["qrcode"].items():
        if linha["utilizavel"]:
            qrcode[ambiente] = tuple(
                UrlVigente(u["url"], _dia(u["desde"]), _dia(u["ate"])) for u in linha["urls"]
            )
        else:
            motivos[ambiente] = f"{linha['motivo']} (página: {linha['texto']!r})"
    consulta = {ambiente: tuple(urls) for ambiente, urls in dado["consulta"].items()}
    return RegraQrUf(
        uf=uf, versoes=(V3, V2), urls_qrcode=qrcode, urls_consulta=consulta, motivos=motivos
    )


def _regras() -> dict[str, RegraQrUf]:
    dados = json.loads(ARQUIVO.read_text(encoding="utf-8"))["ufs"]
    regras = {uf: _da_fonte(uf, dados[uf]) for uf in sorted(siglas())}
    regras["SP"] = RegraQrUf(
        uf="SP",
        versoes=(V3, V2),
        urls_qrcode={
            ambiente: tuple(UrlVigente(url) for url in urls)
            for ambiente, urls in URLS_SP["qrcode"].items()
        },
        urls_consulta=URLS_SP["consulta"],
        fonte_url=FONTE_URL_SP,
    )
    return regras


@cache
def registry() -> dict[str, RegraQrUf]:
    """As 27 UFs, lidas do JSON gerado na primeira consulta (o extrator importa este módulo antes de o JSON existir)."""
    return _regras()


def regra(uf: str) -> RegraQrUf:
    try:
        return registry()[uf.upper()]
    except KeyError as exc:
        raise QrCodeRecusado(f"UF {uf!r} desconhecida: sem regra de QR Code") from exc


def _partes(url: str) -> SplitResult:
    try:
        return urlsplit(url)
    except ValueError as exc:
        raise QrCodeRecusado("URL do QR Code malformada (host ou colchetes inválidos)") from exc


def _base(url: str) -> str:
    """URL sem a query (`?p=`), sem o `?` e sem a barra final: é o endereço que a fonte publica."""
    partes = _partes(url)
    return f"{partes.scheme}://{partes.netloc}{partes.path}".rstrip("/")


def _sem_esquema(url: str) -> str:
    """`urlChave` comparada sem o esquema: a página mostra a maioria sem ele."""
    sem = url.split("://", 1)[-1]
    return sem.rstrip("/").lower()


def _bases(urls: tuple[UrlVigente, ...], dia: date) -> tuple[str, ...]:
    return tuple(_base(u.url) for u in urls if u.vale_em(dia))


def _conferir_versao(
    linha: RegraQrUf, *, tp_amb: str, versao: str, tp_emis: str, pessoa_fisica: bool, hoje: date
) -> None:
    if tp_emis != "1" and versao != "3":
        raise QrCodeRecusado(
            "o QR Code v2 só é montado na emissão normal (tpEmis 1): a off-line sai em v3, assinada pelo "
            "certificado do emitente (NT 2025.001 §02.1)"
        )
    definicao = next((v for v in linha.versoes if v.versao == versao), None)
    if definicao is None:
        raise QrCodeRecusado(f"versão {versao!r} do QR Code não existe no registry de {linha.uf}")
    if pessoa_fisica and not definicao.aceita_pessoa_fisica:
        raise QrCodeRecusado(
            f"QR Code v{versao} recusado para emitente pessoa física ({definicao.fonte})"
        )
    if hoje < definicao.desde[tp_amb] or (definicao.ate is not None and hoje > definicao.ate):
        raise QrCodeRecusado(
            f"QR Code v{versao} fora da vigência em {linha.uf} (tpAmb {tp_amb}) em {hoje:%d/%m/%Y} "
            f"({definicao.fonte})"
        )


def _url_qrcode(linha: RegraQrUf, tp_amb: str, pedida: str | None, hoje: date) -> str:
    urls = linha.urls_qrcode.get(tp_amb)
    if urls is None:
        # Linha da fonte não utilizável: nada é consertado; vale a URL do pedido, e sem ela não há o que usar.
        if pedida is None:
            raise QrCodeRecusado(
                f"sem URL do QR Code utilizável para {linha.uf} (tpAmb {tp_amb}): "
                f"{linha.motivos.get(tp_amb, 'linha ausente')}; informe url_qrcode"
            )
        partes = _partes(pedida)
        if partes.scheme not in {"http", "https"} or not partes.hostname:
            raise QrCodeRecusado(
                f"URL do QR Code de {linha.uf} (tpAmb {tp_amb}) precisa ser http ou https com host"
            )
        return pedida
    vigentes = _bases(urls, hoje)
    if not vigentes:
        raise QrCodeRecusado(
            f"nenhuma URL do QR Code de {linha.uf} (tpAmb {tp_amb}) vigente em {hoje:%d/%m/%Y} ({linha.fonte_url})"
        )
    if pedida is None:
        return vigentes[0]
    if _base(pedida) not in vigentes:
        raise QrCodeRecusado(
            f"URL de QR Code de {linha.uf} (tpAmb {tp_amb}) fora da fonte oficial em {hoje:%d/%m/%Y}: use uma de "
            f"{', '.join(vigentes)} ({linha.fonte_url})"
        )
    return pedida


def _url_consulta(linha: RegraQrUf, tp_amb: str, pedida: str | None) -> str:
    oficiais = linha.urls_consulta[tp_amb]
    if pedida is None:
        return oficiais[0]
    esquema = pedida.split("://", 1)[0].lower() if "://" in pedida else ""
    if esquema not in {"", "http", "https"}:
        raise QrCodeRecusado(
            f"URL de consulta pela chave de {linha.uf} (tpAmb {tp_amb}) só sem esquema, http ou https"
        )
    if _sem_esquema(pedida) not in {_sem_esquema(url) for url in oficiais}:
        raise QrCodeRecusado(
            f"URL de consulta pela chave de {linha.uf} (tpAmb {tp_amb}) fora da fonte oficial: use uma de "
            f"{', '.join(oficiais)} ({linha.fonte_url})"
        )
    return pedida


def resolver(
    *,
    uf: str,
    tp_amb: str,
    versao: str,
    url_qrcode: str | None,
    url_consulta: str | None,
    tp_emis: str,
    pessoa_fisica: bool,
    hoje: date,
) -> UrlsDoQr:
    """Confere versão e URLs do pedido contra o registry e devolve as URLs da nota (as do pedido ou as da fonte).

    Recusa com a fonte citada; nada aqui reserva número."""
    linha = regra(uf)
    _conferir_versao(
        linha, tp_amb=tp_amb, versao=versao, tp_emis=tp_emis, pessoa_fisica=pessoa_fisica, hoje=hoje
    )
    return UrlsDoQr(
        url_qrcode=_url_qrcode(linha, tp_amb, url_qrcode, hoje),
        url_consulta=_url_consulta(linha, tp_amb, url_consulta),
    )


__all__ = [
    "ARQUIVO",
    "FONTE_URL_NACIONAL",
    "FONTE_URL_SP",
    "FONTE_V2",
    "FONTE_V3",
    "URLS_SP",
    "V2",
    "V3",
    "QrCodeRecusado",
    "RegraQrUf",
    "UrlVigente",
    "UrlsDoQr",
    "VersaoQr",
    "registry",
    "regra",
    "resolver",
]
