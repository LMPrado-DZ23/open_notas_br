"""Avisos da emissão da NF-e e da NFC-e: o documento foi aceito, mas a norma pede algo que nenhuma validação cobra na data.

Aviso não muda o documento nem o desfecho. O do total sai do XML gravado (`app.tributario.aviso_total_dfe`); os outros são
função do pedido. Por isso a repetição da mesma referência devolve os mesmos avisos sem que nada precise ser guardado. Os
do IBS e da CBS só saem na nota emitida desde 2027; os do DANFE, da saída, da IEST e da SUFRAMA, em qualquer data.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal

from pydantic import Field

from app.contrato_v2.grupos import IbsCbsIn
from app.contrato_v2.pedido import PedidoV2In, data_emissao, id_dest_efetivo
from app.contrato_v2.regras import MOC
from app.contrato_v2.regras_complementos import NT_AGRO, NT_PROCESSO
from app.contrato_v2.regras_rtc import ETAPA_3, NT
from app.core.fiscal import FUSO_BRASILIA
from app.nfe.vigencias import VIRADA
from app.rtc.regras import CompraGov, aliquotas_do_art_473, parcelas
from app.rtc.simples_nfe import NT_SIMPLES, informa_ativ_sn
from app.tax import cfop
from app.tributario.aviso_total_dfe import AvisoOut, ressalva_do_vnftot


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
    return [*avisos, *_do_regime_especial(pedido), *_do_agropecuario(pedido)]


def avisos_do_pedido(pedido: PedidoV2In) -> list[AvisoV2Out]:
    """Avisos de um pedido **aceito** pela conferência (`app.contrato_v2.pedido.converter`)."""
    avisos = _dos_complementos(pedido)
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


def avisos_do_total(avisos: Sequence[AvisoOut]) -> list[AvisoV2Out]:
    """Os do XML gravado (`avisos_do_xml`), que a consulta também devolve, no formato da emissão."""
    return [
        AvisoV2Out(**aviso.model_dump(), tag="total/vNFTot", regra=aviso.fonte) for aviso in avisos
    ]


__all__ = ["AvisoV2Out", "avisos_do_pedido", "avisos_do_total"]
