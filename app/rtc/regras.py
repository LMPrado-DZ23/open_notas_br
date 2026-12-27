"""Contas e exigências do IBS/CBS comuns aos DF-e do `DFeTiposBasicos_v1.00.xsd` (tipo `TCIBS`).

Cada documento chama estas funções com os **rótulos** das regras dele (número da regra G do Anexo I, página e código de
rejeição lido na linha da regra): a conta é uma só. Os grupos chegam com os nomes de tag do pedido (`app.rtc.grupos`,
`pIBSUF_ppm`, `gDif.vDif_cents`, ...), então o mesmo código serve a quem tiver esses atributos.

Arredondamento: o do contrato (ABNT NBR 5891, `nbr5891-half-even-v1`, `app.contrato_v2.tipos.arredonda_par`) sobre a
conta inteira em centavos. Os Anexos I aceitam R$ 0,01 de diferença; o contrato exige o valor exato da conta, como já
fazia no `gIBSCBS` simples. A alíquota efetiva (`pAliqEfet`) tem quatro casas no leiaute (`TDec_0302_04RTC`, 1 ppm): a
conta `p x (1 - pRedAliq/100) x (1 - pRedutor/100)` que cabe no campo tem de ser exata, porque a regra não dá tolerância; a
que não cabe é aceita arredondada para cima ou para baixo.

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
(`app.tributario.reforma`), com as exceções da NT 2026.004 v1.02 §3 (homologação em 2026 aceita as de 2027; compra
governamental em 2027 e 2028), da NT 2027.001 v1.00, p. 3 (de 01/01 a 28/02/2027, em qualquer ambiente, valem as de 2026
e as de 2027) e da NT 2026.002 (alíquota zero da CBS em ZFM/ALC e com `gALCZFMCBS`). A CBS de 2027 é a da
Tabela de Alíquotas da CBS, que a NT manda consultar (`app.tributario.aliquotas_publicadas`), e só é conferida no cClassTrib de
alíquota padrão: os de alíquota uniforme ou fixa têm número próprio, que a tabela não dá. Ano sem número publicado não é
conferido: quem confere é o autorizador.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from app.contrato_v2.tipos import arredonda_par
from app.core.catalogo_erros import CodigoErro
from app.rtc import tabelas
from app.tributario import incidencia
from app.tributario.aliquotas_publicadas import CBS_PUBLICADA, cbs_publicada
from app.tributario.reforma import AliquotaNaoFixadaEmLei, aliquota_cbs, ibs_por_ente
from notasbr.cadastros import mesma_raiz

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
    `sem_regra`: chaves de regra que a norma do documento não tem (a conferência não é feita). A chave que falta em
    `regra` e não está aqui continua sendo erro de programação (`KeyError`), não regra pulada em silêncio.
    """

    regra: Mapping[str, str]
    reducao_vedada_sem_aliquota: bool
    reducao_compra_gov_so_com_aliquota: bool
    compra_gov_uf: bool
    sem_regra: frozenset[str] = frozenset()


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
    #: Documento, como no indicador por documento da tabela de cClassTrib ("nfag", "nfgas", "nfcom", "nfe", "cte",
    #: ...): decide a rejeição 388 (G71 da NFGás, G78 da NFAg). `None`: não confere o indicador.
    modelo: str | None = None
    #: Se a CBS da compra da União já é a soma do IBS e da CBS (a NF-e só a exige desde a incidência).
    cbs_da_uniao_somada: bool = True
    #: Alíquotas (ppm) que a norma do documento aceita além da do ano, por ente ("UF", "Mun", "CBS").
    tambem_aceitas: Mapping[str, frozenset[int]] = field(default_factory=dict)


def _ppm(percentual: Decimal) -> int:
    return int(percentual * 10_000)


def valor_da_conta(base_cents: int, ppm: int | Decimal) -> int:
    """`arredonda_par(base x alíquota)` em centavos."""
    return arredonda_par(Decimal(base_cents) * Decimal(ppm) / MILHAO)


def aliquota_efetiva(aliquota: int, *, reducao: int, redutor: int) -> Decimal:
    """`p x (1 - pRedAliq/100) x (1 - pRedutor/100)`, em ppm e sem arredondar."""
    return Decimal(aliquota) * (1 - Decimal(reducao) / MILHAO) * (1 - Decimal(redutor) / MILHAO)


