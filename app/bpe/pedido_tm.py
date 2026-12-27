"""Pedido do BP-e TM (transporte metropolitano, `tpBPe` 4), com valores **já calculados pelo cliente**.

Fonte: NT BP-e 2020.002 v1.01 (`sources/oficiais/bpe-nts-2026-12-15/BPe_NT-2020.002-BPeTM_v1.01.pdf`), regras H01 a H43,
layout do capítulo 6, e o `TBPeTM` do `bpeTiposBasico_v1.00.xsd`. O TM registra **viagens agregadas por equipamento
contador**, não um bilhete: `detBPeTM` (1 a 99) com `det` por trecho (1 a 990) e o `total`. O mesmo corpo serve ao
`/v1/bpe-tm` e ao `/v2/bpe-tm/documentos`. O serviço confere e monta, nunca corrige; as divergências vão todas juntas,
na ordem dos códigos de `app.bpe.conferencia`.

O IBS/CBS do TM (`det/imp/IBSCBS` e `total/IBSCBSTot`) segue o do BP-e (`app.bpe.ibscbs`), com o total conferido contra a
soma dos trechos; o `gCompraGov` não existe neste pedido. O `vTotDFe` sai só quando o cliente o informa, e é conferido
(NT 2027.001 v1.00 §6: até 28/02/2027 é o `total/vBP`; de 01/03/2027 em diante soma o IBS e a CBS do `IBSCBSTot`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import Field, model_validator

from app.bpe import ibscbs
from app.bpe.conferencia import Coletor, aritmetica, municipio_confere, total
from app.bpe.pedido import (
    UF,
    AutXmlBpeIn,
    ContingenciaBPeIn,
    Data,
    EmitenteBPeIn,
    IbsCbsBpeIn,
    Icms00BpeIn,
    Icms20BpeIn,
    Icms45BpeIn,
    Icms90BpeIn,
    IcmsSnIn,
    InfAdicBpeIn,
)
from app.contrato_v2.grupos import Centavos, Estrito
from app.core.fiscal import em_brasilia
from app.danfse.localidades import municipio
from app.dfe_servicos.ibscbs import (
    IbsCbsComSnIn,
    IbsCbsTotDfeIn,
    TotaisIbsCbs,
    pares_total,
    somar,
)
from app.tributario import incidencia
from notasbr.cadastros import cnpj_valido, cpf_valido

#: H29 (rejeição 434): a soma dos bilhetes não passa de R$ 999.999,99.
LIMITE_VBP = 99_999_999
MODAIS_TM = ("1", "3", "4")
MODAL_RODOVIARIO = "1"
IDENTIFICADOR = r"^([1-9][0-9]?|[1-8][0-9]{2}|9[0-8][0-9]|990)$"
NT = "NT BP-e 2020.002 v1.01"
NT_RTC = "NT BP-e 2025.001 RTC v1.14a"


class IdeTMIn(Estrito):
    """O que o cliente informa do `ide`; série, número, cBP, cDV, tpAmb, tpEmis, dhEmi e `tpBPe` (4) são do emissor."""

    mod: Literal["63"] = "63"
    modal: Literal["1", "3", "4"]
    dCompet: Data
    CFOP: str = Field(pattern=r"^[123567][0-9]([0-9][1-9]|[1-9][0-9])$")


class ComponenteTMIn(Estrito):
    xNome: str = Field(min_length=1, max_length=15)
    qComp: str = Field(pattern=r"^[0-9]{5}$")


class ImpTMIn(Estrito):
    """`det/imp`: exatamente um grupo de ICMS (`TImp`), `infAdFisco` e o `IBSCBS` do trecho."""

    ICMS00: Icms00BpeIn | None = None
    ICMS20: Icms20BpeIn | None = None
    ICMS45: Icms45BpeIn | None = None
    ICMS90: Icms90BpeIn | None = None
    ICMSSN: IcmsSnIn | None = None
    infAdFisco: str | None = Field(default=None, min_length=1, max_length=2000)
    IBSCBS: IbsCbsBpeIn | None = None

    @model_validator(mode="after")
    def _um_icms(self) -> ImpTMIn:
        if sum(grupo is not None for grupo in self._grupos()) != 1:
            raise ValueError(
                "imp: informe exatamente um de ICMS00, ICMS20, ICMS45, ICMS90 e ICMSSN"
            )
        return self

    def _grupos(self) -> tuple[Estrito | None, ...]:
        return (self.ICMS00, self.ICMS20, self.ICMS45, self.ICMS90, self.ICMSSN)

    @property
    def icms(self) -> tuple[str, Estrito]:
        nomes = ("ICMS00", "ICMS20", "ICMS45", "ICMS90", "ICMSSN")
        return next((n, g) for n, g in zip(nomes, self._grupos(), strict=True) if g is not None)


class TrechoTMIn(Estrito):
    """`det`: um trecho da viagem do equipamento contador."""

    nViagem: str = Field(pattern=IDENTIFICADOR)
    cMunIni: str = Field(pattern=r"^[0-9]{7}$")
    cMunFim: str | None = Field(default=None, pattern=r"^[0-9]{7}$")
    nContInicio: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    nContFim: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    qPass: str = Field(pattern=r"^[0-9]{1,20}$")
    vBP_cents: Centavos
    vBPLiq_cents: Centavos | None = None
    imp: ImpTMIn
    Comp: list[ComponenteTMIn] = Field(min_length=1, max_length=99)

    @model_validator(mode="after")
    def _contadores_juntos(self) -> TrechoTMIn:
        if (self.nContInicio is None) != (self.nContFim is None):
            raise ValueError("det: nContInicio e nContFim vão juntos (sequência do XSD)")
        return self


class ViagemTMIn(Estrito):
    """`detBPeTM`: um equipamento contador (`idEqpCont`) e seus trechos."""

    idEqpCont: str = Field(pattern=IDENTIFICADOR)
    UFIniViagem: str = Field(pattern=UF)
    UFFimViagem: str | None = Field(default=None, pattern=UF)
    placa: str | None = Field(
        default=None, pattern=r"^[A-Z]{3}[0-9][A-Z0-9][0-9]{2}$|^[A-Z]{3}[0-9]{4}$"
    )
    prefixo: str | None = Field(default=None, min_length=1, max_length=20)
    det: list[TrechoTMIn] = Field(min_length=1, max_length=990)


class TotalTMIn(Estrito):
    """`total`: o cliente informa e o motor confere contra a soma dos trechos (H33 a H36 e NT 2026.004 §2)."""

    qPass: str = Field(pattern=r"^[0-9]{1,6}$")
    vBP_cents: Centavos
    vBPLiq_cents: Centavos | None = None
    vBC_cents: Centavos
    vICMS_cents: Centavos
    IBSCBSTot: IbsCbsTotDfeIn | None = None
    vTotDFe_cents: Centavos | None = None


class DocumentoTMIn(Estrito):
    """Corpo do BP-e TM: as tags do leiaute, na mesma árvore do XML."""

    ide: IdeTMIn
    detBPeTM: list[ViagemTMIn] = Field(min_length=1, max_length=99)
    total: TotalTMIn
    autXML: list[AutXmlBpeIn] | None = Field(default=None, max_length=10)
    infAdic: InfAdicBpeIn | None = None

    @model_validator(mode="after")
    def _equipamentos_distintos(self) -> DocumentoTMIn:
        ids = [v.idEqpCont for v in self.detBPeTM]
        if len(ids) != len(set(ids)):
            raise ValueError("detBPeTM: idEqpCont repetido (unicidade pk_idEqpCont do XSD)")
        return self


@dataclass(frozen=True, slots=True)
class TotaisTM:
    """O que o motor confere e monta; o TM não tem validade nem `vTotDFe` calculado sem o cliente pedir."""

    vTotDFe: int | None
    ibscbs: TotaisIbsCbs | None = None


def _uf_do_municipio(codigo: str) -> str | None:
    achado = municipio(codigo)
    return achado[1] if achado else None


def _conferir_cabecalho(erros: Coletor, emitente: EmitenteBPeIn, documento: DocumentoTMIn) -> None:
    if not cnpj_valido(emitente.CNPJ):
        erros.regra("emitente.CNPJ", f"H17 (rejeição 207, {NT})")
    endereco = emitente.enderEmit
    municipio_confere(
        erros,
        "emitente.enderEmit.cMun",
        endereco.cMun,
        endereco.UF,
        (f"H25 (rejeição 408, {NT})", f"H24 (rejeição 407, {NT})", ""),
    )
    if documento.ide.modal == MODAL_RODOVIARIO and emitente.TAR is None:
        erros.regra("emitente.TAR", f"H26 (rejeição 414, {NT}): modal rodoviário exige o TAR")
    for n, autorizado in enumerate(documento.autXML or (), start=1):
        if autorizado.CNPJ is not None and not cnpj_valido(autorizado.CNPJ):
            erros.regra(f"autXML[{n}].CNPJ", f"H41 (rejeição 466, {NT})")
        if autorizado.CPF is not None and not cpf_valido(autorizado.CPF):
            erros.regra(f"autXML[{n}].CPF", f"H42 (rejeição 467, {NT})")
    identificadores = [a.CNPJ or a.CPF for a in documento.autXML or ()]
    if len(identificadores) != len(set(identificadores)):
        erros.regra("autXML", f"H43 (rejeição 412, {NT}): CPF/CNPJ repetido")


def _conferir_trecho(erros: Coletor, onde: str, viagem: ViagemTMIn, trecho: TrechoTMIn) -> None:
    uf_ini = _uf_do_municipio(trecho.cMunIni)
    if uf_ini is None:
        erros.regra(f"{onde}.cMunIni", f"H14 (rejeição 405, {NT})", recebido=trecho.cMunIni)
    elif uf_ini != viagem.UFIniViagem:
        erros.regra(f"{onde}.cMunIni", f"H12 (rejeição 693, {NT})", recebido=trecho.cMunIni)
    if trecho.cMunFim is not None:
        uf_fim = _uf_do_municipio(trecho.cMunFim)
        if uf_fim is None:
            erros.regra(f"{onde}.cMunFim", f"H15 (rejeição 707, {NT})", recebido=trecho.cMunFim)
        elif viagem.UFFimViagem is not None and uf_fim != viagem.UFFimViagem:
            erros.regra(f"{onde}.cMunFim", f"H13 (rejeição 694, {NT})", recebido=trecho.cMunFim)
    if (
        trecho.nContInicio is not None
        and trecho.nContFim is not None
        and int(trecho.nContFim) <= int(trecho.nContInicio)
    ):
        erros.regra(
            f"{onde}.nContFim", f"H16 (rejeição 695, {NT}): contador de fim maior que o de início"
        )
    nome, icms = trecho.imp.icms
    v_icms = getattr(icms, "vICMS_cents", None)
    aritmetica(
        erros,
        f"{onde}.imp.{nome}",
        getattr(icms, "vBC_cents", None),
        getattr(icms, "pICMS_ppm", None),
        v_icms,
        f"{NT}, regra H30 (rejeição 435)",
    )
    if v_icms is not None and v_icms > trecho.vBP_cents:
        erros.regra(f"{onde}.imp.{nome}.vICMS_cents", f"H32 (rejeição 697, {NT})")
    total(
        erros,
        f"{onde}.Comp.qComp",
        int(trecho.qPass),
        sum(int(c.qComp) for c in trecho.Comp),
        f"H31 (rejeição 696, {NT}): soma de qComp = qPass do trecho",
    )


def _conferir_ibscbstot(
    erros: Coletor, informado: IbsCbsTotDfeIn | None, tributos: list[IbsCbsComSnIn]
) -> TotaisIbsCbs | None:
    """`IBSCBSTot` existe se, e só se, algum trecho tem `IBSCBS`, e é a soma deles (NT 2025.001 RTC; `gTribSN`, NT 2026.005
    §7, rejeições 1110 a 1112). Devolve a soma a montar."""
    if (informado is None) == bool(tributos):
        erros.regra(
            "total.IBSCBSTot",
            f"{NT_RTC} (rejeição 349): obrigatório com IBSCBS em algum trecho"
            if tributos
            else f"{NT_RTC} (rejeição 348): nenhum trecho tem IBSCBS",
        )
    if not tributos:
        return None
    somas = somar((1, grupo) for grupo in tributos)
    if informado is not None:
        for tag, recebido, esperado in pares_total(informado, somas):
            total(
                erros,
                f"total.{tag}",
                esperado,
                recebido,
                f"{NT_RTC} e {ibscbs.NT_SN} §7: soma dos trechos",
            )
    return somas


def conferir(
    emitente: EmitenteBPeIn,
    documento: DocumentoTMIn,
    *,
    dh_emissao: datetime,
    ambiente: str,
    contingencia: ContingenciaBPeIn | None = None,
) -> TotaisTM:
    """Confere o pedido inteiro; qualquer divergência recusa (nunca corrige). Devolve o `vTotDFe` e o `IBSCBSTot` a
    montar. `ambiente`: o de `app.bpe.pedido.conferir`."""
    erros = Coletor()
    _conferir_cabecalho(erros, emitente, documento)
    ibscbs.conferir_emitente(erros, emitente)
    if contingencia is not None and contingencia.dhCont > dh_emissao:
        erros.regra("contingencia.dhCont", f"H07 (rejeição 418, {NT}): entrada depois da emissão")
    soma_pass = soma_bp = soma_liq = soma_bc = soma_icms = 0
    liquidos = 0
    tributos: list[IbsCbsComSnIn] = []
    for i, viagem in enumerate(documento.detBPeTM, start=1):
        for j, trecho in enumerate(viagem.det, start=1):
            onde = f"detBPeTM[{i}].det[{j}]"
            _conferir_trecho(erros, onde, viagem, trecho)
            if trecho.imp.IBSCBS is not None:
                tributos.append(
                    ibscbs.conferir(
                        erros,
                        trecho.imp.IBSCBS,
                        emitente,
                        dh_emissao=dh_emissao,
                        ambiente=ambiente,
                        regra=f"{NT_RTC} (rejeições 317, 318, 323 e 327)",
                        onde=f"{onde}.imp.IBSCBS.",
                    )
                )
            soma_pass += int(trecho.qPass)
            soma_bp += trecho.vBP_cents
            if trecho.vBPLiq_cents is not None:
                soma_liq += trecho.vBPLiq_cents
                liquidos += 1
            _nome, icms = trecho.imp.icms
            soma_bc += getattr(icms, "vBC_cents", None) or 0
            soma_icms += getattr(icms, "vICMS_cents", None) or 0
    tot = documento.total
    if tot.vBP_cents > LIMITE_VBP:
        erros.regra("total.vBP_cents", f"H29 (rejeição 434, {NT}): acima de R$ 999.999,99")
    total(erros, "total.qPass", soma_pass, int(tot.qPass), f"H33 (rejeição 698, {NT})")
    total(erros, "total.vBP", soma_bp, tot.vBP_cents, f"H34 (rejeição 699, {NT})")
    total(erros, "total.ICMSTot.vBC", soma_bc, tot.vBC_cents, f"H35 (rejeição 700, {NT})")
    total(erros, "total.ICMSTot.vICMS", soma_icms, tot.vICMS_cents, f"H36 (rejeição 701, {NT})")
    if tot.vBPLiq_cents is not None or liquidos:
        total(
            erros,
            "total.vBPLiq",
            soma_liq,
            tot.vBPLiq_cents or 0,
            "NT BP-e 2026.004 v1.02 §2 (rejeição 1054): total líquido = soma dos líquidos dos trechos",
        )
    somas = _conferir_ibscbstot(erros, tot.IBSCBSTot, tributos)
    if tot.vTotDFe_cents is not None:
        soma = incidencia.ha_incidencia(em_brasilia(dh_emissao).date())
        por_fora = somas.vIBS + somas.vCBS if somas is not None and soma else 0
        total(
            erros,
            "total.vTotDFe_cents",
            tot.vBP_cents + por_fora,
            tot.vTotDFe_cents,
            ibscbs.REGRA_TOTAL,
        )
    erros.levantar()
    return TotaisTM(vTotDFe=tot.vTotDFe_cents, ibscbs=somas)


__all__ = ["DocumentoTMIn", "TotaisTM", "conferir"]
