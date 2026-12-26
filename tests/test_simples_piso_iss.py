"""Piso de 2% do ISS na redução concedida pelo Município: limita a redução, nunca aumenta o imposto.

Res. CGSN 140/2018, art. 31, parágrafo único (segmento #1892361 da versão vigente versionada; a 190 e a 196/2026 não o
alteram): "Quanto ao ISS, os benefícios de que tratam os incisos I e II do caput não poderão resultar em percentual
menor do que 2% (dois por cento), exceto para os serviços a que se referem os subitens 7.02, 7.05 e 16.01".

O piso é limite do benefício. De 2029 em diante as tabelas já dão ISS abaixo de 2% sem redução nenhuma (o IBS entra
na partilha); ali qualquer redução resultaria abaixo do piso, e o benefício não se aplica: fica o percentual da
tabela, nunca 2%. A conta é `max(pedido, min(sem redução, 2%))` (ADR 0044).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from app.tributario.simples_apuracao import ResultadoApuracao, apurar

from tests.simples_comum import apuracao, d, estabelecimento, parcela, q, serie, valores


def _mes(
    pa: str,
    atividade: str,
    *reducao: object,
    mensal: int = 25_000,
    inicio: date | None = None,
    **extras: object,
) -> ResultadoApuracao:
    ano, mes = map(int, pa.split("-"))
    anterior = f"{ano - (mes == 1)}-{(mes - 2) % 12 + 1:02d}"
    quals = tuple(q("ISS", "reducao", r) for r in reducao)
    folhas = [mensal // 10] * 25 if atividade == "servico_fator_r" else []
    historico = serie(anterior, [0] if inicio else [mensal] * 25, folhas=[] if inicio else folhas)
    pedido = apuracao(
        pa,
        historico,
        estabelecimento(parcela(atividade, 10_000, *quals, **extras)),
        **({"inicio": inicio} if inicio else {}),
    )
    return apurar(pedido)


def test_caso_do_codex_reducao_em_2029_nao_aumenta_o_iss() -> None:
    """Anexo III, início em 01/2029, R$ 10.000 em 02/2029: o ISS da tabela já é 1,809%, abaixo do piso. Sem
    redução, ISS 180,90 e total 600,00. Com redução de 1% (ou de 60%) o piso impede o benefício: fica 180,90, e não
    sobe a 200,00."""
    sem = _mes("2029-02", "servico_anexo_iii", inicio=date(2029, 1, 1))
    assert (valores(sem.parcelas[0])["ISS"], sem.valor_devido) == ("180.90", d("600.00"))
    for reducao in (1, 60):
        com = _mes("2029-02", "servico_anexo_iii", reducao, inicio=date(2029, 1, 1))
        assert valores(com.parcelas[0])["ISS"] == "180.90", reducao
        assert com.valor_devido == d("600.00"), reducao


def test_caso_classico_a_reducao_para_no_piso() -> None:
    """Anexo III, 11/2026, RBT12 300.000 (2ª faixa): efetiva 8,08%, ISS 32% = 2,5856%. Redução de 50% daria 1,2928%:
    para em 2%, ISS 200,00. Redução de 10% dá 2,32704%, acima do piso: ISS 232,70."""
    sem = _mes("2026-11", "servico_anexo_iii")
    assert valores(sem.parcelas[0])["ISS"] == "258.56"
    assert valores(_mes("2026-11", "servico_anexo_iii", 50).parcelas[0])["ISS"] == "200.00"
    assert valores(_mes("2026-11", "servico_anexo_iii", 10).parcelas[0])["ISS"] == "232.70"


def test_subitem_sem_piso_reduz_abaixo_de_dois() -> None:
    """Subitens 7.02, 7.05 e 16.01: sem piso, a redução vale inteira (2,5856% x 50% = 1,2928%)."""
    com = _mes("2026-11", "servico_anexo_iii", 50, subitem_lc116="7.02")
    assert valores(com.parcelas[0])["ISS"] == "129.28"


@pytest.mark.parametrize(
    "pa", ["2026-11", "2027-02", "2027-03", "2028-07", "2029-02", "2031-06", "2032-12"]
)
@pytest.mark.parametrize("atividade", ["servico_anexo_iii", "servico_anexo_iv", "servico_fator_r"])
@pytest.mark.parametrize("mensal", [5_000, 25_000, 100_000, 150_000])
def test_reducao_nunca_aumenta_o_valor_devido(pa: str, atividade: str, mensal: int) -> None:
    sem = _mes(pa, atividade, mensal=mensal)
    iss_sem = d(valores(sem.parcelas[0])["ISS"])
    assert sem.valor_devido is not None
    for reducao in ("0.01", "1", "10", "25", "50", "60"):
        com = _mes(pa, atividade, reducao, mensal=mensal)
        assert com.valor_devido is not None
        assert com.valor_devido <= sem.valor_devido, (pa, atividade, mensal, reducao)
        iss_com = d(valores(com.parcelas[0])["ISS"])
        assert iss_com <= iss_sem, (pa, atividade, mensal, reducao)
        # o piso: se o ISS sem redução estava em 2% ou acima, a redução não o leva abaixo de 2%
        if iss_sem >= Decimal("200.00"):
            assert iss_com >= Decimal("200.00"), (pa, atividade, mensal, reducao)
        else:
            assert iss_com == iss_sem, (pa, atividade, mensal, reducao)


def test_de_2033_em_diante_nao_ha_iss_para_reduzir() -> None:
    """Em 2033 o ISS sai da partilha (só IBS): a redução do ISS é qualificação incompatível, recusada com motivo."""
    from app.tributario.simples import SimplesInvalido

    with pytest.raises(SimplesInvalido) as erro:
        _mes("2033-03", "servico_anexo_iii", 10)
    assert erro.value.codigo == "SIMPLES_QUALIFICACAO_INCOMPATIVEL"


def test_o_piso_e_so_do_iss_a_reducao_do_icms_vale_inteira() -> None:
    """Revenda, 11/2026, RBT12 300.000: efetiva 5,32%, ICMS 34% = 1,8088%. Redução de 50% do ICMS: 0,9044%, ICMS
    90,44 em 10.000. O parágrafo único do art. 31 fala só do ISS."""
    historico = serie("2026-10", [25_000] * 25)
    sem = apurar(apuracao("2026-11", historico, estabelecimento(parcela("revenda", 10_000))))
    com = apurar(
        apuracao(
            "2026-11",
            historico,
            estabelecimento(parcela("revenda", 10_000, q("ICMS", "reducao", 50))),
        )
    )
    assert valores(sem.parcelas[0])["ICMS"] == "180.88"
    assert valores(com.parcelas[0])["ICMS"] == "90.44"