def mesma_area_incentivada(a: str, b: str) -> bool:
    """Os dois municípios na ZFM, ou na mesma ALC."""
    return (a in ZFM and b in ZFM) or any(a in area and b in area for area in ALC)


def parcelas(g: Any) -> tuple[tuple[str, Any, int, int], ...]:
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
        efetiva = aliquota_efetiva(aliquota, reducao=grupo.gRed.pRedAliq_ppm, redutor=redutor)
        if abs(Decimal(grupo.gRed.pAliqEfet_ppm) - efetiva) >= PRECISAO_ALIQUOTA_PPM:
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


def _cbs_no_ano(
    ano: int, *, homologacao: bool, compra_gov: CompraGov | None, padrao: bool, soma_da_uniao: bool
) -> frozenset[int] | None:
    """CBS aceita (ppm): a da lei em 2026 e, depois, a da Tabela de Alíquotas da CBS, só na alíquota padrão."""
    publicada = cbs_publicada(ano)
    if publicada is not None:
        if not padrao:
            return None
        if soma_da_uniao and compra_gov is not None and compra_gov.tpEnteGov == "1":
            # NT 2026.004 §3 e NT 2025.002, UB56-20, exceção 6: na compra da União, a soma de IBSUF, IBSMun e CBS.
            publicada += sum(ibs_por_ente(ano).values())
        return frozenset({_ppm(publicada)})
    try:
        aceitas = {_ppm(aliquota_cbs(ano).valor)}
    except AliquotaNaoFixadaEmLei:
        return None
    if ano == 2026 and homologacao:
        # NT 2026.004 §3: "quando a alíquota de 2027 estiver publicada, ela também será aceita para testes ainda em 2026".
        aceitas.add(_ppm(CBS_PUBLICADA[2027]))
    return frozenset(aceitas)


def _aceitas_no_ano(
    ente: str,
    ano: int,
    *,
    homologacao: bool,
    compra_gov: CompraGov | None,
    rotulos: Rotulos,
    padrao: bool = False,
    soma_da_uniao: bool = True,
) -> frozenset[int] | None:
    """Alíquotas aceitas (ppm) para o ente no ano, pela LC 214/25 e pela NT 2026.004 v1.02 §3; `None` = não conferida."""
    if ente == "CBS":
        return _cbs_no_ano(
            ano,
            homologacao=homologacao,
            compra_gov=compra_gov,
            padrao=padrao,
            soma_da_uniao=soma_da_uniao,
        )
    try:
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
        return frozenset({aliquotas_do_art_473(compra_gov, ano)[ente]})
    return frozenset(aceitas)


def _aceitas(
    ente: str,
    emissao: date,
    *,
    homologacao: bool,
    compra_gov: CompraGov | None,
    rotulos: Rotulos,
    padrao: bool,
    soma_da_uniao: bool,
) -> frozenset[int] | None:
    """Alíquotas aceitas (ppm) na data; `None` = não conferida.

    NT 2027.001 v1.00, p. 3: até 28/02/2027 a produção aceita "os valores de alíquotas definidos para 2026 e 2027 (conforme
    já praticado em homologação)". O texto lista cada alíquota com o seu "ou" e não fala em combinação: cada ente é
    conferido sozinho. A nota não diz se a alíquota própria da compra governamental continua: vale também.
    """
    do_ano = _aceitas_no_ano(
        ente,
        emissao.year,
        homologacao=homologacao,
        compra_gov=compra_gov,
        rotulos=rotulos,
        padrao=padrao,
        soma_da_uniao=soma_da_uniao,
    )
    if do_ano is None or not incidencia.em_transicao(emissao):
        return do_ano
    de_teste = _aceitas_no_ano(
        ente, emissao.year - 1, homologacao=True, compra_gov=None, rotulos=rotulos
    )
    return do_ano | (de_teste or frozenset())


#: Rejeição 347 (NT 2027.001 v1.00, última seção): entes com alíquota zero na compra governamental, por período (art. 473,
#: § 1º, LC 214/25; a CBS só entra inteira em 2033, art. 372). O primeiro vai "a partir de 01/03/2027 até o ano de 2032".
ZERO_NA_COMPRA_GOV: dict[str, dict[str, tuple[str, ...]]] = {
    "ate_2032": {"1": ("UF", "Mun"), "2": ("Mun",), "3": ("Mun",), "4": ("UF",)},
    "desde_2033": {
        "1": ("UF", "Mun"),
        "2": ("Mun", "CBS"),
        "3": ("Mun", "CBS"),
        "4": ("UF", "CBS"),
    },
}


