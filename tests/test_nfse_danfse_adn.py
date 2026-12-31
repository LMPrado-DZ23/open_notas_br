"""DANFSe do ADN (`GET /danfse/{chaveAcesso}`): pronto, desligado por padrão, com a geração própria no lugar.

Fonte: manual "Guia para utilização das APIs do ADN" v2.1
(`sources/oficiais/adn-distribuicao-2026-12-13/prod-res-manual-municipios-apis-adn-snnfse-v2-1-20261123.pdf`), seção
1.5.2, item a: a API recebe a chave de acesso e devolve o PDF da NFS-e. A base da rota não tem fonte
(`PENDENCIA_ROTA_DANFSE`): nada é consultado sem a base configurada pelo operador.

Nada sai da máquina: o cliente real roda sobre `httpx.MockTransport` e o modo mock usa o dublê. A base destes testes é um
endereço de exemplo, não o do ADN.
"""

from __future__ import annotations

import inspect
import ssl
import uuid
from dataclasses import replace
from functools import partial
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from app.certificates.cofre import CertificadoA1, ErroCertificado
from app.certificates.service import CertificadoAmbiguo
from app.core.config import Settings, get_settings
from app.core.rede_real import RedeRealBloqueada
from app.danfse import service as danfse_service
from app.danfse.service import DanfseObtido, ErroDanfse, obter_danfse
from app.db.models.certificado_uso import CertificadoUso
from app.db.models.enums import AmbienteFiscal
from app.db.models.invoice import FiscalDocument, InvoiceEvent
from app.nfse import danfse_adn, factory
from app.nfse.adapter import (
    PDF_DANFSE_DO_DUBLE,
    PENDENCIA_ROTA_DANFSE,
    SefinMockAdapter,
    SefinNacionalClient,
)
from app.nfse.constants import VersaoLeiaute
from app.nfse.errors import ErroSefin, TipoErroFiscal
from pydantic import ValidationError
from sqlalchemy import select, update

from tests import test_emissoes_ramos as _ramos
from tests.impressos_comum import ler_paginas, marcas
from tests.test_emissoes_ramos import documento_da, fatura
from tests.test_fase2_certificado import SENHA, gerar_pfx

# Fixtures dos testes vizinhos, por atribuição (a importação direta vira F811 no parâmetro).
pronto = _ramos.pronto
emitida = _ramos.emitida

CHAVE = "1" * 50
PDF_OFICIAL = b"%PDF-1.7\n% oficial\n%%EOF\n"
#: Host oficial da lista do projeto com caminho inventado: passa na conferência de destino e não afirma endereço real.
BASE = "https://adn.producaorestrita.nfse.gov.br/base-de-teste"


def _cliente(
    resposta: httpx.Response, capturadas: list[httpx.Request], base: str | None = BASE
) -> SefinNacionalClient:
    def handler(requisicao: httpx.Request) -> httpx.Response:
        capturadas.append(requisicao)
        return resposta

    return SefinNacionalClient(
        AmbienteFiscal.HOMOLOGACAO,
        danfse_base_url=base,
        transport=httpx.MockTransport(handler),
        versao_leiaute=VersaoLeiaute.V1_02,
    )


def _conf(adapter: str = "sefin", **extra: Any) -> Settings:
    return Settings(
        environment="test",
        nfse_adapter=adapter,
        **{"nfse_danfse_base_url_homologacao": BASE, **extra},
    )


