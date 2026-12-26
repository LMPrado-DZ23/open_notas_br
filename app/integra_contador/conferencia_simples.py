"""Conferência do PGDAS-D com o motor do Simples: **ponto único e isolado**, pela apuração segregada.

Cada `receitasAtividade` declarada é uma parcela da apuração, com a qualificação dela (`ESTRATEGIA =
"segregada_por_atividade"`). A tabela `atividades_pgdasd` só traduz o `idAtividade`; anexo, tributos que entram e
saem, tributo de outro anexo, percentuais e arredondamento por tributo saem de `simples_apuracao.apurar_avulsa`, a
mesma conta de `apurar` (ADR 0044). Não há segunda regra aqui.

O que a fonte não resolve com o que o pedido traz responde que não confere, com motivo, e nunca um valor suposto:

- `SIMPLES_ST_NAO_SUPORTADA`: receita das atividades 2 e 5 sem ST, monofásica nem antecipação em nenhum tributo (o
  PGDAS-D exige ao menos uma: manual, p. 26 e `MSG_E0044`), e sem ela não se sabe o que sai do DAS;
- `ISS_EXCEDENTE_FORA_DO_DAS`: ISS acima do teto numa atividade em que ele não está no DAS (ADR 0044, decisão 3); nas
  atividades com IPI e ISS (40 a 42), com ou sem retenção, é `SIMPLES_ISS_EXCEDENTE_IPI_E_ISS`;
- `SUBLIMITE_NAO_INFORMADO` e `SUBLIMITE_EXCEDIDO`: acima do sublimite o ICMS e o ISS mudam de conta ou saem do DAS
  (Res. CGSN 140/2018, arts. 12 e 24). Quem declara diz se foi excedido (ano anterior e ano de início só ele sabe), e a
  conferência recusa também quando RBT12 + receita do PA passa do menor sublimite do ano;
- `SEXTA_FAIXA`: ICMS e ISS dependem de o sublimite ter sido excedido no ano, e a receita acumulada não vem aqui;
- `RECEITA_EXTERNA` (a exportação tem RBT12 própria), regime de caixa, valor fixo, não optante, isenção, redução,
  exigibilidade suspensa e qualificação que o manual não dá para a atividade ou o tributo;
- `QUALIFICACAO_TRIBUTARIA` também quando, na atividade com retenção ou substituição, uma receita declara a
  qualificação e outra não: a declaração se contradiz, e o tributo da outra sairia do DAS sem ninguém dizer;
- `RECEITAS_NAO_FECHAM`: a soma das receitas não é o valor da atividade;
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
from app.tributario.simples_regras import menor_sublimite, recusar_divergencia

ESTRATEGIA: Final = "segregada_por_atividade"

#: Tributo que a atividade tira do DAS -> qualificação do motor e os ids oficiais (tributo, qualificação) que a repetem.
_QUALIFICACAO: Final = {
    "ISS": (Qualificacao("ISS", TipoQualificacao.RETENCAO), (CODIGO_DO_TRIBUTO["ISS"], 11)),
    "ICMS": (
        Qualificacao("ICMS", TipoQualificacao.SUBSTITUICAO_TRIBUTARIA),
        (CODIGO_DO_TRIBUTO["ICMS"], 8),
    ),
}

#: `id` da lista `qualificacoesTributarias` (`dados_de_dominio`) -> qualificação do motor e os tributos que o manual do
#: PGDAS-D v20261113 dá a ela (6.6.1, p. 28). A retenção do ISS (11) não é de mercadoria.
_DA_MERCADORIA: Final[dict[int, tuple[TipoQualificacao, frozenset[str]]]] = {
    1: (TipoQualificacao.IMUNIDADE, frozenset({"ICMS", "IPI", "ISS"})),
    3: (TipoQualificacao.LANCAMENTO_OFICIO, frozenset(CODIGO_DO_TRIBUTO)),
    8: (TipoQualificacao.SUBSTITUICAO_TRIBUTARIA, frozenset({"ICMS", "PIS/Pasep", "Cofins"})),
    9: (TipoQualificacao.MONOFASICA, frozenset({"PIS/Pasep", "Cofins"})),
    10: (TipoQualificacao.ANTECIPACAO_ENCERRAMENTO, frozenset({"ICMS"})),
}
#: As que a atividade 2 ou 5 exige em ao menos um tributo da receita (manual, p. 26).
_EXIGIDAS_NA_MERCADORIA: Final = frozenset({8, 9, 10})
#: A `MSG_ISN_065` proíbe qualificações diferentes; a repetição idêntica não tem fonte, e é recusada do mesmo jeito.
REPETIDA: Final = "tem mais de uma qualificação para o mesmo tributo na mesma receita"
_TRIBUTO_DO_CODIGO: Final = {codigo: nome for nome, codigo in CODIGO_DO_TRIBUTO.items()}


def valores_devidos(
    *,
    pa: int,
    declaracao: Declaracao,
    rbt12: Decimal,
    anexos: dict[int, Anexo],
    sublimite_excedido: bool | None,
) -> list[ValorDevido]:
    """Valores devidos por código de tributo, receita por receita, arredondados por tributo.

    Erros do motor (`ErroSimples`: faixa, teto, vigência, substituição) sobem como vieram; o resto do que a
    conferência não cobre é `ConferenciaNaoSuportada`.
    """
    _recusar_fora_da_conferencia(declaracao)
    _recusar_sublimite(sublimite_excedido)
    competencia = f"{str(pa)[:4]}-{str(pa)[4:]}"
    no_periodo = rbt12 + declaracao.receitaPaCompetenciaInterno
    por_codigo: dict[int, Decimal] = defaultdict(Decimal)
    for estabelecimento in declaracao.estabelecimentos:
        for atividade in estabelecimento.atividades or []:
            regra = ATIVIDADES[atividade.idAtividade]
            qualificadas = _receitas_qualificadas(atividade, regra)
            if atividade.idAtividade not in anexos:
                raise ConferenciaNaoSuportada(
                    "ANEXO_NAO_INFORMADO",
                    f"anexo da atividade {atividade.idAtividade} não informado em conferencia.anexos",
                )
            anexo = anexos[atividade.idAtividade]
            for receita, qualificacoes in qualificadas:
                valores = _valores(
                    atividade, regra, anexo, competencia, rbt12, no_periodo, receita, qualificacoes
                )
                for tributo, valor in valores.items():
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
    atividade: Atividade,
    regra: AtividadePgdasd,
    anexo: Anexo,
    competencia: str,
    rbt12: Decimal,
    no_periodo: Decimal,
    receita: Decimal,
    qualificacoes: tuple[Qualificacao, ...],
) -> dict[str, Decimal]:
    """Valor de cada tributo de uma receita da atividade, pelo motor da apuração."""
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
    sublimite = menor_sublimite(data.year)
    if no_periodo > sublimite:
        # A receita do ano, com a do PA, nunca passa de RBT12 + PA: dentro disso o sublimite anual não foi excedido.
        raise _sublimite_excedido(
            f"RBT12 mais a receita do PA ({no_periodo}) passa de {sublimite}, o menor sublimite de {data.year}, e a "
            "receita acumulada no ano não vem na conferência"
        )
    if regra.atividade is AtividadeSimples.SERVICO_FATOR_R and anexo not in ("III", "V"):
        raise _anexo_divergente(atividade, regra, anexo, competencia)
    parcela = ParcelaReceita(
        regra.atividade,
        receita,
        qualificacoes=qualificacoes,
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


def _recusar_sublimite(sublimite_excedido: bool | None) -> None:
    if sublimite_excedido is None:
        raise ConferenciaNaoSuportada(
            "SUBLIMITE_NAO_INFORMADO",
            "informe `sublimite_excedido`: a receita do ano anterior e o sublimite proporcional do ano de início não "
            "vêm na declaração (Res. CGSN 140/2018, art. 12)",
        )
    if sublimite_excedido:
        raise _sublimite_excedido("declarado por quem envia")


def _sublimite_excedido(detalhe: str) -> ConferenciaNaoSuportada:
    return ConferenciaNaoSuportada(
        "SUBLIMITE_EXCEDIDO",
        f"sublimite de ICMS e ISS excedido, ou sem prova de que não foi: {detalhe}. Calcule em POST "
        "/v1/tributario/simples/apuracao e informe conferencia.valores (Res. CGSN 140/2018, arts. 12 e 24)",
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


def _receitas_qualificadas(
    atividade: Atividade, regra: AtividadePgdasd
) -> list[tuple[Decimal, tuple[Qualificacao, ...]]]:
    """Cada receita da atividade com as qualificações do motor; recusa o que a fonte não resolve."""
    if regra.exterior:
        raise ConferenciaNaoSuportada(
            "RECEITA_EXTERNA", f"atividade {atividade.idAtividade} é para o exterior"
        )
    receitas = atividade.receitasAtividade
    soma = sum((receita.valor for receita in receitas), Decimal(0))
    if soma != atividade.valorAtividade:
        raise ConferenciaNaoSuportada(
            "RECEITAS_NAO_FECHAM",
            f"atividade {atividade.idAtividade}: receitasAtividade somam {soma} e valorAtividade é "
            f"{atividade.valorAtividade}",
        )
    if any(r.isencoes or r.reducoes or r.exigibilidadesSuspensas for r in receitas):
        raise _qualificacao_recusada(atividade, "tem isenção, redução ou exigibilidade suspensa")
    declaradas = [
        [(q.codigoTributo, q.id) for q in receita.qualificacoesTributarias or []]
        for receita in receitas
    ]
    if regra.depende_da_qualificacao:
        qualificacoes = [_da_mercadoria(atividade, lista) for lista in declaradas]
    else:
        qualificacoes = [_da_propria_atividade(atividade, regra, declaradas)] * len(receitas)
    return [(receita.valor, quals) for receita, quals in zip(receitas, qualificacoes, strict=True)]


def _da_propria_atividade(
    atividade: Atividade, regra: AtividadePgdasd, declaradas: list[list[tuple[int, int]]]
) -> tuple[Qualificacao, ...]:
    """A qualificação que a descrição da atividade diz. As receitas a repetem todas, ou nenhuma."""
    qualificacao, repetida = (None, None) if regra.sai is None else _QUALIFICACAO[regra.sai]
    if any(par != repetida for lista in declaradas for par in lista):
        raise _qualificacao_recusada(
            atividade, "tem qualificação além da que a própria atividade diz"
        )
    if any(len(lista) > 1 for lista in declaradas):
        raise _qualificacao_recusada(atividade, REPETIDA)
    if any(declaradas) and not all(declaradas):
        raise _qualificacao_recusada(
            atividade,
            f"tem receita com a qualificação de {regra.sai} e receita sem ela: declare a segunda na atividade sem "
            "retenção ou substituição",
        )
    return () if qualificacao is None else (qualificacao,)


def _da_mercadoria(
    atividade: Atividade, declaradas: list[tuple[int, int]]
) -> tuple[Qualificacao, ...]:
    """Qualificação de cada tributo numa receita das atividades 2 e 5 (manual do PGDAS-D, 6.6.1 a 6.6.7)."""
    qualificacoes = []
    for codigo, numero in declaradas:
        tributo = _TRIBUTO_DO_CODIGO.get(codigo)
        tipo, alcance = _DA_MERCADORIA.get(numero, (None, frozenset()))
        if tipo is None or tributo not in alcance:
            raise _qualificacao_recusada(
                atividade,
                f"tem a qualificação {numero} no tributo {codigo}, que o manual do PGDAS-D (6.6.1) não prevê",
            )
        qualificacoes.append(Qualificacao(tributo, tipo))
    if len({q.tributo for q in qualificacoes}) != len(qualificacoes):
        raise _qualificacao_recusada(atividade, REPETIDA)
    if not any(numero in _EXIGIDAS_NA_MERCADORIA for _, numero in declaradas):
        raise NaoSuportado(
            f"não suportado: atividade {atividade.idAtividade} com receita sem substituição, monofásica nem "
            "antecipação em qualificacoesTributarias; sem isso não se sabe que tributo sai do DAS (manual do PGDAS-D, "
            f"p. 26 e MSG_E0044; {FONTE_SEGREGACAO})",
            codigo="SIMPLES_ST_NAO_SUPORTADA",
            fonte_faltante=(
                f"{FONTE_SEGREGACAO}: informe a qualificação de cada tributo em cada receita, declare a receita sem "
                "nenhuma na atividade 1 ou 4, ou calcule em POST /v1/tributario/simples/apuracao e informe "
                "conferencia.valores"
            ),
        )
    return tuple(qualificacoes)


def _qualificacao_recusada(atividade: Atividade, motivo: str) -> ConferenciaNaoSuportada:
    return ConferenciaNaoSuportada(
        "QUALIFICACAO_TRIBUTARIA", f"atividade {atividade.idAtividade} {motivo}"
    )


__all__ = ["ESTRATEGIA", "valores_devidos"]
