"""Serviços que o MDF-e (modelo 58) não tem mais, ou não tem desde 2012, conferidos nos arquivos oficiais.

A matriz marca três células do MDF-e como `NOT_APPLICABLE`. Cada uma cita a fonte, e este teste lê a própria
fonte (bytes versionados em `sources/oficiais/`, com o SHA-256 de `sources/manifest.yaml`) em vez de confiar na
citação:

| Capacidade | Fonte oficial | O que diz |
|---|---|---|
| autorização assíncrona | NT MDF-e 2024.001 v1.02, "Desativação do Serviço Assíncrono" (p. 5); MOC 3.00b §3.1 | `MDFeRecepcao` desativado em 30/06/2024; o MOC só documenta a recepção síncrona |
| consulta de recibo | idem (`MDFeRetornoRecepcao`) | o recibo era do lote assíncrono, desativado junto |
| inutilização | Ajuste SINIEF 21/2010, cláusula décima quarta; MOC 3.00b §3.1 | o pedido de inutilização é a "Redação original, efeitos até 30.11.12"; desde 01.12.12 a cláusula trata do encerramento, e o MOC não lista o serviço |

A página oficial de serviços da SVRS (autorizadora de todas as UFs) confirma: não lista `MDFeRecepcao`,
`MDFeRetRecepcao` nem inutilização. O pacote de schemas 3.00b ainda traz `enviMDFe`/`consReciMDFe` (o
leiaute do serviço desligado continua no pacote), mas nenhum `inutMDFe`.
"""

from __future__ import annotations

import hashlib
import html
import re
import zipfile
from functools import cache
from pathlib import Path

import pytest
from pypdf import PdfReader
from scripts import matriz

RAIZ = Path(__file__).resolve().parent.parent
OFICIAIS = RAIZ / "sources/oficiais"
MOC = (
    OFICIAIS
    / "insumos-2026-12-03/mdfe/manuais/MDFe-MOC-MDF-e-Viso-Geral-Verso-3.0b-Agosto-2022.pdf"
)
NT_2024_001 = (
    OFICIAIS / "insumos-2026-12-03/mdfe/notas-tecnicas/MDF-e-NT-MDF-e-NT-2024-001-v1.02.pdf"
)
AJUSTE_21_2010 = OFICIAIS / "insumos-2026-12-03/legislacao/ajuste-sinief-21-2010-MDFe.htm"
PL_300B = OFICIAIS / "insumos-2026-12-03/mdfe/esquemas/PL-MDFe-300b-NT012025-1.04.zip"
SERVICOS_SVRS = OFICIAIS / "svrs-mdfe-2026-12-10/mdfe-servicos.html"
EVIDENCIA = "tests/test_mdfe_nao_aplicavel.py"

NAO_APLICAVEIS = ("autorização assíncrona", "consulta de recibo", "inutilização")


def _sha256_do_manifesto(arquivo: Path) -> str:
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


@cache
def _texto_html(arquivo: Path) -> str:
    bruto = re.sub(r"<[^>]+>", " ", arquivo.read_text(encoding="utf-8"))
    return " ".join(html.unescape(bruto).split())


@pytest.mark.parametrize(
    "arquivo",
    [MOC, NT_2024_001, AJUSTE_21_2010, PL_300B, SERVICOS_SVRS],
    ids=["moc", "nt-2024-001", "ajuste-21-2010", "pl-300b", "servicos-svrs"],
)
def test_bytes_oficiais_sao_os_do_manifesto(arquivo: Path) -> None:
    bruto = arquivo.read_bytes()
    # HTML é texto no `.gitattributes` (`text=auto`): o checkout no Windows troca LF por CRLF. O manifesto
    # registra os bytes do repositório, então o CRLF do checkout volta a LF antes do hash.
    candidatos = {hashlib.sha256(bruto).hexdigest()}
    if arquivo.suffix in (".htm", ".html"):
        candidatos.add(hashlib.sha256(bruto.replace(b"\r\n", b"\n")).hexdigest())
    assert _sha256_do_manifesto(arquivo) in candidatos


