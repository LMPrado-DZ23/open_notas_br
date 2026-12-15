"""`SubstituirNfse`, `ConsultarNfseServicoPrestado`, `ConsultarNfseServicoTomado` e `ConsultarNfsePorFaixa` no driver.

Mensagens de envio validadas no XSD oficial (errata) antes de sair; retornos no leiaute oficial, também validados.
Quem liga estas operações às rotas está em `tests/test_nfse_substituicao_municipal.py` e
`tests/test_nfse_consultas_municipais.py`.
"""

from __future__ import annotations

from datetime import date

import pytest
from app.certificates.cofre import CertificadoA1
from app.nfse.abrasf204.driver import ConfiguracaoAbrasf204, DriverAbrasf204
from app.nfse.abrasf204.esquema import NS_DSIG, NS_NFSE, validar
from app.nfse.abrasf204.modelo import CpfCnpj, FiltroNfse, IdentificacaoPessoa
from app.nfse.abrasf204.soap import Operacao
from app.nfse.drivers import CategoriaErro
from lxml import etree

from tests.apoio_abrasf204 import (
    CNPJ_PRESTADOR,
    IBGE_FICTICIO,
    URL_FICTICIA,
    TransporteFalso,
    dados_enviados,
    envelope_soap,
    lista_erros,
    lista_servicos,
    pedido_exemplo,
    prestador,
    resposta,
    retorno_substituicao,
    rps_exemplo,
)

N = {"n": NS_NFSE, "ds": NS_DSIG}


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


def _tomador() -> IdentificacaoPessoa:
    return IdentificacaoPessoa(CpfCnpj(cpf="12345678909"))


class TestSubstituirNfse:
    def _transporte(self, conteudo: str) -> TransporteFalso:
        return TransporteFalso(envelope_soap(Operacao.SUBSTITUIR_NFSE, conteudo))

    async def test_pedido_e_rps_assinados_no_leiaute_do_xsd(self, certificado) -> None:
        transporte = self._transporte(retorno_substituicao())
        resultado = await _driver(transporte, certificado).substituir_nfse(
            pedido_exemplo(), rps_exemplo(2)
        )

        assert resultado.sucesso is True
        assert resultado.numero_nfse == "2026000002", "a nota que vale é a substituidora"
        retorno = resultado.extras["retorno"]
        assert retorno.nfse_substituida.numero == "2026000001"
        assert retorno.nfse_substituida.cancelada is True
        assert transporte.envios[0]["acao_soap"] == "http://nfse.abrasf.org.br/SubstituirNfse"
        _, dados = dados_enviados(transporte.envios[0], Operacao.SUBSTITUIR_NFSE)
        validar(dados, elemento="SubstituirNfseEnvio")
        grupo = dados.find("n:SubstituicaoNfse", N)
        assert grupo.get("Id") == "subst2"
        assert [etree.QName(e).localname for e in grupo] == ["Pedido", "Rps"]
        for filho, alvo in (
            ("Pedido", "InfPedidoCancelamento"),
            ("Rps", "InfDeclaracaoPrestacaoServico"),
        ):
            assert [etree.QName(e).localname for e in grupo.find(f"n:{filho}", N)] == [
                alvo,
                "Signature",
            ]

    async def test_municipio_que_nao_assina_rps_recebe_so_o_pedido_assinado(
        self, certificado
    ) -> None:
        transporte = self._transporte(retorno_substituicao())
        await _driver(transporte, certificado, assina_rps=False).substituir_nfse(
            pedido_exemplo(), rps_exemplo(2)
        )
        _, dados = dados_enviados(transporte.envios[0], Operacao.SUBSTITUIR_NFSE)
        grupo = dados.find("n:SubstituicaoNfse", N)
        assert grupo.find("n:Pedido/ds:Signature", N) is not None
        assert grupo.find("n:Rps/ds:Signature", N) is None

    async def test_sem_certificado_nada_sai(self) -> None:
        transporte = self._transporte(retorno_substituicao())
        resultado = await _driver(transporte).substituir_nfse(pedido_exemplo(), rps_exemplo(2))
        assert resultado.erro_categoria is CategoriaErro.INTERNO
        assert transporte.envios == []

    async def test_recusa_do_municipio(self, certificado) -> None:
        transporte = self._transporte(resposta("SubstituirNfseResposta", lista_erros("E80")))
        resultado = await _driver(transporte, certificado).substituir_nfse(
            pedido_exemplo(), rps_exemplo(2)
        )
        assert resultado.sucesso is False
        assert resultado.codigo == "E80"

    @pytest.mark.parametrize(
        "conteudo",
        [
            retorno_substituicao(substituida="2026000099"),
            retorno_substituicao(rps_substituta=7),
        ],
        ids=["substituida-de-outra-nota", "substituta-de-outro-rps"],
    )
    async def test_retorno_que_nao_corresponde_ao_pedido_nao_e_sucesso(
        self, certificado, conteudo
    ) -> None:
        resultado = await _driver(self._transporte(conteudo), certificado).substituir_nfse(
            pedido_exemplo(), rps_exemplo(2)
        )
        assert resultado.sucesso is False
        assert resultado.codigo == "RETORNO_NAO_CORRESPONDE"

    async def test_alerta_da_substituida_e_lido(self, certificado) -> None:
        from tests.apoio_abrasf204 import lista_alertas

        transporte = self._transporte(retorno_substituicao(alerta=lista_alertas("A9")))
        resultado = await _driver(transporte, certificado).substituir_nfse(
            pedido_exemplo(), rps_exemplo(2)
        )
        assert [a.codigo for a in resultado.extras["retorno"].alertas] == ["A9"]


