"""Gerador de XML do CT-e 4.00 (modelo 57), validado no XSD oficial (documento e modal).

**Nenhum valor fiscal é decidido aqui.** CFOP, natureza da operação, tipo do CT-e e do serviço, modal, início e
fim da prestação, `retira`, indicador de IE do tomador, papéis (remetente, expedidor, recebedor, destinatário e
tomador), componentes do valor, ICMS (todos os grupos do `TImp`), partilha com a UF de término, IBS/CBS, carga,
documentos e observações vêm do pedido. Até a versão anterior este módulo escrevia CFOP 5353, ICMS00 a 12%, CRT 3,
`retira` 1, `indIEToma` 1, início no município do emitente e valor da carga igual ao do frete em todo documento;
isso acabou: o que falta é erro do pedido, nunca palpite.

Ordem dos elementos: a do `TCTe` em `cteTiposBasico_v4.00.xsd` (resumo em `docs/cte-ide-ordem.md`) e a do `rodo`
em `cteModalRodoviario_v4.00.xsd`. As regras de `validar_regras` são as do MOC 4.00, Anexo I, item 2.1 (validação
do CT-e), conferíveis **sem** consultar a base da SEFAZ; cada mensagem cita o código de rejeição. As do IBS/CBS
estão em `app.cte.ibscbs`. Ficam com o autorizador as que dependem de cadastro (IE vinculada, habilitação), de
outro documento autorizado (NF-e existente, CT-e anterior) ou de tabela que o repositório não tem (municípios do
IBGE, `cClassTrib`), e a 646 a 649 (razão social literal em homologação).

Forma de emissão (`tpEmis`): 1 normal, 2 contingência off-line (NT CT-e 2026.004 v1.02 §6) e 7/8 SVC-RS/SVC-SP
(MOC CT-e 4.00 §11.3.3). O `tpEmis` faz parte da chave, então a chave tem de trazer o mesmo valor. A SVC só aceita
CT-e normal (`tpCTe` 0, Anexo I G012). No off-line vão `dhCont`/`xJust` (G008/G009) e o QR Code leva o `sign` do
certificado que assina (MOC §9.2.2; G215). EPEC (4) e FS-DA (5) saíram com a NT 2026.004.

Tipos (`tpCTe`): 0 normal, 1 complementar (`infCteComp`, até 10 CT-e, sem `infCTeNorm`) e 3 substituição
(`infCteSub` dentro do `infCTeNorm`). O CT-e Simplificado (5 e 6) é outro documento (`cteSimp_v4.00.xsd`). Modal: só
o rodoviário; os demais recusam com mensagem clara.

O leiaute 4.00 não tem grupo de seguro da carga no CT-e (saiu para o MDF-e); o que existe é `vCargaAverb`, valor da
carga para averbação, levado em `Carga.valor_averbacao`. O CT-e globalizado foi vedado (NT 2026.004 §9, rejeição
1085) e não é gerado.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import cast

from lxml import etree

from app.contingencia.assinatura import assinar_chave
from app.core.ambiente import ambiente_fiscal
from app.core.fiscal import FUSO_BRASILIA, dh_emi
from app.cte import (
    EMISSAO_OFFLINE,
    NS,
    PapelTomador,
    conferir_dhcont_xjust,
    modais,
    qrcode,
    validar,
)
from app.cte import ibscbs as reforma
from app.cte.comum import (
    LIMITE_VALOR_PRESTACAO,
    SERIES_RESERVADAS,
    UF_EXTERIOR,
    Componente,
    Endereco,
    Icms,
    IcmsUFFim,
    Local,
    decimal_formatado,
    dinheiro,
    dinheiro_opcional,
    endereco_xml,
    icms_xml,
    opcional,
    sub,
    validar_icms,
)
from app.db.models.enums import AmbienteFiscal
from app.nfe.responsavel_tecnico import ResponsavelTecnico
from notasbr.cadastros import cnpj_valido, cpf_valido, exigir_cnpj_alfa_vigente
from notasbr.chave import MENSAGEM_CHAVE_INVALIDA, ChaveAcesso, chave_valida, codigo_uf, forma_chave
from notasbr.erros import ChaveInvalida

VERSAO = "4.00"

#: `tpAmb` aceito pelo leiaute: "1" produção, "2" homologação. Não há valor padrão: quem chama decide,
#: e o mesmo valor escolhe o endpoint e o ambiente gravado no banco.
AMBIENTES = ("1", "2")
#: `tpEmis` emitidos: normal, off-line e SVC-RS/SVC-SP.
FORMAS_DE_EMISSAO = ("1", EMISSAO_OFFLINE, "7", "8")
#: `tpCTe` do `TFinCTe`: 0 normal, 1 complementar, 3 substituição. O CT-e Simplificado (5 e 6, NT 2024.002) tem
#: documento próprio (`cteSimp_v4.00.xsd`) e não é gerado aqui.
TIPOS_CTE = ("0", "1", "3")
TIPO_NORMAL, TIPO_COMPLEMENTAR, TIPO_SUBSTITUICAO = TIPOS_CTE
#: `modal` gerados: 01 rodoviário. Os demais (02 aéreo, 03 aquaviário, 04 ferroviário, 05 dutoviário, 06
#: multimodal) têm XSD de modal no pacote, mas não são montados por este motor: recusa com célula pendente.
MODAIS = ("01", "02", "03", "04", "05", "06")
#: `infCteComp` tem de 1 a 10 ocorrências (XSD).
LIMITE_COMPLEMENTADOS = 10
#: `tpServ`: 0 normal, 1 subcontratação, 2 redespacho, 3 redespacho intermediário, 4 serviço vinculado a multimodal.
TIPOS_SERVICO = ("0", "1", "2", "3", "4")
#: Tipos de serviço sem documentos transportados e com expedidor/recebedor obrigatórios (693, 694, 474, 475).
SERVICOS_SEM_DOCUMENTOS = ("3", "4")
#: Tipos de serviço que exigem documentos anteriores (521).
SERVICOS_COM_DOCUMENTO_ANTERIOR = ("1", "2", "3")
#: Serviço vinculado a multimodal (651/814).
SERVICO_VINCULADO_MULTIMODAL = "4"

#: MOC CT-e 4.00, Visão Geral, item 12 ("Relação de CFOP válidos para autorização de CT-e"): regra 676.
CFOP_DE_TRANSPORTE = frozenset(
    {
        "5351", "5352", "5353", "5354", "5355", "5356", "5357", "5359", "5360",
        "5601", "5602", "5603", "5605", "5606", "5932", "5949",
        "6351", "6352", "6353", "6354", "6355", "6356", "6357", "6359", "6360",
        "6603", "6932", "6949",
        "7358", "7949",
    }
)  # fmt: skip
#: Regras 524 e 908: prestação iniciada em UF diversa da do prestador.
CFOP_UF_DIVERSA = frozenset({"5932", "6932"})
#: UFs que não aceitam tomador isento de inscrição (indIEToma=2): NT CT-e 2025.001 v1.14b §15, regra 617.
UFS_SEM_TOMADOR_ISENTO = frozenset(
    {"AM", "BA", "CE", "GO", "MG", "MS", "MT", "PE", "RN", "SE", "SP", "PI", "PA", "RJ"}
)
#: Regra 601: limite de documentos transportados.
LIMITE_DOCUMENTOS = 2000
#: `tpDoc` aceitos em `infOutros` na operação interestadual (regra 813): NC-e SAT (59) e NFC-e (65).
OUTROS_INTERESTADUAIS = frozenset({"59", "65"})
#: `autXML` tem no máximo 10 ocorrências no XSD.
LIMITE_AUTORIZADOS = 10
#: `IE` do tomador isento (regra 482).
ISENTO = "ISENTO"


# ---------------------------------------------------------------------------
# Domínio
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
    #: `IEST`: inscrição do substituto tributário.
    ie_st: str | None = None
    #: `tpRegimeIBSCBS` (NT 2026.005).
    regime_ibscbs: str | None = None


@dataclass(frozen=True, slots=True)
class Pessoa:
    """Remetente, expedidor, recebedor, destinatário ou tomador (`toma4`)."""

    nome: str
    endereco: Endereco
    cnpj: str | None = None
    cpf: str | None = None
    ie: str | None = None
    #: `xFant`: só no remetente e no `toma4`.
    nome_fantasia: str | None = None
    fone: str | None = None
    email: str | None = None
    #: `ISUF`: só no destinatário.
    inscricao_suframa: str | None = None

    @property
    def documento(self) -> str:
        return self.cnpj or self.cpf or ""


@dataclass(frozen=True, slots=True)
class QuantidadeCarga:
    #: `cUnid`: 00 M3, 01 KG, 02 TON, 03 UNIDADE, 04 LITROS, 05 MMBTU.
    unidade: str
    tipo_medida: str
    quantidade: Decimal


@dataclass(frozen=True, slots=True)
class Carga:
    """`infCarga`: valor próprio da carga, nunca o do frete."""

    produto_predominante: str
    quantidades: tuple[QuantidadeCarga, ...]
    valor: Decimal | None = None
    outras_caracteristicas: str | None = None
    valor_averbacao: Decimal | None = None


@dataclass(frozen=True, slots=True)
class DocumentoNFe:
    chave: str
    pin_suframa: str | None = None
    data_prevista: date | None = None


@dataclass(frozen=True, slots=True)
class OutroDocumento:
    """`infOutros`: 00 declaração, 10 dutoviário, 59 CF-e SAT, 65 NFC-e, 99 outros."""

    tipo: str
    descricao: str | None = None
    numero: str | None = None
    data_emissao: date | None = None
    valor: Decimal | None = None
    data_prevista: date | None = None


@dataclass(frozen=True, slots=True)
class DocumentoAnteriorPapel:
    tipo: str
    serie: str
    numero: str
    data_emissao: date
    subserie: str | None = None


@dataclass(frozen=True, slots=True)
class EmissorDocumentoAnterior:
    """`docAnt/emiDocAnt`: quem emitiu os documentos de transporte anteriores."""

    nome: str
    ie: str
    uf: str
    cnpj: str | None = None
    cpf: str | None = None
    chaves_cte: tuple[str, ...] = ()
    papeis: tuple[DocumentoAnteriorPapel, ...] = ()


@dataclass(frozen=True, slots=True)
class Observacao:
    """`ObsCont`/`ObsFisco`: campo livre com identificador (`xCampo`) e texto (`xTexto`)."""

    campo: str
    texto: str


@dataclass(frozen=True, slots=True)
class Substituicao:
    """`infCteSub`: chave do CT-e substituído e, quando for o caso, o indicador de alteração do tomador."""

    chave: str
    altera_tomador: bool = False


@dataclass(frozen=True, slots=True)
class DadosCTe:
    numero: int
    serie: int
    chave: str
    #: `tpAmb`: "1" produção, "2" homologação. Obrigatório, sem padrão.
    ambiente: str
    tipo_cte: str
    cfop: str
    natureza_operacao: str
    data_emissao: datetime
    modal: str
    tipo_servico: str
    inicio: Local
    fim: Local
    #: `retira`: 0 sim, 1 não (o recebedor retira no aeroporto, filial, porto ou estação de destino?).
    retira: str
    ind_ie_tomador: str
    papel_tomador: PapelTomador
    emitente: Emitente
    valor_total: Decimal
    valor_receber: Decimal
    icms: Icms
    #: `infCarga`: obrigatório no normal e na substituição; o complementar não tem `infCTeNorm`.
    carga: Carga | None
    #: RNTRC do modal rodoviário (`infCTeNorm/infModal/rodo`); idem.
    rntrc: str | None
    remetente: Pessoa | None = None
    expedidor: Pessoa | None = None
    recebedor: Pessoa | None = None
    destinatario: Pessoa | None = None
    #: Dados próprios do tomador: só com `papel_tomador` OUTROS (`toma4`).
    tomador: Pessoa | None = None
    detalhe_retira: str | None = None
    componentes: tuple[Componente, ...] = ()
    valor_liquido: Decimal | None = None
    icms_uf_fim: IcmsUFFim | None = None
    ibscbs: reforma.IbsCbs | None = None
    valor_total_tributos: Decimal | None = None
    informacoes_fisco: str | None = None
    valor_total_dfe: Decimal | None = None
    chaves_documentos: tuple[str, ...] = ()
    documentos_nfe: tuple[DocumentoNFe, ...] = ()
    outros_documentos: tuple[OutroDocumento, ...] = ()
    chaves_dce: tuple[str, ...] = ()
    documentos_anteriores: tuple[EmissorDocumentoAnterior, ...] = ()
    chaves_multimodal: tuple[str, ...] = ()
    #: Grupo do modal não rodoviário (`infModal/aereo|aquav|ferrov|duto|multimodal`): `app.cte.modais`. Obrigatório
    #: nos modais 02 a 06 e proibido no 01, que leva só o `rntrc`.
    modal_dados: modais.Modal | None = None
    #: `infCteComp/chCTe`: CT-e complementados (só no `tpCTe` 1).
    chaves_complementadas: tuple[str, ...] = ()
    #: `infCteSub`: CT-e substituído (só no `tpCTe` 3).
    substituicao: Substituicao | None = None
    caracteristica_transporte: str | None = None
    caracteristica_servico: str | None = None
    funcionario_emissor: str | None = None
    origem_calculo: str | None = None
    destino_calculo: str | None = None
    observacoes: str | None = None
    observacoes_contribuinte: tuple[Observacao, ...] = ()
    observacoes_fisco: tuple[Observacao, ...] = ()
    autorizados_xml: tuple[str, ...] = ()
    #: `tpImp` do DACTE: "1" retrato, "2" paisagem.
    formato_impressao: str = "1"
    #: `tpEmis` (`FORMAS_DE_EMISSAO`); tem de ser o mesmo da chave.
    tipo_emissao: str = "1"
    #: `sign` do QR Code no off-line (RSA-SHA1 da chave); `gerar_assinado` o produz com o certificado.
    sign_qrcode: str | None = None
    #: `dhCont`/`xJust`: só no off-line, e obrigatórios nele (`conferir_dhcont_xjust`).
    dh_cont: datetime | None = None
    justificativa: str | None = None
    #: `infRespTec` do tenant (V7 §10.10). `None` = tenant sem os dados: o grupo não sai. Nunca leva CSRT.
    responsavel_tecnico: ResponsavelTecnico | None = None

    @property
    def todos_documentos_nfe(self) -> tuple[DocumentoNFe, ...]:
        """`chaves_documentos` (forma curta) e `documentos_nfe` (com PIN e previsão), na ordem do pedido."""
        return tuple(DocumentoNFe(chave=c) for c in self.chaves_documentos) + self.documentos_nfe


# ---------------------------------------------------------------------------
# Regras locais (Anexo I, item 2.1)
# ---------------------------------------------------------------------------


def _emissao(dados: DadosCTe) -> datetime:
    """Emissão com fuso: sem fuso é a hora de Brasília, como `app.core.fiscal.dh_emi` faz no `dhEmi`."""
    emissao = dados.data_emissao
    return emissao if emissao.tzinfo is not None else emissao.replace(tzinfo=FUSO_BRASILIA)


def _validar_chave(dados: DadosCTe) -> ChaveAcesso:
    if not forma_chave(dados.chave):
        raise ValueError(MENSAGEM_CHAVE_INVALIDA)
    try:
        chave = ChaveAcesso.parse(dados.chave)
    except ChaveInvalida as exc:
        raise ValueError("chave de CT-e inválida: dígito verificador ou formato") from exc
    if chave.modelo != "57":
        raise ValueError("chave de CT-e deve usar modelo 57")
    if dados.tipo_emissao not in FORMAS_DE_EMISSAO:
        raise ValueError(
            f"tpEmis {dados.tipo_emissao!r} não é emitido: só 1 (normal), 2 (off-line), 7 (SVC-RS) e 8 (SVC-SP)"
        )
    if chave.tp_emis != dados.tipo_emissao:
        raise ValueError(
            f"tpEmis da chave ({chave.tp_emis}) diverge da forma de emissão ({dados.tipo_emissao}): o tpEmis faz "
            "parte da chave de acesso"
        )
    conferir_dhcont_xjust(
        tipo_emissao=dados.tipo_emissao,
        dh_cont=dados.dh_cont,
        justificativa=dados.justificativa,
        emissao=dados.data_emissao,
    )
    if chave.serie_int != dados.serie or chave.numero_int != dados.numero:
        raise ValueError("série/número do CT-e divergem da chave de acesso")
    if chave.cnpj != dados.emitente.cnpj:
        raise ValueError("CNPJ do emitente diverge da chave de acesso")
    if chave.c_uf != _codigo_uf(dados.emitente.endereco.uf):
        raise ValueError("rejeição 247: UF do emitente diverge da UF da chave de acesso")
    return chave


def _codigo_uf(uf: str) -> str | None:
    try:
        return codigo_uf(uf)
    except ValueError:
        return None


def _conferir_municipio(municipio_ibge: str, uf: str, *, regra: str, papel: str) -> None:
    """Município deve pertencer à UF: os 2 dígitos da esquerda do código IBGE são o código da UF."""
    if uf == UF_EXTERIOR:
        return
    if municipio_ibge[:2] != _codigo_uf(uf):
        raise ValueError(f"rejeição {regra}: código de município diverge da UF ({papel})")


#: (atributo, grupo do XML, código de rejeição de município, código de CNPJ, código de CPF)
PAPEIS = (
    ("remetente", "remetente", "418", "415", "416"),
    ("expedidor", "expedidor", "431", "428", "429"),
    ("recebedor", "recebedor", "439", "436", "437"),
    ("destinatario", "destinatário", "424", "208", "237"),
    ("tomador", "tomador", "447", "444", "445"),
)
#: Pessoa que o `toma3/toma` aponta, e a rejeição quando ela falta (460 a 463).
PESSOA_DO_TOMADOR = {
    PapelTomador.REMETENTE: ("remetente", "460"),
    PapelTomador.EXPEDIDOR: ("expedidor", "461"),
    PapelTomador.RECEBEDOR: ("recebedor", "462"),
    PapelTomador.DESTINATARIO: ("destinatario", "463"),
}


def _exigir_cnpj_vigente(dados: DadosCTe, cnpj: str | None) -> None:
    """CNPJ com letra só onde o ambiente já o aceita (NT 2025.001, cronograma); `CnpjAlfanumericoNaoAceito` é
    `ValueError`, e a rota o converte em 422 `CNPJ_ALFANUMERICO_NAO_ACEITO`."""
    exigir_cnpj_alfa_vigente(
        cnpj, ambiente=dados.ambiente, quando=dados.data_emissao.date(), documento="CT-e"
    )


def _validar_pessoas(dados: DadosCTe) -> None:
    _exigir_cnpj_vigente(dados, dados.emitente.cnpj)
    for atributo, nome, regra_mun, regra_cnpj, regra_cpf in PAPEIS:
        pessoa: Pessoa | None = getattr(dados, atributo)
        if pessoa is None:
            continue
        if (pessoa.cnpj is None) == (pessoa.cpf is None):
            raise ValueError(f"{nome} exige exatamente um documento: CNPJ ou CPF")
        if pessoa.cnpj is not None and not cnpj_valido(pessoa.cnpj):
            raise ValueError(f"rejeição {regra_cnpj}: CNPJ do {nome} inválido")
        _exigir_cnpj_vigente(dados, pessoa.cnpj)
        if pessoa.cpf is not None and not cpf_valido(pessoa.cpf):
            raise ValueError(f"rejeição {regra_cpf}: CPF do {nome} inválido")
        _conferir_municipio(
            pessoa.endereco.municipio_ibge, pessoa.endereco.uf, regra=regra_mun, papel=nome
        )
        if pessoa.nome_fantasia is not None and atributo not in ("remetente", "tomador"):
            raise ValueError(f"nome fantasia (xFant) não existe no grupo do {nome}")
        if pessoa.inscricao_suframa is not None and atributo != "destinatario":
            raise ValueError(
                f"inscrição SUFRAMA (ISUF) só existe no grupo do destinatário, não no {nome}"
            )


def _tomador(dados: DadosCTe) -> Pessoa:
    """Pessoa que é o tomador, resolvida pelo papel; levanta a rejeição 460 a 463 quando ela falta."""
    papel = dados.papel_tomador
    if papel is PapelTomador.OUTROS:
        if dados.tomador is None:
            raise ValueError(
                "tomador 4 (outros) exige os dados próprios do tomador (toma4): informe `tomador`"
            )
        return dados.tomador
    if dados.tomador is not None:
        raise ValueError(
            f"`tomador` (toma4) só com papel_tomador 4; com o papel {papel.value} o tomador é a pessoa já "
            "informada no documento"
        )
    atributo, regra = PESSOA_DO_TOMADOR[papel]
    pessoa: Pessoa | None = getattr(dados, atributo)
    if pessoa is None:
        raise ValueError(
            f"rejeição {regra}: tomador indicado como {atributo}, mas o {atributo} não foi informado"
        )
    return pessoa


def _validar_tomador(dados: DadosCTe) -> Pessoa:
    tomador = _tomador(dados)
    ie = tomador.ie
    if dados.ind_ie_tomador == "1" and (not ie or ie == ISENTO):
        raise ValueError(
            "rejeição 481: IE deve ser informada para tomador contribuinte (indIEToma 1)"
        )
    if dados.ind_ie_tomador == "2":
        if ie != ISENTO:
            raise ValueError(
                "rejeição 482: IE do tomador isento de inscrição (indIEToma 2) deve ser ISENTO"
            )
        if tomador.endereco.uf in UFS_SEM_TOMADOR_ISENTO:
            raise ValueError(
                f"rejeição 617: UF do tomador ({tomador.endereco.uf}) não aceita contribuinte isento de inscrição"
            )
    if dados.tomador is not None:
        for atributo, _nome, *_ in PAPEIS[:4]:
            outra: Pessoa | None = getattr(dados, atributo)
            if outra is not None and (outra.documento, outra.ie) == (tomador.documento, tomador.ie):
                raise ValueError(
                    "rejeição 799: identificação do tomador (toma4) usada em outro papel no CT-e; use toma3 "
                    "com o papel correspondente"
                )
    return tomador


def _validar_servico(dados: DadosCTe) -> None:
    servico = dados.tipo_servico
    if servico not in TIPOS_SERVICO:
        raise ValueError(f"tipo de serviço (tpServ) inválido: {servico!r}")
    sem_documentos = servico in SERVICOS_SEM_DOCUMENTOS
    if not sem_documentos:
        if dados.remetente is None:
            raise ValueError(
                "rejeição 469: remetente deve ser informado para tipo de serviço diferente de redespacho "
                "intermediário e serviço vinculado a multimodal"
            )
        if dados.destinatario is None:
            raise ValueError(
                "rejeição 470: destinatário deve ser informado para tipo de serviço diferente de redespacho "
                "intermediário e serviço vinculado a multimodal"
            )
    else:
        if dados.expedidor is None:
            raise ValueError(
                "rejeição 474: expedidor deve ser informado para redespacho intermediário e serviço vinculado "
                "a multimodal"
            )
        if dados.recebedor is None:
            raise ValueError(
                "rejeição 475: recebedor deve ser informado para redespacho intermediário e serviço vinculado "
                "a multimodal"
            )
    if servico == SERVICO_VINCULADO_MULTIMODAL and not dados.chaves_multimodal:
        raise ValueError(
            "rejeição 651: serviço vinculado a multimodal deve referenciar o CT-e multimodal emitido pelo OTM"
        )
    if servico != SERVICO_VINCULADO_MULTIMODAL and dados.chaves_multimodal:
        raise ValueError(
            "rejeição 814: CT-e multimodal só deve ser informado para serviço vinculado a multimodal"
        )
    _conferir_chaves(dados.chaves_multimodal, modelo="57", duplicada="714", invalida="845")
    if servico in SERVICOS_COM_DOCUMENTO_ANTERIOR and not dados.documentos_anteriores:
        raise ValueError(
            "rejeição 521: os documentos de transporte anterior devem ser informados para subcontratação, "
            "redespacho e redespacho intermediário"
        )
    if servico == "0" and dados.documentos_anteriores:
        raise ValueError(
            "rejeição 747: documentos anteriores informados para tipo de serviço normal"
        )
    chaves_anteriores: list[str] = []
    for emissor in dados.documentos_anteriores:
        if (emissor.cnpj is None) == (emissor.cpf is None):
            raise ValueError(
                "emissor do documento anterior exige exatamente um documento: CNPJ ou CPF"
            )
        if not emissor.chaves_cte and not emissor.papeis:
            raise ValueError(
                "emissor do documento anterior exige ao menos um documento (chave de CT-e ou documento em papel)"
            )
        chaves_anteriores.extend(emissor.chaves_cte)
    _conferir_chaves(tuple(chaves_anteriores), modelo="57", duplicada="543", invalida="844")
    for emissor in dados.documentos_anteriores:
        for chave in emissor.chaves_cte:
            if ChaveAcesso.parse(chave).cnpj != emissor.cnpj:
                raise ValueError(
                    "rejeição 733: emitente do documento anterior deve ser o mesmo indicado no grupo emiDocAnt"
                )


def _conferir_chaves(
    chaves: tuple[str, ...], *, modelo: str | None, duplicada: str, invalida: str
) -> None:
    """Chave com DV válido e, quando `modelo` é dado, desse modelo; sem repetição."""
    vistas: set[str] = set()
    for chave in chaves:
        if not chave_valida(chave) or modelo not in (None, chave[20:22]):
            raise ValueError(
                f"rejeição {invalida}: chave de acesso inválida (dígito verificador ou modelo diferente de "
                f"{modelo}) [chave: {chave}]"
            )
        if chave in vistas:
            raise ValueError(f"rejeição {duplicada}: chave de acesso duplicada [chave: {chave}]")
        vistas.add(chave)


def _validar_documentos(dados: DadosCTe) -> None:
    nfe = dados.todos_documentos_nfe
    tipos = [t for t in (nfe, dados.outros_documentos, dados.chaves_dce) if t]
    if len(tipos) > 1:
        raise ValueError(
            "documentos transportados (infDoc) levam um tipo só: NF-e, outros documentos ou DC-e"
        )
    informados = len(tipos[0]) if tipos else 0
    if dados.tipo_servico in SERVICOS_SEM_DOCUMENTOS:
        if informados:
            raise ValueError(
                "rejeição 694: documentos transportados não devem ser informados para redespacho intermediário "
                "e serviço vinculado a multimodal"
            )
        return
    if not informados:
        raise ValueError(
            "rejeição 693: documentos transportados (infDoc) devem ser informados para este tipo de serviço"
        )
    if informados > LIMITE_DOCUMENTOS:
        raise ValueError(
            "rejeição 601: quantidade de documentos transportados excede o limite de 2000"
        )
    _conferir_chaves(tuple(d.chave for d in nfe), modelo="55", duplicada="527", invalida="843")
    _conferir_chaves(dados.chaves_dce, modelo=None, duplicada="527", invalida="843")
    interestadual = dados.inicio.uf != dados.fim.uf
    for outro in dados.outros_documentos:
        if interestadual and outro.tipo not in OUTROS_INTERESTADUAIS:
            raise ValueError(
                "rejeição 813: tipo de documento inválido para operação interestadual (infOutros só com "
                "59 CF-e SAT ou 65 NFC-e)"
            )


def _validar_cfop(dados: DadosCTe) -> None:
    cfop = dados.cfop
    if cfop not in CFOP_DE_TRANSPORTE:
        raise ValueError(
            f"rejeição 676: CFOP {cfop} inválido para CT-e (MOC CT-e 4.00, Visão Geral, item 12)"
        )
    ini, fim = dados.inicio.uf, dados.fim.uf
    if fim == UF_EXTERIOR:
        esperado = "7"
    elif ini == fim:
        esperado = "5"
    else:
        esperado = "6"
    if not cfop.startswith(esperado):
        raise ValueError(
            f"rejeição 519: CFOP inválido para a operação (início {ini}, fim {fim}): deve iniciar por {esperado}"
        )
    if UF_EXTERIOR in (ini, fim):
        return
    if dados.emitente.endereco.uf != ini and cfop not in CFOP_UF_DIVERSA:
        raise ValueError(
            "rejeição 524: prestação iniciada em UF diversa da do emitente: CFOP deve ser 5932 ou 6932"
        )
    if dados.emitente.endereco.uf == ini and cfop in CFOP_UF_DIVERSA:
        raise ValueError(
            "rejeição 908: CFOP 5932 ou 6932 só para prestação iniciada em UF diversa da do emitente"
        )


def _validar_valores(dados: DadosCTe, tomador: Pessoa) -> None:
    if dados.valor_total > LIMITE_VALOR_PRESTACAO:
        raise ValueError(
            "rejeição 650: valor total do serviço superior ao limite de R$ 9.999.999,99"
        )
    validar_icms(dados.icms)
    if dados.icms_uf_fim is not None and (
        dados.inicio.uf == dados.fim.uf or dados.ind_ie_tomador != "9"
    ):
        raise ValueError(
            "ICMSUFFim (partilha com a UF de término) só na prestação interestadual a tomador não contribuinte "
            "(indIEToma 9): Anexo I, item 236"
        )
    emissao = _emissao(dados)
    tributos = dados.ibscbs
    reforma.validar_regime(tributos, crt=dados.emitente.crt, regime=dados.emitente.regime_ibscbs)
    if tributos is not None:
        reforma.validar(
            tributos,
            emissao=emissao.date(),
            homologacao=ambiente_fiscal(dados.ambiente) is AmbienteFiscal.HOMOLOGACAO,
        )
        if tributos.doacao and dados.emitente.cnpj == tomador.documento:
            raise ValueError(
                "NT CT-e 2026.004 §3, rejeição 1055: doação com CNPJ/CPF do emitente igual ao do tomador"
            )
        if dados.valor_total_dfe is None:
            raise ValueError(
                f"{reforma.NT}, rejeição 360: vTotDFe (valor_total_dfe) é obrigatório com o grupo IBSCBS"
            )
    if dados.valor_total_dfe is not None:
        # NT 2026.004 §4: em 2026 o total do DF-e é o vTPrest; a partir de 2027 soma IBS e CBS.
        esperado = dados.valor_total
        if tributos is not None and emissao.year >= 2027:
            esperado += tributos.valor_ibs + tributos.valor_cbs
        if dados.valor_total_dfe != esperado:
            raise ValueError(
                f"rejeição 365: vTotDFe ({dados.valor_total_dfe}) difere de vTPrest + IBS + CBS ({esperado})"
            )
    teto = dados.valor_total_dfe if dados.valor_total_dfe is not None else dados.valor_total
    if dados.valor_receber > teto:
        raise ValueError(
            "rejeição 531: valor a receber deve ser menor ou igual ao valor da prestação (ou ao vTotDFe)"
        )


def _validar_autorizados(dados: DadosCTe) -> None:
    if len(dados.autorizados_xml) > LIMITE_AUTORIZADOS:
        raise ValueError("autorizados ao XML (autXML): no máximo 10")
    atores = {
        p.documento
        for p in (
            dados.remetente,
            dados.expedidor,
            dados.recebedor,
            dados.destinatario,
            dados.tomador,
        )
        if p is not None
    }
    vistos: set[str] = set()
    for documento in dados.autorizados_xml:
        if len(documento) not in (14, 11):
            raise ValueError(
                f"autorizado ao XML é CNPJ (14 dígitos) ou CPF (11 dígitos): {documento!r} tem {len(documento)}"
            )
        if len(documento) == 14 and not cnpj_valido(documento):
            raise ValueError(f"rejeição 699: CNPJ autorizado ao XML inválido ({documento})")
        if len(documento) == 11 and not cpf_valido(documento):
            raise ValueError(f"rejeição 700: CPF autorizado ao XML inválido ({documento})")
        if documento in vistos:
            raise ValueError(f"rejeição 715: autorizado ao XML duplicado ({documento})")
        if documento in atores:
            raise ValueError(
                f"rejeição 828: CNPJ/CPF autorizado ao XML já declarado como ator do CT-e ({documento})"
            )
        vistos.add(documento)


#: Grupos de `infCTeNorm`, que o complementar não tem (Anexo I, G016/G017: rejeições 458 e 459).
GRUPOS_DO_NORMAL = (
    ("carga", "carga"),
    ("rntrc", "rntrc"),
    ("modal_dados", "modal_dados"),
    ("chaves_documentos", "chaves_documentos"),
    ("documentos_nfe", "documentos_nfe"),
    ("outros_documentos", "outros_documentos"),
    ("chaves_dce", "chaves_dce"),
    ("documentos_anteriores", "documentos_anteriores"),
    ("chaves_multimodal", "chaves_multimodal"),
)


def _validar_complementar(dados: DadosCTe) -> None:
    """CT-e complementar (`tpCTe` 1): só `infCteComp`, sem os grupos do CT-e normal."""
    informados = [nome for atributo, nome in GRUPOS_DO_NORMAL if getattr(dados, atributo)]
    if informados:
        raise ValueError(
            "CT-e complementar não tem infCTeNorm (Anexo I, G016/G017): retire "
            + ", ".join(informados)
        )
    complementados = dados.chaves_complementadas
    if not complementados:
        raise ValueError(
            "rejeição 459: grupo de CT-e complementar (chaves_complementadas) não informado para CT-e complementar"
        )
    if len(complementados) > LIMITE_COMPLEMENTADOS:
        raise ValueError("chaves_complementadas: no máximo 10 CT-e por complementar (infCteComp)")
    _conferir_chaves(complementados, modelo="57", duplicada="907", invalida="849")
    for complementado in complementados:
        if ChaveAcesso.parse(complementado).cnpj != dados.emitente.cnpj:
            raise ValueError(
                "rejeição 269: CNPJ do emitente do CT-e complementar difere do CNPJ do CT-e complementado"
            )


def _validar_substituto(dados: DadosCTe) -> None:
    """CT-e de substituição (`tpCTe` 3): `infCteSub` com a chave do substituído, emissão normal."""
    substituicao = dados.substituicao
    if substituicao is None:
        raise ValueError(
            "rejeição 505: grupo de substituição (substituicao) não informado para o CT-e de substituição"
        )
    if dados.tipo_emissao != "1":
        raise ValueError("rejeição 503: CT-e substituto deve ter tipo de emissão normal (tpEmis 1)")
    _conferir_chaves((substituicao.chave,), modelo="57", duplicada="847", invalida="847")
    if ChaveAcesso.parse(substituicao.chave).cnpj != dados.emitente.cnpj:
        raise ValueError(
            "rejeição 510: CNPJ do emitente do CT-e substituto deve ser igual ao do CT-e substituído"
        )


def _validar_tipo(dados: DadosCTe, chave: ChaveAcesso) -> bool:
    """Regras do tipo do CT-e; devolve `True` no complementar (sem `infCTeNorm`)."""
    tipo = dados.tipo_cte
    if tipo not in TIPOS_CTE:
        raise ValueError(
            f"tipo do CT-e (tpCTe) {tipo!r} não gerado: só 0 (normal), 1 (complementar) e 3 (substituição)"
        )
    if tipo != TIPO_NORMAL and chave.tp_emis in ("7", "8"):
        raise ValueError("rejeição 517: CT-e informado em SVC deve ser normal (tpCTe 0)")
    if tipo != TIPO_COMPLEMENTAR and dados.chaves_complementadas:
        raise ValueError("chaves_complementadas só no CT-e complementar (tpCTe 1)")
    if tipo != TIPO_SUBSTITUICAO and dados.substituicao is not None:
        raise ValueError("substituicao só no CT-e de substituição (tpCTe 3)")
    if tipo == TIPO_COMPLEMENTAR:
        _validar_complementar(dados)
        return True
    if tipo == TIPO_SUBSTITUICAO:
        _validar_substituto(dados)
    if dados.carga is None:
        raise ValueError("CT-e normal e de substituição exigem a carga (infCarga): informe `carga`")
    if dados.carga.valor is None and dados.modal != modais.MODAL_DUTOVIARIO:
        raise ValueError(
            "rejeição 581: valor total da carga (vCarga) deve ser informado para modal diferente de dutoviário"
        )
    _validar_modal(dados)
    return False


def _validar_modal(dados: DadosCTe) -> None:
    """Dados do modal: RNTRC no rodoviário, o grupo próprio nos demais, e as recusas do Anexo I (`app.cte.modais`)."""
    if dados.modal == modais.MODAL_RODOVIARIO:
        if dados.modal_dados is not None:
            raise ValueError("modal 01 (rodoviário) leva só o rntrc: retire modal_dados")
        if not dados.rntrc:
            raise ValueError("CT-e rodoviário exige RNTRC do emitente")
        return
    if dados.rntrc:
        raise ValueError(f"rntrc é do modal rodoviário (01): retire do modal {dados.modal}")
    grupo = modais.TAGS[dados.modal]
    if dados.modal_dados is None:
        raise ValueError(f"modal {dados.modal} exige o grupo {grupo} (infModal/{grupo}) do pedido")
    if modais.MODAL_DO_DADO[type(dados.modal_dados)] != dados.modal:
        raise ValueError(f"dados do modal não são do modal {dados.modal} ({grupo})")
    modais.validar(dados.modal_dados, tipo_servico=dados.tipo_servico)


def validar_regras(dados: DadosCTe) -> ChaveAcesso:
    """Aplica as regras locais e devolve a chave interpretada. Levanta `ValueError` com a rejeição."""
    # Primeiro de tudo: um ambiente fora do domínio não pode chegar ao `ide`, ao QR Code nem à assinatura.
    if dados.ambiente not in AMBIENTES:
        raise ValueError(
            "ambiente do CT-e precisa ser '1' ou '2' (1 produção, 2 homologação): "
            f"{dados.ambiente!r}"
        )
    chave = _validar_chave(dados)
    if dados.serie in SERIES_RESERVADAS:
        raise ValueError("rejeição 670: série 890-899 é reservada")
    if dados.modal not in MODAIS:
        raise ValueError(
            f"modal {dados.modal!r} inválido: 01 a 06 (rodoviário, aéreo, aquaviário, ferroviário, dutoviário, multimodal)"
        )
    complementar = _validar_tipo(dados, chave)
    _conferir_municipio(
        dados.emitente.endereco.municipio_ibge,
        dados.emitente.endereco.uf,
        regra="712",
        papel="emitente",
    )
    _conferir_municipio(dados.inicio.municipio_ibge, dados.inicio.uf, regra="456", papel="início")
    _conferir_municipio(dados.fim.municipio_ibge, dados.fim.uf, regra="414", papel="término")
    _validar_cfop(dados)
    _validar_pessoas(dados)
    tomador = _validar_tomador(dados)
    _validar_servico(dados)
    if not complementar:
        _validar_documentos(dados)
    _validar_valores(dados, tomador)
    _validar_autorizados(dados)
    return chave


# ---------------------------------------------------------------------------
# Montagem do XML
# ---------------------------------------------------------------------------


def _ide(inf: etree._Element, dados: DadosCTe, chave: ChaveAcesso) -> None:
    ide = sub(inf, "ide")
    sub(ide, "cUF", chave.c_uf)
    sub(ide, "cCT", chave.c_nf)
    sub(ide, "CFOP", dados.cfop)
    sub(ide, "natOp", dados.natureza_operacao)
    sub(ide, "mod", "57")
    sub(ide, "serie", dados.serie)
    sub(ide, "nCT", dados.numero)
    sub(ide, "dhEmi", dh_emi(dados.data_emissao))
    sub(ide, "tpImp", dados.formato_impressao)
    sub(ide, "tpEmis", dados.tipo_emissao)
    sub(ide, "cDV", chave.dv)
    sub(ide, "tpAmb", dados.ambiente)
    sub(ide, "tpCTe", dados.tipo_cte)
    sub(ide, "procEmi", "0")
    sub(ide, "verProc", "open-notas-br")
    # Município de envio = o do emitente (de onde o documento é transmitido), como no CT-e OS.
    sub(ide, "cMunEnv", dados.emitente.endereco.municipio_ibge)
    sub(ide, "xMunEnv", dados.emitente.endereco.municipio)
    sub(ide, "UFEnv", dados.emitente.endereco.uf)
    sub(ide, "modal", dados.modal)
    sub(ide, "tpServ", dados.tipo_servico)
    sub(ide, "cMunIni", dados.inicio.municipio_ibge)
    sub(ide, "xMunIni", dados.inicio.municipio)
    sub(ide, "UFIni", dados.inicio.uf)
    sub(ide, "cMunFim", dados.fim.municipio_ibge)
    sub(ide, "xMunFim", dados.fim.municipio)
    sub(ide, "UFFim", dados.fim.uf)
    sub(ide, "retira", dados.retira)
    opcional(ide, "xDetRetira", dados.detalhe_retira)
    sub(ide, "indIEToma", dados.ind_ie_tomador)
    grupo = sub(ide, dados.papel_tomador.grupo)
    sub(grupo, "toma", dados.papel_tomador.value)
    if dados.tomador is not None:
        _pessoa_campos(grupo, dados.tomador, "enderToma", com_fantasia=True)
    if dados.dh_cont is not None:
        sub(ide, "dhCont", dh_emi(dados.dh_cont))
        sub(ide, "xJust", dados.justificativa)


def _compl(inf: etree._Element, dados: DadosCTe) -> None:
    valores = (
        dados.caracteristica_transporte,
        dados.caracteristica_servico,
        dados.funcionario_emissor,
        dados.origem_calculo,
        dados.destino_calculo,
        dados.observacoes,
    )
    if all(v is None for v in valores) and not (
        dados.observacoes_contribuinte or dados.observacoes_fisco
    ):
        return
    compl = sub(inf, "compl")
    opcional(compl, "xCaracAd", dados.caracteristica_transporte)
    opcional(compl, "xCaracSer", dados.caracteristica_servico)
    opcional(compl, "xEmi", dados.funcionario_emissor)
    opcional(compl, "origCalc", dados.origem_calculo)
    opcional(compl, "destCalc", dados.destino_calculo)
    opcional(compl, "xObs", dados.observacoes)
    for tag, observacoes in (
        ("ObsCont", dados.observacoes_contribuinte),
        ("ObsFisco", dados.observacoes_fisco),
    ):
        for obs in observacoes:
            el = sub(compl, tag)
            el.set("xCampo", obs.campo)
            sub(el, "xTexto", obs.texto)


def _emitente(inf: etree._Element, emitente: Emitente) -> None:
    emit = sub(inf, "emit")
    sub(emit, "CNPJ", emitente.cnpj)
    sub(emit, "IE", emitente.ie)
    opcional(emit, "IEST", emitente.ie_st)
    sub(emit, "xNome", emitente.nome)
    opcional(emit, "xFant", emitente.nome_fantasia)
    ender = endereco_xml(emit, "enderEmit", emitente.endereco)
    opcional(ender, "fone", emitente.fone)
    sub(emit, "CRT", emitente.crt)
    opcional(emit, "tpRegimeIBSCBS", emitente.regime_ibscbs)


def _pessoa_campos(
    grupo: etree._Element,
    pessoa: Pessoa,
    tag_endereco: str,
    *,
    com_fantasia: bool = False,
    com_suframa: bool = False,
) -> None:
    opcional(grupo, "CNPJ", pessoa.cnpj)
    opcional(grupo, "CPF", pessoa.cpf)
    opcional(grupo, "IE", pessoa.ie)
    sub(grupo, "xNome", pessoa.nome)
    if com_fantasia:
        opcional(grupo, "xFant", pessoa.nome_fantasia)
    opcional(grupo, "fone", pessoa.fone)
    if com_suframa:
        opcional(grupo, "ISUF", pessoa.inscricao_suframa)
    endereco_xml(grupo, tag_endereco, pessoa.endereco)
    opcional(grupo, "email", pessoa.email)


def _pessoas(inf: etree._Element, dados: DadosCTe) -> None:
    if dados.remetente is not None:
        _pessoa_campos(sub(inf, "rem"), dados.remetente, "enderReme", com_fantasia=True)
    if dados.expedidor is not None:
        _pessoa_campos(sub(inf, "exped"), dados.expedidor, "enderExped")
    if dados.recebedor is not None:
        _pessoa_campos(sub(inf, "receb"), dados.recebedor, "enderReceb")
    if dados.destinatario is not None:
        _pessoa_campos(sub(inf, "dest"), dados.destinatario, "enderDest", com_suframa=True)


def _valores(inf: etree._Element, dados: DadosCTe) -> None:
    vprest = sub(inf, "vPrest")
    sub(vprest, "vTPrest", dinheiro(dados.valor_total, "vTPrest"))
    opcional(vprest, "vTPrestLiq", dinheiro_opcional(dados.valor_liquido, "vTPrestLiq"))
    sub(vprest, "vRec", dinheiro(dados.valor_receber, "vRec"))
    for componente in dados.componentes:
        comp = sub(vprest, "Comp")
        sub(comp, "xNome", componente.nome)
        sub(comp, "vComp", dinheiro(componente.valor, "Comp/vComp"))

    imp = sub(inf, "imp")
    icms_xml(imp, dados.icms)
    opcional(imp, "vTotTrib", dinheiro_opcional(dados.valor_total_tributos, "vTotTrib"))
    opcional(imp, "infAdFisco", dados.informacoes_fisco)
    if dados.icms_uf_fim is not None:
        dados.icms_uf_fim.xml(imp)
    if dados.ibscbs is not None:
        reforma.xml(imp, dados.ibscbs)
    opcional(imp, "vTotDFe", dinheiro_opcional(dados.valor_total_dfe, "vTotDFe"))


def _carga(norm: etree._Element, carga: Carga) -> None:
    inf = sub(norm, "infCarga")
    opcional(inf, "vCarga", dinheiro_opcional(carga.valor, "infCarga/vCarga"))
    sub(inf, "proPred", carga.produto_predominante)
    opcional(inf, "xOutCat", carga.outras_caracteristicas)
    for quantidade in carga.quantidades:
        inf_q = sub(inf, "infQ")
        sub(inf_q, "cUnid", quantidade.unidade)
        sub(inf_q, "tpMed", quantidade.tipo_medida)
        sub(inf_q, "qCarga", decimal_formatado(quantidade.quantidade, 4, campo="infQ/qCarga"))
    opcional(inf, "vCargaAverb", dinheiro_opcional(carga.valor_averbacao, "vCargaAverb"))


def _data(valor: date | None) -> str | None:
    return None if valor is None else valor.isoformat()


def _documentos(norm: etree._Element, dados: DadosCTe) -> None:
    nfe = dados.todos_documentos_nfe
    if not (nfe or dados.outros_documentos or dados.chaves_dce):
        return
    inf_doc = sub(norm, "infDoc")
    for documento in nfe:
        el = sub(inf_doc, "infNFe")
        sub(el, "chave", documento.chave)
        opcional(el, "PIN", documento.pin_suframa)
        opcional(el, "dPrev", _data(documento.data_prevista))
    for outro in dados.outros_documentos:
        el = sub(inf_doc, "infOutros")
        sub(el, "tpDoc", outro.tipo)
        opcional(el, "descOutros", outro.descricao)
        opcional(el, "nDoc", outro.numero)
        opcional(el, "dEmi", _data(outro.data_emissao))
        opcional(el, "vDocFisc", dinheiro_opcional(outro.valor, "infOutros/vDocFisc"))
        opcional(el, "dPrev", _data(outro.data_prevista))
    for chave in dados.chaves_dce:
        sub(sub(inf_doc, "infDCe"), "chave", chave)


def _anteriores(norm: etree._Element, dados: DadosCTe) -> None:
    if not dados.documentos_anteriores:
        return
    doc_ant = sub(norm, "docAnt")
    for emissor in dados.documentos_anteriores:
        emi = sub(doc_ant, "emiDocAnt")
        opcional(emi, "CNPJ", emissor.cnpj)
        opcional(emi, "CPF", emissor.cpf)
        sub(emi, "IE", emissor.ie)
        sub(emi, "UF", emissor.uf)
        sub(emi, "xNome", emissor.nome)
        if emissor.papeis:
            ident = sub(emi, "idDocAnt")
            for papel in emissor.papeis:
                pap = sub(ident, "idDocAntPap")
                sub(pap, "tpDoc", papel.tipo)
                sub(pap, "serie", papel.serie)
                opcional(pap, "subser", papel.subserie)
                sub(pap, "nDoc", papel.numero)
                sub(pap, "dEmi", papel.data_emissao.isoformat())
        if emissor.chaves_cte:
            ident = sub(emi, "idDocAnt")
            for chave in emissor.chaves_cte:
                sub(sub(ident, "idDocAntEle"), "chCTe", chave)


def _normal(inf: etree._Element, dados: DadosCTe) -> None:
    if dados.tipo_cte == TIPO_COMPLEMENTAR:
        for chave in dados.chaves_complementadas:
            sub(sub(inf, "infCteComp"), "chCTe", chave)
        return
    norm = sub(inf, "infCTeNorm")
    # `_validar_tipo` garantiu carga e RNTRC no normal e na substituição.
    _carga(norm, cast(Carga, dados.carga))
    _documentos(norm, dados)
    _anteriores(norm, dados)
    inf_modal = sub(norm, "infModal")
    inf_modal.set("versaoModal", VERSAO)
    if dados.modal == modais.MODAL_RODOVIARIO:
        sub(sub(inf_modal, "rodo"), "RNTRC", cast(str, dados.rntrc))
    else:
        modais.montar(inf_modal, cast(modais.Modal, dados.modal_dados))
    if dados.substituicao is not None:
        sub_el = sub(norm, "infCteSub")
        sub(sub_el, "chCte", dados.substituicao.chave)
        if dados.substituicao.altera_tomador:
            sub(sub_el, "indAlteraToma", "1")
    if dados.chaves_multimodal:
        vinc = sub(norm, "infServVinc")
        for chave in dados.chaves_multimodal:
            sub(sub(vinc, "infCTeMultimodal"), "chCTeMultimodal", chave)


def gerar(dados: DadosCTe) -> etree._Element:
    """Monta o `CTe` **sem** assinatura. O XSD exige `Signature`: use `gerar_assinado` para o documento."""
    chave = validar_regras(dados)

    cte = etree.Element(f"{{{NS}}}CTe", nsmap={None: NS})
    inf = sub(cte, "infCte")
    inf.set("Id", f"CTe{dados.chave}")
    inf.set("versao", VERSAO)

    _ide(inf, dados, chave)
    _compl(inf, dados)
    _emitente(inf, dados.emitente)
    _pessoas(inf, dados)
    _valores(inf, dados)
    _normal(inf, dados)
    for documento in dados.autorizados_xml:
        sub(sub(inf, "autXML"), "CNPJ" if len(documento) == 14 else "CPF", documento)

    # `infRespTec` fecha o `infCte` (depois de `autXML`); `hashCSRT` sem cálculo definido para o CT-e.
    if dados.responsavel_tecnico is not None:
        resp = sub(inf, "infRespTec")
        for tag, valor in dados.responsavel_tecnico.campos_sem_csrt().items():
            sub(resp, tag, valor)

    # Regra H128 (rejeição 850): `infCTeSupl` depois de `infCte` e antes da assinatura (MOC §9.2.1 e §9.4).
    # O `tpAmb` do QR Code é o mesmo valor que vai no `ide`.
    supl = sub(cte, "infCTeSupl")
    sub(
        supl,
        "qrCodCTe",
        qrcode.montar(
            chave=dados.chave,
            ambiente=dados.ambiente,
            uf=dados.emitente.endereco.uf,
            sign=dados.sign_qrcode,
        ),
    )
    return cte


def gerar_assinado(dados: DadosCTe, certificado) -> bytes:
    """Gera, assina e **valida** (documento e modal). É o caminho que deve ser usado em produção."""
    from app.nfe.assinatura import assinar_nfe

    if dados.tipo_emissao == EMISSAO_OFFLINE:
        # O `sign` é do mesmo certificado que assina o CT-e (MOC CT-e 4.00 §9.2.2).
        dados = replace(dados, sign_qrcode=assinar_chave(dados.chave, certificado))
    raiz = gerar(dados)
    xml = b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(raiz)
    assinado = assinar_nfe(xml, certificado)
    validar(assinado)
    return assinado


__all__ = [
    "AMBIENTES",
    "CFOP_DE_TRANSPORTE",
    "FORMAS_DE_EMISSAO",
    "Carga",
    "Componente",
    "DadosCTe",
    "DocumentoAnteriorPapel",
    "DocumentoNFe",
    "EmissorDocumentoAnterior",
    "Emitente",
    "Endereco",
    "Local",
    "Observacao",
    "OutroDocumento",
    "Pessoa",
    "QuantidadeCarga",
    "Substituicao",
    "gerar",
    "gerar_assinado",
    "validar_regras",
]
