"""Gerador do XML do BP-e 1.00, na ordem do `bpeTiposBasico_v1.00.xsd`, assinado e validado.

O pedido já chega conferido (`app.bpe.pedido.conferir`): aqui só se monta o que veio, com a unidade do leiaute
(centavos viram reais com duas casas; ppm vira percentual com duas casas, ou quatro quando a alíquota as tem).

Chave de acesso (MOC BP-e 1.00b, Visão Geral, §2.1): cUF(2) AAMM(4) CNPJ(14) mod(2) serie(3) nBP(9) tpEmis(1) cBP(8)
DV(1) — a mesma disposição da NF-e, montada por `notasbr.chave.montar_chave`; o DV é o módulo 11 do §8.4.

A assinatura é a do leiaute (RSA-SHA1, C14N, enveloped, MOC §3.2), a mesma da NF-e (`app.nfe.assinatura.assinar_nfe`),
sobre `infBPe` (`Id="BPe" + chave`); `infBPeSupl` fica fora da assinatura e antes dela (`TBPe`). Na contingência
off-line (`tpEmis` 2, MOC §12.1) o `ide` leva `dhCont` e `xJust`, e o QR Code leva o `sign` (§10.2) feito com o mesmo
certificado (`app.contingencia.assinatura.assinar_chave`).
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from lxml import etree

from app.bpe import MODELO, NS, VERSAO, ErroBPe, qrcode, xsd
from app.bpe.pedido import (
    ContingenciaBPeIn,
    DocumentoBPeIn,
    EmitenteBPeIn,
    EnderecoBpeIn,
    EnderEmitIn,
    IbsCbsBpeIn,
    Totais,
)
from app.core.fiscal import FUSO_BRASILIA, dh_emi
from app.danfse.localidades import municipio
from notasbr.cadastros import PADRAO_CNPJ
from notasbr.chave import montar_chave as chave_44

VERSAO_PROCESSO = "open-notas-br"
TP_EMIS_NORMAL = "1"
TP_EMIS_OFFLINE = "2"
SERIE_MAXIMA = 999
NUMERO_MAXIMO = 999_999_999
REGRA_CHAVE = "MOC BP-e 1.00b, Visão Geral, §2.1 (chave de acesso)"


class ComCnpj(Protocol):
    """Qualquer emitente do modelo 63 (normal, TM ou TA): a chave só precisa do CNPJ."""

    CNPJ: str


@dataclass(frozen=True, slots=True)
class Identificacao:
    """O que o emissor decide (ONB-023): número reservado, série, cBP, ambiente, data e forma de emissão."""

    serie: int
    numero: int
    cbp: str
    ambiente: str
    dh_emissao: datetime
    contingencia: ContingenciaBPeIn | None = None

    @property
    def tp_emis(self) -> str:
        return TP_EMIS_NORMAL if self.contingencia is None else TP_EMIS_OFFLINE


def cbp_aleatorio() -> str:
    """Código numérico da chave (8 dígitos). Não é segredo: só evita chave previsível."""
    return f"{secrets.randbelow(100_000_000):08d}"


def montar_chave(
    *, cuf: str, dh_emissao: datetime, cnpj: str, serie: int, numero: int, tp_emis: str, cbp: str
) -> str:
    """Chave do §2.1; campo fora da largura (número além de 999.999.999, série além de 999) é recusado."""
    fora = [
        nome
        for nome, cabe in (
            ("cUF", re.fullmatch(r"[0-9]{2}", cuf)),
            ("CNPJ", re.fullmatch(PADRAO_CNPJ, cnpj)),
            ("série", 0 <= serie <= SERIE_MAXIMA),
            ("número", 1 <= numero <= NUMERO_MAXIMO),
            ("cBP", re.fullmatch(r"[0-9]{8}", cbp)),
        )
        if not cabe
    ]
    if fora:
        raise ErroBPe(
            f"campo da chave de acesso fora da largura: {', '.join(fora)}", regra=REGRA_CHAVE
        )
    return chave_44(
        c_uf=cuf,
        aamm=dh_emissao.astimezone(FUSO_BRASILIA).strftime("%y%m"),
        cnpj=cnpj,
        modelo=MODELO,
        serie=serie,
        numero=numero,
        tp_emis=tp_emis,
        c_nf=cbp,
    )


def sub(pai: etree._Element, tag: str, texto: object | None = None) -> etree._Element:
    elemento = etree.SubElement(pai, tag)
    if texto is not None:
        elemento.text = str(texto)
    return elemento


def opcional(pai: etree._Element, tag: str, valor: object | None) -> None:
    if valor is not None:
        sub(pai, tag, valor)


def moeda(centavos: int) -> str:
    return f"{Decimal(centavos).scaleb(-2):.2f}"


def percentual(ppm: int) -> str:
    """ppm (1 % = 10 000) em percentual: duas casas quando bastam, quatro quando a alíquota as tem."""
    valor = Decimal(ppm).scaleb(-4)
    return f"{valor:.2f}" if valor == valor.quantize(Decimal("0.01")) else f"{valor:.4f}"


def endereco(pai: etree._Element, tag: str, endereco: EnderEmitIn | EnderecoBpeIn) -> None:
    grupo = sub(pai, tag)
    sub(grupo, "xLgr", endereco.xLgr)
    sub(grupo, "nro", endereco.nro)
    opcional(grupo, "xCpl", endereco.xCpl)
    sub(grupo, "xBairro", endereco.xBairro)
    sub(grupo, "cMun", endereco.cMun)
    # Sem `xMun`, o nome sai da tabela do IBGE (o `cMun` já foi conferido nela); exterior é "EXTERIOR" (TEndereco).
    nome = endereco.xMun or (
        "EXTERIOR" if endereco.UF == "EX" else (municipio(endereco.cMun) or ("",))[0]
    )
    sub(grupo, "xMun", nome)
    opcional(grupo, "CEP", endereco.CEP)
    sub(grupo, "UF", endereco.UF)
    if isinstance(endereco, EnderecoBpeIn):
        opcional(grupo, "cPais", endereco.cPais)
        opcional(grupo, "xPais", endereco.xPais)
    opcional(grupo, "fone", endereco.fone)
    opcional(grupo, "email", endereco.email)


def plano(pai: etree._Element, tag: str, grupo_in) -> None:
    """Grupo plano: a ordem dos campos do modelo é a do XSD; o sufixo vira a unidade do leiaute."""
    grupo = sub(pai, tag)
    for chave, valor in grupo_in.model_dump(exclude_none=True).items():
        if chave.endswith("_cents"):
            sub(grupo, chave.removesuffix("_cents"), moeda(valor))
        elif chave.endswith("_ppm"):
            sub(grupo, chave.removesuffix("_ppm"), percentual(valor))
        else:
            sub(grupo, chave, valor)


def ibscbs(imp: etree._Element, ibscbs: IbsCbsBpeIn | None) -> None:
    """Grupo `IBSCBS` (CST, cClassTrib, indDoacao e `gIBSCBS` simples) sob `imp` (BP-e normal e TA)."""
    if ibscbs is None:
        return
    grupo = sub(imp, "IBSCBS")
    sub(grupo, "CST", ibscbs.CST)
    sub(grupo, "cClassTrib", ibscbs.cClassTrib)
    opcional(grupo, "indDoacao", ibscbs.indDoacao)
    valores = ibscbs.gIBSCBS
    if valores is None:
        return
    g = sub(grupo, "gIBSCBS")
    sub(g, "vBC", moeda(valores.vBC_cents))
    uf = sub(g, "gIBSUF")
    sub(uf, "pIBSUF", percentual(valores.gIBSUF.pIBSUF_ppm))
    sub(uf, "vIBSUF", moeda(valores.gIBSUF.vIBSUF_cents))
    mun = sub(g, "gIBSMun")
    sub(mun, "pIBSMun", percentual(valores.gIBSMun.pIBSMun_ppm))
    sub(mun, "vIBSMun", moeda(valores.gIBSMun.vIBSMun_cents))
    sub(g, "vIBS", moeda(valores.vIBS_cents))
    cbs = sub(g, "gCBS")
    sub(cbs, "pCBS", percentual(valores.gCBS.pCBS_ppm))
    sub(cbs, "vCBS", moeda(valores.gCBS.vCBS_cents))


def _ide(
    inf: etree._Element, chave: str, cuf: str, documento: DocumentoBPeIn, ident: Identificacao
) -> None:
    ide_in = documento.ide
    ide = sub(inf, "ide")
    for tag, valor in (
        ("cUF", cuf),
        ("tpAmb", ident.ambiente),
        ("mod", MODELO),
        ("serie", ident.serie),
        ("nBP", ident.numero),
        ("cBP", ident.cbp),
        ("cDV", chave[-1]),
        ("modal", ide_in.modal),
        ("dhEmi", dh_emi(ident.dh_emissao)),
        ("tpEmis", ident.tp_emis),
        ("verProc", VERSAO_PROCESSO),
        ("tpBPe", ide_in.tpBPe),
        ("indPres", ide_in.indPres),
        ("UFIni", ide_in.UFIni),
        ("cMunIni", ide_in.cMunIni),
        ("UFFim", ide_in.UFFim),
        ("cMunFim", ide_in.cMunFim),
    ):
        sub(ide, tag, valor)
    if ident.contingencia is not None:
        sub(ide, "dhCont", dh_emi(ident.contingencia.dhCont))
        sub(ide, "xJust", ident.contingencia.xJust)


def emit(inf: etree._Element, emitente: EmitenteBPeIn) -> None:
    emit = sub(inf, "emit")
    for tag in ("CNPJ", "IE", "IEST", "xNome", "xFant", "IM", "CNAE", "CRT"):
        opcional(emit, tag, getattr(emitente, tag))
    endereco(emit, "enderEmit", emitente.enderEmit)
    for tag in ("TAR", "ISUFEmit", "tpRegimeIBSCBS"):
        opcional(emit, tag, getattr(emitente, tag))


def _partes(inf: etree._Element, documento: DocumentoBPeIn) -> None:
    comp_in = documento.comp
    if comp_in is not None:
        comp = sub(inf, "comp")
        for tag in ("xNome", "CNPJ", "CPF", "idEstrangeiro", "IE"):
            opcional(comp, tag, getattr(comp_in, tag))
        endereco(comp, "enderComp", comp_in.enderComp)
    agencia_in = documento.agencia
    if agencia_in is not None:
        agencia = sub(inf, "agencia")
        sub(agencia, "xNome", agencia_in.xNome)
        sub(agencia, "CNPJ", agencia_in.CNPJ)
        endereco(agencia, "enderAgencia", agencia_in.enderAgencia)


def _passagem(inf: etree._Element, documento: DocumentoBPeIn, totais: Totais) -> None:
    passagem_in = documento.infPassagem
    passagem = sub(inf, "infPassagem")
    for tag in ("cLocOrig", "xLocOrig", "cLocDest", "xLocDest"):
        sub(passagem, tag, getattr(passagem_in, tag))
    sub(passagem, "dhEmb", dh_emi(passagem_in.dhEmb))
    sub(passagem, "dhValidade", dh_emi(totais.dh_validade))
    if passagem_in.infPassageiro is not None:
        plano(passagem, "infPassageiro", passagem_in.infPassageiro)
    for viagem_in in documento.infViagem:
        viagem = sub(inf, "infViagem")
        for tag in ("cPercurso", "xPercurso", "tpViagem", "tpServ", "tpAcomodacao", "tpTrecho"):
            sub(viagem, tag, getattr(viagem_in, tag))
        sub(viagem, "dhViagem", dh_emi(viagem_in.dhViagem))
        if viagem_in.dhConexao is not None:
            sub(viagem, "dhConexao", dh_emi(viagem_in.dhConexao))
        for tag in ("prefixo", "poltrona", "plataforma"):
            opcional(viagem, tag, getattr(viagem_in, tag))
        if viagem_in.infTravessia is not None:
            plano(viagem, "infTravessia", viagem_in.infTravessia)


def _valores(inf: etree._Element, documento: DocumentoBPeIn, totais: Totais) -> None:
    valor_in = documento.infValorBPe
    valor = sub(inf, "infValorBPe")
    sub(valor, "vBP", moeda(valor_in.vBP_cents))
    if valor_in.vBPLiq_cents is not None:
        sub(valor, "vBPLiq", moeda(valor_in.vBPLiq_cents))
    for tag in ("vDesconto", "vPgto", "vTroco"):
        sub(valor, tag, moeda(getattr(valor_in, f"{tag}_cents")))
    for tag in ("tpDesconto", "xDesconto", "cDesconto"):
        opcional(valor, tag, getattr(valor_in, tag))
    for componente in valor_in.Comp:
        plano(valor, "Comp", componente)

    imp_in = documento.imp
    imp = sub(inf, "imp")
    nome, grupo = imp_in.icms
    plano(sub(imp, "ICMS"), nome, grupo)
    if imp_in.vTotTrib_cents is not None:
        sub(imp, "vTotTrib", moeda(imp_in.vTotTrib_cents))
    opcional(imp, "infAdFisco", imp_in.infAdFisco)
    ibscbs(imp, documento.imp.IBSCBS)
    if totais.vTotDFe is not None:
        sub(imp, "vTotDFe", moeda(totais.vTotDFe))

    for pagamento_in in documento.pag:
        pag = sub(inf, "pag")
        sub(pag, "tPag", pagamento_in.tPag)
        opcional(pag, "xPag", pagamento_in.xPag)
        opcional(pag, "nDocPag", pagamento_in.nDocPag)
        sub(pag, "vPag", moeda(pagamento_in.vPag_cents))
        if pagamento_in.card is not None:
            plano(pag, "card", pagamento_in.card)
    for autorizado in documento.autXML or ():
        plano(inf, "autXML", autorizado)
    if documento.infAdic is not None:
        plano(inf, "infAdic", documento.infAdic)


def chave_de(emitente: ComCnpj, identificacao: Identificacao, *, cuf: str) -> str:
    return montar_chave(
        cuf=cuf,
        dh_emissao=identificacao.dh_emissao,
        cnpj=emitente.CNPJ,
        serie=identificacao.serie,
        numero=identificacao.numero,
        tp_emis=identificacao.tp_emis,
        cbp=identificacao.cbp,
    )


def gerar(
    emitente: EmitenteBPeIn,
    documento: DocumentoBPeIn,
    identificacao: Identificacao,
    totais: Totais,
    *,
    cuf: str,
    sign: str | None = None,
) -> tuple[str, etree._Element]:
    """Monta o XML (sem assinatura) e devolve `(chave, raiz)`; `sign` vai no QR Code da contingência."""
    chave = chave_de(emitente, identificacao, cuf=cuf)
    raiz = etree.Element("BPe", nsmap={None: NS})
    inf = sub(raiz, "infBPe")
    inf.set("versao", VERSAO)
    inf.set("Id", f"BPe{chave}")
    _ide(inf, chave, cuf, documento, identificacao)
    emit(inf, emitente)
    _partes(inf, documento)
    _passagem(inf, documento, totais)
    _valores(inf, documento, totais)
    supl = sub(raiz, "infBPeSupl")
    sub(
        supl,
        "qrCodBPe",
        qrcode.montar(
            chave=chave, uf=emitente.enderEmit.UF, ambiente=identificacao.ambiente, sign=sign
        ),
    )
    return chave, raiz


def gerar_assinado(
    emitente: EmitenteBPeIn,
    documento: DocumentoBPeIn,
    identificacao: Identificacao,
    totais: Totais,
    certificado,
    *,
    cuf: str,
) -> tuple[str, bytes]:
    """Gera, assina e **valida** no `bpe_v1.00.xsd`. Fora do leiaute é `ErroBPe`."""
    from app.contingencia.assinatura import assinar_chave
    from app.nfe.assinatura import assinar_nfe

    sign = None
    if identificacao.contingencia is not None:
        sign = assinar_chave(chave_de(emitente, identificacao, cuf=cuf), certificado)
    chave, raiz = gerar(emitente, documento, identificacao, totais, cuf=cuf, sign=sign)
    assinado = assinar_nfe(
        b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz), certificado
    )
    xsd.validar(assinado, "bpe_v1.00.xsd")
    return chave, assinado


__all__ = [
    "TP_EMIS_NORMAL",
    "TP_EMIS_OFFLINE",
    "Identificacao",
    "cbp_aleatorio",
    "chave_de",
    "emit",
    "endereco",
    "gerar",
    "gerar_assinado",
    "ibscbs",
    "moeda",
    "montar_chave",
    "opcional",
    "percentual",
    "plano",
    "sub",
]
