"""Conferência do PGDAS-D com o motor do Simples: **ponto único e isolado**, pela apuração segregada.

Até a junção com o lote do Simples completo a conferência somava a receita por anexo inteiro e ligava
`substituicao_tributaria` para o anexo todo se uma atividade dele tivesse substituição (`ESTRATEGIA =
"anexo_inteiro"`). Era inofensivo porque a prévia recusava a substituição; com a apuração segregada
(`POST /v1/tributario/simples/apuracao`, `app/tributario/simples_apuracao.py`) ela calcula, e o ICMS de **toda** a receita
do anexo sairia (ADR 0044, "Junção com o PGDAS-D").

Agora (`ESTRATEGIA = "segregada_por_atividade"`) cada atividade declarada é uma parcela: o percentual de cada tributo
sai de `simples_regras.percentuais_efetivos`, a mesma regra da apuração segregada (teto do ISS, nota (*), 6ª faixa), e
cada tributo de cada parcela é arredondado ao centavo, como o PGDAS-D (manual, exemplo 6; ADR 0044, decisão 1). O
total por código de tributo é a soma das parcelas. `tests/test_integra_contador_conferencia_simples.py` prova que o
resultado é o mesmo de `simples_apuracao.apurar` para a declaração equivalente.

O que a conferência não recebe fica recusado, com motivo, em vez de suposto:

- atividade com substituição, retenção ou tributação monofásica (`ATIVIDADES_COM_SUBSTITUICAO`): o tributo que sai do
  DAS depende da qualificação por tributo, que a conferência recusa; nunca se tira o ICMS do anexo inteiro;
- 6ª faixa: ICMS, ISS e IBS dependem de o sublimite ter sido excedido no ano, e a receita acumulada não vem aqui;
- receita externa, regime de caixa, valor fixo, não optante, isenção, redução, qualificação, exigibilidade suspensa e
  tributo sem código no domínio do PGDAS-D (CBS e IBS de 2027 em diante).

Para esses casos, quem declara informa os valores (`conferencia.valores`) calculados pela apuração segregada.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from fractions import Fraction
from typing import Final

from app.integra_contador.pgdasd import (
    ATIVIDADES_COM_SUBSTITUICAO,
    ATIVIDADES_EXTERIOR,
    CODIGO_DO_TRIBUTO,
    Anexo,
    Atividade,
    ConferenciaNaoSuportada,
    Declaracao,
    ValorDevido,
)
from app.tributario.simples import NaoSuportado, arredondar_centavo, faixa_de
from app.tributario.simples_previa import FONTE_SEGREGACAO, competencia_de, tabela_vigente
from app.tributario.simples_regras import percentuais_efetivos, recusar_divergencia

ESTRATEGIA: Final = "segregada_por_atividade"


def valores_devidos(
    *, pa: int, declaracao: Declaracao, rbt12: Decimal, anexos: dict[int, Anexo]
) -> list[ValorDevido]:
    """Valores devidos por código de tributo, atividade por atividade, arredondados por tributo.

    Erros do motor (`ErroSimples`: faixa, teto, vigência, substituição) sobem como vieram; o resto do que a
    conferência não cobre é `ConferenciaNaoSuportada`.
    """
    _recusar_fora_da_conferencia(declaracao)
    competencia = f"{str(pa)[:4]}-{str(pa)[4:]}"
    tabela = tabela_vigente(competencia_de(competencia))
    por_codigo: dict[int, Decimal] = defaultdict(Decimal)
    for estabelecimento in declaracao.estabelecimentos:
        for atividade in estabelecimento.atividades or []:
            _recusar_atividade(atividade)
            if atividade.idAtividade not in anexos:
                raise ConferenciaNaoSuportada(
                    "ANEXO_NAO_INFORMADO",
                    f"anexo da atividade {atividade.idAtividade} não informado em conferencia.anexos",
                )
            anexo = anexos[atividade.idAtividade]
            faixa = faixa_de(anexo, rbt12, tabela.faixas[anexo])  # acima do teto: `ExcedeTeto`
            recusar_divergencia(tabela, anexo, faixa)
            if faixa is tabela.faixas[anexo][-1]:
                raise ConferenciaNaoSuportada(
                    "SEXTA_FAIXA",
                    f"Anexo {anexo}, 6ª faixa: ICMS, ISS e IBS dependem de o sublimite ter sido excedido no ano "
                    "(Res. CGSN 140/2018, art. 21, III, b, e art. 24), e a receita acumulada não vem na conferência",
                )
            percentuais = percentuais_efetivos(tabela, anexo, Fraction(rbt12))
            receita = Fraction(atividade.valorAtividade)
            for tributo, efetivo in percentuais.tributos.items():
                if tributo not in CODIGO_DO_TRIBUTO:
                    raise ConferenciaNaoSuportada(
                        "TRIBUTO_SEM_CODIGO_NO_PGDASD",
                        f"a partilha de {competencia} tem {tributo}, que o domínio de tributos do PGDAS-D no "
                        "Integra Contador (dados_de_dominio, changelog de 2026-11-03) não tem",
                    )
                por_codigo[CODIGO_DO_TRIBUTO[tributo]] += arredondar_centavo(
                    receita * efetivo / 100
                )
    return [
        ValorDevido(codigoTributo=codigo, valor=valor)
        for codigo, valor in sorted(por_codigo.items())
        if valor > 0
    ]


def _recusar_fora_da_conferencia(declaracao: Declaracao) -> None:
    fora = {
        "RECEITA_EXTERNA": declaracao.receitaPaCompetenciaExterno > 0,
        "REGIME_DE_CAIXA": declaracao.receitaPaCaixaInterno is not None
        or declaracao.receitaPaCaixaExterno is not None,
        "VALOR_FIXO": declaracao.valorFixoIcms is not None or declaracao.valorFixoIss is not None,
        "NAO_OPTANTE": declaracao.naoOptante is not None,
    }
    for motivo, presente in fora.items():
        if presente:
            raise ConferenciaNaoSuportada(
                motivo,
                f"a conferência pelo motor não cobre {motivo.lower()}: informe conferencia.valores",
            )


def _recusar_atividade(atividade: Atividade) -> None:
    if atividade.idAtividade in ATIVIDADES_EXTERIOR:
        raise ConferenciaNaoSuportada(
            "RECEITA_EXTERNA", f"atividade {atividade.idAtividade} é para o exterior"
        )
    for receita in atividade.receitasAtividade:
        if (
            receita.isencoes
            or receita.reducoes
            or receita.qualificacoesTributarias
            or receita.exigibilidadesSuspensas
        ):
            raise ConferenciaNaoSuportada(
                "QUALIFICACAO_TRIBUTARIA",
                f"atividade {atividade.idAtividade} com isenção, redução, qualificação ou exigibilidade "
                "suspensa",
            )
    if atividade.idAtividade in ATIVIDADES_COM_SUBSTITUICAO:
        # Sem a qualificação por tributo não se sabe o que sai do DAS (ICMS, ISS, PIS, Cofins): recusa a
        # conferência inteira, nunca um valor parcial nem o anexo inteiro sem o ICMS.
        raise NaoSuportado(
            f"não suportado: atividade {atividade.idAtividade} com substituição, retenção ou tributação "
            f"monofásica; a conferência não recebe a qualificação por tributo ({FONTE_SEGREGACAO})",
            codigo="SIMPLES_ST_NAO_SUPORTADA",
            fonte_faltante=(
                f"{FONTE_SEGREGACAO}; a apuração segregada (POST /v1/tributario/simples/apuracao) calcula com a "
                "qualificação por tributo: informe conferencia.valores"
            ),
        )


__all__ = ["ESTRATEGIA", "valores_devidos"]
