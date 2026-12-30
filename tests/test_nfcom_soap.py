"""Mensagens da NFCom fora da rota: consulta com eventos do fisco, retorno e evento de cancelamento no XSD.

O registro SOAP (namespace, elemento de dados, compactação) é conferido junto com os demais serviços em
`tests/test_servicos_soap.py` e `tests/test_envelope_por_servico.py`.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from app.core import servicos_soap
from app.dfe_servicos.autorizacao import interpretar_retorno
from app.nfcom import ErroNFCom, consulta, evento
from app.nfcom.perfil import PERFIL
from app.nfe.soap import desenvelopar
from lxml import etree

from tests import nfcom_comum as c

CHAVE = "43261211222333000181620010000000011012345671"


def _proc_evento(tipo: str, sequencia: str, protocolo: str) -> str:
    """`procEventoNFCom` como a consulta devolve (§4.3.2, DR09), aqui com um evento de marcação do fisco."""
    return (
        '<procEventoNFCom versao="1.00"><eventoNFCom versao="1.00"><infEvento Id="x">'
        f"<tpEvento>{tipo}</tpEvento><nSeqEvento>{sequencia}</nSeqEvento></infEvento></eventoNFCom>"
        '<retEventoNFCom versao="1.00"><infEvento><cStat>135</cStat>'
        f"<nProt>{protocolo}</nProt></infEvento></retEventoNFCom></procEventoNFCom>"
    )


def test_consulta_le_situacao_protocolo_e_eventos_do_fisco() -> None:
    eventos = _proc_evento("240140", "1", "3432600000000999") + _proc_evento("110111", "1", "")
    resposta = c.ret_cons_sit(CHAVE, cstat="102", eventos=eventos)

    situacao = consulta.interpretar(desenvelopar(resposta, servicos_soap.NFCOM_CONSULTA))

    assert situacao.cstat == "102" and situacao.motivo == "Situacao 102"
    assert situacao.autorizacao.autorizada and situacao.autorizacao.protocolo == c.PROTOCOLO
    assert [(e.tipo, e.sequencia, e.cstat, e.protocolo) for e in situacao.eventos] == [
        ("240140", 1, "135", "3432600000000999"),
        ("110111", 1, "135", None),
    ]
    assert b"procEventoNFCom" in situacao.eventos[0].xml


def test_consulta_vai_no_xsd_e_retorno_sem_protocolo() -> None:
    pedido = etree.fromstring(consulta.montar(chave=CHAVE, tp_amb="2"))
    assert pedido.findtext(f"{{{c.NS}}}xServ") == "CONSULTAR"
    with pytest.raises(ErroNFCom, match="consSitNFCom"):
        consulta.montar(chave="123", tp_amb="2")

    retorno = desenvelopar(
        c.ret_nfcom(CHAVE, cstat="280", com_protocolo=False), servicos_soap.NFCOM_RECEPCAO
    )
    resultado = interpretar_retorno(PERFIL, retorno)
    assert (resultado.cstat, resultado.motivo, resultado.autorizada) == ("280", "Motivo 280", False)


def test_evento_de_cancelamento_no_xsd_com_id_de_55_posicoes() -> None:
    xml = evento.montar_cancelamento(
        chave=CHAVE,
        cnpj="11222333000181",
        protocolo=c.PROTOCOLO,
        justificativa="erro de faturamento do periodo",
        tp_amb="2",
        momento=datetime(2026, 12, 13, 13, 0, tzinfo=UTC),
    )

    inf = etree.fromstring(xml).find(f"{{{c.NS}}}infEvento")
    assert len(inf.get("Id")) == 55 and inf.get("Id") == f"ID110111{CHAVE}001"
    assert inf.findtext(f"{{{c.NS}}}cOrgao") == "43"
    assert inf.findtext(f".//{{{c.NS}}}descEvento") == "Cancelamento"
    with pytest.raises(ErroNFCom, match="evCancNFCom"):
        evento.montar_cancelamento(
            chave=CHAVE,
            cnpj="11222333000181",
            protocolo="123",
            justificativa="erro de faturamento do periodo",
            tp_amb="2",
            momento=datetime(2026, 12, 13, 13, 0, tzinfo=UTC),
        )


def test_retorno_do_evento_sem_protocolo_de_16_nao_e_registro() -> None:
    raiz = desenvelopar(
        c.ret_evento(CHAVE, protocolo="123456789012345"), servicos_soap.NFCOM_RECEPCAO_EVENTO
    )

    resultado = evento.interpretar_retorno(raiz)

    assert resultado.cstat == "135" and resultado.registrado is False
    assert (resultado.ambiente, resultado.tipo, resultado.sequencia) == ("2", "110111", "1")


def test_nprot_de_15_digitos_nao_autoriza_nem_antes_do_xsd() -> None:
    retorno = desenvelopar(
        c.ret_nfcom(CHAVE, protocolo="343260000000012"), servicos_soap.NFCOM_RECEPCAO
    )

    resultado = interpretar_retorno(PERFIL, retorno)

    assert resultado.cstat == "100" and resultado.protocolo_xml is not None
    assert resultado.autorizada is False
