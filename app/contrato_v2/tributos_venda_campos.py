"""O que cada código do ICMS pede à loja, e o texto de cada dado que falta, para quem não conhece o leiaute."""

from __future__ import annotations

from typing import Final, NamedTuple


class Campos(NamedTuple):
    """Campos do grupo `ICMS` que um código pede e os que ele aceita."""

    exigidos: tuple[str, ...] = ()
    aceitos: tuple[str, ...] = ()


_ST: Final = ("pMVAST_ppm", "pICMSST_ppm", "pFCPST_ppm")
DESONERACAO: Final = ("vICMSDeson_cents", "motDesICMS", "indDeduzDeson")
RETIDO: Final = ("vBCSTRet_cents", "pST_ppm", "vICMSSTRet_cents")
FCP_RETIDO: Final = ("vBCFCPSTRet_cents", "pFCPSTRet_ppm", "vFCPSTRet_cents")
_COBRADO_ANTES: Final = Campos(
    aceitos=(*RETIDO, "vICMSSubstituto_cents", *FCP_RETIDO, "pRedBCEfet_ppm", "pICMSEfet_ppm")
)

CAMPOS_DO_ICMS: Final[dict[str, Campos]] = {
    "101": Campos(("pCredSN_ppm",)),
    "102": Campos(),
    "103": Campos(),
    "201": Campos(("pICMS_ppm", *_ST, "pCredSN_ppm")),
    "202": Campos(("pICMS_ppm", *_ST)),
    "203": Campos(("pICMS_ppm", *_ST)),
    "300": Campos(),
    "400": Campos(),
    "500": _COBRADO_ANTES,
    "900": Campos(aceitos=("pICMS_ppm", "pRedBC_ppm", "pCredSN_ppm", *_ST)),
    "00": Campos(("pICMS_ppm", "pFCP_ppm")),
    "10": Campos(("pICMS_ppm", "pFCP_ppm", *_ST), ("pRedBCST_ppm",)),
    "20": Campos(("pICMS_ppm", "pRedBC_ppm", "pFCP_ppm"), DESONERACAO),
    "30": Campos(_ST, ("pRedBCST_ppm", *DESONERACAO)),
    "40": Campos(aceitos=DESONERACAO),
    "41": Campos(aceitos=DESONERACAO),
    "50": Campos(aceitos=DESONERACAO),
    "51": Campos(("pICMS_ppm", "pDif_ppm", "pFCP_ppm"), ("pRedBC_ppm", "pFCPDif_ppm")),
    "60": _COBRADO_ANTES,
    "70": Campos(
        ("pICMS_ppm", "pRedBC_ppm", "pFCP_ppm", *_ST), ("pRedBCST_ppm", *DESONERACAO)
    ),
    "90": Campos(
        aceitos=("pICMS_ppm", "pRedBC_ppm", "pFCP_ppm", *_ST, "pRedBCST_ppm", *DESONERACAO)
    ),
    "02": Campos(("qBCMono_dec",), ("adRemICMS_dec",)),
    "15": Campos(("qBCMono_dec", "qBCMonoReten_dec", "adRemICMSReten_dec"), ("adRemICMS_dec",)),
    "53": Campos(("qBCMono_dec", "pDif_ppm"), ("adRemICMS_dec",)),
    "61": Campos(("qBCMonoRet_dec", "adRemICMSRet_dec")),
}  # fmt: skip
#: Campos que só valem juntos: informado um, os outros são exigidos.
JUNTOS: Final = (DESONERACAO, RETIDO, FCP_RETIDO, _ST)
PRECISA_DE: Final = (
    ("vICMSSubstituto_cents", RETIDO),
    ("vBCFCPSTRet_cents", RETIDO),
    ("pRedBCEfet_ppm", ("pICMSEfet_ppm",)),
    ("pRedBC_ppm", ("pICMS_ppm",)),
    ("pFCP_ppm", ("pICMS_ppm",)),
    ("pMVAST_ppm", ("pICMS_ppm",)),
    ("pRedBCST_ppm", _ST),
)

