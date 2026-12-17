"""Ramos de módulos fiscais da aplicação: emissão sem dado opcional e valores ilegíveis.

Cada teste aqui afirma um campo do XML gerado, um valor devolvido ou a ausência de uma
chave. O tema comum é o **dado opcional que não veio**: ele não pode virar elemento
vazio no XML, chave nula no dicionário nem telefone inventado.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.cnpj.client import BrasilApiCnpj
from app.cte.gerador import gerar
from app.danfse.render import _linhas
from app.nfe.gerador import gerar_nfe
from app.nfse.errors import extrair_mensagens
from app.tax import classificacoes
from app.tax.classificacoes import Classificacao
from app.tax.rtc import BaseCalculoNfse, calcular_ibscbs
from lxml import etree
from reportlab.pdfbase.pdfmetrics import stringWidth

from notasbr.xml_util import local
from tests.test_cnpj import transporte
from tests.test_cte_gerador import dados as dados_cte
from tests.test_nfe_gerador import nota

NS_NFE = "http://www.portalfiscal.inf.br/nfe"


# ----------------------------------------------------------------------
# RTC (IBS/CBS)
# ----------------------------------------------------------------------
class TestReparticaoIbsCbs:
    def test_aliquota_explicita_nao_inventa_reparticao(self) -> None:
        """Alíquota informada pelo chamador não tem repartição UF/município: o dicionário
        não traz `valor_ibs_uf`, `aliquota_ibs_uf` nem os pares municipais (o valor é
        rateado pela tabela, não pelo cálculo)."""
        resultado = calcular_ibscbs(
            BaseCalculoNfse(valor_servico=Decimal("100.00")),
            ano_fato_gerador=2026,
            aliquota_cbs=Decimal("0.09"),
            aliquota_ibs=Decimal("0.01"),
        )

        dados = resultado.to_dict()

        assert dados["fonte_aliquota"] == "parâmetro explícito"
        assert dados["valor_ibs"] == "1.00"
        assert "valor_ibs_uf" not in dados
        assert "valor_ibs_mun" not in dados
        assert "aliquota_ibs_uf" not in dados
        assert "aliquota_ibs_mun" not in dados

    def test_tabela_do_ano_preenche_a_reparticao(self) -> None:
        """Controle: com a tabela do ano, os quatro campos de repartição aparecem."""
        resultado = calcular_ibscbs(
            BaseCalculoNfse(valor_servico=Decimal("1000.00")), ano_fato_gerador=2026
        )

        dados = resultado.to_dict()

        assert dados["valor_ibs_uf"] == "1.00"
        assert dados["valor_ibs_mun"] == "0.00"
        assert dados["aliquota_ibs_uf"] == "0.0010"
        assert dados["aliquota_ibs_mun"] == "0.0000"


# ----------------------------------------------------------------------
# Catálogo de classificações
# ----------------------------------------------------------------------
class TestVigenciaDoCatalogo:
    def test_versao_mais_recente_vence_mesmo_declarada_antes(self, monkeypatch) -> None:
        """Duas vigências do mesmo código: vale a de início mais recente, qualquer que seja a
        ordem do catálogo. Ordem de arquivo não pode decidir qual regra vale."""
        antiga = Classificacao(
            id="1",
            codigo="0702",
            descricao="versão antiga",
            inicio_vigencia="2025-01-01",
            fim_vigencia="2026-12-31",
        )
        nova = Classificacao(
            id="2",
            codigo="0702",
            descricao="versão nova",
            inicio_vigencia="2026-06-01",
        )
        monkeypatch.setattr(classificacoes, "_carregar", lambda: (nova, antiga))

        vigentes = classificacoes.vigentes_em(date(2026, 11, 28))

        assert [c.id for c in vigentes] == ["2"]
        assert vigentes[0].descricao == "versão nova"


# ----------------------------------------------------------------------
# Geradores de XML
# ----------------------------------------------------------------------
class TestNfeTransportadora:
    def test_transportadora_sem_nome_nao_gera_xnome(self) -> None:
        """CNPJ de transportadora sem nome gera `transporta/CNPJ` e **nenhum** `xNome`: nome
        vazio no XML é recusado pelo XSD (minLength=1)."""
        xml = gerar_nfe(nota(cnpj_transportadora="11222333000181", nome_transportadora=None))

        raiz = etree.fromstring(xml)
        transporta = raiz.find(f".//{{{NS_NFE}}}transp/{{{NS_NFE}}}transporta")

        assert transporta is not None
        assert transporta.find(f"{{{NS_NFE}}}CNPJ") is not None
        assert transporta.find(f"{{{NS_NFE}}}xNome") is None


class TestCteEmitente:
    def test_campos_opcionais_do_emitente_ausentes_nao_geram_elemento(self) -> None:
        """IEST, nome fantasia e regime do IBS/CBS ausentes não viram elemento vazio (o schema recusaria)."""
        dados = dados_cte()
        assert dados.emitente.ie_st is None and dados.emitente.nome_fantasia is None

        raiz = gerar(dados)  # `gerar` devolve o elemento; serializar é do chamador
        emitente = next(elemento for elemento in raiz.iter() if local(elemento.tag) == "emit")
        assert [local(filho.tag) for filho in emitente] == [
            "CNPJ",
            "IE",
            "xNome",
            "enderEmit",
            "CRT",
        ]


# ----------------------------------------------------------------------
# DANFSe — quebra de linha
# ----------------------------------------------------------------------
FONTE = ("Helvetica", 10.0)
LARGURA_40 = stringWidth("X" * 40, *FONTE)


class TestQuebraDeLinha:
    def test_texto_vazio_devolve_uma_linha_vazia(self) -> None:
        """Campo opcional vazio devolve `[""]` (e não lista vazia) para o desenhista manter a
        altura reservada do bloco."""
        assert _linhas("", FONTE, LARGURA_40) == [""]
        assert _linhas("   ", FONTE, LARGURA_40) == [""]

    def test_palavra_longa_nao_perde_nada(self) -> None:
        """Palavra maior que a largura quebra por caractere: nada passa da margem e nada some
        (truncar perderia o texto do serviço)."""
        palavra = "X" * 60

        linhas = _linhas(palavra, FONTE, LARGURA_40)
        assert len(linhas) > 1
        assert "".join(linhas) == palavra


# ----------------------------------------------------------------------
# Consulta de CNPJ
# ----------------------------------------------------------------------
class TestTelefoneDoCnpj:
    async def test_resposta_sem_ddd_nao_inventa_telefone(self) -> None:
        """Fonte que não devolve `ddd_telefone_1` deixa `telefone` nulo — o campo é opcional e
        string vazia viraria telefone fantasma no cadastro."""
        corpo = {
            "razao_social": "EMPRESA EXEMPLO LTDA",
            "situacao_cadastral": 2,
            "descricao_situacao_cadastral": "ATIVA",
        }
        cliente = BrasilApiCnpj(transport=transporte(200, corpo))

        resultado = await cliente.consultar("11222333000181")

        assert resultado.telefone is None
        assert resultado.razao_social == "EMPRESA EXEMPLO LTDA"


# ----------------------------------------------------------------------
# Mensagens da SEFIN
# ----------------------------------------------------------------------
class TestMensagensSefin:
    def test_objeto_nao_reconhecido_nao_para_a_busca_da_proxima_chave(self) -> None:
        """`erro` com objeto sem código nem descrição não é mensagem; a busca segue para
        `message`, que é onde o provedor pôs o texto."""
        mensagens = extrair_mensagens({"erro": {"foo": "bar"}, "message": "falhou na emissão"})

        assert [m.texto() for m in mensagens] == ["falhou na emissão"]

    def test_string_em_branco_nao_para_a_busca_da_proxima_chave(self) -> None:
        """`erro` com string só de espaços é ignorado; `mensagens` responde."""
        mensagens = extrair_mensagens({"erro": "   ", "mensagens": "quebrou"})

        assert [m.texto() for m in mensagens] == ["quebrou"]


class TestLaudoNaoAceitaFaturaDeOutroTenant:
    """A FK garante que a fatura existe, não que é do tenant. Sem checagem, o laudo de A
    apontava documento de B — leituras filtram, mas o dado cross-tenant ficava no banco."""

    async def test_fatura_de_outro_tenant_e_recusada(self, monkeypatch) -> None:
        from app.tax import auditoria_service

        class SessaoSemDono:
            def __init__(self) -> None:
                self.adicionado = None

            async def execute(self, consulta):
                return Resultado(None)

            def add(self, objeto) -> None:
                self.adicionado = objeto

            async def flush(self) -> None:
                return None

        laudo = SimpleNamespace(
            trace_id="t",
            versao_formato="1",
            hash_entrada="a",
            hash_saida="b",
            hash_laudo="c",
            data_emissao=None,
            regras=[],
            tabelas=[],
            para_dict=lambda: {"entrada": {}, "saida": {}},
        )

        with pytest.raises(auditoria_service.ErroDeAuditoria) as erro:
            await auditoria_service.registrar(
                SessaoSemDono(),
                tenant_id=uuid.uuid4(),
                laudo=laudo,
                invoice_id=uuid.uuid4(),
            )

        assert "não pertence ao tenant" in str(erro.value)

    async def test_sem_fatura_nao_consulta_dono(self, monkeypatch) -> None:
        """Laudo de simulação (sem fatura) não deve pagar uma consulta extra."""
        from app.tax import auditoria_service

        class SessaoQueNaoPodeExecutar:
            async def execute(self, consulta):
                raise AssertionError("não deveria consultar o banco sem invoice_id")

            def add(self, objeto):
                self.adicionado = objeto

            async def flush(self) -> None:
                return None

        sessao = SessaoQueNaoPodeExecutar()
        laudo = SimpleNamespace(
            trace_id="t",
            versao_formato="1",
            hash_entrada="a",
            hash_saida="b",
            hash_laudo="c",
            data_emissao=None,
            regras=[],
            tabelas=[],
            para_dict=lambda: {"entrada": {}, "saida": {}},
        )

        await auditoria_service.registrar(sessao, tenant_id=uuid.uuid4(), laudo=laudo)

        assert getattr(sessao, "adicionado", None) is not None


class Resultado:
    def __init__(self, valor):
        self._valor = valor

    def scalar_one_or_none(self):
        return self._valor
