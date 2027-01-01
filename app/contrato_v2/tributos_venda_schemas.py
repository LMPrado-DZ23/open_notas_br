"""Pedido e resposta de `POST /v1/tributario/venda/calcular`: os nomes e as unidades são os do pedido `/v2`.

Nos grupos do item entram só os campos que a loja informa. O que o motor calcula (`vBC`, `vICMS`, `vPIS`...) não existe aqui:
mandá-lo é erro de formato. Que campo cada código pede está em `app.contrato_v2.tributos_venda_campos.CAMPOS_DO_ICMS`.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, Field, model_validator

from app.contrato_v2.pedido import CalculoIn
from app.contrato_v2.tipos import Centavos, Estrito, Ppm, PpmMva
from app.tributario.regimes import MetodoDifal, Regime

#: Até 11 inteiros, como `qCom` e `vUnCom` do pedido: o produto de dois deles cabe na precisão do `Decimal`.
Quantidade = Annotated[str, Field(pattern=r"^[0-9]{1,11}(\.[0-9]{1,4})?$")]
ValorUnitario = Annotated[str, Field(pattern=r"^[0-9]{1,11}(\.[0-9]{1,10})?$")]
Uf = Literal[
    "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS", "MT", "PA", "PB", "PE", "PI", "PR", "RJ", "RN",
    "RO", "RR", "RS", "SC", "SE", "SP", "TO",
]  # fmt: skip
Cst = Annotated[str, Field(pattern=r"^[0-9]{2}$")]


class RegimeDaVenda(StrEnum):
    SIMPLES_NACIONAL = "simples_nacional"
    SIMPLES_EXCESSO_SUBLIMITE = "simples_excesso_sublimite"
    LUCRO_PRESUMIDO = "lucro_presumido"
    LUCRO_REAL = "lucro_real"
    MEI = "mei"

    @property
    def crt(self) -> str:
        return {"simples_nacional": "1", "simples_excesso_sublimite": "2", "mei": "4"}.get(
            self.value, "3"
        )

    @property
    def no_das(self) -> bool:
        """PIS, COFINS e IPI vão no DAS. No excesso de sublimite, só o ICMS e o ISS saem dele."""
        return self.crt != "3"

    @property
    def do_calculo(self) -> Regime:
        """Regime com que `app.tributario.regimes` faz a conta do que fica fora do DAS."""
        return Regime.LUCRO_REAL if self.crt == "2" else Regime(self.value)


class IcmsDaVendaIn(Estrito):
    orig: str | None = Field(default=None, pattern=r"^[0-8]$", description="origem da mercadoria")
    CSOSN: str | None = Field(
        default=None, pattern=r"^[0-9]{3}$", description="Simples e MEI (CRT 1 e 4)"
    )
    CST: str | None = Field(
        default=None,
        pattern=r"^[0-9]{2}$",
        description="CRT 2 e 3; o monofásico (02, 15, 53 e 61), em qualquer regime",
    )
    pICMS_ppm: Ppm | None = Field(
        default=None, description="alíquota da operação própria; no CSOSN 201 a 203, a da dedução"
    )
    pRedBC_ppm: Ppm | None = None
    pFCP_ppm: Ppm | None = Field(default=None, description="0 quando a UF não cobra")
    pFCPDif_ppm: Ppm | None = Field(default=None, description="parte do FCP diferida (CST 51)")
    pDif_ppm: Ppm | None = Field(default=None, description="parte do ICMS diferida (CST 51 e 53)")
    pMVAST_ppm: PpmMva | None = None
    pICMSST_ppm: Ppm | None = Field(default=None, description="alíquota interna do destino")
    pRedBCST_ppm: Ppm | None = None
    pFCPST_ppm: Ppm | None = Field(default=None, description="0 quando a UF não cobra")
    pCredSN_ppm: Ppm | None = Field(
        default=None, description="crédito de ICMS do Simples (LC 123/2006, art. 23, §2º)"
    )
    vICMSDeson_cents: Centavos | None = None
    motDesICMS: str | None = Field(default=None, pattern=r"^[0-9]{1,2}$")
    indDeduzDeson: Literal["0", "1"] | None = None
    vBCSTRet_cents: Centavos | None = None
    pST_ppm: Ppm | None = None
    vICMSSubstituto_cents: Centavos | None = None
    vICMSSTRet_cents: Centavos | None = None
    vBCFCPSTRet_cents: Centavos | None = None
    pFCPSTRet_ppm: Ppm | None = None
    vFCPSTRet_cents: Centavos | None = None
    pRedBCEfet_ppm: Ppm | None = None
    pICMSEfet_ppm: Ppm | None = None
    qBCMono_dec: Quantidade | None = None
    adRemICMS_dec: Quantidade | None = Field(
        default=None, description="sem ele, a alíquota da tabela nacional na data"
    )
    qBCMonoReten_dec: Quantidade | None = None
    adRemICMSReten_dec: Quantidade | None = None
    qBCMonoRet_dec: Quantidade | None = None
    adRemICMSRet_dec: Quantidade | None = None


class ContribuicaoDaVendaIn(Estrito):
    CST: Cst | None = None
    qBCProd_dec: Quantidade | None = None
    vAliqProd_dec: Quantidade | None = None


class PisDaVendaIn(ContribuicaoDaVendaIn):
    pPIS_ppm: Ppm | None = None


class CofinsDaVendaIn(ContribuicaoDaVendaIn):
    pCOFINS_ppm: Ppm | None = None


class IpiDaVendaIn(Estrito):
    CST: Cst | None = None
    cEnq: str | None = Field(default=None, pattern=r"^[0-9]{3}$")
    pIPI_ppm: Ppm | None = None
    vBC_cents: Centavos | None = Field(default=None, description="exigida quando há desconto")


class IssqnDaVendaIn(Estrito):
    vAliq_ppm: Ppm | None = Field(
        default=None, le=50_000, description="até 5% (LC 116/2003, art. 8º, II)"
    )
    cMunFG: str | None = Field(default=None, pattern=r"^[0-9]{7}$")
    cListServ: str | None = Field(default=None, pattern=r"^[0-9]{2}\.[0-9]{2}$")
    indISS: str | None = Field(default=None, pattern=r"^[1-7]$")
    indIncentivo: Literal["1", "2"] | None = None
    vISSRet_cents: Centavos | None = None


class DifalDaVendaIn(Estrito):
    metodo: MetodoDifal | None = None
    pICMSUFDest_ppm: Ppm | None = None
    pFCPUFDest_ppm: Ppm | None = Field(default=None, description="0 quando a UF não cobra")


class IbsCbsDaVendaIn(Estrito):
    CST: str | None = Field(default=None, pattern=r"^[0-9]{3}$")
    cClassTrib: str | None = Field(default=None, pattern=r"^[0-9]{6}$")
    gIBSCBSMono: dict[str, Any] | None = Field(
        default=None, description="pronto, no formato do pedido /v2; só no CST 620"
    )


class ItemDaVendaIn(Estrito):
    NCM: str = Field(pattern=r"^[0-9]{8}$")
    CFOP: str = Field(pattern=r"^[0-9]{4}$")
    qCom_dec: Quantidade
    vUnCom_cents: Centavos | None = None
    vUnCom_dec: ValorUnitario | None = None
    vProd_cents: Centavos | None = Field(
        default=None,
        description="o que o caixa cobrou ou a etiqueta da balança traz; até 1 centavo de quantidade x preço. Sem ele, o motor "
        "faz a conta. Os tributos saem deste valor",
    )
    vFrete_cents: Centavos = 0
    vSeg_cents: Centavos = 0
    vOutro_cents: Centavos = 0
    vDesc_cents: Centavos = 0
    cProdANP: str | None = Field(default=None, pattern=r"^[0-9]{9}$", description="só combustível")
    ICMS: IcmsDaVendaIn | None = None
    ISSQN: IssqnDaVendaIn | None = None
    PIS: PisDaVendaIn | None = None
    COFINS: CofinsDaVendaIn | None = None
    IPI: IpiDaVendaIn | None = None
    ICMSUFDest: DifalDaVendaIn | None = None
    IBSCBS: IbsCbsDaVendaIn | None = None


#: Grupos que o pedido aceita como árvore livre: quem confere os campos deles é o leiaute, em que lista vazia é campo ausente.
GRUPOS_LIVRES: Final = frozenset({"gIBSCBSMono", "gCredPresIBSZFM"})


def sem_vazios(dados: Any, livre: bool = False) -> Any:
    """O pedido sem os campos nulos, em qualquer nível. A entrada da API já limitou a profundidade dele."""
    if isinstance(dados, list):
        return [sem_vazios(valor, livre) for valor in dados]
    if not isinstance(dados, dict):
        return dados
    return {
        campo: sem_vazios(valor, livre or campo in GRUPOS_LIVRES)
        for campo, valor in dados.items()
        if valor is not None and not (livre and valor == [])
    }


class PedidoDeTributos(Estrito):
    """Campo nulo vale ausente: some antes da conferência, e a conta e o `id` são os mesmos do pedido sem ele."""

    @model_validator(mode="before")
    @classmethod
    def _sem_nulos(cls, dados: Any) -> Any:
        return sem_vazios(dados)


class TributosDaVendaIn(PedidoDeTributos):
    modelo: Literal["55", "65"]
    regime: RegimeDaVenda
    data_emissao: date = Field(
        description="dia do `dhEmi` em Brasília; na contingência off-line, o da emissão off-line"
    )
    uf_emitente: Uf
    uf_destino: Uf | None = Field(default=None, description="NF-e")
    indFinal: Literal["0", "1"] | None = Field(default=None, description="NF-e")
    indIEDest: Literal["1", "2", "9"] | None = Field(default=None, description="NF-e")
    sem_pagamento: bool | None = Field(
        default=None,
        description="nota sem cobrança (`tPag` 90); sem o campo, vale o CFOP: remessa, retorno, transferência, baixa de "
        "estoque e a entrega de venda já faturada",
    )
    vFrete_cents: Centavos = 0
    vSeg_cents: Centavos = 0
    vOutro_cents: Centavos = 0
    vDesc_cents: Centavos = 0
    simples_regime_regular: bool | None = Field(
        default=None, description="opção do art. 41, §3º, da LC 214/2025; pedida desde 2027"
    )
    excluir_icms_pis_cofins: bool | None = Field(default=None, description="Lucro Presumido")
    excluir_desonerado_pis_cofins: bool | None = Field(
        default=None,
        description="com `indDeduzDeson` 1: o ICMS desonerado que saiu do preço sai também da base do PIS e da COFINS?",
    )
    excluir_desonerado_ibs_cbs: bool | None = Field(
        default=None, description="a mesma pergunta, para a base do IBS e da CBS"
    )
    aliquota_cbs_ppm: Ppm | None = Field(default=None, description="CBS de 2028, já reduzida")
    itens: list[ItemDaVendaIn] = Field(min_length=1, max_length=990)


class PendenciaDaVendaOut(BaseModel):
    campo: str = Field(description="o campo do pedido que falta; `itens[1]` é o primeiro item")
    motivo: str
    detalhe: str = Field(description="o que falta e quem costuma ter o dado, em português simples")


class RecusaDaVendaOut(BaseModel):
    campo: str
    regra: str
    esperado: Any
    recebido: Any


class AvisoDaVendaOut(BaseModel):
    codigo: str
    mensagem: str
    fonte: str
    item: int | None = None


class AcrescimosOut(BaseModel):
    """O que os tributos cobrados por fora somam ao preço."""

    vST_cents: int
    vFCPST_cents: int
    vICMSMonoReten_cents: int
    vIPI_cents: int
    vIBS_cents: int
    vCBS_cents: int
    soma_cents: int


class ProntoParaV2Out(BaseModel):
    emitente: dict[str, str] = Field(
        description="para juntar ao emitente do pedido: crt e, no Simples com opção pelo regime regular do IBS e da CBS, "
        "tpRegimeIBSCBS"
    )
    itens: list[dict[str, Any]]
    total: dict[str, Any]
    calculo: CalculoIn


Situacao = Literal["calculado", "pendente", "recusado"]