def aliquotas_do_art_473(compra: CompraGov | None, ano: int) -> dict[str, int]:
    """Alíquotas (ppm) que o art. 473 da LC 214/25 já determina na compra dos entes 1 a 4: zero para quem não compra e, em
    2027 e 2028, a soma do IBS para o comprador. O ente que falta não tem número: de 2029 em diante a soma depende das
    alíquotas do ano, e a CBS da União é conferida pela regra de cada documento."""
    if compra is None or compra.tpEnteGov not in ENTES_GOVERNAMENTAIS or ano < 2027:
        return {}
    periodo = "ate_2032" if ano <= 2032 else "desde_2033"
    fixadas = dict.fromkeys(ZERO_NA_COMPRA_GOV[periodo][compra.tpEnteGov], 0)
    if ano <= 2028:
        soma = sum(_ppm(v) for v in ibs_por_ente(ano).values())
        fixadas = {"UF": soma, "Mun": soma} | fixadas
    return fixadas


def _zerados_na_compra_gov(compra: CompraGov | None, emissao: date) -> frozenset[str]:
    """Entes com alíquota zero pela compra governamental (rejeição 347), desde a incidência."""
    if not incidencia.ha_incidencia(emissao):
        return frozenset()
    return frozenset(e for e, ppm in aliquotas_do_art_473(compra, emissao.year).items() if ppm == 0)


def conferir_aliquotas(
    registrar: Registrar,
    item: int,
    g: Any,
    contexto: Contexto,
    rotulos: Rotulos,
    *,
    regular: bool,
    alczfm: bool,
    cbs_zero_cclass: bool | None,
    cbs_zero: bool | None = None,
    aliquota_padrao: bool = False,
    fora: frozenset[str] = frozenset(),
) -> None:
    """Alíquotas do IBS e da CBS aceitas no ano e no ambiente (LC 214/25; NT 2026.004 v1.02 §3).

    `regular`: tributação regular (alíquota zero). `alczfm`: `gALCZFMCBS` informado (CBS zero: obrigatória desde
    01/03/2027 e aceita na transição). Vão como argumento porque a NFCom confere as alíquotas sem montar esses dois grupos. `cbs_zero`: se a CBS zero é aceita além
    da alíquota do ano, quando o documento tem condição própria (`None`: a da NT 2026.002, município do fato gerador e
    do emitente na mesma área e cClass que permite, até 28/02/2027: depois a CBS zero pede o `gALCZFMCBS`).
    `aliquota_padrao`: o cClassTrib é de alíquota padrão na tabela; sem isso a CBS de 2027 não é conferida. `fora`: entes ("UF", "Mun", "CBS") que a norma do documento
    dispensa da regra de alíquota no caso.
    """
    r = rotulos.regra
    compra = contexto.compra_gov
    ha_incidencia = incidencia.ha_incidencia(contexto.emissao)
    sem_zero = "compra_gov_zero" in rotulos.sem_regra
    zerados = frozenset() if sem_zero else _zerados_na_compra_gov(compra, contexto.emissao)
    if cbs_zero is None:
        cbs_zero = (
            not ha_incidencia
            and cbs_zero_cclass is not False
            and mesma_area_incentivada(contexto.cmun_fg, contexto.cmun_emit)
        )
    for ente, _grupo, aliquota, _valor in parcelas(g):
        if ente in fora:
            continue
        if ente in zerados:
            # Só a regra do zero: a alíquota do ano não vale para o ente que a compra governamental zerou.
            if aliquota != 0:
                _registrar(
                    registrar,
                    CodigoErro.REGRA_LEIAUTE,
                    item,
                    f"g{'IBS' if ente != 'CBS' else ''}{ente}",
                    r["compra_gov_zero"],
                    esperado=0,
                    recebido=aliquota,
                )
            continue
        if regular:
            # Exceção das regras de alíquota: cClassTrib com tributação regular leva alíquota zero.
            aceitas: frozenset[int] | None = frozenset({0})
        else:
            aceitas = _aceitas(
                ente,
                contexto.emissao,
                homologacao=contexto.homologacao,
                compra_gov=compra,
                rotulos=rotulos,
                padrao=aliquota_padrao,
                soma_da_uniao=contexto.cbs_da_uniao_somada,
            )
        if aceitas is not None and not regular:
            aceitas |= contexto.tambem_aceitas.get(ente, frozenset())
        if ente == "CBS" and not regular:
            if alczfm and ha_incidencia:
                aceitas = frozenset({0})  # NT 2026.002, regra 002 da CBS, exceção 2
            elif aceitas is not None and (
                cbs_zero or (alczfm and incidencia.em_transicao(contexto.emissao))
            ):
                # NT 2026.002, regra 001 da CBS, exceção 2; na transição, a da regra 002 também.
                aceitas = aceitas | {0}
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