def test_moc_lista_os_servicos_sem_assincrono_nem_inutilizacao() -> None:
    pagina = _paginas(MOC)[13]  # §3.1 Modelo Conceitual, p. 14
    inicio = pagina.index("3.1 Modelo Conceitual")
    lista = pagina[inicio : pagina.index("Para cada serviço oferecido", inicio)]
    assert "a) Recepção de MDFe (Modelo 58) \N{EN DASH} Modelo síncrono" in lista
    assert "e) Consulta MDFe não encerrados" in lista
    assert "f)" not in lista, "a lista termina no item e)"
    assert "nutiliza" not in lista and "ecibo" not in lista and "ssíncron" not in lista
    assert "para fins de documentação deste Manual somente os serviços síncronos" in pagina


def test_moc_processa_tudo_de_forma_sincrona() -> None:
    assert (
        "A forma de processamento das solicitações de serviços no MDFe será síncrona"
        in _paginas(MOC)[20]  # §3.3 Modelo Operacional, p. 21
    )


def test_nt_2024_001_desativa_lote_assincrono_e_consulta_do_recibo() -> None:
    pagina = _paginas(NT_2024_001)[4]
    assert "Desativação do Serviço Assíncrono" in pagina
    assert (
        "Data de Desativação dos Serviços MDFeRecepcao e MDFeRetornoRecepcao: 30/06/2024" in pagina
    )


def test_ajuste_sinief_21_2010_trocou_a_inutilizacao_pelo_encerramento() -> None:
    texto = _texto_html(AJUSTE_21_2010)
    original = (
        "Redação original, efeitos até 30.11.12. Cláusula décima quarta O emitente deverá solicitar, "
        "mediante Pedido de Inutilização de Número do MDF-e"
    )
    assert original in texto
    vigente = (
        "Nova redação dada ao caput da cláusula décima quarta pelo Ajuste SINIEF 17/20, efeitos a partir "
        "de 03.08.2020. Cláusula décima quarta O encerramento é o ato que estabelece o fim da vigência do MDF-e"
    )
    assert vigente in texto
    # A inutilização só aparece na redação original revogada, nunca em texto vigente.
    assert texto.find("nutiliza") >= texto.index(original)


def test_pagina_de_servicos_da_svrs_nao_tem_os_servicos_desligados() -> None:
    texto = _texto_html(SERVICOS_SVRS)
    servicos = set(re.findall(r"\b(MDFe[A-Za-z]+) 3\.00|\b(MDFe[A-Za-z]+) 1\.00", texto))
    nomes = {nome for par in servicos for nome in par if nome}
    assert {"MDFeRecepcaoSinc", "MDFeConsulta", "MDFeRecepcaoEvento"} <= nomes
    assert "MDFeRecepcao" not in nomes and "MDFeRetRecepcao" not in nomes
    assert not [nome for nome in nomes if "nutiliza" in nome.lower()]


def test_pacote_300b_nao_tem_schema_de_inutilizacao() -> None:
    nomes = [Path(nome).name for nome in zipfile.ZipFile(PL_300B).namelist()]
    assert "mdfe_v3.00.xsd" in nomes
    assert not [nome for nome in nomes if nome.lower().startswith("inut")]
    assert not list((RAIZ / "src/notasbr/schemas/mdfe-3.00").glob("inut*"))


def test_api_nao_expoe_operacao_inexistente_para_o_mdfe() -> None:
    from app.main import criar_app

    rotas = [c for c in criar_app().openapi()["paths"] if "/mdfe" in c]
    assert rotas, "o MDF-e tem rotas"
    assert not [c for c in rotas if re.search(r"inutiliz|recibo|lote", c)]


@pytest.mark.parametrize("capacidade", NAO_APLICAVEIS)
def test_matriz_marca_nao_aplicavel_com_fonte_e_esta_evidencia(capacidade: str) -> None:
    celula = next(
        c for c in matriz.CELULAS if c.documento == "MDF-e (58)" and c.capacidade == capacidade
    )
    assert celula.implementacao is matriz.Implementacao.NOT_APPLICABLE
    assert celula.evidencia == EVIDENCIA
    assert celula.fonte
