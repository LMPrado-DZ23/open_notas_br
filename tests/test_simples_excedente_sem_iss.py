"""ISS acima do teto quando o ISS não é pago no DAS: calculado pela leitura do texto, sempre com aviso.

A Res. CGSN 140/2018 transfere a diferença do teto aos federais (art. 21, III, a) e, na retenção, desconsidera "o
percentual do ISS" (art. 25, §9º, II). Nenhuma fonte versionada mostra as duas juntas. O motor segue o texto, avisa no
resultado e a matriz guarda a pendência (ADR 0044, decisão 3).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from app.tributario.simples_apuracao import ResultadoApuracao, apurar
from app.tributario.simples_previa import calcular_previa
from app.tributario.simples_regras import AVISO_EXCEDENTE_SEM_ISS
from scripts import matriz

from tests.simples_comum import apuracao, estabelecimento, parcela, q, serie, totais


def _mes(
    atividade: str, *quals: Any, pa: str = "2026-01", mensal: int = 300_000, **extras: Any
) -> ResultadoApuracao:
    """Receita do mês de 100.000; com 300.000 por mês, RBT12 de 3.600.000 (5ª faixa, ISS de 5,86585%)."""
    ano = int(pa[:4])
    historico = serie(f"{ano - 1}-12", [mensal] * 12)
    return apurar(
        apuracao(pa, historico, estabelecimento(parcela(atividade, 100_000, *quals, **extras)))
    )


def test_iss_retido_o_excedente_fica_nos_federais_e_o_resultado_avisa() -> None:
    """RBT12 3.600.000: efetiva 17,51%, ISS no teto de 5%. Federais = (17,51% - 5%) = 12,51% de 100.000, com ou
    sem a retenção; sem o excedente seriam 11,64415%, 865,85 a menos."""
    com_iss, retido = _mes("servico_anexo_iii"), _mes("servico_anexo_iii", q("ISS", "retencao"))
    esperado = totais(com_iss)
    assert esperado.pop("ISS") == "5000.00"
    assert totais(retido) == esperado
    # 12.510,00 exatos; cada tributo arredondado ao centavo soma 12.510,01 (ADR 0044, decisão 1).
    assert retido.valor_devido == Decimal("12510.01")
    assert com_iss.avisos == ()
    assert retido.avisos == (f"matriz, servico_anexo_iii: {AVISO_EXCEDENTE_SEM_ISS}",)


@pytest.mark.parametrize(
    ("atividade", "extras"),
    [
        ("locacao_bens_moveis", {}),
        ("transporte_intermunicipal", {}),
        ("servico_anexo_iii", {"exportacao": True}),
    ],
)
def test_as_outras_formas_de_iss_fora_do_das_tambem_avisam(
    atividade: str, extras: dict[str, Any]
) -> None:
    if extras:  # a exportação tem RBT12 própria: o histórico é de receita externa
        historico = serie("2025-12", [0] * 12, [300_000] * 12)
        resultado = apurar(
            apuracao("2026-01", historico, estabelecimento(parcela(atividade, 100_000, **extras)))
        )
    else:
        resultado = _mes(atividade)
    assert [aviso.split(": ", 1)[1] for aviso in resultado.avisos] == [AVISO_EXCEDENTE_SEM_ISS]


@pytest.mark.parametrize("mensal", [150_000, 25_000])
def test_abaixo_do_teto_nao_ha_aviso(mensal: int) -> None:
    assert _mes("servico_anexo_iii", q("ISS", "retencao"), mensal=mensal).avisos == ()


def test_previa_avisa_so_quando_o_sublimite_tira_o_iss() -> None:
    comum = {
        "anexo": "III",
        "competencia": "2026-11",
        "rbt12": "3000000.00",
        "receita_mes": "100000.00",
    }
    impedida = calcular_previa(
        **comum, receita_acumulada_ano="4500000.00", sublimite_estadual="3600000"
    )
    assert "ISS" not in {parte.tributo for parte in impedida.partilha}
    assert impedida.avisos == (AVISO_EXCEDENTE_SEM_ISS,)
    assert calcular_previa(**comum).avisos == ()
    # Impedida sem excedente (ISS abaixo do teto): nada a avisar.
    sem_excedente = calcular_previa(
        **{**comum, "rbt12": "1000000.00"},
        receita_acumulada_ano="4500000.00",
        sublimite_estadual="3600000",
    )
    assert sem_excedente.avisos == ()


async def test_rota_da_previa_devolve_os_avisos(cliente, tenant_pronto) -> None:
    pedido = {
        "anexo": "III",
        "competencia": "2026-11",
        "rbt12": "3000000.00",
        "receita_mes": "100000.00",
        "receita_acumulada_ano": "4500000.00",
        "sublimite_estadual": "3600000",
    }
    resposta = await cliente.post(
        "/v1/tributario/simples/previa", json=pedido, headers=tenant_pronto["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["avisos"] == [AVISO_EXCEDENTE_SEM_ISS]


def test_a_pendencia_esta_nomeada_na_matriz_e_nao_conta_como_concluida() -> None:
    celulas = [
        c
        for c in matriz.CELULAS
        if c.capacidade.endswith("ISS acima do teto com o ISS fora do DAS")
    ]
    assert len(celulas) == 2
    for celula in celulas:
        assert celula.validacao is matriz.Validacao.TESTED_LOCAL
        assert celula.dependencia is matriz.Dependencia.FONTE_OFICIAL_INDISPONIVEL
        assert "PENDENTE de confirmação com o PGDAS-D" in celula.nota


def test_ipi_e_iss_tem_prazo_no_escopo_da_matriz() -> None:
    vigencias = {
        c.escopo.vigencia: c.implementacao
        for c in matriz.CELULAS
        if c.capacidade == "regra do Simples: IPI e ISS simultâneos"
    }
    assert vigencias == {
        "até 12/2026": matriz.Implementacao.IMPLEMENTED,
        "de 01/2027 a 12/2032": matriz.Implementacao.IMPLEMENTED,
        "de 01/2033 em diante": matriz.Implementacao.NOT_APPLICABLE,
    }


# ------------------------------------------------------------------------------------ memória que se refaz


@pytest.mark.parametrize(
    "pedido",
    [
        {"rbt12": "300000.00", "receita_mes": "99999999.99", "substituicao_tributaria": True},
        {"rbt12": "207000.00", "receita_mes": "115.00"},
        {"rbt12": "4000000.00", "receita_mes": "10000.00", "sublimite_excedido": False},
    ],
)
def test_passo_5_mostra_uma_conta_que_fecha(pedido: dict[str, Any]) -> None:
    """Antes: "IRPJ = 3511200.00 x 8.3333 / 100 = 292600", e a conta dava 292.598,83."""
    import re
    from fractions import Fraction

    previa = calcular_previa(anexo="I", competencia="2026-11", **pedido)
    linhas = [passo for passo in previa.passos if passo.startswith("5.")]
    assert len(linhas) == len(previa.partilha)
    soma = Fraction(0)
    for linha, parte in zip(linhas, previa.partilha, strict=True):
        conta = re.fullmatch(
            r"5\.\d+\. \S+ = ([\d.]+) x ([\d.]+) ?/ ?(\d+)(?: \([\d.]+% com 4 casas\))? = ([\d.]+) -> .*",
            linha,
        )
        assert conta is not None, linha
        exato = Fraction(conta[1]) * Fraction(conta[2]) / Fraction(conta[3])
        assert abs(exato - Fraction(conta[4])) < Fraction(1, 10**15), linha
        assert Fraction(conta[4]) == Fraction(parte.valor_exato)
        soma += Fraction(conta[2]) / Fraction(conta[3])
    assert soma == 1


def test_aliquota_aplicada_exata_e_de_conferencia_e_o_valor_e_o_do_motor() -> None:
    """RBT12 207.000, receita 115,00: a conta exata dá 5,095 -> 5,10; com os 28 algarismos do campo daria 5,09."""
    from fractions import Fraction

    from app.main import criar_app
    from app.tributario.simples import arredondar_centavo

    previa = calcular_previa(
        anexo="I", competencia="2026-11", rbt12="207000.00", receita_mes="115.00"
    )
    assert previa.valor_devido == Decimal("5.10")
    assert arredondar_centavo(115 * Fraction(previa.aliquota_aplicada_exata) / 100) == Decimal(
        "5.09"
    )
    quarto = next(passo for passo in previa.passos if passo.startswith("4. "))
    assert "usada na conta; o decimal tem 28 algarismos" in quarto
    campos = criar_app().openapi()["components"]["schemas"]["PreviaSimplesOut"]["properties"]
    descricao = campos["aliquota_aplicada_exata"]["description"]
    assert "sem arredondamento" not in descricao
    assert "28 algarismos" in descricao and "valor_devido" in descricao
