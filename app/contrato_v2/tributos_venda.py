"""Tributos da venda inteira: a classificação da loja entra, e saem os grupos prontos para o pedido `/v2`.

O código (CSOSN ou CST) é **da loja**. Aqui ele só é conferido contra o regime, o modelo e a data, pelas mesmas funções que
conferem o pedido na emissão (`regras.conferir_itens`, `regras_cfop.conferir`), e nunca trocado. A conta é a de
`app.tributario.regimes`, e o total, o de `app.nfe.totais`.

- dado que falta: o item sai `pendente`, com o campo; nunca zero no lugar;
- código que não cabe: o item sai `recusado`, com a regra;
- um item aberto deixa a venda sem `v2`, porque o total não fecha.

Os itens contam a partir de 1 (`itens[1]` é o primeiro), como nos erros da `/v2`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from typing import Any, Final, cast

from pydantic import BaseModel, ValidationError

from app.contrato_v2 import regras, regras_cfop, regras_combustivel
from app.contrato_v2.pedido import (
    CalculoIn,
    ItemV2In,
    _Coletor,
    _conferir_produto,
    _divergencias,
    _imposto,
    _prod,
    hash_canonico,
)
from app.contrato_v2.tipos import arredonda_par
from app.contrato_v2.tributos_venda_campos import (
    CADASTRO,
    CAMPOS_DO_ICMS,
    CONTADOR,
    DESONERACAO,
    FCP_RETIDO,
    JUNTOS,
    O_QUE_FALTA,
    PRECISA_DE,
    RETIDO,
    TEXTO_DO_MOTIVO,
)
from app.contrato_v2.tributos_venda_schemas import (
    AcrescimosOut,
    AvisoDaVendaOut,
    ContribuicaoDaVendaIn,
    ItemDaVendaIn,
    PendenciaDaVendaOut,
    ProntoParaV2Out,
    RecusaDaVendaOut,
    RegimeDaVenda,
    Situacao,
    TributosDaVendaIn,
)
from app.nfe import leiaute, totais
from app.nfe.vigencias import PIS_COFINS_DISPENSADOS
from app.rtc import nfe as rtc_nfe
from app.rtc import tabelas
from app.rtc.regras import aliquota_efetiva, valor_da_conta
from app.tax import cfop as tabela_cfop
from app.tax.imposto_seletivo import por_ncm
from app.tax.tabelas_nfe import combustivel_monofasico
from app.tributario import incidencia, regimes
from app.tributario.codigos import codigos
from app.tributario.regimes import (
    CEM,
    MOC_ANEXO_I,
    NT_2025_002,
    NT_2026_005,
    ZERO,
    ErroDeEntrada,
    Memoria,
    Operacao,
    ParamDifal,
    ParamFcp,
    ParamIbsCbs,
    ParamIcms,
    ParamIpi,
    ParamIss,
    ParamPisCofins,
    ParamSimples,
    ParamSt,
    Regime,
    TributoRegime,
    q,
)

VERSAO: Final = "venda-v1"
MOTOR: Final = f"open-notas-br/{regimes.VERSAO_REGRA}/{VERSAO}"
ARREDONDAMENTO: Final = "nbr5891-half-even-v1"
RATEADOS: Final = ("vFrete", "vSeg", "vOutro", "vDesc")


CST_MONOFASICO: Final = regras.CST_MONOFASICO
IPI_TRIBUTADO: Final = frozenset(codigos("IPITrib", "CST"))
PIS_POR_ALIQUOTA: Final = frozenset({"01", "02"})
PIS_POR_QUANTIDADE: Final = frozenset({"03"})
PIS_SEM_VALOR: Final = frozenset({"04", "05", "06", "07", "08", "09"})


@dataclass(frozen=True, slots=True)
class ItemCalculado:
    item: int
    situacao: Situacao
    v2: dict[str, Any] | None
    memoria: tuple[Memoria, ...]
    pendencias: tuple[PendenciaDaVendaOut, ...]
    recusas: tuple[RecusaDaVendaOut, ...]


@dataclass(frozen=True, slots=True)
class VendaCalculada:
    situacao: Situacao
    crt: str
    v2: ProntoParaV2Out | None
    valor_das_mercadorias_cents: int
    acrescimos: AcrescimosOut | None
    valor_da_nota_cents: int | None
    total_a_pagar_cents: int | None
    razao_do_total: str | None
    itens: tuple[ItemCalculado, ...]
    pendencias: tuple[PendenciaDaVendaOut, ...]
    avisos: tuple[AvisoDaVendaOut, ...]


def _pct(ppm: int) -> Decimal:
    return Decimal(ppm) / 10_000


def _reais(cents: int) -> Decimal:
    return Decimal(cents).scaleb(-2)


def ratear(total: int, pesos: Sequence[int]) -> list[int]:
    """Parte o total na proporção dos pesos. O que sobra da divisão vai, um centavo por vez, às maiores frações; no empate,
    ao primeiro. Com `total` até a soma dos pesos, nenhuma parte passa do próprio peso."""
    soma = sum(pesos)
    partes = [divmod(total * peso, soma) for peso in pesos]
    sobra = total - sum(inteiro for inteiro, _ in partes)
    ordem = sorted(range(len(pesos)), key=lambda i: (-partes[i][1], i))
    ganham = set(ordem[:sobra])
    return [inteiro + (i in ganham) for i, (inteiro, _) in enumerate(partes)]


def _valor_do_produto(item: ItemDaVendaIn, n: int) -> int:
    """`vProd`: quantidade x unitário, no centavo mais próximo e, no meio exato, no centavo par; ou o que a loja já cobrou, que
    `_conferir_produto` confere com a tolerância da `/v2`."""
    if (item.vUnCom_cents is None) == (item.vUnCom_dec is None):
        raise ErroDeEntrada(
            "PRECO_UNITARIO", f"itens[{n}]: informe um de vUnCom_cents ou vUnCom_dec"
        )
    unitario = (
        Decimal(item.vUnCom_cents)
        if item.vUnCom_cents is not None
        else Decimal(item.vUnCom_dec or 0) * 100
    )
    valor = item.vProd_cents
    if valor is None:
        valor = arredonda_par(Decimal(item.qCom_dec) * unitario)
    if valor <= 0:
        raise ErroDeEntrada(
            "ITEM_SEM_VALOR", f"itens[{n}]: quantidade x preço não chega a 1 centavo"
        )
    return valor


def _valores(venda: TributosDaVendaIn) -> list[dict[str, int]]:
    """Valores de cada item em centavos, com o que é da venda inteira já rateado."""
    valores = [
        {
            "vProd": _valor_do_produto(item, n),
            **{campo: getattr(item, f"{campo}_cents") for campo in RATEADOS},
        }
        for n, item in enumerate(venda.itens, start=1)
    ]
    for n, v in enumerate(valores, start=1):
        if v["vDesc"] > v["vProd"]:
            raise ErroDeEntrada(
                "DESCONTO_MAIOR_QUE_O_ITEM", f"itens[{n}]: desconto maior que o valor do item"
            )
    mercadoria = [i for i, item in enumerate(venda.itens) if item.ISSQN is None]
    for campo in RATEADOS:
        total = getattr(venda, f"{campo}_cents")
        if not total:
            continue
        alvos = mercadoria if campo in {"vFrete", "vSeg"} else list(range(len(valores)))
        if not alvos:
            raise ErroDeEntrada(
                "FRETE_SEM_MERCADORIA",
                f"{campo}_cents da venda sem item de mercadoria para recebê-lo",
            )
        pesos = [
            valores[i]["vProd"] - (valores[i]["vDesc"] if campo == "vDesc" else 0) for i in alvos
        ]
        if campo == "vDesc" and total > sum(pesos):
            raise ErroDeEntrada(
                "DESCONTO_MAIOR_QUE_A_VENDA", "desconto maior que o valor dos itens"
            )
        for i, parte in zip(alvos, ratear(total, pesos), strict=True):
            valores[i][campo] += parte
    return valores


@dataclass(frozen=True, slots=True)
class _Cabecalho:
    venda: TributosDaVendaIn
    crt: str
    uf_destino: str
    ind_final: str
    ind_ie: str
    #: O que falta no cabeçalho, pela ordem em que os itens pediram.
    pendencias: dict[str, PendenciaDaVendaOut] = field(default_factory=dict)

    def falta(self, campo: str, motivo: str = "CAMPO_NAO_INFORMADO") -> None:
        self.pendencias.setdefault(
            campo, PendenciaDaVendaOut(campo=campo, motivo=motivo, detalhe=O_QUE_FALTA[campo])
        )

    @property
    def regime(self) -> RegimeDaVenda:
        return self.venda.regime

    @property
    def tp_regime(self) -> str | None:
        """`tpRegimeIBSCBS` 1 (NT 2026.005 v1.01, 2.1 e 2.3): sem ele, o Simples não pode levar o `gIBSCBS` com a CBS."""
        optante = self.crt in {"1", "2"} and self.venda.simples_regime_regular is True
        return "1" if optante else None

    @property
    def ide(self) -> dict[str, str]:
        achado = tabela_cfop.buscar(self.venda.itens[0].CFOP)
        entrada = achado is not None and achado.sentido == "entrada"
        return {
            "tpNF": "0" if entrada else "1",
            "idDest": "1" if self.uf_destino == self.venda.uf_emitente else "2",
            "finNFe": "1",
            "indFinal": self.ind_final,
        }

    def contexto(self, det: totais.Arvore) -> regras.Contexto:
        return regras.Contexto(
            modelo=self.venda.modelo,
            crt=self.crt,
            uf_emitente=self.venda.uf_emitente,
            cnpj_emitente="",
            ide=self.ide,
            destinatario={"indIEDest": self.ind_ie, "enderDest": {"UF": self.uf_destino}},
            det=[det],
            nfref=(),
            transp={},
            pag={},
            inf_intermed=False,
            total_a_pagar=None,
            data_emissao=self.venda.data_emissao,
            hoje=self.venda.data_emissao,
        )


@dataclass(slots=True)
class _Conta:
    """Um item em andamento: as linhas da memória, os grupos prontos e o que ficou aberto."""

    cab: _Cabecalho
    n: int
    item: ItemDaVendaIn
    valores: dict[str, int]
    avisos: list[AvisoDaVendaOut]
    grupos: dict[str, dict[str, Any]] = field(default_factory=dict)
    linhas: list[Memoria] = field(default_factory=list)
    pendencias: list[PendenciaDaVendaOut] = field(default_factory=list)
    recusas: list[RecusaDaVendaOut] = field(default_factory=list)
    #: ICMS próprio da operação: sai da base do PIS, da COFINS, do IBS e da CBS, e é a origem do DIFAL.
    icms: Memoria | None = None
    #: Parou por um dado do cabeçalho.
    espera_a_venda: bool = False

    @property
    def op(self) -> Operacao:
        v = {campo: _reais(valor) for campo, valor in self.valores.items()}
        return Operacao(v["vProd"], v["vFrete"], v["vSeg"], v["vOutro"], v["vDesc"])

    @property
    def aberto(self) -> bool:
        return bool(self.pendencias or self.recusas or self.espera_a_venda)

    def falta_na_venda(self, campo: str, motivo: str = "CAMPO_NAO_INFORMADO") -> None:
        self.espera_a_venda = True
        self.cab.falta(campo, motivo)

    def falta(self, campo: str, motivo: str = "CAMPO_NAO_INFORMADO", detalhe: str = "") -> None:
        caminho = f"itens[{self.n}].{campo}"
        if all(p.campo != caminho for p in self.pendencias):
            self.pendencias.append(
                PendenciaDaVendaOut(
                    campo=caminho,
                    motivo=motivo,
                    detalhe=detalhe or O_QUE_FALTA[campo.rsplit(".", 1)[-1]],
                )
            )

    def recusa(self, campo: str, regra: str, *, esperado: object, recebido: object) -> None:
        self.recusas.append(
            RecusaDaVendaOut(
                campo=f"itens[{self.n}].{campo}", regra=regra, esperado=esperado, recebido=recebido
            )
        )

    def aviso(self, codigo: str, mensagem: str, fonte: str) -> None:
        self.avisos.append(
            AvisoDaVendaOut(codigo=codigo, mensagem=mensagem, fonte=fonte, item=self.n)
        )

    def exigir(self, grupo: str, modelo: BaseModel | None, *campos: str) -> bool:
        """Abre uma pendência por campo ausente; `True` se vieram todos."""
        faltam = [c for c in campos if getattr(modelo, c, None) is None]
        for campo in faltam:
            self.falta(f"{grupo}.{campo}")
        return not faltam

    def so_aceita(self, grupo: str, modelo: BaseModel, codigo: str, aceitos: Sequence[str]) -> bool:
        """Recusa o campo informado que não pertence ao código."""
        sobram = [
            c for c in modelo.model_dump(exclude_none=True) if c not in {"CST", "CSOSN", *aceitos}
        ]
        for campo in sobram:
            self.recusa(
                f"{grupo}.{campo}",
                f"o campo não pertence ao código {codigo}",
                esperado="ausente",
                recebido="informado",
            )
        return not sobram

    def linha(self, memoria: Memoria, campo: str) -> bool:
        """Guarda a linha; a conta que parou por falta de dado ou de regra vira pendência em `campo`."""
        self.linhas.append(memoria)
        if memoria.pendente:
            assert memoria.motivo is not None
            texto = f"{memoria.fundamento}. O que resolve: {memoria.fonte_faltante}."
            self.falta(campo, memoria.motivo, TEXTO_DO_MOTIVO.get(memoria.motivo, texto))
        return not memoria.pendente


# ----------------------------------------------------------------------------------- IPI


def _ipi(c: _Conta) -> regimes._Ipi | None:
    """IPI disponível para a base do ICMS; `None` se ficou aberto."""
    p = c.item.IPI
    if p is None:
        return regimes._Ipi(valor=ZERO, pedido=False)
    if not c.exigir("IPI", p, "CST", "cEnq"):
        return None
    assert p.CST is not None and p.cEnq is not None
    base: dict[str, Any] = {"cEnq": p.cEnq, "CST": p.CST}
    if p.CST not in IPI_TRIBUTADO:
        if not c.so_aceita("IPI", p, p.CST, ("cEnq",)):
            return None
        c.grupos["IPI"] = base
        c.linhas.append(_sem_valor("IPI", p.CST))
        return regimes._Ipi(valor=ZERO, pedido=False)
    if c.cab.regime.no_das:
        if not _zerado_no_das(c, "IPI", p.CST, p.pIPI_ppm, {"49", "99"}):
            return None
        c.grupos["IPI"] = {**base, "vBC_cents": 0, "pIPI_ppm": 0, "vIPI_cents": 0}
        return regimes._Ipi(valor=ZERO, pedido=False)
    if not c.exigir("IPI", p, "pIPI_ppm"):
        return None
    assert p.pIPI_ppm is not None
    memoria = regimes._ipi(
        c.op,
        ParamIpi(_pct(p.pIPI_ppm), None if p.vBC_cents is None else _reais(p.vBC_cents), p.cEnq),
    )
    if not c.linha(memoria, "IPI.vBC_cents"):
        return None
    c.grupos["IPI"] = {
        **base,
        "vBC_cents": regimes._cents(memoria.base),
        "pIPI_ppm": p.pIPI_ppm,
        "vIPI_cents": regimes._cents(memoria.valor),
    }
    return regimes._Ipi(valor=memoria.valor, pedido=True)


def _sem_valor(tributo: str, codigo: str) -> Memoria:
    return regimes._nao_aplicavel(
        tributo,
        f"código {codigo} informado pela loja: o grupo do leiaute não tem valor a calcular (MOC 7.0, Anexo I)",
        MOC_ANEXO_I,
    )


def _zerado_no_das(
    c: _Conta, tributo: str, cst: str, aliquota: int | None, aceitos: set[str] | frozenset[str]
) -> bool:
    """No Simples e no MEI o tributo é do DAS: o código de "outras operações" leva o grupo zerado."""
    if cst in aceitos and not aliquota:
        c.linhas.append(
            regimes._nao_aplicavel(
                tributo,
                f"vai no DAS (LC 123/2006, art. 13, e art. 18-A, §3º, para o MEI): com o CST {cst}, o grupo do item sai zerado",
                regimes.LC123,
            )
        )
        return True
    c.falta(
        f"{tributo}.CST",
        f"{tributo}_NO_DAS",
        f"No Simples e no MEI o {tributo} vai no DAS, a guia mensal, e o motor não tem norma oficial que mande destacá-lo no "
        f"item. Use um código sem cobrança (como 49 ou 99, sem alíquota). {CONTADOR}",
    )
    return False


# ----------------------------------------------------------------------------------- ICMS


def _codigo_do_icms(c: _Conta) -> str | None:
    """O CSOSN ou o CST da loja, se cabe no regime."""
    p = c.item.ICMS
    simples = c.cab.crt in {"1", "4"}
    if p is None or (p.CSOSN is None and p.CST is None):
        c.falta("ICMS.CSOSN" if simples else "ICMS.CST")
        return None
    if p.CSOSN is not None and p.CST is not None:
        c.recusa("ICMS", "um só de CST ou CSOSN", esperado="um", recebido="os dois")
        return None
    codigo = p.CSOSN or p.CST or ""
    tag = "CSOSN" if p.CSOSN is not None else "CST"
    if codigo not in CAMPOS_DO_ICMS:
        c.recusa(
            f"ICMS.{tag}",
            "código fora da tabela do leiaute 4.00",
            esperado=sorted(k for k in CAMPOS_DO_ICMS if len(k) == len(codigo)),
            recebido=codigo,
        )
        return None
    if p.CSOSN is not None and not simples:
        regra = "MOC 7.0, Anexo I, N12a-10 (591): CSOSN é do Simples Nacional e do MEI (CRT 1 e 4)"
        c.recusa("ICMS.CSOSN", regra, esperado="CST", recebido=codigo)
        return None
    if p.CST is not None and simples and codigo not in CST_MONOFASICO:
        regra = (
            "MOC 7.0, Anexo I, N12-20 (590): no CRT 1 e no 4 só o monofásico de combustível usa CST"
        )
        c.recusa("ICMS.CST", regra, esperado="CSOSN", recebido=codigo)
        return None
    return codigo


def _campos_do_icms_completos(c: _Conta, codigo: str) -> bool:
    p = c.item.ICMS
    assert p is not None
    campos = CAMPOS_DO_ICMS[codigo]
    cabem = c.so_aceita("ICMS", p, codigo, ("orig", *campos.exigidos, *campos.aceitos))
    exigidos = list(campos.exigidos) + ([] if c.cab.crt == "4" else ["orig"])
    informados = set(p.model_dump(exclude_none=True))
    for grupo in JUNTOS:
        if informados.intersection(grupo) and set(grupo) <= {*campos.exigidos, *campos.aceitos}:
            exigidos += grupo
    for campo, outros in PRECISA_DE:
        if campo in informados:
            exigidos += [o for o in outros if o in {*campos.exigidos, *campos.aceitos}]
    if codigo == "90" and p.pICMS_ppm is not None:
        exigidos.append("pFCP_ppm")
    if codigo == "51" and p.pFCP_ppm:
        exigidos.append("pFCPDif_ppm")
    completos = c.exigir("ICMS", p, *dict.fromkeys(exigidos))
    if codigo in CST_MONOFASICO and c.item.cProdANP is None:
        c.falta("cProdANP")
        return False
    return completos and cabem


def _icms(c: _Conta, ipi: regimes._Ipi) -> None:
    codigo = _codigo_do_icms(c)
    if codigo is None:
        return
    p = c.item.ICMS
    assert p is not None
    tag = "CSOSN" if p.CSOSN is not None else "CST"
    identidade: dict[str, Any] = {**({} if p.orig is None else {"orig": p.orig}), tag: codigo}
    c.grupos["ICMS"] = identidade  # com o campo que faltar, as regras ainda conferem o código
    if not _campos_do_icms_completos(c, codigo):
        return
    if codigo in CST_MONOFASICO:
        campos = _monofasico(c, codigo)
    elif codigo in {"60", "500"}:
        campos = _cobrado_antes(c, codigo)
    else:
        campos = _proprio_e_st(c, codigo, ipi)
    desoneracao = {k: v for k in DESONERACAO if (v := getattr(p, k)) is not None}
    c.grupos["ICMS"] = {**identidade, **campos, **desoneracao}


def _proprio_e_st(c: _Conta, codigo: str, ipi: regimes._Ipi) -> dict[str, Any]:
    """ICMS próprio, FCP, substituição e crédito do Simples, conforme o que o código pede."""
    p = c.item.ICMS
    assert p is not None
    simples = c.cab.crt == "1"
    proprio = p.pICMS_ppm is not None and codigo not in {"201", "202", "203"}
    param = ParamIcms(
        origem=p.orig or "",
        aliquota=None if p.pICMS_ppm is None else _pct(p.pICMS_ppm),
        reducao_base=_pct(p.pRedBC_ppm or 0),
        # LC 87/1996, art. 13, §2º: fora da base só entre contribuintes e para revenda ou industrialização.
        ipi_na_base=not (c.cab.ind_ie == "1" and c.cab.ind_final == "0"),
    )
    campos: dict[str, Any] = {}
    icms: Memoria | None = None
    if proprio:
        icms = regimes._icms(c.op, param, ipi)
        campos |= regimes._campos_icms(icms)
        if codigo == "51":
            icms, diferido = _diferir(icms, p.pDif_ppm or 0, "vICMS")
            campos |= diferido
        c.linhas.append(icms)
        if p.pFCP_ppm is not None:
            campos |= _fcp(c, codigo, icms, campos)
        c.icms = icms
    else:
        motivo = (
            f"CSOSN {codigo}: o ICMS próprio do optante vai no DAS (LC 123/2006, art. 13, VII, e art. 18-A, §3º, V, para o MEI)"
            if c.item.ICMS is not None and p.CSOSN is not None
            else f"CST {codigo} informado pela loja: o item não destaca ICMS próprio (MOC 7.0, Anexo I, grupo N)"
        )
        c.linhas.append(regimes._nao_aplicavel("ICMS", motivo, MOC_ANEXO_I))
    if p.pMVAST_ppm is not None:
        campos |= _substituicao(c, param, icms, ipi, simples=simples)
    if p.pCredSN_ppm is not None:
        credito = regimes._credito_sn(c.op, ParamSimples(True, _pct(p.pCredSN_ppm)))
        c.linhas.append(credito)
        campos |= regimes._campos_credito_sn(credito)
    return campos


def _diferir(memoria: Memoria, diferido_ppm: int, tag: str) -> tuple[Memoria, dict[str, Any]]:
    """Diferimento do CST 51 (N16a, N16b e N17) e do FCP dele: o cheio, a parte adiada e o que sobra."""
    assert memoria.valor is not None
    cheio = memoria.valor
    adiado = q(cheio * _pct(diferido_ppm) / CEM)
    devido = cheio - adiado
    passo = f"diferimento = {cheio} x {_pct(diferido_ppm)}% = {adiado}; devido = {cheio} - {adiado} = {devido}"
    ajustada = replace(memoria, valor=devido, passos=(*memoria.passos, passo))
    cents = [int(valor * 100) for valor in (cheio, adiado, devido)]
    if tag == "vFCP":
        nomes = ("vFCP_cents", "vFCPDif_cents", "vFCPEfet_cents")
        return ajustada, {"pFCPDif_ppm": diferido_ppm, **dict(zip(nomes, cents, strict=True))}
    nomes = ("vICMSOp_cents", "vICMSDif_cents", "vICMS_cents")
    return ajustada, {"pDif_ppm": diferido_ppm, **dict(zip(nomes, cents, strict=True))}


def _fcp(c: _Conta, codigo: str, icms: Memoria, campos: Mapping[str, Any]) -> dict[str, Any]:
    p = c.item.ICMS
    assert p is not None and p.pFCP_ppm is not None
    fcp = regimes._fcp(icms, ParamFcp(aliquota=_pct(p.pFCP_ppm)))
    extra: dict[str, Any] = {}
    if codigo == "51" and p.pFCP_ppm:
        fcp, extra = _diferir(fcp, p.pFCPDif_ppm or 0, "vFCP")
    c.linhas.append(fcp)
    if not p.pFCP_ppm:
        return {}  # percentual zero não vai ao XML (MOC 7.0, Anexo I, N18-10, 880)
    return {
        **({} if codigo == "00" else {"vBCFCP_cents": campos["vBC_cents"]}),
        "pFCP_ppm": p.pFCP_ppm,
        "vFCP_cents": regimes._cents(fcp.valor),
        **extra,
    }


def _substituicao(
    c: _Conta, param: ParamIcms, icms: Memoria | None, ipi: regimes._Ipi, *, simples: bool
) -> dict[str, Any]:
    p = c.item.ICMS
    assert p is not None
    assert p.pMVAST_ppm is not None and p.pICMSST_ppm is not None and p.pFCPST_ppm is not None
    param_st = ParamSt(_pct(p.pMVAST_ppm), _pct(p.pICMSST_ppm), _pct(p.pRedBCST_ppm or 0))
    if simples:
        st = regimes._st_simples(c.op, param, param_st)
    else:
        if icms is None:
            # CST 30: o devido na operação própria é zero, e a retenção é o imposto da base inteira (LC 87/1996, art. 8º, §5º).
            icms = Memoria("ICMS", "calculado", "", (), base=ZERO, valor=ZERO)
        st = regimes._st(c.op, icms, param_st, ipi)
    if not c.linha(st, "ICMS.pMVAST_ppm"):
        return {}
    fcp_st = regimes._fcp_st(st, ParamFcp(aliquota_st=_pct(p.pFCPST_ppm)))
    c.linhas.append(fcp_st)
    return regimes._campos_st(st, fcp_st)


def _cobrado_antes(c: _Conta, codigo: str) -> dict[str, Any]:
    """CST 60 e CSOSN 500: o que a nota de compra traz vai como veio; o efetivo é calculado."""
    p = c.item.ICMS
    assert p is not None
    informados = (*RETIDO, "vICMSSubstituto_cents", *FCP_RETIDO)
    campos: dict[str, Any] = {k: v for k in informados if (v := getattr(p, k)) is not None}
    c.linhas.append(
        regimes._nao_aplicavel(
            "ICMS",
            f"código {codigo}: ICMS cobrado antes por substituição tributária; a venda não tem ICMS próprio (MOC 7.0, Anexo I, "
            "grupo N)",
            MOC_ANEXO_I,
        )
    )
    if not campos and c.cab.ind_final == "0":
        c.aviso(
            "ST_RETIDO_NAO_INFORMADO",
            "venda a quem vai revender, sem os valores do ICMS já retido: alguns Estados os exigem. Eles estão na nota de compra",
            "MOC 7.0, Anexo I, grupos N08 e N10e",
        )
    if p.pICMSEfet_ppm is not None:
        reducao = p.pRedBCEfet_ppm or 0
        base = q(c.op.bruto * (CEM - _pct(reducao)) / CEM)
        campos |= {
            "pRedBCEfet_ppm": reducao,
            "vBCEfet_cents": int(base * 100),
            "pICMSEfet_ppm": p.pICMSEfet_ppm,
            "vICMSEfet_cents": int(q(base * _pct(p.pICMSEfet_ppm) / CEM) * 100),
        }
    return campos


def _monofasico(c: _Conta, codigo: str) -> dict[str, Any]:
    """ICMS por unidade dos combustíveis (NT 2023.001)."""
    p = c.item.ICMS
    assert p is not None and c.item.cProdANP is not None
    if codigo == "61":
        quantidade, taxa = Decimal(p.qBCMonoRet_dec or 0), Decimal(p.adRemICMSRet_dec or 0)
        valor = q(quantidade * taxa)
        c.linhas.append(
            regimes._nao_aplicavel(
                "ICMS",
                f"CST 61: ICMS monofásico cobrado antes, {quantidade} x {taxa} = {valor}, só informado (NT 2023.001, N42 a N45)",
                MOC_ANEXO_I,
            )
        )
        return {
            "qBCMonoRet_dec": p.qBCMonoRet_dec,
            "adRemICMSRet_dec": p.adRemICMSRet_dec,
            "vICMSMonoRet_cents": int(valor * 100),
        }
    tabela = combustivel_monofasico(c.item.cProdANP, c.cab.venda.data_emissao)
    texto = p.adRemICMS_dec or (None if tabela is None else str(tabela.adRemICMS))
    if texto is None:
        return {}  # produto fora da tabela: a regra N12-100 recusa o CST
    if tabela is not None and Decimal(texto) != tabela.adRemICMS:
        c.aviso(
            "ADREM_DIFERENTE_DA_TABELA",
            f"o ICMS por unidade informado, {texto}, não é o da tabela nacional na data, {tabela.adRemICMS}: confira antes de "
            "emitir",
            "tabela de combustíveis do ICMS monofásico, Portal da NF-e",
        )
    quantidade = Decimal(p.qBCMono_dec or 0)
    valor = q(quantidade * Decimal(texto))
    memoria = Memoria(
        tributo="ICMS",
        situacao="calculado",
        fundamento="ICMS monofásico por unidade (NT 2023.001, N37 a N39); alíquota "
        + (
            "informada pela loja"
            if p.adRemICMS_dec
            else "da tabela nacional do Portal da NF-e na data"
        ),
        fontes=(MOC_ANEXO_I,),
        valor=valor,
        passos=(f"ICMS = {quantidade} x R$ {texto} = {valor}",),
    )
    campos: dict[str, Any] = {"qBCMono_dec": p.qBCMono_dec, "adRemICMS_dec": texto}
    if codigo == "53":
        memoria, diferido = _diferir(memoria, p.pDif_ppm or 0, "vICMS")
        campos |= {
            "vICMSMonoOp_cents": diferido["vICMSOp_cents"],
            "pDif_ppm": diferido["pDif_ppm"],
            "vICMSMonoDif_cents": diferido["vICMSDif_cents"],
        }
    campos["vICMSMono_cents"] = regimes._cents(memoria.valor)
    if codigo == "15":
        parcial = c.item.cProdANP in regras_combustivel.DIESEL_COM_RETENCAO_PARCIAL
        fator = regras_combustivel.UM_TERCO if parcial else Decimal(1)
        retido = q(Decimal(p.qBCMonoReten_dec or 0) * Decimal(p.adRemICMSReten_dec or 0) * fator)
        campos |= {
            "qBCMonoReten_dec": p.qBCMonoReten_dec,
            "adRemICMSReten_dec": p.adRemICMSReten_dec,
            "vICMSMonoReten_cents": int(retido * 100),
        }
    c.linhas.append(memoria)
    c.icms = memoria
    return campos


# ----------------------------------------------------------------------------------- DIFAL, ISSQN, PIS e COFINS

#: O que cada base tem e o que não tem nas fontes versionadas sobre o ICMS desonerado deduzido do preço (`indDeduzDeson` 1).
SEM_FONTE_DO_DESONERADO: Final = {
    "excluir_desonerado_pis_cofins": (
        "as Leis 10.637/2002 e 10.833/2003, art. 1º, §3º, V, a, e a Lei 9.718/1998, art. 3º, §2º, I, excluem o desconto "
        "incondicional, e a NT 2023.004 v1.20 diz que o desonerado deduz do valor do item: nenhuma diz que ele é desconto "
        "incondicional",
        "norma ou solução de consulta da Receita Federal sobre o ICMS desonerado na base do PIS e da COFINS",
    ),
    "excluir_desonerado_ibs_cbs": (
        "a LC 214/2025, art. 12, §3º, chama de desconto incondicional a parcela que reduz o preço no documento, mas a única "
        "fórmula oficial da base (NT 2025.002 v1.53, UB16-10) não subtraía o desonerado, e saiu sem substituta na v1.60",
        "regra da base do IBS e da CBS que trate do ICMS desonerado",
    ),
}


def _sem_o_desonerado(
    c: _Conta, pergunta: str, *tributos: str
) -> tuple[Operacao, tuple[str, ...]] | None:
    """A operação de onde sai a base e o passo que a explica. `None`, com a linha pendente, se falta a resposta da loja."""
    p = c.item.ICMS
    if p is None or p.indDeduzDeson != "1" or not p.vICMSDeson_cents:
        return c.op, ()
    valor = _reais(p.vICMSDeson_cents)
    escolha: bool | None = getattr(c.cab.venda, pergunta)
    if escolha is None:
        motivo = "ICMS_DESONERADO_NA_BASE_SEM_FONTE"
        c.falta_na_venda(pergunta, motivo)
        fundamento, falta = SEM_FONTE_DO_DESONERADO[pergunta]
        c.linhas += [regimes._pendente(t, motivo, fundamento, falta) for t in tributos]
        return None
    passo = (
        f"ICMS desonerado de {valor}, já fora do preço: {'sai' if escolha else 'não sai'} da base ({pergunta}, informado pela "
        "loja)"
    )
    desconto = c.op.desconto_incondicional + (valor if escolha else ZERO)
    return replace(c.op, desconto_incondicional=desconto), (passo,)


def _difal(c: _Conta) -> None:
    p = c.item.ICMSUFDest
    ide = c.cab.ide
    if c.cab.crt in {"1", "4"} and (ide["tpNF"], ide["idDest"], ide["indFinal"], c.cab.ind_ie) == (
        "1",
        "2",
        "1",
        "9",
    ):
        c.aviso(
            "SIMPLES_SEM_DIFAL",
            "venda do Simples ou do MEI a consumidor de outro Estado: a nota sai sem a diferença de ICMS (DIFAL). A regra da "
            "SEFAZ dispensa o grupo no CRT 1 e no 4, e nenhuma norma nas fontes do motor cobra esse valor fora do DAS. "
            "Confirme com o contador",
            "NT 2025.002-RTC v1.62, NA01-20 (694), exceção 12; Resolução CGSN 140/2018, art. 5º, XII, g e h",
        )
    if p is None:
        return
    if not c.exigir("ICMSUFDest", p, "metodo", "pICMSUFDest_ppm", "pFCPUFDest_ppm") or c.aberto:
        return
    assert p.pICMSUFDest_ppm is not None and p.pFCPUFDest_ppm is not None
    icms = c.item.ICMS
    assert icms is not None
    linhas = regimes._difal(
        c.icms,
        ParamIcms(icms.orig or "", reducao_base=_pct(icms.pRedBC_ppm or 0)),
        ParamDifal(p.metodo, _pct(p.pICMSUFDest_ppm), _pct(p.pFCPUFDest_ppm)),
    )
    if all([c.linha(linha, "ICMSUFDest.pICMSUFDest_ppm") for linha in linhas]):
        c.grupos["ICMSUFDest"] = regimes._grupo_difal(*linhas)


def _issqn(c: _Conta) -> None:
    p = c.item.ISSQN
    assert p is not None
    for tag in ("ICMS", "IPI", "ICMSUFDest"):
        if getattr(c.item, tag) is not None:
            regra = "MOC 7.0, Anexo I, grupo U01: o item tem ICMS ou ISSQN, não os dois"
            c.recusa(tag, regra, esperado="ausente", recebido="informado")
    exigidos = ("vAliq_ppm", "cMunFG", "cListServ", "indISS", "indIncentivo")
    if not c.exigir("ISSQN", p, *exigidos):
        return
    assert p.vAliq_ppm is not None
    parametros = ParamIss(_pct(p.vAliq_ppm), p.cMunFG, p.cListServ, p.indISS, p.indIncentivo == "1")
    memoria = regimes._iss(c.op, parametros)
    c.linhas.append(memoria)
    c.grupos["ISSQN"] = regimes._grupo_issqn(parametros, memoria)
    if p.vISSRet_cents:
        devido = regimes._cents(memoria.valor)
        if p.vISSRet_cents > devido:
            regra = "o ISS retido é parte do ISS do item, e não passa dele"
            c.recusa(
                "ISSQN.vISSRet_cents", regra, esperado=f"até {devido}", recebido=p.vISSRet_cents
            )
        c.grupos["ISSQN"]["vISSRet_cents"] = p.vISSRet_cents


def _contribuicoes(c: _Conta) -> None:
    data = c.cab.venda.data_emissao
    extintos = incidencia.ha_incidencia(data)
    if extintos:
        if c.item.PIS is not None or c.item.COFINS is not None:
            c.aviso(
                "PIS_COFINS_FORA_DA_NOTA",
                f"desde {incidencia.inicio_por_extenso()} o PIS e a COFINS não são mais cobrados: os grupos informados ficaram "
                "fora do item",
                f"LC 214/2025, art. 542; {incidencia.DOCUMENTO}, itens 1 e 2",
            )
        return
    exigido = (
        c.cab.venda.modelo == "55" and not PIS_COFINS_DISPENSADOS.vale_em(data)
    ) or not c.cab.regime.no_das
    partes: tuple[tuple[str, ContribuicaoDaVendaIn | None], ...] = (
        ("PIS", c.item.PIS),
        ("COFINS", c.item.COFINS),
    )
    for sigla, p in partes:
        if p is None or p.CST is None:
            if exigido or p is not None:
                c.falta(f"{sigla}.CST")
            continue
        _contribuicao(c, sigla, p, p.CST)


def _contribuicao(c: _Conta, sigla: str, p: ContribuicaoDaVendaIn, cst: str) -> None:
    percentual = f"p{sigla}_ppm"
    aliquota: int | None = getattr(p, percentual)
    grupo: dict[str, Any] = {"CST": cst}
    if cst not in codigos_de(sigla):
        c.recusa(
            f"{sigla}.CST",
            "código fora da tabela do leiaute 4.00",
            esperado=sorted(codigos_de(sigla)),
            recebido=cst,
        )
        return
    if cst in PIS_SEM_VALOR:
        if c.so_aceita(sigla, p, cst, ()):
            c.grupos[sigla] = grupo
            c.linhas.append(_sem_valor(sigla, cst))
        return
    outras = codigos_de(sigla) - PIS_SEM_VALOR - PIS_POR_ALIQUOTA - PIS_POR_QUANTIDADE
    if c.cab.regime.no_das:
        if c.so_aceita(sigla, p, cst, (percentual,)) and _zerado_no_das(
            c, sigla, cst, aliquota, outras
        ):
            c.grupos[sigla] = {**grupo, "vBC_cents": 0, percentual: 0, f"v{sigla}_cents": 0}
        return
    por_quantidade = ("qBCProd_dec", "vAliqProd_dec")
    if cst in PIS_POR_QUANTIDADE or (cst in outras and p.qBCProd_dec is not None):
        if c.exigir(sigla, p, *por_quantidade) and c.so_aceita(sigla, p, cst, por_quantidade):
            quantidade, taxa = Decimal(p.qBCProd_dec or 0), Decimal(p.vAliqProd_dec or 0)
            valor = q(quantidade * taxa)
            c.linhas.append(
                Memoria(
                    tributo=sigla,
                    situacao="calculado",
                    fundamento="por unidade de produto; quantidade e valor por unidade informados pela loja (MOC 7.0, Anexo I, "
                    "grupos Q e S)",
                    fontes=(MOC_ANEXO_I,),
                    valor=valor,
                    passos=(f"{sigla} = {quantidade} x R$ {taxa} = {valor}",),
                )
            )
            c.grupos[sigla] = {
                **grupo,
                "qBCProd_dec": p.qBCProd_dec,
                "vAliqProd_dec": p.vAliqProd_dec,
                f"v{sigla}_cents": int(valor * 100),
            }
        return
    if not c.so_aceita(sigla, p, cst, (percentual,)):
        return
    if cst != "01" and not c.exigir(sigla, p, percentual):
        return
    # Lei 10.637/2002 e Lei 10.833/2003, art. 1º, §3º, XIV: no regime não cumulativo a lei já manda excluir.
    real = c.cab.regime is RegimeDaVenda.LUCRO_REAL
    excluir = True if real else c.cab.venda.excluir_icms_pis_cofins
    if excluir is None and c.icms is not None:
        c.falta_na_venda("excluir_icms_pis_cofins")
    operacao = _sem_o_desonerado(c, "excluir_desonerado_pis_cofins", sigla)
    if operacao is None or c.aberto:
        return  # a base depende do ICMS, que ficou aberto, ou da escolha acima
    informada = None if aliquota is None else _pct(aliquota)
    memoria = regimes._pis_cofins(
        sigla,
        c.cab.regime.do_calculo,
        operacao[0],
        ParamPisCofins(informada, informada, excluir_icms=bool(excluir) and c.icms is not None),
        c.icms,
    )
    if memoria.base is not None and memoria.base < ZERO:
        c.recusa(
            "ICMS",
            "o ICMS passa do valor do item: confira o preço, a quantidade e a alíquota",
            esperado="até o valor do item",
            recebido="maior",
        )
        return
    c.linhas.append(replace(memoria, passos=(*operacao[1], *memoria.passos)))
    c.grupos[sigla] = regimes._grupo_pis_cofins(memoria, cst)


def codigos_de(sigla: str) -> frozenset[str]:
    return frozenset(
        codigo
        for sufixo in ("Aliq", "Qtde", "NT", "Outr")
        for codigo in codigos(f"{sigla}{sufixo}", "CST")
    )


# ----------------------------------------------------------------------------------- IBS e CBS


def _ibs_cbs(c: _Conta) -> None:
    venda = c.cab.venda
    data, crt = venda.data_emissao, c.cab.crt
    regime = {"1": Regime.SIMPLES_NACIONAL, "2": Regime.SIMPLES_NACIONAL, "4": Regime.MEI}.get(
        crt, c.cab.regime.do_calculo
    )
    opcao = venda.simples_regime_regular
    so_ibs = crt == "2" and opcao is False and incidencia.ha_incidencia(data)
    fora = regimes._fora_do_regular(regime, ParamIbsCbs(simples_regime_regular=opcao), data)
    if fora is not None and not so_ibs:
        if all(linha.motivo == "IBS_CBS_SN_OPCAO_NAO_INFORMADA" for linha in fora):
            c.falta_na_venda("simples_regime_regular")
            return
        _sem_grupo_do_simples(c, fora)
        return
    p = c.item.IBSCBS
    if not c.exigir("IBSCBS", p, "CST", "cClassTrib"):
        return
    assert p is not None and p.CST is not None and p.cClassTrib is not None
    grupo: dict[str, Any] = {"CST": p.CST, "cClassTrib": p.cClassTrib}
    classe = tabelas.classificacao(p.cClassTrib, data)
    cst = tabelas.cst(p.CST, data)
    documento = "nfe" if venda.modelo == "55" else "nfce"
    if cst is None or classe is None or classe.cst != p.CST or documento not in classe.documentos:
        c.recusa(
            "IBSCBS.cClassTrib",
            f"a classificação não vale para este CST, este modelo ou {data:%d/%m/%Y} (IT 2025.002 v1.80)",
            esperado="código da tabela de classificação do IBS e da CBS",
            recebido=f"{p.CST}/{p.cClassTrib}",
        )
        return
    combustivel = cst.monofasica or p.cClassTrib == regras_combustivel.CCLASS_COMBUSTIVEL_DESONERADO
    if combustivel and c.item.cProdANP is None:
        c.falta("cProdANP")
    if cst.monofasica:
        if c.exigir("IBSCBS", p, "gIBSCBSMono"):
            c.grupos["IBSCBS"] = {**grupo, "gIBSCBSMono": p.gIBSCBSMono}
            texto = "CST 620: valores do combustível calculados e informados pela loja"
            c.linhas += [regimes._nao_aplicavel(t, texto, NT_2025_002) for t in ("IBS", "CBS")]
        return
    if p.gIBSCBSMono is not None:
        c.recusa(
            "IBSCBS.gIBSCBSMono",
            "só o CST 620 tem o grupo monofásico (NT 2025.002-RTC v1.62, UB84)",
            esperado="ausente",
            recebido="informado",
        )
        return
    especial = (
        cst.transferencia_credito
        or cst.ajuste_competencia
        or cst.credito_presumido_zfm
        or classe.estorno_cred
    )
    if not cst.exige_gibscbs and not especial and classe.tipo_doacao != 1:
        c.grupos["IBSCBS"] = grupo
        c.linhas += [_sem_valor(tributo, p.cClassTrib) for tributo in ("IBS", "CBS")]
        return
    if especial or cst.diferimento or classe.trib_regular or not classe.aliquota_padrao:
        c.falta(
            "IBSCBS.cClassTrib",
            "IBS_CBS_CLASSIFICACAO_SEM_CALCULO",
            "O motor ainda não calcula o IBS e a CBS desta classificação: ele faz a tributação integral, a alíquota reduzida e a "
            f"operação sem tributação. Confira se a classificação do produto está certa. {CADASTRO}",
        )
        return
    operacao = _sem_o_desonerado(c, "excluir_desonerado_ibs_cbs", "IBS", "CBS")
    if operacao is not None and not c.aberto:
        _conta_do_ibs_e_da_cbs(
            c, grupo, classe, operacao, com_reducao=cst.reducao_aliquota, so_ibs=so_ibs
        )


def _sem_grupo_do_simples(c: _Conta, fora: tuple[Memoria, Memoria]) -> None:
    """Simples sem a opção e MEI: o item não leva IBS nem CBS por operação."""
    sem_algoritmo = any(linha.motivo == "IBS_CBS_SN_NO_DAS" for linha in fora)
    c.linhas += [
        replace(linha, situacao="nao_aplicavel", motivo=None, fonte_faltante=None) for linha in fora
    ]
    if sem_algoritmo:
        c.aviso(
            "SIMPLES_SEM_GTRIBSN",
            "a nota sai sem o grupo do IBS e da CBS do Simples (gTribSN). A nota técnica o prevê, mas o cálculo oficial por item "
            "não foi publicado, e nenhuma regra de validação da versão vigente recusa a nota sem ele. Os tributos seguem no "
            "DAS",
            f"{NT_2026_005.documento}, itens 2.3 e 2.4 (UB115a a UB115g; evento 412140, vRBSNitem)",
        )


def _conta_do_ibs_e_da_cbs(
    c: _Conta,
    grupo: dict[str, Any],
    classe: tabelas.ClassTrib,
    operacao: tuple[Operacao, tuple[str, ...]],
    *,
    com_reducao: bool,
    so_ibs: bool,
) -> None:
    venda = c.cab.venda
    # No CRT 1 os tributos do DAS não incidem por operação; nos outros, sai da base o que o item destacou.
    dedutiveis = {
        linha.tributo: linha
        for linha in c.linhas
        if c.cab.crt != "1" and linha.calculado and linha.tributo in regimes._PEDIDO_DA_LINHA
    }
    presentes = {regimes._PEDIDO_DA_LINHA[tributo].value for tributo in dedutiveis}
    simples = c.cab.crt == "1"
    ibs, cbs = regimes._ibs_cbs(
        Regime.SIMPLES_NACIONAL if simples else c.cab.regime.do_calculo,
        operacao[0],
        ParamIbsCbs(
            venda.data_emissao,
            aliquota_cbs=None if venda.aliquota_cbs_ppm is None else _pct(venda.aliquota_cbs_ppm),
            simples_regime_regular=True if simples else None,
            nao_incidentes=regimes.NAO_INCIDENTES_DECLARAVEIS - presentes,
            classificacao=(grupo["CST"], grupo["cClassTrib"]),
        ),
        {TributoRegime.IBS, TributoRegime.CBS},
        dedutiveis,
    )
    # Sem a alíquota do IBS (2029 em diante), informar a da CBS não resolve.
    if not c.linha(ibs, "IBSCBS.cClassTrib"):
        return
    if cbs.motivo == "CBS_SEM_ALIQUOTA_FIXADA_EM_LEI":
        c.falta_na_venda("aliquota_cbs_ppm")
        return
    ibs, cbs = (replace(linha, passos=(*operacao[1], *linha.passos)) for linha in (ibs, cbs))
    conta = regimes._grupo_ibs_cbs(ibs, cbs)["gIBSCBS"]
    assert isinstance(conta, dict) and ibs.base is not None
    if com_reducao:
        ibs, cbs = _reduzir(conta, ibs, cbs, classe)
    if so_ibs:
        texto = (
            "excesso de sublimite sem a opção pelo regime regular: o IBS sai no item e a CBS, no DAS, com valor zero no "
            f"grupo ({NT_2026_005.documento}, item 2.3)"
        )
        conta["gCBS"].update(pCBS_ppm=0, vCBS_cents=0)
        if com_reducao:
            conta["gCBS"]["gRed"]["pAliqEfet_ppm"] = 0
        cbs = regimes._nao_aplicavel("CBS", texto, NT_2026_005)
        c.aviso("CBS_NO_DAS", texto, f"{NT_2026_005.documento}, item 2.3")
    c.linhas[-1] = ibs
    c.linhas.append(cbs)
    c.grupos["IBSCBS"] = {**grupo, "gIBSCBS": conta}


def _reduzir(
    conta: dict[str, Any], ibs: Memoria, cbs: Memoria, classe: tabelas.ClassTrib
) -> tuple[Memoria, Memoria]:
    """Alíquota reduzida da classificação (`gRed`): a efetiva e o valor de cada ente, pela conta que a `/v2` confere."""
    partes = (
        (conta["gIBSUF"], "pIBSUF_ppm", "vIBSUF_cents", classe.pred_ibs_ppm),
        (conta["gIBSMun"], "pIBSMun_ppm", "vIBSMun_cents", classe.pred_ibs_ppm),
        (conta["gCBS"], "pCBS_ppm", "vCBS_cents", classe.pred_cbs_ppm),
    )
    passos = []
    for grupo, percentual, valor, reducao in partes:
        efetiva = arredonda_par(aliquota_efetiva(grupo[percentual], reducao=reducao, redutor=0))
        grupo["gRed"] = {"pRedAliq_ppm": reducao, "pAliqEfet_ppm": efetiva}
        grupo[valor] = valor_da_conta(conta["vBC_cents"], efetiva)
        passos.append(
            f"{percentual[1:-4]}: {_pct(grupo[percentual])}% com redução de {_pct(reducao)}% = {_pct(efetiva)}%; "
            f"{_reais(conta['vBC_cents'])} x {_pct(efetiva)}% = {_reais(grupo[valor])}"
        )
    uf, municipio = conta["gIBSUF"]["vIBSUF_cents"], conta["gIBSMun"]["vIBSMun_cents"]
    conta["vIBS_cents"] = uf + municipio
    return (
        replace(
            ibs,
            valor=_reais(uf + municipio),
            passos=(*ibs.passos, *passos[:2]),
            detalhes={**ibs.detalhes, "valor_uf": _reais(uf), "valor_mun": _reais(municipio)},
        ),
        replace(cbs, valor=_reais(conta["gCBS"]["vCBS_cents"]), passos=(*cbs.passos, passos[2])),
    )


# ----------------------------------------------------------------------------------- item e venda

#: Sem cobrança: transferência, baixa de estoque e a entrega de venda já faturada (5922). Remessa e retorno saem dos
#: indicadores da Tabela CFOP.
CFOP_SEM_COBRANCA: Final = frozenset(
    {
        *(f"{uf}{grupo}" for uf in "56" for grupo in ("151", "152", "155", "156", "116", "117")),
        *(f"{uf}{grupo}" for uf in "12" for grupo in ("151", "152")),
        "5927",
    }
)

#: Remessa com fim específico de exportação: a Tabela CFOP a marca como remessa, mas é venda a comercial exportadora (Lei
#: 10.637/2002, art. 5º, III).
CFOP_REMESSA_VENDIDA: Final = frozenset({"5501", "5502", "6501", "6502"})


def _sem_cobranca(venda: TributosDaVendaIn) -> str | None:
    """A razão pela qual a nota não tem o que pagar, ou `None`. A NFC-e não aceita `tPag` 90 (MOC 7.0, Anexo I, YA02, 899):
    nela o pagamento fecha sempre o valor da nota."""
    if venda.modelo == "65":
        if venda.sem_pagamento:
            raise ErroDeEntrada(
                "NFCE_SEM_PAGAMENTO",
                "a NFC-e não aceita nota sem pagamento (MOC 7.0, Anexo I, YA02, 899): use a NF-e",
            )
        return None
    if venda.sem_pagamento is not None:
        return "a loja informou nota sem pagamento" if venda.sem_pagamento else None
    if all(
        item.CFOP in CFOP_SEM_COBRANCA
        or (
            item.CFOP not in CFOP_REMESSA_VENDIDA
            and 1
            in (
                tabela_cfop.indicador(item.CFOP, "indRemes"),
                tabela_cfop.indicador(item.CFOP, "indRetor"),
            )
        )
        for item in venda.itens
    ):
        return (
            "pelo CFOP, a nota não cobra nada: é remessa, retorno, transferência, baixa de estoque ou entrega de venda já "
            "faturada. Use tPag 90 (sem pagamento), ou mande sem_pagamento false se houver cobrança"
        )
    return None


def _det(c: _Conta, item_v2: Mapping[str, Any], erros: _Coletor) -> dict[str, object]:
    """O item como a `/v2` o monta. Descrição, código e unidade não entram em conta nenhuma: são da loja."""
    pedido = c.item
    item = ItemV2In(
        cProd="-",
        xProd="-",
        uCom="UN",
        NCM=pedido.NCM,
        CFOP=pedido.CFOP,
        qCom_dec=pedido.qCom_dec,
        vUnCom_cents=pedido.vUnCom_cents,
        vUnCom_dec=pedido.vUnCom_dec,
        **item_v2,
    )
    prod = _prod(item, _conferir_produto(item, c.n, erros), erros, c.n)
    if pedido.cProdANP is not None:
        prod["comb"] = {"cProdANP": pedido.cProdANP}
    if item.IBSCBS is not None:
        # Área incentivada (ZFM e ALC) depende do município e da inscrição na SUFRAMA: é conferida só no pedido da `/v2`.
        ctx = rtc_nfe.ContextoNfe(
            modelo=c.cab.venda.modelo,
            crt=c.cab.crt,
            fin_nfe="1",
            emissao=c.cab.venda.data_emissao,
            homologacao=False,
            cmun_emit="",
            cmun_dest=None,
            tp_regime=c.cab.tp_regime,
        )
        rtc_nfe.conferir_item(erros.add, c.n, item.IBSCBS, ctx, ncm=item.NCM)
    return {"prod": prod, "imposto": _imposto(item, c.n, erros)}


def _conferir(c: _Conta, item_v2: Mapping[str, Any]) -> dict[str, object] | None:
    """As regras da `/v2` sobre o item. Com dado faltando, só vale a recusa do que a loja mandou."""
    erros = _Coletor()
    try:
        det = _det(c, item_v2, erros)
    except ValidationError as exc:
        for erro in exc.errors():
            campo = ".".join(str(parte) for parte in erro["loc"])
            c.recusa(campo, "formato do pedido /v2", esperado=erro["msg"], recebido="informado")
        return None
    for parte in ("prod", "imposto"):
        # O `comb` completo é da loja, no pedido da `/v2`.
        dados = {k: v for k, v in cast("dict[str, object]", det[parte]).items() if k != "comb"}
        _divergencias(leiaute.conferir(leiaute.elemento(f"det/{parte}"), dados), erros)
    ctx = c.cab.contexto(det)
    regras.conferir_itens(ctx, erros.add)
    regras_cfop.conferir(ctx, c.cab.venda.data_emissao, erros.add)
    if all(not p.campo.endswith(".cProdANP") for p in c.pendencias):
        regras_combustivel.conferir_codigos(ctx, erros.add)
    if c.item.ICMSUFDest is None and regras_cfop.falta_icms_uf_dest(ctx, det):
        for campo in ("metodo", "pICMSUFDest_ppm", "pFCPUFDest_ppm"):
            c.falta(f"ICMSUFDest.{campo}")
    aberto = c.aberto  # antes das recusas: a primeira não esconde as outras
    c.recusas += [r for r in recusas_do_item(erros, c.n) if not (aberto and r.recebido is None)]
    return det


def recusas_do_item(erros: _Coletor, n: int) -> list[RecusaDaVendaOut]:
    """O que a `/v2` recusaria no item, com o caminho do campo no pedido."""
    recusas = []
    for detalhe in (d for detalhes in erros.itens.values() for d in detalhes):
        tag = str(detalhe.get("tag") or detalhe.get("campo")).replace("/", ".")
        campo = f"ICMS.{tag}" if tag in {"CST", "CSOSN"} else tag.removeprefix(f"itens[{n}].")
        recusas.append(
            RecusaDaVendaOut(
                campo=f"itens[{n}].{campo}",
                regra=str(detalhe.get("regra") or "formato do pedido /v2"),
                esperado=detalhe.get("esperado"),
                recebido=detalhe.get("recebido"),
            )
        )
    return recusas


def _avisos_do_item(c: _Conta) -> None:
    data = c.cab.venda.data_emissao
    if incidencia.ha_incidencia(data) and por_ncm(c.item.NCM, data):
        c.aviso(
            "IMPOSTO_SELETIVO_FORA_DO_CALCULO",
            "o NCM está na tabela do Imposto Seletivo, que esta rota não calcula: consulte a tabela e o contador antes de "
            "emitir",
            "Lei 15.588/2026; GET /v1/tributario/imposto-seletivo",
        )
    industria = c.item.CFOP[1:] in {"101", "103", "105", "107", "109", "111", "113", "116", "118"}
    if industria and c.cab.crt == "3" and c.item.IPI is None and c.cab.venda.modelo == "55":
        c.aviso(
            "IPI_NAO_INFORMADO",
            "venda de produção própria sem o IPI: se o estabelecimento é industrial, informe o grupo",
            "Decreto 7.212/2010 (RIPI), art. 24, II",
        )


def _calcular_item(
    cab: _Cabecalho,
    n: int,
    item: ItemDaVendaIn,
    valores: dict[str, int],
    avisos: list[AvisoDaVendaOut],
) -> tuple[_Conta, dict[str, Any], dict[str, object] | None]:
    c = _Conta(cab, n, item, valores, avisos)
    if item.ISSQN is not None:
        _issqn(c)
    else:
        ipi = _ipi(c)
        _icms(c, ipi or regimes._Ipi(valor=ZERO, pedido=False))
        _difal(c)
    _contribuicoes(c)
    _ibs_cbs(c)
    item_v2: dict[str, Any] = {
        "vProd_cents": valores["vProd"],
        **{f"{campo}_cents": valores[campo] for campo in RATEADOS if valores[campo]},
        "indTot": "1",
        **c.grupos,
    }
    det = _conferir(c, item_v2)
    _avisos_do_item(c)
    return c, item_v2, det


def _com_unidade(arvore: Mapping[str, object]) -> dict[str, Any]:
    """Os totais somados, no formato do pedido: quantidade em `_dec` e dinheiro em `_cents`."""
    saida: dict[str, Any] = {}
    for tag, valor in arvore.items():
        if isinstance(valor, Mapping):
            saida[tag] = _com_unidade(valor)
        elif not isinstance(valor, Decimal):
            saida[tag] = valor
        elif tag.startswith("q"):
            saida[f"{tag}_dec"] = str(valor)
        else:
            saida[f"{tag}_cents"] = int(valor.scaleb(2))
    return saida


def situacao_de(pendente: bool, recusado: bool) -> Situacao:
    return "recusado" if recusado else "pendente" if pendente else "calculado"


def _cabecalho(venda: TributosDaVendaIn) -> _Cabecalho | None:
    """`None` se a NF-e não diz quem compra. Na NFC-e a venda é sempre a consumidor final, no Estado."""
    crt = venda.regime.crt
    if venda.modelo == "65":
        return _Cabecalho(venda, crt, venda.uf_emitente, "1", "9")
    if venda.uf_destino is None or venda.indFinal is None or venda.indIEDest is None:
        return None
    return _Cabecalho(venda, crt, venda.uf_destino, venda.indFinal, venda.indIEDest)


def _do_cabecalho(venda: TributosDaVendaIn) -> tuple[PendenciaDaVendaOut, ...]:
    vazio = _Cabecalho(venda, "", "", "", "")
    for campo in ("uf_destino", "indFinal", "indIEDest"):
        if getattr(venda, campo) is None:
            vazio.falta(campo)
    return tuple(vazio.pendencias.values())


def _identificador(venda: TributosDaVendaIn) -> str:
    """O mesmo pedido, na mesma versão do motor, tem o mesmo `id`."""
    return hash_canonico(
        {"motor": MOTOR, "pedido": venda.model_dump(mode="json", exclude_none=True)}
    )


def calcular(venda: TributosDaVendaIn) -> VendaCalculada:
    """Levanta `ErroDeEntrada` quando a venda não fecha (desconto maior que o valor, frete sem mercadoria)."""
    valores = _valores(venda)
    mercadorias = sum(v["vProd"] for v in valores)
    cab = _cabecalho(venda)
    if cab is None:
        return VendaCalculada(
            situacao="pendente",
            crt=venda.regime.crt,
            v2=None,
            valor_das_mercadorias_cents=mercadorias,
            acrescimos=None,
            valor_da_nota_cents=None,
            total_a_pagar_cents=None,
            razao_do_total=None,
            itens=tuple(
                ItemCalculado(n, "pendente", None, (), (), ())
                for n in range(1, len(venda.itens) + 1)
            ),
            pendencias=_do_cabecalho(venda),
            avisos=(),
        )
    avisos: list[AvisoDaVendaOut] = []
    contas = [
        _calcular_item(cab, n, item, v, avisos)
        for n, (item, v) in enumerate(zip(venda.itens, valores, strict=True), start=1)
    ]
    abertos = [c for c, _, _ in contas if c.aberto]
    pronto = None if abertos else _fechar(venda, contas)
    if pronto and venda.aliquota_cbs_ppm is not None and not _usou_a_cbs_informada(contas):
        avisos.append(
            AvisoDaVendaOut(
                codigo="ALIQUOTA_CBS_NAO_USADA",
                mensagem="aliquota_cbs_ppm não entrou em conta nenhuma: em 2026 a alíquota é a da lei, e sem CBS no item não há "
                "o que calcular",
                fonte="LC 214/2025, arts. 346 e 347",
            )
        )
    return VendaCalculada(
        situacao=situacao_de(bool(abertos), any(c.recusas for c in abertos)),
        crt=cab.crt,
        v2=pronto[0] if pronto else None,
        valor_das_mercadorias_cents=mercadorias,
        acrescimos=pronto[1] if pronto else None,
        valor_da_nota_cents=pronto[2] if pronto else None,
        total_a_pagar_cents=None if pronto is None else 0 if pronto[3] else pronto[2],
        razao_do_total=pronto[3] if pronto else None,
        itens=tuple(
            ItemCalculado(
                item=c.n,
                situacao=situacao_de(c.aberto, bool(c.recusas)),
                v2=None if c.aberto else item_v2,
                memoria=tuple(c.linhas),
                pendencias=tuple(c.pendencias),
                recusas=tuple(c.recusas),
            )
            for c, item_v2, _ in contas
        ),
        pendencias=tuple(cab.pendencias.values()),
        avisos=tuple(avisos),
    )


def _usou_a_cbs_informada(contas: Sequence[tuple[_Conta, object, object]]) -> bool:
    """A conta só lê a alíquota informada em 2027 e 2028 (`regimes._ibs_cbs`)."""
    return contas[0][0].cab.venda.data_emissao.year in (2027, 2028) and any(
        linha.tributo == "CBS" and linha.calculado for c, _, _ in contas for linha in c.linhas
    )


def _fechar(
    venda: TributosDaVendaIn,
    contas: Sequence[tuple[_Conta, dict[str, Any], dict[str, object] | None]],
) -> tuple[ProntoParaV2Out, AcrescimosOut, int, str | None]:
    itens = [(item_v2, det) for _, item_v2, det in contas if det is not None]
    total, acrescimos, a_pagar = somar(itens, venda.data_emissao)
    return (
        ProntoParaV2Out(
            emitente=_emitente(contas),
            itens=[item_v2 for item_v2, _ in itens],
            total=total,
            calculo=CalculoIn(id=_identificador(venda), motor=MOTOR, arredondamento=ARREDONDAMENTO),
        ),
        acrescimos,
        a_pagar,
        _sem_cobranca(venda),
    )


def somar(
    itens: Sequence[tuple[dict[str, Any], dict[str, object]]], data_emissao: date
) -> tuple[dict[str, Any], AcrescimosOut, int]:
    """O `total` do pedido, o que os tributos somam ao preço e o valor da nota, pelo mesmo `app.nfe.totais` da emissão.

    `itens`: o item do pedido e a árvore dele. Os dois recebem o `vItem` quando o IBS e a CBS são devidos."""
    dets = [det for _, det in itens]
    devidos = incidencia.ha_incidencia(data_emissao) and any("IBSCBS" in item for item, _ in itens)
    if devidos:
        for item_v2, det in itens:
            v_item = totais.valor_item(det, com_ibs_cbs=True)
            det["vItem"] = v_item
            item_v2["vItem_cents"] = int(v_item.scaleb(2))
    grupo = totais.calcular(dets, issqn={"dCompet": data_emissao.isoformat()}).grupo
    icms_tot = cast("Mapping[str, object]", grupo["ICMSTot"])
    resto = {tag: valor for tag, valor in grupo.items() if tag != "ICMSTot"}
    total = {**_com_unidade(icms_tot), **_com_unidade(resto)}
    if leiaute.conferir(leiaute.elemento("total"), grupo):
        raise ErroDeEntrada("TOTAL_FORA_DO_LIMITE", "o total da nota passa do que cabe no leiaute")
    a_pagar = total.get("vNFTot_cents", total["vNF_cents"])
    ibs_cbs = totais.caminho(grupo, "IBSCBSTot") if devidos else None
    somam = {
        "vST_cents": icms_tot["vST"],
        "vFCPST_cents": icms_tot["vFCPST"],
        "vICMSMonoReten_cents": icms_tot.get("vICMSMonoReten"),
        "vIPI_cents": icms_tot["vIPI"],
        "vIBS_cents": _soma(
            ibs_cbs, ("gIBS", "vIBS"), ("gMono", "vIBSMono"), ("gMono", "vIBSMonoReten")
        ),
        "vCBS_cents": _soma(
            ibs_cbs, ("gCBS", "vCBS"), ("gMono", "vCBSMono"), ("gMono", "vCBSMonoReten")
        ),
    }
    cents = {campo: int(cast("Decimal", valor or ZERO).scaleb(2)) for campo, valor in somam.items()}
    return total, AcrescimosOut(**cents, soma_cents=sum(cents.values())), a_pagar


def _emitente(contas: Sequence[tuple[_Conta, object, object]]) -> dict[str, str]:
    cab = contas[0][0].cab
    if cab.tp_regime is not None and any("IBSCBS" in c.grupos for c, _, _ in contas):
        return {"crt": cab.crt, "tpRegimeIBSCBS": cab.tp_regime}
    return {"crt": cab.crt}


def _soma(arvore: object, *caminhos: tuple[str, str]) -> Decimal:
    valores = (totais.caminho(arvore, *partes) for partes in caminhos)
    return sum((v for v in valores if isinstance(v, Decimal)), ZERO)


__all__ = [
    "ARREDONDAMENTO",
    "MOTOR",
    "VendaCalculada",
    "calcular",
    "ratear",
    "recusas_do_item",
    "situacao_de",
    "somar",
]
