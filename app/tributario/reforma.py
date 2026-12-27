"""Alíquotas de IBS e CBS que a **lei fixa em número** — e recusa onde ela delega.

A regra do projeto é não inventar alíquota. Aqui isso vira código: cada competência ou tem número com artigo,
ou levanta `AliquotaNaoFixadaEmLei` dizendo **qual dispositivo** delegou a fixação. Não existe "alíquota padrão"
embutida, nem default silencioso.

O que a LC 214/2025 fixa (texto salvo em `sources/oficiais/insumos-2026-12-03/lc-214-2025.htm`):

| Tributo | Competência | Alíquota | Fundamento |
|---|---|---|---|
| CBS | 2026 | **0,9%** | art. 346 |
| CBS | 2027-2028 | — | art. 347: alíquota de referência (art. 18, §8º, I) **reduzida em 0,1 p.p.** |
| CBS | 2029 em diante | — | art. 18, §8º, I, e arts. 353 a 359, 366 e 369: resolução do Senado |
| IBS | 2026 | **0,1%** estadual, municipal sem alíquota | art. 343 |
| IBS | 2027-2028 | **0,05%** estadual + **0,05%** municipal | art. 344 |
| IBS | 2029 em diante | — | art. 18, §8º, II, e arts. 361 a 366 e 369: resolução do Senado |

A NT 2025.002 v1.53 (regras UB18-10 e UB37-10) repete esses números para o leiaute da NF-e: pIBSUF 0,1% e
pIBSMun 0% em 2026; 0,05% e 0,05% em 2027 e 2028.

Correção registrada (lote E11, 2026-12-13): a versão anterior deste módulo dizia que a lei não fixava IBS em 2026
e escalonava o IBS de 2029 a 2032 pelo art. 294, III. O art. 294 é do Regime de Tributação Específica do Futebol
(TEF, arts. 293 e 294: "as alíquotas dos tributos que compõem o TEF"), não do IBS geral; e o art. 343 fixa 0,1%
estadual em 2026. Os testes de `tests/test_tributario_reforma_aliquotas.py` leem os dois artigos no texto salvo.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.tributario.aliquotas_publicadas import CBS_PUBLICADA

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


#: IBS por ano-calendário: (estadual, municipal, fundamento). Só os anos com número na lei.
_IBS_POR_ANO: dict[int, tuple[str, str, str]] = {
    2026: ("0.1", "0", "art. 343 (0,1% estadual em 2026; a lei não cria parcela municipal no ano)"),
    2027: ("0.05", "0.05", "art. 344 (0,05% estadual + 0,05% municipal)"),
    2028: ("0.05", "0.05", "art. 344 (0,05% estadual + 0,05% municipal)"),
}
_REFERENCIA_IBS = (
    "art. 18, §8º, II, e arts. 361 a 366 e 369: alíquotas de referência do IBS fixadas por resolução do "
    "Senado Federal"
)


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
            "art. 347: alíquota de referência (art. 18, §8º, I) reduzida em 0,1 p.p. — "
            "depende da resolução do Senado que fixar a referência",
        )
    raise AliquotaNaoFixadaEmLei(
        "CBS",
        ano,
        "art. 18, §8º, I, e arts. 353 a 359, 366 e 369: fixação por alíquota de referência",
    )


#: CBS que a lei delega (art. 347) e o Senado já fixou, por ano. Fora de `aliquota_cbs` de propósito: aquela função só
#: responde o número escrito **na lei**, e quem a usa em outros documentos continua recebendo a recusa. Ano sem
#: resolução publicada fica de fora: nada é estimado.
_CBS_POR_ATO: dict[int, Aliquota] = {
    2027: Aliquota(
        tributo="CBS",
        competencia=2027,
        valor=CBS_PUBLICADA[2027],
        fundamento=(
            "Resolução do Senado Federal 61/2026, art. 1º (referência de 10,5% em 2027), reduzida em 0,1 ponto "
            "percentual (LC 214/2025, art. 347)"
        ),
        fonte="sources/oficiais/nfe-2027-2026-12-22/resolucao-senado-61-2026.pdf",
        fonte_sha256="5e097cd805addcc17842e45c402cfd98af0d8a16c61f6d767b988204a891d4e6",
    ),
}


def cbs_fixada_por_ato(competencia: date | int) -> Aliquota | None:
    """CBS do ano fixada por resolução do Senado, já com a redução do art. 347; `None` sem ato publicado."""
    return _CBS_POR_ATO.get(_ano(competencia))


def ibs_por_ente(competencia: date | int) -> dict[str, Decimal]:
    """IBS estadual e municipal da competência, como os arts. 343 e 344 fixam; fora de 2026-2028, recusa."""
    ano = _ano(competencia)
    if ano in _IBS_POR_ANO:
        estadual, municipal, _ = _IBS_POR_ANO[ano]
        return {"estadual": Decimal(estadual), "municipal": Decimal(municipal)}
    if ano < 2026:
        raise AliquotaNaoFixadaEmLei(
            "IBS", ano, "a lei só fixa número a partir de 2026 (art. 343); antes disso não há IBS"
        )
    raise AliquotaNaoFixadaEmLei("IBS", ano, _REFERENCIA_IBS)


def aliquota_ibs(competencia: date | int) -> Aliquota:
    """IBS total (estadual + municipal) dos arts. 343 e 344; 2029 em diante é recusa declarada."""
    ano = _ano(competencia)
    partes = ibs_por_ente(ano)
    return Aliquota(
        tributo="IBS",
        competencia=ano,
        valor=partes["estadual"] + partes["municipal"],
        fundamento=_IBS_POR_ANO[ano][2],
    )


def vigente_em(competencia: date | int) -> tuple[Aliquota | None, Aliquota | None]:
    """CBS e IBS da competência, **cada um** `None` quando a lei não fixa número.

    Um lado não depende do outro: em 2027 o IBS tem número (art. 344) e a CBS não (art. 347). Devolver `None`
    no lado ausente é o que permite calcular o que dá e recusar só o resto.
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
    "cbs_fixada_por_ato",
    "ibs_por_ente",
    "sha256_da_lei",
    "vigente_em",
]
