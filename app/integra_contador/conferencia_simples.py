"""Conferência do PGDAS-D com a prévia do Simples: **ponto único e isolado**.

Hoje a conferência soma a receita por anexo inteiro e liga `substituicao_tributaria` para o anexo todo se uma atividade
dele tem substituição (`ESTRATEGIA = "anexo_inteiro"`). Isso é só uma aproximação: o lote do Simples completo calcula a
apuração segregada (`POST /v1/tributario/simples/apuracao`, `app/tributario/simples_apuracao.py`), em que a receita com
substituição sai do ICMS e a sem substituição não. Com a aproximação, o ICMS de **toda** a receita do anexo sairia.

Quando aquele lote entrar, troque o corpo de `valores_devidos` pela apuração segregada e mude `ESTRATEGIA`.
`tests/test_integra_contador_conferencia_simples.py` falha enquanto a apuração segregada existir e esta função
continuar por anexo inteiro. Nada daquele lote é importado aqui.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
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
from app.tributario.simples_previa import calcular_previa

ESTRATEGIA: Final = "anexo_inteiro"


def valores_devidos(
    *, pa: int, declaracao: Declaracao, rbt12: Decimal, anexos: dict[int, Anexo]
) -> list[ValorDevido]:
    """Valores devidos por código de tributo, pela prévia do Simples somada por anexo.

    Erros da prévia (`ErroSimples`: anexo, faixa, teto, vigência) sobem como vieram; o resto do que a prévia não
    cobre é `ConferenciaNaoSuportada`.
    """
    _recusar_fora_da_previa(declaracao)
    receita_por_anexo: dict[str, Decimal] = defaultdict(Decimal)
    substituicao: dict[str, bool] = defaultdict(bool)
    for estabelecimento in declaracao.estabelecimentos:
        for atividade in estabelecimento.atividades or []:
            _recusar_atividade(atividade)
            if atividade.idAtividade not in anexos:
                raise ConferenciaNaoSuportada(
                    "ANEXO_NAO_INFORMADO",
                    f"anexo da atividade {atividade.idAtividade} não informado em conferencia.anexos",
                )
            anexo = anexos[atividade.idAtividade]
            receita_por_anexo[anexo] += atividade.valorAtividade
            substituicao[anexo] |= atividade.idAtividade in ATIVIDADES_COM_SUBSTITUICAO
    competencia = f"{str(pa)[:4]}-{str(pa)[4:]}"
    por_codigo: dict[int, Decimal] = defaultdict(Decimal)
    for grupo, receita in sorted(receita_por_anexo.items()):
        previa = calcular_previa(
            anexo=grupo,
            competencia=competencia,
            rbt12=rbt12,
            receita_mes=receita,
            substituicao_tributaria=substituicao[grupo],
        )
        for parte in previa.partilha:
            if parte.tributo not in CODIGO_DO_TRIBUTO:
                raise ConferenciaNaoSuportada(
                    "TRIBUTO_SEM_CODIGO_NO_PGDASD",
                    f"a partilha de {competencia} tem {parte.tributo}, que o domínio de tributos do PGDAS-D no "
                    "Integra Contador (dados_de_dominio, changelog de 2026-11-03) não tem",
                )
            por_codigo[CODIGO_DO_TRIBUTO[parte.tributo]] += parte.valor
    return [
        ValorDevido(codigoTributo=codigo, valor=valor)
        for codigo, valor in sorted(por_codigo.items())
        if valor > 0
    ]


def _recusar_fora_da_previa(declaracao: Declaracao) -> None:
    fora = {
        "RECEITA_EXTERNA": declaracao.receitaPaCompetenciaExterno > 0,
        "REGIME_DE_CAIXA": declaracao.receitaPaCaixaInterno is not None
        or declaracao.receitaPaCaixaExterno is not None,
        "VALOR_FIXO": declaracao.valorFixoIcms is not None or declaracao.valorFixoIss is not None,
        "NAO_OPTANTE": declaracao.naoOptante is not None,
    }
    for motivo, presente in fora.items():
        if presente:
            raise ConferenciaNaoSuportada(motivo, f"a prévia do Simples não cobre {motivo.lower()}")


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


__all__ = ["ESTRATEGIA", "valores_devidos"]
