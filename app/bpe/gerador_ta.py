"""Gerador do XML do BP-e TA (`BPeTA`), na ordem do `TBPeTA` de `bpeTiposBasico_v1.00.xsd`, assinado e validado.

Mesma chave de acesso, assinatura e QR Code do BP-e normal (NT BP-e TA 2025.002 v2.00 §1.1 e regras 479 a 496: o `sign`
na contingência). O `modal` é 2 (aéreo), a raiz `BPeTA` e o `vTotDFe` sai sempre (obrigatório no XSD do TA).
"""

from __future__ import annotations

from lxml import etree

from app.bpe import MODELO, NS, VERSAO, qrcode, xsd
from app.bpe.gerador import (
    VERSAO_PROCESSO,
    Identificacao,
    chave_de,
    endereco,
    ibscbs,
    moeda,
    opcional,
    plano,
    sub,
)
from app.bpe.pedido_ta import DocumentoTAIn, EmitenteTAIn, TotaisTA
from app.core.fiscal import dh_emi

MODAL_AEREO = "2"


def _ide(
    inf: etree._Element, chave: str, cuf: str, documento: DocumentoTAIn, ident: Identificacao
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
        ("modal", MODAL_AEREO),
        ("dhEmi", dh_emi(ident.dh_emissao)),
        ("tpEmis", ident.tp_emis),
        ("verProc", VERSAO_PROCESSO),
        ("tpBPe", ide_in.tpBPe),
        ("tpCompra", ide_in.tpCompra),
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
    opcional(ide, "nroBPIATA", ide_in.nroBPIATA)


def _emit(inf: etree._Element, emitente: EmitenteTAIn) -> None:
    grupo = sub(inf, "emit")
    for tag in ("CNPJ", "IE", "xNome", "xFant", "CRT"):
        opcional(grupo, tag, getattr(emitente, tag))
    endereco(grupo, "enderEmit", emitente.enderEmit)
    for tag in ("ISUFEmit", "tpRegimeIBSCBS"):
        opcional(grupo, tag, getattr(emitente, tag))


def _partes(inf: etree._Element, documento: DocumentoTAIn) -> None:
    comp_in = documento.comp
    if comp_in is not None:
        comp = sub(inf, "comp")
        for tag in ("xNome", "CNPJ", "CPF", "idEstrangeiro", "IE"):
            opcional(comp, tag, getattr(comp_in, tag))
        if comp_in.enderComp is not None:
            endereco(comp, "enderComp", comp_in.enderComp)
    agencia_in = documento.agencia
    if agencia_in is not None:
        agencia = sub(inf, "agencia")
        sub(agencia, "xNome", agencia_in.xNome)
        sub(agencia, "CNPJ", agencia_in.CNPJ)
        endereco(agencia, "enderAgencia", agencia_in.enderAgencia)


def _passagem(inf: etree._Element, documento: DocumentoTAIn) -> None:
    passagem_in = documento.infPassagem
    passagem = sub(inf, "infPassagem")
    sub(passagem, "dhEmb", dh_emi(passagem_in.dhEmb))
    sub(passagem, "dhValidade", dh_emi(passagem_in.dhValidade))
    if passagem_in.infPassageiro is not None:
        plano(passagem, "infPassageiro", passagem_in.infPassageiro)
    for viagem_in in documento.infViagem:
        viagem = sub(inf, "infViagem")
        for tag in (
            "nroVoo",
            "SiglaCiaOperVoo",
            "tpViagem",
            "cAeroOrig",
            "cAeroDest",
            "tpServ",
            "tpAcomodacao",
            "tpTrecho",
        ):
            sub(viagem, tag, getattr(viagem_in, tag))
        sub(viagem, "dhViagem", dh_emi(viagem_in.dhViagem))
        if viagem_in.dhConexao is not None:
            sub(viagem, "dhConexao", dh_emi(viagem_in.dhConexao))


def _valores(inf: etree._Element, documento: DocumentoTAIn, totais: TotaisTA) -> None:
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
    ibscbs(imp, imp_in.IBSCBS)
    for tag in ("vINSSRet", "vTotTrib"):
        valor_tag = getattr(imp_in, f"{tag}_cents")
        if valor_tag is not None:
            sub(imp, tag, moeda(valor_tag))
    opcional(imp, "infAdFisco", imp_in.infAdFisco)
    sub(imp, "vTotDFe", moeda(totais.vTotDFe))
    for pagamento_in in documento.pag:
        pag = sub(inf, "pag")
        sub(pag, "tPag", pagamento_in.tPag)
        opcional(pag, "xPag", pagamento_in.xPag)
        opcional(pag, "nDocPag", pagamento_in.nDocPag)
        sub(pag, "vPag", moeda(pagamento_in.vPag_cents))
        if pagamento_in.card is not None:
            plano(pag, "card", pagamento_in.card)


def gerar(
    emitente: EmitenteTAIn,
    documento: DocumentoTAIn,
    identificacao: Identificacao,
    totais: TotaisTA,
    *,
    cuf: str,
    sign: str | None = None,
) -> tuple[str, etree._Element]:
    """Monta o XML (sem assinatura) e devolve `(chave, raiz)`; `sign` vai no QR Code da contingência."""
    chave = chave_de(emitente, identificacao, cuf=cuf)
    raiz = etree.Element("BPeTA", nsmap={None: NS})
    inf = sub(raiz, "infBPe")
    inf.set("versao", VERSAO)
    inf.set("Id", f"BPe{chave}")
    _ide(inf, chave, cuf, documento, identificacao)
    _emit(inf, emitente)
    _partes(inf, documento)
    _passagem(inf, documento)
    _valores(inf, documento, totais)
    for autorizado in documento.autXML or ():
        plano(inf, "autXML", autorizado)
    if documento.infAdic is not None:
        plano(inf, "infAdic", documento.infAdic)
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
    emitente: EmitenteTAIn,
    documento: DocumentoTAIn,
    identificacao: Identificacao,
    totais: TotaisTA,
    certificado,
    *,
    cuf: str,
) -> tuple[str, bytes]:
    """Gera, assina e **valida** no `bpeTA_v1.00.xsd`. Fora do leiaute é `ErroBPe`."""
    from app.contingencia.assinatura import assinar_chave
    from app.nfe.assinatura import assinar_nfe

    sign = None
    if identificacao.contingencia is not None:
        sign = assinar_chave(chave_de(emitente, identificacao, cuf=cuf), certificado)
    chave, raiz = gerar(emitente, documento, identificacao, totais, cuf=cuf, sign=sign)
    assinado = assinar_nfe(
        b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz), certificado
    )
    xsd.validar(assinado, "bpeTA_v1.00.xsd")
    return chave, assinado


__all__ = ["MODAL_AEREO", "gerar", "gerar_assinado"]
