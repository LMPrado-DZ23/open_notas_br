"""Pedido do contrato v2 com tributos **já calculados pelo cliente** (ONB-010 a ONB-015, ONB-100 a ONB-102, ONB-110).

Regra central: o serviço **valida e monta o XML; nunca recalcula nem corrige**. Um número que veio no
pedido vai para o XML como veio, ou o pedido é recusado com o motivo. Os totais do grupo W são somados pelo
motor (`app.nfe.totais`) e **conferidos** contra os informados: divergência é `422 TOTAL_DIVERGENTE`.

Unidades (ONB-011): dinheiro em centavos (`_cents`), alíquota em partes por milhão (`_ppm`, 1 % = 10 000),
quantidade e valores por unidade em texto decimal (`_dec`). Nomes de campo = tag do leiaute + sufixo
(ONB-012); a conversão para o XML é mecânica (`_arvore`).

Conferências, cada uma com código próprio, todas juntas antes de recusar:

1. esquema (Pydantic, `extra="forbid"`: campo desconhecido é recusado, nunca ignorado);
2. `CAPACIDADE_INDISPONIVEL` — grupo do leiaute que o motor ainda não monta (lista em `INDISPONIVEIS`);
3. `REGRA_LEIAUTE` — estrutura do XSD (grupo por CST, obrigatórios, escolhas, enumerações, formatos;
   `app.nfe.leiaute`), regras do MOC conferíveis sem a autoridade (`app.contrato_v2.regras`) e CST, cClassTrib e
   alíquota do IBS/CBS pelas tabelas oficiais na data da emissão (`app.rtc.nfe`);
4. `TRIBUTO_INCONSISTENTE` — `v == arredonda_par(base x alíquota)` onde o leiaute define essa fórmula
   (ABNT NBR 5891, empate para o par, identificador `nbr5891-half-even-v1`); na devolução, o IPI do item
   aceita até 5 centavos de diferença (ADR-028), e o PIS, a COFINS, o ICMS do CST 51 e o FCP do DIFAL, 1 (ADR-029);
5. `TOTAL_DIVERGENTE` — cada total informado é a soma calculada pelo motor; total aplicável não informado
   também diverge (ausência não vira zero);
6. XSD oficial, depois de montar (em `app.nfe.servico`).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field

from app.contrato_v2 import (
    regras,
    regras_cfop,
    regras_combustivel,
    regras_complementos,
    regras_dfe_item,
    regras_grupos,
    regras_referencias,
    regras_rtc,
)
from app.contrato_v2.complementos import (
    CombIn,
    ComplementosDoDestinatario,
    ComplementosDoDocumento,
    ComplementosDoItem,
    EmitenteV2In,
    ObservacaoNfeIn,
    RetTribNfeIn,
)
from app.contrato_v2.contingencia import EntradaEmContingencia
from app.contrato_v2.grupos import (
    MILHAO,
    Centavos,
    CobrIn,
    CofinsIn,
    CofinsStIn,
    Decimal_,
    DiIn,
    Estrito,
    IbsCbsIn,
    IcmsIn,
    IcmsPrevistoNfeIn,
    IcmsUfDestIn,
    IiIn,
    ImpostoDevolIn,
    InfIntermedIn,
    IpiIn,
    IsIn,
    IssqnIn,
    NfRefIn,
    PagamentosVinculadosIn,
    PagIn,
    PisIn,
    PisStIn,
    TranspIn,
)
from app.contrato_v2.tipos import arredonda_par, produto_confere
from app.core.ambiente import ambiente_do_contrato_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.fiscal import FUSO_BRASILIA, dh_emi
from app.core.identificadores import Cnpj, CnpjOuCpf
from app.danfe.formatos import frase_das_esferas, moeda
from app.db.models.enums import AmbienteFiscal
from app.nfe import compra_gov as compra_governamental
from app.nfe import leiaute
from app.nfe.base import ConteudoPronto, Destinatario
from app.nfe.gerador import dados_destinatario, dados_emitente
from app.nfe.pedido import (
    ItemProntoIn,
    PedidoNfceProntoIn,
    PedidoNfeIn,
    PedidoNfeProntoIn,
    emitente_da_nota,
)
from app.nfe.totais import ZERO, calcular, valor_item
from app.nfe.totais import caminho as valor_em
from app.nfe.vigencias import ITEM_SOMA_IBS_CBS_IS
from app.rtc import nfe as rtc_nfe
from app.rtc.grupos import CompraGovIn
from app.rtc.regras import CompraGov
from app.rtc.simples_nfe import conferir_item_pelo_regime, conferir_regime_do_emitente

SEM_GTIN = regras_complementos.SEM_GTIN
REFERENCIA = r"^[A-Za-z0-9]{32}$"
FORMATO_DEC = re.compile(r"[0-9]{1,15}(\.[0-9]{1,10})?")
CENTAVO = Decimal("0.01")

#: Grupos do leiaute 4.00 que o motor **não** monta: o pedido que os traz recebe `409 CAPACIDADE_INDISPONIVEL`
#: com o nome da capacidade (nunca é emitido pela metade). Chave = campo do pedido; valor = motivo.
INDISPONIVEIS_DOCUMENTO = {
    "retirada": "local de retirada (grupo F) ainda não montado",
    "exporta": "exportação (grupo ZA) ainda não montada",
    "cana": "aquisição de cana (grupo ZC) ainda não montada",
    "cIndOp": (
        "indicador do local da operação (B25d, NT 2025.002-RTC v1.62): na NF-e, a tabela v1.03.00 só permite 010104 e "
        "010105, e os dois exigem o local de retirada (1110), ainda não montado"
    ),
    "infRespTec": (
        "responsável técnico (grupo ZD) não vem no pedido: o motor monta com os dados do tenant "
        "(PUT /v1/me/responsavel-tecnico)"
    ),
    "gPagAntecipado": (
        "grupo de antecipação de pagamento do cabeçalho: não deve mais ser preenchido (NT 2025.002-RTC v1.62, BC01-10, "
        "1290); o grupo do item (det/gPagAntecipado, VD01) ainda não é montado"
    ),
}
INDISPONIVEIS_ITEM = {
    "veicProd": "veículo novo (grupo JA) ainda não montado",
    "med": "medicamento (grupo K) ainda não montado",
    "arma": "armamento (grupo L) ainda não montado",
    "rastro": "rastreabilidade (grupo I80) ainda não montada",
    "detExport": "exportação do item (grupo I03) ainda não montada",
    "gCred": "crédito presumido do ICMS (gCred) ainda não montado",
    "infProdNFF": "produto da Nota Fiscal Fácil (NT 2021.002): só o aplicativo da NFF emite (tpEmis 3)",
}
#: Finalidades do XSD que o motor ainda não monta: nota de débito e de crédito exigem `tpNFDebito` e
#: `tpNFCredito` (NT 2025.002), que o pedido não tem.
FINALIDADES_INDISPONIVEIS = {
    "5": "nota de crédito (tpNFCredito)",
    "6": "nota de débito (tpNFDebito)",
}
#: Grupos do `IBSCBS` que o pedido monta, mas cujo cClassTrib só existe em nota de débito ou de crédito (UB14-60,
#: 1202): sem as finalidades 5 e 6, o pedido que os traz é recusado com `422 REGRA_LEIAUTE` (`app.rtc.nfe`).
_MOTIVO_UB14_60 = (
    "só na nota de débito ou de crédito (finNFe 5 e 6), ainda não montada: cClassTrib {} (NT 2025.002-RTC v1.62, "
    "UB14-60, 1202)"
)
SO_EM_DEBITO_OU_CREDITO = {
    "gTransfCred": _MOTIVO_UB14_60.format("800001 e 800002"),
    "gAjusteCompet": _MOTIVO_UB14_60.format("811001 a 811003"),
    "gCredPresIBSZFM": _MOTIVO_UB14_60.format("810001"),
}

#: Limites que não são um campo do pedido: entram em `indisponiveis` das capacidades.
LIMITES = {
    "GTIN no CCG": "o Cadastro Centralizado de GTIN (9I03 e 9I12, NT 2021.003 v1.50) só a SEFAZ consulta",
    "atraso do dhEmi no varejo": (
        "a NFC-e e a NF-e com tpImp 6 em tpEmis 1, 6 ou 7 que chegam à SEFAZ mais de 5 minutos depois do dhEmi são "
        "rejeitadas (704, NT 2026.002 v1.11, B09-40): quem mede é o relógio dela, e o motor não confere"
    ),
    "alíquotas do IBS e da CBS monofásicos": (
        "a conta do gIBSCBSMono é conferida (quantidade ou base x alíquota), mas não a alíquota: a Tabela de Combustíveis "
        "Sujeitos à Tributação Monofásica do IBS e CBS e a de Valores de Referência ainda não foram publicadas (NT "
        "2025.002-RTC v1.62)"
    ),
    "mistura de etanol fora do obrigatório": (
        "o pBio das classes 620004 e 620005 (1043 e 1059) e a conta do gpBioDiferenca não são conferidos: a Tabela Índice de "
        "mistura do Biocombustível não está versionada"
    ),
    "dígito da IEST": (
        "a IE do substituto (211) não é conferida pela regra de cada UF: o roteiro de cálculo por UF não está versionado"
    ),
}
#: Limites e vedações que só a NF-e tem.
LIMITES_DA_NFE = {
    "cMunFGIBS": (
        "só NFC-e: o município do consumo vai sem o endereço do destinatário (NT 2025.002-RTC v1.62, B12a), que a NF-e "
        "sempre tem (MOC 7.0, Anexo I, E05-10, rejeição 726)"
    ),
    "tpImp=6 com tpEmis=9": (
        "NF-e com DANFE Simplificado Tipo 2 em contingência off-line (NT 2026.002 v1.11) ainda não montada: use tpEmis 1, "
        "4, 5, 6 ou 7"
    ),
    "PDF do tpImp": (
        "o PDF daqui não segue o tpImp: o formato a4 sai sempre em paisagem e não há impresso do Simplificado Tipo 2; a "
        "emissão devolve o aviso DANFE_DIFERE_DO_TPIMP"
    ),
}

COMPRA_GOV_NFE = (
    "gCompraGov (tpEnteGov 1 a 6, tpOperGov 1 a 4, refDFeAnt) com gTribCompraGov no item e ICMSPrevistoPagtoAntecip no "
    "tpOperGov 4 (NT 2025.002-RTC v1.62, BB e UB82a; NT 2026.008 v1.02, NB01)"
)
#: O que só a NF-e tem dos campos complementares.
COMPLEMENTOS_NFE = [
    "dhSaiEnt e dPrevEntrega; tpImp 0, 1, 2, 3 e 6 (DANFE Simplificado Tipo 2, com o QR Code da NFC-e: NT 2026.002 v1.11)",
    "IEST e gContranotaPR no emitente, ISUF no destinatário",
    "compra (nota de empenho, pedido e contrato)",
    "DFeReferenciado no item (NT 2025.002-RTC v1.62, VC01 a VC04)",
    "nRECOPI e tpCredPresIBSZFM no produto",
]
#: O que só a NFC-e tem.
TP_IMP_NFCE = "tpImp 4 e 5"
MUNICIPIO_NFCE = "cMunFGIBS com indPres 5 (NT 2025.002-RTC v1.62)"
CAPACIDADES: dict[str, list[Any]] = {
    "grupos": [
        "ICMS (todos os grupos por CST e CSOSN do leiaute 4.00, ICMSPart, ICMSST)",
        "ICMSUFDest",
        "IPI (IPITrib, IPINT)",
        "II e DI/adi",
        "ISSQN e ISSQNtot",
        "PIS e COFINS (Aliq, Qtde, NT, Outr) e PISST/COFINSST",
        "IS e ISTot",
        "IBSCBS (gIBSCBS com gRedBC e indTransicao408, gIBSCBSMono, gTribSN, gEstornoCred com dPerda, gCredPresOper "
        "com xDecPag) e IBSCBSTot, com CST, cClassTrib e alíquota conferidos nas tabelas oficiais",
        "vItem por item e vNFTot (NT 2025.002-RTC v1.62: obrigatórios com IBS/CBS a partir de 26/04/2027)",
        "nDPI e indBemMovelUsado 1 a 3 no produto (NT 2025.002-RTC v1.62)",
        "tpRegimeIBSCBS no emitente e cAtivSN no produto (NT 2026.005 v1.01, Simples Nacional)",
        "impostoDevol",
        "vFrete, vSeg, vDesc, vOutro por item",
        "transp (transporta, retTransp, veicTransp, reboque, vagao, balsa, vol)",
        "vUnComLiq, vProdLiq e vProdLiqTot (NT 2026.008 v1.02)",
        "emit/tpRegimeIBSCBS e cAtivSN por item, com a tabela CRT x regime x grupos (NT 2026.005 v1.01)",
        "pag (detPag com card, vTroco)",
        "cobr (fat e dup; só NF-e)",
        "gPgtoVinc (vinculação com a transação de pagamento, NT 2026.006 v1.02)",
        "NFref (refNFe, refNFeSig e refCTe; refNF, refNFP e refECF só em nota emitida antes de 05/10/2026, NT 2026.002 "
        "v1.11)",
        COMPRA_GOV_NFE,
        "finNFe 1 a 4, tpNF, idDest, indFinal, indPres, indIntermed, infIntermed",
        "NFC-e sem destinatário (consumidor não identificado)",
        "GTIN com dígito e prefixo GS1 conferidos (cEAN, cEANTrib) e cBarra, cBarraTrib (NT 2021.003 v1.50 e NT 2020.005 "
        "v1.21)",
        "uTrib, qTrib e vUnTrib diferentes da unidade comercial, com a uTrib por NCM conferida no comércio exterior (817)",
        "NVE, nFCI, infProdEmb, identProd e obsItem no item",
        "comb (CIDE, encerrante, pBio, origComb), com o código da ANP, a unidade, o CST e o ICMS monofásico conferidos nas "
        "tabelas do Portal (NT 2023.001 v1.60)",
        "xFant, xCpl, fone, IM, CNAE e gIdentificacaoAdicional no emitente; xCpl, fone, IM, cCIBObra e "
        "gIdentificacaoAdicional no destinatário",
        "entrega (local de entrega diferente do endereço do destinatário) e autXML (até 10 autorizados)",
        "retTrib; infAdFisco, obsCont, obsFisco e procRef com tpAto (NT 2021.004 v1.35), com aviso do regime especial fora "
        "do padrão da UF (941)",
        "agropecuario: receituário de defensivo ou guia de trânsito (NT 2024.003 v1.10)",
        *COMPLEMENTOS_NFE,
    ],
    "indisponiveis": [
        *(
            {"capacidade": nome, "motivo": motivo}
            for nome, motivo in {
                **INDISPONIVEIS_DOCUMENTO,
                **INDISPONIVEIS_ITEM,
                **SO_EM_DEBITO_OU_CREDITO,
                **LIMITES,
                **LIMITES_DA_NFE,
            }.items()
        ),
        *(
            {"capacidade": f"finNFe={codigo}", "motivo": motivo}
            for codigo, motivo in FINALIDADES_INDISPONIVEIS.items()
        ),
    ],
}
#: O que a NFC-e não aceita do que a NF-e aceita, com a regra que o veda.
VEDADOS_NFCE = {
    "compra": "vedado na NFC-e: MOC 7.0, Anexo I, ZB01-10 (rejeição 762)",
    "DFeReferenciado": "vedado na NFC-e: NT 2025.002-RTC v1.62, VC01-10 (rejeição 708)",
    "gCompraGov": "vedado na NFC-e: NT 2025.002-RTC v1.62, BB01-10 (rejeição 1006)",
    "ICMSPrevistoPagtoAntecip": "vedado na NFC-e: NT 2026.008 v1.02, NB01-10 (rejeição 1280)",
    "dhSaiEnt": "vedado na NFC-e: MOC 7.0, Anexo I, B10-10 (rejeição 705)",
    "dPrevEntrega": "vedado na NFC-e: NT 2025.002-RTC v1.62, B10a-10 (rejeição 1153)",
    "IEST": "vedado na NFC-e: MOC 7.0, Anexo I, C18-10 (rejeição 718)",
    "gContranotaPR": "vedado na NFC-e: NT 2025.002-RTC v1.62, C26-10 (rejeição 1295)",
    "ISUF": "vedado na NFC-e: MOC 7.0, Anexo I, E18-10 (rejeição 730)",
    "nRECOPI": "vedado na NFC-e: MOC 7.0, Anexo I, LB01-10 (rejeição 348)",
    "tpCredPresIBSZFM": "vedado na NFC-e: NT 2025.002-RTC v1.62, I05k-10 (rejeição 1165)",
}
CAPACIDADES_NFCE = {
    "grupos": [
        *(g for g in CAPACIDADES["grupos"] if g not in {COMPRA_GOV_NFE, *COMPLEMENTOS_NFE}),
        TP_IMP_NFCE,
        MUNICIPIO_NFCE,
    ],
    "indisponiveis": [
        *(i for i in CAPACIDADES["indisponiveis"] if i["capacidade"] not in LIMITES_DA_NFE),
        *({"capacidade": nome, "motivo": motivo} for nome, motivo in VEDADOS_NFCE.items()),
    ],
}


class CalculoIn(Estrito):
    """Rastreio do cálculo feito pelo cliente (ONB-015): guardado e devolvido, nunca interpretado."""

    id: str = Field(min_length=1, max_length=64)
    motor: str = Field(min_length=1, max_length=64)
    arredondamento: str = Field(min_length=1, max_length=64)


class DestinatarioV2In(ComplementosDoDestinatario):
    """Destinatário (grupo E). Endereço opcional só na NFC-e (MOC 7.0, Anexo I, 726/788).

    Exatamente um de `documento` (CPF ou CNPJ) e `idEstrangeiro` (operação com o exterior).
    """

    documento: CnpjOuCpf | None = None
    idEstrangeiro: str | None = Field(default=None, max_length=20)
    nome: str | None = Field(default=None, min_length=1, max_length=60)
    logradouro: str | None = Field(default=None, min_length=1, max_length=60)
    numero: str | None = Field(default=None, min_length=1, max_length=60)
    bairro: str | None = Field(default=None, min_length=1, max_length=60)
    municipio: str | None = Field(default=None, min_length=1, max_length=60)
    codigo_municipio: str | None = Field(default=None, pattern=r"^[0-9]{7}$")
    uf: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    cep: str | None = Field(default=None, pattern=r"^[0-9]{8}$")
    cPais: str | None = Field(default=None, pattern=r"^[0-9]{1,4}$")
    xPais: str | None = Field(default=None, min_length=1, max_length=60)
    indIEDest: str = Field(pattern=r"^[0-9]$")
    IE: str | None = Field(default=None, min_length=2, max_length=14)
    email: str | None = Field(default=None, min_length=1, max_length=60)


class ItemV2In(ComplementosDoItem):
    cProd: str = Field(min_length=1, max_length=60)
    xProd: str = Field(min_length=1, max_length=120)
    NCM: str = Field(pattern=r"^[0-9]{8}$")
    CEST: str | None = Field(default=None, pattern=r"^[0-9]{7}$")
    nDPI: str | None = Field(
        default=None,
        pattern=r"^20[0-9]{13}$",
        description="número do DPI na internação (NT 2025.002-RTC v1.62, I07); só NF-e, com grupo II",
    )
    indBemMovelUsado: str | None = Field(
        default=None,
        pattern=r"^[123]$",
        description="1 bem móvel usado (art. 171), 2 venda e 3 revenda de bem de capital usado (arts. 406/407)",
    )
    cAtivSN: Literal["01", "02", "03", "04", "90"] | None = Field(
        default=None,
        description=(
            "código de atividade do Simples (NT 2026.005 v1.01, I17d): 01 revenda ou venda de industrializado próprio "
            "(Anexo I), 02 outros bens sem ICMS (Anexo I), 03 e 04 os mesmos com industrialização incentivada na ZFM "
            "(Anexo II), 90 operação não tributável. Só CRT 1 ou 2, ou CRT 3 com tpRegimeIBSCBS 2, 3 ou 4"
        ),
    )
    indEscala: str | None = Field(default=None, pattern=r"^[SN]$")
    CNPJFab: Cnpj | None = None
    cBenef: str | None = Field(default=None, min_length=8, max_length=10)
    EXTIPI: str | None = Field(default=None, pattern=r"^[0-9]{2,3}$")
    CFOP: str = Field(pattern=r"^[0-9]{4}$")
    uCom: str = Field(min_length=1, max_length=6)
    qCom_dec: str = Field(pattern=r"^[0-9]{1,11}(\.[0-9]{1,4})?$")
    vUnCom_cents: Centavos | None = None
    vUnCom_dec: str | None = Field(default=None, pattern=r"^[0-9]{1,11}(\.[0-9]{1,10})?$")
    vProd_cents: Centavos
    vFrete_cents: Centavos | None = None
    vSeg_cents: Centavos | None = None
    vDesc_cents: Centavos = 0
    vOutro_cents: Centavos | None = None
    indTot: str = Field(pattern=r"^[0-9]$")
    DI: list[DiIn] | None = Field(default=None, max_length=100)
    xPed: str | None = Field(default=None, min_length=1, max_length=15)
    nItemPed: str | None = Field(default=None, pattern=r"^[0-9]{1,6}$")
    vTotTrib_cents: Centavos | None = None
    ICMS: IcmsIn | None = None
    ICMSPrevistoPagtoAntecip: IcmsPrevistoNfeIn | None = Field(
        default=None,
        description="no lugar do ICMS, só com gCompraGov/tpOperGov 4 (NT 2026.008 v1.02, NB01)",
    )
    IPI: IpiIn | None = None
    II: IiIn | None = None
    ISSQN: IssqnIn | None = None
    PIS: PisIn | None = None
    PISST: PisStIn | None = None
    COFINS: CofinsIn | None = None
    COFINSST: CofinsStIn | None = None
    ICMSUFDest: IcmsUfDestIn | None = None
    IS: IsIn | None = None
    IBSCBS: IbsCbsIn | None = None
    impostoDevol: ImpostoDevolIn | None = None
    infAdProd: str | None = Field(default=None, min_length=1, max_length=500)
    comb: CombIn | None = None
    veicProd: Any | None = Field(
        default=None, description="não montado: 409 CAPACIDADE_INDISPONIVEL"
    )
    med: Any | None = Field(default=None, description="não montado: 409")
    arma: Any | None = Field(default=None, description="não montado: 409")
    rastro: Any | None = Field(default=None, description="não montado: 409")
    detExport: Any | None = Field(default=None, description="não montado: 409")
    gCred: Any | None = Field(default=None, description="não montado: 409")
    infProdNFF: Any | None = Field(default=None, description="não montado: 409")
    vItem_cents: Centavos | None = Field(
        default=None,
        description=(
            "valor total do item (NT 2025.002-RTC v1.62, VB01): conferido pela fórmula da VB01-10, que soma IBS, CBS e "
            "IS na nota emitida desde 01/01/2027 (NT 2026.008 v1.02); não conferido na importação (CFOP 3xxx) desde "
            "2027; obrigatório no item com gIBSCBS a partir de 26/04/2027 (VB01-05)"
        ),
    )
    vUnComLiq_dec: str | None = Field(
        default=None,
        pattern=r"^[0-9]{1,11}(\.[0-9]{1,10})?$",
        description="valor unitário sem tributos (NT 2026.008 v1.02, I11b); vai junto com vProdLiq_cents",
    )
    vProdLiq_cents: Centavos | None = Field(
        default=None,
        description=(
            "valor líquido do item, sem tributos (NT 2026.008 v1.02, I11c): vUnComLiq x qCom, com tolerância de um "
            "centavo na NF-e normal (1279); com ele, total.vProdLiqTot_cents é a soma dos itens (1282 e 1283)"
        ),
    )


class IssqnTotIn(Estrito):
    """Totais do ISSQN informados. `dCompet` e `cRegTrib` não são soma: vão para o XML como vieram."""

    vServ_cents: Centavos | None = None
    vBC_cents: Centavos | None = None
    vISS_cents: Centavos | None = None
    vPIS_cents: Centavos | None = None
    vCOFINS_cents: Centavos | None = None
    dCompet: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    vDeducao_cents: Centavos | None = None
    vOutro_cents: Centavos | None = None
    vDescIncond_cents: Centavos | None = None
    vDescCond_cents: Centavos | None = None
    vISSRet_cents: Centavos | None = None
    cRegTrib: str | None = Field(default=None, pattern=r"^[0-9]$")


class IsTotIn(Estrito):
    vIS_cents: Centavos


class TotalV2In(Estrito):
    """Totais **informados** pelo cliente; o motor soma os itens e confere cada um (nunca corrige)."""

    vProdLiqTot_cents: Centavos | None = Field(
        default=None,
        description="soma dos vProdLiq dos itens (NT 2026.008 v1.02, W01a); obrigatório quando algum item o informa",
    )
    vBC_cents: Centavos
    vICMS_cents: Centavos
    vICMSDeson_cents: Centavos | None = None
    vFCPUFDest_cents: Centavos | None = None
    vICMSUFDest_cents: Centavos | None = None
    vICMSUFRemet_cents: Centavos | None = None
    vFCP_cents: Centavos | None = None
    vBCST_cents: Centavos | None = None
    vST_cents: Centavos | None = None
    vFCPST_cents: Centavos | None = None
    vFCPSTRet_cents: Centavos | None = None
    qBCMono_dec: Decimal_ | None = None
    vICMSMono_cents: Centavos | None = None
    qBCMonoReten_dec: Decimal_ | None = None
    vICMSMonoReten_cents: Centavos | None = None
    qBCMonoRet_dec: Decimal_ | None = None
    vICMSMonoRet_cents: Centavos | None = None
    vProd_cents: Centavos
    vFrete_cents: Centavos | None = None
    vSeg_cents: Centavos | None = None
    vDesc_cents: Centavos
    vII_cents: Centavos | None = None
    vIPI_cents: Centavos | None = None
    vIPIDevol_cents: Centavos | None = None
    vPIS_cents: Centavos
    vCOFINS_cents: Centavos
    vOutro_cents: Centavos | None = None
    vNF_cents: Centavos
    vTotTrib_cents: Centavos | None = None
    ISSQNtot: IssqnTotIn | None = None
    ISTot: IsTotIn | None = None
    retTrib: RetTribNfeIn | None = None
    IBSCBSTot: dict[str, Any] | None = Field(
        default=None, description="árvore do IBSCBSTot com as tags do leiaute + sufixo de unidade"
    )
    vNFTot_cents: Centavos | None = Field(
        default=None,
        description=(
            "total da NF-e com IBS/CBS/IS = soma dos vItem (NT 2025.002-RTC v1.62, W60-10); obrigatório com IBSCBSTot "
            "a partir de 26/04/2027 (W60-05)"
        ),
    )


class NfceV2In(Estrito):
    """Dados próprios da NFC-e: URLs públicas da UF para o QR Code v3 e a consulta pela chave. Na NF-e, só com `tpImp` 6."""

    url_qrcode: str | None = Field(
        default=None,
        min_length=1,
        max_length=1000,
        description="omitida, o motor usa a da fonte oficial vigente da UF (app/nfe/qrcode_uf.py)",
    )
    url_consulta: str | None = Field(
        default=None,
        min_length=21,
        max_length=85,
        description="urlChave; omitida, sai a da fonte oficial, como a página mostra",
    )


class PedidoV2In(EntradaEmContingencia, ComplementosDoDocumento):
    """Pedido de emissão de NF-e ou NFC-e no contrato v2."""

    referencia: str = Field(
        pattern=REFERENCIA, description="32 caracteres [A-Za-z0-9] gerados pelo cliente"
    )
    substitui_referencia: str | None = Field(
        default=None,
        pattern=REFERENCIA,
        description=(
            "referência da tentativa anterior que terminou SEM nota (rejeitada ou erro de envio); liga as "
            "duas tentativas no histórico. Não é substituição fiscal de documento (não gera NFref)"
        ),
    )
    ambiente: Literal["simulacao", "homologacao", "producao"]
    tpEmis: Literal["1", "4", "5", "6", "7", "9"] = Field(
        default="1",
        description=(
            "forma de emissão (faz parte da chave): 1 normal; NF-e: 4 EPEC, 5 FS-DA, 6 SVC-AN, 7 SVC-RS; NFC-e: 9 off-line e, "
            "só em SP, 4 EPEC. Diferente de 1 exige dhCont e xJust"
        ),
    )
    calculo: CalculoIn
    dhEmi: AwareDatetime | None = Field(default=None, description="ISO 8601 com fuso")
    natOp: str = Field(min_length=1, max_length=60)
    serie: int = Field(default=1, ge=1, le=999)
    tpNF: str = Field(pattern=r"^[0-9]$")
    idDest: str | None = Field(
        default=None,
        pattern=r"^[0-9]$",
        description="sem valor: 1 quando a UF do destinatário é a do emitente, senão 2 (contrato anterior)",
    )
    finNFe: str = Field(pattern=r"^[0-9]$")
    indFinal: str = Field(pattern=r"^[0-9]$")
    indPres: str = Field(pattern=r"^[0-9]$")
    indIntermed: str | None = Field(default=None, pattern=r"^[0-9]$")
    NFref: list[NfRefIn] | None = Field(default=None, max_length=999)
    emitente: EmitenteV2In
    destinatario: DestinatarioV2In | None = None
    itens: list[ItemV2In] = Field(min_length=1, max_length=990)
    total: TotalV2In
    transp: TranspIn
    pag: PagIn
    infIntermed: InfIntermedIn | None = None
    infCpl: str | None = Field(default=None, max_length=5000)
    nfce: NfceV2In | None = None
    #: Só em `simulacao`: escolhe o desfecho da SEFAZ simulada (para o cliente testar cada caminho).
    cenario_simulacao: (
        Literal["autorizar", "autorizar_com_alerta", "rejeitar", "denegar", "sem_resposta"] | None
    ) = None
    cobr: CobrIn | None = None
    gPgtoVinc: PagamentosVinculadosIn | None = None
    retirada: Any | None = Field(default=None, description="não montado: 409")
    exporta: Any | None = Field(default=None, description="não montado: 409")
    cana: Any | None = Field(default=None, description="não montado: 409")
    cIndOp: Any | None = Field(default=None, description="não montado: 409")
    infRespTec: Any | None = Field(
        default=None,
        description="vem da configuração do tenant (PUT /v1/me/responsavel-tecnico); no pedido: 409",
    )
    gCompraGov: CompraGovIn | None = Field(
        default=None,
        description="compra governamental (NT 2025.002-RTC v1.62, BB01): só na NF-e; na NFC-e, 422 (rejeição 1006)",
    )
    gPagAntecipado: Any | None = Field(default=None, description="não montado: 409")


@dataclass(frozen=True, slots=True)
class PedidoConvertido:
    """O pedido já conferido, no formato do gerador existente (o conteúdo fiscal viaja no pedido)."""

    pedido: PedidoNfeIn
    conteudo: ConteudoPronto
    dh_emissao: datetime | None


def hash_canonico(dados: dict[str, object]) -> str:
    """sha256 do JSON canônico (chaves ordenadas, sem espaço). Mesmo pedido, mesmo hash."""
    texto = json.dumps(dados, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


class _Coletor:
    """Junta todas as divergências de um código antes de recusar: o cliente corrige tudo de uma vez."""

    def __init__(self) -> None:
        self.itens: dict[CodigoErro, list[dict[str, object]]] = {}

    def add(self, codigo: CodigoErro, **detalhe: object) -> None:
        self.itens.setdefault(codigo, []).append(detalhe)

    def levantar(self) -> None:
        for codigo in (
            CodigoErro.PEDIDO_INVALIDO,
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            CodigoErro.REGRA_LEIAUTE,
            CodigoErro.TRIBUTO_INCONSISTENTE,
            CodigoErro.TOTAL_DIVERGENTE,
        ):
            if codigo in self.itens:
                detalhes = self.itens[codigo]
                raise ErroDeCliente(
                    codigo,
                    detalhe=f"{len(detalhes)} divergência(s); veja `detalhes`",
                    detalhes=detalhes,
                )


# ----------------------------------------------------------------------------------- unidades


def _valor(chave: str, valor: object, onde: str, erros: _Coletor) -> tuple[str, object] | None:
    """Converte `campo_sufixo` em `(tag, valor no XML)`. Campo de árvore livre com tipo errado é recusado."""
    for sufixo, divisor, limite in (("_cents", 2, 10**15), ("_ppm", 4, 10 * MILHAO)):
        if chave.endswith(sufixo):
            if isinstance(valor, bool) or not isinstance(valor, int) or not 0 <= valor <= limite:
                erros.add(
                    CodigoErro.PEDIDO_INVALIDO, campo=onde, esperado=f"inteiro de 0 a {limite}"
                )
                return None
            return chave[: -len(sufixo)], Decimal(valor).scaleb(-divisor)
    if chave.endswith("_dec"):
        # Mesmo formato dos campos `_dec` modelados: sem expoente, até 15 inteiros e 10 casas.
        if not isinstance(valor, str) or not FORMATO_DEC.fullmatch(valor):
            erros.add(
                CodigoErro.PEDIDO_INVALIDO,
                campo=onde,
                esperado="texto decimal 0-15 inteiros, 0-10 casas",
            )
            return None
        return chave[:-4], Decimal(valor)
    if not isinstance(valor, str | Mapping | list):
        erros.add(CodigoErro.PEDIDO_INVALIDO, campo=onde, esperado="texto, grupo ou lista")
        return None
    return chave, valor


def _arvore(dados: Mapping[str, Any], onde: str, erros: _Coletor) -> dict[str, object]:
    """Pedido (nomes com sufixo) → árvore de tags com valores do XML. `None` e lista vazia somem."""
    arvore: dict[str, object] = {}
    for chave, bruto in dados.items():
        if bruto is None or bruto == []:
            continue
        caminho = f"{onde}.{chave}" if onde else chave
        convertido = _valor(chave, bruto, caminho, erros)
        if convertido is None:
            continue
        tag, valor = convertido
        if isinstance(valor, Mapping):
            valor = _arvore(valor, caminho, erros)
        elif isinstance(valor, list):
            valor = [
                _arvore(v, f"{caminho}[{i}]", erros) if isinstance(v, Mapping) else v
                for i, v in enumerate(valor, start=1)
            ]
        arvore[tag] = valor
    return arvore


def _modelo(modelo: BaseModel | None, onde: str, erros: _Coletor) -> dict[str, object] | None:
    if modelo is None:
        return None
    return _arvore(modelo.model_dump(exclude_none=True), onde, erros)


def _grupo(modelo: BaseModel | None, onde: str, erros: _Coletor) -> dict[str, object] | None:
    """Como `_modelo`, para o grupo em que tudo é opcional: vazio, sairia uma tag sem conteúdo no XML."""
    arvore = _modelo(modelo, onde, erros)
    if arvore == {}:
        erros.add(CodigoErro.PEDIDO_INVALIDO, campo=onde, esperado="ao menos um campo do grupo")
    return arvore


def _observacao(observacao: ObservacaoNfeIn) -> dict[str, object]:
    return {"@xCampo": observacao.xCampo, "xTexto": observacao.xTexto}


# ----------------------------------------------------------------------------------- produto e impostos


def _conferir_produto(item: ItemV2In, n: int, erros: _Coletor) -> Decimal:
    """Confere `vProd = qCom x vUnCom` e devolve o valor unitário em reais."""
    if (item.vUnCom_cents is None) == (item.vUnCom_dec is None):
        erros.add(
            CodigoErro.PEDIDO_INVALIDO,
            item=n,
            campo="vUnCom",
            esperado="exatamente um de vUnCom_cents ou vUnCom_dec",
        )
        return Decimal("0")
    unitario = (
        Decimal(item.vUnCom_cents) / 100
        if item.vUnCom_cents is not None
        else Decimal(str(item.vUnCom_dec))
    )
    quantidade = Decimal(item.qCom_dec)
    if quantidade <= 0:
        erros.add(CodigoErro.PEDIDO_INVALIDO, item=n, campo="qCom_dec", esperado="> 0")
    exato = quantidade * unitario * 100
    if not produto_confere(item.vProd_cents, exato):
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            tag="vProd",
            regra="vProd = qCom x vUnCom, com tolerância de 1 centavo (MOC 7.0, Anexo I, I11-10 (629), nota *4)",
            esperado=arredonda_par(exato),
            recebido=item.vProd_cents,
        )
    if item.vDesc_cents > item.vProd_cents:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            tag="vDesc",
            regra="desconto do item não pode exceder vProd",
            esperado=f"<= {item.vProd_cents}",
            recebido=item.vDesc_cents,
        )
    return unitario


def _tributavel(
    item: ItemV2In, comercial: tuple[str, Decimal, Decimal], n: int, erros: _Coletor
) -> tuple[str, Decimal, Decimal]:
    """`uTrib`, `qTrib` e `vUnTrib`: os do pedido, ou os da unidade comercial."""
    if item.uTrib is None and item.qTrib_dec is None and item.vUnTrib_dec is None:
        return comercial
    if item.uTrib is None or item.qTrib_dec is None or item.vUnTrib_dec is None:
        erros.add(
            CodigoErro.PEDIDO_INVALIDO,
            item=n,
            campo="uTrib",
            esperado="uTrib, qTrib_dec e vUnTrib_dec juntos",
        )
        return comercial
    quantidade = Decimal(item.qTrib_dec)
    if quantidade <= 0:
        erros.add(CodigoErro.PEDIDO_INVALIDO, item=n, campo="qTrib_dec", esperado="> 0")
    return item.uTrib, quantidade, Decimal(item.vUnTrib_dec)


def _prod(item: ItemV2In, unitario: Decimal, erros: _Coletor, n: int) -> dict[str, object]:
    quantidade = Decimal(item.qCom_dec).quantize(Decimal("0.0001"))
    unitario_xml = unitario.quantize(Decimal("1E-10"))
    u_trib, q_trib, v_un_trib = _tributavel(item, (item.uCom, quantidade, unitario_xml), n, erros)
    prod: dict[str, object] = {
        "cProd": item.cProd,
        "cEAN": item.cEAN or SEM_GTIN,
        "xProd": item.xProd,
        "NCM": item.NCM,
        "CFOP": item.CFOP,
        "uCom": item.uCom,
        "qCom": quantidade,
        "vUnCom": unitario_xml,
        "vProd": Decimal(item.vProd_cents).scaleb(-2),
        "cEANTrib": item.cEANTrib or SEM_GTIN,
        "uTrib": u_trib,
        "qTrib": q_trib,
        "vUnTrib": v_un_trib,
        "indTot": item.indTot,
    }
    campos = ("CEST", "indEscala", "CNPJFab", "cBenef", "EXTIPI", "nDPI", "xPed", "nItemPed")
    complementos = ("cBarra", "cBarraTrib", "NVE", "nFCI", "nRECOPI", "tpCredPresIBSZFM")
    for campo in (*campos, "indBemMovelUsado", "cAtivSN", *complementos):
        valor = getattr(item, campo)
        if valor is not None and valor != []:
            prod[campo] = valor
    for campo in ("infProdEmb", "identProd", "comb"):
        grupo = _grupo(getattr(item, campo), f"itens[{n}].{campo}", erros)
        if grupo:
            prod[campo] = grupo
    # `vFrete`, `vSeg`, `vDesc` e `vOutro` são `TDec_1302Opc` no XSD: zero não é valor aceito, é ausência.
    for campo in ("vFrete", "vSeg", "vDesc", "vOutro"):
        valor = getattr(item, f"{campo}_cents")
        if valor:
            prod[campo] = Decimal(valor).scaleb(-2)
    if item.vUnComLiq_dec is not None:
        prod["vUnComLiq"] = Decimal(item.vUnComLiq_dec)
    if item.vProdLiq_cents is not None:
        prod["vProdLiq"] = Decimal(item.vProdLiq_cents).scaleb(-2)
    if item.DI:
        prod["DI"] = [
            _arvore(di.model_dump(exclude_none=True), f"itens[{n}].DI", erros) for di in item.DI
        ]
    return prod


def _escolher(
    pai: str, campo: str, dados: dict[str, object], n: int, erros: _Coletor
) -> str | None:
    codigo = str(dados[campo])
    nome, _ = leiaute.escolher_grupo(pai, campo, codigo, tuple(dados))
    if nome is None:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            tag=f"{pai.rpartition('/')[2]}/{campo}",
            regra=f"{campo} {codigo} não existe em nenhum grupo de {pai.rpartition('/')[2]} do XSD 4.00",
            esperado="código da enumeração do leiaute",
            recebido=codigo,
        )
    return nome


def _imposto(item: ItemV2In, n: int, erros: _Coletor) -> dict[str, object]:
    onde = f"itens[{n}]"
    imposto: dict[str, object] = {}
    if item.vTotTrib_cents is not None:
        imposto["vTotTrib"] = Decimal(item.vTotTrib_cents).scaleb(-2)
    if item.ICMS is not None:
        icms = _modelo(item.ICMS, f"{onde}.ICMS", erros) or {}
        if ("CST" in icms) == ("CSOSN" in icms):
            erros.add(
                CodigoErro.PEDIDO_INVALIDO,
                item=n,
                campo="ICMS",
                esperado="exatamente um de CST ou CSOSN",
            )
        else:
            campo = "CST" if "CST" in icms else "CSOSN"
            grupo = _escolher("det/imposto/ICMS", campo, icms, n, erros)
            if grupo is not None:
                imposto["ICMS"] = {grupo: icms}
    previsto = _modelo(item.ICMSPrevistoPagtoAntecip, f"{onde}.ICMSPrevistoPagtoAntecip", erros)
    if previsto is not None:
        if item.ICMS is not None:
            erros.add(
                CodigoErro.PEDIDO_INVALIDO,
                item=n,
                campo="ICMSPrevistoPagtoAntecip",
                esperado="só um de ICMS ou ICMSPrevistoPagtoAntecip",
            )
        imposto["ICMS"] = {"ICMSPrevistoPagtoAntecip": previsto}
    if item.IPI is not None:
        ipi = _modelo(item.IPI, f"{onde}.IPI", erros) or {}
        grupo = _escolher("det/imposto/IPI", "CST", ipi, n, erros)
        if grupo is not None:
            externos = {
                f.nome for f in leiaute.filhos(leiaute.elemento("det/imposto/IPI").conteudo)
            }
            imposto["IPI"] = {
                **{k: v for k, v in ipi.items() if k in externos},
                grupo: {k: v for k, v in ipi.items() if k not in externos},
            }
    for tag in ("II", "ISSQN"):
        valor = _modelo(getattr(item, tag), f"{onde}.{tag}", erros)
        if valor is not None:
            imposto[tag] = valor
    for tributo in ("PIS", "COFINS"):
        valor = _modelo(getattr(item, tributo), f"{onde}.{tributo}", erros)
        if valor is not None:
            grupo = _escolher(f"det/imposto/{tributo}", "CST", valor, n, erros)
            if grupo is not None:
                imposto[tributo] = {grupo: valor}
        st = _modelo(getattr(item, f"{tributo}ST"), f"{onde}.{tributo}ST", erros)
        if st is not None:
            imposto[f"{tributo}ST"] = st
    for tag in ("ICMSUFDest", "IS", "IBSCBS"):
        valor = _modelo(getattr(item, tag), f"{onde}.{tag}", erros)
        if valor is not None:
            imposto[tag] = valor
    return imposto


def _divergencias(divergencias: list[leiaute.Divergencia], erros: _Coletor, **onde: object) -> None:
    for divergencia in divergencias:
        if divergencia.problema == "unidade":
            erros.add(
                CodigoErro.PEDIDO_INVALIDO,
                **onde,
                campo=divergencia.caminho,
                esperado="número com sufixo _cents, _ppm ou _dec",
            )
            continue
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            **onde,
            tag=divergencia.caminho,
            regra=f"{divergencia.detalhe} (XSD leiaute 4.00, PL 010i)",
            esperado="presente" if divergencia.problema == "ausente" else "conforme o XSD",
            recebido=None if divergencia.problema == "ausente" else divergencia.problema,
        )


def _det(item: ItemV2In, n: int, unitario: Decimal, erros: _Coletor) -> dict[str, object]:
    det: dict[str, object] = {
        "prod": _prod(item, unitario, erros, n),
        "imposto": _imposto(item, n, erros),
    }
    devol = _modelo(item.impostoDevol, f"itens[{n}].impostoDevol", erros)
    if devol is not None:
        det["impostoDevol"] = devol
    if item.infAdProd is not None:
        det["infAdProd"] = item.infAdProd
    if item.obsItem is not None:
        observacoes = {
            tag: _observacao(observacao)
            for tag in ("obsCont", "obsFisco")
            if (observacao := getattr(item.obsItem, tag)) is not None
        }
        if not observacoes:
            erros.add(
                CodigoErro.PEDIDO_INVALIDO, item=n, campo="obsItem", esperado="obsCont ou obsFisco"
            )
        det["obsItem"] = observacoes
    if item.vItem_cents is not None:
        det["vItem"] = Decimal(item.vItem_cents).scaleb(-2)
    if item.DFeReferenciado:
        det["DFeReferenciado"] = [
            _arvore(r.model_dump(exclude_none=True), f"itens[{n}].DFeReferenciado", erros)
            for r in item.DFeReferenciado
        ]
    _divergencias(
        leiaute.conferir(leiaute.elemento("det"), {"@nItem": str(n), **det}), erros, item=n
    )
    return det


# ----------------------------------------------------------------------------------- documento


def _ide(pedido: PedidoV2In) -> dict[str, str]:
    ide = {
        "tpNF": pedido.tpNF,
        "finNFe": pedido.finNFe,
        "indFinal": pedido.indFinal,
        "indPres": pedido.indPres,
    }
    if pedido.idDest is not None:
        ide["idDest"] = pedido.idDest
    if pedido.indIntermed is not None:
        ide["indIntermed"] = pedido.indIntermed
    if pedido.dhSaiEnt is not None:
        ide["dhSaiEnt"] = dh_emi(pedido.dhSaiEnt)
    if pedido.dPrevEntrega is not None:
        ide["dPrevEntrega"] = pedido.dPrevEntrega.isoformat()
    if pedido.cMunFGIBS is not None:
        ide["cMunFGIBS"] = pedido.cMunFGIBS
    if pedido.tpImp is not None:
        ide["tpImp"] = pedido.tpImp
    return ide


def _emit(pedido: PedidoV2In, erros: _Coletor) -> dict[str, object]:
    """Tags do `emit` que o pedido acrescenta às da identificação da nota, conferidas no XSD com o grupo inteiro."""
    emitente = pedido.emitente
    emit: dict[str, object] = {
        tag: valor
        for tag in ("xFant", "IEST", "IM", "CNAE")
        if (valor := getattr(emitente, tag)) is not None
    }
    endereco = {t: v for t in ("xCpl", "fone") if (v := getattr(emitente, t)) is not None}
    if endereco:
        emit["enderEmit"] = endereco
    for tag in ("gIdentificacaoAdicional", "gContranotaPR"):
        grupo = _grupo(getattr(emitente, tag), f"emitente.{tag}", erros)
        if grupo:
            emit[tag] = grupo
    if emit:
        dados = dados_emitente(emitente_da_nota(emitente), emit)
        _divergencias(leiaute.conferir(leiaute.elemento("emit"), dados, onde="emit"), erros)
    return emit


def _inf_adic(pedido: PedidoV2In, erros: _Coletor) -> dict[str, object] | None:
    inf_adic: dict[str, object] = {}
    if pedido.infAdFisco is not None:
        inf_adic["infAdFisco"] = pedido.infAdFisco
    for tag in ("obsCont", "obsFisco"):
        observacoes = getattr(pedido, tag)
        if observacoes:
            inf_adic[tag] = [_observacao(observacao) for observacao in observacoes]
    if pedido.procRef:
        inf_adic["procRef"] = [p.model_dump(exclude_none=True) for p in pedido.procRef]
    if not inf_adic:
        return None
    _divergencias(leiaute.conferir(leiaute.elemento("infAdic"), inf_adic, onde="infAdic"), erros)
    return inf_adic


def _ret_trib(pedido: PedidoV2In, erros: _Coletor) -> dict[str, object]:
    """`retTrib`, fora da soma dos itens. Os valores são `TDec_1302Opc` no XSD: zero é ausência."""
    informado = _grupo(pedido.total.retTrib, "total.retTrib", erros) or {}
    return {tag: valor for tag, valor in informado.items() if valor}


#: `infCpl` do XSD do leiaute 4.00 (PL 010i): até 5000 caracteres.
_LIMITE_DO_INF_CPL = 5000


def _inf_cpl(pedido: PedidoV2In, erros: _Coletor) -> str | None:
    """`infCpl` do pedido, com as três partes dos tributos quando o cliente as informa (Decreto 8.264/2014, art. 2º,
    parágrafo único). O motor não calcula nenhuma: só confere que a soma é o total da nota."""
    partes = pedido.vTotTribPorEsfera
    if partes is None:
        return pedido.infCpl
    valores = (partes.vTotTribFed_cents, partes.vTotTribEst_cents, partes.vTotTribMun_cents)
    total = pedido.total.vTotTrib_cents
    if sum(valores) != total:
        erros.add(
            CodigoErro.TOTAL_DIVERGENTE,
            tag="vTotTribPorEsfera",
            regra="federal + estadual + municipal deve ser igual a total.vTotTrib_cents, o vTotTrib da nota",
            esperado=total,
            recebido=sum(valores),
        )
    texto = frase_das_esferas(*(moeda(Decimal(valor).scaleb(-2)) for valor in valores))
    completo = " ".join(filter(None, (pedido.infCpl, texto)))
    if len(completo) > _LIMITE_DO_INF_CPL:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            tag="infAdic/infCpl",
            regra="infCpl tem até 5000 caracteres (XSD leiaute 4.00), já com o texto dos tributos aproximados",
            esperado=f"infCpl com até {_LIMITE_DO_INF_CPL - len(texto) - 1} caracteres",
            recebido=len(pedido.infCpl or ""),
        )
    return completo


def id_dest_efetivo(pedido: PedidoV2In) -> str:
    if pedido.idDest is not None:
        return pedido.idDest
    dest = pedido.destinatario
    if dest is not None and dest.uf == "EX":
        # Endereço no exterior (MOC 7.0, Anexo I, E12-40: UF "EX") é operação com o exterior. Só o
        # `idEstrangeiro` não basta: o turista com passaporte na loja é operação interna (NFC-e).
        return "3"
    uf = dest.uf if dest else None
    return "1" if uf is None or uf == pedido.emitente.uf else "2"


def _destinatario(pedido: PedidoV2In, erros: _Coletor) -> Destinatario | None:
    dest = pedido.destinatario
    if dest is None:
        return None
    return Destinatario(
        documento=dest.documento or "",
        nome=dest.nome or "",
        logradouro=dest.logradouro or "",
        numero=dest.numero or "",
        bairro=dest.bairro or "",
        municipio=dest.municipio or "",
        codigo_municipio=dest.codigo_municipio or "",
        uf=dest.uf or "",
        cep=dest.cep or "",
        ie=dest.IE,
        email=dest.email,
        ind_ie_dest=dest.indIEDest,
        id_estrangeiro=dest.idEstrangeiro,
        codigo_pais=dest.cPais,
        pais=dest.xPais,
        complemento=dest.xCpl,
        fone=dest.fone,
        suframa=dest.ISUF,
        inscricao_municipal=dest.IM,
        cib_obra=dest.cCIBObra,
        identificacao_adicional=_grupo(
            dest.gIdentificacaoAdicional, "destinatario.gIdentificacaoAdicional", erros
        ),
    )


def _unidade(valor: Decimal | None, *, quantidade: bool) -> object:
    """Total no detalhe da recusa na unidade do pedido: centavos, ou texto decimal para quantidade."""
    if valor is None:
        return None
    return str(valor) if quantidade else int(valor * 100)


def _conferir_totais(
    calculado: Mapping[str, object],
    informado: Mapping[str, object],
    erros: _Coletor,
    prefixo: str = "",
) -> None:
    """Compara folha a folha. Total aplicável não informado diverge (exceto quando a soma é zero)."""
    for tag in sorted(set(calculado) | set(informado)):
        caminho = f"{prefixo}{tag}"
        esperado, recebido = calculado.get(tag), informado.get(tag)
        if isinstance(esperado, Mapping) or isinstance(recebido, Mapping):
            _conferir_totais(
                esperado if isinstance(esperado, Mapping) else {},
                recebido if isinstance(recebido, Mapping) else {},
                erros,
                f"{caminho}/",
            )
            continue
        if not isinstance(esperado, Decimal | type(None)) or not isinstance(
            recebido, Decimal | type(None)
        ):
            continue  # campo que não é soma (`dCompet`, `cRegTrib`)
        if esperado == recebido or (recebido or ZERO) == (esperado or ZERO) == 0:
            # Zero e ausência dizem o mesmo. O XML leva o total calculado: a tag que nenhum item gera não é escrita.
            continue
        quantidade = tag.startswith("q")
        if (
            quantidade
            and esperado is not None
            and recebido is not None
            and abs(esperado - recebido) <= CENTAVO
        ):
            continue  # NT 2023.001 v1.60, nota *4 (p. 42): um centésimo para mais ou para menos
        detalhe: dict[str, object] = {
            "tag": caminho,
            "esperado": _unidade(esperado, quantidade=quantidade),
            "recebido": _unidade(recebido, quantidade=quantidade),
        }
        if recebido is not None and not quantidade:
            detalhe["diferenca_cents"] = int((recebido - (esperado or ZERO)) * 100)
        erros.add(CodigoErro.TOTAL_DIVERGENTE, **detalhe)


def _v_item_devido(det: Mapping[str, object], emissao: date) -> Decimal:
    """`vItem` pela fórmula da data; na importação, o informado: a VB01-10 não se aplica a ela (NT 2026.008 v1.02,
    exceção 2). O motor segue a exceção desde a virada, para não mudar a conferência da nota de 2026."""
    com_ibs_cbs = ITEM_SOMA_IBS_CBS_IS.vale_em(emissao)
    informado = det["vItem"]
    if com_ibs_cbs and str(valor_em(det, "prod", "CFOP")).startswith("3"):
        assert isinstance(informado, Decimal)
        return informado
    return valor_item(det, com_ibs_cbs=com_ibs_cbs)


def _conferir_v_item(det: Mapping[str, object], n: int, emissao: date, erros: _Coletor) -> None:
    """VB01-10 (NT 2025.002-RTC v1.62): `vItem` informado é a soma dos valores que compõem o item."""
    recebido = det.get("vItem")
    if not isinstance(recebido, Decimal):
        return
    esperado = _v_item_devido(det, emissao)
    if recebido != esperado:
        erros.add(
            CodigoErro.TOTAL_DIVERGENTE,
            item=n,
            tag="vItem",
            regra="NT 2025.002-RTC v1.62, VB01-10 (1105): vItem difere da soma dos valores do item",
            esperado=_unidade(esperado, quantidade=False),
            recebido=_unidade(recebido, quantidade=False),
            diferenca_cents=int((recebido - esperado) * 100),
        )


def data_emissao(pedido: PedidoV2In) -> date:
    """Data da emissão para as regras com vigência, **em Brasília**: a do `dhEmi` convertido, ou hoje.

    As datas do cronograma da NT são datas de Brasília: `2027-04-26T02:00:00+00:00` é 25/04 às 23h em Brasília.
    """
    if pedido.dhEmi is not None:
        return pedido.dhEmi.astimezone(FUSO_BRASILIA).date()
    return datetime.now(FUSO_BRASILIA).date()


def _indisponiveis(pedido: PedidoV2In, erros: _Coletor) -> None:
    for campo, motivo in INDISPONIVEIS_DOCUMENTO.items():
        if getattr(pedido, campo) is not None:
            erros.add(
                CodigoErro.CAPACIDADE_INDISPONIVEL, tag=campo, capacidade=campo, motivo=motivo
            )
    for n, item in enumerate(pedido.itens, start=1):
        for campo, motivo in INDISPONIVEIS_ITEM.items():
            if getattr(item, campo) is not None:
                erros.add(
                    CodigoErro.CAPACIDADE_INDISPONIVEL,
                    item=n,
                    tag=campo,
                    capacidade=campo,
                    motivo=motivo,
                )
    if pedido.finNFe in FINALIDADES_INDISPONIVEIS:
        erros.add(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            tag="finNFe",
            capacidade=f"finNFe={pedido.finNFe}",
            motivo=FINALIDADES_INDISPONIVEIS[pedido.finNFe],
        )


def _pagamentos_vinculados(
    grupo: PagamentosVinculadosIn | None,
) -> dict[str, object] | None:
    if grupo is None:
        return None
    return {
        "gPgto": [
            {
                "@nPag": str(p.nPag),
                "@idTransacao": p.idTransacao,
                **p.model_dump(include={"tpMeioPgto", "CNPJReceb", "CNPJBasePSP"}),
            }
            for p in grupo.gPgto
        ]
    }


def _conferir_ide(ide: Mapping[str, str], erros: _Coletor) -> None:
    for tag, valor in ide.items():
        simples = leiaute.elemento(f"ide/{tag}").simples
        assert simples is not None
        if leiaute.formatar(valor, simples) is None:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                tag=tag,
                regra=f"valor fora da enumeração de {tag} (XSD leiaute 4.00, PL 010i)",
                esperado=sorted(simples.enumeracao or ()),
                recebido=valor,
            )


def converter(pedido: PedidoV2In, *, modelo_codigo: str) -> PedidoConvertido:
    """Confere o pedido inteiro e o converte para o gerador. Qualquer divergência recusa tudo."""
    erros = _Coletor()
    eh_nfce = modelo_codigo == "65"
    if eh_nfce and pedido.nfce is None:
        erros.add(
            CodigoErro.PEDIDO_INVALIDO,
            campo="nfce",
            esperado="obrigatório no modelo 65 (`{}` usa as URLs oficiais da UF)",
        )
    if not eh_nfce and pedido.nfce is not None and pedido.tpImp != "6":
        erros.add(CodigoErro.PEDIDO_INVALIDO, campo="nfce", esperado="ausente no modelo 55")
    if pedido.cenario_simulacao is not None and pedido.ambiente != "simulacao":
        erros.add(
            CodigoErro.PEDIDO_INVALIDO,
            campo="cenario_simulacao",
            esperado="somente com ambiente=simulacao",
        )
    _indisponiveis(pedido, erros)
    ide = _ide(pedido)
    _conferir_ide(ide, erros)
    nfref = [
        _arvore(r.model_dump(exclude_none=True), f"NFref[{i}]", erros)
        for i, r in enumerate(pedido.NFref or [], 1)
    ]
    for indice, ref in enumerate(nfref, start=1):
        _divergencias(
            leiaute.conferir(leiaute.elemento("ide/NFref"), ref, onde=f"NFref[{indice}]"), erros
        )
    compra_gov = _modelo(pedido.gCompraGov, "gCompraGov", erros)
    if pedido.destinatario is not None and (pedido.destinatario.documento is None) == (
        pedido.destinatario.idEstrangeiro is None
    ):
        erros.add(
            CodigoErro.PEDIDO_INVALIDO,
            campo="destinatario",
            esperado="exatamente um de documento ou idEstrangeiro",
        )
    emit = _emit(pedido, erros)
    destinatario = _destinatario(pedido, erros)
    dest = dados_destinatario(destinatario) if destinatario is not None else None
    if dest is not None:
        _divergencias(leiaute.conferir(leiaute.elemento("dest"), dest, onde="dest"), erros)

    unitarios = [_conferir_produto(item, n, erros) for n, item in enumerate(pedido.itens, start=1)]
    det = [
        _det(item, n, u, erros)
        for n, (item, u) in enumerate(zip(pedido.itens, unitarios, strict=True), 1)
    ]
    transp = _modelo(pedido.transp, "transp", erros) or {}
    _divergencias(leiaute.conferir(leiaute.elemento("transp"), transp, onde="transp"), erros)
    pag = _modelo(pedido.pag, "pag", erros) or {}
    _divergencias(leiaute.conferir(leiaute.elemento("pag"), pag, onde="pag"), erros)
    intermed = _modelo(pedido.infIntermed, "infIntermed", erros)
    if intermed is not None:
        _divergencias(
            leiaute.conferir(leiaute.elemento("infIntermed"), intermed, onde="infIntermed"), erros
        )

    cobr = _modelo(pedido.cobr, "cobr", erros)
    vinculados = _pagamentos_vinculados(pedido.gPgtoVinc)
    inf_adic = _inf_adic(pedido, erros)
    agropecuario = _grupo(pedido.agropecuario, "agropecuario", erros)
    entrega = _modelo(pedido.entrega, "entrega", erros)
    compra = _grupo(pedido.compra, "compra", erros)
    aut_xml = [
        _arvore(a.model_dump(exclude_none=True), f"autXML[{i}]", erros)
        for i, a in enumerate(pedido.autXML or [], 1)
    ]
    for indice, autorizado in enumerate(aut_xml, start=1):
        _divergencias(
            leiaute.conferir(leiaute.elemento("autXML"), autorizado, onde=f"autXML[{indice}]"),
            erros,
        )
    for tag, grupo in (
        ("cobr", cobr),
        ("gPgtoVinc", vinculados),
        ("agropecuario", agropecuario),
        ("entrega", entrega),
        ("compra", compra),
    ):
        if grupo is not None:
            _divergencias(leiaute.conferir(leiaute.elemento(tag), grupo, onde=tag), erros)

    ret_trib = _ret_trib(pedido, erros)
    informado = _modelo(pedido.total, "total", erros) or {}
    informado.pop("retTrib", None)
    grupos_total = ("vProdLiqTot", "ISSQNtot", "ISTot", "IBSCBSTot", "vNFTot")
    arvore_informada = {
        "ICMSTot": {k: v for k, v in informado.items() if k not in grupos_total},
        **{k: v for k, v in informado.items() if k in grupos_total},
    }
    for caminho in leiaute.sem_unidade(leiaute.elemento("total"), arvore_informada):
        # Total informado como texto ficaria fora da conferência (que compara números): recusar.
        erros.add(
            CodigoErro.PEDIDO_INVALIDO,
            campo=f"total/{caminho}",
            esperado="número com sufixo _cents, _ppm ou _dec",
        )
    issqn_informado = informado.get("ISSQNtot")
    issqn_extra = {
        k: v
        for k, v in (issqn_informado.items() if isinstance(issqn_informado, Mapping) else ())
        if k in {"dCompet", "cRegTrib"}
    }
    if CodigoErro.PEDIDO_INVALIDO in erros.itens:
        # Valor sem unidade ou de tipo errado não pode chegar à soma (que recusaria com TypeError, 500).
        erros.levantar()
    emissao = data_emissao(pedido)
    totais = calcular(det, issqn=issqn_extra)
    icms_tot = totais.grupo["ICMSTot"]
    assert isinstance(icms_tot, dict)
    if not totais.vnf_conferivel:
        # W16-10, exceção 2: importação não é conferida pela fórmula; vale o vNF informado.
        icms_tot["vNF"] = informado["vNF"]
    total_a_pagar = icms_tot["vNF"]
    if "vNFTot" in totais.grupo:
        # Pela fórmula, não pelo `vItem` informado: se ele divergir, o erro é o da VB01-10, e não mais um no pagamento.
        total_a_pagar = sum((_v_item_devido(d, emissao) for d in det if "vItem" in d), ZERO)
        if ITEM_SOMA_IBS_CBS_IS.vale_em(emissao) and not (
            total_a_pagar == totais.grupo["vNFTot"] == informado.get("vNFTot")
        ):
            # `vItem` ou `vNFTot` errado: a recusa é a dele (TOTAL_DIVERGENTE). O pagamento não tem com que fechar, e a
            # falta de troco (866), que é de um código anterior, esconderia a causa.
            total_a_pagar = None
    assert isinstance(total_a_pagar, Decimal | None)
    calculado = {k: v for k, v in totais.grupo.items() if k != "ICMSTot"}
    _conferir_totais({**calculado, **icms_tot}, informado, erros)
    for n, item_det in enumerate(det, start=1):
        _conferir_v_item(item_det, n, emissao, erros)
    if ret_trib:
        totais.grupo["retTrib"] = ret_trib
    _divergencias(leiaute.conferir(leiaute.elemento("total"), totais.grupo, onde="total"), erros)
    ide_efetivo = {**ide, "idDest": id_dest_efetivo(pedido)}
    contexto = regras.Contexto(
        modelo=modelo_codigo,
        crt=pedido.emitente.crt,
        uf_emitente=pedido.emitente.uf,
        cnpj_emitente=pedido.emitente.identificador,
        ide=ide_efetivo,
        destinatario=dest,
        det=det,
        nfref=nfref,
        transp=transp,
        pag=pag,
        inf_intermed=intermed is not None,
        total_a_pagar=total_a_pagar,
        data_emissao=emissao,
        hoje=datetime.now(FUSO_BRASILIA).date(),
        tp_oper_gov=pedido.gCompraGov.tpOperGov if pedido.gCompraGov is not None else None,
        cobr=cobr,
        gpgtovinc=vinculados,
        entrega=entrega,
        aut_xml=aut_xml,
        compra=compra,
    )
    regras.conferir(contexto, erros.add)
    regras_cfop.conferir(contexto, emissao, erros.add)
    regras_complementos.conferir(
        contexto,
        regras_complementos.Complementos(
            saida=emissao
            if pedido.dhSaiEnt is None
            else pedido.dhSaiEnt.astimezone(FUSO_BRASILIA).date(),
            ambiente=pedido.ambiente,
            emit=emit,
            ie_emitente=pedido.emitente.ie,
            codigo_municipio_emitente=pedido.emitente.codigo_municipio,
            emitente_pessoa_fisica=pedido.emitente.cpf is not None,
            agropecuario=agropecuario,
        ),
        erros.add,
    )
    regras_referencias.conferir(contexto, pedido.ambiente, erros.add)
    regras_combustivel.conferir(contexto, erros.add)
    regras_grupos.conferir(contexto, erros.add)
    regras_dfe_item.conferir(contexto, pedido.ambiente, erros.add)
    if pedido.gCompraGov is not None:
        if eh_nfce:
            compra_governamental.recusar_na_nfce(erros.add)
        else:
            compra_governamental.conferir(
                erros.add,
                pedido.gCompraGov,
                emitente=pedido.emitente.identificador,
                emissao=emissao,
            )
    compra_governamental.conferir_impostos(
        erros.add,
        det,
        modelo=modelo_codigo,
        operacao=pedido.gCompraGov.tpOperGov if pedido.gCompraGov is not None else None,
        emissao=emissao,
        ambiente=pedido.ambiente,
    )
    regras_rtc.conferir(
        regras_rtc.ContextoRtc(
            modelo=modelo_codigo,
            crt=pedido.emitente.crt,
            fin_nfe=pedido.finNFe,
            det=det,
            data_emissao=emissao,
            ambiente=pedido.ambiente,
            vnftot_informado=bool(pedido.total.vNFTot_cents) or "vNFTot" in totais.grupo,
        ),
        erros.add,
    )
    contexto_rtc = rtc_nfe.ContextoNfe(
        modelo=modelo_codigo,
        crt=pedido.emitente.crt,
        fin_nfe=pedido.finNFe,
        emissao=emissao,
        homologacao=ambiente_do_contrato_v2(pedido.ambiente) is AmbienteFiscal.HOMOLOGACAO,
        cmun_emit=pedido.emitente.codigo_municipio,
        cmun_dest=(destinatario.codigo_municipio or None) if destinatario is not None else None,
        isuf_emit=pedido.emitente.inscricao_suframa,
        chaves_referenciadas=tuple(
            chave for r in pedido.NFref or [] if (chave := r.refNFe or r.refNFeSig)
        )
        # UB95a-20 e UB100-10, exceção 2: só na devolução a referência do item conta.
        + tuple(
            r.chaveAcesso
            for item in pedido.itens
            for r in (item.DFeReferenciado or [] if pedido.finNFe == "4" else [])
        ),
        tp_regime=pedido.emitente.tpRegimeIBSCBS,
        compra_gov=(
            CompraGov(
                tpEnteGov=pedido.gCompraGov.tpEnteGov, pRedutor_ppm=pedido.gCompraGov.pRedutor_ppm
            )
            if pedido.gCompraGov is not None and not eh_nfce
            else None
        ),
    )
    conferir_regime_do_emitente(erros.add, pedido.emitente.crt, pedido.emitente.tpRegimeIBSCBS)
    rtc_nfe.conferir_suframa_do_emitente(erros.add, contexto_rtc.isuf_emit, contexto_rtc.cmun_emit)
    for n, item in enumerate(pedido.itens, start=1):
        conferir_item_pelo_regime(
            erros.add, n, contexto_rtc, ibscbs=item.IBSCBS, c_ativ_sn=item.cAtivSN
        )
        if item.IBSCBS is not None:
            rtc_nfe.conferir_item(
                erros.add,
                n,
                item.IBSCBS,
                contexto_rtc,
                ncm=item.NCM,
                bem_usado=item.indBemMovelUsado,
            )
    inf_cpl = _inf_cpl(pedido, erros)
    erros.levantar()

    itens = [
        ItemProntoIn(
            codigo=item.cProd,
            descricao=item.xProd,
            ncm=item.NCM,
            cfop=item.CFOP,
            unidade=item.uCom,
            quantidade=Decimal(item.qCom_dec),
            valor_unitario=unitario,
            desconto=Decimal(item.vDesc_cents).scaleb(-2),
        )
        for item, unitario in zip(pedido.itens, unitarios, strict=True)
    ]
    conteudo = ConteudoPronto(
        ide={
            **ide_efetivo,
            **({"NFref": nfref} if nfref else {}),
            **({"gCompraGov": compra_gov} if compra_gov is not None else {}),
        },
        destinatario=destinatario,
        det=tuple(det),
        total=totais.grupo,
        transp=transp,
        pag=pag,
        infIntermed=intermed,
        cobr=cobr,
        gPgtoVinc=vinculados,
        emit=emit,
        infAdic=inf_adic,
        agropecuario=agropecuario,
        entrega=entrega,
        autXML=aut_xml,
        compra=compra,
    )
    comum: dict[str, Any] = {
        "emitente": pedido.emitente,
        "itens": itens,
        "natureza_operacao": pedido.natOp,
        "serie": pedido.serie,
        "informacoes_adicionais": inf_cpl,
        "conteudo": conteudo,
    }
    convertido: PedidoNfeIn
    if eh_nfce:
        assert pedido.nfce is not None
        convertido = PedidoNfceProntoIn(
            **comum, url_qrcode=pedido.nfce.url_qrcode, url_consulta=pedido.nfce.url_consulta
        )
    else:
        convertido = PedidoNfeProntoIn(**comum)
    return PedidoConvertido(pedido=convertido, conteudo=conteudo, dh_emissao=pedido.dhEmi)


__all__ = [
    "CAPACIDADES",
    "CAPACIDADES_NFCE",
    "CalculoIn",
    "PedidoConvertido",
    "PedidoV2In",
    "arredonda_par",
    "converter",
    "hash_canonico",
]
