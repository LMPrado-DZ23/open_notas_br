"""Gerador de XML do CT-e OS 4.00 (modelo 67), modal rodoviário, validado no XSD oficial.

Ordem dos elementos: a do `TCTeOS` em `cteTiposBasico_v4.00.xsd` e a do `rodoOS` em
`cteModalRodoviarioOS_v4.00.xsd`. Nenhum valor fiscal é decidido aqui: CFOP, natureza da operação, CRT,
indicador de IE do tomador, componentes, ICMS e tributos federais vêm do chamador, como no CT-e 57 — este
módulo não calcula tributo nem aplica alíquota.

As regras de `validar_regras` são as do MOC 4.00, Anexo I, item 2.2 (validação do CT-e OS) que dá para
conferir **sem** consultar a base da SEFAZ. Cada mensagem cita o código de rejeição. Regras que dependem de
cadastro, de outro documento autorizado ou de tabela que o repositório não tem (ordem de percurso por divisa,
lista de CFOP de transporte, QR Code) ficam com o autorizador.

Escopo deliberado: CT-e OS **normal** (`tpCTe=0`), modal **rodoviário**, emissão normal (`tpEmis=1`), contingência
off-line (`tpEmis` 2, com `dhCont`/`xJust` e `sign` no QR Code; NT CT-e 2026.004 v1.02 §6, H004/H005 e H131/H133)
ou na SVC (`tpEmis` 7 SVC-RS e 8 SVC-SP, MOC CT-e 4.00 §11.2 c) e §11.3.3; SVC só aceita CT-e normal, Anexo I
H009). EPEC (`tpEmis` 4) nunca existiu no modelo 67 ("Aplicável ao modelo 57", §11.2 d) e §11.3.4). Complementar,
substituição, GTV-e, IBS/CBS, seguro, cobrança e autorizados ao XML não são gerados.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from lxml import etree

from app.contingencia.assinatura import assinar_chave
from app.core.fiscal import dh_emi
from app.cte import EMISSAO_OFFLINE, conferir_dhcont_xjust, qrcode
from app.cteos import MODELO, NS, VERSAO, TipoServicoOS, validar
from app.nfe.responsavel_tecnico import ResponsavelTecnico
from notasbr.chave import ChaveAcesso, codigo_uf
from notasbr.erros import ChaveInvalida

#: Teto de `vTPrest` da regra 650 do Anexo I ("R$ 9.999.999,99").
LIMITE_VALOR_PRESTACAO = Decimal("9999999.99")
#: Tolerância da regra 675 (ICMS = base x alíquota), "R$ 0,01 para mais ou para menos".
TOLERANCIA_ICMS = Decimal("0.01")
#: Faixa de série reservada (regra 670 do Anexo I).
SERIES_RESERVADAS = range(890, 900)
#: `TUf` aceita `EX` (exterior); as regras de operação interna/interestadual excluem esse caso.
UF_EXTERIOR = "EX"
#: `tpEmis` emitidos: normal, off-line e SVC-RS/SVC-SP. Sem EPEC no modelo 67 (MOC CT-e 4.00 §11.3.4).
FORMAS_DE_EMISSAO = ("1", EMISSAO_OFFLINE, "7", "8")


def _sub(pai: etree._Element, tag: str, texto: object | None = None) -> etree._Element:
    el = etree.SubElement(pai, f"{{{NS}}}{tag}")
    if texto is not None:
        el.text = str(texto)
    return el


def _opcional(pai: etree._Element, tag: str, texto: object | None) -> None:
    """Campo opcional: ausente fica ausente, nunca vira zero nem texto vazio."""
    if texto is not None:
        _sub(pai, tag, texto)


def _decimal(valor: Decimal, casas: int, *, campo: str) -> str:
    """Formata sem arredondar: valor com mais casas do que o leiaute aceita é erro do pedido."""
    if not valor.is_finite():
        raise ValueError(f"{campo}: valor numérico inválido")
    if int(valor.as_tuple().exponent) < -casas:
        raise ValueError(f"{campo}: no máximo {casas} casas decimais (recebido {valor})")
    if valor < 0:
        raise ValueError(f"{campo}: valor negativo não é aceito pelo leiaute")
    return f"{valor:.{casas}f}"


def _dinheiro(valor: Decimal, campo: str) -> str:
    return _decimal(valor, 2, campo=campo)


def _dinheiro_opcional(valor: Decimal | None, campo: str) -> str | None:
    return None if valor is None else _dinheiro(valor, campo)


# ---------------------------------------------------------------------------
# Domínio
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Endereco:
    logradouro: str
    numero: str
    bairro: str
    municipio_ibge: str
    municipio: str
    uf: str
    complemento: str | None = None
    cep: str | None = None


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
class Local:
    """Município de início ou fim da prestação (`cMunIni/xMunIni/UFIni`, `cMunFim/xMunFim/UFFim`)."""

    municipio_ibge: str
    municipio: str
    uf: str


@dataclass(frozen=True, slots=True)
class Componente:
    nome: str
    valor: Decimal


@dataclass(frozen=True, slots=True)
class Icms00:
    base: Decimal
    aliquota: Decimal
    valor: Decimal
    grupo: Literal["ICMS00"] = "ICMS00"

    def campos(self) -> tuple[tuple[str, str | None], ...]:
        return (
            ("CST", "00"),
            ("vBC", _dinheiro(self.base, "ICMS00/vBC")),
            ("pICMS", _dinheiro(self.aliquota, "ICMS00/pICMS")),
            ("vICMS", _dinheiro(self.valor, "ICMS00/vICMS")),
        )


@dataclass(frozen=True, slots=True)
class Icms20:
    reducao_base: Decimal
    base: Decimal
    aliquota: Decimal
    valor: Decimal
    grupo: Literal["ICMS20"] = "ICMS20"

    def campos(self) -> tuple[tuple[str, str | None], ...]:
        return (
            ("CST", "20"),
            ("pRedBC", _dinheiro(self.reducao_base, "ICMS20/pRedBC")),
            ("vBC", _dinheiro(self.base, "ICMS20/vBC")),
            ("pICMS", _dinheiro(self.aliquota, "ICMS20/pICMS")),
            ("vICMS", _dinheiro(self.valor, "ICMS20/vICMS")),
        )


@dataclass(frozen=True, slots=True)
class Icms45:
    """CST 40 (isenção), 41 (não tributado) ou 51 (diferido): o grupo não leva valores."""

    cst: Literal["40", "41", "51"]
    grupo: Literal["ICMS45"] = "ICMS45"

    def campos(self) -> tuple[tuple[str, str | None], ...]:
        return (("CST", self.cst),)


@dataclass(frozen=True, slots=True)
class Icms90:
    base: Decimal
    aliquota: Decimal
    valor: Decimal
    reducao_base: Decimal | None = None
    credito: Decimal | None = None
    grupo: Literal["ICMS90"] = "ICMS90"

    def campos(self) -> tuple[tuple[str, str | None], ...]:
        return (
            ("CST", "90"),
            ("pRedBC", _dinheiro_opcional(self.reducao_base, "ICMS90/pRedBC")),
            ("vBC", _dinheiro(self.base, "ICMS90/vBC")),
            ("pICMS", _dinheiro(self.aliquota, "ICMS90/pICMS")),
            ("vICMS", _dinheiro(self.valor, "ICMS90/vICMS")),
            ("vCred", _dinheiro_opcional(self.credito, "ICMS90/vCred")),
        )


@dataclass(frozen=True, slots=True)
class IcmsOutraUF:
    base: Decimal
    aliquota: Decimal
    valor: Decimal
    reducao_base: Decimal | None = None
    grupo: Literal["ICMSOutraUF"] = "ICMSOutraUF"

    def campos(self) -> tuple[tuple[str, str | None], ...]:
        return (
            ("CST", "90"),
            ("pRedBCOutraUF", _dinheiro_opcional(self.reducao_base, "ICMSOutraUF/pRedBCOutraUF")),
            ("vBCOutraUF", _dinheiro(self.base, "ICMSOutraUF/vBCOutraUF")),
            ("pICMSOutraUF", _dinheiro(self.aliquota, "ICMSOutraUF/pICMSOutraUF")),
            ("vICMSOutraUF", _dinheiro(self.valor, "ICMSOutraUF/vICMSOutraUF")),
        )


@dataclass(frozen=True, slots=True)
class IcmsSN:
    """Simples Nacional: `CST 90` com `indSN=1`, sem valores (o XSD fixa os dois)."""

    grupo: Literal["ICMSSN"] = "ICMSSN"

    def campos(self) -> tuple[tuple[str, str | None], ...]:
        return (("CST", "90"), ("indSN", "1"))


Icms = Icms00 | Icms20 | Icms45 | Icms90 | IcmsOutraUF | IcmsSN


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
    descricao_servico: str
    componentes: tuple[Componente, ...] = ()
    tomador: Tomador | None = None
    inicio: Local | None = None
    fim: Local | None = None
    percurso: tuple[str, ...] = ()
    tributos_federais: TributosFederais | None = None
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


# ---------------------------------------------------------------------------
# Regras locais (Anexo I, item 2.2)
# ---------------------------------------------------------------------------


def _validar_chave(dados: DadosCTeOS) -> ChaveAcesso:
    if len(dados.chave) != 44 or not dados.chave.isdigit():
        raise ValueError("chave do CT-e OS precisa ter 44 dígitos")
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


def _validar_icms(icms: Icms) -> None:
    """Regra 675: valor do ICMS = base x alíquota, com tolerância de R$ 0,01 para mais ou para menos."""
    if isinstance(icms, Icms45 | IcmsSN):
        return
    esperado = icms.base * icms.aliquota / Decimal(100)
    if abs(esperado - icms.valor) > TOLERANCIA_ICMS:
        raise ValueError(
            f"rejeição 675: valor do ICMS ({icms.valor}) não corresponde à base x alíquota ({esperado})"
        )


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
        if fretamento.dh_viagem <= dados.data_emissao:
            raise ValueError(
                "data e hora da viagem devem ser superiores à data de emissão do CT-e OS"
            )


def _validar_pessoas(dados: DadosCTeOS, modal: ModalRodoviarioOS) -> None:
    """Regras do transporte de pessoas no rodoviário (751, 752, 839, 840 e fretamento obrigatório)."""
    if dados.inicio is None or dados.fim is None:
        raise ValueError(
            "rejeições 751/752: UF e município de início e fim da prestação são obrigatórios "
            "para transporte de pessoas"
        )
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
    tomador = dados.tomador
    if tomador is not None and tomador.cnpj is not None:
        federais = dados.tributos_federais
        if federais is None or federais.inss is None:
            raise ValueError(
                "rejeição 760: INSS deve ser informado para tomador pessoa jurídica no transporte de pessoas"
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

    if dados.valor_total > LIMITE_VALOR_PRESTACAO:
        raise ValueError(
            "rejeição 650: valor total do serviço superior ao limite de R$ 9.999.999,99"
        )
    if dados.valor_receber > dados.valor_total:
        raise ValueError(
            "rejeição 531: valor a receber deve ser menor ou igual ao valor da prestação"
        )
    _validar_icms(dados.icms)

    servico = dados.tipo_servico
    if dados.tomador is not None:
        _validar_tomador(dados.tomador)
    elif servico in (TipoServicoOS.PESSOAS, TipoServicoOS.VALORES):
        raise ValueError(
            "rejeição 757: o tomador do serviço deve ser informado para transporte de pessoas e valores"
        )

    modal = dados.modal
    if modal is None:
        if servico is not TipoServicoOS.VALORES:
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

    if servico is TipoServicoOS.EXCESSO_BAGAGEM and not dados.documentos_referenciados:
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
    return chave


# ---------------------------------------------------------------------------
# Montagem do XML
# ---------------------------------------------------------------------------


def _endereco(pai: etree._Element, tag: str, endereco: Endereco) -> etree._Element:
    el = _sub(pai, tag)
    _sub(el, "xLgr", endereco.logradouro)
    _sub(el, "nro", endereco.numero)
    _opcional(el, "xCpl", endereco.complemento)
    _sub(el, "xBairro", endereco.bairro)
    _sub(el, "cMun", endereco.municipio_ibge)
    _sub(el, "xMun", endereco.municipio)
    _opcional(el, "CEP", endereco.cep)
    _sub(el, "UF", endereco.uf)
    return el


def _ide(inf: etree._Element, dados: DadosCTeOS, chave: ChaveAcesso) -> None:
    ide = _sub(inf, "ide")
    _sub(ide, "cUF", chave.c_uf)
    _sub(ide, "cCT", chave.c_nf)
    _sub(ide, "CFOP", dados.cfop)
    _sub(ide, "natOp", dados.natureza_operacao)
    _sub(ide, "mod", MODELO)
    _sub(ide, "serie", dados.serie)
    _sub(ide, "nCT", dados.numero)
    _sub(ide, "dhEmi", dh_emi(dados.data_emissao))
    _sub(ide, "tpImp", dados.formato_impressao)
    # O pedido decide a forma de emissão; `_validar_chave` já garantiu que a chave traz o mesmo `tpEmis`.
    _sub(ide, "tpEmis", dados.tipo_emissao)
    _sub(ide, "cDV", chave.dv)
    _sub(ide, "tpAmb", dados.ambiente)
    _sub(ide, "tpCTe", "0")
    _sub(ide, "procEmi", "0")
    _sub(ide, "verProc", "open-notas-br")
    # Município de envio = o do emitente, como no CT-e 57 deste projeto.
    _sub(ide, "cMunEnv", dados.emitente.endereco.municipio_ibge)
    _sub(ide, "xMunEnv", dados.emitente.endereco.municipio)
    _sub(ide, "UFEnv", dados.emitente.endereco.uf)
    _sub(ide, "modal", "01")
    _sub(ide, "tpServ", dados.tipo_servico.value)
    _sub(ide, "indIEToma", dados.ind_ie_tomador)
    if dados.inicio is not None:
        _sub(ide, "cMunIni", dados.inicio.municipio_ibge)
        _sub(ide, "xMunIni", dados.inicio.municipio)
        _sub(ide, "UFIni", dados.inicio.uf)
    if dados.fim is not None:
        _sub(ide, "cMunFim", dados.fim.municipio_ibge)
        _sub(ide, "xMunFim", dados.fim.municipio)
        _sub(ide, "UFFim", dados.fim.uf)
    for uf in dados.percurso:
        _sub(_sub(ide, "infPercurso"), "UFPer", uf)
    if dados.dh_cont is not None:
        _sub(ide, "dhCont", dh_emi(dados.dh_cont))
        _sub(ide, "xJust", dados.justificativa)


def _emitente(inf: etree._Element, emitente: Emitente) -> None:
    emit = _sub(inf, "emit")
    _sub(emit, "CNPJ", emitente.cnpj)
    _sub(emit, "IE", emitente.ie)
    _sub(emit, "xNome", emitente.nome)
    _opcional(emit, "xFant", emitente.nome_fantasia)
    ender = _endereco(emit, "enderEmit", emitente.endereco)
    _opcional(ender, "fone", emitente.fone)
    _sub(emit, "CRT", emitente.crt)


def _tomador(inf: etree._Element, tomador: Tomador) -> None:
    toma = _sub(inf, "toma")
    _opcional(toma, "CNPJ", tomador.cnpj)
    _opcional(toma, "CPF", tomador.cpf)
    _opcional(toma, "IE", tomador.ie)
    _sub(toma, "xNome", tomador.nome)
    _opcional(toma, "xFant", tomador.nome_fantasia)
    _opcional(toma, "fone", tomador.fone)
    _endereco(toma, "enderToma", tomador.endereco)
    _opcional(toma, "email", tomador.email)


def _impostos(inf: etree._Element, dados: DadosCTeOS) -> None:
    imp = _sub(inf, "imp")
    grupo = _sub(_sub(imp, "ICMS"), dados.icms.grupo)
    for tag, valor in dados.icms.campos():
        _opcional(grupo, tag, valor)
    _opcional(imp, "vTotTrib", _dinheiro_opcional(dados.valor_total_tributos, "vTotTrib"))
    _opcional(imp, "infAdFisco", dados.informacoes_fisco)
    federais = dados.tributos_federais
    if federais is not None:
        trib = _sub(imp, "infTribFed")
        _opcional(trib, "vPIS", _dinheiro_opcional(federais.pis, "vPIS"))
        _opcional(trib, "vCOFINS", _dinheiro_opcional(federais.cofins, "vCOFINS"))
        _opcional(trib, "vIR", _dinheiro_opcional(federais.ir, "vIR"))
        _opcional(trib, "vINSS", _dinheiro_opcional(federais.inss, "vINSS"))
        _opcional(trib, "vCSLL", _dinheiro_opcional(federais.csll, "vCSLL"))


def _modal(norm: etree._Element, modal: ModalRodoviarioOS) -> None:
    inf_modal = _sub(norm, "infModal")
    inf_modal.set("versaoModal", VERSAO)
    rodo = _sub(inf_modal, "rodoOS")
    _opcional(rodo, "TAF", modal.taf)
    _opcional(rodo, "NroRegEstadual", modal.nro_reg_estadual)
    if modal.veiculo is not None:
        veic = _sub(rodo, "veic")
        _sub(veic, "placa", modal.veiculo.placa)
        _opcional(veic, "RENAVAM", modal.veiculo.renavam)
        _opcional(veic, "UF", modal.veiculo.uf)
    if modal.fretamento is not None:
        fret = _sub(rodo, "infFretamento")
        _sub(fret, "tpFretamento", modal.fretamento.tipo)
        if modal.fretamento.dh_viagem is not None:
            _sub(fret, "dhViagem", dh_emi(modal.fretamento.dh_viagem))


def _normal(inf: etree._Element, dados: DadosCTeOS) -> None:
    norm = _sub(inf, "infCTeNorm")
    servico = _sub(norm, "infServico")
    _sub(servico, "xDescServ", dados.descricao_servico)
    if dados.quantidade is not None:
        _sub(_sub(servico, "infQ"), "qCarga", _decimal(dados.quantidade, 4, campo="qCarga"))
    for documento in dados.documentos_referenciados:
        ref = _sub(norm, "infDocRef")
        if documento.chave_bpe is not None:
            _sub(ref, "chBPe", documento.chave_bpe)
            continue
        _sub(ref, "nDoc", documento.numero)
        _opcional(ref, "serie", documento.serie)
        _opcional(ref, "subserie", documento.subserie)
        _sub(ref, "dEmi", documento.data_emissao.isoformat() if documento.data_emissao else None)
        _opcional(ref, "vDoc", _dinheiro_opcional(documento.valor, "infDocRef/vDoc"))
    if dados.modal is not None:
        _modal(norm, dados.modal)


def gerar(dados: DadosCTeOS) -> etree._Element:
    """Monta o `CTeOS` **sem** assinatura. O XSD exige `Signature`: use `gerar_assinado` para o documento."""
    chave = validar_regras(dados)

    raiz = etree.Element(f"{{{NS}}}CTeOS", nsmap={None: NS})
    raiz.set("versao", VERSAO)
    inf = _sub(raiz, "infCte")
    inf.set("versao", VERSAO)
    inf.set("Id", f"CTe{dados.chave}")

    _ide(inf, dados, chave)
    if dados.observacoes is not None:
        _sub(_sub(inf, "compl"), "xObs", dados.observacoes)
    _emitente(inf, dados.emitente)
    if dados.tomador is not None:
        _tomador(inf, dados.tomador)

    vprest = _sub(inf, "vPrest")
    _sub(vprest, "vTPrest", _dinheiro(dados.valor_total, "vTPrest"))
    _sub(vprest, "vRec", _dinheiro(dados.valor_receber, "vRec"))
    for componente in dados.componentes:
        comp = _sub(vprest, "Comp")
        _sub(comp, "xNome", componente.nome)
        _sub(comp, "vComp", _dinheiro(componente.valor, "Comp/vComp"))

    _impostos(inf, dados)
    _normal(inf, dados)
    # `infRespTec` fecha o `infCte` (depois de `autXML`); `hashCSRT` sem cálculo definido para o CT-e OS.
    if dados.responsavel_tecnico is not None:
        resp = _sub(inf, "infRespTec")
        for tag, valor in dados.responsavel_tecnico.campos_sem_csrt().items():
            _sub(resp, tag, valor)
    # Regra H128 (rejeição 850): `infCTeSupl` depois de `infCte`, antes da assinatura (MOC §9.2.1 e §9.4).
    qr = qrcode.montar(
        chave=dados.chave,
        ambiente=dados.ambiente,
        uf=dados.emitente.endereco.uf,
        sign=dados.sign_qrcode,
    )
    _sub(_sub(raiz, "infCTeSupl"), "qrCodCTe", qr)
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