def _conferir_reducao_exigida(
    registrar: Registrar,
    item: int,
    g: Any,
    contexto: Contexto,
    rotulos: Rotulos,
    *,
    cst: tabelas.Cst | None,
) -> None:
    """`gRed` exigido pela compra governamental e pelo indicador do CST (e vedado sem alíquota, na NFGás)."""
    r = rotulos.regra
    compra = contexto.compra_gov
    reducao_do_cst = cst is not None and cst.reducao_aliquota
    for ente, grupo, aliquota, _valor in parcelas(g):
        nome = f"g{'IBS' if ente != 'CBS' else ''}{ente}.gRed"
        if rotulos.reducao_vedada_sem_aliquota and aliquota == 0 and grupo.gRed is not None:
            _registrar(
                registrar, CodigoErro.REGRA_LEIAUTE, item, nome, r[f"reducao_sem_aliquota.{ente}"]
            )
        exige = (compra is not None or reducao_do_cst) and (
            aliquota > 0 or not rotulos.reducao_compra_gov_so_com_aliquota
        )
        if exige and grupo.gRed is None:
            _registrar(
                registrar, CodigoErro.REGRA_LEIAUTE, item, nome, r[f"reducao_compra_gov.{ente}"]
            )


def _conferir_grupos(
    registrar: Registrar,
    item: int,
    g: Any,
    contexto: Contexto,
    rotulos: Rotulos,
    *,
    cst: tabelas.Cst | None,
    cbs_zero_cclass: bool | None,
) -> None:
    """Presença e vedação dos grupos: pela compra governamental e, com a tabela, pelos indicadores do CST."""
    r = rotulos.regra
    compra = contexto.compra_gov
    _conferir_reducao_exigida(registrar, item, g, contexto, rotulos, cst=cst)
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
    # NT 2026.002, rejeição 1022: emitente e fato gerador na mesma ZFM/ALC e cClass com indicador de CBS zero.
    if not mesma_area_incentivada(contexto.cmun_fg, contexto.cmun_emit):
        _registrar(
            registrar,
            CodigoErro.REGRA_LEIAUTE,
            item,
            "gCBS.gALCZFMCBS",
            r["alczfm_area"],
            recebido=f"cMunFG {contexto.cmun_fg}, emitente {contexto.cmun_emit}",
        )
    if cbs_zero_cclass is False:
        _registrar(
            registrar,
            CodigoErro.REGRA_LEIAUTE,
            item,
            "gCBS.gALCZFMCBS",
            r["alczfm_area"],
            recebido="cClass sem o indicador de CBS zero em ZFM/ALC",
        )


