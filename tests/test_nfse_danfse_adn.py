"""DANFSe oficial do ADN (`GET /danfse/{chaveAcesso}`), com a geração própria como reserva.

Fonte: manual "Guia para utilização das APIs do ADN" v2.1
(`sources/oficiais/adn-distribuicao-2026-12-13/prod-res-manual-municipios-apis-adn-snnfse-v2-1-20261123.pdf`), seção
1.5.2, item a: a API recebe a chave de acesso e devolve o PDF da NFS-e. A base da rota não está no manual
(`PENDENCIA_ROTA_DANFSE`).

Nada sai da máquina: o cliente real roda sobre `httpx.MockTransport` e a rota usa o dublê (`SefinMockAdapter`).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from app.api.v1 import emissoes as rotas_emissoes
from app.certificates.cofre import ErroCertificado
from app.certificates.service import CertificadoAmbiguo
from app.core.config import Settings
from app.danfse import service as danfse_service
from app.danfse.service import DanfseObtido, obter_danfse
from app.db.models.enums import AmbienteFiscal
from app.nfse import danfse_adn
from app.nfse.adapter import (
    PDF_DANFSE_DO_DUBLE,
    PENDENCIA_ROTA_DANFSE,
    SefinMockAdapter,
    SefinNacionalClient,
)
from app.nfse.errors import ErroSefin, TipoErroFiscal

from tests import test_emissoes_ramos as _ramos
from tests.test_emissoes_ramos import documento_da, fatura

# Fixtures dos testes vizinhos, por atribuição (a importação direta vira F811 no parâmetro).
pronto = _ramos.pronto
emitida = _ramos.emitida

CHAVE = "1" * 50
PDF_OFICIAL = b"%PDF-1.7\n% oficial\n%%EOF\n"


def _cliente(resposta: httpx.Response, capturadas: list[httpx.Request]) -> SefinNacionalClient:
    def handler(requisicao: httpx.Request) -> httpx.Response:
        capturadas.append(requisicao)
        return resposta

    return SefinNacionalClient(AmbienteFiscal.HOMOLOGACAO, transport=httpx.MockTransport(handler))


class TestClienteDoAdn:
    def test_pdf_do_adn_volta_em_bytes_pela_rota_do_manual(self) -> None:
        capturadas: list[httpx.Request] = []
        cliente = _cliente(
            httpx.Response(200, content=PDF_OFICIAL, headers={"content-type": "application/pdf"}),
            capturadas,
        )

        assert cliente.danfse(CHAVE) == PDF_OFICIAL
        assert [(r.method, str(r.url)) for r in capturadas] == [
            ("GET", f"https://adn.producaorestrita.nfse.gov.br/danfse/{CHAVE}")
        ]

    def test_404_e_nota_que_o_adn_nao_tem(self) -> None:
        assert _cliente(httpx.Response(404), []).danfse(CHAVE) is None

    def test_200_sem_pdf_e_resposta_invalida(self) -> None:
        with pytest.raises(ErroSefin) as erro:
            _cliente(httpx.Response(200, json={"erro": "x"}), []).danfse(CHAVE)
        assert erro.value.tipo is TipoErroFiscal.RESPOSTA_INVALIDA

    @pytest.mark.parametrize(
        ("status", "tipo"),
        [
            (503, TipoErroFiscal.INDISPONIVEL),
            (403, TipoErroFiscal.AUTENTICACAO),
            (400, TipoErroFiscal.REJEICAO),
        ],
    )
    def test_erro_http_e_classificado(self, status: int, tipo: TipoErroFiscal) -> None:
        with pytest.raises(ErroSefin) as erro:
            _cliente(httpx.Response(status, json={"erros": []}), []).danfse(CHAVE)
        assert erro.value.tipo is tipo

    def test_pendencia_da_base_esta_nomeada(self) -> None:
        assert "1.5.2" in PENDENCIA_ROTA_DANFSE


class TestDubleDoAdn:
    def test_responde_a_nota_que_emitiu(self) -> None:
        duble = SefinMockAdapter()
        duble._emitidas[CHAVE] = SimpleNamespace()  # type: ignore[assignment]

        pdf = duble.danfse(CHAVE)

        assert pdf is not None and pdf.startswith(PDF_DANFSE_DO_DUBLE)
        assert CHAVE.encode() in pdf
        assert ("danfse", CHAVE) in duble.chamadas

    def test_nao_tem_a_nota_que_nao_emitiu(self) -> None:
        assert SefinMockAdapter().danfse(CHAVE) is None


class _Fonte:
    def __init__(self, resposta: bytes | None = None, erro: ErroSefin | None = None) -> None:
        self.resposta = resposta
        self.erro = erro
        self.pedidas: list[str] = []

    def danfse(self, chave: str) -> bytes | None:
        self.pedidas.append(chave)
        if self.erro is not None:
            raise self.erro
        return self.resposta


@pytest.fixture
def documento():
    return documento_da(fatura())


class TestObterDanfse:
    def test_adn_respondeu_sai_o_oficial(self, documento) -> None:
        fonte = _Fonte(PDF_OFICIAL)

        obtido = obter_danfse(documento, fonte)

        assert obtido == DanfseObtido(PDF_OFICIAL, "adn")
        assert fonte.pedidas == [documento.chave]

    @pytest.mark.parametrize(
        ("fonte", "motivo"),
        [
            (None, "sem-cliente-adn"),
            (_Fonte(None), "adn-sem-nfse"),
            (_Fonte(erro=ErroSefin(TipoErroFiscal.INDISPONIVEL, "fora")), "adn-indisponivel"),
            (
                _Fonte(erro=ErroSefin(TipoErroFiscal.RESPOSTA_INVALIDA, "sem pdf")),
                "adn-resposta_invalida",
            ),
        ],
        ids=["sem-cliente", "sem-nota", "indisponivel", "sem-pdf"],
    )
    def test_reserva_e_a_geracao_propria(self, documento, fonte, motivo: str) -> None:
        obtido = obter_danfse(documento, fonte)

        assert obtido.origem == "propria"
        assert obtido.motivo_reserva == motivo
        assert obtido.pdf == danfse_service.gerar_pdf_do_documento(documento)

    def test_documento_sem_chave_nem_consulta_o_adn(self, documento) -> None:
        documento.chave = None
        fonte = _Fonte(PDF_OFICIAL)

        obtido = obter_danfse(documento, fonte)

        assert (obtido.origem, obtido.motivo_reserva) == ("propria", "sem-chave")
        assert fonte.pedidas == []


class TestFonteDoAdn:
    async def test_modo_mock_usa_o_duble(self, documento) -> None:
        fonte = await danfse_adn.fonte_do_adn(
            None,  # type: ignore[arg-type]
            SimpleNamespace(id=documento.tenant_id),  # type: ignore[arg-type]
            documento,
            Settings(environment="test", nfse_adapter="mock"),
        )
        assert isinstance(fonte, SefinMockAdapter)

    async def test_modo_real_abre_o_certificado_e_monta_o_cliente(
        self, documento, monkeypatch
    ) -> None:
        aberturas: list[str] = []

        async def ativo(_sessao: Any, _tenant_id: Any) -> Any:
            return SimpleNamespace(id="registro")

        async def abrir(_sessao: Any, _registro: Any, *, operacao: str, settings: Any) -> Any:
            aberturas.append(operacao)
            return SimpleNamespace(cnpj="11222333000181")

        clientes: list[tuple[Any, ...]] = []

        def cliente_falso(ambiente: Any, certificado: Any, *, versao_leiaute: Any) -> Any:
            clientes.append((ambiente, certificado.cnpj, versao_leiaute))
            return SimpleNamespace(danfse=lambda chave: None, fechar=lambda: None)

        monkeypatch.setattr(danfse_adn.certificados, "ativo", ativo)
        monkeypatch.setattr(danfse_adn.certificados, "abrir_para_uso", abrir)
        monkeypatch.setattr(danfse_adn, "SefinNacionalClient", cliente_falso)

        fonte = await danfse_adn.fonte_do_adn(
            None,  # type: ignore[arg-type]
            SimpleNamespace(id=documento.tenant_id),  # type: ignore[arg-type]
            documento,
            Settings(environment="test", nfse_adapter="sefin"),
        )

        assert fonte is not None
        assert aberturas == ["danfse_adn"]
        assert clientes and clientes[0][0] is documento.ambiente

    async def test_modo_real_sem_certificado_nao_tem_fonte(self, documento, monkeypatch) -> None:
        async def ativo(_sessao: Any, _tenant_id: Any) -> Any:
            return None

        monkeypatch.setattr(danfse_adn.certificados, "ativo", ativo)

        assert (
            await danfse_adn.fonte_do_adn(
                None,  # type: ignore[arg-type]
                SimpleNamespace(id=documento.tenant_id),  # type: ignore[arg-type]
                documento,
                Settings(environment="test", nfse_adapter="sefin"),
            )
            is None
        )

    @pytest.mark.parametrize(
        "erro",
        [CertificadoAmbiguo("dois ativos"), ErroCertificado("vencido"), ValueError("xml")],
        ids=["ambiguo", "certificado", "leiaute"],
    )
    async def test_modo_real_com_falha_local_nao_tem_fonte(
        self, documento, monkeypatch, erro: Exception
    ) -> None:
        async def ativo(_sessao: Any, _tenant_id: Any) -> Any:
            raise erro

        monkeypatch.setattr(danfse_adn.certificados, "ativo", ativo)

        assert (
            await danfse_adn.fonte_do_adn(
                None,  # type: ignore[arg-type]
                SimpleNamespace(id=documento.tenant_id),  # type: ignore[arg-type]
                documento,
                Settings(environment="test", nfse_adapter="sefin"),
            )
            is None
        )


class TestRota:
    async def test_duble_sem_a_nota_sai_a_geracao_propria(self, cliente, emitida) -> None:
        """A rota cria um dublê por pedido: ele não conhece a nota, e o PDF vem da reserva."""
        resposta = await cliente.get(
            f"/v1/emissoes/{emitida['emissao']['invoice_id']}/danfse",
            headers=emitida["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.headers["x-danfse-origem"] == "propria"
        assert resposta.headers["x-danfse-reserva"] == "adn-sem-nfse"
        assert resposta.content.startswith(b"%PDF")
        assert not resposta.content.startswith(PDF_DANFSE_DO_DUBLE)

    async def test_adn_com_a_nota_sai_o_oficial_e_a_fonte_fecha(
        self, cliente, emitida, monkeypatch
    ) -> None:
        fechadas: list[bool] = []
        pedidas: list[str] = []

        class Fonte:
            def danfse(self, chave: str) -> bytes:
                pedidas.append(chave)
                return PDF_OFICIAL

            def fechar(self) -> None:
                fechadas.append(True)

        async def fonte(*_a: Any, **_k: Any) -> Fonte:
            return Fonte()

        monkeypatch.setattr(rotas_emissoes.danfse_adn, "fonte_do_adn", fonte)

        resposta = await cliente.get(
            f"/v1/emissoes/{emitida['emissao']['invoice_id']}/danfse",
            headers=emitida["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.content == PDF_OFICIAL
        assert resposta.headers["x-danfse-origem"] == "adn"
        assert "x-danfse-reserva" not in resposta.headers
        assert pedidas == [emitida["emissao"]["chave"]]
        assert fechadas == [True]

    async def test_falha_da_reserva_continua_422_e_a_fonte_fecha(
        self, cliente, emitida, monkeypatch
    ) -> None:
        fechadas: list[bool] = []

        class Fonte:
            def danfse(self, chave: str) -> None:
                return None

            def fechar(self) -> None:
                fechadas.append(True)

        async def fonte(*_a: Any, **_k: Any) -> Fonte:
            return Fonte()

        def falha(_documento: Any) -> bytes:
            raise danfse_service.ErroDanfse("XML ilegível")

        monkeypatch.setattr(rotas_emissoes.danfse_adn, "fonte_do_adn", fonte)
        monkeypatch.setattr(danfse_service, "gerar_pdf_do_documento", falha)

        resposta = await cliente.get(
            f"/v1/emissoes/{emitida['emissao']['invoice_id']}/danfse",
            headers=emitida["cabecalho"],
        )

        assert resposta.status_code == 422
        assert fechadas == [True]

    async def test_sem_fonte_sai_a_reserva(self, cliente, emitida, monkeypatch) -> None:
        async def nenhuma(*_a: Any, **_k: Any) -> None:
            return None

        monkeypatch.setattr(rotas_emissoes.danfse_adn, "fonte_do_adn", nenhuma)

        resposta = await cliente.get(
            f"/v1/emissoes/{emitida['emissao']['invoice_id']}/danfse",
            headers=emitida["cabecalho"],
        )

        assert resposta.status_code == 200
        assert resposta.headers["x-danfse-origem"] == "propria"
        assert resposta.headers["x-danfse-reserva"] == "sem-cliente-adn"