class TestBaseConfigurada:
    def test_nasce_vazia(self) -> None:
        conf = Settings(environment="test")
        assert conf.nfse_danfse_base_url_homologacao == ""
        assert conf.nfse_danfse_base_url_producao == ""

    @pytest.mark.parametrize(
        "base",
        [
            "http://adn.nfse.gov.br",
            "adn.nfse.gov.br",
            "https://",
            "https://usuario:x@adn.nfse.gov.br",
            "https://adn.nfse.gov.br/?a=1",
            "https://adn.nfse.gov.br/#a",
        ],
    )
    def test_so_https_com_host_e_caminho(self, base: str) -> None:
        with pytest.raises(ValidationError, match="precisa ser https"):
            Settings(environment="test", nfse_danfse_base_url_producao=base)

    def test_barra_final_e_espaco_saem(self) -> None:
        conf = Settings(environment="test", nfse_danfse_base_url_producao=f" {BASE}/ ")
        assert conf.nfse_danfse_base_url_producao == BASE


class TestClienteDoAdn:
    def test_pdf_volta_em_bytes_pela_rota_do_manual_na_base_do_operador(self) -> None:
        capturadas: list[httpx.Request] = []
        cliente = _cliente(
            httpx.Response(200, content=PDF_OFICIAL, headers={"content-type": "application/pdf"}),
            capturadas,
        )

        assert cliente.danfse(CHAVE) == PDF_OFICIAL
        assert [(r.method, str(r.url)) for r in capturadas] == [("GET", f"{BASE}/danfse/{CHAVE}")]

    @pytest.mark.parametrize("base", [None, ""])
    def test_sem_base_nada_sai(self, base: str | None) -> None:
        capturadas: list[httpx.Request] = []
        with pytest.raises(ErroSefin, match="não tem fonte oficial") as erro:
            _cliente(httpx.Response(200, content=PDF_OFICIAL), capturadas, base).danfse(CHAVE)
        assert erro.value.tipo is TipoErroFiscal.VALIDACAO_LOCAL
        assert capturadas == []

    def test_404_e_nota_que_o_adn_nao_tem(self) -> None:
        assert _cliente(httpx.Response(404), []).danfse(CHAVE) is None

    @pytest.mark.parametrize(
        "resposta",
        [
            httpx.Response(200, json={"erro": "x"}),
            httpx.Response(
                200,
                content=b"<html>%PDF fora do lugar</html>",
                headers={"content-type": "application/pdf"},
            ),
        ],
        ids=["json", "html-com-tipo-pdf"],
    )
    def test_200_sem_pdf_no_corpo_e_resposta_invalida(self, resposta: httpx.Response) -> None:
        with pytest.raises(ErroSefin) as erro:
            _cliente(resposta, []).danfse(CHAVE)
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