class TestConsultasPorFiltro:
    async def test_prestadas_por_numero(self) -> None:
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.CONSULTAR_NFSE_SERVICO_PRESTADO,
                lista_servicos("ConsultarNfseServicoPrestadoResposta", 1, 2, pagina=3),
            )
        )
        resultado = await _driver(transporte).consultar_nfse_prestada(
            prestador(), FiltroNfse(numero_nfse=2026000001), pagina=3, tomador=_tomador()
        )

        assert resultado.sucesso is True
        assert [n.numero for n in resultado.extras["retorno"].nfses] == ["2026000001", "2026000002"]
        assert resultado.extras["retorno"].pagina == "3"
        envio = transporte.envios[0]
        assert envio["acao_soap"] == "http://nfse.abrasf.org.br/ConsultarNfseServicoPrestado"
        _, dados = dados_enviados(envio, Operacao.CONSULTAR_NFSE_SERVICO_PRESTADO)
        validar(dados, elemento="ConsultarNfseServicoPrestadoEnvio")
        assert dados.findtext("n:NumeroNfse", namespaces=N) == "2026000001"
        assert dados.findtext("n:Pagina", namespaces=N) == "3"
        assert dados.findtext("n:Tomador/n:CpfCnpj/n:Cpf", namespaces=N) == "12345678909"
        assert dados.find("n:Intermediario", N) is None
        assert dados.find("n:Prestador/n:CpfCnpj/n:Cnpj", N).text == CNPJ_PRESTADOR

    @pytest.mark.parametrize(
        ("filtro", "periodo"),
        [
            (FiltroNfse(emissao=(date(2026, 12, 1), date(2026, 12, 10))), "PeriodoEmissao"),
            (FiltroNfse(competencia=(date(2026, 11, 1), date(2026, 11, 30))), "PeriodoCompetencia"),
        ],
    )
    async def test_prestadas_por_periodo(self, filtro, periodo) -> None:
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.CONSULTAR_NFSE_SERVICO_PRESTADO,
                lista_servicos("ConsultarNfseServicoPrestadoResposta", 1),
            )
        )
        await _driver(transporte).consultar_nfse_prestada(prestador(), filtro)
        _, dados = dados_enviados(transporte.envios[0], Operacao.CONSULTAR_NFSE_SERVICO_PRESTADO)
        validar(dados, elemento="ConsultarNfseServicoPrestadoEnvio")
        assert dados.find(f"n:{periodo}/n:DataInicial", N) is not None

    @pytest.mark.parametrize(
        "filtro",
        [
            FiltroNfse(),
            FiltroNfse(numero_nfse=1, emissao=(date(2026, 12, 1), date(2026, 12, 2))),
        ],
        ids=["nenhum", "dois"],
    )
    async def test_filtro_exige_exatamente_uma_escolha(self, filtro) -> None:
        transporte = TransporteFalso(b"")
        resultado = await _driver(transporte).consultar_nfse_prestada(prestador(), filtro)
        assert resultado.erro_categoria is CategoriaErro.VALIDACAO
        assert "exatamente um filtro" in resultado.mensagem
        assert transporte.envios == []

    async def test_prestada_de_outro_prestador_nao_e_sucesso(self) -> None:
        outro = IdentificacaoPessoa(CpfCnpj(cnpj="99888777000166"))
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.CONSULTAR_NFSE_SERVICO_PRESTADO,
                lista_servicos("ConsultarNfseServicoPrestadoResposta", 1),
            )
        )
        resultado = await _driver(transporte).consultar_nfse_prestada(
            outro, FiltroNfse(numero_nfse=1)
        )
        assert resultado.codigo == "RETORNO_NAO_CORRESPONDE"

    async def test_tomadas_enviam_consulente_e_filtros_opcionais_na_ordem_do_xsd(self) -> None:
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.CONSULTAR_NFSE_SERVICO_TOMADO,
                lista_servicos("ConsultarNfseServicoTomadoResposta", 1),
            )
        )
        resultado = await _driver(transporte).consultar_nfse_tomada(
            _tomador(),
            FiltroNfse(numero_nfse=5),
            prestador=_tomador(),
            tomador=_tomador(),
            intermediario=_tomador(),
        )
        assert resultado.sucesso is True
        _, dados = dados_enviados(transporte.envios[0], Operacao.CONSULTAR_NFSE_SERVICO_TOMADO)
        validar(dados, elemento="ConsultarNfseServicoTomadoEnvio")
        assert [etree.QName(e).localname for e in dados] == [
            "Consulente",
            "NumeroNfse",
            "Prestador",
            "Tomador",
            "Intermediario",
            "Pagina",
        ]

    async def test_prestadas_com_todos_os_filtros_na_ordem_do_xsd(self) -> None:
        """XSD 2.04 (errata, `ConsultarNfseServicoPrestadoEnvio`): Prestador, escolha do filtro, Tomador,
        Intermediario, Pagina — com todos os opcionais preenchidos ao mesmo tempo."""
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.CONSULTAR_NFSE_SERVICO_PRESTADO,
                lista_servicos("ConsultarNfseServicoPrestadoResposta", 1),
            )
        )
        resultado = await _driver(transporte).consultar_nfse_prestada(
            prestador(),
            FiltroNfse(competencia=(date(2026, 11, 1), date(2026, 11, 30))),
            pagina=2,
            tomador=_tomador(),
            intermediario=IdentificacaoPessoa(CpfCnpj(cnpj="11222333000181")),
        )
        assert resultado.sucesso is True
        _, dados = dados_enviados(transporte.envios[0], Operacao.CONSULTAR_NFSE_SERVICO_PRESTADO)
        validar(dados, elemento="ConsultarNfseServicoPrestadoEnvio")
        assert [etree.QName(e).localname for e in dados] == [
            "Prestador",
            "PeriodoCompetencia",
            "Tomador",
            "Intermediario",
            "Pagina",
        ]

    async def test_tomada_so_vale_com_o_consulente_como_tomador_ou_intermediario(self) -> None:
        intermediario = (
            "<Intermediario><IdentificacaoIntermediario><CpfCnpj><Cnpj>11222333000181</Cnpj></CpfCnpj>"
            "</IdentificacaoIntermediario><RazaoSocial>Intermediário SA</RazaoSocial><CodigoMunicipio>9999901</CodigoMunicipio></Intermediario>"
        )
        lista = lista_servicos("ConsultarNfseServicoTomadoResposta", 1).replace(
            "</TomadorServico>", f"</TomadorServico>{intermediario}"
        )
        outro = IdentificacaoPessoa(CpfCnpj(cnpj="99888777000166"))
        resultados = {}
        for nome, consulente in (
            ("tomador", _tomador()),
            ("intermediario", IdentificacaoPessoa(CpfCnpj(cnpj="11222333000181"))),
            ("terceiro", outro),
        ):
            transporte = TransporteFalso(
                envelope_soap(Operacao.CONSULTAR_NFSE_SERVICO_TOMADO, lista)
            )
            resultados[nome] = await _driver(transporte).consultar_nfse_tomada(
                consulente, FiltroNfse(numero_nfse=1)
            )

        assert resultados["tomador"].sucesso and resultados["intermediario"].sucesso
        assert resultados["terceiro"].codigo == "RETORNO_NAO_CORRESPONDE"
        assert "sem o consulente 99888777000166" in resultados["terceiro"].mensagem

    async def test_tomadas_com_filtro_invalido_nao_saem(self) -> None:
        transporte = TransporteFalso(b"")
        resultado = await _driver(transporte).consultar_nfse_tomada(prestador(), FiltroNfse())
        assert resultado.erro_categoria is CategoriaErro.VALIDACAO
        assert transporte.envios == []

    async def test_recusa_do_municipio_na_consulta(self) -> None:
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.CONSULTAR_NFSE_SERVICO_TOMADO,
                resposta("ConsultarNfseServicoTomadoResposta", lista_erros("E92")),
            )
        )
        resultado = await _driver(transporte).consultar_nfse_tomada(
            prestador(), FiltroNfse(numero_nfse=1)
        )
        assert resultado.sucesso is False
        assert resultado.codigo == "E92"


