"""A parte devolvida de um item: cada valor é o acumulado até esta devolução menos o acumulado até a anterior.

Por isso a soma das partes é a nota original, sem ajuste na última. O valor que o leiaute define como base x alíquota sai da
**base acumulada**, e não da quantidade: assim a parte fica a menos de 1,5 centavo da conta refeita, e em centavos inteiros a
diferença é no máximo 1, que é o que a devolução aceita (ADR-029).

`PartesDoItem.grupo` percorre o grupo como ele foi no pedido `/v2`: dinheiro (`_cents`) e quantidade (`q..._dec`) são partidos;
alíquota, código e valor por unidade passam iguais.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from math import floor
from typing import Any, Final, NamedTuple

MEIO: Final = Fraction(1, 2)
#: A quantidade do leiaute tem 4 casas: a conta é em décimos de milésimo.
ESCALA_DA_QUANTIDADE: Final = 10_000
MILHAO: Final = 1_000_000

#: Valor -> pares (base, fator) das contas do leiaute. Vale o primeiro par que o grupo traz. `_ppm` é percentual; `_dec`, valor
#: por unidade.
CONTAS: Final[dict[str, tuple[tuple[str, str], ...]]] = {
    "vProd_cents": (("qCom_dec", "vUnCom_cents"), ("qCom_dec", "vUnCom_dec")),
    "vICMS_cents": (("vBC_cents", "pICMS_ppm"),),
    "vICMSOp_cents": (("vBC_cents", "pICMS_ppm"),),
    "vICMSDif_cents": (("vICMSOp_cents", "pDif_ppm"),),
    "vICMSMono_cents": (("qBCMono_dec", "adRemICMS_dec"),),
    "vICMSMonoOp_cents": (("qBCMono_dec", "adRemICMS_dec"),),
    "vICMSMonoDif_cents": (("vICMSMonoOp_cents", "pDif_ppm"),),
    "vICMSMonoReten_cents": (("qBCMonoReten_dec", "adRemICMSReten_dec"),),
    "vICMSMonoRet_cents": (("qBCMonoRet_dec", "adRemICMSRet_dec"),),
    "vFCP_cents": (("vBCFCP_cents", "pFCP_ppm"), ("vBC_cents", "pFCP_ppm")),
    "vFCPDif_cents": (("vFCP_cents", "pFCPDif_ppm"),),
    "vFCPUFDest_cents": (("vBCFCPUFDest_cents", "pFCPUFDest_ppm"),),
    "vPIS_cents": (("vBC_cents", "pPIS_ppm"), ("qBCProd_dec", "vAliqProd_dec")),
    "vCOFINS_cents": (("vBC_cents", "pCOFINS_ppm"), ("qBCProd_dec", "vAliqProd_dec")),
    "vIPI_cents": (("vBC_cents", "pIPI_ppm"), ("qUnid_dec", "vUnid_dec")),
    "vIS_cents": (("vBCIS_cents", "pIS_ppm"), ("qTrib_dec", "adRemIS_dec")),
    "vTribRegIBSUF_cents": (("vBC_cents", "pAliqEfetRegIBSUF_ppm"),),
    "vTribRegIBSMun_cents": (("vBC_cents", "pAliqEfetRegIBSMun_ppm"),),
    "vTribRegCBS_cents": (("vBC_cents", "pAliqEfetRegCBS_ppm"),),
    "vIBSMono_cents": (("qBCMono_dec", "adRemIBS_dec"),),
    "vIBSMonoUF_cents": (("vBCMono_cents", "pAliqMonoUF_ppm"),),
    "vIBSMonoMun_cents": (("vBCMono_cents", "pAliqMonoMun_ppm"),),
    "vIBSMonoReten_cents": (("qBCMonoReten_dec", "adRemIBSReten_dec"), ("vBCMonoReten_cents", "pAliqMonoReten_ppm")),
    "vCBSMono_cents": (("qBCMono_dec", "adRemCBS_dec"), ("vBCMono_cents", "pAliqMonoCBS_ppm")),
    "vCBSMonoReten_cents": (("qBCMonoReten_dec", "adRemCBSReten_dec"), ("vBCMonoReten_cents", "pAliqMonoReten_ppm")),
}  # fmt: skip
#: Valor que o leiaute define como a diferença de outros dois, sem tolerância.
DIFERENCAS: Final = {
    "vICMS_cents": ("vICMSOp_cents", "vICMSDif_cents"),
    "vICMSMono_cents": ("vICMSMonoOp_cents", "vICMSMonoDif_cents"),
    "vFCPEfet_cents": ("vFCP_cents", "vFCPDif_cents"),
}
#: Valor que é a soma de outros dois.
SOMAS: Final = {"vIBSMono_cents": ("vIBSMonoUF_cents", "vIBSMonoMun_cents")}

#: Dinheiro por unidade: não se parte.
POR_UNIDADE: Final = frozenset({"vUnCom_cents", "vPart_cents"})


class Acumulado(NamedTuple):
    """Um valor da nota original: o que já tinha voltado, o que terá voltado com esta devolução, e o total."""

    antes: int
    depois: int
    total: int

    @property
    def parte(self) -> int:
        return self.depois - self.antes

    def menos(self, outro: Acumulado) -> Acumulado:
        return Acumulado(*(a - b for a, b in zip(self, outro, strict=True)))

    def mais(self, outro: Acumulado) -> Acumulado:
        return Acumulado(*(a + b for a, b in zip(self, outro, strict=True)))


def em_quantidade(texto: str) -> int:
    return int(Fraction(texto) * ESCALA_DA_QUANTIDADE)


def _texto(quantidade: int) -> str:
    inteiro, casas = divmod(quantidade, ESCALA_DA_QUANTIDADE)
    return f"{inteiro}.{casas:04d}"


def proporcional(base: Acumulado, total: int) -> Acumulado:
    fator = Fraction(total, base.total) if base.total else Fraction(0)
    return Acumulado(floor(base.antes * fator + MEIO), floor(base.depois * fator + MEIO), total)


def pela_conta(base: Acumulado, fator: Fraction, total: int) -> Acumulado | None:
    """`base x fator`, acumulado, fechando no `total` da nota. `None` se ela está a 1 centavo ou mais da própria conta.

    O corte do arredondamento é meio centavo, deslocado o bastante para a base inteira dar o valor da nota."""
    diferenca = total - base.total * fator
    if abs(diferenca) >= 1:
        return None
    corte = (1 + diferenca) / 2
    return Acumulado(floor(base.antes * fator + corte), floor(base.depois * fator + corte), total)


def _fator(base: str, fator: str, valor: object) -> Fraction:
    por_unidade = 1 if base.endswith("_cents") else ESCALA_DA_QUANTIDADE
    if fator.endswith("_ppm"):
        return Fraction(str(valor)) / MILHAO
    em_centavos = 1 if fator.endswith("_cents") else 100
    return Fraction(str(valor)) * em_centavos / por_unidade


def _soma(arvore: Mapping[str, Any], campos: tuple[str, ...]) -> int:
    return sum(
        _soma(valor, campos) if isinstance(valor, Mapping) else valor if campo in campos else 0
        for campo, valor in arvore.items()
    )


class PartesDoItem:
    def __init__(self, antes: int, depois: int, total: int) -> None:
        """Em décimos de milésimo da unidade comercial."""
        self.quantidade = Acumulado(antes, depois, total)

    def acumulado(self, dados: Mapping[str, Any], campo: str) -> Acumulado:
        valor = dados[campo]
        if campo == "qCom_dec":
            return self.quantidade
        if campo.endswith("_dec"):
            return proporcional(self.quantidade, em_quantidade(valor))
        for juntos, sinal in ((DIFERENCAS, -1), (SOMAS, 1)):
            um, outro = juntos.get(campo, ("", ""))
            if um in dados and outro in dados and dados[um] + sinal * dados[outro] == valor:
                a, b = self.acumulado(dados, um), self.acumulado(dados, outro)
                return a.mais(b) if sinal > 0 else a.menos(b)
        for base, fator in CONTAS.get(campo, ()):
            if dados.get(base) is not None and dados.get(fator) is not None:
                conta = pela_conta(
                    self.acumulado(dados, base), _fator(base, fator, dados[fator]), valor
                )
                if conta is not None:
                    return conta
        return proporcional(self.quantidade, valor)

    def grupo(
        self, dados: Mapping[str, Any], contexto: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        """`contexto`: o grupo de cima, quando a base da conta está nele."""
        todos = {**(contexto or {}), **dados}
        return {campo: self._parte(todos, campo, valor) for campo, valor in dados.items()}

    def _parte(self, dados: Mapping[str, Any], campo: str, valor: Any) -> Any:
        if campo == "gIBSCBS":
            return self._ibs_cbs(valor)
        if campo == "gIBSCBSMono":
            return self._monofasico(valor)
        if isinstance(valor, Mapping):
            return self.grupo(valor)
        if campo.endswith("_cents") and campo not in POR_UNIDADE:
            return self.acumulado(dados, campo).parte
        if campo.startswith("q") and campo.endswith("_dec"):
            return _texto(self.acumulado(dados, campo).parte)
        return valor

    def _monofasico(self, g: Mapping[str, Any]) -> dict[str, Any]:
        """O total de cada tributo é o padrão mais o retido (NT 2025.002-RTC v1.62, UB105a-10 e UB105b-10)."""
        partes = self.grupo(g)
        for tributo in ("IBS", "CBS"):
            total = f"vTot{tributo}MonoItem_cents"
            parcelas = (f"v{tributo}Mono_cents", f"v{tributo}MonoReten_cents")
            if g.get(total) == _soma(g, parcelas):
                partes[total] = _soma(partes, parcelas)
        return partes

    def _ibs_cbs(self, g: Mapping[str, Any]) -> dict[str, Any]:
        """`gIBSCBS`: o tributo de cada ente sai da base, menos a redução dela; o diferido e o devolvido saem do tributo."""
        base = self.acumulado(g, "vBC_cents")
        reducoes = {
            campo: proporcional(base, valor) for campo, valor in g.get("gRedBC", {}).items()
        }
        saida = {**g, "vBC_cents": base.parte}
        if reducoes:
            saida["gRedBC"] = {campo: reducao.parte for campo, reducao in reducoes.items()}
        if "gTribRegular" in g:
            saida["gTribRegular"] = self.grupo(g["gTribRegular"], g)
        for nome, tributo in (("gIBSUF", "IBS"), ("gIBSMun", "IBS"), ("gCBS", "CBS")):
            reducao = reducoes.get(f"vRedBC{tributo}_cents")
            saida[nome] = self._do_ente(nome[1:], g[nome], base.menos(reducao) if reducao else base)
        saida["vIBS_cents"] = saida["gIBSUF"]["vIBSUF_cents"] + saida["gIBSMun"]["vIBSMun_cents"]
        return saida

    def _do_ente(self, ente: str, grupo: Mapping[str, Any], base: Acumulado) -> dict[str, Any]:
        aliquota = grupo["gRed"]["pAliqEfet_ppm"] if "gRed" in grupo else grupo[f"p{ente}_ppm"]
        saidas = [
            (nome, f"v{nome[1:]}_cents", f"p{nome[1:]}_ppm")
            for nome in ("gDif", "gDevTrib")
            if nome in grupo
        ]
        bruto = grupo[f"v{ente}_cents"] + sum(grupo[nome][valor] for nome, valor, _ in saidas)
        resto = pela_conta(base, Fraction(aliquota, MILHAO), bruto) or proporcional(
            self.quantidade, bruto
        )
        partes = dict(grupo)
        for nome, valor, percentual in saidas:
            fator = Fraction(grupo[nome].get(percentual, 0), MILHAO)
            tirado = pela_conta(resto, fator, grupo[nome][valor]) or proporcional(
                resto, grupo[nome][valor]
            )
            partes[nome] = {**grupo[nome], valor: tirado.parte}
            resto = resto.menos(tirado)
        partes[f"v{ente}_cents"] = resto.parte
        return partes


__all__ = ["CONTAS", "Acumulado", "PartesDoItem", "em_quantidade", "pela_conta", "proporcional"]
