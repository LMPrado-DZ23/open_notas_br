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

from lxml import etree

from app.bpe import MODELO, NS, VERSAO, ErroBPe, qrcode, xsd
from app.bpe.pedido import (
    ContingenciaBPeIn,
    DocumentoBPeIn,
    EmitenteBPeIn,
    EnderecoIn,
    EnderEmitIn,
    Totais,
)
from app.core.fiscal import FUSO_BRASILIA, dh_emi
from app.danfse.localidades import municipio
from notasbr.chave import montar_chave as chave_44

VERSAO_PROCESSO = "open-notas-br"
TP_EMIS_NORMAL = "1"
TP_EMIS_OFFLINE = "2"
SERIE_MAXIMA = 999
NUMERO_MAXIMO = 999_999_999
REGRA_CHAVE = "MOC BP-e 1.00b, Visão Geral, §2.1 (chave de acesso)"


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
    if not (
        re.fullmatch(r"[0-9]{2}", cuf)
        and re.fullmatch(r"[0-9]{14}", cnpj)
        and 0 <= serie <= SERIE_MAXIMA
        and 1 <= numero <= NUMERO_MAXIMO
        and re.fullmatch(r"[0-9]{8}", cbp)
    ):
        raise ErroBPe(
            f"campo da chave de acesso fora da largura (cUF {cuf}, CNPJ {cnpj}, série {serie}, "
            f"número {numero}, cBP {cbp})",
            regra=REGRA_CHAVE,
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


def _sub(pai: etree._Element, tag: str, texto: object | None = None) -> etree._Element:
    elemento = etree.SubElement(pai, tag)
    if texto is not None:
        elemento.text = str(texto)
    return elemento


def _opcional(pai: etree._Element, tag: str, valor: object | None) -> None:
    if valor is not None:
        _sub(pai, tag, valor)


def moeda(centavos: int) -> str:
    return f"{Decimal(centavos).scaleb(-2):.2f}"


def percentual(ppm: int) -> str:
    """ppm (1 % = 10 000) em percentual: duas casas quando bastam, quatro quando a alíquota as tem."""
    valor = Decimal(ppm).scaleb(-4)
    return f"{valor:.2f}" if valor == valor.quantize(Decimal("0.01")) else f"{valor:.4f}"


def _endereco(pai: etree._Element, tag: str, endereco: EnderEmitIn | EnderecoIn) -> None:
    grupo = _sub(pai, tag)
    _sub(grupo, "xLgr", endereco.xLgr)
    _sub(grupo, "nro", endereco.nro)
    _opcional(grupo, "xCpl", endereco.xCpl)
    _sub(grupo, "xBairro", endereco.xBairro)
    _sub(grupo, "cMun", endereco.cMun)
    # Sem `xMun`, o nome sai da tabela do IBGE (o `cMun` já foi conferido nela); exterior é "EXTERIOR" (TEndereco).
    nome = endereco.xMun or (
        "EXTERIOR" if endereco.UF == "EX" else (municipio(endereco.cMun) or ("",))[0]
    )
    _sub(grupo, "xMun", nome)
    _opcional(grupo, "CEP", endereco.CEP)
    _sub(grupo, "UF", endereco.UF)
    if isinstance(endereco, EnderecoIn):
        _opcional(grupo, "cPais", endereco.cPais)
        _opcional(grupo, "xPais", endereco.xPais)
    _opcional(grupo, "fone", endereco.fone)
    _opcional(grupo, "email", endereco.email)


def _plano(pai: etree._Element, tag: str, grupo_in) -> None:
    """Grupo plano: a ordem dos campos do modelo é a do XSD; o sufixo vira a unidade do leiaute."""
    grupo = _sub(pai, tag)
    for chave, valor in grupo_in.model_dump(exclude_none=True).items():
        if chave.endswith("_cents"):
            _sub(grupo, chave.removesuffix("_cents"), moeda(valor))
        elif chave.endswith("_ppm"):
            _sub(grupo, chave.removesuffix("_ppm"), percentual(valor))
        else:
            _sub(grupo, chave, valor)


def _ibscbs(imp: etree._Element, documento: DocumentoBPeIn) -> None:
    ibscbs = documento.imp.IBSCBS
    if ibscbs is None:
        return
    grupo = _sub(imp, "IBSCBS")
    _sub(grupo, "CST", ibscbs.CST)
    _sub(grupo, "cClassTrib", ibscbs.cClassTrib)
    _opcional(grupo, "indDoacao", ibscbs.indDoacao)
    valores = ibscbs.gIBSCBS
    if valores is None:
        return
    g = _sub(grupo, "gIBSCBS")
    _sub(g, "vBC", moeda(valores.vBC_cents))
    uf = _sub(g, "gIBSUF")
    _sub(uf, "pIBSUF", percentual(valores.gIBSUF.pIBSUF_ppm))
    _sub(uf, "vIBSUF", moeda(valores.gIBSUF.vIBSUF_cents))
    mun = _sub(g, "gIBSMun")
    _sub(mun, "pIBSMun", percentual(valores.gIBSMun.pIBSMun_ppm))
    _sub(mun, "vIBSMun", moeda(valores.gIBSMun.vIBSMun_cents))
    _sub(g, "vIBS", moeda(valores.vIBS_cents))
    cbs = _sub(g, "gCBS")
    _sub(cbs, "pCBS", percentual(valores.gCBS.pCBS_ppm))
    _sub(cbs, "vCBS", moeda(valores.gCBS.vCBS_cents))


def _ide(
    inf: etree._Element, chave: str, cuf: str, documento: DocumentoBPeIn, ident: Identificacao
) -> None:
    ide_in = documento.ide
    ide = _sub(inf, "ide")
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
        _sub(ide, tag, valor)
    if ident.contingencia is not None:
        _sub(ide, "dhCont", dh_emi(ident.contingencia.dhCont))
        _sub(ide, "xJust", ident.contingencia.xJust)


def _emit(inf: etree._Element, emitente: EmitenteBPeIn) -> None:
    emit = _sub(inf, "emit")
    for tag in ("CNPJ", "IE", "IEST", "xNome", "xFant", "IM", "CNAE", "CRT"):
        _opcional(emit, tag, getattr(emitente, tag))
    _endereco(emit, "enderEmit", emitente.enderEmit)
    for tag in ("TAR", "ISUFEmit", "tpRegimeIBSCBS"):
        _opcional(emit, tag, getattr(emitente, tag))


def _partes(inf: etree._Element, documento: DocumentoBPeIn) -> None:
    comp_in = documento.comp
    if comp_in is not None:
        comp = _sub(inf, "comp")
        for tag in ("xNome", "CNPJ", "CPF", "idEstrangeiro", "IE"):
            _opcional(comp, tag, getattr(comp_in, tag))
        _endereco(comp, "enderComp", comp_in.enderComp)
    agencia_in = documento.agencia
    if agencia_in is not None:
        agencia = _sub(inf, "agencia")
        _sub(agencia, "xNome", agencia_in.xNome)
        _sub(agencia, "CNPJ", agencia_in.CNPJ)
        _endereco(agencia, "enderAgencia", agencia_in.enderAgencia)


def _passagem(inf: etree._Element, documento: DocumentoBPeIn, totais: Totais) -> None:
    passagem_in = documento.infPassagem
    passagem = _sub(inf, "infPassagem")
    for tag in ("cLocOrig", "xLocOrig", "cLocDest", "xLocDest"):
        _sub(passagem, tag, getattr(passagem_in, tag))
    _sub(passagem, "dhEmb", dh_emi(passagem_in.dhEmb))
    _sub(passagem, "dhValidade", dh_emi(totais.dh_validade))
    if passagem_in.infPassageiro is not None:
        _plano(passagem, "infPassageiro", passagem_in.infPassageiro)
    for viagem_in in documento.infViagem:
        viagem = _sub(inf, "infViagem")
        for tag in ("cPercurso", "xPercurso", "tpViagem", "tpServ", "tpAcomodacao", "tpTrecho"):
            _sub(viagem, tag, getattr(viagem_in, tag))
        _sub(viagem, "dhViagem", dh_emi(viagem_in.dhViagem))
        if viagem_in.dhConexao is not None:
            _sub(viagem, "dhConexao", dh_emi(viagem_in.dhConexao))
        for tag in ("prefixo", "poltrona", "plataforma"):
            _opcional(viagem, tag, getattr(viagem_in, tag))
        if viagem_in.infTravessia is not None:
            _plano(viagem, "infTravessia", viagem_in.infTravessia)


def _valores(inf: etree._Element, documento: DocumentoBPeIn, totais: Totais) -> None:
    valor_in = documento.infValorBPe
    valor = _sub(inf, "infValorBPe")
    _sub(valor, "vBP", moeda(valor_in.vBP_cents))
    if valor_in.vBPLiq_cents is not None:
        _sub(valor, "vBPLiq", moeda(valor_in.vBPLiq_cents))
    for tag in ("vDesconto", "vPgto", "vTroco"):
        _sub(valor, tag, moeda(getattr(valor_in, f"{tag}_cents")))
    for tag in ("tpDesconto", "xDesconto", "cDesconto"):
        _opcional(valor, tag, getattr(valor_in, tag))
    for componente in valor_in.Comp:
        _plano(valor, "Comp", componente)

    imp_in = documento.imp
    imp = _sub(inf, "imp")
    nome, grupo = imp_in.icms
    _plano(_sub(imp, "ICMS"), nome, grupo)
    if imp_in.vTotTrib_cents is not None:
        _sub(imp, "vTotTrib", moeda(imp_in.vTotTrib_cents))
    _opcional(imp, "infAdFisco", imp_in.infAdFisco)
    _ibscbs(imp, documento)
    if totais.vTotDFe is not None:
        _sub(imp, "vTotDFe", moeda(totais.vTotDFe))

    for pagamento_in in documento.pag:
        pag = _sub(inf, "pag")
        _sub(pag, "tPag", pagamento_in.tPag)
        _opcional(pag, "xPag", pagamento_in.xPag)
        _opcional(pag, "nDocPag", pagamento_in.nDocPag)
        _sub(pag, "vPag", moeda(pagamento_in.vPag_cents))
        if pagamento_in.card is not None:
            _plano(pag, "card", pagamento_in.card)
    for autorizado in documento.autXML or ():
        _plano(inf, "autXML", autorizado)
    if documento.infAdic is not None:
        _plano(inf, "infAdic", documento.infAdic)


def chave_de(emitente: EmitenteBPeIn, identificacao: Identificacao, *, cuf: str) -> str:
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
    inf = _sub(raiz, "infBPe")
    inf.set("versao", VERSAO)
    inf.set("Id", f"BPe{chave}")
    _ide(inf, chave, cuf, documento, identificacao)
    _emit(inf, emitente)
    _partes(inf, documento)
    _passagem(inf, documento, totais)
    _valores(inf, documento, totais)
    supl = _sub(raiz, "infBPeSupl")
    _sub(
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
    "gerar",
    "gerar_assinado",
    "moeda",
    "montar_chave",
    "percentual",
]
