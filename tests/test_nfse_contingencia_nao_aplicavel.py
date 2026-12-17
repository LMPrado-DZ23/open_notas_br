"""Contingência na NFS-e nacional: o padrão não define modalidade de emissão em contingência.

A matriz marca "NFS-e nacional x contingência" como `NOT_APPLICABLE`. A fonte é o próprio leiaute oficial
(pacotes XSD 1.01 e 1.02, bytes do manifesto), lido aqui em vez de confiar na citação:

- `TSTipoEmissao` (tipo de emissão da NFS-e) só tem `1` ("Emissão normal no modelo da NFS-e Nacional") e `2`
  ("Emissão original em leiaute próprio do município com transcrição"). Não há valor de contingência, ao
  contrário do `tpEmis` da NF-e, do CT-e e do MDF-e;
- a DPS (`TCInfDPS`, o que o contribuinte envia) não tem `tpEmis`, `dhCont` nem `xJust`: não há como declarar
  uma emissão em contingência;
- a FAQ oficial (v1.5, 18.5), para a falha de transmissão, manda "simplesmente tente uma nova transmissão" —
  não há documento emitido fora do ar para transmitir depois.

As outras menções a "contingência" na FAQ (prazo de início da obrigatoriedade da NFS-e Via, 24.5; emissão por
decisão administrativa, 31.x) são regras de negócio, não modalidade técnica de emissão.
"""

from __future__ import annotations

import hashlib
import html
import re
import zipfile
from pathlib import Path

import pytest
from lxml import etree
from scripts import matriz

RAIZ = Path(__file__).resolve().parent.parent
XSD_102 = RAIZ / "sources/oficiais/nfse-nacional-v102-2026-12-14/esquemas-xsd-v1.02-20261208.zip"
XSD_101 = RAIZ / "sources/oficiais/esquemas-xsd-v1.01-20260209.zip"
FAQ = RAIZ / "sources/oficiais/faq-nfse-v1.5-20261123.html"
XS = "{http://www.w3.org/2001/XMLSchema}"
PARSER = etree.XMLParser(resolve_entities=False, no_network=True)
PACOTES = ((XSD_102, "1.02/"), (XSD_101, "Schemas/1.01/"))


def _sha256_do_manifesto(arquivo: Path) -> str:
    relativo = arquivo.relative_to(RAIZ).as_posix()
    texto = (RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8")
    achado = re.search(
        rf"arquivo: {re.escape(relativo)}\n(?:\s+\w+: .*\n)*?\s+sha256: (\w+)", texto
    )
    assert achado is not None, f"{relativo} não está no manifesto de fontes"
    return achado.group(1)


@pytest.mark.parametrize("arquivo", [XSD_102, XSD_101, FAQ], ids=["xsd-102", "xsd-101", "faq"])
def test_bytes_oficiais_sao_os_do_manifesto(arquivo: Path) -> None:
    bruto = arquivo.read_bytes()
    # HTML é `text=auto` no `.gitattributes`: o checkout no Windows troca LF por CRLF.
    candidatos = {hashlib.sha256(bruto).hexdigest()}
    if arquivo.suffix == ".html":
        candidatos.add(hashlib.sha256(bruto.replace(b"\r\n", b"\n")).hexdigest())
    assert _sha256_do_manifesto(arquivo) in candidatos


def _schema(pacote: Path, prefixo: str, nome: str) -> etree._Element:
    with zipfile.ZipFile(pacote) as arquivo:
        (caminho,) = [n for n in arquivo.namelist() if n.startswith(prefixo) and nome in n]
        return etree.fromstring(arquivo.read(caminho), PARSER)


@pytest.mark.parametrize(("pacote", "prefixo"), PACOTES, ids=["1.02", "1.01"])
def test_tipo_de_emissao_da_nfse_nao_tem_contingencia(pacote: Path, prefixo: str) -> None:
    simples = _schema(pacote, prefixo, "tiposSimples")
    tipo = simples.find(f"{XS}simpleType[@name='TSTipoEmissao']")
    assert tipo is not None
    assert [e.get("value") for e in tipo.iter(f"{XS}enumeration")] == ["1", "2"]
    documentacao = " ".join(tipo.findtext(f"{XS}annotation/{XS}documentation", "").split())
    assert "1 - Emissão normal no modelo da NFS-e Nacional" in documentacao
    assert "2 - Emissão original em leiaute próprio do município com transcrição" in documentacao
    assert "onting" not in documentacao


@pytest.mark.parametrize(("pacote", "prefixo"), PACOTES, ids=["1.02", "1.01"])
def test_dps_nao_tem_campo_de_contingencia(pacote: Path, prefixo: str) -> None:
    complexos = _schema(pacote, prefixo, "tiposComplexos")
    inf_dps = complexos.find(f"{XS}complexType[@name='TCInfDPS']")
    assert inf_dps is not None
    campos = {e.get("name") for e in inf_dps.iter(f"{XS}element")}
    assert {"tpAmb", "dhEmi", "nDPS"} <= campos, "é mesmo o infDPS"
    assert not campos & {"tpEmis", "dhCont", "xJust"}


def test_faq_manda_retransmitir_na_falha_de_transmissao() -> None:
    texto = " ".join(
        html.unescape(re.sub(r"<[^>]+>", " ", FAQ.read_text(encoding="utf-8"))).split()
    )
    inicio = texto.index("18.5. O que acontece com o número da nota se a transmissão falhar")
    resposta = texto[inicio : texto.index("18.6.", inicio)]
    assert "simplesmente tente uma nova transmissão" in resposta


def test_api_nao_expoe_contingencia_para_a_nfse() -> None:
    from app.main import criar_app

    rotas = list(criar_app().openapi()["paths"])
    assert not [c for c in rotas if "conting" in c and "nfse" in c]


def test_matriz_marca_nao_aplicavel_com_fonte_e_esta_evidencia() -> None:
    celula = next(
        c
        for c in matriz.CELULAS
        if c.documento == "NFS-e nacional" and c.capacidade == "contingência"
    )
    assert celula.implementacao is matriz.Implementacao.NOT_APPLICABLE
    assert celula.evidencia == "tests/test_nfse_contingencia_nao_aplicavel.py"
    assert "TSTipoEmissao" in celula.fonte