def _conferir_contas(
    registrar: Registrar, item: int, g: Any, contexto: Contexto, rotulos: Rotulos
) -> None:
    r = rotulos.regra
    redutor = contexto.compra_gov.pRedutor_ppm if contexto.compra_gov is not None else 0
    for ente, grupo, aliquota, valor in parcelas(g):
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
    modelo: str | None = None,
) -> None:
    """CST e cClassTrib nas tabelas vigentes na emissão (`app.rtc.tabelas`), CST = três primeiros dígitos do cClassTrib
    ("os três primeiros dígitos são idênticos ao CST-IBS/CBS", IT 2025.002 v1.71, p. 5) e o cClassTrib permitido no
    documento (`modelo`). Existência do CST e do cClassTrib só recusada quando a SVRS e a calculadora da Receita
    concordam.
    """
    r = rotulos.regra
    pares: list[tuple[str, str, str, str, str]] = [
        ("cClassTrib", cst, c_class_trib, "classificacao", "cst")
    ]
    if regular is not None:
        pares.append(
            (
                "gTribRegular.cClassTribReg",
                regular.CSTReg,
                regular.cClassTribReg,
                "classificacao_regular",
                "cst_regular",
            )
        )
    for campo, cst_do_grupo, codigo, existe, cst_existe in pares:
        if tabelas.existe_cst(cst_do_grupo, emissao) is False:
            _registrar(
                registrar,
                CodigoErro.REGRA_LEIAUTE,
                item,
                campo.replace("cClassTribReg", "CSTReg").replace("cClassTrib", "CST"),
                r[cst_existe],
                recebido=cst_do_grupo,
            )
        if tabelas.existe_classificacao(codigo, emissao) is False:
            _registrar(
                registrar,
                CodigoErro.REGRA_LEIAUTE,
                item,
                campo,
                r[existe],
                recebido=codigo,
                tabela="app/tax/data/tabelas_rtc_svrs.json e classificacoes_ibscbs.json (vigência na emissão)",
                vigencia=tabelas.vigencia_da_classificacao(codigo) or "código fora desta tabela",
            )
    if "classificacao_cst_regular" in rotulos.sem_regra:
        pares = pares[:1]
    for campo, cst_do_grupo, codigo, _existe, _cst_existe in pares:
        if codigo[:3] != cst_do_grupo:
            _registrar(
                registrar,
                CodigoErro.REGRA_LEIAUTE,
                item,
                campo.replace("cClassTribReg", "CSTReg").replace("cClassTrib", "CST"),
                r["classificacao_cst"],
                esperado=codigo[:3],
                recebido=cst_do_grupo,
            )
    classe = tabelas.classificacao(c_class_trib, emissao)
    if modelo is not None and classe is not None and modelo not in classe.documentos:
        _registrar(
            registrar,
            CodigoErro.REGRA_LEIAUTE,
            item,
            "cClassTrib",
            r["classificacao_modelo"],
            recebido=c_class_trib,
        )


def conferir_indicadores(
    registrar: Registrar, item: int, ibscbs: Any, contexto: Contexto, rotulos: Rotulos
) -> None:
    """O que os indicadores do CST e do cClassTrib (tabela da SVRS, vigente na emissão) exigem e vedam.

    Exigência do `gIBSCBS` pelo CST (G73/G80, rejeição 315) não é conferida: a exceção é o CRT do emitente, que o
    documento não traz (está no cadastro do autorizador).
    """
    r = rotulos.regra
    g = ibscbs.gIBSCBS
    cst = tabelas.cst(ibscbs.CST, contexto.emissao)
    classe = tabelas.classificacao(ibscbs.cClassTrib, contexto.emissao)
    if cst is not None and g is not None and not cst.exige_gibscbs:
        _registrar(registrar, CodigoErro.REGRA_LEIAUTE, item, "gIBSCBS", r["cst_veda_gibscbs"])
    if cst is not None and g is not None:
        for ente, grupo, _aliquota, _valor in parcelas(g):
            nome = f"g{'IBS' if ente != 'CBS' else ''}{ente}"
            if grupo.gRed is not None and not cst.reducao_aliquota and contexto.compra_gov is None:
                _registrar(
                    registrar,
                    CodigoErro.REGRA_LEIAUTE,
                    item,
                    f"{nome}.gRed",
                    r[f"cst_veda_reducao.{ente}"],
                )
            if cst.diferimento and grupo.gDif is None:
                _registrar(
                    registrar,
                    CodigoErro.REGRA_LEIAUTE,
                    item,
                    f"{nome}.gDif",
                    r[f"cst_exige_diferimento.{ente}"],
                )
            if not cst.diferimento and grupo.gDif is not None:
                _registrar(
                    registrar,
                    CodigoErro.REGRA_LEIAUTE,
                    item,
                    f"{nome}.gDif",
                    r[f"cst_veda_diferimento.{ente}"],
                )
            if grupo.gRed is not None and classe is not None:
                # Com compra governamental e CST sem redução, o gRed vai com pRedAliq zero (G79/G90/G102 da NFGás).
                previsto = (
                    0
                    if not cst.reducao_aliquota
                    else (classe.pred_cbs_ppm if ente == "CBS" else classe.pred_ibs_ppm)
                )
                if grupo.gRed.pRedAliq_ppm != previsto:
                    _registrar(
                        registrar,
                        CodigoErro.REGRA_LEIAUTE,
                        item,
                        f"{nome}.gRed.pRedAliq_ppm",
                        r[f"reducao_do_cclasstrib.{ente}"],
                        esperado=previsto,
                        recebido=grupo.gRed.pRedAliq_ppm,
                    )
    if classe is None:
        return
    if g is not None and classe.trib_regular and g.gTribRegular is None:
        _registrar(registrar, CodigoErro.REGRA_LEIAUTE, item, "gTribRegular", r["regular_exigido"])
    if g is not None and not classe.trib_regular and g.gTribRegular is not None:
        _registrar(registrar, CodigoErro.REGRA_LEIAUTE, item, "gTribRegular", r["regular_vedado"])
    if (
        classe.estorno_cred
        and ibscbs.gEstornoCred is None
        and "estorno_exigido" not in rotulos.sem_regra
    ):
        _registrar(registrar, CodigoErro.REGRA_LEIAUTE, item, "gEstornoCred", r["estorno_exigido"])
    if not classe.estorno_cred and ibscbs.gEstornoCred is not None:
        _registrar(registrar, CodigoErro.REGRA_LEIAUTE, item, "gEstornoCred", r["estorno_vedado"])
    if "doacao" in rotulos.sem_regra:
        return
    doacao = ibscbs.indDoacao is not None
    if classe.tipo_doacao == 0 and doacao:
        _registrar(registrar, CodigoErro.REGRA_LEIAUTE, item, "indDoacao", r["doacao_vedada"])
    if classe.tipo_doacao == 1 and not doacao:
        _registrar(registrar, CodigoErro.REGRA_LEIAUTE, item, "indDoacao", r["doacao_exigida"])


