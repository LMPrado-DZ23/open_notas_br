"""Gerador de XML de MDF-e 3.00, validado contra o schema oficial.

Mesmo desenho do CT-e: `gerar()` monta na ordem extraída do `xs:sequence`; `gerar_assinado()`
assina e valida. O MDF-e só é válido assinado.

Escopo: modal rodoviário (`rodo`), emissão normal, carga própria. Contingência e outros modais
ficam para quando houver caso real: chave de contingência é recusada pelo QR Code (`app.mdfe.qrcode`), antes
de assinar.

O modal sai completo (`app.mdfe.rodoviario`): veículo de tração com condutores, reboques, `infANTT` e lacres, tudo
do pedido, conferido nas regras do MOC antes de montar e validado no `mdfeModalRodoviario_v3.00.xsd` depois de
assinar (`app.mdfe.validar`). O `mdfe_v3.00.xsd` sozinho não desce no modal.

`infMDFeSupl/qrCodMDFe` (regra F114, rejeição 480; MOC 3.00b §9.2.1 e §9.4) entra depois de `infMDFe` e antes
da assinatura, com a URL da página oficial da SVRS e o mesmo `tpAmb` do `ide`.

O ambiente (`tpAmb`, 1 produção / 2 homologação) é **entrada explícita** (`DadosMDFe.ambiente`), dada por quem
também escolhe o endpoint e grava o documento — nunca constante deste módulo: uma emissão de produção que
declarasse homologação seria rejeitada pelo autorizador (regra de ambiente do MOC) depois de queimar número.
Valor fora de "1"/"2" é recusado antes de montar e de assinar. A chave de acesso não carrega o ambiente (cUF,
AAMM, CNPJ, modelo, série, número, tpEmis, cMDF e DV — MOC 3.00b, chave de acesso), então não há o que conferir
nela; o `ide` e o QR Code saem do mesmo valor.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from lxml import etree

from app.core.fiscal import dh_emi
from app.mdfe import qrcode, rodoviario, validar
from notasbr.chave import ChaveAcesso
from notasbr.erros import ChaveInvalida

NS = "http://www.portalfiscal.inf.br/mdfe"
VERSAO = "3.00"
AMBIENTES = ("1", "2")


def _sub(pai, tag, texto=None):
    el = etree.SubElement(pai, tag)
    if texto is not None:
        el.text = str(texto)
    return el


@dataclass(frozen=True, slots=True)
class Emitente:
    cnpj: str
    nome: str
    ie: str
    municipio_ibge: str
    municipio: str
    uf: str
    logradouro: str = "RUA A"
    numero: str = "S/N"
    bairro: str = "CENTRO"


@dataclass(frozen=True, slots=True)
class MunicipioCarregamento:
    codigo_ibge: str
    nome: str


@dataclass(frozen=True, slots=True)
class Descarga:
    """`infMunDescarga`: onde a carga será descarregada, e quais NF-e vão para lá."""

    codigo_ibge: str
    nome: str
    chaves_nfe: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DadosMDFe:
    numero: int
    serie: int
    chave: str
    emitente: Emitente
    uf_inicio: str
    uf_fim: str
    municipios_carregamento: tuple[MunicipioCarregamento, ...]
    valor_carga: Decimal
    peso: Decimal
    data_emissao: datetime
    descargas: tuple[Descarga, ...]
    #: `tpAmb`: "1" produção, "2" homologação. Vai no `ide` e no QR Code.
    ambiente: str
    #: `infModal/rodo`: veículo de tração e condutores são obrigatórios no leiaute; nada tem valor padrão.
    modal_rodoviario: rodoviario.ModalRodoviario


def gerar(dados: DadosMDFe) -> etree._Element:
    if dados.ambiente not in AMBIENTES:
        raise ValueError(
            f"ambiente do MDF-e precisa ser '1' (produção) ou '2' (homologação): {dados.ambiente!r}"
        )
    if len(dados.chave) != 44 or not dados.chave.isdigit():
        raise ValueError("chave precisa ter 44 dígitos")
    try:
        chave = ChaveAcesso.parse(dados.chave)
    except ChaveInvalida as exc:
        raise ValueError("chave de MDF-e inválida: dígito verificador ou formato") from exc
    if chave.modelo != "58":
        raise ValueError("chave de MDF-e deve usar modelo 58")
    if chave.serie_int != dados.serie or chave.numero_int != dados.numero:
        raise ValueError("série/número do MDF-e divergem da chave de acesso")
    if chave.cnpj != dados.emitente.cnpj:
        raise ValueError("CNPJ do emitente diverge da chave de acesso")
    if not dados.descargas:
        raise ValueError("MDF-e exige ao menos um município de descarga (infMunDescarga)")
    if not any(d.chaves_nfe for d in dados.descargas):
        raise ValueError("MDF-e exige ao menos uma chave de NF-e em infDoc")
    if not dados.municipios_carregamento:
        raise ValueError("MDF-e exige ao menos um município de carregamento")
    rodoviario.conferir(
        dados.modal_rodoviario,
        cnpj_emitente=dados.emitente.cnpj,
        uf_inicio=dados.uf_inicio,
        uf_fim=dados.uf_fim,
        data_emissao=dados.data_emissao.date(),
    )

    raiz = etree.Element("MDFe", nsmap={None: NS})
    inf = _sub(raiz, "infMDFe")
    inf.set("Id", f"MDFe{dados.chave}")
    inf.set("versao", VERSAO)

    ide = _sub(inf, "ide")
    _sub(ide, "cUF", dados.emitente.municipio_ibge[:2])
    _sub(ide, "tpAmb", dados.ambiente)
    _sub(ide, "tpEmit", "1")
    _sub(ide, "mod", "58")
    _sub(ide, "serie", dados.serie)
    _sub(ide, "nMDF", dados.numero)
    _sub(ide, "cMDF", dados.chave[35:43])
    _sub(ide, "cDV", dados.chave[-1])
    _sub(ide, "modal", "1")  # 1 = rodoviário
    _sub(ide, "dhEmi", dh_emi(dados.data_emissao))
    _sub(ide, "tpEmis", "1")
    _sub(ide, "procEmi", "0")
    _sub(ide, "verProc", "open-notas-br")
    _sub(ide, "UFIni", dados.uf_inicio)
    _sub(ide, "UFFim", dados.uf_fim)
    for municipio in dados.municipios_carregamento:
        carrega = _sub(ide, "infMunCarrega")
        _sub(carrega, "cMunCarrega", municipio.codigo_ibge)
        _sub(carrega, "xMunCarrega", municipio.nome)

    emi = _sub(inf, "emit")
    _sub(emi, "CNPJ", dados.emitente.cnpj)
    _sub(emi, "IE", dados.emitente.ie)
    _sub(emi, "xNome", dados.emitente.nome)
    ender = _sub(emi, "enderEmit")
    _sub(ender, "xLgr", dados.emitente.logradouro)
    _sub(ender, "nro", dados.emitente.numero)
    _sub(ender, "xBairro", dados.emitente.bairro)
    _sub(ender, "cMun", dados.emitente.municipio_ibge)
    _sub(ender, "xMun", dados.emitente.municipio)
    _sub(ender, "UF", dados.emitente.uf)

    inf_modal = _sub(inf, "infModal")
    inf_modal.set("versaoModal", VERSAO)
    rodoviario.montar(inf_modal, dados.modal_rodoviario)

    inf_doc = _sub(inf, "infDoc")
    for descarga in dados.descargas:
        mun = _sub(inf_doc, "infMunDescarga")
        _sub(mun, "cMunDescarga", descarga.codigo_ibge)
        _sub(mun, "xMunDescarga", descarga.nome)
        for chave_nfe in descarga.chaves_nfe:
            if len(chave_nfe) != 44 or not chave_nfe.isdigit():
                raise ValueError(f"chave de NF-e inválida: {chave_nfe!r}")
            _sub(_sub(mun, "infNFe"), "chNFe", chave_nfe)

    tot = _sub(inf, "tot")
    _sub(tot, "vCarga", f"{dados.valor_carga:.2f}")
    _sub(tot, "cUnid", "01")
    _sub(tot, "qCarga", f"{dados.peso:.4f}")

    # Regra F114 (rejeição 480): `infMDFeSupl` depois de `infMDFe`, antes da assinatura (MOC §9.2.1 e §9.4).
    # O mesmo `tpAmb` do `ide`.
    supl = _sub(raiz, "infMDFeSupl")
    _sub(supl, "qrCodMDFe", qrcode.montar(chave=dados.chave, ambiente=dados.ambiente))

    return raiz


def gerar_assinado(dados: DadosMDFe, certificado) -> bytes:
    """Gera, assina e **valida**. Caminho a usar em produção."""
    from app.nfe.assinatura import assinar_nfe

    xml = b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(gerar(dados))
    assinado = assinar_nfe(xml, certificado)
    validar(assinado)
    return assinado