class TestFabrica:
    def test_o_cliente_real_so_nasce_na_fabrica(self) -> None:
        assert "SefinNacionalClient" not in inspect.getsource(danfse_adn)

    @pytest.mark.parametrize(
        ("ambiente", "espelho"),
        [(AmbienteFiscal.HOMOLOGACAO, True), (AmbienteFiscal.PRODUCAO, False)],
    )
    def test_espelho_so_em_homologacao(
        self, monkeypatch, ambiente: AmbienteFiscal, espelho: bool
    ) -> None:
        monkeypatch.setattr(factory, "SefinNacionalClient", lambda *a, **k: (a, k))
        certificado = SimpleNamespace()

        posicionais, nomeados = factory.cliente_do_danfse(  # type: ignore[misc]
            _conf(sefin_permitir_host_nao_oficial=True),
            ambiente,
            certificado,  # type: ignore[arg-type]
            VersaoLeiaute.V1_01,
            base=BASE,
        )

        assert posicionais == (ambiente, certificado)
        assert nomeados["danfse_base_url"] == BASE
        assert nomeados["versao_leiaute"] is VersaoLeiaute.V1_01
        assert nomeados["permitir_host_nao_oficial"] is espelho

    @pytest.mark.parametrize(
        ("ambiente", "flag", "lista", "permitida"),
        [
            (AmbienteFiscal.HOMOLOGACAO, True, "outro.exemplo, espelho.exemplo", True),
            (AmbienteFiscal.HOMOLOGACAO, True, "", False),
            (AmbienteFiscal.HOMOLOGACAO, False, "espelho.exemplo", False),
            (AmbienteFiscal.PRODUCAO, True, "espelho.exemplo", False),
        ],
    )
    def test_base_em_espelho_so_com_flag_lista_e_homologacao(
        self, ambiente: AmbienteFiscal, flag: bool, lista: str, permitida: bool
    ) -> None:
        conf = _conf(sefin_permitir_host_nao_oficial=flag, sefin_hosts_override_allowlist=lista)

        assert (
            factory.base_do_danfse_permitida(conf, ambiente, "https://espelho.exemplo") is permitida
        )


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
    async def test_adn_respondeu_sai_o_oficial(self, documento) -> None:
        fonte = _Fonte(PDF_OFICIAL)

        obtido = await obter_danfse(documento, fonte)

        assert obtido == DanfseObtido(PDF_OFICIAL, "adn")
        assert fonte.pedidas == [documento.chave]

    @pytest.mark.parametrize(
        ("fonte", "motivo"),
        [
            (None, "rota-sem-fonte"),
            (_Fonte(None), "adn-sem-nfse"),
            (_Fonte(erro=ErroSefin(TipoErroFiscal.INDISPONIVEL, "fora")), "adn-indisponivel"),
            (
                _Fonte(erro=ErroSefin(TipoErroFiscal.RESPOSTA_INVALIDA, "sem pdf")),
                "adn-resposta_invalida",
            ),
        ],
        ids=["sem-cliente", "sem-nota", "indisponivel", "sem-pdf"],
    )
    async def test_reserva_e_a_geracao_propria(self, documento, fonte, motivo: str) -> None:
        obtido = await obter_danfse(documento, fonte, sem_fonte="rota-sem-fonte")

        assert obtido.origem == "propria"
        assert obtido.motivo_reserva == motivo
        assert obtido.pdf == danfse_service.gerar_do_xml(documento.xml_autorizado)

    async def test_documento_sem_chave_nem_consulta_o_adn(self, documento) -> None:
        documento.chave = None
        fonte = _Fonte(PDF_OFICIAL)

        obtido = await obter_danfse(documento, fonte)

        assert (obtido.origem, obtido.motivo_reserva) == ("propria", "sem-chave")
        assert fonte.pedidas == []

    @pytest.mark.parametrize("xml", [None, "<NFSe"], ids=["sem-xml", "xml-quebrado"])
    async def test_sem_xml_legivel_nao_ha_danfse(self, documento, xml: str | None) -> None:
        documento.xml_autorizado = xml
        with pytest.raises(ErroDanfse):
            await obter_danfse(documento, None, sem_fonte="x")


class _Sessao:
    """Só o que a fonte usa: o commit antes da rede."""

    def __init__(self) -> None:
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1


