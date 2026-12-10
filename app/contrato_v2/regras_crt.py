"""CRT x CST/CSOSN x CFOP: as regras de validação que ligam o regime do emitente ao grupo de ICMS do item.

Fonte: **NT 2024.001 v1.20** ("CRT=4 (MEI) e Denegação", agosto/2024), que alterou o Anexo I do MOC 7.0:

- **N12-40** (rejeição 590): "Informado CST para CRT igual a 1 ou 4" — exceto CST de tributação monofásica
  sobre combustíveis (02, 15, 53, 61);
- **N12a-10** (rejeição 591): "Informado CSOSN para CRT diferente de 1 ou 4" — CRT 2 (Simples com excesso
  de sublimite) e CRT 3 (regime normal) informam CST;
- **N12a-80/N12a-81** (rejeição 782, obrigatória desde 01/04/2025 em produção): CRT 4 com `idDest` ≠ 3 aceita
  só CSOSN 102, 300, 400 e 900 na NF-e e só 102 e 300 na NFC-e;
- **N12a-90/N12a-91** (rejeição 337): CRT 4 com `idDest` ≠ 3 — NF-e com CSOSN 102 só CFOP 5102 e 6102, com
  CSOSN 900 só a lista da regra; NFC-e só CFOP 5102.

O que a fonte **não** sustenta como recusa local e por isso não está aqui: a regra do CRT 2 sobre o sublimite
("Regime Tributário SN, com excesso de sublimite não é permitido para Emitentes desta UF", rejeição 812) é
facultativa e a critério de cada UF (NT 2015.002); a conferência do CRT com o cadastro da SEFAZ (7I03-10,
rejeição 481) depende do cadastro da UF. As duas ficam com o autorizador.

As regras 590 e 591 são "facultativas" no Anexo I (a UF escolhe aplicar); aqui são aplicadas porque emitir CST
para Simples ou CSOSN para regime normal é erro de cálculo do cliente em qualquer UF que as aplique, e o
contrato v2 já recusava o par CRT 1 x CST e CRT 3 x CSOSN pelo mesmo motivo.
"""

from __future__ import annotations

from app.contrato_v2.pedido import PedidoV2In
from app.core.catalogo_erros import CodigoErro, ErroDeCliente

FONTE = "NT 2024.001 v1.20"
#: CST de tributação monofásica sobre combustíveis: exceção da N12-40.
CST_MONOFASICO = frozenset({"02", "15", "53", "61"})
CSOSN_MEI = {"55": frozenset({"102", "300", "400", "900"}), "65": frozenset({"102", "300"})}
CFOP_MEI_102 = frozenset({"5102", "6102"})
CFOP_MEI_900 = frozenset(
    {
        "1202", "1904", "2202", "2904", "5202", "5904", "6202", "6904", "1501", "1503", "1504",
        "1505", "1506", "1553", "2501", "2503", "2504", "2505", "2506", "2553", "5501", "5502",
        "5504", "5505", "5551", "5933", "6501", "6502", "6504", "6505", "6551", "6933",
    }
)  # fmt: skip


def _violacoes(pedido: PedidoV2In, modelo: str) -> list[dict[str, object]]:
    crt = pedido.emitente.crt
    simples = crt in {"1", "4"}
    exterior = pedido.destinatario.uf.upper() == "EX"
    violacoes: list[dict[str, object]] = []
    for n, item in enumerate(pedido.itens, start=1):
        cst, csosn, cfop = item.ICMS.CST, item.ICMS.CSOSN, item.CFOP
        if simples and cst is not None and cst not in CST_MONOFASICO:
            violacoes.append(
                {"item": n, "tag": "CST", "regra": f"N12-40, rejeição 590 ({FONTE})",
                 "esperado": "CSOSN para CRT 1 ou 4", "recebido": cst}
            )  # fmt: skip
        if not simples and csosn is not None:
            violacoes.append(
                {"item": n, "tag": "CSOSN", "regra": f"N12a-10, rejeição 591 ({FONTE})",
                 "esperado": f"CST para CRT {crt}", "recebido": csosn}
            )  # fmt: skip
        if crt != "4" or exterior or csosn is None:
            continue
        if csosn not in CSOSN_MEI[modelo]:
            violacoes.append(
                {"item": n, "tag": "CSOSN", "regra": f"N12a-80/81, rejeição 782 ({FONTE})",
                 "esperado": sorted(CSOSN_MEI[modelo]), "recebido": csosn}
            )  # fmt: skip
            continue
        permitidos = (
            frozenset({"5102"})
            if modelo == "65"
            else (CFOP_MEI_102 if csosn == "102" else CFOP_MEI_900 if csosn == "900" else None)
        )
        if permitidos is not None and cfop not in permitidos:
            violacoes.append(
                {"item": n, "tag": "CFOP", "regra": f"N12a-90/91, rejeição 337 ({FONTE})",
                 "esperado": sorted(permitidos), "recebido": cfop}
            )  # fmt: skip
    return violacoes


def conferir(pedido: PedidoV2In, *, modelo: str) -> None:
    """Recusa local (`422 REGRA_LEIAUTE`) com a regra da fonte em cada violação."""
    violacoes = _violacoes(pedido, modelo)
    if violacoes:
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe=f"{len(violacoes)} violação(ões) de CRT x CST/CSOSN/CFOP ({FONTE})",
            detalhes=violacoes,
        )


__all__ = ["CST_MONOFASICO", "FONTE", "conferir"]
