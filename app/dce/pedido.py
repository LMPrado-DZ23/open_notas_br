"""Pedido da DC-e: quem assina (`emissor`), o usuário emitente, o destinatário, os bens e os totais.

Os nomes de campo são as tags do leiaute (Manual DC-e, Anexo I; `dceTiposBasico_v1.00.xsd`) com o sufixo da unidade
(ONB-011/012): `_cents` centavos, `_dec` texto decimal. O mesmo corpo serve à rota v1 e ao `/v2/dce/documentos`: o
serviço **confere e monta, nunca corrige**. Os valores vêm prontos do cliente e são conferidos (I06-20, W16-20).

Conferências, todas juntas antes de recusar (o cliente corrige tudo de uma vez), na ordem dos códigos:

1. `PEDIDO_INVALIDO` — esquema (Pydantic, campo desconhecido recusado) e escolhas do leiaute (um identificador por
   grupo, campos de cada emissor);
2. `CAPACIDADE_INDISPONIVEL` — emissor fisco (`tpEmit` 0) ou ECT (4) (ADR 0030, item 2);
3. `CNPJ_ALFANUMERICO_NAO_ACEITO` — CNPJ com letras: o `TCnpj` e o `TChDFe` vigentes da DC-e só têm dígitos;
4. `REGRA_LEIAUTE` — regras do Anexo I e da NT 2024.001 conferíveis sem o autorizador, cada uma com a regra e a
   rejeição, inclusive a de **aplicabilidade** (C02-30: CNPJ contribuinte de ICMS não emite DC-e);
5. `TOTAL_DIVERGENTE` — `vDC` diferente da soma dos `vProd` (W16-20).

**Dado pessoal**: remetente e destinatário costumam ser pessoas físicas. Nenhum detalhe de recusa repete CPF, CNPJ do
usuário, nome, endereço ou e-mail: cada um diz o campo e a regra (`tests/test_dce_pedido.py`).
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import Field, model_validator

from app.contrato_v2.grupos import Centavos, Estrito
from app.core.ambiente import tp_amb
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.identificadores import Cnpj
from app.core.ufs import UfDesconhecida, codigo_de
from app.danfse.localidades import municipio
from app.db.models.enums import AmbienteFiscal
from notasbr.cadastros import cnpj_alfanumerico, cnpj_valido, cpf_valido

QUANTIDADE = r"^[0-9]{1,11}(\.[0-9]{1,4})?$"
VALOR_UNITARIO = r"^[0-9]{1,13}(\.[0-9]{1,8})?$"
#: idOutros: "algarismos, letras (maiúsculas e minúsculas) e os caracteres [:.+-/()]" (Anexo I C02b/E03a, E03a-60);
#: até 20 posições (XSD, que prevalece sobre os 60 do manual).
ID_OUTROS = r"^[A-Za-z0-9:.+\-/()]{2,20}$"
EMAIL = r"^[^@]+@[^\.]+\..+$"
#: Exterior: UF "EX", município 9999999 (E10-30) e país diferente de Brasil (E14-30).
UF_EXTERIOR = "EX"
MUNICIPIO_EXTERIOR = "9999999"
PAIS_BRASIL = "1058"
#: Limites da NT 2024.001 v1.30/v1.40 (I06-10, rejeição 777; W16-10, rejeição 776): R$ 100.000.000,00.
LIMITE_CENTAVOS = 10_000_000_000
#: Tolerância da I06-20 (rejeição 629): R$ 0,01 para mais ou para menos.
TOLERANCIA_I06 = 1
#: `tpEmit` por emissor (Anexo I B08a; NT 2024.001 §7.1).
TP_EMIT = {
    "fisco": "0",
    "marketplace": "1",
    "emissao_propria": "2",
    "transportadora": "3",
    "ect": "4",
}
#: Exceção do MEI na C02-30 (NT 2024.001 v1.40, cronograma): homologação 06/01/2027 e produção 27/01/2027.
VIGENCIA_MEI = {
    tp_amb(AmbienteFiscal.HOMOLOGACAO): date(2027, 1, 6),
    tp_amb(AmbienteFiscal.PRODUCAO): date(2027, 1, 27),
}
#: Papéis em que o tenant pode assinar (ONB-181). O Anexo III v1.10 (§§1.2 a 1.4) não exige credenciamento "no primeiro
#: momento"; da transportadora exige a habilitação para emitir CT-e no CCC (D13-30, rejeição 266), que só o autorizador vê.
PapelDCe = Literal["marketplace", "transportadora", "emissao_propria"]
REGRA_PAPEIS = (
    "Manual DC-e, Anexo III v1.10, §§1.2 a 1.4 (papéis declarados pelo operador para o tenant)"
)
REGRA_EMISSORES = "Manual DC-e, Visão Geral §2.2.3; Anexo III §2; NT 2024.001 (tpEmit 4); ADR 0030"


class EnderecoEmitDCeIn(Estrito):
    """`TEndeEmi`: no Brasil (C13-10); `cPais`/`xPais` são escritos pelo motor (1058, BRASIL)."""

    xLgr: str = Field(min_length=2, max_length=60)
    nro: str = Field(min_length=1, max_length=60)
    xCpl: str | None = Field(default=None, min_length=1, max_length=60)
    xBairro: str = Field(min_length=2, max_length=60)
    cMun: str = Field(pattern=r"^[0-9]{7}$")
    xMun: str | None = Field(default=None, min_length=2, max_length=60)
    UF: str = Field(pattern=r"^[A-Z]{2}$")
    CEP: str = Field(pattern=r"^[0-9]{8}$")
    fone: str | None = Field(default=None, pattern=r"^[0-9]{7,12}$")


class EnderecoDestDCeIn(EnderecoEmitDCeIn):
    """`TEndeDest`: pode ser no exterior (`UF` "EX"), com o país do destino."""

    cPais: str | None = Field(default=None, pattern=r"^[0-9]{1,4}$")
    xPais: str | None = Field(default=None, min_length=2, max_length=60)
    email: str | None = Field(default=None, min_length=1, max_length=60, pattern=EMAIL)


def _um(*valores: object) -> bool:
    return sum(valor is not None for valor in valores) == 1


class EmitDCeIn(Estrito):
    """Grupo `emit` — o **usuário emitente**, quem remete o bem (Anexo I C01): exatamente um identificador.

    `condicao` não vai ao XML: é a declaração do enquadramento que a regra C02-30 exige (ADR 0030, item 3).
    """

    CNPJ: Cnpj | None = None
    CPF: str | None = Field(default=None, pattern=r"^[0-9]{11}$")
    idOutros: str | None = Field(default=None, pattern=ID_OUTROS)
    xNome: str = Field(min_length=2, max_length=60)
    enderEmit: EnderecoEmitDCeIn
    condicao: Literal["nao_contribuinte", "mei_consumidor_final"] = Field(
        description=(
            "declaração do usuário emitente (regra C02-30, rejeição 812): `nao_contribuinte` do ICMS, ou "
            "`mei_consumidor_final` (MEI remetendo a consumidor final pessoa física, NT 2024.001 v1.40)"
        )
    )

    @model_validator(mode="after")
    def _um_identificador(self) -> EmitDCeIn:
        if not _um(self.CNPJ, self.CPF, self.idOutros):
            raise ValueError("emit: informe exatamente um de CNPJ, CPF e idOutros")
        return self


class EmissorDCeIn(Estrito):
    """Quem assina e numera (grupo D do Anexo I; ADR 0030, item 2): o tenant.

    - `marketplace` (`tpEmit` 1): `CNPJ`, `xNome` e `Site` do marketplace;
    - `emissao_propria` (2): sem grupo D; quem assina é o próprio usuário emitente (CNPJ);
    - `transportadora` (3): `CNPJ` e `xNome` da transportadora;
    - `fisco` (0) e `ect` (4) são recusados (409): assinatura da SEFAZ ou dos Correios.
    """

    tipo: Literal["marketplace", "emissao_propria", "transportadora", "fisco", "ect"]
    CNPJ: Cnpj | None = None
    xNome: str | None = Field(default=None, min_length=2, max_length=60)
    Site: str | None = Field(default=None, min_length=2, max_length=120)

    @model_validator(mode="after")
    def _campos_do_tipo(self) -> EmissorDCeIn:
        if self.tipo == "emissao_propria":
            if any(v is not None for v in (self.CNPJ, self.xNome, self.Site)):
                raise ValueError("emissor: emissão própria não tem grupo D (C02-40)")
        elif self.tipo in ("marketplace", "transportadora"):
            if self.CNPJ is None or self.xNome is None:
                raise ValueError(f"emissor: {self.tipo} exige CNPJ e xNome (grupo D)")
            if (self.Site is None) == (self.tipo == "marketplace"):
                raise ValueError(
                    "emissor: Site é obrigatório no marketplace e não existe na transportadora"
                )
        return self

    @property
    def tp_emit(self) -> str:
        return TP_EMIT[self.tipo]


class DestDCeIn(Estrito):
    """Grupo `dest`: exatamente um de CNPJ, CPF e idOutros. Em homologação o `xNome` sai com a literal da E04-20."""

    CNPJ: Cnpj | None = None
    CPF: str | None = Field(default=None, pattern=r"^[0-9]{11}$")
    idOutros: str | None = Field(default=None, pattern=ID_OUTROS)
    xNome: str = Field(min_length=2, max_length=60)
    enderDest: EnderecoDestDCeIn

    @model_validator(mode="after")
    def _um_identificador(self) -> DestDCeIn:
        if not _um(self.CNPJ, self.CPF, self.idOutros):
            raise ValueError("dest: informe exatamente um de CNPJ, CPF e idOutros")
        return self


class AutXmlDCeIn(Estrito):
    CNPJ: Cnpj | None = None
    CPF: str | None = Field(default=None, pattern=r"^[0-9]{11}$")

    @model_validator(mode="after")
    def _um_identificador(self) -> AutXmlDCeIn:
        if not _um(self.CNPJ, self.CPF):
            raise ValueError("autXML: informe exatamente um de CNPJ e CPF")
        return self


class ProdDCeIn(Estrito):
    xProd: str = Field(min_length=1, max_length=120)
    NCM: str = Field(
        pattern=r"^([0-9]{2}|[0-9]{8})$",
        description="capítulo (2 dígitos) ou NCM completo; 00000000 quando não classificável (I03-10)",
    )
    qCom_dec: str = Field(pattern=QUANTIDADE, description="quantidade, até 4 casas (TDec_1104Opc)")
    vUnCom_dec: str = Field(pattern=VALOR_UNITARIO, description="valor unitário, até 8 casas")
    vProd_cents: Centavos


class DetDCeIn(Estrito):
    prod: ProdDCeIn
    infAdProd: str | None = Field(default=None, min_length=1, max_length=500)


class TotalDCeIn(Estrito):
    vDC_cents: Centavos


class TranspDCeIn(Estrito):
    modTrans: Literal["0", "1", "2"] = Field(
        description="0 correios; 1 conta própria; 2 empresa transportadora (Anexo I X02)"
    )
    CNPJTransp: Cnpj | None = None


class ObsDCeIn(Estrito):
    xCampo: str = Field(min_length=1, max_length=20)
    xTexto: str = Field(min_length=1, max_length=60)


class InfAdicDCeIn(Estrito):
    """Campos do usuário emitente e, do marketplace ou da transportadora, os do grupo de uso deles (NT 2024.001)."""

    infCpl: str | None = Field(default=None, min_length=1, max_length=5000)
    obsEmit: list[ObsDCeIn] = Field(default_factory=list, max_length=10)
    infAdMarketplace: str | None = Field(default=None, min_length=1, max_length=5000)
    obsMarketplace: list[ObsDCeIn] = Field(default_factory=list, max_length=10)


class DocumentoDCeIn(Estrito):
    emit: EmitDCeIn
    dest: DestDCeIn
    autXML: list[AutXmlDCeIn] = Field(default_factory=list, max_length=10)
    det: list[DetDCeIn] = Field(min_length=1, max_length=999)
    total: TotalDCeIn
    transp: TranspDCeIn
    infAdic: InfAdicDCeIn | None = None


@dataclass(frozen=True, slots=True)
class Totais:
    """Total calculado pelo motor, em centavos, já conferido contra o informado."""

    vDC: int


@dataclass(slots=True)
class _Coletor:
    itens: dict[CodigoErro, list[dict[str, object]]] = field(default_factory=dict)

    def add(self, codigo: CodigoErro, **detalhe: object) -> None:
        self.itens.setdefault(codigo, []).append(detalhe)

    def levantar(self) -> None:
        for codigo in (
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            CodigoErro.CNPJ_ALFANUMERICO_NAO_ACEITO,
            CodigoErro.REGRA_LEIAUTE,
            CodigoErro.TOTAL_DIVERGENTE,
        ):
            if codigo in self.itens:
                detalhes = self.itens[codigo]
                raise ErroDeCliente(
                    codigo,
                    detalhe=f"{len(detalhes)} divergência(s); veja `detalhes`",
                    detalhes=detalhes,
                )


def cnpj_assinante(emissor: EmissorDCeIn, emit: EmitDCeIn) -> str:
    """CNPJ que vai na chave e no certificado (NT 2024.001 §3.1): o do grupo D ou o do usuário emitente."""
    return (emissor.CNPJ if emissor.tipo != "emissao_propria" else emit.CNPJ) or ""


def _regra(erros: _Coletor, campo: str, regra: str) -> None:
    erros.add(CodigoErro.REGRA_LEIAUTE, campo=campo, regra=regra)


def _conferir_emissor(
    erros: _Coletor, emissor: EmissorDCeIn, emit: EmitDCeIn, papeis: Collection[str] | None
) -> None:
    if emissor.tipo in ("fisco", "ect"):
        erros.add(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            campo="emissor.tipo",
            capacidade=f"tpEmit={emissor.tp_emit}",
            motivo=(
                "emissão pelo aplicativo do fisco, assinada pela SEFAZ"
                if emissor.tipo == "fisco"
                else "emissão exclusiva dos Correios (ECT), assinada pela ECT"
            ),
            regra=REGRA_EMISSORES,
        )
        return
    if papeis is not None and emissor.tipo not in papeis:
        erros.add(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            campo="emissor.tipo",
            capacidade=f"papel={emissor.tipo}",
            motivo="papel fora dos declarados pelo operador para este tenant (GET /v2/capacidades, item dce, `papeis`)",
            regra=REGRA_PAPEIS,
        )
        return
    if emissor.tipo == "emissao_propria" and emit.CNPJ is None:
        _regra(
            erros,
            "emit",
            "C02a-20 (rejeição 407): emissão por CPF ou idOutros exige marketplace ou transportadora; a emissão "
            "própria é só de CNPJ (Anexo III §1.3)",
        )
    if emissor.CNPJ is not None and not cnpj_valido(emissor.CNPJ):
        regra = (
            "D09-10 (rejeição 270): CNPJ do marketplace inválido"
            if emissor.tipo == "marketplace"
            else "D13-10 (rejeição 267): CNPJ da transportadora inválido"
        )
        _regra(erros, "emissor.CNPJ", regra)


def _conferir_cnpj_numerico(
    erros: _Coletor, emissor: EmissorDCeIn, documento: DocumentoDCeIn
) -> None:
    """CNPJ com letras não cabe no leiaute vigente da DC-e: `TCnpj` `[0-9]{14}` e `TChDFe` só de dígitos
    (`tiposGeralDCe_v1.00.xsd`). A NT Conjunta DF-e 2025.001 v1.00 (p. 4), que implanta as letras, não lista a DC-e."""
    campos = {
        "emissor.CNPJ": emissor.CNPJ,
        "emit.CNPJ": documento.emit.CNPJ,
        "dest.CNPJ": documento.dest.CNPJ,
        "transp.CNPJTransp": documento.transp.CNPJTransp,
        **{f"autXML[{n}].CNPJ": item.CNPJ for n, item in enumerate(documento.autXML, start=1)},
    }
    for campo, valor in campos.items():
        if cnpj_alfanumerico(valor):
            erros.add(
                CodigoErro.CNPJ_ALFANUMERICO_NAO_ACEITO,
                campo=campo,
                regra="TCnpj do tiposGeralDCe_v1.00.xsd: só dígitos",
            )


def _conferir_aplicabilidade(
    erros: _Coletor, documento: DocumentoDCeIn, *, dh_emissao: datetime, ambiente: str
) -> None:
    """C02-30 (rejeição 812) e a exceção do MEI (NT 2024.001 v1.40): a DC-e não é documento de venda."""
    emit, dest = documento.emit, documento.dest
    if emit.condicao != "mei_consumidor_final":
        return
    if emit.CNPJ is None:
        _regra(erros, "emit.condicao", "C02-30: a exceção do MEI é de usuário emitente com CNPJ")
    if dest.CNPJ is not None:
        _regra(
            erros,
            "emit.condicao",
            "C02-30 (rejeição 812): a exceção do MEI vale só para consumidor final identificado por CPF (E03) ou "
            "idOutros (E03a); destinatário com CNPJ exige documento fiscal",
        )
    vigencia = VIGENCIA_MEI[ambiente]
    if dh_emissao.date() < vigencia:
        _regra(
            erros,
            "emit.condicao",
            f"C02-30 (rejeição 812): a exceção do MEI vigora a partir de {vigencia.isoformat()} neste ambiente "
            "(NT 2024.001 v1.40, cronograma)",
        )


def _conferir_municipio(
    erros: _Coletor, onde: str, endereco: EnderecoEmitDCeIn, inexistente: str, divergente: str
) -> None:
    achado = municipio(endereco.cMun)
    if achado is None:
        _regra(erros, f"{onde}.cMun", inexistente)
    elif achado[1] != endereco.UF:
        _regra(erros, f"{onde}.cMun", divergente)


def _conferir_partes(erros: _Coletor, emissor: EmissorDCeIn, documento: DocumentoDCeIn) -> None:
    emit, dest = documento.emit, documento.dest
    if emit.CNPJ is not None and not cnpj_valido(emit.CNPJ):
        _regra(erros, "emit.CNPJ", "C02-10 (rejeição 207): CNPJ do usuário emitente inválido")
    if emit.CPF is not None and not cpf_valido(emit.CPF):
        _regra(erros, "emit.CPF", "C02a-10 (rejeição 401): CPF do usuário emitente inválido")
    if emit.enderEmit.UF == UF_EXTERIOR:
        _regra(erros, "emit.enderEmit.UF", "C13-10 (rejeição 276): o usuário emitente é do Brasil")
    else:
        try:
            codigo_de(emit.enderEmit.UF)
        except UfDesconhecida:
            _regra(erros, "emit.enderEmit.UF", "UF fora da tabela do IBGE (Visão Geral §8.1)")
        _conferir_municipio(
            erros,
            "emit.enderEmit",
            emit.enderEmit,
            "C09-10 (rejeição 272): município inexistente",
            "C09-20 (rejeição 273): município de outra UF",
        )
    if dest.CNPJ is not None and not cnpj_valido(dest.CNPJ):
        _regra(erros, "dest.CNPJ", "E02-10 (rejeição 208): CNPJ do destinatário inválido")
    if dest.CPF is not None and not cpf_valido(dest.CPF):
        _regra(erros, "dest.CPF", "E03-10 (rejeição 237): CPF do destinatário inválido")
    endereco = dest.enderDest
    if endereco.UF == UF_EXTERIOR:
        if endereco.cMun != MUNICIPIO_EXTERIOR:
            _regra(erros, "dest.enderDest.cMun", "E10-30 (rejeição 509): exterior exige 9999999")
        if endereco.cPais in (None, PAIS_BRASIL) or endereco.xPais is None:
            _regra(
                erros,
                "dest.enderDest.cPais",
                "E14-30 (rejeição 926): exterior exige cPais e xPais, com cPais diferente de 1058",
            )
    else:
        _conferir_municipio(
            erros,
            "dest.enderDest",
            endereco,
            "E10-10 (rejeição 274): município inexistente",
            "E10-20 (rejeição 275): município de outra UF",
        )
    for n, autorizado in enumerate(documento.autXML, start=1):
        onde = f"autXML[{n}]"
        if autorizado.CNPJ is not None:
            if not cnpj_valido(autorizado.CNPJ):
                _regra(erros, f"{onde}.CNPJ", "F02-10 (rejeição 499): CNPJ autorizado inválido")
            elif autorizado.CNPJ == dest.CNPJ:
                _regra(erros, f"{onde}.CNPJ", "F02-20 (rejeição 495): CNPJ do destinatário")
            elif emissor.tipo == "marketplace" and autorizado.CNPJ == emissor.CNPJ:
                _regra(erros, f"{onde}.CNPJ", "F02-30 (rejeição 496): CNPJ do marketplace")
        elif not cpf_valido(autorizado.CPF):
            _regra(erros, f"{onde}.CPF", "F03-10 (rejeição 497): CPF autorizado inválido")
        elif autorizado.CPF == dest.CPF:
            _regra(erros, f"{onde}.CPF", "F03-20 (rejeição 498): CPF do destinatário")
    adicionais = documento.infAdic
    if adicionais is not None:
        if adicionais.infAdMarketplace is not None and emissor.tipo != "marketplace":
            _regra(
                erros,
                "infAdic.infAdMarketplace",
                "Anexo I Z04: informações adicionais do marketplace, só na emissão por marketplace",
            )
        if adicionais.obsMarketplace and emissor.tipo not in ("marketplace", "transportadora"):
            _regra(
                erros,
                "infAdic.obsMarketplace",
                "NT 2024.001 Z07 (v1.10): campo do marketplace ou da transportadora",
            )


def valor_esperado(prod: ProdDCeIn) -> int:
    """I06-20 (*4): `vUnCom x qCom` arredondado a duas casas, em centavos."""
    reais = Decimal(prod.vUnCom_dec) * Decimal(prod.qCom_dec)
    return int((reais * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _conferir_itens(erros: _Coletor, documento: DocumentoDCeIn) -> None:
    for n, det in enumerate(documento.det, start=1):
        prod = det.prod
        if Decimal(prod.qCom_dec) == 0:
            _regra(erros, f"det[{n}].prod.qCom_dec", "TDec_1104Opc: quantidade diferente de zero")
        esperado = valor_esperado(prod)
        if abs(prod.vProd_cents - esperado) > TOLERANCIA_I06:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.vProd_cents",
                regra="I06-20 (rejeição 629): vUnCom x qCom arredondado a 2 casas, tolerância de R$ 0,01",
                esperado=esperado,
                recebido=prod.vProd_cents,
            )
        if prod.vProd_cents > LIMITE_CENTAVOS:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.vProd_cents",
                regra="I06-10 (rejeição 777): acima de R$ 100.000.000,00 (NT 2024.001 v1.30)",
            )


def conferir(
    emissor: EmissorDCeIn,
    documento: DocumentoDCeIn,
    *,
    dh_emissao: datetime,
    ambiente: str,
    papeis: Collection[str] | None,
) -> Totais:
    """Confere o pedido inteiro e devolve o total do motor; qualquer divergência recusa (nunca corrige).

    `ambiente` é o `tpAmb` ("1" ou "2"); `dh_emissao` no fuso de Brasília. `papeis` são os do tenant
    (`Tenant.papeis_dce`); `None`, não declarados, não recusa.
    """
    erros = _Coletor()
    _conferir_cnpj_numerico(erros, emissor, documento)
    _conferir_emissor(erros, emissor, documento.emit, papeis)
    _conferir_aplicabilidade(erros, documento, dh_emissao=dh_emissao, ambiente=ambiente)
    _conferir_partes(erros, emissor, documento)
    _conferir_itens(erros, documento)
    soma = sum(det.prod.vProd_cents for det in documento.det)
    if documento.total.vDC_cents != soma:
        erros.add(
            CodigoErro.TOTAL_DIVERGENTE,
            tag="total.vDC_cents",
            esperado=soma,
            recebido=documento.total.vDC_cents,
            regra="W16-20: vDC é a soma dos vProd",
        )
    if soma > LIMITE_CENTAVOS:
        _regra(erros, "total.vDC_cents", "W16-10 (rejeição 776): acima de R$ 100.000.000,00")
    erros.levantar()
    return Totais(vDC=soma)


def identificador(grupo: EmitDCeIn | DestDCeIn) -> tuple[str, str]:
    """(tag, valor) do identificador do grupo: CNPJ, CPF ou idOutros."""
    if grupo.CNPJ is not None:
        return "CNPJ", grupo.CNPJ
    if grupo.CPF is not None:
        return "CPF", grupo.CPF
    # O validador do grupo exige exatamente um dos três.
    return "idOutros", str(grupo.idOutros)


__all__ = [
    "LIMITE_CENTAVOS",
    "TP_EMIT",
    "VIGENCIA_MEI",
    "AutXmlDCeIn",
    "DestDCeIn",
    "DetDCeIn",
    "DocumentoDCeIn",
    "EmissorDCeIn",
    "EmitDCeIn",
    "EnderecoDestDCeIn",
    "EnderecoEmitDCeIn",
    "InfAdicDCeIn",
    "ObsDCeIn",
    "PapelDCe",
    "ProdDCeIn",
    "Totais",
    "TotalDCeIn",
    "TranspDCeIn",
    "cnpj_assinante",
    "conferir",
    "identificador",
    "valor_esperado",
]