CONTADOR: Final = "Quem informa é o contador."
CADASTRO: Final = "Está no cadastro fiscal do produto; quem confirma é o contador."
_TABELA_DA_UF: Final = (
    "Está na tabela de ICMS da Secretaria da Fazenda do Estado; o contador confirma."
)
_NOTA_DE_COMPRA: Final = "Está na nota de compra da mercadoria, no quadro de impostos do item."
#: Último nome do campo -> o que falta e de onde vem, para quem não conhece o leiaute.
O_QUE_FALTA: Final[dict[str, str]] = {
    "orig": f"Falta a origem da mercadoria (0 é nacional). {CADASTRO}",
    "CSOSN": f"Falta o código da situação do ICMS no Simples (CSOSN). {CADASTRO}",
    "CST": f"Falta o código da situação tributária (CST) deste imposto. {CADASTRO}",
    "pICMS_ppm": f"Falta a alíquota do ICMS do produto. {_TABELA_DA_UF}",
    "pRedBC_ppm": f"Falta o percentual de redução da base do ICMS. {_TABELA_DA_UF}",
    "pFCP_ppm": f"Falta o percentual do Fundo de Combate à Pobreza; se o Estado não cobra, informe 0. {_TABELA_DA_UF}",
    "pFCPDif_ppm": f"Falta a parte do Fundo de Combate à Pobreza que fica adiada. {CONTADOR}",
    "pDif_ppm": f"Falta a parte do ICMS que fica adiada (diferimento); se for tudo, informe 100%. {CONTADOR}",
    "pMVAST_ppm": f"Falta a margem da substituição tributária (MVA). {_TABELA_DA_UF}",
    "pICMSST_ppm": f"Falta a alíquota do ICMS no Estado de destino, para a substituição tributária. {_TABELA_DA_UF}",
    "pFCPST_ppm": "Falta o percentual do Fundo de Combate à Pobreza na substituição tributária; se o Estado não cobra, "
    f"informe 0. {_TABELA_DA_UF}",
    "pCredSN_ppm": "Falta o percentual de crédito de ICMS que o cliente pode usar. Ele muda todo mês com o faturamento da "
    "loja: o contador tira do Simples do mês anterior.",
    "vICMSDeson_cents": f"Falta o valor do ICMS que deixou de ser cobrado (desoneração). {CONTADOR}",
    "motDesICMS": f"Falta o motivo da desoneração do ICMS. {CONTADOR}",
    "indDeduzDeson": "Falta dizer se o ICMS desonerado é descontado do preço (1) ou não (0). Quem informa é o contador.",
    "vBCSTRet_cents": f"Falta a base do ICMS já recolhido por substituição tributária. {_NOTA_DE_COMPRA}",
    "pST_ppm": f"Falta a alíquota do ICMS já recolhido por substituição tributária. {_NOTA_DE_COMPRA}",
    "vICMSSTRet_cents": f"Falta o valor do ICMS já recolhido por substituição tributária. {_NOTA_DE_COMPRA}",
    "vBCFCPSTRet_cents": f"Falta a base do Fundo de Combate à Pobreza já recolhido. {_NOTA_DE_COMPRA}",
    "pFCPSTRet_ppm": f"Falta o percentual do Fundo de Combate à Pobreza já recolhido. {_NOTA_DE_COMPRA}",
    "vFCPSTRet_cents": f"Falta o valor do Fundo de Combate à Pobreza já recolhido. {_NOTA_DE_COMPRA}",
    "pICMSEfet_ppm": f"Falta a alíquota efetiva do ICMS. {_TABELA_DA_UF}",
    "qBCMono_dec": "Falta a quantidade do combustível na unidade da tabela (litro ou quilo). Está na própria venda.",
    "qBCMonoReten_dec": f"Falta a quantidade do combustível sujeita à retenção. {CONTADOR}",
    "adRemICMSReten_dec": f"Falta o valor do ICMS por unidade na retenção. {CONTADOR}",
    "qBCMonoRet_dec": "Falta a quantidade do combustível na unidade da tabela (litro ou quilo). Está na própria venda.",
    "adRemICMSRet_dec": f"Falta o valor do ICMS por litro ou quilo que a distribuidora já recolheu. {_NOTA_DE_COMPRA}",
    "cProdANP": "Falta o código do combustível na tabela da ANP. Está na nota de compra.",
    "pPIS_ppm": f"Falta a alíquota do PIS; se não há valor a cobrar, informe 0. {CONTADOR}",
    "pCOFINS_ppm": f"Falta a alíquota da COFINS; se não há valor a cobrar, informe 0. {CONTADOR}",
    "qBCProd_dec": "Falta a quantidade tributada na unidade do PIS e da COFINS. Está na própria venda.",
    "vAliqProd_dec": f"Falta o valor do PIS ou da COFINS por unidade. {CONTADOR}",
    "cEnq": f"Falta o código de enquadramento do IPI. {CONTADOR}",
    "pIPI_ppm": "Falta a alíquota do IPI. Está na TIPI, pelo NCM do produto; o contador confirma.",
    "vBC_cents": f"Falta a base do IPI: com desconto, a lei não deixa claro se ele sai da base. {CONTADOR}",
    "vAliq_ppm": "Falta a alíquota do ISS do serviço. Está na lei do município; o contador confirma.",
    "cMunFG": "Falta o código IBGE da cidade onde o serviço foi prestado.",
    "cListServ": f"Falta o item da lista de serviços (por exemplo, 14.01). {CONTADOR}",
    "indISS": f"Falta dizer se o ISS é devido, isento ou suspenso. {CONTADOR}",
    "indIncentivo": f"Falta dizer se há incentivo fiscal do município. {CONTADOR}",
    "metodo": f"Falta dizer como o Estado do cliente calcula a diferença de ICMS: base única ou dupla. {_TABELA_DA_UF}",
    "pICMSUFDest_ppm": f"Falta a alíquota do ICMS no Estado do cliente. {_TABELA_DA_UF}",
    "pFCPUFDest_ppm": "Falta o percentual do Fundo de Combate à Pobreza no Estado do cliente; se ele não cobra, informe 0. "
    f"{_TABELA_DA_UF}",
    "cClassTrib": f"Falta a classificação do produto no IBS e na CBS (cClassTrib). {CADASTRO}",
    "gIBSCBSMono": f"Falta o IBS e a CBS do combustível, já calculados. {CONTADOR}",
    "uf_destino": "Falta o Estado do cliente. Está no cadastro do cliente.",
    "indFinal": "Falta dizer se o cliente é consumidor final (1) ou vai revender (0).",
    "indIEDest": "Falta dizer se o cliente paga ICMS: 1 tem inscrição estadual, 2 é isento, 9 não é contribuinte. Está no "
    "cadastro do cliente.",
    "simples_regime_regular": "Falta dizer se a empresa escolheu pagar o IBS e a CBS fora do Simples. Quem sabe é o contador.",
    "excluir_icms_pis_cofins": f"Falta dizer se o ICMS sai da base do PIS e da COFINS no Lucro Presumido. {CONTADOR}",
    "excluir_desonerado_pis_cofins": "O ICMS desonerado foi descontado do preço, e nenhuma fonte oficial do motor diz se ele "
    "sai também da base do PIS e da COFINS: pergunte ao contador e informe true (sai) ou false (não sai).",
    "excluir_desonerado_ibs_cbs": "O ICMS desonerado foi descontado do preço, e as fontes oficiais não dizem com clareza se ele "
    "sai também da base do IBS e da CBS: pergunte ao contador e informe true (sai) ou false (não sai).",
    "aliquota_cbs_ppm": f"Falta a alíquota da CBS do ano, que o motor ainda não tem. {CONTADOR}",
}  # fmt: skip

