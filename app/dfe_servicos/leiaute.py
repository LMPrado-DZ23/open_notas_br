"""Partes do leiaute que a NFAg e a NFGás têm iguais: chave, identificação, endereço, destinatário e assinatura.

Chave de acesso (Visão Geral §2.1.3 dos dois MOC): cUF(2) AAMM(4) CNPJ(14) mod(2) serie(3) nNF(9) tpEmis(1)
nSiteAutoriz(1) cNF(7) DV(1); o DV é o módulo 11 (`notasbr.chave.calcular_dv`), e `nSiteAutoriz` é 0 (o autorizador
não publica relação de sites). `TEndeEmi` e o destinatário (`dest`) são os mesmos tipos nos dois XSD (PL NT 2026.004
RTC 1.02, que troca o padrão do e-mail). A assinatura é a do leiaute (RSA-SHA1, C14N, enveloped, §3.2.4), a mesma da
NF-e (`app.nfe.assinatura.assinar_nfe`), sobre o `inf*`; o `inf*Supl` fica fora dela.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from lxml import etree
from pydantic import AfterValidator, Field, model_validator

from app.contrato_v2.tipos import Centavos, Estrito, Ppm
from app.core.catalogo_erros import CodigoErro
from app.core.erro_seguro import cnpj_recebido
from app.core.identificadores import ChaveDeAcesso, Cnpj
from app.core.ufs import UfDesconhecida, sigla_de
from app.danfse.localidades import municipio
from app.dfe_servicos import Perfil, qrcode, xsd
from app.dfe_servicos.ibscbs import Coletor
from app.dfe_servicos.v1 import PagamentoDfeIn
from app.nfe.responsavel_tecnico import ResponsavelTecnico
from app.tributario.aliquotas_publicadas import redutor_compra_governamental, redutor_confere
from notasbr.cadastros import cnpj_valido, forma_cnpj, mesma_raiz, raiz_cnpj
from notasbr.chave import calcular_dv, chave_valida, cnpj_da_chave, modelo_da_chave

VERSAO_PROCESSO = "open-notas-br"
TP_EMIS_NORMAL = "1"
TP_EMIS_OFFLINE = "2"
SITE_UNICO = "0"
SERIE_MAXIMA = 999
NUMERO_MAXIMO = 999_999_999
DATA = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
#: `TString` sem espaço nas pontas; e-mail do PL 1.02 (`[^\s@]+@[^\s@]+\.[^\s@]{2,}`).
EMAIL = r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$"


def _data_do_calendario(valor: str) -> str:
    """AAAA-MM-DD de um dia que existe (2026-02-30 é recusado na entrada, não no XSD)."""
    date.fromisoformat(valor)
    return valor


Data = Annotated[str, Field(pattern=DATA), AfterValidator(_data_do_calendario)]


class EnderecoDfeIn(Estrito):
    """`TEndeEmi`. `xMun` ausente sai da tabela do IBGE pelo `cMun` (ONB-T24)."""

    xLgr: str = Field(min_length=2, max_length=60)
    nro: str = Field(min_length=1, max_length=60)
    xCpl: str | None = Field(default=None, min_length=1, max_length=60)
    xBairro: str = Field(min_length=2, max_length=60)
    cMun: str = Field(pattern=r"^[0-9]{7}$")
    xMun: str | None = Field(default=None, min_length=2, max_length=60)
    CEP: str = Field(pattern=r"^[0-9]{8}$")
    UF: str = Field(pattern=r"^[A-Z]{2}$")
    fone: str | None = Field(default=None, pattern=r"^[0-9]{7,12}$")
    email: str | None = Field(default=None, max_length=60, pattern=EMAIL)


class DestIn(Estrito):
    """Grupo `dest`: exatamente um de CNPJ, CPF e idOutros; no máximo um de cNIS e NB (escolhas do XSD)."""

    xNome: str = Field(min_length=2, max_length=60)
    CNPJ: Cnpj | None = None
    CPF: str | None = Field(default=None, pattern=r"^[0-9]{11}$")
    idOutros: str | None = Field(default=None, min_length=2, max_length=20)
    IE: str | None = Field(default=None, pattern=r"^([0-9]{2,14}|ISENTO)$")
    IM: str | None = Field(default=None, min_length=1, max_length=15)
    cNIS: str | None = Field(default=None, pattern=r"^[0-9]{15}$")
    NB: str | None = Field(default=None, pattern=r"^[0-9]{10}$")
    xNomeAdicional: str | None = Field(default=None, min_length=2, max_length=60)
    enderDest: EnderecoDfeIn

    @model_validator(mode="after")
    def _escolhas(self) -> DestIn:
        if sum(valor is not None for valor in (self.CNPJ, self.CPF, self.idOutros)) != 1:
            raise ValueError("dest: informe exatamente um de CNPJ, CPF e idOutros")
        if self.cNIS is not None and self.NB is not None:
            raise ValueError("dest: informe no máximo um de cNIS e NB")
        return self


class AutXmlIn(Estrito):
    """`autXML`: CNPJ ou CPF autorizado ao download do XML."""

    CNPJ: Cnpj | None = None
    CPF: str | None = Field(default=None, pattern=r"^[0-9]{11}$")

    @model_validator(mode="after")
    def _um(self) -> AutXmlIn:
        if (self.CNPJ is None) == (self.CPF is None):
            raise ValueError("autXML: informe exatamente um de CNPJ e CPF")
        return self


class InfAdicIn(Estrito):
    infAdFisco: str | None = Field(default=None, min_length=1, max_length=2000)
    infCpl: list[Annotated[str, Field(min_length=1, max_length=3000)]] | None = Field(
        default=None, max_length=5
    )


class PixIn(Estrito):
    urlQRCodePIX: str = Field(min_length=2, max_length=2000)


class CompraGovIn(Estrito):
    """`ide/gCompraGov` (`TCompraGovReduzido` do `DFeTiposBasicos`): ente, redutor, operação e DF-e anteriores."""

    tpEnteGov: Literal["1", "2", "3", "4", "5", "6"]
    pRedutor_ppm: Ppm
    tpOperGov: Literal["1", "2", "3", "4"]
    refDFeAnt: list[ChaveDeAcesso] | None = Field(default=None, min_length=1, max_length=99)


@dataclass(frozen=True, slots=True)
class Identificacao:
    """O que o emissor decide (ONB-023): número, série, cNF, ambiente, data e forma de emissão."""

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
    perfil: Perfil, *, cuf: str, dh_emissao: datetime, cnpj: str, identificacao: Identificacao
) -> str:
    """Chave do §2.1.3; campo fora da largura é recusado (`ErroLeiaute` do documento)."""
    serie, numero, cnf, tp_emis = (
        identificacao.serie,
        identificacao.numero,
        identificacao.cnf,
        identificacao.tp_emis,
    )
    if not (
        re.fullmatch(r"[0-9]{2}", cuf)
        and forma_cnpj(cnpj)
        and 0 <= serie <= SERIE_MAXIMA
        and 1 <= numero <= NUMERO_MAXIMO
        and re.fullmatch(r"[0-9]{7}", cnf)
        and tp_emis in (TP_EMIS_NORMAL, TP_EMIS_OFFLINE)
    ):
        raise perfil.erro(
            f"campo da chave de acesso fora da largura (cUF {cuf}, CNPJ {cnpj_recebido(cnpj)}, série {serie}, "
            f"número {numero}, cNF {cnf}, tpEmis {tp_emis})",
            regra=f"{perfil.moc}, Visão Geral, §2.1.3 (chave de acesso)",
        )
    base = (
        f"{cuf}{dh_emissao.strftime('%y%m')}{cnpj}{perfil.modelo}{serie:03d}{numero:09d}"
        f"{tp_emis}{SITE_UNICO}{cnf}"
    )
    return base + calcular_dv(base)


def sub(pai: etree._Element, tag: str, texto: object | None = None) -> etree._Element:
    elemento = etree.SubElement(pai, tag)
    if texto is not None:
        elemento.text = str(texto)
    return elemento


def opcional(pai: etree._Element, tag: str, valor: object | None) -> None:
    if valor is not None:
        sub(pai, tag, valor)


def decimal_leiaute(texto: str) -> str:
    """Decimal do pedido com pelo menos duas casas (os tipos `TDec_*` dos XSD pedem 2 ou mais)."""
    valor = Decimal(texto)
    casas = max(2, -int(valor.as_tuple().exponent))
    return f"{valor:.{casas}f}"


def escrever_endereco(pai: etree._Element, tag: str, endereco: EnderecoDfeIn) -> None:
    grupo = sub(pai, tag)
    sub(grupo, "xLgr", endereco.xLgr)
    sub(grupo, "nro", endereco.nro)
    opcional(grupo, "xCpl", endereco.xCpl)
    sub(grupo, "xBairro", endereco.xBairro)
    sub(grupo, "cMun", endereco.cMun)
    # ONB-T24: sem `xMun`, o nome sai da tabela do IBGE (o `cMun` já foi conferido nela).
    sub(grupo, "xMun", endereco.xMun or (municipio(endereco.cMun) or ("",))[0])
    sub(grupo, "CEP", endereco.CEP)
    sub(grupo, "UF", endereco.UF)
    opcional(grupo, "fone", endereco.fone)
    opcional(grupo, "email", endereco.email)


def escrever_dest(inf: etree._Element, dest: DestIn) -> None:
    grupo = sub(inf, "dest")
    sub(grupo, "xNome", dest.xNome)
    opcional(grupo, "CNPJ", dest.CNPJ)
    opcional(grupo, "CPF", dest.CPF)
    opcional(grupo, "idOutros", dest.idOutros)
    opcional(grupo, "IE", dest.IE)
    opcional(grupo, "IM", dest.IM)
    opcional(grupo, "cNIS", dest.cNIS)
    opcional(grupo, "NB", dest.NB)
    opcional(grupo, "xNomeAdicional", dest.xNomeAdicional)
    escrever_endereco(grupo, "enderDest", dest.enderDest)


def escrever_contingencia(ide: etree._Element, identificacao: Identificacao) -> None:
    """`dhCont`/`xJust` no off-line (G04/G05)."""
    from app.core.fiscal import dh_emi

    if identificacao.dh_cont is not None:
        sub(ide, "dhCont", dh_emi(identificacao.dh_cont))
        sub(ide, "xJust", identificacao.x_just)


def escrever_autxml(inf: etree._Element, autorizados: list[AutXmlIn] | None) -> None:
    for autorizado in autorizados or ():
        grupo = sub(inf, "autXML")
        opcional(grupo, "CNPJ", autorizado.CNPJ)
        opcional(grupo, "CPF", autorizado.CPF)


def escrever_infadic(inf: etree._Element, adicionais: InfAdicIn | None) -> None:
    if adicionais is None:
        return
    grupo = sub(inf, "infAdic")
    opcional(grupo, "infAdFisco", adicionais.infAdFisco)
    for texto in adicionais.infCpl or ():
        sub(grupo, "infCpl", texto)


def escrever_supl(
    perfil: Perfil,
    raiz: etree._Element,
    *,
    chave: str,
    uf: str,
    identificacao: Identificacao,
    sign: Callable[[str], str] | None,
) -> None:
    """`inf*Supl/qrCod*`; o `sign` vai no off-line e só nele (§9.2.2): `sign_do_certificado` o dá por `tpEmis`."""
    supl = sub(raiz, perfil.supl)
    sub(
        supl,
        perfil.qrcod,
        qrcode.montar(
            perfil,
            chave=chave,
            uf=uf,
            ambiente=identificacao.ambiente,
            sign=sign(chave) if sign is not None else None,
        ),
    )


def assinar_e_validar(perfil: Perfil, raiz: etree._Element, certificado) -> bytes:
    """Assina o `inf*` (§3.2.4) e valida no XSD do documento. Fora do leiaute é o erro do documento."""
    from app.nfe.assinatura import assinar_nfe

    assinado = assinar_nfe(
        b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz), certificado
    )
    xsd.validar(perfil, assinado, perfil.xsd(perfil.radical.lower()))
    return assinado


def sign_do_certificado(identificacao: Identificacao, certificado) -> Callable[[str], str] | None:
    """No off-line, o `sign` do QR Code sai do mesmo certificado que assina o documento (§9.2.2)."""
    from app.contingencia.assinatura import assinar_chave

    if identificacao.tp_emis != TP_EMIS_OFFLINE:
        return None
    return lambda texto: assinar_chave(texto, certificado)


def conferir_endereco(erros: Coletor, onde: str, endereco: EnderecoDfeIn, regras: str) -> None:
    achado = municipio(endereco.cMun)
    if achado is None:
        erros.add(
            CodigoErro.REGRA_LEIAUTE, campo=f"{onde}.cMun", regra=f"{regras}: município inexistente"
        )
    elif achado[1] != endereco.UF:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            campo=f"{onde}.cMun",
            regra=f"{regras}: código de município diverge da UF",
            recebido=f"{endereco.cMun}/{endereco.UF}",
        )


def _conferir_redutor(erros: Coletor, compra: CompraGovIn, *, ano: int) -> None:
    """`pRedutor` da administração direta, autarquias e fundações: o do ano, ou zero nas exceções do art. 472.

    Só no fornecimento e no recebimento que iniciam a operação (`tpOperGov` 1 e 4): os outros seguem o documento anterior,
    que pode ser de outro ano. Consórcio público e Comitê Gestor (5 e 6) não estão na resolução.
    """
    redutor = redutor_compra_governamental(ano)
    if redutor is None or compra.tpEnteGov in {"5", "6"} or compra.tpOperGov in {"2", "3"}:
        return
    if not redutor_confere(compra.pRedutor_ppm, ano):
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            campo="ide.gCompraGov.pRedutor_ppm",
            regra=f"redutor de compras governamentais de {ano}: {redutor.fundamento} ({redutor.fonte.documento})",
            esperado=[0, redutor.ppm],
            recebido=compra.pRedutor_ppm,
        )


def conferir_compra_gov(
    erros: Coletor, compra: CompraGovIn, *, cnpj_emit: str, fonte: str, ano_atual: int
) -> None:
    """Redutor do ano, referências pelo tipo da operação e as chaves (Anexo I, rejeições 1004 a 1008 e 1012).

    Ficam com o autorizador as que dependem da base dele: DF-e referenciado inexistente, com outra chave, em situação
    inválida ou com outro `tpOperGov` (1009 a 1011, 1013 e 1014).
    """
    _conferir_redutor(erros, compra, ano=ano_atual)
    refs = compra.refDFeAnt or []
    for operacao, permitido, regra in (
        # Anexo I: tpOperGov 1 e 4 "A chave de acesso do DFe anterior (refDFeAnt) NÃO DEVE ser informada"; 2 "Deve
        # ser informada UMA chave"; 3 "Uma ou mais chaves ... DEVEM ser informadas".
        (
            "1",
            len(refs) == 0,
            "rejeição 1004: fornecimento com pagamento posterior não pode ter refDFeAnt",
        ),
        (
            "2",
            len(refs) == 1,
            "rejeição 1005: recebimento do pagamento com fornecimento já realizado tem de ter uma refDFeAnt",
        ),
        (
            "3",
            len(refs) >= 1,
            "rejeição 1006: fornecimento com pagamento já realizado tem de ter refDFeAnt",
        ),
        (
            "4",
            len(refs) == 0,
            "rejeição 1007: recebimento do pagamento com fornecimento posterior não pode ter refDFeAnt",
        ),
    ):
        if compra.tpOperGov == operacao and not permitido:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                campo="ide.gCompraGov.refDFeAnt",
                regra=f"{fonte}, {regra}",
                recebido=len(refs),
            )
    for indice, chave in enumerate(refs):
        # A mesma validação de chave das outras referências (`motivo_da_chave`): o modelo pode ser qualquer DF-e.
        conferir_chave(
            erros,
            campo=f"ide.gCompraGov.refDFeAnt[{indice}]",
            chave=chave,
            regra=f"{fonte}, rejeição 1008",
            modelo=None,
            ano_minimo=None,
            ano_atual=ano_atual,
            tipos_emissao=None,
        )
        if not mesma_raiz(cnpj_da_chave(chave), cnpj_emit):
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                campo=f"ide.gCompraGov.refDFeAnt[{indice}]",
                regra=f"{fonte}, rejeição 1012: o DF-e referenciado tem de ser do CNPJ-base do emitente",
                recebido=raiz_cnpj(cnpj_da_chave(chave)),
            )


def escrever_compra_gov(ide: etree._Element, compra: CompraGovIn | None) -> None:
    """`gCompraGov` depois de `dhCont`/`xJust` e antes de `tpPagAnt`, na ordem do `TCompraGovReduzido`."""
    from app.dfe_servicos.ibscbs import percentual

    if compra is None:
        return
    grupo = sub(ide, "gCompraGov")
    sub(grupo, "tpEnteGov", compra.tpEnteGov)
    sub(grupo, "pRedutor", percentual(compra.pRedutor_ppm))
    sub(grupo, "tpOperGov", compra.tpOperGov)
    for chave in compra.refDFeAnt or ():
        sub(grupo, "refDFeAnt", chave)


def motivo_da_chave(
    chave: str,
    *,
    modelo: str | None,
    ano_minimo: int | None,
    ano_atual: int,
    tipos_emissao: tuple[str, ...] | None = (TP_EMIS_NORMAL, TP_EMIS_OFFLINE),
) -> str | None:
    """Motivo de uma chave de DF-e inválida, na ordem das regras do Anexo I ("Retornar motivo da rejeição da Chave
    de Acesso: CNPJ zerado ou inválido, Ano < ... ou maior que atual, Mês inválido (0 ou > 12), Modelo diferente de
    ..., Número zerado, Tipo de emissão inválido, UF inválida ou DV inválido"); `None` se nada recusa.
    `modelo` e `tipos_emissao` `None`: a chave pode ser de qualquer DF-e (referência da compra governamental).

    Leiaute da chave: MOC, Visão Geral, §2.1.3; com CNPJ alfanumérico o DV é o da mesma regra (`notasbr.chave`).
    """
    ano, mes = 2000 + int(chave[2:4]), int(chave[4:6])
    if not cnpj_valido(cnpj_da_chave(chave)):
        return "CNPJ zerado ou inválido"
    if ano > ano_atual or (ano_minimo is not None and ano < ano_minimo):
        return f"ano anterior a {ano_minimo} ou posterior ao atual"
    if not 1 <= mes <= 12:
        return "mês inválido"
    if modelo is not None and modelo_da_chave(chave) != modelo:
        return f"modelo diferente de {modelo}"
    if int(chave[25:34]) == 0:
        return "número zerado"
    if tipos_emissao is not None and chave[34] not in tipos_emissao:
        return "tipo de emissão inválido"
    try:
        sigla_de(chave[:2])
    except UfDesconhecida:
        return "UF inválida"
    if not chave_valida(chave):
        return "dígito verificador inválido"
    return None


def conferir_chave(
    erros: Coletor,
    *,
    campo: str,
    chave: str,
    regra: str,
    modelo: str | None,
    ano_minimo: int | None,
    ano_atual: int,
    item: int | None = None,
    tipos_emissao: tuple[str, ...] | None = (TP_EMIS_NORMAL, TP_EMIS_OFFLINE),
) -> bool:
    """Recusa a chave inválida com o motivo (`[Motivo: ...]` das regras); devolve se ela é válida."""
    motivo = motivo_da_chave(
        chave,
        modelo=modelo,
        ano_minimo=ano_minimo,
        ano_atual=ano_atual,
        tipos_emissao=tipos_emissao,
    )
    if motivo is not None:
        detalhe: dict[str, object] = {"campo": campo, "regra": f"{regra} [Motivo: {motivo}]"}
        if item is not None:
            detalhe["item"] = item
        erros.add(CodigoErro.REGRA_LEIAUTE, **detalhe)
    return motivo is None


class AgregadoraIn(Estrito):
    """`det/gAgregadora` (faturamento agregador): o cClass e o `vTotDFe` da nota agregada (NT 2026.004 v1.02 §8)."""

    cClass: str = Field(pattern=r"^[0-9]{7}$")
    vTotDFe_cents: Centavos


class ProcessoIn(Estrito):
    tpProc: Literal["0", "1", "2", "3", "4", "5"]
    nProcesso: str = Field(min_length=1, max_length=60)


class ProcRefIbsCbsIn(Estrito):
    """`gProcRef/gIBSCBS`: IBS e CBS a considerar sem a decisão do processo (NT 2026.004 v1.02 §6)."""

    vBC_cents: Centavos
    vIBSUF_cents: Centavos
    vIBSMun_cents: Centavos
    vCBS_cents: Centavos


class ProcRefIn(Estrito):
    """`gProcRef`: valores do item sem a influência de decisão judicial ou administrativa (mesmo grupo na NFAg e na
    NFGás). Só informativo: não entra nos totais, e os Anexos I não têm regra G de cálculo para ele."""

    vItem_dec: str = Field(pattern=r"^[0-9]{1,13}(\.[0-9]{1,10})?$")
    qFaturada_dec: str = Field(pattern=r"^[0-9]{1,11}(\.[0-9]{1,4})?$")
    vProd_cents: Centavos
    indDevolucao: Literal["1"] | None = None
    gIBSCBS: ProcRefIbsCbsIn | None = None
    gProc: list[ProcessoIn] = Field(min_length=1, max_length=10)


def escrever_proc_ref(pai: etree._Element, ref: ProcRefIn) -> None:
    from app.dfe_servicos.ibscbs import moeda

    g = sub(pai, "gProcRef")
    sub(g, "vItem", decimal_leiaute(ref.vItem_dec))
    sub(g, "qFaturada", decimal_leiaute(ref.qFaturada_dec))
    sub(g, "vProd", moeda(ref.vProd_cents))
    opcional(g, "indDevolucao", ref.indDevolucao)
    if ref.gIBSCBS is not None:
        ibs = sub(g, "gIBSCBS")
        sub(ibs, "vBC", moeda(ref.gIBSCBS.vBC_cents))
        sub(ibs, "vIBSUF", moeda(ref.gIBSCBS.vIBSUF_cents))
        sub(ibs, "vIBSMun", moeda(ref.gIBSCBS.vIBSMun_cents))
        sub(ibs, "vCBS", moeda(ref.gIBSCBS.vCBS_cents))
    for processo in ref.gProc:
        p = sub(g, "gProc")
        sub(p, "tpProc", processo.tpProc)
        sub(p, "nProcesso", processo.nProcesso)


class PagAntecipadoIn(Estrito):
    """`prod/gPagAntecipado` (NT 2026.002): a nota de antecipação (`chDFePagAnt`) e, se for o caso, o item dela."""

    chDFePagAnt: ChaveDeAcesso
    nItemPagAnt: str | None = Field(
        default=None, pattern=r"^([1-9][0-9]?|[1-8][0-9]{2}|9[0-8][0-9]|990)$"
    )


class PgtoVincIn(Estrito):
    """`pgtoVinc` (NT 2026.001 v1.01 §2): os pagamentos iniciados antes da emissão (`pgto` do `TPagamentoRTC`)."""

    pgto: list[PagamentoDfeIn] = Field(min_length=1, max_length=99)


#: IT 2026.001 v1.01, p. 3: meios de pagamento aceitos na vinculação (regra 02 da NT 2026.001, rejeição 1003).
MEIOS_DE_PAGAMENTO = frozenset({"15", "17", "18", "20", "23", "24"})


def conferir_pgto_vinc(erros: Coletor, grupo: PgtoVincIn, *, fonte: str) -> None:
    """Regras 01 (1001, CNPJ do recebedor) e 02 (1003, meio de pagamento) e as chaves únicas do XSD (`pk_nPag`,
    `pk_idTransacao`)."""
    for atributo in ("nPag", "idTransacao"):
        valores = [getattr(p, atributo) for p in grupo.pgto]
        if len(set(valores)) != len(valores):
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                campo=f"pgtoVinc.pgto.{atributo}",
                regra=f"{atributo} repetido (chave única do XSD)",
            )
    for p in grupo.pgto:
        if not cnpj_valido(p.CNPJReceb):
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                campo="pgtoVinc.pgto.CNPJReceb",
                regra=f"{fonte}, regra 01 (rejeição 1001) [nPag: {p.nPag:03d}]",
            )
        if p.tpMeioPgto not in MEIOS_DE_PAGAMENTO:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                campo="pgtoVinc.pgto.tpMeioPgto",
                regra=f"{fonte}, regra 02 (rejeição 1003) [nPag: {p.nPag:03d}]",
                esperado=sorted(MEIOS_DE_PAGAMENTO),
                recebido=p.tpMeioPgto,
            )


def conferir_pagamento_antecipado(
    erros: Coletor,
    itens: list[tuple[int, PagAntecipadoIn | None, str]],
    *,
    tp_pag_ant: str | None,
    cnpj_emit: str,
    modelo: str,
    ano_minimo: int,
    ano_atual: int,
    fonte: str,
) -> None:
    """Regras 001, 002, 005, 011, 014 e 015 da antecipação de pagamento (NT 2026.002); `itens` = (nItem, grupo,
    cClass). As que pedem a nota antecipada na base do autorizador ou a tabela de cClass (003, 004, 006 a 010, 012 e
    013) ficam com ele."""
    com_grupo = [(n, g, c) for n, g, c in itens if g is not None]
    if tp_pag_ant == "3" and not com_grupo:
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            campo="det.prod.gPagAntecipado",
            regra=f"{fonte}, regra 002 (rejeição 1027): tpPagAnt 3 tem de ter gPagAntecipado em algum item",
        )
    vistos: set[tuple[str, str | None]] = set()
    for n, grupo, c_class in com_grupo:
        if tp_pag_ant != "3":
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.gPagAntecipado",
                regra=f"{fonte}, regra 001 (rejeição 1026): gPagAntecipado não pode ser informado sem tpPagAnt 3",
            )
        valida = conferir_chave(
            erros,
            campo="prod.gPagAntecipado.chDFePagAnt",
            chave=grupo.chDFePagAnt,
            regra=f"{fonte}, regra 005 (rejeição 1030)",
            modelo=modelo,
            ano_minimo=ano_minimo,
            ano_atual=ano_atual,
            item=n,
        )
        if c_class.startswith("5"):
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.cClass",
                regra=f"{fonte}, regra 011 (rejeição 1036): item de antecipação não pode ter cClass de dedução",
            )
        if valida and not mesma_raiz(cnpj_da_chave(grupo.chDFePagAnt), cnpj_emit):
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.gPagAntecipado.chDFePagAnt",
                regra=f"{fonte}, regra 014 (rejeição 1020): a nota de antecipação tem de ser do CNPJ-base do emitente",
            )
        par = (grupo.chDFePagAnt, grupo.nItemPagAnt)
        if par in vistos:
            erros.add(
                CodigoErro.REGRA_LEIAUTE,
                item=n,
                campo="prod.gPagAntecipado",
                regra=f"{fonte}, regra 015 (rejeição 1046): o par chave e nItemPagAnt não pode se repetir",
            )
        vistos.add(par)


def escrever_pag_antecipado(prod: etree._Element, grupo: PagAntecipadoIn | None) -> None:
    if grupo is None:
        return
    g = sub(prod, "gPagAntecipado")
    sub(g, "chDFePagAnt", grupo.chDFePagAnt)
    opcional(g, "nItemPagAnt", grupo.nItemPagAnt)


def escrever_pgto_vinc(inf: etree._Element, grupo: PgtoVincIn | None) -> None:
    """`pgtoVinc` depois de `total` (`nPag` e `idTransacao` são atributos do `pgto`)."""
    if grupo is None:
        return
    g = sub(inf, "pgtoVinc")
    for p in grupo.pgto:
        pgto = sub(g, "pgto")
        pgto.set("nPag", str(p.nPag))
        pgto.set("idTransacao", p.idTransacao)
        sub(pgto, "tpMeioPgto", p.tpMeioPgto)
        sub(pgto, "CNPJReceb", p.CNPJReceb)
        sub(pgto, "CNPJBasePSP", p.CNPJBasePSP)


def escrever_resp_tec(inf: etree._Element, responsavel: ResponsavelTecnico | None) -> None:
    """`gRespTec` (`TRespTec`): CNPJ, contato, e-mail e telefone do responsável técnico do tenant.

    `idCSRT`/`hashCSRT` não saem: o Anexo I diz do `hashCSRT` "Implementação em futura NT" (NFGás campo 431, NFAg
    319), e o `idCSRT` destes leiautes tem 3 dígitos (o da NF-e, que o cadastro guarda, tem 2).
    """
    if responsavel is None:
        return
    g = sub(inf, "gRespTec")
    sub(g, "CNPJ", responsavel.cnpj)
    sub(g, "xContato", responsavel.contato)
    sub(g, "email", responsavel.email)
    sub(g, "fone", responsavel.fone)


def escrever_agregadora(
    inf: etree._Element,
    n: int,
    *,
    atributo: str,
    chave: str | None,
    item_anterior: str | None,
    grupo: AgregadoraIn,
) -> None:
    """`det` do faturamento agregador: só `gAgregadora`, com a chave da nota agregada no atributo do `det`."""
    from app.dfe_servicos.ibscbs import moeda

    det = sub(inf, "det")
    det.set("nItem", str(n))
    # `conferir` já recusou o item da agregadora sem a chave da agregada (NFGás G49, NFAg regra 01 da NT 2026.004 §8).
    assert chave is not None
    det.set(atributo, chave)
    if item_anterior is not None:
        det.set("nItemAnt", item_anterior)
    g = sub(det, "gAgregadora")
    sub(g, "cClass", grupo.cClass)
    sub(g, "vTotDFe", moeda(grupo.vTotDFe_cents))


def conferir_cnpj_do_destinatario(erros: Coletor, cnpj: str | None, regra: str) -> None:
    """Regra "Validar CNPJ Destinatário (dígito de controle, zeros)" dos três Anexos I (rejeição 422), com letras ou não."""
    if cnpj is not None and not cnpj_valido(cnpj):
        erros.add(
            CodigoErro.REGRA_LEIAUTE,
            campo="dest.CNPJ",
            regra=f"{regra}: dígito verificador inválido ou CNPJ zerado",
        )


def conferir_municipio(erros: Coletor, campo: str, cmun: str) -> None:
    if municipio(cmun) is None:
        erros.add(CodigoErro.REGRA_LEIAUTE, campo=campo, regra="município inexistente (IBGE)")


__all__ = [
    "DATA",
    "EMAIL",
    "MEIOS_DE_PAGAMENTO",
    "NUMERO_MAXIMO",
    "SERIE_MAXIMA",
    "SITE_UNICO",
    "TP_EMIS_NORMAL",
    "TP_EMIS_OFFLINE",
    "VERSAO_PROCESSO",
    "AgregadoraIn",
    "AutXmlIn",
    "CompraGovIn",
    "Data",
    "DestIn",
    "EnderecoDfeIn",
    "Identificacao",
    "InfAdicIn",
    "PagAntecipadoIn",
    "PgtoVincIn",
    "PixIn",
    "ProcRefIbsCbsIn",
    "ProcRefIn",
    "ProcessoIn",
    "assinar_e_validar",
    "cnf_aleatorio",
    "conferir_chave",
    "conferir_cnpj_do_destinatario",
    "conferir_compra_gov",
    "conferir_endereco",
    "conferir_municipio",
    "conferir_pagamento_antecipado",
    "conferir_pgto_vinc",
    "decimal_leiaute",
    "escrever_agregadora",
    "escrever_autxml",
    "escrever_compra_gov",
    "escrever_contingencia",
    "escrever_dest",
    "escrever_endereco",
    "escrever_infadic",
    "escrever_pag_antecipado",
    "escrever_pgto_vinc",
    "escrever_proc_ref",
    "escrever_resp_tec",
    "escrever_supl",
    "montar_chave",
    "motivo_da_chave",
    "opcional",
    "sign_do_certificado",
    "sub",
]
