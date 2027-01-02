"""Campos do leiaute 4.00 que completam a nota sem mudar a conta dela, no pedido v2: identificação complementar do
emitente e do destinatário, códigos e observações do produto, informações adicionais e produtos agropecuários.

Todos são opcionais, e o que não vem não sai no XML nem entra no hash do pedido. Tamanho e formato do texto são os do XSD,
conferidos por `app.nfe.leiaute` depois da conversão; aqui só ficam os limites que o esquema do contrato publica. As
regras do MOC e das notas técnicas estão em `app.contrato_v2.regras_complementos`.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from pydantic import AfterValidator, AwareDatetime, Field

from app.contrato_v2.tipos import SO_INTEIRO, Centavos, Estrito, Ppm, VTotTribIn
from app.core.identificadores import Cnpj
from app.nfe.pedido import EmitenteIn
from notasbr.cadastros import PADRAO_CNPJ, PADRAO_CPF
from notasbr.chave import PADRAO_CHAVE

Cpf = Annotated[str, Field(pattern=f"^{PADRAO_CPF}$")]
Fone = Annotated[str, Field(pattern=r"^[0-9]{6,14}$", description="só dígitos, com DDD")]
InscricaoMunicipal = Annotated[str, Field(min_length=1, max_length=15)]
Complemento = Annotated[str, Field(min_length=1, max_length=60)]
#: O leiaute lido do XSD não traz o tipo dos atributos: o `TString` de `xCampo` é conferido aqui.
NomeDoCampo = Annotated[
    str, Field(min_length=1, max_length=20, pattern=r"^(?:[!-ÿ]|[!-ÿ][ -ÿ]*[!-ÿ])$")
]


def _no_leiaute(instante: AwareDatetime) -> AwareDatetime:
    """`TDateTimeUTC` só tem os anos 2000 a 2099; as bordas ficam fora, porque o fuso muda o ano."""
    if not 2000 < instante.year < 2099:
        raise ValueError("data e hora entre 2001 e 2098")
    return instante


class IdentificacaoAdicionalIn(Estrito):
    """Segundo documento da mesma pessoa (NT 2025.002-RTC v1.62): CPF de quem usa CNPJ, ou CNPJ de quem usa CPF."""

    CPFAdicional: Cpf | None = None
    CNPJAdicional: Cnpj | None = None


class ContranotaPrIn(Estrito):
    cIndOpCN: str = Field(
        pattern=r"^[1-5]$",
        description=(
            "1 contranota de fixação, 2 simples, 3 complementação (as três exigem NFref/refNFe do produtor), 4 entrada "
            "sem nota do produtor, 5 entrada com nota posterior do produtor"
        ),
    )


class EmitenteV2In(EmitenteIn):
    """Emitente do `/v2`: o do `/v1` mais os campos do grupo C que variam por nota. `telefone` é aceito e não vai para o
    XML; o do leiaute é `fone`."""

    xFant: str | None = Field(default=None, min_length=1, max_length=60)
    xCpl: Complemento | None = None
    fone: Fone | None = None
    IEST: str | None = Field(
        default=None,
        pattern=r"^[0-9]{2,14}$",
        description=(
            "inscrição de substituto tributário na UF do destinatário (C18): só NF-e, e outra que não a IE do emitente "
            "nem a do destinatário"
        ),
    )
    IM: InscricaoMunicipal | None = Field(
        default=None, description="inscrição municipal, na nota conjugada com serviço (C19)"
    )
    CNAE: str | None = Field(default=None, pattern=r"^[0-9]{7}$", description="só com IM (C20)")
    gIdentificacaoAdicional: IdentificacaoAdicionalIn | None = None
    gContranotaPR: ContranotaPrIn | None = Field(
        default=None, description="contranota de produtor rural (C26): só NF-e de entrada normal"
    )


class ObservacaoNfeIn(Estrito):
    """`xCampo` nomeia o campo e `xTexto` traz o conteúdo."""

    xCampo: NomeDoCampo
    xTexto: str = Field(min_length=1, max_length=60)


class ObsItemIn(Estrito):
    obsCont: ObservacaoNfeIn | None = None
    obsFisco: ObservacaoNfeIn | None = None


class EmbalagemIn(Estrito):
    """`infProdEmb`: a embalagem do produto, quando a unidade tributável é outra."""

    xEmb: str = Field(min_length=1, max_length=8)
    qVolEmb_dec: str = Field(pattern=r"^[0-9]{1,8}(\.[0-9]{1,3})?$")
    uEmb: str = Field(min_length=1, max_length=8)


class IdentProdIn(Estrito):
    """`identProd` (NT 2025.002-RTC v1.62, LC01): número de série, IMEI, Renavam e outros."""

    tpIdentProd: str | None = Field(default=None, pattern=r"^[0-9]{2}$")
    cIdentProd: list[Annotated[str, Field(min_length=2, max_length=50)]] | None = Field(
        default=None, max_length=500
    )
    indAutomotor: str | None = Field(default=None, pattern=r"^[01]$")


#: Percentual maior que zero: o XSD não aceita `pBio` nem `pOrig` zerados.
PpmPositivo = Annotated[int, Field(gt=0, le=1_000_000), SO_INTEIRO]
Encerrante = Annotated[str, Field(pattern=r"^[0-9]{1,12}(\.[0-9]{1,3})?$")]


class CideIn(Estrito):
    qBCProd_dec: str = Field(pattern=r"^[0-9]{1,12}(\.[0-9]{1,4})?$")
    vAliqProd_dec: str = Field(pattern=r"^[0-9]{1,11}(\.[0-9]{1,4})?$")
    vCIDE_cents: Centavos


class EncerranteIn(Estrito):
    """Leitura do bico da bomba, antes e depois do abastecimento."""

    nBico: str = Field(pattern=r"^[0-9]{1,3}$")
    nBomba: str | None = Field(default=None, pattern=r"^[0-9]{1,3}$")
    nTanque: str = Field(pattern=r"^[0-9]{1,3}$")
    vEncIni_dec: Encerrante
    vEncFin_dec: Encerrante = Field(description="maior que vEncIni_dec (380)")


class OrigCombIn(Estrito):
    indImport: Literal["0", "1"] = Field(description="0 nacional, 1 importado")
    cUFOrig: str = Field(pattern=r"^[0-9]{2}$", description="código do IBGE da UF de origem")
    pOrig_ppm: PpmPositivo = Field(description="percentual originário da UF")


class CombIn(Estrito):
    """`comb` (grupo LA): combustíveis e lubrificantes. Unidade, `pBio`, `origComb` e o CST seguem a Tabela de Combustíveis
    Sujeitos à Tributação Monofásica do Portal da NF-e na data da emissão."""

    cProdANP: str = Field(
        pattern=r"^[0-9]{9}$",
        description="código da Tabela de Produtos da ANP (761); GLP é 210203001",
    )
    descANP: str = Field(min_length=2, max_length=95)
    pGLP_ppm: Ppm | None = Field(
        default=None,
        description=(
            "GLP derivado do petróleo. No produto 210203001, e só nele (461), pGLP, pGNn e pGNi somam 100% (855)"
        ),
    )
    pGNn_ppm: Ppm | None = Field(default=None, description="gás natural nacional (GLGNn)")
    pGNi_ppm: Ppm | None = Field(default=None, description="gás natural importado (GLGNi)")
    vPart_cents: Centavos | None = Field(
        default=None, description="valor de partida por quilograma de GLP, sem ICMS: facultativo"
    )
    CODIF: str | None = Field(
        default=None, pattern=r"^[0-9]{1,21}$", description="registro no CODIF, onde a UF o exige"
    )
    qTemp_dec: str | None = Field(
        default=None,
        pattern=r"^[0-9]{1,12}(\.[0-9]{1,4})?$",
        description="quantidade faturada à temperatura ambiente, quando a ajustada é outra",
    )
    UFCons: str = Field(pattern=r"^[A-Z]{2}$", description="UF de consumo; EX no exterior")
    CIDE: CideIn | None = None
    encerrante: EncerranteIn | None = Field(
        default=None,
        description="venda na bomba: na NF-e, só com CFOP 5656 ou 5667 (379); a falta na NFC-e sai com aviso (378)",
    )
    pBio_ppm: PpmPositivo | None = Field(
        default=None,
        description="índice de mistura do biocombustível, só no produto em que a tabela o prevê (907 e 908)",
    )
    origComb: list[OrigCombIn] | None = Field(
        default=None,
        max_length=30,
        description=(
            "origem por UF: soma 100%, com tolerância de 0,1 (958). Nos gases 210203001, 210203003, 210203004 e "
            "210203005, a soma é por indImport"
        ),
    )


class RetTribNfeIn(Estrito):
    """`retTrib`: retenções de tributos federais da nota inteira. Vão como vieram: não são soma dos itens."""

    vRetPIS_cents: Centavos | None = None
    vRetCOFINS_cents: Centavos | None = None
    vRetCSLL_cents: Centavos | None = None
    vBCIRRF_cents: Centavos | None = None
    vIRRF_cents: Centavos | None = None
    vBCRetPrev_cents: Centavos | None = None
    vRetPrev_cents: Centavos | None = None


class ProcRefNfeIn(Estrito):
    nProc: str = Field(min_length=1, max_length=60)
    indProc: str = Field(
        pattern=r"^[0-9]$", description="0 SEFAZ, 1 JF, 2 JE, 3 Secex/RFB, 9 outros"
    )
    tpAto: str | None = Field(
        default=None,
        pattern=r"^[0-9]{2}$",
        description="tipo do ato concessório, só com indProc 0 (NT 2021.004 v1.35, Z13)",
    )


class DefensivoIn(Estrito):
    nReceituario: str = Field(min_length=1, max_length=30)
    CPFRespTec: Cpf = Field(description="responsável técnico que emitiu o receituário")


class GuiaTransitoIn(Estrito):
    tpGuia: str = Field(
        pattern=r"^[0-9]$",
        description="1 GTA, 2 TTA, 3 DTA (animal); 4 ATV, 5 PTV, 6 GTV (vegetal); 7 guia florestal",
    )
    UFGuia: str = Field(pattern=r"^[A-Z]{2}$")
    serieGuia: str | None = Field(default=None, min_length=1, max_length=9)
    nGuia: str = Field(pattern=r"^[0-9]{1,9}$")


class AgropecuarioIn(Estrito):
    """`agropecuario` (NT 2024.003 v1.10): receituários de defensivo **ou** uma guia de trânsito."""

    defensivo: list[DefensivoIn] | None = Field(default=None, max_length=20)
    guiaTransito: GuiaTransitoIn | None = None


class LocalEntregaIn(Estrito):
    """`entrega` (grupo G): local de entrega diferente do endereço do destinatário. Exatamente um de `CNPJ` e `CPF` (XSD); o
    dígito inválido sai com aviso (514 e 541, facultativas)."""

    CNPJ: str | None = Field(
        default=None,
        pattern=f"^(?:{PADRAO_CNPJ})?$",
        description="CNPJ de quem recebe; vazio no exterior",
    )
    CPF: Cpf | None = None
    xNome: str | None = Field(default=None, min_length=2, max_length=60)
    xLgr: str = Field(min_length=2, max_length=60)
    nro: Complemento
    xCpl: Complemento | None = None
    xBairro: str = Field(min_length=2, max_length=60)
    cMun: str = Field(pattern=r"^[0-9]{7}$", description="IBGE (278 e 279); 9999999 no exterior")
    xMun: str = Field(min_length=2, max_length=60, description="EXTERIOR no exterior")
    UF: str = Field(pattern=r"^[A-Z]{2}$", description="EX no exterior")
    CEP: str | None = Field(default=None, pattern=r"^[0-9]{8}$")
    cPais: str | None = Field(default=None, pattern=r"^[0-9]{1,4}$")
    xPais: str | None = Field(default=None, min_length=2, max_length=60)
    fone: Fone | None = None
    email: str | None = Field(default=None, min_length=1, max_length=60)
    IE: str | None = Field(default=None, pattern=r"^(?:[0-9]{2,14}|ISENTO)$")


class AutXmlNfeIn(Estrito):
    """`autXML` (grupo GA): quem também pode baixar o XML. Exatamente um de `CNPJ` e `CPF` (XSD)."""

    CNPJ: str | None = Field(default=None, pattern=f"^{PADRAO_CNPJ}$")
    CPF: Cpf | None = None


class CompraIn(Estrito):
    """`compra` (grupo ZB): nota de empenho, pedido e contrato. Só NF-e (762)."""

    xNEmp: str | None = Field(
        default=None, min_length=1, max_length=22, description="nota de empenho"
    )
    xPed: str | None = Field(
        default=None, min_length=1, max_length=60, description="pedido de compra"
    )
    xCont: str | None = Field(default=None, min_length=1, max_length=60, description="contrato")


class DFeReferenciadoIn(Estrito):
    """`det/DFeReferenciado` (grupo VC): o documento, e o item dele, a que este item se refere. Só NF-e (708), e nunca
    junto de `NFref` (1010)."""

    chaveAcesso: str = Field(pattern=f"^{PADRAO_CHAVE}$")
    nItem: str | None = Field(
        default=None,
        pattern=r"^(?:[1-9][0-9]?|[1-8][0-9]{2}|9[0-8][0-9]|990)$",
        description="item do documento referenciado (1 a 990)",
    )
    indRefPerda: str | None = Field(
        default=None,
        pattern=r"^[1-3]$",
        description="só na nota de débito de perda em estoque, ainda não montada (1331)",
    )


class ComplementosDoItem(Estrito):
    DFeReferenciado: list[DFeReferenciadoIn] | None = Field(default=None, max_length=99)
    cEAN: str | None = Field(
        default=None,
        pattern=r"^(?:SEM GTIN|[0-9]{8}|[0-9]{12,14})$",
        description=(
            "GTIN da unidade comercial (I03): dígito conferido (611). Omitido, sai SEM GTIN. Vai junto com cEANTrib (885 "
            "e 886); o prefixo GS1 é conferido na tabela do Portal (882 e 884); o cadastro no CCG fica com a SEFAZ"
        ),
    )
    cEANTrib: str | None = Field(
        default=None,
        pattern=r"^(?:SEM GTIN|[0-9]{8}|[0-9]{12,14})$",
        description="GTIN da unidade tributável (I12): dígito conferido (612). Omitido, sai SEM GTIN",
    )
    cBarra: str | None = Field(
        default=None,
        min_length=3,
        max_length=30,
        description="código de barras da unidade comercial fora do padrão GTIN (NT 2020.005 v1.21)",
    )
    cBarraTrib: str | None = Field(
        default=None, min_length=3, max_length=30, description="idem, da unidade tributável"
    )
    uTrib: str | None = Field(
        default=None,
        min_length=1,
        max_length=6,
        description="unidade tributável: vai com qTrib_dec e vUnTrib_dec. Sem os três, é a comercial",
    )
    qTrib_dec: str | None = Field(default=None, pattern=r"^[0-9]{1,11}(\.[0-9]{1,4})?$")
    vUnTrib_dec: str | None = Field(
        default=None,
        pattern=r"^[0-9]{1,11}(\.[0-9]{1,10})?$",
        description="na NF-e normal, vUnTrib x qTrib = vProd; diferença maior que um centavo sai com aviso (630)",
    )
    NVE: list[Annotated[str, Field(pattern=r"^[A-Z]{2}[0-9]{4}$")]] | None = Field(
        default=None, max_length=8
    )
    nFCI: str | None = Field(
        default=None,
        pattern=r"^[A-F0-9]{8}-[A-F0-9]{4}-[A-F0-9]{4}-[A-F0-9]{4}-[A-F0-9]{12}$",
        description="controle da Ficha de Conteúdo de Importação, em maiúsculas",
    )
    nRECOPI: str | None = Field(
        default=None,
        pattern=r"^[0-9]{20}$",
        description="papel imune: só NF-e (348); fora da estrutura do RECOPI sai com aviso (350)",
    )
    infProdEmb: EmbalagemIn | None = None
    identProd: IdentProdIn | None = None
    tpCredPresIBSZFM: str | None = Field(
        default=None,
        pattern=r"^[0-4]$",
        description="classificação para subapuração do IBS na ZFM: só NF-e (1165) e emitente da área (1166)",
    )
    obsItem: ObsItemIn | None = None


class ComplementosDoDestinatario(Estrito):
    xCpl: Complemento | None = None
    fone: Fone | None = None
    ISUF: str | None = Field(
        default=None,
        pattern=r"^[0-9]{8,9}$",
        description="inscrição na SUFRAMA: só NF-e (730), com dígito válido (235), para AC, AM, RO, RR, Macapá e Santana (251)",
    )
    IM: InscricaoMunicipal | None = None
    cCIBObra: str | None = Field(
        default=None, min_length=12, max_length=12, description="cadastro imobiliário da obra"
    )
    gIdentificacaoAdicional: IdentificacaoAdicionalIn | None = None


class ComplementosDoDocumento(Estrito):
    vTotTribPorEsfera: VTotTribIn | None = Field(
        default=None,
        description=(
            "federal, estadual e municipal do valor aproximado dos tributos (Lei 12.741/2012; Decreto 8.264/2014, art. 2º), "
            "calculados por quem emite. Saem escritos no infCpl; a soma tem de ser igual a total.vTotTrib_cents"
        ),
    )
    entrega: LocalEntregaIn | None = None
    autXML: list[AutXmlNfeIn] | None = Field(default=None, max_length=10)
    compra: CompraIn | None = None
    dhSaiEnt: Annotated[AwareDatetime, AfterValidator(_no_leiaute)] | None = Field(
        default=None, description="saída ou entrada da mercadoria, com fuso: só NF-e (705)"
    )
    dPrevEntrega: date | None = Field(
        default=None,
        description=(
            "previsão de entrega (NT 2025.002-RTC v1.62, B10a): só NF-e normal ou de devolução, até 3 meses da saída e com "
            "modFrete 0, 2 ou 3"
        ),
    )
    cMunFGIBS: str | None = Field(
        default=None,
        pattern=r"^[0-9]{7}$",
        description="município de consumo: só NFC-e, obrigatório com indPres 5 (1005)",
    )
    tpImp: str | None = Field(
        default=None,
        pattern=r"^[0-9]$",
        description=(
            "formato do DANFE. NF-e: 0 sem DANFE, 1 retrato (o valor quando omitido), 2 paisagem, 3 simplificado, 6 "
            "Simplificado Tipo 2 (NT 2026.002 v1.11: as condições da NFC-e e o QR Code dela). NFC-e: 4 (omitido) ou 5 "
            "mensagem eletrônica. O PDF daqui não muda com ele: quando difere, a resposta traz o aviso "
            "DANFE_DIFERE_DO_TPIMP"
        ),
    )
    infAdFisco: str | None = Field(default=None, min_length=1, max_length=2000)
    obsCont: list[ObservacaoNfeIn] | None = Field(default=None, max_length=10)
    obsFisco: list[ObservacaoNfeIn] | None = Field(default=None, max_length=10)
    procRef: list[ProcRefNfeIn] | None = Field(default=None, max_length=100)
    agropecuario: AgropecuarioIn | None = None


__all__ = [
    "AutXmlNfeIn",
    "CombIn",
    "ComplementosDoDestinatario",
    "ComplementosDoDocumento",
    "ComplementosDoItem",
    "CompraIn",
    "DFeReferenciadoIn",
    "EmitenteV2In",
    "LocalEntregaIn",
    "ObservacaoNfeIn",
    "RetTribNfeIn",
]
