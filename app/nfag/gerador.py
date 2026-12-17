"""Gerador do XML da NFAg 1.00, na ordem do `nfagTiposBasico_v1.00.xsd` (PL NT2026.004 RTC 1.02), assinado e validado.

O pedido já chega conferido (`app.nfag.pedido.conferir`): aqui só se monta o que veio, com a unidade do leiaute
(centavos viram reais com duas casas; ppm vira percentual). Nada é recalculado, exceto os totais que o motor soma e
já conferiu contra os informados. Chave, endereço, destinatário, QR Code e assinatura são os do núcleo comum
(`app.dfe_servicos.leiaute`); o `Id` do `infNFAg` é "NFAG" + chave (padrão do XSD).
"""

from __future__ import annotations

from collections.abc import Callable

from lxml import etree

from app.core.fiscal import dh_emi
from app.dfe_servicos.ibscbs import escrever_item, escrever_total, moeda, percentual
from app.dfe_servicos.leiaute import (
    TP_EMIS_OFFLINE,
    VERSAO_PROCESSO,
    Identificacao,
    assinar_e_validar,
    decimal_leiaute,
    escrever_agregadora,
    escrever_autxml,
    escrever_compra_gov,
    escrever_contingencia,
    escrever_dest,
    escrever_endereco,
    escrever_infadic,
    escrever_pag_antecipado,
    escrever_pgto_vinc,
    escrever_proc_ref,
    escrever_resp_tec,
    escrever_supl,
    montar_chave,
    opcional,
    sign_do_certificado,
    sub,
)
from app.nfag import MODELO, NS, VERSAO, ErroNFAg
from app.nfag.pedido import (
    AgenciaNFAgIn,
    DetAgregadoraNFAgIn,
    DetNFAgIn,
    DocumentoNFAgIn,
    EmitenteNFAgIn,
    FaturaNFAgIn,
    QualidadeAguaIn,
    Totais,
)
from app.nfag.perfil import PERFIL
from app.nfe.responsavel_tecnico import ResponsavelTecnico


