"""Montagem da DPS (Declaração de Prestação de Serviço) — leiautes 1.01 e 1.02.

Estrutura e ordem dos elementos seguem os XSD oficiais versionados (`src/notasbr/schemas/nfse-1.01` e
`nfse-1.02`). O construtor **valida forma** (dígitos, faixa, obrigatoriedade estrutural, as fórmulas que a
NT 009 escreve por extenso) e deixa a validação semântica para a SEFIN, que responde com código de rejeição.
Reprovar localmente o que a SEFIN aceitaria é pior do que receber a rejeição: esconde a regra real.

Ponto que muda o desenho: **a DPS não carrega alíquotas nem valores de IBS/CBS.**
Ela declara `CST`, `cClassTrib`, `cIndOp` e `indDest`; a SEFIN calcula e devolve
os valores em `infNFSe/IBSCBS`. Por isso o motor tributário alimenta a simulação
e a conferência, não o XML enviado.

**Versão do leiaute** (ADR 0017): `DpsInput.versao_leiaute` fixa a versão; sem ela, vale
`app.nfse.leiaute.versao_para_emissao`. A versão muda o atributo `versao`, o limite de `gAjusteBCLocImoveis` e a
ordem de `condominios/gDesconto` (NT 009 v1.02, item 2.19).

Grupos da NT 009 montados aqui, com o item da NT v1.02 que os define: `vAjusteBC` (2.3 e 2.13), `atvEvento/cMun`
(2.14), `IBSCBS/imovel` (2.6, fato gerador 99.03), `IBSCBS/bensMoveis` (2.7, 99.04) e `IBSCBS/condominios`
(2.15 e 2.19, 99.05).

Substituição: o grupo `subst` (`chSubstda`, `cMotivo`, `xMotivo`) e a competência fixa (`d_compet`) da substituta.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from xml.etree import ElementTree as ET

from app.core.ambiente import tp_amb
from app.db.models.enums import AmbienteFiscal
from app.nfse.constants import (
    LEIAUTE_NT009,
    NS_NFSE,
    SERIE_API_MAX,
    SERIE_API_MIN,
    VersaoLeiaute,
    leiaute,
)
from app.nfse.leiaute import perfil, versao_para_emissao
from app.tax import nbs as tabela_nbs
from notasbr.cadastros import apenas_digitos, normalizar_cnpj, normalizar_documento

ET.register_namespace("", NS_NFSE)

_RE_MUNICIPIO = re.compile(r"^[0-9]{7}$")
_RE_CTRIBNAC = re.compile(r"^[0-9]{6}$")
_RE_CINDOP = re.compile(r"^[0-9]{6}$")
_RE_CCLASSTRIB = re.compile(r"^[0-9]{6}$")
_RE_NBS = re.compile(r"^[0-9]{9}$")
_RE_PAIS_ISO = re.compile(r"^[A-Z]{2}$")

#: `opSimpNac`: 1 = não optante, 2 = MEI, 3 = ME/EPP.
OP_SIMP_NAC = frozenset({"1", "2", "3"})
#: `regEspTrib` (`TSRegEspTrib`): 0 nenhum, 1 a 6 e 9 outros.
REG_ESP_TRIB = frozenset({"0", "1", "2", "3", "4", "5", "6", "9"})
#: `tribISSQN`: 1 tributável, 2 imunidade, 3 exportação, 4 não incidência.
TRIB_ISSQN = frozenset({"1", "2", "3", "4"})
#: `tpRetISSQN`: 1 não retido, 2 retido pelo tomador, 3 retido pelo intermediário.
TP_RET_ISSQN = frozenset({"1", "2", "3"})
#: `tpEmit`: 1 prestador, 2 tomador, 3 intermediário.
TP_EMIT = frozenset({"1", "2", "3"})
PAIS_BRASIL_ISO3166_1 = "BR"

VER_APLIC_PADRAO = "notasbr-1.0"

# Domínios dos grupos da NT 009, copiados dos `xs:enumeration` de `tiposSimples_v1.02.xsd` (iguais no 1.01).
#: `tpAjusteBC` (`TSRTCTpAjusteBC`, NT 009 v1.02 item 2.3): 1, 3 e 4 foram descontinuados na unificação.
TP_AJUSTE_BC = frozenset(
    {"2", "5", "6", "7", "8", "9", "99", "101", "102", "103", "104", "105", "199"}
)
#: `tipoChaveDFe` (`TSRTCTipoChaveDFe`): 1 NFS-e, 2 NF-e, 3 CT-e, 9 outro.
TIPO_CHAVE_DFE = frozenset({"1", "2", "3", "9"})
#: `tpAjusteBCLocImoveis` (`TSAjusteBCLocImoveis`, item 2.6).
TP_AJUSTE_LOC_IMOVEIS = frozenset({"01", "02", "03", "04", "99"})
#: `tpCobranca` (`TSRTCTpCobranca`, item 2.15).
TP_COBRANCA_CONDOMINIO = frozenset({"01", "02", "03", "04", "05", "99"})
#: `tpDetCobranca` (`TSRTCTpDetCobranca`, item 2.15): 001 a 036 e 999.
TP_DET_COBRANCA_CONDOMINIO = frozenset({f"{n:03d}" for n in range(1, 37)} | {"999"})
#: `tpDesconto` (`TSRTCTpDesconto`): 1 incondicionado, 2 condicionado.
TP_DESCONTO_CONDOMINIO = frozenset({"1", "2"})
#: Subitens da lista em que `atvEvento/cMun` pode ser informado (NT 009 v1.02 item 2.14): 12.13 e 17.10.
SUBITENS_MUNICIPIO_EVENTO = frozenset({"1213", "1710"})
#: Subitem das operações condominiais (NT 009 v1.02 item 2.15, código 99.05.01).
SUBITEM_CONDOMINIOS = "9905"
#: `cMotivo` da substituição (`TSCodJustSubst` de `tiposSimples_v1.01.xsd` e `_v1.02.xsd`, iguais).
MOTIVOS_SUBSTITUICAO = frozenset({"01", "02", "03", "04", "05", "99"})
#: Limites de ocorrência do XSD (`maxOccurs`).
MAX_DOCUMENTOS_AJUSTE_BC = 1000
MAX_UNIDADES_IMOBILIARIAS = 99
MAX_BENS_MOVEIS = 1000
MAX_COBRANCAS_CONDOMINIO = 20
MAX_DETALHES_COBRANCA = 20
MAX_DESCONTOS_CONDOMINIO = 10


class ErroDps(Exception):
    """DPS inválida para montagem (falha de forma, não de negócio)."""


class ErroRegraDps(ErroDps):
    """A DPS violaria uma regra do Anexo I que se decide com os dados da própria entrada.

    Carrega `regra` (o código, ex.: `E0202`) e `campo` (o caminho na entrada). A mensagem nunca ecoa o valor recusado:
    quem corrige precisa do campo e da regra, e o valor pode ser dado pessoal (e-mail, documento).
    """

    def __init__(self, regra: str, campo: str, motivo: str) -> None:
        super().__init__(f"{regra} (Anexo I v1.02): {motivo} [campo `{campo}`]")
        self.regra = regra
        self.campo = campo


@dataclass(slots=True)
class Endereco:
    """Endereço nacional, no formato que a DPS exige."""

    logradouro: str
    numero: str
    bairro: str
    codigo_municipio: str  # IBGE, 7 dígitos
    uf: str | None  # 2 letras; não vai na DPS, só é conferida quando informada
    cep: str
    complemento: str | None = None


@dataclass(slots=True)
class EnderecoExterior:
    """Endereço no exterior, conforme o tipo oficial `TCEnderExt` do XSD 1.01."""

    logradouro: str
    numero: str
    bairro: str
    codigo_pais: str
    codigo_postal: str
    cidade: str
    estado_provincia: str
    complemento: str | None = None


@dataclass(slots=True)
class Prestador:
    """Prestador do serviço e seu regime tributário.

    O do exterior não tem CNPJ nem CPF: vai com `nif` ou `c_nao_nif`, nome e endereço, na DPS de quem importa o serviço.
    """

    documento: str  # CNPJ (ou CPF); vazio no prestador do exterior
    op_simp_nac: str = "1"
    reg_esp_trib: str = "0"
    reg_ap_trib_sn: str | None = None
    inscricao_municipal: str | None = None
    telefone: str | None = None
    email: str | None = None
    nif: str | None = None
    c_nao_nif: str | None = None
    nome: str | None = None
    endereco: Endereco | EnderecoExterior | None = None


@dataclass(slots=True)
class Tomador:
    """Tomador (ou destinatário) do serviço."""

    nome: str
    documento: str | None = None  # CNPJ/CPF; ausente em não identificado
    email: str | None = None
    endereco: Endereco | EnderecoExterior | None = None
    nif: str | None = None
    #: Motivo de não ter NIF (`TSCodNaoNIF`: 0, 1 ou 2).
    c_nao_nif: str | None = None
    caepf: str | None = None
    inscricao_municipal: str | None = None
    telefone: str | None = None


@dataclass(slots=True)
class ComercioExterior:
    """Grupo `serv/comExt` segundo `TCComExterior` do XSD oficial NFS-e 1.01."""

    md_prestacao: str
    vinc_prest: str
    tp_moeda: str
    mec_af_comex_prestador: str
    mec_af_comex_tomador: str
    mov_temp_bens: str
    mdic: str
    n_fatura: str | None = None
    v_fatura: Decimal | None = None
    n_duimp: str | None = None
    n_due: str | None = None
    n_cont_cambio: str | None = None


@dataclass(slots=True)
class EnderecoExteriorSimples:
    """`TCEnderExtSimples`: endereço no exterior sem país (o país vem de outro campo)."""

    codigo_postal: str
    cidade: str
    estado_provincia: str


@dataclass(slots=True)
class EnderecoSimples:
    """`TCEnderecoSimples`: CEP **ou** endereço no exterior, mais logradouro, número e bairro."""

    logradouro: str
    numero: str
    bairro: str
    cep: str | None = None
    exterior: EnderecoExteriorSimples | None = None
    complemento: str | None = None


@dataclass(slots=True)
class AtividadeEvento:
    """Grupo `serv/atvEvento` (`TCAtvEvento`). `c_mun` é o município do evento (NT 009 v1.02 item 2.14)."""

    nome: str
    dt_ini: date
    dt_fim: date
    c_mun: str | None = None
    id_atv_evt: str | None = None
    endereco: EnderecoSimples | None = None


@dataclass(slots=True)
class Obra:
    """Grupo `serv/obra` (`TCInfoObra`): o código da obra (CNO ou CEI), o CIB **ou** o endereço."""

    c_obra: str | None = None
    c_cib: str | None = None
    endereco: EnderecoSimples | None = None
    #: Inscrição imobiliária fiscal, do cadastro da prefeitura.
    insc_imob_fisc: str | None = None


@dataclass(slots=True)
class DfeNacional:
    """`docAjusteBC/dFeNacional`: documento do repositório nacional."""

    tipo_chave: str
    chave: str
    x_tipo_chave: str | None = None


@dataclass(slots=True)
class DocFiscalOutro:
    """`docAjusteBC/docFiscalOutro`: documento fiscal fora do repositório nacional."""

    c_mun: str
    numero: str
    descricao: str


@dataclass(slots=True)
class DocOutro:
    """`docAjusteBC/docOutro`: documento não fiscal."""

    numero: str
    descricao: str


@dataclass(slots=True)
class DocumentoAjusteBC:
    """`TCDocAjusteBC` (NT 009 v1.02 item 2.3): um documento que ajusta a base de cálculo."""

    tp_ajuste: str
    v_tot_doc: Decimal
    v_ajuste_aplic: Decimal
    dfe_nacional: DfeNacional | None = None
    doc_fiscal_outro: DocFiscalOutro | None = None
    doc_outro: DocOutro | None = None
    x_tp_ajuste: str | None = None
    dt_emi_doc: date | None = None
    dt_comp_doc: date | None = None
    fornecedor: Tomador | None = None


@dataclass(slots=True)
class AjusteBC:
    """Grupo `valores/vAjusteBC` (`TCInfoAjusteBC`, NT 009 v1.02 itens 2.3 e 2.13).

    `p_ajuste_issqn` e `v_ajuste_issqn` são alternativos (`xs:choice`). `v_ajuste_ibscbs_comext` aceita valor
    negativo (`TSDec15V2Neg`): o item 2.13 prevê ajuste positivo ou negativo da base do IBS/CBS no comércio exterior.
    """

    p_ajuste_issqn: Decimal | None = None
    v_ajuste_issqn: Decimal | None = None
    documentos: list[DocumentoAjusteBC] = field(default_factory=list)
    v_ajuste_ibscbs_comext: Decimal | None = None


@dataclass(slots=True)
class LocacaoImovel:
    """`imovel/gLocacao` (`TCRTCLocacaoImovel`, item 2.6): locação, cessão onerosa ou arrendamento."""

    p_copropriedade: Decimal
    v_tot_oper: Decimal
    v_desc_incond_tot: Decimal | None = None
    v_desc_cond_tot: Decimal | None = None
    d_venc_orig: date | None = None


@dataclass(slots=True)
class EnderecoImovel:
    """`TCEnderImovel`: endereço da unidade imobiliária sem CIB."""

    cep: str
    logradouro: str
    numero: str
    complemento: str | None = None
    bairro: str | None = None


@dataclass(slots=True)
class AjusteLocacaoImovel:
    """`gAjusteBCLocImoveis` (`TCRTCValoresBCImoveis`): parcela fora da base do IBS/CBS."""

    tp_ajuste: str
    valor: Decimal
    descricao: str | None = None


@dataclass(slots=True)
class UnidadeImobiliaria:
    """`imovel/gUnidImob` (`TCRTCUnidadesImobiliarias`): CIB **ou** endereço."""

    c_cib: str | None = None
    endereco: EnderecoImovel | None = None
    insc_imob_fisc: str | None = None
    ajustes: list[AjusteLocacaoImovel] = field(default_factory=list)


@dataclass(slots=True)
class Imovel:
    """Grupo `IBSCBS/imovel` (`TCRTCInfoImovel`, item 2.6)."""

    c_mun: str
    locacao: LocacaoImovel | None = None
    unidades: list[UnidadeImobiliaria] = field(default_factory=list)


@dataclass(slots=True)
class BemMovel:
    """Uma ocorrência de `IBSCBS/bensMoveis` (`TCRTCInfoBensMoveis`, item 2.7, fato gerador 99.04)."""

    ncm: str
    descricao: str
    quantidade: int


@dataclass(slots=True)
class DetalheCobrancaCondominio:
    """`gCobranca/gDetCobranca` (`TCRTCDetCobrancaCondominio`)."""

    tp_detalhe: str
    valor: Decimal
    descricao: str | None = None


@dataclass(slots=True)
class CobrancaCondominio:
    """`condominios/gCobranca` (`TCRTCCobrancaCondominio`)."""

    tp_cobranca: str
    valor: Decimal
    descricao: str | None = None
    detalhes: list[DetalheCobrancaCondominio] = field(default_factory=list)


@dataclass(slots=True)
class DescontoCondominio:
    """`condominios/gDesconto` (`TCRTCDescontoCondominio`); a ordem dos campos muda no 1.02 (item 2.19)."""

    tp_desconto: str
    descricao: str
    valor: Decimal


@dataclass(slots=True)
class Condominios:
    """Grupo `IBSCBS/condominios` (`TCRTCInfoCondominios`, item 2.15, código 99.05.01)."""

    d_venc_orig: date
    cobrancas: list[CobrancaCondominio]
    descontos: list[DescontoCondominio] = field(default_factory=list)


@dataclass(slots=True)
class Substituicao:
    """Grupo `infDPS/subst` (`TCSubstituicao`): a NFS-e que esta DPS substitui.

    O Sistema Nacional cancela a substituída ao gerar a substituta e registra ele mesmo o evento 105102 (Anexo II
    v1.02, aba "TIPO EVENTOS DE NFSe": autor "MEmis"); o emitente só informa a chave e o motivo na DPS.
    """

    chave: str
    #: `TSCodJustSubst`: 01, 02, 03, 04, 05 ou 99.
    c_motivo: str
    #: `TSMotivo` (15 a 255), obrigatório com `cMotivo` 99 (regra E0078 do Anexo I v1.02).
    x_motivo: str | None = None


@dataclass(slots=True)
class ExigibilidadeSuspensa:
    """`tribMun/exigSusp` (`TCExigSuspensa`)."""

    tp_susp: str
    n_processo: str


@dataclass(slots=True)
class BeneficioMunicipal:
    """`tribMun/BM` (`TCBeneficioMunicipal`): redução por valor **ou** por percentual, ou nenhuma das duas."""

    n_bm: str
    v_red_bc: Decimal | None = None
    p_red_bc: Decimal | None = None


@dataclass(slots=True)
class PisCofins:
    """`tribFed/piscofins` (`TCTribOutrosPisCofins`)."""

    cst: str
    v_bc: Decimal | None = None
    p_aliq_pis: Decimal | None = None
    p_aliq_cofins: Decimal | None = None
    v_pis: Decimal | None = None
    v_cofins: Decimal | None = None
    tp_ret: str | None = None


@dataclass(slots=True)
class TributosFederais:
    """`trib/tribFed` (`TCTribFederal`): PIS/COFINS próprios e retenções de CP, IRRF e CSLL."""

    piscofins: PisCofins | None = None
    v_ret_cp: Decimal | None = None
    v_ret_irrf: Decimal | None = None
    v_ret_csll: Decimal | None = None


@dataclass(slots=True)
class Tributacao:
    """Grupo `valores/trib`."""

    trib_issqn: str = "1"
    tp_ret_issqn: str = "1"
    p_aliq: Decimal | None = None
    c_pais_result: str | None = None
    tp_imunidade: str | None = None
    exig_susp: ExigibilidadeSuspensa | None = None
    bm: BeneficioMunicipal | None = None
    federais: TributosFederais | None = None
    #: `indTotTrib` pedido pelo emitente. Sem nenhum total aproximado, o gerador escolhe o grupo pelo regime.
    ind_tot_trib: str | None = None
    #: `vTotTrib`: federal, estadual e municipal.
    v_tot_trib: tuple[Decimal, Decimal, Decimal] | None = None
    p_tot_trib_fed: Decimal | None = None
    p_tot_trib_est: Decimal | None = None
    p_tot_trib_mun: Decimal | None = None
    p_tot_trib_sn: Decimal | None = None


@dataclass(slots=True)
class Ibscbs:
    """Grupo `IBSCBS` da Reforma Tributária.

    Só a classificação viaja na DPS. Alíquota e valor são calculados pela SEFIN.
    """

    #: Indicador da operação, 6 dígitos. `None` só sem tributação do IBS/CBS (E0859 e E0860, que a SEFIN confere).
    c_ind_op: str | None
    c_class_trib: str  # classificação tributária, 6 dígitos
    c_nbs: str  # código NBS do serviço, 9 dígitos
    #: `indDest`: 0 = o destinatário é o próprio tomador, 1 = é outro (`destinatario`). `None` = pelo `destinatario`.
    ind_dest: str | None = None
    ind_final: str | None = None  # 0 = não, 1 = sim (consumidor final)
    tp_oper: str | None = None
    destinatario: Tomador | None = None
    #: `CST`; `None` = os 3 primeiros dígitos do `cClassTrib`.
    cst: str | None = None
    tp_ente_gov: str | None = None
    ref_nfse: list[str] = field(default_factory=list)
    c_cred_pres: str | None = None
    #: `gTribRegular`: `CSTReg` e `cClassTribReg`.
    trib_regular: tuple[str, str] | None = None
    #: `gDif`: `pDifUF`, `pDifMun` e `pDifCBS`.
    diferimento: tuple[Decimal, Decimal, Decimal] | None = None
    imovel: Imovel | None = None
    bens_moveis: list[BemMovel] = field(default_factory=list)
    condominios: Condominios | None = None


@dataclass(slots=True)
class InfoComplementares:
    """Grupo `serv/infoCompl` (`TCInfoCompl`)."""

    id_doc_tec: str | None = None
    doc_ref: str | None = None
    x_ped: str | None = None
    itens_ped: list[str] = field(default_factory=list)
    x_inf_comp: str | None = None


@dataclass(slots=True)
class DpsInput:
    """Entrada completa para montar uma DPS."""

    ambiente: AmbienteFiscal
    c_mun_emissor: str
    serie: int
    n_dps: int
    dh_emi: datetime
    prestador: Prestador
    c_trib_nac: str
    x_desc_serv: str
    valor: Decimal
    tributacao: Tributacao = field(default_factory=Tributacao)
    tomador: Tomador | None = None
    c_trib_mun: str | None = None
    #: `cNBS` da DPS sem o grupo IBS/CBS; com ele, vale o do grupo.
    c_nbs: str | None = None
    c_int_contrib: str | None = None
    info_compl: InfoComplementares | None = None
    c_loc_prestacao: str | None = None
    v_desc_incond: Decimal | None = None
    v_desc_cond: Decimal | None = None
    ibscbs: Ibscbs | None = None
    tp_emit: str = "1"
    #: `opSimpNac` de quem emite; `None` = o do prestador. Com `tpEmit` 2 e 3 a DPS não o leva, mas as regras o usam.
    op_simp_nac_de_quem_emite: str | None = None
    #: `cMotivoEmisTI`: por que o tomador ou o intermediário emite. A regra só aceita 1, importação de serviço.
    c_motivo_emis_ti: str | None = None
    ver_aplic: str = VER_APLIC_PADRAO
    intermediario: Tomador | None = None
    c_pais_prestacao: str | None = None
    comercio_exterior: ComercioExterior | None = None
    obra: Obra | None = None
    #: Versão do leiaute desta DPS. `None` = `versao_para_emissao(ambiente, dh_emi)`, que lê
    #: `NFSE_VERSAO_LEIAUTE_PRODUCAO` — a mesma chave que o serviço de emissão usa para escolher o endpoint (ADR 0017).
    versao_leiaute: VersaoLeiaute | None = None
    ajuste_bc: AjusteBC | None = None
    atv_evento: AtividadeEvento | None = None
    #: NFS-e substituída por esta DPS (`subst`).
    substituicao: Substituicao | None = None
    #: `dCompet`: a data da prestação do serviço. `None` = a data de `dh_emi`. A substituta mantém a competência da substituída (regras E0059 a
    #: E0064 do Anexo I: a data de competência não muda na substituição).
    d_compet: date | None = None
    #: Instante real do envio, quando `dh_emi` é o do cliente (`/v2`): é ele, e não `dh_emi`, que diz qual estrutura o
    #: leiaute do ambiente aceita hoje. `None` = `dh_emi`.
    enviada_em: datetime | None = None

    @property
    def documento_do_emitente(self) -> str:
        """CNPJ ou CPF de quem emite a DPS, que é o do `Id` dela e o da chave da nota."""
        emitente = {"2": self.tomador, "3": self.intermediario}.get(self.tp_emit, self.prestador)
        return (emitente.documento or "") if emitente is not None else ""

    @property
    def op_simp_nac_do_emitente(self) -> str:
        """O regime nas regras que falam do emitente da DPS: E0313, E0676, E0710, E0712 e E0713."""
        return self.op_simp_nac_de_quem_emite or self.prestador.op_simp_nac


def versao_da_dps(entrada: DpsInput) -> VersaoLeiaute:
    """Versão do leiaute da DPS: a fixada na entrada ou a da regra de emissão."""
    if entrada.versao_leiaute is not None:
        return entrada.versao_leiaute
    return versao_para_emissao(entrada.ambiente, entrada.dh_emi)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def id_dps(c_mun: str, documento: str, serie: str | int, n_dps: int) -> str:
    """Identificador da DPS: 45 posições.

    ``DPS`` + cMun(7) + tpInsc(1) + inscrição(14) + série(5) + nDPS(15).
    ``tpInsc``: 1 para CPF (11 dígitos), 2 para CNPJ.
    """
    # CNPJ (alfanumérico aceito: `TSIdDPS` é `DPS[0-9]{7}(1[0-9]{14}|2[0-9A-Z]{14})[0-9]{20}`) ou CPF.
    doc = normalizar_documento(documento)
    if not doc:
        raise ErroDps(
            "documento do prestador ausente, ou do tomador ou intermediário que emite: é ele que define o Id da DPS"
        )
    tp_insc = "1" if len(doc) == 11 else "2"
    return f"DPS{c_mun}{tp_insc}{doc.zfill(14)}{int(serie):05d}{int(n_dps):015d}"


def _em_centavos(valor: Decimal) -> Decimal:
    """Arredondamento de todo valor escrito no XML."""
    return valor.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def formatar_decimal(valor: Decimal | None) -> str | None:
    """Formata com 2 casas e ponto decimal, como o leiaute exige."""
    if valor is None:
        return None
    return f"{_em_centavos(valor):.2f}"


def _decimal(valor: object | None) -> Decimal | None:
    if valor is None or valor == "":
        return None
    try:
        return Decimal(str(valor))
    except InvalidOperation as exc:
        raise ErroDps(f"valor numérico inválido: {valor!r}") from exc


def _sub(pai: ET.Element, tag: str, texto: str | None = None) -> ET.Element:
    elemento = ET.SubElement(pai, f"{{{NS_NFSE}}}{tag}")
    if texto is not None:
        elemento.text = texto
    return elemento


def _opt(pai: ET.Element, tag: str, texto: str | None) -> None:
    if texto not in (None, ""):
        _sub(pai, tag, texto)


# ---------------------------------------------------------------------------
# Validação
# ---------------------------------------------------------------------------
def _validar(entrada: DpsInput) -> None:
    if not _RE_MUNICIPIO.match(entrada.c_mun_emissor or ""):
        raise ErroDps(
            f"código do município emissor inválido: {entrada.c_mun_emissor!r} (7 dígitos)"
        )

    serie = int(entrada.serie)
    if not SERIE_API_MIN <= serie <= SERIE_API_MAX:
        # Aba "RN DPS_NFS-e 1.02", linha 161 (observação): "00001 a 49999 - Emissão com aplicativo próprio".
        raise ErroRegraDps(
            "E0010",
            "serie",
            f"série fora da faixa da emissão por aplicativo próprio ({SERIE_API_MIN} a {SERIE_API_MAX}); "
            "50000 a 69999 é do Emissor Móvel, 70000 a 79999 do Emissor Web e 80000 a 89999 da transcrição manual",
        )
    if entrada.n_dps < 1:
        raise ErroDps("número da DPS deve ser maior que zero")
    if entrada.dh_emi.tzinfo is None:
        raise ErroDps("dhEmi precisa de fuso horário: data sem fuso muda o dia da competência")
    valor = _decimal(entrada.valor)
    if valor is None or valor <= 0:
        raise ErroDps("valor do serviço deve ser maior que zero")
    if not (entrada.x_desc_serv or "").strip():
        raise ErroDps("descrição do serviço é obrigatória")
    if len(entrada.x_desc_serv) > 2000:
        raise ErroDps("descrição do serviço acima de 2000 caracteres")

    if not _RE_CTRIBNAC.match(entrada.c_trib_nac or ""):
        raise ErroDps(f"cTribNac inválido: {entrada.c_trib_nac!r} (6 dígitos)")
    if entrada.c_trib_mun and not (entrada.c_trib_mun.isascii() and entrada.c_trib_mun.isdigit()):
        raise ErroDps(f"cTribMun inválido: {entrada.c_trib_mun!r}")

    prest = entrada.prestador
    if prest.op_simp_nac not in OP_SIMP_NAC:
        raise ErroDps(f"opSimpNac inválido: {prest.op_simp_nac!r} (1, 2 ou 3)")
    if prest.reg_esp_trib not in REG_ESP_TRIB:
        raise ErroDps(f"regEspTrib inválido: {prest.reg_esp_trib!r}")
    if prest.op_simp_nac == "3" and not prest.reg_ap_trib_sn:
        # Linha 251.
        raise ErroRegraDps(
            "E0166", "regApTribSN", "ME/EPP do Simples (opSimpNac=3) exige regApTribSN"
        )

    trib = entrada.tributacao
    if trib.trib_issqn not in TRIB_ISSQN:
        raise ErroDps(f"tribISSQN inválido: {trib.trib_issqn!r} (1 a 4)")
    if trib.tp_ret_issqn not in TP_RET_ISSQN:
        raise ErroDps(f"tpRetISSQN inválido: {trib.tp_ret_issqn!r} (1, 2 ou 3)")
    if entrada.tp_emit not in TP_EMIT:
        raise ErroDps(f"tpEmit inválido: {entrada.tp_emit!r} (1, 2 ou 3)")

    if entrada.c_pais_prestacao and entrada.c_loc_prestacao:
        raise ErroDps("informe cPaisPrestacao ou cLocPrestacao, não ambos")
    if entrada.c_pais_prestacao and not _RE_PAIS_ISO.fullmatch(entrada.c_pais_prestacao):
        raise ErroDps("cPaisPrestacao deve ser código de país ISO 3166-1 alfa-2")
    if entrada.c_pais_prestacao == PAIS_BRASIL_ISO3166_1:
        # Aba "RN DPS_NFS-e 1.02", linha 371: "deve existir na tabela de país ISO2 e ser diferente de Brasil (BR)". O
        # XSD aceita (`TSCodPaisISO`), a regra não. Recusado aqui, cPaisPrestacao adiante é sempre exterior.
        raise ErroRegraDps(
            "E0304",
            "c_pais_prestacao",
            "o país da prestação tem de ser diferente do Brasil; serviço prestado no Brasil informa o município "
            "(cLocPrestacao)",
        )

    if (
        trib.tp_ret_issqn == "2"
        and entrada.tp_emit != "2"
        and (entrada.tomador is None or not isinstance(entrada.tomador.endereco, Endereco))
    ):
        raise ErroDps("endereço nacional do tomador é obrigatório quando tpRetISSQN=2 e tpEmit≠2")

    exige_comercio_exterior = entrada.tp_emit == "1" and (
        isinstance(entrada.tomador.endereco if entrada.tomador else None, EnderecoExterior)
        or isinstance(
            entrada.intermediario.endereco if entrada.intermediario else None,
            EnderecoExterior,
        )
        or bool(entrada.c_pais_prestacao)
        or trib.trib_issqn == "3"
    )
    if exige_comercio_exterior and entrada.comercio_exterior is None:
        raise ErroDps(
            "E0330: grupo comExt obrigatório para exportação; informe os dados de comércio exterior"
        )

    if entrada.comercio_exterior is not None:
        obrigatorios_comex = (
            "md_prestacao",
            "vinc_prest",
            "tp_moeda",
            "mec_af_comex_prestador",
            "mec_af_comex_tomador",
            "mov_temp_bens",
            "mdic",
        )
        if any(
            not getattr(entrada.comercio_exterior, campo).strip() for campo in obrigatorios_comex
        ):
            raise ErroDps(
                "comExt exige mdPrestacao, vincPrest, tpMoeda, mecAFComexP, mecAFComexT, movTempBens e mdic"
            )

    _validar_endereco(prest.endereco, "prestador")
    for papel, pessoa in (("tomador", entrada.tomador), ("intermediário", entrada.intermediario)):
        if pessoa is not None:
            # E0233 (linha 280): o tomador identificado tem nome; E0292 (linha 350): o intermediário, só com NIF.
            # Quem emite vai sem nome (E0225 e E0295).
            emite = entrada.tp_emit == ("2" if papel == "tomador" else "3")
            exige_nome = not pessoa.c_nao_nif if papel == "tomador" else bool(pessoa.nif)
            if exige_nome and not emite and not (pessoa.nome or "").strip():
                raise ErroDps(f"nome do {papel} é obrigatório quando informado")
            if pessoa.documento:
                doc = normalizar_cnpj(pessoa.documento)
                if len(doc) not in (11, 14):
                    raise ErroDps(
                        f"documento do {papel} inválido: precisa ser CPF (11 dígitos) ou CNPJ (14), "
                        f"recebido com {len(doc)} posições"
                    )
            if pessoa.endereco is not None:
                _validar_endereco(pessoa.endereco, papel)

    if entrada.ibscbs is not None:
        ibs = entrada.ibscbs
        if ibs.c_ind_op is not None and not _RE_CINDOP.match(ibs.c_ind_op):
            raise ErroDps(f"cIndOp do IBS/CBS inválido: {ibs.c_ind_op!r} (6 dígitos)")
        if not _RE_CCLASSTRIB.match(ibs.c_class_trib or ""):
            raise ErroDps(f"cClassTrib do IBS/CBS inválido: {ibs.c_class_trib!r} (6 dígitos)")
        if not _RE_NBS.match(ibs.c_nbs or ""):
            raise ErroDps("com IBS/CBS o código NBS do serviço é obrigatório (9 dígitos)")
        if ibs.ind_dest not in {None, "0", "1"}:
            raise ErroDps(f"indDest inválido: {ibs.ind_dest!r} (0 ou 1)")
        if ibs.destinatario is not None:
            if not (ibs.destinatario.nome or "").strip():
                raise ErroDps("nome do destinatário é obrigatório quando informado (dest/xNome)")
            _validar_endereco(ibs.destinatario.endereco, "destinatário")

    _validar_regras_anexo_i(entrada)


#: Subitens que exigem o grupo `obra` (E0370, aba "RN DPS_NFS-e 1.02", linha 401). O texto da regra escreve "07.05,01"
#: e, na mensagem, "1414.03": são 07.05.01 e 14.14.03, os únicos códigos da lista nacional com esses dígitos.
#: Os subitens do item 7 também vedam o grupo `imovel` do IBS/CBS (E0931, linha 621).
SUBITENS_DE_CONSTRUCAO = frozenset(
    {
        "070201",
        "070202",
        "070401",
        "070501",
        "070502",
        "070601",
        "070602",
        "070701",
        "070801",
        "071701",
        "071901",
    }
)
SUBITENS_COM_OBRA = SUBITENS_DE_CONSTRUCAO | {"141403", "141404"}
#: País que o sistema próprio do município usa quando não sabe o país (E0246, observações 1 e 2): proibido na DPS
#: enviada à Sefin Nacional, que é o único destino desta biblioteca.
PAIS_DESCONHECIDO = "ZZ"
#: E0850 (Anexo I v1.02, linha 606): IBS/CBS "somente a partir da data de competência 01/01/2026".
INICIO_IBSCBS = date(2026, 1, 1)
_RE_EMAIL_ESTRUTURA = re.compile(r"[^@\s]+@[^@\s.]+(\.[^@\s.]+)+")


#: Serviços com o ISSQN devido no local da prestação: aba "MUN.INCID_INFO.SERV_ISSQN" do Anexo I v1.02 (igual no v1.01),
#: coluna "Local da Prestação (LP)". Os demais seguem a regra geral da aba, o estabelecimento do prestador.
INCIDENCIA_NO_LOCAL_DA_PRESTACAO = frozenset(
    [
        "030401",
        "030402",
        "030403",
        "030501",
        "070201",
        "070202",
        "070401",
        "070501",
        "070502",
        "070901",
        "070902",
        "071001",
        "071002",
        "071101",
        "071102",
        "071201",
        "071601",
        "071701",
        "071801",
        "071901",
        "110101",
        "110102",
        "110201",
        "110401",
        "110402",
        "120101",
        "120201",
        "120301",
        "120401",
        "120501",
        "120601",
        "120701",
        "120801",
        "120901",
        "120902",
        "120903",
        "121001",
        "121101",
        "121201",
        "121401",
        "121501",
        "121601",
        "121701",
        "141401",
        "141402",
        "141403",
        "141404",
        "160101",
        "160102",
        "160103",
        "160104",
        "160201",
        "171001",
        "171002",
        "200101",
        "200201",
        "200301",
        "220101",
    ]
)
#: Mesma aba, coluna "Estabelecimento / Domicílio do Tomador (ET)".
INCIDENCIA_NO_TOMADOR = frozenset({"170501"})
#: `cLocPrestacao` de "Águas Marítimas": a incidência volta ao prestador, menos no 20.01.01 (nota * da mesma aba).
AGUAS_MARITIMAS = "0000000"


def _exportacao_vedada(entrada: DpsInput) -> bool:
    """Se, com prestação no Brasil, o cenário é dos que a E0529 recusa (os outros são da E0590).

    Incidência no local da prestação: sempre. Incidência no tomador: só com endereço dele no Brasil; no exterior ou não
    informado, a linha 532 (E0590) é que se aplica.
    """
    codigo = entrada.c_trib_nac
    if codigo in INCIDENCIA_NO_TOMADOR:
        return entrada.tomador is not None and isinstance(entrada.tomador.endereco, Endereco)
    return codigo in INCIDENCIA_NO_LOCAL_DA_PRESTACAO and (
        entrada.c_loc_prestacao != AGUAS_MARITIMAS or codigo == "200101"
    )


def _endereco_no_exterior(pessoa: Tomador | None) -> bool:
    return pessoa is not None and isinstance(pessoa.endereco, EnderecoExterior)


def _validar_regras_anexo_i(entrada: DpsInput) -> None:
    """Regras do Anexo I v1.02 que se decidem só com a entrada, citadas pela linha da aba "RN DPS_NFS-e 1.02".

    Ficam de fora as que dependem de cadastro ou parametrização do Sistema Nacional (convênio, CNC, CNPJ, Simples,
    parâmetros do município): essas a SEFIN decide, e `app/nfse/errors.py` orienta.
    """
    trib = entrada.tributacao
    tomador = entrada.tomador
    exportacao = (
        _endereco_no_exterior(tomador)
        or _endereco_no_exterior(entrada.intermediario)
        or bool(entrada.c_pais_prestacao)
    )

    d_compet = entrada.d_compet or entrada.dh_emi.date()
    # E0015, linha 164: a competência "deve ser anterior ou igual à data de emissão (dhEmi) da DPS".
    if d_compet > entrada.dh_emi.date():
        raise ErroRegraDps(
            "E0015", "d_compet", "a data de competência não pode ser posterior à data de emissão"
        )
    # E0850, linha 606.
    if entrada.ibscbs is not None and d_compet < INICIO_IBSCBS:
        raise ErroRegraDps(
            "E0850", "ibscbs", "o grupo IBS/CBS só é aceito a partir da competência 01/01/2026"
        )

    # E0202, linha 263: "CNPJ do tomador é igual ao CNPJ do prestador. Para efeitos desta regra comparar o CNPJ
    # completo."
    documento_tomador = normalizar_cnpj(tomador.documento or "") if tomador is not None else ""
    if len(documento_tomador) == 14 and documento_tomador == normalizar_cnpj(
        entrada.prestador.documento
    ):
        raise ErroRegraDps(
            "E0202", "tomador.documento", "o tomador do serviço não pode ser o próprio prestador"
        )

    # E0247, linha 301: "Email deve ser informado conforme estrutura (conter @, ponto etc.)."
    if tomador is not None and tomador.email and not email_valido(tomador.email):
        raise ErroRegraDps(
            "E0247",
            "tomador.email",
            "e-mail do tomador fora da estrutura exigida (endereço com @ e domínio com ponto)",
        )

    # E0246, linha 292, observação 2: cPais = ZZ "não é permitido na DPS enviada para a Sefin Nacional NFS-e".
    if _endereco_no_exterior(tomador):
        assert tomador is not None and isinstance(tomador.endereco, EnderecoExterior)
        if tomador.endereco.codigo_pais == PAIS_DESCONHECIDO:
            raise ErroRegraDps(
                "E0246",
                "tomador.endereco.codigo_pais",
                "o país desconhecido (ZZ) é só do compartilhamento pelo sistema próprio do município; na DPS "
                "enviada à Sefin Nacional o país do tomador no exterior tem de existir",
            )

    c_nbs = _nbs(entrada)
    # E0316, linha 379: o NBS informado tem de existir na tabela do Anexo B (NBS 2.0), versionada no pacote.
    if c_nbs is not None and not tabela_nbs.valido_para_dps(c_nbs):
        raise ErroRegraDps(
            "E0316",
            "ibscbs.c_nbs",
            "código NBS inexistente na tabela NBS do Anexo B (NBS 2.0) do Sistema Nacional",
        )
    # E0318, linha 380: emitente prestador com tomador ou intermediário no exterior, ou com cPaisPrestacao, "então é
    # obrigatório informar na DPS um item da NBS".
    if entrada.tp_emit == "1" and exportacao and c_nbs is None:
        raise ErroRegraDps(
            "E0318",
            "ibscbs.c_nbs",
            "exportação de serviço exige um item da NBS na DPS",
        )

    c_trib_nac = entrada.c_trib_nac
    # E0532, linha 528: serviço 99.XX.XX "não há incidência do ISSQN (tribISSQN = 4)".
    if c_trib_nac.startswith("99") and trib.trib_issqn != "4":
        raise ErroRegraDps(
            "E0532",
            "tributacao.trib_issqn",
            "o serviço 99.XX.XX (sem incidência de ISSQN e ICMS) exige tribISSQN = 4 (não incidência)",
        )

    # Prestador emitindo, exportação (tribISSQN = 3) e local da prestação no Brasil: os doze cenários possíveis da aba
    # "EXPORTACAO_EMISSÃO_NFS-e" são recusa certa, cada um por uma das duas regras, conforme o local de incidência.
    if entrada.tp_emit == "1" and trib.trib_issqn == "3" and not entrada.c_pais_prestacao:
        if _exportacao_vedada(entrada):
            # E0529, linha 525: cenários 6, 10, 34, 38, 66 e 80.
            raise ErroRegraDps(
                "E0529",
                "tributacao.trib_issqn",
                "com o local da prestação no Brasil e a incidência deste serviço no local da prestação ou no do "
                "tomador no Brasil, a operação é tributável e não exportação (tribISSQN = 3)",
            )
        # E0590, linha 532: cenários 2, 30, 58, 62, 72 e 76.
        if trib.c_pais_result is None:
            raise ErroRegraDps(
                "E0590",
                "tributacao.trib_issqn",
                "exportação (tribISSQN = 3) com o local da prestação no Brasil exige o país do resultado do serviço "
                "(cPaisResult); serviço com incidência no local da prestação seria recusado pela E0529",
            )
    elif trib.c_pais_result is not None:
        # E0591, linha 533: cPaisResult só nos seis cenários da E0590.
        raise ErroRegraDps(
            "E0591",
            "cPaisResult",
            "cPaisResult só é informado na exportação (tribISSQN = 3) com o local da prestação no Brasil",
        )

    # E0370, linha 401: os subitens de obra exigem o grupo `obra`.
    if c_trib_nac in SUBITENS_COM_OBRA and entrada.obra is None:
        raise ErroRegraDps(
            "E0370",
            "c_trib_nac",
            "o subitem exige o grupo de informações de obra (serv/obra)",
        )

    # E0390, linha 418: item 12 ou subitem 17.10 exigem o grupo `atvEvento`.
    if (
        c_trib_nac.startswith("12") or c_trib_nac.startswith("1710")
    ) and entrada.atv_evento is None:
        raise ErroRegraDps(
            "E0390",
            "atv_evento",
            "o item 12 e o subitem 17.10 exigem o grupo de informações de atividade/evento (serv/atvEvento)",
        )


def _validar_conteudo(entrada: DpsInput) -> None:
    """As regras do conteúdo fiscal (`app/nfse/regras_conteudo.py`)."""
    from app.nfse.regras_conteudo import regras

    _recusar(regras(entrada))


def _recusar(regras: list[tuple[bool, str, str, str]]) -> None:
    for violada, regra, campo, motivo in regras:
        if violada:
            raise ErroRegraDps(regra, campo, motivo)


def _nbs(entrada: DpsInput) -> str | None:
    return entrada.ibscbs.c_nbs if entrada.ibscbs is not None else entrada.c_nbs


def email_valido(email: str) -> bool:
    """Estrutura que as regras de e-mail exigem (E0247, E0300 e E0930: "conter @, ponto etc.")."""
    return _RE_EMAIL_ESTRUTURA.fullmatch(email) is not None


def _validar_substituicao(subst: Substituicao, versao: VersaoLeiaute) -> None:
    """Forma do grupo `subst`: chave no padrão da versão da DPS, motivo do domínio e descrição no tamanho."""
    if not perfil(versao).chave_valida(subst.chave):
        raise ErroDps(
            f"chSubstda fora do padrão TSChaveNFSe do leiaute {versao.value}: a NFS-e substituída não pode ser "
            "referenciada por uma DPS desta versão"
        )
    if subst.c_motivo not in MOTIVOS_SUBSTITUICAO:
        raise ErroDps(
            f"cMotivo da substituição inválido: {subst.c_motivo!r} (01, 02, 03, 04, 05 ou 99)"
        )
    if subst.x_motivo is None:
        if subst.c_motivo == "99":
            raise ErroDps("cMotivo 99 exige xMotivo (regra E0078 do Anexo I)")
        return
    if not 15 <= len(subst.x_motivo.strip()) <= 255:
        raise ErroDps("xMotivo da substituição tem de 15 a 255 caracteres (TSMotivo)")


def _validar_grupos_nt009(entrada: DpsInput, versao: VersaoLeiaute, nt009: bool) -> None:
    """Forma dos grupos da NT 009 que a biblioteca monta (itens 2.3, 2.6, 2.7, 2.13, 2.14 e 2.15 da v1.02)."""
    ibs = entrada.ibscbs
    grupos_ibscbs = ibs is not None and (
        ibs.imovel is not None or bool(ibs.bens_moveis) or ibs.condominios is not None
    )
    if not nt009 and (
        entrada.ajuste_bc is not None or entrada.atv_evento is not None or grupos_ibscbs
    ):
        raise ErroDps(
            "vAjusteBC, atvEvento, imovel, bensMoveis e condominios são grupos da NT 009: o leiaute "
            "anterior não os declara"
        )
    if entrada.ajuste_bc is not None:
        _validar_ajuste_bc(entrada.ajuste_bc)
    if entrada.obra is not None:
        _validar_obra(entrada.obra)
    if entrada.atv_evento is not None:
        _validar_atv_evento(entrada.atv_evento, entrada.c_trib_nac)
    if ibs is None:
        return
    if ibs.imovel is not None:
        _validar_imovel(ibs.imovel, versao)
    if len(ibs.bens_moveis) > MAX_BENS_MOVEIS:
        raise ErroDps(
            f"bensMoveis aceita até {MAX_BENS_MOVEIS} ocorrências (NT 009 v1.02 item 2.7)"
        )
    for bem in ibs.bens_moveis:
        if not re.fullmatch(r"[0-9]{8}", bem.ncm or ""):
            raise ErroDps(f"cNCMBemMovel inválido: {bem.ncm!r} (8 dígitos)")
        if not (bem.descricao or "").strip():
            raise ErroDps("xNCMBemMovel é obrigatório em bensMoveis")
        # `TSNum3Dig` (XSD 1.02): `[0-9]{1}[0-9]{0,2}`, inteiro de até 3 dígitos. Fração não é truncada: é recusada.
        if isinstance(bem.quantidade, bool) or not isinstance(bem.quantidade, int):
            raise ErroDps(f"qtdNCMBemMovel é inteiro (TSNum3Dig): {bem.quantidade!r}")
        if not 1 <= bem.quantidade <= 999:
            raise ErroDps(f"qtdNCMBemMovel fora da faixa 1 a 999: {bem.quantidade!r}")
    if ibs.condominios is not None:
        _validar_condominios(entrada, ibs)


def _nao_negativo(valor: Decimal | None, campo: str) -> Decimal | None:
    numero = _decimal(valor)
    if numero is not None and numero < 0:
        raise ErroDps(f"{campo} não pode ser negativo")
    return numero


def _validar_ajuste_bc(ajuste: AjusteBC) -> None:
    if ajuste.p_ajuste_issqn is not None and ajuste.v_ajuste_issqn is not None:
        raise ErroDps("vAjusteBC: informe pAjusteBCISSQN ou vAjusteBCISSQN, não ambos (xs:choice)")
    percentual = _nao_negativo(ajuste.p_ajuste_issqn, "pAjusteBCISSQN")
    if percentual is not None and percentual > 100:
        raise ErroDps("pAjusteBCISSQN é percentual: até 100")
    _nao_negativo(ajuste.v_ajuste_issqn, "vAjusteBCISSQN")
    _decimal(ajuste.v_ajuste_ibscbs_comext)
    if len(ajuste.documentos) > MAX_DOCUMENTOS_AJUSTE_BC:
        raise ErroDps(f"vAjusteBC/documentos aceita até {MAX_DOCUMENTOS_AJUSTE_BC} docAjusteBC")
    for doc in ajuste.documentos:
        if doc.tp_ajuste not in TP_AJUSTE_BC:
            raise ErroDps(
                f"tpAjusteBC inválido: {doc.tp_ajuste!r}; os tipos 1, 3 e 4 foram descontinuados "
                "(NT 009 v1.02 item 2.3)"
            )
        total = _nao_negativo(doc.v_tot_doc, "vTotDoc")
        aplicado = _nao_negativo(doc.v_ajuste_aplic, "vAjusteAplic")
        if total is None or aplicado is None:
            raise ErroDps("docAjusteBC exige vTotDoc e vAjusteAplic")
        if aplicado > total:
            raise ErroDps("vAjusteAplic deve ser menor ou igual a vTotDoc (NT 009 v1.02 item 2.3)")
        origens = [
            o for o in (doc.dfe_nacional, doc.doc_fiscal_outro, doc.doc_outro) if o is not None
        ]
        if len(origens) != 1:
            raise ErroDps(
                "docAjusteBC exige exatamente um entre dFeNacional, docFiscalOutro e docOutro"
            )
        if doc.dfe_nacional is not None and doc.dfe_nacional.tipo_chave not in TIPO_CHAVE_DFE:
            raise ErroDps(f"tipoChaveDFe inválido: {doc.dfe_nacional.tipo_chave!r} (1, 2, 3 ou 9)")
        if doc.doc_fiscal_outro is not None and not _RE_MUNICIPIO.match(
            doc.doc_fiscal_outro.c_mun or ""
        ):
            raise ErroDps(f"cMunDocFiscal inválido: {doc.doc_fiscal_outro.c_mun!r} (7 dígitos)")
        if doc.fornecedor is not None:
            documento = normalizar_cnpj(doc.fornecedor.documento or "")
            # `TCInfoPessoa` e a E0498 (linha 510) admitem o fornecedor no exterior, identificado por NIF.
            if len(documento) not in (11, 14) and not doc.fornecedor.nif:
                raise ErroDps("fornec exige CNPJ, CPF ou NIF do fornecedor (docAjusteBC/fornec)")
            _validar_endereco(doc.fornecedor.endereco, "fornecedor")


def _validar_endereco_simples(end: EnderecoSimples, papel: str) -> None:
    if (end.cep is None) == (end.exterior is None):
        raise ErroDps(f"endereço {papel} exige CEP ou endereço no exterior, um dos dois")
    if end.cep is not None and len(apenas_digitos(end.cep)) != 8:
        raise ErroDps(f"CEP {papel} inválido: {end.cep!r}")


def _validar_obra(obra: Obra) -> None:
    """Forma do grupo `obra`. O dígito do CIB (E0373) e o CEP no município da prestação (E0380) são da SEFIN."""
    if sum(valor is not None for valor in (obra.c_obra, obra.c_cib, obra.endereco)) != 1:
        raise ErroDps("obra exige exatamente um entre cObra, cCIB e end (xs:choice)")
    for tag, valor in (("cObra", obra.c_obra), ("inscImobFisc", obra.insc_imob_fisc)):
        if valor is not None and not (valor.strip() and len(valor) <= 30):
            raise ErroDps(f"obra/{tag} tem de 1 a 30 caracteres")
    if obra.c_cib is not None and len(obra.c_cib.strip()) != 8:
        raise ErroDps(f"obra/cCIB tem 8 caracteres: {obra.c_cib!r}")
    if obra.endereco is not None:
        _validar_endereco_simples(obra.endereco, "da obra")


def _validar_atv_evento(evento: AtividadeEvento, c_trib_nac: str) -> None:
    if not (evento.nome or "").strip():
        raise ErroDps("atvEvento/xNome é obrigatório")
    if evento.dt_fim < evento.dt_ini:
        raise ErroDps("atvEvento: dtFim anterior a dtIni")
    if (evento.id_atv_evt is None) == (evento.endereco is None):
        raise ErroDps("atvEvento exige idAtvEvt ou end, um dos dois (xs:choice)")
    if evento.c_mun is not None:
        if not _RE_MUNICIPIO.match(evento.c_mun):
            raise ErroDps(f"atvEvento/cMun inválido: {evento.c_mun!r} (7 dígitos)")
        if c_trib_nac[:4] not in SUBITENS_MUNICIPIO_EVENTO:
            raise ErroDps(
                "atvEvento/cMun só vale para os subitens 12.13 e 17.10 (NT 009 v1.02 item 2.14); "
                f"cTribNac {c_trib_nac!r}"
            )
    if evento.endereco is not None:
        _validar_endereco_simples(evento.endereco, "do evento")


def _validar_imovel(imovel: Imovel, versao: VersaoLeiaute) -> None:
    if not _RE_MUNICIPIO.match(imovel.c_mun or ""):
        raise ErroDps(f"imovel/cMun inválido: {imovel.c_mun!r} (7 dígitos)")
    if imovel.locacao is not None:
        copropriedade = _nao_negativo(imovel.locacao.p_copropriedade, "pCopropriedade")
        if copropriedade is None or not 0 < copropriedade <= 100:
            raise ErroDps(
                "pCopropriedade é percentual maior que 0 e até 100 (NT 009 v1.02 item 2.6)"
            )
        _nao_negativo(imovel.locacao.v_tot_oper, "vTotOper")
        _nao_negativo(imovel.locacao.v_desc_incond_tot, "vDescIncondTot")
        _nao_negativo(imovel.locacao.v_desc_cond_tot, "vDescCondTot")
    if len(imovel.unidades) > MAX_UNIDADES_IMOBILIARIAS:
        raise ErroDps(f"gUnidImob aceita até {MAX_UNIDADES_IMOBILIARIAS} unidades (item 2.6)")
    limite = perfil(versao).max_ajustes_loc_imoveis
    for unidade in imovel.unidades:
        if (unidade.c_cib is None) == (unidade.endereco is None):
            raise ErroDps("gUnidImob exige cCIB ou end, um dos dois (xs:choice)")
        if unidade.c_cib is not None and len(unidade.c_cib) != 8:
            raise ErroDps(f"cCIB tem 8 caracteres: {unidade.c_cib!r}")
        if unidade.endereco is not None and len(apenas_digitos(unidade.endereco.cep)) != 8:
            raise ErroDps(f"CEP do imóvel inválido: {unidade.endereco.cep!r}")
        if len(unidade.ajustes) > limite:
            raise ErroDps(
                f"gAjusteBCLocImoveis aceita até {limite} ocorrências por unidade no leiaute "
                f"{versao.value}"
            )
        for ajuste in unidade.ajustes:
            if ajuste.tp_ajuste not in TP_AJUSTE_LOC_IMOVEIS:
                raise ErroDps(f"tpAjusteBCLocImoveis inválido: {ajuste.tp_ajuste!r}")
            _nao_negativo(ajuste.valor, "vAjusteBCLocImoveis")


def _soma(valores: list[Decimal]) -> Decimal:
    """Soma dos valores como saem no XML: cada um arredondado antes, não o total."""
    return sum((_em_centavos(Decimal(str(v))) for v in valores), Decimal(0))


def _validar_condominios(entrada: DpsInput, ibs: Ibscbs) -> None:
    """Item 2.15 da NT 009 v1.02: grupo exclusivo do 99.05, com `imovel` obrigatório e as fórmulas de valor."""
    condominios = ibs.condominios
    assert condominios is not None
    if not entrada.c_trib_nac.startswith(SUBITEM_CONDOMINIOS):
        raise ErroDps(
            "condominios é exclusivo das operações condominiais (código 99.05.01, NT 009 v1.02 item "
            f"2.15); cTribNac {entrada.c_trib_nac!r}"
        )
    if ibs.imovel is None:
        raise ErroDps("operação condominial exige o grupo imovel (NT 009 v1.02 item 2.15)")
    if not 1 <= len(condominios.cobrancas) <= MAX_COBRANCAS_CONDOMINIO:
        raise ErroDps(f"condominios exige de 1 a {MAX_COBRANCAS_CONDOMINIO} gCobranca")
    if len(condominios.descontos) > MAX_DESCONTOS_CONDOMINIO:
        raise ErroDps(f"condominios aceita até {MAX_DESCONTOS_CONDOMINIO} gDesconto")
    for cobranca in condominios.cobrancas:
        if cobranca.tp_cobranca not in TP_COBRANCA_CONDOMINIO:
            raise ErroDps(f"tpCobranca inválido: {cobranca.tp_cobranca!r}")
        _nao_negativo(cobranca.valor, "vCobranca")
        if len(cobranca.detalhes) > MAX_DETALHES_COBRANCA:
            raise ErroDps(f"gCobranca aceita até {MAX_DETALHES_COBRANCA} gDetCobranca")
        for detalhe in cobranca.detalhes:
            if detalhe.tp_detalhe not in TP_DET_COBRANCA_CONDOMINIO:
                raise ErroDps(f"tpDetCobranca inválido: {detalhe.tp_detalhe!r}")
            _nao_negativo(detalhe.valor, "vDetCobranca")
    for desconto in condominios.descontos:
        if desconto.tp_desconto not in TP_DESCONTO_CONDOMINIO:
            raise ErroDps(f"tpDesconto inválido: {desconto.tp_desconto!r} (1 ou 2)")
        if not (desconto.descricao or "").strip():
            raise ErroDps("gDesconto/xTpDesconto é obrigatório")
        _nao_negativo(desconto.valor, "vDesconto")

    # Fórmulas do item 2.15 (OBS2 de vServ, vDescIncond e vDescCond): a DPS do 99.05 é a soma das cobranças.
    v_serv = _soma([entrada.valor])
    if v_serv != _soma([c.valor for c in condominios.cobrancas]):
        raise ErroDps(
            "no subitem 99.05, vServ deve ser a soma de vCobranca (NT 009 v1.02 item 2.15)"
        )
    for tipo, informado, campo in (
        ("1", entrada.v_desc_incond, "vDescIncond"),
        ("2", entrada.v_desc_cond, "vDescCond"),
    ):
        esperado = _soma([d.valor for d in condominios.descontos if d.tp_desconto == tipo])
        if _soma([informado or Decimal(0)]) != esperado:
            raise ErroDps(
                f"no subitem 99.05, {campo} deve ser a soma de vDesconto do tipo {tipo} "
                "(NT 009 v1.02 item 2.15)"
            )


def _validar_endereco(endereco: Endereco | EnderecoExterior | None, papel: str) -> None:
    if endereco is None:
        return
    if isinstance(endereco, EnderecoExterior):
        if not _RE_PAIS_ISO.fullmatch(endereco.codigo_pais or ""):
            raise ErroDps(f"código do país do {papel} inválido: {endereco.codigo_pais!r}")
        if endereco.codigo_pais == PAIS_BRASIL_ISO3166_1:
            raise ErroDps(f"endereço do {papel} no Brasil deve usar o formato nacional")
        if not all((endereco.codigo_postal, endereco.cidade, endereco.estado_provincia)):
            raise ErroDps(
                f"endereço estrangeiro do {papel} exige código postal, cidade e estado/província"
            )
        if (
            not endereco.logradouro.strip()
            or not endereco.numero.strip()
            or not endereco.bairro.strip()
        ):
            raise ErroDps(f"endereço estrangeiro do {papel} exige logradouro, número e bairro")
        return
    if not _RE_MUNICIPIO.match(endereco.codigo_municipio or ""):
        raise ErroDps(f"código do município do {papel} inválido: {endereco.codigo_municipio!r}")
    if endereco.uf is not None and not re.fullmatch(r"[A-Z]{2}", endereco.uf):
        raise ErroDps(f"UF do {papel} inválida: {endereco.uf!r}")
    if not apenas_digitos(endereco.cep) or len(apenas_digitos(endereco.cep)) != 8:
        raise ErroDps(f"CEP do {papel} inválido: {endereco.cep!r}")


# ---------------------------------------------------------------------------
# Blocos
# ---------------------------------------------------------------------------
def _pessoa(pai: ET.Element, tag: str, pessoa: Tomador, *, max_nome: int = 300) -> None:
    """Bloco de pessoa (tomador/destinatário/intermediário/fornecedor).

    Ordem do XSD (`TCInfoPessoa` e `TCRTCInfoDest`): documento, `CAEPF`, `IM`, `xNome`, `end`, `fone`, `email`. O `email` vinha
    antes de `end` e o XSD recusava a DPS que tivesse os dois — a validação de endereço do tomador e do
    destinatário (NT 009 v1.02 item 2.10) depende de o endereço ir na posição certa. `xNome` do destinatário tem
    até 150 caracteres (`TSDesc150`); o das demais pessoas, 300.
    """
    elemento = _sub(pai, tag)
    doc = normalizar_cnpj(pessoa.documento) if pessoa.documento else ""
    if doc and len(doc) == 14:
        _sub(elemento, "CNPJ", doc)
    elif doc and len(doc) == 11:
        _sub(elemento, "CPF", doc)
    else:
        _opt(elemento, "NIF", pessoa.nif)
        _opt(elemento, "cNaoNIF", pessoa.c_nao_nif)
    _opt(elemento, "CAEPF", pessoa.caepf)
    _opt(elemento, "IM", pessoa.inscricao_municipal)
    _opt(elemento, "xNome", pessoa.nome.strip()[:max_nome])
    _endereco(elemento, pessoa.endereco)
    _opt(elemento, "fone", pessoa.telefone)
    _opt(elemento, "email", pessoa.email)


def _endereco(elemento: ET.Element, endereco: Endereco | EnderecoExterior | None) -> None:
    """`end` (`TCEndereco`): `endNac` ou `endExt`, depois logradouro, número, complemento e bairro."""
    if endereco is None:
        return
    end = _sub(elemento, "end")
    if isinstance(endereco, Endereco):
        nac = _sub(end, "endNac")
        _sub(nac, "cMun", endereco.codigo_municipio)
        _sub(nac, "CEP", apenas_digitos(endereco.cep))
    else:
        ext = _sub(end, "endExt")
        _sub(ext, "cPais", endereco.codigo_pais)
        _sub(ext, "cEndPost", endereco.codigo_postal)
        _sub(ext, "xCidade", endereco.cidade)
        _sub(ext, "xEstProvReg", endereco.estado_provincia)
    _sub(end, "xLgr", endereco.logradouro.strip()[:255])
    _sub(end, "nro", endereco.numero.strip()[:60])
    _opt(end, "xCpl", endereco.complemento)
    _sub(end, "xBairro", endereco.bairro.strip()[:60])


def _data(valor: date | None) -> str | None:
    return valor.isoformat() if valor is not None else None


def _ajuste_bc(pai: ET.Element, ajuste: AjusteBC) -> None:
    """`valores/vAjusteBC` (NT 009 v1.02 itens 2.3 e 2.13), na ordem de `TCInfoAjusteBC`."""
    grupo = _sub(pai, "vAjusteBC")
    _opt(grupo, "pAjusteBCISSQN", formatar_decimal(_decimal(ajuste.p_ajuste_issqn)))
    _opt(grupo, "vAjusteBCISSQN", formatar_decimal(_decimal(ajuste.v_ajuste_issqn)))
    if ajuste.documentos:
        documentos = _sub(grupo, "documentos")
        for doc in ajuste.documentos:
            item = _sub(documentos, "docAjusteBC")
            _sub(item, "tpAjusteBC", doc.tp_ajuste)
            _opt(item, "xTpAjusteBC", doc.x_tp_ajuste)
            _sub(item, "vTotDoc", formatar_decimal(_decimal(doc.v_tot_doc)))
            _sub(item, "vAjusteAplic", formatar_decimal(_decimal(doc.v_ajuste_aplic)))
            _opt(item, "dtEmiDoc", _data(doc.dt_emi_doc))
            _opt(item, "dtCompDoc", _data(doc.dt_comp_doc))
            if doc.dfe_nacional is not None:
                dfe = _sub(item, "dFeNacional")
                _sub(dfe, "tipoChaveDFe", doc.dfe_nacional.tipo_chave)
                _opt(dfe, "xTipoChaveDFe", doc.dfe_nacional.x_tipo_chave)
                _sub(dfe, "chaveDFe", doc.dfe_nacional.chave)
            elif doc.doc_fiscal_outro is not None:
                fiscal = _sub(item, "docFiscalOutro")
                _sub(fiscal, "cMunDocFiscal", doc.doc_fiscal_outro.c_mun)
                _sub(fiscal, "nDocFiscal", doc.doc_fiscal_outro.numero)
                _sub(fiscal, "xDocFiscal", doc.doc_fiscal_outro.descricao)
            else:
                assert doc.doc_outro is not None
                outro = _sub(item, "docOutro")
                _sub(outro, "nDoc", doc.doc_outro.numero)
                _sub(outro, "xDoc", doc.doc_outro.descricao)
            if doc.fornecedor is not None:
                _pessoa(item, "fornec", doc.fornecedor)
    _opt(
        grupo,
        "vAjusteBCIBSCBSComExt",
        formatar_decimal(_decimal(ajuste.v_ajuste_ibscbs_comext)),
    )


def _endereco_simples(pai: ET.Element, end: EnderecoSimples) -> None:
    """`end` da obra e do evento (`TCEnderObraEvento` e `TCEnderecoSimples`, com os mesmos elementos)."""
    elemento = _sub(pai, "end")
    if end.cep is not None:
        _sub(elemento, "CEP", apenas_digitos(end.cep))
    else:
        assert end.exterior is not None
        ext = _sub(elemento, "endExt")
        _sub(ext, "cEndPost", end.exterior.codigo_postal)
        _sub(ext, "xCidade", end.exterior.cidade)
        _sub(ext, "xEstProvReg", end.exterior.estado_provincia)
    _sub(elemento, "xLgr", end.logradouro.strip()[:255])
    _sub(elemento, "nro", end.numero.strip()[:60])
    _opt(elemento, "xCpl", end.complemento)
    _sub(elemento, "xBairro", end.bairro.strip()[:60])


def _obra(pai: ET.Element, obra: Obra) -> None:
    """`serv/obra` (`TCInfoObra`)."""
    grupo = _sub(pai, "obra")
    _opt(grupo, "inscImobFisc", obra.insc_imob_fisc)
    _opt(grupo, "cObra", obra.c_obra)
    _opt(grupo, "cCIB", obra.c_cib)
    if obra.endereco is not None:
        _endereco_simples(grupo, obra.endereco)


def _atv_evento(pai: ET.Element, evento: AtividadeEvento) -> None:
    """`serv/atvEvento` (`TCAtvEvento`), com o município do evento do item 2.14."""
    grupo = _sub(pai, "atvEvento")
    _sub(grupo, "xNome", evento.nome.strip()[:255])
    _sub(grupo, "dtIni", evento.dt_ini.isoformat())
    _sub(grupo, "dtFim", evento.dt_fim.isoformat())
    _opt(grupo, "cMun", evento.c_mun)
    if evento.id_atv_evt is not None:
        _sub(grupo, "idAtvEvt", evento.id_atv_evt)
        return
    assert evento.endereco is not None
    _endereco_simples(grupo, evento.endereco)


def _imovel(pai: ET.Element, imovel: Imovel) -> None:
    """`IBSCBS/imovel` (NT 009 v1.02 item 2.6)."""
    grupo = _sub(pai, "imovel")
    _sub(grupo, "cMun", imovel.c_mun)
    if imovel.locacao is not None:
        loc = imovel.locacao
        locacao = _sub(grupo, "gLocacao")
        _sub(locacao, "pCopropriedade", formatar_decimal(_decimal(loc.p_copropriedade)))
        _sub(locacao, "vTotOper", formatar_decimal(_decimal(loc.v_tot_oper)))
        _opt(locacao, "vDescIncondTot", formatar_decimal(_decimal(loc.v_desc_incond_tot)))
        _opt(locacao, "vDescCondTot", formatar_decimal(_decimal(loc.v_desc_cond_tot)))
        _opt(locacao, "dVencOrig", _data(loc.d_venc_orig))
    for unidade in imovel.unidades:
        elemento = _sub(grupo, "gUnidImob")
        _opt(elemento, "inscImobFisc", unidade.insc_imob_fisc)
        if unidade.c_cib is not None:
            _sub(elemento, "cCIB", unidade.c_cib)
        else:
            assert unidade.endereco is not None
            end = _sub(elemento, "end")
            _sub(end, "CEP", apenas_digitos(unidade.endereco.cep))
            _sub(end, "xLgr", unidade.endereco.logradouro.strip()[:255])
            _sub(end, "nro", unidade.endereco.numero.strip()[:60])
            _opt(end, "xCpl", unidade.endereco.complemento)
            _opt(end, "xBairro", unidade.endereco.bairro)
        for ajuste in unidade.ajustes:
            item = _sub(elemento, "gAjusteBCLocImoveis")
            _sub(item, "tpAjusteBCLocImoveis", ajuste.tp_ajuste)
            _opt(item, "xTpAjusteBCLocImoveis", ajuste.descricao)
            _sub(item, "vAjusteBCLocImoveis", formatar_decimal(_decimal(ajuste.valor)))


def _bens_moveis(pai: ET.Element, bens: list[BemMovel]) -> None:
    """`IBSCBS/bensMoveis` (item 2.7): uma ocorrência por bem locado."""
    for bem in bens:
        grupo = _sub(pai, "bensMoveis")
        _sub(grupo, "cNCMBemMovel", bem.ncm)
        _sub(grupo, "xNCMBemMovel", bem.descricao.strip()[:150])
        _sub(grupo, "qtdNCMBemMovel", str(bem.quantidade))


def _condominios(pai: ET.Element, condominios: Condominios, versao: VersaoLeiaute) -> None:
    """`IBSCBS/condominios` (item 2.15); `gDesconto` na ordem da versão (item 2.19)."""
    grupo = _sub(pai, "condominios")
    _sub(grupo, "dVencOrig", condominios.d_venc_orig.isoformat())
    for cobranca in condominios.cobrancas:
        elemento = _sub(grupo, "gCobranca")
        _sub(elemento, "tpCobranca", cobranca.tp_cobranca)
        _opt(elemento, "xTpCobranca", cobranca.descricao)
        _sub(elemento, "vCobranca", formatar_decimal(_decimal(cobranca.valor)))
        for detalhe in cobranca.detalhes:
            item = _sub(elemento, "gDetCobranca")
            _sub(item, "tpDetCobranca", detalhe.tp_detalhe)
            _opt(item, "xTpDetCobranca", detalhe.descricao)
            _sub(item, "vDetCobranca", formatar_decimal(_decimal(detalhe.valor)))
    for desconto in condominios.descontos:
        elemento = _sub(grupo, "gDesconto")
        campos = {
            "tpDesconto": desconto.tp_desconto,
            "xTpDesconto": desconto.descricao.strip()[:150],
            "vDesconto": formatar_decimal(_decimal(desconto.valor)),
        }
        for nome in perfil(versao).ordem_desconto_condominio:
            _sub(elemento, nome, campos[nome])


def _prestador(pai: ET.Element, prestador: Prestador) -> None:
    elemento = _sub(pai, "prest")
    doc = normalizar_cnpj(prestador.documento)
    if len(doc) == 14:
        _sub(elemento, "CNPJ", doc)
    elif len(doc) == 11:
        _sub(elemento, "CPF", doc)
    elif prestador.nif is not None:
        _sub(elemento, "NIF", prestador.nif)
    elif prestador.c_nao_nif is not None:
        _sub(elemento, "cNaoNIF", prestador.c_nao_nif)
    else:
        raise ErroDps(
            "documento do prestador inválido: precisa ser CPF (11 dígitos) ou CNPJ (14), "
            f"recebido com {len(doc)} posições"
        )

    _opt(elemento, "IM", prestador.inscricao_municipal)
    _opt(elemento, "xNome", prestador.nome)
    _endereco(elemento, prestador.endereco)
    _opt(elemento, "fone", apenas_digitos(prestador.telefone) or None)
    _opt(elemento, "email", prestador.email)

    regime = _sub(elemento, "regTrib")
    _sub(regime, "opSimpNac", prestador.op_simp_nac)
    if prestador.op_simp_nac == "3":
        _opt(regime, "regApTribSN", prestador.reg_ap_trib_sn)
    _sub(regime, "regEspTrib", prestador.reg_esp_trib)


def _tributos(pai: ET.Element, entrada: DpsInput) -> None:
    trib = entrada.tributacao
    grupo = _sub(pai, "trib")
    municipal = _sub(grupo, "tribMun")
    _sub(municipal, "tribISSQN", trib.trib_issqn)
    _opt(municipal, "cPaisResult", trib.c_pais_result)
    _opt(municipal, "tpImunidade", trib.tp_imunidade)
    if trib.exig_susp is not None:
        suspensao = _sub(municipal, "exigSusp")
        _sub(suspensao, "tpSusp", trib.exig_susp.tp_susp)
        _sub(suspensao, "nProcesso", trib.exig_susp.n_processo)
    if trib.bm is not None:
        beneficio = _sub(municipal, "BM")
        _sub(beneficio, "nBM", trib.bm.n_bm)
        _opt(beneficio, "vRedBCBM", formatar_decimal(trib.bm.v_red_bc))
        _opt(beneficio, "pRedBCBM", formatar_decimal(trib.bm.p_red_bc))
    _sub(municipal, "tpRetISSQN", trib.tp_ret_issqn)
    aliquota = formatar_decimal(_decimal(trib.p_aliq))
    if aliquota is not None:
        _sub(municipal, "pAliq", aliquota)
    if trib.federais is not None:
        _tributos_federais(grupo, trib.federais)

    total = _sub(grupo, "totTrib")
    op_simp_nac = entrada.op_simp_nac_do_emitente
    if trib.v_tot_trib is not None:
        monetario = _sub(total, "vTotTrib")
        for tag, valor in zip(
            ("vTotTribFed", "vTotTribEst", "vTotTribMun"), trib.v_tot_trib, strict=True
        ):
            _sub(monetario, tag, formatar_decimal(valor))
    elif op_simp_nac == "3" and trib.p_tot_trib_sn is not None:
        _sub(total, "pTotTribSN", formatar_decimal(_decimal(trib.p_tot_trib_sn)))
    elif op_simp_nac in ("1", "3") or trib.p_tot_trib_fed is not None:
        # Não optante: E0713 (aba "RN DPS_NFS-e 1.02", linha 603) proíbe indTotTrib e pTotTribSN. ME/EPP sem
        # pTotTribSN: E0712 (linha 602) diz que "indTotTrib nunca poderá ser informado" — sobram vTotTrib e pTotTrib
        # (`TCTribTotal` é xs:choice obrigatório). Os dois seguem o mesmo grupo de percentuais por esfera.
        percentuais = _sub(total, "pTotTrib")
        _sub(
            percentuais,
            "pTotTribFed",
            formatar_decimal(_decimal(trib.p_tot_trib_fed) or Decimal(0)) or "0.00",
        )
        _sub(
            percentuais,
            "pTotTribEst",
            formatar_decimal(_decimal(trib.p_tot_trib_est) or Decimal(0)) or "0.00",
        )
        _sub(
            percentuais,
            "pTotTribMun",
            formatar_decimal(_decimal(trib.p_tot_trib_mun) or Decimal(0)) or "0.00",
        )
    else:
        # Só o MEI sem percentual chega aqui: ele não pode informar pTotTribSN (E0710) e pode não informar valor.
        _sub(total, "indTotTrib", "0")


def _tributos_federais(pai: ET.Element, federais: TributosFederais) -> None:
    """`tribFed`, na ordem de `TCTribFederal`."""
    grupo = _sub(pai, "tribFed")
    pis = federais.piscofins
    if pis is not None:
        elemento = _sub(grupo, "piscofins")
        _sub(elemento, "CST", pis.cst)
        _opt(elemento, "vBCPisCofins", formatar_decimal(pis.v_bc))
        _opt(elemento, "pAliqPis", formatar_decimal(pis.p_aliq_pis))
        _opt(elemento, "pAliqCofins", formatar_decimal(pis.p_aliq_cofins))
        _opt(elemento, "vPis", formatar_decimal(pis.v_pis))
        _opt(elemento, "vCofins", formatar_decimal(pis.v_cofins))
        _opt(elemento, "tpRetPisCofins", pis.tp_ret)
    _opt(grupo, "vRetCP", formatar_decimal(federais.v_ret_cp))
    _opt(grupo, "vRetIRRF", formatar_decimal(federais.v_ret_irrf))
    _opt(grupo, "vRetCSLL", formatar_decimal(federais.v_ret_csll))


def _info_compl(pai: ET.Element, info: InfoComplementares) -> None:
    """`serv/infoCompl`, na ordem de `TCInfoCompl`."""
    grupo = _sub(pai, "infoCompl")
    _opt(grupo, "idDocTec", info.id_doc_tec)
    _opt(grupo, "docRef", info.doc_ref)
    _opt(grupo, "xPed", info.x_ped)
    if info.itens_ped:
        itens = _sub(grupo, "gItemPed")
        for item in info.itens_ped:
            _sub(itens, "xItemPed", item)
    _opt(grupo, "xInfComp", info.x_inf_comp)


def _comercio_exterior(pai: ET.Element, dados: ComercioExterior) -> None:
    grupo = _sub(pai, "comExt")
    _sub(grupo, "mdPrestacao", dados.md_prestacao)
    _sub(grupo, "vincPrest", dados.vinc_prest)
    _sub(grupo, "tpMoeda", dados.tp_moeda)
    _opt(grupo, "nFatura", dados.n_fatura)
    _opt(grupo, "vFatura", formatar_decimal(_decimal(dados.v_fatura)))
    _sub(grupo, "mecAFComexP", dados.mec_af_comex_prestador)
    _sub(grupo, "mecAFComexT", dados.mec_af_comex_tomador)
    _sub(grupo, "movTempBens", dados.mov_temp_bens)
    _opt(grupo, "nDUIMP", dados.n_duimp)
    _opt(grupo, "nDUE", dados.n_due)
    _sub(grupo, "mdic", dados.mdic)
    _opt(grupo, "nContCambio", dados.n_cont_cambio)


def _ibscbs(pai: ET.Element, entrada: DpsInput, nt009: bool, versao: VersaoLeiaute) -> None:
    """Grupo IBS/CBS: classificação e os grupos dos novos fatos geradores, sem alíquota nem valor."""
    ibs = entrada.ibscbs
    assert ibs is not None

    grupo = _sub(pai, "IBSCBS")
    if not nt009:
        # Na NT 009 `finNFSe` sai daqui e vai para `infDPS`.
        _sub(grupo, "finNFSe", "0")
    _opt(grupo, "indFinal", ibs.ind_final)
    _opt(grupo, "cIndOp", ibs.c_ind_op)
    _opt(grupo, "tpOper", ibs.tp_oper)
    if ibs.ref_nfse:
        referencias = _sub(grupo, "gRefNFSe")
        for chave in ibs.ref_nfse:
            _sub(referencias, "refNFSe", chave)
    _opt(grupo, "tpEnteGov", ibs.tp_ente_gov)
    # Ordem de `TCRTCInfoIBSCBS`: ..., tpOper, gRefNFSe, tpEnteGov, imovel, bensMoveis, condominios, valores.
    if ibs.imovel is not None:
        _imovel(grupo, ibs.imovel)
    _bens_moveis(grupo, ibs.bens_moveis)
    if ibs.condominios is not None:
        _condominios(grupo, ibs.condominios, versao)
    # `indDest` e `dest` **não** pertencem a este grupo: no leiaute oficial
    # (`TCRTCInfoIBSCBS` x `infDPS`) eles ficam em `infDPS`, depois de `toma`. Emiti-los aqui
    # fazia o XSD oficial recusar a DPS inteira — e o fixture antigo, adaptado, aceitava.

    valores = _sub(grupo, "valores")
    trib = _sub(valores, "trib")
    alvo = trib if nt009 else _sub(trib, "gIBSCBS")
    _sub(alvo, "CST", ibs.cst or ibs.c_class_trib[:3])
    _sub(alvo, "cClassTrib", ibs.c_class_trib)
    if not (ibs.c_cred_pres or ibs.trib_regular or ibs.diferimento):
        return
    detalhe = _sub(alvo, "gIBSCBS") if nt009 else alvo
    _opt(detalhe, "cCredPres", ibs.c_cred_pres)
    if ibs.trib_regular is not None:
        regular = _sub(detalhe, "gTribRegular")
        _sub(regular, "CSTReg", ibs.trib_regular[0])
        _sub(regular, "cClassTribReg", ibs.trib_regular[1])
    if ibs.diferimento is not None:
        diferimento = _sub(detalhe, "gDif")
        for tag, percentual in zip(("pDifUF", "pDifMun", "pDifCBS"), ibs.diferimento, strict=True):
            _sub(diferimento, tag, formatar_decimal(percentual))


# ---------------------------------------------------------------------------
# Construção
# ---------------------------------------------------------------------------
def construir_dps(entrada: DpsInput) -> ET.Element:
    """Monta o elemento `DPS` completo, não assinado, na versão de leiaute da entrada (ADR 0017)."""
    from app.nfse.regras_conteudo import de_quem_emite

    _recusar(de_quem_emite(entrada))
    _validar(entrada)
    versao = versao_da_dps(entrada)
    # O 1.02 nasceu do XSD 1.01 da NT 009: a estrutura é a da NT 009 em qualquer data.
    nt009 = (
        versao is VersaoLeiaute.V1_02
        or leiaute(entrada.ambiente, entrada.enviada_em or entrada.dh_emi) == LEIAUTE_NT009
    )
    _validar_grupos_nt009(entrada, versao, nt009)
    if entrada.substituicao is not None:
        _validar_substituicao(entrada.substituicao, versao)
    _validar_conteudo(entrada)

    raiz = ET.Element(f"{{{NS_NFSE}}}DPS")
    raiz.set("versao", versao.value)

    inf = _sub(raiz, "infDPS")
    inf.set(
        "Id",
        id_dps(entrada.c_mun_emissor, entrada.documento_do_emitente, entrada.serie, entrada.n_dps),
    )

    _sub(inf, "tpAmb", tp_amb(entrada.ambiente))
    _sub(inf, "dhEmi", entrada.dh_emi.replace(microsecond=0).isoformat())
    _sub(inf, "verAplic", entrada.ver_aplic)
    _sub(inf, "serie", str(int(entrada.serie)))
    _sub(inf, "nDPS", str(int(entrada.n_dps)))
    _sub(inf, "dCompet", (entrada.d_compet or entrada.dh_emi.date()).isoformat())
    _sub(inf, "tpEmit", entrada.tp_emit)
    _opt(inf, "cMotivoEmisTI", entrada.c_motivo_emis_ti)
    if nt009:
        _sub(inf, "finNFSe", "0")
    _sub(inf, "cLocEmi", entrada.c_mun_emissor)
    if entrada.substituicao is not None:
        # `subst` vem depois de `cLocEmi` e antes de `prest` (`TCInfDPS`, XSD 1.01 e 1.02).
        grupo = _sub(inf, "subst")
        _sub(grupo, "chSubstda", entrada.substituicao.chave)
        _sub(grupo, "cMotivo", entrada.substituicao.c_motivo)
        _opt(grupo, "xMotivo", (entrada.substituicao.x_motivo or "").strip())

    _prestador(inf, entrada.prestador)
    if entrada.tomador is not None:
        _pessoa(inf, "toma", entrada.tomador)

    # `indDest` é **obrigatório** na NT-009 e vem depois do grupo `toma`, antes de `dest` e `serv`
    # (Anexo I / `tiposComplexos_v1.01.xsd`, elemento sem `minOccurs`). Domínio oficial:
    #   0 = destinatário é o próprio tomador/adquirente;
    #   1 = destinatário difere do adquirente (outra pessoa ou estabelecimento).
    # Sem grupo `dest`, a resposta correta é 0; com destinatário informado, 1 — salvo valor explícito.
    if nt009:
        ind_dest = (entrada.ibscbs.ind_dest if entrada.ibscbs else None) or (
            "1" if entrada.ibscbs and entrada.ibscbs.destinatario is not None else "0"
        )
        _sub(inf, "indDest", ind_dest)
        if entrada.ibscbs is not None and entrada.ibscbs.destinatario is not None:
            _pessoa(inf, "dest", entrada.ibscbs.destinatario, max_nome=150)
    if entrada.intermediario is not None:
        _pessoa(inf, "interm", entrada.intermediario)

    servico = _sub(inf, "serv")
    local = _sub(servico, "locPrest")
    if entrada.c_pais_prestacao:
        _sub(local, "cPaisPrestacao", entrada.c_pais_prestacao)
    else:
        _sub(local, "cLocPrestacao", entrada.c_loc_prestacao or entrada.c_mun_emissor)

    c_serv = _sub(servico, "cServ")
    _sub(c_serv, "cTribNac", entrada.c_trib_nac)
    _opt(c_serv, "cTribMun", entrada.c_trib_mun)
    if nt009:
        # Na NT 009 o NBS vem antes da descrição.
        _opt(c_serv, "cNBS", _nbs(entrada))
        _opt(c_serv, "cIntContrib", entrada.c_int_contrib)
        _sub(c_serv, "xDescServ", entrada.x_desc_serv.strip())
    else:
        _sub(c_serv, "xDescServ", entrada.x_desc_serv.strip())
        _opt(c_serv, "cNBS", _nbs(entrada))

    if entrada.comercio_exterior is not None:
        _comercio_exterior(servico, entrada.comercio_exterior)
    if entrada.obra is not None:
        _obra(servico, entrada.obra)
    if entrada.atv_evento is not None:
        _atv_evento(servico, entrada.atv_evento)
    if entrada.info_compl is not None:
        _info_compl(servico, entrada.info_compl)

    valores = _sub(inf, "valores")
    prestacao = _sub(valores, "vServPrest")
    _sub(prestacao, "vServ", formatar_decimal(_decimal(entrada.valor)))

    if entrada.v_desc_incond or entrada.v_desc_cond:
        descontos = _sub(valores, "vDescCondIncond")
        _opt(descontos, "vDescIncond", formatar_decimal(_decimal(entrada.v_desc_incond)))
        _opt(descontos, "vDescCond", formatar_decimal(_decimal(entrada.v_desc_cond)))
    if entrada.ajuste_bc is not None:
        _ajuste_bc(valores, entrada.ajuste_bc)

    _tributos(valores, entrada)

    if entrada.ibscbs is not None:
        _ibscbs(inf, entrada, nt009, versao)

    return raiz


def dps_para_bytes(entrada: DpsInput) -> bytes:
    """Serializa a DPS em UTF-8 com declaração XML."""
    raiz = construir_dps(entrada)
    # A declaração é escrita à mão de propósito: `ET.tostring(xml_declaration=True)`
    # emite aspas SIMPLES (`encoding='UTF-8'`), e o validador da SEFIN procura o
    # literal com aspas duplas — a DPS foi recusada com E1229 ("Xml não está
    # utilizando codificação UTF-8") por causa disso. Ver docs/REFERENCIAS.md §14.
    corpo = ET.tostring(raiz, encoding="UTF-8")
    return b'<?xml version="1.0" encoding="UTF-8"?>' + corpo


def extrair_id(dps_xml: bytes) -> str | None:
    """Lê o `Id` de `infDPS` de uma DPS já montada."""
    try:
        # `dps_xml` é gerado por este módulo; não vem de terceiro. Sem DTD por construção.
        raiz = ET.fromstring(dps_xml)  # nosec B314
    except ET.ParseError:
        return None
    for elemento in raiz.iter():
        if elemento.tag.endswith("infDPS"):
            return elemento.get("Id")
    return None
