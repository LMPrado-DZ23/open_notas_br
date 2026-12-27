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

import re
from io import BytesIO
from pathlib import Path

import pytest
from app.danfe.formatos import quebrar
from app.danfse.parser import parse_danfse
from app.danfse.render import _caber, gerar_danfse
from pypdf import PdfReader
from reportlab.pdfbase.pdfmetrics import stringWidth

from notasbr.erros import XmlInvalido

CHAVE = "35503081234567890123456789012345678901234567890123"
CNPJ_PRESTADOR = "11222333000181"
NOME_PRESTADOR = "BARBEARIA CENTRO LTDA"
NOME_TOMADOR = "CLIENTE EXEMPLO DA SILVA"

FIXTURE = Path(__file__).with_name("fixtures") / "danfse_oracle.xml"
FIXTURE_PRE_NT009 = FIXTURE.with_name("danfse_oracle_pre_nt009.xml")
NFSE_XML = FIXTURE.read_text(encoding="utf-8")
_LOGRADOURO = "<xLgr>Rua Exemplo</xLgr><nro>10</nro><xBairro>Centro</xBairro>"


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
        assert dados.issqn.base_calculo == "70,00"
        assert dados.issqn.valor == "3,50"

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
        assert dados.ibscbs.base_calculo == "81,50"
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
        # cNBS é opcional no XSD e a fixture não traz: vira aviso no rodapé, não falha.
        assert dados.ausentes == ["servico_nbs"]
        assert dados.ibscbs.cst_class == "200 / 200028"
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


