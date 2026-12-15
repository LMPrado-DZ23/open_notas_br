"""NFAg — Nota Fiscal de Água e Saneamento Eletrônica (modelo 75).

Fontes (bytes em `sources/oficiais/`, sha256 em `sources/manifest.yaml`): MOC NFAg 1.00l (Visão Geral, Anexo I,
Anexo II v1.02), NT 2026.004 v1.02 (valor líquido, faturamento agregado), NT 2026.001 v1.01 (vinculação de
pagamento), NT 2026.002 v1.00 (Reforma Tributária) e o pacote de liberação PL_NFAg NT2026.004 RTC 1.02
(`src/notasbr/schemas/nfag-1.00/`). Qual pacote e quais regras valem em cada data: ADR 0035.

O fluxo (gerar, transmitir, consultar, status, cancelar, contingência, rotas v1 e v2) é o do núcleo comum
(`app.dfe_servicos`); aqui ficam o pedido, o gerador e o perfil do modelo 75.

Escopo desta entrega, e por quê:

- emissão **normal** (`tpEmis` 1) e em **contingência off-line** (`tpEmis` 2, MOC §11, na rota v1), NFAg **normal**
  (`finNFAg` 0) com **faturamento normal** (`tpFat` 1). A substituição (`finNFAg` 3), o faturado por terceiro,
  conjunto, agregado e agregador (`tpFat` 2 a 5) são recusados com `409 CAPACIDADE_INDISPONIVEL`;
- o autorizador é a SVRS para as 27 UFs (página oficial com um autorizador só e o MOC §2.1.1, "ambiente nacional";
  ADR 0035).
"""

from __future__ import annotations

from app.dfe_servicos import ErroLeiaute

NS = "http://www.portalfiscal.inf.br/nfag"
VERSAO = "1.00"
MODELO = "75"
#: Fonte citada quando o XSD recusa o documento montado.
REGRA_XSD = "XSD oficial nfag_v1.00.xsd (PL_NFAg NT2026.004 RTC 1.02)"
#: Leiaute que o gerador usa (resposta do `/v2`, ONB-090).
LEIAUTE = {"versao": VERSAO, "pacote": "PL_NFAg NT2026.004 RTC 1.02"}
#: O que o motor monta e o que recusa (`/v2/capacidades`, ONB-210).
CAPACIDADES = {
    "grupos": [
        "ide (tpEmis 1, e 2 com dhCont/xJust na rota v1; finNFAg 0, tpFat 1)",
        "emit, dest (CNPJ, CPF ou idOutros; cNIS ou NB), ligacao, gMed",
        "det com gTarif, prod (gMedicao com gMedida ou tpMotNaoLeitura, vItemLiq/vProdLiq) e sinal de dedução "
        "(cClass 5xxxxxx)",
        "IBSCBS (CST, cClassTrib, indDoacao, gIBSCBS com gIBSUF, gIBSMun e gCBS), PIS, COFINS, TFS, TFU",
        "total com IBSCBSTot e vTotDFe (NT 2026.004), gFat com débito automático e gPIX",
        "gAgencia com gHistCons, gQualiAgua, autXML, infAdic",
        "eventos 110111 (cancelamento), 110300 e 110301 (vinculação de pagamento, NT 2026.001)",
    ],
    "indisponiveis": [
        {
            "capacidade": "tpEmis=2 no /v2",
            "motivo": "contingência off-line só por POST /v1/nfag/emitir",
        },
        {"capacidade": "finNFAg=3", "motivo": "NFAg de substituição (gSub) ainda não"},
        {
            "capacidade": "tpFat=2/3/4/5",
            "motivo": "faturado por terceiro (infPAA), conjunto, agregado e agregador ainda não",
        },
        {
            "capacidade": "gCompraGov/tpPagAnt",
            "motivo": "compra governamental e pagamento antecipado ainda não",
        },
        {
            "capacidade": "pgtoVinc",
            "motivo": "vinculação na emissão ainda não; use o evento 110300",
        },
        {
            "capacidade": "retTrib",
            "motivo": "retenções federais ainda não (vRetTribTot sai zerado)",
        },
        {
            "capacidade": "indDevolucao/gProcRef",
            "motivo": "devolução e processo referenciado ainda não",
        },
        {
            "capacidade": "gDif/gDevTrib/gRed/gTribRegular/gTribCompraGov/gTribSN/gEstornoCred",
            "motivo": "diferimento, devolução, redução, tributação regular, compra governamental, Simples "
            "Nacional e estorno de crédito do IBS/CBS ainda não",
        },
        {"capacidade": "gRespTec", "motivo": "responsável técnico com CSRT ainda não"},
    ],
}


class ErroNFAg(ErroLeiaute):
    """O documento não cabe no leiaute (XSD ou regra do MOC): erro do pedido, nunca do servidor."""

    def __init__(self, mensagem: str, *, regra: str = REGRA_XSD) -> None:
        super().__init__(mensagem, regra=regra)


__all__ = ["CAPACIDADES", "LEIAUTE", "MODELO", "NS", "REGRA_XSD", "VERSAO", "ErroNFAg"]
