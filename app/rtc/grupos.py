"""Grupos do IBS/CBS que a NF-e e os DF-e do `DFeTiposBasicos_v1.00.xsd` (NFAg, NFGás) têm iguais.

Mesma convenção do pedido v2 (ONB-011/012): o nome é a tag do leiaute com o sufixo da unidade. Ficam aqui só os grupos
de estrutura **idêntica** nos dois leiautes (conferidos no `DFeTiposBasicos_v1.00.xsd` dos PL NFAg e NFGás NT2026.004
RTC 1.02 e no da NF-e, PL 010i): diferimento (`TDif`), devolução (`TDevTrib`), redução (`TRed`), as parcelas do IBS da
UF e do município, a tributação regular (`TTribRegular`), a compra governamental (`TTribCompraGov`) e as parcelas do
Simples Nacional. `app.contrato_v2.grupos` (NF-e) os reexporta com os mesmos nomes; os que diferem entre os leiautes
(`gCBS`, `gALCZFMCBS`, `gEstornoCred` e `gTribSN`) ficam em cada lado.
"""

from __future__ import annotations

from pydantic import Field

from app.contrato_v2.tipos import Centavos, Estrito, Ppm


class DifIn(Estrito):
    pDif_ppm: Ppm
    vDif_cents: Centavos


class DevTribIn(Estrito):
    pDevTrib_ppm: Ppm | None = None
    vDevTrib_cents: Centavos


class RedIn(Estrito):
    pRedAliq_ppm: Ppm
    pAliqEfet_ppm: Ppm


class IbsUfIn(Estrito):
    pIBSUF_ppm: Ppm
    gDif: DifIn | None = None
    gDevTrib: DevTribIn | None = None
    gRed: RedIn | None = None
    vIBSUF_cents: Centavos


class IbsMunIn(Estrito):
    pIBSMun_ppm: Ppm
    gDif: DifIn | None = None
    gDevTrib: DevTribIn | None = None
    gRed: RedIn | None = None
    vIBSMun_cents: Centavos


class TribRegularIn(Estrito):
    CSTReg: str = Field(pattern=r"^[0-9]{3}$")
    cClassTribReg: str = Field(pattern=r"^[0-9]{6}$")
    pAliqEfetRegIBSUF_ppm: Ppm
    vTribRegIBSUF_cents: Centavos
    pAliqEfetRegIBSMun_ppm: Ppm
    vTribRegIBSMun_cents: Centavos
    pAliqEfetRegCBS_ppm: Ppm
    vTribRegCBS_cents: Centavos


class TribCompraGovIn(Estrito):
    pAliqIBSUF_ppm: Ppm
    vTribIBSUF_cents: Centavos
    pAliqIBSMun_ppm: Ppm
    vTribIBSMun_cents: Centavos
    pAliqCBS_ppm: Ppm
    vTribCBS_cents: Centavos


class IbsSnIn(Estrito):
    pIBSSN_ppm: Ppm
    vIBSSN_cents: Centavos


class CbsSnIn(Estrito):
    pCBSSN_ppm: Ppm
    vCBSSN_cents: Centavos


__all__ = [
    "CbsSnIn",
    "DevTribIn",
    "DifIn",
    "IbsMunIn",
    "IbsSnIn",
    "IbsUfIn",
    "RedIn",
    "TribCompraGovIn",
    "TribRegularIn",
]
