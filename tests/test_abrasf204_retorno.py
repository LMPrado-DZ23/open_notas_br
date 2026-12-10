"""Leitura dos retornos ABRASF 2.04: sucesso, erros, erros por RPS e alertas, por operação."""

from __future__ import annotations

import pytest
from app.nfse.abrasf204.esquema import ErroLeiauteAbrasf
from app.nfse.abrasf204.retorno import Mensagem, SituacaoLote, interpretar
from app.nfse.abrasf204.soap import Operacao

from tests.apoio_abrasf204 import (
    comp_nfse,
    lista_alertas,
    lista_erros,
    lista_erros_lote,
    resposta,
)


def _ler(operacao: Operacao, elemento: str, conteudo: str):
    return interpretar(operacao, resposta(elemento, conteudo).encode())


class TestGerarNfse:
    def test_sucesso_com_alerta(self) -> None:
        retorno = _ler(
            Operacao.GERAR_NFSE,
            "GerarNfseResposta",
            f"<ListaNfse>{comp_nfse()}{lista_alertas('A100')}</ListaNfse>",
        )
        assert retorno.sucesso is True
        assert retorno.erros == ()
        assert retorno.alertas == (Mensagem(codigo="A100", mensagem="Alerta A100"),)
        nfse = retorno.nfses[0]
        assert (nfse.numero, nfse.codigo_verificacao) == ("2026000001", "AB12CD34")
        assert nfse.data_emissao == "2026-12-10T14:30:00"
        assert nfse.rps == ("1", "A1", "1")
        assert nfse.cancelada is False
        assert nfse.xml.startswith(b"<CompNfse")

    def test_erro(self) -> None:
        retorno = _ler(Operacao.GERAR_NFSE, "GerarNfseResposta", lista_erros("E160", "E10"))
        assert retorno.sucesso is False
        assert [e.codigo for e in retorno.erros] == ["E160", "E10"]
        assert retorno.erros[0].correcao == "Corrija o campo."
        assert retorno.nfses == ()

    def test_erro_sem_correcao(self) -> None:
        retorno = _ler(Operacao.GERAR_NFSE, "GerarNfseResposta", lista_erros("E1", correcao=False))
        assert retorno.erros[0].correcao is None


class TestLote:
    def test_sincrono_sucesso(self) -> None:
        retorno = _ler(
            Operacao.RECEPCIONAR_LOTE_RPS_SINCRONO,
            "EnviarLoteRpsSincronoResposta",
            "<NumeroLote>7</NumeroLote><DataRecebimento>2026-12-10T10:00:00</DataRecebimento>"
            f"<Protocolo>P1</Protocolo><ListaNfse>{comp_nfse()}{comp_nfse('2026000002', rps=2)}</ListaNfse>",
        )
        assert retorno.sucesso is True
        assert (retorno.numero_lote, retorno.protocolo) == ("7", "P1")
        assert retorno.data_recebimento == "2026-12-10T10:00:00"
        assert [n.numero for n in retorno.nfses] == ["2026000001", "2026000002"]

    def test_sincrono_erro_por_rps(self) -> None:
        retorno = _ler(
            Operacao.RECEPCIONAR_LOTE_RPS_SINCRONO,
            "EnviarLoteRpsSincronoResposta",
            lista_erros_lote((2, "E50")),
        )
        assert retorno.sucesso is False
        assert retorno.erros == (
            Mensagem(codigo="E50", mensagem="Erro E50 no RPS 2", rps=("2", "A1", "1")),
        )

    def test_assincrono_devolve_protocolo(self) -> None:
        retorno = _ler(
            Operacao.RECEPCIONAR_LOTE_RPS,
            "EnviarLoteRpsResposta",
            "<NumeroLote>7</NumeroLote><DataRecebimento>2026-12-10T10:00:00</DataRecebimento>"
            "<Protocolo>P9</Protocolo>",
        )
        assert retorno.sucesso is True
        assert retorno.protocolo == "P9"

    def test_assincrono_erro(self) -> None:
        retorno = _ler(Operacao.RECEPCIONAR_LOTE_RPS, "EnviarLoteRpsResposta", lista_erros("E1"))
        assert retorno.sucesso is False