def _det(inf: etree._Element, n: int, det_in: DetNFAgIn) -> None:
    det = sub(inf, "det")
    det.set("nItem", str(n))
    if det_in.chNFAgAnt is not None:
        det.set("chNFAgAnt", det_in.chNFAgAnt)
    if det_in.nItemAnt is not None:
        det.set("nItemAnt", det_in.nItemAnt)
    for tarifa in det_in.gTarif or ():
        g = sub(det, "gTarif")
        sub(g, "dIniTarif", tarifa.dIniTarif)
        opcional(g, "dFimTarif", tarifa.dFimTarif)
        sub(g, "nAto", tarifa.nAto)
        sub(g, "anoAto", tarifa.anoAto)
        opcional(g, "tpFaixaCons", tarifa.tpFaixaCons)
    p = det_in.prod
    prod = sub(det, "prod")
    sub(prod, "indOrigemQtd", p.indOrigemQtd)
    if p.gMedicao is not None:
        medicao = sub(prod, "gMedicao")
        sub(medicao, "nMed", p.gMedicao.nMed)
        medida = p.gMedicao.gMedida
        if medida is None:
            sub(medicao, "tpMotNaoLeitura", p.gMedicao.tpMotNaoLeitura)
        else:
            g = sub(medicao, "gMedida")
            sub(g, "tpGrMed", medida.tpGrMed)
            opcional(g, "nUnidConsumo", medida.nUnidConsumo)
            if medida.vUnidConsumo_dec is not None:
                sub(g, "vUnidConsumo", decimal_leiaute(medida.vUnidConsumo_dec))
            sub(g, "uMed", medida.uMed)
            sub(g, "vMedAnt", decimal_leiaute(medida.vMedAnt_dec))
            sub(g, "vMedAtu", decimal_leiaute(medida.vMedAtu_dec))
            if medida.vConst_dec is not None:
                sub(g, "vConst", decimal_leiaute(medida.vConst_dec))
            sub(g, "vMed", decimal_leiaute(medida.vMed_dec))
    sub(prod, "cProd", p.cProd)
    sub(prod, "xProd", p.xProd)
    sub(prod, "cClass", p.cClass)
    opcional(prod, "tpCategoria", p.tpCategoria)
    opcional(prod, "xCategoria", p.xCategoria)
    opcional(prod, "qEconomias", p.qEconomias)
    sub(prod, "uMed", p.uMed)
    sub(prod, "qFaturada", decimal_leiaute(p.qFaturada_dec))
    sub(prod, "vItem", decimal_leiaute(p.vItem_dec))
    if p.fatorPoluicao_dec is not None:
        sub(prod, "fatorPoluicao", decimal_leiaute(p.fatorPoluicao_dec))
    sub(prod, "vProd", moeda(p.vProd_cents))
    if p.vItemLiq_dec is not None and p.vProdLiq_cents is not None:
        sub(prod, "vItemLiq", decimal_leiaute(p.vItemLiq_dec))
        sub(prod, "vProdLiq", moeda(p.vProdLiq_cents))
    opcional(prod, "indDevolucao", p.indDevolucao)
    escrever_pag_antecipado(prod, p.gPagAntecipado)
    imposto_in = det_in.imposto
    imposto = sub(det, "imposto")
    escrever_item(imposto, imposto_in.IBSCBS)
    for tag, grupo, campos in (
        ("PIS", imposto_in.PIS, ("CST", "vBC_cents", "pPIS_ppm", "vPIS_cents")),
        ("COFINS", imposto_in.COFINS, ("CST", "vBC_cents", "pCOFINS_ppm", "vCOFINS_cents")),
        (
            "retTrib",
            imposto_in.retTrib,
            ("vRetPIS_cents", "vRetCofins_cents", "vRetCSLL_cents", "vIRRF_cents"),
        ),
        ("TFS", imposto_in.TFS, ("vBCTFS_cents", "pTFS_ppm", "vTFS_cents")),
        ("TFU", imposto_in.TFU, ("vBCTFU_cents", "pTFU_ppm", "vTFU_cents")),
    ):
        if grupo is None:
            continue
        g = sub(imposto, tag)
        for campo in campos:
            valor = getattr(grupo, campo)
            if campo.endswith("_cents"):
                sub(g, campo.removesuffix("_cents"), moeda(valor))
            elif campo.endswith("_ppm"):
                sub(g, campo.removesuffix("_ppm"), percentual(valor))
            else:
                sub(g, campo, valor)
    if det_in.gProcRef is not None:
        escrever_proc_ref(det, det_in.gProcRef)
    opcional(det, "infAdProd", det_in.infAdProd)


def _total(inf: etree._Element, totais: Totais) -> None:
    total = sub(inf, "total")
    sub(total, "vProd", moeda(totais.vProd))
    if totais.vProdLiq is not None:
        sub(total, "vProdLiq", moeda(totais.vProdLiq))
    retencoes = sub(total, "vRetTribTot")
    for tag, valor in (
        ("vRetPIS", totais.vRetPIS),
        ("vRetCofins", totais.vRetCofins),
        ("vRetCSLL", totais.vRetCSLL),
        ("vIRRF", totais.vIRRF),
    ):
        sub(retencoes, tag, moeda(valor))
    for tag, valor in (
        ("vCOFINS", totais.vCOFINS),
        ("vPIS", totais.vPIS),
        ("vTFS", totais.vTFS),
        ("vTFU", totais.vTFU),
        ("vNF", totais.vNF),
    ):
        sub(total, tag, moeda(valor))
    escrever_total(total, totais.ibscbs)
    sub(total, "vTotDFe", moeda(totais.vTotDFe))


