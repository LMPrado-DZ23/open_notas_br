"""Contas e exigências do IBS/CBS comuns aos DF-e do `DFeTiposBasicos_v1.00.xsd` (tipo `TCIBS`).

Cada documento chama estas funções com os **rótulos** das regras dele (número da regra G do Anexo I, página e código de
rejeição lido na linha da regra): a conta é uma só. Os grupos chegam com os nomes de tag do pedido (`app.rtc.grupos`,
`pIBSUF_ppm`, `gDif.vDif_cents`, ...), então o mesmo código serve a quem tiver esses atributos.

Arredondamento: o do contrato (ABNT NBR 5891, `nbr5891-half-even-v1`, `app.contrato_v2.pedido.arredonda_par`) sobre a
conta inteira em centavos. Os Anexos I aceitam R$ 0,01 de diferença; o contrato exige o valor exato da conta, como já
fazia no `gIBSCBS` simples. A alíquota efetiva (`pAliqEfet`) tem quatro casas no leiaute (`TDec_0302_04RTC`, 1 ppm): a
conta `p x (1 - pRedAliq/100) x (1 - pRedutor/100)` é aceita com até 1 ppm de diferença, a precisão do campo.

Contas (os rótulos dizem a regra de cada documento):

| conta | NFGás 1.00g | NFAg 1.00l | rejeição |
|---|---|---|---|
| alíquota efetiva com `gRed` (e `pRedutor` da compra governamental) | G78, G89, G101 | G84, G94, G106 | 390, 392, 394 |
| `vDif = vBC x alíquota x pDif` | G82, G93, G105 | G88, G98, G110 | 320, 325, 329 |
| `vDevTrib = vBC x alíquota x pDevTrib` (NT 2026.002) | §7 | §4 | 1041, 1043, 1045 |
| `vDif + vDevTrib <= vBC x alíquota` | G83, G95, G106 | G89, G101, G111 | 395, 396, 397 |
| `valor = vBC x alíquota - vDif - vDevTrib` | G84, G94, G107 | G90, G100, G112 | 318, 323, 327 |
| `vIBS = vIBSUF + vIBSMun` | G96 | G102 | 317 |
| tributação regular `vTribReg = vBC x pAliqEfetReg` | G112, G113, G118 | G117 a G119 | 333 a 335 |
| `gALCZFMCBS/vTribRegCBS = vBC x pAliqEfetRegCBS` (NT 2026.002) | §8 | §5 | 1024 |
| soma do `gTribCompraGov` = `vIBSUF + vIBSMun + vCBS` | p. 18 | G138 | 400 |

"Alíquota" é a efetiva quando há `gRed` (Observação 2 das regras). Alíquota do ano (316, 321, 326) pela LC 214/25
(`app.tributario.reforma`), com as exceções da NT 2026.004 v1.02 §3 (homologação em 2026 aceita as de 2027; CBS de 2027
sem número publicado; compra governamental em 2027 e 2028) e da NT 2026.002 (alíquota zero da CBS em ZFM/ALC e com
`gALCZFMCBS`). Ano sem número na lei não é conferido: quem confere é o autorizador.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from app.contrato_v2.pedido import arredonda_par
from app.core.catalogo_erros import CodigoErro
from app.tax import classificacoes
from app.tributario.reforma import AliquotaNaoFixadaEmLei, aliquota_cbs, ibs_por_ente

Registrar = Callable[..., None]
MILHAO = Decimal(1_000_000)
#: Precisão de `TDec_0302_04RTC`: quatro casas no percentual = 1 ppm.
PRECISAO_ALIQUOTA_PPM = 1
ENTES = ("UF", "Mun", "CBS")

#: NT 2026.002 (NFAg §5, NFGás §8) e NT 2026.004 v1.02 §3: municípios da ZFM e pares da mesma ALC (as cores da tabela
#: são cada área: a ALC 3 junta Boa Vista e Bonfim, a 4 Macapá e Santana, a 5 Brasiléia, Epitaciolândia e Cruzeiro do
#: Sul).
ZFM = frozenset({"1302603", "1303569", "1301902"})
ALC = (
    frozenset({"1304062"}),
    frozenset({"1100106"}),
    frozenset({"1400100", "1400159"}),
    frozenset({"1600303", "1600600"}),
    frozenset({"1200104", "1200252", "1200203"}),
)
#: NT 2026.002 (NFAg §3, NFGás §6, rejeição 1015): municípios em que a inscrição na SUFRAMA do emitente vale.
AREA_INCENTIVADA = ZFM.union(*ALC)
#: Anexo I, "Validações de Compras Governamentais" (rejeição 347): tpEnteGov 5 e 6 ficam fora da regra.
ENTES_GOVERNAMENTAIS = frozenset({"1", "2", "3", "4"})


@dataclass(frozen=True, slots=True)
class Rotulos:
    """Como cada documento cita as regras: `regra[chave]` é "G74 (rejeição 316, Anexo I 1.00g p. 12)".

    `reducao_vedada_sem_aliquota`: só a NFGás tem as G75, G86 e G98 (alíquota zero veda `gRed`); na NFAg a G82/G92/G104
    não condiciona o `gRed` da compra governamental à alíquota positiva (`reducao_compra_gov_so_com_aliquota`).
    `compra_gov_uf`: a exceção da compra governamental no `pIBSUF` (NT 2026.004 §3) só tem texto próprio na NFAg; na
    NFGás o parágrafo repete o do `pIBSMun`, e o `pIBSUF` da compra governamental em 2027 e 2028 fica com o autorizador.
    """

    regra: Mapping[str, str]
    reducao_vedada_sem_aliquota: bool
    reducao_compra_gov_so_com_aliquota: bool
    compra_gov_uf: bool


@dataclass(frozen=True, slots=True)
class CompraGov:
    tpEnteGov: str
    pRedutor_ppm: int


@dataclass(frozen=True, slots=True)
class Contexto:
    """O que as regras precisam do documento além do grupo do item."""

    emissao: date
    #: homologação (ou simulação, que responde como homologação): exceção da NT 2026.004 §3 em 2026.
    homologacao: bool
    cmun_fg: str
    cmun_emit: str
    isuf_emit: str | None
    cnpj_emit: str
    #: CNPJ do destinatário (pessoa jurídica) ou `None`.
    cnpj_dest: str | None
    compra_gov: CompraGov | None = None


def _ppm(percentual: Decimal) -> int:
    return int(percentual * 10_000)


def valor_da_conta(base_cents: int, ppm: int | Decimal) -> int:
    """`arredonda_par(base x alíquota)` em centavos."""
    return arredonda_par(Decimal(base_cents) * Decimal(ppm) / MILHAO)


def mesma_area_incentivada(a: str, b: str) -> bool:
    """Os dois municípios na ZFM, ou na mesma ALC."""
    return (a in ZFM and b in ZFM) or any(a in area and b in area for area in ALC)


def _parcelas(g: Any) -> tuple[tuple[str, Any, int, int], ...]:
    """(ente, grupo, alíquota, valor) das três parcelas do `gIBSCBS`."""
    return (
        ("UF", g.gIBSUF, g.gIBSUF.pIBSUF_ppm, g.gIBSUF.vIBSUF_cents),
        ("Mun", g.gIBSMun, g.gIBSMun.pIBSMun_ppm, g.gIBSMun.vIBSMun_cents),
        ("CBS", g.gCBS, g.gCBS.pCBS_ppm, g.gCBS.vCBS_cents),
    )


def _registrar(
    registrar: Registrar, codigo: CodigoErro, item: int, grupo: str, regra: str, **detalhe: object
) -> None:
    registrar(codigo, item=item, grupo=grupo, regra=regra, **detalhe)


def _conferir_parcela(
    registrar: Registrar,
    item: int,
    rotulos: Rotulos,
    *,
    ente: str,
    base: int,
    grupo: Any,
    aliquota: int,
    valor: int,
    redutor: int,
) -> None:
    r = rotulos.regra
    nome = f"g{'IBS' if ente != 'CBS' else ''}{ente}"
    aplicada = Decimal(aliquota)
    if grupo.gRed is not None:
        efetiva = (
            Decimal(aliquota)
            * (1 - Decimal(grupo.gRed.pRedAliq_ppm) / MILHAO)
            * (1 - Decimal(redutor) / MILHAO)
        )
        if abs(Decimal(grupo.gRed.pAliqEfet_ppm) - efetiva) > PRECISAO_ALIQUOTA_PPM:
            _registrar(
                registrar,
                CodigoErro.TRIBUTO_INCONSISTENTE,
                item,
                f"{nome}.gRed.pAliqEfet_ppm",
                r[f"efetiva.{ente}"],
                esperado=str(efetiva.quantize(Decimal("0.01"))),
                recebido=grupo.gRed.pAliqEfet_ppm,
            )
        aplicada = Decimal(grupo.gRed.pAliqEfet_ppm)
    bruto = Decimal(base) * aplicada / MILHAO
    diferido = devolvido = 0
    if grupo.gDif is not None:
        diferido = grupo.gDif.vDif_cents
        esperado = arredonda_par(bruto * grupo.gDif.pDif_ppm / MILHAO)
        if diferido != esperado:
            _registrar(
                registrar,
                CodigoErro.TRIBUTO_INCONSISTENTE,
                item,
                f"{nome}.gDif.vDif_cents",
                r[f"diferimento.{ente}"],
                esperado=esperado,
                recebido=diferido,
            )
    if grupo.gDevTrib is not None:
        devolvido = grupo.gDevTrib.vDevTrib_cents
        if grupo.gDevTrib.pDevTrib_ppm is None:
            _registrar(
                registrar,
                CodigoErro.REGRA_LEIAUTE,
                item,
                f"{nome}.gDevTrib.pDevTrib_ppm",
                r[f"devolucao_percentual.{ente}"],
            )
        else:
            esperado = arredonda_par(bruto * grupo.gDevTrib.pDevTrib_ppm / MILHAO)
            if devolvido != esperado:
                _registrar(
                    registrar,
                    CodigoErro.TRIBUTO_INCONSISTENTE,
                    item,
                    f"{nome}.gDevTrib.vDevTrib_cents",
                    r[f"devolucao.{ente}"],
                    esperado=esperado,
                    recebido=devolvido,
                )
    cheio = arredonda_par(bruto)
    if diferido + devolvido > cheio:
        _registrar(
            registrar,
            CodigoErro.TRIBUTO_INCONSISTENTE,
            item,
            nome,
            r[f"negativo.{ente}"],
            esperado=f"vDif + vDevTrib <= {cheio}",
            recebido=diferido + devolvido,
        )
        return
    if valor != cheio - diferido - devolvido:
        _registrar(
            registrar,
            CodigoErro.TRIBUTO_INCONSISTENTE,
            item,
            nome,
            f"NBR 5891 (nbr5891-half-even-v1); {r[f'valor.{ente}']}",
            esperado=cheio - diferido - devolvido,
            recebido=valor,
        )


def _aceitas_no_ano(
    ente: str, ano: int, *, homologacao: bool, compra_gov: CompraGov | None, rotulos: Rotulos
) -> frozenset[int] | None:
    """Alíquotas aceitas (ppm) para o ente no ano, pela LC 214/25 e pela NT 2026.004 v1.02 §3; `None` = não conferida."""
    try:
        if ente == "CBS":
            # NT 2026.004 §3: até a publicação da alíquota de 2027, a homologação usa a de 2026.
            return frozenset({_ppm(aliquota_cbs(ano).valor)})
        partes = ibs_por_ente(ano)
    except AliquotaNaoFixadaEmLei:
        return None
    chave = "estadual" if ente == "UF" else "municipal"
    aceitas = {_ppm(partes[chave])}
    if ano == 2026 and homologacao:
        aceitas.add(_ppm(ibs_por_ente(2027)[chave]))
    if (
        compra_gov is not None
        and compra_gov.tpEnteGov in ENTES_GOVERNAMENTAIS
        and ano in (2027, 2028)
    ):
        if ente == "UF" and not rotulos.compra_gov_uf:
            return None
        # NT 2026.004 §3: na compra do próprio ente vale a soma das alíquotas do IBS; nos outros, zero.
        proprio = {"UF": {"2", "3"}, "Mun": {"4"}}[ente]
        soma = sum(_ppm(v) for v in partes.values())
        return frozenset({soma if compra_gov.tpEnteGov in proprio else 0})
    return frozenset(aceitas)


#: Anexo I, rejeição 347: entes com alíquota zero na compra governamental, por período (art. 473, § 1º, LC 214/25).
ZERO_NA_COMPRA_GOV: dict[str, dict[str, tuple[str, ...]]] = {
    "ate_2032": {"1": ("UF", "Mun"), "2": ("Mun",), "3": ("Mun",), "4": ("UF",)},
    "desde_2033": {
        "1": ("UF", "Mun"),
        "2": ("Mun", "CBS"),
        "3": ("Mun", "CBS"),
        "4": ("UF", "CBS"),
    },
}


def _conferir_aliquotas(
    registrar: Registrar, item: int, g: Any, contexto: Contexto, rotulos: Rotulos
) -> None:
    r = rotulos.regra
    regular = g.gTribRegular is not None
    compra = contexto.compra_gov
    ano = contexto.emissao.year
    for ente, _grupo, aliquota, _valor in _parcelas(g):
        if regular:
            # Exceção das regras de alíquota: cClassTrib com tributação regular leva alíquota zero.
            aceitas: frozenset[int] | None = frozenset({0})
        else:
            aceitas = _aceitas_no_ano(
                ente, ano, homologacao=contexto.homologacao, compra_gov=compra, rotulos=rotulos
            )
        if ente == "CBS" and not regular:
            if g.gCBS.gALCZFMCBS is not None and ano >= 2027:
                aceitas = frozenset({0})  # NT 2026.002, regra 002 da CBS, exceção 2
            elif aceitas is not None and mesma_area_incentivada(
                contexto.cmun_fg, contexto.cmun_emit
            ):
                aceitas = aceitas | {0}  # NT 2026.002, regra 001 da CBS, exceção 2
        if aceitas is not None and aliquota not in aceitas:
            _registrar(
                registrar,
                CodigoErro.REGRA_LEIAUTE,
                item,
                f"g{'IBS' if ente != 'CBS' else ''}{ente}.p{'IBS' if ente != 'CBS' else ''}{ente}_ppm",
                r[f"aliquota.{ente}"],
                esperado=sorted(aceitas),
                recebido=aliquota,
            )
    if compra is None or compra.tpEnteGov not in ENTES_GOVERNAMENTAIS or ano < 2029:
        return
    zerados = ZERO_NA_COMPRA_GOV["ate_2032" if ano <= 2032 else "desde_2033"][compra.tpEnteGov]
    for ente, _grupo, aliquota, _valor in _parcelas(g):
        if ente in zerados and aliquota != 0:
            _registrar(
                registrar,
                CodigoErro.REGRA_LEIAUTE,
                item,
                f"g{'IBS' if ente != 'CBS' else ''}{ente}",
                r["compra_gov_zero"],
                esperado=0,
                recebido=aliquota,
            )


def _conferir_grupos(
    registrar: Registrar, item: int, g: Any, contexto: Contexto, rotulos: Rotulos
) -> None:
    """Presença e vedação dos grupos que não dependem da tabela de indicadores do CST."""
    r = rotulos.regra
    compra = contexto.compra_gov
    for ente, grupo, aliquota, _valor in _parcelas(g):
        nome = f"g{'IBS' if ente != 'CBS' else ''}{ente}.gRed"
        if rotulos.reducao_vedada_sem_aliquota and aliquota == 0 and grupo.gRed is not None:
            _registrar(
                registrar, CodigoErro.REGRA_LEIAUTE, item, nome, r[f"reducao_sem_aliquota.{ente}"]
            )
        exige = compra is not None and (
            aliquota > 0 or not rotulos.reducao_compra_gov_so_com_aliquota
        )
        if exige and grupo.gRed is None:
            _registrar(
                registrar, CodigoErro.REGRA_LEIAUTE, item, nome, r[f"reducao_compra_gov.{ente}"]
            )
    if compra is not None and g.gTribCompraGov is None:
        _registrar(
            registrar, CodigoErro.REGRA_LEIAUTE, item, "gTribCompraGov", r["compra_gov_grupo"]
        )
    if compra is None and g.gTribCompraGov is not None:
        _registrar(
            registrar, CodigoErro.REGRA_LEIAUTE, item, "gTribCompraGov", r["compra_gov_vedado"]
        )
    alc = g.gCBS.gALCZFMCBS
    if alc is None:
        return
    if contexto.isuf_emit is None:
        _registrar(
            registrar, CodigoErro.REGRA_LEIAUTE, item, "gCBS.gALCZFMCBS", r["alczfm_suframa"]
        )
    if not mesma_area_incentivada(contexto.cmun_fg, contexto.cmun_emit):
        _registrar(
            registrar,
            CodigoErro.REGRA_LEIAUTE,
            item,
            "gCBS.gALCZFMCBS",
            r["alczfm_area"],
            recebido=f"cMunFG {contexto.cmun_fg}, emitente {contexto.cmun_emit}",
        )


def _conferir_contas(
    registrar: Registrar, item: int, g: Any, contexto: Contexto, rotulos: Rotulos
) -> None:
    r = rotulos.regra
    redutor = contexto.compra_gov.pRedutor_ppm if contexto.compra_gov is not None else 0
    for ente, grupo, aliquota, valor in _parcelas(g):
        _conferir_parcela(
            registrar,
            item,
            rotulos,
            ente=ente,
            base=g.vBC_cents,
            grupo=grupo,
            aliquota=aliquota,
            valor=valor,
            redutor=redutor,
        )
    soma = g.gIBSUF.vIBSUF_cents + g.gIBSMun.vIBSMun_cents
    if g.vIBS_cents != soma:
        _registrar(
            registrar,
            CodigoErro.TRIBUTO_INCONSISTENTE,
            item,
            "gIBSCBS.vIBS",
            f"vIBS = vIBSUF + vIBSMun ({r['vIBS']})",
            esperado=soma,
            recebido=g.vIBS_cents,
        )
    contas: list[tuple[str, int, int, str]] = []
    t = g.gTribRegular
    if t is not None:
        contas += [
            (
                "gTribRegular.vTribRegIBSUF",
                t.pAliqEfetRegIBSUF_ppm,
                t.vTribRegIBSUF_cents,
                r["regular.UF"],
            ),
            (
                "gTribRegular.vTribRegIBSMun",
                t.pAliqEfetRegIBSMun_ppm,
                t.vTribRegIBSMun_cents,
                r["regular.Mun"],
            ),
            (
                "gTribRegular.vTribRegCBS",
                t.pAliqEfetRegCBS_ppm,
                t.vTribRegCBS_cents,
                r["regular.CBS"],
            ),
        ]
    alc = g.gCBS.gALCZFMCBS
    if alc is not None:
        contas.append(
            (
                "gCBS.gALCZFMCBS.vTribRegCBS",
                alc.pAliqEfetRegCBS_ppm,
                alc.vTribRegCBS_cents,
                r["alczfm_valor"],
            )
        )
    for campo, aliquota, valor, regra in contas:
        esperado = valor_da_conta(g.vBC_cents, aliquota)
        if valor != esperado:
            _registrar(
                registrar,
                CodigoErro.TRIBUTO_INCONSISTENTE,
                item,
                campo,
                f"NBR 5891 (nbr5891-half-even-v1); {regra}",
                esperado=esperado,
                recebido=valor,
            )
    compra_gov = g.gTribCompraGov
    if compra_gov is not None:
        informado = compra_gov.vTribIBSUF_cents + compra_gov.vTribIBSMun_cents
        informado += compra_gov.vTribCBS_cents
        devido = soma + g.gCBS.vCBS_cents
        if informado != devido:
            _registrar(
                registrar,
                CodigoErro.TRIBUTO_INCONSISTENTE,
                item,
                "gTribCompraGov",
                r["compra_gov_soma"],
                esperado=devido,
                recebido=informado,
            )


def conferir_classificacao(
    registrar: Registrar,
    item: int,
    *,
    cst: str,
    c_class_trib: str,
    regular: Any | None,
    emissao: date,
    rotulos: Rotulos,
) -> None:
    """cClassTrib na tabela vigente na emissão (`app.tax.classificacoes`) e CST = três primeiros dígitos dele.

    "os três primeiros dígitos [do cClassTrib] são idênticos ao CST-IBS/CBS" (IT 2025.002 v1.71, p. 5). A tabela de
    indicadores (`ind_g*`, `pRedIBS`, `indNFAg`/`indNFGas`) não está versionada: as regras que dependem dela ficam com o
    autorizador.
    """
    r = rotulos.regra
    pares: list[tuple[str, str, str, str, str | None]] = [
        ("cClassTrib", cst, c_class_trib, "classificacao", "classificacao_cst")
    ]
    if regular is not None:
        pares.append(
            (
                "gTribRegular.cClassTribReg",
                regular.CSTReg,
                regular.cClassTribReg,
                "classificacao_regular",
                None,
            )
        )
    for campo, cst_do_grupo, codigo, existe, compativel in pares:
        if classificacoes.buscar(codigo, quando=emissao) is None:
            _registrar(
                registrar,
                CodigoErro.REGRA_LEIAUTE,
                item,
                campo,
                r[existe],
                recebido=codigo,
                tabela="app/tax/data/classificacoes_ibscbs.json (vigência na data de emissão)",
            )
        if compativel is not None and codigo[:3] != cst_do_grupo:
            _registrar(
                registrar,
                CodigoErro.REGRA_LEIAUTE,
                item,
                "CST",
                r[compativel],
                esperado=codigo[:3],
                recebido=cst_do_grupo,
            )


def conferir_gibscbs(
    registrar: Registrar, item: int, g: Any, contexto: Contexto, rotulos: Rotulos
) -> None:
    """Todas as regras do `gIBSCBS` do item: alíquotas do ano, grupos exigidos e vedados e as contas."""
    _conferir_aliquotas(registrar, item, g, contexto, rotulos)
    _conferir_grupos(registrar, item, g, contexto, rotulos)
    _conferir_contas(registrar, item, g, contexto, rotulos)


def conferir_documento(registrar: Registrar, contexto: Contexto, rotulos: Rotulos) -> None:
    """Regras do documento: SUFRAMA do emitente (1015)."""
    if contexto.isuf_emit is not None and contexto.cmun_emit not in AREA_INCENTIVADA:
        registrar(
            CodigoErro.REGRA_LEIAUTE,
            campo="emitente.ISUFEmit",
            regra=rotulos.regra["suframa_municipio"],
            recebido=contexto.cmun_emit,
        )


def conferir_doacao(
    registrar: Registrar, item: int, *, doacao: bool, contexto: Contexto, rotulos: Rotulos
) -> None:
    """NT 2026.004 v1.02 §3 (rejeição 1055): doação a pessoa jurídica de CNPJ-base diferente do emitente."""
    if (
        doacao
        and contexto.cnpj_dest is not None
        and contexto.cnpj_dest[:8] == contexto.cnpj_emit[:8]
    ):
        _registrar(registrar, CodigoErro.REGRA_LEIAUTE, item, "indDoacao", rotulos.regra["doacao"])


__all__ = [
    "ALC",
    "AREA_INCENTIVADA",
    "ZFM",
    "CompraGov",
    "Contexto",
    "Rotulos",
    "conferir_classificacao",
    "conferir_doacao",
    "conferir_documento",
    "conferir_gibscbs",
    "mesma_area_incentivada",
    "valor_da_conta",
]
