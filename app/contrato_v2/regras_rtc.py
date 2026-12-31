"""Regras da NT 2025.002-RTC v1.60 a v1.62 conferíveis sem a autoridade, **aplicadas pela data de emissão**.

Fonte: `sources/oficiais/leva-dfe-2026-12-23/nfe-nt-2025.002-v1.62-rtc-nf-e-ibs-cbs-is-261223-1900.pdf`
(manifesto `F-DFE-20261223-NFE-NT-2025-002-V1-62-RTC-NF-E-IBS-CBS-IS-261223-1900`),
"Histórico de Alterações / Cronograma" e seção 7 (Regras de Validação). A v1.60 tem três etapas:

| Etapa | Homologação | Produção | O que entra aqui |
|---|---|---|---|
| 1 | até 07/12/2026 | 14/12/2026 | schema PL 010i e UB16a-10 |
| 2 | 22/02/2027 | 22/03/2027 | I07-10/20/30, UB16a-20/30, UB16b-10, UB16c-10, UB56a-10/20, UB118a-20/30/40 |
| 3 | 29/03/2027 | 26/04/2027 | VB01-05, W60-05, I17c-10, UB12-05, UB122-20/30/40 |

A v1.61 (imediata) altera N11-10, que está aqui, e W11-10, que está nos totais (`app.nfe.totais`, exceção do `nDPI`). A
exceção 4 da W16-10, sobre o mesmo `vII`, está riscada na v1.62. A v1.62 (imediata) não muda as datas das etapas. A data
comparada é a da emissão (`dhEmi`) em Brasília: antes da data a regra não recusa, a partir dela recusa. Homologação e
simulação usam a data de teste (a simulação responde como homologação, `app.core.ambiente`); produção usa a de produção.

As regras que saem das tabelas de CST, de `cClassTrib` e de crédito presumido (UB13-10 a UB14-60, indicadores, alíquota
do ano, monofásico, UB120-20, UB122-10/12, UB122a-10/20) estão em `app.rtc.nfe`.

Fora daqui, porque dependem da tabela de combustíveis do IBS e da CBS, ainda não publicada, ou de grupo que o pedido não
monta (`finNFe` 5/6, `gPagAntecipado`, `emit/dest` adicionais): UB62-10, UB89b-10, UB99b-10,
B25.1-30, C24 a C27, E22, E23, VD01 a VD03, UB116-40, UB118a-10. A lista nomeada está em
`docs/REFERENCIAS.md` (NT 2025.002 v1.62). As de combustível (LA01-30, N12-110 e as contas do `gIBSCBSMono`) estão em
`app.contrato_v2.regras_combustivel`; as do `DFeReferenciado` (VC01 a VC04), em `app.contrato_v2.regras_dfe_item`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.core.ambiente import ambiente_do_contrato_v2
from app.core.catalogo_erros import CodigoErro
from app.db.models.enums import AmbienteFiscal
from app.nfe.base import digito_verificador
from app.nfe.totais import caminho, grupo_unico

Arvore = Mapping[str, object]
Registrar = Callable[..., None]
NT = "NT 2025.002-RTC v1.62"


@dataclass(frozen=True, slots=True)
class Etapa:
    nome: str
    homologacao: date
    producao: date

    def vigente(self, data_emissao: date, ambiente: str) -> bool:
        homologacao = ambiente_do_contrato_v2(ambiente) is AmbienteFiscal.HOMOLOGACAO
        inicio = self.homologacao if homologacao else self.producao
        return data_emissao >= inicio


#: Cronograma da v1.60 (NT 2025.002-RTC v1.62, página 6/7).
ETAPA_2 = Etapa("etapa 2 da v1.60", homologacao=date(2027, 2, 22), producao=date(2027, 3, 22))
ETAPA_3 = Etapa("etapa 3 da v1.60", homologacao=date(2027, 3, 29), producao=date(2027, 4, 26))

#: UB16a: `gRedBC` só nas vendas e revendas de bens de capital usados (arts. 406 e 407 da LC 214/25).
BENS_DE_CAPITAL = frozenset({"2", "3"})
#: UB122-20/30: crédito presumido 03 (aquisição para reciclagem) só com o cClassTrib 410016 (resíduos).
CCRED_RECICLAGEM = "03"
CCLASS_RESIDUOS = "410016"
#: UB118a-30: data mínima da perda.
PERDA_MINIMA = date(2027, 1, 1)


@dataclass(frozen=True, slots=True)
class ContextoRtc:
    modelo: str
    crt: str
    fin_nfe: str
    det: Sequence[Arvore]
    data_emissao: date
    #: `homologacao`, `producao` ou `simulacao` (como o pedido v2).
    ambiente: str
    #: `vNFTot` no XML (o zero informado sem nenhum `vItem` não vira tag, e a nota segue sem ele).
    vnftot_informado: bool


def _regra(
    registrar: Registrar,
    regra: str,
    *,
    tag: str,
    recebido: object,
    item: int | None = None,
    esperado: object = "ausente",
) -> None:
    detalhe: dict[str, object] = {
        "tag": tag,
        "regra": regra,
        "esperado": esperado,
        "recebido": recebido,
    }
    if item is not None:
        detalhe = {"item": item, **detalhe}
    registrar(CodigoErro.REGRA_LEIAUTE, **detalhe)


def _texto(valor: object) -> str:
    return "" if valor is None else str(valor)


def _vigencia(etapa: Etapa) -> str:
    return f"{etapa.nome}, produção {etapa.producao:%d/%m/%Y}"


def ndpi_valido(ndpi: str) -> bool:
    """I07-20: DV do nDPI (AAAANNNNNNNNNND) em módulo 11, o mesmo da chave de acesso (MOC, seção 2.2.6.2)."""
    return (
        len(ndpi) == 15
        and (ndpi.isascii() and ndpi.isdigit())
        and digito_verificador(ndpi[:14]) == ndpi[14]
    )


def _datas_da_perda(ctx: ContextoRtc, n: int, perda: str, registrar: Registrar) -> None:
    try:
        quando = date.fromisoformat(perda)
    except ValueError:
        return  # data inexistente (2027-02-30): o XSD (`TDataRTC`) já recusou com o caminho da tag
    if quando < PERDA_MINIMA:
        _regra(
            registrar,
            f"{NT}, UB118a-30 (1320): data da perda anterior a 2027-01-01 ({_vigencia(ETAPA_2)})",
            item=n,
            tag="IBSCBS/gEstornoCred/dPerda",
            recebido=perda,
            esperado=f">= {PERDA_MINIMA.isoformat()}",
        )
    if quando > ctx.data_emissao:
        _regra(
            registrar,
            f"{NT}, UB118a-40 (1321): data da perda posterior à data de emissão ({_vigencia(ETAPA_2)})",
            item=n,
            tag="IBSCBS/gEstornoCred/dPerda",
            recebido=perda,
            esperado=f"<= {ctx.data_emissao.isoformat()}",
        )


def _item_ibscbs(ctx: ContextoRtc, n: int, det: Arvore, registrar: Registrar) -> None:
    ibscbs = caminho(det, "imposto", "IBSCBS")
    usado = _texto(caminho(det, "prod", "indBemMovelUsado"))
    g_ibscbs = caminho(ibscbs, "gIBSCBS")
    red_bc = caminho(g_ibscbs, "gRedBC")
    etapa2 = ETAPA_2.vigente(ctx.data_emissao, ctx.ambiente)
    etapa3 = ETAPA_3.vigente(ctx.data_emissao, ctx.ambiente)
    if red_bc is not None and usado not in BENS_DE_CAPITAL:
        _regra(
            registrar,
            f"{NT}, UB16a-10 (1308): gRedBC só com indBemMovelUsado 2 ou 3 (etapa 1, produção 14/12/2026)",
            item=n,
            tag="IBSCBS/gIBSCBS/gRedBC",
            recebido=usado or None,
            esperado=sorted(BENS_DE_CAPITAL),
        )
    if etapa2 and g_ibscbs is not None and usado in BENS_DE_CAPITAL and red_bc is None:
        _regra(
            registrar,
            f"{NT}, UB16a-20 (1309): bem de capital usado sem gRedBC ({_vigencia(ETAPA_2)})",
            item=n,
            tag="IBSCBS/gIBSCBS/gRedBC",
            recebido=None,
            esperado="informado",
        )
    if etapa2 and isinstance(red_bc, Mapping):
        if not red_bc:
            _regra(
                registrar,
                f"{NT}, UB16a-30 (1310): gRedBC sem vRedBCIBS e sem vRedBCCBS ({_vigencia(ETAPA_2)})",
                item=n,
                tag="IBSCBS/gIBSCBS/gRedBC",
                recebido="vazio",
                esperado="vRedBCIBS ou vRedBCCBS",
            )
        base = caminho(g_ibscbs, "vBC")
        for campo, codigo in (("vRedBCIBS", "UB16b-10 (1311)"), ("vRedBCCBS", "UB16c-10 (1312)")):
            reducao = red_bc.get(campo)
            if isinstance(reducao, Decimal) and isinstance(base, Decimal) and reducao > base:
                _regra(
                    registrar,
                    f"{NT}, {codigo}: {campo} maior que a base do IBS/CBS ({_vigencia(ETAPA_2)})",
                    item=n,
                    tag=f"IBSCBS/gIBSCBS/gRedBC/{campo}",
                    recebido=str(reducao),
                    esperado=f"<= {base}",
                )
    transicao = caminho(g_ibscbs, "gCBS", "indTransicao408")
    if etapa2 and transicao is not None:
        if ctx.modelo == "65":
            _regra(
                registrar,
                f"{NT}, UB56a-10 (1315): indTransicao408 na NFC-e ({_vigencia(ETAPA_2)})",
                item=n,
                tag="IBSCBS/gIBSCBS/gCBS/indTransicao408",
                recebido=transicao,
            )
        if ctx.fin_nfe not in {"1", "2"}:
            _regra(
                registrar,
                f"{NT}, UB56a-20 (1316): indTransicao408 só na NF-e normal ou complementar ({_vigencia(ETAPA_2)})",
                item=n,
                tag="IBSCBS/gIBSCBS/gCBS/indTransicao408",
                recebido=ctx.fin_nfe,
                esperado=["1", "2"],
            )
    perda = _texto(caminho(ibscbs, "gEstornoCred", "dPerda"))
    if etapa2 and perda:
        # O pedido v2 não monta nota de débito (finNFe=6): tpNFDebito nunca é 07, então dPerda é indevida.
        _regra(
            registrar,
            f"{NT}, UB118a-20 (1319): dPerda só na nota de débito tpNFDebito=07 ({_vigencia(ETAPA_2)})",
            item=n,
            tag="IBSCBS/gEstornoCred/dPerda",
            recebido=perda,
        )
        _datas_da_perda(ctx, n, perda, registrar)
    if not etapa3:
        return
    if g_ibscbs is not None and caminho(det, "vItem") is None:
        _regra(
            registrar,
            f"{NT}, VB01-05 (1137): item com gIBSCBS sem vItem ({_vigencia(ETAPA_3)})",
            item=n,
            tag="vItem",
            recebido=None,
            esperado="informado",
        )
    if ibscbs is not None and ctx.fin_nfe == "3":
        _regra(
            registrar,
            f"{NT}, UB12-05 (1307): grupo IBSCBS na NF-e de ajuste ({_vigencia(ETAPA_3)})",
            item=n,
            tag="IBSCBS",
            recebido="finNFe=3",
        )
    c_cred = _texto(caminho(ibscbs, "gCredPresOper", "cCredPres"))
    c_class = _texto(caminho(ibscbs, "cClassTrib"))
    if c_cred and (c_cred == CCRED_RECICLAGEM) != (c_class == CCLASS_RESIDUOS):
        codigo = "UB122-20" if c_cred == CCRED_RECICLAGEM else "UB122-30"
        _regra(
            registrar,
            f"{NT}, {codigo} (1322): cCredPres 03 só com cClassTrib 410016 e vice-versa ({_vigencia(ETAPA_3)})",
            item=n,
            tag="IBSCBS/cClassTrib",
            recebido=c_class,
            esperado=f"cCredPres {CCRED_RECICLAGEM} <-> cClassTrib {CCLASS_RESIDUOS}",
        )
    if c_cred == "04" and usado != "1":
        _regra(
            registrar,
            f"{NT}, UB122-40 (1323): cCredPres 04 exige indBemMovelUsado=1 ({_vigencia(ETAPA_3)})",
            item=n,
            tag="prod/indBemMovelUsado",
            recebido=usado or None,
            esperado="1",
        )


def _item_produto(ctx: ContextoRtc, n: int, det: Arvore, registrar: Registrar) -> None:
    ndpi = _texto(caminho(det, "prod", "nDPI"))
    if ndpi and ETAPA_2.vigente(ctx.data_emissao, ctx.ambiente):
        if ctx.modelo == "65":
            _regra(
                registrar,
                f"{NT}, I07-10 (1303): nDPI na NFC-e ({_vigencia(ETAPA_2)})",
                item=n,
                tag="prod/nDPI",
                recebido=ndpi,
            )
        if not ndpi_valido(ndpi):
            _regra(
                registrar,
                f"{NT}, I07-20 (1304): dígito verificador do nDPI inválido ({_vigencia(ETAPA_2)})",
                item=n,
                tag="prod/nDPI",
                recebido=ndpi,
                esperado=f"DV {digito_verificador(ndpi[:14])} (módulo 11)",
            )
        if caminho(det, "imposto", "II") is None:
            _regra(
                registrar,
                f"{NT}, I07-30 (1305): nDPI sem grupo do Imposto de Importação ({_vigencia(ETAPA_2)})",
                item=n,
                tag="imposto/II",
                recebido=None,
                esperado="informado",
            )
    usado = caminho(det, "prod", "indBemMovelUsado")
    if usado is not None and ctx.modelo == "65" and ETAPA_3.vigente(ctx.data_emissao, ctx.ambiente):
        _regra(
            registrar,
            f"{NT}, I17c-10 (1306): indBemMovelUsado na NFC-e ({_vigencia(ETAPA_3)})",
            item=n,
            tag="prod/indBemMovelUsado",
            recebido=usado,
        )
    icms = grupo_unico(caminho(det, "imposto"), "ICMS")
    if (
        icms is not None
        and "vICMSPrevisto" not in icms  # o grupo NB01 não tem origem
        and ctx.crt != "4"
        and ctx.fin_nfe not in {"5", "6"}
        and "orig" not in icms
    ):
        _regra(
            registrar,
            f"{NT}, N11-10 (966): origem da mercadoria obrigatória quando o CRT não é 4 (alterada na v1.61)",
            item=n,
            tag="ICMS/orig",
            recebido=None,
            esperado="informado",
        )


def conferir(ctx: ContextoRtc, registrar: Registrar) -> None:
    """Aplica as regras vigentes na data de emissão; cada divergência vai para `registrar(codigo, **detalhe)`."""
    for n, det in enumerate(ctx.det, start=1):
        _item_produto(ctx, n, det, registrar)
        _item_ibscbs(ctx, n, det, registrar)
    tem_ibscbs = any(caminho(det, "imposto", "IBSCBS") is not None for det in ctx.det)
    if tem_ibscbs and not ctx.vnftot_informado and ETAPA_3.vigente(ctx.data_emissao, ctx.ambiente):
        _regra(
            registrar,
            f"{NT}, W60-05 (1004): IBSCBSTot sem vNFTot ({_vigencia(ETAPA_3)})",
            tag="total/vNFTot",
            recebido=None,
            esperado="informado",
        )


__all__ = ["ETAPA_2", "ETAPA_3", "ContextoRtc", "Etapa", "conferir", "ndpi_valido"]
