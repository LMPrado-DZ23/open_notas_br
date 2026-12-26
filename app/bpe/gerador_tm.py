"""Gerador do XML do BP-e TM (`BPeTM`), na ordem do `TBPeTM` de `bpeTiposBasico_v1.00.xsd`, assinado e validado.

Mesma chave de acesso do BP-e normal (NT BP-e 2020.002 v1.01: "a base de dados [...] será a mesma do BP-e normal") e a
mesma assinatura (RSA-SHA1, C14N, enveloped, sobre `infBPe`, `Id="BPe" + chave`). O `tpBPe` é 4 e a raiz `BPeTM`. O
TM não tem `infBPeSupl`: o layout da NT TM termina em `infRespTec` e a assinatura, então não há QR Code, nem `sign` na
contingência.
"""

from __future__ import annotations

from lxml import etree

from app.bpe import NS, VERSAO, xsd
from app.bpe.gerador import (
    MODELO,
    VERSAO_PROCESSO,
    Identificacao,
    chave_de,
    emit,
    ibscbs,
    moeda,
    opcional,
    plano,
    sub,
)
from app.bpe.pedido import EmitenteBPeIn
from app.bpe.pedido_tm import DocumentoTMIn, TotaisTM
from app.core.fiscal import dh_emi
from app.dfe_servicos.ibscbs import escrever_total

TP_BPE_TM = "4"


def _ide(
    inf: etree._Element, chave: str, cuf: str, documento: DocumentoTMIn, ident: Identificacao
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
        ("dCompet", ide_in.dCompet),
        ("tpEmis", ident.tp_emis),
        ("verProc", VERSAO_PROCESSO),
        ("tpBPe", TP_BPE_TM),
        ("CFOP", ide_in.CFOP),
    ):
        sub(ide, tag, valor)
    if ident.contingencia is not None:
        sub(ide, "dhCont", dh_emi(ident.contingencia.dhCont))
        sub(ide, "xJust", ident.contingencia.xJust)


def _viagens(inf: etree._Element, documento: DocumentoTMIn) -> None:
    for viagem_in in documento.detBPeTM:
        viagem = sub(inf, "detBPeTM")
        viagem.set("idEqpCont", viagem_in.idEqpCont)
        for tag in ("UFIniViagem", "UFFimViagem", "placa", "prefixo"):
            opcional(viagem, tag, getattr(viagem_in, tag))
        for trecho_in in viagem_in.det:
            trecho = sub(viagem, "det")
            trecho.set("nViagem", trecho_in.nViagem)
            for tag in ("cMunIni", "cMunFim", "nContInicio", "nContFim", "qPass"):
                opcional(trecho, tag, getattr(trecho_in, tag))
            sub(trecho, "vBP", moeda(trecho_in.vBP_cents))
            if trecho_in.vBPLiq_cents is not None:
                sub(trecho, "vBPLiq", moeda(trecho_in.vBPLiq_cents))
            imp = sub(trecho, "imp")
            nome, grupo = trecho_in.imp.icms
            plano(sub(imp, "ICMS"), nome, grupo)
            opcional(imp, "infAdFisco", trecho_in.imp.infAdFisco)
            ibscbs(imp, trecho_in.imp.IBSCBS)
            for componente in trecho_in.Comp:
                plano(trecho, "Comp", componente)


def _total(inf: etree._Element, documento: DocumentoTMIn, totais: TotaisTM) -> None:
    tot_in = documento.total
    total = sub(inf, "total")
    sub(total, "qPass", tot_in.qPass)
    sub(total, "vBP", moeda(tot_in.vBP_cents))
    if tot_in.vBPLiq_cents is not None:
        sub(total, "vBPLiq", moeda(tot_in.vBPLiq_cents))
    icms = sub(total, "ICMSTot")
    sub(icms, "vBC", moeda(tot_in.vBC_cents))
    sub(icms, "vICMS", moeda(tot_in.vICMS_cents))
    if totais.ibscbs is not None:
        escrever_total(total, totais.ibscbs)
    if totais.vTotDFe is not None:
        sub(total, "vTotDFe", moeda(totais.vTotDFe))


def gerar(
    emitente: EmitenteBPeIn,
    documento: DocumentoTMIn,
    identificacao: Identificacao,
    totais: TotaisTM,
    *,
    cuf: str,
    sign: str | None = None,
) -> tuple[str, etree._Element]:
    """Monta o XML (sem assinatura) e devolve `(chave, raiz)`. `sign` não existe no TM (sem QR Code)."""
    assert sign is None
    chave = chave_de(emitente, identificacao, cuf=cuf)
    raiz = etree.Element("BPeTM", nsmap={None: NS})
    inf = sub(raiz, "infBPe")
    inf.set("versao", VERSAO)
    inf.set("Id", f"BPe{chave}")
    _ide(inf, chave, cuf, documento, identificacao)
    emit(inf, emitente)
    _viagens(inf, documento)
    _total(inf, documento, totais)
    for autorizado in documento.autXML or ():
        plano(inf, "autXML", autorizado)
    if documento.infAdic is not None:
        plano(inf, "infAdic", documento.infAdic)
    return chave, raiz


def gerar_assinado(
    emitente: EmitenteBPeIn,
    documento: DocumentoTMIn,
    identificacao: Identificacao,
    totais: TotaisTM,
    certificado,
    *,
    cuf: str,
) -> tuple[str, bytes]:
    """Gera, assina e **valida** no `bpeTM_v1.00.xsd`. Fora do leiaute é `ErroBPe`."""
    from app.nfe.assinatura import assinar_nfe

    chave, raiz = gerar(emitente, documento, identificacao, totais, cuf=cuf)
    assinado = assinar_nfe(
        b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz), certificado
    )
    xsd.validar(assinado, "bpeTM_v1.00.xsd")
    return chave, assinado


__all__ = ["TP_BPE_TM", "gerar", "gerar_assinado"]
