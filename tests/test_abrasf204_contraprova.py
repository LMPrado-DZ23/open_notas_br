"""Defeitos reproduzidos pela contraprova independente do PR #167 (M1-M4, B1-B3, B6-B10, errata).

Cada classe nomeia o item. Os testes nasceram vermelhos contra o commit 1dd98ea.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote

import pytest
from app.certificates.cofre import CertificadoA1
from app.nfse.abrasf204 import esquema
from app.nfse.abrasf204.driver import (
    CODIGO_RETORNO_DIVERGENTE,
    ConfiguracaoAbrasf204,
    CredencialWs,
    DriverAbrasf204,
    ErroTransporteAbrasf,
)
from app.nfse.abrasf204.esquema import NS_DSIG, ErroLeiauteAbrasf, ler_xml
from app.nfse.abrasf204.modelo import IdentificacaoRps, Lote
from app.nfse.abrasf204.montagem import montar_gerar_nfse, montar_rps
from app.nfse.abrasf204.retorno import interpretar
from app.nfse.abrasf204.soap import Operacao
from app.nfse.drivers import CategoriaErro

from tests.apoio_abrasf204 import (
    CNPJ_PRESTADOR,
    IBGE_FICTICIO,
    URL_FICTICIA,
    TransporteFalso,
    comp_nfse,
    envelope_soap,
    lista_erros,
    lista_erros_lote,
    lote_exemplo,
    pedido_exemplo,
    prestador,
    resposta,
    rps_exemplo,
)

USUARIO = "abc12"
SENHA = "abc12345&<x"


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    from tests.test_fase2_certificado import SENHA as SENHA_PFX
    from tests.test_fase2_certificado import gerar_pfx

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA_PFX.decode())


def _driver(transporte, certificado=None, credencial=None, **conf) -> DriverAbrasf204:
    return DriverAbrasf204(
        configuracao=ConfiguracaoAbrasf204(codigo_ibge=IBGE_FICTICIO, url=URL_FICTICIA, **conf),
        transporte=transporte,
        certificado=certificado,
        credencial=credencial,
    )


def _confirmacao(numero: str = "2026000001", cnpj: str = CNPJ_PRESTADOR) -> str:
    return (
        '<RetCancelamento><NfseCancelamento versao="2.04"><Confirmacao><Pedido>'
        f"<InfPedidoCancelamento><IdentificacaoNfse><Numero>{numero}</Numero>"
        f"<CpfCnpj><Cnpj>{cnpj}</Cnpj></CpfCnpj><CodigoMunicipio>{IBGE_FICTICIO}</CodigoMunicipio>"
        "</IdentificacaoNfse><CodigoCancelamento>1</CodigoCancelamento></InfPedidoCancelamento>"
        "</Pedido><DataHora>2026-12-10T15:00:00</DataHora></Confirmacao></NfseCancelamento>"
        "</RetCancelamento>"
    )


def _todo_o_texto(resultado, caplog) -> str:
    logs = " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
    return repr(resultado) + (resultado.xml_retorno or b"").decode("utf-8", "replace") + logs


class TestM1CredencialEmTodosOsCampos:
    async def test_eco_no_retorno_nao_fica_no_xml_guardado_nem_nos_extras(
        self, certificado, caplog
    ) -> None:
        eco = resposta(
            "GerarNfseResposta",
            "<ListaMensagemRetorno><MensagemRetorno><Codigo>E999</Codigo>"
            f"<Mensagem>login {USUARIO} senha {SENHA.replace('&', '&amp;').replace('<', '&lt;')}"
            "</Mensagem></MensagemRetorno></ListaMensagemRetorno>",
        )
        transporte = TransporteFalso(envelope_soap(Operacao.GERAR_NFSE, eco))
        credencial = CredencialWs(usuario=USUARIO, senha=SENHA)
        with caplog.at_level(logging.DEBUG):
            resultado = await _driver(transporte, certificado, credencial).gerar_nfse(rps_exemplo())
        texto = _todo_o_texto(resultado, caplog)
        assert USUARIO not in texto
        assert SENHA not in texto
        assert "abc12345" not in texto
        assert resultado.extras["retorno"].erros[0].mensagem == "login *** senha ***"

    async def test_eco_num_fault_nao_fica_no_xml_guardado(self, certificado, caplog) -> None:
        fault = (
            '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body><s:Fault>'
            f"<faultstring>usuario {USUARIO} recusado</faultstring></s:Fault></s:Body></s:Envelope>"
        ).encode()
        credencial = CredencialWs(usuario=USUARIO, senha=SENHA)
        with caplog.at_level(logging.DEBUG):
            resultado = await _driver(TransporteFalso(fault), certificado, credencial).gerar_nfse(
                rps_exemplo()
            )
        assert USUARIO not in _todo_o_texto(resultado, caplog)
        assert b"***" in resultado.xml_retorno


class TestB2FormasDoSegredo:
    def test_prefixo_nao_deixa_sufixo(self) -> None:
        driver = _driver(
            TransporteFalso(b""), credencial=CredencialWs(usuario="abc", senha="abc123")
        )
        assert driver._ocultar("senha abc123 usuario abc") == "senha *** usuario ***"

    @pytest.mark.parametrize(
        "forma",
        [
            base64.b64encode(f"{USUARIO}:{SENHA}".encode()).decode(),
            base64.b64encode(SENHA.encode()).decode(),
            quote(SENHA, safe=""),
            SENHA.replace("&", "&amp;").replace("<", "&lt;"),
            f"{USUARIO}:{SENHA}",
        ],
        ids=["basic", "base64", "url", "xml", "par"],
    )
    async def test_formas_codificadas(self, forma, certificado) -> None:
        erro = ErroTransporteAbrasf(f"401 Authorization: Basic {forma}")
        credencial = CredencialWs(usuario=USUARIO, senha=SENHA)
        resultado = await _driver(TransporteFalso(erro), certificado, credencial).gerar_nfse(
            rps_exemplo()
        )
        assert forma not in resultado.mensagem
        assert "abc12345" not in resultado.mensagem


class TestM2RetornoConferidoComOPedido:
    @staticmethod
    def _divergente(resultado) -> None:
        assert resultado.sucesso is False
        assert resultado.codigo == CODIGO_RETORNO_DIVERGENTE
        assert resultado.erro_categoria is CategoriaErro.MUNICIPIO
        assert resultado.mensagem.startswith("retorno não corresponde ao pedido")

    async def test_gerar_com_nota_de_outro_rps(self, certificado) -> None:
        ok = resposta("GerarNfseResposta", f"<ListaNfse>{comp_nfse(rps=99)}</ListaNfse>")
        transporte = TransporteFalso(envelope_soap(Operacao.GERAR_NFSE, ok))
        self._divergente(await _driver(transporte, certificado).gerar_nfse(rps_exemplo(1)))

    async def test_gerar_com_nota_de_outro_prestador(self, certificado) -> None:
        outro = comp_nfse().replace(f"<Cnpj>{CNPJ_PRESTADOR}</Cnpj>", "<Cnpj>99888777000166</Cnpj>")
        ok = resposta("GerarNfseResposta", f"<ListaNfse>{outro}</ListaNfse>")
        transporte = TransporteFalso(envelope_soap(Operacao.GERAR_NFSE, ok))
        self._divergente(await _driver(transporte, certificado).gerar_nfse(rps_exemplo(1)))

    async def test_lote_de_tres_com_uma_nota(self, certificado) -> None:
        ok = resposta(
            "EnviarLoteRpsSincronoResposta",
            f"<NumeroLote>7</NumeroLote><ListaNfse>{comp_nfse(rps=50)}</ListaNfse>",
        )
        transporte = TransporteFalso(envelope_soap(Operacao.RECEPCIONAR_LOTE_RPS_SINCRONO, ok))
        resultado = await _driver(transporte, certificado).enviar_lote_sincrono(lote_exemplo(3))
        self._divergente(resultado)

    async def test_lote_com_todas_menos_uma(self, certificado) -> None:
        notas = comp_nfse("1", rps=1) + comp_nfse("2", rps=2)
        ok = resposta("EnviarLoteRpsSincronoResposta", f"<ListaNfse>{notas}</ListaNfse>")
        transporte = TransporteFalso(envelope_soap(Operacao.RECEPCIONAR_LOTE_RPS_SINCRONO, ok))
        resultado = await _driver(transporte, certificado).enviar_lote_sincrono(lote_exemplo(3))
        self._divergente(resultado)

    async def test_lote_com_numero_de_outro_lote(self, certificado) -> None:
        ok = resposta(
            "EnviarLoteRpsSincronoResposta",
            f"<NumeroLote>8</NumeroLote><ListaNfse>{comp_nfse(rps=1)}</ListaNfse>",
        )
        transporte = TransporteFalso(envelope_soap(Operacao.RECEPCIONAR_LOTE_RPS_SINCRONO, ok))
        resultado = await _driver(transporte, certificado).enviar_lote_sincrono(lote_exemplo(1))
        self._divergente(resultado)

    async def test_recepcao_com_numero_de_outro_lote(self, certificado) -> None:
        ok = resposta(
            "EnviarLoteRpsResposta",
            "<NumeroLote>8</NumeroLote><DataRecebimento>2026-12-10T10:00:00</DataRecebimento>"
            "<Protocolo>P9</Protocolo>",
        )
        transporte = TransporteFalso(envelope_soap(Operacao.RECEPCIONAR_LOTE_RPS, ok))
        self._divergente(await _driver(transporte, certificado).recepcionar_lote(lote_exemplo(1)))

    async def test_consulta_por_rps_devolve_outro(self) -> None:
        ok = resposta("ConsultarNfseRpsResposta", comp_nfse(rps=2))
        transporte = TransporteFalso(envelope_soap(Operacao.CONSULTAR_NFSE_POR_RPS, ok))
        resultado = await _driver(transporte).consultar_nfse_por_rps(
            IdentificacaoRps(numero=1, serie="A1"), prestador()
        )
        self._divergente(resultado)

    async def test_consulta_de_lote_com_nota_de_outro_prestador(self) -> None:
        outro = comp_nfse().replace(f"<Cnpj>{CNPJ_PRESTADOR}</Cnpj>", "<Cnpj>99888777000166</Cnpj>")
        ok = resposta(
            "ConsultarLoteRpsResposta", f"<Situacao>4</Situacao><ListaNfse>{outro}</ListaNfse>"
        )
        transporte = TransporteFalso(envelope_soap(Operacao.CONSULTAR_LOTE_RPS, ok))
        self._divergente(await _driver(transporte).consultar_lote("P9", prestador()))

    @pytest.mark.parametrize(
        "confirmacao",
        [_confirmacao(numero="999"), _confirmacao(cnpj="99888777000166")],
        ids=["outra_nota", "outro_prestador"],
    )
    async def test_cancelamento_confirma_outra_nota(self, certificado, confirmacao) -> None:
        ok = resposta("CancelarNfseResposta", confirmacao)
        transporte = TransporteFalso(envelope_soap(Operacao.CANCELAR_NFSE, ok))
        self._divergente(await _driver(transporte, certificado).cancelar_nfse(pedido_exemplo()))

    async def test_numero_com_zero_a_esquerda_corresponde(self, certificado) -> None:
        ok = resposta("CancelarNfseResposta", _confirmacao(numero="02026000001"))
        transporte = TransporteFalso(envelope_soap(Operacao.CANCELAR_NFSE, ok))
        resultado = await _driver(transporte, certificado).cancelar_nfse(pedido_exemplo())
        assert resultado.sucesso is True


class TestM3EntradaInvalidaNaoEscapa:
    @pytest.mark.parametrize(
        ("mudar", "campo"),
        [
            (
                lambda r: replace(r, servico=replace(r.servico, discriminacao="a\x00b")),
                "Discriminacao",
            ),
            (lambda r: replace(r, identificacao=replace(r.identificacao, serie=5)), "Serie"),
            (
                lambda r: replace(
                    r,
                    servico=replace(
                        r.servico,
                        valores=replace(r.servico.valores, valor_servicos=Decimal("1E+40")),
                    ),
                ),
                "ValorServicos",
            ),
            (lambda r: replace(r, id_declaracao="rps\x01"), "Id"),
            (lambda r: replace(r, id_declaracao=7), "Id"),
            (lambda r: replace(r, identificacao=replace(r.identificacao, tipo=None)), "Tipo"),
        ],
        ids=["controle", "serie_int", "decimal_enorme", "id_controle", "id_int", "tipo_none"],
    )
    async def test_vira_erro_de_validacao_com_o_campo(self, certificado, mudar, campo) -> None:
        rps = mudar(rps_exemplo())
        with pytest.raises(ErroLeiauteAbrasf, match=campo):
            montar_gerar_nfse(montar_rps(rps))
        transporte = TransporteFalso(b"")
        resultado = await _driver(transporte, certificado).gerar_nfse(rps)
        assert resultado.erro_categoria is CategoriaErro.VALIDACAO
        assert campo in resultado.mensagem
        assert transporte.envios == []


class TestM4IdsDuplicados:
    @pytest.mark.parametrize(
        "lote",
        [
            Lote(
                "lote7",
                7,
                prestador(),
                (rps_exemplo(1, id_declaracao="x"), rps_exemplo(2, id_declaracao="x")),
            ),
            Lote("rps1", 7, prestador(), (rps_exemplo(1),)),
        ],
        ids=["rps_repetido", "lote_igual_rps"],
    )
    async def test_recusado_antes_de_assinar(self, certificado, lote) -> None:
        transporte = TransporteFalso(b"")
        resultado = await _driver(transporte, certificado).enviar_lote_sincrono(lote)
        assert resultado.erro_categoria is CategoriaErro.VALIDACAO
        assert "Id duplicado" in resultado.mensagem
        assert transporte.envios == []


class TestB1SoCaminhosDoXsd:
    def test_lista_escondida_na_signature_nao_vira_erro(self) -> None:
        escondida = lista_erros("E1").replace(
            "<ListaMensagemRetorno>",
            '<ListaMensagemRetorno xmlns="http://www.abrasf.org.br/nfse.xsd">',
        )
        assinatura = (
            f'<Signature xmlns="{NS_DSIG}"><SignedInfo>'
            '<CanonicalizationMethod Algorithm="http://www.w3.org/TR/2001/REC-xml-c14n-20010315"/>'
            '<SignatureMethod Algorithm="http://www.w3.org/2000/09/xmldsig#rsa-sha1"/>'
            '<Reference URI="#x"><DigestMethod Algorithm="http://www.w3.org/2000/09/xmldsig#sha1"/>'
            "<DigestValue>AA==</DigestValue></Reference></SignedInfo><SignatureValue>AA==</SignatureValue>"
            f"<Object>{escondida}</Object></Signature>"
        )
        comp = comp_nfse().replace("</InfNfse></Nfse>", f"</InfNfse>{assinatura}</Nfse>")
        retorno = interpretar(
            Operacao.GERAR_NFSE,
            resposta("GerarNfseResposta", f"<ListaNfse>{comp}</ListaNfse>").encode(),
        )
        assert retorno.erros == ()
        assert retorno.sucesso is True


class TestB3DoctypeEmQualquerCodificacao:
    def test_utf16_com_doctype(self) -> None:
        xml = '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE a [<!ENTITY x "y">]><a>&x;</a>'
        with pytest.raises(ErroLeiauteAbrasf, match="DOCTYPE"):
            ler_xml(xml.encode("utf-16"), contexto="teste")

    def test_utf16_sem_doctype_e_lido(self) -> None:
        xml = '<?xml version="1.0" encoding="UTF-16"?><a/>'
        assert ler_xml(xml.encode("utf-16"), contexto="teste").tag == "a"


class TestB6SituacaoDoLote:
    async def test_situacao_3_com_lista_nfse_nao_e_sucesso(self) -> None:
        ok = resposta(
            "ConsultarLoteRpsResposta",
            f"<Situacao>3</Situacao><ListaNfse>{comp_nfse()}</ListaNfse>",
        )
        retorno = interpretar(Operacao.CONSULTAR_LOTE_RPS, ok.encode())
        assert retorno.sucesso is False
        transporte = TransporteFalso(envelope_soap(Operacao.CONSULTAR_LOTE_RPS, ok))
        resultado = await _driver(transporte).consultar_lote("P9", prestador())
        assert resultado.sucesso is False
        assert "PROCESSADO_COM_ERRO" in resultado.mensagem


class TestB7SimNaoObrigatorio:
    @pytest.mark.parametrize("campo", ["optante_simples_nacional", "incentivo_fiscal"])
    def test_none_nao_vira_nao(self, campo) -> None:
        with pytest.raises(ErroLeiauteAbrasf, match="exige bool"):
            montar_rps(replace(rps_exemplo(), **{campo: None}))


class TestB8MensagemAgregada:
    async def test_inclui_rps_e_correcao(self, certificado) -> None:
        erros = lista_erros_lote((2, "E50"))
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.RECEPCIONAR_LOTE_RPS_SINCRONO,
                resposta("EnviarLoteRpsSincronoResposta", erros),
            )
        )
        resultado = await _driver(transporte, certificado).enviar_lote_sincrono(lote_exemplo(2))
        assert resultado.mensagem == "E50 (RPS 2/A1/1): Erro E50 no RPS 2"

        transporte = TransporteFalso(
            envelope_soap(Operacao.GERAR_NFSE, resposta("GerarNfseResposta", lista_erros("E160")))
        )
        resultado = await _driver(transporte, certificado).gerar_nfse(rps_exemplo())
        assert resultado.mensagem == "E160: Mensagem do código E160 (correção: Corrija o campo.)"


class TestB10DestinoDaUrl:
    @pytest.mark.parametrize(
        "url",
        [
            "https://127.0.0.1/ws",
            "https://10.0.0.5/ws",
            "https://169.254.169.254/ws",
            "https://2130706433/ws",
            "https://0x7f.0.0.1/ws",
            "https://localhost/ws",
            "https://nfse.internal/ws",
        ],
    )
    def test_endereco_interno_recusado(self, url) -> None:
        with pytest.raises(ValueError, match="interno"):
            ConfiguracaoAbrasf204(codigo_ibge=IBGE_FICTICIO, url=url)


class TestErrataConferidaNaCarga:
    def test_hash_bate_com_o_manifesto(self) -> None:
        manifesto = json.loads(Path("data/xsd_manifest.json").read_text(encoding="utf-8"))
        assert manifesto["abrasf-2.04-errata/nfse-v2-04-errata.xsd"] == esquema.SHA256_SCHEMA
        assert (
            manifesto["abrasf-2.04-errata/xmldsig-core-schema20020212.xsd"]
            == esquema.SHA256_XMLDSIG
        )
        assert hashlib.sha256(esquema.SCHEMA.read_bytes()).hexdigest() == esquema.SHA256_SCHEMA

    def test_hash_divergente_impede_a_carga(self, monkeypatch) -> None:
        esquema.validador.cache_clear()
        monkeypatch.setattr(esquema, "SHA256_SCHEMA", "0" * 64)
        try:
            with pytest.raises(ErroLeiauteAbrasf, match="sha256"):
                esquema.validador()
        finally:
            esquema.validador.cache_clear()

    def test_xmldsig_divergente_impede_a_carga(self, monkeypatch) -> None:
        esquema.validador.cache_clear()
        monkeypatch.setattr(esquema, "SHA256_XMLDSIG", "0" * 64)
        try:
            with pytest.raises(ErroLeiauteAbrasf, match="sha256"):
                esquema.validador()
        finally:
            esquema.validador.cache_clear()
