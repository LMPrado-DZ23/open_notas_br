# ruff: noqa: F811  (os parâmetros `transporte_rtc` são a fixture importada abaixo)
"""Eventos da reforma (NT 2026.011 v1.00) com autor pessoa física (CPF).

Conferido evento por evento, na NT e no XSD: a parte genérica é `P10 CNPJ` / `P11 CPF` (escolha) e cada um dos 7 eventos
gerados aqui tem a regra "CNPJ/CPF do Autor diverge do CNPJ/CPF do Emitente/Destinatário da NF-e":

| Evento | Seção da NT | Autor |
|---|---|---|
| 112110 | 2.3 | emitente ou destinatário, conforme `tpNF` |
| 112120 | 2.4 | emitente (adquirente) |
| 112130 | 2.6 | emitente |
| 112140 | 2.7 | emitente da nota de débito |
| 112150 | 2.8 | emitente |
| 211122 | 2.13 | emitente ou destinatário, conforme `tpNF` |
| 211134 | 2.17 | destinatário |

Nenhum restringe o autor a CNPJ: os 7 aceitam CPF, e nenhum é recusado. O autor é o titular do certificado; o CPF tem de
estar cadastrado no tenant (`/v1/me/produtores-rurais`).
"""

from __future__ import annotations

import pytest
from app.certificates.cofre import CertificadoA1
from app.nfe.eventos_rtc import EVENTOS, ErroEventoRTC, assinar_env_evento, montar_env_evento
from app.nfe.transporte import ErroTransporte
from lxml import etree

from tests.eventos_rtc_comum import CHAVE, retorno_evento
from tests.test_fase2_certificado import SENHA
from tests.test_nfe_eventos_rtc import evento
from tests.test_nfe_eventos_rtc_rota import _svrs_cadastrada, transporte_rtc  # noqa: F401
from tests.test_produtor_rural_rotas import (
    CPF,
    OUTRO_CPF,
    _cadastrar,
    _logs_como_no_boot,
    _sem_cpf,
    _subir_certificado,
    pfx_e_cpf,
)

NS = "http://www.portalfiscal.inf.br/nfe"
DATAS = {
    "112110": {"ind_quitacao": "1"},
    "112150": {"data_previsao_entrega": "2026-12-20"},
}


@pytest.fixture(autouse=True)
def _relogio_com_os_eventos_disponiveis(monkeypatch):
    from datetime import datetime

    from app.nfe import eventos_rtc

    monkeypatch.setattr(
        eventos_rtc, "_agora", lambda: datetime.fromisoformat("2027-01-18T12:00:00-03:00")
    )


def _autor(xml: bytes) -> tuple[str | None, str | None]:
    inf = etree.fromstring(xml).find(f".//{{{NS}}}infEvento")
    assert inf is not None
    return inf.findtext(f"{{{NS}}}CPF"), inf.findtext(f"{{{NS}}}CNPJ")


@pytest.mark.parametrize("tipo", sorted(EVENTOS))
def test_cada_evento_aceita_autor_cpf_e_passa_no_xsd(tipo: str) -> None:
    certificado = CertificadoA1.de_pfx(pfx_e_cpf(), SENHA.decode())
    lote = montar_env_evento((evento(tipo, cnpj=CPF),), id_lote="1")
    assinado = assinar_env_evento(lote, certificado)  # valida o envEvento no XSD
    assert _autor(assinado) == (CPF, None)


def test_cpf_de_autor_invalido_e_recusado_sem_o_valor() -> None:
    invalido = CPF[:-1] + "0"
    with pytest.raises(ErroEventoRTC) as erro:
        evento("112110", cnpj=invalido)
    assert invalido not in str(erro.value)


class TestRotaComECpf:
    async def test_evento_sai_com_autor_cpf(self, cliente, tenant_pronto, transporte_rtc, caplog):
        _logs_como_no_boot(caplog)
        cab = tenant_pronto["cabecalho"]
        await _subir_certificado(cliente, cab, pfx_e_cpf())
        await _cadastrar(cliente, cab)
        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/eventos-rtc", json={"tipo": "112110", **DATAS["112110"]}, headers=cab
        )
        assert resposta.status_code == 200, resposta.text
        assert _autor(transporte_rtc["enviados"][0]) == (CPF, None)
        _sem_cpf(resposta.text + caplog.text)

    async def test_e_cpf_sem_cadastro_e_recusado_antes_de_enviar(
        self, cliente, tenant_pronto, transporte_rtc
    ):
        cab = tenant_pronto["cabecalho"]
        await _cadastrar(cliente, cab)
        await _subir_certificado(cliente, cab, pfx_e_cpf(OUTRO_CPF))
        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/eventos-rtc", json={"tipo": "112110"}, headers=cab
        )
        assert resposta.json()["codigo"] == "EMITENTE_CPF_NAO_CADASTRADO"
        assert transporte_rtc["enviados"] == []
        _sem_cpf(resposta.text, CPF, OUTRO_CPF)

    async def test_e_cnpj_segue_com_autor_cnpj(self, cliente, tenant_pronto, transporte_rtc):
        resposta = await cliente.post(
            f"/v1/nfe/{CHAVE}/eventos-rtc",
            json={"tipo": "112110"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        assert _autor(transporte_rtc["enviados"][0]) == (None, "11222333000181")

    async def test_repeticao_e_queda(self, cliente, tenant_pronto, transporte_rtc, app_teste):
        cab = tenant_pronto["cabecalho"]
        await _subir_certificado(cliente, cab, pfx_e_cpf())
        await _cadastrar(cliente, cab)
        transporte_rtc["resposta"] = retorno_evento(cstat="573")
        repetido = await cliente.post(
            f"/v1/nfe/{CHAVE}/eventos-rtc", json={"tipo": "112110"}, headers=cab
        )
        assert repetido.status_code == 200 and repetido.json()["ja_estava_registrado"] is True

        from app.api.v1 import nfe_eventos_rtc

        class Cai:
            async def enviar(self, **_):
                raise ErroTransporte("queda simulada")

        app_teste.dependency_overrides[nfe_eventos_rtc.obter_transporte] = lambda: Cai()
        caiu = await cliente.post(
            f"/v1/nfe/{CHAVE}/eventos-rtc", json={"tipo": "112150", **DATAS["112150"]}, headers=cab
        )
        assert caiu.status_code == 504, caiu.text

    async def test_outro_tenant_nao_ve_o_historico(self, cliente, tenant_pronto, transporte_rtc):
        from tests.nfe_comum import tenant_com_escopo

        cab = tenant_pronto["cabecalho"]
        await _subir_certificado(cliente, cab, pfx_e_cpf())
        await _cadastrar(cliente, cab)
        assert (
            await cliente.post(f"/v1/nfe/{CHAVE}/eventos-rtc", json={"tipo": "112110"}, headers=cab)
        ).status_code == 200
        outro = await tenant_com_escopo(cliente)
        historico = await cliente.get(f"/v1/nfe/{CHAVE}/eventos-rtc", headers=outro["cabecalho"])
        assert historico.status_code in (200, 404)
        assert "112110" not in historico.text
