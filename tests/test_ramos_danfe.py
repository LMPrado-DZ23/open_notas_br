"""Ramos de "documento incompleto" dos DANFEs: campo vazio, corpo ausente, CEP opcional.

Regra de produto que estes testes fixam: **campo vazio no XML, campo ausente e corpo
ausente têm o mesmo efeito** — o valor extraído sai vazio, o campo entra em
``ausentes`` e o PDF imprime o aviso (ou o traço) em vez de inventar conteúdo. Onde o
campo é opcional por leiaute (CEP, UF, forma de pagamento, protocolo, consumidor), a
linha simplesmente não é impressa.

A diferença entre "campo ausente" e "campo vazio" é o que separa estes testes dos de
``test_danfe_ramos.py``: lá o elemento não existe; aqui ele existe sem texto, que é o
que um emissor produz quando não tem o dado. Os dois caminhos são independentes no
extrator e um não cobre o outro.

Tudo é sintético e local: nenhum documento real, nenhuma chamada de rede.
"""

from __future__ import annotations

from dataclasses import replace
from io import BytesIO
from xml.etree import ElementTree as ET

from app.danfe.a4 import extrair_danfe_a4
from app.danfe.a4_desenho import gerar_danfe_a4
from app.danfe.avisos_do_impresso import coletar
from app.danfe.cte import extrair_dacte, gerar_dacte
from app.danfe.etiquetas import extrair_etiquetas, gerar_etiquetas
from app.danfe.mdfe import extrair_damdfe, gerar_damdfe
from app.danfe.nfce import extrair_cupom
from app.danfe.nfce_desenho import gerar_cupom
from app.danfe.nfe import extrair_nfe, gerar_danfe_simplificado
from pypdf import PdfReader

from notasbr.xml_util import navegar
from tests.construir import NS_CTE, NS_MDFE, NS_NFE, cte, mdfe, nfe, sem_campo, transformar


def texto_do_pdf(pdf: bytes) -> str:
    return "\n".join(p.extract_text() or "" for p in PdfReader(BytesIO(pdf)).pages)


def _esvaziar(dados: bytes, caminho: str) -> bytes:
    """Deixa o elemento existindo, mas sem texto — o que um emissor sem o dado gera."""

    def acao(raiz: ET.Element) -> None:
        alvo = navegar(raiz, caminho)
        assert alvo is not None, f"caminho inexistente no fixture: {caminho}"
        alvo.text = None

    return transformar(dados, acao)


def _anexar(dados: bytes, caminho: str, tag: str) -> bytes:
    """Acrescenta um elemento vazio sob `caminho`, herdando o namespace do pai."""

    def acao(raiz: ET.Element) -> None:
        pai = navegar(raiz, caminho)
        assert pai is not None, f"caminho inexistente no fixture: {caminho}"
        prefixo = pai.tag[: pai.tag.index("}") + 1] if pai.tag.startswith("{") else ""
        ET.SubElement(pai, f"{prefixo}{tag}")

    return transformar(dados, acao)


def _documento_minimo(raiz: str, ns: str) -> bytes:
    """Documento com a raiz certa e sem o corpo (`infNFe`/`infCte`/`infMDFe`)."""
    return f'<?xml version="1.0" encoding="utf-8"?><{raiz} xmlns="{ns}"><ide/></{raiz}>'.encode()


# ----------------------------------------------------------------------
# NF-e — DANFE Simplificado
# ----------------------------------------------------------------------
class TestDanfeSimplificado:
    def test_sem_corpo_nao_inventa_chave_e_o_pdf_avisa(self) -> None:
        """Sem `infNFe` não há chave: a resposta leva o aviso de campos ausentes e o PDF sai sem código
        de barras — imprimir um código vazio confundiria a conferência."""
        dados = extrair_nfe(_documento_minimo("NFe", NS_NFE))

        assert dados.chave == ""
        assert "chave" in dados.ausentes
        with coletar() as avisados:
            texto = texto_do_pdf(gerar_danfe_simplificado(dados))
        assert "chave" in avisados and "Campos não encontrados" not in texto

    def test_emitente_sem_nome_conta_como_ausente(self) -> None:
        """`<xNome/>` vazio é ausência, não texto vazio: entra na lista de ausentes."""
        dados = extrair_nfe(_esvaziar(nfe(), "NFe/infNFe/emit/xNome"))

        assert dados.emitente_nome == ""
        assert "emitente_nome" in dados.ausentes


