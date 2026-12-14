"""Contingência da NF-e: quais modos existem, quem atende cada UF, e o que já funciona.

Três fontes oficiais, três níveis de certeza — e o código não mistura:

| O que | De onde | Certeza |
|---|---|---|
| códigos de `tpEmis` e o texto de cada um | `leiauteNFe_v4.00.xsd` (enumeration comentada) | **oficial**, conferida por teste |
| UF → SVC-AN ou SVC-RS | página do portal NF-e, seção "Autorizadores em contingência" | **oficial**, extraída do HTML salvo (sha256 registrado) |
| emissão em contingência funcionando | `app.contingencia` e as rotas de emissão | normal, SVC-AN/SVC-RS, EPEC (NF-e) e off-line (NFC-e) |

Disponível quer dizer: a rota emite nesse modo e a regularização existe (`/v1/contingencia`). SVC (6/7): status 107
da SVC e autorização imediata (MOC 7.0 Anexo III §2.1.3). EPEC (4): evento 110140 no AN e transmissão posterior com
a mesma chave (§3.3). Off-line (9): NFC-e com `dhCont`/`xJust` e transmissão até o fim do 1º dia útil (Anexo IV).
FS (2), FS-DA (5) e NFF (3) continuam fora, com o motivo escrito.

`classificar` devolve o motivo em texto para a tela poder explicar ao usuário, em vez de dizer só "não suportado".
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
ARQUIVO_UFS = RAIZ / "data" / "contingencia_uf.json"


class ModoEmissao(StrEnum):
    """`tpEmis` do leiaute 4.00 — os textos vêm do próprio XSD."""

    NORMAL = "1"
    CONTINGENCIA_FS = "2"
    REGIME_ESPECIAL_NFF = "3"
    CONTINGENCIA_DPEC = "4"
    CONTINGENCIA_FSDA = "5"
    CONTINGENCIA_SVC_AN = "6"
    CONTINGENCIA_SVC_RS = "7"
    CONTINGENCIA_OFFLINE = "9"


DESCRICOES = {
    ModoEmissao.NORMAL: "Normal",
    ModoEmissao.CONTINGENCIA_FS: "Contingência FS",
    ModoEmissao.REGIME_ESPECIAL_NFF: "Regime Especial NFF (NT 2021.002)",
    ModoEmissao.CONTINGENCIA_DPEC: "Contingência DPEC",
    ModoEmissao.CONTINGENCIA_FSDA: "Contingência FSDA",
    ModoEmissao.CONTINGENCIA_SVC_AN: "Contingência SVC-AN",
    ModoEmissao.CONTINGENCIA_SVC_RS: "Contingência SVC-RS",
    ModoEmissao.CONTINGENCIA_OFFLINE: (
        "Contingência off-line da NFC-e e da NF-e com DANFE Simplificado Tipo 2"
    ),
}


class ContingenciaIndisponivel(Exception):
    """Modo de emissão sem implementação: recusar é melhor do que emitir errado."""


@dataclass(frozen=True, slots=True)
class Modo:
    codigo: ModoEmissao
    descricao: str
    disponivel: bool
    motivo: str


#: O que cada modo exige e se já existe. `motivo` é escrito para aparecer na tela.
_DISPONIBILIDADE: dict[ModoEmissao, tuple[bool, str]] = {
    ModoEmissao.NORMAL: (True, "emissão normal pela SEFAZ da UF"),
    ModoEmissao.CONTINGENCIA_SVC_AN: (
        True,
        "SVC-AN: POST /v1/nfe/emitir com tipo_emissao 6, após status 107 da SVC (MOC 7.0 Anexo III §2.1.3)",
    ),
    ModoEmissao.CONTINGENCIA_SVC_RS: (
        True,
        "SVC-RS: POST /v1/nfe/emitir com tipo_emissao 7, após status 107 da SVC (MOC 7.0 Anexo III §2.1.3)",
    ),
    ModoEmissao.CONTINGENCIA_DPEC: (
        True,
        "EPEC: POST /v1/nfe/emitir com tipo_emissao 4 registra o evento 110140 no AN; a NF-e vai depois à "
        "SEFAZ de origem por POST /v1/contingencia/{chave}/transmitir (MOC 7.0 §3.3)",
    ),
    ModoEmissao.CONTINGENCIA_OFFLINE: (
        True,
        "off-line (NFC-e): POST /v1/nfce/emitir com tipo_emissao 9; transmissão até o fim do 1º dia útil por "
        "POST /v1/contingencia/{chave}/transmitir (MOC 7.0 Anexo IV)",
    ),
    ModoEmissao.CONTINGENCIA_FS: (False, "FS (tpEmis 2): não implementado"),
    ModoEmissao.CONTINGENCIA_FSDA: (False, "FSDA (tpEmis 5): não implementado"),
    ModoEmissao.REGIME_ESPECIAL_NFF: (False, "Regime Especial NFF (tpEmis 3): não implementado"),
}


def mapa_ufs() -> dict[str, list[str] | str]:
    """Conteúdo do arquivo de UFs, para que teste e código leiam a mesma fonte."""
    dados: dict[str, list[str] | str] = json.loads(ARQUIVO_UFS.read_text(encoding="utf-8"))
    return dados


def autorizador_de_contingencia(uf: str) -> str:
    """`SVC-AN` ou `SVC-RS` para a UF, com base na página oficial do portal NF-e.

    UF fora do mapa é recusada: inventar autorizador enviaria documento para o lugar errado.
    """
    sigla = uf.strip().upper()
    dados = mapa_ufs()
    svc_an = dados["svc_an"]
    svc_rs = dados["svc_rs"]
    if isinstance(svc_an, list) and sigla in svc_an:
        return "SVC-AN"
    if isinstance(svc_rs, list) and sigla in svc_rs:
        return "SVC-RS"
    raise ContingenciaIndisponivel(f"UF sem autorizador de contingência mapeado: {uf!r}")


def classificar(modo: str) -> Modo:
    """Descreve o modo e diz, sem rodeio, se ele já funciona."""
    try:
        codigo = ModoEmissao(str(modo))
    except ValueError as exc:
        raise ContingenciaIndisponivel(f"tpEmis desconhecido: {modo!r}") from exc
    disponivel, motivo = _DISPONIBILIDADE[codigo]
    return Modo(codigo=codigo, descricao=DESCRICOES[codigo], disponivel=disponivel, motivo=motivo)


def disponiveis() -> tuple[ModoEmissao, ...]:
    """Modos que o motor emite hoje: normal, EPEC, SVC-AN, SVC-RS e off-line da NFC-e."""
    return tuple(codigo for codigo, (ok, _) in _DISPONIBILIDADE.items() if ok)


__all__ = [
    "ARQUIVO_UFS",
    "DESCRICOES",
    "ContingenciaIndisponivel",
    "Modo",
    "ModoEmissao",
    "autorizador_de_contingencia",
    "classificar",
    "disponiveis",
    "mapa_ufs",
]
