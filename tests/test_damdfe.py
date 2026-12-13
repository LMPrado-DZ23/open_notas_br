"""Testes do DAMDFE (MDF-e).

Fixam a extração, os campos obrigatórios, o aviso de ausentes e, em `TestXmlDoGerador`, a leitura do XML que o
gerador produz (validado no `mdfe_v3.00.xsd` e no XSD do modal): `ide/modal`, `infPercurso/UFPer`, veículos com
RNTRC, vale-pedágio e tipo de transportador, campos da figura 2.7.1 do MOC MDF-e 3.00b, Anexo II.
"""

from __future__ import annotations

from io import BytesIO

import pytest
from app.danfe import disponiveis, gerar
from app.danfe.mdfe import extrair_damdfe, gerar_damdfe
from pypdf import PdfReader

from tests.construir import mdfe


def texto(pdf: bytes) -> str:
    return "\n".join(p.extract_text() or "" for p in PdfReader(BytesIO(pdf)).pages)


@pytest.fixture(scope="module")
def xml_mdfe() -> bytes:
    return mdfe()


class TestExtracao:
    def test_identificacao(self, xml_mdfe: bytes) -> None:
        dados = extrair_damdfe(xml_mdfe)
        assert dados.numero == "77"
        assert dados.serie == "1"
        assert dados.modelo == "58"
        assert len(dados.chave) == 44
        assert dados.protocolo == "135250000000003"
        assert dados.modal == "1-Rodoviário"

    def test_emitente(self, xml_mdfe: bytes) -> None:
        dados = extrair_damdfe(xml_mdfe)
        assert dados.emitente_nome == "Transportadora Exemplo LTDA"
        assert dados.emitente_documento == "11.222.333/0001-81"
        assert dados.emitente_municipio_uf

    def test_percurso(self, xml_mdfe: bytes) -> None:
        dados = extrair_damdfe(xml_mdfe)
        assert dados.uf_inicio == "SP"
        assert dados.uf_fim == "RJ"
        assert dados.municipios_carregamento == ["Sao Paulo"]
        assert dados.municipios_descarga == ["Rio de Janeiro"]
        assert dados.ufs_percurso == ["MG"]

    def test_modal_rodoviario(self, xml_mdfe: bytes) -> None:
        dados = extrair_damdfe(xml_mdfe)
        assert dados.placa == "ABC1D23"
        assert dados.tara == "8500"
        assert dados.capacidade_kg == "25000"

    def test_documentos_e_totais(self, xml_mdfe: bytes) -> None:
        dados = extrair_damdfe(xml_mdfe)
        assert len(dados.chaves_cte) == 1
        assert len(dados.chaves_cte[0]) == 44
        assert dados.quantidade_cte == "1"
        assert dados.valor_carga == "10.000,00"
        assert dados.unidade_carga == "KG"
        assert dados.quantidade_carga == "15000.0000"

    def test_multiplos_ctes_preservam_ordem(self) -> None:
        chaves = ("3" * 44, "4" * 44)
        dados = extrair_damdfe(mdfe(chaves_cte=chaves))
        assert dados.chaves_cte == list(chaves)

    def test_campo_ausente_registrado(self) -> None:
        from tests.construir import sem_campo

        xml = sem_campo(mdfe(), "MDFe/infMDFe/ide/UFIni")
        dados = extrair_damdfe(xml)
        assert "uf_inicio" in dados.ausentes


class TestPdf:
    def test_paisagem(self, xml_mdfe: bytes) -> None:
        pdf = gerar_damdfe(extrair_damdfe(xml_mdfe))
        assert pdf.startswith(b"%PDF")
        pagina = PdfReader(BytesIO(pdf)).pages[0]
        assert float(pagina.mediabox.width) > float(pagina.mediabox.height)

    def test_conteudo(self, xml_mdfe: bytes) -> None:
        corpo = texto(gerar_damdfe(extrair_damdfe(xml_mdfe)))
        assert "DAMDFE" in corpo
        assert "Transportadora Exemplo LTDA" in corpo
        assert "PERCURSO" in corpo
        assert "MODAL RODOVIÁRIO" in corpo
        assert "ABC1D23" in corpo
        assert "10.000,00" in corpo

    def test_declara_a_fonte_do_leiaute(self, xml_mdfe: bytes) -> None:
        """O rodapé cita o anexo oficial do DAMDFE; o "[A VALIDAR]" antigo dizia que não havia XSD, e há."""
        corpo = texto(gerar_damdfe(extrair_damdfe(xml_mdfe)))
        assert "MOC MDF-e 3.00b, Anexo II" in corpo
        assert "A VALIDAR" not in corpo

    def test_avisa_campo_ausente(self) -> None:
        from tests.construir import sem_campo

        xml = sem_campo(mdfe(), "MDFe/infMDFe/ide/UFIni")
        corpo = texto(gerar_damdfe(extrair_damdfe(xml)))
        assert "Campos não encontrados" in corpo


class TestRegistro:
    def test_registrado(self) -> None:
        formatos = {(t.documento, t.formato) for t in disponiveis()}
        assert ("mdfe", "damdfe") in formatos

    def test_todos_os_documentos_tem_representacao(self) -> None:
        documentos = {t.documento for t in disponiveis()}
        assert {"nfe", "nfce", "nfse", "cte", "mdfe"} <= documentos

    def test_dispatch(self, xml_mdfe: bytes) -> None:
        assert gerar("mdfe", xml_mdfe, formato="damdfe").startswith(b"%PDF")


