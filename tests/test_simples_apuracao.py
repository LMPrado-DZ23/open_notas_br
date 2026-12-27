"""Apuração segregada do Simples (`app/tributario/simples_apuracao.py`): cada atividade, cada qualificação, recusa e
propriedade. Os exemplos oficiais estão em `test_simples_exemplos_oficiais.py`.

Base dos casos de 2026: doze meses de 25.000,00, RBT12 300.000,00 (2ª faixa). Efetivas: Anexo I 5,32%; II 5,82%;
III 8,08%; IV 6,3%; V 16,5%.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from app.tributario.simples import NaoSuportado, SimplesInvalido
from app.tributario.simples_apuracao import Excluida, ResultadoApuracao, SituacaoTributo, apurar
from app.tributario.simples_receita import Apuracao, AtividadeSimples, ParcelaReceita, RegimeReceita
from hypothesis import given
from hypothesis import strategies as st

import tests.propriedades  # noqa: F401  (perfil do hypothesis)
from tests.simples_comum import (
    MUNICIPIOS,
    apuracao,
    d,
    estabelecimento,
    folha,
    parcela,
    q,
    serie,
    totais,
    valores,
)

HISTORICO_2026 = serie("2026-10", [25_000] * 22, folhas=[7_000] * 22)
#: PA 04/2027, já com a CBS e o IBS devidos: janela de 03/2026 a 02/2027.
HISTORICO_2027 = serie("2027-03", [25_000] * 15, folhas=[7_000] * 15)


def em_2026(*parcelas: ParcelaReceita, **extras: Any) -> Apuracao:
    return apuracao("2026-11", HISTORICO_2026, estabelecimento(*parcelas), **extras)


def em_2027(*parcelas: ParcelaReceita, **extras: Any) -> Apuracao:
    return apuracao("2027-04", HISTORICO_2027, estabelecimento(*parcelas), **extras)


def uma(*parcelas: ParcelaReceita, **extras: Any) -> dict[str, str]:
    return valores(apurar(em_2026(*parcelas, **extras)).parcelas[0])


def situacoes(resultado: ResultadoApuracao) -> dict[str, str]:
    return {t.tributo: t.situacao.value for t in resultado.parcelas[0].tributos}


def recusa(pedido: Apuracao, codigo: str, tipo: type[Exception] = SimplesInvalido) -> Exception:
    with pytest.raises(tipo) as erro:
        apurar(pedido)
    assert getattr(erro.value, "codigo") == codigo  # noqa: B009
    return erro.value


# ------------------------------------------------------------------------------------- anexo por atividade


@pytest.mark.parametrize(
    ("atividade", "anexo", "devido", "tributos"),
    [
        ("revenda", "I", "5320.00", "IRPJ CSLL Cofins PIS/Pasep CPP ICMS"),
        ("industria", "II", "5820.00", "IRPJ CSLL Cofins PIS/Pasep CPP IPI ICMS"),
        ("servico_anexo_iii", "III", "8080.00", "IRPJ CSLL Cofins PIS/Pasep CPP ISS"),
        ("servico_anexo_iv", "IV", "6300.00", "IRPJ CSLL Cofins PIS/Pasep ISS"),
        # ISS de 32% fora: 8.080 x 68% = 5.494,40
        ("locacao_bens_moveis", "III", "5494.40", "IRPJ CSLL Cofins PIS/Pasep CPP"),
        ("escritorio_contabil_iss_fixo", "III", "5494.40", "IRPJ CSLL Cofins PIS/Pasep CPP"),
        # mais o ICMS do Anexo I: 5.320 x 34% = 1.808,80
        ("transporte_intermunicipal", "III", "7303.20", "IRPJ CSLL Cofins PIS/Pasep CPP ICMS"),
        ("comunicacao", "III", "7303.20", "IRPJ CSLL Cofins PIS/Pasep CPP ICMS"),
        # Anexo II sem 32% de ICMS = 3.957,60, mais o ISS do Anexo III: 8.080 x 32% = 2.585,60
        ("ipi_e_iss", "II", "6543.20", "IRPJ CSLL Cofins PIS/Pasep CPP IPI ISS"),
    ],
)
def test_cada_atividade_no_seu_anexo(
    atividade: str, anexo: str, devido: str, tributos: str
) -> None:
    r = apurar(em_2026(parcela(atividade, 100_000)))
    assert r.parcelas[0].anexo == anexo
    assert str(r.valor_devido) == devido
    assert list(valores(r.parcelas[0])) == tributos.split()
    assert r.situacao == "calculada"


@pytest.mark.parametrize(
    ("mensal", "anexo", "devido"),
    [("7000.00", "III", "8080.00"), ("6999.99", "V", "16500.00")],
)
def test_fator_r_nos_dois_lados_de_028(mensal: str, anexo: str, devido: str) -> None:
    """7.000 x 12 / 300.000 = 0,28 exatos; um centavo a menos por mês cai no Anexo V."""
    historico = serie("2026-10", [25_000] * 22, folhas=[mensal] * 22)
    r = apurar(apuracao("2026-11", historico, estabelecimento(parcela("servico_fator_r", 100_000))))
    assert (r.parcelas[0].anexo, str(r.valor_devido)) == (anexo, devido)


def test_fator_r_soma_interno_e_exportacao() -> None:
    historico = serie("2026-10", [12_500] * 22, [12_500] * 22, [7_000] * 22)
    r = apurar(apuracao("2026-11", historico, estabelecimento(parcela("servico_fator_r", 1_000))))
    assert r.fator_r is not None
    assert (r.fator_r.receita, r.fator_r.anexo) == (d("300000.00"), "III")


def test_fator_r_no_mes_de_inicio_usa_a_folha_do_mes() -> None:
    def pedido(valor: object) -> Apuracao:
        return apuracao(
            "2026-11",
            (),
            estabelecimento(parcela("servico_fator_r", 10_000)),
            inicio=date(2026, 11, 3),
            folha_do_mes=None if valor is None else folha(valor),
        )

    assert apurar(pedido("2800.00")).parcelas[0].anexo == "III"
    assert apurar(pedido("2799.99")).parcelas[0].anexo == "V"
    assert apurar(pedido("0.00")).parcelas[0].anexo == "V"
    assert apurar(pedido(None)).pendencias[0].codigo == "SIMPLES_FOLHA_AUSENTE"


def test_folha_soma_os_cinco_componentes() -> None:
    um = replace(
        folha(1), pro_labore=d(2), decimo_terceiro=d(4), cpp_recolhida=d(8), fgts_recolhido=d(16)
    )
    assert um.total() == 31
    with pytest.raises(SimplesInvalido, match="FGTS recolhido não pode ser negativo"):
        replace(um, fgts_recolhido=d("-0.01")).total()


def test_sem_folha_a_parcela_fica_pendente_e_os_totais_nulos() -> None:
    historico = serie("2026-10", [25_000] * 22)
    r = apurar(
        apuracao(
            "2026-11",
            historico,
            estabelecimento(parcela("revenda", 100_000), parcela("servico_fator_r", 50_000)),
        )
    )
    assert r.situacao == "pendente"
    assert (r.valor_devido, r.valor_suspenso, r.fator_r) == (None, None, None)
    assert (r.total_por_tributo, r.destinos) == ((), ())
    revenda, servico = r.parcelas
    assert revenda.valor == Decimal("5320.00")
    assert (servico.anexo, servico.valor, servico.tributos) == (None, None, ())
    assert r.pendencias[0].codigo == "SIMPLES_FOLHA_AUSENTE"
    assert "2025-11" in r.pendencias[0].motivo and "2026-10" in r.pendencias[0].motivo


# --------------------------------------------------------------------------------- qualificação por tributo


def test_exportacao_tira_os_tributos_da_lei() -> None:
    r = apurar(em_2026(parcela("industria", 100_000, exportacao=True)))
    # RBT12 de exportação zero vale R$ 1,00: 1ª faixa, 4,5%. IRPJ 5,5%, CSLL 3,5% e CPP 37,5% de 4.500.
    assert valores(r.parcelas[0]) == {"IRPJ": "247.50", "CSLL": "157.50", "CPP": "1687.50"}
    assert situacoes(r)["ICMS"] == "fora_do_das"


@pytest.mark.parametrize(
    "tipo", ["substituicao_tributaria", "antecipacao_encerramento", "monofasica"]
)
def test_icms_ja_recolhido_sai_e_o_resto_fica(tipo: str) -> None:
    sem = uma(parcela("revenda", 100_000, q("ICMS", tipo)))
    com = uma(parcela("revenda", 100_000))
    com.pop("ICMS")
    assert sem == com


@pytest.mark.parametrize("tipo", ["monofasica", "substituicao_tributaria"])
def test_pis_e_cofins_concentrados_saem(tipo: str) -> None:
    devidos = uma(parcela("revenda", 100_000, q("PIS/Pasep", tipo), q("Cofins", tipo)))
    assert devidos == {"IRPJ": "292.60", "CSLL": "186.20", "CPP": "2207.80", "ICMS": "1808.80"}


def test_iss_retido_sai_do_das() -> None:
    r = apurar(em_2026(parcela("servico_anexo_iii", 100_000, q("ISS", "retencao"))))
    assert "ISS" not in valores(r.parcelas[0])
    assert r.destinos == ()
    assert r.valor_devido == Decimal("5494.40")


def test_iss_de_outro_municipio_fica_no_das_com_o_destino() -> None:
    r = apurar(
        em_2026(
            parcela("servico_anexo_iii", 60_000),
            parcela("servico_anexo_iii", 40_000, municipio_iss=MUNICIPIOS["GO"]),
        )
    )
    assert [(x.tributo, x.uf, x.municipio, str(x.valor)) for x in r.destinos] == [
        ("ISS", "SP", MUNICIPIOS["SP"], "1551.36"),
        ("ISS", "GO", MUNICIPIOS["GO"], "1034.24"),
    ]
    assert totais(r)["ISS"] == "2585.60"


def test_icms_do_transporte_vai_para_a_uf_do_inicio_da_prestacao() -> None:
    r = apurar(em_2026(parcela("transporte_intermunicipal", 100_000, uf_icms="GO")))
    assert [(x.tributo, x.uf, x.municipio) for x in r.destinos] == [("ICMS", "GO", None)]


def test_imunidade_tira_so_o_tributo_imune() -> None:
    """Livros: IPI e ICMS imunes; o resto do Anexo II continua."""
    devidos = uma(parcela("industria", 100_000, q("IPI", "imunidade"), q("ICMS", "imunidade")))
    assert list(devidos) == ["IRPJ", "CSLL", "Cofins", "PIS/Pasep", "CPP"]


@pytest.mark.parametrize("tipo", ["isencao", "isencao_cesta_basica", "lancamento_oficio"])
def test_icms_isento_ou_lancado_de_oficio_sai(tipo: str) -> None:
    assert "ICMS" not in uma(parcela("revenda", 100_000, q("ICMS", tipo)))


@pytest.mark.parametrize("tipo", ["reducao", "reducao_cesta_basica"])
def test_reducao_do_icms(tipo: str) -> None:
    """1.808,80 com 25% de redução = 1.356,60."""
    assert uma(parcela("revenda", 100_000, q("ICMS", tipo, 25)))["ICMS"] == "1356.60"


def test_reducao_do_iss_com_e_sem_o_piso_de_dois_por_cento() -> None:
    """ISS efetivo 2,5856%. 10% de redução: 2,32704%. 50%: piso de 2%, salvo nos subitens da lei."""
    assert uma(parcela("servico_anexo_iii", 100_000, q("ISS", "reducao", 10)))["ISS"] == "2327.04"
    assert uma(parcela("servico_anexo_iii", 100_000, q("ISS", "reducao", 50)))["ISS"] == "2000.00"
    construcao = parcela(
        "servico_anexo_iii", 100_000, q("ISS", "reducao", 50), subitem_lc116="7.02"
    )
    assert uma(construcao)["ISS"] == "1292.80"
    toda = parcela("servico_anexo_iii", 100_000, q("ISS", "isencao"), subitem_lc116="16.01")
    assert "ISS" not in uma(toda)


def test_exigibilidade_suspensa_declara_o_valor_fora_do_das() -> None:
    r = apurar(em_2026(parcela("revenda", 100_000, q("ICMS", "exigibilidade_suspensa"))))
    assert situacoes(r)["ICMS"] == SituacaoTributo.SUSPENSO
    assert (r.valor_devido, r.valor_suspenso) == (Decimal("3511.20"), Decimal("1808.80"))
    icms = next(t for t in r.total_por_tributo if t.tributo == "ICMS")
    assert (icms.devido, icms.suspenso) == (d("0.00"), d("1808.80"))
    assert r.destinos == ()


@pytest.mark.parametrize(
    "ruim",
    [
        parcela("revenda", 1, q("ISS", "retencao")),  # revenda não tem ISS
        parcela("revenda", 1, q("ICMS", "retencao")),
        parcela("revenda", 1, q("IRPJ", "imunidade")),
        parcela("revenda", 1, q("CBS", "monofasica")),  # CBS não existe em 2026
        parcela("revenda", 1, q("ICMS", "isencao"), exportacao=True),
        parcela(
            "revenda", 1, q("ICMS", "isencao"), q("ICMS", "monofasica")
        ),  # duas no mesmo tributo
        parcela("locacao_bens_moveis", 1, q("ISS", "retencao")),
    ],
)
def test_qualificacao_que_nao_cabe_e_recusada(ruim: ParcelaReceita) -> None:
    recusa(em_2026(ruim), "SIMPLES_QUALIFICACAO_INCOMPATIVEL")


@pytest.mark.parametrize(
    ("ruim", "codigo"),
    [
        (parcela("revenda", 1, q("ICMS", "reducao")), "SIMPLES_REDUCAO_INVALIDA"),
        (parcela("revenda", 1, q("ICMS", "reducao", 0)), "SIMPLES_REDUCAO_INVALIDA"),
        (parcela("revenda", 1, q("ICMS", "reducao", "100.01")), "SIMPLES_REDUCAO_INVALIDA"),
        (parcela("revenda", 1, q("ICMS", "isencao", 10)), "SIMPLES_REDUCAO_INVALIDA"),
        (parcela("servico_anexo_iii", 1, q("ISS", "reducao", "60.01")), "SIMPLES_REDUCAO_INVALIDA"),
        (parcela("servico_anexo_iii", 1, q("ISS", "isencao")), "SIMPLES_ISS_SEM_ISENCAO"),
        (parcela("industria", 1, ipi_mantido=True), "SIMPLES_CAMPO_DE_2027"),
        (parcela("revenda", 1, contratante_publico=True), "SIMPLES_CAMPO_DE_2027"),
        (parcela("comunicacao", 1, uf_icms="XX"), "SIMPLES_UF_INVALIDA"),
        (parcela("servico_anexo_iii", 1, municipio_iss="9999999"), "SIMPLES_MUNICIPIO_INVALIDO"),
        (parcela("servico_anexo_iii", 1, municipio_iss="35095"), "SIMPLES_MUNICIPIO_INVALIDO"),
        (parcela("servico_anexo_iii", 1, municipio_iss="35x9502"), "SIMPLES_MUNICIPIO_INVALIDO"),
    ],
)
def test_campo_da_parcela_fora_da_regra(ruim: ParcelaReceita, codigo: str) -> None:
    recusa(em_2026(ruim), codigo)


# ----------------------------------------------------------------------------- fechamento e estabelecimentos


@pytest.mark.parametrize("campo", ["receita_interna", "receita_externa"])
@pytest.mark.parametrize("diferenca", ["0.01", "-0.01"])
def test_soma_das_parcelas_fecha_no_centavo(campo: str, diferenca: str) -> None:
    pedido = em_2026(parcela("revenda", 100), parcela("revenda", 50, exportacao=True))
    torto = replace(pedido, **{campo: getattr(pedido, campo) + d(diferenca)})
    recusa(torto, "SIMPLES_SEGREGACAO_NAO_FECHA")


def test_receita_por_estabelecimento_e_total_da_empresa() -> None:
    r = apurar(
        apuracao(
            "2026-11",
            HISTORICO_2026,
            estabelecimento(parcela("revenda", 60_000)),
            estabelecimento(parcela("revenda", 40_000), uf="GO", nome="filial"),
        )
    )
    assert r.receita_por_estabelecimento == {"matriz": d(60_000), "filial": d(40_000)}
    assert r.valor_devido == Decimal("5320.00")
    assert [(x.uf, str(x.valor)) for x in r.destinos] == [("SP", "1085.28"), ("GO", "723.52")]


def test_mes_sem_receita_e_zero_declarado() -> None:
    r = apurar(em_2026())
    assert (r.situacao, r.valor_devido, r.parcelas) == ("calculada", d("0.00"), ())


def test_estabelecimento_repetido_ou_municipio_de_outra_uf() -> None:
    um = estabelecimento(parcela("revenda", 1))
    recusa(apuracao("2026-11", HISTORICO_2026, um, um), "SIMPLES_ESTABELECIMENTO_REPETIDO")
    fora = replace(um, municipio=MUNICIPIOS["GO"])
    recusa(apuracao("2026-11", HISTORICO_2026, fora), "SIMPLES_MUNICIPIO_INVALIDO")


def test_receita_negativa_e_recusa() -> None:
    with pytest.raises(SimplesInvalido, match="negativo"):
        apurar(em_2026(parcela("revenda", -1)))


def test_historico_incompleto_diz_os_meses() -> None:
    pedido = em_2026(parcela("revenda", 1))
    sem_dois = tuple(m for m in pedido.historico if m.competencia not in ("2025-01", "2026-03"))
    erro = recusa(replace(pedido, historico=sem_dois), "SIMPLES_HISTORICO_INCOMPLETO")
    assert "2025-01, 2026-03 " in str(erro)


def test_historico_repetido_futuro_ou_antes_do_inicio() -> None:
    pedido = em_2026(parcela("revenda", 1))
    repetido = (*pedido.historico, pedido.historico[0])
    recusa(replace(pedido, historico=repetido), "SIMPLES_HISTORICO_INVALIDO")
    do_mes = (*pedido.historico, *serie("2026-11", [1]))
    recusa(replace(pedido, historico=do_mes), "SIMPLES_HISTORICO_INVALIDO")
    recusa(replace(pedido, inicio_atividade=date(2025, 2, 1)), "SIMPLES_HISTORICO_INVALIDO")


def test_inicio_de_atividade_depois_do_mes() -> None:
    pedido = replace(em_2026(), historico=(), inicio_atividade=date(2026, 12, 1))
    recusa(pedido, "SIMPLES_INICIO_DEPOIS_DA_COMPETENCIA")


def test_decimo_segundo_e_decimo_terceiro_mes_de_atividade() -> None:
    """12º mês: média de 11 meses x 12; 13º: soma dos 12 anteriores."""
    inicio = date(2025, 11, 1)
    receitas = [10_000] * 10 + [21_000, 60_000]
    doze = apuracao(
        "2026-10",
        serie("2026-09", receitas[:11]),
        estabelecimento(parcela("revenda", 60_000)),
        inicio=inicio,
    )
    treze = apuracao(
        "2026-11",
        serie("2026-10", receitas),
        estabelecimento(parcela("revenda", 1)),
        inicio=inicio,
    )
    assert str(apurar(doze).receitas[0].rbt12) == "132000.00"
    r = apurar(treze).receitas[0]
    assert (str(r.rbt12), r.proporcionalizada) == ("181000.00", False)


# ------------------------------------------------------------------------------------ sublimite e limite


def _com_acumulado(
    antes: object, receita: object, atividade: str = "revenda", **extras: Any
) -> Apuracao:
    """PA 02/2026: `antes` em janeiro e ano anterior pequeno."""
    return apuracao(
        "2026-02",
        serie("2026-01", [10_000] * 12 + [antes]),
        estabelecimento(parcela(atividade, receita)),
        **extras,
    )


@pytest.mark.parametrize(
    ("receita", "excesso", "efeito"),
    [
        ("100000.00", "0.00", None),
        ("100000.01", "0.01", date(2027, 1, 1)),
        ("820000.00", "720000.00", date(2027, 1, 1)),
        ("820000.01", "720000.01", date(2026, 3, 1)),
    ],
)
def test_sublimite_exato_e_um_centavo_acima(
    receita: str, excesso: str, efeito: date | None
) -> None:
    r = apurar(_com_acumulado("3500000.00", receita))
    linha = next(x for x in r.limites if (x.teto, x.mercado) == ("sublimite", "interno"))
    assert (linha.excesso_no_mes, linha.inicio_efeito, linha.vigente) == (d(excesso), efeito, False)
    assert "ICMS" in valores(r.parcelas[0])


def test_impedida_desde_o_mes_seguinte_ao_excesso_de_20_por_cento() -> None:
    r = apurar(_com_acumulado("4320000.01", 1_000))
    assert situacoes(r)["ICMS"] == "fora_do_das"
    icms = next(t for t in r.parcelas[0].tributos if t.tributo == "ICMS")
    assert "recolhido direto ao ente" in icms.fundamento
    assert apurar(_com_acumulado("4320000.00", 1_000)).valor_devido > r.valor_devido  # type: ignore[operator]


@pytest.mark.parametrize(("anterior", "impedida"), [("3600000.00", False), ("3600000.01", True)])
def test_ano_anterior_no_sublimite(anterior: str, impedida: bool) -> None:
    historico = serie("2026-01", [0] * 11 + [anterior, 0])
    r = apurar(apuracao("2026-02", historico, estabelecimento(parcela("revenda", 1_000))))
    assert ("ICMS" not in valores(r.parcelas[0])) is impedida


def test_excesso_na_exportacao_tambem_impede_o_mercado_interno() -> None:
    historico = serie("2026-01", [10_000] * 13, [0] * 12 + ["4320000.01"])
    r = apurar(apuracao("2026-02", historico, estabelecimento(parcela("servico_anexo_iii", 1_000))))
    assert situacoes(r)["ISS"] == "fora_do_das"


@pytest.mark.parametrize(
    ("acumulado", "efeito"),
    [("5760000.00", date(2027, 1, 1)), ("5760000.01", date(2026, 3, 1))],
)
def test_limite_no_mes_do_excesso_ainda_calcula(acumulado: str, efeito: date) -> None:
    r = apurar(_com_acumulado("4000000.00", d(acumulado) - 4_000_000))
    linha = next(x for x in r.limites if (x.teto, x.mercado) == ("limite", "interno"))
    assert (linha.inicio_efeito, linha.excesso_no_mes) == (efeito, d(acumulado) - 4_800_000)


def test_mes_depois_do_excesso_de_20_por_cento_do_limite_nao_tem_das() -> None:
    erro = recusa(_com_acumulado("5760000.01", 1), "SIMPLES_EXCLUIDA_PELO_LIMITE", Excluida)
    assert "2026-02-01" in str(erro)


def test_exportacao_tem_limite_proprio() -> None:
    historico = serie("2026-01", ["4000000.00"] + [0] * 12, ["4000000.00"] + [0] * 12)
    pedido = apuracao("2026-02", historico, estabelecimento(parcela("revenda", 1)))
    assert apurar(pedido).situacao == "calculada"
    alto = serie("2026-01", [0] * 13, ["4800000.01"] + [0] * 12)
    erro = recusa(replace(pedido, historico=alto), "SIMPLES_EXCLUIDA_PELO_LIMITE", Excluida)
    assert "mercado externo" in str(erro)


def test_inicio_de_atividade_acima_de_20_por_cento_do_limite_exclui_desde_a_abertura() -> None:
    """Abertura em 10/11/2026: limite de 800 mil, 960 mil com os 20%."""
    inicio = date(2026, 11, 10)
    pedido = apuracao(
        "2026-12",
        serie("2026-11", [900_000]),
        estabelecimento(parcela("revenda", 60_000)),
        inicio=inicio,
    )
    assert apurar(pedido).situacao == "calculada"
    passou = apuracao(
        "2026-12",
        serie("2026-11", [900_000]),
        estabelecimento(parcela("revenda", "60000.01")),
        inicio=inicio,
    )
    erro = recusa(passou, "SIMPLES_EXCLUIDA_PELO_LIMITE", Excluida)
    assert "2026-11-10" in str(erro)


def test_iss_acima_de_cinco_por_cento_com_iss_retido_mantem_a_redistribuicao() -> None:
    """RBT12 2.100.000: efetiva 15,017%. O excedente do ISS já é dos federais (nota (*) do Anexo III)."""
    historico = serie("2026-10", [175_000] * 22)

    def apura(*quals: Any) -> dict[str, str]:
        pedido = apuracao(
            "2026-11", historico, estabelecimento(parcela("servico_anexo_iii", 100_000, *quals))
        )
        return valores(apurar(pedido).parcelas[0])

    completo = apura()
    assert completo["ISS"] == "5000.00"
    assert completo["CPP"] == "6537.19"
    completo.pop("ISS")
    assert apura(q("ISS", "retencao")) == completo


def test_ipi_e_iss_com_iss_acima_do_teto_falta_a_regra() -> None:
    pedido = apuracao(
        "2026-11",
        serie("2026-10", [175_000] * 22),
        estabelecimento(parcela("ipi_e_iss", 100_000)),
    )
    erro = recusa(pedido, "SIMPLES_ISS_EXCEDENTE_IPI_E_ISS", NaoSuportado)
    assert "redistribuição" in (getattr(erro, "fonte_faltante") or "")  # noqa: B009
    # Com o ISS fora do DAS o excedente do Anexo III continua sem regra de destino no Anexo II.
    for fora in (
        parcela("ipi_e_iss", 100_000, q("ISS", "retencao")),
        parcela("ipi_e_iss", 100_000, q("ISS", "imunidade")),
    ):
        retido = apuracao("2026-11", serie("2026-10", [175_000] * 22), estabelecimento(fora))
        recusa(retido, "SIMPLES_ISS_EXCEDENTE_IPI_E_ISS", NaoSuportado)
    abaixo = apuracao(
        "2026-11",
        serie("2026-10", [150_000] * 22),
        estabelecimento(parcela("ipi_e_iss", 100_000, q("ISS", "retencao"))),
    )
    assert "IPI" in valores(apurar(abaixo).parcelas[0])


def test_sublimite_sem_fonte_no_ano() -> None:
    pedido = apuracao("2023-05", serie("2023-04", [1] * 16), estabelecimento(parcela("revenda", 1)))
    erro = recusa(pedido, "SIMPLES_SUBLIMITE_SEM_FONTE", NaoSuportado)
    assert "2023" in (getattr(erro, "fonte_faltante") or "")  # noqa: B009


def test_sublimites_distintos_por_uf_no_mesmo_mes() -> None:
    """Acre (1,8 milhão) excedido em mais de 20%; São Paulo (3,6 milhões) segue com o ICMS no DAS."""
    r = apurar(
        apuracao(
            "2018-02",
            serie("2018-01", [0] * 12 + ["2160000.01"]),
            estabelecimento(parcela("revenda", 1_000), uf="AC", nome="rio-branco"),
            estabelecimento(parcela("revenda", 1_000)),
        )
    )
    assert ["ICMS" in valores(p) for p in r.parcelas] == [False, True]


# ---------------------------------------------------------------------------------------- regime de caixa


def test_caixa_com_excesso_aplica_a_razao_da_competencia() -> None:
    """Competência de fevereiro 200 mil, metade acima do sublimite; recebidos 50 mil."""
    r = apurar(
        _com_acumulado(
            "3500000.00",
            50_000,
            receita_interna=d("200000.00"),
            regime=RegimeReceita.CAIXA,
            recebida_interna=d("50000.00"),
            recebida_externa=d("0.00"),
        )
    )
    assert "trecho acima_do_sublimite: receita 25000.00" in r.parcelas[0].passos


@pytest.mark.parametrize(
    ("extras", "codigo"),
    [
        ({"recebida_interna": d(1)}, "SIMPLES_RECEBIDA_FORA_DO_CAIXA"),
        ({"recebida_externa": d(0)}, "SIMPLES_RECEBIDA_FORA_DO_CAIXA"),
        ({"regime": RegimeReceita.CAIXA, "recebida_interna": d(1)}, "SIMPLES_CAIXA_SEM_RECEBIDA"),
        ({"regime": RegimeReceita.CAIXA, "recebida_externa": d(1)}, "SIMPLES_CAIXA_SEM_RECEBIDA"),
    ],
)
def test_campos_do_regime_de_caixa(extras: dict[str, Any], codigo: str) -> None:
    recusa(em_2026(parcela("revenda", 1), **extras), codigo)


def test_dezembro_de_2026_no_caixa_pede_o_que_falta_receber() -> None:
    caixa = {
        "regime": RegimeReceita.CAIXA,
        "recebida_interna": d("1.00"),
        "recebida_externa": d("0.00"),
    }
    historico = serie("2026-11", [25_000] * 23)
    local = estabelecimento(parcela("revenda", 1))
    recusa(apuracao("2026-12", historico, local, **caixa), "SIMPLES_CAIXA_A_RECEBER")
    ok = apuracao("2026-12", historico, local, **caixa, a_receber_integrado=True)
    assert apurar(ok).situacao == "calculada"


def test_caixa_acaba_em_2027() -> None:
    pedido = em_2027(
        parcela("revenda", 1),
        regime=RegimeReceita.CAIXA,
        recebida_interna=d("1.00"),
        recebida_externa=d("0.00"),
    )
    recusa(pedido, "SIMPLES_CAIXA_EXTINTO")


# ------------------------------------------------------------------------------------------ valor fixo


def _fixo(mensal_anterior: object, valor: object, **extras: Any) -> Apuracao:
    return apuracao(
        "2026-02",
        serie("2026-01", [mensal_anterior] * 12 + [0]),
        estabelecimento(parcela("revenda", 10_000, q("ICMS", "valor_fixo"))),
        **{"valor_fixo_icms": d(valor), **extras},
    )


def test_valor_fixo_troca_o_percentual_pelo_valor_da_lei_local() -> None:
    r = apurar(_fixo(15_000, "108.00"))
    assert "ICMS" not in valores(r.parcelas[0])
    assert totais(r)["ICMS"] == "108.00"
    assert r.destinos[0].valor == d("108.00")
    # 10.000 x 4% sem os 34% de ICMS = 264,00
    assert r.valor_devido == Decimal("372.00")


def test_valor_fixo_do_iss_vai_para_o_municipio() -> None:
    r = apurar(
        apuracao(
            "2026-02",
            serie("2026-01", [15_000] * 13),
            estabelecimento(
                parcela("servico_anexo_iii", 1_000, q("ISS", "valor_fixo"), subitem_lc116="7.02")
            ),
            valor_fixo_iss=d("162.75"),
        )
    )
    assert (r.destinos[0].municipio, str(r.destinos[0].valor)) == (MUNICIPIOS["SP"], "162.75")


@pytest.mark.parametrize(
    ("pedido", "codigo"),
    [
        (_fixo(15_000, "108.01"), "SIMPLES_VALOR_FIXO_ACIMA_DO_TETO"),
        (_fixo("15000.01", "295.51"), "SIMPLES_VALOR_FIXO_ACIMA_DO_TETO"),
        (_fixo("30000.01", "1.00"), "SIMPLES_VALOR_FIXO_VEDADO"),
        (replace(_fixo(1, "1.00"), valor_fixo_icms=None), "SIMPLES_VALOR_FIXO_INCOMPLETO"),
        (_fixo(1, "1.00", valor_fixo_iss=d(1)), "SIMPLES_VALOR_FIXO_INCOMPLETO"),
    ],
)
def test_valor_fixo_fora_das_condicoes(pedido: Apuracao, codigo: str) -> None:
    recusa(pedido, codigo)


def test_valor_fixo_na_faixa_alta_e_no_ano_corrente() -> None:
    assert totais(apurar(_fixo("15000.01", "295.50")))["ICMS"] == "295.50"
    pedido = _fixo(0, "1.00")
    estourou = serie("2026-01", [0] * 12 + ["360000.01"])
    recusa(replace(pedido, historico=estourou), "SIMPLES_VALOR_FIXO_VEDADO")


def test_valor_fixo_no_ano_de_inicio_ou_com_filial() -> None:
    pedido = _fixo(0, "1.00")
    recem = replace(pedido, inicio_atividade=date(2026, 1, 5), historico=serie("2026-01", [0]))
    recusa(recem, "SIMPLES_VALOR_FIXO_VEDADO")
    filial = replace(
        pedido, estabelecimentos=(*pedido.estabelecimentos, estabelecimento(nome="filial"))
    )
    recusa(filial, "SIMPLES_VALOR_FIXO_VEDADO")


@pytest.mark.parametrize(("receita", "cabe"), [("60000.00", True), ("60000.01", False)])
def test_valor_fixo_com_inicio_no_ano_anterior_proporcionaliza(receita: str, cabe: bool) -> None:
    """Dois meses em 2025: 60 mil / 2 x 12 = 360 mil."""
    pedido = apuracao(
        "2026-01",
        serie("2025-12", [receita, 0]),
        estabelecimento(parcela("revenda", 10, q("ICMS", "valor_fixo"))),
        inicio=date(2025, 11, 1),
        valor_fixo_icms=d("1.00"),
    )
    if cabe:
        assert totais(apurar(pedido))["ICMS"] == "1.00"
    else:
        recusa(pedido, "SIMPLES_VALOR_FIXO_VEDADO")


# ------------------------------------------------------------------------------------------ 2027 em diante


def test_virada_de_vigencia_troca_tributos_e_janela() -> None:
    historico = serie("2027-01", [25_000] * 12 + [99_999])
    fevereiro = apurar(apuracao("2027-02", historico, estabelecimento(parcela("revenda", 100_000))))
    completo = (*historico, *serie("2027-02", [88_888]))
    marco = apurar(apuracao("2027-03", completo, estabelecimento(parcela("revenda", 100_000))))
    assert "Cofins" in totais(fevereiro) and "CBS" not in totais(fevereiro)
    assert "CBS" in totais(marco) and "Cofins" not in totais(marco)
    assert fevereiro.receitas[0].rbt12 == marco.receitas[0].rbt12  # 02/2026 a 01/2027 nos dois
    assert fevereiro.versao_regra != marco.versao_regra
    assert marco.receitas[0].rbaa == sum((m.receita_interna for m in completo[:12]), d(0))


def test_janeiro_de_2028_pede_dezembro_de_2026() -> None:
    pedido = apuracao("2028-01", serie("2027-12", [1] * 12), estabelecimento(parcela("revenda", 1)))
    assert "2026-12" in str(recusa(pedido, "SIMPLES_HISTORICO_INCOMPLETO"))


def test_industria_de_2027_vai_ao_anexo_i_salvo_ipi_mantido() -> None:
    r = apurar(em_2027(parcela("industria", 1), parcela("industria", 1, ipi_mantido=True)))
    assert [p.anexo for p in r.parcelas] == ["I", "II"]


def test_exportacao_de_2027_tira_ibs_e_cbs() -> None:
    r = apurar(em_2027(parcela("revenda", 100_000, exportacao=True)))
    assert list(valores(r.parcelas[0])) == ["IRPJ", "CSLL", "CPP"]


def test_ibs_e_cbs_no_regime_regular_saem_do_das() -> None:
    r = apurar(em_2027(parcela("revenda", 100_000), ibs_cbs_regime_regular=True))
    assert list(valores(r.parcelas[0])) == ["IRPJ", "CSLL", "CPP", "ICMS"]
    cbs = next(t for t in r.parcelas[0].tributos if t.tributo == "CBS")
    assert "art. 13, §9º" in cbs.fundamento
    recusa(em_2026(parcela("revenda", 1), ibs_cbs_regime_regular=True), "SIMPLES_CAMPO_DE_2027")


def test_monofasica_de_ibs_e_cbs_em_2027() -> None:
    r = apurar(em_2027(parcela("revenda", 100_000, q("CBS", "monofasica"), q("IBS", "monofasica"))))
    assert list(valores(r.parcelas[0])) == ["IRPJ", "CSLL", "CPP", "ICMS"]


def test_contratante_publico_so_identifica() -> None:
    um, outro = apurar(
        em_2027(parcela("revenda", 100), parcela("revenda", 100, contratante_publico=True))
    ).parcelas
    assert (um.contratante_publico, outro.contratante_publico) == (False, True)
    assert um.tributos == outro.tributos


def test_2027_acima_do_sublimite_tributa_junto_e_avisa_o_efeito() -> None:
    """LC 123/2006, art. 18, §§17 a 17-C: sem trecho separado, e ICMS, ISS e IBS saem no mês seguinte."""
    historico = serie("2027-03", [10_000] * 14 + ["3500000.00"])
    r = apurar(apuracao("2027-04", historico, estabelecimento(parcela("revenda", 900_000))))
    assert [p for p in r.parcelas[0].passos if p.startswith("trecho")] == [
        "trecho normal: receita 900000.00"
    ]
    linha = next(x for x in r.limites if (x.teto, x.mercado) == ("sublimite", "interno"))
    assert linha.inicio_efeito == date(2027, 5, 1)
    assert r.valor_devido == Decimal("36000.00")  # RBT12 de 03/2026 a 02/2027: 120 mil, 1ª faixa


def test_2027_impedida_tira_tambem_o_ibs() -> None:
    historico = serie("2027-03", [10_000] * 14 + ["4300000.01"])
    r = apurar(apuracao("2027-04", historico, estabelecimento(parcela("revenda", 100))))
    assert list(valores(r.parcelas[0])) == ["IRPJ", "CSLL", "CBS", "CPP"]


def test_2027_na_sexta_faixa_com_o_ano_dentro_do_sublimite() -> None:
    """Janela de junho de 2026 a maio de 2027: 6 x 500 mil + 5 x 350 mil = 4.750.000.

    ICMS pela 5ª faixa: (4.750.000 x 14,3% - 87.300) / 4.750.000 x 33,5% = 4,1748053%."""
    historico = serie("2027-06", [0] * 6 + [500_000] * 6 + [350_000] * 6)
    r = apurar(apuracao("2027-07", historico, estabelecimento(parcela("revenda", 100_000))))
    assert str(r.receitas[0].rbt12) == "4750000.00"
    assert r.parcelas[0].faixa == 6
    assert valores(r.parcelas[0])["ICMS"] == "4174.81"
    assert r.situacao == "calculada"


def test_2027_receita_acima_do_limite_e_tributada_junto() -> None:
    """Art. 24, II: sem trecho próprio; a exclusão vem em 2028 (até 20%)."""
    historico = serie("2027-03", [25_000] * 14 + ["3950000.00"])
    r = apurar(apuracao("2027-04", historico, estabelecimento(parcela("revenda", "800000.01"))))
    linha = next(x for x in r.limites if (x.teto, x.mercado) == ("limite", "interno"))
    assert (linha.excesso_no_mes, linha.inicio_efeito) == (d("0.01"), date(2028, 1, 1))
    assert sum(passo.startswith("trecho") for passo in r.parcelas[0].passos) == 1
    assert str(r.valor_devido) == "42560.00"  # 800.000,01 x 5,32%


def test_cesta_basica_de_2027_so_alcanca_o_icms() -> None:
    isenta = apurar(em_2027(parcela("revenda", 1_000, q("ICMS", "isencao_cesta_basica"))))
    assert list(valores(isenta.parcelas[0])) == ["IRPJ", "CSLL", "CBS", "CPP", "IBS"]
    recusa(
        em_2027(parcela("revenda", 1, q("CBS", "isencao_cesta_basica"))),
        "SIMPLES_QUALIFICACAO_INCOMPATIVEL",
    )


def test_ipi_e_iss_de_2027_a_2032_e_fim_em_2033() -> None:
    """Anexo II de 2027 (5,82%) sem 32% de ICMS, mais o ISS do Anexo III: 8,08% x 32%."""
    r = apurar(em_2027(parcela("ipi_e_iss", 100_000)))
    v = valores(r.parcelas[0])
    assert list(v) == ["IRPJ", "CSLL", "CBS", "CPP", "IPI", "IBS", "ISS"]
    assert (v["ISS"], v["IPI"]) == ("2585.60", "436.50")
    for ano, acaba in ((2032, False), (2033, True)):
        pedido = apuracao(
            f"{ano}-02", serie(f"{ano}-01", [25_000] * 13), estabelecimento(parcela("ipi_e_iss", 1))
        )
        if acaba:
            recusa(pedido, "SIMPLES_ATIVIDADE_EXTINTA")
        else:
            assert "ISS" in valores(apurar(pedido).parcelas[0])


@pytest.mark.parametrize(
    ("atividade", "anexo", "sem"),
    [("bens_sem_icms", "I", "ICMS"), ("servico_sem_iss", "III", "ISS")],
)
def test_operacao_so_com_ibs_e_cbs(atividade: str, anexo: str, sem: str) -> None:
    """LC 227/2026, art. 169: Anexo I sem o ICMS e Anexo III sem o ISS."""
    r = apurar(em_2027(parcela(atividade, 1_000)))
    assert r.parcelas[0].anexo == anexo
    assert sem not in {t.tributo for t in r.parcelas[0].tributos}
    assert {"IBS", "CBS"} <= set(valores(r.parcelas[0]))
    recusa(em_2026(parcela(atividade, 1)), "SIMPLES_CAMPO_DE_2027")


def test_bens_sem_icms_com_ipi_mantido_vai_ao_anexo_ii() -> None:
    r = apurar(em_2027(parcela("bens_sem_icms", 1_000, ipi_mantido=True)))
    assert r.parcelas[0].anexo == "II"
    assert "ICMS" not in valores(r.parcelas[0])


def test_exportacao_de_servico_que_um_tributo_nao_reconhece() -> None:
    """Art. 25, §4º-B: conta como exportação no limite, e o ISS segue devido."""
    r = apurar(
        em_2027(parcela("servico_anexo_iii", 1_000, exportacao=True, exportacao_exceto=("ISS",)))
    )
    assert list(valores(r.parcelas[0])) == ["IRPJ", "CSLL", "CPP", "ISS"]
    assert (r.receitas[0].rba, r.receitas[1].rba) == (d(75_000), d(1_000))


@pytest.mark.parametrize(
    "ruim",
    [
        parcela("servico_anexo_iii", 1, exportacao_exceto=("ISS",)),
        parcela("revenda", 1, exportacao=True, exportacao_exceto=("ICMS",)),
        parcela("servico_anexo_iii", 1, exportacao=True, exportacao_exceto=("CPP",)),
    ],
)
def test_exportacao_exceto_fora_da_regra(ruim: ParcelaReceita) -> None:
    recusa(em_2027(ruim), "SIMPLES_EXPORTACAO_EXCETO_INVALIDO")
    recusa(em_2026(replace(ruim, exportacao=True)), "SIMPLES_CAMPO_DE_2027")


def test_tributo_abaixo_de_um_centavo_no_mes_vale_um_centavo() -> None:
    """Art. 45-A, §2º, de 2027: IBS de 0,17% x 5,32% = 0,0000904 da receita; 50,00 dão 0,0045."""
    um, dois = parcela("revenda", "20.00"), parcela("revenda", "30.00")
    r = apurar(em_2027(um, dois))
    assert [valores(p)["IBS"] for p in r.parcelas] == ["0.00", "0.01"]
    assert totais(r)["IBS"] == "0.01"
    assert sum((p.valor for p in r.parcelas if p.valor is not None), d(0)) == r.valor_devido
    assert "vale 0.01 (art. 45-A, §2º)" in r.parcelas[1].passos[-1]
    # uma parcela que já deu centavo basta: o mês não arredondou a zero
    grande = apurar(em_2027(um, parcela("revenda", 1_000)))
    assert [valores(p)["IBS"] for p in grande.parcelas] == ["0.00", "0.09"]
    # sem receita não há montante, e até 2026 a regra não existe
    assert totais(apurar(em_2027(parcela("revenda", 0))))["IBS"] == "0.00"
    antes = apurar(em_2026(parcela("revenda", "0.01")))
    assert antes.valor_devido == d("0.00")


def test_fator_r_nos_dois_primeiros_meses_de_2027_e_028_sem_folha() -> None:
    inicio = date(2027, 3, 4)
    for competencia, historico in (("2027-03", ()), ("2027-04", serie("2027-03", [100]))):
        r = apurar(
            apuracao(
                competencia,
                historico,
                estabelecimento(parcela("servico_fator_r", 100)),
                inicio=inicio,
            )
        )
        assert (r.situacao, r.parcelas[0].anexo, r.valor_devido) == ("calculada", "III", d("6.00"))
    terceiro = apuracao(
        "2027-05",
        serie("2027-04", [100, 100], folhas=[28, 0]),
        estabelecimento(parcela("servico_fator_r", 100)),
        inicio=inicio,
    )
    assert apurar(terceiro).parcelas[0].anexo == "III"  # só março conta: 28 / 100
    sem_folha = replace(terceiro, historico=serie("2027-04", [100, 100]))
    assert apurar(sem_folha).pendencias[0].codigo == "SIMPLES_FOLHA_AUSENTE"


def test_2033_sem_icms_e_iss() -> None:
    r = apurar(
        apuracao(
            "2033-02",
            serie("2033-01", [25_000] * 13),
            estabelecimento(parcela("transporte_intermunicipal", 100_000), parcela("revenda", 1)),
        )
    )
    assert list(valores(r.parcelas[0])) == ["IRPJ", "CSLL", "CBS", "CPP", "IBS"]
    assert r.destinos == ()


# -------------------------------------------------------------------------------------------- memória


@pytest.mark.parametrize(("ano", "fora"), [(2019, True), (2020, False)])
def test_roraima_deixou_o_sublimite_facultativo_em_2020(ano: int, fora: bool) -> None:
    """Anexo XII: 2.160.000,01 em janeiro impede Roraima em 2019 (1,8 milhão) e não em 2020 (3,6 milhões)."""
    r = apurar(
        apuracao(
            f"{ano}-02",
            serie(f"{ano}-01", [10_000] * 12 + ["2160000.01"]),
            estabelecimento(parcela("revenda", 1_000), uf="RR"),
        )
    )
    assert ("ICMS" not in valores(r.parcelas[0])) is fora
    assert any("resolucao-cgsn-140-XII" in fonte.arquivo for fonte in r.fontes)


def test_2025_calcula_com_o_sublimite_da_noticia_oficial() -> None:
    historico = serie("2025-01", [10_000] * 12 + ["3500000.00"])
    r = apurar(apuracao("2025-02", historico, estabelecimento(parcela("revenda", "100000.01"))))
    linha = next(x for x in r.limites if (x.teto, x.mercado) == ("sublimite", "interno"))
    assert (linha.valor_teto, linha.excesso_no_mes) == (d("3600000.00"), d("0.01"))
    assert any("noticia-sublimite-2025" in fonte.arquivo for fonte in r.fontes)


def test_fontes_da_memoria_por_vigencia() -> None:
    def arquivos(pedido: Apuracao) -> str:
        return " ".join(fonte.arquivo for fonte in apurar(pedido).fontes)

    assert "noticia-sublimite-2026" in arquivos(em_2026())
    assert "cgsn-190" in arquivos(em_2027()) and "lcp227" in arquivos(em_2027())
    assert "cgsn-196" in arquivos(em_2027()) and "noticia" not in arquivos(em_2027())
    antigo = apuracao("2018-01", serie("2017-12", [0] * 12), estabelecimento())
    assert "noticia" not in arquivos(antigo)


# ----------------------------------------------------------------------------------------- propriedade

_VENDA = st.sampled_from(["revenda", "industria"])
_SERVICO = st.sampled_from(
    [
        "servico_anexo_iii",
        "servico_anexo_iv",
        "servico_fator_r",
        "locacao_bens_moveis",
        "comunicacao",
    ]
)
_CENTAVOS = st.integers(min_value=0, max_value=60_000_000)


@st.composite
def _parcelas(draw: st.DrawFn) -> ParcelaReceita:
    receita = Decimal(draw(_CENTAVOS)) / 100
    exportacao = draw(st.booleans())
    if draw(st.booleans()):
        quals = (
            ()
            if exportacao
            else draw(
                st.sampled_from(
                    [(), (q("ICMS", "substituicao_tributaria"),), (q("ICMS", "reducao", "33.33"),)]
                )
            )
        )
        return parcela(draw(_VENDA), receita, *quals, exportacao=exportacao)
    return parcela(draw(_SERVICO), receita, exportacao=exportacao)


@given(
    parcelas=st.lists(_parcelas(), min_size=1, max_size=5),
    mensal=st.integers(min_value=0, max_value=35_000_000),
    externa=st.integers(min_value=0, max_value=35_000_000),
    quando=st.sampled_from(
        ["2026-02", "2026-11", "2018-07", "2027-02", "2027-03", "2029-11", "2033-02"]
    ),
    uf=st.sampled_from(["SP", "AC"]),
)
def test_propriedade_somas_fecham_e_nada_e_negativo(
    parcelas: list[ParcelaReceita], mensal: int, externa: int, quando: str, uf: str
) -> None:
    ano, mes = map(int, quando.split("-"))
    quantos = 12 + mes - 1
    ultimo = f"{ano}-{mes - 1:02d}"
    historico = serie(
        ultimo,
        [Decimal(mensal) / 100] * quantos,
        [Decimal(externa) / 100] * quantos,
        [1_000] * quantos,
    )
    pedido = apuracao(quando, historico, estabelecimento(*parcelas, uf=uf))
    try:
        r = apurar(pedido)
    except Excluida:
        # só quando o ano anterior ou o corrente passou mesmo do limite
        maior = max(mensal, externa) * max(12, mes - 1)
        assert maior > 480_000_000
        return
    receita = sum((p.receita for p in parcelas), d(0))
    assert sum(r.receita_por_estabelecimento.values()) == receita
    assert r.valor_devido is not None and r.valor_suspenso == 0
    linhas = [t for p in r.parcelas for t in p.tributos if t.valor is not None]
    assert all(t.valor >= 0 for t in linhas if t.valor is not None)
    assert sum((t.valor for t in linhas if t.valor is not None), d(0)) == r.valor_devido
    assert sum((t.devido for t in r.total_por_tributo), d(0)) == r.valor_devido
    assert sum((p.valor for p in r.parcelas if p.valor is not None), d(0)) == r.valor_devido
    locais = sum((t.devido for t in r.total_por_tributo if t.tributo in ("ICMS", "ISS")), d(0))
    assert sum((x.valor for x in r.destinos), d(0)) == locais
    assert r.valor_devido <= receita * 33 / 100 + len(linhas)
    assert {p.atividade for p in r.parcelas} <= set(AtividadeSimples)
    assert apurar(pedido) == r  # mesma entrada, mesmo resultado