def conferir_pelas_tabelas(
    registrar: Registrar,
    item: int,
    ibscbs: Any,
    contexto: Contexto,
    rotulos: Rotulos,
    *,
    exige_gibscbs: bool,
    alczfm: bool = False,
    cbs_zero: bool,
    fora: frozenset[str] = frozenset(),
) -> None:
    """Só o que sai das tabelas e do calendário, sem as contas do `gIBSCBS`: existência, par CST/cClassTrib, documento
    (`contexto.modelo`), indicadores, `gRed` exigido e alíquota do ano.

    Serve ao documento que já tem as próprias contas (NF-e, NFC-e, CT-e) e a qualquer modelo com coluna na tabela de
    cClassTrib (NF3e "nf3e", BP-e "bpe", "bpeta" e "bpetm"): basta o grupo com os nomes de `app.rtc.grupos` e os
    rótulos da norma dele. `exige_gibscbs`: o CRT do emitente sujeita o documento ao grupo `gIBSCBS` exigido pelo CST.
    `alczfm` e `fora`: ver `conferir_aliquotas`. Com o cClassTrib fora da tabela da SVRS na data não se sabe se a
    tributação é a regular: a alíquota não é conferida.

    `cbs_zero` é obrigatório: se a CBS zero da exceção 2 da regra de alíquota vale para o documento. Cada NT 2026.002
    tem a sua condição, e nenhum destes documentos depende de indicador do cClassTrib (a tabela da SVRS não tem
    um): CT-e, CT-e Simplificado e CT-e OS pelos municípios da prestação, do emitente e do tomador (NT CT-e 2026.002
    v1.01 §6, 001, p. 7); BP-e pelos de início, fim e emitente, fora do BP-e TM (NT BP-e 2026.002 v1.01 §6, 001,
    p. 7); NF-e pela UB18-10. O indicador que existe é o do `cClass` da NFCom, NFAg e NFGás (NT NFCom 2026.002
    v1.01a, p. 8), documentos que conferem as alíquotas por `conferir_aliquotas` com `cbs_zero_cclass`. Sem padrão
    aqui: a regra da área sozinha (município do fato gerador e do emitente) aceitaria a CBS zero que a NT recusa.
    """
    g = ibscbs.gIBSCBS
    conferir_classificacao(
        registrar,
        item,
        cst=ibscbs.CST,
        c_class_trib=ibscbs.cClassTrib,
        regular=g.gTribRegular if g is not None else None,
        emissao=contexto.emissao,
        rotulos=rotulos,
        modelo=contexto.modelo,
    )
    conferir_indicadores(registrar, item, ibscbs, contexto, rotulos)
    cst = tabelas.cst(ibscbs.CST, contexto.emissao)
    if g is None:
        if exige_gibscbs and cst is not None and cst.exige_gibscbs:
            _registrar(
                registrar,
                CodigoErro.REGRA_LEIAUTE,
                item,
                "gIBSCBS",
                rotulos.regra["cst_exige_gibscbs"],
            )
        return
    _conferir_reducao_exigida(registrar, item, g, contexto, rotulos, cst=cst)
    classe = tabelas.classificacao(ibscbs.cClassTrib, contexto.emissao)
    if classe is None:
        return
    conferir_aliquotas(
        registrar,
        item,
        g,
        contexto,
        rotulos,
        regular=classe.trib_regular,
        alczfm=alczfm,
        cbs_zero_cclass=None,
        cbs_zero=cbs_zero,
        aliquota_padrao=classe.aliquota_padrao,
        fora=fora,
    )