class TestRota:
    async def test_damdfe_pela_api(self, cliente, xml_mdfe: bytes) -> None:
        criado = await cliente.post(
            "/v1/tenants", json={"slug": "mdfe-tenant", "nome": "MDF-e LTDA"}
        )
        cabecalho = {"X-API-Key": criado.json()["api_key"]}
        resposta = await cliente.post(
            "/v1/representacoes?formato=damdfe",
            files={"arquivo": ("mdfe.xml", xml_mdfe, "application/xml")},
            headers=cabecalho,
        )
        assert resposta.status_code == 200, resposta.text
        assert "DAMDFE" in texto(resposta.content)


@pytest.fixture(scope="module")
def proc() -> bytes:
    """`mdfeProc` com o MDF-e do gerador (prestador, tração e reboques de terceiro, vale-pedágio, percurso)."""
    from app.certificates.cofre import CertificadoA1
    from app.mdfe.gerador import gerar_assinado
    from app.mdfe.schemas import MDFeIn
    from lxml import etree

    from tests.mdfe_comum import documento_prestador, modal_completo, proprietario_da_tracao
    from tests.test_fase2_certificado import SENHA, gerar_pfx
    from tests.test_transporte_schemas import TestMDFeIn

    modal = modal_completo()
    modal["veiculo_tracao"]["proprietario"] = proprietario_da_tracao()
    modal["antt"]["contratantes"] = [{"cnpj": "11222333000181"}]
    pedido = {
        **TestMDFeIn().base(),
        **documento_prestador(modal_rodoviario=modal),
        "tipo_transportador": "1",
        "uf_fim": "SP",
        "ufs_percurso": ["MG"],
    }
    certificado = CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())
    assinado = gerar_assinado(MDFeIn(**pedido).para_dominio(ambiente="2"), certificado)
    ns = "http://www.portalfiscal.inf.br/mdfe"
    proc = etree.Element(f"{{{ns}}}mdfeProc", nsmap={None: ns}, versao="3.00")
    proc.append(etree.fromstring(assinado))
    proc.append(
        etree.fromstring(
            f'<protMDFe xmlns="{ns}" versao="3.00"><infProt><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
            f"<chMDFe>{pedido['chave']}</chMDFe><dhRecbto>2026-11-26T12:05:00-03:00</dhRecbto>"
            "<nProt>152260000000001</nProt><cStat>100</cStat><xMotivo>Autorizado</xMotivo>"
            "</infProt></protMDFe>"
        )
    )
    return etree.tostring(proc)


class TestXmlDoGerador:
    """O DAMDFE lê o XML do próprio gerador, não só o construtor de teste.

    O defeito antigo: o leitor procurava `ide/modTransp` (nome do CT-e) e `infPercurso/UFPerc`; o leiaute do MDF-e
    é `ide/modal` e `infPercurso/UFPer`, e o campo "modal" saía vazio.
    """

    def test_campos_da_figura_2_7_1(self, proc: bytes) -> None:
        dados = extrair_damdfe(proc)
        assert dados.modal == "1-Rodoviário"
        assert dados.ufs_percurso == ["MG"]
        assert dados.tipo_transportador == "1-ETC"
        assert dados.rntrc == "12345678"
        # Tração de terceiro: RNTRC do proprietário; reboques com o RNTRC do respectivo proprietário.
        assert dados.rntrc_tracao == "55667788"
        assert dados.reboques == [("DEF4G56", "87654321"), ("GHI7J89", "11223344")]
        assert dados.vale_pedagio == [
            ("11.444.777/0001-61", "22.333.444/0001-81", "998877"),
            ("246.813.579-28", "22.333.444/0001-81", ""),
            ("", "22.333.444/0001-81", ""),
        ]
        assert dados.quantidade_cte == "2"
        assert dados.ausentes == []

    def test_pdf_imprime_veiculos_e_vale_pedagio_e_nao_seguro_nem_produto(
        self, proc: bytes
    ) -> None:
        """Seguro e produto predominante não estão na figura 2.7.1 do Anexo II: não são impressos."""
        corpo = texto(gerar_damdfe(extrair_damdfe(proc)))
        assert "1-Rodoviário" in corpo
        assert "REBOQUE DEF4G56 RNTRC 87654321" in corpo
        assert "VALE-PEDÁGIO" in corpo
        assert "11.444.777/0001-61 / 22.333.444/0001-81 / 998877" in corpo
        assert "— / 22.333.444/0001-81 / —" in corpo
        assert "SEGURADORA DE TESTE" not in corpo
        assert "ELETRONICOS DIVERSOS" not in corpo

    def test_reboque_e_dispositivo_vazios_nao_entram(self, proc: bytes) -> None:
        from lxml import etree

        raiz = etree.fromstring(proc)
        ns = "{http://www.portalfiscal.inf.br/mdfe}"
        for caminho in (f".//{ns}veicReboque/{ns}placa", f".//{ns}disp/{ns}CNPJForn"):
            for elemento in raiz.iterfind(caminho):
                elemento.text = ""
        dados = extrair_damdfe(etree.tostring(raiz))
        assert dados.reboques == []
        assert dados.vale_pedagio == []
        assert "VALE-PEDÁGIO" not in texto(gerar_damdfe(dados))
