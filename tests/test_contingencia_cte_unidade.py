"""Peças do EPEC do CT-e sem banco nem rede: leitura dos campos do CT-e, justificativa e `dhRegEvento`."""

from __future__ import annotations

import pytest
from app.contingencia.cte import dados_do_epec
from app.cte import evento, evento_retorno

from tests import cteos_comum

NS = "http://www.portalfiscal.inf.br/cte"


def _cte(icms: str) -> bytes:
    return (
        f'<CTe xmlns="{NS}"><infCte Id="CTe1"><ide><modal>01</modal><tpCTe>0</tpCTe>'
        "<UFIni>GO</UFIni><UFFim>DF</UFFim><dhEmi>2026-12-14T08:00:00-03:00</dhEmi>"
        "<toma3><toma>3</toma></toma3></ide>"
        "<dest><CPF>12345678909</CPF><enderDest><UF>DF</UF></enderDest></dest>"
        "<vPrest><vTPrest>10.00</vTPrest></vPrest>"
        f"<imp><ICMS>{icms}</ICMS></imp>"
        "<infCTeNorm><infCarga><vCarga>50.00</vCarga></infCarga></infCTeNorm></infCte></CTe>"
    ).encode()


@pytest.mark.parametrize(
    ("icms", "esperado"),
    [
        ("<ICMS45><CST>40</CST></ICMS45>", "0.00"),  # sem destaque: o EPEC leva zero
        ("<ICMS60><CST>60</CST><vICMSSTRet>1.20</vICMSSTRet></ICMS60>", "1.20"),
        ("<ICMSOutraUF><CST>90</CST><vICMSOutraUF>2.30</vICMSOutraUF></ICMSOutraUF>", "2.30"),
    ],
)
def test_vicms_do_epec_e_o_do_grupo_do_cte(icms: str, esperado: str) -> None:
    """IP05: "Valor do ICMS: vICMS, vICMSRet ou vICMSOutraUF" (MOC CT-e 4.00 §6.1)."""
    dados = dados_do_epec(_cte(icms), justificativa="x" * 15)
    assert dados.valor_icms == esperado
    assert (dados.cpf_tomador, dados.cnpj_tomador, dados.uf_tomador) == ("12345678909", None, "DF")
    assert (dados.uf_inicio, dados.uf_fim, dados.valor_carga) == ("GO", "DF", "50.00")


def test_justificativa_normalizada_curta_e_recusada() -> None:
    dados = dados_do_epec(
        _cte("<ICMS45><CST>40</CST></ICMS45>"), justificativa="a" + " " * 20 + "b"
    )
    with pytest.raises(evento.ErroEventoCTe, match="justificativa do EPEC"):
        evento.montar_epec(chave="5" * 44, cnpj="11222333000181", dados=dados, ambiente="2")


def test_retorno_do_evento_traz_a_data_do_registro() -> None:
    lido = evento_retorno.interpretar_retorno(cteos_comum.ret_evento("136", tipo="110113"))
    assert lido.registrado_em == "2026-11-27T10:00:00-03:00"
    sem = evento_retorno.interpretar_retorno(cteos_comum.ret_evento("999", protocolo=None))
    assert sem.registrado_em is None