def conferir_gibscbs(
    registrar: Registrar,
    item: int,
    g: Any,
    contexto: Contexto,
    rotulos: Rotulos,
    *,
    cst: str | None = None,
    c_class_trib: str | None = None,
    cbs_zero_cclass: bool | None = None,
    cbs_zero: bool | None = None,
    cbs_so_zero: bool = False,
) -> None:
    """Todas as regras do `gIBSCBS` do item: alíquotas do ano, grupos exigidos e vedados e as contas.

    `cst`: com o código, os indicadores do CST (tabela da SVRS) também exigem o `gRed`. `c_class_trib`: diz se
    a alíquota é a padrão, para conferir a CBS de 2027. `cbs_zero_cclass`: o indicador
    de CBS zero em ZFM/ALC do cClass do item (NT 2026.002); `None` quando o documento não tem tabela de cClass.
    `cbs_zero`: o de `conferir_aliquotas`. `cbs_so_zero`: a norma do documento zera a CBS do emitente desde 01/03/2027
    (Simples Nacional em excesso de sublimite, sem o regime regular).
    """
    tabela_cst = tabelas.cst(cst, contexto.emissao) if cst is not None else None
    classe = (
        tabelas.classificacao(c_class_trib, contexto.emissao) if c_class_trib is not None else None
    )
    conferir_aliquotas(
        registrar,
        item,
        g,
        contexto,
        rotulos,
        regular=g.gTribRegular is not None,
        alczfm=cbs_so_zero or g.gCBS.gALCZFMCBS is not None,
        cbs_zero_cclass=cbs_zero_cclass,
        cbs_zero=cbs_zero,
        aliquota_padrao=classe is not None and classe.aliquota_padrao,
    )
    _conferir_grupos(
        registrar, item, g, contexto, rotulos, cst=tabela_cst, cbs_zero_cclass=cbs_zero_cclass
    )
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
    """NT 2026.004 v1.02 §3 (rejeição 1055): "Se informado o indicador de Doação (indDoacao=1) e destinatário for
    pessoa jurídica, o CNPJ-Base do emitente deve ser diferente do CNPJ-Base do destinatário". Recusa a doação a
    destinatário com o mesmo CNPJ-base do emitente; com CNPJ-base diferente, ou destinatário pessoa física, passa."""
    if (
        doacao
        and contexto.cnpj_dest is not None
        and mesma_raiz(contexto.cnpj_dest, contexto.cnpj_emit)
    ):
        _registrar(registrar, CodigoErro.REGRA_LEIAUTE, item, "indDoacao", rotulos.regra["doacao"])


__all__ = [
    "ALC",
    "AREA_INCENTIVADA",
    "ZFM",
    "CompraGov",
    "Contexto",
    "Rotulos",
    "aliquota_efetiva",
    "conferir_classificacao",
    "conferir_doacao",
    "conferir_documento",
    "conferir_gibscbs",
    "conferir_indicadores",
    "conferir_pelas_tabelas",
    "mesma_area_incentivada",
    "valor_da_conta",
]
