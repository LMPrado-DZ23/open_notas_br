"""Eventos de NF-e: campos da MOC, envelope oficial e retorno.

O que este arquivo prende, e por quê:

- **cada campo do `detEvento`** vem da tabela da MOC (§4.9.1 cancelamento, §4.10.1 CC-e) — o schema oficial
  usa `xs:any` no detalhe, então o teste é a única barreira contra inventar campo;
- **envelope válido**: o `envEvento` montado valida no XSD oficial do pacote 010d;
- **`Id`** = `ID` + tpEvento + chave + sequência com 2 dígitos, como o schema restringe;
- **limites da MOC**: justificativa 15..255, correção 15..1000, sequência 1..20;
- **retorno**: 128 (lote processado), 135 (evento registrado) e 573 (duplicidade) classificados — 573 não é
  falha, é "já estava registrado";
- **`cOrgao`** = UF da chave, não um valor fixo.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from app.nfe.evento import (
    MAX_CORRECAO,
    MAX_JUSTIFICATIVA,
    MAX_SEQUENCIA,
    MIN_CORRECAO,
    MIN_JUSTIFICATIVA,
    TP_CANCELAMENTO,
    TP_CARTA_CORRECAO,
    X_COND_USO,
    assinar_evento,
    cancelamento,
    carta_correcao,
    interpretar_retorno,
    montar_env_evento,
    montar_evento,
    validar_env_evento,
)
from app.nfe.validacao import ErroValidacaoNFe
from lxml import etree

from tests.test_fase2_certificado import SENHA, gerar_pfx

NS = "http://www.portalfiscal.inf.br/nfe"
CHAVE = "52261211222333000181550010000000011000000019"
CNPJ = "11222333000181"
PROTOCOLO = "135260000000001"
QUANDO = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def _texto(xml: bytes, caminho: str) -> str | None:
    raiz = etree.fromstring(xml)
    ns = {"nfe": NS}
    valores = raiz.xpath(f"{caminho}/text()", namespaces=ns)
    return valores[0] if valores else None


class TestCancelamento:
    def test_campos_da_moc(self) -> None:
        """MOC §4.9.1: descEvento, nProt e xJust — nada além disso no detalhe."""
        evento = cancelamento(
            chave=CHAVE,
            cnpj=CNPJ,
            protocolo=PROTOCOLO,
            justificativa="Cliente desistiu da compra antes da entrega",
            quando=QUANDO,
            tp_amb="2",
        )
        xml = montar_evento(evento)

        assert _texto(xml, ".//nfe:tpEvento") == "110111"
        assert _texto(xml, ".//nfe:descEvento") == "Cancelamento"
        assert _texto(xml, ".//nfe:nProt") == PROTOCOLO
        assert _texto(xml, ".//nfe:xJust") == "Cliente desistiu da compra antes da entrega"
        assert _texto(xml, ".//nfe:verEvento") == "1.00"
        assert _texto(xml, ".//nfe:nSeqEvento") == "1"

    def test_id_segue_a_regra_do_schema(self) -> None:
        evento = cancelamento(
            chave=CHAVE,
            cnpj=CNPJ,
            protocolo=PROTOCOLO,
            justificativa="x" * 15,
            quando=QUANDO,
            tp_amb="2",
        )
        assert evento.id == f"ID110111{CHAVE}01"
        assert etree.fromstring(montar_evento(evento)).get("versao") == "1.00"

    def test_corgao_e_a_uf_da_chave(self) -> None:
        """Fixar 91 (ambiente nacional) seria errado: o evento é recebido pela UF do emitente."""
        evento = cancelamento(
            chave=CHAVE,
            cnpj=CNPJ,
            protocolo=PROTOCOLO,
            justificativa="x" * 15,
            quando=QUANDO,
            tp_amb="2",
        )
        assert _texto(montar_evento(evento), ".//nfe:cOrgao") == "52"

    def test_data_sem_fuso_e_tratada_como_utc(self) -> None:
        evento = cancelamento(
            chave=CHAVE,
            cnpj=CNPJ,
            protocolo=PROTOCOLO,
            justificativa="x" * 15,
            quando=datetime(2026, 12, 2, 12, 0),
            tp_amb="2",  # sem tzinfo
        )
        assert _texto(montar_evento(evento), ".//nfe:dhEvento") == "2026-12-02T12:00:00+00:00"

    def test_data_em_utc(self) -> None:
        evento = cancelamento(
            chave=CHAVE,
            cnpj=CNPJ,
            protocolo=PROTOCOLO,
            justificativa="x" * 15,
            quando=QUANDO,
            tp_amb="2",
        )
        assert _texto(montar_evento(evento), ".//nfe:dhEvento") == "2026-12-02T12:00:00+00:00"

    @pytest.mark.parametrize("tamanho", [MIN_JUSTIFICATIVA - 1, MAX_JUSTIFICATIVA + 1])
    def test_justificativa_fora_da_faixa_recusa(self, tamanho: int) -> None:
        with pytest.raises(ErroValidacaoNFe, match="justificativa"):
            cancelamento(
                chave=CHAVE, cnpj=CNPJ, protocolo=PROTOCOLO, justificativa="x" * tamanho, tp_amb="2"
            )

    def test_justificativa_nos_limites_e_aceita(self) -> None:
        for tamanho in (MIN_JUSTIFICATIVA, MAX_JUSTIFICATIVA):
            evento = cancelamento(
                chave=CHAVE, cnpj=CNPJ, protocolo=PROTOCOLO, justificativa="x" * tamanho, tp_amb="2"
            )
            assert len(evento.detalhe["xJust"]) == tamanho

    def test_protocolo_invalido_recusa(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="protocolo"):
            cancelamento(
                chave=CHAVE, cnpj=CNPJ, protocolo="abc", justificativa="x" * 15, tp_amb="2"
            )


class TestCartaCorrecao:
    def test_campos_da_moc(self) -> None:
        """MOC §4.10.1: descEvento, xCorrecao e xCondUso literal."""
        evento = carta_correcao(
            chave=CHAVE,
            cnpj=CNPJ,
            correcao="Corrigir o endereco de entrega para Rua B, 200",
            quando=QUANDO,
            tp_amb="2",
        )
        xml = montar_evento(evento)

        assert _texto(xml, ".//nfe:tpEvento") == "110110"
        assert _texto(xml, ".//nfe:descEvento") == "Carta de Correção"
        assert _texto(xml, ".//nfe:xCorrecao") == "Corrigir o endereco de entrega para Rua B, 200"
        assert _texto(xml, ".//nfe:xCondUso") == X_COND_USO

    def test_xconduso_e_o_texto_literal_do_convenio(self) -> None:
        """Texto fixo: mudar uma vírgula é rejeição. O teste confere os trechos obrigatórios."""
        assert "paragrafo 1o-A do art. 7o do Convenio S/N" in X_COND_USO
        assert "base de calculo, aliquota, diferenca de preco" in X_COND_USO
        assert X_COND_USO.startswith("A Carta de Correcao e disciplinada")

    @pytest.mark.parametrize("tamanho", [MIN_CORRECAO - 1, MAX_CORRECAO + 1])
    def test_correcao_fora_da_faixa_recusa(self, tamanho: int) -> None:
        with pytest.raises(ErroValidacaoNFe, match="correção"):
            carta_correcao(chave=CHAVE, cnpj=CNPJ, correcao="x" * tamanho, tp_amb="2")


class TestComum:
    def test_chave_invalida_recusa(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="chave"):
            cancelamento(
                chave="123", cnpj=CNPJ, protocolo=PROTOCOLO, justificativa="x" * 15, tp_amb="2"
            )

    def test_cnpj_invalido_recusa(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="CNPJ"):
            cancelamento(
                chave=CHAVE, cnpj="123", protocolo=PROTOCOLO, justificativa="x" * 15, tp_amb="2"
            )

    @pytest.mark.parametrize("sequencia", [0, MAX_SEQUENCIA + 1])
    def test_sequencia_fora_da_faixa_recusa(self, sequencia: int) -> None:
        with pytest.raises(ErroValidacaoNFe, match="sequência"):
            cancelamento(
                chave=CHAVE,
                cnpj=CNPJ,
                protocolo=PROTOCOLO,
                justificativa="x" * 15,
                sequencia=sequencia,
                tp_amb="2",
            )

    def test_ambiente_invalido_recusa(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="ambiente"):
            cancelamento(
                chave=CHAVE, cnpj=CNPJ, protocolo=PROTOCOLO, justificativa="x" * 15, tp_amb="3"
            )

    def test_uf_invalida_na_chave_recusa(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="UF"):
            cancelamento(
                chave="99" + "1" * 42,
                cnpj=CNPJ,
                protocolo=PROTOCOLO,
                justificativa="x" * 15,
                tp_amb="2",
            )


@pytest.fixture(scope="module")
def certificado():
    from app.certificates.cofre import CertificadoA1

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


class TestEnvelope:
    def _lote(self, quantos: int = 1, certificado=None) -> bytes:
        eventos = [
            montar_evento(
                cancelamento(
                    chave=CHAVE,
                    cnpj=CNPJ,
                    protocolo=PROTOCOLO,
                    justificativa="x" * 15,
                    sequencia=indice + 1,
                    tp_amb="2",
                )
            )
            for indice in range(quantos)
        ]
        if certificado is not None:
            eventos = [assinar_evento(evento, certificado) for evento in eventos]
        return montar_env_evento(eventos, id_lote="1")

    def test_valida_no_xsd_oficial(self, certificado) -> None:
        """O envelope é validado pelo schema oficial do pacote 010d — **com** assinatura.

        O schema exige `ds:Signature` dentro de cada `evento`: validar antes de assinar é impossível.
        """
        validar_env_evento(self._lote(certificado=certificado))

    def test_idlote_e_versao(self) -> None:
        xml = self._lote()
        assert etree.fromstring(xml).get("versao") == "1.00"
        assert _texto(xml, "./nfe:idLote") == "1"

    def test_aceita_ate_20_eventos(self, certificado) -> None:
        validar_env_evento(self._lote(20, certificado=certificado))

    def test_recusa_mais_de_20(self) -> None:
        eventos = [
            montar_evento(
                cancelamento(
                    chave=CHAVE,
                    cnpj=CNPJ,
                    protocolo=PROTOCOLO,
                    justificativa="x" * 15,
                    sequencia=indice % MAX_SEQUENCIA + 1,
                    tp_amb="2",
                )
            )
            for indice in range(21)
        ]
        with pytest.raises(ErroValidacaoNFe, match="máximo 20"):
            montar_env_evento(eventos, id_lote="1")

    def test_recusa_lote_vazio(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="vazio"):
            montar_env_evento([], id_lote="1")

    @pytest.mark.parametrize("id_lote", ["", "abc", "1" * 16])
    def test_recusa_idlote_invalido(self, id_lote: str) -> None:
        evento = montar_evento(
            cancelamento(
                chave=CHAVE, cnpj=CNPJ, protocolo=PROTOCOLO, justificativa="x" * 15, tp_amb="2"
            )
        )
        with pytest.raises(ErroValidacaoNFe, match="idLote"):
            montar_env_evento([evento], id_lote=id_lote)


def _retorno(cstat_lote: str = "128", eventos: tuple[tuple[str, str, str], ...] = ()) -> bytes:
    corpo = "".join(
        f'<retEvento versao="1.00"><infEvento><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
        f"<cOrgao>52</cOrgao><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>"
        f"<chNFe>{CHAVE}</chNFe><tpEvento>{tp}</tpEvento><nSeqEvento>1</nSeqEvento>"
        f"<dhRegEvento>2026-12-02T12:00:00-03:00</dhRegEvento><nProt>135260000000099</nProt>"
        f"</infEvento></retEvento>"
        for tp, cstat, motivo in eventos
    )
    return (
        f'<?xml version="1.0" encoding="utf-8"?><retEnvEvento xmlns="{NS}" versao="1.00">'
        f"<idLote>1</idLote><tpAmb>2</tpAmb><verAplic>SVRS</verAplic><cOrgao>52</cOrgao>"
        f"<cStat>{cstat_lote}</cStat><xMotivo>Lote processado</xMotivo>{corpo}</retEnvEvento>"
    ).encode()


class TestRetorno:
    def test_128_com_135_registrado(self) -> None:
        resultado = interpretar_retorno(
            _retorno(eventos=((TP_CANCELAMENTO, "135", "Evento registrado"),))
        )
        assert resultado.processado is True
        assert len(resultado.eventos) == 1
        assert resultado.eventos[0].registrado is True
        assert resultado.eventos[0].protocolo == "135260000000099"
        assert resultado.eventos[0].evento_xml is not None

    def test_573_duplicidade_nao_e_falha(self) -> None:
        """573 = evento já registrado: repetir a operação não pode ser tratado como erro fatal."""
        resultado = interpretar_retorno(
            _retorno(eventos=((TP_CARTA_CORRECAO, "573", "Duplicidade"),))
        )
        assert resultado.eventos[0].duplicado is True
        assert resultado.eventos[0].registrado is False

    def test_lote_nao_processado(self) -> None:
        resultado = interpretar_retorno(_retorno(cstat_lote="106", eventos=()))
        assert resultado.processado is False
        assert resultado.eventos == ()

    def test_ret_evento_sem_inf_evento_e_ignorado(self) -> None:
        xml = (
            _retorno(eventos=((TP_CANCELAMENTO, "135", "ok"),))
            .replace(b"<infEvento>", b"<semInfo>")
            .replace(b"</infEvento>", b"</semInfo>")
        )
        resultado = interpretar_retorno(xml)
        assert resultado.eventos == ()

    def test_aceita_envelope_soap_em_bytes(self) -> None:
        """O transporte entrega elemento; replay e teste entregam bytes com envelope SOAP."""
        interno = (
            b'<?xml version="1.0"?>'
            b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
            + _retorno(eventos=((TP_CANCELAMENTO, "135", "ok"),))
            .split(b"?>", 1)[1]
            .strip()
            .replace(b"retEnvEvento", b"retEnvEvento")
            + b"</soap:Body></soap:Envelope>"
        )
        resultado = interpretar_retorno(interno)
        assert resultado.cstat == "128"
        assert resultado.eventos[0].registrado is True

    def test_doctype_recusado(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="DOCTYPE"):
            interpretar_retorno(b'<?xml version="1.0"?><!DOCTYPE x><retEnvEvento/>')

    def test_resposta_errada_recusa(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="retEnvEvento"):
            interpretar_retorno(b'<?xml version="1.0"?><outra/>')

    def test_resposta_malformada_recusa(self) -> None:
        with pytest.raises(ErroValidacaoNFe, match="mal formada"):
            interpretar_retorno(b"<retEnvEvento")
