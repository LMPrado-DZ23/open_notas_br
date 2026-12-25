"""Pedido do BP-e TA (transporte aéreo, `modal` 2) com tributos e valores **já calculados pelo cliente**.

Fonte: NT BP-e TA 2025.002 v2.00 (`sources/oficiais/insumos-2026-12-03/bpe/notas-tecnicas/BP-e-TA-NT-BP-e-TA-NT-2025-
002-RTC-v2.00.pdf`), regras F01 a F162 e layout do capítulo 9, com as NTs 2026.001, 2026.002 e 2026.004 que ela manda
aplicar, e o `TBPeTA` do `bpeTiposBasico_v1.00.xsd`. Diferenças para o BP-e normal: voo no lugar de percurso, IBS/CBS
**obrigatório** e sem ICMS, `vTotDFe` sempre montado, emitente com IE opcional, comprador sem endereço obrigatório
(NT 2026.004 §5) e `dhValidade` informada pelo cliente (a NT TA não traz a conta da regra F55 do BP-e normal).

Recusados com `CAPACIDADE_INDISPONIVEL`: `tpBPe` 3 (substituição, `infBPeSub`) e `tpCompra` 2 (vinculado a BP-e
múltiplo, `infBPeVinculado`), que dependem de consulta ao banco do autorizador; `gMultaJuros`, `gCompraGov` e os grupos
de diferimento, redução, devolução e tributação regular do IBS/CBS não existem neste pedido. A regra F13 (UF de início =
UF do emitente) não é aplicada: o histórico da NT (v1.06) diz que ela foi retirada.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, model_validator

from app.bpe.conferencia import Coletor, aritmetica, municipio_confere, total
from app.bpe.pedido import (
    UF,
    UF_OU_EX,
    AgenciaIn,
    AutXmlBpeIn,
    ContingenciaBPeIn,
    EnderecoBpeIn,
    EnderEmitIn,
    IbsCbsBpeIn,
    InfAdicBpeIn,
    PagamentoBpeIn,
    PassageiroIn,
)
from app.contrato_v2.grupos import Centavos, Estrito
from app.core.catalogo_erros import CodigoErro
from app.core.fiscal import FUSO_BRASILIA
from app.core.idempotencia_corpo import Antes
from app.core.identificadores import Cnpj
from notasbr.cadastros import cnpj_valido, cpf_valido

#: F63 (rejeição 434): o valor do bilhete não passa de R$ 9.999.999,99.
LIMITE_VBP = 999_999_999
NT = "NT BP-e TA 2025.002 v2.00"
TP_COMPRA_NORMAL, TP_COMPRA_MULTIPLO, TP_COMPRA_VINCULADO = "0", "1", "2"
TRECHO_NORMAL, TRECHO_INICIAL, TRECHO_CONEXAO = "1", "2", "3"


class EmitenteTAIn(Estrito):
    """Grupo `emit` do TA: IE opcional, sem IEST, IM, CNAE nem TAR. CNPJ numérico ou alfanumérico (`TCnpj` do pacote)."""

    CNPJ: Cnpj
    IE: str | None = Field(default=None, pattern=r"^[0-9]{2,14}$")
    xNome: str = Field(min_length=2, max_length=60)
    xFant: str | None = Field(default=None, min_length=1, max_length=60)
    CRT: Literal["1", "2", "3"]
    enderEmit: EnderEmitIn
    ISUFEmit: str | None = Field(default=None, pattern=r"^[0-9]{8,9}$")
    tpRegimeIBSCBS: Literal["1", "2", "3", "4"] | None = None


class IdeTAIn(Estrito):
    """O que o cliente informa do `ide`; série, número, cBP, cDV, tpAmb, tpEmis, dhEmi e `modal` (2) são do emissor."""

    mod: Literal["63"] = "63"
    tpBPe: Annotated[Literal["0", "3"], Antes("0")]
    tpCompra: Annotated[Literal["0", "1", "2"], Antes("0")]
    indPres: Literal["1", "2", "3", "4", "5", "9"]
    UFIni: str = Field(pattern=UF)
    cMunIni: str = Field(pattern=r"^[0-9]{7}$")
    UFFim: str = Field(pattern=UF_OU_EX)
    cMunFim: str = Field(pattern=r"^[0-9]{7}$")
    nroBPIATA: str | None = Field(default=None, min_length=1, max_length=20)


class CompradorTAIn(Estrito):
    """`comp`: um de CNPJ, CPF e idEstrangeiro; endereço opcional (NT 2026.004 §5)."""

    xNome: str = Field(min_length=2, max_length=60)
    CNPJ: Cnpj | None = None
    CPF: str | None = Field(default=None, pattern=r"^[0-9]{11}$")
    idEstrangeiro: str | None = Field(default=None, min_length=5, max_length=20)
    IE: str | None = Field(default=None, pattern=r"^([0-9]{0,14}|ISENTO)$")
    enderComp: EnderecoBpeIn | None = None

    @model_validator(mode="after")
    def _um_identificador(self) -> CompradorTAIn:
        if sum(v is not None for v in (self.CNPJ, self.CPF, self.idEstrangeiro)) != 1:
            raise ValueError("comp: informe exatamente um de CNPJ, CPF e idEstrangeiro")
        return self


class PassagemTAIn(Estrito):
    dhEmb: AwareDatetime
    dhValidade: AwareDatetime
    infPassageiro: PassageiroIn | None = None


class ViagemTAIn(Estrito):
    nroVoo: str = Field(min_length=1, max_length=20)
    SiglaCiaOperVoo: str = Field(min_length=1, max_length=3)
    tpViagem: Literal["00", "01", "02", "03"]
    cAeroOrig: str = Field(min_length=3, max_length=4)
    cAeroDest: str = Field(min_length=3, max_length=4)
    tpServ: Literal["12", "13"]
    tpAcomodacao: Literal["6", "7"]
    tpTrecho: Literal["1", "2", "3"]
    dhViagem: AwareDatetime
    dhConexao: AwareDatetime | None = None


class ComponenteTAIn(Estrito):
    tpComp: Literal["01", "03", "06", "07", "08", "99"]
    vComp_cents: Centavos


class ValorTAIn(Estrito):
    vBP_cents: Centavos
    vBPLiq_cents: Centavos | None = None
    vDesconto_cents: Centavos
    vPgto_cents: Centavos
    vTroco_cents: Centavos
    tpDesconto: Literal["03", "09", "10", "11", "12", "13", "99"] | None = None
    xDesconto: str | None = Field(default=None, min_length=2, max_length=100)
    cDesconto: str | None = Field(default=None, min_length=2, max_length=20)
    Comp: list[ComponenteTAIn] = Field(min_length=1, max_length=99)


class ImpTAIn(Estrito):
    """`imp` do TA: IBS/CBS obrigatório, sem ICMS."""

    IBSCBS: IbsCbsBpeIn
    vINSSRet_cents: Centavos | None = None
    vTotTrib_cents: Centavos | None = None
    infAdFisco: str | None = Field(default=None, min_length=1, max_length=2000)
    vTotDFe_cents: Centavos | None = None


class DocumentoTAIn(Estrito):
    """Corpo do BP-e TA (as tags do leiaute, na mesma árvore do XML)."""

    ide: IdeTAIn
    comp: CompradorTAIn | None = None
    agencia: AgenciaIn | None = None
    infPassagem: PassagemTAIn
    infViagem: list[ViagemTAIn] = Field(min_length=1, max_length=99)
    infValorBPe: ValorTAIn
    imp: ImpTAIn
    pag: list[PagamentoBpeIn] = Field(min_length=1, max_length=10)
    autXML: list[AutXmlBpeIn] | None = Field(default=None, max_length=10)
    infAdic: InfAdicBpeIn | None = None


@dataclass(frozen=True, slots=True)
class TotaisTA:
    """O que o motor monta, já conferido: o `vTotDFe` (obrigatório no TA)."""

    vTotDFe: int


def _conferir_cabecalho(
    erros: Coletor, emitente: EmitenteTAIn, documento: DocumentoTAIn, dh_emissao: datetime
) -> None:
    ide = documento.ide
    if ide.tpBPe != "0":
        erros.add(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            campo="ide.tpBPe",
            capacidade=f"tpBPe={ide.tpBPe}",
            motivo="só o BP-e TA normal (0) é montado; a substituição (3, infBPeSub) ainda não",
        )
    if ide.tpCompra == TP_COMPRA_VINCULADO:
        erros.add(
            CodigoErro.CAPACIDADE_INDISPONIVEL,
            campo="ide.tpCompra",
            capacidade="tpCompra=2",
            motivo="BP-e vinculado a BP-e múltiplo (infBPeVinculado) ainda não",
        )
    if not cnpj_valido(emitente.CNPJ):
        erros.regra("emitente.CNPJ", f"F24 (rejeição 207, {NT})")
    endereco = emitente.enderEmit
    municipio_confere(
        erros,
        "emitente.enderEmit.cMun",
        endereco.cMun,
        endereco.UF,
        (f"F33 (rejeição 408, {NT})", f"F32 (rejeição 407, {NT})", ""),
    )
    municipio_confere(
        erros,
        "ide.cMunIni",
        ide.cMunIni,
        ide.UFIni,
        (f"F14 (rejeição 405, {NT})", f"F12 (rejeição 409, {NT})", ""),
    )
    municipio_confere(
        erros,
        "ide.cMunFim",
        ide.cMunFim,
        ide.UFFim,
        (f"F16 (rejeição 406, {NT})", f"F15 (rejeição 410, {NT})", f"F17 (rejeição 411, {NT})"),
    )
    comp = documento.comp
    if comp is not None:
        if comp.CNPJ is not None and not cnpj_valido(comp.CNPJ):
            erros.regra("comp.CNPJ", f"F34 (rejeição 422, {NT})")
        if comp.CPF is not None and not cpf_valido(comp.CPF):
            erros.regra("comp.CPF", f"F35 (rejeição 423, {NT})")
        ender = comp.enderComp
        if ender is not None:
            municipio_confere(
                erros,
                "comp.enderComp.cMun",
                ender.cMun,
                ender.UF,
                (
                    f"F37 (rejeição 425, {NT})",
                    f"F36 (rejeição 424, {NT})",
                    f"F38 (rejeição 426, {NT})",
                ),
            )
    agencia = documento.agencia
    if agencia is not None:
        ender = agencia.enderAgencia
        exterior = ender.UF == "EX" and set(agencia.CNPJ) == {"0"}
        if not exterior and not cnpj_valido(agencia.CNPJ):
            erros.regra("agencia.CNPJ", f"F43 (rejeição 431, {NT})")
        municipio_confere(
            erros,
            "agencia.enderAgencia.cMun",
            ender.cMun,
            ender.UF,
            (f"F45 (rejeição 433, {NT})", f"F44 (rejeição 432, {NT})", f"F46 (rejeição 503, {NT})"),
        )
    passagem = documento.infPassagem
    passageiro = passagem.infPassageiro
    multiplo = ide.tpCompra == TP_COMPRA_MULTIPLO
    if not multiplo and passageiro is None:
        erros.regra("infPassagem.infPassageiro", f"F50 (rejeição 441, {NT})")
    if multiplo and passageiro is not None:
        erros.regra(
            "infPassagem.infPassageiro",
            f"F51 (rejeição 442, {NT}): BP-e múltiplo não leva passageiro",
        )
    if multiplo and comp is None:
        erros.regra("comp", f"F52 (rejeição 443, {NT}): BP-e múltiplo exige o comprador")
    if passageiro is not None and passageiro.CPF is not None and not cpf_valido(passageiro.CPF):
        erros.regra("infPassagem.infPassageiro.CPF", f"F18 (rejeição 497, {NT})")
    if passagem.dhEmb < dh_emissao:
        erros.regra("infPassagem.dhEmb", f"F49 (rejeição 254, {NT}): embarque antes da emissão")
    for n, autorizado in enumerate(documento.autXML or (), start=1):
        if autorizado.CNPJ is not None and not cnpj_valido(autorizado.CNPJ):
            erros.regra(f"autXML[{n}].CNPJ", f"autXML (rejeição 466, {NT})")
        if autorizado.CPF is not None and not cpf_valido(autorizado.CPF):
            erros.regra(f"autXML[{n}].CPF", f"autXML (rejeição 467, {NT})")
    identificadores = [a.CNPJ or a.CPF for a in documento.autXML or ()]
    if len(identificadores) != len(set(identificadores)):
        erros.regra("autXML", f"autXML (rejeição 412, {NT}): CPF/CNPJ repetido")


def _conferir_viagens(erros: Coletor, documento: DocumentoTAIn) -> None:
    viagens = documento.infViagem
    trechos = [v.tpTrecho for v in viagens]
    if len(viagens) == 1:
        if trechos != [TRECHO_NORMAL]:
            erros.regra(
                "infViagem", f"F19 (rejeição 419, {NT}): viagem única é do trecho normal (1)"
            )
    elif trechos[0] != TRECHO_INICIAL or any(t != TRECHO_CONEXAO for t in trechos[1:]):
        erros.regra(
            "infViagem", f"F20 (rejeição 420, {NT}): trecho inicial (2) e depois conexões (3)"
        )
    for n, viagem in enumerate(viagens, start=1):
        if viagem.tpTrecho == TRECHO_CONEXAO and viagem.dhConexao is None:
            erros.regra(f"infViagem[{n}].dhConexao", f"F21 (rejeição 484, {NT})")
        if viagem.tpTrecho != TRECHO_CONEXAO and viagem.dhConexao is not None:
            erros.regra(f"infViagem[{n}].dhConexao", f"F22 (rejeição 485, {NT})")
        if viagem.dhConexao is not None and viagem.dhConexao <= documento.infPassagem.dhEmb:
            erros.regra(
                f"infViagem[{n}].dhConexao", f"F23 (rejeição 486, {NT}): conexão depois do embarque"
            )


def _conferir_valores(erros: Coletor, documento: DocumentoTAIn, *, ano_emissao: int) -> int:
    """Regras F63 a F73, IBS/CBS e `vTotDFe` (F140 com a NT 2026.004 §4); devolve o `vTotDFe` do motor."""
    valor, imp = documento.infValorBPe, documento.imp
    if valor.vBP_cents > LIMITE_VBP:
        erros.regra("infValorBPe.vBP_cents", f"F63 (rejeição 434, {NT}): acima de R$ 9.999.999,99")
    total(
        erros,
        "infValorBPe.Comp",
        sum(c.vComp_cents for c in valor.Comp),
        valor.vBP_cents,
        f"F64 (rejeição 436, {NT}): soma dos componentes = vBP",
    )
    if valor.tpDesconto is not None:
        if valor.xDesconto is None:
            erros.regra("infValorBPe.xDesconto", f"F65 (rejeição 437, {NT})")
        if valor.vDesconto_cents == 0:
            erros.regra("infValorBPe.vDesconto_cents", f"F66 (rejeição 401, {NT})")
    else:
        if valor.vDesconto_cents > 0 or valor.xDesconto is not None:
            erros.regra("infValorBPe.tpDesconto", f"F67 (rejeição 500, {NT})")
        if valor.vBP_cents == 0:
            erros.regra(
                "infValorBPe.vBP_cents", f"F68 (rejeição 501, {NT}): sem desconto não vale zero"
            )
    total(
        erros,
        "infValorBPe.vPgto_cents",
        valor.vBP_cents - valor.vDesconto_cents,
        valor.vPgto_cents,
        f"F70 (rejeição 403, {NT}): vPgto = vBP - vDesconto",
    )
    total(
        erros,
        "pag.vPag_cents",
        valor.vPgto_cents + valor.vTroco_cents,
        sum(p.vPag_cents for p in documento.pag),
        f"F69 (rejeição 438, {NT}): soma das formas de pagamento = vPgto + vTroco",
    )
    for n, pagamento in enumerate(documento.pag, start=1):
        if pagamento.tPag in ("03", "04") and pagamento.card is None:
            erros.regra(f"pag[{n}].card", f"F71 (rejeição 475, {NT}): cartão exige o grupo card")
        cartao = pagamento.card
        if cartao is not None and cartao.CNPJ is not None and not cnpj_valido(cartao.CNPJ):
            erros.regra(f"pag[{n}].card.CNPJ", f"F73 (rejeição 502, {NT})")
    grupo = imp.IBSCBS.gIBSCBS
    if grupo is None:
        v_ibs = v_cbs = 0
    else:
        regra = f"{NT}, F91, F101 e F112 (rejeições 318, 323 e 327)"
        aritmetica(
            erros,
            "gIBSUF",
            grupo.vBC_cents,
            grupo.gIBSUF.pIBSUF_ppm,
            grupo.gIBSUF.vIBSUF_cents,
            regra,
        )
        aritmetica(
            erros,
            "gIBSMun",
            grupo.vBC_cents,
            grupo.gIBSMun.pIBSMun_ppm,
            grupo.gIBSMun.vIBSMun_cents,
            regra,
        )
        aritmetica(
            erros, "gCBS", grupo.vBC_cents, grupo.gCBS.pCBS_ppm, grupo.gCBS.vCBS_cents, regra
        )
        soma = grupo.gIBSUF.vIBSUF_cents + grupo.gIBSMun.vIBSMun_cents
        if grupo.vIBS_cents != soma:
            erros.add(
                CodigoErro.TRIBUTO_INCONSISTENTE,
                grupo="gIBSCBS.vIBS",
                esperado=soma,
                recebido=grupo.vIBS_cents,
                regra=f"vIBS = vIBSUF + vIBSMun ({NT}, F103, rejeição 317)",
            )
        v_ibs, v_cbs = grupo.vIBS_cents, grupo.gCBS.vCBS_cents
    # NT 2026.004 v1.02 §4 (rejeição 365): em 2026 vTotDFe = vBP; de 2027 em diante vBP - vDesconto + vIBS + vCBS.
    v_tot = (
        valor.vBP_cents
        if ano_emissao < 2027
        else valor.vBP_cents - valor.vDesconto_cents + v_ibs + v_cbs
    )
    if imp.vTotDFe_cents is not None:
        total(
            erros,
            "imp.vTotDFe_cents",
            v_tot,
            imp.vTotDFe_cents,
            "NT BP-e 2026.004 v1.02 §4 (rejeição 365)",
        )
    return v_tot


def conferir(
    emitente: EmitenteTAIn,
    documento: DocumentoTAIn,
    *,
    dh_emissao: datetime,
    contingencia: ContingenciaBPeIn | None = None,
) -> TotaisTA:
    """Confere o pedido inteiro e devolve o que o motor monta; qualquer divergência recusa (nunca corrige)."""
    erros = Coletor()
    _conferir_cabecalho(erros, emitente, documento, dh_emissao)
    _conferir_viagens(erros, documento)
    if contingencia is not None and contingencia.dhCont > dh_emissao:
        erros.regra("contingencia.dhCont", f"F07 (rejeição 417, {NT}): entrada depois da emissão")
    ano = dh_emissao.astimezone(FUSO_BRASILIA).year
    v_tot = _conferir_valores(erros, documento, ano_emissao=ano)
    erros.levantar()
    return TotaisTA(vTotDFe=v_tot)


__all__ = ["DocumentoTAIn", "EmitenteTAIn", "TotaisTA", "conferir"]
