"""O que o padrão ABRASF 2.04 não tem, provado nos arquivos oficiais versionados.

Quatro células da matriz de NFS-e municipal (carta de correção, inutilização, manifestação do destinatário e
distribuição DF-e) são `NOT_APPLICABLE` porque o WSDL e o XSD oficiais não têm a operação. A fonte da célula
afirma isso; este teste confere a afirmação lendo os mesmos zips (`sources/oficiais/abrasf-nfse-2.04`): se um
dia o pacote oficial trouxer a operação, ou se a célula perder a fonte, o teste falha.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

import pytest
from app.nfse.abrasf204.soap import Operacao
from lxml import etree
from scripts import matriz

PACOTE = Path(__file__).resolve().parent.parent / "sources" / "oficiais" / "abrasf-nfse-2.04"
NS_WSDL = "http://schemas.xmlsoap.org/wsdl/"

#: `portType` do `nfse.wsdl` oficial: as dez operações do padrão (manual 2.04, 7.2.1 a 7.2.10).
OPERACOES_DO_PADRAO = {
    "RecepcionarLoteRps",
    "RecepcionarLoteRpsSincrono",
    "GerarNfse",
    "CancelarNfse",
    "SubstituirNfse",
    "ConsultarLoteRps",
    "ConsultarNfsePorRps",
    "ConsultarNfseServicoPrestado",
    "ConsultarNfseServicoTomado",
    "ConsultarNfsePorFaixa",
}
#: Palavras que denunciariam a capacidade nos nomes de operação ou de elemento do pacote oficial.
NOMES_PROIBIDOS = re.compile(
    r"carta|inutiliz|manifest|distribu|conting|situacaolote|dfe", re.IGNORECASE
)
CELULAS_NAO_APLICAVEIS = (
    "carta de correção",
    "inutilização",
    "manifestação do destinatário",
    "distribuição DF-e",
)


@pytest.fixture(scope="module")
def operacoes_do_wsdl() -> set[str]:
    with zipfile.ZipFile(PACOTE / "ABRASF-NFSe-2.04-wsdl.zip") as pacote:
        wsdl = etree.fromstring(pacote.read("nfse.wsdl"))
    tipos = wsdl.findall(f"{{{NS_WSDL}}}portType")
    assert tipos, "o WSDL oficial deveria ter portType"
    return {op.get("name") for tipo in tipos for op in tipo.findall(f"{{{NS_WSDL}}}operation")}


@pytest.fixture(scope="module")
def elementos_do_xsd() -> set[str]:
    with zipfile.ZipFile(PACOTE / "ABRASF-NFSe-2.04-schemas.zip") as pacote:
        (nome,) = pacote.namelist()
        # O XSD oficial é ISO-8859-1 e tem o defeito conhecido de minOccurs em elemento global: aqui só
        # interessa a lista de nomes, então o texto é lido sem validar (a errata é do esquema do driver).
        xsd = etree.fromstring(pacote.read(nome), etree.XMLParser(recover=True))
    return {
        e.get("name")
        for e in xsd.iter("{http://www.w3.org/2001/XMLSchema}element")
        if e.get("name")
    }


def test_o_wsdl_oficial_tem_exatamente_as_dez_operacoes_do_padrao(operacoes_do_wsdl) -> None:
    assert operacoes_do_wsdl == OPERACOES_DO_PADRAO


def test_nenhuma_operacao_do_wsdl_e_de_correcao_inutilizacao_manifestacao_ou_distribuicao(
    operacoes_do_wsdl,
) -> None:
    assert [nome for nome in operacoes_do_wsdl if NOMES_PROIBIDOS.search(nome)] == []


def test_o_xsd_oficial_nao_tem_mensagem_dessas_capacidades(elementos_do_xsd) -> None:
    assert "ConsultarLoteRpsResposta" in elementos_do_xsd, "o XSD certo foi lido"
    assert [nome for nome in elementos_do_xsd if NOMES_PROIBIDOS.search(nome)] == []


def test_o_driver_so_fala_operacoes_que_existem_no_wsdl(operacoes_do_wsdl) -> None:
    assert {operacao.value for operacao in Operacao} <= operacoes_do_wsdl


def test_a_conversao_do_rps_em_nota_existe_no_padrao(operacoes_do_wsdl) -> None:
    """A contingência por RPS (manual, capítulo 4) converte o RPS pelo lote: as duas operações de lote existem."""
    assert {"RecepcionarLoteRps", "ConsultarLoteRps"} <= operacoes_do_wsdl


#: Onde cada operação do WSDL tem célula: (capacidade, `operacao` do escopo; vazio = célula agregada).
CELULA_DE_CADA_OPERACAO = {
    "GerarNfse": ("emissão municipal por padrão", "emissão"),
    "RecepcionarLoteRps": ("autorização assíncrona", ""),
    "RecepcionarLoteRpsSincrono": ("emissão municipal por padrão", "lote síncrono"),
    "CancelarNfse": ("cancelamento municipal por padrão", "cancelamento"),
    "SubstituirNfse": ("emissão municipal por padrão", "substituição"),
    "ConsultarLoteRps": ("consulta de recibo", ""),
    "ConsultarNfsePorRps": ("consulta municipal por padrão", "consulta"),
    "ConsultarNfseServicoPrestado": ("consulta municipal por padrão", "serviços prestados"),
    "ConsultarNfseServicoTomado": ("consulta municipal por padrão", "serviços tomados"),
    "ConsultarNfsePorFaixa": ("consulta municipal por padrão", "faixa de NFS-e"),
}


def _celula(capacidade: str, operacao: str) -> matriz.Celula:
    return next(
        c
        for c in matriz.CELULAS
        if c.documento == "NFS-e municipal (ABRASF)"
        and c.capacidade == capacidade
        and c.escopo.operacao == operacao
    )


def test_toda_operacao_do_wsdl_tem_celula_na_matriz(operacoes_do_wsdl) -> None:
    """Nenhuma operação oficial fica sem dono: ou está implementada com prova, ou é N/A com fonte."""
    assert set(CELULA_DE_CADA_OPERACAO) == operacoes_do_wsdl
    for operacao, (capacidade, escopo) in CELULA_DE_CADA_OPERACAO.items():
        celula = _celula(capacidade, escopo)
        implementada = (
            celula.implementacao is matriz.Implementacao.IMPLEMENTED
            and celula.validacao is matriz.Validacao.TESTED_INTEGRATION
            and celula.evidencia.startswith("tests/")
        )
        nao_aplicavel = celula.implementacao is matriz.Implementacao.NOT_APPLICABLE and bool(
            celula.fonte
        )
        assert implementada or nao_aplicavel, f"{operacao}: célula sem dono"


@pytest.mark.parametrize("capacidade", CELULAS_NAO_APLICAVEIS)
def test_celula_e_nao_aplicavel_com_a_fonte_do_wsdl(capacidade: str) -> None:
    celula = next(
        c
        for c in matriz.CELULAS
        if c.documento == "NFS-e municipal (ABRASF)"
        and c.capacidade == capacidade
        and c.escopo == matriz.Escopo()
    )
    assert celula.implementacao is matriz.Implementacao.NOT_APPLICABLE
    assert "nfse.wsdl" in celula.fonte
    assert "ABRASF-NFSe-2.04-wsdl.zip" in celula.fonte
    assert celula.evidencia == "tests/test_abrasf204_escopo_wsdl.py"
    for operacao in OPERACOES_DO_PADRAO:
        assert operacao in celula.fonte, f"a fonte lista as operações do WSDL ({operacao})"


def test_contingencia_e_representacao_ficam_pendentes_com_o_contrato_do_municipio() -> None:
    """O padrão cita o RPS como contingência e não define impressão: o resto é decisão de cada prefeitura."""
    celulas = {
        c.capacidade: c
        for c in matriz.CELULAS
        if c.documento == "NFS-e municipal (ABRASF)" and c.escopo == matriz.Escopo()
    }
    for capacidade in ("contingência", "representação (PDF)"):
        assert celulas[capacidade].implementacao is matriz.Implementacao.NOT_STARTED
        assert celulas[capacidade].dependencia is matriz.Dependencia.CONTRATO_MUNICIPAL
        assert celulas[capacidade].nota


@pytest.mark.parametrize("operacao", ["emissão", "consulta", "cancelamento"])
def test_driver_municipal_especifico_espera_o_dono_e_o_padrao_do_municipio(operacao: str) -> None:
    """Sem padrão documentado e sem município indicado pelo dono não há driver a escrever (D4 e D12)."""
    celula = next(
        c
        for c in matriz.CELULAS
        if c.documento == "NFS-e municipal por padrão" and c.escopo.operacao == operacao
    )
    assert celula.implementacao is matriz.Implementacao.NOT_STARTED
    assert celula.dependencia is matriz.Dependencia.CONTRATO_MUNICIPAL
    assert celula.evidencia == "docs/DEPENDENCIAS-DO-DONO.md"
    assert "D4 e D12" in celula.nota
    assert "Goiânia" in celula.nota
    dependencias = (PACOTE.parent.parent.parent / "docs" / "DEPENDENCIAS-DO-DONO.md").read_text(
        encoding="utf-8"
    )
    assert "| D4 |" in dependencias and "| D12 |" in dependencias
