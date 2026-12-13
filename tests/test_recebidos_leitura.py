"""Leitura do que vem no `docZip` da NF-e (`app.recebidos.leitura_nfe`): só entra o que valida no XSD oficial.

Cada conteúdo é sintético e validado no XSD antes do teste (`tests/recebidos_comum.py`); os casos de recusa
partem de um conteúdo válido e quebram uma coisa só.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from app.recebidos import leitura_nfe as leitura
from lxml import etree

from tests.recebidos_comum import (
    CNPJ_EMITENTE,
    CPF_EMITENTE,
    NS,
    chave,
    nota_completa,
    proc_evento,
    res_evento,
    res_nfe,
)


class TestResumo:
    def test_resnfe_vira_nota_resumo(self) -> None:
        nota = leitura.ler(res_nfe(chave(1), valor="1234.56"))
        assert isinstance(nota, leitura.NotaRecebida)
        assert (nota.tipo, nota.chave, nota.emitente_documento) == (
            "resumo",
            chave(1),
            CNPJ_EMITENTE,
        )
        assert nota.valor == Decimal("1234.56") and nota.situacao == "autorizada"
        assert nota.emissao == datetime.fromisoformat("2026-12-01T10:00:00-03:00")
        assert nota.protocolo == "152260000000001"

    @pytest.mark.parametrize(
        ("codigo", "situacao"), [("1", "autorizada"), ("2", "denegada"), ("3", "cancelada")]
    )
    def test_csitnfe_da_nt(self, codigo: str, situacao: str) -> None:
        nota = leitura.ler(res_nfe(chave(1), situacao=codigo))
        assert isinstance(nota, leitura.NotaRecebida) and nota.situacao == situacao

    def test_emitente_pessoa_fisica(self) -> None:
        nota = leitura.ler(res_nfe(chave(1), cpf=True))
        assert isinstance(nota, leitura.NotaRecebida) and nota.emitente_documento == CPF_EMITENTE


class TestCompleta:
    def test_nfeproc_vira_nota_completa(self) -> None:
        chave_nfe, xml = nota_completa()
        nota = leitura.ler(xml)
        assert isinstance(nota, leitura.NotaRecebida)
        assert (nota.tipo, nota.chave, nota.situacao) == ("completo", chave_nfe, "autorizada")
        assert (nota.emitente_documento, nota.emitente_nome) == (CNPJ_EMITENTE, "Emitente Teste")
        assert nota.valor == Decimal("100.00") and nota.protocolo == "152260000000009"

    def test_uso_denegado(self) -> None:
        _, xml = nota_completa()
        nota = leitura.ler(xml.replace(b"<cStat>100</cStat>", b"<cStat>302</cStat>"))
        assert isinstance(nota, leitura.NotaRecebida) and nota.situacao == "denegada"

    def test_protocolo_que_nao_e_autorizacao_nem_denegacao_e_recusado(self) -> None:
        _, xml = nota_completa()
        with pytest.raises(leitura.DocumentoRecebidoInvalido, match="204"):
            leitura.ler(xml.replace(b"<cStat>100</cStat>", b"<cStat>204</cStat>"))

    def test_chave_do_protocolo_diferente_da_nota_e_recusada(self) -> None:
        chave_nfe, xml = nota_completa()
        trocada = xml.replace(
            f"<chNFe>{chave_nfe}</chNFe>".encode(), f"<chNFe>{chave(99)}</chNFe>".encode()
        )
        with pytest.raises(leitura.DocumentoRecebidoInvalido, match="chave do protocolo"):
            leitura.ler(trocada)


class TestEventos:
    def test_resevento_de_cancelamento_cancela(self) -> None:
        evento = leitura.ler(res_evento(chave(1)))
        assert isinstance(evento, leitura.EventoRecebido)
        assert evento.cancela and evento.registrado and evento.descricao == "Cancelamento"
        assert (evento.tipo_evento, evento.sequencia, evento.autor_documento) == (
            "110111",
            1,
            CNPJ_EMITENTE,
        )

    def test_proceventonfe_registrado_e_nao_registrado(self) -> None:
        registrado = leitura.ler(proc_evento(chave(1), tipo="110111"))
        recusado = leitura.ler(proc_evento(chave(1), tipo="110111", cstat="573"))
        assert isinstance(registrado, leitura.EventoRecebido) and registrado.cancela
        assert isinstance(recusado, leitura.EventoRecebido)
        assert not recusado.registrado and not recusado.cancela
        assert (
            registrado.descricao == "Carta de Correcao"
            and registrado.protocolo == "152260000000003"
        )

    def test_outro_evento_nao_cancela(self) -> None:
        evento = leitura.ler(proc_evento(chave(1), tipo="110110"))
        assert isinstance(evento, leitura.EventoRecebido) and not evento.cancela


class TestRecusa:
    @pytest.mark.parametrize(
        ("xml", "mensagem"),
        [
            (b'<!DOCTYPE x [<!ENTITY a "b">]><resNFe/>', "DOCTYPE"),
            (b"<resNFe", "mal formado"),
            (f'<procNFe xmlns="{NS}"/>'.encode(), "fora do leiaute"),
            (b'<resNFe versao="1.01"/>', "fora do leiaute"),
            (
                f'<resNFe xmlns="{NS}" versao="1.01"><chNFe>1</chNFe></resNFe>'.encode(),
                "resNFe_v1.01",
            ),
        ],
    )
    def test_conteudo_recusado(self, xml: bytes, mensagem: str) -> None:
        with pytest.raises(leitura.DocumentoRecebidoInvalido, match=mensagem):
            leitura.ler(xml)


class TestDefesasDeSchemaTrocado:
    """Os campos abaixo o XSD já exige: as recusas só disparam se o schema do pacote fosse trocado."""

    def test_campo_ausente(self) -> None:
        with pytest.raises(leitura.DocumentoRecebidoInvalido, match="chNFe"):
            leitura._obrigatorio(etree.fromstring(f'<x xmlns="{NS}"/>'.encode()), "nfe:chNFe")

    def test_grupo_ausente(self) -> None:
        with pytest.raises(leitura.DocumentoRecebidoInvalido, match="infProt"):
            leitura._no(etree.fromstring(f'<x xmlns="{NS}"/>'.encode()), "nfe:infProt")

    def test_valor_fora_do_padrao(self) -> None:
        with pytest.raises(leitura.DocumentoRecebidoInvalido, match="padrão"):
            leitura._valor("dez reais")