class TestLeiauteCompleto:
    """Campos que o gerador oficial imprime e que o nosso passou a ler (NT 008 v1.02).

    O oráculo oficial (`test_danfse_oraculo_oficial.py`) compara tudo isto quando `go` existe; aqui
    ficam as asserções que não dependem dele.
    """

    def test_cabecalho_qr_code_e_identificacao(self) -> None:
        dados = parse_danfse(NFSE_XML)
        assert dados.local_emissao == "São Paulo"
        assert dados.tipo_ambiente == "2"
        assert dados.emitente == "1"
        assert dados.qr_code_url == (
            f"https://www.nfse.gov.br/ConsultaPublica/?tpc=1&chave={CHAVE}"
        )

    def test_municipio_uf_e_cep_das_partes(self) -> None:
        """Nome e UF pelo código IBGE (NT 008); a UF do emitente vem do próprio XML."""
        dados = parse_danfse(NFSE_XML)
        assert dados.tomador is not None and dados.intermediario is not None
        prestador, tomador, intermediario = dados.prestador, dados.tomador, dados.intermediario
        assert (prestador.codigo_municipio, prestador.municipio, prestador.uf, prestador.cep) == (
            "3550308",
            "São Paulo",
            "SP",
            "01001000",
        )
        assert (tomador.municipio, tomador.uf, tomador.cep) == ("São Paulo", "SP", "04180112")
        assert (intermediario.municipio, intermediario.uf) == ("Belo Horizonte", "MG")

    def test_uf_do_emitente_no_xml_prevalece_sobre_a_tabela(self) -> None:
        outra = NFSE_XML.replace("<UF>SP</UF>", "<UF>RJ</UF>")
        assert parse_danfse(outra).prestador.uf == "RJ"

    def test_municipio_fora_da_tabela_do_ibge_fica_so_com_o_codigo(self) -> None:
        fora = NFSE_XML.replace("<cMun>3106200</cMun>", "<cMun>9999999</cMun>")
        intermediario = parse_danfse(fora).intermediario
        assert intermediario is not None
        assert (intermediario.codigo_municipio, intermediario.municipio, intermediario.uf) == (
            "9999999",
            "",
            "",
        )

    def test_simples_nacional_do_prestador(self) -> None:
        dados = parse_danfse(NFSE_XML)
        assert (dados.prestador.opcao_simples, dados.prestador.regime_simples) == ("3", "2")

    def test_destinatario_da_nt009_em_infdps(self) -> None:
        dados = parse_danfse(NFSE_XML)
        assert dados.destinatario is not None
        assert dados.destinatario.documento == "11222333000262"
        assert dados.destinatario.endereco == "Rua do Destino Exemplo, 50, Loja 2, Centro"
        assert (dados.destinatario.municipio, dados.destinatario.uf) == ("Rio de Janeiro", "RJ")
        assert dados.destinatario_e_tomador is False

    def test_destinatario_do_leiaute_anterior_em_ibscbs(self) -> None:
        dados = parse_danfse(FIXTURE_PRE_NT009.read_text(encoding="utf-8"))
        assert dados.destinatario is not None
        assert dados.destinatario.nome == "ALUNO EXEMPLO DE SOUZA"
        assert dados.destinatario.inscricao_municipal == ""

    def test_ind_dest_zero_sem_dest_e_o_proprio_tomador(self) -> None:
        sem_dest = re.sub(r"<dest>.*?</dest>", "", NFSE_XML, flags=re.S).replace(
            "<indDest>1</indDest>", "<indDest>0</indDest>"
        )
        dados = parse_danfse(sem_dest)
        assert dados.destinatario is None
        assert dados.destinatario_e_tomador is True

    def test_sem_dest_e_ind_dest_um_fica_nao_identificado(self) -> None:
        dados = parse_danfse(re.sub(r"<dest>.*?</dest>", "", NFSE_XML, flags=re.S))
        assert (dados.destinatario, dados.destinatario_e_tomador) == (None, False)

    def test_dest_com_o_documento_do_tomador_vira_mensagem(self) -> None:
        igual = NFSE_XML.replace("<CNPJ>11222333000262</CNPJ>", "<CPF>11144477735</CPF>")
        dados = parse_danfse(igual)
        assert (dados.destinatario, dados.destinatario_e_tomador) == (None, True)

    def test_dest_e_tomador_sem_documento_nao_sao_o_mesmo(self) -> None:
        """Dois documentos vazios (`cNaoNIF`, ex.: no exterior) não provam que é a mesma pessoa."""
        sem_documento = NFSE_XML.replace("<CPF>11144477735</CPF>", "<cNaoNIF>1</cNaoNIF>").replace(
            "<CNPJ>11222333000262</CNPJ>", "<cNaoNIF>1</cNaoNIF>"
        )
        dados = parse_danfse(sem_documento)
        assert dados.tomador is not None and dados.tomador.documento == ""
        assert dados.destinatario is not None
        assert dados.destinatario.nome == "DESTINATARIO EXEMPLO LTDA"
        assert dados.destinatario_e_tomador is False

    def test_servico_e_incidencia_por_extenso(self) -> None:
        dados = parse_danfse(FIXTURE_PRE_NT009.read_text(encoding="utf-8"))
        assert dados.codigo_tributacao_municipal == "001"
        # NT 008: a descrição municipal (`xTribMun`) prevalece sobre a nacional.
        assert dados.descricao_tributacao == "Cursos livres de capacitação profissional."
        assert (
            dados.local_prestacao_nome,
            dados.local_prestacao_uf,
            dados.local_prestacao_pais,
        ) == ("São Paulo", "SP", "BR")
        assert (
            dados.issqn.municipio_incidencia,
            dados.issqn.uf_incidencia,
            dados.issqn.pais_incidencia,
        ) == ("São Paulo", "SP", "BR")

    def test_pais_informado_no_xml_prevalece(self) -> None:
        exterior = NFSE_XML.replace(
            "<locPrest><cLocPrestacao>3550308</cLocPrestacao></locPrest>",
            "<locPrest><cPaisPrestacao>us</cPaisPrestacao></locPrest>",
        ).replace(
            "<tribISSQN>1</tribISSQN>", "<tribISSQN>1</tribISSQN><cPaisResult>AR</cPaisResult>"
        )
        dados = parse_danfse(exterior)
        assert (dados.local_prestacao_uf, dados.local_prestacao_pais) == ("", "US")
        assert dados.issqn.pais_incidencia == "AR"

    def test_sem_municipio_nem_pais_nao_inventa_brasil(self) -> None:
        sem = NFSE_XML.replace("<cLocIncid>3550308</cLocIncid>", "")
        assert parse_danfse(sem).issqn.pais_incidencia == ""

    def test_issqn_suspensao_beneficio_e_ajuste_da_bc(self) -> None:
        issqn = parse_danfse(NFSE_XML).issqn
        assert (issqn.tipo_suspensao, issqn.processo_suspensao) == (
            "2",
            "123456789012345678901234567890",
        )
        assert (issqn.beneficio_municipal, issqn.calculo_bm) == ("3", "10,00")
        assert issqn.total_deducoes == "10,00"  # vAjusteBCISSQN 5,00 + vCalcAjusteBCISSQN 5,00
        assert issqn.regime_especial == "0"

    def test_beneficio_informado_so_na_dps(self) -> None:
        sem_sefin = NFSE_XML.replace("<vCalcBM>10.00</vCalcBM>", "").replace(
            "<vCalcAjusteBCISSQN>5.00</vCalcAjusteBCISSQN>", ""
        )
        issqn = parse_danfse(sem_sefin).issqn
        assert (issqn.calculo_bm, issqn.total_deducoes) == ("10,00", "5,00")

    def test_imunidade_e_deducoes_do_leiaute_anterior(self) -> None:
        issqn = parse_danfse(FIXTURE_PRE_NT009.read_text(encoding="utf-8")).issqn
        assert (issqn.trib_issqn, issqn.tipo_imunidade, issqn.total_deducoes) == ("2", "3", "20,00")

    def test_pis_cofins_proprios(self) -> None:
        federal = parse_danfse(FIXTURE_PRE_NT009.read_text(encoding="utf-8")).federal
        assert (federal.pis_debito, federal.cofins_debito) == ("1,24", "5,70")
        assert (federal.contribuicoes_retidas, federal.ret_pis_cofins) == ("1,90", "2")

    def test_pis_cofins_retidos_nao_sao_debito_proprio(self) -> None:
        """NT 008 v1.03.01, página 20 (`tpRetPisCofins = 1`): soma nas contribuições retidas; o débito próprio é zero."""
        xml = FIXTURE_PRE_NT009.read_text(encoding="utf-8").replace(
            "<tpRetPisCofins>2</tpRetPisCofins>", "<tpRetPisCofins>1</tpRetPisCofins>"
        )
        federal = parse_danfse(xml).federal
        assert (federal.pis_debito, federal.cofins_debito) == ("0,00", "0,00")
        assert federal.contribuicoes_retidas == "8,84"

    def test_ibscbs_localidade_reducoes_e_aliquotas_efetivas(self) -> None:
        ibscbs = parse_danfse(FIXTURE_PRE_NT009.read_text(encoding="utf-8")).ibscbs
        assert ibscbs.indicador_operacao == "100301"
        assert (
            ibscbs.codigo_localidade_incidencia,
            ibscbs.nome_localidade_incidencia,
            ibscbs.uf_localidade_incidencia,
        ) == ("3550308", "São Paulo", "SP")
        assert (
            ibscbs.reducao_aliquota_uf,
            ibscbs.reducao_aliquota_mun,
            ibscbs.reducao_aliquota_cbs,
        ) == ("60.00", "60.00", "60.00")
        assert (
            ibscbs.aliquota_efetiva_uf,
            ibscbs.aliquota_efetiva_mun,
            ibscbs.aliquota_efetiva_cbs,
        ) == ("0.04", "0.00", "0.36")

    def test_informacoes_complementares_na_ordem_da_nt(self) -> None:
        assert parse_danfse(NFSE_XML).informacoes_complementares == [
            "Inf. Cont.: Atendimento agendado pelo aplicativo.",
            "Doc. Ref.: REF-2026-7",
            "Inf. Obra - Cód. Obra: OBRA-42",
            "Insc. Imob.: IMOB-0001",
            "Núm. Ped.: PED-123",
            "Item Ped.: 1, 2",
            "Inf. A. T. Mun.: Mensagem fictícia da administração tributária municipal.",
        ]
        anterior = parse_danfse(FIXTURE_PRE_NT009.read_text(encoding="utf-8"))
        assert anterior.informacoes_complementares == [
            "NFS-e Subst.: 35503082114447770001610000000000000000000000000006",
            "Cod. Evt.: EVT-2026-11",
            "Doc. Tec.: DOC-TEC-55",
        ]

    @pytest.mark.parametrize(
        ("identificacao", "impresso"),
        [
            ("<cCIB>1A2B3C4D</cCIB>", "Inf. Obra - CIB: 1A2B3C4D"),
            (f"<end><CEP>01001000</CEP>{_LOGRADOURO}</end>", "Inf. Obra - CEP: 01001000"),
            (
                "<end><endExt><cEndPost>1000-205</cEndPost><xCidade>Cidade Exemplo</xCidade>"
                f"<xEstProvReg>Região Exemplo</xEstProvReg></endExt>{_LOGRADOURO}</end>",
                "Inf. Obra - CEP Ext.: 1000-205",
            ),
        ],
    )
    def test_obra_sem_cno_sai_com_a_identificacao_que_o_xml_traz(
        self, identificacao: str, impresso: str
    ) -> None:
        """NT 008 v1.03.01, página 23, nota 9: `cObra`, `cCIB` ou endereço (`xs:choice` de `TCInfoObra`)."""
        xml = _trocado("<cObra>OBRA-42</cObra>", identificacao)
        itens = parse_danfse(xml).informacoes_complementares
        assert itens[2:4] == [impresso, "Insc. Imob.: IMOB-0001"]
        assert f"{impresso} | Insc. Imob.: IMOB-0001 | Núm. Ped.:" in _texto_de(xml)[0]

    def test_imoveis_da_operacao_saem_todos(self) -> None:
        """NT 008 v1.03.01, páginas 22 e 23 (nota 10): CIB ou CEP de cada unidade, e a inscrição depois da obra e do
        imóvel."""
        unidades = (
            "<gUnidImob><inscImobFisc>IMOB-0002</inscImobFisc><cCIB>1A2B3C4D</cCIB></gUnidImob>"
            f"<gUnidImob><end><CEP>01001000</CEP>{_LOGRADOURO}</end></gUnidImob>"
            "<gUnidImob><inscImobFisc>IMOB-0003</inscImobFisc><cCIB>5E6F7G8H</cCIB></gUnidImob>"
        )
        xml = _trocado(
            "<cIndOp>100301</cIndOp>\n          <valores>",
            f"<cIndOp>100301</cIndOp><imovel><cMun>3550308</cMun>{unidades}</imovel><valores>",
        )
        esperado = [
            "Inf. Obra - Cód. Obra: OBRA-42",
            "Inf. Imóvel - CIB: 1A2B3C4D, 5E6F7G8H",
            "Inf. Imóvel - CEP: 01001000",
            "Insc. Imob.: IMOB-0001, IMOB-0002, IMOB-0003",
        ]
        assert parse_danfse(xml).informacoes_complementares[2:6] == esperado
        assert " | ".join(esperado) in _texto_de(xml)[0]

    def test_item_de_pedido_vazio_nao_entra(self) -> None:
        vazio = NFSE_XML.replace("<xItemPed>2</xItemPed>", "<xItemPed></xItemPed>")
        assert "Item Ped.: 1" in parse_danfse(vazio).informacoes_complementares

    def test_tributos_aproximados_em_valor_e_em_percentual(self) -> None:
        valor = parse_danfse(NFSE_XML).tributos_aproximados
        assert (valor.federal, valor.estadual, valor.municipal) == ("R$ 5,10", "R$ 0,00", "R$ 3,50")
        anterior = parse_danfse(FIXTURE_PRE_NT009.read_text(encoding="utf-8"))
        percentual = anterior.tributos_aproximados
        assert (percentual.federal, percentual.estadual, percentual.municipal) == (
            "16,45%",
            "0,00%",
            "0,00%",
        )

    def test_tributos_aproximados_sem_valor_ficam_vazios(self) -> None:
        sem = re.sub(
            r"<vTotTrib>.*?</vTotTrib>", "<indTotTrib>0</indTotTrib>", NFSE_XML, flags=re.S
        )
        aproximados = parse_danfse(sem).tributos_aproximados
        assert (aproximados.federal, aproximados.estadual, aproximados.municipal) == ("", "", "")

    def test_tributo_aproximado_ausente_no_grupo_fica_vazio(self) -> None:
        sem_estadual = NFSE_XML.replace("<vTotTribEst>0.00</vTotTribEst>", "")
        assert parse_danfse(sem_estadual).tributos_aproximados.estadual == ""

    def test_elemento_vazio_conta_como_ausente(self) -> None:
        vazio = NFSE_XML.replace("<xLocEmi>São Paulo</xLocEmi>", "<xLocEmi> </xLocEmi>")
        assert parse_danfse(vazio).local_emissao == ""

    def test_valor_nao_numerico_sai_como_esta(self) -> None:
        estranho = NFSE_XML.replace("<vLiq>83.72</vLiq>", "<vLiq>n/d</vLiq>")
        assert parse_danfse(estranho).totais.valor_liquido == "n/d"

    def test_sem_infnfse_nao_ha_chave_nem_qr_code(self) -> None:
        dados = parse_danfse('<NFSe xmlns="http://www.sped.fazenda.gov.br/nfse"><outro/></NFSe>')
        assert (dados.chave_acesso, dados.qr_code_url) == ("", "")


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
        assert "11.222.333/0001-81" in texto
        assert CNPJ_PRESTADOR not in texto

    def test_tomador_aparece(self, texto: str) -> None:
        assert NOME_TOMADOR in texto

    def test_numero_e_competencia(self, texto: str) -> None:
        assert "152" in texto
        assert "25/11/2026" in texto
        assert "2026-11-25" not in texto

    def test_servico_aparece(self, texto: str) -> None:
        assert "Corte de cabelo masculino" in texto
        assert "06.01.01" in texto

    def test_secao_ibscbs_renderizada(self, texto: str) -> None:
        assert "NÃO INFORMADO" not in texto
        assert "0,73" in texto, "valor de CBS do XML deve aparecer no PDF"
        assert "0,08" in texto, "total do IBS do XML deve aparecer no PDF"
        assert "81,50" in texto, "base do IBS/CBS do XML deve aparecer no PDF"

    def test_valores_no_formato_brasileiro(self, texto: str) -> None:
        assert "85,00" in texto
        assert "83,72" in texto

    def test_valores_apurados_aparecem(self, texto: str) -> None:
        assert "ISSQN apurado" in texto
        assert "3,50" in texto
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


