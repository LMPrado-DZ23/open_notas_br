"""Driver ABRASF 2.04 ponta a ponta contra transporte falso e retornos sintéticos no leiaute oficial.

Nenhum teste fala com prefeitura: o município é fictício (`9999901`, URL `.test`).
"""

from __future__ import annotations

import logging
from dataclasses import replace

import pytest
from app.certificates.cofre import CertificadoA1
from app.nfse.abrasf204.driver import (
    ConfiguracaoAbrasf204,
    CredencialWs,
    DriverAbrasf204,
    ErroTransporteAbrasf,
)
from app.nfse.abrasf204.esquema import NS_DSIG, NS_NFSE
from app.nfse.abrasf204.modelo import IdentificacaoRps, Lote
from app.nfse.abrasf204.retorno import SituacaoLote
from app.nfse.abrasf204.soap import Operacao
from app.nfse.drivers import CategoriaErro
from lxml import etree
from signxml import DigestAlgorithm, SignatureConfiguration, SignatureMethod, XMLVerifier

from tests.apoio_abrasf204 import (
    IBGE_FICTICIO,
    URL_FICTICIA,
    TransporteFalso,
    comp_nfse,
    dados_enviados,
    envelope_soap,
    lista_alertas,
    lista_erros,
    lista_erros_lote,
    lote_exemplo,
    pedido_exemplo,
    prestador,
    resposta,
    rps_exemplo,
)

N = {"n": NS_NFSE, "ds": NS_DSIG}
SENHA_WS = "s3nh4-municipal-secreta"
USUARIO_WS = "usuario-ws-secreto"
CONFIG_SHA1 = SignatureConfiguration(
    signature_methods=frozenset({SignatureMethod.RSA_SHA1}),
    digest_algorithms=frozenset({DigestAlgorithm.SHA1}),
    location="./",
)


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    from tests.test_fase2_certificado import SENHA, gerar_pfx

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def _driver(transporte, certificado=None, **conf) -> DriverAbrasf204:
    return DriverAbrasf204(
        configuracao=ConfiguracaoAbrasf204(codigo_ibge=IBGE_FICTICIO, url=URL_FICTICIA, **conf),
        transporte=transporte,
        certificado=certificado,
    )


def _verificar(elemento: etree._Element, certificado: CertificadoA1) -> str:
    """Verifica a assinatura filha direta de `elemento` e devolve o Id assinado."""
    _, cadeia = certificado.material_para_assinatura()
    resultado = XMLVerifier().verify(
        etree.tostring(elemento), x509_cert=cadeia[0], expect_config=CONFIG_SHA1
    )
    return resultado.signed_xml.get("Id")


class TestConfiguracao:
    def test_exige_https(self) -> None:
        with pytest.raises(ValueError, match="https"):
            ConfiguracaoAbrasf204(
                codigo_ibge=IBGE_FICTICIO, url="http://nfse.municipio-ficticio.test"
            )

    def test_versao_soap(self) -> None:
        with pytest.raises(ValueError, match="SOAP"):
            ConfiguracaoAbrasf204(codigo_ibge=IBGE_FICTICIO, url=URL_FICTICIA, versao_soap="1.0")


