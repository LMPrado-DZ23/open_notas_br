"""BP-e — Bilhete de Passagem Eletrônico (modelo 63).

Fontes (bytes em `sources/oficiais/insumos-2026-12-03/bpe/` e `sources/oficiais/bpe-servicos-2026-12-15/`, sha256 em
`sources/manifest.yaml`): MOC BP-e 1.00b (Visão Geral, Anexo I, Anexo II), as NTs da reforma e o pacote de liberação
PL_BPe_100b NT 2026.005 RTC SN 1.01 (`src/notasbr/schemas/bpe-1.00/`). Pacote e vigências: ADR 0020.

Escopo desta entrega, e por quê:

- BP-e **normal** (`tpBPe` 0) dos modais rodoviário, aquaviário e ferroviário, emissão normal (`tpEmis` 1) e
  contingência off-line (`tpEmis` 2, MOC §12); a substituição (`tpBPe` 3), o grupo de multa e juros, as compras
  governamentais e a partilha do ICMS com a UF de fim (`ICMSUFFim`) são recusados com `409 CAPACIDADE_INDISPONIVEL`;
- BP-e TM (`BPeTM`) e BP-e TA (`BPeTA`): raízes e serviços próprios, fora desta entrega (ADR 0020 §4);
- só os autorizadores que a página oficial de serviços nomeia (MG, MS, MT, PR, SP e RS/SVRS): para as demais UFs não
  há fonte de qual autorizador as atende.
"""

from __future__ import annotations

NS = "http://www.portalfiscal.inf.br/bpe"
VERSAO = "1.00"
MODELO = "63"
#: Fonte citada quando o XSD recusa o documento montado.
REGRA_XSD = "XSD oficial bpe_v1.00.xsd (PL_BPe_100b NT 2026.005 RTC SN 1.01)"
#: Leiaute que o gerador usa (resposta do `/v2`, ONB-090).
LEIAUTE = {"versao": VERSAO, "pacote": "PL_BPe_100b NT2026.005 RTC SN 1.01"}
#: O que o motor monta e o que recusa (`/v2/capacidades`, ONB-210).
CAPACIDADES = {
    "grupos": [
        "ide (tpBPe 0; modal 1, 3 ou 4; tpEmis 1, ou 2 com dhCont e xJust)",
        "emit (com TAR, ISUFEmit e tpRegimeIBSCBS), comp e agencia",
        "infPassagem com infPassageiro, infViagem (trecho normal ou inicial e conexões no ferroviário, infTravessia)",
        "infValorBPe com vBPLiq, desconto e componentes",
        "imp: ICMS00, ICMS20, ICMS45, ICMS90 ou ICMSSN; vTotTrib; IBSCBS (CST, cClassTrib, indDoacao, gIBSCBS) e "
        "vTotDFe (NT 2026.004 §4)",
        "pag com card, autXML, infAdic",
        "eventos 110111, 110115, 110116 e 112140",
    ],
    "indisponiveis": [
        {"capacidade": "tpBPe=3", "motivo": "BP-e de substituição (infBPeSub) ainda não"},
        {"capacidade": "gMultaJuros", "motivo": "BP-e de multa e juros (NT 2026.004 §2) ainda não"},
        {"capacidade": "gCompraGov", "motivo": "compras governamentais ainda não"},
        {
            "capacidade": "ICMSUFFim",
            "motivo": "partilha do ICMS com a UF de fim da viagem ainda não",
        },
        {
            "capacidade": "gDif/gDevTrib/gRed/gTribRegular/gTribSN/gEstornoCred",
            "motivo": "diferimento, devolução, redução, tributação regular, Simples e estorno do IBS/CBS ainda não",
        },
        {
            "capacidade": "BPeTM/BPeTA",
            "motivo": "transporte metropolitano e aéreo: motor fora desta entrega",
        },
        {
            "capacidade": "eventos 110130/110131",
            "motivo": "XSD da NT 2026.006 não publicado (homologação 02/2027)",
        },
        {
            "capacidade": "excesso de bagagem",
            "motivo": "código do tpEvento sem fonte oficial em sources/",
        },
        {
            "capacidade": "UF sem autorizador publicado",
            "motivo": "só MG, MS, MT, PR, SP e RS têm fonte oficial",
        },
        {
            "capacidade": "CNPJ alfanumérico do emitente",
            "motivo": "o emitente é recusado (422) até a chave de acesso montar o CNPJ alfanumérico",
        },
    ],
}


class ErroBPe(ValueError):
    """O documento não cabe no leiaute (XSD ou regra do MOC): erro do pedido, nunca do servidor.

    `regra` cita a fonte (regra do MOC, XSD) que recusou; vai em `detalhes[].regra` da resposta.
    """

    def __init__(self, mensagem: str, *, regra: str = REGRA_XSD) -> None:
        super().__init__(mensagem)
        self.regra = regra


__all__ = ["CAPACIDADES", "LEIAUTE", "MODELO", "NS", "REGRA_XSD", "VERSAO", "ErroBPe"]
