"""Geração de NF-e a partir de um pedido do ERP — **sem autorizador**.

Esta camada só monta e assina. Não existe transmissão aqui: o XML assinado é devolvido para quem chamou.

O que o pedido aceita é exatamente o que o gerador e o leiaute 4.00 expressam:

- item: `ncm`, `cfop`, `unidade`, `quantidade`, `valor_unitario`, `desconto`, `origem`, ICMS 00, `pis` e `cofins`;
- `desconto` vira `vDesc` **do item** e entra em `ICMSTot.vDesc`, com `vNF = vProd - vDesc`;
- `frete`, `seguro` e `outras_despesas` são **do item** (`vFrete`, `vSeg`, `vOutro`), e o total é a soma deles (MOC 7.0,
  Anexo I, W08-10, W09-10 e W15-10: 535, 536 e 604). O valor do cabeçalho vai para o item quando ele é único; com vários
  itens é recusado, porque o motor não escolhe o rateio. Entram no `vNF` e na base do ICMS (`_acrescimos`);
- a base do ICMS é `vProd - vDesc` mais os acréscimos, e o `valor_icms` informado tem de fechar com ela em item com
  desconto ou acréscimo. O mesmo vale para PIS e COFINS, cuja base leva o frete em qualquer modalidade
  (`_conferir_tributos`);
- `cst` só aceita `00`, o único que o XML da v1 leva: os demais estão no `/v2`;
- frete > 0 exige modalidade de frete diferente de 9 ("sem ocorrência de transporte"). A NFC-e deste contrato é sempre
  presencial (`indPres` 1) e só aceita a modalidade 9 (X02-10, 753): seguro e outras despesas sim, frete não;
- `incluir_ibscbs` recusa com `NFE_REFORMA_SEM_FONTE` (falta PL oficial com hash);
- modelo 65 recusa com `NFCE_NAO_SUPORTADA`.

O que **não** entra: CSOSN/ST/diferimento/IPI/DIFAL. Não há campo no gerador nem tabela
versionada que decida por eles — quem precisa disso hoje está fora deste contrato.

Nenhum campo fiscal tem padrão que o emissor não declarou: o que falta é 422 com o campo. Os padrões que ficaram têm a
regra oficial ao lado e estão em `tests/test_padroes_fiscais_inventario.py`.
"""

from __future__ import annotations

from decimal import Decimal, Overflow
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.contingencia.servico import ContingenciaOut
from app.contrato_v2.tipos import Estrito
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.idempotencia_corpo import Antes
from app.core.identificadores import CnpjNormalizado
from app.core.marca_simulada import SobreDocumento
from app.nfe.base import (
    CST_NAO_TRIBUTADO,
    ConteudoPronto,
    Destinatario,
    Emitente,
    ErroDeNFe,
    Item,
    NotaFiscal,
    PisCofins,
    centavos,
    tributo_confere,
)
from app.nfe.csc import CscAberto
from app.nfe.responsavel_tecnico import ResponsavelTecnico
from app.nfe.validacao import ErroValidacaoNFe, validar_xsd
from app.rtc.nfe import conferir_suframa_do_emitente
from app.rtc.simples_nfe import conferir_regime_do_emitente
from notasbr.cadastros import PADRAO_CPF
from notasbr.chave import forma_chave

MOC = "MOC 7.0, Anexo I"
#: Acréscimo do pedido -> tag do item e regra do total.
ACRESCIMOS = {
    "frete": ("vFrete", "W08-10 (535)"),
    "seguro": ("vSeg", "W09-10 (536)"),
    "outras_despesas": ("vOutro", "W15-10 (604)"),
}
#: Campo do item sem limite no contrato -> tag e o primeiro valor que o tipo do XSD 4.00 não comporta.
LIMITES_DO_ITEM = {
    "quantidade": ("prod/qCom", "TDec_1104v", Decimal("1E11")),
    "valor_unitario": ("prod/vUnCom", "TDec_1110v", Decimal("1E11")),
    "desconto": ("prod/vDesc", "TDec_1302", Decimal("1E13")),
    "valor_icms": ("ICMS/ICMS00/vICMS", "TDec_1302", Decimal("1E13")),
}
LIMITE_DO_TOTAL = Decimal("1E13")
REGRA_DO_ICMS = (
    f"{MOC}, N17-10 (528), com a base da LC 87/1996, art. 13, § 1º, II: vProd - vDesc + vSeg + vOutro (+ vFrete nas "
    "modalidades 0 e 3)"
)
REGRA_DA_CONTRIBUICAO = (
    "receita da operação (Leis 9.718/1998, 10.637/2002 e 10.833/2003): vProd - vDesc + vFrete + vSeg + vOutro, inteira ou "
    "sem o ICMS da operação (Lei 10.637/2002, art. 1º, § 3º, XIV; Lei 10.833/2003, art. 1º, § 3º, XIII), a mesma no PIS e na COFINS"
)


