"""Modelo de dados do DANFSe (v2, NT 008/2026).

Os campos seguem o mapeamento da Nota Técnica nº 008 usado pela implementação de
referência (`notaas-danfse/src/types.ts`), na versão que ela declara: **v1.01,
30/06/2026**, e o leiaute que o gerador oficial da Receita imprime (NT 008 v1.02,
conferido em `tests/test_danfse_oraculo_oficial.py`). A divergência entre v1.01 e v1.02
está registrada em `docs/REFERENCIAS.md`.

Regra do produto que o modelo respeita: **o XML autorizado prevalece sobre o
PDF**. Todo campo aqui é derivado do XML; nada é calculado a partir de outro
campo do PDF, para que conferência seja possível. Códigos, datas e
documentos ficam como estão no XML, e `app/danfse/apresentacao.py` os escreve com a
descrição e a máscara da NT 008 na hora de imprimir; aqui a única decodificação é a do
código IBGE do município para nome e UF (`app/danfse/localidades.py`).
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class Pessoa:
    """Prestador, tomador, destinatário ou intermediário."""

    documento: str = ""
    #: O documento é um NIF (estrangeiro): sai como veio, sem a máscara de CNPJ ou CPF.
    documento_e_nif: bool = False
    nome: str = ""
    inscricao_municipal: str = ""
    telefone: str = ""
    email: str = ""
    endereco: str = ""
    #: `cMun` do endereço nacional; nome e UF vêm da tabela do IBGE (a UF do emitente vem do XML).
    codigo_municipio: str = ""
    municipio: str = ""
    uf: str = ""
    cep: str = ""
    #: Campos tributários só usados no prestador: `opSimpNac` e `regApTribSN`.
    opcao_simples: str = ""
    regime_simples: str = ""
    #: `regApIBSCBSSN`: regime de apuração pelo Simples para IBS/CBS (NT 008 v1.03.01, 2.4.5, p. 18).
    regime_simples_ibscbs: str = ""


@dataclass(slots=True)
class TributacaoIssqn:
    """Bloco ISSQN (§5.8)."""

    trib_issqn: str = ""
    #: Município (`xLocIncid`), UF (tabela do IBGE) e país (`cPaisResult`, ou BR) de incidência.
    municipio_incidencia: str = ""
    uf_incidencia: str = ""
    pais_incidencia: str = ""
    regime_especial: str = ""
    tipo_imunidade: str = ""
    tipo_suspensao: str = ""
    processo_suspensao: str = ""
    #: `tpBM` e o valor do benefício (`vCalcBM` da SEFIN, senão `BM/vRedBCBM` da DPS).
    beneficio_municipal: str = ""
    calculo_bm: str = ""
    total_deducoes: str = ""
    base_calculo: str = ""
    aliquota: str = ""
    retencao: str = ""
    valor: str = ""
    nao_sujeito: bool = False


@dataclass(slots=True)
class TributacaoFederal:
    """Bloco federal exceto CBS, já com a regra do `tpRetPisCofins` da NT 008 v1.03.01 (2.4.5, página 20) aplicada."""

    ret_irrf: str = ""
    ret_cp: str = ""
    contribuicoes_retidas: str = ""
    pis_debito: str = ""
    cofins_debito: str = ""
    ret_pis_cofins: str = ""
    #: A linha de PIS, COFINS e descrição das contribuições retidas sai? (NT 008 v1.03.01, 2.4.5, nota 7)
    imprime_pis_cofins: bool = True


@dataclass(slots=True)
class TributacaoIbsCbs:
    """Bloco IBS/CBS (§5.10) — o que a NT 008 v2 acrescenta."""

    cst_class: str = ""
    indicador_operacao: str = ""
    #: Localidade de incidência: código, nome (`xLocalidadeIncid`) e UF (tabela do IBGE).
    codigo_localidade_incidencia: str = ""
    nome_localidade_incidencia: str = ""
    uf_localidade_incidencia: str = ""
    base_calculo: str = ""
    reducao_aliquota_uf: str = ""
    reducao_aliquota_mun: str = ""
    reducao_aliquota_cbs: str = ""
    aliquota_ibs_uf: str = ""
    aliquota_ibs_mun: str = ""
    aliquota_efetiva_uf: str = ""
    aliquota_efetiva_mun: str = ""
    valor_ibs_uf: str = ""
    valor_ibs_mun: str = ""
    total_ibs: str = ""
    aliquota_cbs: str = ""
    aliquota_efetiva_cbs: str = ""
    valor_cbs: str = ""
    #: As duas somas que a NT 008 v1.03.01 (2.4.5, p. 21) manda o impresso fazer.
    ajustes_base: str = ""
    total_ibs_cbs: str = ""

    @property
    def vazio(self) -> bool:
        """True quando não há nada a renderizar (nota sem IBS/CBS)."""
        return not any((self.cst_class, self.base_calculo, self.total_ibs, self.valor_cbs))


@dataclass(slots=True)
class SimplesNacional:
    """Bloco "Simples Nacional" (NT 008 v1.03.01, 2.4.5, p. 21)."""

    receita_bruta: str = ""
    aliquota_ibs: str = ""
    valor_ibs: str = ""
    aliquota_cbs: str = ""
    valor_cbs: str = ""


@dataclass(slots=True)
class Totais:
    """Bloco de valor total (§5.11).

    Não há "Total IBS + CBS": o XSD não traz esse valor, e somar `vIBSTot` + `vCBS`
    seria recalcular (o gerador oficial soma; aqui o PDF mostra as duas parcelas).
    """

    valor_servico: str = ""
    desconto_incondicionado: str = ""
    desconto_condicionado: str = ""
    total_retencoes: str = ""
    valor_liquido: str = ""
    #: `totCIBS/vTotNF`: valor líquido somado ao IBS e à CBS, como a SEFIN informa.
    valor_liquido_mais_ibs_cbs: str = ""


@dataclass(slots=True)
class TributosAproximados:
    """Totais aproximados de tributos da Lei 12.741/2012 (`totTrib`), já com `R$` ou `%`.

    `simples_nacional` é a alíquota do `pTotTribSN`, a outra forma da mesma informação (NT 008 v1.03.01, nota 12). Vazio
    quando a DPS não informa valor (`indTotTrib`): o PDF imprime traço (nota 14), e não zero.
    """

    federal: str = ""
    estadual: str = ""
    municipal: str = ""
    simples_nacional: str = ""


@dataclass(slots=True)
class DanfseData:
    """Tudo o que o renderizador precisa. Nada além do XML entra aqui."""

    # Cabeçalho
    municipio: str = ""
    #: `xLocEmi`: município emissor, que a NT 008 põe no cabeçalho (com a UF do emitente).
    local_emissao: str = ""
    #: UF do município emissor: a do emitente da nota, que na importação de serviço não é o prestador.
    uf_emissao: str = ""
    ambiente: str = ""
    #: `tpAmb` da DPS (2 = homologação: o cabeçalho avisa "NFS-e SEM VALIDADE JURÍDICA").
    tipo_ambiente: str = ""
    chave_acesso: str = ""
    qr_code_url: str = ""

    # Identificação
    numero: str = ""
    competencia: str = ""
    data_processamento: str = ""
    numero_dps: str = ""
    serie_dps: str = ""
    data_emissao_dps: str = ""
    #: `tpEmit` da DPS (1 prestador, 2 tomador, 3 intermediário).
    emitente: str = ""
    situacao: str = ""
    finalidade: str = ""

    # Pessoas
    prestador: Pessoa = field(default_factory=Pessoa)
    tomador: Pessoa | None = None
    destinatario: Pessoa | None = None
    #: O destinatário é o próprio tomador (`indDest = 0`, ou `dest` com o documento do tomador).
    destinatario_e_tomador: bool = False
    intermediario: Pessoa | None = None

    # Serviço
    codigo_tributacao: str = ""
    codigo_tributacao_municipal: str = ""
    #: `xTribMun` se houver, senão `xTribNac` (NT 008).
    descricao_tributacao: str = ""
    codigo_nbs: str = ""
    local_prestacao: str = ""
    #: Local da prestação por extenso: `xLocPrestacao`, UF (tabela do IBGE) e país.
    local_prestacao_nome: str = ""
    local_prestacao_uf: str = ""
    local_prestacao_pais: str = ""
    descricao_servico: str = ""
    #: `cAtvSN`: código da atividade do Simples Nacional.
    codigo_atividade_sn: str = ""

    # Tributação
    issqn: TributacaoIssqn = field(default_factory=TributacaoIssqn)
    federal: TributacaoFederal = field(default_factory=TributacaoFederal)
    ibscbs: TributacaoIbsCbs = field(default_factory=TributacaoIbsCbs)
    totais: Totais = field(default_factory=Totais)
    simples: SimplesNacional = field(default_factory=SimplesNacional)

    #: Itens rotulados da NT 008 ("Inf. Cont.: ...", "NFS-e Subst.: ..."), na ordem da NT.
    informacoes_complementares: list[str] = field(default_factory=list)
    tributos_aproximados: TributosAproximados = field(default_factory=TributosAproximados)

    #: Campos do XML que não foram encontrados — vira aviso no PDF e no relatório.
    ausentes: list[str] = field(default_factory=list)

    #: Versão do layout declarada pelo documento.
    versao_layout: str = ""

    def tem_ibscbs(self) -> bool:
        return not self.ibscbs.vazio
