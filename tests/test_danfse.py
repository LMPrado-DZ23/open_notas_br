"""Testes do DANFSe: extração do XML e fidelidade XML → PDF.

O teste de fidelidade extrai o texto do PDF gerado (`pypdf`) e confere que os
valores do XML aparecem no documento. Isso pega o defeito mais provável de um
renderizador fiscal: campo que existe no XML e não sai no PDF.

A fixture foi **construída à mão** — não é nota real — e **valida contra o XSD
oficial 1.01** (`tests/test_danfse_oraculo_oficial.py` confere). É o mesmo XML que
os dois oráculos usam: o pacote MIT em `tests/danfse_oracle/` e o gerador oficial
da Receita em `tests/danfse_oracle_oficial/`.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from app.danfse.parser import parse_danfse
from app.danfse.render import gerar_danfse
from pypdf import PdfReader

from notasbr.erros import XmlInvalido

CHAVE = "35503081234567890123456789012345678901234567890123"
CNPJ_PRESTADOR = "11222333000181"
NOME_PRESTADOR = "BARBEARIA CENTRO LTDA"
NOME_TOMADOR = "CLIENTE EXEMPLO DA SILVA"

FIXTURE = Path(__file__).with_name("fixtures") / "danfse_oracle.xml"
FIXTURE_PRE_NT009 = FIXTURE.with_name("danfse_oracle_pre_nt009.xml")
NFSE_XML = FIXTURE.read_text(encoding="utf-8")


class TestParser:
    def test_chave_sem_prefixo(self) -> None:
        dados = parse_danfse(NFSE_XML)
        assert dados.chave_acesso == CHAVE
        assert len(dados.chave_acesso) == 50

    def test_identificacao(self) -> None:
        dados = parse_danfse(NFSE_XML)
        assert dados.numero == "152"
        assert dados.numero_dps == "42"
        assert dados.serie_dps == "1"
        assert dados.competencia == "2026-11-25"
        assert dados.situacao == "100"
        assert dados.ambiente == "2"

    def test_prestador(self) -> None:
        dados = parse_danfse(NFSE_XML)
        assert dados.prestador.documento == CNPJ_PRESTADOR
        assert dados.prestador.nome == NOME_PRESTADOR
        assert dados.prestador.inscricao_municipal == "123456"
        assert dados.prestador.telefone == "1133334444"
        assert dados.prestador.endereco == "Rua da Barbearia, 100, Centro"

    def test_endereco_do_emitente_vem_de_enderNac(self) -> None:
        """No XSD 1.01 o emitente não tem `end`: o endereço fica em `emit/enderNac`."""
        sem_logradouro = NFSE_XML.replace("<xLgr>Rua da Barbearia</xLgr>", "")
        assert parse_danfse(sem_logradouro).prestador.endereco == "100, Centro"

    def test_tomador(self) -> None:
        dados = parse_danfse(NFSE_XML)
        assert dados.tomador is not None
        assert dados.tomador.documento == "11144477735"
        assert dados.tomador.nome == NOME_TOMADOR
        assert "Travessa 19 de Agosto" in dados.tomador.endereco
        assert dados.tomador.inscricao_municipal == "998877"
        assert dados.tomador.telefone == "11955554444"

    def test_servico(self) -> None:
        dados = parse_danfse(NFSE_XML)
        assert dados.codigo_tributacao == "060101"
        assert dados.codigo_nbs == "126021100"
        assert dados.descricao_servico == "Corte de cabelo masculino"
        assert dados.local_prestacao == "3550308"

    def test_tributacao_municipal(self) -> None:
        dados = parse_danfse(NFSE_XML)
        assert dados.issqn.trib_issqn == "1"
        assert dados.issqn.retencao == "1"
        assert dados.issqn.aliquota == "5.00"
        assert dados.issqn.nao_sujeito is False

    def test_issqn_apurado_pela_sefin(self) -> None:
        """Base, alíquota aplicada e ISSQN vêm de `infNFSe/valores`, apurados pela SEFIN."""
        dados = parse_danfse(NFSE_XML)
        assert dados.issqn.base_calculo == "85,00"
        assert dados.issqn.valor == "4,25"

    def test_aliquota_aplicada_prevalece_sobre_a_informada_na_dps(self) -> None:
        informada_diferente = NFSE_XML.replace("<pAliq>5.00</pAliq>", "<pAliq>2.00</pAliq>")
        assert parse_danfse(informada_diferente).issqn.aliquota == "5.00"
        sem_aplicada = NFSE_XML.replace("<pAliqAplic>5.00</pAliqAplic>", "")
        assert parse_danfse(sem_aplicada).issqn.aliquota == "5.00"

    def test_tributacao_federal(self) -> None:
        dados = parse_danfse(NFSE_XML)
        assert dados.federal.ret_irrf == "1,28"

    def test_ibscbs_nos_caminhos_do_xsd(self) -> None:
        """Valores em `infNFSe/IBSCBS` (SEFIN); CST e cClassTrib em `DPS/.../IBSCBS/valores/trib`."""
        dados = parse_danfse(NFSE_XML)
        assert dados.tem_ibscbs() is True
        assert dados.ibscbs.cst_class == "000 / 000001"
        assert dados.ibscbs.base_calculo == "80,75"
        assert dados.ibscbs.aliquota_ibs_uf == "0.05"
        assert dados.ibscbs.aliquota_ibs_mun == "0.05"
        assert dados.ibscbs.aliquota_cbs == "0.90"
        assert dados.ibscbs.valor_ibs_uf == "0,04"
        assert dados.ibscbs.valor_ibs_mun == "0,04"
        assert dados.ibscbs.total_ibs == "0,08"
        assert dados.ibscbs.valor_cbs == "0,73"

    def test_leiaute_anterior_a_nt009(self) -> None:
        """Antes da NT 009, `finNFSe` ficava em `DPS/.../IBSCBS` e o CST em `trib/gIBSCBS`."""
        dados = parse_danfse(FIXTURE_PRE_NT009.read_text(encoding="utf-8"))
        assert dados.finalidade == "0"
        assert dados.ausentes == []
        assert dados.ibscbs.cst_class == "000 / 000001"
        assert dados.tomador is None
        assert dados.totais.desconto_incondicionado == "10,00"
        assert dados.totais.desconto_condicionado == "5,00"
        assert dados.federal.ret_cp == "22,00"
        assert dados.prestador.endereco == "Avenida Exemplo, 2000, Sala 12, Bela Vista"

    def test_totais(self) -> None:
        dados = parse_danfse(NFSE_XML)
        assert dados.totais.valor_servico == "85,00"
        assert dados.totais.valor_liquido == "83,72"
        assert dados.totais.total_retencoes == "1,28"
        assert dados.totais.valor_liquido_mais_ibs_cbs == "84,53"

    def test_versao_do_layout(self) -> None:
        assert parse_danfse(NFSE_XML).versao_layout == "1.01"

    def test_nota_sem_ibscbs(self) -> None:
        sem = NFSE_XML.replace("<IBSCBS>", "<IGNORADO>").replace("</IBSCBS>", "</IGNORADO>")
        dados = parse_danfse(sem)
        assert dados.tem_ibscbs() is False

    def test_campos_ausentes_sao_registrados(self) -> None:
        minimo = (
            '<NFSe xmlns="http://www.sped.fazenda.gov.br/nfse" versao="1.01">'
            '<infNFSe Id="NFS123"><nNFSe>1</nNFSe></infNFSe></NFSe>'
        )
        dados = parse_danfse(minimo)
        assert "prestador_nome" in dados.ausentes or "servico_descricao" in dados.ausentes

    def test_xml_invalido(self) -> None:
        with pytest.raises(XmlInvalido):
            parse_danfse(b"<NFSe><infNFSe>")


@pytest.fixture(scope="module")
def pdf() -> bytes:
    """Valida o PDF com o mesmo XML sintético usado pelos oráculos."""
    return gerar_danfse(parse_danfse(NFSE_XML))


@pytest.fixture(scope="module")
def texto(pdf: bytes) -> str:
    leitor = PdfReader(BytesIO(pdf))
    return "\n".join(pagina.extract_text() or "" for pagina in leitor.pages)


class TestPDF:
    def test_e_pdf_valido(self, pdf: bytes) -> None:
        assert pdf.startswith(b"%PDF")
        assert len(pdf) > 3000

    def test_uma_pagina(self, pdf: bytes) -> None:
        assert len(PdfReader(BytesIO(pdf)).pages) == 1

    def test_titulo_do_documento(self, texto: str) -> None:
        assert "DANFSe" in texto

    def test_prestador_aparece(self, texto: str) -> None:
        assert NOME_PRESTADOR in texto
        assert CNPJ_PRESTADOR in texto

    def test_tomador_aparece(self, texto: str) -> None:
        assert NOME_TOMADOR in texto

    def test_numero_e_competencia(self, texto: str) -> None:
        assert "152" in texto
        assert "2026-11-25" in texto

    def test_servico_aparece(self, texto: str) -> None:
        assert "Corte de cabelo masculino" in texto
        assert "060101" in texto

    def test_secao_ibscbs_renderizada(self, texto: str) -> None:
        assert "NÃO INFORMADO" not in texto
        assert "0,73" in texto, "valor de CBS do XML deve aparecer no PDF"
        assert "0,08" in texto, "total do IBS do XML deve aparecer no PDF"
        assert "80,75" in texto, "base do IBS/CBS do XML deve aparecer no PDF"

    def test_valores_no_formato_brasileiro(self, texto: str) -> None:
        assert "85,00" in texto
        assert "83,72" in texto

    def test_valores_apurados_aparecem(self, texto: str) -> None:
        assert "ISSQN apurado" in texto
        assert "4,25" in texto
        assert "84,53" in texto, "vTotNF (líquido + IBS/CBS) deve aparecer no PDF"
        assert "Rua da Barbearia, 100, Centro" in texto

    def test_chave_no_documento(self, texto: str) -> None:
        # A chave sai agrupada em blocos de 4; comparar sem espaços.
        assert CHAVE[:16] in texto.replace(" ", "")

    def test_rodape_declara_prevalencia_do_xml(self, texto: str) -> None:
        assert "XML autorizado prevalece" in texto.replace("\n", " ")

    def test_nota_sem_ibscbs_imprime_secao_com_ressalva(self) -> None:
        sem = NFSE_XML.replace("<IBSCBS>", "<IGNORADO>").replace("</IBSCBS>", "</IGNORADO>")
        pdf = gerar_danfse(parse_danfse(sem))
        texto = "\n".join(pagina.extract_text() or "" for pagina in PdfReader(BytesIO(pdf)).pages)
        assert "NÃO INFORMADO" in texto

    def test_campos_ausentes_viram_aviso_no_rodape(self) -> None:
        minimo = (
            '<NFSe xmlns="http://www.sped.fazenda.gov.br/nfse" versao="1.01">'
            '<infNFSe Id="NFS123"><nNFSe>1</nNFSe></infNFSe></NFSe>'
        )
        pdf = gerar_danfse(parse_danfse(minimo))
        texto = "\n".join(pagina.extract_text() or "" for pagina in PdfReader(BytesIO(pdf)).pages)
        assert "Campos não encontrados" in texto
