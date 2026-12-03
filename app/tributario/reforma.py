"""Alíquotas de IBS e CBS que a **lei fixa em número** — e recusa onde ela delega.

A regra do projeto é não inventar alíquota. Aqui isso vira código: cada competência ou tem número com artigo,
ou levanta `AliquotaNaoFixadaEmLei` dizendo **qual dispositivo** delegou a fixação. Não existe "alíquota padrão"
embutida, nem default silencioso.

O que a LC 214/2025 fixa (texto salvo em `sources/oficiais/insumos-2026-12-03/lc-214-2025.htm`):

| Tributo | Competência | Alíquota | Fundamento |
|---|---|---|---|
| CBS | 2026 | **0,9%** | art. 346 |
| CBS | 2027-2028 | — | art. 347: alíquota de referência (art. 293, §4º, II) **reduzida em 0,1 p.p.** |
| CBS | 2029 em diante | — | arts. 353 a 359 / 366 e 369 (fixação por referência) |
| IBS | 2027-2028 | **0,10%** (0,05% estadual + 0,05% municipal) | art. 294, III, "a" e art. 344 |
| IBS | 2029 | **0,30%** | art. 294, III, "b" |
| IBS | 2030 | **0,60%** | art. 294, III, "c" |
| IBS | 2031 | **0,90%** | art. 294, III, "d" |
| IBS | 2032 | **1,20%** | art. 294, III, "e" |
| IBS | 2033 em diante | — | art. 294, III, "f": percentual integral, definido em lei específica |
| IBS | 2026 | — | não fixado: o ano de 2026 é de teste da CBS (art. 346) sem alíquota de IBS na lei |

**Por que recusar em vez de chutar:** as competências marcadas com "—" são exatamente onde alguém colocaria
"0,1%" por analogia. A lei não autoriza analogia em alíquota; um número inventado aqui viraria nota fiscal errada,
com multa do destinatário e do fisco.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

#: Arquivo da lei, para o consumidor conferir a fonte sem sair do repositório.
ARQUIVO_DA_LEI = "sources/oficiais/insumos-2026-12-03/lc-214-2025.htm"
#: Hash sobre o conteúdo com fim de linha **normalizado** (`\\r\\n` -> `\\n`).
#:
#: O arquivo foi salvo com CRLF (é o que o Planalto entrega), mas o git pode reescrever o fim de linha no
#: checkout — o mesmo problema já registrado para `data/municipios-nfse.json`. Comparar o byte cru faria o teste
#: passar aqui e falhar no CI, como aconteceu; normalizar compara **conteúdo**, que é o que importa.
SHA256_DA_LEI = "147963f5f4f0a74562f7dfc92bf15b360993d5fd999a36506870a213be277aa8"


class AliquotaNaoFixadaEmLei(Exception):
    """A competência existe, mas a lei não fixa número: delega a outro ato normativo.

    Carrega `artigo` para a tela e o log poderem dizer **o que** falta, em vez de "não suportado".
    """

    def __init__(self, tributo: str, competencia: int, artigo: str) -> None:
        super().__init__(
            f"alíquota de {tributo} para {competencia} não está fixada em número na LC 214/2025 "
            f"({artigo}); o motor não estima alíquota"
        )
        self.tributo = tributo
        self.competencia = competencia
        self.artigo = artigo


@dataclass(frozen=True, slots=True)
class Aliquota:
    tributo: str
    competencia: int
    valor: Decimal
    fundamento: str
    fonte: str = ARQUIVO_DA_LEI
    fonte_sha256: str = SHA256_DA_LEI

    @property
    def percentual(self) -> str:
        return f"{self.valor}%"


def _ano(competencia: date | int) -> int:
    return competencia.year if isinstance(competencia, date) else int(competencia)


#: IBS por ano-calendário, do art. 294, III. Só os anos com número na lei.
_IBS_POR_ANO: dict[int, tuple[str, str]] = {
    2027: ("0.10", "art. 294, III, 'a' (0,1%) e art. 344 (0,05% estadual + 0,05% municipal)"),
    2028: ("0.10", "art. 294, III, 'a' (0,1%) e art. 344 (0,05% estadual + 0,05% municipal)"),
    2029: ("0.30", "art. 294, III, 'b'"),
    2030: ("0.60", "art. 294, III, 'c'"),
    2031: ("0.90", "art. 294, III, 'd'"),
    2032: ("1.20", "art. 294, III, 'e'"),
}


def aliquota_cbs(competencia: date | int) -> Aliquota:
    """CBS: número **só** em 2026 (art. 346); de 2027 em diante a lei delega."""
    ano = _ano(competencia)
    if ano == 2026:
        return Aliquota(
            tributo="CBS",
            competencia=ano,
            valor=Decimal("0.9"),
            fundamento="art. 346 (0,9% para fatos geradores de 2026)",
        )
    if ano < 2026:
        raise AliquotaNaoFixadaEmLei(
            "CBS", ano, "a lei só fixa número a partir de 2026 (art. 346); antes disso não há CBS"
        )
    if ano in {2027, 2028}:
        raise AliquotaNaoFixadaEmLei(
            "CBS",
            ano,
            "art. 347: alíquota de referência do art. 293, §4º, II, reduzida em 0,1 p.p. — "
            "depende da lei específica que fixar a referência",
        )
    raise AliquotaNaoFixadaEmLei(
        "CBS",
        ano,
        "arts. 353 a 359 (2027-2033) e 366/369 (2034-2035): fixação por alíquota de referência",
    )


def aliquota_ibs(competencia: date | int) -> Aliquota:
    """IBS: números do art. 294, III para 2027-2032; 2026 e 2033+ são recusa declarada."""
    ano = _ano(competencia)
    if ano == 2026:
        raise AliquotaNaoFixadaEmLei(
            "IBS",
            ano,
            "2026 é ano de teste da CBS (art. 346); a lei não fixa alíquota de IBS em 2026",
        )
    if ano in _IBS_POR_ANO:
        valor, fundamento = _IBS_POR_ANO[ano]
        return Aliquota(tributo="IBS", competencia=ano, valor=Decimal(valor), fundamento=fundamento)
    if ano >= 2033:
        raise AliquotaNaoFixadaEmLei(
            "IBS",
            ano,
            "art. 294, III, 'f': percentual integral da alíquota, a ser fixado em lei específica",
        )
    raise AliquotaNaoFixadaEmLei("IBS", ano, "art. 294 só escalona o IBS de 2027 a 2032")


def ibs_por_ente(competencia: date | int) -> dict[str, Decimal]:
    """Reparte o IBS de 2027-2028 entre Estado e Município, como o art. 344 manda.

    Fora desse biênio a lei não fixa a repartição em número; recusar é melhor do que dividir no meio por
    conveniência.
    """
    ano = _ano(competencia)
    if ano not in {2027, 2028}:
        raise AliquotaNaoFixadaEmLei(
            "IBS",
            ano,
            "art. 344 só fixa a repartição estadual/municipal em 2027 e 2028 (0,05% cada)",
        )
    return {"estadual": Decimal("0.05"), "municipal": Decimal("0.05")}


def vigente_em(competencia: date | int) -> tuple[Aliquota | None, Aliquota | None]:
    """CBS e IBS da competência, **cada um** `None` quando a lei não fixa número.

    Um lado não depende do outro: em 2026 a CBS tem número (art. 346) e o IBS não tem; em 2030 o IBS tem
    (art. 294) e a CBS não. Devolver `None` no lado ausente é o que permite calcular o que dá e recusar só o
    resto, em vez de derrubar a operação inteira.
    """
    ano = _ano(competencia)
    try:
        cbs: Aliquota | None = aliquota_cbs(ano)
    except AliquotaNaoFixadaEmLei:
        cbs = None
    try:
        ibs: Aliquota | None = aliquota_ibs(ano)
    except AliquotaNaoFixadaEmLei:
        ibs = None
    return cbs, ibs


def sha256_da_lei() -> str:
    """SHA-256 do conteúdo da lei com fim de linha normalizado — é o valor de `SHA256_DA_LEI`."""
    from pathlib import Path as _Path

    bruto = _Path(ARQUIVO_DA_LEI).read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(bruto).hexdigest()


__all__ = [
    "ARQUIVO_DA_LEI",
    "SHA256_DA_LEI",
    "Aliquota",
    "AliquotaNaoFixadaEmLei",
    "aliquota_cbs",
    "aliquota_ibs",
    "ibs_por_ente",
    "sha256_da_lei",
    "vigente_em",
]
