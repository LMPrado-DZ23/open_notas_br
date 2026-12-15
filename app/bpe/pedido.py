"""Pedido do BP-e com tributos e valores **já calculados pelo cliente** (ONB-010 a ONB-013, ONB-190).

Os nomes de campo são as tags do leiaute (MOC BP-e 1.00b Anexo I, `bpeTiposBasico_v1.00.xsd`) com o sufixo da
unidade (ONB-011/012): `_cents` centavos, `_ppm` partes por milhão (1 % = 10 000). O mesmo corpo serve à rota v1 e ao
`/v2/bpe/documentos`: o serviço **confere e monta, nunca corrige**. Datas e horas vêm com fuso (ISO 8601).

Conferências, todas juntas antes de recusar (o cliente corrige tudo de uma vez), na ordem dos códigos:

1. `PEDIDO_INVALIDO` — esquema (Pydantic, campo desconhecido recusado) e escolhas do leiaute (um grupo de ICMS, um
   identificador do comprador);
2. `CAPACIDADE_INDISPONIVEL` — `tpBPe` diferente de 0 (substituição), fora desta entrega;
3. `REGRA_LEIAUTE` — regras do MOC §5.3 conferíveis sem o autorizador (F12 a F72), cada uma com a regra e a rejeição;
4. `TRIBUTO_INCONSISTENTE` — `valor == arredonda_par(base x alíquota)` (ABNT NBR 5891, empate para o par) no ICMS (F58)
   e no grupo IBSCBS; o MOC tolera R$ 0,01, o contrato exige o exato;
5. `TOTAL_DIVERGENTE` — soma dos componentes (F59), valor pago (F68), formas de pagamento (F67) e `vTotDFe`
   (NT 2026.004 v1.02 §4), também exatos (as tolerâncias do MOC são do autorizador, não do contrato).

A data de validade do bilhete não é pedida: o motor a calcula pela regra F55 (rejeição 506, "1 ano após a data de
emissão", 366 dias quando o período passa por 29 de fevereiro).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, AwareDatetime, Field, model_validator

from app.contrato_v2.grupos import Centavos, Estrito, Ppm
from app.contrato_v2.pedido import arredonda_par
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.fiscal import FUSO_BRASILIA
from app.danfse.localidades import municipio
from notasbr.cadastros import cnpj_valido, cpf_valido

MILHAO = Decimal(1_000_000)
#: F57 (rejeição 434): o valor do bilhete não passa de R$ 999.999,99.
LIMITE_VBP = 99_999_999
MUNICIPIO_EXTERIOR = "9999999"
#: Modal aquaviário e tipo de serviço "travessia" (F18, F26, F27).
MODAL_RODOVIARIO, MODAL_AQUAVIARIO, MODAL_FERROVIARIO = "1", "3", "4"
SERVICO_TRAVESSIA = "9"
TRECHO_NORMAL, TRECHO_INICIAL, TRECHO_CONEXAO = "1", "2", "3"
CBENEF = r"^([!-ÿ]{8}|[!-ÿ]{10})$"
UF = r"^(AC|AL|AM|AP|BA|CE|DF|ES|GO|MA|MG|MS|MT|PA|PB|PE|PI|PR|RJ|RN|RO|RR|RS|SC|SE|SP|TO)$"
UF_OU_EX = UF[:-2] + "|EX)$"
EMAIL = r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$"


def _data_do_calendario(valor: str) -> str:
    """TData do XSD: AAAA-MM-DD de um dia que existe (2026-02-30 é recusado na entrada, não no XSD)."""
    date.fromisoformat(valor)
    return valor


Data = Annotated[
    str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"), AfterValidator(_data_do_calendario)
]


# ----------------------------------------------------------------------------------- grupos


class EnderEmitIn(Estrito):
    """`TEndeEmi`. `xMun` ausente sai da tabela do IBGE pelo `cMun`."""

    xLgr: str = Field(min_length=2, max_length=60)
    nro: str = Field(min_length=1, max_length=60)
    xCpl: str | None = Field(default=None, min_length=1, max_length=60)
    xBairro: str = Field(min_length=2, max_length=60)
    cMun: str = Field(pattern=r"^[0-9]{7}$")
    xMun: str | None = Field(default=None, min_length=2, max_length=60)
    CEP: str | None = Field(default=None, pattern=r"^[0-9]{8}$")
    UF: str = Field(pattern=UF)
    fone: str | None = Field(default=None, pattern=r"^[0-9]{7,12}$")
    email: str | None = Field(default=None, max_length=60, pattern=EMAIL)


class EnderecoIn(Estrito):
    """`TEndereco` (comprador e agência): UF "EX" com município 9999999 para o exterior."""

    xLgr: str = Field(min_length=1, max_length=255)
    nro: str = Field(min_length=1, max_length=60)
    xCpl: str | None = Field(default=None, min_length=1, max_length=60)
    xBairro: str = Field(min_length=1, max_length=60)
    cMun: str = Field(pattern=r"^[0-9]{7}$")
    xMun: str | None = Field(default=None, min_length=1, max_length=60)
    CEP: str | None = Field(default=None, pattern=r"^[0-9]{8}$")
    UF: str = Field(pattern=UF_OU_EX)
    cPais: str | None = Field(default=None, pattern=r"^[0-9]{1,4}$")
    xPais: str | None = Field(default=None, min_length=1, max_length=60)
    fone: str | None = Field(default=None, pattern=r"^[0-9]{7,12}$")
    email: str | None = Field(default=None, max_length=60, pattern=EMAIL)


class EmitenteBPeIn(Estrito):
    """Grupo `emit`. CNPJ numérico: a chave de acesso deste motor ainda não monta CNPJ alfanumérico."""

    CNPJ: str = Field(pattern=r"^[0-9]{14}$")
    IE: str = Field(pattern=r"^[0-9]{2,14}$")
    IEST: str | None = Field(default=None, pattern=r"^[0-9]{2,14}$")
    xNome: str = Field(min_length=2, max_length=60)
    xFant: str | None = Field(default=None, min_length=1, max_length=60)
    IM: str | None = Field(default=None, min_length=1, max_length=15)
    CNAE: str | None = Field(default=None, pattern=r"^[0-9]{7}$")
    CRT: Literal["1", "2", "3"]
    enderEmit: EnderEmitIn
    TAR: str | None = Field(default=None, min_length=1, max_length=20)
    ISUFEmit: str | None = Field(default=None, pattern=r"^[0-9]{8,9}$")
    tpRegimeIBSCBS: Literal["1", "2", "3", "4"] | None = None

    @model_validator(mode="after")
    def _im_com_cnae(self) -> EmitenteBPeIn:
        if (self.IM is None) != (self.CNAE is None):
            raise ValueError("emit: IM e CNAE vão juntos (sequência do XSD)")
        return self


class IdeBPeIn(Estrito):
    """O que o cliente informa do `ide`; série, número, cBP, cDV, tpAmb, tpEmis e dhEmi são do emissor (ONB-023)."""

    mod: Literal["63"] = "63"
    modal: Literal["1", "3", "4"]
    tpBPe: str = Field(pattern=r"^[0-9]$")
    indPres: Literal["1", "2", "3", "4", "5", "9"]
    UFIni: str = Field(pattern=UF)
    cMunIni: str = Field(pattern=r"^[0-9]{7}$")
    UFFim: str = Field(pattern=UF_OU_EX)
    cMunFim: str = Field(pattern=r"^[0-9]{7}$")


class CompradorIn(Estrito):
    """Grupo `comp`: exatamente um de CNPJ, CPF e idEstrangeiro (escolha do XSD)."""

    xNome: str = Field(min_length=2, max_length=60)
    CNPJ: str | None = Field(default=None, pattern=r"^[0-9]{14}$")
    CPF: str | None = Field(default=None, pattern=r"^[0-9]{11}$")
    idEstrangeiro: str | None = Field(default=None, min_length=5, max_length=20)
    IE: str | None = Field(default=None, pattern=r"^([0-9]{0,14}|ISENTO)$")
    enderComp: EnderecoIn

    @model_validator(mode="after")
    def _um_identificador(self) -> CompradorIn:
        if sum(valor is not None for valor in (self.CNPJ, self.CPF, self.idEstrangeiro)) != 1:
            raise ValueError("comp: informe exatamente um de CNPJ, CPF e idEstrangeiro")
        return self


class AgenciaIn(Estrito):
    xNome: str = Field(min_length=2, max_length=60)
    #: F47: agência do exterior pode ter CNPJ zerado.
    CNPJ: str = Field(pattern=r"^[0-9]{14}$")
    enderAgencia: EnderecoIn


class PassageiroIn(Estrito):
    xNome: str = Field(min_length=2, max_length=60)
    CPF: str | None = Field(default=None, pattern=r"^[0-9]{11}$")
    tpDoc: Literal["1", "2", "3", "4", "5"]
    nDoc: str = Field(min_length=2, max_length=20)
    xDoc: str | None = Field(default=None, min_length=2, max_length=100)
    dNasc: Data | None = None
    fone: str | None = Field(default=None, pattern=r"^[0-9]{7,12}$")
    email: str | None = Field(default=None, max_length=60, pattern=EMAIL)


class PassagemIn(Estrito):
    cLocOrig: str = Field(min_length=1, max_length=7)
    xLocOrig: str = Field(min_length=2, max_length=60)
    cLocDest: str = Field(min_length=1, max_length=7)
    xLocDest: str = Field(min_length=2, max_length=60)
    dhEmb: AwareDatetime
    infPassageiro: PassageiroIn | None = None


class TravessiaIn(Estrito):
    tpVeiculo: str = Field(pattern=r"^(0[1-9]|1[0-9]|2[0-9])$")
    sitVeiculo: Literal["1", "2", "3"]


class ViagemIn(Estrito):
    cPercurso: str = Field(min_length=1, max_length=20)
    xPercurso: str = Field(min_length=2, max_length=100)
    tpViagem: Literal["00", "01"]
    tpServ: str = Field(pattern=r"^([1-9]|10|11)$")
    tpAcomodacao: Literal["1", "2", "3", "4", "5"]
    tpTrecho: Literal["1", "2", "3"]
    dhViagem: AwareDatetime
    dhConexao: AwareDatetime | None = None
    prefixo: str | None = Field(default=None, min_length=1, max_length=20)
    poltrona: str | None = Field(default=None, pattern=r"^(0|[1-9][0-9]{0,2})$")
    plataforma: str | None = Field(default=None, min_length=1, max_length=10)
    infTravessia: TravessiaIn | None = None


class ComponenteIn(Estrito):
    tpComp: Literal["01", "02", "03", "04", "05", "06", "99"]
    vComp_cents: Centavos


class ValorBPeIn(Estrito):
    vBP_cents: Centavos
    vBPLiq_cents: Centavos | None = None
    vDesconto_cents: Centavos
    vPgto_cents: Centavos
    vTroco_cents: Centavos
    tpDesconto: str | None = Field(default=None, pattern=r"^(0[1-9]|1[0-3]|99)$")
    xDesconto: str | None = Field(default=None, min_length=2, max_length=100)
    cDesconto: str | None = Field(default=None, min_length=2, max_length=20)
    Comp: list[ComponenteIn] = Field(min_length=1, max_length=99)


class Icms00In(Estrito):
    CST: Literal["00"]
    vBC_cents: Centavos
    pICMS_ppm: Ppm
    vICMS_cents: Centavos


class Icms20In(Estrito):
    CST: Literal["20"]
    pRedBC_ppm: Ppm
    vBC_cents: Centavos
    pICMS_ppm: Ppm
    vICMS_cents: Centavos
    vICMSDeson_cents: Centavos | None = None
    cBenef: str | None = Field(default=None, pattern=CBENEF)

    @model_validator(mode="after")
    def _desoneracao_completa(self):
        if (self.vICMSDeson_cents is None) != (self.cBenef is None):
            raise ValueError("ICMS: vICMSDeson e cBenef vão juntos (sequência do XSD)")
        return self


class Icms45In(Estrito):
    CST: Literal["40", "41", "51"]
    vICMSDeson_cents: Centavos | None = None
    cBenef: str | None = Field(default=None, pattern=CBENEF)

    @model_validator(mode="after")
    def _desoneracao_completa(self):
        if (self.vICMSDeson_cents is None) != (self.cBenef is None):
            raise ValueError("ICMS: vICMSDeson e cBenef vão juntos (sequência do XSD)")
        return self


class Icms90In(Estrito):
    CST: Literal["90"]
    pRedBC_ppm: Ppm | None = None
    vBC_cents: Centavos
    pICMS_ppm: Ppm
    vICMS_cents: Centavos
    vCred_cents: Centavos | None = None
    vICMSDeson_cents: Centavos | None = None
    cBenef: str | None = Field(default=None, pattern=CBENEF)

    @model_validator(mode="after")
    def _desoneracao_completa(self):
        if (self.vICMSDeson_cents is None) != (self.cBenef is None):
            raise ValueError("ICMS: vICMSDeson e cBenef vão juntos (sequência do XSD)")
        return self


class IcmsSnIn(Estrito):
    CST: Literal["90"]
    indSN: Literal["1"]


class IbsUfIn(Estrito):
    pIBSUF_ppm: Ppm
    vIBSUF_cents: Centavos


class IbsMunIn(Estrito):
    pIBSMun_ppm: Ppm
    vIBSMun_cents: Centavos


class CbsIn(Estrito):
    pCBS_ppm: Ppm
    vCBS_cents: Centavos


class GrupoIbsCbsIn(Estrito):
    """`gIBSCBS` sem diferimento, devolução, redução nem tributação regular."""

    vBC_cents: Centavos
    gIBSUF: IbsUfIn
    gIBSMun: IbsMunIn
    vIBS_cents: Centavos
    gCBS: CbsIn


class IbsCbsIn(Estrito):
    """Grupo `IBSCBS` do bilhete (NT BP-e 2025.001 RTC v1.14a). CST e cClassTrib vêm do cliente (ONB-010)."""

    CST: str = Field(pattern=r"^[0-9]{3}$")
    cClassTrib: str = Field(pattern=r"^[0-9]{6}$")
    indDoacao: Literal["1"] | None = None
    gIBSCBS: GrupoIbsCbsIn | None = None


class ImpBPeIn(Estrito):
    """Exatamente um grupo de ICMS (escolha do `TImp`); IBSCBS e vTotDFe da reforma."""

    ICMS00: Icms00In | None = None
    ICMS20: Icms20In | None = None
    ICMS45: Icms45In | None = None
    ICMS90: Icms90In | None = None
    ICMSSN: IcmsSnIn | None = None
    vTotTrib_cents: Centavos | None = None
    infAdFisco: str | None = Field(default=None, min_length=1, max_length=2000)
    IBSCBS: IbsCbsIn | None = None
    vTotDFe_cents: Centavos | None = None

    @model_validator(mode="after")
    def _um_icms(self) -> ImpBPeIn:
        if sum(grupo is not None for grupo in self._grupos()) != 1:
            raise ValueError(
                "imp: informe exatamente um de ICMS00, ICMS20, ICMS45, ICMS90 e ICMSSN"
            )
        return self

    def _grupos(self) -> tuple[Estrito | None, ...]:
        return (self.ICMS00, self.ICMS20, self.ICMS45, self.ICMS90, self.ICMSSN)

    @property
    def icms(self) -> tuple[str, Estrito]:
        """(tag, grupo) do ICMS informado."""
        nomes = ("ICMS00", "ICMS20", "ICMS45", "ICMS90", "ICMSSN")
        return next((n, g) for n, g in zip(nomes, self._grupos(), strict=True) if g is not None)


class CartaoIn(Estrito):
    tpIntegra: Literal["1", "2"]
    CNPJ: str | None = Field(default=None, pattern=r"^[0-9]{14}$")
    tBand: Literal["01", "02", "03", "04", "05", "06", "99"] | None = None
    xBand: str | None = Field(default=None, min_length=2, max_length=100)
    cAut: str | None = Field(default=None, min_length=1, max_length=20)
    nsuTrans: str | None = Field(default=None, min_length=1, max_length=20)
    nsuHost: str | None = Field(default=None, min_length=1, max_length=20)
    nParcelas: str | None = Field(default=None, pattern=r"^[0-9]{3}$")
    infAdCard: str | None = Field(default=None, min_length=1, max_length=2000)


class PagamentoIn(Estrito):
    tPag: Literal["01", "02", "03", "04", "05", "06", "99"]
    xPag: str | None = Field(default=None, min_length=2, max_length=100)
    nDocPag: str | None = Field(default=None, min_length=2, max_length=20)
    vPag_cents: Centavos
    card: CartaoIn | None = None


class AutXmlIn(Estrito):
    CNPJ: str | None = Field(default=None, pattern=r"^[0-9]{14}$")
    CPF: str | None = Field(default=None, pattern=r"^[0-9]{11}$")

    @model_validator(mode="after")
    def _um(self) -> AutXmlIn:
        if (self.CNPJ is None) == (self.CPF is None):
            raise ValueError("autXML: informe exatamente um de CNPJ e CPF")
        return self


class InfAdicIn(Estrito):
    infAdFisco: str | None = Field(default=None, min_length=1, max_length=2000)
    infCpl: str | None = Field(default=None, min_length=1, max_length=5000)


class DocumentoBPeIn(Estrito):
    """Corpo do modelo 63 (ONB-012): as tags do leiaute, na mesma árvore do XML."""

    ide: IdeBPeIn
    comp: CompradorIn | None = None
    agencia: AgenciaIn | None = None
    infPassagem: PassagemIn
    infViagem: list[ViagemIn] = Field(min_length=1, max_length=99)
    infValorBPe: ValorBPeIn
    imp: ImpBPeIn
    pag: list[PagamentoIn] = Field(min_length=1, max_length=10)
    autXML: list[AutXmlIn] | None = Field(default=None, max_length=10)
    infAdic: InfAdicIn | None = None


class ContingenciaBPeIn(Estrito):
    """Emissão em contingência off-line (`tpEmis` 2, MOC §12.1): data/hora da entrada e justificativa."""

    dhCont: AwareDatetime
    xJust: str = Field(min_length=15, max_length=256)


# ----------------------------------------------------------------------------------- conferência


@dataclass(frozen=True, slots=True)
class Totais:
    """O que o motor calcula e monta: validade (F55) e `vTotDFe` (NT 2026.004 §4), já conferidos."""

    dh_validade: datetime
    vTotDFe: int | None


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

    def regra(self, campo: str, regra: str, **extra: object) -> None:
        self.add(CodigoErro.REGRA_LEIAUTE, campo=campo, regra=regra, **extra)


def validade(dh_emissao: datetime) -> datetime:
    """F55 (rejeição 506): 1 ano após a emissão — 366 dias se o período passa por um 29 de fevereiro, senão 365."""
    local = dh_emissao.astimezone(FUSO_BRASILIA)
    inicio, fim = local.date(), local.date() + timedelta(days=365)
    bissexto = any(
        dia.month == 2 and dia.day == 29
        for dia in (inicio + timedelta(days=n) for n in range(1, (fim - inicio).days + 1))
    )
    return local + timedelta(days=366 if bissexto else 365)


def _municipio(
    erros: _Coletor, campo: str, codigo: str, uf: str, regras: tuple[str, str, str]
) -> None:
    """Município existe no IBGE e é da UF; no exterior ("EX"), só 9999999 (regras: existe, UF, exterior)."""
    existe, da_uf, exterior = regras
    if uf == "EX":
        if codigo != MUNICIPIO_EXTERIOR:
            erros.regra(campo, exterior, recebido=codigo)
        return
    achado = municipio(codigo)
    if achado is None:
        erros.regra(campo, existe, recebido=codigo)
    elif achado[1] != uf:
        erros.regra(campo, da_uf, recebido=f"{codigo}/{uf}")


def _conferir_cabecalho(
    erros: _Coletor, emitente: EmitenteBPeIn, documento: DocumentoBPeIn, dh_emissao: datetime
) -> None:
    ide = documento.ide
    if ide.tpBPe != "0":
        erros.add(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            campo="ide.tpBPe",
            capacidade=f"tpBPe={ide.tpBPe}",
            motivo="só o BP-e normal (0) é montado; a substituição (3) ainda não",
        )
    if not cnpj_valido(emitente.CNPJ):
        erros.regra("emitente.CNPJ", "F28 (rejeição 207)")
    endereco = emitente.enderEmit
    _municipio(
        erros,
        "emitente.enderEmit.cMun",
        endereco.cMun,
        endereco.UF,
        ("F36 (rejeição 408)", "F35 (rejeição 407)", ""),
    )
    if ide.modal == MODAL_RODOVIARIO and emitente.TAR is None:
        erros.regra("emitente.TAR", "F37 (rejeição 414): modal rodoviário exige o TAR")
    _municipio(
        erros,
        "ide.cMunIni",
        ide.cMunIni,
        ide.UFIni,
        ("F14 (rejeição 405)", "F12 (rejeição 409)", ""),
    )
    _municipio(
        erros,
        "ide.cMunFim",
        ide.cMunFim,
        ide.UFFim,
        ("F16 (rejeição 406)", "F15 (rejeição 410)", "F17 (rejeição 411)"),
    )
    if ide.UFIni != endereco.UF:
        erros.regra("ide.UFIni", "F13 (rejeição 505): a viagem começa na UF do emitente")
    comp = documento.comp
    if comp is not None:
        if comp.CNPJ is not None and not cnpj_valido(comp.CNPJ):
            erros.regra("comp.CNPJ", "F38 (rejeição 422)")
        if comp.CPF is not None and not cpf_valido(comp.CPF):
            erros.regra("comp.CPF", "F39 (rejeição 423)")
        ender = comp.enderComp
        _municipio(
            erros,
            "comp.enderComp.cMun",
            ender.cMun,
            ender.UF,
            ("F41 (rejeição 425)", "F40 (rejeição 424)", "F42 (rejeição 426)"),
        )
    agencia = documento.agencia
    if agencia is not None:
        ender = agencia.enderAgencia
        exterior = ender.UF == "EX" and set(agencia.CNPJ) == {"0"}
        if not exterior and not cnpj_valido(agencia.CNPJ):
            erros.regra("agencia.CNPJ", "F47 (rejeição 431)")
        _municipio(
            erros,
            "agencia.enderAgencia.cMun",
            ender.cMun,
            ender.UF,
            ("F49 (rejeição 433)", "F48 (rejeição 432)", "F50 (rejeição 503)"),
        )
    passagem = documento.infPassagem
    passageiro = passagem.infPassageiro
    travessia = ide.modal == MODAL_AQUAVIARIO and any(
        v.tpServ == SERVICO_TRAVESSIA for v in documento.infViagem
    )
    if ide.UFIni != ide.UFFim and passageiro is None and not travessia:
        erros.regra(
            "infPassagem.infPassageiro",
            "F18 (rejeição 211): viagem interestadual identifica o passageiro",
        )
    if passageiro is not None and passageiro.CPF is not None and not cpf_valido(passageiro.CPF):
        erros.regra("infPassagem.infPassageiro.CPF", "F19 (rejeição 497)")
    if passagem.dhEmb < dh_emissao:
        erros.regra("infPassagem.dhEmb", "F54 (rejeição 254): embarque antes da emissão")
    elif passagem.dhEmb > validade(dh_emissao):
        erros.regra(
            "infPassagem.dhEmb", "F53 (rejeição 219): embarque mais de 1 ano depois da emissão"
        )
    for n, autorizado in enumerate(documento.autXML or (), start=1):
        if autorizado.CNPJ is not None and not cnpj_valido(autorizado.CNPJ):
            erros.regra(f"autXML[{n}].CNPJ", "F102 (rejeição 466)")
        if autorizado.CPF is not None and not cpf_valido(autorizado.CPF):
            erros.regra(f"autXML[{n}].CPF", "F103 (rejeição 467)")
    identificadores = [a.CNPJ or a.CPF for a in documento.autXML or ()]
    if len(identificadores) != len(set(identificadores)):
        erros.regra("autXML", "F104 (rejeição 412): CPF/CNPJ repetido")


def _conferir_viagens(erros: _Coletor, documento: DocumentoBPeIn) -> None:
    viagens, modal = documento.infViagem, documento.ide.modal
    trechos = [v.tpTrecho for v in viagens]
    if len(viagens) == 1:
        if trechos != [TRECHO_NORMAL]:
            erros.regra("infViagem", "F20 (rejeição 419): viagem única é do trecho normal (1)")
    else:
        if modal != MODAL_FERROVIARIO:
            erros.regra("infViagem", "F21 (rejeição 638): conexão só no modal ferroviário")
        if trechos[0] != TRECHO_INICIAL or any(t != TRECHO_CONEXAO for t in trechos[1:]):
            erros.regra("infViagem", "F22 (rejeição 420): trecho inicial (2) e depois conexões (3)")
    for n, viagem in enumerate(viagens, start=1):
        if viagem.tpTrecho == TRECHO_CONEXAO and viagem.dhConexao is None:
            erros.regra(f"infViagem[{n}].dhConexao", "F23 (rejeição 484)")
        if viagem.tpTrecho != TRECHO_CONEXAO and viagem.dhConexao is not None:
            erros.regra(f"infViagem[{n}].dhConexao", "F24 (rejeição 485)")
        if viagem.dhConexao is not None and viagem.dhConexao <= documento.infPassagem.dhEmb:
            erros.regra(
                f"infViagem[{n}].dhConexao", "F25 (rejeição 486): conexão depois do embarque"
            )
        travessia = viagem.tpServ == SERVICO_TRAVESSIA
        if modal == MODAL_AQUAVIARIO and travessia and viagem.infTravessia is None:
            erros.regra(f"infViagem[{n}].infTravessia", "F26 (rejeição 639)")
        if modal != MODAL_AQUAVIARIO and travessia:
            erros.regra(f"infViagem[{n}].tpServ", "F27 (rejeição 498): travessia só no aquaviário")


def _aritmetica(
    erros: _Coletor, grupo: str, base: int | None, ppm: int | None, valor: int | None, regra: str
) -> None:
    if base is None or ppm is None or valor is None:
        return
    esperado = arredonda_par(Decimal(base) * ppm / MILHAO)
    if valor != esperado:
        erros.add(
            CodigoErro.TRIBUTO_INCONSISTENTE,
            grupo=grupo,
            esperado=esperado,
            recebido=valor,
            regra=f"NBR 5891 (nbr5891-half-even-v1); {regra}",
        )


def _total(erros: _Coletor, tag: str, esperado: int, recebido: int, regra: str) -> None:
    if esperado != recebido:
        erros.add(
            CodigoErro.TOTAL_DIVERGENTE, tag=tag, esperado=esperado, recebido=recebido, regra=regra
        )


def _conferir_valores(
    erros: _Coletor, documento: DocumentoBPeIn, *, ano_emissao: int
) -> int | None:
    """Regras F57 a F71 e os tributos; devolve o `vTotDFe` do motor (`None` sem IBSCBS e sem valor informado)."""
    valor, imp = documento.infValorBPe, documento.imp
    if valor.vBP_cents > LIMITE_VBP:
        erros.regra("infValorBPe.vBP_cents", "F57 (rejeição 434): acima de R$ 999.999,99")
    _total(
        erros,
        "infValorBPe.Comp",
        sum(c.vComp_cents for c in valor.Comp),
        valor.vBP_cents,
        "F59 (rejeição 436): soma dos componentes = vBP",
    )
    if valor.tpDesconto is not None:
        if valor.xDesconto is None:
            erros.regra("infValorBPe.xDesconto", "F60 (rejeição 437)")
        if valor.vDesconto_cents == 0:
            erros.regra("infValorBPe.vDesconto_cents", "F61 (rejeição 401)")
        if valor.tpDesconto == "99" and valor.cDesconto is None:
            erros.regra("infValorBPe.cDesconto", "F63 (rejeição 511)")
    else:
        if valor.vDesconto_cents > 0 or valor.xDesconto is not None:
            erros.regra("infValorBPe.tpDesconto", "F62 (rejeição 500)")
        if valor.vBP_cents == 0:
            erros.regra(
                "infValorBPe.vBP_cents", "F65 (rejeição 501): bilhete sem desconto não vale zero"
            )
    _total(
        erros,
        "infValorBPe.vPgto_cents",
        valor.vBP_cents - valor.vDesconto_cents,
        valor.vPgto_cents,
        "F68 (rejeição 403): vPgto = vBP - vDesconto",
    )
    _total(
        erros,
        "pag.vPag_cents",
        valor.vPgto_cents + valor.vTroco_cents,
        sum(p.vPag_cents for p in documento.pag),
        "F67 (rejeição 438): soma das formas de pagamento = vPgto + vTroco",
    )
    for n, pagamento in enumerate(documento.pag, start=1):
        if pagamento.tPag in ("03", "04") and pagamento.card is None:
            erros.regra(f"pag[{n}].card", "F69 (rejeição 475): cartão exige o grupo card")
        cartao = pagamento.card
        if cartao is not None and cartao.CNPJ is not None and not cnpj_valido(cartao.CNPJ):
            erros.regra(f"pag[{n}].card.CNPJ", "F71 (rejeição 502)")
    nome, icms = imp.icms
    v_icms = getattr(icms, "vICMS_cents", None)
    _aritmetica(
        erros,
        nome,
        getattr(icms, "vBC_cents", None),
        getattr(icms, "pICMS_ppm", None),
        v_icms,
        "MOC BP-e 1.00b, regra F58 (rejeição 435)",
    )
    if v_icms is not None and v_icms > valor.vBP_cents:
        erros.regra(f"imp.{nome}.vICMS_cents", "F66 (rejeição 499): ICMS maior que o bilhete")
    grupo = imp.IBSCBS.gIBSCBS if imp.IBSCBS else None
    if grupo is None:
        if imp.vTotDFe_cents is None:
            return None
        v_ibs = v_cbs = 0
    else:
        regra = "NT BP-e 2025.001 RTC v1.14a (rejeições 318, 323 e 327)"
        _aritmetica(
            erros,
            "gIBSUF",
            grupo.vBC_cents,
            grupo.gIBSUF.pIBSUF_ppm,
            grupo.gIBSUF.vIBSUF_cents,
            regra,
        )
        _aritmetica(
            erros,
            "gIBSMun",
            grupo.vBC_cents,
            grupo.gIBSMun.pIBSMun_ppm,
            grupo.gIBSMun.vIBSMun_cents,
            regra,
        )
        _aritmetica(
            erros, "gCBS", grupo.vBC_cents, grupo.gCBS.pCBS_ppm, grupo.gCBS.vCBS_cents, regra
        )
        soma = grupo.gIBSUF.vIBSUF_cents + grupo.gIBSMun.vIBSMun_cents
        if grupo.vIBS_cents != soma:
            erros.add(
                CodigoErro.TRIBUTO_INCONSISTENTE,
                grupo="gIBSCBS.vIBS",
                esperado=soma,
                recebido=grupo.vIBS_cents,
                regra="vIBS = vIBSUF + vIBSMun (NT BP-e 2025.001 RTC)",
            )
        v_ibs, v_cbs = grupo.vIBS_cents, grupo.gCBS.vCBS_cents
    # NT 2026.004 v1.02 §4 (rejeição 365): em 2026 vTotDFe = vBP; a partir de 2027 vBP - vDesconto + vIBS + vCBS.
    v_tot = (
        valor.vBP_cents
        if ano_emissao < 2027
        else valor.vBP_cents - valor.vDesconto_cents + v_ibs + v_cbs
    )
    if imp.vTotDFe_cents is not None:
        _total(
            erros,
            "imp.vTotDFe_cents",
            v_tot,
            imp.vTotDFe_cents,
            "NT BP-e 2026.004 v1.02 §4 (rejeição 365)",
        )
    return v_tot


def conferir(
    emitente: EmitenteBPeIn,
    documento: DocumentoBPeIn,
    *,
    dh_emissao: datetime,
    contingencia: ContingenciaBPeIn | None = None,
) -> Totais:
    """Confere o pedido inteiro e devolve o que o motor calcula; qualquer divergência recusa (nunca corrige)."""
    erros = _Coletor()
    _conferir_cabecalho(erros, emitente, documento, dh_emissao)
    _conferir_viagens(erros, documento)
    if contingencia is not None and contingencia.dhCont > dh_emissao:
        erros.regra(
            "contingencia.dhCont", "F07 (rejeição 417): entrada em contingência depois da emissão"
        )
    ano = dh_emissao.astimezone(FUSO_BRASILIA).year
    v_tot = _conferir_valores(erros, documento, ano_emissao=ano)
    erros.levantar()
    return Totais(dh_validade=validade(dh_emissao), vTotDFe=v_tot)


__all__ = [
    "ContingenciaBPeIn",
    "DocumentoBPeIn",
    "EmitenteBPeIn",
    "Totais",
    "conferir",
    "validade",
]
