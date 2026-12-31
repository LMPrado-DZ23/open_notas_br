"""Modalidades de contingência por modelo, lidas dos manuais oficiais em `sources/` (nunca de memória).

| Modelo | `tpEmis` | Modalidade | Autoriza | Prazo para chegar ao autorizador normal | Fonte |
|---|---|---|---|---|---|
| 55 | 6 / 7 | SVC-AN / SVC-RS | a própria SVC | não há: a SVC já autoriza | MOC 7.0 Anexo III §2.1.3.5 e §2.3.1 |
| 55 | 4 | EPEC | AN registra o evento; a NF-e vai depois à SEFAZ de origem | 168 h (bloqueio do EPEC pendente) | MOC 7.0 §3.3.1 e §3.3.8 |
| 55 | 5 | FS-DA | SEFAZ de origem, depois | 168 h da emissão | Ajuste SINIEF 07/05, cláusula 11ª, § 7º; MOC 7.0 Anexo III §2.1.2 |
| 65 | 9 | off-line | SEFAZ da UF, depois | fim do 1º dia útil seguinte à emissão | MOC 7.0 Anexo IV §2 e §3 |
| 65 | 4 | EPEC (só SP) | RecepcaoEPEC da SEFAZ-SP registra o evento; a NFC-e vai depois à SEFAZ-SP | 24 h; depois a autorização sai "fora de prazo" (150) | NT 2014.003 §03.1 e §04; MOC 7.0 Anexo I B09-50 |
| 57, 67 | 2 | off-line | SEFAZ autorizadora, depois | 168 h; depois disso a autorização sai "fora de prazo" (150) | NT CT-e 2026.004 v1.02 §6 |
| 57, 67 | 7 / 8 | SVC-RS / SVC-SP | a própria SVC | não há: a SVC já autoriza | MOC CT-e 4.00 §11.2 c) e §11.3.3 |
| 58 | 2 | off-line | SEFAZ (SVRS), depois | 168 h a partir da emissão | MOC MDF-e 3.00b §11.1 |
| 63 | 2 | off-line | SEFAZ autorizadora, depois | fim do 1º dia útil seguinte à emissão | MOC BP-e 1.00b §12 e §12.1 |
| 62 | 2 | off-line | autorizador da UF, depois | fim do 1º dia útil seguinte à emissão | MOC NFCom 1.00a §11 e §11.1 |
| 75 | 2 | off-line | SVRS, depois | fim do 1º dia útil seguinte à emissão | MOC NFAg 1.00l §11 e §11.1 |
| 76 | 2 | off-line | SVRS, depois | fim do 1º dia útil seguinte à emissão | MOC NFGas 1.00g §11 e "Detalhes técnicos" |
| 66 | 2 | off-line | SEFAZ autorizadora, depois | fim do 1º dia útil seguinte à emissão | MOC NF3e 1.00a Visão Geral §11 e §11.1 |
| 99 | 2 | off-line | Ambiente Nacional da DCe, depois | fim do 1º dia útil seguinte à emissão | Manual DC-e, Visão Geral §7 e §7.1 |

O que fica **fora**, com motivo:

- EPEC da NFC-e (tpEmis 4) fora de SP: "a critério da UF" (MOC 7.0 Anexo I, regra B22-60, rejeição 714) e só a
  SEFAZ-SP o mantém (NT 2016.002 v1.61); recusado no pedido (`app.nfe.pedido`). Em SP, o que a fonte ainda não
  resolve para transmitir está em `app.contingencia.nfce_epec`.
- FS da NF-e (tpEmis 2), só para o estoque de FS-IA do Convênio ICMS 58/95 (Anexo III §2.1.2, nota 1), não está no
  escopo; o modelo 65 nunca aceita SVC e o 55 nunca aceita off-line (Anexo IV §2: "não sendo aceita esta modalidade de contingência, em nenhuma hipótese,
  para a NF-e").
- EPEC do CT-e (tpEmis 4) e FS-DA (tpEmis 5) do CT-e e do CT-e OS: "O tipo de emissão (tpEmis) deixa de aceitar
  o valor 5" (FS-DA) e "O evento EPEC deixa de ser aceito pelo ambiente de autorização, mas o CTe com
  tipo de emissão EPEC continua sendo recepcionado para que os eventos já registrados possam ser conciliados"
  (NT CT-e 2026.004 v1.02 §6, produção em 14/12/2026). O CT-e OS nunca teve EPEC (MOC CT-e 4.00 §11.3.4, "Apenas
  modelo 57"). Este motor não registrou EPEC de CT-e antes da NT, então não há CT-e em EPEC a conciliar.
- `dhCont`/`xJust` só no off-line (NT 2026.004 §6, regras G008/G009 e H004/H005, rejeições 586 e 587); na SVC não.

**Dia útil (NFC-e, BP-e, NFCom, NF3e, NFAg, NFGás e DC-e):** o manual não traz calendário de feriados, e o repositório não tem tabela oficial de feriados
por UF. O prazo conta só sábado e domingo como dias não úteis — isso **antecipa** o limite em véspera de feriado,
nunca o atrasa, então o alerta sai cedo e não tarde.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from functools import cache
from pathlib import Path

from app.core.fiscal import FUSO_BRASILIA

RAIZ = Path(__file__).resolve().parents[2]
ARQUIVO_SVC_NFE = RAIZ / "data" / "contingencia_uf.json"
ARQUIVO_SVC_CTE = RAIZ / "data" / "contingencia_cte_uf.json"
#: Mapa UF -> SVC da NF-e **por ambiente**, gerado por `scripts.extrair_webservices_nfe` das páginas oficiais de produção
#: e de homologação (chave `contingencia`): as duas listas não são iguais (PI: SVC-AN em produção, SVC-RS em homologação).
ARQUIVO_SVC_NFE_POR_AMBIENTE = RAIZ / "data" / "nfe_servicos_oficial.json"

#: 168 horas: MDF-e (MOC MDF-e 3.00b §11.1), EPEC da NF-e (MOC 7.0 §3.3.8) e off-line do CT-e/CT-e OS (NT CT-e
#: 2026.004 v1.02 §6, regra G103/H077: depois disso a autorização sai com cStat 150, fora de prazo).
SETE_DIAS = timedelta(hours=168)
#: 24 horas: NFC-e em contingência (tpEmis 4 ou 9) transmitida depois disso sai "150 - autorizado fora de prazo" (MOC
#: 7.0 Anexo I, regra B09-50, exceção 2). A NT 2014.003 manda observar o "prazo limite definido na legislação" (§03.1
#: e §04) sem dizer qual; o da SEFAZ-SP não está nas fontes, e este é o único número que elas dão.
UM_DIA = timedelta(hours=24)

AUTORIZADOR_NORMAL = "normal"
#: `tpEmis` da NF-e na SVC-AN e na SVC-RS.
TPEMIS_SVC_NFE = frozenset({"6", "7"})


class ContingenciaInvalida(ValueError):
    """Modelo, `tpEmis` ou UF fora do que o manual permite."""


def mais_168_horas(emissao: datetime) -> datetime:
    """Emissão + 168 horas (o fuso do instante é preservado)."""
    return emissao + SETE_DIAS


def mais_24_horas(emissao: datetime) -> datetime:
    """Emissão + 24 horas (o fuso do instante é preservado)."""
    return emissao + UM_DIA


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
        "55",
        "5",
        "FS-DA",
        "MOC 7.0 Anexo III §2.1.2 e Anexo II §3.9.2",
        transmissao_posterior=True,
        exige_justificativa=True,
        prazo=mais_168_horas,
        prazo_regra=(
            "168 h da emissão (Ajuste SINIEF 07/05, cláusula décima primeira, § 7º; MOC 7.0 Anexo III §2.1.2); transmita "
            "assim que o problema técnico terminar"
        ),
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
        "65",
        "4",
        "EPEC",
        "NT 2014.003 v1.01 (SEFAZ-SP) §03.1, §03.1a e §04; só SP (NT 2016.002 v1.61)",
        transmissao_posterior=True,
        exige_justificativa=True,
        evento_previo=True,
        prazo=mais_24_horas,
        prazo_regra=(
            "24 h da emissão: depois a autorização sai fora de prazo, cStat 150 (MOC 7.0 Anexo I, regra B09-50), ou "
            "120 se houver alerta (NT 2026.002 v1.11, §2.1); "
            "EPEC pendente além do prazo bloqueia novos EPEC do emitente (NT 2014.003 §04.2)"
        ),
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
        "66",
        "2",
        "off-line",
        "MOC NF3e 1.00a Visão Geral §11 e §11.1",
        transmissao_posterior=True,
        exige_justificativa=True,
        prazo=fim_do_primeiro_dia_util_seguinte,
        prazo_regra=(
            "fim do primeiro dia útil subsequente à emissão (MOC NF3e 1.00a Visão Geral §11); depois de 120 h a "
            "autorização, a critério da UF, sai fora de prazo, cStat 150 (Anexo I, G42)"
        ),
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
        "63",
        "2",
        "off-line",
        "MOC BP-e 1.00b §12 e §12.1",
        transmissao_posterior=True,
        exige_justificativa=True,
        prazo=fim_do_primeiro_dia_util_seguinte,
        prazo_regra=(
            "fim do primeiro dia útil subsequente à emissão (MOC BP-e 1.00b §12: 'o final do primeiro dia útil "
            "subsequente contado a partir de sua emissão')"
        ),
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
    # DC-e: o manual diz 9 e o XSD vigente, 2 (NT 2024.001 v1.10: "conforme está no SCHEMA"; ADR 0030). O leiaute não
    # tem dhCont/xJust.
    Modalidade(
        "99",
        "2",
        "off-line",
        "Manual DC-e, Visão Geral §7 e §7.1; NT 2024.001 v1.10 (tpEmis 2)",
        transmissao_posterior=True,
        exige_justificativa=False,
        prazo=fim_do_primeiro_dia_util_seguinte,
        prazo_regra=(
            "fim do primeiro dia útil subsequente à emissão (Manual DC-e, Visão Geral §7: 'o final do primeiro "
            "dia útil subsequente contado a partir de sua emissão')"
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


@cache
def _svc_nfe_por_ambiente() -> dict[str, dict[str, frozenset[str]]]:
    """`{tpAmb: {"SVC-AN": UFs, "SVC-RS": UFs}}` do arquivo gerado pelo extrator."""
    dados = json.loads(ARQUIVO_SVC_NFE_POR_AMBIENTE.read_text(encoding="utf-8"))["contingencia"]
    return {
        amb: {svc: frozenset(ufs) for svc, ufs in listas.items()} for amb, listas in dados.items()
    }


def svc_da_uf(modelo: str, uf: str, ambiente: str | None = None) -> tuple[str, str]:
    """`(nome da SVC, tpEmis)` que atende a UF no modelo, pela página oficial do portal do documento.

    NF-e: com `ambiente` (`tpAmb` "1" ou "2"), a lista da página oficial **daquele ambiente**
    (`data/nfe_servicos_oficial.json`); sem ele, `data/contingencia_uf.json`, que é a de produção. CT-e e CT-e OS:
    `data/contingencia_cte_uf.json` (portal CT-e; as páginas de produção e de homologação trazem a mesma lista, e
    `ambiente` não muda nada). UF fora do mapa é recusada: mandar o documento para a SVC errada é rejeição certa (MOC
    CT-e 4.00, Anexo I, regra G011, rejeição 516).
    """
    sigla = uf.strip().upper()
    if modelo == "55" and ambiente is not None:
        listas = _svc_nfe_por_ambiente().get(ambiente)
        if listas is None:
            raise ContingenciaInvalida(f"tpAmb {ambiente!r} inválido: use '1' ou '2'")
        if sigla in listas["SVC-AN"]:
            return "SVC-AN", "6"
        if sigla in listas["SVC-RS"]:
            return "SVC-RS", "7"
    elif modelo == "55":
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


def conferir_svc(modelo: str, uf: str, tp_emis: str, ambiente: str | None = None) -> str:
    """Confere que o `tpEmis` pedido é o da SVC que atende a UF (no ambiente, na NF-e) e devolve o nome da SVC."""
    nome, esperado = svc_da_uf(modelo, uf, ambiente)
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
    "TPEMIS_SVC_NFE",
    "UM_DIA",
    "ContingenciaInvalida",
    "Modalidade",
    "conferir_svc",
    "fim_do_primeiro_dia_util_seguinte",
    "mais_24_horas",
    "mais_168_horas",
    "modalidade",
    "prazo_de",
    "svc_da_uf",
]