class TestFonteDoAdn:
    """Cada impedimento local tem o seu motivo, e o certificado só abre quando há o que consultar."""

    @pytest.fixture
    def abertura(self, documento, monkeypatch):
        """Certificado dublado que confere quem pede: tenant e registro errados reprovam."""
        estado = SimpleNamespace(
            sessao=_Sessao(),
            registro=SimpleNamespace(id=uuid.uuid4()),
            certificado=SimpleNamespace(cnpj="11222333000181"),
            passos=[],
            erro_ativo=None,
            erro_abrir=None,
        )

        async def ativo(sessao: Any, tenant_id: Any) -> Any:
            assert sessao is estado.sessao
            assert tenant_id == documento.tenant_id
            estado.passos.append("ativo")
            if estado.erro_ativo is not None:
                raise estado.erro_ativo
            return estado.registro

        async def abrir(sessao: Any, registro: Any, *, operacao: str, settings: Any) -> Any:
            assert sessao is estado.sessao
            assert registro is estado.registro
            estado.passos.append(operacao)
            if estado.erro_abrir is not None:
                raise estado.erro_abrir
            return estado.certificado

        monkeypatch.setattr(danfse_adn.certificados, "ativo", ativo)
        monkeypatch.setattr(danfse_adn.certificados, "abrir_para_uso", abrir)
        return estado

    async def _fonte(self, abertura, documento, conf: Settings) -> danfse_adn.FonteDoAdn:
        return await danfse_adn.fonte_do_adn(
            abertura.sessao,
            SimpleNamespace(id=documento.tenant_id),  # type: ignore[arg-type]
            SimpleNamespace(  # type: ignore[arg-type]
                id=documento.invoice_id,
                tenant_id=documento.tenant_id,
                ambiente=documento.ambiente,
                idempotency_key="nota-da-v1",
            ),
            documento,
            conf,
        )

    @pytest.mark.parametrize("adapter", ["mock", "sefin"])
    async def test_sem_base_nem_o_certificado_abre(self, abertura, documento, adapter: str) -> None:
        conf = _conf(
            adapter, nfse_danfse_base_url_homologacao="", nfse_danfse_base_url_producao=BASE
        )

        fonte = await self._fonte(abertura, documento, conf)

        assert fonte == danfse_adn.FonteDoAdn(None, "rota-sem-fonte")
        assert abertura.passos == []

    async def test_nota_de_producao_nao_usa_a_base_da_homologacao(
        self, abertura, documento, monkeypatch
    ) -> None:
        documento.ambiente = AmbienteFiscal.PRODUCAO
        monkeypatch.setattr(
            danfse_adn, "cliente_do_danfse", lambda *_a, base: SimpleNamespace(base=base)
        )

        assert (await self._fonte(abertura, documento, _conf())).motivo == "rota-sem-fonte"
        conf = _conf(nfse_danfse_base_url_homologacao="", nfse_danfse_base_url_producao=f"{BASE}/p")
        fonte = await self._fonte(abertura, documento, conf)
        assert fonte.cliente == SimpleNamespace(base=f"{BASE}/p")

    async def test_cliente_real_com_o_certificado_do_tenant(
        self, abertura, documento, monkeypatch
    ) -> None:
        montados: list[tuple[Any, ...]] = []
        cliente = SimpleNamespace()

        def montar(conf, ambiente, certificado, versao, *, base):
            assert abertura.sessao.commits == 1, "o uso do certificado é gravado antes da rede"
            montados.append((ambiente, certificado, versao, base))
            return cliente

        monkeypatch.setattr(danfse_adn, "cliente_do_danfse", montar)

        fonte = await self._fonte(abertura, documento, _conf())

        assert fonte.cliente is cliente
        assert abertura.passos == ["ativo", "danfse_adn"]
        assert montados == [
            (
                documento.ambiente,
                abertura.certificado,
                VersaoLeiaute.V1_02,
                BASE,
            )
        ]

    async def test_sem_certificado(self, abertura, documento) -> None:
        abertura.registro = None

        assert (await self._fonte(abertura, documento, _conf())).motivo == "sem-certificado"
        assert abertura.passos == ["ativo"]

    @pytest.mark.parametrize(
        ("onde", "erro"),
        [("erro_ativo", CertificadoAmbiguo("dois")), ("erro_abrir", ErroCertificado("vencido"))],
    )
    async def test_certificado_inutilizavel(
        self, abertura, documento, onde: str, erro: Exception
    ) -> None:
        setattr(abertura, onde, erro)

        fonte = await self._fonte(abertura, documento, _conf())

        assert fonte == danfse_adn.FonteDoAdn(None, "certificado-inutilizavel")
        assert abertura.sessao.commits == 1, "a falha de uso do certificado também fica gravada"

    async def test_erro_que_nao_e_de_certificado_nao_e_escondido(self, abertura, documento) -> None:
        abertura.erro_abrir = ValueError("defeito")

        with pytest.raises(ValueError, match="defeito"):
            await self._fonte(abertura, documento, _conf())
        assert abertura.sessao.commits == 0, "exceção inesperada não vira commit"

    async def test_par_que_o_tls_nao_carrega_e_certificado_inutilizavel(
        self, abertura, documento, cliente_real_com_rede_trocada
    ) -> None:
        """A chave de outro certificado: o `ssl` de verdade recusa ao montar o contexto do cliente real."""
        um = CertificadoA1.de_pfx(gerar_pfx(), SENHA)
        outro = CertificadoA1.de_pfx(gerar_pfx(), SENHA)
        um = replace(um, _key_pem=outro._key_pem)
        with pytest.raises(ssl.SSLError):
            um.ssl_context()
        abertura.certificado = um

        fonte = await self._fonte(abertura, documento, _conf())

        assert fonte == danfse_adn.FonteDoAdn(None, "certificado-inutilizavel")

    async def test_erro_de_certificado_na_montagem(self, abertura, documento, monkeypatch) -> None:
        def montar(*_a: Any, **_k: Any) -> Any:
            raise ErroCertificado("contexto TLS")

        monkeypatch.setattr(danfse_adn, "cliente_do_danfse", montar)

        assert (
            await self._fonte(abertura, documento, _conf())
        ).motivo == "certificado-inutilizavel"

    async def test_trava_de_rede_real_nao_e_engolida(self, abertura, documento) -> None:
        with pytest.raises(RedeRealBloqueada, match="SEFIN Nacional/ADN"):
            await self._fonte(abertura, documento, _conf())

    @pytest.mark.parametrize(
        "base", ["https://adn.exemplo.com.br", "https://adn.nfse.gov.br:porta"]
    )
    async def test_host_nao_permitido_nem_abre_o_certificado(
        self, abertura, documento, base: str
    ) -> None:
        conf = _conf(nfse_danfse_base_url_homologacao=base)

        assert (await self._fonte(abertura, documento, conf)).motivo == "host-nao-permitido"
        assert abertura.passos == []

    @pytest.mark.parametrize("da_nota", ["1.01", "1.02"])
    async def test_homologacao_abre_o_cliente_no_102(
        self, abertura, documento, monkeypatch, da_nota: str
    ) -> None:
        """Nota de teste nas duas versões: a Produção Restrita só tem endpoint 1.02 cadastrado."""
        abertas: list[VersaoLeiaute] = []

        def abrir(_conf: Any, _ambiente: Any, _certificado: Any, versao: VersaoLeiaute, **_: Any):
            abertas.append(versao)

        monkeypatch.setattr(danfse_adn, "cliente_do_danfse", abrir)
        documento.xml_autorizado = f'<NFSe versao="{da_nota}"/>'

        await self._fonte(abertura, documento, _conf())

        assert abertas == [VersaoLeiaute.V1_02]

    @pytest.mark.parametrize("xml", ["<NFSe", '<NFSe versao="9.99"/>'], ids=["quebrado", "versao"])
    async def test_xml_ilegivel(self, abertura, documento, xml: str) -> None:
        documento.xml_autorizado = xml

        assert (await self._fonte(abertura, documento, _conf())).motivo == "xml-ilegivel"
        assert abertura.passos == []

    async def test_sem_xml_autorizado(self, abertura, documento) -> None:
        documento.xml_autorizado = None

        assert (await self._fonte(abertura, documento, _conf())).motivo == "sem-xml-autorizado"
        assert abertura.passos == []


