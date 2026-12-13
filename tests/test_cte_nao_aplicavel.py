"""Capacidades que o leiaute 4.00 não tem para o CT-e (modelo 57), conferidas no arquivo oficial.

A matriz marca "autorização assíncrona" e "consulta de recibo" do CT-e 57 como `NOT_APPLICABLE`. A fonte é a
mesma já usada para o CT-e OS (`tests/test_cteos_nao_aplicavel.py`), e este teste lê os próprios bytes
oficiais (`sources/oficiais/`, com o SHA-256 de `sources/manifest.yaml`) em vez de confiar na citação:

| Capacidade | Fonte oficial | O que diz |
|---|---|---|
| autorização assíncrona | MOC CT-e 4.00, Visão Geral, p. 7 (histórico 4.00a), §3.3 e §4.2 | "Eliminação do Serviço de Autorização Assíncrono"; o processamento "será síncrona"; a recepção do modelo 57 é o `CTeRecepcaoSincV4`, "Processo: síncrono" |
| consulta de recibo | idem, e o PL 4.00 sem `consReciCTe`/`retConsReciCTe` | o recibo só existia no modelo assíncrono eliminado |

O MOC é do CT-e: o §4.2 é o "Serviço de Recepção de CTe de Transporte de Carga (modelo 57)".
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

import pytest
from scripts import matriz

from tests.test_cteos_nao_aplicavel import MOC, PL_400, SCHEMAS, _paginas

EVIDENCIA = "tests/test_cte_nao_aplicavel.py"
NAO_APLICAVEIS = ("autorização assíncrona", "consulta de recibo")


def test_moc_elimina_a_autorizacao_assincrona() -> None:
    historico = _paginas(MOC)[6]  # "Histórico de Alterações / Cronograma", versão 4.00a, p. 7
    assert "Eliminação do Serviço de Autorização Assíncrono" in historico


def test_moc_processa_tudo_de_forma_sincrona() -> None:
    assert (
        "A forma de processamento das solicitações de serviços no CTe será síncrona"
        in _paginas(MOC)[19]  # §3.3 Modelo Operacional, p. 20
    )


def test_recepcao_do_modelo_57_e_sincrona() -> None:
    pagina = _paginas(MOC)[35]  # §4.2, p. 36
    assert "Serviço de Recepção de CTe de Transporte de Carga (modelo 57)" in pagina
    assert re.search(r"Processo: síncrono\. Nome Serviço: CTeRecepcaoSincV4", pagina)


@pytest.mark.parametrize("prefixo", ["consReciCTe", "retConsReciCTe", "enviCTe"])
def test_pacote_400_nao_tem_schema_do_lote_nem_do_recibo(prefixo: str) -> None:
    nomes = [Path(nome).name for nome in zipfile.ZipFile(PL_400).namelist()]
    assert "cte_v4.00.xsd" in nomes  # o pacote traz o CT-e 57
    assert not [nome for nome in nomes if nome.startswith(prefixo)]
    assert not list(SCHEMAS.glob(f"{prefixo}*"))


def test_api_nao_expoe_lote_nem_recibo_para_o_cte() -> None:
    from app.main import criar_app

    rotas = [c for c in criar_app().openapi()["paths"] if c.startswith("/v1/transportes/cte/")]
    assert rotas, "o CT-e tem rotas"
    assert not [c for c in rotas if re.search(r"recibo|lote|assincron", c)]


@pytest.mark.parametrize("capacidade", NAO_APLICAVEIS)
def test_matriz_marca_nao_aplicavel_com_fonte_e_esta_evidencia(capacidade: str) -> None:
    celula = next(c for c in matriz._CELULAS_CTE if c.capacidade == capacidade)
    assert celula.implementacao is matriz.Implementacao.NOT_APPLICABLE
    assert celula.evidencia == EVIDENCIA
    assert "MOC CT-e 4.00" in celula.fonte
    assert "§4.2" in celula.fonte
