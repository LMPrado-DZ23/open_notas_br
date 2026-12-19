"""Tabelas da reforma tributária e de cClass (Portal DF-e SVRS) para as regras de `app.rtc.regras`.

Dado: `app/tax/data/tabelas_rtc_svrs.json`, gerado por `scripts/extrair_tabelas_rtc.py` (conferido com `--check`).
Toda consulta é **pela data de emissão** e **pelo documento** (`modelo`: "nfag", "nfgas", "nfcom", "nfe", "cte", ...,
o nome do indicador por documento da tabela de cClassTrib).

Existência do cClassTrib: a tabela da SVRS e a da calculadora da Receita (`app.tax.classificacoes`) são duas fontes
oficiais que nem sempre concordam (`concordancia` no JSON). `existe_classificacao` só afirma o que as duas dizem igual
na data: as duas sem o código vigente, não existe; as duas com o código, existe; uma só, `None` (fica com o
autorizador). Os indicadores (de CST e de cClassTrib) só existem na tabela da SVRS: valem quando o registro dela está
vigente na data.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.tax import classificacoes as calculadora

ARQUIVO = Path(__file__).resolve().parents[1] / "tax" / "data" / "tabelas_rtc_svrs.json"


@dataclass(frozen=True, slots=True)
class Cst:
    cst: str
    #: `IndExigeTrib`: o CST pede o `gIBSCBS` (falso: o grupo é vedado).
    exige_gibscbs: bool
    reducao_aliquota: bool
    diferimento: bool
    #: `IndMonofasica`, `IndTransferenciaCred`, `IndAjusteCompet` e `IndCredPresIbsZfm`: os grupos `gIBSCBSMono`,
    #: `gTransfCred`, `gAjusteCompet` e `gCredPresIBSZFM`, que só o leiaute da NF-e tem.
    monofasica: bool = False
    transferencia_credito: bool = False
    ajuste_competencia: bool = False
    credito_presumido_zfm: bool = False


@dataclass(frozen=True, slots=True)
class ClassTrib:
    codigo: str
    cst: str
    pred_ibs_ppm: int
    pred_cbs_ppm: int
    trib_regular: bool
    estorno_cred: bool
    #: 0 não permite indicador de doação, 1 exige, 2 exige quando tributado.
    tipo_doacao: int
    documentos: frozenset[str]
    #: `ind_gCredPresOper`: 1 permite o `gCredPresOper` (não exige), 0 veda.
    credito_presumido: bool = False
    #: Subgrupos do `gIBSCBSMono` que o código exige (os outros são vedados): `ind_gMonoPadrao`, `ind_gMonoReten`,
    #: `ind_gMonoRet` e `ind_gpBioDiferenca` do IT 2025.002.
    monofasicos: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class CreditoPresumido:
    codigo: str
    #: "Apropria via NF": falso, o crédito só se apropria por evento.
    apropria_dfe: bool
    ibs: bool
    cbs: bool
    #: `indDecPag`: exige a declaração de pagamento ao fornecedor (`xDecPag`); falso, veda.
    declaracao_pagamento: bool


#: Indicador do cClassTrib -> subgrupo do `gIBSCBSMono` (NT 2025.002-RTC v1.61, UB86 a UB104).
MONOFASICOS = {
    "IndMonoVal": "gMonoPadrao",
    "IndMonoRetem": "gMonoReten",
    "IndMonoRet": "gMonoRet",
    "IndPbioDiferenca": "gpBioDiferenca",
}


@dataclass(frozen=True, slots=True)
class CClass:
    codigo: str
    grupo: str
    #: 0 não se aplica, 1 continuada, 2 não continuada, 3 ambos.
    tipo_servico: str
    deducao: bool
    cbs_zero: bool
    fat_conjunto: bool
    fat_agregado: bool
    #: Só na tabela da NFCom (MOC NFCom 1.00a, Anexo I, G87, G88 e G95).
    pre_pago: bool = False
    fat_centralizado: bool = False
    cofaturamento: bool = False


def _vigente(registro: dict[str, Any], quando: date) -> bool:
    momento = quando.isoformat()
    inicio, fim = registro["inicio_vigencia"], registro["fim_vigencia"]
    return not (inicio and momento < inicio) and not (fim and momento > fim)


@lru_cache(maxsize=1)
def _dados() -> dict[str, Any]:
    return json.loads(ARQUIVO.read_text(encoding="utf-8"))


def cst(codigo: str, quando: date) -> Cst | None:
    achado = next((c for c in _dados()["cst"] if c["cst"] == codigo), None)
    if achado is None or not _vigente(achado, quando):
        return None
    return Cst(
        cst=codigo,
        exige_gibscbs=achado["IndExigeTrib"],
        reducao_aliquota=achado["IndReducaoAliq"],
        diferimento=achado["IndDiferimento"],
        monofasica=achado["IndMonofasica"],
        transferencia_credito=achado["IndTransferenciaCred"],
        ajuste_competencia=achado["IndAjusteCompet"],
        credito_presumido_zfm=achado["IndCredPresIbsZfm"],
    )


def existe_cst(codigo: str, quando: date) -> bool | None:
    """`None` quando só a calculadora tem cClassTrib vigente do CST (100, 300, 500 e 600 desde 2027): fica com o
    autorizador, como em `existe_classificacao`."""
    if cst(codigo, quando) is not None:
        return True
    na_calculadora = any(c.codigo[:3] == codigo for c in calculadora.vigentes_em(quando))
    return None if na_calculadora else False


def classificacao(codigo: str, quando: date) -> ClassTrib | None:
    """O cClassTrib vigente na tabela da SVRS (a única com os indicadores)."""
    achado = next((c for c in _dados()["classificacoes"] if c["codigo"] == codigo), None)
    if achado is None or not _vigente(achado, quando):
        return None
    return ClassTrib(
        codigo=codigo,
        cst=achado["cst"],
        pred_ibs_ppm=achado["pRedIBS_ppm"],
        pred_cbs_ppm=achado["pRedCBS_ppm"],
        trib_regular=achado["IndTribRegular"],
        estorno_cred=achado["IndEstornoCred"],
        tipo_doacao=achado["TipoDoacao"],
        documentos=frozenset(achado["documentos"]),
        credito_presumido=achado["IndPermiteCredPres"],
        monofasicos=frozenset(grupo for campo, grupo in MONOFASICOS.items() if achado[campo]),
    )


def existe_classificacao(codigo: str, quando: date) -> bool | None:
    """`True`/`False` quando a SVRS e a calculadora concordam na data; `None` quando divergem."""
    na_svrs = classificacao(codigo, quando) is not None
    na_calculadora = calculadora.buscar(codigo, quando=quando) is not None
    return na_svrs if na_svrs == na_calculadora else None


def credito_presumido(codigo: str) -> CreditoPresumido | None:
    """O `cCredPres` na tabela de crédito presumido (`None`: o código não existe nela)."""
    achado = next((c for c in _dados()["credito_presumido"] if c["cCredPres"] == codigo), None)
    if achado is None:
        return None
    return CreditoPresumido(
        codigo=codigo,
        apropria_dfe=achado["apropria_dfe"],
        ibs="ibs" in achado["tributos"],
        cbs="cbs" in achado["tributos"],
        declaracao_pagamento=achado["ind_dec_pag"],
    )


def cclass(modelo: str, codigo: str) -> CClass | None:
    """O cClass na tabela do documento (`None`: o código não existe nela)."""
    achado = _dados()["cclass"][modelo].get(codigo)
    if achado is None:
        return None
    return CClass(
        codigo=codigo,
        grupo=achado["grupo"],
        tipo_servico=achado["tipo_servico"],
        deducao=achado["deducao"],
        cbs_zero=achado["cbs_zero"],
        fat_conjunto=achado.get("fat_conjunto", False),
        fat_agregado=achado.get("fat_agregado", False),
        pre_pago=achado.get("pre_pago", False),
        fat_centralizado=achado.get("fat_centralizado", False),
        cofaturamento=achado.get("cofaturamento", False),
    )


__all__ = [
    "MONOFASICOS",
    "CClass",
    "ClassTrib",
    "CreditoPresumido",
    "Cst",
    "cclass",
    "classificacao",
    "credito_presumido",
    "cst",
    "existe_classificacao",
    "existe_cst",
]