class TestRota:
    """A rota inteira, com a nota emitida e gravada: só a ponta HTTP do ADN é falsa."""

    @pytest.fixture
    def configurar_rota(self, app_teste, emitida):
        def configurar(conf: Settings) -> None:
            app_teste.dependency_overrides[get_settings] = lambda: conf

        return configurar

    @pytest.fixture
    def adn(self, monkeypatch):
        """O cliente real da fábrica sobre `MockTransport`; guarda os pedidos e se fechou."""
        estado = SimpleNamespace(
            resposta=httpx.Response(200, content=PDF_OFICIAL), pedidos=[], fechados=0
        )

        def handler(requisicao: httpx.Request) -> httpx.Response:
            estado.pedidos.append(str(requisicao.url))
            return estado.resposta

        class Cliente(SefinNacionalClient):
            def fechar(self) -> None:
                estado.fechados += 1
                super().fechar()

        monkeypatch.setattr(
            factory, "SefinNacionalClient", partial(Cliente, transport=httpx.MockTransport(handler))
        )
        return estado

    async def _baixar(self, cliente, emitida) -> httpx.Response:
        return await cliente.get(
            f"/v1/emissoes/{emitida['emissao']['invoice_id']}/danfse", headers=emitida["cabecalho"]
        )

    @pytest.mark.parametrize("adapter", ["mock", "sefin"])
    async def test_padrao_e_a_geracao_propria_sem_consulta(
        self, cliente, emitida, configurar_rota, adn, adapter: str
    ) -> None:
        configurar_rota(Settings(environment="test", nfse_adapter=adapter))

        resposta = await self._baixar(cliente, emitida)

        assert resposta.status_code == 200, resposta.text
        assert resposta.headers["x-danfse-origem"] == "propria"
        assert resposta.headers["x-danfse-reserva"] == "rota-sem-fonte"
        assert resposta.content.startswith(b"%PDF")
        assert not resposta.content.startswith(PDF_DANFSE_DO_DUBLE)
        assert adn.pedidos == []

    async def test_nota_cancelada_nao_usa_o_pdf_do_adn(
        self, cliente, emitida, configurar_rota, adn, sessao_db
    ) -> None:
        """Nada diz que o PDF do ADN traz a marca: a nota cancelada sai da geração própria, sem consulta."""
        configurar_rota(_conf())
        await sessao_db.execute(update(FiscalDocument).values(codigo_status="CANCELADA"))
        await sessao_db.commit()

        resposta = await self._baixar(cliente, emitida)

        assert resposta.headers["x-danfse-origem"] == "propria"
        assert resposta.headers["x-danfse-reserva"] == "nota-nao-vigente"
        assert {m.texto for p in ler_paginas(resposta.content) for m in marcas(p)} == {"CANCELADA"}
        assert adn.pedidos == []

    async def test_modo_mock_com_base_chega_ao_duble_com_a_nota(
        self, cliente, emitida, configurar_rota, adn
    ) -> None:
        configurar_rota(_conf("mock"))

        resposta = await self._baixar(cliente, emitida)

        assert resposta.headers["x-danfse-origem"] == "adn"
        assert "x-danfse-reserva" not in resposta.headers
        chave = emitida["emissao"]["chave"].encode()
        assert resposta.content == PDF_DANFSE_DO_DUBLE + chave + b"\n%%EOF\n"
        assert adn.pedidos == []

    async def test_modo_real_com_base_sai_o_do_adn_e_o_uso_do_certificado_fica_gravado(
        self, cliente, emitida, configurar_rota, adn, sessao_db
    ) -> None:
        configurar_rota(_conf())

        resposta = await self._baixar(cliente, emitida)

        assert resposta.status_code == 200, resposta.text
        assert resposta.content == PDF_OFICIAL
        assert resposta.headers["x-danfse-origem"] == "adn"
        assert adn.pedidos == [f"{BASE}/danfse/{emitida['emissao']['chave']}"]
        assert adn.fechados == 1
        usos = await sessao_db.scalars(
            select(CertificadoUso).where(CertificadoUso.operacao == "danfse_adn")
        )
        assert [uso.sucesso for uso in usos] == [True]

    async def test_adn_fora_sai_a_geracao_propria(
        self, cliente, emitida, configurar_rota, adn
    ) -> None:
        configurar_rota(_conf())
        adn.resposta = httpx.Response(503)

        resposta = await self._baixar(cliente, emitida)

        assert resposta.status_code == 200
        assert resposta.headers["x-danfse-reserva"] == "adn-indisponivel"
        assert resposta.content.startswith(b"%PDF") and resposta.content != PDF_OFICIAL
        assert adn.fechados == 1

    @pytest.mark.parametrize("xml", [None, "<NFSe"], ids=["sem-xml", "xml-quebrado"])
    async def test_sem_xml_autorizado_legivel_continua_422_no_modo_real(
        self, cliente, emitida, configurar_rota, adn, sessao_db, xml: str | None
    ) -> None:
        """O ADN teria o PDF: mesmo assim, sem XML autorizado a resposta é 422 e nada é consultado."""
        configurar_rota(_conf())
        await sessao_db.execute(update(FiscalDocument).values(xml_autorizado=xml))
        await sessao_db.commit()

        resposta = await self._baixar(cliente, emitida)

        assert resposta.status_code == 422, resposta.text
        assert adn.pedidos == []

    async def test_falha_da_geracao_propria_fecha_o_cliente(
        self, cliente, emitida, configurar_rota, adn, monkeypatch
    ) -> None:
        configurar_rota(_conf())
        adn.resposta = httpx.Response(404)

        geradas: list[str | None] = []

        def falha(xml: str | None, **_: Any) -> bytes:
            geradas.append(xml)
            raise ErroDanfse("sem PDF")

        monkeypatch.setattr(danfse_service, "gerar_do_xml", falha)

        assert (await self._baixar(cliente, emitida)).status_code == 422
        chave = emitida["emissao"]["chave"]
        assert adn.pedidos == [f"{BASE}/danfse/{chave}"], "o ADN foi consultado antes"
        assert len(geradas) == 1 and chave in (geradas[0] or ""), "a geração própria foi tentada"
        assert adn.fechados == 1

    async def test_base_fora_dos_hosts_oficiais_nao_sai(
        self, cliente, emitida, configurar_rota, adn
    ) -> None:
        configurar_rota(_conf(nfse_danfse_base_url_homologacao="https://adn.exemplo.com.br"))

        resposta = await self._baixar(cliente, emitida)

        assert resposta.status_code == 200
        assert resposta.headers["x-danfse-reserva"] == "host-nao-permitido"
        assert adn.pedidos == []