def _fatura(inf: etree._Element, fatura: FaturaNFAgIn) -> None:
    g = sub(inf, "gFat")
    sub(g, "CompetFat", fatura.CompetFat)
    sub(g, "dVencFat", fatura.dVencFat)
    opcional(g, "dApresFat", fatura.dApresFat)
    sub(g, "dProxLeitura", fatura.dProxLeitura)
    opcional(g, "nFat", fatura.nFat)
    sub(g, "codBarras", fatura.codBarras)
    opcional(g, "codDebAuto", fatura.codDebAuto)
    opcional(g, "codBanco", fatura.codBanco)
    opcional(g, "codAgencia", fatura.codAgencia)
    if fatura.enderCorresp is not None:
        escrever_endereco(g, "enderCorresp", fatura.enderCorresp)
    if fatura.gPIX is not None:
        sub(sub(g, "gPIX"), "urlQRCodePIX", fatura.gPIX.urlQRCodePIX)


def _agencia(inf: etree._Element, agencia: AgenciaNFAgIn) -> None:
    g = sub(inf, "gAgencia")
    for tag in ("econ", "econAcumulada", "sPrestador", "dEmissSelo", "sRegulador"):
        opcional(g, tag, getattr(agencia, tag))
    sub(g, "nAgenciaAtend", agencia.nAgenciaAtend)
    sub(g, "enderAgenciaAtend", agencia.enderAgenciaAtend)
    for historico in agencia.gHistCons:
        h = sub(g, "gHistCons")
        sub(h, "xHistorico", historico.xHistorico)
        for consumo in historico.gCons:
            c = sub(h, "gCons")
            sub(c, "CompetFat", consumo.CompetFat)
            sub(c, "uMed", consumo.uMed)
            sub(c, "qtdDias", consumo.qtdDias)
            if consumo.medDiaria_dec is not None:
                sub(c, "medDiaria", decimal_leiaute(consumo.medDiaria_dec))
            if consumo.consumo_cents is not None:
                sub(c, "consumo", moeda(consumo.consumo_cents))
            sub(c, "volFat", moeda(consumo.volFat_cents))
        sub(h, "medMensal", decimal_leiaute(historico.medMensal_dec))


def _qualidade(inf: etree._Element, qualidade: QualidadeAguaIn) -> None:
    g = sub(inf, "gQualiAgua")
    sub(g, "CompetAnalise", qualidade.CompetAnalise)
    for analise in qualidade.gAnalise:
        a = sub(g, "gAnalise")
        for campo, valor in analise.model_dump(exclude_none=True).items():
            sub(a, campo, valor)
    for tag in ("Conclusao", "cProcesso", "SistemaAbast"):
        opcional(g, tag, getattr(qualidade, tag))


