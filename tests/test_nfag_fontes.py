"""Fontes oficiais da NFAg: bytes com o sha256 do manifesto, XSD sem alteração de bytes (PL NT2026.004 RTC 1.02), as
frases dos MOC e das NT que sustentam as células `NOT_APPLICABLE` e as decisões da ADR 0035, e a página de serviços.

Lê os bytes versionados (a citação na matriz não basta): se o arquivo mudar ou a frase não estiver lá, o teste reprova.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from functools import cache
from io import BytesIO
from pathlib import Path

import pytest
import yaml
from pypdf import PdfReader
from scripts import extrair_servicos_svrs as svrs

RAIZ = Path(__file__).resolve().parent.parent
PASTAS = (
    RAIZ / "sources" / "oficiais" / "nfag-nfgas-nts-2026-12-15",
    RAIZ / "sources" / "oficiais" / "nfag-nfgas-servicos-2026-12-15",
)
SCHEMAS = RAIZ / "src" / "notasbr" / "schemas" / "nfag-1.00"
MOC = RAIZ / "sources/oficiais/insumos-2026-12-03/nfag/manuais/MOC-da-NFAg-Viso-Geral-v.1.00l.pdf"
NT_VINCULACAO = PASTAS[0] / "NFAg_Nota_Tecnica_2026_001_RTC_VinculacaoPgto_v1.01.pdf"


@cache
def _manifesto() -> dict:
    return yaml.safe_load((RAIZ / "sources" / "manifest.yaml").read_text(encoding="utf-8"))


@cache
def _texto_pdf(caminho: Path) -> str:
    leitor = PdfReader(BytesIO(caminho.read_bytes()))
    return " ".join(" ".join((pagina.extract_text() or "").split()) for pagina in leitor.pages)


@pytest.mark.parametrize("pasta", PASTAS, ids=lambda p: p.name)
def test_cada_arquivo_da_pasta_tem_entrada_com_o_sha256_dos_bytes(pasta: Path) -> None:
    entradas = {
        f["arquivo"]: f for f in _manifesto()["fontes"] if pasta.name in f.get("arquivo", "")
    }

    assert sorted(Path(a).name for a in entradas) == sorted(p.name for p in pasta.iterdir())
    for relativo, entrada in entradas.items():
        dados = (RAIZ / relativo).read_bytes()
        assert len(dados) == entrada["bytes"], relativo
        assert hashlib.sha256(dados).hexdigest() == entrada["sha256"], relativo


def test_xsd_versionados_sao_os_bytes_do_pacote_1_02() -> None:
    with zipfile.ZipFile(PASTAS[0] / "PL_NFAg_NT2026.004-RTC_1.02.zip") as pacote:
        do_pacote = {Path(n).name: pacote.read(n) for n in pacote.namelist() if n.endswith(".xsd")}

    versionados = {p.name: p.read_bytes() for p in SCHEMAS.glob("*.xsd")}
    assert versionados == do_pacote and len(versionados) == 20


def test_eventos_de_vinculacao_sao_os_mesmos_bytes_no_pacote_da_nt_2026_001() -> None:
    with zipfile.ZipFile(
        PASTAS[0] / "PL_NFAg_1.00e_NT2026.001-RTC_VincPgto_1.01_Corr.zip"
    ) as pacote:
        vinc = {
            Path(n).name: pacote.read(n)
            for n in pacote.namelist()
            if Path(n).name.startswith(("evVincPgto", "evCancVincPgto"))
        }

    assert sorted(vinc) == ["evCancVincPgto_v1.00.xsd", "evVincPgto_v1.00.xsd"]
    for nome, dados in vinc.items():
        assert (SCHEMAS / nome).read_bytes() == dados


@pytest.mark.parametrize(
    "frase",
    [
        # §3.1: os quatro serviços — sem inutilização, sem lote e sem distribuição DF-e.
        "a) Recepção de NFAg (Modelo 75) \u2013 Modelo síncrono (uma nota); b) Consulta da Situação Atual da NFAg; "
        "c) Consulta do status do serviço. d) Registro de Eventos",
        # §3.6.1: do emitente só o cancelamento.
        "Emitente 110111 Cancelamento 1-Empresa Emitente 1=via WS Evento Sim *** Evento: Fisco Emitente",
        "deverá ser compactada no padrão GZip",
        # §2.1.1 e §2.1.4: o ambiente nacional (ADR 0035, UF -> SVRS).
        "uso pelo ambiente nacional da NFAg",
        "ambientes alternativos de autorização do Ambiente Nacional",
        # §7.6: cClass de dedução.
        "Códigos que iniciarem pelo dígito 5 devem deduzir do valor total da nota",
        # §11.1: off-line.
        "da NFAg (tpEmis = 2) não é necessária a adoção de série específica",
    ],
)
def test_frases_do_moc_que_a_matriz_cita(frase: str) -> None:
    assert frase in _texto_pdf(MOC)


def test_nt_2026_001_eventos_e_cronograma() -> None:
    texto = _texto_pdf(NT_VINCULACAO)

    assert "Código do Tipo de Evento: 110300" in texto
    assert "Código do Tipo de Evento: 110301" in texto
    assert "06 abril 2026 04 maio 2026" in texto


def test_servicos_extraidos_e_svrs_para_as_27_ufs() -> None:
    assert svrs.main(["--documento", "nfag", "--check"]) == 0
    entrada = next(f for f in _manifesto()["fontes"] if f["id"] == "F-SVRS-NFAG-SERVICOS")
    assert entrada["sha256"] == svrs.NFAG.sha256
    dado = json.loads(svrs.NFAG.destino_servicos.read_text(encoding="utf-8"))
    assert sorted(dado["autorizadores"]) == ["SVRS"] and dado["uf_autorizador"] == {}
    assert len(dado["uf_autorizador_fora_da_pagina"]["ufs"]) == 27
    assert "ADR 0035" in dado["uf_autorizador_fora_da_pagina"]["fonte"]
    linhas = json.loads(svrs.NFAG.destino_endpoints.read_text(encoding="utf-8"))
    assert len(linhas) == 27 * 2 * 4 and {linha["modelo"] for linha in linhas} == {"75"}


def test_linhas_extraidas_passam_no_importador_do_catalogo() -> None:
    from app.catalogo import validar_lote

    validas, erros = validar_lote(
        json.loads(svrs.NFAG.destino_endpoints.read_text(encoding="utf-8"))
    )

    assert erros == [] and len(validas) == 216


def test_pesquisa_registrada_do_wsdl() -> None:
    procurados = " ".join(item["procurado"] for item in _manifesto()["nao_encontrado"])
    assert "WSDL dos serviços da NFAg e da NFGás" in procurados
