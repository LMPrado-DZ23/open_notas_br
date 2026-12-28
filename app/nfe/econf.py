"""Evento de conciliação financeira, ECONF (110750), e o cancelamento dele (110751): NT 2024.002 v1.00.

O ECONF informa, numa NF-e ou NFC-e já autorizada, pagamentos que aconteceram depois da emissão. Aqui ficam os dois tipos e as
regras de pagamento que dá para conferir antes de assinar; o que os eventos com leiaute próprio dividem está em
`app.nfe.evento_proprio`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Final

from app.core.fiscal import em_brasilia
from app.core.identificadores import cnpj_do_leiaute_numerico
from app.nfe.evento import TP_CANCELAMENTO_ECONF, TP_ECONF
from app.nfe.evento_proprio import ORGAO_SVRS, TipoProprio
from notasbr.cadastros import cnpj_valido

NORMA: Final = "NT 2024.002 v1.00"
LEIAUTE: Final = "ECONF 1.00"
CONCILIACAO: Final = TipoProprio(
    codigo=TP_ECONF,
    descricao="ECONF",
    nome="a conciliação financeira",
    norma=NORMA,
    orgao=ORGAO_SVRS,
    leiaute=LEIAUTE,
    max_sequencia=99,
)
CANCELAMENTO: Final = TipoProprio(
    codigo=TP_CANCELAMENTO_ECONF,
    descricao="Cancelamento Conciliação Financeira",
    nome="o cancelamento da conciliação financeira",
    norma=NORMA,
    orgao=ORGAO_SVRS,
    leiaute=LEIAUTE,
    max_sequencia=99,
    cancela=TP_ECONF,
    regra_ausente="4P15-10 (459)",
    regra_unico="3P15-10 (573)",
    regra_protocolo="4P23-10 (460)",
)
#: Tabela de meios de pagamento: "Outros", que pede a descrição (P24).
TPAG_OUTROS: Final = "99"

#: Um `detPag`, com as tags do leiaute e os valores já em texto.
Pagamento = dict[str, str]


def conferir_pagamentos(pagamentos: Sequence[Pagamento], *, agora: datetime) -> None:
    """Regras 3.7 por pagamento; `nOcor` conta de 1, como no retorno do autorizador."""
    hoje = em_brasilia(agora).date()
    for ocorrencia, pagamento in enumerate(pagamentos, start=1):
        onde = f"detPag[{ocorrencia}]"
        if date.fromisoformat(pagamento["dPag"]) > hoje:
            raise CONCILIACAO.recusa(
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
                raise CONCILIACAO.recusa(
                    regra, f"{onde}.{tag} tem dígito verificador inválido ou só zeros"
                )
        if pagamento["tPag"] == TPAG_OUTROS and "xPag" not in pagamento:
            raise CONCILIACAO.recusa(
                "P24 (leiaute)", f"{onde}.xPag é obrigatório com tPag 99 (outros)"
            )


__all__ = [
    "CANCELAMENTO",
    "CONCILIACAO",
    "Pagamento",
    "conferir_pagamentos",
]