def gerar(
    emitente: EmitenteNFAgIn,
    documento: DocumentoNFAgIn,
    identificacao: Identificacao,
    totais: Totais,
    *,
    cuf: str,
    sign: Callable[[str], str] | None = None,
    responsavel: ResponsavelTecnico | None = None,
) -> tuple[str, etree._Element]:
    """Monta o XML (sem assinatura) e devolve `(chave, raiz)`."""
    if identificacao.tp_emis == TP_EMIS_OFFLINE and documento.ide.finNFAg != "0":
        raise ErroNFAg(
            "a emissão off-line só vale para a nota normal (finNFAg 0)",
            regra=f"{PERFIL.moc} Anexo I, G08 (rejeição 419, p. 6)",
        )
    chave = montar_chave(
        PERFIL,
        cuf=cuf,
        dh_emissao=identificacao.dh_emissao,
        cnpj=emitente.CNPJ,
        identificacao=identificacao,
    )
    raiz = etree.Element("NFAg", nsmap={None: NS})
    inf = sub(raiz, "infNFAg")
    inf.set("Id", f"{PERFIL.prefixo_id}{chave}")
    inf.set("versao", VERSAO)

    ide = sub(inf, "ide")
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
        ("nSiteAutoriz", "0"),
        ("cMunFG", documento.ide.cMunFG),
        ("finNFAg", documento.ide.finNFAg),
        ("tpFat", documento.ide.tpFat),
        ("verProc", VERSAO_PROCESSO),
    ):
        sub(ide, tag, valor)
    escrever_contingencia(ide, identificacao)
    escrever_compra_gov(ide, documento.ide.gCompraGov)
    opcional(ide, "tpPagAnt", documento.ide.tpPagAnt)

    emit = sub(inf, "emit")
    sub(emit, "CNPJ", emitente.CNPJ)
    opcional(emit, "IE", emitente.IE)
    sub(emit, "xNome", emitente.xNome)
    opcional(emit, "xFant", emitente.xFant)
    escrever_endereco(emit, "enderEmit", emitente.enderEmit)
    opcional(emit, "ISUFEmit", emitente.ISUFEmit)

    escrever_dest(inf, documento.dest)
    if documento.ligacao is not None:
        ligacao = sub(inf, "ligacao")
        for campo, valor in documento.ligacao.model_dump(exclude_none=True).items():
            sub(ligacao, campo, valor)
    if documento.gSub is not None:
        g_sub = sub(inf, "gSub")
        sub(g_sub, "chNFAg", documento.gSub.chNFAg)
        sub(g_sub, "motSub", documento.gSub.motSub)
    for medidor in documento.gMed or ():
        g = sub(inf, "gMed")
        g.set("nMed", medidor.nMed)
        sub(g, "idMedidor", medidor.idMedidor)
        sub(g, "dMedAnt", medidor.dMedAnt)
        sub(g, "dMedAtu", medidor.dMedAtu)
    if documento.gFatConjunto is not None:
        sub(sub(inf, "gFatConjunto"), "chNFAgFat", documento.gFatConjunto.chNFAgFat)
    for n, det_in in enumerate(documento.det, start=1):
        if isinstance(det_in, DetAgregadoraNFAgIn):
            escrever_agregadora(
                inf,
                n,
                atributo="chNFAgAnt",
                chave=det_in.chNFAgAnt,
                item_anterior=det_in.nItemAnt,
                grupo=det_in.gAgregadora,
            )
        else:
            _det(inf, n, det_in)
    _total(inf, totais)
    escrever_pgto_vinc(inf, documento.pgtoVinc)
    # `conferir` já decidiu fatura e agência pelo tipo de faturamento (regras 09 a 12 da NT 2026.004 §8).
    if documento.gFat is not None:
        _fatura(inf, documento.gFat)
    if documento.gAgencia is not None:
        _agencia(inf, documento.gAgencia)
    if documento.gQualiAgua is not None:
        _qualidade(inf, documento.gQualiAgua)
    escrever_autxml(inf, documento.autXML)
    escrever_infadic(inf, documento.infAdic)
    if documento.infPAA is not None:
        sub(sub(inf, "infPAA"), "CNPJPAA", documento.infPAA.CNPJPAA)
    escrever_resp_tec(inf, responsavel)
    escrever_supl(
        PERFIL,
        raiz,
        chave=chave,
        uf=emitente.enderEmit.UF,
        identificacao=identificacao,
        sign=sign,
    )
    return chave, raiz


def gerar_assinado(
    emitente: EmitenteNFAgIn,
    documento: DocumentoNFAgIn,
    identificacao: Identificacao,
    totais: Totais,
    certificado,
    *,
    cuf: str,
    responsavel: ResponsavelTecnico | None = None,
) -> tuple[str, bytes]:
    """Gera, assina e **valida** no `nfag_v1.00.xsd`. Fora do leiaute é `ErroNFAg`."""
    chave, raiz = gerar(
        emitente,
        documento,
        identificacao,
        totais,
        cuf=cuf,
        sign=sign_do_certificado(identificacao, certificado),
        responsavel=responsavel,
    )
    return chave, assinar_e_validar(PERFIL, raiz, certificado)


__all__ = ["gerar", "gerar_assinado"]