#: Motivos da conta que a loja pode resolver, no mesmo português dos campos.
TEXTO_DO_MOTIVO: Final = {
    "ICMS_ST_NEGATIVO": "A substituição tributária deu valor negativo: a margem (MVA) ou uma das alíquotas está errada. "
    f"{_TABELA_DA_UF}",
    "ICMS_ST_SN_REDUCAO_SEM_REGRA": "A lei do Simples não diz como calcular a substituição tributária com base reduzida: "
    f"confira se o produto tem mesmo a redução. {CONTADOR}",
    "IBS_CBS_BASE_NEGATIVA": "Os impostos do item passam do valor dele: confira o preço, a quantidade e as alíquotas. "
    f"{CONTADOR}",
    "IPI_DESCONTO_SEM_REGRA": O_QUE_FALTA["vBC_cents"],
    "DIFAL_NEGATIVO": "A alíquota do Estado do cliente está menor que a interestadual: confira as duas. "
    f"{_TABELA_DA_UF}",
    "DIFAL_ALIQUOTA_INTERESTADUAL_INVALIDA": "Na venda para outro Estado, a alíquota do ICMS é 4%, 7% ou 12%: confira a do "
    f"produto. {CONTADOR}",
    "DIFAL_ORIGEM_X_ALIQUOTA": "A alíquota de 4% é só para mercadoria importada, e a importada só usa 4%: confira a origem e "
    f"a alíquota. {CADASTRO}",
    "CBS_SEM_ALIQUOTA_FIXADA_EM_LEI": O_QUE_FALTA["aliquota_cbs_ppm"],
}  # fmt: skip
