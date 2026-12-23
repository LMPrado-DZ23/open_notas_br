"""Leitor do conteúdo distribuído pelo `CTeDistribuicaoDFe` e o pedido do CT-e, contra os XSD oficiais.

- `app.recebidos.leitura_cte`: `cteProc` e `cteSimpProc` (57), `cteOSProc` (67) e `procEventoCTe` passam pelo XSD de `cte-4.00`
  antes de valer; outra raiz, outro namespace, conteúdo fora do XSD, protocolo de outra chave ou de uso não
  autorizado viram `DocumentoRecebidoInvalido` (quem chama transforma em lacuna);
- `app.recebidos.distribuicao_cte`: o `distDFeInt` sai validado no `distDFeInt_v1.00.xsd` do CT-e, com o
  `cUFAutor` obrigatório (código IBGE da sigla) e só `distNSU`/`consNSU`; o retorno é lido depois do XSD, com o
  `docZip` ilegível fora (vira lacuna).

Tudo sintético e validado no XSD oficial (`tests/recebidos_cte_comum.py`).
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from app.core.ufs import UfDesconhecida
from app.recebidos import distribuicao_cte, leitura_cte
from app.recebidos.conteudo import DocumentoRecebidoInvalido, EventoRecebido, NotaRecebida
from lxml import etree

from tests.recebidos_comum import CNPJ_EMITENTE, CNPJ_INTERESSADO, PARSER, conferir, zipado
from tests.recebidos_cte_comum import (
    NS,
    chave,
    cte_proc,
    cteos_proc,
    ctesimp_proc,
    proc_evento,
)


class TestConteudo:
    def test_cteproc_vira_documento_completo(self) -> None:
        chave_cte, xml = cte_proc(1, valor="250.00")
        lido = leitura_cte.ler(xml)
        assert isinstance(lido, NotaRecebida)
        assert (lido.tipo, lido.chave, lido.situacao) == ("completo", chave_cte, "autorizada")
        assert (lido.emitente_documento, lido.emitente_nome) == (
            CNPJ_EMITENTE,
            "TRANSPORTADORA FICTICIA LTDA",
        )
        assert lido.valor == Decimal("250.00"), "vPrest/vTPrest"
        assert lido.protocolo == "152260000000001"
        assert lido.emissao.isoformat() == "2026-11-26T12:00:00-03:00"
        assert lido.autorizado_em.isoformat() == "2026-12-01T10:00:05-03:00"

    def test_cteosproc_do_modelo_67_tambem(self) -> None:
        chave_os, xml = cteos_proc()
        lido = leitura_cte.ler(xml)
        assert isinstance(lido, NotaRecebida)
        assert (lido.chave, lido.valor, lido.emitente_nome) == (
            chave_os,
            Decimal("1000.00"),
            "TRANSPORTADORA OS FICTICIA",
        )
        assert leitura_cte.modelo_da_chave(chave_os) == "67"
        assert leitura_cte.modelo_da_chave(chave(1)) == "57"

    def test_ctesimpproc_do_modelo_57_tambem(self) -> None:
        chave_simp, xml = ctesimp_proc()
        lido = leitura_cte.ler(xml)
        assert isinstance(lido, NotaRecebida)
        assert (lido.chave, lido.valor, lido.emitente_nome) == (
            chave_simp,
            Decimal("100.00"),
            "TRANSPORTADORA SIMP FICTICIA",
        ), "total/vTPrest"
        assert leitura_cte.modelo_da_chave(chave_simp) == "57"

    def test_evento_de_cancelamento_registrado_cancela(self) -> None:
        lido = leitura_cte.ler(proc_evento(chave(1)))
        assert isinstance(lido, EventoRecebido)
        assert (lido.tipo_evento, lido.sequencia, lido.descricao) == ("110111", 1, "Cancelamento")
        assert (lido.autor_documento, lido.protocolo) == (CNPJ_EMITENTE, "152260000000002")
        assert lido.registrado and lido.cancela

    @pytest.mark.parametrize("cstat", ["134", "136"])
    def test_134_e_136_tambem_sao_registro_moc_5(self, cstat) -> None:
        lido = leitura_cte.ler(proc_evento(chave(1), cstat=cstat))
        assert isinstance(lido, EventoRecebido)
        assert lido.registrado and lido.protocolo is None

    def test_evento_sem_registro_nao_cancela(self) -> None:
        lido = leitura_cte.ler(proc_evento(chave(1), cstat="218"))
        assert isinstance(lido, EventoRecebido)
        assert not lido.registrado and not lido.cancela

    def test_carta_de_correcao_nao_cancela(self) -> None:
        lido = leitura_cte.ler(proc_evento(chave(1), tipo="110110"))
        assert isinstance(lido, EventoRecebido)
        assert lido.registrado and not lido.cancela and lido.descricao == "Carta de Correcao"

    def test_evento_de_autor_cpf(self) -> None:
        xml = proc_evento(chave(1)).replace(
            f"<CNPJ>{CNPJ_EMITENTE}</CNPJ>".encode(), b"<CPF>11144477735</CPF>"
        )
        lido = leitura_cte.ler(conferir(xml, "cte-4.00", "procEventoCTe_v4.00.xsd"))
        assert isinstance(lido, EventoRecebido) and lido.autor_documento == "11144477735"


class TestRecusas:
    @pytest.mark.parametrize(
        ("xml", "mensagem"),
        [
            (b"<cteProc/>", "fora do leiaute"),
            (f'<GTVeProc xmlns="{NS}" versao="4.00"/>'.encode(), "fora do leiaute"),
            (f'<cteSimpProc xmlns="{NS}" versao="4.00"/>'.encode(), "procCTeSimp_v4.00.xsd"),
            (b'<mdfeProc xmlns="http://www.portalfiscal.inf.br/mdfe"/>', "fora do leiaute"),
            (f'<cteProc xmlns="{NS}" versao="4.00"/>'.encode(), "procCTe_v4.00.xsd"),
            (f'<procEventoCTe xmlns="{NS}" versao="4.00"/>'.encode(), "procEventoCTe_v4.00.xsd"),
            (b"<!DOCTYPE x [<!ENTITY e 'x'>]><cteProc/>", "DOCTYPE"),
            (b"<quebrado", "mal formado"),
        ],
    )
    def test_conteudo_fora_do_leiaute_e_recusado(self, xml, mensagem) -> None:
        with pytest.raises(DocumentoRecebidoInvalido, match=mensagem):
            leitura_cte.ler(xml)

    def test_protocolo_de_outra_chave_e_recusado(self) -> None:
        chave_cte, xml = cte_proc(1)
        trocado = xml.replace(
            f"<chCTe>{chave_cte}</chCTe>".encode(), f"<chCTe>{chave(2)}</chCTe>".encode()
        )
        with pytest.raises(DocumentoRecebidoInvalido, match="chave do protocolo"):
            leitura_cte.ler(conferir(trocado, "cte-4.00", "procCTe_v4.00.xsd"))

    def test_protocolo_que_nao_e_de_uso_autorizado_e_recusado(self) -> None:
        _, xml = cte_proc(3, cstat="539")
        with pytest.raises(DocumentoRecebidoInvalido, match="539"):
            leitura_cte.ler(xml)


def _pedido(xml: bytes) -> etree._Element:
    return etree.fromstring(conferir(xml, "cte-distdfe-1.00", "distDFeInt_v1.00.xsd"), PARSER)


class TestPedido:
    def test_distnsu_leva_cufautor_da_sigla_e_valida_no_xsd(self) -> None:
        raiz = _pedido(
            distribuicao_cte.montar_dist_nsu(
                cnpj=CNPJ_INTERESSADO, ult_nsu="12", ambiente="2", uf="GO"
            )
        )
        assert raiz.tag == f"{{{NS}}}distDFeInt" and raiz.get("versao") == "1.00"
        filhos = [(etree.QName(no).localname, no.text) for no in raiz]
        assert filhos[:3] == [("tpAmb", "2"), ("cUFAutor", "52"), ("CNPJ", CNPJ_INTERESSADO)]
        assert raiz.findtext(f"{{{NS}}}distNSU/{{{NS}}}ultNSU") == f"{12:015d}"

    def test_consnsu(self) -> None:
        raiz = _pedido(
            distribuicao_cte.montar_cons_nsu(cnpj=CNPJ_INTERESSADO, nsu="7", ambiente="1", uf="SP")
        )
        assert raiz.findtext(f"{{{NS}}}cUFAutor") == "35"
        assert raiz.findtext(f"{{{NS}}}consNSU/{{{NS}}}NSU") == f"{7:015d}"

    def test_motor_com_uf_monta_os_dois_pedidos_com_a_uf(self) -> None:
        motor = distribuicao_cte.com_uf("MG")
        assert motor.documento == "cte" and motor.servico.nome == "cte.distribuicao_dfe"
        for xml in (
            motor.montar_dist_nsu(cnpj=CNPJ_INTERESSADO, ult_nsu="0", ambiente="2"),
            motor.montar_cons_nsu(cnpj=CNPJ_INTERESSADO, nsu="3", ambiente="2"),
        ):
            assert _pedido(xml).findtext(f"{{{NS}}}cUFAutor") == "31"

    def test_motor_sem_uf_nao_monta_pedido(self) -> None:
        with pytest.raises(distribuicao_cte.PedidoForaDoLeiaute, match="cUFAutor"):
            distribuicao_cte.MOTOR.montar_dist_nsu(cnpj=CNPJ_INTERESSADO, ult_nsu="0", ambiente="2")

    def test_sigla_fora_da_tabela_do_ibge_e_recusada_antes(self) -> None:
        with pytest.raises(UfDesconhecida):
            distribuicao_cte.com_uf("XX")

    @pytest.mark.parametrize(
        ("campos", "mensagem"),
        [
            ({"ult_nsu": "1234567890123456"}, "15 dígitos"),
            ({"ult_nsu": "-1"}, "15 dígitos"),
            ({"cnpj": "123"}, "distDFeInt_v1.00.xsd"),
            ({"ambiente": "3"}, "distDFeInt_v1.00.xsd"),
        ],
    )
    def test_pedido_fora_do_leiaute_e_recusado(self, campos, mensagem) -> None:
        argumentos = {
            "cnpj": CNPJ_INTERESSADO,
            "ult_nsu": "0",
            "ambiente": "2",
            "uf": "GO",
            **campos,
        }
        with pytest.raises(distribuicao_cte.PedidoForaDoLeiaute, match=mensagem):
            distribuicao_cte.montar_dist_nsu(**argumentos)


class TestRetorno:
    def test_docozip_ilegivel_fica_de_fora(self) -> None:
        _, xml = cte_proc(1)
        interno = (
            f'<retDistDFeInt xmlns="{NS}" versao="1.00"><tpAmb>2</tpAmb><verAplic>AN</verAplic>'
            "<cStat>138</cStat><xMotivo>Documento localizado</xMotivo><dhResp>2026-12-12T10:00:00</dhResp>"
            f"<ultNSU>{2:015d}</ultNSU><maxNSU>{9:015d}</maxNSU><loteDistDFeInt>"
            f'<docZip NSU="{1:015d}" schema="procCTe_v4.00.xsd">{zipado(xml)}</docZip>'
            f'<docZip NSU="{2:015d}" schema="procCTe_v4.00.xsd">bmFvIGUgZ3ppcA==</docZip>'
            "</loteDistDFeInt></retDistDFeInt>"
        ).encode()
        raiz = etree.fromstring(conferir(interno, "cte-distdfe-1.00", "retDistDFeInt_v1.00.xsd"))
        lido = distribuicao_cte.interpretar_retorno(raiz)
        assert (lido.cstat, lido.motivo, lido.ultimo_nsu, lido.max_nsu) == (
            "138",
            "Documento localizado",
            f"{2:015d}",
            f"{9:015d}",
        )
        assert [(documento.nsu, documento.schema) for documento in lido.documentos] == [
            (f"{1:015d}", "procCTe_v4.00.xsd")
        ]
        assert lido.documentos[0].xml == xml
