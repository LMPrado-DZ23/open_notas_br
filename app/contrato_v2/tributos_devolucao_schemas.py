"""Pedido e resposta de `POST /v1/tributario/devolucao/calcular`."""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.contrato_v2.pedido import CalculoIn, ItemV2In
from app.contrato_v2.tipos import Estrito
from app.contrato_v2.tributos_venda_schemas import Cst, Quantidade, RegimeDaVenda, Uf


class CodigosDaDevolucaoIn(Estrito):
    """Os códigos desta nota. Na devolução de venda, o que não vier é o da nota original."""

    CSOSN: str | None = Field(default=None, pattern=r"^[0-9]{3}$", description="Simples e MEI")
    CST: Cst | None = Field(default=None, description="ICMS nos outros regimes")
    PIS: Cst | None = Field(default=None, description="exigido na devolução de compra")
    COFINS: Cst | None = Field(default=None, description="exigido na devolução de compra")
    IPI: Cst | None = Field(
        default=None,
        description="para destacar o IPI no grupo próprio; sem ele, o IPI da nota vai em impostoDevol",
    )


class ItemDaDevolucaoIn(Estrito):
    CFOP: str = Field(pattern=r"^[0-9]{4}$", description="o da devolução")
    devolvida_dec: Quantidade = Field(description="quantidade que volta agora")
    ja_devolvida_dec: Quantidade = Field(
        description="o que já voltou deste item em devoluções anteriores; 0 na primeira. O controle é de quem chama"
    )
    codigos: CodigosDaDevolucaoIn = Field(default_factory=CodigosDaDevolucaoIn)
    original: ItemV2In = Field(description="o item da nota original, no formato do pedido /v2")


class TributosDaDevolucaoIn(Estrito):
    tipo: Literal["venda", "compra"] = Field(
        description="venda: o cliente devolve, e a nota é de entrada. compra: a loja devolve ao fornecedor, e a nota é de saída"
    )
    regime: RegimeDaVenda = Field(description="o de quem emite a devolução")
    data_emissao: date = Field(description="dia do `dhEmi` da devolução, em Brasília")
    chave_original: str = Field(
        pattern=r"^[0-9A-Z]{44}$", description="chave de acesso da nota original"
    )
    uf_emitente: Uf
    uf_destino: Uf = Field(description="Estado do cliente ou do fornecedor")
    indFinal: Literal["0", "1"]
    indIEDest: Literal["1", "2", "9"]
    destacar_icms: bool = Field(
        default=False,
        description="Simples e MEI, na devolução de compra com CSOSN 900: leva o ICMS da nota nos campos próprios. Sem ele, os "
        "valores saem só no texto",
    )
    destacar_pis_cofins: bool = Field(
        default=False, description="na devolução de compra, leva o PIS e a COFINS da nota"
    )
    simples_regime_regular: bool = Field(
        default=False, description="opção do art. 41, §3º, da LC 214/2025"
    )
    itens: list[ItemDaDevolucaoIn] = Field(min_length=1, max_length=990)


class ProntoParaDevolverOut(BaseModel):
    """Junte ao pedido /v2 com o emitente, o destinatário, a natureza e o transporte."""

    finNFe: Literal["4"]
    tpNF: Literal["0", "1"]
    NFref: list[dict[str, str]]
    emitente: dict[str, str]
    itens: list[dict[str, Any]]
    total: dict[str, Any]
    pag: dict[str, Any]
    infCpl: str | None = Field(description="texto com os valores que não foram aos campos próprios")
    calculo: CalculoIn


class ForaDosCamposOut(BaseModel):
    """O que a nota original trazia e esta devolução não leva em campo próprio."""

    vBC_cents: int = 0
    vICMS_cents: int = 0
    vFCP_cents: int = 0
    vBCST_cents: int = 0
    vICMSST_cents: int = 0
    vFCPST_cents: int = 0
    vPIS_cents: int = 0
    vCOFINS_cents: int = 0
    vIBS_cents: int = 0
    vCBS_cents: int = 0
