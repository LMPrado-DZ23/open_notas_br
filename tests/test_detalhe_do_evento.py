"""`detalhe_do_evento`: a comparação única de conteúdo dos eventos (carta de correção, vinculação, desacordo, BP-e).

A reconsulta não confirma um evento com a prova de outro: o mesmo tipo e a mesma sequência não bastam, o `detEvento`
tem de ser o mesmo. Dentro do `procEvento*` (com o retorno do autorizador) ou fora dele, assinado em outro instante, o
mesmo pedido dá o mesmo detalhe.
"""

from __future__ import annotations

from app.core.retorno_de_evento import detalhe_do_evento

NS = "http://www.portalfiscal.inf.br/nfe"


def _evento(texto: str, dh: str = "2026-12-26T10:00:00-03:00", seq: int = 1) -> str:
    return (
        f'<evento xmlns="{NS}" versao="1.00"><infEvento Id="ID1101101"><dhEvento>{dh}</dhEvento>'
        f'<nSeqEvento>{seq}</nSeqEvento><detEvento versao="1.00"><descEvento>Carta de Correcao</descEvento>'
        f"<xCorrecao>{texto}</xCorrecao></detEvento></infEvento>"
        '<Signature xmlns="http://www.w3.org/2000/09/xmldsig#"><SignatureValue>AAA</SignatureValue></Signature>'
        "</evento>"
    )


def test_mesmo_pedido_dentro_e_fora_do_proc_e_em_outro_instante() -> None:
    sozinho = _evento("Texto da carta")
    no_proc = f'<procEventoNFe xmlns="{NS}" versao="1.00">{_evento("Texto da carta", dh="2026-12-26T11:00:00-03:00")}<retEvento/></procEventoNFe>'
    assert detalhe_do_evento(sozinho) == detalhe_do_evento(no_proc) != b""


def test_outro_texto_nao_e_o_mesmo_evento() -> None:
    assert detalhe_do_evento(_evento("Texto um")) != detalhe_do_evento(_evento("Texto dois"))


def test_sem_xml_ou_sem_detalhe_nao_casa_com_nada() -> None:
    assert (
        detalhe_do_evento(None)
        == detalhe_do_evento("<x/>")
        == detalhe_do_evento("não é xml")
        == b""
    )
