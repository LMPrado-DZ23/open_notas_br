"""Documentos que a NF-e (modelo 55) não pode mais referenciar em `NFref`, pela NT 2026.002 v1.11.

A data é a da emissão. O texto riscado nas páginas 9 a 12 (BA05-10, BA06-10, BA12-10 a BA15-10, BA20-10, BA20-20 e I08-186) saiu
da nota e não é aplicado. BA10-20 a BA10-50 (contranota de produtor) são facultativas, a critério da UF, e não são conferidas;
com `refNFP` vedado, a contranota referencia a NF-e do produtor em `refNFe`. O `tpImp` da NF-e referenciada (BA02-35) não está
na chave: `app.contrato_v2.referencias` o procura entre as notas da conta.
"""

from __future__ import annotations

from datetime import date

from app.contrato_v2.regras import NT_TIPO_2, Contexto, Registrar, _regra
from app.contrato_v2.regras_rtc import Etapa
from app.nfe.totais import caminho

DOCUMENTO_ANTIGO = Etapa(
    "NT 2026.002 v1.10", homologacao=date(2026, 9, 1), producao=date(2026, 10, 5)
)
#: A v1.11 adiou só a produção.
NOTA_DE_VAREJO = Etapa(
    "NT 2026.002 v1.11", homologacao=date(2026, 9, 1), producao=date(2026, 12, 14)
)
VEDADOS = {
    "refNF": "BA03-10 (681): proibido referenciar nota fiscal modelo 1 ou 2",
    "refNFP": "BA10-10 (682): proibido referenciar nota fiscal de produtor",
    "refECF": "BA20-30 (924): proibido referenciar cupom fiscal",
}
BA02_35 = (
    f"{NT_TIPO_2}, BA02-35 (679): NF-e de saída, salvo a complementar e a de devolução, não referencia NFC-e, CF-e nem NF-e "
    "com DANFE Simplificado Tipo 2"
)


def modelo_da_chave(chave: str) -> str:
    return chave[20:22]


def varejo_vedado(tp_nf: str, fin_nfe: str, emissao: date, ambiente: str) -> bool:
    """Condição da BA02-35."""
    return tp_nf == "1" and fin_nfe not in {"2", "4"} and NOTA_DE_VAREJO.vigente(emissao, ambiente)


def conferir(ctx: Contexto, ambiente: str, registrar: Registrar) -> None:
    if ctx.modelo != "55":
        return
    modelos = [modelo_da_chave(str(ref.get("refNFe", ""))) for ref in ctx.nfref]
    antigos = DOCUMENTO_ANTIGO.vigente(ctx.data_emissao, ambiente)
    varejo = varejo_vedado(ctx.ide["tpNF"], ctx.ide["finNFe"], ctx.data_emissao, ambiente)
    for indice, (ref, modelo) in enumerate(zip(ctx.nfref, modelos, strict=True), start=1):
        for tag, regra in VEDADOS.items():
            if antigos and tag in ref:
                _regra(
                    registrar,
                    f"{NT_TIPO_2}, {regra}",
                    tag=f"NFref[{indice}]/{tag}",
                    recebido="informado",
                )
        if varejo and modelo in {"59", "65"}:
            _regra(
                registrar,
                BA02_35,
                tag=f"NFref[{indice}]/refNFe",
                recebido=f"modelo {modelo}",
                esperado="NF-e modelo 55",
            )
    if "65" not in modelos or not NOTA_DE_VAREJO.vigente(ctx.data_emissao, ambiente):
        return
    for n, det in enumerate(ctx.det, start=1):
        cfop = caminho(det, "prod", "CFOP")
        if cfop in {"5929", "6929"}:
            _regra(
                registrar,
                f"{NT_TIPO_2}, I08-180 (375): lançamento relativo a cupom fiscal que referencia NFC-e",
                item=n,
                tag="CFOP",
                recebido=cfop,
                esperado="NFref sem refNFe de modelo 65",
            )


__all__ = ["BA02_35", "conferir", "modelo_da_chave", "varejo_vedado"]
