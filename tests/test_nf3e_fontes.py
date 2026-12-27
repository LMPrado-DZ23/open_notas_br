"""Fontes oficiais da NF3e conferidas pelos bytes, não pela citação.

- cada arquivo de `sources/oficiais/nf3e-2026-12-13/` tem o sha256 registrado em `sources/manifest.yaml`;
- os XSD versionados em `src/notasbr/schemas/nf3e-1.00/` são, byte a byte, os do pacote oficial da NT 2026.004
  v1.02; o pacote v1.01 do dono difere só nos dois arquivos que o `ORIGEM.md` diz;
- `data/endpoints_nf3e_oficial.json` e o mapa de QR Code do gerador saem da página Serviços do Portal NF3e;
- as capacidades que a matriz declara `NOT_APPLICABLE` para a NF3e estão ausentes ou eliminadas na fonte citada.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import zipfile
from functools import cache
from pathlib import Path

import pytest
from app.catalogo import validar_lote
from app.nf3e.gerador import QRCODE
from pypdf import PdfReader
from scripts import matriz

RAIZ = Path(__file__).resolve().parent.parent
FONTES = RAIZ / "sources/oficiais/nf3e-2026-12-13"
SCHEMAS = RAIZ / "src/notasbr/schemas/nf3e-1.00"
PACOTE_102 = FONTES / "PL_NF3E_1.00a_NT2026.004_RTC_1.02.zip"
PACOTE_101 = (
    RAIZ / "sources/oficiais/insumos-2026-12-03/nf3e/esquemas/NF3e-PL-NT-2026.004-v.1.01.zip"
)
MOC = FONTES / "MOC_NF3E_VisaoGeral_v1.00a.pdf"
NT_2024_002 = FONTES / "NF3e_Nota_Tecnica_2024_002_v1.01.pdf"
NT_2026_001 = FONTES / "NF3e_Nota_Tecnica_2026_001_RTC_VinculacaoPgto_v1.01.pdf"
SERVICOS = FONTES / "nf3e-servicos.html"


def _sha256_do_manifesto(arquivo: Path) -> str:
    relativo = arquivo.relative_to(RAIZ).as_posix()
    texto = (RAIZ / "sources/manifest.yaml").read_text(encoding="utf-8")
    achado = re.search(
        rf"arquivo: {re.escape(relativo)}\n(?:\s+\w+: .*\n)*?\s+sha256: (\w+)", texto
    )
    assert achado is not None, f"{relativo} não está no manifesto de fontes"
    return achado.group(1)


@pytest.mark.parametrize("arquivo", sorted(FONTES.iterdir()), ids=lambda a: a.name)
def test_bytes_oficiais_sao_os_do_manifesto(arquivo: Path) -> None:
    assert hashlib.sha256(arquivo.read_bytes()).hexdigest() == _sha256_do_manifesto(arquivo)


def test_pacote_do_dono_e_o_do_manifesto() -> None:
    esperado = "15f0c12d042bfa805bf4d8d697a633a79abe8a5db2a75e74f9d43bf360cd34f4"
    assert (
        hashlib.sha256(PACOTE_101.read_bytes()).hexdigest()
        == esperado
        == _sha256_do_manifesto(PACOTE_101)
    )


def _membros(pacote: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(pacote) as zip_:
        return {
            Path(nome).name: zip_.read(nome) for nome in zip_.namelist() if nome.endswith(".xsd")
        }


def test_xsd_versionados_sao_os_bytes_do_pacote_102() -> None:
    oficiais = _membros(PACOTE_102)
    versionados = {xsd.name: xsd.read_bytes() for xsd in SCHEMAS.glob("*.xsd")}
    assert versionados == oficiais


def test_pacote_101_difere_so_nos_dois_arquivos_declarados() -> None:
    antigo, novo = _membros(PACOTE_101), _membros(PACOTE_102)
    assert set(antigo) == set(novo)
    assert {nome for nome in novo if novo[nome] != antigo[nome]} == {
        "DFeTiposBasicos_v1.00.xsd",
        "nf3eTiposBasico_v1.00.xsd",
    }


@cache
def _pagina_servicos() -> str:
    bruto = SERVICOS.read_text(encoding="utf-8")
    sem_script = re.sub(r"<script[\s\S]*?</script>", "", bruto)
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", sem_script)))


def _secoes() -> dict[tuple[str, str], str]:
    """(autorizador, ambiente) → texto da tabela da seção, como a página os publica."""
    padrao = re.compile(
        r"(Minas Gerais \(MG\)|Mato Grosso do Sul|Mato Grosso|Paraná|\(RS/SVRS\)|Santa Catarina \(QR Code\)) - "
        r"(Produção|Homologação) Serviço Versão URL (.*)$"
    )
    secoes = {}
    for trecho in _pagina_servicos().split("Voltar ao topo da página"):
        achado = padrao.search(trecho)
        if achado:
            nome, ambiente, corpo = achado.groups()
            secoes[(nome, "1" if ambiente == "Produção" else "2")] = corpo
    return secoes


_UF = {
    "Minas Gerais (MG)": "MG",
    "Mato Grosso do Sul": "MS",
    "Mato Grosso": "MT",
    "Paraná": "PR",
    "(RS/SVRS)": "RS",
}


def test_endpoints_sao_os_da_pagina_servicos() -> None:
    linhas = json.loads((RAIZ / "data/endpoints_nf3e_oficial.json").read_text(encoding="utf-8"))
    validas, erros = validar_lote(linhas)
    assert erros == [] and len(validas) == len(linhas) == 40
    publicados = {
        (_UF[nome], ambiente, servico, url.removesuffix("?wsdl"))
        for (nome, ambiente), corpo in _secoes().items()
        if nome in _UF
        for servico, url in re.findall(r"(NF3e\w+) 1\.00 (https://\S+)", corpo)
        if servico
        in ("NF3eRecepcaoSinc", "NF3eRecepcaoEvento", "NF3eConsulta", "NF3eStatusServico")
    }
    assert {
        (linha["uf"], linha["ambiente"], linha["servico"], linha["url"]) for linha in linhas
    } == publicados
    assert {linha["modelo"] for linha in linhas} == {"66"}
    assert {linha["fonte_url"] for linha in linhas} == {
        "https://dfe-portal.svrs.rs.gov.br/NF3E/Servicos"
    }


def test_qrcode_do_gerador_e_o_da_pagina_servicos() -> None:
    publicados = {
        ({**_UF, "Santa Catarina (QR Code)": "SC"}[nome], ambiente): url
        for (nome, ambiente), corpo in _secoes().items()
        for url in re.findall(r"QR ?C[Oo]de (?:1\.00 )?(https://\S+)", corpo)
    }
    # MS publica a URL do WSDL da recepção no lugar do QR Code: fica fora do mapa, como PR, que não publica.
    assert publicados.pop(("MS", "1")).endswith("NF3eRecepcaoSinc?wsdl")
    assert publicados.pop(("MS", "2")).endswith("NF3eRecepcaoSinc?wsdl")
    assert publicados == QRCODE


@cache
def _texto(arquivo: Path) -> str:
    return " ".join(" ".join((p.extract_text() or "").split()) for p in PdfReader(arquivo).pages)


def test_moc_lista_os_servicos_sem_inutilizacao_nem_distribuicao() -> None:
    texto = _texto(MOC)
    for servico in ("NF3eRecepcaoSinc", "NF3eConsulta", "NF3eStatusServico", "NF3eRecepcaoEvento"):
        assert f"Nome Serviço: {servico}" in texto
    for ausente in (
        "Inutiliza",
        "DistDFe",
        "Distribuição de DF-e",
        "Carta de Corre",
        "Manifestação do Destinat",
    ):
        assert ausente not in texto


def test_moc_relaciona_so_o_cancelamento_como_evento_do_emitente() -> None:
    texto = _texto(MOC)
    assert "*** Evento: Empresa Emitente 110111 Cancelamento 1-Empresa Emitente" in texto
    assert "*** Evento: Fisco Emitente 240140" in texto


def test_nt_2026_001_vinculacao_e_do_emitente_com_vigencia_por_ambiente() -> None:
    """Fonte da linha "vinculação de pagamento": autor, códigos e o cronograma usado em `exigir_vigencia`."""
    from app.nf3e import evento as evento_nf3e

    texto = _texto(NT_2026_001)
    assert texto.count("Autor do Evento: O autor do evento é o emissor do DFe") == 2
    assert "Código do Tipo de Evento: 110300" in texto
    assert "Código do Tipo de Evento: 110301" in texto
    # Versão 1.01: implantação em homologação e em produção, nessa ordem.
    assert "06 abril 2026 04 maio 2026" in texto
    assert {data.isoformat() for data in evento_nf3e.VIGENCIA_VINCULACAO.values()} == {
        "2026-04-06",
        "2026-05-04",
    }


def test_moc_tem_contingencia_offline_com_prazo_e_texto_do_danf3e() -> None:
    texto = _texto(MOC)
    assert "final do primeiro dia útil subsequente contado a partir de sua emissão" in texto
    assert "tpEmis = 2" in texto
    anexo_ii = _texto(FONTES / "MOC_NF3E_Anexo_II_DANF3E_v1.00a.pdf")
    assert "EMITIDO EM CONTINGÊNCIA Pendente de autorização" in anexo_ii


def test_nt_2024_002_desativa_o_servico_assincrono() -> None:
    texto = _texto(NT_2024_002)
    assert "Desativação do Serviço de Recepção de Lotes" in texto
    assert "Migrar para recepção síncrona!" in texto


def test_celulas_nao_aplicaveis_da_nf3e_citam_estas_fontes() -> None:
    nao_aplicaveis = {
        c.capacidade: c.fonte
        for c in matriz.CELULAS
        if c.documento == "NF3e (66)" and c.implementacao is matriz.Implementacao.NOT_APPLICABLE
    }
    assert set(nao_aplicaveis) == {
        "autorização assíncrona",
        "consulta de recibo",
        "inutilização",
        "carta de correção",
        "manifestação do destinatário",
        "distribuição DF-e",
    }
    assert "NT 2024.002" in nao_aplicaveis["autorização assíncrona"]
    for capacidade in ("inutilização", "distribuição DF-e"):
        assert "§3.3" in nao_aplicaveis[capacidade]
    for capacidade in ("carta de correção", "manifestação do destinatário"):
        assert "Relação dos Tipos de Evento" in nao_aplicaveis[capacidade]
