"""Capacidades que o leiaute 4.00 não tem para o CT-e OS (modelo 67), conferidas nos arquivos oficiais.

A matriz marca quatro células do CT-e OS como `NOT_APPLICABLE`. Cada uma cita a fonte, e este teste lê a
própria fonte (bytes versionados em `sources/oficiais/`, com o SHA-256 de `sources/manifest.yaml`) em vez de
confiar na citação:

| Capacidade | Fonte oficial | O que diz |
|---|---|---|
| autorização assíncrona | MOC CT-e 4.00, Visão Geral, p. 7 (histórico 4.00a) e §3.3 | "Eliminação do Serviço de Autorização Assíncrono"; o processamento "será síncrona" |
| consulta de recibo | idem, e o PL 4.00 sem `consReciCTe`/`retConsReciCTe` | o recibo só existia no modelo assíncrono eliminado |
| inutilização | MOC 4.00 p. 7 e NT 2023.001 v1.03 §2; PL 4.00 sem `inutCTe` | "Eliminação do serviço de Inutilização"; "O Webservice de Inutilização deixa de existir" |
| manifestação do destinatário | MOC 4.00 §3.7.1 (relação dos tipos de evento) | para o modelo 67 não há evento de manifestação; o tomador tem só a prestação em desacordo |

O escopo do MOC e da NT inclui o modelo 67: o MOC é das "empresas emissoras do ... CTe / CTe OS" (item 1) e a
NT ajusta "as regras de validação do CTe, CTeOS e GTVe" (item 1).
"""

from __future__ import annotations

import hashlib
import re
import zipfile
from functools import cache
from pathlib import Path

import pytest
from pypdf import PdfReader
from scripts import matriz

RAIZ = Path(__file__).resolve().parent.parent
MOC = (
    RAIZ
    / "sources/oficiais/insumos-2026-12-03/cte/manuais/CTe-MOC-CT-e-Viso-Geral-Verso-4.0-fevereiro-2023.pdf"
)
NT_2023_001 = (
    RAIZ / "sources/oficiais/insumos-2026-12-06/cte/notas-tecnicas/CT-e-NT-2023.001-v1.03.pdf"
)
PL_400 = (
    RAIZ
    / "sources/oficiais/insumos-2026-12-06/cte/esquemas/PL_CTe_400_NT2026.001_v1.01_corrigido.zip"
)
SCHEMAS = RAIZ / "src/notasbr/schemas/cte-4.00"
EVIDENCIA = "tests/test_cteos_nao_aplicavel.py"

#: Capacidades do CT-e OS que a matriz declara inexistentes no leiaute 4.00.
NAO_APLICAVEIS = (
    "autorização assíncrona",
    "consulta de recibo",
    "inutilização",
    "manifestação do destinatário",
)


def _sha256_do_manifesto(arquivo: Path) -> str:
    """SHA-256 registrado em `sources/manifest.yaml` para o arquivo (a primeira entrada que o cita)."""
    relativo = arquivo.relative_to(RAIZ).as_posix()
    texto = (RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8")
    achado = re.search(
        rf"arquivo: {re.escape(relativo)}\n(?:\s+\w+: .*\n)*?\s+sha256: (\w+)", texto
    )
    assert achado is not None, f"{relativo} não está no manifesto de fontes"
    return achado.group(1)


@cache
def _paginas(arquivo: Path) -> tuple[str, ...]:
    """Texto de cada página, com os espaços colapsados (a extração quebra linha no meio da frase)."""
    return tuple(" ".join((p.extract_text() or "").split()) for p in PdfReader(arquivo).pages)


@pytest.mark.parametrize(
    "arquivo", [MOC, NT_2023_001, PL_400], ids=["moc", "nt-2023-001", "pl-400"]
)
def test_bytes_oficiais_sao_os_do_manifesto(arquivo: Path) -> None:
    assert hashlib.sha256(arquivo.read_bytes()).hexdigest() == _sha256_do_manifesto(arquivo)


def test_moc_vale_para_o_cte_os() -> None:
    assert "CTe / CTe OS" in _paginas(MOC)[6]  # item 1, p. 7


def test_moc_elimina_autorizacao_assincrona_e_inutilizacao() -> None:
    historico = _paginas(MOC)[6]  # "Histórico de Alterações / Cronograma", versão 4.00a
    assert "Eliminação do Serviço de Autorização Assíncrono" in historico
    assert "Eliminação do serviço de Inutilização" in historico


def test_moc_processa_tudo_de_forma_sincrona() -> None:
    assert (
        "A forma de processamento das solicitações de serviços no CTe será síncrona"
        in _paginas(MOC)[19]  # §3.3 Modelo Operacional, p. 20
    )


def test_nt_2023_001_desativa_a_inutilizacao_do_cte_os() -> None:
    texto = " ".join(_paginas(NT_2023_001))
    assert "CTe, CTeOS e GTVe" in texto
    assert "O Webservice de Inutilização deixa de existir" in texto


def _eventos_do_modelo_67() -> set[str]:
    """Códigos da relação de tipos de evento (MOC §3.7.1, p. 27 e 28) cuja coluna de modelo cita 67."""
    tabela = " ".join(_paginas(MOC)[26:28])
    return {
        codigo
        for codigo, modelos in re.findall(r"\b(\d{6}) ((?:\d{2}(?:, | e )?)+)", tabela)
        if "67" in re.findall(r"\d{2}", modelos)
    }


def test_relacao_de_eventos_do_modelo_67_nao_tem_manifestacao() -> None:
    eventos = _eventos_do_modelo_67()
    # Os do emitente que este motor registra estão lá (CC-e e cancelamento)...
    assert {"110110", "110111"} <= eventos
    # ...o tomador só tem a prestação em desacordo e o seu cancelamento...
    assert {"610110", "610111"} <= eventos
    # ...e nenhum é manifestação do destinatário (a família 2102xx é da NF-e).
    assert not {codigo for codigo in eventos if codigo.startswith("2102")}
    assert eventos == {
        "110110",
        "110111",
        "110170",
        "240130",
        "240131",
        "240140",
        "240170",
        "610110",
        "610111",
    }


@pytest.mark.parametrize("prefixo", ["inutCTe", "consReciCTe", "retConsReciCTe", "enviCTe"])
def test_pacote_400_nao_tem_schema_do_servico_eliminado(prefixo: str) -> None:
    nomes = [Path(nome).name for nome in zipfile.ZipFile(PL_400).namelist()]
    assert "cteOS_v4.00.xsd" in nomes  # o pacote é o do CT-e OS
    assert not [nome for nome in nomes if nome.startswith(prefixo)]
    assert not list(SCHEMAS.glob(f"{prefixo}*"))


def test_api_nao_expoe_operacao_inexistente_para_o_cte_os() -> None:
    from app.main import criar_app

    rotas = [c for c in criar_app().openapi()["paths"] if c.startswith("/v1/transportes/cte-os")]
    assert rotas, "o CT-e OS tem rotas"
    assert not [c for c in rotas if re.search(r"inutiliz|recibo|manifest|lote", c)]


@pytest.mark.parametrize("capacidade", NAO_APLICAVEIS)
def test_matriz_marca_nao_aplicavel_com_fonte_e_esta_evidencia(capacidade: str) -> None:
    celula = next(c for c in matriz._CELULAS_CTE_OS if c.capacidade == capacidade)
    assert celula.implementacao is matriz.Implementacao.NOT_APPLICABLE
    assert celula.evidencia == EVIDENCIA
    assert "MOC CT-e 4.00" in celula.fonte