class _Endereco(Estrito):
    logradouro: str = Field(min_length=1, max_length=60)
    numero: str = Field(min_length=1, max_length=60)
    bairro: str = Field(min_length=1, max_length=60)
    municipio: str = Field(min_length=1, max_length=60)
    codigo_municipio: str = Field(min_length=7, max_length=7)
    uf: str = Field(min_length=2, max_length=2)
    cep: str = Field(min_length=8, max_length=8)


class EmitenteIn(_Endereco):
    #: CNPJ do emitente (alfanumérico aceito; máscara e minúscula viram a forma canônica); vazio quando o emitente é
    #: pessoa física (`cpf`).
    cnpj: CnpjNormalizado | None = Field(default=None, min_length=14, max_length=14)
    #: Emitente pessoa física com IE de produtor (NT 2018.001 v1.10; NFC-e: NT 2023.002 v1.00 da NFC-e). Série 920
    #: a 969, cadastrada em `PUT /v1/me/produtores-rurais/{serie}`, e e-CPF do mesmo CPF.
    cpf: str | None = Field(default=None, pattern=f"^{PADRAO_CPF}$")
    nome: str = Field(min_length=1, max_length=60)
    ie: str = Field(min_length=1, max_length=14)
    #: 1=Simples, 2=Simples com excesso, 3=Normal.
    crt: str = Field(min_length=1, max_length=1)
    telefone: str | None = Field(default=None, max_length=14)
    inscricao_suframa: str | None = Field(
        default=None,
        pattern=r"^[0-9]{8,9}$",
        description=(
            "ISUFEmit (C22): inscrição do emitente na SUFRAMA, só de município da ZFM ou de ALC (1185) e com dígito "
            "válido (1186); exigida com gALCZFMCBS (1190)"
        ),
    )
    tpRegimeIBSCBS: Literal["1", "2", "3", "4"] | None = Field(
        default=None,
        description=(
            "C21a (NT 2026.005 v1.01, 2.1): 1 = Simples (CRT 1 ou 2) com opção pelo regime regular do IBS e da CBS; "
            "2, 3 e 4 = regime normal (CRT 3) com opção pelo Simples pendente. Fora disso, não informar"
        ),
    )

    @model_validator(mode="after")
    def _cnpj_ou_cpf(self) -> EmitenteIn:
        if (self.cnpj is None) == (self.cpf is None):
            raise ValueError("informe exatamente um entre `cnpj` e `cpf` do emitente")
        return self

    @property
    def identificador(self) -> str:
        """O documento do emitente como vai na chave de acesso: CNPJ, ou CPF com zeros à esquerda (14)."""
        return self.cnpj if self.cnpj is not None else (self.cpf or "").zfill(14)


class DestinatarioIn(_Endereco):
    #: CPF (11) ou CNPJ (14) — o dígito verificador é conferido pelo gerador.
    documento: CnpjNormalizado = Field(min_length=11, max_length=14)
    nome: str = Field(min_length=1, max_length=60)
    #: `indIEDest` (E16a). O 1 (contribuinte) pede a IE, que este contrato não tem: use o `/v2`.
    indicador_ie: Annotated[Literal["2", "9"], Antes("9")] = Field(
        description="indIEDest: 2 contribuinte isento de inscrição, 9 não contribuinte"
    )


class PisCofinsDoItemIn(Estrito):
    """PIS ou COFINS do item (grupos Q e S): nada é presumido."""

    cst: str = Field(pattern=r"^(01|02|0[4-9]|49|[5-9][0-9])$", description="CST (menos 03)")
    aliquota: Annotated[Decimal, Field(ge=0, le=100)] | None = None
    valor: Annotated[Decimal, Field(ge=0)] | None = Field(
        default=None,
        description=(
            "sobre a receita do item inteira ou sem o `valor_icms` (Leis 10.637/2002 e 10.833/2003, art. 1º, § 3º), a "
            "mesma no PIS e na COFINS: o `vBC` sai com a base que o valor prova. O motor confere a conta, não se o ICMS "
            "deveria estar na base: isso é decisão do emitente com o contador"
        ),
    )

    @model_validator(mode="after")
    def _conforme_o_grupo(self) -> PisCofinsDoItemIn:
        tributado = self.cst not in CST_NAO_TRIBUTADO
        if (self.aliquota is not None, self.valor is not None) != (tributado, tributado):
            raise ValueError(
                f"CST {self.cst}: `aliquota` e `valor` são obrigatórios no grupo tributado e não existem nos CST 04 a 09"
            )
        return self


#: O PIS que o gerador antigo escrevia em todo item.
_CONTRIBUICAO_ZERADA = PisCofinsDoItemIn(cst="01", aliquota=Decimal("0"), valor=Decimal("0"))