# ----------------------------------------------------------------------
# NF-e — DANFE A4
# ----------------------------------------------------------------------
class TestDanfeA4:
    def test_sem_corpo_a_chave_sai_em_branco_e_e_listada_entre_os_ausentes(self) -> None:
        dados = extrair_danfe_a4(_documento_minimo("NFe", NS_NFE))

        assert dados.chave == ""
        assert "chave" in dados.ausentes
        with coletar() as avisados:
            texto = texto_do_pdf(gerar_danfe_a4(dados))
        assert "CHAVE DE ACESSO" in texto
        assert "chave" in avisados and "Campos não encontrados" not in texto

    def test_numero_vazio_conta_como_ausente(self) -> None:
        dados = extrair_danfe_a4(_esvaziar(nfe(), "NFe/infNFe/ide/nNF"))

        assert dados.numero == ""
        assert "numero" in dados.ausentes


# ----------------------------------------------------------------------
# CT-e — DACTE
# ----------------------------------------------------------------------
class TestDacte:
    def test_sem_corpo_a_chave_sai_em_branco_e_e_listada_entre_os_ausentes(self) -> None:
        dados = extrair_dacte(_documento_minimo("CTe", NS_CTE))

        assert dados.chave == ""
        assert "chave" in dados.ausentes
        texto = texto_do_pdf(gerar_dacte(dados))
        assert "Chave de acesso" in texto

    def test_numero_vazio_conta_como_ausente(self) -> None:
        dados = extrair_dacte(_esvaziar(cte(), "CTe/infCte/ide/nCT"))

        assert dados.numero == ""
        assert "numero" in dados.ausentes

    def test_componente_sem_nome_e_chave_nfe_vazia_nao_entram_nas_listas(self) -> None:
        """Componente sem `xNome` não vira linha de valor, e `infNFe` sem `chave` não vira
        documento transportado: as duas listas ficam vazias em vez de ganhar item fantasma."""
        xml = _esvaziar(cte(), "CTe/infCte/vPrest/Comp/xNome")
        xml = _esvaziar(xml, "CTe/infCte/infCTeNorm/infDoc/infNFe/chave")

        dados = extrair_dacte(xml)

        assert dados.componentes == []
        assert dados.chaves_nfe == []


# ----------------------------------------------------------------------
# MDF-e — DAMDFE
# ----------------------------------------------------------------------
class TestDamdfe:
    def test_sem_corpo_a_chave_sai_em_branco_e_e_listada_entre_os_ausentes(self) -> None:
        dados = extrair_damdfe(_documento_minimo("MDFe", NS_MDFE))

        assert dados.chave == ""
        assert "chave" in dados.ausentes
        texto = texto_do_pdf(gerar_damdfe(dados))
        assert "Chave de Acesso" in texto

    def test_placa_vazia_conta_como_ausente(self) -> None:
        dados = extrair_damdfe(_esvaziar(mdfe(), "MDFe/infMDFe/infModal/rodo/placa"))

        assert dados.placa == ""

    def test_grupos_vazios_nao_alimentam_as_listas_da_rota(self) -> None:
        """Município/UF/chave de CT-e vazios não entram na rota: a ordem impressa é a
        ordem de conferência, e item em branco nela é pior que item faltando."""
        xml = _esvaziar(mdfe(), "MDFe/infMDFe/ide/infMunCarrega/xMunCarrega")
        xml = _esvaziar(xml, "MDFe/infMDFe/ide/infPercurso/UFPer")
        xml = _esvaziar(xml, "MDFe/infMDFe/infDoc/infMunDescarga/xMunDescarga")
        xml = _esvaziar(xml, "MDFe/infMDFe/infDoc/infMunDescarga/infCTe/chCTe")

        dados = extrair_damdfe(xml)

        assert dados.municipios_carregamento == []
        assert dados.municipios_descarga == []
        assert dados.ufs_percurso == []
        assert dados.chaves_cte == []


