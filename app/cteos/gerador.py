"""Gerador de XML do CT-e OS 4.00 (modelo 67), modal rodoviário, validado no XSD oficial.

Ordem dos elementos: a do `TCTeOS` em `cteTiposBasico_v4.00.xsd` e a do `rodoOS` em
`cteModalRodoviarioOS_v4.00.xsd`. Nenhum valor fiscal é decidido aqui: CFOP, natureza da operação, CRT,
indicador de IE do tomador, componentes, ICMS e tributos federais vêm do chamador, como no CT-e 57 — este
módulo não calcula tributo nem aplica alíquota.

As regras de `validar_regras` são as do MOC 4.00, Anexo I, item 2.2 (validação do CT-e OS) que dá para
conferir **sem** consultar a base da SEFAZ. Cada mensagem cita o código de rejeição. As de município, CFOP, tomador,
fim da prestação e BP-e referenciado estão em `app.cteos.grupo_h`. Regras que dependem de cadastro, de outro documento
autorizado ou de tabela que o repositório não tem (ordem de percurso por divisa, 753) ficam com o autorizador.

Escopo: CT-e OS normal, complementar e de substituição (`tpCTe` 0, 1 e 3; regras e grupos em `app.cteos.grupos`), modal
**rodoviário**, emissão normal (`tpEmis=1`), contingência
off-line (`tpEmis` 2, com `dhCont`/`xJust` e `sign` no QR Code; NT CT-e 2026.004 v1.02 §6, H004/H005 e H131/H133)
ou na SVC (`tpEmis` 7 SVC-RS e 8 SVC-SP, MOC CT-e 4.00 §11.2 c) e §11.3.3; SVC só aceita CT-e normal, Anexo I
H009). EPEC (`tpEmis` 4) nunca existiu no modelo 67 ("Aplicável ao modelo 57", §11.2 d) e §11.3.4).

IBS/CBS (`imp/IBSCBS`, tipo `TTribCTe`, o mesmo do CT-e 57): `gIBSCBS`, `gTribSN`, `gEstornoCred`, `vTotDFe`,
`emit/tpRegimeIBSCBS` e `vPrest/vTPrestLiq` vêm do pedido e são conferidos por `app.cte.ibscbs` (contas, tabelas com a
coluna CT-e OS, 1055, 360, 365, 531 e as do regime). Opcionais: a exigência do grupo (310) é "Futura", sem data. Não
montados, como no CT-e 57: `gCompraGov`, `gALCZFMCBS` (e `ISUFEmit`), `gPagAntecipado` e `gMultaJuros`.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from lxml import etree

from app.contingencia.assinatura import assinar_chave
from app.core.ambiente import ambiente_fiscal
from app.core.fiscal import dh_emi, em_brasilia
from app.cte import EMISSAO_OFFLINE, conferir_dhcont_xjust, qrcode
from app.cte import ibscbs as reforma
from app.cte.comum import (
    LIMITE_VALOR_PRESTACAO,
    SERIES_RESERVADAS,
    UF_EXTERIOR,
    Componente,
    Desoneracao,
    Endereco,
    Icms00,
    Icms20,
    Icms45,
    Icms90,
    IcmsOutraUF,
    IcmsSN,
    IcmsUFFim,
    Local,
    conferir_autorizados,
    dinheiro,
    dinheiro_opcional,
    endereco_xml,
    icms_xml,
    opcional,
    sub,
    validar_icms,
)
from app.cte.comum import IcmsOS as Icms
from app.cte.comum import decimal_formatado as _decimal
from app.cteos import MODELO, NS, VERSAO, TipoServicoOS, grupo_h, grupos, validar
from app.db.models.enums import AmbienteFiscal
from app.nfe.responsavel_tecnico import ResponsavelTecnico
from notasbr.cadastros import cnpj_valido, exigir_cnpj_alfa_vigente
from notasbr.chave import MENSAGEM_CHAVE_INVALIDA, ChaveAcesso, codigo_uf, forma_chave
from notasbr.erros import ChaveInvalida

#: `tpEmis` emitidos: normal, off-line e SVC-RS/SVC-SP. Sem EPEC no modelo 67 (MOC CT-e 4.00 §11.3.4).
FORMAS_DE_EMISSAO = ("1", EMISSAO_OFFLINE, "7", "8")

# ---------------------------------------------------------------------------
# Domínio (endereço, local, componente e ICMS vêm de `app.cte.comum`)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Emitente:
    cnpj: str
    ie: str
    nome: str
    #: `CRT` informado pelo emitente (1, 2, 3 ou 4 no XSD). Não há palpite de regime aqui.
    crt: str
    endereco: Endereco
    nome_fantasia: str | None = None
    fone: str | None = None
    #: `tpRegimeIBSCBS` (NT CT-e 2026.005 SN v1.01, §3 e §4).
    regime_ibscbs: str | None = None


@dataclass(frozen=True, slots=True)
class Tomador:
    nome: str
    endereco: Endereco
    cnpj: str | None = None
    cpf: str | None = None
    ie: str | None = None
    nome_fantasia: str | None = None
    fone: str | None = None
    email: str | None = None


@dataclass(frozen=True, slots=True)
class TributosFederais:
    """`imp/infTribFed`. Valores informados pelo chamador; ausente fica ausente."""

    pis: Decimal | None = None
    cofins: Decimal | None = None
    ir: Decimal | None = None
    inss: Decimal | None = None
    csll: Decimal | None = None


@dataclass(frozen=True, slots=True)
class DocumentoReferenciado:
    """`infCTeNorm/infDocRef`: documento não eletrônico (`nDoc`...) **ou** BP-e (`chBPe`)."""

    chave_bpe: str | None = None
    numero: str | None = None
    data_emissao: date | None = None
    serie: str | None = None
    subserie: str | None = None
    valor: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Veiculo:
    placa: str
    renavam: str | None = None
    uf: str | None = None


@dataclass(frozen=True, slots=True)
class Fretamento:
    """`rodoOS/infFretamento`: `tipo` 1 = eventual, 2 = contínuo (documentação do XSD)."""

    tipo: Literal["1", "2"]
    dh_viagem: datetime | None = None


@dataclass(frozen=True, slots=True)
class ModalRodoviarioOS:
    """`rodoOS`: TAF (fretamento interestadual, ANTT) **ou** número do registro estadual."""

    taf: str | None = None
    nro_reg_estadual: str | None = None
    veiculo: Veiculo | None = None
    fretamento: Fretamento | None = None


@dataclass(frozen=True, slots=True)
class DadosCTeOS:
    numero: int
    serie: int
    chave: str
    #: `tpAmb`: "1" produção, "2" homologação.
    ambiente: str
    tipo_servico: TipoServicoOS
    cfop: str
    natureza_operacao: str
    data_emissao: datetime
    ind_ie_tomador: str
    emitente: Emitente
    valor_total: Decimal
    valor_receber: Decimal
    icms: Icms
    #: `infServico/xDescServ`: obrigatório no normal e na substituição; o complementar não tem `infCTeNorm`.
    descricao_servico: str | None = None
    componentes: tuple[Componente, ...] = ()
    tomador: Tomador | None = None
    inicio: Local | None = None
    fim: Local | None = None
    percurso: tuple[str, ...] = ()
    tributos_federais: TributosFederais | None = None
    ibscbs: reforma.IbsCbs | None = None
    #: `imp/vTotDFe`: obrigatório com `ibscbs` (rejeição 360).
    valor_total_dfe: Decimal | None = None
    #: `vPrest/vTPrestLiq`: valor da prestação sem tributos (NT CT-e 2026.004 v1.02, §2). Sem conta na NT.
    valor_liquido: Decimal | None = None
    valor_total_tributos: Decimal | None = None
    informacoes_fisco: str | None = None
    quantidade: Decimal | None = None
    modal: ModalRodoviarioOS | None = None
    documentos_referenciados: tuple[DocumentoReferenciado, ...] = ()
    observacoes: str | None = None
    #: `tpImp` do DACTE OS: "1" retrato, "2" paisagem.
    formato_impressao: str = "1"
    #: `tpEmis` (`FORMAS_DE_EMISSAO`); tem de ser o mesmo da chave.
    tipo_emissao: str = "1"
    #: `dhCont`/`xJust`: só no off-line, e obrigatórios nele (`app.cte.conferir_dhcont_xjust`).
    dh_cont: datetime | None = None
    justificativa: str | None = None
    #: `sign` do QR Code no off-line (RSA-SHA1 da chave); `gerar_assinado` o produz com o certificado.
    sign_qrcode: str | None = None
    #: `infRespTec` do tenant (V7 §10.10). `None` = tenant sem os dados: o grupo não sai. Nunca leva CSRT.
    responsavel_tecnico: ResponsavelTecnico | None = None
    #: `verProc`: sem valor, a deste serviço.
    versao_processo: str | None = None
    #: `imp/ICMSUFFim`: partilha com a UF de término (Anexo I, CT-e OS, item 124).
    icms_uf_fim: IcmsUFFim | None = None
    #: `tpCTe`: 0 normal, 1 complementar, 3 substituição.
    tipo_cte: str = grupos.NORMAL
    #: `infCteComp/chCTe`: os CT-e OS complementados (`tpCTe` 1).
    chaves_complementadas: tuple[str, ...] = ()
    #: `infCteSub/chCte`: o CT-e OS substituído (`tpCTe` 3).
    chave_substituido: str | None = None
    #: `refCTeCanc`: CT-e OS cancelado que este refaz, só no transporte de valores.
    chave_cancelado: str | None = None
    seguros: tuple[grupos.Seguro, ...] = ()
    cobranca: grupos.Cobranca | None = None
    gtves: tuple[grupos.GTVe, ...] = ()
    #: `autXML`: CNPJ ou CPF autorizados a baixar o XML.
    autorizados_xml: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Regras locais (Anexo I, item 2.2)
# ---------------------------------------------------------------------------


def _validar_chave(dados: DadosCTeOS) -> ChaveAcesso:
    if not forma_chave(dados.chave):
        raise ValueError(f"chave do CT-e OS: {MENSAGEM_CHAVE_INVALIDA}")
    try:
        chave = ChaveAcesso.parse(dados.chave)
    except ChaveInvalida as exc:
        raise ValueError("chave do CT-e OS inválida: dígito verificador ou formato") from exc
    if chave.modelo != str(MODELO):
        raise ValueError("chave de acesso inválida: modelo diferente de 67")
    if chave.serie_int != dados.serie or chave.numero_int != dados.numero:
        raise ValueError("série/número do CT-e OS divergem da chave de acesso")
    if chave.cnpj != dados.emitente.cnpj:
        raise ValueError("CNPJ do emitente diverge da chave de acesso")
    # `CnpjAlfanumericoNaoAceito` é `ValueError`: a rota a converte em 422 `CNPJ_ALFANUMERICO_NAO_ACEITO`.
    if not cnpj_valido(dados.emitente.cnpj):
        raise ValueError("CNPJ do emitente inválido: o dígito verificador não confere")
    tomador = dados.tomador.cnpj if dados.tomador else None
    for cnpj in (dados.emitente.cnpj, tomador):
        # O dígito do CNPJ do tomador é a rejeição 444 do grupo H (`grupo_h`), que volta junto com as outras.
        if cnpj is None or not cnpj_valido(cnpj):
            continue
        exigir_cnpj_alfa_vigente(
            cnpj, ambiente=dados.ambiente, quando=dados.data_emissao.date(), documento="CT-e OS"
        )
    if dados.tipo_emissao not in FORMAS_DE_EMISSAO:
        raise ValueError(
            f"tpEmis {dados.tipo_emissao!r} não é emitido no CT-e OS: só 1 (normal), 2 (off-line), 7 (SVC-RS) e 8 (SVC-SP); "
            "EPEC é só do modelo 57 (MOC CT-e 4.00 §11.3.4)"
        )
    if chave.tp_emis != dados.tipo_emissao:
        raise ValueError(
            f"tpEmis da chave ({chave.tp_emis}) diverge da forma de emissão ({dados.tipo_emissao}): o tpEmis faz "
            "parte da chave de acesso"
        )
    if chave.c_uf != codigo_uf(dados.emitente.endereco.uf):
        raise ValueError("rejeição 247: UF do emitente diverge da UF da chave de acesso")
    conferir_dhcont_xjust(
        tipo_emissao=dados.tipo_emissao,
        dh_cont=dados.dh_cont,
        justificativa=dados.justificativa,
        emissao=dados.data_emissao,
    )
    return chave


def _validar_tomador(tomador: Tomador) -> None:
    if (tomador.cnpj is None) == (tomador.cpf is None):
        raise ValueError("tomador exige exatamente um documento: CNPJ ou CPF")


def _validar_modal(dados: DadosCTeOS, modal: ModalRodoviarioOS) -> None:
    if (modal.taf is None) == (modal.nro_reg_estadual is None):
        raise ValueError("rodoOS exige exatamente um: TAF ou NroRegEstadual")
    fretamento = modal.fretamento
    if fretamento is None:
        return
    if fretamento.tipo == "1" and fretamento.dh_viagem is None:
        raise ValueError("data e hora da viagem devem ser informadas para fretamento eventual")
    if fretamento.dh_viagem is not None:
        if fretamento.dh_viagem.tzinfo is None:
            raise ValueError("dhViagem precisa de fuso horário")
        # H026 (838) é só do CT-e normal: o substituto pode sair depois da viagem.
        if dados.tipo_cte == grupos.NORMAL and fretamento.dh_viagem <= dados.data_emissao:
            raise ValueError(
                "data e hora da viagem devem ser superiores à data de emissão do CT-e OS"
            )


def _validar_pessoas(dados: DadosCTeOS, modal: ModalRodoviarioOS | None) -> None:
    """Regras do transporte de pessoas (751, 752 e 760) e as do rodoviário (839, 840 e fretamento obrigatório), que o
    complementar, sem modal, não tem."""
    if dados.inicio is None or dados.fim is None:
        raise ValueError(
            "rejeições 751/752: UF e município de início e fim da prestação são obrigatórios "
            "para transporte de pessoas"
        )
    tomador = dados.tomador
    if tomador is not None and tomador.cnpj is not None:
        federais = dados.tributos_federais
        if federais is None or federais.inss is None:
            raise ValueError(
                "rejeição 760: INSS deve ser informado para tomador pessoa jurídica no transporte de pessoas"
            )
    if modal is None:
        return
    if modal.fretamento is None:
        raise ValueError("informação do fretamento é obrigatória para transporte de pessoas")
    ufs = (dados.inicio.uf, dados.fim.uf)
    if UF_EXTERIOR not in ufs:
        if ufs[0] == ufs[1] and modal.nro_reg_estadual is None:
            raise ValueError(
                "rejeição 839: número do registro estadual é obrigatório para transporte de pessoas "
                "rodoviário nas operações internas"
            )
        if ufs[0] != ufs[1] and modal.taf is None:
            raise ValueError(
                "rejeição 840: termo de autorização de fretamento (TAF) é obrigatório para transporte "
                "de pessoas rodoviário interestadual"
            )


def validar_regras(dados: DadosCTeOS) -> ChaveAcesso:
    """Aplica as regras locais e devolve a chave interpretada. Levanta `ValueError` com a rejeição."""
    if dados.ambiente not in ("1", "2"):
        raise ValueError(f"ambiente precisa ser '1' ou '2': {dados.ambiente!r}")
    if dados.data_emissao.tzinfo is None:
        raise ValueError("data de emissão precisa de fuso horário")
    if dados.serie in SERIES_RESERVADAS:
        raise ValueError("rejeição 670: série 890-899 é reservada")
    chave = _validar_chave(dados)

    complementar = grupos.conferir(dados)

    # H054: só no normal e na substituição.
    if not complementar and dados.valor_total > LIMITE_VALOR_PRESTACAO:
        raise ValueError(
            "rejeição 650: valor total do serviço superior ao limite de R$ 9.999.999,99"
        )
    validar_icms(dados.icms)
    if dados.icms_uf_fim is not None and (
        dados.inicio is None
        or dados.fim is None
        or dados.inicio.uf == dados.fim.uf
        or dados.ind_ie_tomador != "9"
    ):
        raise ValueError(
            "ICMSUFFim (partilha com a UF de término) só na prestação interestadual a tomador não contribuinte "
            "(indIEToma 9): Anexo I, CT-e OS, item 124"
        )

    servico = dados.tipo_servico
    tomador = dados.tomador
    if tomador is not None:
        _validar_tomador(tomador)
    elif servico in (TipoServicoOS.PESSOAS, TipoServicoOS.VALORES):
        raise ValueError(
            "rejeição 757: o tomador do serviço deve ser informado para transporte de pessoas e valores"
        )

    modal = dados.modal
    if modal is None:
        if servico is not TipoServicoOS.VALORES and not complementar:
            raise ValueError(
                "rejeição 798: os dados do modal devem ser preenchidos para transporte de pessoas "
                "e excesso de bagagem"
            )
    else:
        if servico is TipoServicoOS.VALORES:
            raise ValueError(
                "rejeição 829: grupo infModal não deve ser preenchido para transporte de valores"
            )
        _validar_modal(dados, modal)
    if servico is TipoServicoOS.PESSOAS:
        _validar_pessoas(dados, modal)

    if (
        servico is TipoServicoOS.EXCESSO_BAGAGEM
        and not complementar
        and not dados.documentos_referenciados
    ):
        raise ValueError("os documentos referenciados devem ser informados para excesso de bagagem")
    for documento in dados.documentos_referenciados:
        nao_eletronico = documento.numero is not None or documento.data_emissao is not None
        if (documento.chave_bpe is not None) == nao_eletronico:
            raise ValueError(
                "documento referenciado exige chave do BP-e ou número e data, não os dois"
            )
        if documento.chave_bpe is None and (
            documento.numero is None or documento.data_emissao is None
        ):
            raise ValueError("documento referenciado não eletrônico exige número e data de emissão")
    conferir_autorizados(
        dados.autorizados_xml,
        atores={d for d in (tomador.cnpj, tomador.cpf) if d} if tomador is not None else set(),
        ambiente=dados.ambiente,
        emissao=dados.data_emissao,
    )
    homologacao = ambiente_fiscal(dados.ambiente) is AmbienteFiscal.HOMOLOGACAO
    recusas = grupo_h.recusas(
        grupo_h.PedidoH(
            tipo_servico=servico,
            emissao=dados.data_emissao,
            homologacao=homologacao,
            cfop=dados.cfop,
            ind_ie_tomador=dados.ind_ie_tomador,
            emitente=dados.emitente.endereco,
            tomador=(
                grupo_h.TomadorH(tomador.endereco, tomador.cnpj, tomador.cpf, tomador.ie)
                if tomador is not None
                else None
            ),
            inicio=dados.inicio,
            fim=dados.fim,
            chaves_bpe=[d.chave_bpe for d in dados.documentos_referenciados if d.chave_bpe],
        )
    )
    if recusas:
        raise ValueError("; ".join(str(recusa["regra"]) for recusa in recusas))
    reforma.conferir_documento(
        dados.ibscbs,
        emissao=em_brasilia(dados.data_emissao).date(),
        homologacao=homologacao,
        crt=dados.emitente.crt,
        regime=dados.emitente.regime_ibscbs,
        uf_emitente=dados.emitente.endereco.uf,
        cnpj_emitente=dados.emitente.cnpj,
        tomador=(tomador.cnpj or tomador.cpf) if tomador is not None else None,
        valor_total=dados.valor_total,
        valor_total_dfe=dados.valor_total_dfe,
        valor_receber=dados.valor_receber,
        modelo="cteos",
    )
    return chave


# ---------------------------------------------------------------------------
# Montagem do XML
# ---------------------------------------------------------------------------


def _ide(inf: etree._Element, dados: DadosCTeOS, chave: ChaveAcesso) -> None:
    ide = sub(inf, "ide")
    sub(ide, "cUF", chave.c_uf)
    sub(ide, "cCT", chave.c_nf)
    sub(ide, "CFOP", dados.cfop)
    sub(ide, "natOp", dados.natureza_operacao)
    sub(ide, "mod", MODELO)
    sub(ide, "serie", dados.serie)
    sub(ide, "nCT", dados.numero)
    sub(ide, "dhEmi", dh_emi(dados.data_emissao))
    sub(ide, "tpImp", dados.formato_impressao)
    # O pedido decide a forma de emissão; `_validar_chave` já garantiu que a chave traz o mesmo `tpEmis`.
    sub(ide, "tpEmis", dados.tipo_emissao)
    sub(ide, "cDV", chave.dv)
    sub(ide, "tpAmb", dados.ambiente)
    sub(ide, "tpCTe", dados.tipo_cte)
    sub(ide, "procEmi", "0")
    sub(ide, "verProc", dados.versao_processo or "open-notas-br")
    # Município de envio = o do emitente, como no CT-e 57 deste projeto.
    sub(ide, "cMunEnv", dados.emitente.endereco.municipio_ibge)
    sub(ide, "xMunEnv", dados.emitente.endereco.municipio)
    sub(ide, "UFEnv", dados.emitente.endereco.uf)
    sub(ide, "modal", "01")
    sub(ide, "tpServ", dados.tipo_servico.value)
    sub(ide, "indIEToma", dados.ind_ie_tomador)
    if dados.inicio is not None:
        sub(ide, "cMunIni", dados.inicio.municipio_ibge)
        sub(ide, "xMunIni", dados.inicio.municipio)
        sub(ide, "UFIni", dados.inicio.uf)
    if dados.fim is not None:
        sub(ide, "cMunFim", dados.fim.municipio_ibge)
        sub(ide, "xMunFim", dados.fim.municipio)
        sub(ide, "UFFim", dados.fim.uf)
    for uf in dados.percurso:
        sub(sub(ide, "infPercurso"), "UFPer", uf)
    if dados.dh_cont is not None:
        sub(ide, "dhCont", dh_emi(dados.dh_cont))
        sub(ide, "xJust", dados.justificativa)


def _emitente(inf: etree._Element, emitente: Emitente) -> None:
    emit = sub(inf, "emit")
    sub(emit, "CNPJ", emitente.cnpj)
    sub(emit, "IE", emitente.ie)
    sub(emit, "xNome", emitente.nome)
    opcional(emit, "xFant", emitente.nome_fantasia)
    ender = endereco_xml(emit, "enderEmit", emitente.endereco)
    opcional(ender, "fone", emitente.fone)
    sub(emit, "CRT", emitente.crt)
    opcional(emit, "tpRegimeIBSCBS", emitente.regime_ibscbs)


def _tomador(inf: etree._Element, tomador: Tomador) -> None:
    toma = sub(inf, "toma")
    opcional(toma, "CNPJ", tomador.cnpj)
    opcional(toma, "CPF", tomador.cpf)
    opcional(toma, "IE", tomador.ie)
    sub(toma, "xNome", tomador.nome)
    opcional(toma, "xFant", tomador.nome_fantasia)
    opcional(toma, "fone", tomador.fone)
    endereco_xml(toma, "enderToma", tomador.endereco)
    opcional(toma, "email", tomador.email)


def _impostos(inf: etree._Element, dados: DadosCTeOS) -> None:
    imp = sub(inf, "imp")
    icms_xml(imp, dados.icms)
    opcional(imp, "vTotTrib", dinheiro_opcional(dados.valor_total_tributos, "vTotTrib"))
    opcional(imp, "infAdFisco", dados.informacoes_fisco)
    if dados.icms_uf_fim is not None:
        dados.icms_uf_fim.xml(imp)
    federais = dados.tributos_federais
    if federais is not None:
        trib = sub(imp, "infTribFed")
        opcional(trib, "vPIS", dinheiro_opcional(federais.pis, "vPIS"))
        opcional(trib, "vCOFINS", dinheiro_opcional(federais.cofins, "vCOFINS"))
        opcional(trib, "vIR", dinheiro_opcional(federais.ir, "vIR"))
        opcional(trib, "vINSS", dinheiro_opcional(federais.inss, "vINSS"))
        opcional(trib, "vCSLL", dinheiro_opcional(federais.csll, "vCSLL"))
    if dados.ibscbs is not None:
        reforma.xml(imp, dados.ibscbs)
    opcional(imp, "vTotDFe", dinheiro_opcional(dados.valor_total_dfe, "vTotDFe"))


def _modal(norm: etree._Element, modal: ModalRodoviarioOS) -> None:
    inf_modal = sub(norm, "infModal")
    inf_modal.set("versaoModal", VERSAO)
    rodo = sub(inf_modal, "rodoOS")
    opcional(rodo, "TAF", modal.taf)
    opcional(rodo, "NroRegEstadual", modal.nro_reg_estadual)
    if modal.veiculo is not None:
        veic = sub(rodo, "veic")
        sub(veic, "placa", modal.veiculo.placa)
        opcional(veic, "RENAVAM", modal.veiculo.renavam)
        opcional(veic, "UF", modal.veiculo.uf)
    if modal.fretamento is not None:
        fret = sub(rodo, "infFretamento")
        sub(fret, "tpFretamento", modal.fretamento.tipo)
        if modal.fretamento.dh_viagem is not None:
            sub(fret, "dhViagem", dh_emi(modal.fretamento.dh_viagem))


def _normal(inf: etree._Element, dados: DadosCTeOS) -> None:
    norm = sub(inf, "infCTeNorm")
    servico = sub(norm, "infServico")
    sub(servico, "xDescServ", dados.descricao_servico)
    if dados.quantidade is not None:
        sub(sub(servico, "infQ"), "qCarga", _decimal(dados.quantidade, 4, campo="qCarga"))
    for documento in dados.documentos_referenciados:
        ref = sub(norm, "infDocRef")
        if documento.chave_bpe is not None:
            sub(ref, "chBPe", documento.chave_bpe)
            continue
        sub(ref, "nDoc", documento.numero)
        opcional(ref, "serie", documento.serie)
        opcional(ref, "subserie", documento.subserie)
        sub(ref, "dEmi", documento.data_emissao.isoformat() if documento.data_emissao else None)
        opcional(ref, "vDoc", dinheiro_opcional(documento.valor, "infDocRef/vDoc"))
    grupos.seguros_xml(norm, dados)
    if dados.modal is not None:
        _modal(norm, dados.modal)
    grupos.depois_do_modal_xml(norm, dados)


def gerar(dados: DadosCTeOS) -> etree._Element:
    """Monta o `CTeOS` **sem** assinatura. O XSD exige `Signature`: use `gerar_assinado` para o documento."""
    chave = validar_regras(dados)

    raiz = etree.Element(f"{{{NS}}}CTeOS", nsmap={None: NS})
    raiz.set("versao", VERSAO)
    inf = sub(raiz, "infCte")
    inf.set("versao", VERSAO)
    inf.set("Id", f"CTe{dados.chave}")

    _ide(inf, dados, chave)
    if dados.observacoes is not None:
        sub(sub(inf, "compl"), "xObs", dados.observacoes)
    _emitente(inf, dados.emitente)
    if dados.tomador is not None:
        _tomador(inf, dados.tomador)

    vprest = sub(inf, "vPrest")
    sub(vprest, "vTPrest", dinheiro(dados.valor_total, "vTPrest"))
    opcional(vprest, "vTPrestLiq", dinheiro_opcional(dados.valor_liquido, "vTPrestLiq"))
    sub(vprest, "vRec", dinheiro(dados.valor_receber, "vRec"))
    for componente in dados.componentes:
        comp = sub(vprest, "Comp")
        sub(comp, "xNome", componente.nome)
        sub(comp, "vComp", dinheiro(componente.valor, "Comp/vComp"))

    _impostos(inf, dados)
    if dados.tipo_cte == grupos.COMPLEMENTAR:
        for complementado in dados.chaves_complementadas:
            sub(sub(inf, "infCteComp"), "chCTe", complementado)
    else:
        _normal(inf, dados)
    for documento in dados.autorizados_xml:
        sub(sub(inf, "autXML"), "CNPJ" if len(documento) == 14 else "CPF", documento)
    # `infRespTec` fecha o `infCte` (depois de `autXML`); `hashCSRT` sem cálculo definido para o CT-e OS.
    if dados.responsavel_tecnico is not None:
        resp = sub(inf, "infRespTec")
        for tag, valor in dados.responsavel_tecnico.campos_sem_csrt().items():
            sub(resp, tag, valor)
    # Regra H128 (rejeição 850): `infCTeSupl` depois de `infCte`, antes da assinatura (MOC §9.2.1 e §9.4).
    qr = qrcode.montar(
        chave=dados.chave,
        ambiente=dados.ambiente,
        uf=dados.emitente.endereco.uf,
        sign=dados.sign_qrcode,
    )
    sub(sub(raiz, "infCTeSupl"), "qrCodCTe", qr)
    return raiz


def gerar_assinado(dados: DadosCTeOS, certificado) -> bytes:
    """Gera, assina com a mesma infraestrutura do CT-e 57 e **valida** no XSD (documento e modal)."""
    from app.nfe.assinatura import assinar_nfe

    if dados.tipo_emissao == EMISSAO_OFFLINE:
        # O `sign` é do mesmo certificado que assina o CT-e OS (MOC CT-e 4.00 §9.2.2; NT 2026.004 §6, H133).
        dados = replace(dados, sign_qrcode=assinar_chave(dados.chave, certificado))
    xml = b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(gerar(dados))
    assinado = assinar_nfe(xml, certificado)
    validar(assinado)
    return assinado


__all__ = [
    "Componente",
    "DadosCTeOS",
    "Desoneracao",
    "DocumentoReferenciado",
    "Emitente",
    "Endereco",
    "Fretamento",
    "Icms",
    "Icms00",
    "Icms20",
    "Icms45",
    "Icms90",
    "IcmsOutraUF",
    "IcmsSN",
    "Local",
    "ModalRodoviarioOS",
    "Tomador",
    "TributosFederais",
    "Veiculo",
    "gerar",
    "gerar_assinado",
    "validar_regras",
]
