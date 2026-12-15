"""NFGás — Nota Fiscal Eletrônica do Gás (modelo 76).

Fontes (bytes em `sources/oficiais/`, sha256 em `sources/manifest.yaml`): MOC NFGas 1.00g (Visão Geral, Anexo I,
Anexo II DANFGas v1.00a), NT 2026.004 v1.02 (valor líquido), NT 2026.001 v1.01 (vinculação de pagamento), NT 2026.002
v1.00 (Reforma Tributária) e o pacote de liberação PL_NFGas NT2026.004 RTC 1.02 (`src/notasbr/schemas/nfgas-1.00/`).
Qual pacote e quais regras valem em cada data: ADR 0035.

O fluxo (gerar, transmitir, consultar, status, cancelar, contingência, rotas v1 e v2) é o do núcleo comum
(`app.dfe_servicos`), o mesmo da NFCom e da NFAg; aqui ficam o pedido, o gerador e o perfil do modelo 76.

Escopo desta entrega, e por quê:

- emissão **normal** (`tpEmis` 1) e em **contingência off-line** (`tpEmis` 2, MOC §11, na rota v1), NFGás **normal**
  (`finNFGas` 0) com **faturamento normal** (`tpFat` 1). A substituição (`finNFGas` 3) e o faturamento agregado e
  agregador (`tpFat` 2 e 3) são recusados com `409 CAPACIDADE_INDISPONIVEL`;
- ICMS00, 10, 20, 40/41, 51, 60, 70, 90, `gICMSPrevistoPagtoAntecip` (com `tpPagAnt` 1 ou 2) ou `indSemCST`: o cliente
  declara base, alíquota e valor, o motor confere `vICMS = vBC x pICMS` onde o Anexo I manda (G61, G62, p. 11) e
  monta no XSD;
- o autorizador é a SVRS para as 27 UFs (página oficial com um autorizador só e o MOC §2.1.1; ADR 0035).
"""

from __future__ import annotations

from app.dfe_servicos import ErroLeiaute

NS = "http://www.portalfiscal.inf.br/nfgas"
VERSAO = "1.00"
MODELO = "76"
#: Fonte citada quando o XSD recusa o documento montado.
REGRA_XSD = "XSD oficial nfgas_v1.00.xsd (PL_NFGas NT2026.004 RTC 1.02)"
#: Leiaute que o gerador usa (resposta do `/v2`, ONB-090).
LEIAUTE = {"versao": VERSAO, "pacote": "PL_NFGas NT2026.004 RTC 1.02"}
#: O que o motor monta e o que recusa (`/v2/capacidades`, ONB-210).
CAPACIDADES = {
    "grupos": [
        "ide (tpEmis 1, e 2 com dhCont/xJust na rota v1; finNFGas 0, tpFat 1; tpPagAnt 1 ou 2)",
        "emit, dest (CNPJ, CPF ou idOutros; cNIS ou NB), instalacao, gMed",
        "det/gNormal com gTarif, prod (gMedicao, CFOP da NFGás, fatores PCS/PTZ/P/T, vItemLiq/vProdLiq) e sinal de "
        "dedução (cClass 5xxxxxx)",
        "ICMS00, ICMS10, ICMS20, ICMS40, ICMS51, ICMS60, ICMS70, ICMS90, gICMSPrevistoPagtoAntecip ou indSemCST; IBSCBS (gIBSCBS com gIBSUF, gIBSMun e gCBS), PIS, COFINS, TxReg",
        "total com ICMSTot, IBSCBSTot e vTotDFe (NT 2026.004), gFat com débito automático e gPIX",
        "gAgencia com gHistCons, autXML, infAdic",
        "eventos 110111 (cancelamento), 110300 e 110301 (vinculação de pagamento, NT 2026.001)",
    ],
    "indisponiveis": [
        {
            "capacidade": "tpEmis=2 no /v2",
            "motivo": "contingência off-line só por POST /v1/nfgas/emitir",
        },
        {"capacidade": "finNFGas=3", "motivo": "NFGás de substituição (gSub) ainda não"},
        {"capacidade": "tpFat=2/3", "motivo": "faturamento agregado e agregador ainda não"},
        {"capacidade": "gVolContrat", "motivo": "volumes contratados ainda não"},
        {
            "capacidade": "gCompraGov",
            "motivo": "compra governamental ainda não",
        },
        {
            "capacidade": "tpPagAnt=3",
            "motivo": "fornecimento de pagamento antecipado (gPagAntecipado/chDFePagAnt, NT 2026.002 p. 11) ainda não",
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


class ErroNFGas(ErroLeiaute):
    """O documento não cabe no leiaute (XSD ou regra do MOC): erro do pedido, nunca do servidor."""

    def __init__(self, mensagem: str, *, regra: str = REGRA_XSD) -> None:
        super().__init__(mensagem, regra=regra)


__all__ = ["CAPACIDADES", "LEIAUTE", "MODELO", "NS", "REGRA_XSD", "VERSAO", "ErroNFGas"]