# ----------------------------------------------------------------------
# NFC-e — cupom
# ----------------------------------------------------------------------
class TestCupom:
    def test_sem_corpo_nao_inventa_chave(self) -> None:
        dados = extrair_cupom(_documento_minimo("NFe", NS_NFE))

        assert dados.chave == ""
        assert "chave" in dados.ausentes

    def test_qr_code_vazio_nao_vira_imagem(self) -> None:
        """`<qrCode/>` vazio mantém o aviso impresso: o cupom nunca sai sem QR nem sem dizer
        que ele falta (o consumidor precisa do endereço de consulta)."""
        xml = _anexar(nfe(), "NFe", "infNFeSupl")
        xml = _anexar(xml, "NFe/infNFeSupl", "qrCode")

        dados = extrair_cupom(xml)

        assert dados.qr_code == ""
        texto = texto_do_pdf(gerar_cupom(dados))
        assert "QR Code não presente no XML autorizado" in texto

    def test_linhas_opcionais_somem_quando_o_campo_nao_existe(self) -> None:
        """Endereço, forma de pagamento, consumidor e protocolo são opcionais no cupom de
        80 mm: sem o dado, a linha não é impressa (não sai rótulo órfão)."""
        xml = sem_campo(nfe(), "NFe/infNFe/pag")
        xml = sem_campo(xml, "NFe/infNFe/dest")
        xml = sem_campo(xml, "NFe/infNFe/emit/enderEmit/xLgr")
        xml = sem_campo(xml, "protNFe")

        dados = extrair_cupom(xml)

        assert "Rua Exemplo" not in dados.emitente_endereco
        assert dados.pagamentos == []
        assert dados.consumidor_documento == ""
        assert dados.protocolo == ""
        texto = texto_do_pdf(gerar_cupom(dados))
        linhas = [linha.strip() for linha in texto.splitlines()]
        assert "Rua Exemplo" not in texto
        assert not any(linha.startswith("PAGAMENTO") for linha in linhas)
        assert "Consumidor" not in linhas
        assert "Protocolo" not in linhas


# ----------------------------------------------------------------------
# NF-e — etiquetas de volume
# ----------------------------------------------------------------------
class TestEtiquetas:
    def test_sem_corpo_e_sem_cep_nao_imprime_linha_de_cep(self) -> None:
        """Sem `infNFe` a chave fica vazia; sem CEP nos dois endereços, nenhuma linha de CEP
        é impressa na etiqueta."""
        xml = _documento_minimo("NFe", NS_NFE)
        dados = extrair_etiquetas(xml)

        assert dados.chave == ""
        assert dados.destinatario_cep == ""
        assert dados.emitente_cep == ""
        texto = texto_do_pdf(gerar_etiquetas(dados))
        assert "CEP " not in texto

    def test_endereco_sem_uf_nao_termina_com_barra(self) -> None:
        """UF ausente não deixa separador pendurado no fim do endereço do emitente."""
        xml = sem_campo(nfe(), "NFe/infNFe/emit/enderEmit/UF")

        dados = extrair_etiquetas(xml)

        assert dados.emitente_endereco == "Rua Exemplo, 100, Centro, Sao Paulo"
        assert dados.destinatario_endereco.endswith("Sao Paulo, SP")

    def test_numero_da_nota_vazio_conta_como_ausente(self) -> None:
        dados = extrair_etiquetas(_esvaziar(nfe(), "NFe/infNFe/ide/nNF"))

        assert dados.numero_nota == ""
        assert "numero_nota" in dados.ausentes

    def test_palavra_maior_que_a_largura_quebra_sem_perder_nada(self) -> None:
        """Endereço sem espaço (nome de condomínio, por exemplo) segue na linha de baixo, dentro da etiqueta."""
        longa = "A" * 150
        dados = replace(extrair_etiquetas(nfe()), destinatario_endereco=longa)
        paginas = PdfReader(BytesIO(gerar_etiquetas(dados))).pages

        assert longa in "".join((paginas[0].extract_text() or "").split())

    def test_endereco_ausente_sai_com_o_traco(self) -> None:
        """O bloco mantém o espaçamento: o traço ocupa a linha do endereço."""
        dados = replace(extrair_etiquetas(nfe()), destinatario_endereco="")
        texto = PdfReader(BytesIO(gerar_etiquetas(dados))).pages[0].extract_text() or ""

        assert "—" in texto.splitlines()


# ----------------------------------------------------------------------
# valores formatados: campo vazio não vira "R$ 0,00"
# ----------------------------------------------------------------------
def test_valor_total_vazio_nao_vira_zero() -> None:
    """`vNF` vazio deixa o total em branco no DANFE simplificado — zero seria um valor fiscal
    que o XML não afirma."""
    dados = extrair_nfe(_esvaziar(nfe(), "NFe/infNFe/total/ICMSTot/vNF"))

    assert dados.valor_total == ""
    assert "valor_total" in dados.ausentes
