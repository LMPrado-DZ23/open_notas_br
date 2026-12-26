"""Contrato HTTP da apuração do Simples (`POST /v1/tributario/simples/apuracao`).

Os modelos espelham `simples_receita.Apuracao` (entrada) e `simples_apuracao.ResultadoApuracao` (saída). Campo
desconhecido é recusado: um nome errado de qualificação não pode virar receita sem qualificação.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.tributario.simples_apuracao import ResultadoApuracao, SituacaoTributo
from app.tributario.simples_receita import (
    PADRAO_SUBITEM_LC116,
    Apuracao,
    AtividadeSimples,
    Estabelecimento,
    Folha,
    MesAnterior,
    ParcelaReceita,
    Qualificacao,
    RegimeReceita,
    TipoQualificacao,
)

Reais = Annotated[Decimal, Field(ge=0, max_digits=15, decimal_places=2)]
Competencia = Annotated[str, Field(min_length=7, max_length=7, description="AAAA-MM")]
Uf = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]
Municipio = Annotated[str, Field(pattern=r"^[0-9]{7}$", description="código IBGE")]
NomeTributo = Literal[
    "IRPJ", "CSLL", "Cofins", "PIS/Pasep", "CPP", "IPI", "ICMS", "ISS", "CBS", "IBS"
]


class _Entrada(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Saida(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class QualificacaoSimplesIn(_Entrada):
    tributo: NomeTributo
    tipo: TipoQualificacao
    percentual_reducao: Decimal | None = Field(
        default=None,
        ge=0,
        le=100,
        decimal_places=4,
        description="só em reducao e reducao_cesta_basica: percentual concedido pelo ente aos optantes do Simples",
    )


class ParcelaReceitaIn(_Entrada):
    atividade: AtividadeSimples = Field(description="grupo do art. 25, §1º, da Res. CGSN 140/2018")
    receita: Reais = Field(description="já sem cancelamento, devolução e desconto incondicional")
    exportacao: bool = False
    exportacao_exceto: list[NomeTributo] = Field(
        default_factory=list,
        max_length=5,
        description="exportação de serviço, de 03/2027 em diante: tributos cuja lei não a reconhece, que continuam "
        "devidos (Res. CGSN 140/2018, art. 25, §4º-B)",
    )
    qualificacoes: list[QualificacaoSimplesIn] = Field(
        default_factory=list, max_length=10, description="no máximo uma por tributo"
    )
    municipio_iss: Municipio | None = Field(
        default=None, description="município do ISS, quando não é o do estabelecimento"
    )
    uf_icms: Uf | None = Field(
        default=None, description="UF do ICMS de transporte e comunicação, quando é outra"
    )
    subitem_lc116: str | None = Field(
        default=None,
        pattern=PADRAO_SUBITEM_LC116,
        description=(
            "subitem da lista da LC 116/2003, item de 1 a 40 com ou sem zero à esquerda (7.02 e 07.02 são o mesmo); "
            "7.02, 7.05 e 16.01 admitem ISS abaixo de 2%"
        ),
    )
    ipi_mantido: bool = Field(
        default=False, description="produto com IPI mantido (Anexo II) de 03/2027 em diante"
    )
    contratante_publico: bool = Field(
        default=False,
        description="contratação pública (Res. CGSN 196/2026, art. 25-A), de 03/2027 em diante",
    )


class EstabelecimentoSimplesIn(_Entrada):
    identificador: str = Field(
        min_length=1, max_length=60, description="nome livre, único no pedido"
    )
    uf: Uf
    municipio: Municipio
    parcelas: list[ParcelaReceitaIn] = Field(default_factory=list, max_length=500)


class FolhaSimplesIn(_Entrada):
    """Folha do mês para o Fator R; aluguel e lucro distribuído não entram."""

    remuneracoes: Reais = Field(
        description="remuneração do trabalho de pessoas físicas, como no eSocial"
    )
    pro_labore: Reais
    decimo_terceiro: Reais = Field(description="na competência em que a contribuição incide")
    cpp_recolhida: Reais = Field(description="contribuição patronal efetivamente recolhida")
    fgts_recolhido: Reais


class MesAnteriorSimplesIn(_Entrada):
    competencia: Competencia
    receita_interna: Reais = Field(description="receita de competência no mercado interno")
    receita_externa: Reais = Field(description="receita de competência na exportação")
    folha: FolhaSimplesIn | None = None


class ApuracaoSimplesIn(_Entrada):
    competencia: Competencia
    inicio_atividade: date = Field(description="data de abertura no CNPJ")
    receita_interna: Reais = Field(description="receita de competência do mês, mercado interno")
    receita_externa: Reais = Field(description="receita de competência do mês, exportação")
    estabelecimentos: list[EstabelecimentoSimplesIn] = Field(min_length=1, max_length=200)
    historico: list[MesAnteriorSimplesIn] = Field(
        default_factory=list,
        max_length=24,
        description=(
            "todos os meses desde janeiro do ano anterior (ou do início de atividade) até o mês anterior; quando a "
            "competência é janeiro de 2028 em diante, também o dezembro de dois anos antes"
        ),
    )
    folha_do_mes: FolhaSimplesIn | None = Field(
        default=None, description="só no mês de início de atividade"
    )
    regime: RegimeReceita = RegimeReceita.COMPETENCIA
    recebida_interna: Reais | None = Field(default=None, description="base no regime de caixa")
    recebida_externa: Reais | None = Field(default=None, description="base no regime de caixa")
    a_receber_integrado: bool = Field(
        default=False,
        description="caixa em 12/2026: os valores a receber já estão na receita recebida (art. 144-C)",
    )
    valor_fixo_icms: Reais | None = None
    valor_fixo_iss: Reais | None = None
    ibs_cbs_regime_regular: bool = Field(
        default=False,
        description="IBS e CBS fora do DAS (LC 123/2006, art. 13, §9º), de 03/2027 em diante",
    )

    def para_apuracao(self) -> Apuracao:
        campos = self.model_dump(
            exclude={"estabelecimentos", "historico", "folha_do_mes"}, exclude_unset=False
        )
        return Apuracao(
            **campos,
            estabelecimentos=tuple(_estabelecimento(e) for e in self.estabelecimentos),
            historico=tuple(
                MesAnterior(m.competencia, m.receita_interna, m.receita_externa, _folha(m.folha))
                for m in self.historico
            ),
            folha_do_mes=_folha(self.folha_do_mes),
        )


def _folha(folha: FolhaSimplesIn | None) -> Folha | None:
    return None if folha is None else Folha(**folha.model_dump())


def _estabelecimento(local: EstabelecimentoSimplesIn) -> Estabelecimento:
    return Estabelecimento(
        identificador=local.identificador,
        uf=local.uf,
        municipio=local.municipio,
        parcelas=tuple(
            ParcelaReceita(
                **parcela.model_dump(exclude={"qualificacoes", "exportacao_exceto"}),
                exportacao_exceto=tuple(parcela.exportacao_exceto),
                qualificacoes=tuple(Qualificacao(**q.model_dump()) for q in parcela.qualificacoes),
            )
            for parcela in local.parcelas
        ),
    )


class TributoDaParcelaOut(_Saida):
    tributo: str
    situacao: SituacaoTributo
    percentual_efetivo: Decimal | None = Field(
        description="percentual da receita da parcela, 6 casas, só para exibir"
    )
    valor: Decimal | None = Field(description="null quando o tributo não é recolhido no DAS")
    fundamento: str


class ParcelaApuradaOut(_Saida):
    estabelecimento: str
    uf: str
    atividade: AtividadeSimples
    exportacao: bool
    receita: Decimal
    contratante_publico: bool
    anexo: str | None = Field(description="null enquanto o Fator R estiver pendente")
    faixa: int | None
    aliquota_efetiva: Decimal | None = Field(
        description=(
            "alíquota efetiva da faixa (LC 123/2006, art. 18, §1º-A), 6 casas; pode diferir da aplicada (6ª faixa, "
            "teto do ISS, excesso de sublimite ou limite, ST, monofásica, tributo fora do DAS)"
        )
    )
    aliquota_aplicada: Decimal | None = Field(
        default=None,
        description=(
            "soma dos percentuais efetivos dos tributos que entram no DAS (com os suspensos), ponderada pelos "
            "trechos: a que multiplica a receita; 6 casas"
        ),
    )
    aliquota_aplicada_exata: Decimal | None = Field(
        default=None,
        description=(
            "aliquota_aplicada com 28 algarismos, para conferência: dízima fica cortada, e a conta do motor usa a "
            "fração exata. Vale `valor`, a soma de cada tributo arredondado ao centavo, que pode diferir de receita x "
            "aplicada / 100 em até meio centavo por tributo e trecho"
        ),
    )
    valor: Decimal | None = Field(description="soma dos tributos calculados, com os suspensos")
    tributos: list[TributoDaParcelaOut]
    passos: list[str]


class AcompanhamentoSimplesOut(_Saida):
    teto: str = Field(description="limite ou sublimite")
    uf: str | None
    mercado: str = Field(description="interno ou externo")
    valor_teto: Decimal = Field(description="proporcional aos meses no ano de início de atividade")
    acumulado: Decimal
    excesso_no_mes: Decimal
    inicio_efeito: date | None = Field(
        description="quando o excesso tira ICMS, ISS e IBS do DAS (sublimite) ou exclui a empresa (limite)"
    )
    vigente: bool
    motivo: str
    fundamento: str


class ReceitaAcumuladaOut(_Saida):
    mercado: str
    janela: list[str] = Field(description="meses da RBT12")
    rbt12: Decimal | None = Field(
        description="null nos dois primeiros meses de atividade de 03/2027 em diante (1ª faixa)"
    )
    proporcionalizada: bool
    rba: Decimal = Field(description="receita do ano até o mês")
    rbaa: Decimal = Field(description="receita do ano anterior")


class FatorROut(BaseModel):
    folha: Decimal
    receita: Decimal
    fator: Decimal = Field(description="6 casas, só para exibir; a comparação com 0,28 é exata")
    anexo: str
    regra: str


class TotalTributoOut(_Saida):
    tributo: str
    devido: Decimal
    suspenso: Decimal


class DestinoSimplesOut(_Saida):
    tributo: str
    uf: str
    municipio: str | None
    valor: Decimal


class PendenciaSimplesOut(_Saida):
    codigo: str
    motivo: str
    estabelecimento: str


class FonteSimplesOut(_Saida):
    documento: str
    referencia: str
    arquivo: str
    sha256: str


class ApuracaoSimplesOut(_Saida):
    competencia: str
    regime: RegimeReceita
    situacao: str = Field(description="calculada ou pendente; pendente deixa os totais em null")
    receitas: list[ReceitaAcumuladaOut]
    fator_r: FatorROut | None
    limites: list[AcompanhamentoSimplesOut]
    parcelas: list[ParcelaApuradaOut]
    receita_por_estabelecimento: dict[str, Decimal]
    total_por_tributo: list[TotalTributoOut]
    destinos: list[DestinoSimplesOut] = Field(description="ICMS por UF e ISS por município")
    valor_devido: Decimal | None
    valor_suspenso: Decimal | None
    pendencias: list[PendenciaSimplesOut]
    avisos: list[str]
    regra_arredondamento: str
    versao_regra: str
    vigencia_inicio: date
    vigencia_fim_exclusivo: date | None
    fontes: list[FonteSimplesOut]

    @classmethod
    def de(cls, resultado: ResultadoApuracao) -> ApuracaoSimplesOut:
        fator = resultado.fator_r
        saida = {nome: getattr(resultado, nome) for nome in cls.model_fields if nome != "fator_r"}
        saida["fator_r"] = fator and FatorROut(
            folha=fator.folha,
            receita=fator.receita,
            fator=fator.exibido(),
            anexo=fator.anexo,
            regra=fator.regra,
        )
        return cls.model_validate(saida)