#: Acréscimo do item em reais, com centavos. Omitido não entra na impressão da `Idempotency-Key`.
Acrescimo = Annotated[Decimal | None, Field(ge=0, max_digits=15, decimal_places=2)]


class ItemIn(Estrito):
    codigo: Annotated[str, Antes("SKU")] = Field(min_length=1, max_length=60)
    descricao: str = Field(min_length=1, max_length=120)
    ncm: str = Field(min_length=8, max_length=8)
    cfop: str = Field(min_length=4, max_length=4)
    unidade: str = Field(min_length=1, max_length=6)
    quantidade: Annotated[Decimal, Field(gt=0)]
    valor_unitario: Annotated[Decimal, Field(ge=0)]
    desconto: Annotated[Decimal, Field(ge=0)] = Decimal("0")
    frete: Acrescimo = Field(default=None, description="`vFrete` do item")
    seguro: Acrescimo = Field(default=None, description="`vSeg` do item")
    outras_despesas: Acrescimo = Field(default=None, description="`vOutro` do item")
    origem: Annotated[str, Antes("0")] = Field(
        pattern=r"^[0-8]$", description="orig (N11): origem da mercadoria"
    )
    #: O gerador do `/v1` só monta o ICMS00. Outro CST era aceito e saía no XML como 00.
    cst: Annotated[Literal["00"], Antes("00")] = Field(
        description="CST do ICMS: só 00; os demais CST e os CSOSN saem pelo /v2"
    )
    aliquota_icms: Annotated[Decimal, Field(ge=0, le=100), Antes(Decimal("0"))]
    valor_icms: Annotated[Decimal, Field(ge=0), Antes(Decimal("0"))]
    pis: Annotated[PisCofinsDoItemIn, Antes(_CONTRIBUICAO_ZERADA)]
    #: O gerador antigo não escrevia a COFINS: só a declaração zerada equivale à nota de então.
    cofins: Annotated[PisCofinsDoItemIn, Antes(_CONTRIBUICAO_ZERADA)]

    @field_validator("desconto")
    @classmethod
    def _desconto_nao_excede_item(cls, valor: Decimal, info: object) -> Decimal:
        dados = getattr(info, "data", {})
        try:
            bruto = Decimal(str(dados.get("quantidade", 0))) * Decimal(
                str(dados.get("valor_unitario", 0))
            )
        except Overflow:
            raise ValueError("quantidade * valor_unitario fora do leiaute") from None
        if valor > bruto:
            raise ValueError("desconto maior que quantidade * valor_unitario")
        return valor


class ContingenciaIn(BaseModel):
    """`dhCont` e `xJust` da emissão em contingência (B28/B29 do leiaute 4.00).

    Obrigatórios sempre que `tipo_emissao` não é `1`: MOC 7.0 Anexo III §2.1.3.5 (SVC) e §2.1.4 (EPEC), e Anexo
    IV §3 (off-line da NFC-e). Não são impressos no DANFE NFC-e; no DANFE da NF-e saem no quadro do cabeçalho.
    """

    model_config = ConfigDict(extra="forbid")

    dh_cont: AwareDatetime = Field(description="data e hora da entrada em contingência, com fuso")
    justificativa: str = Field(
        min_length=15, max_length=256, description="motivo da entrada em contingência (15 a 256)"
    )


