"""Monta o XML da NF-e 4.00 na ordem exata do leiaute."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from decimal import Decimal

from lxml import etree

from app.core.ambiente import ambiente_fiscal
from app.core.fiscal import FUSO_BRASILIA, dh_emi
from app.db.models.enums import AmbienteFiscal
from app.nfe import leiaute, reforma
from app.nfe.base import (
    NS_NFE,
    VERSAO,
    ConteudoPronto,
    Destinatario,
    Emitente,
    ErroDeNFe,
    NotaFiscal,
    PisCofins,
    _chave_de_acesso,
    _t,
    digito_verificador,
    sortear_cnf,
)
from app.nfe.qrcode import (
    montar_offline_v3,
    montar_online_v2,
    montar_online_v3,
    montar_payload_offline_v3,
)
from app.nfe.validacao import ErroValidacaoNFe
from app.rtc.nfe import ContextoNfe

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


def gerar_nfe(nota: NotaFiscal, *, assinar_qrcode: Callable[[str], str] | None = None) -> bytes:
    """Devolve a NF-e **sem assinatura**, pronta para assinar.

    `assinar_qrcode` assina o conteúdo do QR Code da NFC-e off-line (parâmetros 1 a 7) com o certificado do
    emitente; quem tem o certificado o passa (`app.nfe.assinatura.gerar_e_assinar_nfe`). NFC-e off-line sem ele é
    recusada: a assinatura nunca vem de fora.
    """
    nota.validar()

    emissao = nota.dh_emissao or datetime.now(UTC)
    emissao_fiscal = emissao.astimezone(FUSO_BRASILIA) if emissao.tzinfo is not None else emissao
    cnf = nota.codigo_numerico or sortear_cnf(nota.numero)
    chave43 = _chave_de_acesso(nota, cnf)
    chave = chave43 + digito_verificador(chave43)

    raiz = etree.Element(f"{NS}NFe", nsmap={None: NS_NFE})
    if nota.conteudo is not None:
        total_nf = _infnfe_pronto(raiz, nota, nota.conteudo, chave=chave, cnf=cnf, emissao=emissao)
        _suplemento(
            raiz,
            nota,
            chave=chave,
            total_nf=total_nf,
            dia=emissao_fiscal.day,
            assinar_qrcode=assinar_qrcode,
        )
        return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)
    destinatario = nota.destinatario
    reforma.conferir(
        [(n, i.reforma, i.ncm) for n, i in enumerate(nota.itens, start=1) if i.reforma is not None],
        ContextoNfe(
            modelo=nota.modelo,
            crt=nota.emitente.crt,
            fin_nfe=nota.finalidade or "",
            emissao=emissao_fiscal.date(),
            homologacao=ambiente_fiscal(nota.ambiente) is AmbienteFiscal.HOMOLOGACAO,
            cmun_emit=nota.emitente.codigo_municipio,
            cmun_dest=(destinatario.codigo_municipio or None) if destinatario is not None else None,
            isuf_emit=nota.emitente.inscricao_suframa,
            tp_regime=nota.emitente.tp_regime_ibscbs,
        ),
    )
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
    _sub(ide, "tpNF", nota.tipo_operacao)
    _sub(ide, "idDest", _id_dest(nota))
    _sub(ide, "cMunFG", nota.emitente.codigo_municipio)
    _sub(ide, "tpImp", "4" if nota.modelo == "65" else "1")
    _sub(ide, "tpEmis", nota.tipo_emissao)
    _sub(ide, "cDV", chave[-1])
    _sub(ide, "tpAmb", nota.ambiente)
    _sub(ide, "finNFe", nota.finalidade)
    _sub(ide, "indFinal", nota.consumidor_final)
    _sub(ide, "indPres", nota.presenca)
    _sub(ide, "procEmi", "0")
    _sub(ide, "verProc", "notasbr-1.0")
    if nota.dh_contingencia is not None:
        # Ordem do XSD: `dhCont` e `xJust` logo depois de `verProc` (e antes de `NFref`).
        _sub(ide, "dhCont", dh_emi(nota.dh_contingencia))
        _sub(ide, "xJust", (nota.justificativa_contingencia or "").strip())

    emit = _sub(inf, "emit", None)
    if nota.emitente.cpf is not None:
        _sub(emit, "CPF", nota.emitente.cpf)
    else:
        _sub(emit, "CNPJ", nota.emitente.cnpj)
    _sub(emit, "xNome", nota.emitente.nome)
    _endereco(emit, "enderEmit", nota.emitente)
    _sub(emit, "IE", nota.emitente.ie)
    _sub(emit, "CRT", nota.emitente.crt)
    if nota.emitente.tp_regime_ibscbs is not None:
        _sub(emit, "tpRegimeIBSCBS", nota.emitente.tp_regime_ibscbs)
    if nota.emitente.inscricao_suframa is not None:
        _sub(emit, "ISUFEmit", nota.emitente.inscricao_suframa)

    if destinatario is not None:
        leiaute.montar(inf, leiaute.elemento("dest"), dados_destinatario(destinatario), ns=NS)

    total_bruto = Decimal("0")
    total_icms = Decimal("0")
    total_frete = Decimal("0")
    total_seguro = Decimal("0")
    total_outras = Decimal("0")
    tributos_reforma: list[reforma.TributoReforma] = []
    total_desconto = Decimal("0")
    total_bc_icms = Decimal("0")
    total_contribuicao = {"PIS": Decimal("0"), "COFINS": Decimal("0")}
    bases_contribuicao = nota.bases_das_contribuicoes()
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
        # Ordem do XSD 4.00, depois de `vUnTrib`. São `TDec_1302Opc`: zero fica de fora.
        for tag, valor in (
            ("vFrete", item.frete),
            ("vSeg", item.seguro),
            ("vDesc", item.desconto),
            ("vOutro", item.outras_despesas),
        ):
            if valor:
                _sub(prod, tag, _t(valor))
        _sub(prod, "indTot", "1")
        total_bruto += item.valor_total
        total_desconto += item.desconto
        total_frete += item.frete
        total_seguro += item.seguro
        total_outras += item.outras_despesas

        imposto = _sub(det, "imposto", None)
        icms = _sub(imposto, "ICMS", None)
        situacao = _sub(icms, "ICMS00" if item.cst == "00" else f"ICMSSN{item.cst}", None)
        _sub(situacao, "orig", item.origem)
        if item.cst == "00":
            assert item.aliquota_icms is not None and item.valor_icms is not None  # validar()
            _sub(situacao, "CST", "00")
            _sub(situacao, "modBC", "3")
            base_icms = item.base_icms(nota.modalidade_frete)
            _sub(situacao, "vBC", _t(base_icms))
            _sub(situacao, "pICMS", _t(item.aliquota_icms))
            _sub(situacao, "vICMS", _t(item.valor_icms))
            total_bc_icms += base_icms
            total_icms += item.valor_icms
        else:
            # CSOSN (Simples): sem grupo de base/alíquota, que não existe no leiaute.
            _sub(situacao, "CSOSN", item.cst)
        for sigla, contribuicao in (("PIS", item.pis), ("COFINS", item.cofins)):
            assert contribuicao is not None  # `NotaFiscal.validar`
            total_contribuicao[sigla] += _contribuicao(
                imposto, sigla, contribuicao, bases_contribuicao[numero - 1]
            )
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
    _sub(icms_tot, "vFrete", _t(total_frete))
    _sub(icms_tot, "vSeg", _t(total_seguro))
    _sub(icms_tot, "vDesc", _t(total_desconto))
    _sub(icms_tot, "vII", _t(Decimal("0")))
    _sub(icms_tot, "vIPI", _t(Decimal("0")))
    _sub(icms_tot, "vIPIDevol", _t(Decimal("0")))
    _sub(icms_tot, "vPIS", _t(total_contribuicao["PIS"]))
    _sub(icms_tot, "vCOFINS", _t(total_contribuicao["COFINS"]))
    _sub(icms_tot, "vOutro", _t(total_outras))
    # `vNF = vProd - vDesc + vFrete + vSeg + vOutro` (leiaute 4.00). Fechar diferente aqui faria a
    # SEFAZ rejeitar por total divergente — e o erro só apareceria depois do envio.
    total_nf = total_bruto - total_desconto + total_frete + total_seguro + total_outras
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
    _sub(det_pag, "tPag", nota.forma_pagamento)
    _sub(det_pag, "vPag", _t(total_nf))
    if nota.informacoes_adicionais:
        # UM `infAdic` com `infCpl` dentro. Antes criava dois: um vazio e outro com o
        # texto, e o XSD (maxOccurs=1) recusava toda NF-e com informação adicional.
        inf_adic = _sub(inf, "infAdic", None)
        _sub(inf_adic, "infCpl", nota.informacoes_adicionais)
    if nota.responsavel_tecnico is not None:
        # Depois de `infAdic` no XSD (`exporta`, `compra` e `cana` ficam no meio e este caminho não os monta).
        leiaute.montar(
            inf, leiaute.elemento("infRespTec"), nota.responsavel_tecnico.grupo(chave), ns=NS
        )

    _suplemento(
        raiz,
        nota,
        chave=chave,
        total_nf=total_nf,
        dia=emissao_fiscal.day,
        assinar_qrcode=assinar_qrcode,
    )
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


def _contribuicao(
    imposto: etree._Element, sigla: str, declarada: PisCofins, base: Decimal
) -> Decimal:
    """Grupo `PIS` ou `COFINS` do item, pelo CST declarado; devolve o valor, que entra no total."""
    tributada = declarada.aliquota is not None and declarada.valor is not None
    nome = "NT" if not tributada else "Aliq" if declarada.cst in ("01", "02") else "Outr"
    grupo = _sub(_sub(imposto, sigla, None), f"{sigla}{nome}", None)
    _sub(grupo, "CST", declarada.cst)
    if declarada.aliquota is None or declarada.valor is None:
        return Decimal("0")
    _sub(grupo, "vBC", _t(base))
    _sub(grupo, f"p{sigla}", _t(declarada.aliquota, 4))
    _sub(grupo, f"v{sigla}", _t(declarada.valor))
    return declarada.valor


def _id_dest(nota: NotaFiscal) -> str:
    """`idDest` do contrato v1: 1 quando a UF do destinatário é a do emitente (ou não há destinatário)."""
    if nota.destinatario is None or nota.destinatario.uf == nota.emitente.uf:
        return "1"
    return "2"


def dados_destinatario(destinatario: Destinatario) -> dict[str, object]:
    """Grupo `dest` em árvore de tags — **o único lugar** que decide o que entra.

    Campo opcional vazio é ausência, não texto vazio: `xNome` (opcional no XSD; a NFC-e aceita consumidor só
    com CPF/CNPJ ou `idEstrangeiro`) e cada campo do endereço só entram com valor. O endereço entra quando
    algum campo dele foi informado, e os obrigatórios que faltarem aparecem na conferência do XSD.
    """
    dados: dict[str, object] = {}
    if destinatario.id_estrangeiro is not None:
        dados["idEstrangeiro"] = destinatario.id_estrangeiro
    else:
        dados["CNPJ" if len(destinatario.documento) == 14 else "CPF"] = destinatario.documento
    if destinatario.nome:
        dados["xNome"] = destinatario.nome
    endereco = {
        tag: valor
        for tag, valor in (
            ("xLgr", destinatario.logradouro),
            ("nro", destinatario.numero),
            ("xCpl", destinatario.complemento),
            ("xBairro", destinatario.bairro),
            ("cMun", destinatario.codigo_municipio),
            ("xMun", destinatario.municipio),
            ("UF", destinatario.uf),
            ("CEP", destinatario.cep),
            ("cPais", destinatario.codigo_pais),
            ("xPais", destinatario.pais),
            ("fone", destinatario.fone),
        )
        if valor
    }
    if endereco:
        dados["enderDest"] = endereco
    dados["indIEDest"] = destinatario.ind_ie_dest
    for tag, valor in (
        ("IE", destinatario.ie),
        ("ISUF", destinatario.suframa),
        ("IM", destinatario.inscricao_municipal),
        ("email", destinatario.email),
        ("cCIBObra", destinatario.cib_obra),
        ("gIdentificacaoAdicional", destinatario.identificacao_adicional),
    ):
        if valor:
            dados[tag] = valor
    return dados


def dados_emitente(emitente: Emitente, complemento: Mapping[str, object]) -> dict[str, object]:
    """Grupo `emit` do contrato v2 em árvore de tags: o emitente e o que `ConteudoPronto.emit` acrescenta."""
    endereco = complemento.get("enderEmit", {})
    assert isinstance(endereco, Mapping)
    dados: dict[str, object] = {
        **({"CPF": emitente.cpf} if emitente.cpf is not None else {"CNPJ": emitente.cnpj}),
        "xNome": emitente.nome,
        "IE": emitente.ie,
        "CRT": emitente.crt,
        **complemento,
        "enderEmit": {
            "xLgr": emitente.logradouro,
            "nro": emitente.numero,
            "xBairro": emitente.bairro,
            "cMun": emitente.codigo_municipio,
            "xMun": emitente.municipio,
            "UF": emitente.uf,
            "CEP": emitente.cep,
            **endereco,
        },
    }
    if emitente.tp_regime_ibscbs is not None:
        dados["tpRegimeIBSCBS"] = emitente.tp_regime_ibscbs
    if emitente.inscricao_suframa is not None:
        dados["ISUFEmit"] = emitente.inscricao_suframa
    return dados


def _suplemento(
    raiz: etree._Element,
    nota: NotaFiscal,
    *,
    chave: str,
    total_nf: Decimal,
    dia: int,
    assinar_qrcode: Callable[[str], str] | None,
) -> None:
    """`infNFeSupl` (QR Code v3 ou v2 e URL de consulta) da NFC-e e da NF-e com `tpImp` 6."""
    if nota.com_qrcode:
        supl = _sub(raiz, "infNFeSupl", None)
        if nota.versao_qrcode == "2":
            # QR Code v2: só na emissão normal, com o CSC aberto do cofre (`app.nfe.qrcode_uf`, `app.nfe.csc`).
            if nota.csc is None or nota.tipo_emissao != "1":
                raise ErroDeNFe("QR Code v2 só na NFC-e de emissão normal e com o CSC do cofre")
            qr_code = montar_online_v2(
                chave=chave,
                ambiente=nota.ambiente,
                id_csc=nota.csc.id_token,
                csc=nota.csc.valor,
                url_base=nota.url_qrcode or "",
            )
        elif nota.tipo_emissao == "9":
            if assinar_qrcode is None:
                raise ErroDeNFe(
                    "NFC-e off-line exige o certificado do emitente para assinar o QR Code"
                )
            tipo = _tipo_documento(nota.destinatario)
            documento = nota.destinatario.documento if nota.destinatario else ""
            conteudo = montar_payload_offline_v3(
                chave=chave,
                ambiente=nota.ambiente,
                dia_emissao=dia,
                valor_total=total_nf,
                tipo_destinatario=tipo,
                destinatario=documento,
            )
            qr_code = montar_offline_v3(
                chave=chave,
                ambiente=nota.ambiente,
                dia_emissao=dia,
                valor_total=total_nf,
                tipo_destinatario=tipo,
                destinatario=documento,
                assinatura=assinar_qrcode(conteudo),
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


def _tipo_documento(destinatario: Destinatario | None) -> str:
    """6º parâmetro do QR Code off-line v3: 1=CNPJ, 2=CPF, vazio sem destinatário (DANFE NFC-e v6.0 §4.4.2, Tabela 7)."""
    if destinatario is None:
        return ""
    return "2" if len(destinatario.documento) == 11 else "1"


def _infnfe_pronto(
    raiz: etree._Element,
    nota: NotaFiscal,
    conteudo: ConteudoPronto,
    *,
    chave: str,
    cnf: str,
    emissao: datetime,
) -> Decimal:
    """`infNFe` do contrato v2 inteiro pelo montador do XSD (`app.nfe.leiaute`); devolve o `vNF`.

    Nada é calculado aqui: tributos e totais chegam prontos em `conteudo`. O que o gerador decide é só o
    que já decidia no contrato v1 (chave, `cNF`, `tpImp`, `procEmi`, `verProc`).
    """
    ide: dict[str, object] = {
        "cUF": _codigo(nota.emitente.uf),
        "cNF": cnf,
        "natOp": nota.natureza_operacao,
        "mod": nota.modelo,
        "serie": str(nota.serie),
        "nNF": str(nota.numero),
        "dhEmi": dh_emi(emissao),
        "cMunFG": nota.emitente.codigo_municipio,
        "tpImp": "4" if nota.modelo == "65" else "1",
        "tpEmis": nota.tipo_emissao,
        "cDV": chave[-1],
        "tpAmb": nota.ambiente,
        "procEmi": "0",
        "verProc": "notasbr-1.0",
        "idDest": _id_dest(nota),
        **conteudo.ide,
    }
    if nota.dh_contingencia is not None:
        ide["dhCont"] = dh_emi(nota.dh_contingencia)
        ide["xJust"] = (nota.justificativa_contingencia or "").strip()
    dados: dict[str, object] = {
        "@versao": VERSAO,
        "@Id": f"NFe{chave}",
        "ide": ide,
        "emit": dados_emitente(nota.emitente, conteudo.emit),
        "det": [{"@nItem": str(n), **det} for n, det in enumerate(conteudo.det, start=1)],
        "total": conteudo.total,
        "transp": conteudo.transp,
    }
    if conteudo.destinatario is not None:
        dados["dest"] = dados_destinatario(conteudo.destinatario)
    icms_tot = conteudo.total["ICMSTot"]
    assert isinstance(icms_tot, dict)  # montado por app.nfe.totais
    total_nf = icms_tot["vNF"]
    assert isinstance(total_nf, Decimal)
    dados["pag"] = conteudo.pag
    if conteudo.autXML:
        dados["autXML"] = list(conteudo.autXML)
    for tag in ("entrega", "infIntermed", "cobr", "gPgtoVinc", "infAdic", "compra", "agropecuario"):
        grupo = getattr(conteudo, tag)
        if grupo is not None:
            dados[tag] = grupo
    if nota.informacoes_adicionais:
        dados["infAdic"] = {**(conteudo.infAdic or {}), "infCpl": nota.informacoes_adicionais}
    if nota.responsavel_tecnico is not None:
        dados["infRespTec"] = nota.responsavel_tecnico.grupo(chave)
    alvo = leiaute.elemento("")
    divergencias = leiaute.conferir(alvo, dados)
    if divergencias:
        primeiras = "; ".join(f"{d.caminho}: {d.detalhe}" for d in divergencias[:5])
        raise ErroValidacaoNFe(f"conteúdo fora do leiaute 4.00: {primeiras}")
    leiaute.montar(raiz, alvo, dados, ns=NS)
    return total_nf


def _codigo(uf: str) -> str:
    from app.nfe.base import _codigo_uf

    return _codigo_uf(uf)
