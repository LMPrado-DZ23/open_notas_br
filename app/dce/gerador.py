"""Gerador do XML da DC-e 1.00, na ordem do `dceTiposBasico_v1.00.xsd`, assinado e validado.

O pedido já chega conferido (`app.dce.pedido.conferir`): aqui só se monta o que veio, com a unidade do leiaute
(centavos viram reais com duas casas; quantidade com quatro).

**Chave de acesso** (Visão Geral §2.2.4, corrigida pela NT 2024.001 §3.1): cUF(2) AAMM(4) CNPJ(14) mod(2) serie(3)
nDC(9) tpEmis(1) tpEmit(1) nSiteAutoriz(1) cDC(6) DV(1). O CNPJ é **o de quem assina**: do marketplace, da
transportadora, ou do usuário emitente na emissão própria. O DV é o módulo 11 do §2.2.4.1 (`notasbr.chave`).
`nSiteAutoriz` é 0: a página oficial publica um único endereço por ambiente (Anexo I, B08b). O `cDC` é aleatório,
nunca uma repetição de um dígito nem igual ao `nDC` (B03-10, rejeição 897).

**Assinatura** (Visão Geral §4.2.4): RSA-SHA1, C14N, enveloped, só o certificado folha, sobre `infDCe`
(`Id="DCe" + chave`), a mesma da NF-e (`app.nfe.assinatura.assinar_nfe`). `infSolicDCe` e `infDCeSupl` ficam fora da
assinatura e antes dela (`TDCe`). O QR Code vai em **CDATA** depois de assinar (ZX02-10, rejeição 813): o texto fica
fora do trecho assinado, e o CDATA não sobrevive ao reparse da assinatura.

**Contingência off-line** (`tpEmis` 2, Visão Geral §7.1; ADR 0030, item 4.2): o QR Code ganha o `sign` (RSA-SHA1 da
chave em Base64, Anexo II §3.2.2) com o certificado que assina a DC-e.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from lxml import etree

from app.core.ambiente import tp_amb
from app.core.fiscal import dh_emi
from app.core.xml_seguro import parser_endurecido
from app.danfse.localidades import municipio
from app.db.models.enums import AmbienteFiscal
from app.dce import MODELO, NS, REGRA_XSD, VERSAO, ErroDCe, servicos, xsd
from app.dce.pedido import (
    UF_EXTERIOR,
    DocumentoDCeIn,
    EmissorDCeIn,
    EnderecoDestDCeIn,
    EnderecoEmitDCeIn,
    ObsDCeIn,
    cnpj_assinante,
    identificador,
)
from notasbr.cadastros import forma_cnpj
from notasbr.chave import montar_chave as montar_chave_comum

VERSAO_PROCESSO = "open-notas-br"
TP_EMIS_NORMAL = "1"
TP_EMIS_OFFLINE = "2"
SITE_UNICO = "0"
SERIE_MAXIMA = 909
NUMERO_MAXIMO = 999_999_999
REGRA_CHAVE = "Manual DC-e, Visão Geral §2.2.4 e NT 2024.001 §3.1 (chave de acesso)"
#: Anexo I, E04-20 (rejeição 598): em homologação o nome do destinatário é esta literal.
NOME_HOMOLOGACAO = "DCE EMITIDA EM AMBIENTE DE HOMOLOGACAO"
PAIS_BRASIL = ("1058", "BRASIL")
MUNICIPIO_EXTERIOR = "EXTERIOR"
#: Anexo I, grupo ZA: "Deverá conter o texto fixo" (ZA02 e ZA03), transcrito sem alteração (inclusive o "de
#: iniciem" do original). `tests/test_dce_fontes.py` confere contra o texto do PDF.
X_OBS1 = (
    "É contribuinte de ICMS qualquer pessoa física ou jurídica, que realize, com habitualidade ou em volume que "
    "caracterize intuito comercial, operações de circulação de mercadoria ou prestações de serviços de transportes "
    "interestadual e intermunicipal e de comunicação, ainda que as operações e prestações de iniciem no exterior "
    "(Lei Complementar nº 87/96, Art. 4º)"
)
X_OBS2 = (
    "Constitui crime contra a ordem tributária suprimir ou reduzir tributo, ou contribuição social e qualquer "
    "acessório: quando negar ou deixar de fornecer, quando obrigatório, nota fiscal ou documento equivalente, "
    "relativa a venda de mercadoria ou prestação de serviço, efetivamente realizada ou fornece-la em desacordo com a "
    "legislação. Sob pena de reclusão de 2 (dois) e 5 (cinco) anos, e multa (Lei 8.137/90, Art 1ª, V)"
)
#: B03-10: códigos numéricos recusados (repetição de um dígito).
CDC_PROIBIDOS = frozenset(str(d) * 6 for d in range(10))


@dataclass(frozen=True, slots=True)
class Identificacao:
    """O que o emissor decide (ONB-023): número reservado, série, cDC, ambiente, data e forma de emissão."""

    serie: int
    numero: int
    cdc: str
    ambiente: str
    dh_emissao: datetime
    tp_emis: str = TP_EMIS_NORMAL


def cdc_aleatorio(numero: int, *, sortear: Callable[[int], int] = secrets.randbelow) -> str:
    """Código numérico da chave (6 dígitos), fora da B03-10. Não é segredo: só evita chave previsível."""
    while True:
        cdc = f"{sortear(1_000_000):06d}"
        if cdc not in CDC_PROIBIDOS and int(cdc) != numero:
            return cdc


def montar_chave(
    *,
    cuf: str,
    dh_emissao: datetime,
    cnpj: str,
    serie: int,
    numero: int,
    tp_emis: str,
    tp_emit: str,
    cdc: str,
) -> str:
    """Chave do §2.2.4; campo fora da largura (número além de 999.999.999, série além de 909) é recusado."""
    if not (
        len(cuf) == 2
        and forma_cnpj(cnpj)
        and 0 <= serie <= SERIE_MAXIMA
        and 1 <= numero <= NUMERO_MAXIMO
        and tp_emis in (TP_EMIS_NORMAL, TP_EMIS_OFFLINE)
        and len(tp_emit) == 1
        and len(cdc) == 6
    ):
        raise ErroDCe(
            f"campo da chave de acesso fora da largura (cUF {cuf}, série {serie}, número {numero}, "
            f"tpEmis {tp_emis}, tpEmit {tp_emit})",
            regra=REGRA_CHAVE,
        )
    # tpEmit, site e cDC ocupam as 8 posições do `cNF` dos outros DF-e.
    return montar_chave_comum(
        c_uf=cuf,
        aamm=dh_emissao.strftime("%y%m"),
        cnpj=cnpj,
        modelo=MODELO,
        serie=serie,
        numero=numero,
        tp_emis=tp_emis,
        c_nf=f"{tp_emit}{SITE_UNICO}{cdc}",
    )


def _sub(
    pai: etree._Element, tag: str, texto: object | None = None, **atributos: str
) -> etree._Element:
    try:
        elemento = etree.SubElement(pai, tag, atributos)
        if texto is not None:
            elemento.text = str(texto)
    except ValueError as exc:
        # Defesa em profundidade: a entrada da API já recusa o texto que o XML não aceita (`app.core.texto_limpo`), mas
        # o gerador também é chamado com dado relido do banco, gravado antes daquela conferência.
        raise ErroDCe(f"{tag}: caractere fora do leiaute", regra=REGRA_XSD) from exc
    return elemento


def _opcional(pai: etree._Element, tag: str, valor: object | None) -> None:
    if valor is not None:
        _sub(pai, tag, valor)


def moeda(centavos: int) -> str:
    return f"{Decimal(centavos).scaleb(-2):.2f}"


def quantidade(texto: str) -> str:
    """`TDec_1104Opc`: inteiro ou exatamente quatro casas; sempre quatro aqui."""
    return f"{Decimal(texto):.4f}"


def valor_unitario(texto: str) -> str:
    """`TDec_1302_1308`: de 2 a 8 casas."""
    valor = Decimal(texto)
    casas = max(2, -int(valor.as_tuple().exponent))
    return f"{valor:.{casas}f}"


def _endereco_comum(grupo: etree._Element, endereco: EnderecoEmitDCeIn) -> None:
    _sub(grupo, "xLgr", endereco.xLgr)
    _sub(grupo, "nro", endereco.nro)
    _opcional(grupo, "xCpl", endereco.xCpl)
    _sub(grupo, "xBairro", endereco.xBairro)
    _sub(grupo, "cMun", endereco.cMun)
    if endereco.UF == UF_EXTERIOR:
        nome = MUNICIPIO_EXTERIOR
    else:
        # ONB-T24: sem `xMun`, o nome sai da tabela do IBGE (o `cMun` já foi conferido nela).
        nome = endereco.xMun or (municipio(endereco.cMun) or ("",))[0]
    _sub(grupo, "xMun", nome)
    _sub(grupo, "UF", endereco.UF)
    _sub(grupo, "CEP", endereco.CEP)


def _endereco_emit(pai: etree._Element, endereco: EnderecoEmitDCeIn) -> None:
    grupo = _sub(pai, "enderEmit")
    _endereco_comum(grupo, endereco)
    _sub(grupo, "cPais", PAIS_BRASIL[0])
    _sub(grupo, "xPais", PAIS_BRASIL[1])
    _opcional(grupo, "fone", endereco.fone)


def _endereco_dest(pai: etree._Element, endereco: EnderecoDestDCeIn) -> None:
    grupo = _sub(pai, "enderDest")
    _endereco_comum(grupo, endereco)
    _sub(grupo, "cPais", endereco.cPais or PAIS_BRASIL[0])
    _sub(grupo, "xPais", endereco.xPais or PAIS_BRASIL[1])
    _opcional(grupo, "fone", endereco.fone)
    _opcional(grupo, "email", endereco.email)


def _observacoes(pai: etree._Element, tag: str, itens: list[ObsDCeIn]) -> None:
    for item in itens:
        obs = _sub(pai, tag, xCampo=item.xCampo)
        _sub(obs, "xTexto", item.xTexto)


def montar_qrcode(*, chave: str, ambiente: str, sign: str | None = None) -> str:
    """URL do QR Code (Anexo II §3.2): `?chDCe=..&tpAmb=..`, mais `&sign=..` na contingência off-line.

    Sem o identificador do usuário emitente que o Anexo II §3.2.2 põe antes do `sign`: o padrão do `qrCodDCe` no XSD
    vigente não o aceita (ADR 0030, item 4.2).
    """
    url = f"{servicos.url_qrcode(ambiente)}?chDCe={chave}&tpAmb={ambiente}"
    return f"{url}&sign={sign}" if sign else url


def gerar(
    emissor: EmissorDCeIn,
    documento: DocumentoDCeIn,
    identificacao: Identificacao,
    *,
    cuf: str,
    vdc: int,
    sign: Callable[[str], str] | None = None,
) -> tuple[str, etree._Element, str]:
    """Monta o XML (sem assinatura) e devolve `(chave, raiz, qrcode)`.

    `sign` assina a chave para o parâmetro do QR Code; quem chama o passa só na contingência off-line (`tpEmis` 2).
    """
    emit_in, dest_in = documento.emit, documento.dest
    chave = montar_chave(
        cuf=cuf,
        dh_emissao=identificacao.dh_emissao,
        cnpj=cnpj_assinante(emissor, emit_in),
        serie=identificacao.serie,
        numero=identificacao.numero,
        tp_emis=identificacao.tp_emis,
        tp_emit=emissor.tp_emit,
        cdc=identificacao.cdc,
    )
    raiz = etree.Element("DCe", nsmap={None: NS})
    inf = _sub(raiz, "infDCe")
    inf.set("versao", VERSAO)
    inf.set("Id", f"DCe{chave}")

    ide = _sub(inf, "ide")
    for tag, valor in (
        ("cUF", cuf),
        ("cDC", identificacao.cdc),
        ("mod", MODELO),
        ("serie", identificacao.serie),
        ("nDC", identificacao.numero),
        ("dhEmi", dh_emi(identificacao.dh_emissao)),
        ("tpEmis", identificacao.tp_emis),
        ("tpEmit", emissor.tp_emit),
        ("nSiteAutoriz", SITE_UNICO),
        ("cDV", chave[-1]),
        ("tpAmb", identificacao.ambiente),
        ("verProc", VERSAO_PROCESSO),
    ):
        _sub(ide, tag, valor)

    emit = _sub(inf, "emit")
    _sub(emit, *identificador(emit_in))
    _sub(emit, "xNome", emit_in.xNome)
    _endereco_emit(emit, emit_in.enderEmit)

    if emissor.tipo == "marketplace":
        grupo = _sub(inf, "Marketplace")
        _sub(grupo, "CNPJ", emissor.CNPJ)
        _sub(grupo, "xNome", emissor.xNome)
        _sub(grupo, "Site", emissor.Site)
    elif emissor.tipo == "transportadora":
        grupo = _sub(inf, "Transportadora")
        _sub(grupo, "CNPJ", emissor.CNPJ)
        _sub(grupo, "xNome", emissor.xNome)

    dest = _sub(inf, "dest")
    _sub(dest, *identificador(dest_in))
    homologacao = identificacao.ambiente == tp_amb(AmbienteFiscal.HOMOLOGACAO)
    _sub(dest, "xNome", NOME_HOMOLOGACAO if homologacao else dest_in.xNome)
    _endereco_dest(dest, dest_in.enderDest)

    for autorizado in documento.autXML:
        grupo = _sub(inf, "autXML")
        _sub(grupo, "CNPJ" if autorizado.CNPJ else "CPF", autorizado.CNPJ or autorizado.CPF)

    for n, det_in in enumerate(documento.det, start=1):
        det = _sub(inf, "det")
        det.set("nItem", str(n))
        prod_in = det_in.prod
        prod = _sub(det, "prod")
        _sub(prod, "xProd", prod_in.xProd)
        _sub(prod, "NCM", prod_in.NCM)
        _sub(prod, "qCom", quantidade(prod_in.qCom_dec))
        _sub(prod, "vUnCom", valor_unitario(prod_in.vUnCom_dec))
        _sub(prod, "vProd", moeda(prod_in.vProd_cents))
        _opcional(det, "infAdProd", det_in.infAdProd)

    _sub(_sub(inf, "total"), "vDC", moeda(vdc))
    transp = _sub(inf, "transp")
    _sub(transp, "modTrans", documento.transp.modTrans)
    # `CNPJTransp` é 1-1 no XSD com `TCnpjOpc` (vazio ou 14 dígitos): sem transportadora, o elemento vai vazio.
    _sub(transp, "CNPJTransp", documento.transp.CNPJTransp or "")

    adicionais = documento.infAdic
    if adicionais is not None:
        inf_adic = _sub(inf, "infAdic")
        _opcional(inf_adic, "infCpl", adicionais.infCpl)
        _opcional(inf_adic, "infAdMarketplace", adicionais.infAdMarketplace)
        _observacoes(inf_adic, "obsEmit", adicionais.obsEmit)
        _observacoes(inf_adic, "obsMarketplace", adicionais.obsMarketplace)

    declaracao = _sub(inf, "infDec")
    _sub(declaracao, "xObs1", X_OBS1)
    _sub(declaracao, "xObs2", X_OBS2)

    # ADR 0030, item 4.1: o XSD exige o grupo; o conteúdo é do fisco, então vai vazio.
    _sub(_sub(raiz, "infSolicDCe"), "xSolic", "")
    qrcode = montar_qrcode(
        chave=chave,
        ambiente=identificacao.ambiente,
        sign=sign(chave) if sign else None,
    )
    supl = _sub(raiz, "infDCeSupl")
    _sub(supl, "qrCodDCe", qrcode)
    _sub(supl, "urlChave", servicos.url_chave(identificacao.ambiente))
    return chave, raiz, qrcode


def com_qrcode_em_cdata(xml: bytes, qrcode: str) -> bytes:
    """Troca o texto do `qrCodDCe` por CDATA (ZX02-10), fora do trecho assinado; a assinatura não muda."""
    raiz = etree.fromstring(xml, parser_endurecido(manter_cdata=True))
    elemento = raiz.find(f"{{{NS}}}infDCeSupl/{{{NS}}}qrCodDCe")
    assert elemento is not None  # o gerador sempre escreve o infDCeSupl
    elemento.text = etree.CDATA(qrcode)
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)


def gerar_assinado(
    emissor: EmissorDCeIn,
    documento: DocumentoDCeIn,
    identificacao: Identificacao,
    certificado,
    *,
    cuf: str,
    vdc: int,
    sign: Callable[[str], str] | None = None,
) -> tuple[str, bytes]:
    """Gera, assina e **valida** no `dce_v1.00.xsd`. Fora do leiaute é `ErroDCe`."""
    from app.nfe.assinatura import assinar_nfe

    chave, raiz, qrcode = gerar(emissor, documento, identificacao, cuf=cuf, vdc=vdc, sign=sign)
    assinado = assinar_nfe(
        b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz), certificado
    )
    xml = com_qrcode_em_cdata(assinado, qrcode)
    xsd.validar(xml, "dce_v1.00.xsd")
    return chave, xml


__all__ = [
    "CDC_PROIBIDOS",
    "NOME_HOMOLOGACAO",
    "TP_EMIS_NORMAL",
    "TP_EMIS_OFFLINE",
    "X_OBS1",
    "X_OBS2",
    "Identificacao",
    "cdc_aleatorio",
    "com_qrcode_em_cdata",
    "gerar",
    "gerar_assinado",
    "moeda",
    "montar_chave",
    "montar_qrcode",
    "quantidade",
    "valor_unitario",
]
