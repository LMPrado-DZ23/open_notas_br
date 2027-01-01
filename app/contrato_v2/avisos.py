"""Avisos da emissão da NF-e e da NFC-e: o documento foi aceito, mas a norma pede algo que nenhuma validação cobra na data.

Aviso não muda o documento nem o desfecho. O do total sai do XML gravado (`app.tributario.aviso_total_dfe`); os outros são
função do pedido e da data de emissão, que na nota gravada é a dela. Por isso a repetição da mesma referência devolve os
mesmos avisos sem que nada precise ser guardado; o da nota referenciada é a exceção, porque segue o estado dela
(`app.contrato_v2.referencias`). Os do IBS e da CBS só saem na nota emitida desde 2027; os outros, em
qualquer data.

Os alertas da SEFAZ (NT 2026.002 v1.11, §2) entram na mesma lista: os da autorização saem do `nfeProc` gravado, e os da
rejeição, do registro dela.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Final

from pydantic import Field

from app.contrato_v2.grupos import IbsCbsIn
from app.contrato_v2.pedido import ItemV2In, PedidoV2In, data_emissao, id_dest_efetivo
from app.contrato_v2.regras import (
    CENTAVO,
    CFOP_MEI_NFCE,
    CFOP_MEI_REMESSA_DA_UF,
    CST_MONOFASICO,
    MOC,
    NT_MEI,
    NT_NAO_CONTRIBUINTE,
    NT_TIPO_2,
)
from app.contrato_v2.regras_combustivel import NT_MONOFASICO
from app.contrato_v2.regras_complementos import NT_AGRO, recopi_valido
from app.contrato_v2.regras_dfe_item import emitente_de_fora
from app.contrato_v2.regras_rtc import ETAPA_2, ETAPA_3, NT
from app.contrato_v2.tipos import produto_confere
from app.core.fiscal import FUSO_BRASILIA
from app.nfe.totais import caminho
from app.nfe.veredito import Alerta, alertas_do_xml
from app.nfe.vigencias import VIRADA
from app.rtc.regras import CompraGov, aliquotas_do_art_473, parcelas
from app.rtc.simples_nfe import NT_SIMPLES, informa_ativ_sn
from app.tax import cfop
from app.tax.tabelas_nfe import combustivel_monofasico
from app.tributario.aviso_total_dfe import AvisoOut, ressalva_do_vnftot
from notasbr.cadastros import cnpj_valido, cpf_valido

NT_PROCESSO = "NT 2021.004 v1.35"


class AvisoV2Out(AvisoOut):
    item: int | None = Field(default=None, description="item da nota; `null` quando é do documento")
    tag: str = Field(description="campo do leiaute de que o aviso fala")
    regra: str = Field(description="norma que pede o campo; o mesmo texto de `fonte`")
    obrigatorio_desde: date | None = Field(
        default=None,
        description="data em que a produção passa a recusar a falta; `null` sem data publicada",
    )
    obrigatorio_desde_homologacao: date | None = None


def _da_etapa_3(
    codigo: str, tag: str, regra: str, item: int | None, *, emissao: date
) -> AvisoV2Out:
    return AvisoV2Out(
        codigo=codigo,
        item=item,
        tag=tag,
        regra=f"{NT}, {regra}",
        fonte=f"{NT}, {regra}",
        mensagem=(
            f"{tag} não informado: a nota é aceita até a véspera de {ETAPA_3.producao:%d/%m/%Y} em produção "
            f"({ETAPA_3.homologacao:%d/%m/%Y} em homologação); depois disso é recusada{ressalva_do_vnftot(emissao)}"
        ),
        obrigatorio_desde=ETAPA_3.producao,
        obrigatorio_desde_homologacao=ETAPA_3.homologacao,
    )


#: tpEnteGov -> comprador e inciso do art. 473, § 1º, da LC 214/2025.
_COMPRADOR = {
    "1": ("da União", "I"),
    "2": ("de Estado", "II"),
    "3": ("do Distrito Federal", "IV"),
    "4": ("de Município", "III"),
}
_TRIBUTO = {
    "UF": ("o IBS estadual", "zerado", "gIBSUF/pIBSUF"),
    "Mun": ("o IBS municipal", "zerado", "gIBSMun/pIBSMun"),
    "CBS": ("a CBS", "zerada", "gCBS/pCBS"),
}


def _percentual(ppm: int) -> str:
    return f"{(Decimal(ppm) / 10_000).normalize():f}%".replace(".", ",")


def _fora_do_art_473(
    ibscbs: IbsCbsIn, compra: CompraGov, item: int, *, emissao: date
) -> list[AvisoV2Out]:
    """Alíquota contrária ao art. 473 que a NT não recusa: até a etapa 3 a UB18-20 e a UB37-20 não valem, e desde 2029
    não há regra para a compra governamental."""
    g = ibscbs.gIBSCBS
    if g is None:
        return []
    devidas = aliquotas_do_art_473(compra, emissao.year)
    if not devidas:
        return []
    comprador, inciso = _COMPRADOR[compra.tpEnteGov]
    fonte = f"LC 214/2025, art. 473, § 1º, {inciso}, e art. 372"
    recusa = ETAPA_3 if emissao < ETAPA_3.producao else None
    avisos: list[AvisoV2Out] = []
    for ente, _grupo, aliquota, _valor in parcelas(g):
        devida = devidas.get(ente)
        # Na tributação regular a alíquota da operação é zero também para o comprador (UB18-20 e UB37-20, exceção 1).
        if devida is None or aliquota == devida or (aliquota == 0 and g.gTribRegular is not None):
            continue
        tributo, zerado, tag = _TRIBUTO[ente]
        certo = (
            f"ser {_percentual(devida)}, a soma das alíquotas do IBS"
            if devida
            else f"estar {zerado}"
        )
        avisos.append(
            AvisoV2Out(
                codigo="COMPRA_GOV_FORA_DO_ART_473",
                item=item,
                tag=f"imposto/IBSCBS/gIBSCBS/{tag}",
                regra=fonte,
                fonte=fonte,
                mensagem=(
                    f"compra {comprador} (tpEnteGov {compra.tpEnteGov}): {tributo} deveria {certo}, e a nota traz "
                    f"{_percentual(aliquota)}. Nenhuma regra de validação recusa esta nota na data dela; confira a "
                    "alíquota, a não ser que a compra seja presencial e dispensada de licitação (art. 473, § 2º)"
                ),
                obrigatorio_desde=recusa and recusa.producao,
                obrigatorio_desde_homologacao=recusa and recusa.homologacao,
            )
        )
    return avisos


def _aviso(codigo: str, tag: str, fonte: str, mensagem: str, item: int | None = None) -> AvisoV2Out:
    return AvisoV2Out(
        codigo=codigo, item=item, tag=tag, regra=fonte, fonte=fonte, mensagem=mensagem
    )


#: `tpImp` da NF-e que o PDF daqui não imprime como pedido.
_IMPRESSO = {
    "0": "0 (sem DANFE) e o PDF continua disponível",
    "1": "1 (retrato) e o PDF no formato a4 sai em paisagem",
    "3": "3 (simplificado) e o PDF padrão é o a4: peça formato=simplificado",
    "6": "6 (Simplificado Tipo 2) e esse impresso ainda não existe aqui: o PDF sai no formato a4 ou simplificado",
}
#: W16-30 (780): valor padrão, em centavos; a UF pode ter outro, que nenhuma fonte versionada lista.
_LIMITE_DO_VAREJO = 20_000_000
#: B10-20 e B10-30 (504 e 505): dias aceitos entre a autorização e a saída, para mais ou para menos.
_PRAZO_DA_SAIDA = timedelta(days=30)


def _da_saida(pedido: PedidoV2In) -> list[AvisoV2Out]:
    """504, 505 e 506 são facultativas, a critério da UF: não recusam o pedido."""
    if pedido.dhSaiEnt is None:
        return []
    emissao = pedido.dhEmi or datetime.now(FUSO_BRASILIA)
    if pedido.tpNF == "1" and pedido.dhSaiEnt < emissao:
        regra, problema = "B10-40 (506)", "a saída é anterior à emissão"
    elif abs(pedido.dhSaiEnt - emissao) > _PRAZO_DA_SAIDA:
        regra, problema = "B10-20/B10-30 (504/505)", "a data está a mais de 30 dias da emissão"
    else:
        return []
    return [
        _aviso(
            "DHSAIENT_FORA_DO_ACEITO",
            "ide/dhSaiEnt",
            f"{MOC}, {regra}",
            f"{problema}: a SEFAZ da UF do emitente pode recusar a nota (regra facultativa)",
        )
    ]


def _do_limite_do_varejo(pedido: PedidoV2In) -> list[AvisoV2Out]:
    """Só a NFC-e e a NF-e com `tpImp` 6 levam `nfce` ou esse tipo; recusar exigiria o limite de cada UF."""
    varejo = pedido.nfce is not None or pedido.tpImp == "6"
    if not varejo or pedido.total.vNF_cents <= _LIMITE_DO_VAREJO:
        return []
    return [
        _aviso(
            "LIMITE_DO_VAREJO",
            "total/vNF",
            f"{NT_TIPO_2}, W16-30 (780)",
            "total acima de R$ 200.000,00, o limite padrão da NFC-e e da NF-e com tpImp 6: a UF pode ter outro, e a "
            "SEFAZ pode rejeitar a nota (780)",
        )
    ]


def _da_unidade_tributavel(pedido: PedidoV2In, item: ItemV2In) -> list[tuple[str, str, str, str]]:
    """I11-20 (630), facultativa e só na NF-e normal; o produto é arredondado e a folga é de 0,01 (nota *4 do Anexo I),
    pela mesma conta do `vProd` comercial (`produto_confere`)."""
    if pedido.finNFe != "1" or item.qTrib_dec is None or item.vUnTrib_dec is None:
        return []
    produto = Decimal(item.qTrib_dec) * Decimal(item.vUnTrib_dec)
    calculado = produto.quantize(CENTAVO, rounding=ROUND_HALF_EVEN)
    if produto_confere(item.vProd_cents, produto * 100):
        return []
    return [
        (
            "UNIDADE_TRIBUTAVEL_DIVERGENTE",
            "prod/vUnTrib",
            f"{MOC}, I11-20 (630)",
            f"vUnTrib x qTrib dá {calculado}, diferente do vProd: a SEFAZ da UF pode recusar a nota (regra facultativa)",
        )
    ]


#: LC03: tipos de identificação que dispensam o código.
_SEM_CODIGO_DO_PRODUTO = frozenset({"91", "99"})
#: LC02: telefone celular inteligente, sempre identificado pelo IMEI.
_NCM_SMARTPHONE = "85171300"


def _da_identificacao(item: ItemV2In) -> list[tuple[str, str, str, str]]:
    """O leiaute descreve estas condições sem regra de validação, e o XSD aceita a falta delas."""
    grupo = item.identProd
    tipo = grupo.tpIdentProd if grupo is not None else None
    achados = []
    if grupo and tipo and tipo not in _SEM_CODIGO_DO_PRODUTO and grupo.cIdentProd is None:
        achados.append(
            ("cIdentProd", "LC03", "tpIdentProd diferente de 91 e 99 pede ao menos um cIdentProd")
        )
    if item.NCM == _NCM_SMARTPHONE and tipo != "04":
        achados.append(
            ("tpIdentProd", "LC02", f"o NCM {_NCM_SMARTPHONE} é identificado pelo IMEI (tipo 04)")
        )
    return [
        ("IDENTPROD_FORA_DO_LEIAUTE", f"prod/identProd/{tag}", f"{NT}, {regra}", mensagem)
        for tag, regra, mensagem in achados
    ]


#: LA11-10: os produtos vendidos na bomba.
_ANP_NA_BOMBA = frozenset(
    {
        "810101002", "810101001", "220101005", "220101006", "320103001", "320102002", "320102001", "320102003",
        "820101033", "820101034", "420106001", "820101011", "820101003", "820101013", "820101012", "420106002",
        "420301004",
    }
)  # fmt: skip
#: Óleo diesel e biodiesel: o valor retido anteriormente soma parcelas de alíquotas diferentes (NT 2023.001, 2.6.7).
_ANP_DO_DIESEL = ("420", "820")


def _do_combustivel(pedido: PedidoV2In, item: ItemV2In) -> list[tuple[str, str, str, str]]:
    """As facultativas do grupo LA e as contas do ICMS monofásico que a NT 2023.001 deixou de recusar."""
    if item.comb is None:
        if cfop.indicador(item.CFOP, "indComb") not in {1, 2}:
            return []
        return [
            (
                "CFOP_DE_COMBUSTIVEL_SEM_COMB",
                "prod/comb",
                f"{MOC}, LA01-20 (660)",
                f"o CFOP {item.CFOP} é de combustível ou lubrificante e pede o grupo comb: a SEFAZ da UF pode recusar a "
                "nota (regra facultativa)",
            )
        ]
    codigo = item.comb.cProdANP
    achados: list[tuple[str, str, str, str]] = []
    varejo = pedido.nfce is not None or pedido.tpImp == "6"
    if varejo and item.comb.encerrante is None and codigo in _ANP_NA_BOMBA:
        achados.append(
            (
                "COMBUSTIVEL_SEM_ENCERRANTE",
                "prod/comb/encerrante",
                f"{NT_TIPO_2}, LA11-10 (378)",
                "venda de combustível na bomba sem o encerrante: a SEFAZ da UF pode recusar a nota (regra facultativa)",
            )
        )
    tabela = combustivel_monofasico(codigo, data_emissao(pedido))
    icms = item.ICMS
    if tabela is None or icms is None:
        return achados
    for campo in ("adRemICMS", "adRemICMSReten", "adRemICMSDif", "adRemICMSRet"):
        aliquota = getattr(icms, f"{campo}_dec")
        # Com `pRedAdRem`, a alíquota da nota é a reduzida.
        if aliquota is None or icms.pRedAdRem_ppm or Decimal(aliquota) == tabela.adRemICMS:
            continue
        achados.append(
            (
                "ALIQUOTA_MONOFASICA_DIFERENTE",
                f"imposto/ICMS/{campo}",
                f"{NT_MONOFASICO} e Tabela de Combustíveis Sujeitos à Tributação Monofásica do ICMS",
                f"{campo} {aliquota}, e a tabela traz {tabela.adRemICMS} por {tabela.uTrib} na data da emissão: confira, a "
                "não ser que o imposto tenha sido retido em outra vigência. Nenhuma regra de validação recusa a nota",
            )
        )
    retido = (icms.qBCMonoRet_dec, icms.adRemICMSRet_dec, icms.vICMSMonoRet_cents)
    if None not in retido and not codigo.startswith(_ANP_DO_DIESEL):
        quantidade, aliquota, valor = (Decimal(str(parte)) for parte in retido)
        calculado = (quantidade * aliquota).quantize(CENTAVO, rounding=ROUND_HALF_EVEN)
        if abs(valor.scaleb(-2) - calculado) > CENTAVO:
            achados.append(
                (
                    "ICMS_RETIDO_DIVERGENTE",
                    "imposto/ICMS/vICMSMonoRet",
                    f"{NT_MONOFASICO}, N45",
                    f"qBCMonoRet x adRemICMSRet dá {calculado}, diferente do vICMSMonoRet: confira o valor. Nenhuma regra "
                    "de validação recusa a nota",
                )
            )
    return achados


def _do_ibs_e_da_cbs_monofasicos(item: ItemV2In) -> list[tuple[str, str, str, str]]:
    """Desde 2027: em 2026 a alíquota é a de teste da lei, e o valor não soma no `vItem`."""
    grupo = item.IBSCBS.gIBSCBSMono if item.IBSCBS is not None else None
    if grupo is None:
        return []
    mono = "imposto/IBSCBS/gIBSCBSMono"
    achados = [
        (
            "ALIQUOTA_IBS_CBS_SEM_TABELA",
            mono,
            f"{NT}, UB84",
            "a tabela oficial das alíquotas do IBS e da CBS dos combustíveis ainda não foi publicada: o motor confere a conta, mas "
            "não a alíquota nem o valor cobrado antes. Confira os dois",
        )
    ]
    for tributo, regra in (("IBS", "UB105a-10 (1070)"), ("CBS", "UB105b-10 (1071)")):
        partes = [
            caminho(grupo, f"g{tributo}Mono{modalidade}", subgrupo, f"v{tributo}Mono{sufixo}_cents")
            for modalidade in ("AdRem", "AdValorem")
            for subgrupo, sufixo in (("gMonoPadrao", ""), ("gMonoReten", "Reten"))
        ]
        calculado = sum(parte for parte in partes if isinstance(parte, int))
        campo = f"vTot{tributo}MonoItem"
        if abs(grupo[f"{campo}_cents"] - calculado) > 1:
            achados.append(
                (
                    "TOTAL_MONOFASICO_DIVERGENTE",
                    f"{mono}/{campo}",
                    f"{NT}, {regra}",
                    f"{campo} diferente de v{tributo}Mono + v{tributo}MonoReten ({calculado} centavos): confira o valor, que "
                    "soma no vItem. A SEFAZ ainda não aplica a regra",
                )
            )
    return achados


def _do_cst_no_simples(pedido: PedidoV2In, item: ItemV2In) -> list[tuple[str, str, str, str]]:
    cst = item.ICMS.CST if item.ICMS is not None else None
    # O MEI fora do exterior com CST comum já é recusado pela 782: o aviso ao lado da recusa a contradiria.
    recusado = pedido.emitente.crt == "4" and id_dest_efetivo(pedido) != "3"
    if pedido.emitente.crt not in {"1", "4"} or cst is None or cst in CST_MONOFASICO or recusado:
        return []
    return [
        (
            "CST_NO_SIMPLES_NACIONAL",
            "imposto/ICMS/CST",
            f"{MOC}, N12-20 (590; {NT_MEI})",
            f"emitente do Simples Nacional com o CST {cst} no lugar do CSOSN: a SEFAZ da UF pode recusar a nota (regra "
            "facultativa)",
        )
    ]


def _do_crt(pedido: PedidoV2In, item: ItemV2In) -> list[tuple[str, str, str, str]]:
    """591, facultativa, e a 337 do MEI no CST monofásico, que a nota técnica não dispensa nem cita."""
    achados = []
    crt = pedido.emitente.crt
    if item.ICMS is not None and crt not in {"1", "4"} and item.ICMS.CSOSN is not None:
        achados.append(
            (
                "CSOSN_FORA_DO_SIMPLES",
                "imposto/ICMS/CSOSN",
                f"{MOC}, N12a-10 (591; {NT_MEI})",
                f"emitente com CRT {crt} informa CSOSN no lugar do CST: a SEFAZ da UF pode recusar a nota (regra "
                "facultativa)",
            )
        )
    do_varejo = pedido.nfce is not None
    if (
        do_varejo
        and crt == "4"
        and id_dest_efetivo(pedido) != "3"
        and item.ICMS is not None
        and item.ICMS.CST in CST_MONOFASICO
        and item.CFOP not in CFOP_MEI_NFCE
    ):
        achados.append(
            (
                "MEI_CFOP_NA_NFCE",
                "prod/CFOP",
                f"{MOC}, N12a-91 (337; {NT_MEI})",
                f"NFC-e de MEI com o CFOP {item.CFOP}: a regra só aceita o 5102 e a SEFAZ pode recusar a nota",
            )
        )
    return achados


def _do_csosn_900_do_mei(pedido: PedidoV2In, item: ItemV2In) -> list[tuple[str, str, str, str]]:
    """Exceção 4 da N12a-70 (600): só onde a UF a adota."""
    da_nfe = pedido.nfce is None or pedido.tpImp == "6"
    csosn = item.ICMS.CSOSN if item.ICMS is not None else None
    nao_contribuinte = pedido.destinatario is not None and pedido.destinatario.indIEDest == "9"
    if not (
        da_nfe
        and nao_contribuinte
        and pedido.tpNF == "1"
        and pedido.emitente.crt == "4"
        and csosn == "900"
        and item.CFOP in CFOP_MEI_REMESSA_DA_UF
    ):
        return []
    return [
        (
            "CSOSN_900_DO_MEI",
            "imposto/ICMS/CSOSN",
            f"{MOC}, N12a-70 (600; {NT_NAO_CONTRIBUINTE}), exceção 4",
            "remessa do MEI a não contribuinte com CSOSN 900: a exceção vale a critério da UF; onde ela não é adotada, "
            "a SEFAZ recusa a nota",
        )
    ]


def _dos_itens(pedido: PedidoV2In) -> list[AvisoV2Out]:
    emissao = data_emissao(pedido)
    avisos: list[AvisoV2Out] = []
    for n, item in enumerate(pedido.itens, start=1):
        achados = [
            (
                "GTIN_14_COM_ZERO_A_FRENTE",
                f"prod/{tag}",
                "Tabela Prefixo GS1 do Portal da NF-e, validação do GTIN",
                "o GTIN de 14 dígitos não começa com zero: confira se o produto tem GTIN de 8, 12 ou 13 dígitos",
            )
            for tag, codigo in (("cEAN", item.cEAN), ("cEANTrib", item.cEANTrib))
            if codigo is not None and len(codigo) == 14 and codigo.startswith("0")
        ]
        achados += _da_unidade_tributavel(pedido, item)
        if item.nRECOPI is not None and not recopi_valido(item.nRECOPI, emissao):
            achados.append(
                (
                    "RECOPI_INVALIDO",
                    "prod/nRECOPI",
                    f"{MOC}, LB01-30 (350)",
                    "nRECOPI fora da estrutura aaaammddHHMMSSffff com dois dígitos verificadores, de 2013 até o mês da "
                    "emissão: a SEFAZ da UF pode recusar a nota (regra facultativa)",
                )
            )
        achados += _da_identificacao(item)
        achados += _do_cst_no_simples(pedido, item)
        achados += _do_crt(pedido, item)
        achados += _do_csosn_900_do_mei(pedido, item)
        achados += _do_combustivel(pedido, item)
        if emissao >= VIRADA:
            achados += _do_ibs_e_da_cbs_monofasicos(item)
        avisos += [_aviso(*achado, n) for achado in achados]
    return avisos


def _dos_processos(pedido: PedidoV2In) -> list[AvisoV2Out]:
    return [
        _aviso(
            "TPATO_FORA_DA_SEFAZ",
            f"infAdic/procRef[{n}]/tpAto",
            f"{NT_PROCESSO}, Z13",
            "o leiaute reserva o tpAto ao processo da SEFAZ (indProc 0); nenhuma regra de validação recusa a nota",
        )
        for n, processo in enumerate(pedido.procRef or [], start=1)
        if processo.tpAto is not None and processo.indProc != "0"
    ]


#: Tabela de Padrões de Regime Especial do Portal da NF-e (F-PORTAL-NFE-REGIME-ESPECIAL): padrão do `nProc` por UF.
_REGIME_ESPECIAL = {"PR": ("NNNNN/AAAA", re.compile(r"[0-9]{1,5}/(?:20[0-9]{2}|19[89][0-9])"))}


def _do_regime_especial(pedido: PedidoV2In) -> list[AvisoV2Out]:
    if pedido.emitente.uf not in _REGIME_ESPECIAL:
        return []
    padrao, expressao = _REGIME_ESPECIAL[pedido.emitente.uf]
    return [
        _aviso(
            "REGIME_ESPECIAL_FORA_DO_PADRAO",
            f"infAdic/procRef[{n}]",
            f"{NT_PROCESSO}, Z13-10 (941)",
            f"nProc fora do padrão {padrao} do regime especial da UF: a SEFAZ pode recusar a nota (regra facultativa)",
        )
        for n, processo in enumerate(pedido.procRef or [], start=1)
        if processo.tpAto in {"08", "10"} and not expressao.fullmatch(processo.nProc)
    ]


#: Defensivo agrícola na ZF02-10 e na ZF02-20 (NT 2024.003 v1.10, p. 10 e 11); `x` da nota é qualquer algarismo.
_DEFENSIVO = re.compile(
    "3808(?:5200|592[0-9]|6[0-9]{3}|919[0-9]|9220|929[0-9]|93[235][0-9]|9920|999[0-9])"
)
#: Exceção 4 da ZF02-10: produtos biológicos e, no 3808.62.10, saneantes.
_SEM_RECEITUARIO = frozenset(
    {
        *(
            "38085929",
            "38086100",
            "38086210",
            "38086290",
            "38086990",
            "38089191",
            "38089192",
            "38089193",
        ),
        *(
            "38089194",
            "38089196",
            "38089197",
            "38089199",
            "38089294",
            "38089299",
            "38089329",
            "38089333",
        ),
        *("38089359", "38089991", "38089993", "38089995", "38089996", "38089999"),
    }
)
#: Exceções 2 e 3 da ZF02-10; a 1 (retorno) é o `indRetor` da tabela de CFOP.
_CFOP_SEM_RECEITUARIO = frozenset(
    {"5151", "5152", "5155", "5156", "6151", "6152", "6155", "6156", "5922", "6922"}
)
#: ZF05-10: finais de CFOP que dispensam a guia de trânsito animal.
_CFOP_SEM_GUIA = frozenset(
    {"105", "106", "111", "112", "113", "114", "115", "155", "156", "454", "907", "922", "949"}
)
#: Tabela 4.1 da nota: só estas UFs ativaram a ZF05-10, só para o gado bovino; nenhuma ativou a ZF05-20 (311).
_UF_EXIGE_GUIA_DO_GADO = frozenset({"BA", "GO", "MA", "MT"})
_GUIAS = (
    ("123", ("01", "0301"), "GUIA_ANIMAL_SEM_ANIMAL", "ZF05-14 (310)", "animal"),
    ("456", ("06", "07", "08", "12"), "GUIA_VEGETAL_SEM_VEGETAL", "ZF05-24 (312)", "vegetal"),
)


def _do_agropecuario(pedido: PedidoV2In) -> list[AvisoV2Out]:
    """Regras facultativas do grupo ZF, só do modelo 55."""
    if pedido.nfce is not None and pedido.tpImp != "6":
        return []
    grupo = pedido.agropecuario
    receituario = grupo is not None and bool(grupo.defensivo)
    guia = grupo.guiaTransito.tpGuia if grupo is not None and grupo.guiaTransito else ""
    avisos: list[AvisoV2Out] = []
    for n, item in enumerate(pedido.itens, start=1):
        if (
            not receituario
            and (pedido.finNFe, pedido.indFinal) == ("1", "1")
            and _DEFENSIVO.fullmatch(item.NCM)
            and item.NCM not in _SEM_RECEITUARIO
            and item.CFOP not in _CFOP_SEM_RECEITUARIO
            and cfop.indicador(item.CFOP, "indRetor") != 1
        ):
            avisos.append(
                _aviso(
                    "DEFENSIVO_SEM_RECEITUARIO",
                    "agropecuario/defensivo",
                    f"{NT_AGRO}, ZF02-10 (835)",
                    "defensivo agrícola vendido a consumidor final sem o receituário: a SEFAZ da UF pode recusar a nota "
                    "(regra facultativa)",
                    n,
                )
            )
        if (
            guia not in {"1", "2", "3"}
            and pedido.finNFe == "1"
            and pedido.emitente.uf in _UF_EXIGE_GUIA_DO_GADO
            and item.NCM.startswith("0102")
            and item.CFOP[1:] not in _CFOP_SEM_GUIA
        ):
            avisos.append(
                _aviso(
                    "ANIMAL_SEM_GUIA",
                    "agropecuario/guiaTransito",
                    f"{NT_AGRO}, ZF05-10 (836) e tabela 4.1",
                    f"gado bovino sem guia de trânsito animal (tpGuia 1, 2 ou 3): a nota técnica lista {pedido.emitente.uf} "
                    "entre as UFs que recusam",
                    n,
                )
            )
    if receituario and not any(_DEFENSIVO.fullmatch(i.NCM) for i in pedido.itens):
        avisos.append(
            _aviso(
                "RECEITUARIO_SEM_DEFENSIVO",
                "agropecuario/defensivo",
                f"{NT_AGRO}, ZF02-20 (309)",
                "receituário informado sem nenhum item de defensivo agrícola: a SEFAZ da UF pode recusar a nota (regra "
                "facultativa)",
            )
        )
    avisos += [
        _aviso(
            codigo,
            "agropecuario/guiaTransito",
            f"{NT_AGRO}, {regra}",
            f"guia de trânsito {nome} sem nenhum produto {nome}: a SEFAZ da UF pode recusar a nota (regra facultativa)",
        )
        for tipos, ncms, codigo, regra, nome in _GUIAS
        if guia and guia in tipos and not any(i.NCM.startswith(ncms) for i in pedido.itens)
    ]
    return avisos


def _dos_complementos(pedido: PedidoV2In) -> list[AvisoV2Out]:
    avisos = _da_saida(pedido)
    if pedido.tpImp in _IMPRESSO:
        avisos.append(
            _aviso(
                "DANFE_DIFERE_DO_TPIMP",
                "ide/tpImp",
                f"{MOC}, B21",
                f"a nota leva tpImp {_IMPRESSO[pedido.tpImp]}",
            )
        )
    if pedido.emitente.IEST is not None and id_dest_efetivo(pedido) == "1":
        avisos.append(
            _aviso(
                "IEST_EM_OPERACAO_INTERNA",
                "emit/IEST",
                f"{MOC}, C18-14 (347)",
                "a IE do substituto tributário em operação interna só é aceita nas UFs que a admitem; nas outras a SEFAZ "
                "recusa a nota",
            )
        )
    if pedido.destinatario is None or pedido.destinatario.ISUF is None:
        avisos += [
            _aviso(
                "SUFRAMA_SEM_INSCRICAO",
                "dest/ISUF",
                f"{MOC}, N28-10 (625)",
                "desoneração do ICMS pela SUFRAMA (motDesICMS 7) sem a inscrição do destinatário: a SEFAZ da UF pode "
                "recusar a nota (regra facultativa)",
                n,
            )
            for n, item in enumerate(pedido.itens, start=1)
            if item.ICMS is not None and item.ICMS.motDesICMS == "7" and item.CFOP[0] not in "12"
        ]
    return [
        *avisos,
        *_do_limite_do_varejo(pedido),
        *_dos_itens(pedido),
        *_dos_processos(pedido),
        *_do_regime_especial(pedido),
        *_do_agropecuario(pedido),
    ]


def _da_entrega_e_da_compra(pedido: PedidoV2In) -> list[AvisoV2Out]:
    """G01-10 (670), de implementação futura; G02-10, G02a-10 (514 e 541) e ZB02-10 (359), facultativas."""
    avisos: list[AvisoV2Out] = []
    entrega = pedido.entrega
    if entrega is not None:
        if pedido.nfce is not None:
            avisos.append(
                _aviso(
                    "ENTREGA_NA_NFCE",
                    "entrega",
                    f"{NT_TIPO_2}, G01-10 (670)",
                    "local de entrega na NFC-e ou na NF-e com DANFE Simplificado Tipo 2: a regra que o recusa é de "
                    "implementação futura",
                )
            )
        for tag, documento, valido, codigo, regra in (
            ("CNPJ", entrega.CNPJ, cnpj_valido, "ENTREGA_CNPJ_INVALIDO", "G02-10 (514)"),
            ("CPF", entrega.CPF, cpf_valido, "ENTREGA_CPF_INVALIDO", "G02a-10 (541)"),
        ):
            # O CNPJ vazio só cabe no local de entrega do exterior.
            vazio_no_exterior = documento == "" and entrega.UF == "EX"
            if documento is not None and not vazio_no_exterior and not valido(documento):
                avisos.append(
                    _aviso(
                        codigo,
                        f"entrega/{tag}",
                        f"{MOC}, {regra}",
                        f"{tag} do local de entrega inválido: a SEFAZ da UF pode recusar a nota (regra facultativa)",
                    )
                )
    sem_empenho = pedido.compra is None or pedido.compra.xNEmp is None
    if sem_empenho and pedido.nfce is None:
        avisos += [
            _aviso(
                "ORGAO_PUBLICO_SEM_EMPENHO",
                "compra/xNEmp",
                f"{MOC}, ZB02-10 (359)",
                "venda a órgão da administração pública (motDesICMS 8) sem a nota de empenho: a SEFAZ da UF pode "
                "recusar a nota (regra facultativa)",
                n,
            )
            for n, item in enumerate(pedido.itens, start=1)
            if item.ICMS is not None and item.ICMS.motDesICMS == "8"
        ]
    return avisos


def _do_documento_no_item(pedido: PedidoV2In) -> list[AvisoV2Out]:
    """VC02-20 (1072) e VC03-20 (1048), de implementação futura, e a VC02-70 (1194) enquanto o `tpNF` da nota
    referenciada ainda decide se ela recusa."""
    emissao = data_emissao(pedido)
    so_a_saida = ETAPA_2.vigente(emissao, pedido.ambiente) and not ETAPA_3.vigente(
        emissao, pedido.ambiente
    )
    devolucao_de_saida = (pedido.finNFe, pedido.tpNF) == ("4", "1")
    destinatario = pedido.destinatario.documento if pedido.destinatario is not None else None
    vistos: set[tuple[str, str | None]] = set()
    avisos: list[AvisoV2Out] = []
    for n, item in enumerate(pedido.itens, start=1):
        for indice, ref in enumerate(item.DFeReferenciado or [], start=1):
            tag = f"det[{n}]/DFeReferenciado[{indice}]"
            if (ref.chaveAcesso, ref.nItem) in vistos:
                avisos.append(
                    _aviso(
                        "DFE_REFERENCIADO_DUPLICADO",
                        tag,
                        f"{NT}, VC02-20 (1072)",
                        "o mesmo documento e item referenciados mais de uma vez: a recusa é de implementação futura",
                        n,
                    )
                )
            vistos.add((ref.chaveAcesso, ref.nItem))
            if ref.nItem is None:
                avisos.append(
                    _aviso(
                        "DFE_REFERENCIADO_SEM_NITEM",
                        f"{tag}/nItem",
                        f"{NT}, VC03-20 (1048)",
                        "documento referenciado sem o nItem: a recusa é de implementação futura",
                        n,
                    )
                )
            if (
                so_a_saida
                and devolucao_de_saida
                and emitente_de_fora(ref.chaveAcesso, pedido.emitente.identificador, destinatario)
            ):
                avisos.append(
                    _aviso(
                        "DEVOLUCAO_EMITENTE_DIFERENTE",
                        f"{tag}/chaveAcesso",
                        f"{NT}, VC02-70 (1194)",
                        "a nota devolvida não é do destinatário nem do emitente: se ela for de saída, a SEFAZ recusa",
                        n,
                    )
                )
    return avisos


def avisos_do_pedido(pedido: PedidoV2In) -> list[AvisoV2Out]:
    """Avisos de um pedido **aceito** pela conferência (`app.contrato_v2.pedido.converter`)."""
    avisos = [
        *_dos_complementos(pedido),
        *_da_entrega_e_da_compra(pedido),
        *_do_documento_no_item(pedido),
    ]
    emissao = data_emissao(pedido)
    if emissao < VIRADA:
        return avisos
    simples = informa_ativ_sn(pedido.emitente.crt, pedido.emitente.tpRegimeIBSCBS)
    # Complementar e devolução seguem a nota de origem, e a NT as dispensa (UB18-20 e UB37-20, exceção 2).
    compra = (
        CompraGov(pedido.gCompraGov.tpEnteGov, pedido.gCompraGov.pRedutor_ppm)
        if pedido.gCompraGov is not None and pedido.finNFe not in {"2", "4"}
        else None
    )
    for n, item in enumerate(pedido.itens, start=1):
        if compra is not None and item.IBSCBS is not None:
            avisos += _fora_do_art_473(item.IBSCBS, compra, n, emissao=emissao)
        if simples and item.cAtivSN is None:
            avisos.append(
                AvisoV2Out(
                    codigo="CATIVSN_NAO_INFORMADO",
                    item=n,
                    tag="prod/cAtivSN",
                    regra=f"{NT_SIMPLES}, 2.2 (I17d)",
                    fonte=f"{NT_SIMPLES}, 2.2 (I17d)",
                    mensagem=(
                        "a norma manda informar o código de atividade do Simples em cada item desde 14/12/2026; "
                        "nenhuma regra de validação publicada recusa a falta"
                    ),
                )
            )
        # Na data da etapa 3 a falta já é recusada (VB01-05): o pedido aceito que chega aqui é anterior a ela.
        if item.IBSCBS is not None and item.IBSCBS.gIBSCBS is not None and item.vItem_cents is None:
            avisos.append(
                _da_etapa_3("VITEM_NAO_INFORMADO", "vItem", "VB01-05 (1137)", n, emissao=emissao)
            )
    # Com um `vItem`, o motor soma e escreve o `vNFTot`; sem nenhum, a nota sai sem ele (mesmo informado com zero).
    tem_v_item = any(i.vItem_cents is not None for i in pedido.itens)
    if any(i.IBSCBS is not None for i in pedido.itens) and not tem_v_item:
        avisos.append(
            _da_etapa_3(
                "VNFTOT_NAO_INFORMADO", "total/vNFTot", "W60-05 (1004)", None, emissao=emissao
            )
        )
    return avisos


#: Prefixo do `codigo` do aviso que traz um alerta da SEFAZ; o `cMsg`, quando veio, completa: `ALERTA_SEFAZ_172`.
CODIGO_ALERTA: Final = "ALERTA_SEFAZ"
FONTE_ALERTA: Final = "NT 2026.002 v1.11, §2.2 (p. 5) e §2.3, PR13 a PR15 (p. 6)"


def com_alertas(rejeicao: dict[str, Any], alertas: Sequence[Alerta]) -> dict[str, Any]:
    """A rejeição com os alertas que vieram com ela, para guardar no registro; sem alerta, a mesma de sempre."""
    if not alertas:
        return rejeicao
    return {**rejeicao, "alertas": [{"cMsg": a.codigo, "xMsg": a.mensagem} for a in alertas]}


def sem_alertas(rejeicao: dict[str, Any] | None) -> dict[str, Any] | None:
    """A rejeição como a resposta a mostra: os alertas guardados com ela saem em `avisos`."""
    return rejeicao and {campo: valor for campo, valor in rejeicao.items() if campo != "alertas"}


def avisos_da_sefaz(
    xml_autorizado: str | None, rejeicao: dict[str, Any] | None = None
) -> list[AvisoOut]:
    """Os alertas da SEFAZ, da autorização ou da rejeição, na ordem em que vieram. O texto é literal."""
    da_rejeicao = tuple(Alerta(a["cMsg"], a["xMsg"]) for a in (rejeicao or {}).get("alertas", ()))
    return [
        AvisoOut(
            codigo=f"{CODIGO_ALERTA}_{alerta.codigo}" if alerta.codigo else CODIGO_ALERTA,
            mensagem=alerta.mensagem,
            fonte=FONTE_ALERTA,
        )
        for alerta in alertas_do_xml(xml_autorizado) or da_rejeicao
    ]


CODIGO_OUTRA_NOTA: Final = "OUTRA_NOTA_SEM_RESPOSTA"


def aviso_de_outra_nota(referencia: str) -> AvisoOut:
    """Esta nota saiu no fim do prazo da contingência sem a resposta sobre outra tentativa da mesma venda."""
    return AvisoOut(
        codigo=CODIGO_OUTRA_NOTA,
        mensagem=(
            f"a tentativa {referencia} da mesma venda segue sem resposta do autorizador e pode estar autorizada: "
            "reconsulte-a; se vier autorizada, ela precisa ser cancelada no prazo de cancelamento"
        ),
        fonte="MOC 7.0 §3.5; NT 2018.004 §2",
    )


def avisos_do_documento(avisos: Sequence[AvisoOut]) -> list[AvisoV2Out]:
    """Os que a consulta também devolve (o do total, os alertas da SEFAZ e o da outra nota), no formato da emissão."""
    return [
        AvisoV2Out(
            **aviso.model_dump(),
            tag=(
                "protNFe/infProt/xMsg"
                if aviso.codigo.startswith(CODIGO_ALERTA)
                else {CODIGO_OUTRA_NOTA: "outra_nota_da_venda"}.get(aviso.codigo, "total/vNFTot")
            ),
            regra=aviso.fonte,
        )
        for aviso in avisos
    ]


__all__ = [
    "AvisoV2Out",
    "aviso_de_outra_nota",
    "avisos_da_sefaz",
    "avisos_do_documento",
    "avisos_do_pedido",
    "com_alertas",
    "sem_alertas",
]