def _texto_de(xml: str) -> tuple[str, int]:
    """Texto colapsado do PDF gerado para o XML e a quantidade de páginas."""
    paginas = PdfReader(BytesIO(gerar_danfse(parse_danfse(xml)))).pages
    texto = " ".join(pagina.extract_text() or "" for pagina in paginas)
    return " ".join(texto.split()), len(paginas)


def _trocado(antes: str, depois: str) -> str:
    assert antes in NFSE_XML
    return NFSE_XML.replace(antes, depois)


class TestLeiauteImpresso:
    """O que o leiaute completo imprime (os valores em si são conferidos contra o oficial)."""

    def test_cabecalho_com_municipio_qr_code_e_aviso_de_homologacao(self, texto: str) -> None:
        colapsado = " ".join(texto.split())
        assert "Município: São Paulo / SP" in colapsado
        assert "NFS-e SEM VALIDADE JURÍDICA" in colapsado
        assert f"https://www.nfse.gov.br/ConsultaPublica/?tpc=1&chave={CHAVE}" in colapsado
        assert "A autenticidade desta NFS-e pode ser verificada" in colapsado

    def test_producao_nao_leva_aviso_de_homologacao(self) -> None:
        texto, _ = _texto_de(NFSE_XML.replace("<tpAmb>2</tpAmb>", "<tpAmb>1</tpAmb>"))
        assert "SEM VALIDADE" not in texto

    def test_partes_com_municipio_uf_e_cep(self, texto: str) -> None:
        colapsado = " ".join(texto.split())
        for trecho in (
            "Rio de Janeiro / RJ",
            "3304557 / 20.040-002",
            "Belo Horizonte / MG",
            "INTERMEDIARIO EXEMPLO DOS SANTOS",
            "DESTINATARIO EXEMPLO LTDA",
        ):
            assert trecho in colapsado, trecho

    def test_campo_vazio_sai_com_traco(self, texto: str) -> None:
        """NT 008, nota 12: campo sem informação no XML é preenchido com traço."""
        assert "Código de tributação municipal -" in " ".join(texto.split())

    def test_informacoes_complementares_e_linha_da_lei_12741(self, texto: str) -> None:
        colapsado = " ".join(texto.split())
        assert "Item Ped.: 1, 2 | Inf. A. T. Mun.:" in colapsado
        assert "Federais: R$ 5,10; Estaduais: R$ 0,00; Municipais: R$ 3,50;" in colapsado

    def test_mensagens_das_partes_nao_identificadas(self) -> None:
        sem_partes = re.sub(r"<(dest|interm|toma)>.*?</\1>", "", NFSE_XML, flags=re.S)
        texto, _ = _texto_de(sem_partes)
        assert "TOMADOR/ADQUIRENTE DA OPERAÇÃO NÃO IDENTIFICADO NA NFS-e" in texto
        assert "DESTINATÁRIO DA OPERAÇÃO NÃO IDENTIFICADO NA NFS-e" in texto
        assert "INTERMEDIÁRIO DA OPERAÇÃO NÃO IDENTIFICADO NA NFS-e" in texto

    def test_destinatario_que_e_o_tomador(self) -> None:
        igual = NFSE_XML.replace("<CNPJ>11222333000262</CNPJ>", "<CPF>11144477735</CPF>")
        texto, _ = _texto_de(igual)
        assert "O DESTINATÁRIO É O PRÓPRIO TOMADOR/ADQUIRENTE DA OPERAÇÃO" in texto
        assert "DESTINATARIO EXEMPLO LTDA" not in texto

    def test_pis_cofins_retidos_com_rotulo_de_retido(self) -> None:
        xml = FIXTURE_PRE_NT009.read_text(encoding="utf-8").replace(
            "<tpRetPisCofins>2</tpRetPisCofins>", "<tpRetPisCofins>1</tpRetPisCofins>"
        )
        texto, _ = _texto_de(xml)
        assert "PIS/COFINS Retido" in texto and "8,84" in texto
        assert "1,24" not in texto and "5,70" not in texto

    def test_issqn_nao_sujeito(self) -> None:
        texto, _ = _texto_de(
            NFSE_XML.replace("<tribISSQN>1</tribISSQN>", "<tribISSQN>4</tribISSQN>")
        )
        assert "TRIBUTAÇÃO MUNICIPAL (ISSQN) - OPERAÇÃO NÃO SUJEITA AO ISSQN" in texto

    def test_nome_e_endereco_longos_quebram_linha_sem_cortar(self) -> None:
        """Dado cadastral não some: valor maior que a célula continua na linha de baixo."""
        nome = "CLIENTE COM NOME EMPRESARIAL MUITO LONGO " * 3 + "LTDA"
        endereco = "Travessa " + "Muito Comprida Exemplo " * 10
        email = "cliente.com.um.endereco.de.email.bem.longo@exemplo-de-dominio-extenso.test"
        xml = (
            NFSE_XML.replace("CLIENTE EXEMPLO DA SILVA", nome)
            .replace("<xLgr>Travessa 19 de Agosto</xLgr>", f"<xLgr>{endereco.strip()}</xLgr>")
            .replace("cliente@exemplo.test", email)
        )
        texto, paginas = _texto_de(xml)
        assert paginas == 1
        assert nome in texto
        assert f"{endereco.strip()}, 123, Jardim Maria Estela" in texto
        assert "..." not in texto
        # Palavra maior que a célula (e-mail) quebra por caractere: nenhum pedaço some.
        assert email in texto.replace(" ", "")

    def test_descricao_longa_continua_na_pagina_seguinte(self) -> None:
        """Nada some no pé da página: o conteúdo continua e o rodapé vai para a última."""
        descricao = " ".join(f"item{i:04d}" for i in range(220))
        texto, paginas = _texto_de(NFSE_XML.replace("Corte de cabelo masculino", descricao))
        assert paginas == 2
        assert descricao in texto
        assert texto.endswith("Página 2 de 2")

    def test_paginas_de_continuacao_identificam_o_documento(self) -> None:
        """Toda folha depois da primeira leva chave e aviso de homologação; todas são numeradas."""
        longo = " ".join(f"informacao{i:04d}" for i in range(180))
        xml = NFSE_XML.replace("Atendimento agendado pelo aplicativo.", longo)
        paginas = PdfReader(BytesIO(gerar_danfse(parse_danfse(xml)))).pages
        textos = [" ".join((pagina.extract_text() or "").split()) for pagina in paginas]
        assert len(textos) == 2
        assert "Página 1 de 2" in textos[0]
        assert "continuação" not in textos[0]
        segunda = textos[1]
        assert segunda.startswith("DANFSe — continuação")
        assert "3550 3081 2345 6789 0123 4567 8901 2345 6789 0123 4567 8901 23" in segunda
        assert "NFS-e SEM VALIDADE JURÍDICA" in segunda
        assert "Página 2 de 2" in segunda
        # O texto atravessa a quebra (o rodapé da página 1 fica no meio): nenhuma palavra some.
        juntos = " ".join(textos)
        assert all(palavra in juntos for palavra in longo.split())

    def test_continuacao_em_producao_sem_aviso_de_homologacao(self) -> None:
        longo = " ".join(f"informacao{i:04d}" for i in range(180))
        xml = NFSE_XML.replace("Atendimento agendado pelo aplicativo.", longo).replace(
            "<tpAmb>2</tpAmb>", "<tpAmb>1</tpAmb>"
        )
        paginas = PdfReader(BytesIO(gerar_danfse(parse_danfse(xml)))).pages
        segunda = " ".join((paginas[1].extract_text() or "").split())
        assert segunda.startswith("DANFSe — continuação")
        assert "SEM VALIDADE" not in segunda

    def test_documento_de_uma_pagina_nao_e_numerado(self, texto: str) -> None:
        assert "Página" not in texto

    def test_sem_chave_nao_ha_codigo_de_barras_nem_qr_code(self) -> None:
        sem_chave = NFSE_XML.replace(f' Id="NFS{CHAVE}"', "")
        texto, _ = _texto_de(sem_chave)
        assert "Consulta pública" not in texto
        assert "A autenticidade desta NFS-e" not in texto


FONTE_TESTE = ("Helvetica", 10.0)


def test_linhas_quebra_por_largura_sem_perder_nada() -> None:
    largura = stringWidth("aaaaa", *FONTE_TESTE)
    assert quebrar("", *FONTE_TESTE, largura) == []
    assert quebrar("aa aa aa", *FONTE_TESTE, largura) == ["aa aa", "aa"]
    # Palavra maior que a linha quebra por caractere; o resto continua na mesma linha.
    assert quebrar("a" * 12 + " b", *FONTE_TESTE, largura) == ["aaaaa", "aaaaa", "aa b"]


def test_rotulo_maior_que_a_celula_termina_em_reticencias() -> None:
    """Reticências só para rótulo (o valor quebra linha)."""
    rotulo = "Rótulo comprido demais para a célula"
    cortado = _caber(rotulo, FONTE_TESTE, stringWidth("Rótulo comp...", *FONTE_TESTE))
    assert cortado.endswith("...")
    assert stringWidth(cortado, *FONTE_TESTE) <= stringWidth("Rótulo comp...", *FONTE_TESTE)
    assert _caber("curto", FONTE_TESTE, 1000) == "curto"
