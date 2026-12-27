"""Evento de conciliação financeira, ECONF (110750), e o cancelamento dele (110751): NT 2024.002 v1.00.

O ECONF informa, numa NF-e ou NFC-e já autorizada, pagamentos que aconteceram depois da emissão. Aqui ficam o leiaute, o
órgão que recebe e as regras de validação que dá para conferir antes de assinar; quem reserva a linha, transmite e grava a
prova é `app.nfe.evento_servico`, o mesmo dos outros eventos do emitente.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Final

from lxml import etree
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contrato_v2.prova import PARSER_SEGURO
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.fiscal import em_brasilia
from app.core.identificadores import cnpj_do_leiaute_numerico
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.nfe.evento import (
    TP_CANCELAMENTO_ECONF,
    TP_ECONF,
    VERSAO_APLICATIVO,
    Detalhe,
    Evento,
    validar_comum,
)
from notasbr.cadastros import cnpj_valido

NS: Final = "http://www.portalfiscal.inf.br/nfe"
LEIAUTE: Final = "ECONF 1.00"
#: Órgão da SVRS (P08): todo ECONF de NF-e, e o da NFC-e das UFs que ela atende.
ORGAO_SVRS: Final = "92"
#: P15: "Valores de 1 a 99".
MAX_SEQUENCIA: Final = 99
#: Nota da regra 2P13-14: diferença de relógio que o autorizador aceita.
TOLERANCIA: Final = timedelta(minutes=5)
#: Tabela de meios de pagamento: "Outros", que pede a descrição (P24).
TPAG_OUTROS: Final = "99"

#: Um `detPag`, com as tags do leiaute e os valores já em texto.
Pagamento = dict[str, str]


def recusa(
    regra: str, mensagem: str, *, codigo: CodigoErro = CodigoErro.REGRA_LEIAUTE
) -> ErroDeCliente:
    """Recusa local com a regra da NT e, entre parênteses, a rejeição que o autorizador devolveria."""
    return ErroDeCliente(
        codigo,
        detalhe=f"{mensagem} (NT 2024.002 v1.00, regra {regra})",
        detalhes=[{"regra": regra, "recebido": mensagem}],
    )


def conferir_pagamentos(pagamentos: Sequence[Pagamento], *, agora: datetime) -> None:
    """Regras 3.7 por pagamento; `nOcor` conta de 1, como no retorno do autorizador."""
    hoje = em_brasilia(agora).date()
    for ocorrencia, pagamento in enumerate(pagamentos, start=1):
        onde = f"detPag[{ocorrencia}]"
        if date.fromisoformat(pagamento["dPag"]) > hoje:
            raise recusa(
                "P26-10 (657)", f"{onde}.dPag é posterior a hoje, {hoje.isoformat()} em Brasília"
            )
        for tag, regra in (
            ("CNPJPag", "P28-10 (961)"),
            ("CNPJIF", "P30-10 (437)"),
            ("CNPJReceb", "P34-10 (208)"),
        ):
            cnpj = pagamento.get(tag)
            if cnpj is None:
                continue
            cnpj_do_leiaute_numerico(cnpj, leiaute=LEIAUTE)
            if not cnpj_valido(cnpj):
                raise recusa(regra, f"{onde}.{tag} tem dígito verificador inválido ou só zeros")
        if pagamento["tPag"] == TPAG_OUTROS and "xPag" not in pagamento:
            raise recusa("P24 (leiaute)", f"{onde}.xPag é obrigatório com tPag 99 (outros)")


def conferir_datas(xml_assinado: str, *, autorizada_em: datetime | None, agora: datetime) -> None:
    """Regras 2P13-10 e 2P13-14: o evento não é anterior à emissão nem à autorização da nota."""
    raiz = etree.fromstring(xml_assinado.encode("utf-8"), PARSER_SEGURO)
    emitida_em = datetime.fromisoformat(raiz.findtext(f".//{{{NS}}}ide/{{{NS}}}dhEmi") or "")
    if agora < emitida_em - TOLERANCIA:
        raise recusa("2P13-10 (577)", "o evento seria anterior à emissão da nota")
    normal = raiz.findtext(f".//{{{NS}}}ide/{{{NS}}}tpEmis") == "1"
    if normal and autorizada_em is not None and agora < autorizada_em - TOLERANCIA:
        raise recusa("2P13-14 (579)", "o evento seria anterior à autorização da nota")


def conciliacao(
    *,
    chave: str,
    cnpj: str,
    orgao: str,
    pagamentos: Sequence[Pagamento],
    tp_amb: str,
    sequencia: int,
    quando: datetime | None = None,
) -> Evento:
    """Evento 110750 (NT 2024.002 §3.1): de 1 a 100 `detPag`, na ordem do `e110750_v1.00.xsd`."""
    validar_comum(chave, cnpj, sequencia, tp_amb, maximo=MAX_SEQUENCIA)
    detalhe: Detalhe = {
        "verAplic": VERSAO_APLICATIVO,
        "detPag": [dict(pagamento) for pagamento in pagamentos],
    }
    return Evento(
        chave=chave,
        cnpj=cnpj,
        tp_amb=tp_amb,
        tp_evento=TP_ECONF,
        descricao="ECONF",
        detalhe=detalhe,
        sequencia=sequencia,
        quando=quando,
        orgao=orgao,
    )


def cancelamento_conciliacao(
    *,
    chave: str,
    cnpj: str,
    orgao: str,
    protocolo: str,
    tp_amb: str,
    sequencia: int,
    quando: datetime | None = None,
) -> Evento:
    """Evento 110751 (NT 2024.002 §4.1): `sequencia` é a do 110750 cancelado, a chave da regra 4P15-10."""
    validar_comum(chave, cnpj, sequencia, tp_amb, maximo=MAX_SEQUENCIA)
    return Evento(
        chave=chave,
        cnpj=cnpj,
        tp_amb=tp_amb,
        tp_evento=TP_CANCELAMENTO_ECONF,
        descricao="Cancelamento Conciliação Financeira",
        detalhe={"verAplic": VERSAO_APLICATIVO, "nProtEvento": protocolo},
        sequencia=sequencia,
        quando=quando,
        orgao=orgao,
    )


async def sequencia_a_cancelar(
    sessao: AsyncSession, documento: FiscalDocument, *, protocolo: str, informada: int | None
) -> int:
    """A `nSeqEvento` do ECONF que tem este protocolo, com as regras 4P15-10 e 4P23-10.

    O ECONF registrado por outro sistema não está no banco: aí a sequência tem de vir no pedido, e o autorizador confere o
    protocolo. O que já foi cancelado aqui é recusado sem gastar uma ida à rede (3P15-10).
    """
    gravados = (
        await sessao.scalars(
            select(NfeEvento).where(
                NfeEvento.fiscal_document_id == documento.id,
                NfeEvento.tipo_evento.in_((TP_ECONF, TP_CANCELAMENTO_ECONF)),
                NfeEvento.protocolo_evento.is_not(None),
            )
        )
    ).all()
    por_sequencia = {item.sequencia: item for item in gravados if item.tipo_evento == TP_ECONF}
    achada = next(
        (numero for numero, item in por_sequencia.items() if item.protocolo_evento == protocolo),
        None,
    )
    sequencia = informada if achada is None else achada
    if sequencia is None:
        raise recusa(
            "4P15-10 (459)",
            "nenhuma conciliação deste documento tem esse protocolo; se ela foi registrada por outro sistema, informe "
            "também dados.nSeqEvento",
        )
    if (achada is None and sequencia in por_sequencia) or informada not in (None, sequencia):
        raise recusa(
            "4P23-10 (460)", f"o protocolo não é o da conciliação de sequência {informada}"
        )
    if any(
        item.tipo_evento == TP_CANCELAMENTO_ECONF and item.sequencia == sequencia
        for item in gravados
    ):
        raise recusa(
            "3P15-10 (573)",
            f"a conciliação de sequência {sequencia} já foi cancelada",
            codigo=CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO,
        )
    return sequencia


__all__ = [
    "LEIAUTE",
    "MAX_SEQUENCIA",
    "ORGAO_SVRS",
    "Pagamento",
    "cancelamento_conciliacao",
    "conciliacao",
    "conferir_datas",
    "conferir_pagamentos",
    "recusa",
    "sequencia_a_cancelar",
]