class TestGerarNfse:
    OK = resposta("GerarNfseResposta", f"<ListaNfse>{comp_nfse()}{lista_alertas('A1')}</ListaNfse>")

    async def test_sucesso_com_rps_assinado(self, certificado) -> None:
        transporte = TransporteFalso(envelope_soap(Operacao.GERAR_NFSE, self.OK))
        resultado = await _driver(transporte, certificado).gerar_nfse(rps_exemplo())

        assert resultado.sucesso is True
        assert resultado.numero_nfse == "2026000001"
        assert resultado.erro_categoria is None
        assert resultado.extras["retorno"].alertas[0].codigo == "A1"

        envio = transporte.envios[0]
        assert envio["url"] == URL_FICTICIA
        assert envio["acao_soap"] == "http://nfse.abrasf.org.br/GerarNfse"
        assert envio["versao_soap"] == "1.1"
        cabecalho, dados = dados_enviados(envio, Operacao.GERAR_NFSE)
        assert cabecalho.findtext("n:versaoDados", namespaces=N) == "2.04"
        assert resultado.xml_enviado == etree.tostring(dados, encoding="UTF-8")
        assert _verificar(dados.find("n:Rps", N), certificado) == "rps1"

    async def test_erro_do_municipio(self, certificado) -> None:
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.GERAR_NFSE, resposta("GerarNfseResposta", lista_erros("E160", "E10"))
            )
        )
        resultado = await _driver(transporte, certificado).gerar_nfse(rps_exemplo())
        assert resultado.sucesso is False
        assert resultado.codigo == "E160"
        assert resultado.mensagem == (
            "E160: Mensagem do código E160 (correção: Corrija o campo.); "
            "E10: Mensagem do código E10 (correção: Corrija o campo.)"
        )
        assert resultado.erro_categoria is CategoriaErro.MUNICIPIO

    async def test_sem_assinatura_quando_o_registro_desliga(self) -> None:
        transporte = TransporteFalso(envelope_soap(Operacao.GERAR_NFSE, self.OK))
        resultado = await _driver(transporte, assina_rps=False).gerar_nfse(rps_exemplo())
        assert resultado.sucesso is True
        _, dados = dados_enviados(transporte.envios[0], Operacao.GERAR_NFSE)
        assert dados.find(".//ds:Signature", N) is None

    async def test_exige_certificado_quando_assina(self) -> None:
        transporte = TransporteFalso(envelope_soap(Operacao.GERAR_NFSE, self.OK))
        resultado = await _driver(transporte).gerar_nfse(rps_exemplo())
        assert resultado.sucesso is False
        assert resultado.erro_categoria is CategoriaErro.INTERNO
        assert "nenhum certificado" in resultado.mensagem
        assert transporte.envios == [], "nada sai sem a assinatura exigida"

    async def test_rps_fora_do_leiaute_nao_e_transmitido(self, certificado) -> None:
        transporte = TransporteFalso(envelope_soap(Operacao.GERAR_NFSE, self.OK))
        base = rps_exemplo()
        rps = replace(base, servico=replace(base.servico, item_lista_servico="99.99"))
        resultado = await _driver(transporte, certificado).gerar_nfse(rps)
        assert resultado.sucesso is False
        assert resultado.erro_categoria is CategoriaErro.VALIDACAO
        assert transporte.envios == []

    async def test_retorno_fora_do_leiaute(self, certificado) -> None:
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.GERAR_NFSE, resposta("GerarNfseResposta", "<Protocolo>1</Protocolo>")
            )
        )
        resultado = await _driver(transporte, certificado).gerar_nfse(rps_exemplo())
        assert resultado.sucesso is False
        assert "fora do XSD" in resultado.mensagem
        assert resultado.xml_retorno is not None

    async def test_soap_12_parametrizado(self, certificado) -> None:
        envelope = envelope_soap(Operacao.GERAR_NFSE, self.OK).replace(
            b"http://schemas.xmlsoap.org/soap/envelope/", b"http://www.w3.org/2003/05/soap-envelope"
        )
        transporte = TransporteFalso(envelope)
        resultado = await _driver(transporte, certificado, versao_soap="1.2").gerar_nfse(
            rps_exemplo()
        )
        assert resultado.sucesso is True
        assert transporte.envios[0]["versao_soap"] == "1.2"


