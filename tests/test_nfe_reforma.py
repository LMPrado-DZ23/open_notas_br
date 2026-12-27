"""Reforma tributária na NF-e: grupo `IBSCBS` gerado e **validado no XSD oficial**.

Este arquivo substitui `test_nfe_reforma_sem_fonte.py`, que prendia a **recusa**. A recusa era correta enquanto
faltava o leiaute; agora o leiaute está no repositório (PL 010h v1.03, XSD byte-idêntico ao que já havia) e o grupo é
gerado. Teste que só afirma "não emite" viraria mentira — então ele foi trocado por um que prova o contrário, e mais:
que o XML **passa no XSD**.

O que ESTE teste fixa, e que o XSD ensinou na prática:

- decimal com **ponto**, não vírgula (`TDec_0302_04RTC` tem `pattern` com `\\.`);
- no totalizador, `gIBS` agrupa por ente (`gIBSUF`/`gIBSMun`), diferente do item;
- `vDif`, `vDevTrib`, `vCredPres` e `vCredPresCondSus` são **obrigatórios** no total, mesmo valendo zero.

Sem esses três detalhes o XML é recusado — cada um foi descoberto por uma falha de validação, não por leitura.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from app.certificates.cofre import CertificadoA1
from app.nfe.assinatura import assinar_nfe
from app.nfe.base import Destinatario, Emitente, Item, NotaFiscal
from app.nfe.gerador import gerar_nfe
from app.nfe.reforma import (
    MOTIVO,
    ReformaInvalida,
    ReformaSemFonte,
    TributoReforma,
    montar_grupo,
    montar_total,
    recusar_sem_fonte,
)
from app.nfe.validacao import validar_xml
from lxml import etree

from tests.nfe_comum import ITEM_DOMINIO, NOTA_DOMINIO
from tests.test_fase2_certificado import SENHA, gerar_pfx

NS = "http://www.portalfiscal.inf.br/nfe"
EMITENTE = Emitente(
    cnpj="11222333000181",
    nome="Emitente Teste",
    ie="1234567890",
    crt="3",
    logradouro="Rua A",
    numero="1",
    bairro="Centro",
    municipio="Goiania",
    codigo_municipio="5208707",
    uf="GO",
    cep="74000000",
)
DESTINATARIO = Destinatario(
    documento="11144477735",
    ind_ie_dest="9",
    nome="Consumidor Teste",
    logradouro="Rua B",
    numero="2",
    bairro="Centro",
    municipio="Goiania",
    codigo_municipio="5208707",
    uf="GO",
    cep="74000000",
)


def tributo(**extra: object) -> TributoReforma:
    base: dict[str, object] = {
        "cst": "000",
        "c_class_trib": "000001",
        "base": Decimal("1000"),
        "p_ibs_uf": Decimal("0.05"),
        "p_ibs_mun": Decimal("0.05"),
        "p_cbs": Decimal("0.9"),
    }
    base.update(extra)
    return TributoReforma(**base)  # type: ignore[arg-type]


def nota(reforma: TributoReforma | None) -> NotaFiscal:
    item = Item(
        codigo="P1",
        **ITEM_DOMINIO,
        descricao="Produto Teste",
        ncm="12345678",
        cfop="5102",
        unidade="UN",
        quantidade=Decimal("1"),
        valor_unitario=Decimal("1000"),
        valor_total=Decimal("1000"),
        cst="00",
        reforma=reforma,
    )
    return NotaFiscal(
        numero=1,
        serie=1,
        **NOTA_DOMINIO,
        emitente=EMITENTE,
        destinatario=DESTINATARIO,
        itens=[item],
        ambiente="2",
    )


@pytest.fixture(scope="module")
def certificado():
    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


class TestValidacaoNoXsd:
    def test_nfe_com_ibscbs_passa_no_xsd(self, certificado) -> None:
        """Prova central da F6: o grupo e o totalizador são aceitos pelo leiaute oficial."""
        xml = assinar_nfe(gerar_nfe(nota(tributo())), certificado)
        validar_xml(xml, arquivo="nfe_v4.00.xsd")

    def test_sem_reforma_continua_valendo(self, certificado) -> None:
        """Item sem IBS/CBS segue válido: o grupo é opcional no leiaute."""
        xml = assinar_nfe(gerar_nfe(nota(None)), certificado)
        validar_xml(xml, arquivo="nfe_v4.00.xsd")
        assert b"IBSCBS" not in xml


class TestGrupo:
    def test_estrutura(self) -> None:
        raiz = etree.fromstring(gerar_nfe(nota(tributo())))
        grupo = raiz.find(f".//{{{NS}}}IBSCBS")
        assert grupo is not None
        assert grupo.find(f"{{{NS}}}CST").text == "000"  # type: ignore[union-attr]
        assert grupo.find(f"{{{NS}}}cClassTrib").text == "000001"  # type: ignore[union-attr]

    def test_valores_calculados(self) -> None:
        raiz = etree.fromstring(gerar_nfe(nota(tributo())))
        ibs = raiz.find(f".//{{{NS}}}IBSCBS/{{{NS}}}gIBSCBS")
        assert ibs.find(f"{{{NS}}}vBC").text == "1000.00"  # type: ignore[union-attr]
        assert ibs.find(f"{{{NS}}}gIBSUF/{{{NS}}}vIBSUF").text == "0.50"  # type: ignore[union-attr]
        assert ibs.find(f"{{{NS}}}gIBSMun/{{{NS}}}vIBSMun").text == "0.50"  # type: ignore[union-attr]
        assert ibs.find(f"{{{NS}}}vIBS").text == "1.00"  # type: ignore[union-attr]
        assert ibs.find(f"{{{NS}}}gCBS/{{{NS}}}vCBS").text == "9.00"  # type: ignore[union-attr]

    def test_aliquota_com_ponto_nao_virgula(self) -> None:
        """`TDec_0302_04RTC` tem `pattern` com ponto: vírgula faz o XSD recusar."""
        raiz = etree.fromstring(gerar_nfe(nota(tributo())))
        aliquota = raiz.find(f".//{{{NS}}}IBSCBS/{{{NS}}}gIBSCBS/{{{NS}}}gIBSUF/{{{NS}}}pIBSUF")
        assert aliquota.text == "0.0500"  # type: ignore[union-attr]

    def test_ind_doacao_quando_informado(self) -> None:
        raiz = etree.fromstring(gerar_nfe(nota(tributo(ind_doacao="1"))))
        assert raiz.find(f".//{{{NS}}}IBSCBS/{{{NS}}}indDoacao").text == "1"  # type: ignore[union-attr]


class TestTotalizador:
    def test_agrupa_por_ente(self) -> None:
        raiz = etree.fromstring(gerar_nfe(nota(tributo())))
        total = raiz.find(f".//{{{NS}}}total/{{{NS}}}IBSCBSTot")
        assert total is not None
        assert total.find(f"{{{NS}}}vBCIBSCBS").text == "1000.00"  # type: ignore[union-attr]
        assert total.find(f"{{{NS}}}gIBS/{{{NS}}}gIBSUF/{{{NS}}}vIBSUF").text == "0.50"  # type: ignore[union-attr]
        assert total.find(f"{{{NS}}}gIBS/{{{NS}}}gIBSMun/{{{NS}}}vIBSMun").text == "0.50"  # type: ignore[union-attr]
        assert total.find(f"{{{NS}}}gCBS/{{{NS}}}vCBS").text == "9.00"  # type: ignore[union-attr]

    def test_campos_obrigatorios_zerados(self) -> None:
        """`vDif`, `vDevTrib` e `vCredPres` são obrigatórios no total mesmo valendo zero."""
        raiz = etree.fromstring(gerar_nfe(nota(tributo())))
        total = raiz.find(f".//{{{NS}}}total/{{{NS}}}IBSCBSTot")
        for caminho in (
            f"{{{NS}}}gIBS/{{{NS}}}gIBSUF/{{{NS}}}vDif",
            f"{{{NS}}}gIBS/{{{NS}}}gIBSMun/{{{NS}}}vDevTrib",
            f"{{{NS}}}gIBS/{{{NS}}}vCredPres",
            f"{{{NS}}}gCBS/{{{NS}}}vCredPresCondSus",
        ):
            assert total.find(caminho).text == "0.00", caminho  # type: ignore[union-attr]

    def test_soma_de_dois_itens(self) -> None:
        itens = [
            Item(
                codigo=f"P{i}",
                **ITEM_DOMINIO,
                descricao=f"Produto {i}",
                ncm="12345678",
                cfop="5102",
                unidade="UN",
                quantidade=Decimal("1"),
                valor_unitario=Decimal("500"),
                valor_total=Decimal("500"),
                cst="00",
                reforma=tributo(base=Decimal("500")),
            )
            for i in (1, 2)
        ]
        nf = NotaFiscal(
            numero=1,
            serie=1,
            **NOTA_DOMINIO,
            emitente=EMITENTE,
            destinatario=DESTINATARIO,
            itens=itens,
            ambiente="2",
        )
        raiz = etree.fromstring(gerar_nfe(nf))
        total = raiz.find(f".//{{{NS}}}total/{{{NS}}}IBSCBSTot")
        assert total.find(f"{{{NS}}}vBCIBSCBS").text == "1000.00"  # type: ignore[union-attr]
        assert total.find(f"{{{NS}}}gIBS/{{{NS}}}vIBS").text == "1.00"  # type: ignore[union-attr]


class TestDadosInvalidos:
    @pytest.mark.parametrize("cst", ["00", "0000", "abc"])
    def test_cst_fora_do_padrao(self, cst: str) -> None:
        with pytest.raises(ReformaInvalida, match="CST"):
            tributo(cst=cst)

    @pytest.mark.parametrize("classe", ["1", "1234567", "abcdef"])
    def test_cclasstrib_fora_do_padrao(self, classe: str) -> None:
        with pytest.raises(ReformaInvalida, match="cClassTrib"):
            tributo(c_class_trib=classe)

    def test_base_negativa(self) -> None:
        with pytest.raises(ReformaInvalida, match="base"):
            tributo(base=Decimal("-1"))

    @pytest.mark.parametrize("campo", ["p_ibs_uf", "p_ibs_mun", "p_cbs"])
    def test_aliquota_fora_da_faixa(self, campo: str) -> None:
        with pytest.raises(ReformaInvalida, match="entre 0 e 100"):
            tributo(**{campo: Decimal("101")})

    def test_ind_doacao_invalido(self) -> None:
        with pytest.raises(ReformaInvalida, match="indDoacao"):
            tributo(ind_doacao="2")


class TestFlagDaNota:
    def test_flag_com_item_sem_reforma_recusa(self) -> None:
        """`incluir_ibscbs` ligado significa "todos os itens com reforma": item sem dados não passa calado."""
        nf = nota(None)
        nf.incluir_ibscbs = True
        with pytest.raises(ReformaSemFonte, match="CST e cClassTrib"):
            nf.validar()

    def test_flag_com_todos_os_itens_gera(self) -> None:
        nf = nota(tributo())
        nf.incluir_ibscbs = True
        nf.validar()  # não levanta
        assert b"IBSCBS" in gerar_nfe(nf)


class TestCompatibilidade:
    def test_recusa_mantida_para_quem_pede_sem_dados(self) -> None:
        """O nome e o texto da recusa continuam para quem já trata a exceção."""
        with pytest.raises(ReformaSemFonte, match="CST e cClassTrib"):
            recusar_sem_fonte()
        assert "NT 2025.002" in MOTIVO

    def test_montar_grupo_exige_pai(self) -> None:
        pai = etree.Element(f"{{{NS}}}imposto", nsmap={None: NS})
        grupo = montar_grupo(pai, tributo(), ns=f"{{{NS}}}")
        assert grupo.tag == f"{{{NS}}}IBSCBS"

    def test_montar_total_vazio_devolve_none(self) -> None:
        pai = etree.Element(f"{{{NS}}}total", nsmap={None: NS})
        assert montar_total(pai, [], ns=f"{{{NS}}}") is None
