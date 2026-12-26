"""Reforma tributária (IBS/CBS) na NF-e: grupo `IBSCBS` gerado do leiaute oficial.

O que mudou em relação à versão anterior: ela **recusava** tudo, porque faltava o pacote oficial de schemas. O pacote
foi baixado (PL 010h v1.03, sha256 `bcbf6b27…`) e — achado registrado em `docs/REFERENCIAS.md` §29 — os quatro XSD
de NF-e são **byte-idênticos** aos que já estavam no repositório. O leiaute sempre permitiu o grupo
(`leiauteNFe_v4.00.xsd`: `IBSCBS` tipo `TTribNFe`, `minOccurs="0"`); o que faltava era código.

Estrutura lida do XSD (`DFeTiposBasicos_v1.00.xsd`), não de memória:

```
IBSCBS (TTribNFe)
├── CST               TCST      pattern \\d{3}
├── cClassTrib        TcClassTrib pattern \\d{6}
├── [indDoacao]
├── choice
│   └── gIBSCBS (TCIBS_NFe)
│       ├── vBC
│       ├── gIBSUF  { pIBSUF, vIBSUF }
│       ├── gIBSMun { pIBSMun, vIBSMun }
│       ├── vIBS
│       └── gCBS    { pCBS, vCBS }
└── [gTribSN, gEstornoCred, ...]
```

**O que o motor NÃO escolhe:** `CST` e `cClassTrib`. São códigos de tabela da NT 2025.002, e o XSD valida apenas o
**formato**, não o significado. Escolher "código que parece certo" é o que a regra A4 proíbe: eles vêm do chamador.

**O que o motor confere** (`conferir`, chamado por `app.nfe.gerador` antes de montar o XML): CST e `cClassTrib` nas
tabelas oficiais vigentes na emissão, o que os indicadores deles exigem e vedam e a alíquota do ano, com as regras de
`app.rtc.nfe`.

**O que o motor calcula:** `vIBSUF`, `vIBSMun` e `vCBS` a partir da base e das alíquotas, com empate para o par (ABNT NBR
5891, ADR-017), o arredondamento com que o contrato v2 confere esses valores, e confere que `vIBS = vIBSUF + vIBSMun`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from types import SimpleNamespace

from lxml import etree

from app.contrato_v2.tipos import arredonda_par
from app.core.catalogo_erros import CodigoErro
from app.nfe.base import ErroDeNFe
from app.rtc import nfe as rtc_nfe

CENTAVO = Decimal("0.01")
CST_PATTERN = re.compile(r"^[0-9]{3}$")
C_CLASS_TRIB_PATTERN = re.compile(r"^[0-9]{6}$")

#: Texto mantido para quem já chama a recusa: emissão **sem** os dados da reforma continua não inventando grupo.
MOTIVO = (
    "emissão de NF-e com IBS/CBS exige CST e cClassTrib informados: são códigos de tabela da NT 2025.002 e o "
    "motor não os escolhe. O leiaute vigente permite o grupo (IBSCBS minOccurs=0), mas permitir não é decidir."
)


class ReformaSemFonte(ErroDeNFe):
    """Pedido de emissão com IBS/CBS sem os dados fiscais obrigatórios.

    O nome ficou por compatibilidade com quem já tratava esta exceção; a causa hoje é **falta de dado do
    chamador**, não de fonte no repositório.
    """


class ReformaInvalida(ErroDeNFe):
    """Dados da reforma inconsistentes (formato de código, base ou alíquota)."""


@dataclass(frozen=True, slots=True)
class TributoReforma:
    """IBS/CBS de um item, **informado pelo chamador**.

    `cst` e `c_class_trib` são decisão fiscal do usuário (tabela da NT 2025.002). As alíquotas vêm por item porque
    a reforma tem alíquota por produto/regime; quando a lei fixa o número por competência, use
    `app/tributario/reforma.py` para obtê-las.
    """

    cst: str
    c_class_trib: str
    base: Decimal
    p_ibs_uf: Decimal
    p_ibs_mun: Decimal
    p_cbs: Decimal
    ind_doacao: str | None = None

    def __post_init__(self) -> None:
        if not CST_PATTERN.match(self.cst):
            raise ReformaInvalida(f"CST precisa ter 3 dígitos: {self.cst!r}")
        if not C_CLASS_TRIB_PATTERN.match(self.c_class_trib):
            raise ReformaInvalida(f"cClassTrib precisa ter 6 dígitos: {self.c_class_trib!r}")
        if self.base < 0:
            raise ReformaInvalida("base do IBS/CBS não pode ser negativa")
        for rotulo, valor in (
            ("pIBSUF", self.p_ibs_uf),
            ("pIBSMun", self.p_ibs_mun),
            ("pCBS", self.p_cbs),
        ):
            if valor < 0 or valor > 100:
                raise ReformaInvalida(f"{rotulo} precisa estar entre 0 e 100: {valor}")
        if self.ind_doacao is not None and self.ind_doacao not in {"0", "1"}:
            raise ReformaInvalida(f"indDoacao precisa ser '0' ou '1': {self.ind_doacao!r}")

    def _valor(self, aliquota: Decimal) -> Decimal:
        # base x alíquota / 100, em centavos.
        return Decimal(arredonda_par(self.base * aliquota)) / 100

    @property
    def valor_ibs_uf(self) -> Decimal:
        return self._valor(self.p_ibs_uf)

    @property
    def valor_ibs_mun(self) -> Decimal:
        return self._valor(self.p_ibs_mun)

    @property
    def valor_ibs(self) -> Decimal:
        return self.valor_ibs_uf + self.valor_ibs_mun

    @property
    def valor_cbs(self) -> Decimal:
        return self._valor(self.p_cbs)


def _grupo(dados: TributoReforma) -> SimpleNamespace:
    """O `IBSCBS` que `montar_grupo` escreve, com os nomes que `app.rtc.nfe` lê (só o `gIBSCBS` simples)."""

    def parcela(tag: str, percentual: Decimal, valor: Decimal) -> SimpleNamespace:
        return SimpleNamespace(
            **{f"p{tag}_ppm": int(percentual * 10_000), f"v{tag}_cents": int(valor * 100)},
            gRed=None,
            gDif=None,
            gDevTrib=None,
            gALCZFMCBS=None,
            indTransicao408=None,
        )

    return SimpleNamespace(
        CST=dados.cst,
        cClassTrib=dados.c_class_trib,
        gIBSCBS=SimpleNamespace(
            vBC_cents=arredonda_par(dados.base * 100),
            vIBS_cents=int(dados.valor_ibs * 100),
            gIBSUF=parcela("IBSUF", dados.p_ibs_uf, dados.valor_ibs_uf),
            gIBSMun=parcela("IBSMun", dados.p_ibs_mun, dados.valor_ibs_mun),
            gCBS=parcela("CBS", dados.p_cbs, dados.valor_cbs),
            gTribRegular=None,
            gTribCompraGov=None,
        ),
        gIBSCBSMono=None,
        gTransfCred=None,
        gAjusteCompet=None,
        gEstornoCred=None,
        gCredPresOper=None,
        gCredPresIBSZFM=None,
    )


def conferir(
    itens: Iterable[tuple[int, TributoReforma, str]], contexto: rtc_nfe.ContextoNfe
) -> None:
    """Confere os itens `(nItem, tributo, NCM)` pelas tabelas oficiais; `ReformaInvalida` com todas as divergências."""
    recusas: list[str] = []

    def registrar(_codigo: CodigoErro, **detalhe: object) -> None:
        recusas.append(f"item {detalhe['item']}, {detalhe['tag']}: {detalhe['regra']}")

    for numero, dados, ncm in itens:
        rtc_nfe.conferir_item(registrar, numero, _grupo(dados), contexto, ncm=ncm)
    if recusas:
        raise ReformaInvalida("; ".join(recusas))


def recusar_sem_fonte() -> None:
    """Levanta a recusa padrão quando o chamador pede reforma sem informar os códigos."""
    raise ReformaSemFonte(MOTIVO)


def dec(valor: Decimal) -> str:
    """Valor no formato do leiaute: 2 casas e **ponto** decimal.

    O leiaute não usa vírgula: `TDec_0302_04RTC` tem `pattern` com `\\.`. Escrever `0,0500` faz o XSD recusar — foi o
    que a validação mostrou na primeira tentativa.
    """
    return f"{valor.quantize(CENTAVO, rounding=ROUND_HALF_UP):.2f}"


def montar_grupo(pai: etree._Element, dados: TributoReforma, *, ns: str) -> etree._Element:
    """Cria o `IBSCBS` dentro de `imposto`, na ordem exata do XSD."""
    grupo = etree.SubElement(pai, f"{ns}IBSCBS")
    etree.SubElement(grupo, f"{ns}CST").text = dados.cst
    etree.SubElement(grupo, f"{ns}cClassTrib").text = dados.c_class_trib
    if dados.ind_doacao is not None:
        etree.SubElement(grupo, f"{ns}indDoacao").text = dados.ind_doacao

    ibs_cbs = etree.SubElement(grupo, f"{ns}gIBSCBS")
    etree.SubElement(ibs_cbs, f"{ns}vBC").text = dec(dados.base)

    ibs_uf = etree.SubElement(ibs_cbs, f"{ns}gIBSUF")
    etree.SubElement(ibs_uf, f"{ns}pIBSUF").text = f"{dados.p_ibs_uf:.4f}"
    etree.SubElement(ibs_uf, f"{ns}vIBSUF").text = dec(dados.valor_ibs_uf)

    ibs_mun = etree.SubElement(ibs_cbs, f"{ns}gIBSMun")
    etree.SubElement(ibs_mun, f"{ns}pIBSMun").text = f"{dados.p_ibs_mun:.4f}"
    etree.SubElement(ibs_mun, f"{ns}vIBSMun").text = dec(dados.valor_ibs_mun)

    etree.SubElement(ibs_cbs, f"{ns}vIBS").text = dec(dados.valor_ibs)

    cbs = etree.SubElement(ibs_cbs, f"{ns}gCBS")
    etree.SubElement(cbs, f"{ns}pCBS").text = f"{dados.p_cbs:.4f}"
    etree.SubElement(cbs, f"{ns}vCBS").text = dec(dados.valor_cbs)
    return grupo


def montar_total(
    pai: etree._Element, itens: list[TributoReforma], *, ns: str
) -> etree._Element | None:
    """Cria o `IBSCBSTot` em `total`, somando os itens. `None` quando não há item com reforma.

    No totalizador o leiaute exige **`vDif` e `vDevTrib` antes** do valor (`TIBSCBSMonoTot`: `gIBSUF` =
    `vDif`, `vDevTrib`, `vIBSUF`, todos obrigatórios). Sem eles o XSD recusa, mesmo quando não há diferimento nem
    devolução — zero é o valor correto, omitir não é.
    """
    if not itens:
        return None
    total = etree.SubElement(pai, f"{ns}IBSCBSTot")
    base = sum((item.base for item in itens), Decimal("0"))
    v_ibs_uf = sum((item.valor_ibs_uf for item in itens), Decimal("0"))
    v_ibs_mun = sum((item.valor_ibs_mun for item in itens), Decimal("0"))
    v_cbs = sum((item.valor_cbs for item in itens), Decimal("0"))
    etree.SubElement(total, f"{ns}vBCIBSCBS").text = dec(base)

    g_ibs = etree.SubElement(total, f"{ns}gIBS")
    # O total agrupa por ente: `gIBS/gIBSUF/...`, não `gIBS/vIBSUF`. O teste contra o XSD foi quem apontou.
    g_ibs_uf = etree.SubElement(g_ibs, f"{ns}gIBSUF")
    etree.SubElement(g_ibs_uf, f"{ns}vDif").text = dec(Decimal("0"))
    etree.SubElement(g_ibs_uf, f"{ns}vDevTrib").text = dec(Decimal("0"))
    etree.SubElement(g_ibs_uf, f"{ns}vIBSUF").text = dec(v_ibs_uf)
    g_ibs_mun = etree.SubElement(g_ibs, f"{ns}gIBSMun")
    etree.SubElement(g_ibs_mun, f"{ns}vDif").text = dec(Decimal("0"))
    etree.SubElement(g_ibs_mun, f"{ns}vDevTrib").text = dec(Decimal("0"))
    etree.SubElement(g_ibs_mun, f"{ns}vIBSMun").text = dec(v_ibs_mun)
    etree.SubElement(g_ibs, f"{ns}vIBS").text = dec(v_ibs_uf + v_ibs_mun)
    # `vCredPres` e `vCredPresCondSus` são obrigatórios no totalizador, mesmo sem crédito presumido.
    etree.SubElement(g_ibs, f"{ns}vCredPres").text = dec(Decimal("0"))
    etree.SubElement(g_ibs, f"{ns}vCredPresCondSus").text = dec(Decimal("0"))

    g_cbs = etree.SubElement(total, f"{ns}gCBS")
    etree.SubElement(g_cbs, f"{ns}vDif").text = dec(Decimal("0"))
    etree.SubElement(g_cbs, f"{ns}vDevTrib").text = dec(Decimal("0"))
    etree.SubElement(g_cbs, f"{ns}vCBS").text = dec(v_cbs)
    etree.SubElement(g_cbs, f"{ns}vCredPres").text = dec(Decimal("0"))
    etree.SubElement(g_cbs, f"{ns}vCredPresCondSus").text = dec(Decimal("0"))
    return total


__all__ = [
    "CST_PATTERN",
    "C_CLASS_TRIB_PATTERN",
    "MOTIVO",
    "ReformaInvalida",
    "ReformaSemFonte",
    "TributoReforma",
    "conferir",
    "dec",
    "montar_grupo",
    "montar_total",
    "recusar_sem_fonte",
]