class PedidoNfeIn(Estrito):
    """Pedido do ERP. `modelo` existe só para recusar 65 de forma explícita."""

    emitente: EmitenteIn
    destinatario: DestinatarioIn
    itens: list[ItemIn] = Field(min_length=1, max_length=990)
    natureza_operacao: Annotated[str, Antes("VENDA DE MERCADORIA")] = Field(
        min_length=1, max_length=60
    )
    tipo_operacao: Annotated[Literal["0", "1"], Antes("1")] = Field(
        description="tpNF: 0 entrada, 1 saída"
    )
    # Só o que o gerador do `/v1` monta: as outras finalidades pedem `NFref`; presença 2, 3, 4 e 9, `indIntermed`; e
    # não contribuinte é sempre consumidor final (696). O `/v2` tem os campos.
    finalidade: Annotated[Literal["1"], Antes("1")] = Field(description="finNFe: só 1 (normal)")
    consumidor_final: Annotated[Literal["1"], Antes("1")] = Field(description="indFinal: só 1")
    presenca: Annotated[Literal["1"], Antes("1")] = Field(description="indPres: só 1 (presencial)")
    forma_pagamento: Annotated[str, Antes("01")] = Field(
        pattern=r"^(0[1-9]|1[0-9]|2[0-2])$",
        description="tPag (YA02) do valor total da nota, menos 90 e 99, que pedem campos do /v2",
    )
    modelo: str = Field(default="55", min_length=2, max_length=2)
    ambiente: str = Field(default="2", min_length=1, max_length=1)
    #: Série da NF-e. A numeração da SEFAZ é por série/modelo; o default preserva o contrato anterior.
    serie: int = Field(default=1, ge=1, le=999)
    modalidade_frete: Annotated[str, Antes("9")] = Field(
        min_length=1, max_length=1, description="modFrete: 9 sem ocorrência de transporte"
    )
    informacoes_adicionais: str | None = Field(default=None, max_length=5000)
    #: Totais da nota. Não há rateio: zero é o mesmo que omitido, e o total sai da soma dos itens.
    frete: Annotated[Decimal, Field(ge=0)] = Field(
        default=Decimal("0"),
        description=(
            "total do frete: com um item, vai para ele; com vários, informe `frete` em cada item (só no total é 422) e, "
            "se vier também aqui, tem de ser a soma"
        ),
    )
    seguro: Annotated[Decimal, Field(ge=0)] = Field(
        default=Decimal("0"), description="total do seguro, com a mesma regra do `frete`"
    )
    outras_despesas: Annotated[Decimal, Field(ge=0)] = Field(
        default=Decimal("0"),
        description="total de outras despesas acessórias, com a mesma regra do `frete`",
    )
    incluir_ibscbs: bool = False
    validar_ncm: bool = False
    #: `tpEmis` da NF-e: 1 normal, 4 EPEC, 5 FS-DA, 6 SVC-AN, 7 SVC-RS (MOC 7.0 Anexo III §2.1). Faz parte da chave.
    tipo_emissao: Literal["1", "4", "5", "6", "7"] = "1"
    contingencia: ContingenciaIn | None = None

    @model_validator(mode="after")
    def _contingencia_coerente(self) -> PedidoNfeIn:
        if self.tipo_emissao != "1" and self.contingencia is None:
            raise ValueError(
                f"tipo_emissao {self.tipo_emissao} exige `contingencia` (dh_cont e justificativa: dhCont e "
                "xJust são obrigatórios na emissão em contingência)"
            )
        if self.tipo_emissao == "1" and self.contingencia is not None:
            raise ValueError("`contingencia` só existe com tipo_emissao diferente de 1")
        return self


#: Por que o EPEC da NFC-e é recusado fora de SP. A modalidade existe só "a critério da UF" (MOC 7.0 Anexo I, regra
#: B22-60, rejeição 714) e a SEFAZ-SP é a única que a mantém (NT 2016.002 v1.61, "SEFAZ-SP mantém a possibilidade de
#: uso do EPEC para a NFC-e"; NT 2014.003 v1.01 da SEFAZ-SP).
EPEC_NFCE_FORA = (
    "EPEC da NFC-e (tpEmis 4) só existe em SP: a modalidade é 'a critério da UF' (MOC 7.0 Anexo I, regra B22-60, "
    "rejeição 714) e só a SEFAZ-SP a mantém (NT 2016.002 v1.61). Use a contingência off-line (tipo_emissao 9)"
)


class PedidoNfceIn(PedidoNfeIn):
    """Contrato próprio da NFC-e, incluindo lote assíncrono testável localmente."""

    modelo: Literal["65"] = "65"
    # Valores que o Anexo I do MOC 7.0 impõe à NFC-e: 706 (só saída), 715 (só finalidade normal), 716 (só consumidor
    # final), 717 (só presencial ou entrega em domicílio, que não existe neste contrato) e 753 (sem frete).
    tipo_operacao: Literal["1"] = "1"
    finalidade: Literal["1"] = "1"
    consumidor_final: Literal["1"] = "1"
    presenca: Literal["1"] = "1"
    modalidade_frete: Literal["9"] = "9"
    forma_pagamento: Annotated[str, Antes("01")] = Field(
        pattern=r"^(0[125-9]|1[0-35689]|2[0-2])$",
        description=(
            "tPag (YA02) do valor total da nota. Cartão e Pix (03, 04 e 17) exigem o grupo `card` (391), que só o /v2 "
            "tem; 14 não existe na NFC-e (857)"
        ),
    )
    url_qrcode: str | None = Field(
        default=None,
        min_length=1,
        max_length=1000,
        description=(
            "endereço do QR Code da UF; omitido, o motor usa o da fonte oficial vigente (app/nfe/qrcode_uf.py); "
            "informado, tem de estar na fonte (recusa antes de numerar), salvo UF sem linha utilizável"
        ),
    )
    url_consulta: str | None = Field(
        default=None,
        min_length=21,
        max_length=85,
        description="urlChave da UF; omitida, sai a da fonte oficial, como a página mostra",
    )
    # `9` (off-line) não está no campo herdado ("1", "4", "5", "6", "7"): o mypy recusa o estreitamento, e alargar a
    # base mudaria o contrato da NF-e (que não aceita `9`). Sem forma limpa, o ignore fica só aqui.
    tipo_emissao: Literal["1", "4", "9"] = "1"  # type: ignore[assignment]
    #: `False` monta `indSinc=0`; o envio continua proibido neste ambiente e é
    #: exercitado somente com transporte sintético.
    sincrono: bool = True
    versao_qrcode: Literal["2", "3"] = Field(
        default="3",
        description=(
            "Versão do QR Code (NT 2025.001): 3 (padrão, sem CSC; aceita em todas as UFs) ou 2 (só emissão normal, "
            "com o CSC da UF e do ambiente lido do cofre: PUT /v2/nfce/credenciais/csc; sem ele, CSC_AUSENTE)"
        ),
    )
    #: Obsoleto: aceito para não quebrar cliente, e **ignorado**. O motor assina o QR Code off-line com o A1 do
    #: cofre (NT 2025.001; DANFE NFC-e v6.0 §4.4.2); assinatura vinda do pedido nunca vai para o documento.
    assinatura_qrcode: str | None = Field(
        default=None,
        max_length=10000,
        json_schema_extra={"deprecated": True},
        description="Obsoleto e ignorado: o motor assina o QR Code off-line com o certificado do emitente.",
    )

    @model_validator(mode="after")
    def _epec_so_em_sp(self) -> PedidoNfceIn:
        """EPEC da NFC-e (tpEmis 4) só com emitente de SP; as outras UFs recebem o motivo."""
        if self.tipo_emissao == "4" and self.emitente.uf.upper() != "SP":
            raise ValueError(EPEC_NFCE_FORA)
        return self


