"""Golden do DACTE de cada modal não rodoviário, montado pelo gerador de produção (`cte_dacte`).

O texto do PDF é comparado com `tests/fixtures/golden/dacte_<modal>.txt`; além do golden, os dados próprios de
cada modal (Anexo I, itens 3.2 a 3.6) são conferidos por frase, para que um golden regenerado às cegas não
esconda um campo que deixou de sair.
"""

from __future__ import annotations

import pytest
from app.danfe import gerar

from tests.golden_documentos import cte_dacte
from tests.golden_pdf import colapsar, conferir_golden, texto_normalizado
from tests.test_cte_modais import AEREO, AQUAVIARIO, DUTOVIARIO, FERROVIARIO, MULTIMODAL

CASOS = {
    "aereo": ("02", "aereo", AEREO, "MODAL AÉREO", "INFORMAÇÕES ESPECÍFICAS DO MODAL AÉREO"),
    "aquaviario": (
        "03",
        "aquaviario",
        AQUAVIARIO,
        "MODAL AQUAVIÁRIO",
        "INFORMAÇÕES ESPECÍFICAS DO MODAL AQUAVIÁRIO",
    ),
    "ferroviario": (
        "04",
        "ferroviario",
        FERROVIARIO,
        "MODAL FERROVIÁRIO",
        "INFORMAÇÕES ESPECÍFICAS DO MODAL FERROVIÁRIO",
    ),
    "dutoviario": (
        "05",
        "dutoviario",
        DUTOVIARIO,
        "MODAL DUTOVIÁRIO",
        "INFORMAÇÕES ESPECÍFICAS DO MODAL DUTOVIÁRIO",
    ),
    "multimodal": (
        "06",
        "multimodal",
        MULTIMODAL,
        "MODAL MULTIMODAL",
        "INFORMAÇÕES ESPECÍFICAS DO MODAL MULTIMODAL",
    ),
}
FRASES = {
    "aereo": [
        "MINUTA 123456789",
        "DATA PREVISTA DA ENTREGA 01/12/2026",
        "CLASSE DA TARIFA G-Tarifa Geral",
        "VALOR DA TARIFA 12,50",
        "ONU 1203 volumes 2",
    ],
    "aquaviario": [
        "NAVIO NAVIO TESTE",
        "DIREÇÃO N-Norte",
        "AFRMM 10,00",
        "BALSAS BALSA 1, BALSA 2",
        "TIPO DE NAVEGAÇÃO 1-Cabotagem",
    ],
    "ferroviario": [
        "TIPO DE TRÁFEGO 1-Mútuo",
        "FLUXO FERROVIÁRIO FLX1",
        "RESPONSÁVEL PELO FATURAMENTO 1-Ferrovia de origem",
        "FERROVIAS ENVOLVIDAS FERROVIA B CNPJ 11444777000161",
    ],
    "dutoviario": [
        "INÍCIO DA PRESTAÇÃO 01/11/2026",
        "FIM DA PRESTAÇÃO 30/11/2026",
        "CONTRATO CT-2026",
    ],
    "multimodal": [
        "COTM",
        "COTM123",
        "NEGOCIÁVEL 1-Negociável",
        "SEGURADORA SEGURADORA TESTE",
        "APÓLICE AP1",
    ],
}


def _pdf(nome: str) -> bytes:
    codigo, campo, corpo, _cabecalho, _titulo = CASOS[nome]
    xml = cte_dacte(pedido_extra={"modal": codigo, "rntrc": None, campo: corpo})
    return gerar("cte", xml, formato="dacte")


@pytest.mark.parametrize("nome", sorted(CASOS))
def test_golden_do_dacte_do_modal(nome: str) -> None:
    conferir_golden(f"dacte_{nome}", _pdf(nome))


@pytest.mark.parametrize("nome", sorted(CASOS))
def test_dacte_traz_o_cabecalho_o_titulo_e_os_dados_do_modal(nome: str) -> None:
    _codigo, _campo, _corpo, cabecalho, titulo = CASOS[nome]
    texto = colapsar(texto_normalizado(_pdf(nome)))

    assert cabecalho in texto
    assert titulo in texto
    for frase in FRASES[nome]:
        assert frase in texto, frase
    # Modal não rodoviário não imprime RNTRC.
    assert "RNTRC" not in texto
