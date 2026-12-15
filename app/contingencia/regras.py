"""Modalidades de contingência por modelo, lidas dos manuais oficiais em `sources/` (nunca de memória).

| Modelo | `tpEmis` | Modalidade | Autoriza | Prazo para chegar ao autorizador normal | Fonte |
|---|---|---|---|---|---|
| 55 | 6 / 7 | SVC-AN / SVC-RS | a própria SVC | não há: a SVC já autoriza | MOC 7.0 Anexo III §2.1.3.5 e §2.3.1 |
| 55 | 4 | EPEC | AN registra o evento; a NF-e vai depois à SEFAZ de origem | 168 h (bloqueio do EPEC pendente) | MOC 7.0 §3.3.1 e §3.3.8 |
| 65 | 9 | off-line | SEFAZ da UF, depois | fim do 1º dia útil seguinte à emissão | MOC 7.0 Anexo IV §2 e §3 |
| 57, 67 | 2 | off-line | SEFAZ autorizadora, depois | 168 h; depois disso a autorização sai "fora de prazo" (150) | NT CT-e 2026.004 v1.02 §6 |
| 57, 67 | 7 / 8 | SVC-RS / SVC-SP | a própria SVC | não há: a SVC já autoriza | MOC CT-e 4.00 §11.2 c) e §11.3.3 |
| 58 | 2 | off-line | SEFAZ (SVRS), depois | 168 h a partir da emissão | MOC MDF-e 3.00b §11.1 |
| 62 | 2 | off-line | autorizador da UF, depois | fim do 1º dia útil seguinte à emissão | MOC NFCom 1.00a §11 e §11.1 |
| 75 | 2 | off-line | SVRS, depois | fim do 1º dia útil seguinte à emissão | MOC NFAg 1.00l §11 e §11.1 |
| 76 | 2 | off-line | SVRS, depois | fim do 1º dia útil seguinte à emissão | MOC NFGas 1.00g §11 e "Detalhes técnicos" |

O que fica **fora**, com motivo:

- FS/FS-DA da NF-e (tpEmis 2/5) e EPEC da NFC-e (tpEmis 4) não estão no escopo; o modelo 65 nunca aceita SVC e o
  55 nunca aceita off-line (Anexo IV §2: "não sendo aceita esta modalidade de contingência, em nenhuma hipótese,
  para a NF-e").
- EPEC do CT-e (tpEmis 4) e FS-DA (tpEmis 5) do CT-e e do CT-e OS: "O tipo de emissão (tpEmis) deixa de aceitar
  o valor 5" (FS-DA) e "O evento EPEC deixa de ser aceito pelo ambiente de autorização, mas o CTe com
  tipo de emissão EPEC continua sendo recepcionado para que os eventos já registrados possam ser conciliados"
  (NT CT-e 2026.004 v1.02 §6, produção em 14/12/2026). O CT-e OS nunca teve EPEC (MOC CT-e 4.00 §11.3.4, "Apenas
  modelo 57"). Este motor não registrou EPEC de CT-e antes da NT, então não há CT-e em EPEC a conciliar.
- `dhCont`/`xJust` só no off-line (NT 2026.004 §6, regras G008/G009 e H004/H005, rejeições 586 e 587); na SVC não.

**Dia útil (NFC-e, NFCom, NFAg e NFGás):** o manual não traz calendário de feriados, e o repositório não tem tabela oficial de feriados
por UF. O prazo conta só sábado e domingo como dias não úteis — isso **antecipa** o limite em véspera de feriado,
nunca o atrasa, então o alerta sai cedo e não tarde.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path

from app.core.fiscal import FUSO_BRASILIA

RAIZ = Path(__file__).resolve().parents[2]
ARQUIVO_SVC_NFE = RAIZ / "data" / "contingencia_uf.json"
ARQUIVO_SVC_CTE = RAIZ / "data" / "contingencia_cte_uf.json"

#: 168 horas: MDF-e (MOC MDF-e 3.00b §11.1), EPEC da NF-e (MOC 7.0 §3.3.8) e off-line do CT-e/CT-e OS (NT CT-e
#: 2026.004 v1.02 §6, regra G103/H077: depois disso a autorização sai com cStat 150, fora de prazo).
SETE_DIAS = timedelta(hours=168)

AUTORIZADOR_NORMAL = "normal"


class ContingenciaInvalida(ValueError):
    """Modelo, `tpEmis` ou UF fora do que o manual permite."""


def mais_168_horas(emissao: datetime) -> datetime:
    """Emissão + 168 horas (o fuso do instante é preservado)."""
    return emissao + SETE_DIAS


def fim_do_primeiro_dia_util_seguinte(emissao: datetime) -> datetime:
    """Fim (23:59:59, horário de Brasília) do primeiro dia útil depois do dia da emissão.

    Sábado e domingo não são úteis; feriado não é conhecido aqui (ver docstring do módulo).
    """
    local = emissao.astimezone(FUSO_BRASILIA)
    dia = local.date() + timedelta(days=1)
    while dia.weekday() >= 5:
        dia += timedelta(days=1)
    return datetime.combine(dia, time(23, 59, 59), tzinfo=FUSO_BRASILIA)


@dataclass(frozen=True, slots=True)
class Modalidade:
    """Uma forma de emissão em contingência, com a regra que o manual dá para ela."""

    modelo: str
    tp_emis: str
    nome: str
    fonte: str
    #: `True`: o documento sai sem autorização e é transmitido depois (off-line, FS-DA, EPEC).
    transmissao_posterior: bool
    #: O leiaute do modelo tem `dhCont`/`xJust` e o manual manda preencher.
    exige_justificativa: bool
    #: Evento prévio que precisa ser registrado antes de imprimir (EPEC).
    evento_previo: bool = False
    prazo: Callable[[datetime], datetime] | None = None
    prazo_regra: str = ""


_MODALIDADES: tuple[Modalidade, ...] = (
    Modalidade(
        "55",
        "6",
        "SVC-AN",
        "MOC 7.0 Anexo III §2.1.3.5 a) e §2.3.1",
        transmissao_posterior=False,
        exige_justificativa=True,
    ),
    Modalidade(
        "55",
        "7",
        "SVC-RS",
        "MOC 7.0 Anexo III §2.1.3.5 a) e §2.3.1",
        transmissao_posterior=False,
        exige_justificativa=True,
    ),
    Modalidade(
        "55",
        "4",
        "EPEC",
        "MOC 7.0 Visão Geral §3.3.1 e Anexo III §2.1.4",
        transmissao_posterior=True,
        exige_justificativa=True,
        evento_previo=True,
        prazo=mais_168_horas,
        prazo_regra="168 h: EPEC pendente de conciliação bloqueia o emitente (MOC 7.0 §3.3.8)",
    ),
    Modalidade(
        "65",
        "9",
        "off-line",
        "MOC 7.0 Anexo IV §3 e §4",
        transmissao_posterior=True,
        exige_justificativa=True,
        prazo=fim_do_primeiro_dia_util_seguinte,
        prazo_regra="fim do primeiro dia útil subsequente à emissão (MOC 7.0 Anexo IV §2 e §3)",
    ),
    Modalidade(
        "57",
        "2",
        "off-line",
        "NT CT-e 2026.004 v1.02 §6",
        transmissao_posterior=True,
        exige_justificativa=True,
        prazo=mais_168_horas,
        prazo_regra=(
            "168 h a partir da emissão; depois disso a autorização sai fora de prazo, cStat 150 (NT CT-e 2026.004 "
            "v1.02 §6, regra G103)"
        ),
    ),
    Modalidade(
        "57",
        "7",
        "SVC-RS",
        "MOC CT-e 4.00 §11.2 c) e §11.3.3",
        transmissao_posterior=False,
        exige_justificativa=False,
    ),
    Modalidade(
        "57",
        "8",
        "SVC-SP",
        "MOC CT-e 4.00 §11.2 c) e §11.3.3",
        transmissao_posterior=False,
        exige_justificativa=False,
    ),
    Modalidade(
        "67",
        "2",
        "off-line",
        "NT CT-e 2026.004 v1.02 §6",
        transmissao_posterior=True,
        exige_justificativa=True,
        prazo=mais_168_horas,
        prazo_regra=(
            "168 h a partir da emissão; depois disso a autorização sai fora de prazo, cStat 150 (NT CT-e 2026.004 "
            "v1.02 §6, regra H077)"
        ),
    ),
    Modalidade(
        "67",
        "7",
        "SVC-RS",
        "MOC CT-e 4.00 §11.2 c) e §11.3.3",
        transmissao_posterior=False,
        exige_justificativa=False,
    ),
    Modalidade(
        "67",
        "8",
        "SVC-SP",
        "MOC CT-e 4.00 §11.2 c) e §11.3.3",
        transmissao_posterior=False,
        exige_justificativa=False,
    ),
    Modalidade(
        "58",
        "2",
        "off-line",
        "MOC MDF-e 3.00b §11.1 e §11.2",
        transmissao_posterior=True,
        exige_justificativa=False,
        prazo=mais_168_horas,
        prazo_regra="168 h a partir da emissão (MOC MDF-e 3.00b §11.1)",
    ),
    Modalidade(
        "62",
        "2",
        "off-line",
        "MOC NFCom 1.00a, Visão Geral, §11, §11.1 e §11.2",
        transmissao_posterior=True,
        exige_justificativa=True,
        prazo=fim_do_primeiro_dia_util_seguinte,
        prazo_regra=(
            "fim do primeiro dia útil subsequente à emissão (MOC NFCom 1.00a §11 e §11.1); transmitida depois de "
            "120 h, a autorização sai fora de prazo, cStat 150 (Anexo I, regra G38)"
        ),
    ),
    Modalidade(
        "75",
        "2",
        "off-line",
        "MOC NFAg 1.00l, Visão Geral, §11, §11.1 e §11.2",
        transmissao_posterior=True,
        exige_justificativa=True,
        prazo=fim_do_primeiro_dia_util_seguinte,
        prazo_regra=(
            "fim do primeiro dia útil subsequente à emissão (MOC NFAg 1.00l §11 e §11.1); transmitida depois de "
            "120 h, a autorização sai fora de prazo, cStat 150 (Anexo I, regra G32)"
        ),
    ),
    Modalidade(
        "76",
        "2",
        "off-line",
        "MOC NFGas 1.00g, Visão Geral, §11 (Contingência Off-line para NFGas) e Detalhes técnicos",
        transmissao_posterior=True,
        exige_justificativa=True,
        prazo=fim_do_primeiro_dia_util_seguinte,
        prazo_regra=(
            "fim do primeiro dia útil subsequente à emissão (MOC NFGas 1.00g §11, Detalhes técnicos); transmitida "
            "depois de 120 h, a autorização sai fora de prazo, cStat 150 (Anexo I, regra G31)"
        ),
    ),
)

MODALIDADES: dict[tuple[str, str], Modalidade] = {(m.modelo, m.tp_emis): m for m in _MODALIDADES}


def modalidade(modelo: str, tp_emis: str) -> Modalidade:
    """A modalidade do manual, ou erro com o que o modelo aceita."""
    achada = MODALIDADES.get((modelo, tp_emis))
    if achada is None:
        aceitos = ", ".join(sorted(t for m, t in MODALIDADES if m == modelo)) or "nenhum"
        raise ContingenciaInvalida(
            f"tpEmis {tp_emis!r} não é contingência implementada para o modelo {modelo} (aceitos: {aceitos})"
        )
    return achada


def _lista(arquivo: Path, campo: str) -> frozenset[str]:
    dados = json.loads(arquivo.read_text(encoding="utf-8"))
    return frozenset(dados[campo])


def svc_da_uf(modelo: str, uf: str) -> tuple[str, str]:
    """`(nome da SVC, tpEmis)` que atende a UF no modelo, pela página oficial do portal do documento.

    NF-e: `data/contingencia_uf.json` (portal NF-e). CT-e e CT-e OS: `data/contingencia_cte_uf.json` (portal
    CT-e). UF fora do mapa é recusada: mandar o documento para a SVC errada é rejeição certa (MOC CT-e 4.00, Anexo
    I, regra G011, rejeição 516).
    """
    sigla = uf.strip().upper()
    if modelo == "55":
        if sigla in _lista(ARQUIVO_SVC_NFE, "svc_an"):
            return "SVC-AN", "6"
        if sigla in _lista(ARQUIVO_SVC_NFE, "svc_rs"):
            return "SVC-RS", "7"
    elif modelo in {"57", "67"}:
        if sigla in _lista(ARQUIVO_SVC_CTE, "svc_rs"):
            return "SVC-RS", "7"
        if sigla in _lista(ARQUIVO_SVC_CTE, "svc_sp"):
            return "SVC-SP", "8"
    raise ContingenciaInvalida(f"UF {uf!r} sem SVC mapeada para o modelo {modelo}")


def conferir_svc(modelo: str, uf: str, tp_emis: str) -> str:
    """Confere que o `tpEmis` pedido é o da SVC que atende a UF e devolve o nome da SVC."""
    nome, esperado = svc_da_uf(modelo, uf)
    if tp_emis != esperado:
        raise ContingenciaInvalida(
            f"a UF {uf.upper()} usa a {nome} (tpEmis {esperado}) no modelo {modelo}; "
            f"tpEmis {tp_emis} é de outra SVC"
        )
    return nome


def prazo_de(modelo: str, tp_emis: str, emissao: datetime) -> datetime | None:
    """Prazo para o documento chegar ao autorizador normal; `None` quando a SVC já autoriza."""
    regra = modalidade(modelo, tp_emis)
    return regra.prazo(emissao) if regra.prazo is not None else None


__all__ = [
    "AUTORIZADOR_NORMAL",
    "MODALIDADES",
    "SETE_DIAS",
    "ContingenciaInvalida",
    "Modalidade",
    "conferir_svc",
    "fim_do_primeiro_dia_util_seguinte",
    "mais_168_horas",
    "modalidade",
    "prazo_de",
    "svc_da_uf",
]
