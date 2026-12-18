"""Gerador do XML da NFCom 1.00, na ordem do `nfcomTiposBasico_v1.00.xsd`, assinado e validado.

O pedido já chega conferido (`app.nfcom.pedido.conferir`): aqui só se monta o que veio, com a unidade do leiaute
(centavos viram reais com duas casas; ppm vira percentual com duas casas, ou quatro quando a alíquota as tem). Nada
é recalculado, exceto os totais que o motor soma e já conferiu contra os informados.

Chave de acesso (MOC NFCom 1.00a, Visão Geral, §2.1.3): cUF(2) AAMM(4) CNPJ(14) mod(2) serie(3) nNF(9) tpEmis(1)
nSiteAutoriz(1) cNF(7) DV(1) — diferente da NF-e, o cNF tem 7 posições e o site do autorizador entra na chave. O DV
é o módulo 11 do §7.3 (`notasbr.chave.calcular_dv`). `nSiteAutoriz` é 0: o §7.4 reserva outros valores para
autorizador com vários sites, e nenhum autorizador publica essa relação.

Contingência off-line (§11.1 e §11.2): `tpEmis` 2 na chave e no `ide`, `dhCont` e `xJust` no `ide` (regras G04 a G06,
rejeições 415 a 417) e o QR Code com o `sign` da chave (§9.2.2; G146 a G148, rejeições 469 a 471). O `sign` é a
assinatura RSA-SHA1 da chave pelo certificado que assina a NFCom (`app.contingencia.assinatura.assinar_chave`).

A assinatura é a do leiaute (RSA-SHA1, C14N, enveloped, MOC §3.2.4), a mesma da NF-e e do MDF-e
(`app.nfe.assinatura.assinar_nfe`), sobre `infNFCom` (`Id="NFCom" + chave`); `infNFComSupl` fica fora da
assinatura e antes dela (`TNFCom`).
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from lxml import etree
from pydantic import BaseModel

from app.core.erro_seguro import cnpj_recebido
from app.core.fiscal import dh_emi
from app.danfse.localidades import municipio
from app.nfcom import MODELO, NS, VERSAO, ErroNFCom, qrcode, xsd
from app.nfcom.pedido import (
    DocumentoNFComIn,
    EmitenteNFComIn,
    EnderecoNFComIn,
    ImpostoNFComIn,
    Totais,
)
from notasbr.cadastros import forma_cnpj
from notasbr.chave import calcular_dv

VERSAO_PROCESSO = "open-notas-br"
#: Emissão normal (tpEmis 1), contingência off-line (tpEmis 2, MOC §11) e site único do autorizador (nSiteAutoriz 0).
TP_EMIS_NORMAL = "1"
TP_EMIS_OFFLINE = "2"
SITE_UNICO = "0"
#: Larguras da chave (§2.1.3): série de 3 posições e número de 9 (`TSerie`, `TNF`: 1 a 999.999.999).
SERIE_MAXIMA = 999
NUMERO_MAXIMO = 999_999_999
REGRA_CHAVE = "MOC NFCom 1.00a, Visão Geral, §2.1.3 (chave de acesso)"


@dataclass(frozen=True, slots=True)
class Identificacao:
    """O que o emissor decide (ONB-023): número reservado, série, cNF, ambiente e data de emissão."""

    serie: int
    numero: int
    cnf: str
    ambiente: str
    dh_emissao: datetime
    #: `tpEmis` 1 (normal) ou 2 (off-line); no off-line, `dh_cont` e `x_just` são obrigatórios (G05).
    tp_emis: str = TP_EMIS_NORMAL
    dh_cont: datetime | None = None
    x_just: str | None = None


def cnf_aleatorio() -> str:
    """Código numérico da chave (7 dígitos). Não é segredo: só evita chave previsível."""
    return f"{secrets.randbelow(10_000_000):07d}"


def montar_chave(
    *,
    cuf: str,
    dh_emissao: datetime,
    cnpj: str,
    serie: int,
    numero: int,
    cnf: str,
    tp_emis: str = TP_EMIS_NORMAL,
) -> str:
    """Chave do §2.1.3; campo fora da largura (número além de 999.999.999, série além de 999) é recusado."""
    if not (
        re.fullmatch(r"[0-9]{2}", cuf)
        and forma_cnpj(cnpj)
        and 0 <= serie <= SERIE_MAXIMA
        and 1 <= numero <= NUMERO_MAXIMO
        and re.fullmatch(r"[0-9]{7}", cnf)
        and tp_emis in (TP_EMIS_NORMAL, TP_EMIS_OFFLINE)
    ):
        raise ErroNFCom(
            f"campo da chave de acesso fora da largura (cUF {cuf}, CNPJ {cnpj_recebido(cnpj)}, série {serie}, "
            f"número {numero}, cNF {cnf}, tpEmis {tp_emis})",
            regra=REGRA_CHAVE,
        )
    base = (
        f"{cuf}{dh_emissao.strftime('%y%m')}{cnpj}{MODELO}{serie:03d}{numero:09d}"
        f"{tp_emis}{SITE_UNICO}{cnf}"
    )
    return base + calcular_dv(base)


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


def decimal_leiaute(texto: str) -> str:
    """Decimal do pedido com pelo menos duas casas (`TDec_1100_1104`, `TDec_1302_1308` pedem 2 ou mais)."""
    valor = Decimal(texto)
    casas = max(2, -int(valor.as_tuple().exponent))
    return f"{valor:.{casas}f}"


def _endereco(pai: etree._Element, tag: str, endereco: EnderecoNFComIn) -> None:
    grupo = _sub(pai, tag)
    _sub(grupo, "xLgr", endereco.xLgr)
    _sub(grupo, "nro", endereco.nro)
    _opcional(grupo, "xCpl", endereco.xCpl)
    _sub(grupo, "xBairro", endereco.xBairro)
    _sub(grupo, "cMun", endereco.cMun)
    # ONB-T24: sem `xMun`, o nome sai da tabela do IBGE (o `cMun` já foi conferido nela).
    nome = endereco.xMun or (municipio(endereco.cMun) or ("",))[0]
    _sub(grupo, "xMun", nome)
    _sub(grupo, "CEP", endereco.CEP)
    _sub(grupo, "UF", endereco.UF)
    _opcional(grupo, "fone", endereco.fone)
    _opcional(grupo, "email", endereco.email)


def _substituicao(inf: etree._Element, documento: DocumentoNFComIn) -> None:
    """`gSub` (depois de `assinante`, antes de `det`): a NFCom ou a NF em papel substituída e o motivo."""
    grupo_in = documento.gSub
    if grupo_in is None:
        return
    grupo = _sub(inf, "gSub")
    if grupo_in.chNFCom is not None:
        _sub(grupo, "chNFCom", grupo_in.chNFCom)
    else:
        papel = grupo_in.gNF
        assert papel is not None  # exatamente um dos dois (`SubstituicaoNFComIn`)
        g_nf = _sub(grupo, "gNF")
        for tag in ("CNPJ", "mod", "serie", "nNF", "CompetEmis", "hash115"):
            _opcional(g_nf, tag, getattr(papel, tag))
    _sub(grupo, "motSub", grupo_in.motSub)


def _tributo(imposto_xml: etree._Element, tag: str, grupo_in: BaseModel | None) -> None:
    """Grupo plano de tributo: a ordem dos campos do modelo é a do XSD; o sufixo vira a unidade do leiaute."""
    if grupo_in is None:
        return
    grupo = _sub(imposto_xml, tag)
    for chave, valor in grupo_in.model_dump(exclude_none=True).items():
        if chave.endswith("_cents"):
            _sub(grupo, chave.removesuffix("_cents"), moeda(valor))
        elif chave.endswith("_ppm"):
            _sub(grupo, chave.removesuffix("_ppm"), percentual(valor))
        else:
            _sub(grupo, chave, valor)


def _icms(imposto_xml: etree._Element, imposto: ImpostoNFComIn) -> None:
    icms = imposto.icms
    if icms is None:
        _sub(imposto_xml, "indSemCST", imposto.indSemCST)
    else:
        _tributo(imposto_xml, *icms)


def _ibscbs(imposto_xml: etree._Element, imposto: ImpostoNFComIn) -> None:
    ibscbs = imposto.IBSCBS
    if ibscbs is None:
        return
    grupo = _sub(imposto_xml, "IBSCBS")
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


def _total(inf: etree._Element, totais: Totais) -> None:
    total = _sub(inf, "total")
    _sub(total, "vProd", moeda(totais.vProd))
    icms = _sub(total, "ICMSTot")
    for tag, valor in (
        ("vBC", totais.vBC),
        ("vICMS", totais.vICMS),
        ("vICMSDeson", totais.vICMSDeson),
        ("vFCP", totais.vFCP),
    ):
        _sub(icms, tag, moeda(valor))
    for tag, valor in (
        ("vCOFINS", totais.vCOFINS),
        ("vPIS", totais.vPIS),
        ("vFUNTTEL", totais.vFUNTTEL),
        ("vFUST", totais.vFUST),
    ):
        _sub(total, tag, moeda(valor))
    # `retTrib` não é montado: as retenções do total são zero (G123 a G130).
    retencoes = _sub(total, "vRetTribTot")
    for tag in ("vRetPIS", "vRetCofins", "vRetCSLL", "vIRRF"):
        _sub(retencoes, tag, moeda(0))
    _sub(total, "vDesc", moeda(totais.vDesc))
    _sub(total, "vOutro", moeda(totais.vOutro))
    _sub(total, "vNF", moeda(totais.vNF))
    if totais.ibscbs is not None:
        ibscbs = totais.ibscbs
        grupo = _sub(total, "IBSCBSTot")
        _sub(grupo, "vBCIBSCBS", moeda(ibscbs.vBC))
        g_ibs = _sub(grupo, "gIBS")
        for tag, valor in (("gIBSUF", ibscbs.vIBSUF), ("gIBSMun", ibscbs.vIBSMun)):
            parcela = _sub(g_ibs, tag)
            _sub(parcela, "vDif", moeda(0))
            _sub(parcela, "vDevTrib", moeda(0))
            _sub(parcela, f"v{tag[1:]}", moeda(valor))
        _sub(g_ibs, "vIBS", moeda(ibscbs.vIBS))
        g_cbs = _sub(grupo, "gCBS")
        _sub(g_cbs, "vDif", moeda(0))
        _sub(g_cbs, "vDevTrib", moeda(0))
        _sub(g_cbs, "vCBS", moeda(ibscbs.vCBS))
    _sub(total, "vTotDFe", moeda(totais.vTotDFe))


def gerar(
    emitente: EmitenteNFComIn,
    documento: DocumentoNFComIn,
    identificacao: Identificacao,
    totais: Totais,
    *,
    cuf: str,
    sign: Callable[[str], str] | None = None,
) -> tuple[str, etree._Element]:
    """Monta o XML (sem assinatura) e devolve `(chave, raiz)`.

    `sign` assina a chave para o QR Code; obrigatório no off-line (§9.2.2), proibido no normal (G147).
    """
    if (identificacao.tp_emis == TP_EMIS_OFFLINE) != (sign is not None):
        raise ValueError("o sign do QR Code vai no off-line e só nele (MOC §9.2.2)")
    chave = montar_chave(
        cuf=cuf,
        dh_emissao=identificacao.dh_emissao,
        cnpj=emitente.CNPJ,
        serie=identificacao.serie,
        numero=identificacao.numero,
        cnf=identificacao.cnf,
        tp_emis=identificacao.tp_emis,
    )
    raiz = etree.Element("NFCom", nsmap={None: NS})
    inf = _sub(raiz, "infNFCom")
    inf.set("Id", f"NFCom{chave}")
    inf.set("versao", VERSAO)

    ide = _sub(inf, "ide")
    for tag, valor in (
        ("cUF", cuf),
        ("tpAmb", identificacao.ambiente),
        ("mod", MODELO),
        ("serie", identificacao.serie),
        ("nNF", identificacao.numero),
        ("cNF", identificacao.cnf),
        ("cDV", chave[-1]),
        ("dhEmi", dh_emi(identificacao.dh_emissao)),
        ("tpEmis", identificacao.tp_emis),
        ("nSiteAutoriz", SITE_UNICO),
        ("cMunFG", documento.ide.cMunFG),
        ("finNFCom", documento.ide.finNFCom),
        ("tpFat", documento.ide.tpFat),
        ("verProc", VERSAO_PROCESSO),
    ):
        _sub(ide, tag, valor)
    _opcional(ide, "indPrePago", documento.ide.indPrePago)
    _opcional(ide, "indCessaoMeiosRede", documento.ide.indCessaoMeiosRede)
    if identificacao.dh_cont is not None:
        _sub(ide, "dhCont", dh_emi(identificacao.dh_cont))
        _sub(ide, "xJust", identificacao.x_just)

    emit = _sub(inf, "emit")
    _sub(emit, "CNPJ", emitente.CNPJ)
    _sub(emit, "IE", emitente.IE)
    _sub(emit, "CRT", emitente.CRT)
    _sub(emit, "xNome", emitente.xNome)
    _opcional(emit, "xFant", emitente.xFant)
    _endereco(emit, "enderEmit", emitente.enderEmit)

    dest_in = documento.dest
    dest = _sub(inf, "dest")
    _sub(dest, "xNome", dest_in.xNome)
    _opcional(dest, "CNPJ", dest_in.CNPJ)
    _opcional(dest, "CPF", dest_in.CPF)
    _opcional(dest, "idOutros", dest_in.idOutros)
    _sub(dest, "indIEDest", dest_in.indIEDest)
    _opcional(dest, "IE", dest_in.IE)
    _opcional(dest, "IM", dest_in.IM)
    _endereco(dest, "enderDest", dest_in.enderDest)

    assinante = _sub(inf, "assinante")
    for tag, valor in documento.assinante.model_dump(exclude_none=True).items():
        _sub(assinante, tag, valor)

    _substituicao(inf, documento)

    for n, det_in in enumerate(documento.det, start=1):
        det = _sub(inf, "det")
        det.set("nItem", str(n))
        if det_in.chNFComAnt is not None:
            det.set("chNFComAnt", det_in.chNFComAnt)
        if det_in.nItemAnt is not None:
            det.set("nItemAnt", det_in.nItemAnt)
        prod_in = det_in.prod
        prod = _sub(det, "prod")
        _sub(prod, "cProd", prod_in.cProd)
        _sub(prod, "xProd", prod_in.xProd)
        _sub(prod, "cClass", prod_in.cClass)
        _opcional(prod, "CFOP", prod_in.CFOP)
        _sub(prod, "uMed", prod_in.uMed)
        _sub(prod, "qFaturada", decimal_leiaute(prod_in.qFaturada_dec))
        _sub(prod, "vItem", decimal_leiaute(str(prod_in.valor_unitario)))
        # MOC §3.2.1 (d): campo opcional com valor zero não vai ao XML.
        if prod_in.vDesc_cents:
            _sub(prod, "vDesc", moeda(prod_in.vDesc_cents))
        if prod_in.vOutro_cents:
            _sub(prod, "vOutro", moeda(prod_in.vOutro_cents))
        _sub(prod, "vProd", moeda(prod_in.vProd_cents))
        imposto = _sub(det, "imposto")
        _icms(imposto, det_in.imposto)
        _tributo(imposto, "PIS", det_in.imposto.PIS)
        _tributo(imposto, "COFINS", det_in.imposto.COFINS)
        _tributo(imposto, "FUST", det_in.imposto.FUST)
        _tributo(imposto, "FUNTTEL", det_in.imposto.FUNTTEL)
        _ibscbs(imposto, det_in.imposto)
        _opcional(det, "infAdProd", det_in.infAdProd)

    _total(inf, totais)

    fatura = documento.gFat
    if fatura is not None:
        g_fat = _sub(inf, "gFat")
        for tag in ("CompetFat", "dVencFat", "dPerUsoIni", "dPerUsoFim", "codBarras", "codDebAuto"):
            _opcional(g_fat, tag, getattr(fatura, tag))
        if fatura.gPIX is not None:
            _sub(_sub(g_fat, "gPIX"), "urlQRCodePIX", fatura.gPIX.urlQRCodePIX)

    adicionais = documento.infAdic
    if adicionais is not None:
        inf_adic = _sub(inf, "infAdic")
        _opcional(inf_adic, "infAdFisco", adicionais.infAdFisco)
        for texto in adicionais.infCpl or ():
            _sub(inf_adic, "infCpl", texto)

    supl = _sub(raiz, "infNFComSupl")
    _sub(
        supl,
        "qrCodNFCom",
        qrcode.montar(
            chave=chave,
            uf=emitente.enderEmit.UF,
            ambiente=identificacao.ambiente,
            sign=sign(chave) if sign is not None else None,
        ),
    )
    return chave, raiz


def gerar_assinado(
    emitente: EmitenteNFComIn,
    documento: DocumentoNFComIn,
    identificacao: Identificacao,
    totais: Totais,
    certificado,
    *,
    cuf: str,
) -> tuple[str, bytes]:
    """Gera, assina e **valida** no `nfcom_v1.00.xsd`. Fora do leiaute é `ErroNFCom`.

    No off-line, o `sign` do QR Code sai do mesmo certificado que assina a NFCom (§9.2.2).
    """
    from app.contingencia.assinatura import assinar_chave
    from app.nfe.assinatura import assinar_nfe

    offline = identificacao.tp_emis == TP_EMIS_OFFLINE
    chave, raiz = gerar(
        emitente,
        documento,
        identificacao,
        totais,
        cuf=cuf,
        sign=(lambda texto: assinar_chave(texto, certificado)) if offline else None,
    )
    assinado = assinar_nfe(
        b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz), certificado
    )
    xsd.validar(assinado, "nfcom_v1.00.xsd")
    return chave, assinado


__all__ = [
    "TP_EMIS_NORMAL",
    "TP_EMIS_OFFLINE",
    "Identificacao",
    "cnf_aleatorio",
    "decimal_leiaute",
    "gerar",
    "gerar_assinado",
    "moeda",
    "montar_chave",
    "percentual",
]
