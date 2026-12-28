"""Avisos da emissão da NF-e e da NFC-e: o documento foi aceito, mas a norma pede algo que nenhuma validação cobra na data.

Aviso não muda o documento nem o desfecho. O do total sai do XML gravado (`app.tributario.aviso_total_dfe`); os outros são
função do pedido. Por isso a repetição da mesma referência devolve os mesmos avisos sem que nada precise ser guardado. Só a
nota emitida desde 2027 tem esses avisos.

Os alertas da SEFAZ (NT 2026.002 v1.11, §2) entram na mesma lista: os da autorização saem do `nfeProc` gravado, e os da
rejeição, do registro dela.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Any, Final

from pydantic import Field

from app.contrato_v2.grupos import IbsCbsIn
from app.contrato_v2.pedido import PedidoV2In, data_emissao
from app.contrato_v2.regras_rtc import ETAPA_3, NT
from app.nfe.veredito import Alerta, alertas_do_xml
from app.nfe.vigencias import VIRADA
from app.rtc.regras import CompraGov, aliquotas_do_art_473, parcelas
from app.rtc.simples_nfe import NT_SIMPLES, informa_ativ_sn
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


def avisos_do_pedido(pedido: PedidoV2In) -> list[AvisoV2Out]:
    """Avisos de um pedido **aceito** pela conferência (`app.contrato_v2.pedido.converter`)."""
    emissao = data_emissao(pedido)
    if emissao < VIRADA:
        return []
    avisos: list[AvisoV2Out] = []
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
