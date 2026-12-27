"""Vinculação da transação de pagamento depois da emissão (110300) e o cancelamento dela (110001), NF-e e NFC-e.

- 110300: NT 2026.006 v1.02 §4 (p. 9 e 10). Autor emitente, modelos 55 e 65, o `nProt` da nota e **um** `gPgto`, com
  `@idTransacao` e sem `nPag` (o do grupo YC da emissão). Meio de pagamento (P26-10, 1273) e CNPJ do recebedor (P27-10,
  1274) são conferidos antes da rede.
- 110001: §5 da mesma NT (p. 10) manda cancelar pelo evento genérico, e não pelo 110301 dos outros DF-e. O leiaute é o da
  NT 2026.011-RTC v1.01 §2.32 (p. 52): o `nSeqEvento` é o **do evento cancelado** (P15), com o tipo e o protocolo dele.
- Os dois são autorizados na SVRS (NT 2026.011 §2.1, p. 7, que lista o 110300; regra P23-30, 1356), não na UF da chave.

Os schemas são os do PL_010h_v1.03, em `nfe-evento-1.00/`. O 110300 é cancelável pelo 110001: P23-10 da NT 2026.011 v1.01
(p. 53) e `tpEventoAut` do `e110001`.

A intenção é gravada antes da rede e o desfecho depois, pelo núcleo comum (`app.core.retorno_de_evento`): 135 ou 136 só
vale com o `retEvento` deste evento, protocolo e `procEventoNFe` válido no XSD. O 136 (sem vínculo com a NF-e) vale porque
quem autoriza é a SVRS, que pode não ter a nota de outra UF na base.
"""

from __future__ import annotations

from datetime import datetime
from typing import Final

from lxml import etree

from app.core import servicos_soap
from app.core.retorno_de_evento import RetornoSemProva
from app.nfe.evento import (
    AUTOR_EMITENTE,
    NS,
    VERSAO_APLICATIVO,
    Evento,
    ResultadoEvento,
    assinar_evento,
    interpretar_retorno,
    montar_env_evento,
    montar_evento,
    validar_env_evento,
)
from app.nfe.evento_servico import (
    CSTAT_LOTE_PROCESSADO,
    _prova_completa,
)
from app.nfe.transporte import ClienteSefaz, TransporteSOAP
from app.nfe.validacao import validar_xml

TP_VINCULACAO: Final = "110300"
TP_CANCELAMENTO_DE_EVENTO: Final = "110001"
TIPOS: Final = frozenset({TP_VINCULACAO, TP_CANCELAMENTO_DE_EVENTO})
#: `nSeqEvento` do `leiauteEvento_v1.00.xsd`: `[1-9][0-9]{0,1}`.
SEQUENCIA_MAXIMA: Final = 99
#: 135 registrado e vinculado; 136 registrado, sem a NF-e na base de quem autorizou (MOC 7.0 Visão Geral §5.8.5).
CSTAT_REGISTRADO: Final = frozenset({"135", "136"})
#: Literal do `enumeration` de `descEvento` em cada schema.
DESCRICAO: Final = {
    TP_VINCULACAO: "Vinculação Pagamento",
    TP_CANCELAMENTO_DE_EVENTO: "Cancelamento de Evento",
}


def assinar(
    *,
    tipo: str,
    chave: str,
    autor: str,
    tp_amb: str,
    sequencia: int,
    quando: datetime,
    detalhe: dict[str, str],
    certificado,
    pagamento: dict[str, str] | None = None,
) -> bytes:
    """O `evento` assinado, com o `detEvento` conferido no schema do tipo (`pagamento` só no 110300)."""
    evento = etree.fromstring(
        montar_evento(
            Evento(
                chave=chave,
                cnpj=autor,
                tp_amb=tp_amb,
                tp_evento=tipo,
                descricao=DESCRICAO[tipo],
                detalhe={"cOrgaoAutor": chave[:2], **detalhe},
                sequencia=sequencia,
                quando=quando,
            )
        )
    )
    det = evento.find(f"{{{NS}}}infEvento/{{{NS}}}detEvento")
    if pagamento is not None:
        grupo = etree.SubElement(det, f"{{{NS}}}gPgto", idTransacao=pagamento["idTransacao"])
        for tag in ("tpMeioPgto", "CNPJReceb", "CNPJBasePSP"):
            etree.SubElement(grupo, f"{{{NS}}}{tag}").text = pagamento[tag]
    validar_xml(etree.tostring(det), arquivo=f"e{tipo}_v1.00.xsd", versao="evento-1.00")
    return assinar_evento(etree.tostring(evento), certificado)


def detalhe_da_vinculacao(protocolo_da_nota: str) -> dict[str, str]:
    return {
        "tpAutor": AUTOR_EMITENTE,
        "verAplic": VERSAO_APLICATIVO,
        "nProt": protocolo_da_nota,
    }


def detalhe_do_cancelamento(protocolo_da_vinculacao: str) -> dict[str, str]:
    return {
        "verAplic": VERSAO_APLICATIVO,
        "tpEventoAut": TP_VINCULACAO,
        "nProtEvento": protocolo_da_vinculacao,
    }


async def enviar(
    transporte: TransporteSOAP,
    *,
    url: str,
    id_lote: str,
    assinado: bytes,
    chave: str,
    tipo: str,
    sequencia: int,
    tp_amb: str,
) -> tuple[ResultadoEvento, bytes | None]:
    """Transmite e lê o desfecho: registrado, com a prova (`retEvento`); 573 ou recusa, sem ela.

    Resposta que diz registrado sem provar este evento, ou que não fala dele (chave, tipo, sequência ou ambiente), é
    `RetornoSemProva`: nem aceite nem recusa. `nSeqEvento` é opcional no `retEvento` (`leiauteEvento_v1.00.xsd`): a recusa sem
    ele vale, como nos outros eventos da NF-e.
    """
    envelope = montar_env_evento([assinado], id_lote=id_lote)
    validar_env_evento(envelope)
    resposta = await ClienteSefaz(transporte).chamar(
        url=url, xml_fiscal=envelope, servico=servicos_soap.NFE_RECEPCAO_EVENTO
    )
    lote = interpretar_retorno(resposta.elemento)
    if not lote.eventos and lote.cstat != CSTAT_LOTE_PROCESSADO:
        return ResultadoEvento(chave, tipo, lote.cstat, lote.motivo, None), None
    desfecho = next(
        (
            e
            for e in lote.eventos
            if (e.chave, e.tp_evento, e.tp_amb) == (chave, tipo, tp_amb)
            and (e.sequencia or str(sequencia)).lstrip("0") == str(sequencia)
        ),
        None,
    )
    if desfecho is not None and desfecho.cstat not in CSTAT_REGISTRADO:
        return desfecho, None
    if desfecho is None or not _prova_completa(
        assinado,
        desfecho.evento_xml,
        chave=chave,
        tipo=tipo,
        sequencia=sequencia,
        tp_amb=tp_amb,
    ):
        raise RetornoSemProva(
            detalhe=(
                "o autorizador respondeu, mas o retorno não prova este evento (chave, tipo, sequência, ambiente ou "
                "protocolo). Reconsulte o evento: nada é registrado em dobro"
            ),
            elemento=resposta.elemento,
        )
    return desfecho, desfecho.evento_xml


__all__ = [
    "CSTAT_REGISTRADO",
    "SEQUENCIA_MAXIMA",
    "TIPOS",
    "TP_CANCELAMENTO_DE_EVENTO",
    "TP_VINCULACAO",
    "assinar",
    "detalhe_da_vinculacao",
    "detalhe_do_cancelamento",
    "enviar",
]