class TestLote:
    OK = resposta(
        "EnviarLoteRpsSincronoResposta",
        "<NumeroLote>7</NumeroLote><DataRecebimento>2026-12-10T10:00:00</DataRecebimento>"
        f"<Protocolo>P1</Protocolo><ListaNfse>{comp_nfse()}{comp_nfse('2026000002', rps=2)}</ListaNfse>",
    )

    async def test_assina_cada_rps_e_depois_o_lote(self, certificado) -> None:
        transporte = TransporteFalso(envelope_soap(Operacao.RECEPCIONAR_LOTE_RPS_SINCRONO, self.OK))
        resultado = await _driver(transporte, certificado).enviar_lote_sincrono(lote_exemplo(2))

        assert resultado.sucesso is True
        assert resultado.protocolo == "P1"
        assert len(resultado.extras["retorno"].nfses) == 2
        assert (
            transporte.envios[0]["acao_soap"]
            == "http://nfse.abrasf.org.br/RecepcionarLoteRpsSincrono"
        )

        _, dados = dados_enviados(transporte.envios[0], Operacao.RECEPCIONAR_LOTE_RPS_SINCRONO)
        assert [etree.QName(e).localname for e in dados] == ["LoteRps", "Signature"]
        assert _verificar(dados, certificado) == "lote7"
        ids = [
            _verificar(rps, certificado) for rps in dados.findall("n:LoteRps/n:ListaRps/n:Rps", N)
        ]
        assert ids == ["rps1", "rps2"]

    async def test_lote_sem_assinatura_de_lote(self, certificado) -> None:
        transporte = TransporteFalso(envelope_soap(Operacao.RECEPCIONAR_LOTE_RPS_SINCRONO, self.OK))
        await _driver(transporte, certificado, assina_lote=False).enviar_lote_sincrono(
            lote_exemplo(1)
        )
        _, dados = dados_enviados(transporte.envios[0], Operacao.RECEPCIONAR_LOTE_RPS_SINCRONO)
        assert [etree.QName(e).localname for e in dados] == ["LoteRps"]
        assert dados.find(".//n:Rps/ds:Signature", N) is not None

    async def test_erro_por_rps(self, certificado) -> None:
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.RECEPCIONAR_LOTE_RPS_SINCRONO,
                resposta("EnviarLoteRpsSincronoResposta", lista_erros_lote((2, "E50"))),
            )
        )
        resultado = await _driver(transporte, certificado).enviar_lote_sincrono(lote_exemplo(2))
        assert resultado.sucesso is False
        assert resultado.codigo == "E50"
        assert resultado.extras["retorno"].erros[0].rps == ("2", "A1", "1")

    async def test_lote_vazio_nao_sai(self, certificado) -> None:
        transporte = TransporteFalso(b"")
        lote = Lote(id_lote="l1", numero_lote=1, prestador=prestador())
        resultado = await _driver(transporte, certificado).enviar_lote_sincrono(lote)
        assert resultado.sucesso is False
        assert "lote sem RPS" in resultado.mensagem
        assert transporte.envios == []

    async def test_recepcao_assincrona(self, certificado) -> None:
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.RECEPCIONAR_LOTE_RPS,
                resposta(
                    "EnviarLoteRpsResposta",
                    "<NumeroLote>7</NumeroLote><DataRecebimento>2026-12-10T10:00:00</DataRecebimento>"
                    "<Protocolo>P9</Protocolo>",
                ),
            )
        )
        resultado = await _driver(transporte, certificado).recepcionar_lote(lote_exemplo(1))
        assert resultado.sucesso is True
        assert resultado.protocolo == "P9"
        _, dados = dados_enviados(transporte.envios[0], Operacao.RECEPCIONAR_LOTE_RPS)
        assert etree.QName(dados).localname == "EnviarLoteRpsEnvio"


