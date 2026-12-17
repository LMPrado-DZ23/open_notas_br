"""Fontes da DC-e conferidas pelos bytes (ADR 0030): sha256 do manifesto, pacote de XSD vigente, página de serviços,
textos fixos do Anexo I e as datas da NT 2024.001 que o motor usa. Nada é conferido contra texto escrito no teste
quando a fonte pode ser lida.
"""

from __future__ import annotations

import hashlib
import re
import zipfile
from pathlib import Path

import pytest
import yaml
from app.core import servicos_soap
from app.dce import gerador, pedido, servicos, xsd
from app.dce.pedido import VIGENCIA_MEI
from lxml import etree
from pypdf import PdfReader
from scripts import extrair_servicos_dce
from scripts.extrair_servicos_svrs import ErroExtracao

RAIZ = Path(__file__).resolve().parents[1]
INSUMO = RAIZ / "sources/oficiais/insumos-2026-12-03/dce"
PACOTE = INSUMO / "esquemas/PL-DCe-v1.00a-NT2024.001v1.00.zip"
PACOTE_ORIGINAL = INSUMO / "esquemas/PL-DCe-v1.00a.zip"
ANEXO_I = INSUMO / "manuais/Manual-DC-e-Anexo-I-Leiaute-DC-e-e-Regras-de-Validao.pdf"
NT = INSUMO / "notas-tecnicas/NT2024.001-v1.40-Alterao-de-Leiaute-e-Correes.pdf"
PASTA = RAIZ / "src/notasbr/schemas/dce-1.00"
XS = "{http://www.w3.org/2001/XMLSchema}"


def _texto_pdf(arquivo: Path) -> str:
    return " ".join(" ".join(p.extract_text() or "" for p in PdfReader(str(arquivo)).pages).split())


