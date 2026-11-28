"""Ramos das regras e do modelo de achado: elemento que não é o esperado e valor ilegível.

Três comportamentos fixados aqui:

1. `ICMS` com filho que não é grupo de ICMS (`ICMS00`, `ICMSSN102`, ...) **não** conta
   como grupo: a nota recebe `TRIB-ICMS-001` em vez de passar sem CST/CSOSN conferido.
2. componente de prestação com `vComp` ilegível não entra na soma; a soma dos
   componentes é comparada com `vTPrest` e a diferença vira aviso — o valor ilegível
   nunca é tratado como zero silencioso.
3. `Achado` sem caminho não imprime chave `caminho` no dicionário (nem `detalhe` vazio).
"""

from __future__ import annotations

from xml.etree import ElementTree as ET

from notasbr import auditar_bytes
from notasbr.modelos import Achado, Severidade
from notasbr.regras.base import Contexto
from notasbr.xml_util import mapa_de_pais, navegar
from tests.construir import cte, nfe, transformar

VALOR_PRESTACAO = "1500.00"


def _substituir_filhos(dados: bytes, caminho: str, tag: str) -> bytes:
    """Esvazia o elemento `caminho` e deixa um único filho `tag`."""

    def mutar(raiz: ET.Element) -> None:
        alvo = navegar(raiz, caminho)
        assert alvo is not None, f"caminho inexistente: {caminho}"
        for filho in list(alvo):
            alvo.remove(filho)
        prefixo = alvo.tag[: alvo.tag.index("}") + 1] if alvo.tag.startswith("{") else ""
        ET.SubElement(alvo, f"{prefixo}{tag}")

    return transformar(dados, mutar)


def _sem_texto(dados: bytes, caminho: str) -> bytes:
    def mutar(raiz: ET.Element) -> None:
        alvo = navegar(raiz, caminho)
        assert alvo is not None, f"caminho inexistente: {caminho}"
        alvo.text = "abc"  # não numérico: o leiaute exige decimal

    return transformar(dados, mutar)


class TestGrupoIcms:
    def test_icms_com_filho_desconhecido_nao_e_grupo(self) -> None:
        """`ICMS` com um filho que não começa por "ICMS" não é grupo concreto: o item é
        apontado como "sem grupo de ICMS" em vez de aprovado sem CST/CSOSN."""
        xml = _substituir_filhos(nfe(), "NFe/infNFe/det/imposto/ICMS", "Observacao")

        relatorio = auditar_bytes(xml)

        achados = [a for a in relatorio.achados if a.codigo == "TRIB-ICMS-001"]
        assert [a.mensagem for a in achados] == ["item 1 sem grupo de ICMS"]
        assert achados[0].caminho == "nfeProc/NFe/infNFe/det[1]/imposto/ICMS"
        assert achados[0].severidade is Severidade.ERRO


class TestSomaDosComponentes:
    def test_componente_com_valor_ilegivel_nao_entra_na_soma(self) -> None:
        """`vComp` não numérico é ignorado na soma; com um único componente ilegível a soma
        fica 0,00 e o aviso mostra a diferença contra `vTPrest`."""
        xml = _sem_texto(cte(valor=VALOR_PRESTACAO), "CTe/infCte/vPrest/Comp/vComp")

        relatorio = auditar_bytes(xml)

        avisos = [a for a in relatorio.achados if a.codigo == "CTE-PREST-001"]
        assert len(avisos) == 1
        assert avisos[0].detalhe == {"soma_componentes": "0.00", "vTPrest": VALOR_PRESTACAO}
        assert avisos[0].severidade is Severidade.AVISO


class TestContextoReutilizado:
    def test_mapa_de_pais_e_prefixo_informados_sao_respeitados(self) -> None:
        """Quem já tem o mapa de pais e o prefixo do corpo passa os dois prontos: o contexto
        não refaz a varredura e `caminho()` devolve o prefixo informado."""
        raiz = ET.fromstring(nfe())
        corpo = navegar(raiz, "NFe/infNFe")
        assert corpo is not None

        contexto = Contexto(
            raiz=raiz,
            tipo="nfe",
            corpo=corpo,
            _pais=mapa_de_pais(raiz),
            _prefixo="NFe/infNFe",
        )

        assert contexto.caminho() == "NFe/infNFe"
        assert contexto.caminho("emit") == "NFe/infNFe/emit"


class TestAchadoToDict:
    def test_sem_caminho_e_sem_detalhe_nao_criam_chaves(self) -> None:
        achado = Achado(codigo="REGRA-001", severidade=Severidade.ERRO, mensagem="falha")

        assert achado.to_dict() == {
            "codigo": "REGRA-001",
            "severidade": "erro",
            "mensagem": "falha",
        }

    def test_com_caminho_e_detalhe_incluem_as_chaves(self) -> None:
        achado = Achado(
            codigo="REGRA-001",
            severidade=Severidade.AVISO,
            mensagem="falha",
            caminho="det[1]/prod",
            detalhe={"ncm": "94036000"},
        )

        assert achado.to_dict() == {
            "codigo": "REGRA-001",
            "severidade": "aviso",
            "mensagem": "falha",
            "caminho": "det[1]/prod",
            "detalhe": {"ncm": "94036000"},
        }
