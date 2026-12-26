"""BP-e — Bilhete de Passagem Eletrônico (modelo 63).

Fontes (bytes em `sources/oficiais/insumos-2026-12-03/bpe/` e `sources/oficiais/bpe-servicos-2026-12-15/`, sha256 em
`sources/manifest.yaml`): MOC BP-e 1.00b (Visão Geral, Anexo I, Anexo II), as NTs da reforma e o pacote de liberação
PL_BPe_100b NT 2026.005 RTC SN 1.01 (`src/notasbr/schemas/bpe-1.00/`). Pacote e vigências: ADR 0043.

Escopo desta entrega, e por quê:

- BP-e **normal** (`tpBPe` 0) dos modais rodoviário, aquaviário e ferroviário, emissão normal (`tpEmis` 1) e
  contingência off-line (`tpEmis` 2, MOC §12); a substituição (`tpBPe` 3), o grupo de multa e juros, as compras
  governamentais e a partilha do ICMS com a UF de fim (`ICMSUFFim`) são recusados com `409 CAPACIDADE_INDISPONIVEL`;
- BP-e TM (`BPeTM`, tpBPe 4) e BP-e TA (`BPeTA`, modal 2): variantes com raiz, XSD e serviço de recepção próprios
  (`app.bpe.variante`, ADR 0043 §4), com a mesma chave, numeração, consulta, status e registro de eventos;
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
        "imp: ICMS00, ICMS20, ICMS45, ICMS90 ou ICMSSN; vTotTrib; IBSCBS (CST, cClassTrib, indDoacao, gIBSCBS e "
        "gTribSN do Simples) e vTotDFe (NT 2026.004 §4)",
        "pag com card, autXML, infAdic",
        "eventos 110111, 110115, 110116, 110117 (excesso de bagagem, com IBSCBS), 110300, 110301 e 112140",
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
            "capacidade": "gDif/gDevTrib/gRed/gTribRegular/gEstornoCred",
            "motivo": "diferimento, devolução, redução, tributação regular e estorno do IBS/CBS ainda não",
        },
        {
            "capacidade": "pgtoVinc",
            "motivo": "grupo de vinculação do pagamento no documento (NT 2026.001) ainda não; o evento 110300 sim",
        },
        {
            "capacidade": "eventos 110130/110131",
            "motivo": "XSD da NT 2026.006 não publicado (homologação 02/2027)",
        },
        {
            "capacidade": "UF sem autorizador publicado",
            "motivo": "só MG, MS, MT, PR, SP e RS têm fonte oficial",
        },
    ],
}
#: BP-e TM (`/v2/bpe-tm`): o que o motor monta e o que recusa.
CAPACIDADES_TM = {
    "grupos": [
        "ide (tpBPe 4; modal 1, 3 ou 4; dCompet; CFOP; tpEmis 1, ou 2 com dhCont e xJust)",
        "emit (com TAR, ISUFEmit e tpRegimeIBSCBS)",
        "detBPeTM por equipamento contador (idEqpCont) com det por trecho: municípios, contadores, qPass, vBP, "
        "vBPLiq, ICMS00, ICMS20, ICMS45, ICMS90 ou ICMSSN e componentes",
        "det/imp/IBSCBS (CST, cClassTrib, indDoacao, gIBSCBS e gTribSN do Simples) por trecho e IBSCBSTot conferido",
        "total (qPass, vBP, vBPLiq, ICMSTot e vTotDFe conferido), autXML, infAdic",
        "eventos 110111, 110300 e 110301",
    ],
    "indisponiveis": [
        {
            "capacidade": "gDif/gDevTrib/gRed/gTribRegular/gEstornoCred",
            "motivo": "diferimento, devolução, redução, tributação regular e estorno do IBS/CBS ainda não",
        },
        {"capacidade": "gCompraGov", "motivo": "compras governamentais ainda não"},
        {
            "capacidade": "pgtoVinc",
            "motivo": "grupo de vinculação do pagamento no documento ainda não",
        },
        {
            "capacidade": "documento auxiliar",
            "motivo": "não existe: a NT 2020.002 não cita DABPE e o TBPeTM não tem QR Code",
        },
        {
            "capacidade": "evento 110116",
            "motivo": "a NT 2020.002 v1.01 não diz se o TM aceita a alteração de poltrona: regra pendente",
        },
        {
            "capacidade": "UF sem BPeRecepcaoTM",
            "motivo": "o serviço só existe em MG e SVRS (RS) na página oficial de serviços",
        },
    ],
}
#: BP-e TA (`/v2/bpe-ta`): o que o motor monta e o que recusa.
CAPACIDADES_TA = {
    "grupos": [
        "ide (tpBPe 0, tpCompra 0 ou 1, indPres, UFIni/cMunIni, UFFim/cMunFim, nroBPIATA; tpEmis 1, ou 2 com dhCont "
        "e xJust)",
        "emit (IE opcional, ISUFEmit, tpRegimeIBSCBS), comp (endereço opcional) e agencia",
        "infPassagem (dhEmb, dhValidade informada, infPassageiro) e infViagem por voo (IATA, tpServ 12 ou 13)",
        "infValorBPe com vBPLiq, desconto e componentes; imp com IBSCBS obrigatório (com gTribSN do "
        "Simples), vINSSRet, vTotTrib e vTotDFe (NT 2026.004 §4); pag com card; autXML, infAdic",
        "eventos 110111, 110115, 112140, 110300 e 110301; DABPE do Anexo II",
    ],
    "indisponiveis": [
        {"capacidade": "tpBPe=3", "motivo": "BP-e TA de substituição (infBPeSub) ainda não"},
        {
            "capacidade": "tpCompra=2",
            "motivo": "BP-e vinculado a BP-e múltiplo (infBPeVinculado) ainda não",
        },
        {
            "capacidade": "gMultaJuros/gCompraGov",
            "motivo": "multa e juros e compras governamentais ainda não",
        },
        {
            "capacidade": "gDif/gDevTrib/gRed/gTribRegular/gEstornoCred",
            "motivo": "diferimento, devolução, redução, tributação regular e estorno do IBS/CBS ainda não",
        },
        {
            "capacidade": "pgtoVinc",
            "motivo": "grupo de vinculação do pagamento no documento ainda não",
        },
        {
            "capacidade": "processado (XSD)",
            "motivo": "o pacote oficial não traz XSD do processado do TA: a prova gravada é o protBPe",
        },
        {
            "capacidade": "evento 112130",
            "motivo": "Ajuste do BP-e TA: a NT TA §6.4 marca 'PENDENTE DE ESPECIFICAÇÃO' e não há XSD",
        },
        {
            "capacidade": "eventos 110130/110131",
            "motivo": "XSD da NT 2026.006 não publicado (homologação 02/2027)",
        },
        {
            "capacidade": "UF sem BPeRecepcaoTA",
            "motivo": "o serviço só existe na SVRS (RS) na página oficial de serviços",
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


__all__ = [
    "CAPACIDADES",
    "CAPACIDADES_TA",
    "CAPACIDADES_TM",
    "LEIAUTE",
    "MODELO",
    "NS",
    "REGRA_XSD",
    "VERSAO",
    "ErroBPe",
]
