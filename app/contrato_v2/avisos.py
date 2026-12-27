"""Avisos da emissão da NF-e e da NFC-e: o documento foi aceito, mas a norma pede algo que ainda não é cobrado.

Aviso não muda o documento nem o desfecho. O do total sai do XML gravado (`app.tributario.aviso_total_dfe`); os outros são
função do pedido. Por isso a repetição da mesma referência devolve os mesmos avisos sem que nada precise ser guardado. Só a
nota emitida desde 2027 tem aviso.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from pydantic import Field

from app.contrato_v2.pedido import PedidoV2In, data_emissao
from app.contrato_v2.regras_rtc import ETAPA_3, NT
from app.nfe.vigencias import VIRADA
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


def avisos_do_pedido(pedido: PedidoV2In) -> list[AvisoV2Out]:
    """Avisos de um pedido **aceito** pela conferência (`app.contrato_v2.pedido.converter`)."""
    emissao = data_emissao(pedido)
    if emissao < VIRADA:
        return []
    avisos: list[AvisoV2Out] = []
    simples = informa_ativ_sn(pedido.emitente.crt, pedido.emitente.tpRegimeIBSCBS)
    for n, item in enumerate(pedido.itens, start=1):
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
