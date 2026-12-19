"""Cancelamento municipal com pedido anterior sem desfecho: o A1 que não abre na consulta prévia é erro de certificado.

Depois do envio é diferente: o pedido já saiu, e a consulta que falha só deixa o desfecho em dúvida.
"""

from __future__ import annotations

from app.certificates.cofre import ErroCertificado
from app.nfse.abrasf204.transporte import ErroTransporteAbrasf

from tests.apoio_emissao_municipal import cancelamento_ok, consulta_ok, consulta_sem_nota
from tests.test_nfse_emissao_municipal_contraprova import _autorizada, _cancelar, _eventos

pytest_plugins = ["tests.apoio_fixtures_municipal"]


async def test_a1_que_nao_abre_na_consulta_previa_e_erro_de_certificado(
    cliente, sessao_db, prestador, transporte
) -> None:
    invoice_id = await _autorizada(cliente, prestador)
    transporte.respostas["CancelarNfse"] = [ErroTransporteAbrasf("timeout"), cancelamento_ok()]
    transporte.respostas["ConsultarNfsePorRps"] = [
        consulta_sem_nota(),
        ErroCertificado("o certificado A1 não abre"),
        consulta_ok(),
    ]
    assert (await _cancelar(cliente, prestador, invoice_id)).status_code == 502
    enviados = transporte.operacoes().count("CancelarNfse")

    segunda = await _cancelar(cliente, prestador, invoice_id)

    assert segunda.status_code == 422, segunda.text
    assert segunda.json()["origem"] == "CERTIFICADO"
    assert "o certificado A1 não abre" in segunda.json()["detail"]
    assert transporte.operacoes().count("CancelarNfse") == enviados, "nada foi reenviado"
    falha = (await _eventos(sessao_db, invoice_id, "cancelamento_falhou"))[-1]
    assert "o certificado A1 não abre" in falha.mensagem
    # A dúvida do primeiro pedido continua: o terceiro consulta antes de reenviar.
    terceira = await _cancelar(cliente, prestador, invoice_id)
    assert terceira.status_code == 200, terceira.text
    assert transporte.operacoes()[-2:] == ["ConsultarNfsePorRps", "CancelarNfse"]


async def test_a1_que_falha_na_consulta_depois_do_envio_deixa_em_duvida(
    cliente, prestador, transporte
) -> None:
    invoice_id = await _autorizada(cliente, prestador)
    transporte.respostas["CancelarNfse"] = [ErroTransporteAbrasf("timeout")]
    transporte.respostas["ConsultarNfsePorRps"] = [ErroCertificado("o certificado A1 não abre")]
    resposta = await _cancelar(cliente, prestador, invoice_id)
    assert resposta.status_code == 502, resposta.text
    assert resposta.json().get("origem") != "CERTIFICADO"
