"""Conferência do PGDAS-D com o motor do Simples: **ponto único e isolado**, pela apuração segregada.

Cada atividade declarada é uma parcela da apuração (`ESTRATEGIA = "segregada_por_atividade"`). A tabela
`atividades_pgdasd` só traduz o `idAtividade`; anexo, tributos que entram e saem, tributo de outro anexo, percentuais e
arredondamento por tributo saem de `simples_apuracao.apurar_avulsa`, a mesma conta de `apurar` (ADR 0044). Não há
segunda regra aqui.

O que a fonte não resolve com o que o pedido traz responde que não confere, com motivo, e nunca um valor suposto:

- `SIMPLES_ST_NAO_SUPORTADA`: atividades 2 e 5 juntam ST, monofásica e antecipação, e o tributo que sai depende da
  qualificação de cada um;
- `ISS_EXCEDENTE_FORA_DO_DAS`: ISS acima do teto numa atividade em que ele não está no DAS (ADR 0044, decisão 3);
- `SEXTA_FAIXA`: ICMS e ISS dependem de o sublimite ter sido excedido no ano, e a receita acumulada não vem aqui;
- `RECEITA_EXTERNA` (a exportação tem RBT12 própria), regime de caixa, valor fixo, não optante, isenção, redução,
  exigibilidade suspensa e qualificação além da que a atividade já diz;
- `ANEXO_DIVERGENTE`: o anexo informado não é o da atividade;
- `TRIBUTO_SEM_CODIGO_NO_PGDASD`: CBS e IBS, desde a incidência (`app.tributario.incidencia`).

Para esses casos, quem declara informa os valores (`conferencia.valores`) calculados pela apuração segregada.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Final

from app.integra_contador.atividades_pgdasd import ATIVIDADES, AtividadePgdasd
from app.integra_contador.pgdasd import (
    CODIGO_DO_TRIBUTO,
    Anexo,
    Atividade,
    ConferenciaNaoSuportada,
    Declaracao,
    ValorDevido,
)
from app.tributario import incidencia
from app.tributario.simples import NaoSuportado, faixa_de
from app.tributario.simples_apuracao import apurar_avulsa
from app.tributario.simples_previa import FONTE_SEGREGACAO, competencia_de, tabela_vigente
from app.tributario.simples_receita import (
    AtividadeSimples,
    ParcelaReceita,
    Qualificacao,
    TipoQualificacao,
)
from app.tributario.simples_regras import recusar_divergencia

ESTRATEGIA: Final = "segregada_por_atividade"

#: Tributo que a atividade tira do DAS -> qualificação do motor e os ids oficiais (tributo, qualificação) que a repetem.
_QUALIFICACAO: Final = {
    "ISS": (Qualificacao("ISS", TipoQualificacao.RETENCAO), (CODIGO_DO_TRIBUTO["ISS"], 11)),
    "ICMS": (
        Qualificacao("ICMS", TipoQualificacao.SUBSTITUICAO_TRIBUTARIA),
        (CODIGO_DO_TRIBUTO["ICMS"], 8),
    ),
}


def valores_devidos(
    *, pa: int, declaracao: Declaracao, rbt12: Decimal, anexos: dict[int, Anexo]
) -> list[ValorDevido]:
    """Valores devidos por código de tributo, atividade por atividade, arredondados por tributo.

    Erros do motor (`ErroSimples`: faixa, teto, vigência, substituição) sobem como vieram; o resto do que a
    conferência não cobre é `ConferenciaNaoSuportada`.
    """
    _recusar_fora_da_conferencia(declaracao)
    competencia = f"{str(pa)[:4]}-{str(pa)[4:]}"
    por_codigo: dict[int, Decimal] = defaultdict(Decimal)
    for estabelecimento in declaracao.estabelecimentos:
        for atividade in estabelecimento.atividades or []:
            regra = ATIVIDADES[atividade.idAtividade]
            _recusar_atividade(atividade, regra)
            if atividade.idAtividade not in anexos:
                raise ConferenciaNaoSuportada(
                    "ANEXO_NAO_INFORMADO",
                    f"anexo da atividade {atividade.idAtividade} não informado em conferencia.anexos",
                )
            anexo = anexos[atividade.idAtividade]
            for tributo, valor in _valores(atividade, regra, anexo, competencia, rbt12).items():
                if tributo not in CODIGO_DO_TRIBUTO:
                    raise ConferenciaNaoSuportada(
                        "TRIBUTO_SEM_CODIGO_NO_PGDASD",
                        f"a partilha de {competencia} tem {tributo}, que o domínio de tributos do PGDAS-D no "
                        "Integra Contador (dados_de_dominio, changelog de 2026-11-03) não tem",
                    )
                por_codigo[CODIGO_DO_TRIBUTO[tributo]] += valor
    return [
        ValorDevido(codigoTributo=codigo, valor=valor)
        for codigo, valor in sorted(por_codigo.items())
        if valor > 0
    ]


def _valores(
    atividade: Atividade, regra: AtividadePgdasd, anexo: Anexo, competencia: str, rbt12: Decimal
) -> dict[str, Decimal]:
    """Valor de cada tributo da atividade, pelo motor da apuração."""
    data = competencia_de(competencia)
    tabela = tabela_vigente(data)
    faixa = faixa_de(anexo, rbt12, tabela.faixas[anexo])  # acima do teto: `ExcedeTeto`
    recusar_divergencia(tabela, anexo, faixa)
    if faixa is tabela.faixas[anexo][-1]:
        raise ConferenciaNaoSuportada(
            "SEXTA_FAIXA",
            f"Anexo {anexo}, 6ª faixa: ICMS, ISS e IBS dependem de o sublimite ter sido excedido no ano "
            "(Res. CGSN 140/2018, art. 21, III, b, e art. 24), e a receita acumulada não vem na conferência",
        )
    if regra.atividade is AtividadeSimples.SERVICO_FATOR_R and anexo not in ("III", "V"):
        raise _anexo_divergente(atividade, regra, anexo, competencia)
    parcela = ParcelaReceita(
        regra.atividade,
        atividade.valorAtividade,
        qualificacoes=() if regra.sai is None else (_QUALIFICACAO[regra.sai][0],),
        # Com a CBS e o IBS devidos a indústria só fica no Anexo II com o IPI mantido (art. 25, §1º, II).
        ipi_mantido=incidencia.ha_incidencia(data)
        and regra.atividade is AtividadeSimples.INDUSTRIA
        and anexo == "II",
    )
    apurada, avisos = apurar_avulsa(
        parcela, competencia=competencia, rbt12=rbt12, anexo_do_fator_r=anexo
    )
    if apurada.anexo != anexo:
        raise _anexo_divergente(atividade, regra, anexo, competencia)
    if avisos:
        raise ConferenciaNaoSuportada(
            "ISS_EXCEDENTE_FORA_DO_DAS", f"atividade {atividade.idAtividade}: {avisos[0]}"
        )
    return {linha.tributo: linha.valor for linha in apurada.tributos if linha.valor is not None}


def _anexo_divergente(
    atividade: Atividade, regra: AtividadePgdasd, anexo: Anexo, competencia: str
) -> ConferenciaNaoSuportada:
    return ConferenciaNaoSuportada(
        "ANEXO_DIVERGENTE",
        f"a atividade {atividade.idAtividade} não é do Anexo {anexo} em {competencia} ({regra.fonte})",
    )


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


def _recusar_atividade(atividade: Atividade, regra: AtividadePgdasd) -> None:
    if regra.exterior:
        raise ConferenciaNaoSuportada(
            "RECEITA_EXTERNA", f"atividade {atividade.idAtividade} é para o exterior"
        )
    repetida = None if regra.sai is None else _QUALIFICACAO[regra.sai][1]
    for receita in atividade.receitasAtividade:
        if (
            receita.isencoes
            or receita.reducoes
            or receita.exigibilidadesSuspensas
            or any(
                (q.codigoTributo, q.id) != repetida for q in receita.qualificacoesTributarias or []
            )
        ):
            raise ConferenciaNaoSuportada(
                "QUALIFICACAO_TRIBUTARIA",
                f"atividade {atividade.idAtividade} com isenção, redução, exigibilidade suspensa ou qualificação "
                "além da que a própria atividade diz",
            )
    if regra.depende_da_qualificacao:
        # Sem a qualificação por tributo não se sabe o que sai do DAS (ICMS, PIS, Cofins): recusa a conferência
        # inteira, nunca um valor parcial nem o anexo inteiro sem o ICMS.
        raise NaoSuportado(
            f"não suportado: atividade {atividade.idAtividade} com substituição, monofásica ou antecipação; a "
            f"conferência não recebe a qualificação por tributo ({FONTE_SEGREGACAO})",
            codigo="SIMPLES_ST_NAO_SUPORTADA",
            fonte_faltante=(
                f"{FONTE_SEGREGACAO}; a apuração segregada (POST /v1/tributario/simples/apuracao) calcula com a "
                "qualificação por tributo: informe conferencia.valores"
            ),
        )


__all__ = ["ESTRATEGIA", "valores_devidos"]