@pytest.fixture(scope="module")
def manifesto() -> dict:
    return yaml.safe_load((RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8"))


def test_toda_fonte_da_dce_confere_com_o_sha256_do_manifesto(manifesto: dict) -> None:
    da_dce = [
        fonte
        for fonte in manifesto["fontes"]
        if "/dce/" in fonte.get("arquivo", "") or "dce-servicos" in fonte.get("arquivo", "")
    ]
    assert len(da_dce) == 9
    for fonte in da_dce:
        assert hashlib.sha256((RAIZ / fonte["arquivo"]).read_bytes()).hexdigest() == fonte["sha256"]


def test_pasta_vendorizada_e_o_pacote_da_nt_byte_a_byte() -> None:
    with zipfile.ZipFile(PACOTE) as pacote:
        por_nome: dict[str, set[bytes]] = {}
        for nome in pacote.namelist():
            if nome.endswith(".xsd"):
                por_nome.setdefault(Path(nome).name, set()).add(pacote.read(nome))
        copiados = {arquivo.name: arquivo.read_bytes() for arquivo in PASTA.glob("*.xsd")}
        assert len(copiados) == 17
        for nome, conteudo in copiados.items():
            assert conteudo in por_nome[nome], nome
        # O único nome com duas versões no pacote é o dceTiposBasico; vale o da pasta dce/.
        assert {n for n, v in por_nome.items() if len(v) > 1} == {"dceTiposBasico_v1.00.xsd"}
        assert copiados["dceTiposBasico_v1.00.xsd"] == pacote.read(
            "xsd/pl100/dce/dceTiposBasico_v1.00.xsd"
        )
        consulta = [n for n in pacote.namelist() if n.startswith("xsd/pl100/consulta/")]
        incluidos = {
            inclusao.get("schemaLocation")
            for nome in consulta
            if nome.endswith(".xsd")
            for inclusao in etree.fromstring(pacote.read(nome)).iter(f"{XS}include")
        }
        assert "dceTiposBasico_v1.00.xsd" not in incluidos, "o da consulta é órfão (ORIGEM.md)"


def _tipo(arquivo: bytes, caminho: str) -> etree._Element:
    raiz = etree.fromstring(arquivo)
    achado = raiz.find(caminho)
    assert achado is not None
    return achado


def test_pacote_vigente_tem_ect_e_tp_emis_2_e_o_original_nao() -> None:
    with zipfile.ZipFile(PACOTE_ORIGINAL) as original:
        antigo = original.read("xsd/pl100/dce/dceTiposBasico_v1.00.xsd")
    vigente = (PASTA / "dceTiposBasico_v1.00.xsd").read_bytes()
    assert b'name="ECT"' in vigente and b'name="ECT"' not in antigo
    assert b"[0-4]{1}" in vigente and b"[0-2]{1}" in antigo
    tipos = etree.fromstring((PASTA / "dceTiposBasico_v1.00.xsd").read_bytes())
    tp_emis = tipos.find(f"{XS}simpleType[@name='TtpEmis']")
    assert [e.get("value") for e in tp_emis.iter(f"{XS}enumeration")] == ["1", "2"]
    geral = etree.fromstring((PASTA / "tiposGeralDCe_v1.00.xsd").read_bytes())
    modelo = geral.find(f"{XS}simpleType[@name='TModDCe']")
    assert [e.get("value") for e in modelo.iter(f"{XS}enumeration")] == ["99"]
    prot = geral.find(f"{XS}simpleType[@name='TProt']")
    assert prot.find(f".//{XS}pattern").get("value") == "[0-9]{16}"


def test_xsd_exige_infsolicdce_e_o_anexo_o_reserva_ao_fisco() -> None:
    """Conflito registrado no ADR 0030, item 4.1: os dois lados lidos da fonte."""
    tipos = etree.fromstring((PASTA / "dceTiposBasico_v1.00.xsd").read_bytes())
    grupo = tipos.find(f".//{XS}element[@name='infSolicDCe']")
    assert grupo is not None and grupo.get("minOccurs") is None
    assert "ZB01-10" in _texto_pdf(ANEXO_I)


def test_textos_fixos_da_declaracao_sao_os_do_anexo_i() -> None:
    texto = _texto_pdf(ANEXO_I)
    for fixo in (gerador.X_OBS1, gerador.X_OBS2):
        # O PDF quebra a célula em linhas; o texto corrido normalizado contém o literal inteiro.
        assert re.sub(r"\s+", " ", fixo) in texto


def test_vigencia_da_excecao_do_mei_e_a_do_cronograma_da_nt() -> None:
    texto = _texto_pdf(NT)
    assert "Alteração da regra C02-30 06/01/2027 27/01/2027" in texto
    assert {tp: data.strftime("%d/%m/%Y") for tp, data in VIGENCIA_MEI.items()} == {
        "2": "06/01/2027",
        "1": "27/01/2027",
    }
    assert "R$ 100.000.000,00" in texto and pedido.LIMITE_CENTAVOS == 100_000_000_00


def test_servicos_extraidos_conferem_com_a_pagina() -> None:
    assert extrair_servicos_dce.main(["--check"]) == 0
    assert servicos.url(servicos.AUTORIZACAO, tp_amb="2") == (
        "https://homologacao.dce.fazenda.pr.gov.br/dce/DCeAutorizacao"
    )
    assert servicos.url(servicos.EVENTO, tp_amb="1") == (
        "https://dce.fazenda.pr.gov.br/dce/DCeRecepcaoEvento"
    )
    assert (
        servicos.url_qrcode("1")
        == servicos.url_chave("2")
        == "https://www.fazenda.pr.gov.br/dce/qrcode"
    )
    assert servicos.autorizador() == "Ambiente Nacional da DCe"


@pytest.mark.parametrize(
    ("troca", "mensagem"),
    [
        (("Ambiente Nacional da DCe - Produ", "Outro Ambiente - Produ"), "caption"),
        (("DCeConsulta?wsdl", "DCeConsulta"), "sufixo"),
        (("dce/DCeConsulta?wsdl", "dce/DCeStatusServico?wsdl"), "outro serviço"),
        (("<td>1.00 </td>", "<td>4.00 </td>"), "versão"),
        (("https://dce.fazenda.pr.gov.br/dce/DCeConsulta", "http://x/DCeConsulta"), "URL inválida"),
        (("<td>QRCode </td>", "<td>DCeAutorizacao </td>"), "repetido"),
    ],
)
def test_extracao_aborta_em_pagina_fora_do_formato(troca: tuple[str, str], mensagem: str) -> None:
    dados = (RAIZ / extrair_servicos_dce.ARQUIVO).read_bytes().decode("utf-8")
    assert troca[0] in dados
    with pytest.raises(ErroExtracao, match=mensagem):
        extrair_servicos_dce.extrair_de_bytes(dados.replace(troca[0], troca[1], 1).encode())


def test_registro_soap_cita_o_manual_e_o_xsd_da_dce() -> None:
    dce = [s for s in servicos_soap.SERVICOS if s.documento == "DC-e"]
    assert [s.servico_ws for s in dce] == [
        "DCeAutorizacao",
        "DCeConsulta",
        "DCeStatusServico",
        "DCeRecepcaoEvento",
    ]
    for servico in dce:
        assert servico.elemento_dados == "dceDadosMsg" and not servico.compactado
        assert servico.fonte_envelope.arquivo.endswith("Manual-DC-e-Viso-Geral.pdf")
        raiz_retorno = etree.QName(servico.retorno_fiscal).localname
        esquema = PASTA / f"{raiz_retorno}_v1.00.xsd"
        assert (
            etree.fromstring(esquema.read_bytes()).find(f"{XS}element[@name='{raiz_retorno}']")
            is not None
        )
    assert "dceDadosMsg" in _texto_pdf(INSUMO / "manuais/Manual-DC-e-Viso-Geral.pdf")


def test_caminho_do_erro_de_xsd_sem_elemento() -> None:
    raiz = etree.fromstring(b"<a><b/></a>")
    assert xsd._caminho(raiz, None) == "?"
    assert xsd._caminho(raiz, "/*/*[9]") == "/*/*[9]"
    assert xsd._caminho(raiz, "/*/*[1]") == "/a/b"
