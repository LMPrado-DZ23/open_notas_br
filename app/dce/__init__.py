"""DC-e — Declaração de Conteúdo eletrônica (modelo 99, Ajuste SINIEF 05/2021).

Fontes (bytes em `sources/oficiais/insumos-2026-12-03/dce/` e `sources/oficiais/dce-servicos-2026-12-15/`, sha256 em
`sources/manifest.yaml`): Manual DC-e (Visão Geral, Anexos I, II e III), NT 2024.001 v1.40 e o pacote
PL_DCe_v1.00a NT 2024.001 v1.00 (`src/notasbr/schemas/dce-1.00/`). Decisões em `docs/adr/0030-...`.

A DC-e **não é documento fiscal de venda**: documenta o transporte de bens por quem não é contribuinte do ICMS, "na
hipótese de não ser exigido documento fiscal" (Visão Geral §2.2.2), e "não desobriga a emissão de Nota Fiscal
eletrônica [...] e nem os substitui" (§2.3.1).

Escopo desta entrega, e por quê:

- **emissores**: marketplace (`tpEmit` 1), emissão própria (2) e transportadora (3). O aplicativo do fisco (0) assina
  com o certificado da SEFAZ e a ECT (4) com o dos Correios: recusados com `409 CAPACIDADE_INDISPONIVEL`;
- **emissão normal** (`tpEmis` 1) e **contingência off-line** (`tpEmis` 2, Visão Geral §7) no v1; o `/v2` recusa a
  contingência, como nos demais modelos;
- um único autorizador nacional (página oficial "Ambiente Nacional da DCe").
"""

from __future__ import annotations

NS = "http://www.portalfiscal.inf.br/dce"
VERSAO = "1.00"
MODELO = "99"
#: Fonte citada quando o XSD recusa o documento montado.
REGRA_XSD = "XSD oficial dce_v1.00.xsd (PL_DCe_v1.00a NT 2024.001 v1.00)"
#: Leiaute que o gerador usa (resposta do `/v2`, ONB-090).
LEIAUTE = {"versao": VERSAO, "pacote": "PL_DCe_v1.00a NT2024.001 v1.00"}
#: Por que a DC-e existe, em uma frase (rotas, capacidades e documentação).
APLICABILIDADE = (
    "Declaração de conteúdo do transporte de bens por pessoa física ou jurídica NÃO contribuinte do ICMS, quando o "
    "documento fiscal não é exigido (Ajuste SINIEF 05/2021; Manual DC-e, Visão Geral §2.2 e §2.2.2). Não é "
    "documento de venda e não substitui NF-e, NFC-e ou outro DF-e (§2.3.1)."
)
#: O que o motor monta e o que recusa (`/v2/capacidades`, ONB-210).
CAPACIDADES = {
    "aplicabilidade": APLICABILIDADE,
    "grupos": [
        "ide (tpEmis 1; tpEmit 1 marketplace, 2 emissão própria, 3 transportadora)",
        "emit (CNPJ de não contribuinte, CPF ou idOutros) com enderEmit no Brasil",
        "Marketplace ou Transportadora (grupo D) conforme o emissor; nenhum na emissão própria",
        "dest (CNPJ, CPF ou idOutros), inclusive no exterior (UF EX)",
        "autXML, det/prod (xProd, NCM, qCom, vUnCom, vProd), total/vDC, transp/modTrans",
        "infAdic (infCpl, obsEmit; infAdMarketplace e obsMarketplace do marketplace ou da transportadora)",
        "infDec com os textos fixos do Anexo I (ZA02/ZA03), infSolicDCe vazio (exigido pelo XSD)",
    ],
    "indisponiveis": [
        {
            "capacidade": "tpEmit=0",
            "motivo": "emissão pelo aplicativo do fisco, assinada pela SEFAZ",
        },
        {"capacidade": "tpEmit=4", "motivo": "emissão exclusiva dos Correios (ECT)"},
        {
            "capacidade": "tpEmis=2 no /v2",
            "motivo": "contingência off-line só no /v1 (POST /v1/dce/emitir), como nos demais modelos",
        },
        {
            "capacidade": "distribuição (SVD)",
            "motivo": "sem serviço na página oficial nem no manual",
        },
    ],
}


class ErroDCe(ValueError):
    """O documento não cabe no leiaute (XSD ou regra do manual): erro do pedido, nunca do servidor.

    `regra` cita a fonte (regra do Anexo I, XSD) que recusou; vai em `detalhes[].regra` da resposta.
    """

    def __init__(self, mensagem: str, *, regra: str = REGRA_XSD) -> None:
        super().__init__(mensagem)
        self.regra = regra


__all__ = [
    "APLICABILIDADE",
    "CAPACIDADES",
    "LEIAUTE",
    "MODELO",
    "NS",
    "REGRA_XSD",
    "VERSAO",
    "ErroDCe",
]
