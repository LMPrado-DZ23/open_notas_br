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

URL pública (QR Code e consulta pela chave, `urlChave`): o Manual DANFE NFC-e v6.0 §4.4 remete ao Portal Nacional
da NFC-e (nfce.encat.org, "URL por UF utilizada QR code"), que não está em `sources/oficiais/`. Só SP tem a página
oficial da própria UF baixada; nas outras UFs o motor **não adivinha**: usa a URL do pedido como veio, e a linha
diz que não há fonte. Com fonte, URL do pedido fora da lista é recusada antes de reservar número.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from urllib.parse import urlsplit

from app.core.ufs import siglas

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
SEM_FONTE_URL = (
    "Manual DANFE NFC-e v6.0 §4.4 remete ao Portal Nacional da NFC-e (nfce.encat.org/desenvolvedor/qrcode), "
    "não baixado: a URL do pedido é usada como veio"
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
class RegraQrUf:
    uf: str
    versoes: tuple[VersaoQr, ...]
    #: URLs oficiais por `tpAmb`; vazio quando não há fonte para a UF.
    urls_qrcode: dict[str, tuple[str, ...]] = field(default_factory=dict)
    urls_consulta: dict[str, tuple[str, ...]] = field(default_factory=dict)
    fonte_url: str = SEM_FONTE_URL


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

_URLS_SP: dict[str, dict[str, tuple[str, ...]]] = {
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


def _regras() -> dict[str, RegraQrUf]:
    regras = {uf: RegraQrUf(uf=uf, versoes=(V3, V2)) for uf in sorted(siglas())}
    regras["SP"] = RegraQrUf(
        uf="SP",
        versoes=(V3, V2),
        urls_qrcode=_URLS_SP["qrcode"],
        urls_consulta=_URLS_SP["consulta"],
        fonte_url=FONTE_URL_SP,
    )
    return regras


REGISTRY: dict[str, RegraQrUf] = _regras()


def regra(uf: str) -> RegraQrUf:
    try:
        return REGISTRY[uf.upper()]
    except KeyError as exc:
        raise QrCodeRecusado(f"UF {uf!r} desconhecida: sem regra de QR Code") from exc


def _base(url: str) -> str:
    """URL sem a query (`?p=`) nem a barra final: é o endereço que a fonte publica."""
    partes = urlsplit(url)
    return f"{partes.scheme}://{partes.netloc}{partes.path}".rstrip("/")


def conferir(
    *,
    uf: str,
    tp_amb: str,
    versao: str,
    url_qrcode: str,
    url_consulta: str,
    tp_emis: str,
    pessoa_fisica: bool,
    hoje: date,
) -> RegraQrUf:
    """Confere versão e URLs do pedido contra o registry; recusa com a fonte. Nada aqui reserva número."""
    linha = regra(uf)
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
    for rotulo, url, oficiais in (
        ("QR Code", url_qrcode, linha.urls_qrcode.get(tp_amb, ())),
        ("consulta pela chave", url_consulta, linha.urls_consulta.get(tp_amb, ())),
    ):
        if oficiais and _base(url) not in oficiais:
            raise QrCodeRecusado(
                f"URL de {rotulo} de {linha.uf} (tpAmb {tp_amb}) fora da fonte oficial: use uma de "
                f"{', '.join(oficiais)} ({linha.fonte_url})"
            )
    return linha


__all__ = [
    "FONTE_URL_SP",
    "FONTE_V2",
    "FONTE_V3",
    "REGISTRY",
    "SEM_FONTE_URL",
    "V2",
    "V3",
    "QrCodeRecusado",
    "RegraQrUf",
    "VersaoQr",
    "conferir",
    "regra",
]