class TestConsultas:
    async def test_por_rps(self) -> None:
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.CONSULTAR_NFSE_POR_RPS, resposta("ConsultarNfseRpsResposta", comp_nfse())
            )
        )
        resultado = await _driver(transporte).consultar_nfse_por_rps(
            IdentificacaoRps(numero=1, serie="A1"), prestador()
        )
        assert resultado.sucesso is True
        assert resultado.numero_nfse == "2026000001"
        assert transporte.envios[0]["acao_soap"] == "http://nfse.abrasf.org.br/ConsultarNfsePorRps"
        _, dados = dados_enviados(transporte.envios[0], Operacao.CONSULTAR_NFSE_POR_RPS)
        assert dados.find(".//ds:Signature", N) is None, "consulta não é assinada"

    async def test_por_rps_invalida_nao_sai(self) -> None:
        transporte = TransporteFalso(b"")
        resultado = await _driver(transporte).consultar_nfse_por_rps(
            IdentificacaoRps(numero=1, serie="SERIE-LONGA-DEMAIS"), prestador()
        )
        assert resultado.erro_categoria is CategoriaErro.VALIDACAO
        assert transporte.envios == []

    async def test_lote_pendente(self) -> None:
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.CONSULTAR_LOTE_RPS,
                resposta("ConsultarLoteRpsResposta", "<Situacao>2</Situacao>"),
            )
        )
        resultado = await _driver(transporte).consultar_lote("P9", prestador())
        assert resultado.sucesso is False
        assert resultado.erro_categoria is None, "pendente não é erro: consultar de novo"
        assert resultado.mensagem == "lote na situação 2 (NAO_PROCESSADO)"
        assert resultado.extras["retorno"].situacao_lote is SituacaoLote.NAO_PROCESSADO

    async def test_lote_processado(self) -> None:
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.CONSULTAR_LOTE_RPS,
                resposta(
                    "ConsultarLoteRpsResposta",
                    f"<Situacao>4</Situacao><ListaNfse>{comp_nfse()}</ListaNfse>",
                ),
            )
        )
        resultado = await _driver(transporte).consultar_lote("P9", prestador())
        assert resultado.sucesso is True
        assert resultado.mensagem is None

    @pytest.mark.parametrize(
        ("rps_enviados", "sucesso"),
        [((1,), True), ((1, 2), False), ((2,), False)],
        ids=["confere", "falta-nota-de-um-rps", "nota-de-outro-rps"],
    )
    async def test_lote_processado_confere_o_conjunto_de_rps(
        self, rps_enviados: tuple[int, ...], sucesso: bool
    ) -> None:
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.CONSULTAR_LOTE_RPS,
                resposta(
                    "ConsultarLoteRpsResposta",
                    f"<Situacao>4</Situacao><ListaNfse>{comp_nfse(rps=1)}</ListaNfse>",
                ),
            )
        )
        resultado = await _driver(transporte).consultar_lote(
            "P9", prestador(), rps=[IdentificacaoRps(numero=n, serie="A1") for n in rps_enviados]
        )
        assert resultado.sucesso is sucesso
        if not sucesso:
            assert resultado.codigo == "RETORNO_NAO_CORRESPONDE"

    async def test_protocolo_invalido_nao_sai(self) -> None:
        transporte = TransporteFalso(b"")
        resultado = await _driver(transporte).consultar_lote("P" * 51, prestador())
        assert resultado.erro_categoria is CategoriaErro.VALIDACAO
        assert transporte.envios == []


class TestCancelamento:
    CONFIRMACAO = (
        '<RetCancelamento><NfseCancelamento versao="2.04"><Confirmacao><Pedido><InfPedidoCancelamento>'
        "<IdentificacaoNfse><Numero>2026000001</Numero><CpfCnpj><Cnpj>11222333000181</Cnpj></CpfCnpj>"
        "<CodigoMunicipio>9999901</CodigoMunicipio></IdentificacaoNfse>"
        "<CodigoCancelamento>1</CodigoCancelamento></InfPedidoCancelamento></Pedido>"
        "<DataHora>2026-12-10T15:00:00</DataHora></Confirmacao></NfseCancelamento></RetCancelamento>"
    )

    async def test_pedido_assinado(self, certificado) -> None:
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.CANCELAR_NFSE, resposta("CancelarNfseResposta", self.CONFIRMACAO)
            )
        )
        resultado = await _driver(transporte, certificado).cancelar_nfse(pedido_exemplo())
        assert resultado.sucesso is True
        assert resultado.extras["retorno"].data_hora_cancelamento == "2026-12-10T15:00:00"
        _, dados = dados_enviados(transporte.envios[0], Operacao.CANCELAR_NFSE)
        pedido = dados.find("n:Pedido", N)
        assert [etree.QName(e).localname for e in pedido] == ["InfPedidoCancelamento", "Signature"]
        assert _verificar(pedido, certificado) == "canc1"

    async def test_pedido_exige_certificado(self) -> None:
        transporte = TransporteFalso(b"")
        resultado = await _driver(transporte, assina_rps=False).cancelar_nfse(pedido_exemplo())
        assert resultado.sucesso is False
        assert resultado.erro_categoria is CategoriaErro.INTERNO
        assert transporte.envios == []

    async def test_cancelamento_recusado(self, certificado) -> None:
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.CANCELAR_NFSE, resposta("CancelarNfseResposta", lista_erros("E79"))
            )
        )
        resultado = await _driver(transporte, certificado).cancelar_nfse(pedido_exemplo())
        assert resultado.sucesso is False
        assert resultado.codigo == "E79"