class TestConsultas:
    def test_por_rps_encontrada_e_cancelada(self) -> None:
        retorno = _ler(
            Operacao.CONSULTAR_NFSE_POR_RPS, "ConsultarNfseRpsResposta", comp_nfse(cancelada=True)
        )
        assert retorno.sucesso is True
        assert retorno.nfses[0].cancelada is True

    def test_por_rps_nao_encontrada(self) -> None:
        retorno = _ler(
            Operacao.CONSULTAR_NFSE_POR_RPS, "ConsultarNfseRpsResposta", lista_erros("E92")
        )
        assert retorno.sucesso is False
        assert retorno.erros[0].codigo == "E92"

    @pytest.mark.parametrize("situacao", ["1", "2"])
    def test_lote_ainda_nao_processado(self, situacao) -> None:
        retorno = _ler(
            Operacao.CONSULTAR_LOTE_RPS,
            "ConsultarLoteRpsResposta",
            f"<Situacao>{situacao}</Situacao>",
        )
        assert retorno.sucesso is False
        assert retorno.erros == ()
        assert retorno.situacao_lote is SituacaoLote(situacao)

    def test_lote_processado_com_erro(self) -> None:
        retorno = _ler(
            Operacao.CONSULTAR_LOTE_RPS,
            "ConsultarLoteRpsResposta",
            f"<Situacao>3</Situacao>{lista_erros_lote((1, 'E10'), (2, 'E11'))}",
        )
        assert retorno.situacao_lote is SituacaoLote.PROCESSADO_COM_ERRO
        assert [e.rps[0] for e in retorno.erros] == ["1", "2"]

    def test_lote_processado_com_sucesso(self) -> None:
        retorno = _ler(
            Operacao.CONSULTAR_LOTE_RPS,
            "ConsultarLoteRpsResposta",
            f"<Situacao>4</Situacao><ListaNfse>{comp_nfse()}</ListaNfse>",
        )
        assert retorno.sucesso is True
        assert retorno.situacao_lote is SituacaoLote.PROCESSADO_COM_SUCESSO


class TestCancelamento:
    CONFIRMACAO = (
        '<RetCancelamento><NfseCancelamento versao="2.04"><Confirmacao><Pedido><InfPedidoCancelamento>'
        "<IdentificacaoNfse><Numero>2026000001</Numero><CpfCnpj><Cnpj>11222333000181</Cnpj></CpfCnpj>"
        "<CodigoMunicipio>9999901</CodigoMunicipio></IdentificacaoNfse>"
        "<CodigoCancelamento>1</CodigoCancelamento></InfPedidoCancelamento></Pedido>"
        "<DataHora>2026-12-10T15:00:00</DataHora></Confirmacao></NfseCancelamento></RetCancelamento>"
    )

    def test_sucesso(self) -> None:
        retorno = _ler(Operacao.CANCELAR_NFSE, "CancelarNfseResposta", self.CONFIRMACAO)
        assert retorno.sucesso is True
        assert retorno.data_hora_cancelamento == "2026-12-10T15:00:00"

    def test_erro(self) -> None:
        retorno = _ler(Operacao.CANCELAR_NFSE, "CancelarNfseResposta", lista_erros("E79"))
        assert retorno.sucesso is False
        assert retorno.data_hora_cancelamento is None


class TestForaDoLeiaute:
    def test_elemento_de_outra_operacao(self) -> None:
        with pytest.raises(ErroLeiauteAbrasf, match="onde o leiaute exige"):
            _ler(Operacao.GERAR_NFSE, "CancelarNfseResposta", lista_erros("E1"))

    def test_estrutura_invalida(self) -> None:
        with pytest.raises(ErroLeiauteAbrasf, match="fora do XSD"):
            _ler(Operacao.GERAR_NFSE, "GerarNfseResposta", "<Protocolo>1</Protocolo>")