class TestDubleEmissor:
    def test_pdf_da_nota_que_emitiu_e_nada_para_chave_desconhecida(self) -> None:
        duble = SefinMockAdapter()
        emitida = duble.emitir(
            b'<DPS xmlns="http://www.sped.fazenda.gov.br/nfse" versao="1.01"><infDPS Id="DPS1"/></DPS>'
        )

        assert duble.danfse(emitida.chave_acesso) == (
            PDF_DANFSE_DO_DUBLE + emitida.chave_acesso.encode() + b"\n%%EOF\n"
        )
        assert duble.danfse(CHAVE) is None


class TestDubleDaNota:
    @pytest.mark.parametrize("campo", ["chave", "xml_autorizado"])
    async def test_so_leva_a_nota_autorizada(self, documento, campo: str) -> None:
        async def scalars(_consulta: Any) -> list[InvoiceEvent]:
            return []

        sessao = SimpleNamespace(scalars=scalars)
        nota = SimpleNamespace(id=documento.invoice_id, ambiente=documento.ambiente)
        chave = documento.chave

        inteiro = await factory.duble_da_nota(sessao, nota, documento)  # type: ignore[arg-type]
        setattr(documento, campo, None)
        sem_nota = await factory.duble_da_nota(sessao, nota, documento)  # type: ignore[arg-type]

        assert isinstance(inteiro, SefinMockAdapter)
        assert inteiro.danfse(chave) is not None
        assert ("danfse", chave) in inteiro.chamadas
        assert sem_nota.danfse(chave) is None
