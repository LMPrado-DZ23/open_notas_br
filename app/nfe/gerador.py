"""Monta o XML da NF-e 4.00 na ordem exata do leiaute."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from lxml import etree

from app.core.fiscal import FUSO_BRASILIA, dh_emi
from app.nfe import reforma
from app.nfe.base import (
    NS_NFE,
    VERSAO,
    NotaFiscal,
    _chave_de_acesso,
    _t,
    digito_verificador,
)
from app.nfe.qrcode import montar_offline_v3, montar_online_v3

NS = f"{{{NS_NFE}}}"


def _sub(pai: etree._Element, tag: str, valor: object | None) -> etree._Element:
    elemento = etree.SubElement(pai, f"{NS}{tag}")
    if valor is not None:
        elemento.text = str(valor)
    return elemento


def _endereco(pai: etree._Element, tag: str, dados) -> None:
    ender = _sub(pai, tag, None)
    _sub(ender, "xLgr", dados.logradouro)
    _sub(ender, "nro", dados.numero)
    _sub(ender, "xBairro", dados.bairro)
    _sub(ender, "cMun", dados.codigo_municipio)
    _sub(ender, "xMun", dados.municipio)
    _sub(ender, "UF", dados.uf)
    _sub(ender, "CEP", dados.cep)


def gerar_nfe(nota: NotaFiscal) -> bytes:
    """Devolve a NF-e **sem assinatura**, pronta para assinar."""
    nota.validar()

    emissao = nota.dh_emissao or datetime.now(UTC)
    emissao_fiscal = emissao.astimezone(FUSO_BRASILIA) if emissao.tzinfo is not None else emissao
    cnf = f"{nota.numero % 100000000:08d}"
    chave43 = _chave_de_acesso(nota, cnf)
    chave = chave43 + digito_verificador(chave43)

    raiz = etree.Element(f"{NS}NFe", nsmap={None: NS_NFE})
    inf = _sub(raiz, "infNFe", None)
    inf.set("versao", VERSAO)
    inf.set("Id", f"NFe{chave}")

    ide = _sub(inf, "ide", None)
    _sub(ide, "cUF", _codigo(nota.emitente.uf))
    _sub(ide, "cNF", cnf)
    _sub(ide, "natOp", nota.natureza_operacao)
    _sub(ide, "mod", nota.modelo)
    _sub(ide, "serie", nota.serie)
    _sub(ide, "nNF", nota.numero)
    _sub(ide, "dhEmi", dh_emi(emissao))
    _sub(ide, "tpNF", "1")
    _sub(ide, "idDest", "1" if nota.destinatario.uf == nota.emitente.uf else "2")
    _sub(ide, "cMunFG", nota.emitente.codigo_municipio)
    _sub(ide, "tpImp", "4" if nota.modelo == "65" else "1")
    _sub(ide, "tpEmis", nota.tipo_emissao)
    _sub(ide, "cDV", chave[-1])
    _sub(ide, "tpAmb", nota.ambiente)
    _sub(ide, "finNFe", "1")
    _sub(ide, "indFinal", "1")
    _sub(ide, "indPres", "1")
    _sub(ide, "procEmi", "0")
    _sub(ide, "verProc", "notasbr-1.0")

    emit = _sub(inf, "emit", None)
    _sub(emit, "CNPJ", nota.emitente.cnpj)
    _sub(emit, "xNome", nota.emitente.nome)
    _endereco(emit, "enderEmit", nota.emitente)
    _sub(emit, "IE", nota.emitente.ie)
    _sub(emit, "CRT", nota.emitente.crt)

    dest = _sub(inf, "dest", None)
    tag_doc = "CNPJ" if len(nota.destinatario.documento) == 14 else "CPF"
    _sub(dest, tag_doc, nota.destinatario.documento)
    _sub(dest, "xNome", nota.destinatario.nome)
    _endereco(dest, "enderDest", nota.destinatario)
    _sub(dest, "indIEDest", "1" if nota.destinatario.ie else "9")
    if nota.destinatario.ie:
        _sub(dest, "IE", nota.destinatario.ie)
    if nota.destinatario.email:
        _sub(dest, "email", nota.destinatario.email)

    total_bruto = Decimal("0")
    total_icms = Decimal("0")
    tributos_reforma: list[reforma.TributoReforma] = []
    total_desconto = Decimal("0")
    total_bc_icms = Decimal("0")
    total_pis = Decimal("0")
    total_cofins = Decimal("0")
    for numero, item in enumerate(nota.itens, start=1):
        det = _sub(inf, "det", None)
        det.set("nItem", str(numero))
        prod = _sub(det, "prod", None)
        _sub(prod, "cProd", item.codigo)
        _sub(prod, "cEAN", "SEM GTIN")
        _sub(prod, "xProd", item.descricao)
        _sub(prod, "NCM", item.ncm)
        _sub(prod, "CFOP", item.cfop)
        _sub(prod, "uCom", item.unidade)
        _sub(prod, "qCom", _t(item.quantidade, 4))
        _sub(prod, "vUnCom", _t(item.valor_unitario, 10))
        _sub(prod, "vProd", _t(item.valor_total))
        _sub(prod, "cEANTrib", "SEM GTIN")
        _sub(prod, "uTrib", item.unidade)
        _sub(prod, "qTrib", _t(item.quantidade, 4))
        _sub(prod, "vUnTrib", _t(item.valor_unitario, 10))
        if item.desconto:
            # Ordem do XSD 4.00: `vDesc` vem depois de `vUnTrib` (e de `vFrete`/`vSeg`), não de `vProd`.
            # Na posição antiga, toda NF-e com desconto era recusada pelo schema.
            _sub(prod, "vDesc", _t(item.desconto))
        _sub(prod, "indTot", "1")
        total_bruto += item.valor_total
        total_desconto += item.desconto
        total_icms += item.valor_icms
        _ = tributos_reforma

        imposto = _sub(det, "imposto", None)
        if item.tributos is not None:
            # Contrato v2: grupos prontos, escritos como vieram (ONB-010). Base do ICMS entra no total.
            _tributos_prontos(imposto, item.tributos)
            total_bc_icms += item.tributos.icms_v_bc or Decimal("0")
            # `valor_icms` do item v2 é zero (o valor vive em `tributos`): somar só o pronto.
            total_icms += item.tributos.icms_v or Decimal("0")
            total_pis += item.tributos.pis_v or Decimal("0")
            total_cofins += item.tributos.cofins_v or Decimal("0")
            continue
        icms = _sub(imposto, "ICMS", None)
        grupo = (
            f"ICMS{item.icms_situacao}"
            if item.icms_situacao == "00"
            else f"ICMSSN{item.icms_situacao}"
        )
        situacao = _sub(icms, grupo, None)
        _sub(situacao, "orig", "0")
        if item.icms_situacao == "00":
            _sub(situacao, "CST", "00")
            _sub(situacao, "modBC", "3")
            _sub(situacao, "vBC", _t(item.valor_total))
            _sub(situacao, "pICMS", _t(item.aliquota_icms))
            _sub(situacao, "vICMS", _t(item.valor_icms))
        else:
            # CSOSN (Simples): sem grupo de base/alíquota, que não existe no leiaute.
            _sub(situacao, "CSOSN", item.icms_situacao)
        pis = _sub(imposto, "PIS", None)
        pis_aliq = _sub(pis, "PISAliq", None)
        _sub(pis_aliq, "CST", "01")
        _sub(pis_aliq, "vBC", _t(item.valor_total))
        _sub(pis_aliq, "pPIS", _t(Decimal("0")))
        _sub(pis_aliq, "vPIS", _t(Decimal("0")))
        if item.reforma is not None:
            # Ordem do XSD: `IBSCBS` vem depois de `IS` dentro de `imposto`.
            reforma.montar_grupo(imposto, item.reforma, ns=NS)
            tributos_reforma.append(item.reforma)

    total = _sub(inf, "total", None)
    icms_tot = _sub(total, "ICMSTot", None)
    _sub(icms_tot, "vBC", _t(total_bc_icms))
    _sub(icms_tot, "vICMS", _t(total_icms))
    _sub(icms_tot, "vICMSDeson", _t(Decimal("0")))
    _sub(icms_tot, "vFCP", _t(Decimal("0")))
    _sub(icms_tot, "vBCST", _t(Decimal("0")))
    _sub(icms_tot, "vST", _t(Decimal("0")))
    _sub(icms_tot, "vFCPST", _t(Decimal("0")))
    _sub(icms_tot, "vFCPSTRet", _t(Decimal("0")))
    _sub(icms_tot, "vProd", _t(total_bruto))
    _sub(icms_tot, "vFrete", _t(nota.valor_frete))
    _sub(icms_tot, "vSeg", _t(nota.valor_seguro))
    _sub(icms_tot, "vDesc", _t(total_desconto))
    _sub(icms_tot, "vII", _t(Decimal("0")))
    _sub(icms_tot, "vIPI", _t(Decimal("0")))
    _sub(icms_tot, "vIPIDevol", _t(Decimal("0")))
    _sub(icms_tot, "vPIS", _t(total_pis))
    _sub(icms_tot, "vCOFINS", _t(total_cofins))
    _sub(icms_tot, "vOutro", _t(nota.outras_despesas))
    # `vNF = vProd - vDesc + vFrete + vSeg + vOutro` (leiaute 4.00). Fechar diferente aqui faria a
    # SEFAZ rejeitar por total divergente — e o erro só apareceria depois do envio.
    total_nf = (
        total_bruto - total_desconto + nota.valor_frete + nota.valor_seguro + nota.outras_despesas
    )
    _sub(icms_tot, "vNF", _t(total_nf))
    reforma.montar_total(total, tributos_reforma, ns=NS)

    transp = _sub(inf, "transp", None)
    _sub(transp, "modFrete", nota.modalidade_frete)
    if nota.cnpj_transportadora:
        transportadora = _sub(transp, "transporta", None)
        _sub(transportadora, "CNPJ", nota.cnpj_transportadora)
        if nota.nome_transportadora:
            _sub(transportadora, "xNome", nota.nome_transportadora)

    pag = _sub(inf, "pag", None)
    det_pag = _sub(pag, "detPag", None)
    _sub(det_pag, "tPag", "01")
    _sub(det_pag, "vPag", _t(total_nf))
    if nota.informacoes_adicionais:
        # UM `infAdic` com `infCpl` dentro. Antes criava dois: um vazio e outro com o
        # texto, e o XSD (maxOccurs=1) recusava toda NF-e com informação adicional.
        inf_adic = _sub(inf, "infAdic", None)
        _sub(inf_adic, "infCpl", nota.informacoes_adicionais)

    if nota.modelo == "65":
        supl = _sub(raiz, "infNFeSupl", None)
        if nota.tipo_emissao == "9":
            qr_code = montar_offline_v3(
                chave=chave,
                ambiente=nota.ambiente,
                dia_emissao=emissao_fiscal.day,
                valor_total=total_nf,
                tipo_destinatario="1" if len(nota.destinatario.documento) == 11 else "2",
                destinatario=nota.destinatario.documento,
                assinatura=nota.assinatura_qrcode or "",
                url_base=nota.url_qrcode or "",
            )
        else:
            qr_code = montar_online_v3(
                chave=chave,
                ambiente=nota.ambiente,
                url_base=nota.url_qrcode or "",
            )
        _sub(supl, "qrCode", qr_code)
        _sub(supl, "urlChave", nota.url_consulta)

    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


#: CST de PIS/COFINS por grupo do leiaute 4.00 (MOC 7.0, Anexo I: PISAliq, PISNT, PISOutr).
CST_PIS_ALIQ = frozenset({"01", "02"})
CST_PIS_NT = frozenset({"04", "05", "06", "07", "08", "09"})
CST_PIS_OUTR = frozenset(
    {
        "49",
        "50",
        "51",
        "52",
        "53",
        "54",
        "55",
        "56",
        "60",
        "61",
        "62",
        "63",
        "64",
        "65",
        "66",
        "67",
        "70",
        "71",
        "72",
        "73",
        "74",
        "75",
        "98",
        "99",
    }
)
#: CST do ICMS que a P0 do contrato v2 monta; CSOSN idem. O resto é recusado antes, no pedido.
CST_ICMS_SUPORTADOS = frozenset({"00", "20", "40", "41", "50"})
CSOSN_SUPORTADOS = frozenset({"102", "103", "300", "400"})


def _contribuicao(imposto: etree._Element, nome: str, cst: str, v_bc, p, v) -> None:
    """PIS ou COFINS: o grupo sai do CST; nenhum valor é calculado aqui."""
    raiz = _sub(imposto, nome, None)
    if cst in CST_PIS_NT:
        _sub(_sub(raiz, f"{nome}NT", None), "CST", cst)
        return
    grupo = _sub(raiz, f"{nome}Aliq" if cst in CST_PIS_ALIQ else f"{nome}Outr", None)
    _sub(grupo, "CST", cst)
    _sub(grupo, "vBC", _t(v_bc))
    _sub(grupo, f"p{nome}", _t(p, 4))
    _sub(grupo, f"v{nome}", _t(v))


def _tributos_prontos(imposto: etree._Element, trib) -> None:
    """ICMS, PIS e COFINS do contrato v2, na ordem do XSD (`ICMS`, `PIS`, `COFINS`)."""
    icms = _sub(imposto, "ICMS", None)
    if trib.icms_csosn is not None:
        grupo = _sub(icms, "ICMSSN102", None)
        _sub(grupo, "orig", trib.icms_orig)
        _sub(grupo, "CSOSN", trib.icms_csosn)
    elif trib.icms_cst in {"40", "41", "50"}:
        grupo = _sub(icms, "ICMS40", None)
        _sub(grupo, "orig", trib.icms_orig)
        _sub(grupo, "CST", trib.icms_cst)
    else:
        grupo = _sub(icms, f"ICMS{trib.icms_cst}", None)
        _sub(grupo, "orig", trib.icms_orig)
        _sub(grupo, "CST", trib.icms_cst)
        _sub(grupo, "modBC", trib.icms_mod_bc)
        if trib.icms_cst == "20":
            _sub(grupo, "pRedBC", _t(trib.icms_p_red_bc, 4))
        _sub(grupo, "vBC", _t(trib.icms_v_bc))
        _sub(grupo, "pICMS", _t(trib.icms_p, 4))
        _sub(grupo, "vICMS", _t(trib.icms_v))
    _contribuicao(imposto, "PIS", trib.pis_cst, trib.pis_v_bc, trib.pis_p, trib.pis_v)
    _contribuicao(
        imposto, "COFINS", trib.cofins_cst, trib.cofins_v_bc, trib.cofins_p, trib.cofins_v
    )


def _codigo(uf: str) -> str:
    from app.nfe.base import _codigo_uf

    return _codigo_uf(uf)
