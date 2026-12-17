"""Pedido da NFCom com tributos e totais **já calculados pelo cliente** (ONB-010 a ONB-013, ONB-190).

Os nomes de campo são as tags do leiaute (`MOC NFCom 1.00a Anexo I`, `nfcomTiposBasico_v1.00.xsd`) com o sufixo da
unidade (ONB-011/012): `_cents` centavos, `_ppm` partes por milhão (1 % = 10 000), `_dec` texto decimal. O mesmo
corpo serve à rota v1 e ao `/v2/nfcom/documentos`: o serviço **confere e monta, nunca corrige**.

Conferências, todas juntas antes de recusar (o cliente corrige tudo de uma vez), na ordem dos códigos:

1. `PEDIDO_INVALIDO` — esquema (Pydantic, campo desconhecido recusado) e escolhas do leiaute (um destinatário,
   um grupo de ICMS);
2. `CAPACIDADE_INDISPONIVEL` — `tpFat` diferente de 0 (cofaturamento e faturamento centralizado, fora desta entrega);
3. `REGRA_LEIAUTE` — regras do Anexo I conferíveis sem o autorizador, cada uma com a regra e a rejeição. Tabelas da
   SVRS (`app.rtc.tabelas`): cClass na tabela da NFCom e o que os indicadores dele exigem (G83, G87, G88 e G89; o
   cofaturamento, G100, recusa como capacidade) e CST e cClassTrib vigentes, compatíveis e permitidos na NFCom (NT 2025.001 RTC v1.14a, regras 002,
   003, 004 e 004-a, p. 9; `Contexto.modelo` = "nfcom" da tabela de cClassTrib); alíquotas do IBS/CBS por ano e
   ambiente (316, 321 e 326, NT NFCom 2026.004 v1.02 §3). Da NFCom
   de substituição e de ajuste (G43 a G66): G43, G44, G45, G46, G47, G53, G58, G59, G64 e G80 conferem aqui; as que
   dependem de o autorizador conhecer a nota anterior (G48 a G52, G54 a G56, G60 a G63, G66 e o tpFat da anterior
   na G65) ficam com ele (`docs/adr/0019-nfcom-substituicao-e-ajuste.md`);
4. `TRIBUTO_INCONSISTENTE` — `valor == arredonda_par(base x alíquota)` (ABNT NBR 5891, empate para o par) onde o
   leiaute define a fórmula (G99 a G104 e o grupo IBSCBS); o Anexo tolera R$ 0,10, o contrato exige o exato;
5. `TOTAL_DIVERGENTE` — cada total informado é a soma dos itens com o sinal do `cClass` (§7.7 do MOC: código que
   começa com 5 deduz); total aplicável não informado também diverge (ausência não vira zero).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, model_validator

from app.contrato_v2.grupos import Centavos, Estrito, Ppm
from app.contrato_v2.pedido import arredonda_par
from app.core.ambiente import tp_amb_do_contrato_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.identificadores import ChaveDeAcesso, Cnpj
from app.core.ufs import UfDesconhecida, codigo_de, sigla_de
from app.danfse.localidades import municipio
from app.dfe_servicos import ibscbs
from app.rtc import tabelas
from app.rtc.regras import Contexto, Rotulos, conferir_aliquotas, conferir_classificacao
from notasbr.cadastros import (
    CnpjAlfanumericoNaoAceito,
    cnpj_valido,
    exigir_cnpj_alfa_vigente,
)
from notasbr.chave import chave_valida, cnpj_da_chave, modelo_da_chave

MILHAO = Decimal(1_000_000)
QUANTIDADE = r"^[0-9]{1,11}(\.[0-9]{1,4})?$"
VALOR_UNITARIO = r"^[0-9]{1,13}(\.[0-9]{1,8})?$"
DATA = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
#: CFOP aceitos na NFCom: MOC NFCom 1.00a, Visão Geral, §7.6 (regra G84, rejeição 433).
CFOP_NFCOM = frozenset(
    {"1205", "5301", "5302", "5303", "5304", "5305", "5306", "5307", "5933"}
    | {"6301", "6302", "6303", "6304", "6305", "6306", "6307", "7301"}
)
#: Tolerância da regra G86 (rejeição 435): R$ 0,05 para mais ou para menos.
TOLERANCIA_G86 = 5
ANEXO = "MOC NFCom 1.00a, Anexo I"
NT_RTC = "NT NFCom 2025.001 RTC v1.14a"
NT_VL = "NT NFCom 2026.004 v1.02"
#: Regras do CST e do cClassTrib na NT da reforma da NFCom, p. 9, e das alíquotas por ano e ambiente na NT de valor
#: líquido, §3 (`app.rtc.regras.conferir_classificacao` e `conferir_aliquotas`). O pedido da NFCom não tem
#: `gTribRegular` nem `gCompraGov`: as chaves desses grupos não são usadas.
ROTULOS_IBSCBS = Rotulos(
    regra={
        "cst": f"{NT_RTC}, regra 002 (rejeição 311, p. 9)",
        "classificacao": f"{NT_RTC}, regra 003 (rejeição 312, p. 9)",
        "classificacao_cst": f"{NT_RTC}, regra 004 (rejeição 313, p. 9)",
        "classificacao_modelo": f"{NT_RTC}, regra 004-a (rejeição 388, p. 9)",
        "aliquota.UF": f"{NT_VL} §3 (rejeição 316, pp. 6-7)",
        "aliquota.Mun": f"{NT_VL} §3 (rejeição 321, p. 7)",
        "aliquota.CBS": f"{NT_VL} §3 (rejeição 326, pp. 7-8)",
    },
    reducao_vedada_sem_aliquota=False,
    reducao_compra_gov_so_com_aliquota=False,
    compra_gov_uf=False,
)


# ----------------------------------------------------------------------------------- grupos


def _data_do_calendario(valor: str) -> str:
    """TData do XSD: AAAA-MM-DD de um dia que existe (2026-02-30 é recusado na entrada, não no XSD)."""
    date.fromisoformat(valor)
    return valor


Data = Annotated[str, Field(pattern=DATA), AfterValidator(_data_do_calendario)]


class EnderecoNFComIn(Estrito):
    """`TEndeEmi`/`TEndeDest`. `xMun` ausente sai da tabela do IBGE pelo `cMun` (ONB-T24)."""

    xLgr: str = Field(min_length=2, max_length=60)
    nro: str = Field(min_length=1, max_length=60)
    xCpl: str | None = Field(default=None, min_length=1, max_length=60)
    xBairro: str = Field(min_length=2, max_length=60)
    cMun: str = Field(pattern=r"^[0-9]{7}$")
    xMun: str | None = Field(default=None, min_length=2, max_length=60)
    CEP: str = Field(pattern=r"^[0-9]{8}$")
    UF: str = Field(pattern=r"^[A-Z]{2}$")
    fone: str | None = Field(default=None, pattern=r"^[0-9]{7,12}$")
    email: str | None = Field(default=None, min_length=1, max_length=60)


class EmitenteNFComIn(Estrito):
    """Grupo `emit`. CNPJ com letras (também no `dest`) em emissão a partir de 06/04/2026 em homologação e de
    06/07/2026 em produção (NT Conjunta DF-e 2025.001)."""

    CNPJ: Cnpj
    IE: str = Field(pattern=r"^[0-9]{2,14}$")
    CRT: Literal["1", "2", "3"]
    xNome: str = Field(min_length=2, max_length=60)
    xFant: str | None = Field(default=None, min_length=1, max_length=60)
    enderEmit: EnderecoNFComIn


class IdeNFComIn(Estrito):
    """O que o cliente informa do `ide`; série, número, cNF, cDV, tpAmb e tpEmis são do emissor (ONB-023)."""

    mod: Literal["62"] = "62"
    cMunFG: str = Field(pattern=r"^[0-9]{7}$")
    #: `TFinNFCom` do XSD: 0 normal, 3 substituição, 4 ajuste.
    finNFCom: Literal["0", "3", "4"]
    tpFat: str = Field(pattern=r"^[0-9]$")
    indPrePago: Literal["1"] | None = None
    indCessaoMeiosRede: Literal["1"] | None = None


class DestNFComIn(Estrito):
    """Grupo `dest`: exatamente um de CNPJ, CPF e idOutros (escolha do XSD)."""

    xNome: str = Field(min_length=2, max_length=60)
    CNPJ: Cnpj | None = None
    CPF: str | None = Field(default=None, pattern=r"^[0-9]{11}$")
    idOutros: str | None = Field(default=None, min_length=2, max_length=20)
    indIEDest: Literal["1", "2", "9"]
    IE: str | None = Field(default=None, pattern=r"^([0-9]{2,14}|ISENTO)$")
    IM: str | None = Field(default=None, min_length=1, max_length=15)
    enderDest: EnderecoNFComIn

    @model_validator(mode="after")
    def _um_identificador(self) -> DestNFComIn:
        if sum(valor is not None for valor in (self.CNPJ, self.CPF, self.idOutros)) != 1:
            raise ValueError("dest: informe exatamente um de CNPJ, CPF e idOutros")
        return self


class AssinanteIn(Estrito):
    iCodAssinante: str = Field(min_length=1, max_length=30)
    tpAssinante: str = Field(pattern=r"^([1-8]|99)$")
    tpServUtil: str = Field(pattern=r"^[1-7]$")
    nContrato: str | None = Field(default=None, min_length=1, max_length=20)
    dContratoIni: Data | None = None
    dContratoFim: Data | None = None
    NroTermPrinc: str | None = Field(default=None, pattern=r"^[0-9]{7,12}$")
    cUFPrinc: str | None = Field(default=None, pattern=r"^[0-9]{2}$")

    @model_validator(mode="after")
    def _terminal_completo(self) -> AssinanteIn:
        if (self.NroTermPrinc is None) != (self.cUFPrinc is None):
            raise ValueError("assinante: NroTermPrinc e cUFPrinc vão juntos")
        return self


class ProdNFComIn(Estrito):
    cProd: str = Field(min_length=1, max_length=60)
    xProd: str = Field(min_length=1, max_length=120)
    cClass: str = Field(pattern=r"^[0-9]{7}$")
    CFOP: str | None = Field(default=None, pattern=r"^[0-9]{4}$")
    uMed: Literal["1", "2", "3", "4"]
    qFaturada_dec: str = Field(pattern=QUANTIDADE)
    vItem_cents: Centavos | None = None
    vItem_dec: str | None = Field(default=None, pattern=VALOR_UNITARIO)
    vDesc_cents: Centavos | None = None
    vOutro_cents: Centavos | None = None
    vProd_cents: Centavos

    @model_validator(mode="after")
    def _um_valor_unitario(self) -> ProdNFComIn:
        if (self.vItem_cents is None) == (self.vItem_dec is None):
            raise ValueError("prod: informe exatamente um de vItem_cents e vItem_dec")
        return self

    @property
    def valor_unitario(self) -> Decimal:
        """`vItem` em reais."""
        if self.vItem_dec is not None:
            return Decimal(self.vItem_dec)
        return Decimal(self.vItem_cents or 0) / 100


class Icms00NFComIn(Estrito):
    CST: Literal["00"]
    vBC_cents: Centavos
    pICMS_ppm: Ppm
    vICMS_cents: Centavos
    pFCP_ppm: Ppm | None = None
    vFCP_cents: Centavos | None = None


class Icms20NFComIn(Estrito):
    CST: Literal["20"]
    pRedBC_ppm: Ppm
    vBC_cents: Centavos
    pICMS_ppm: Ppm
    vICMS_cents: Centavos
    vICMSDeson_cents: Centavos | None = None
    cBenef: str | None = Field(default=None, pattern=r"^([!-ÿ]{8}|[!-ÿ]{10})$")
    pFCP_ppm: Ppm | None = None
    vFCP_cents: Centavos | None = None


class Icms40In(Estrito):
    CST: Literal["40", "41"]
    vICMSDeson_cents: Centavos | None = None
    cBenef: str | None = Field(default=None, pattern=r"^([!-ÿ]{8}|[!-ÿ]{10})$")


class Icms51NFComIn(Estrito):
    CST: Literal["51"]
    vICMSDeson_cents: Centavos | None = None
    cBenef: str | None = Field(default=None, pattern=r"^([!-ÿ]{8}|[!-ÿ]{10})$")


class Icms90NFComIn(Estrito):
    CST: Literal["90"]
    vBC_cents: Centavos | None = None
    pICMS_ppm: Ppm | None = None
    vICMS_cents: Centavos | None = None
    vICMSDeson_cents: Centavos | None = None
    cBenef: str | None = Field(default=None, pattern=r"^([!-ÿ]{8}|[!-ÿ]{10})$")
    pFCP_ppm: Ppm | None = None
    vFCP_cents: Centavos | None = None


class IcmsSnIn(Estrito):
    CST: Literal["90"]
    indSN: Literal["1"]


class PisNFComIn(Estrito):
    CST: Literal["01", "02", "06", "07", "08", "09", "49"]
    vBC_cents: Centavos
    pPIS_ppm: Ppm
    vPIS_cents: Centavos


class CofinsNFComIn(Estrito):
    CST: Literal["01", "02", "06", "07", "08", "09", "49"]
    vBC_cents: Centavos
    pCOFINS_ppm: Ppm
    vCOFINS_cents: Centavos


class FustIn(Estrito):
    vBC_cents: Centavos
    pFUST_ppm: Ppm
    vFUST_cents: Centavos


class FunttelIn(Estrito):
    vBC_cents: Centavos
    pFUNTTEL_ppm: Ppm
    vFUNTTEL_cents: Centavos


class IbsUfNFComIn(Estrito):
    pIBSUF_ppm: Ppm
    vIBSUF_cents: Centavos


class IbsMunNFComIn(Estrito):
    pIBSMun_ppm: Ppm
    vIBSMun_cents: Centavos


class CbsNFComIn(Estrito):
    pCBS_ppm: Ppm
    vCBS_cents: Centavos


class GrupoIbsCbsNFComIn(Estrito):
    """`gIBSCBS` sem diferimento, devolução nem redução (grupos `gDif`, `gDevTrib`, `gRed` não montados)."""

    vBC_cents: Centavos
    gIBSUF: IbsUfNFComIn
    gIBSMun: IbsMunNFComIn
    vIBS_cents: Centavos
    gCBS: CbsNFComIn


class IbsCbsNFComIn(Estrito):
    """Grupo `IBSCBS` do item (NT NFCom 2025.001 RTC v1.14a). CST e cClassTrib vêm do cliente (ONB-010)."""

    CST: str = Field(pattern=r"^[0-9]{3}$")
    cClassTrib: str = Field(pattern=r"^[0-9]{6}$")
    indDoacao: Literal["1"] | None = None
    gIBSCBS: GrupoIbsCbsNFComIn | None = None


class ImpostoNFComIn(Estrito):
    """Exatamente um de: um grupo de ICMS ou `indSemCST` (escolha do `TImp`)."""

    ICMS00: Icms00NFComIn | None = None
    ICMS20: Icms20NFComIn | None = None
    ICMS40: Icms40In | None = None
    ICMS51: Icms51NFComIn | None = None
    ICMS90: Icms90NFComIn | None = None
    ICMSSN: IcmsSnIn | None = None
    indSemCST: Literal["1"] | None = None
    PIS: PisNFComIn | None = None
    COFINS: CofinsNFComIn | None = None
    FUST: FustIn | None = None
    FUNTTEL: FunttelIn | None = None
    IBSCBS: IbsCbsNFComIn | None = None

    @model_validator(mode="after")
    def _uma_tributacao_de_icms(self) -> ImpostoNFComIn:
        if sum(grupo is not None for grupo in (*self.grupos_icms(), self.indSemCST)) != 1:
            raise ValueError(
                "imposto: informe exatamente um de ICMS00, ICMS20, ICMS40, ICMS51, ICMS90, ICMSSN e indSemCST"
            )
        return self

    def grupos_icms(self) -> tuple[Estrito | None, ...]:
        return (self.ICMS00, self.ICMS20, self.ICMS40, self.ICMS51, self.ICMS90, self.ICMSSN)

    @property
    def icms(self) -> tuple[str, Estrito] | None:
        """(tag, grupo) do ICMS informado; `None` com `indSemCST`."""
        nomes = ("ICMS00", "ICMS20", "ICMS40", "ICMS51", "ICMS90", "ICMSSN")
        return next(
            ((nome, grupo) for nome, grupo in zip(nomes, self.grupos_icms(), strict=True) if grupo),
            None,
        )


class DetNFComIn(Estrito):
    #: Atributos `chNFComAnt` e `nItemAnt` do `det`: a NFCom anterior e o item dela que este item ajusta (G58).
    chNFComAnt: ChaveDeAcesso | None = None
    nItemAnt: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,3}$")
    prod: ProdNFComIn
    imposto: ImpostoNFComIn
    infAdProd: str | None = Field(default=None, min_length=1, max_length=500)


class IcmsTotNFComIn(Estrito):
    vBC_cents: Centavos
    vICMS_cents: Centavos
    vICMSDeson_cents: Centavos | None = None
    vFCP_cents: Centavos | None = None


class IbsUfTotIn(Estrito):
    vIBSUF_cents: Centavos


class IbsMunTotIn(Estrito):
    vIBSMun_cents: Centavos


class IbsTotIn(Estrito):
    gIBSUF: IbsUfTotIn
    gIBSMun: IbsMunTotIn
    vIBS_cents: Centavos


class CbsTotIn(Estrito):
    vCBS_cents: Centavos


class IbsCbsTotNFComIn(Estrito):
    vBCIBSCBS_cents: Centavos
    gIBS: IbsTotIn
    gCBS: CbsTotIn


class TotalNFComIn(Estrito):
    """Totais **informados**; o motor soma os itens e confere cada um (nunca corrige)."""

    vProd_cents: Centavos
    ICMSTot: IcmsTotNFComIn
    vCOFINS_cents: Centavos
    vPIS_cents: Centavos
    vFUNTTEL_cents: Centavos | None = None
    vFUST_cents: Centavos | None = None
    vDesc_cents: Centavos | None = None
    vOutro_cents: Centavos | None = None
    vNF_cents: Centavos
    IBSCBSTot: IbsCbsTotNFComIn | None = None
    vTotDFe_cents: Centavos | None = None


class PixIn(Estrito):
    urlQRCodePIX: str = Field(min_length=2, max_length=2000)


class FaturaNFComIn(Estrito):
    """Grupo `gFat`: competência (AAAAMM), vencimento, período de uso e código de barras."""

    CompetFat: str = Field(pattern=r"^[0-9]{6}$")
    dVencFat: Data
    dPerUsoIni: Data | None = None
    dPerUsoFim: Data | None = None
    codBarras: str = Field(pattern=r"^[0-9]{1,48}$")
    codDebAuto: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    gPIX: PixIn | None = None

    @model_validator(mode="after")
    def _periodo_completo(self) -> FaturaNFComIn:
        if (self.dPerUsoIni is None) != (self.dPerUsoFim is None):
            raise ValueError("gFat: dPerUsoIni e dPerUsoFim vão juntos")
        return self


class InfAdicIn(Estrito):
    infAdFisco: str | None = Field(default=None, min_length=1, max_length=2000)
    #: `infCpl` do XSD: 0 a 5 ocorrências de 1 a 3000 caracteres.
    infCpl: list[Annotated[str, Field(min_length=1, max_length=3000)]] | None = Field(
        default=None, max_length=5
    )


class NFPapelNFComIn(Estrito):
    """`gSub/gNF`: a NF modelo 21 ou 22 em papel que a NFCom de substituição troca (Anexo I, campos 77 a 83)."""

    CNPJ: Cnpj
    mod: Literal["21", "22"]
    #: `serie` do `gNF`: 3 posições (TString: sem espaço nas pontas).
    serie: str = Field(pattern=r"^\S.\S$")
    nNF: str = Field(pattern=r"^[0-9]{1,9}$")
    CompetEmis: str = Field(pattern=r"^[0-9]{4}(0[1-9]|1[0-2])$", description="AAAAMM")
    hash115: str | None = Field(default=None, pattern=r"^[A-Za-z0-9+/]{32}$")


class SubstituicaoNFComIn(Estrito):
    """Grupo `gSub`: a NFCom (`chNFCom`) **ou** a NF em papel (`gNF`) que esta nota substitui, e o motivo."""

    chNFCom: ChaveDeAcesso | None = None
    gNF: NFPapelNFComIn | None = None
    motSub: Literal["01", "02", "03", "04", "05", "06"]

    @model_validator(mode="after")
    def _uma_origem(self) -> SubstituicaoNFComIn:
        if (self.chNFCom is None) == (self.gNF is None):
            raise ValueError("gSub: informe exatamente um de chNFCom e gNF")
        return self


class DocumentoNFComIn(Estrito):
    """Corpo do modelo 62 (ONB-012): as tags do leiaute, na mesma árvore do XML."""

    ide: IdeNFComIn
    dest: DestNFComIn
    assinante: AssinanteIn
    gSub: SubstituicaoNFComIn | None = None
    det: list[DetNFComIn] = Field(min_length=1, max_length=990)
    total: TotalNFComIn
    gFat: FaturaNFComIn | None = None
    infAdic: InfAdicIn | None = None


# ----------------------------------------------------------------------------------- conferência


@dataclass(frozen=True, slots=True)
class TotaisIbsCbs:
    vBC: int
    vIBSUF: int
    vIBSMun: int
    vIBS: int
    vCBS: int


@dataclass(frozen=True, slots=True)
class Totais:
    """Totais calculados pelo motor, em centavos, já conferidos contra os informados."""

    vProd: int
    vBC: int
    vICMS: int
    vICMSDeson: int
    vFCP: int
    vPIS: int
    vCOFINS: int
    vFUST: int
    vFUNTTEL: int
    vDesc: int
    vOutro: int
    vNF: int
    vTotDFe: int
    ibscbs: TotaisIbsCbs | None


@dataclass(slots=True)
class _Coletor:
    itens: dict[CodigoErro, list[dict[str, object]]] = field(default_factory=dict)

    def add(self, codigo: CodigoErro, **detalhe: object) -> None:
        self.itens.setdefault(codigo, []).append(detalhe)

    def levantar(self) -> None:
        for codigo in (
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


def sinal(det: DetNFComIn) -> int:
    """MOC NFCom 1.00a, Visão Geral, §7.7: `cClass` que começa com 5 deduz do total."""
    return -1 if det.prod.cClass.startswith("5") else 1


def _calculado(base_cents: int, ppm: int) -> int:
    return arredonda_par(Decimal(base_cents) * ppm / MILHAO)


def _aritmetica(
    erros: _Coletor, item: int, grupo: str, base: int | None, ppm: int | None, valor: int | None
) -> None:
    if base is None or ppm is None or valor is None:
        return
    esperado = _calculado(base, ppm)
    if valor != esperado:
        erros.add(
            CodigoErro.TRIBUTO_INCONSISTENTE,
            item=item,
            grupo=grupo,
            esperado=esperado,
            recebido=valor,
            regra="NBR 5891 (nbr5891-half-even-v1); MOC NFCom 1.00a Anexo I, G99 a G104",
        )


def _conferir_endereco(erros: _Coletor, onde: str, endereco: EnderecoNFComIn, regras: str) -> None:
    achado = municipio(endereco.cMun)
    if achado is None:
        erros.add(
            CodigoErro.REGRA_LEIAUTE, campo=f"{onde}.cMun", regra=f"{regras}: município inexistente"
        )
    elif achado[1] != endereco.UF:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            campo=f"{onde}.cMun",
            regra=f"{regras}: código de município diverge da UF",
            recebido=f"{endereco.cMun}/{endereco.UF}",
        )


def _motivo_da_chave(chave: str, *, ano_atual: int) -> str | None:
    """Motivo de uma chave de NFCom inválida, na ordem do G47 (rejeição 414): CNPJ zerado ou inválido, ano antes de
    2021 ou depois do atual, mês inválido, modelo diferente de 62, número zerado, tipo de emissão inválido, UF
    inválida, DV inválido. Layout da chave: MOC NFCom 1.00a, Visão Geral, §2.1.3."""
    ano, mes = 2000 + int(chave[2:4]), int(chave[4:6])
    if not cnpj_valido(cnpj_da_chave(chave)):
        return "CNPJ zerado ou inválido"
    if not 2021 <= ano <= ano_atual:
        return "ano anterior a 2021 ou posterior ao atual"
    if not 1 <= mes <= 12:
        return "mês inválido"
    if modelo_da_chave(chave) != "62":
        return "modelo diferente de 62"
    if int(chave[25:34]) == 0:
        return "número zerado"
    if chave[34] not in ("1", "2"):
        return "tipo de emissão inválido"
    try:
        sigla_de(chave[:2])
    except UfDesconhecida:
        return "UF inválida"
    if not chave_valida(chave):
        return "dígito verificador inválido"
    return None


def _fim_do_mes(ano: int, mes: int) -> date:
    return (date(ano + (mes == 12), mes % 12 + 1, 1)) - timedelta(days=1)


def _anterior_a_cinco_anos(ano: int, mes: int, *, hoje: date) -> bool:
    """O mês inteiro termina antes do limite (hoje menos 5 anos): só então a recusa é certa sem o dia da emissão."""
    try:
        limite = hoje.replace(year=hoje.year - 5)
    except ValueError:  # 29/02
        limite = hoje.replace(year=hoje.year - 5, day=28)
    return _fim_do_mes(ano, mes) < limite


def _conferir_chave_referenciada(
    erros: _Coletor,
    *,
    campo: str,
    chave: str,
    emitente: EmitenteNFComIn,
    ano_atual: int,
    regra_chave: str,
    regra_cnpj: str,
) -> bool:
    """Confere a chave referenciada e devolve se ela é válida (a G45 só olha a data de chave válida)."""
    motivo = _motivo_da_chave(chave, ano_atual=ano_atual)
    if motivo is not None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo=campo, regra=f"{regra_chave} [Motivo: {motivo}]")
    elif cnpj_da_chave(chave) != emitente.CNPJ:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo=campo, regra=regra_cnpj)
    return motivo is None


def _conferir_substituicao(
    erros: _Coletor, emitente: EmitenteNFComIn, documento: DocumentoNFComIn, *, hoje: date
) -> None:
    """G43 a G47 e G53 (substituição) e G58, G59, G64 e G80 (ajuste); o resto é do autorizador."""
    ide, grupo = documento.ide, documento.gSub
    if ide.finNFCom == "3" and grupo is None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="gSub", regra="G43 (rejeição 411)")
    if ide.finNFCom != "3" and grupo is not None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="gSub", regra="G44 (rejeição 412)")
    if grupo is not None and ide.finNFCom == "3":
        data_conferivel = True
        if grupo.chNFCom is not None:
            data_conferivel = _conferir_chave_referenciada(
                erros,
                campo="gSub.chNFCom",
                chave=grupo.chNFCom,
                emitente=emitente,
                ano_atual=hoje.year,
                regra_chave="G47 (rejeição 414)",
                regra_cnpj="G53 (rejeição 221): CNPJ do emitente da NFCom substituta difere do da substituída",
            )
            aamm = (2000 + int(grupo.chNFCom[2:4]), int(grupo.chNFCom[4:6]))
        else:
            assert grupo.gNF is not None  # exatamente um dos dois (`SubstituicaoNFComIn`)
            if grupo.gNF.CNPJ != emitente.CNPJ:
                erros.add(
                    CodigoErro.REGRA_LEIAUTE, campo="gSub.gNF.CNPJ", regra="G46 (rejeição 496)"
                )
            aamm = (int(grupo.gNF.CompetEmis[:4]), int(grupo.gNF.CompetEmis[4:]))
        if data_conferivel and _anterior_a_cinco_anos(*aamm, hoje=hoje):
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                campo="gSub",
                regra="G45 (rejeição 413): NFCom ou NF substituída com emissão anterior a 5 anos",
            )
    for n, det in enumerate(documento.det, start=1):
        if ide.finNFCom == "4" and (det.chNFComAnt is None or det.nItemAnt is None):
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="det.chNFComAnt/nItemAnt",
                regra="G58 (rejeição 238)",
            )
        if det.chNFComAnt is not None:
            _conferir_chave_referenciada(
                erros,
                campo=f"det[{n}].chNFComAnt",
                chave=det.chNFComAnt,
                emitente=emitente,
                ano_atual=hoje.year,
                regra_chave="G59 (rejeição 242)",
                regra_cnpj="G64 (rejeição 255): CNPJ do emitente da NFCom anterior difere do da NFCom de ajuste",
            )
    if ide.finNFCom == "4" and documento.gFat is not None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="gFat", regra="G80 (rejeição 273)")


def _conferir_cabecalho(
    erros: _Coletor, emitente: EmitenteNFComIn, documento: DocumentoNFComIn, *, hoje: date
) -> None:
    ide, dest, assinante = documento.ide, documento.dest, documento.assinante
    if ide.tpFat != "0":
        erros.add(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            campo="ide.tpFat",
            capacidade=f"tpFat={ide.tpFat}",
            motivo="só o faturamento normal (0) é montado; centralizado (1) e cofaturamento (2) ainda não",
        )
    _conferir_endereco(
        erros, "emitente.enderEmit", emitente.enderEmit, "G20/G21 (rejeições 407/408)"
    )
    _conferir_endereco(erros, "dest.enderDest", dest.enderDest, "G29/G30 (rejeições 405/406)")
    if municipio(ide.cMunFG) is None:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            campo="ide.cMunFG",
            regra="município do fato gerador inexistente",
        )
    if dest.idOutros is not None and dest.IE is not None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="dest.IE", regra="G24 (rejeição 424)")
    elif dest.indIEDest == "1" and dest.IE in (None, "ISENTO"):
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="dest.IE", regra="G25 (rejeição 426)")
    elif dest.indIEDest == "2" and dest.IE != "ISENTO":
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="dest.IE", regra="G26 (rejeição 420)")
    elif dest.indIEDest == "9" and dest.IE is not None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="dest.IE", regra="G27 (rejeição 431)")
    # G34a (rejeição 537): fora do cofaturamento, número e início do contrato são obrigatórios.
    for campo in ("nContrato", "dContratoIni"):
        if getattr(assinante, campo) is None:
            erros.add(
                CodigoErro.REGRA_LEIAUTE, campo=f"assinante.{campo}", regra="G34a (rejeição 537)"
            )
    if (
        assinante.dContratoIni
        and assinante.dContratoFim
        and assinante.dContratoFim < assinante.dContratoIni
    ):
        erros.add(
            CodigoErro.REGRA_LEIAUTE, campo="assinante.dContratoFim", regra="G35 (rejeição 425)"
        )
    try:
        cuf = codigo_de(emitente.enderEmit.UF)
    except UfDesconhecida:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            campo="emitente.enderEmit.UF",
            regra="UF fora da tabela do IBGE",
        )
    else:
        if assinante.cUFPrinc is not None and assinante.cUFPrinc != cuf:
            erros.add(
                CodigoErro.REGRA_LEIAUTE, campo="assinante.cUFPrinc", regra="G36a (rejeição 535)"
            )
    _conferir_substituicao(erros, emitente, documento, hoje=hoje)
    # G78 (rejeição 270): faturamento normal exige gFat, salvo pré-pago ou cessão de meios de rede. A NFCom de ajuste
    # não leva fatura (G80, rejeição 273): ver o ADR 0019 sobre a contradição entre as duas.
    if (
        documento.gFat is None
        and ide.finNFCom != "4"
        and not (ide.indPrePago or ide.indCessaoMeiosRede)
    ):
        erros.add(CodigoErro.REGRA_LEIAUTE, campo="gFat", regra="G78 (rejeição 270)")


def _conferir_item(erros: _Coletor, n: int, det: DetNFComIn) -> None:
    prod, imposto = det.prod, det.imposto
    if imposto.indSemCST and prod.CFOP is not None:
        erros.add(CodigoErro.REGRA_LEIAUTE, item=n, campo="prod.CFOP", regra="G105b (rejeição 541)")
    if not imposto.indSemCST and prod.CFOP is None:
        erros.add(CodigoErro.REGRA_LEIAUTE, item=n, campo="prod.CFOP", regra="G105a (rejeição 540)")
    if prod.CFOP is not None and prod.CFOP not in CFOP_NFCOM:
        erros.add(CodigoErro.REGRA_LEIAUTE, item=n, campo="prod.CFOP", regra="G84 (rejeição 433)")
    bruto = prod.valor_unitario * Decimal(prod.qFaturada_dec) * 100
    esperado = bruto - (prod.vDesc_cents or 0) + (prod.vOutro_cents or 0)
    if abs(prod.vProd_cents - esperado) > TOLERANCIA_G86:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            campo="prod.vProd_cents",
            regra="G86 (rejeição 435): vItem x qFaturada - vDesc + vOutro, tolerância de R$ 0,05",
            esperado=str(esperado.quantize(Decimal(1))),
            recebido=prod.vProd_cents,
        )
    icms = imposto.icms
    if icms is not None:
        nome, grupo = icms
        _aritmetica(
            erros,
            n,
            nome,
            getattr(grupo, "vBC_cents", None),
            getattr(grupo, "pICMS_ppm", None),
            getattr(grupo, "vICMS_cents", None),
        )
        _aritmetica(
            erros,
            n,
            f"{nome}.FCP",
            getattr(grupo, "vBC_cents", None),
            getattr(grupo, "pFCP_ppm", None),
            getattr(grupo, "vFCP_cents", None),
        )
    grupos: tuple[
        tuple[str, PisNFComIn | CofinsNFComIn | FustIn | FunttelIn | None, str, str], ...
    ] = (
        ("PIS", imposto.PIS, "pPIS_ppm", "vPIS_cents"),
        ("COFINS", imposto.COFINS, "pCOFINS_ppm", "vCOFINS_cents"),
        ("FUST", imposto.FUST, "pFUST_ppm", "vFUST_cents"),
        ("FUNTTEL", imposto.FUNTTEL, "pFUNTTEL_ppm", "vFUNTTEL_cents"),
    )
    for nome, tributo, aliquota, valor in grupos:
        if tributo is not None:
            _aritmetica(
                erros,
                n,
                nome,
                tributo.vBC_cents,
                getattr(tributo, aliquota),
                getattr(tributo, valor),
            )
    ibscbs = imposto.IBSCBS.gIBSCBS if imposto.IBSCBS else None
    if ibscbs is not None:
        _aritmetica(
            erros,
            n,
            "gIBSUF",
            ibscbs.vBC_cents,
            ibscbs.gIBSUF.pIBSUF_ppm,
            ibscbs.gIBSUF.vIBSUF_cents,
        )
        _aritmetica(
            erros,
            n,
            "gIBSMun",
            ibscbs.vBC_cents,
            ibscbs.gIBSMun.pIBSMun_ppm,
            ibscbs.gIBSMun.vIBSMun_cents,
        )
        _aritmetica(
            erros, n, "gCBS", ibscbs.vBC_cents, ibscbs.gCBS.pCBS_ppm, ibscbs.gCBS.vCBS_cents
        )
        if ibscbs.vIBS_cents != ibscbs.gIBSUF.vIBSUF_cents + ibscbs.gIBSMun.vIBSMun_cents:
            erros.add(
                CodigoErro.TRIBUTO_INCONSISTENTE,
                item=n,
                grupo="gIBSCBS.vIBS",
                esperado=ibscbs.gIBSUF.vIBSUF_cents + ibscbs.gIBSMun.vIBSMun_cents,
                recebido=ibscbs.vIBS_cents,
                regra="vIBS = vIBSUF + vIBSMun (NT NFCom 2025.001 RTC)",
            )


def _conferir_cclass(erros: _Coletor, n: int, det: DetNFComIn, ide: IdeNFComIn) -> None:
    """cClass na tabela da NFCom do Portal SVRS (`app.rtc.tabelas`) e o que os indicadores dele exigem (Anexo I,
    pp. 15-16). Só o faturamento normal (tpFat 0) é montado, então G92 e G101 (tpFat 1 e 2) não se aplicam. O item de
    cofaturamento exige o CNPJLD (G100), que o pedido ainda não monta: recusa como capacidade, e G95 e G98 (as outras
    exigências do cClass de cofaturamento) ficam para quando o CNPJLD for montado."""
    prod = det.prod
    classe = tabelas.cclass("nfcom", prod.cClass)
    if classe is None:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            item=n,
            campo="prod.cClass",
            regra=f"{ANEXO}, G83 (rejeição 276, p. 15): cClass fora da tabela da NFCom",
            recebido=prod.cClass,
        )
        return
    icms90 = det.imposto.ICMS90
    sem_destaque = icms90 is not None and icms90.vICMS_cents is None
    recusas = (
        (
            classe.pre_pago and ide.indPrePago is None,
            f"{ANEXO}, G87 (rejeição 522, p. 15): cClass de serviço pré-pago exige ide.indPrePago",
        ),
        (
            classe.fat_centralizado and ide.finNFCom not in ("0", "3"),
            f"{ANEXO}, G88 (rejeição 277, p. 15): cClass de faturamento centralizado só na NFCom normal ou de"
            " substituição",
        ),
        (
            classe.fat_centralizado and not sem_destaque,
            f"{ANEXO}, G89 (rejeição 269, p. 15): item de faturamento centralizado não é tributado (ICMS90 sem"
            " destaque de ICMS)",
        ),
    )
    for recusa, regra in recusas:
        if recusa:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.cClass",
                regra=regra,
                recebido=prod.cClass,
            )
    if classe.cofaturamento:
        erros.add(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            item=n,
            campo="prod.cClass",
            capacidade=f"cClass={prod.cClass}",
            motivo=f"{ANEXO}, G100 (rejeição 263, p. 16): item de cofaturamento exige o CNPJLD, que o pedido ainda"
            " não monta",
        )


def _conferir_ibscbs(erros: _Coletor, n: int, det: DetNFComIn, contexto: Contexto) -> None:
    """CST e cClassTrib pelas tabelas e, com `gIBSCBS`, as alíquotas aceitas no ano e no ambiente (NT 2026.004 §3)."""
    grupo = det.imposto.IBSCBS
    if grupo is None:
        return
    conferir_classificacao(
        erros.add,
        n,
        cst=grupo.CST,
        c_class_trib=grupo.cClassTrib,
        regular=None,
        emissao=contexto.emissao,
        rotulos=ROTULOS_IBSCBS,
        modelo=contexto.modelo,
    )
    if grupo.gIBSCBS is None:
        return
    classe = tabelas.cclass("nfcom", det.prod.cClass)
    conferir_aliquotas(
        erros.add,
        n,
        grupo.gIBSCBS,
        contexto,
        ROTULOS_IBSCBS,
        # Nenhum cClassTrib permitido na NFCom tem o indicador de tributação regular (tabela da SVRS), e o pedido não
        # monta `gTribRegular` nem `gALCZFMCBS`.
        regular=False,
        alczfm=False,
        cbs_zero_cclass=classe is not None and classe.cbs_zero,
    )


def _somar(documento: DocumentoNFComIn, valor: Callable[[DetNFComIn], int | None]) -> int:
    return sum(sinal(det) * (valor(det) or 0) for det in documento.det)


def _icms(det: DetNFComIn, campo: str) -> int | None:
    icms = det.imposto.icms
    return getattr(icms[1], campo, None) if icms else None


def _gibscbs(det: DetNFComIn) -> GrupoIbsCbsNFComIn | None:
    return det.imposto.IBSCBS.gIBSCBS if det.imposto.IBSCBS else None


def calcular_totais(documento: DocumentoNFComIn, *, ano_emissao: int) -> Totais:
    """Totais do grupo `total` pela soma dos itens, com o sinal do `cClass` (G106 a G137)."""
    #: (sinal do cClass, gIBSCBS) dos itens que têm o grupo.
    com_ibscbs = [(sinal(det), g) for det in documento.det if (g := _gibscbs(det)) is not None]
    ibscbs = None
    if com_ibscbs:
        ibscbs = TotaisIbsCbs(
            vBC=sum(s * g.vBC_cents for s, g in com_ibscbs),
            vIBSUF=sum(s * g.gIBSUF.vIBSUF_cents for s, g in com_ibscbs),
            vIBSMun=sum(s * g.gIBSMun.vIBSMun_cents for s, g in com_ibscbs),
            vIBS=sum(s * g.vIBS_cents for s, g in com_ibscbs),
            vCBS=sum(s * g.gCBS.vCBS_cents for s, g in com_ibscbs),
        )
    v_prod = _somar(documento, lambda d: d.prod.vProd_cents)
    # G137 (rejeição 460): vNF = vProd - retenções; retenção (retTrib) não é montada, então vNF = vProd.
    v_nf = v_prod
    # NT 2026.004 v1.02 §4 (rejeição 365): em 2026 vTotDFe = vNF; a partir de 2027 soma IBS e CBS.
    v_tot_dfe = v_nf + (ibscbs.vIBS + ibscbs.vCBS if ibscbs and ano_emissao >= 2027 else 0)
    return Totais(
        vProd=v_prod,
        vBC=_somar(documento, lambda d: _icms(d, "vBC_cents")),
        vICMS=_somar(documento, lambda d: _icms(d, "vICMS_cents")),
        vICMSDeson=_somar(documento, lambda d: _icms(d, "vICMSDeson_cents")),
        vFCP=_somar(documento, lambda d: _icms(d, "vFCP_cents")),
        vPIS=_somar(documento, lambda d: d.imposto.PIS.vPIS_cents if d.imposto.PIS else None),
        vCOFINS=_somar(
            documento, lambda d: d.imposto.COFINS.vCOFINS_cents if d.imposto.COFINS else None
        ),
        vFUST=_somar(documento, lambda d: d.imposto.FUST.vFUST_cents if d.imposto.FUST else None),
        vFUNTTEL=_somar(
            documento, lambda d: d.imposto.FUNTTEL.vFUNTTEL_cents if d.imposto.FUNTTEL else None
        ),
        vDesc=_somar(documento, lambda d: d.prod.vDesc_cents),
        vOutro=_somar(documento, lambda d: d.prod.vOutro_cents),
        vNF=v_nf,
        vTotDFe=v_tot_dfe,
        ibscbs=ibscbs,
    )


def _conferir_totais(erros: _Coletor, informado: TotalNFComIn, totais: Totais) -> None:
    ibscbs = informado.IBSCBSTot
    pares: list[tuple[str, int | None, int]] = [
        ("vProd_cents", informado.vProd_cents, totais.vProd),
        ("ICMSTot.vBC_cents", informado.ICMSTot.vBC_cents, totais.vBC),
        ("ICMSTot.vICMS_cents", informado.ICMSTot.vICMS_cents, totais.vICMS),
        ("ICMSTot.vICMSDeson_cents", informado.ICMSTot.vICMSDeson_cents, totais.vICMSDeson),
        ("ICMSTot.vFCP_cents", informado.ICMSTot.vFCP_cents, totais.vFCP),
        ("vCOFINS_cents", informado.vCOFINS_cents, totais.vCOFINS),
        ("vPIS_cents", informado.vPIS_cents, totais.vPIS),
        ("vFUNTTEL_cents", informado.vFUNTTEL_cents, totais.vFUNTTEL),
        ("vFUST_cents", informado.vFUST_cents, totais.vFUST),
        ("vDesc_cents", informado.vDesc_cents, totais.vDesc),
        ("vOutro_cents", informado.vOutro_cents, totais.vOutro),
        ("vNF_cents", informado.vNF_cents, totais.vNF),
    ]
    # `vTotDFe` é fórmula do vNF (NT 2026.004 §4), não soma de itens: confere só quando informado.
    if informado.vTotDFe_cents is not None:
        pares.append(("vTotDFe_cents", informado.vTotDFe_cents, totais.vTotDFe))
    if totais.ibscbs is not None or ibscbs is not None:
        calculado = totais.ibscbs or TotaisIbsCbs(0, 0, 0, 0, 0)
        pares += [
            (
                "IBSCBSTot.vBCIBSCBS_cents",
                ibscbs.vBCIBSCBS_cents if ibscbs else None,
                calculado.vBC,
            ),
            (
                "IBSCBSTot.gIBS.gIBSUF.vIBSUF_cents",
                ibscbs.gIBS.gIBSUF.vIBSUF_cents if ibscbs else None,
                calculado.vIBSUF,
            ),
            (
                "IBSCBSTot.gIBS.gIBSMun.vIBSMun_cents",
                ibscbs.gIBS.gIBSMun.vIBSMun_cents if ibscbs else None,
                calculado.vIBSMun,
            ),
            (
                "IBSCBSTot.gIBS.vIBS_cents",
                ibscbs.gIBS.vIBS_cents if ibscbs else None,
                calculado.vIBS,
            ),
            (
                "IBSCBSTot.gCBS.vCBS_cents",
                ibscbs.gCBS.vCBS_cents if ibscbs else None,
                calculado.vCBS,
            ),
        ]
    for tag, recebido, esperado in pares:
        # Total opcional não informado só passa se a soma for zero: ausência não vira zero (ONB-013).
        if recebido is None and esperado == 0:
            continue
        if recebido != esperado:
            erros.add(
                CodigoErro.TOTAL_DIVERGENTE,
                tag=f"total.{tag}",
                esperado=esperado,
                recebido=recebido,
            )
    negativos = [
        nome for nome, valor in (("vProd", totais.vProd), ("vNF", totais.vNF)) if valor < 0
    ]
    for nome in negativos:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            campo=f"total.{nome}",
            regra="G135 (rejeição 514): soma negativa",
        )


def _conferir_vigencia_do_cnpj(
    emitente: EmitenteNFComIn, documento: DocumentoNFComIn, *, dia: date, ambiente: str
) -> None:
    """CNPJ com letra só a partir da implantação no ambiente: a NT Conjunta 2025.001 (p. 4) cita a NFCom.

    É a nota que a NT NFCom 2025.001 RTC v1.14a, §15, mandava esperar. A chave referenciada não precisa da regra:
    ela tem de ser do mesmo emitente (G53 e G64).
    """
    for cnpj in (emitente.CNPJ, documento.dest.CNPJ):
        try:
            exigir_cnpj_alfa_vigente(
                cnpj, ambiente=tp_amb_do_contrato_v2(ambiente), quando=dia, documento="NFCom"
            )
        except CnpjAlfanumericoNaoAceito as exc:
            raise ErroDeCliente(CodigoErro.CNPJ_ALFANUMERICO_NAO_ACEITO, detalhe=str(exc)) from exc


def conferir(
    emitente: EmitenteNFComIn,
    documento: DocumentoNFComIn,
    *,
    dh_emissao: datetime,
    ambiente: str,
) -> Totais:
    """Confere o pedido inteiro e devolve os totais do motor; qualquer divergência recusa (nunca corrige).

    `dh_emissao` em Brasília e `ambiente` (`homologacao`, `producao` ou `simulacao`) decidem as alíquotas do IBS/CBS
    aceitas (a NT NFCom 2026.004 v1.02 §3 aceita em 2026, só em homologação, também as de 2027) e se o CNPJ já pode
    ter letras.
    """
    _conferir_vigencia_do_cnpj(emitente, documento, dia=dh_emissao.date(), ambiente=ambiente)
    erros = _Coletor()
    contexto = ibscbs.contexto(
        emissao=dh_emissao.date(),
        ambiente=ambiente,
        cmun_fg=documento.ide.cMunFG,
        cmun_emit=emitente.enderEmit.cMun,
        isuf_emit=None,
        cnpj_emit=emitente.CNPJ,
        cnpj_dest=documento.dest.CNPJ,
        modelo="nfcom",
    )
    _conferir_cabecalho(erros, emitente, documento, hoje=dh_emissao.date())
    for n, det in enumerate(documento.det, start=1):
        _conferir_item(erros, n, det)
        _conferir_cclass(erros, n, det, documento.ide)
        _conferir_ibscbs(erros, n, det, contexto)
    totais = calcular_totais(documento, ano_emissao=dh_emissao.year)
    _conferir_totais(erros, documento.total, totais)
    erros.levantar()
    return totais


__all__ = [
    "CFOP_NFCOM",
    "DocumentoNFComIn",
    "EmitenteNFComIn",
    "NFPapelNFComIn",
    "SubstituicaoNFComIn",
    "Totais",
    "TotaisIbsCbs",
    "calcular_totais",
    "conferir",
    "sinal",
]