class TestCredencialNuncaVaza:
    """A credencial municipal chega ao transporte e a nenhum outro lugar."""

    def _driver_com_credencial(self, transporte, certificado) -> DriverAbrasf204:
        return DriverAbrasf204(
            configuracao=ConfiguracaoAbrasf204(codigo_ibge=IBGE_FICTICIO, url=URL_FICTICIA),
            transporte=transporte,
            certificado=certificado,
            credencial=CredencialWs(usuario=USUARIO_WS, senha=SENHA_WS),
        )

    def test_repr_mascarado(self) -> None:
        credencial = CredencialWs(usuario=USUARIO_WS, senha=SENHA_WS)
        assert SENHA_WS not in repr(credencial)
        assert USUARIO_WS not in str(credencial)
        assert CredencialWs().segredos() == ()

    async def test_transporte_recebe_mas_xml_nao_leva(self, certificado) -> None:
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.GERAR_NFSE,
                resposta("GerarNfseResposta", f"<ListaNfse>{comp_nfse()}</ListaNfse>"),
            )
        )
        resultado = await self._driver_com_credencial(transporte, certificado).gerar_nfse(
            rps_exemplo()
        )
        envio = transporte.envios[0]
        assert envio["credencial"].senha == SENHA_WS
        assert SENHA_WS.encode() not in envio["corpo"]
        assert USUARIO_WS.encode() not in envio["corpo"]
        assert SENHA_WS not in repr(resultado)

    async def test_falha_de_transporte_mascara_e_nao_loga(self, certificado, caplog) -> None:
        erro = ErroTransporteAbrasf(
            f"401 para {USUARIO_WS}:{SENHA_WS}@nfse.municipio-ficticio.test"
        )
        transporte = TransporteFalso(erro)
        with caplog.at_level(logging.DEBUG):
            resultado = await self._driver_com_credencial(transporte, certificado).gerar_nfse(
                rps_exemplo()
            )
        assert resultado.sucesso is False
        assert resultado.erro_categoria is CategoriaErro.MUNICIPIO
        assert (
            resultado.mensagem == "falha de transporte: 401 para ***@nfse.municipio-ficticio.test"
        )
        registros = " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
        assert "abrasf204_transporte_falhou" in registros
        assert SENHA_WS not in registros
        assert USUARIO_WS not in registros

    async def test_retorno_que_ecoa_a_credencial_e_mascarado(self, certificado, caplog) -> None:
        eco = resposta(
            "GerarNfseResposta",
            "<ListaMensagemRetorno><MensagemRetorno><Codigo>E999</Codigo>"
            f"<Mensagem>usuario {USUARIO_WS} sem permissao</Mensagem></MensagemRetorno></ListaMensagemRetorno>",
        )
        transporte = TransporteFalso(envelope_soap(Operacao.GERAR_NFSE, eco))
        with caplog.at_level(logging.DEBUG):
            resultado = await self._driver_com_credencial(transporte, certificado).gerar_nfse(
                rps_exemplo()
            )
        assert resultado.mensagem == "E999: usuario *** sem permissao"
        assert USUARIO_WS not in " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)

    async def test_fault_que_ecoa_a_credencial_e_mascarado(self, certificado) -> None:
        fault = (
            '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body><s:Fault>'
            f"<faultstring>senha {SENHA_WS} invalida</faultstring></s:Fault></s:Body></s:Envelope>"
        ).encode()
        resultado = await self._driver_com_credencial(
            TransporteFalso(fault), certificado
        ).gerar_nfse(rps_exemplo())
        assert resultado.mensagem == "SOAP Fault do provedor (sem código)"
        assert SENHA_WS not in resultado.mensagem and "invalida" not in resultado.mensagem

    async def test_erro_local_mascarado(self, certificado) -> None:
        # Segredo digitado (por engano) num campo: o XSD o recusa, e a mensagem sai sem o valor.
        base = rps_exemplo()
        rps = replace(base, servico=replace(base.servico, item_lista_servico=SENHA_WS))
        driver = self._driver_com_credencial(TransporteFalso(b""), certificado)
        resultado = await driver.gerar_nfse(rps)
        assert resultado.erro_categoria is CategoriaErro.VALIDACAO
        assert "valor omitido" in resultado.mensagem
        assert SENHA_WS not in resultado.mensagem