class ItemProntoIn(BaseModel):
    """Item do contrato v2: só o que `NotaFiscal.validar` confere; os tributos estão em `conteudo`."""

    codigo: str
    descricao: str
    ncm: str
    cfop: str
    unidade: str
    quantidade: Decimal
    valor_unitario: Decimal
    desconto: Decimal


class _Pronto(BaseModel):
    """Pedido **interno** do contrato v2: o conteúdo fiscal já conferido viaja junto (não é rota)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    conteudo: ConteudoPronto
    # Tudo isto vem de `conteudo`, já conferido; os campos do `/v1` ficam vazios de propósito.
    destinatario: DestinatarioIn | None = None
    itens: list[ItemProntoIn] = Field(min_length=1, max_length=990)
    tipo_operacao: None = None
    finalidade: None = None
    consumidor_final: None = None
    presenca: None = None
    forma_pagamento: None = None
    modalidade_frete: None = None


class PedidoNfeProntoIn(_Pronto, PedidoNfeIn):
    """NF-e (55) do contrato v2 com tributos prontos. Não aparece em nenhuma rota."""

    #: Só com `tpImp` 6 (`NotaFiscal.com_qrcode`): as URLs da NFC-e da UF.
    url_qrcode: str | None = None
    url_consulta: str | None = None


class PedidoNfceProntoIn(_Pronto, PedidoNfceIn):
    """NFC-e (65) do contrato v2 com tributos prontos. Não aparece em nenhuma rota."""


class NfeGeradaOut(SobreDocumento):
    """XML assinado e a chave de acesso — nada é transmitido."""

    chave: str = Field(min_length=44, max_length=44)
    xml: str
    assinado: bool = True
    transmitido: bool = False
    contingencia: ContingenciaOut | None = Field(
        default=None,
        description="NFC-e off-line (tpEmis 9): prazo e situação da transmissão posterior",
    )


def _recusar_extras(pedido: PedidoNfeIn, *, permitir_nfce: bool = False) -> None:
    # Regra do leiaute, não invenção nossa: `modFrete=9` significa "sem ocorrência de transporte", então
    # cobrar frete com modalidade 9 é pedido contraditório — recusar é mais honesto que emitir assim.
    com_frete = pedido.frete > 0 or any(getattr(item, "frete", None) for item in pedido.itens)
    pronto = getattr(pedido, "conteudo", None) is not None
    if pedido.modelo == "65" and not pronto and (com_frete or pedido.modalidade_frete != "9"):
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe="a NFC-e deste contrato é presencial (indPres 1): sem frete e com modalidade de frete 9",
            detalhes=[
                {
                    "tag": "transp/modFrete",
                    "regra": f"{MOC}, X02-10 (753): NFC-e com frete e não é entrega a domicílio",
                    "esperado": "9, sem frete",
                    "recebido": pedido.modalidade_frete,
                }
            ],
        )
    if com_frete and pedido.modalidade_frete == "9":
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO,
            detalhe=(
                "frete > 0 exige modalidade de frete diferente de 9 (9 = sem ocorrência de transporte); "
                f"o pedido informou modalidade {pedido.modalidade_frete!r}"
            ),
        )
    if pedido.modelo == "65" and not permitir_nfce:
        raise ErroDeCliente(CodigoErro.NFCE_NAO_SUPORTADA)
    if pedido.modelo != "55" and not (permitir_nfce and pedido.modelo == "65"):
        raise ErroDeCliente(
            CodigoErro.PEDIDO_INVALIDO, detalhe=f"modelo {pedido.modelo!r} não é NF-e (55)"
        )
    if pedido.incluir_ibscbs:
        # Código do catálogo, não a exceção de biblioteca: sem isso a rota devolvia 500 para um pedido
        # que o ERP precisa poder explicar ao usuário.
        raise ErroDeCliente(
            CodigoErro.NFE_REFORMA_SEM_FONTE,
            detalhe=(
                "emissão com IBS/CBS bloqueada: o leiaute presente permite o grupo, mas não há PL oficial "
                "de vigência com hash em sources/manifest.yaml"
            ),
        )
    detalhes: list[dict[str, object]] = []
    conferir_suframa_do_emitente(
        lambda _codigo, **detalhe: detalhes.append(detalhe),
        pedido.emitente.inscricao_suframa,
        pedido.emitente.codigo_municipio,
    )
    conferir_regime_do_emitente(
        lambda _codigo, **detalhe: detalhes.append(detalhe),
        pedido.emitente.crt,
        pedido.emitente.tpRegimeIBSCBS,
    )
    if detalhes:
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe="identificação do emitente recusada; veja `detalhes`",
            detalhes=detalhes,
        )


def _conferir_valores(pedido: PedidoNfeIn) -> None:
    """O que o contrato aceita e o XML não leva. Aqui, e não no esquema do pedido, porque a rota só chega a este ponto
    depois de procurar a `Idempotency-Key`: a repetição de um pedido antigo devolve o documento gravado."""
    detalhes: list[dict[str, object]] = []
    for campo, (tag, _) in ACRESCIMOS.items():
        total = getattr(pedido, campo)
        if total >= LIMITE_DO_TOTAL or total != centavos(total):
            detalhes.append(
                {
                    "tag": f"ICMSTot/{tag}",
                    "regra": "XSD 4.00, TDec_1302: até 13 inteiros e 2 decimais",
                    "esperado": f"`{campo}` em reais, com centavos",
                    "recebido": str(total),
                }
            )
    for numero, item in enumerate(pedido.itens, start=1):
        for campo, (tag, tipo, limite) in LIMITES_DO_ITEM.items():
            valor = getattr(item, campo)
            if valor >= limite:
                detalhes.append(
                    {
                        "item": numero,
                        "tag": tag,
                        "regra": f"XSD 4.00, {tipo}",
                        "esperado": f"`{campo}` menor que {limite:f}",
                        "recebido": str(valor),
                    }
                )
    if detalhes:
        raise ErroDeCliente(
            CodigoErro.REGRA_LEIAUTE,
            detalhe="valor que o leiaute não comporta; veja `detalhes`",
            detalhes=detalhes,
        )


def _acrescimos(pedido: PedidoNfeIn) -> list[dict[str, Decimal]]:
    """`frete`, `seguro` e `outras_despesas` de cada item, sem rateio: o motor não escolhe como dividir o total."""
    por_item: list[dict[str, Decimal]] = [{} for _ in pedido.itens]
    for campo, (tag, regra) in ACRESCIMOS.items():
        total = getattr(pedido, campo)
        informados = [getattr(item, campo) for item in pedido.itens]
        if all(valor is None for valor in informados):
            if total and len(pedido.itens) > 1:
                raise ErroDeCliente(
                    CodigoErro.REGRA_LEIAUTE,
                    detalhe=(
                        f"`{campo}` só no total, com {len(pedido.itens)} itens: informe `{campo}` em cada item "
                        "(o motor não rateia)"
                    ),
                    detalhes=[
                        {
                            "tag": f"det/prod/{tag}",
                            "regra": f"{MOC}, {regra}: total difere do somatório dos itens",
                            "esperado": f"`{campo}` por item, somando {total}",
                            "recebido": None,
                        }
                    ],
                )
            informados[0] = total
        valores = [valor or Decimal("0") for valor in informados]
        soma = sum(valores, Decimal("0"))
        if total and total != soma:
            raise ErroDeCliente(
                CodigoErro.TOTAL_DIVERGENTE,
                detalhe=f"`{campo}` do pedido ({total}) difere da soma dos itens ({soma})",
                detalhes=[
                    {
                        "tag": f"ICMSTot/{tag}",
                        "regra": f"{MOC}, {regra}: total difere do somatório dos itens",
                        "esperado": str(soma),
                        "recebido": str(total),
                        "diferenca_cents": int((total - soma) * 100),
                    }
                ],
            )
        for destino, valor in zip(por_item, valores, strict=True):
            destino[campo] = valor
    return por_item


def _conferir_tributos(nota: NotaFiscal) -> None:
    """Valor = base x alíquota nos itens com desconto ou acréscimo, em que a base não é só o `vProd`. Os demais seguem
    como sempre: o valor informado sai como veio."""
    detalhes: list[dict[str, object]] = []
    bases: list[str] = []
    for numero, item in enumerate(nota.itens, start=1):
        if not (item.desconto or item.frete or item.seguro or item.outras_despesas):
            continue
        icms = (item.base_icms(nota.modalidade_frete),)
        contribuicoes = [
            (
                f"{sigla}/v{sigla}",
                REGRA_DA_CONTRIBUICAO,
                item.bases_contribuicao,
                c.aliquota,
                c.valor,
            )
            for sigla, c in (("PIS", item.pis), ("COFINS", item.cofins))
            if c is not None
        ]
        #: Cada um confere com uma base, e a base não é a mesma: nenhum dos dois está certo sozinho.
        divergem = not item.bases_provadas and all(
            aliquota is None
            or valor is None
            or any(tributo_confere(base, aliquota, valor) for base in legais)
            for _, _, legais, aliquota, valor in contribuicoes
        )
        for tag, regra, legais, aliquota, valor in (
            ("ICMS/ICMS00/vICMS", REGRA_DO_ICMS, icms, item.aliquota_icms, item.valor_icms),
            *contribuicoes,
        ):
            if aliquota is None or valor is None:
                continue  # CST 04 a 09 do PIS e da COFINS: sem base, alíquota e valor
            confere = any(tributo_confere(base, aliquota, valor) for base in legais)
            if not confere or (divergem and legais is not icms):
                ou = " ou ".join(str(base) for base in legais)
                bases.append(f"item {numero}, {tag}: {ou}")
                detalhes.append(
                    {
                        "item": numero,
                        "tag": tag,
                        "regra": f"{regra} = {ou}",
                        "esperado": " ou ".join(
                            str(centavos(base * aliquota / 100)) for base in legais
                        ),
                        "recebido": str(valor),
                    }
                )
    if detalhes:
        raise ErroDeCliente(
            CodigoErro.TRIBUTO_INCONSISTENTE,
            detalhe=(
                "tributo que difere de base x alíquota em item com desconto, frete, seguro ou outras despesas; base "
                f"esperada: {'; '.join(bases)}"
            ),
            detalhes=detalhes,
        )


def _item(item: ItemIn | ItemProntoIn, acrescimos: dict[str, Decimal]) -> Item:
    montado = Item(
        codigo=item.codigo,
        descricao=item.descricao,
        ncm=item.ncm,
        cfop=item.cfop,
        unidade=item.unidade,
        quantidade=item.quantidade,
        valor_unitario=item.valor_unitario,
        # `valor_total` é o BRUTO (vProd); o desconto viaja separado e vira `vDesc`.
        valor_total=(item.quantidade * item.valor_unitario).quantize(Decimal("0.01")),
        desconto=centavos(item.desconto),
        frete=acrescimos.get("frete", Decimal("0")),
        seguro=acrescimos.get("seguro", Decimal("0")),
        outras_despesas=acrescimos.get("outras_despesas", Decimal("0")),
    )
    if isinstance(item, ItemIn):
        montado.origem = item.origem
        montado.cst = item.cst
        montado.aliquota_icms = item.aliquota_icms
        montado.valor_icms = centavos(item.valor_icms)
        montado.pis = PisCofins(item.pis.cst, item.pis.aliquota, item.pis.valor)
        montado.cofins = PisCofins(item.cofins.cst, item.cofins.aliquota, item.cofins.valor)
    return montado


def emitente_da_nota(emitente: EmitenteIn) -> Emitente:
    return Emitente(
        cnpj=emitente.cnpj or "",
        cpf=emitente.cpf,
        nome=emitente.nome,
        ie=emitente.ie,
        crt=emitente.crt,
        logradouro=emitente.logradouro,
        numero=emitente.numero,
        bairro=emitente.bairro,
        municipio=emitente.municipio,
        codigo_municipio=emitente.codigo_municipio,
        uf=emitente.uf,
        cep=emitente.cep,
        telefone=emitente.telefone,
        inscricao_suframa=emitente.inscricao_suframa,
        tp_regime_ibscbs=emitente.tpRegimeIBSCBS,
    )


def montar_nota(
    pedido: PedidoNfeIn,
    *,
    numero: int = 1,
    serie: int = 1,
    permitir_nfce: bool = False,
) -> NotaFiscal:
    """Converte o pedido no domínio do gerador, recusando o que ele não expressa."""
    conteudo: ConteudoPronto | None = getattr(pedido, "conteudo", None)
    if conteudo is None:
        _conferir_valores(pedido)
    _recusar_extras(pedido, permitir_nfce=permitir_nfce)

    destinatario = (
        conteudo.destinatario
        if conteudo is not None
        else Destinatario(
            documento=pedido.destinatario.documento,
            nome=pedido.destinatario.nome,
            logradouro=pedido.destinatario.logradouro,
            numero=pedido.destinatario.numero,
            bairro=pedido.destinatario.bairro,
            municipio=pedido.destinatario.municipio,
            codigo_municipio=pedido.destinatario.codigo_municipio,
            uf=pedido.destinatario.uf,
            cep=pedido.destinatario.cep,
            ind_ie_dest=pedido.destinatario.indicador_ie,
        )
    )
    nota = NotaFiscal(
        numero=numero,
        serie=serie,
        emitente=emitente_da_nota(pedido.emitente),
        destinatario=destinatario,
        itens=[
            _item(item, extras)
            for item, extras in zip(
                pedido.itens,
                [{} for _ in pedido.itens] if conteudo is not None else _acrescimos(pedido),
                strict=True,
            )
        ],
        natureza_operacao=pedido.natureza_operacao,
        tipo_operacao=pedido.tipo_operacao,
        finalidade=pedido.finalidade,
        consumidor_final=pedido.consumidor_final,
        presenca=pedido.presenca,
        forma_pagamento=pedido.forma_pagamento,
        modelo=pedido.modelo,
        ambiente=pedido.ambiente,
        url_qrcode=getattr(pedido, "url_qrcode", None),
        url_consulta=getattr(pedido, "url_consulta", None),
        versao_qrcode=getattr(pedido, "versao_qrcode", "3"),
        tipo_emissao=pedido.tipo_emissao,
        dh_contingencia=pedido.contingencia.dh_cont if pedido.contingencia else None,
        justificativa_contingencia=(
            pedido.contingencia.justificativa if pedido.contingencia else None
        ),
        modalidade_frete=pedido.modalidade_frete,
        informacoes_adicionais=pedido.informacoes_adicionais,
        validar_ncm=pedido.validar_ncm,
        conteudo=conteudo,
    )
    try:
        nota.validar()
    except ErroDeNFe as exc:
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe=str(exc)) from exc
    if conteudo is None:
        _conferir_tributos(nota)
    return nota


def erro_de_leiaute(exc: ErroValidacaoNFe) -> ErroDeCliente:
    """XSD oficial recusou o XML montado: erro do pedido (`REGRA_LEIAUTE`, 422), o mesmo do contrato v2.

    Sem isto as rotas v1 devolviam o XML inválido como se fosse bom (`/gerar`) ou estouravam 500 (`/emitir`).
    """
    return ErroDeCliente(
        CodigoErro.REGRA_LEIAUTE,
        detalhe=str(exc),
        detalhes=[{"regra": "XSD oficial do leiaute 4.00", "recebido": str(exc)[:500]}],
    )


def _assinar_no_leiaute(nota: NotaFiscal, certificado: object) -> bytes:
    """Gera, assina e confere no XSD 4.00 antes de o XML sair ou ser gravado."""
    from app.nfe.assinatura import gerar_e_assinar_nfe

    assinado = gerar_e_assinar_nfe(nota, certificado)  # type: ignore[arg-type]
    try:
        validar_xsd(assinado)
    except ErroValidacaoNFe as exc:
        raise erro_de_leiaute(exc) from exc
    return assinado


def gerar_assinado(
    pedido: PedidoNfeIn,
    certificado: object,
    *,
    responsavel_tecnico: ResponsavelTecnico | None = None,
) -> tuple[str, str]:
    """Monta, assina, valida no XSD e devolve `(chave, xml)`. Sem rede, sem transmissão."""
    nota = montar_nota(pedido, serie=pedido.serie)
    nota.responsavel_tecnico = responsavel_tecnico
    assinado = _assinar_no_leiaute(nota, certificado)
    chave = _extrair_chave(assinado)
    return chave, assinado.decode("utf-8")


def gerar_nfce_assinado(
    pedido: PedidoNfceIn,
    certificado: object,
    *,
    numero: int = 1,
    serie: int | None = None,
    responsavel_tecnico: ResponsavelTecnico | None = None,
    csc: CscAberto | None = None,
) -> tuple[str, str]:
    """Monta, assina e valida no XSD uma NFC-e para devolução local, sem rede."""
    nota = montar_nota(
        pedido,
        numero=numero,
        serie=pedido.serie if serie is None else serie,
        permitir_nfce=True,
    )
    nota.responsavel_tecnico = responsavel_tecnico
    nota.csc = csc
    assinado = _assinar_no_leiaute(nota, certificado)
    chave = _extrair_chave(assinado)
    return chave, assinado.decode("utf-8")


def _extrair_chave(xml: bytes) -> str:
    """A chave está em `infNFe/@Id` como `NFe` + 44 dígitos."""
    inicio = xml.find(b'Id="NFe')
    chave = xml[inicio + 7 : inicio + 51].decode("ascii", errors="replace")
    if inicio < 0 or not forma_chave(chave):  # pragma: no cover - o gerador sempre escreve o Id
        raise ErroDeCliente(CodigoErro.PEDIDO_INVALIDO, detalhe="XML gerado sem chave de acesso")
    return chave
