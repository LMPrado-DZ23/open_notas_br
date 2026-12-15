"""Gerador do XML da NFGás 1.00, na ordem do `nfgasTiposBasico_v1.00.xsd` (PL NT2026.004 RTC 1.02), assinado e validado.

O pedido já chega conferido (`app.nfgas.pedido.conferir`): aqui só se monta o que veio, com a unidade do leiaute
(centavos viram reais com duas casas; ppm vira percentual). Nada é recalculado, exceto os totais que o motor soma e
já conferiu contra os informados. Chave, endereço, destinatário, QR Code e assinatura são os do núcleo comum
(`app.dfe_servicos.leiaute`); o `Id` do `infNFGas` é "NFGas" + chave (padrão do XSD).

Escolhas do XSD que este gerador decide, com a fonte:

- o item vai em `det/gNormal` (faturamento normal, `tpFat` 1): o `gAgregadora` é do agregador e não é montado;
- `ICMSTot` leva `vBCST`, `vST` e `vFCPST` zerados: o XSD os exige, e os grupos de ICMS com substituição tributária
  (10, 60, 70) não são aceitos no pedido, então não há valor a somar;
- `retTrib` do item não é montado e `vRetTribTot` sai zerado (nenhuma retenção federal é aceita);
- `vTarifAplic` é `TDec_0908`: oito casas decimais exatas.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal

from lxml import etree

from app.core.fiscal import dh_emi
from app.dfe_servicos.ibscbs import escrever_item, escrever_total, moeda, percentual
from app.dfe_servicos.leiaute import (
    VERSAO_PROCESSO,
    Identificacao,
    assinar_e_validar,
    decimal_leiaute,
    escrever_autxml,
    escrever_contingencia,
    escrever_dest,
    escrever_endereco,
    escrever_infadic,
    escrever_supl,
    montar_chave,
    opcional,
    sign_do_certificado,
    sub,
)
from app.nfgas import MODELO, NS, VERSAO
from app.nfgas.pedido import (
    AgenciaIn,
    DetNFGasIn,
    DocumentoNFGasIn,
    EmitenteNFGasIn,
    FaturaIn,
    InstalacaoIn,
    MedidorIn,
    Totais,
)
from app.nfgas.perfil import PERFIL


def _grupo_icms(imposto: etree._Element, tag: str, grupo) -> None:
    """`ICMS00`, `ICMS40` ou `ICMS90`, com os campos na ordem do XSD; sequência opcional ausente não sai."""
    g = sub(imposto, tag)
    sub(g, "CST", grupo.CST)
    for campo in (
        "vBC_cents",
        "pICMS_ppm",
        "vICMS_cents",
        "vICMSDeson_cents",
        "cBenef",
        "pFCP_ppm",
        "vFCP_cents",
    ):
        valor = getattr(grupo, campo, None)
        if valor is None:
            continue
        if campo.endswith("_cents"):
            sub(g, campo.removesuffix("_cents"), moeda(valor))
        elif campo.endswith("_ppm"):
            sub(g, campo.removesuffix("_ppm"), percentual(valor))
        else:
            sub(g, campo, valor)


def _imposto(det: etree._Element, det_in: DetNFGasIn) -> None:
    imposto_in = det_in.imposto
    imposto = sub(det, "imposto")
    icms = imposto_in.icms
    if icms is None:
        sub(imposto, "indSemCST", imposto_in.indSemCST)
    else:
        sub(imposto, "orig", imposto_in.orig)
        _grupo_icms(imposto, *icms)
    escrever_item(imposto, imposto_in.IBSCBS)
    for tag, grupo, campos in (
        ("PIS", imposto_in.PIS, ("CST", "vBC_cents", "pPIS_ppm", "vPIS_cents")),
        ("COFINS", imposto_in.COFINS, ("CST", "vBC_cents", "pCOFINS_ppm", "vCOFINS_cents")),
        ("TxReg", imposto_in.TxReg, ("vBC_cents", "pTaxa_ppm", "vTaxa_cents")),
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


def _det(inf: etree._Element, n: int, det_in: DetNFGasIn) -> None:
    det = sub(inf, "det")
    det.set("nItem", str(n))
    normal = sub(det, "gNormal")
    for tarifa in det_in.gTarif or ():
        g = sub(normal, "gTarif")
        sub(g, "dIniTarif", tarifa.dIniTarif)
        opcional(g, "dFimTarif", tarifa.dFimTarif)
        sub(g, "nAto", tarifa.nAto)
        sub(g, "anoAto", tarifa.anoAto)
        sub(g, "tpFaixaCons", tarifa.tpFaixaCons)
        sub(g, "vTarifAplic", f"{Decimal(tarifa.vTarifAplic_dec):.8f}")
    p = det_in.prod
    prod = sub(normal, "prod")
    sub(prod, "indOrigemQtd", p.indOrigemQtd)
    if p.gMedicao is not None:
        medicao = sub(prod, "gMedicao")
        sub(medicao, "nMed", p.gMedicao.nMed)
        if p.gMedicao.gMedida is None:
            sub(medicao, "tpMotNaoLeitura", p.gMedicao.tpMotNaoLeitura)
            opcional(medicao, "xMotNaoLeitura", p.gMedicao.xMotNaoLeitura)
        else:
            medida = sub(medicao, "gMedida")
            sub(medida, "uMed", p.gMedicao.gMedida.uMed)
            sub(medida, "vMed", decimal_leiaute(p.gMedicao.gMedida.vMed_dec))
    sub(prod, "cProd", p.cProd)
    sub(prod, "xProd", p.xProd)
    sub(prod, "cClass", p.cClass)
    opcional(prod, "CFOP", p.CFOP)
    sub(prod, "uMed", p.uMed)
    sub(prod, "qFaturada", decimal_leiaute(p.qFaturada_dec))
    sub(prod, "vItem", decimal_leiaute(p.vItem_dec))
    for tag, valor in (
        ("fatorPCS", p.fatorPCS_dec),
        ("fatorPTZ", p.fatorPTZ_dec),
        ("fatorP", p.fatorP_dec),
        ("fatorT", p.fatorT_dec),
    ):
        if valor is not None:
            sub(prod, tag, decimal_leiaute(valor))
    sub(prod, "vProd", moeda(p.vProd_cents))
    if p.vItemLiq_dec is not None and p.vProdLiq_cents is not None:
        sub(prod, "vItemLiq", decimal_leiaute(p.vItemLiq_dec))
        sub(prod, "vProdLiq", moeda(p.vProdLiq_cents))
    _imposto(normal, det_in)
    opcional(normal, "infAdProd", det_in.infAdProd)


def _instalacao(inf: etree._Element, instalacao: InstalacaoIn) -> None:
    g = sub(inf, "instalacao")
    for campo in (
        "idInstalacao",
        "idCodCliente",
        "tpInstalacao",
        "nContrato",
        "tpClasse",
        "xClasse",
        "latGPS",
        "longGPS",
        "codRoteiroLeitura",
    ):
        opcional(g, campo, getattr(instalacao, campo))


def _medidor(inf: etree._Element, medidor: MedidorIn) -> None:
    g = sub(inf, "gMed")
    g.set("nMed", medidor.nMed)
    sub(g, "idEqp", medidor.idEqp)
    sub(g, "dMedAnt", medidor.dMedAnt)
    sub(g, "vMedAnt", decimal_leiaute(medidor.vMedAnt_dec))
    sub(g, "dMedAtu", medidor.dMedAtu)
    sub(g, "vMedAtu", decimal_leiaute(medidor.vMedAtu_dec))
    opcional(g, "dMedProx", medidor.dMedProx)
    sub(g, "tpEqp", medidor.tpEqp)
    opcional(g, "tpMedidor", medidor.tpMedidor)
    opcional(g, "descPontoCons", medidor.descPontoCons)


def _total(inf: etree._Element, totais: Totais) -> None:
    total = sub(inf, "total")
    sub(total, "vProd", moeda(totais.vProd))
    if totais.vProdLiq is not None:
        sub(total, "vProdLiq", moeda(totais.vProdLiq))
    icms = sub(total, "ICMSTot")
    for tag, valor in (
        ("vBC", totais.vBC),
        ("vICMS", totais.vICMS),
        ("vICMSDeson", totais.vICMSDeson),
        ("vFCP", totais.vFCP),
        ("vBCST", 0),
        ("vST", 0),
        ("vFCPST", 0),
    ):
        sub(icms, tag, moeda(valor))
    # `retTrib` não é montado: as retenções do total são zero.
    retencoes = sub(total, "vRetTribTot")
    for tag in ("vRetPIS", "vRetCofins", "vRetCSLL", "vIRRF"):
        sub(retencoes, tag, moeda(0))
    for tag, valor in (
        ("vCOFINS", totais.vCOFINS),
        ("vPIS", totais.vPIS),
        ("vTxReg", totais.vTxReg),
        ("vNF", totais.vNF),
    ):
        sub(total, tag, moeda(valor))
    escrever_total(total, totais.ibscbs)
    sub(total, "vTotDFe", moeda(totais.vTotDFe))


def _fatura(inf: etree._Element, fatura: FaturaIn) -> None:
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
    opcional(g, "infAdFat", fatura.infAdFat)


def _agencia(inf: etree._Element, agencia: AgenciaIn) -> None:
    g = sub(inf, "gAgencia")
    for tag in ("nomeAgenciaAtend", "enderAgenciaAtend", "sitioAgenciaAtend"):
        opcional(g, tag, getattr(agencia, tag))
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
            if consumo.consumo_dec is not None:
                sub(c, "consumo", decimal_leiaute(consumo.consumo_dec))
            sub(c, "vFat", decimal_leiaute(consumo.vFat_dec))
        sub(h, "medMensal", decimal_leiaute(historico.medMensal_dec))
    opcional(g, "infAdReg", agencia.infAdReg)


def gerar(
    emitente: EmitenteNFGasIn,
    documento: DocumentoNFGasIn,
    identificacao: Identificacao,
    totais: Totais,
    *,
    cuf: str,
    sign: Callable[[str], str] | None = None,
) -> tuple[str, etree._Element]:
    """Monta o XML (sem assinatura) e devolve `(chave, raiz)`."""
    chave = montar_chave(
        PERFIL,
        cuf=cuf,
        dh_emissao=identificacao.dh_emissao,
        cnpj=emitente.CNPJ,
        identificacao=identificacao,
    )
    raiz = etree.Element("NFGas", nsmap={None: NS})
    inf = sub(raiz, "infNFGas")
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
        ("finNFGas", documento.ide.finNFGas),
        ("tpFat", documento.ide.tpFat),
        ("verProc", VERSAO_PROCESSO),
    ):
        sub(ide, tag, valor)
    escrever_contingencia(ide, identificacao)

    emit = sub(inf, "emit")
    sub(emit, "CNPJ", emitente.CNPJ)
    sub(emit, "IE", emitente.IE)
    sub(emit, "xNome", emitente.xNome)
    opcional(emit, "xFant", emitente.xFant)
    escrever_endereco(emit, "enderEmit", emitente.enderEmit)
    opcional(emit, "ISUFEmit", emitente.ISUFEmit)

    escrever_dest(inf, documento.dest)
    if documento.instalacao is not None:
        _instalacao(inf, documento.instalacao)
    for medidor in documento.gMed or ():
        _medidor(inf, medidor)
    for n, det_in in enumerate(documento.det, start=1):
        _det(inf, n, det_in)
    _total(inf, totais)
    # `conferir` exige `gFat` e `gAgencia` no faturamento normal, o único que o pedido aceita (G167 e G169).
    assert documento.gFat is not None and documento.gAgencia is not None
    _fatura(inf, documento.gFat)
    _agencia(inf, documento.gAgencia)
    escrever_autxml(inf, documento.autXML)
    escrever_infadic(inf, documento.infAdic)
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
    emitente: EmitenteNFGasIn,
    documento: DocumentoNFGasIn,
    identificacao: Identificacao,
    totais: Totais,
    certificado,
    *,
    cuf: str,
) -> tuple[str, bytes]:
    """Gera, assina e **valida** no `nfgas_v1.00.xsd`. Fora do leiaute é `ErroNFGas`."""
    chave, raiz = gerar(
        emitente,
        documento,
        identificacao,
        totais,
        cuf=cuf,
        sign=sign_do_certificado(identificacao, certificado),
    )
    return chave, assinar_e_validar(PERFIL, raiz, certificado)


__all__ = ["gerar", "gerar_assinado"]