class TestConsultaPorFaixa:
    async def test_faixa(self) -> None:
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.CONSULTAR_NFSE_POR_FAIXA,
                lista_servicos("ConsultarNfseFaixaResposta", 1, 2),
            )
        )
        resultado = await _driver(transporte).consultar_nfse_faixa(
            prestador(), 2026000001, 2026000002
        )
        assert resultado.sucesso is True
        envio = transporte.envios[0]
        assert envio["acao_soap"] == "http://nfse.abrasf.org.br/ConsultarNfsePorFaixa"
        _, dados = dados_enviados(envio, Operacao.CONSULTAR_NFSE_POR_FAIXA)
        validar(dados, elemento="ConsultarNfseFaixaEnvio")
        assert dados.findtext("n:Faixa/n:NumeroNfseInicial", namespaces=N) == "2026000001"
        assert dados.findtext("n:Faixa/n:NumeroNfseFinal", namespaces=N) == "2026000002"

    async def test_faixa_e_periodo_invertidos_nao_saem(self) -> None:
        transporte = TransporteFalso(b"")
        faixa = await _driver(transporte).consultar_nfse_faixa(prestador(), 9, 2)
        periodo = await _driver(transporte).consultar_nfse_prestada(
            prestador(), FiltroNfse(competencia=(date(2026, 12, 2), date(2026, 12, 1)))
        )
        assert faixa.erro_categoria is periodo.erro_categoria is CategoriaErro.VALIDACAO
        assert "faixa invertida" in faixa.mensagem and "período invertido" in periodo.mensagem
        assert transporte.envios == []

    async def test_faixa_fora_do_leiaute_nao_sai(self) -> None:
        transporte = TransporteFalso(b"")
        resultado = await _driver(transporte).consultar_nfse_faixa(prestador(), 1, 10**15)
        assert resultado.erro_categoria is CategoriaErro.VALIDACAO
        assert transporte.envios == []
