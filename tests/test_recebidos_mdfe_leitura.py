"""Leitura do que vem no `docZip` do MDF-e (`app.recebidos.leitura_mdfe`): só entra o que valida no XSD oficial.

Cada conteúdo é sintético e validado no XSD antes do teste (`tests/recebidos_mdfe_comum.py`); os casos de recusa
partem de um conteúdo válido e quebram uma coisa só.
"""

from __future__ import annotations

from decimal import Decimal
from typing import ClassVar

import pytest
from app.recebidos import conteudo, leitura_mdfe
from app.recebidos.conteudo import DocumentoRecebidoInvalido, EventoRecebido, NotaRecebida
from lxml import etree

from tests.recebidos_mdfe_comum import CNPJ_EMITENTE, NS, chave, mdfe_proc, proc_evento


class TestManifesto:
    def test_mdfeproc_vira_documento_completo(self) -> None:
        chave_mdfe, xml = mdfe_proc(1, valor="2345.67")
        nota = leitura_mdfe.ler(xml)
        assert isinstance(nota, NotaRecebida)
        assert (nota.tipo, nota.chave, nota.situacao) == ("completo", chave_mdfe, "autorizada")
        assert (nota.emitente_documento, nota.emitente_nome) == (
            CNPJ_EMITENTE,
            "TRANSPORTADORA FICTICIA LTDA",
        )
        assert nota.valor == Decimal("2345.67"), "o valor é o tot/vCarga"
        assert nota.protocolo == "958260000000001"
        assert nota.autorizado_em.isoformat() == "2026-12-01T10:00:05-03:00"

    def test_emitente_pessoa_fisica(self) -> None:
        _, xml = mdfe_proc(1)
        trocado = xml.replace(
            f"<emit><CNPJ>{CNPJ_EMITENTE}</CNPJ>".encode(), b"<emit><CPF>11144477735</CPF>"
        )
        assert trocado != xml
        nota = leitura_mdfe.ler(trocado)
        assert isinstance(nota, NotaRecebida) and nota.emitente_documento == "11144477735"

    @pytest.mark.parametrize("cstat", ["100", "150"])
    def test_protocolo_de_uso_autorizado(self, cstat: str) -> None:
        _, xml = mdfe_proc(1)
        nota = leitura_mdfe.ler(
            xml.replace(b"<cStat>100</cStat>", f"<cStat>{cstat}</cStat>".encode())
        )
        assert isinstance(nota, NotaRecebida) and nota.situacao == "autorizada"

    def test_protocolo_que_nao_autoriza_e_recusado(self) -> None:
        _, xml = mdfe_proc(1)
        with pytest.raises(DocumentoRecebidoInvalido, match="609"):
            leitura_mdfe.ler(xml.replace(b"<cStat>100</cStat>", b"<cStat>609</cStat>"))

    def test_chave_do_protocolo_diferente_do_manifesto_e_recusada(self) -> None:
        chave_mdfe, xml = mdfe_proc(1)
        trocada = xml.replace(
            f"<chMDFe>{chave_mdfe}</chMDFe>".encode(), f"<chMDFe>{chave(99)}</chMDFe>".encode()
        )
        with pytest.raises(DocumentoRecebidoInvalido, match="chave do protocolo"):
            leitura_mdfe.ler(trocada)


class TestEventos:
    def test_cancelamento_registrado_cancela(self) -> None:
        evento = leitura_mdfe.ler(proc_evento(chave(1)))
        assert isinstance(evento, EventoRecebido)
        assert evento.cancela and evento.registrado
        assert (evento.tipo_evento, evento.sequencia, evento.autor_documento) == (
            "110111",
            1,
            CNPJ_EMITENTE,
        )
        assert (evento.descricao, evento.protocolo) == ("Cancelamento", "958260000000002")

    def test_encerramento_registrado_nao_cancela(self) -> None:
        evento = leitura_mdfe.ler(proc_evento(chave(1), tipo="110112"))
        assert isinstance(evento, EventoRecebido)
        assert evento.registrado and not evento.cancela and evento.descricao == "Encerramento"

    def test_evento_sem_registro_nao_cancela(self) -> None:
        evento = leitura_mdfe.ler(proc_evento(chave(1), cstat="631"))
        assert isinstance(evento, EventoRecebido)
        assert not evento.registrado and not evento.cancela and evento.protocolo is None


class TestRecusa:
    @pytest.mark.parametrize(
        ("xml", "mensagem"),
        [
            (b'<!DOCTYPE x [<!ENTITY a "b">]><mdfeProc/>', "DOCTYPE"),
            (b"<mdfeProc", "mal formado"),
            (f'<MDFe xmlns="{NS}"/>'.encode(), "fora do leiaute"),
            (b'<mdfeProc versao="3.00"/>', "fora do leiaute"),
            (
                b'<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00"/>',
                "fora do leiaute",
            ),
            (f'<mdfeProc xmlns="{NS}" versao="3.00"/>'.encode(), "procMDFe_v3.00"),
        ],
    )
    def test_conteudo_recusado(self, xml: bytes, mensagem: str) -> None:
        with pytest.raises(DocumentoRecebidoInvalido, match=mensagem):
            leitura_mdfe.ler(xml)

    def test_evento_fora_do_xsd_e_recusado(self) -> None:
        xml = proc_evento(chave(1)).replace(b"<nSeqEvento>1</nSeqEvento>", b"", 1)
        with pytest.raises(DocumentoRecebidoInvalido, match=r"procEventoMDFe_v3\.00"):
            leitura_mdfe.ler(xml)


class TestDefesasDeSchemaTrocado:
    """Os campos abaixo o XSD já exige: as recusas só disparam se o schema do pacote fosse trocado."""

    NS_MDFE: ClassVar[dict[str, str]] = {"mdfe": NS}

    def test_campo_ausente(self) -> None:
        with pytest.raises(DocumentoRecebidoInvalido, match="chMDFe"):
            conteudo.obrigatorio(
                etree.fromstring(f'<x xmlns="{NS}"/>'.encode()), "mdfe:chMDFe", self.NS_MDFE
            )

    def test_grupo_ausente(self) -> None:
        with pytest.raises(DocumentoRecebidoInvalido, match="infProt"):
            conteudo.grupo(
                etree.fromstring(f'<x xmlns="{NS}"/>'.encode()), "mdfe:infProt", self.NS_MDFE
            )

    def test_valor_fora_do_padrao(self) -> None:
        with pytest.raises(DocumentoRecebidoInvalido, match="padrão"):
            conteudo.decimal("mil reais")
