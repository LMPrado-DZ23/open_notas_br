"""NFCom — Nota Fiscal Fatura de Serviço de Comunicação Eletrônica (modelo 62).

Fontes (bytes em `sources/oficiais/nfcom-2026-12-13/`, sha256 em `sources/manifest.yaml`): MOC NFCom 1.00a (Visão
Geral, Anexo I, Anexo II), NT 2026.004 v1.02, NT 2026.005 v1.01 e o pacote de liberação PL_NFCOM_1.00 NT 2026.005
RTC SN 1.01 (`src/notasbr/schemas/nfcom-1.00/`).

Escopo desta entrega, e por quê:

- emissão **normal** (`tpEmis` 1) e em **contingência off-line** (`tpEmis` 2, MOC §11), NFCom
  **normal**, de **substituição** e de **ajuste** (`finNFCom` 0, 3 e 4) com **faturamento normal** (`tpFat` 0). O
  cofaturamento e o faturamento centralizado (`tpFat` 1/2) são recusados com `409 CAPACIDADE_INDISPONIVEL`;
- só o serviço de **um** autorizador por UF publicado na página oficial (MG, MS, MT e RS): para as demais UFs não há
  fonte oficial de qual autorizador as atende (`sources/manifest.yaml`, `nao_encontrado`).
"""

from __future__ import annotations

from app.dfe_servicos import ErroLeiaute

NS = "http://www.portalfiscal.inf.br/nfcom"
VERSAO = "1.00"
MODELO = "62"
#: `motSub` do `gSub` (`TMotSub` do XSD; o 06 vem da NT 2026.002 v1.01a, item 3).
MOTIVOS_DE_SUBSTITUICAO = {
    "01": "Erro de Preço",
    "02": "Erro Cadastral",
    "03": "Decisão Judicial",
    "04": "Erro de Tributação",
    "05": "Descontinuidade do Serviço",
    "06": "Regime Especial",
}
#: Fonte citada quando o XSD recusa o documento montado.
REGRA_XSD = "XSD oficial nfcom_v1.00.xsd (PL_NFCOM_1.00 NT 2026.005 RTC SN 1.01)"
#: Leiaute que o gerador usa (resposta do `/v2`, ONB-090).
LEIAUTE = {"versao": VERSAO, "pacote": "PL_NFCOM_1.00 NT2026.005 RTC SN 1.01"}
#: O que o motor monta e o que recusa (`/v2/capacidades`, ONB-210).
CAPACIDADES = {
    "grupos": [
        "ide (tpEmis 1, e 2 com dhCont/xJust; finNFCom 0, 3 ou 4, tpFat 0; indPrePago, "
        "indCessaoMeiosRede)",
        "gSub (chNFCom ou gNF, motSub 01 a 06) e det/chNFComAnt + nItemAnt (NFCom de substituição e de ajuste)",
        "emit, dest (CNPJ, CPF ou idOutros), assinante com contrato e terminal principal",
        "det/prod com cClass e sinal de dedução (cClass 5xxxxxx)",
        "ICMS00, ICMS20, ICMS40, ICMS51, ICMS90, ICMSSN ou indSemCST",
        "PIS, COFINS, FUST, FUNTTEL",
        "IBSCBS (CST, cClassTrib, indDoacao, gIBSCBS com gRed e gDevTrib por ente, gEstornoCred) e IBSCBSTot",
        "total com vTotDFe (NT 2026.004), gFat com gPIX, infAdic",
    ],
    "indisponiveis": [
        {"capacidade": "tpFat=1/2", "motivo": "faturamento centralizado e cofaturamento ainda não"},
        {"capacidade": "ICMSUFDest", "motivo": "partilha do ICMS com a UF do assinante ainda não"},
        {
            "capacidade": "retTrib",
            "motivo": "retenções federais ainda não (vRetTribTot sai zerado)",
        },
        {
            "capacidade": "gDif",
            "motivo": "nenhum cClassTrib permitido na NFCom tem CST com diferimento (tabela da SVRS; rejeições 368, "
            "382 e 385)",
        },
        {
            "capacidade": "gCompraGov/gALCZFMCBS",
            "motivo": "compra governamental e inscrição do emitente na SUFRAMA (ISUFEmit) ainda não",
        },
        {
            "capacidade": "gTribSN/tpRegimeIBSCBS",
            "motivo": "o emitente do Simples sem o regime regular tem de informar o gTribSN (NT NFCom 2026.005 v1.01 §6: "
            "rejeições 1101 com CRT 1 e 1103 com CRT 2, em produção desde 14/12/2026), que o motor ainda não monta",
        },
        {
            "capacidade": "UF sem autorizador publicado",
            "motivo": "só MG, MS, MT e RS têm fonte oficial",
        },
    ],
}


class ErroNFCom(ErroLeiaute):
    """O documento não cabe no leiaute (XSD ou regra do MOC): erro do pedido, nunca do servidor.

    `regra` cita a fonte (regra do Anexo I, XSD) que recusou; vai em `detalhes[].regra` da resposta.
    """

    def __init__(self, mensagem: str, *, regra: str = REGRA_XSD) -> None:
        super().__init__(mensagem, regra=regra)


__all__ = ["CAPACIDADES", "LEIAUTE", "MODELO", "NS", "REGRA_XSD", "VERSAO", "ErroNFCom"]
