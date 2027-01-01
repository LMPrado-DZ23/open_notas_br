"""NFS-e nacional em homologação: tudo no leiaute 1.02, nos endereços de sempre da Produção Restrita (ADR 0017).

O motor inteiro roda com o cliente real, do pedido na rota até o `httpx`; só o transporte é trocado, por uma SEFIN falsa
(`Restrita`) que se comporta como o relato de terceiro citado na ADR 0017: recusa DPS e evento que não sejam 1.02 (E1235) e
o identificador da DPS com o literal `DPS` (400, E2400). Nada sai da máquina.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import threading
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from app.core.config import Settings, get_settings
from app.danfse.parser import parse_danfse
from app.db.models.contrato_v2 import EventoV2
from app.db.models.enums import AmbienteFiscal, StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.tenant import TenantFiscalConfig
from app.db.session import obter_sessionmaker
from app.nfse import adapter as modulo_adapter
from app.nfse import eventos as eventos_nfse
from app.nfse import servico, tentativa
from app.nfse.adapter import SefinMockAdapter, SefinNacionalClient
from app.nfse.constants import ENDERECOS, FUSO_BR, VersaoLeiaute, enderecos
from app.nfse.dps import dps_para_bytes
from app.nfse.errors import ErroSefin, TipoErroFiscal
from app.nfse.evento import ErroDeEvento, PedidoCancelamento, construir_pedido_evento
from app.nfse.eventos_tipos import conferir_no_xsd
from app.nfse.leiaute import perfil, versao_do_xml, versao_no_ambiente, versao_para_emissao
from app.nfse.resiliencia import registro_padrao
from app.nfse.schemas import EmissaoIn
from app.nfse.transport import gzip_b64, ungzip_b64
from lxml import etree
from sqlalchemy import select, update

from tests.apoio_emissao_municipal import QuedaDoProcesso, derrubada, emitir
from tests.contrato_v2_nfse_comum import corpo
from tests.impressos_comum import ler_paginas
from tests.nfe_comum import tenant_com_escopo
from tests.test_integracoes import cabecalho, pronto
from tests.test_nfse_leiaute_102 import (
    CHAVE_101,
    CHAVE_102,
    CNPJ,
    MOTIVO,
    _entrada,
    _erros,
    _schema,
)
from tests.test_nfse_rede_livre import _vencer

__all__ = ["pronto"]

RAIZ = "https://sefin.producaorestrita.nfse.gov.br/SefinNacional"
V2 = "/v2/nfse-nacional/documentos"
DESCRICAO = "Corte & barba <teste>"
N = "{http://www.sped.fazenda.gov.br/nfse}"
#: Chave que só o 1.01 aceita: letra nas posições 7 a 9.
CHAVE_SO_DO_101 = "355030" + "A1B" + "9" * 41


def _erro(codigo: str, descricao: str) -> httpx.Response:
    return httpx.Response(400, json={"erros": [{"codigo": codigo, "descricao": descricao}]})


#: A resposta real de 25/11/2026 para a DPS que não gerou nota (`docs/REFERENCIAS.md`, §11).
SEM_NOTA = httpx.Response(
    404,
    json=json.loads(
        (Path(__file__).parent / "fixtures/sefins/dps_nao_encontrada.json").read_text("utf-8")
    ),
)
#: O 404 de evento inexistente nesta rota não está registrado em fonte: o código é suposto, o envelope é o da SEFIN.
SEM_EVENTO = httpx.Response(404, json={"erro": {"codigo": "E9999", "descricao": "x"}})
#: 404 que não vem da consulta da DPS: não prova nada.
OUTROS_404 = {
    "html": httpx.Response(
        404, html="<html><body>404 - File or directory not found.</body></html>"
    ),
    "vazio": httpx.Response(404),
    "sem-codigo": httpx.Response(404, json={"erro": "E2404"}),
    "outro-codigo": httpx.Response(
        404, json={"erro": {"codigo": "E2401", "descricao": "Chave de acesso não encontrada."}}
    ),
    "fora-do-envelope": httpx.Response(404, json={"codigo": "E2404", "descricao": "x"}),
    "dois-codigos": httpx.Response(
        404, json={"erros": [{"codigo": "E2404"}, {"codigo": "E9999", "descricao": "x"}]}
    ),
}


class Restrita:
    """A Produção Restrita vista pelo fio, com memória entre requisições."""

    def __init__(self) -> None:
        self.duble = SefinMockAdapter()
        self.pedidos: list[tuple[str, str]] = []
        self.dps: list[bytes] = []
        self.eventos: list[bytes] = []
        self.processa = True
        #: Levantado depois de a DPS ser processada (ou não).
        self.depois: BaseException | None = None
        #: Resposta fixa de `GET /dps/{id}`.
        self.da_consulta: httpx.Response | None = None
        #: Resposta fixa de `POST /nfse`.
        self.da_emissao: httpx.Response | None = None
        #: Resposta fixa de `GET /nfse/{chave}/eventos/{tipo}/{seq}`.
        self.do_evento: httpx.Response | None = None
        #: Levantado depois de o evento ser registrado (ou não).
        self.depois_do_evento: Exception | None = None
        #: Chamados uma vez, na thread da rede, com o pedido em curso.
        self.na_consulta: Callable[[], object] | None = None
        self.no_envio: Callable[[], object] | None = None

    def __call__(self, pedido: httpx.Request) -> httpx.Response:
        url = str(pedido.url)
        self.pedidos.append((pedido.method, url))
        assert url.startswith(RAIZ + "/"), url
        partes = url.removeprefix(RAIZ + "/").split("/")
        if pedido.method == "POST" and partes == ["nfse"]:
            if self.no_envio is not None:
                chamar, self.no_envio = self.no_envio, None
                chamar()
            return self._emitir(ungzip_b64(json.loads(pedido.content)["dpsXmlGZipB64"]))
        if partes[0] == "dps":
            return self._consultar_dps(partes[1])
        if pedido.method == "POST" and partes[2:] == ["eventos"]:
            corpo_do_pedido = json.loads(pedido.content)["pedidoRegistroEventoXmlGZipB64"]
            return self._evento(partes[1], ungzip_b64(corpo_do_pedido))
        if partes[2:3] == ["eventos"]:
            xml = self.duble.consultar_evento(partes[1], partes[3], int(partes[4]))
            if self.do_evento is not None:
                return self.do_evento
            if xml is None:
                return SEM_EVENTO
            return httpx.Response(200, json={"eventoXmlGZipB64": gzip_b64(xml)})
        return self._nota(partes[1])

    def _emitir(self, dps: bytes) -> httpx.Response:
        self.dps.append(dps)
        if versao_do_xml(dps) is not VersaoLeiaute.V1_02:
            return _erro("E1235", "The 'versao' attribute is invalid")
        assert _erros(_schema(VersaoLeiaute.V1_02, "DPS"), dps) == []
        chave = self.duble.emitir(dps).chave_acesso if self.processa else ""
        if self.depois is not None:
            raise self.depois
        return self.da_emissao or self._nota(chave)

    def _consultar_dps(self, identificador: str) -> httpx.Response:
        if self.na_consulta is not None:
            chamar, self.na_consulta = self.na_consulta, None
            chamar()
        if self.da_consulta is not None:
            return self.da_consulta
        if not re.fullmatch(r"[0-9A-Z]{42}", identificador):
            return _erro("E2400", "o ID da DPS deve conter 42 números")
        chave = self.duble.consultar_dps(f"DPS{identificador}")
        return httpx.Response(200, json={"chaveAcesso": chave}) if chave else SEM_NOTA

    def _evento(self, chave: str, pedido: bytes) -> httpx.Response:
        self.eventos.append(pedido)
        if versao_do_xml(pedido) is not VersaoLeiaute.V1_02:
            return _erro("E1235", "The 'versao' attribute is invalid")
        assert _erros(_schema(VersaoLeiaute.V1_02, "pedRegEvento"), pedido) == []
        if self.duble.consultar_evento(chave, "101101", 1) is not None:
            # O código da recusa por evento repetido é suposto: nenhuma resposta real está registrada.
            return _erro("E9999", "evento já registrado")
        if self.processa:
            registrado = self.duble.registrar_evento(chave, pedido).evento_xml
        if self.depois_do_evento is not None:
            raise self.depois_do_evento
        return httpx.Response(201, json={"eventoXmlGZipB64": gzip_b64(registrado)})

    def _nota(self, chave: str) -> httpx.Response:
        nota = self.duble.consultar_nfse(chave)
        return httpx.Response(
            200, json={"chaveAcesso": chave, "nfseXmlGZipB64": gzip_b64(nota.nfse_xml)}
        )


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture(autouse=True)
def _estrito(rede_sem_trava):
    yield
    assert rede_sem_trava.avisos == {}


@pytest.fixture
async def tenant(cliente) -> dict[str, Any]:
    """O tenant de `pronto`, com chave de escopo declarado, que o v2 exige."""
    dados = await tenant_com_escopo(cliente)
    return {**dados["tenant"], "api_key": dados["cabecalho"]["X-API-Key"]}


@pytest.fixture
def restrita(monkeypatch, app_teste, pronto, cliente_real_com_rede_trocada) -> Restrita:
    """O adaptador real ligado em toda requisição, com o transporte trocado pela SEFIN falsa."""
    servidor = Restrita()
    monkeypatch.setattr(
        modulo_adapter,
        "criar_cliente",
        lambda *_a, **_k: httpx.Client(transport=httpx.MockTransport(servidor)),
    )
    app_teste.dependency_overrides[get_settings] = _sefin_real
    return servidor


def _sefin_real() -> Settings:
    return Settings(environment="test", nfse_adapter="sefin")


async def _emitir(rota: str, cliente, tenant, chave: str, descricao: str = DESCRICAO):
    """Emite pela rota pedida e devolve `(resposta, identificador da nota nela)`."""
    if rota == "v1":
        resposta = await emitir(cliente, tenant, chave, descricao=descricao)
        return resposta, resposta.json().get("invoice_id")
    # O corpo comum do v2 declara não optante; o cadastro de `pronto` é do Simples.
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(
            update(TenantFiscalConfig).values(simples_nacional=False, regime_inicio=None)
        )
        await sessao.commit()
    pedido = corpo(documento__serv__cServ__xDescServ=descricao)
    chave = _referencia(chave)
    pedido["referencia"] = chave
    resposta = await cliente.post(
        V2, json=pedido, headers={**cabecalho(tenant), "Idempotency-Key": chave}
    )
    return resposta, chave


def _referencia(nome: str) -> str:
    """A referência do v2 são 32 letras e dígitos."""
    return uuid.uuid5(uuid.NAMESPACE_URL, nome).hex


async def _documento() -> FiscalDocument:
    async with obter_sessionmaker()() as sessao:
        return (await sessao.scalars(select(FiscalDocument))).one()


async def _faturas() -> list[Invoice]:
    async with obter_sessionmaker()() as sessao:
        return list(await sessao.scalars(select(Invoice).order_by(Invoice.created_at)))


async def _reassinar_como_101() -> None:
    """A nota e a tentativa como o motor as gravava até 31/12/2026."""
    async with obter_sessionmaker()() as sessao:
        for documento in await sessao.scalars(select(FiscalDocument)):
            documento.xml_assinado = _em_101(documento.xml_assinado)
            documento.xml_autorizado = _em_101(documento.xml_autorizado)
        for evento in await sessao.scalars(select(InvoiceEvent)):
            if evento.requisicao and "versao_leiaute" in evento.requisicao:
                evento.requisicao = {**evento.requisicao, "versao_leiaute": "1.01"}
            evento.xml_evento = evento.xml_evento and _em_101(evento.xml_evento)
        await sessao.commit()


def _em_101(xml: str | None) -> str:
    assert xml is not None
    return xml.replace('versao="1.02"', 'versao="1.01"')


async def _varrer(servidor: Restrita) -> None:
    """Uma volta do varredor sobre a fatura parada, que consulta a DPS e não conclui nenhuma nota."""
    antes = len(servidor.pedidos)
    async with obter_sessionmaker()() as sessao:
        # Corte uma hora à frente: a idade da fatura não é o que se testa aqui.
        achadas = await servico.reconciliar_pendentes(sessao, settings=_sefin_real(), idade_min=-60)
    assert achadas == []
    assert [metodo for metodo, _ in servidor.pedidos[antes:]] == ["GET"]


def _posts(servidor: Restrita, sufixo: str = "/nfse") -> list[str]:
    return [url for metodo, url in servidor.pedidos if metodo == "POST" and url.endswith(sufixo)]


# ---------------------------------------------------------------------------- pelas rotas


class TestPelasRotas:
    @pytest.mark.parametrize("rota", ["v1", "v2"])
    async def test_emite_no_102_e_o_texto_volta_igual(
        self, cliente, tenant, restrita, rota: str
    ) -> None:
        resposta, identificador = await _emitir(rota, cliente, tenant, "homologacao-102-a")

        assert resposta.status_code == 201, resposta.text
        assert _posts(restrita) == [f"{RAIZ}/nfse"]
        assert versao_do_xml(restrita.dps[0]) is VersaoLeiaute.V1_02
        assert b"Corte &amp; barba &lt;teste&gt;" in restrita.dps[0]

        documento = await _documento()
        assert perfil(VersaoLeiaute.V1_02).chave_valida(documento.chave)
        if rota == "v1":
            pdf = await cliente.get(
                f"/v1/emissoes/{identificador}/danfse", headers=cabecalho(tenant)
            )
            lida = await cliente.get(f"/v1/emissoes/{identificador}", headers=cabecalho(tenant))
            xml = lida.json()["xml_autorizado"].encode()
        else:
            assert resposta.json()["leiaute"]["versao"] == "1.02"
            pdf = await cliente.get(f"{V2}/{identificador}/pdf", headers=cabecalho(tenant))
            xml = (
                await cliente.get(f"{V2}/{identificador}/xml", headers=cabecalho(tenant))
            ).content
        descricoes = {no.text for no in etree.fromstring(xml).iter(f"{N}xDescServ")}
        assert descricoes == {DESCRICAO}
        assert parse_danfse(xml).descricao_servico == DESCRICAO
        assert pdf.status_code == 200, pdf.text
        assert DESCRICAO in {t.texto for pagina in ler_paginas(pdf.content) for t in pagina.textos}

    @pytest.mark.parametrize("da_nota", ["1.01", "1.02"])
    @pytest.mark.parametrize("rota", ["v1", "v2"])
    async def test_cancela_no_102_tambem_a_nota_antiga(
        self, cliente, tenant, restrita, rota: str, da_nota: str
    ) -> None:
        _, identificador = await _emitir(rota, cliente, tenant, "homologacao-102-b")
        if da_nota == "1.01":
            await _reassinar_como_101()
        dados = {"c_motivo": "1", "x_motivo": MOTIVO}
        if rota == "v1":
            resposta = await cliente.post(
                f"/v1/emissoes/{identificador}/cancelamento", json=dados, headers=cabecalho(tenant)
            )
        else:
            resposta = await cliente.post(
                f"{V2}/{identificador}/eventos",
                json={"tipo": "cancelamento", "idempotencia": "evento-0001", "dados": dados},
                headers=cabecalho(tenant),
            )

        assert resposta.status_code in (200, 201), resposta.text
        chave = (await _documento()).chave
        assert _posts(restrita, "/eventos") == [f"{RAIZ}/nfse/{chave}/eventos"]
        assert [versao_do_xml(pedido) for pedido in restrita.eventos] == [VersaoLeiaute.V1_02]
        assert [fatura.status for fatura in await _faturas()] == [StatusFatura.CANCELADA]

    @pytest.mark.parametrize("rota", ["v1", "v2"])
    async def test_outro_evento_de_nota_antiga_sai_no_102(
        self, cliente, tenant, restrita, monkeypatch, rota: str
    ) -> None:
        """O v2 confere o pedido antes de gravar, e o serviço confere de novo: as duas vezes no leiaute do ambiente."""
        conferidas: list[VersaoLeiaute] = []

        def conferir(pedido_xml: bytes, versao: VersaoLeiaute) -> None:
            conferidas.append(versao)
            conferir_no_xsd(pedido_xml, versao)

        monkeypatch.setattr(eventos_nfse, "conferir_no_xsd", conferir)
        _, identificador = await _emitir(rota, cliente, tenant, "homologacao-102-c")
        await _reassinar_como_101()
        if rota == "v1":
            url = f"/v1/emissoes/{identificador}/eventos"
            pedido = {"codigo": "202201", "campos": {}}
        else:
            url = f"{V2}/{identificador}/eventos"
            pedido = {"tipo": "confirmacao_prestador", "idempotencia": "evento-0001", "dados": {}}

        resposta = await cliente.post(url, json=pedido, headers=cabecalho(tenant))

        assert resposta.status_code in (200, 201), resposta.text
        assert [versao_do_xml(xml) for xml in restrita.eventos] == [VersaoLeiaute.V1_02]
        assert conferidas == [VersaoLeiaute.V1_02] * (1 if rota == "v1" else 2)

    @pytest.mark.parametrize("da_nota", ["1.01", "1.02"])
    @pytest.mark.parametrize("rota", ["v1", "v2"])
    async def test_substitui_no_102_tambem_a_nota_antiga(
        self, cliente, tenant, restrita, rota: str, da_nota: str
    ) -> None:
        _, identificador = await _emitir(rota, cliente, tenant, "homologacao-102-d")
        chave = (await _documento()).chave
        if da_nota == "1.01":
            await _reassinar_como_101()
        if rota == "v1":
            url, chave_nova = f"/v1/emissoes/{identificador}/substituicao", "homologacao-102-e"
            pedido = {
                "valor": "1500.00",
                "descricao": DESCRICAO,
                "codigo_cancelamento": "99",
                "motivo": MOTIVO,
            }
        else:
            url = f"{V2}/{identificador}/substituicao"
            pedido = {"cMotivo": "99", "xMotivo": MOTIVO, **corpo()}
            chave_nova = pedido["referencia"]
            del pedido["ambiente"]

        resposta = await cliente.post(
            url, json=pedido, headers={**cabecalho(tenant), "Idempotency-Key": chave_nova}
        )

        assert resposta.status_code == 201, resposta.text
        assert _posts(restrita) == [f"{RAIZ}/nfse"] * 2
        substituta = etree.fromstring(restrita.dps[1])
        assert substituta.get("versao") == "1.02"
        assert substituta.findtext(f"{N}infDPS/{N}subst/{N}chSubstda") == chave
        estados = {fatura.status for fatura in await _faturas()}
        assert estados == {StatusFatura.CANCELADA, StatusFatura.AUTORIZADA}


# ---------------------------------------------------------------------------- sem duplicar


class TestSemDuplicar:
    @pytest.mark.parametrize("rota", ["v1", "v2"])
    async def test_dois_pedidos_iguais_ao_mesmo_tempo(
        self, cliente, tenant, restrita, rota: str
    ) -> None:
        respostas = await asyncio.gather(
            *(_emitir(rota, cliente, tenant, "homologacao-dupla") for _ in range(2))
        )

        assert 201 in {resposta.status_code for resposta, _ in respostas}
        assert len(restrita.dps) == 1
        assert (await _documento()).chave

    @pytest.mark.parametrize("processou", [True, False], ids=["com-nota", "sem-nota"])
    @pytest.mark.parametrize("rota", ["v1", "v2"])
    async def test_queda_no_meio(
        self, cliente, tenant, restrita, rota: str, processou: bool
    ) -> None:
        """A queda deixa a dúvida; a repetição pergunta pela DPS e só reenvia, a mesma, depois do 404."""
        restrita.processa, restrita.depois = processou, QuedaDoProcesso()
        await derrubada(_emitir(rota, cliente, tenant, "homologacao-queda"))
        restrita.processa, restrita.depois = True, None
        await _vencer()

        if rota == "v1":
            await emitir(cliente, tenant, "homologacao-queda", descricao=DESCRICAO)
        else:
            resposta = await cliente.post(
                f"{V2}/{_referencia('homologacao-queda')}/reconsultar", headers=cabecalho(tenant)
            )
            assert resposta.status_code == 200, resposta.text

        consultas = [url for metodo, url in restrita.pedidos if metodo == "GET" and "/dps/" in url]
        identificador = etree.fromstring(restrita.dps[0])[0].get("Id")
        assert consultas[0] == f"{RAIZ}/dps/{identificador.removeprefix('DPS')}"
        assert len(set(restrita.dps)) == 1
        assert len(restrita.duble._emitidas) <= 1
        if processou:
            assert len(restrita.dps) == 1 and (await _documento()).chave

    @pytest.mark.parametrize(
        "consulta",
        [_erro("E2400", "o ID da DPS deve conter 42 números"), httpx.Response(503, json={})],
        ids=["400", "503"],
    )
    async def test_consulta_recusada_nao_autoriza_reenvio(
        self, cliente, tenant, restrita, consulta: httpx.Response
    ) -> None:
        restrita.depois = QuedaDoProcesso()
        await derrubada(_emitir("v1", cliente, tenant, "homologacao-400"))
        restrita.depois, restrita.da_consulta = None, consulta
        await _vencer()

        await emitir(cliente, tenant, "homologacao-400", descricao=DESCRICAO)

        assert len(restrita.dps) == 1
        assert [fatura.status for fatura in await _faturas()] == [StatusFatura.PROCESSANDO]

    @pytest.mark.parametrize(
        ("consulta", "estado"),
        [
            (_erro("E2400", "identificador fora do formato"), StatusFatura.PROCESSANDO),
            (OUTROS_404["html"], StatusFatura.PROCESSANDO),
            (SEM_NOTA, StatusFatura.REJEITADA),
        ],
        ids=["400", "404-html", "404-E2404"],
    )
    async def test_reenvio_recusado_so_vira_rejeicao_com_o_404(
        self, cliente, tenant, restrita, consulta: httpx.Response, estado: StatusFatura
    ) -> None:
        """A DPS pode ter virado nota no primeiro envio: rejeitada, a fatura liberaria emitir outra."""
        restrita.processa, restrita.depois = False, QuedaDoProcesso()
        await derrubada(_emitir("v1", cliente, tenant, "homologacao-reenvio"))
        await _vencer()
        restrita.depois = None
        restrita.da_emissao = _erro("E0312", "serviço não administrado")
        original = restrita._emitir

        def recusa_e_muda_a_consulta(dps: bytes) -> httpx.Response:
            restrita.da_consulta = consulta
            return original(dps)

        restrita._emitir = recusa_e_muda_a_consulta  # type: ignore[method-assign]

        await emitir(cliente, tenant, "homologacao-reenvio", descricao=DESCRICAO)

        assert len(restrita.dps) == 2
        assert [fatura.status for fatura in await _faturas()] == [estado]

    @pytest.mark.parametrize("consulta", OUTROS_404.values(), ids=OUTROS_404)
    async def test_404_que_nao_e_da_dps_nao_libera_outra_nota(
        self, cliente, tenant, restrita, consulta: httpx.Response
    ) -> None:
        """A nota existe e a consulta volta um 404 de rota: a referência segue incerta e a venda não emite outra."""
        restrita.depois = QuedaDoProcesso()
        await derrubada(_emitir("v2", cliente, tenant, "venda-1"))
        restrita.depois, restrita.da_consulta = None, consulta
        await _vencer()
        primeira = _referencia("venda-1")

        lida = await cliente.post(f"{V2}/{primeira}/reconsultar", headers=cabecalho(tenant))
        nova = {**corpo(), "referencia": _referencia("venda-2"), "substitui_referencia": primeira}
        outra = await cliente.post(
            V2, json=nova, headers={**cabecalho(tenant), "Idempotency-Key": nova["referencia"]}
        )

        assert len(restrita.duble._emitidas) == 1
        assert lida.json()["estado"] == "situacao_incerta", lida.text
        assert outra.status_code == 409, outra.text

    @pytest.mark.parametrize("consulta", OUTROS_404.values(), ids=OUTROS_404)
    async def test_substituta_com_404_que_nao_e_da_dps_segue_em_aberto(
        self, cliente, tenant, restrita, consulta: httpx.Response
    ) -> None:
        _, original = await _emitir("v1", cliente, tenant, "substituida-1")
        restrita.depois = QuedaDoProcesso()
        await derrubada(self._substituir(cliente, tenant, original, "substituta-1"))
        restrita.depois, restrita.da_consulta = None, consulta
        await _vencer()

        substituta = (await _faturas())[-1]
        await cliente.post(f"/v1/emissoes/{substituta.id}/reconciliar", headers=cabecalho(tenant))
        outra = await self._substituir(cliente, tenant, original, "substituta-2")

        assert outra.status_code == 409, outra.text
        assert len(restrita.dps) == 2
        assert (await _faturas())[-1].status is StatusFatura.PROCESSANDO

    @staticmethod
    async def _substituir(cliente, tenant, original: str, chave: str) -> httpx.Response:
        return await cliente.post(
            f"/v1/emissoes/{original}/substituicao",
            json={
                "valor": "1500.00",
                "descricao": DESCRICAO,
                "codigo_cancelamento": "99",
                "motivo": MOTIVO,
            },
            headers={**cabecalho(tenant), "Idempotency-Key": chave},
        )

    async def test_dps_102_sem_nota_nao_e_encerrada_pela_reconciliacao(
        self, cliente, tenant, restrita
    ) -> None:
        """A DPS atual ainda pode ser reenviada, a mesma, pela repetição do pedido."""
        restrita.processa, restrita.depois = False, QuedaDoProcesso()
        await derrubada(_emitir("v1", cliente, tenant, "sem-nota-102"))
        restrita.processa, restrita.depois = True, None
        await _vencer()

        await _varrer(restrita)
        assert [fatura.status for fatura in await _faturas()] == [StatusFatura.PROCESSANDO]

        await _vencer()
        repetida = await emitir(cliente, tenant, "sem-nota-102", descricao=DESCRICAO)
        assert repetida.status_code == 200, repetida.text
        assert [fatura.status for fatura in await _faturas()] == [StatusFatura.AUTORIZADA]
        assert len(set(restrita.dps)) == len(restrita.duble._emitidas) == 1

    async def test_reconsulta_nao_fecha_a_tentativa_que_a_v1_retomou(
        self, cliente, tenant, restrita
    ) -> None:
        """A v1 retoma a mesma fatura enquanto a reconsulta do v2 espera a SEFIN, e a substituta é pedida no meio do envio.

        O "não gerou nota" que a reconsulta recebe é da tentativa anterior: fechar a fatura por ele liberava a segunda nota.
        """
        restrita.processa, restrita.depois = False, QuedaDoProcesso()
        await derrubada(_emitir("v2", cliente, tenant, "corrida-1"))
        restrita.processa, restrita.depois = True, None
        await _vencer()
        primeira = _referencia("corrida-1")
        do_v1 = {"valor": "1500.00", "descricao": DESCRICAO}
        async with obter_sessionmaker()() as sessao:
            # A fatura do v2 como era gravada antes: o corpo que a v1 reconhece como o mesmo pedido.
            await sessao.execute(
                update(Invoice).values(payload=EmissaoIn(**do_v1).model_dump(mode="json"))
            )
            await sessao.commit()
        consultando, consulta_responde = threading.Event(), threading.Event()
        enviando, envio_responde = threading.Event(), threading.Event()

        def segurar(chegou: threading.Event, responde: threading.Event) -> None:
            chegou.set()
            assert responde.wait(60)

        restrita.na_consulta = lambda: segurar(consultando, consulta_responde)
        restrita.no_envio = lambda: segurar(enviando, envio_responde)
        reconsulta = asyncio.create_task(
            cliente.post(f"{V2}/{primeira}/reconsultar", headers=cabecalho(tenant))
        )
        assert await asyncio.to_thread(consultando.wait, 60)
        retomada = asyncio.create_task(
            cliente.post(
                "/v1/emissoes",
                json=do_v1,
                headers={**cabecalho(tenant), "Idempotency-Key": f"v2:nfse-nacional:{primeira}"},
            )
        )
        assert await asyncio.to_thread(enviando.wait, 60)
        consulta_responde.set()
        lida = await reconsulta
        nova = {**corpo(), "referencia": _referencia("corrida-2"), "substitui_referencia": primeira}
        outra = await cliente.post(
            V2, json=nova, headers={**cabecalho(tenant), "Idempotency-Key": nova["referencia"]}
        )
        envio_responde.set()

        assert (await retomada).status_code == 200
        assert lida.json()["estado"] in ("processando", "situacao_incerta"), lida.text
        assert outra.status_code == 409, outra.text
        assert len(restrita.duble._emitidas) == 1
        assert [fatura.status for fatura in await _faturas()] == [StatusFatura.AUTORIZADA]

    async def test_reconciliacao_nao_fecha_a_tentativa_que_outra_requisicao_iniciou(
        self, cliente, tenant, restrita
    ) -> None:
        """Mesmo que a outra já esteja fora da reserva: vale a identidade da tentativa consultada, não o relógio."""
        restrita.processa, restrita.depois = False, QuedaDoProcesso()
        await derrubada(_emitir("v1", cliente, tenant, "corrida-3"))
        restrita.depois = None
        await _reassinar_como_101()
        await _vencer(30)
        (fatura,) = await _faturas()
        laco = asyncio.get_running_loop()

        async def outra_requisicao() -> None:
            async with obter_sessionmaker()() as sessao:
                lida = await sessao.get(Invoice, fatura.id)
                anterior = await tentativa.ultima(sessao, fatura.id)
                assert lida is not None and anterior is not None
                evento_id = await tentativa.iniciar(
                    sessao, lida, requisicao=anterior.requisicao, xml=anterior.xml, mensagem="x"
                )
                evento = await sessao.get(InvoiceEvent, evento_id)
                assert evento is not None
                evento.created_at -= timedelta(minutes=11)
                await sessao.commit()

        restrita.na_consulta = lambda: asyncio.run_coroutine_threadsafe(
            outra_requisicao(), laco
        ).result(60)

        await cliente.post(f"/v1/emissoes/{fatura.id}/reconciliar", headers=cabecalho(tenant))

        assert [fatura.status for fatura in await _faturas()] == [StatusFatura.PROCESSANDO]

    @pytest.mark.parametrize("como", ["reconciliar", "varredor"])
    @pytest.mark.parametrize("depois", ["substituir", "cancelar"])
    async def test_substituta_sem_nota_termina_e_a_original_fica_livre(
        self, cliente, tenant, restrita, como: str, depois: str
    ) -> None:
        _, original = await _emitir("v1", cliente, tenant, "substituida-2")
        restrita.processa, restrita.depois = False, QuedaDoProcesso()
        await derrubada(self._substituir(cliente, tenant, original, "substituta-3"))
        restrita.processa, restrita.depois = True, None
        substituta = (await _faturas())[-1]
        rota = f"/v1/emissoes/{substituta.id}/reconciliar"

        # Dentro da reserva a DPS pode estar a caminho.
        await cliente.post(rota, headers=cabecalho(tenant))
        assert (await _faturas())[-1].status is StatusFatura.PROCESSANDO

        await _vencer()
        if como == "reconciliar":
            resposta = await cliente.post(rota, headers=cabecalho(tenant))
            assert resposta.json()["status"] == "error", resposta.text
        else:
            await _varrer(restrita)

        antiga, encerrada = await _faturas()
        assert antiga.status is StatusFatura.AUTORIZADA
        assert encerrada.status is StatusFatura.ERRO
        assert "peça a substituição de novo" in (encerrada.erro or "")
        assert len(restrita.dps) == 2  # nada foi reenviado
        if depois == "substituir":
            nova = await self._substituir(cliente, tenant, original, "substituta-4")
            assert nova.status_code == 201, nova.text
        else:
            cancelada = await _cancelar("v1", cliente, tenant, original)
            assert cancelada.status_code == 200, cancelada.text
        assert (await _faturas())[0].status is StatusFatura.CANCELADA

    @pytest.mark.parametrize("como", ["nota", "recuperada", "recusa"])
    async def test_resposta_que_chega_depois_de_a_substituta_ser_encerrada(
        self, cliente, tenant, restrita, como: str
    ) -> None:
        """O envio passa da reserva, a SEFIN ainda diz `E2404` e a reconciliação encerra a substituta. A nota que chega
        depois existe e é gravada, com a troca; a recusa que chega depois não vira 201."""
        _, original = await _emitir("v1", cliente, tenant, "substituida-tardia")
        enviando, envio_responde = threading.Event(), threading.Event()

        def segurar() -> None:
            enviando.set()
            assert envio_responde.wait(60)

        restrita.no_envio = segurar
        if como == "recuperada":
            restrita.depois = httpx.ReadTimeout("sem resposta")
        elif como == "recusa":
            restrita.processa, restrita.da_emissao = False, _erro("E0001", "recusada")
        envio = asyncio.create_task(
            self._substituir(cliente, tenant, original, "substituta-tardia")
        )
        assert await asyncio.to_thread(enviando.wait, 60)
        await _vencer()
        substituta = (await _faturas())[-1]
        encerrada = await cliente.post(
            f"/v1/emissoes/{substituta.id}/reconciliar", headers=cabecalho(tenant)
        )
        assert encerrada.json()["status"] == "error", encerrada.text
        envio_responde.set()
        resposta = await envio

        antiga, nova = await _faturas()
        if como == "recusa":
            assert resposta.status_code == 409, resposta.text
            assert (antiga.status, nova.status) == (StatusFatura.AUTORIZADA, StatusFatura.ERRO)
            return
        assert resposta.status_code == 201, resposta.text
        assert resposta.json()["status"] == "authorized"
        assert (antiga.status, nova.status) == (StatusFatura.CANCELADA, StatusFatura.AUTORIZADA)
        assert nova.erro is None
        async with obter_sessionmaker()() as sessao:
            documentos = list(await sessao.scalars(select(FiscalDocument.invoice_id)))
        assert sorted(documentos) == sorted([antiga.id, nova.id])

    @pytest.mark.parametrize("versao", ["1.01", "1.02"])
    async def test_reconsulta_do_v2_nao_encerra_envio_em_curso(
        self, cliente, tenant, restrita, versao: str
    ) -> None:
        """Dentro da reserva a DPS pode estar a caminho: a referência não pode ser substituída ainda."""
        restrita.processa, restrita.depois = False, QuedaDoProcesso()
        await derrubada(_emitir("v2", cliente, tenant, "em-curso"))
        restrita.depois = None
        if versao == "1.01":
            await _reassinar_como_101()

        lida = await cliente.post(
            f"{V2}/{_referencia('em-curso')}/reconsultar", headers=cabecalho(tenant)
        )

        assert lida.json()["estado"] in ("processando", "situacao_incerta"), lida.text
        assert [metodo for metodo, _ in restrita.pedidos].count("GET") == 1
        assert [fatura.status for fatura in await _faturas()] == [StatusFatura.PROCESSANDO]

    async def test_varredor_com_404_que_nao_e_da_dps(self, cliente, tenant, restrita) -> None:
        restrita.depois = QuedaDoProcesso()
        await derrubada(_emitir("v1", cliente, tenant, "varredor-404"))
        restrita.depois, restrita.da_consulta = None, OUTROS_404["html"]
        await _vencer()

        await _varrer(restrita)

        assert [fatura.status for fatura in await _faturas()] == [StatusFatura.PROCESSANDO]


async def _cancelar(rota: str, cliente, tenant, identificador: str, pedido: str = "evento-0001"):
    dados = {"c_motivo": "1", "x_motivo": MOTIVO}
    if rota == "v1":
        return await cliente.post(
            f"/v1/emissoes/{identificador}/cancelamento", json=dados, headers=cabecalho(tenant)
        )
    return await cliente.post(
        f"{V2}/{identificador}/eventos",
        json={"tipo": "cancelamento", "idempotencia": pedido, "dados": dados},
        headers=cabecalho(tenant),
    )


class TestCancelamentoSemDesfecho:
    """O cancelamento saiu e a resposta se perdeu. Só a SEFIN diz se ele vale."""

    @staticmethod
    async def _vencer_tudo() -> None:
        """`_vencer`, com o pedido do v2 na mesma idade: ele nasce antes do passo gravado na trilha da fatura."""
        await _vencer()
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(
                update(EventoV2).values(created_at=EventoV2.created_at - timedelta(minutes=11))
            )
            await sessao.commit()

    @pytest.mark.parametrize(
        "consulta", [OUTROS_404[nome] for nome in ("html", "vazio", "sem-codigo")]
    )
    @pytest.mark.parametrize("rota", ["v1", "v2"])
    async def test_404_de_rota_nao_desmente_e_a_consulta_seguinte_grava(
        self, cliente, tenant, restrita, rota: str, consulta: httpx.Response
    ) -> None:
        _, nota = await _emitir(rota, cliente, tenant, "cancelar-1")
        restrita.depois_do_evento = httpx.ReadTimeout("sem resposta")
        restrita.do_evento = consulta
        primeiro = await _cancelar(rota, cliente, tenant, nota)
        assert primeiro.status_code >= 500 or primeiro.json()["estado"] == "situacao_incerta"
        restrita.depois_do_evento = None
        await self._vencer_tudo()

        async def de_novo() -> httpx.Response:
            if rota == "v1":
                return await _cancelar(rota, cliente, tenant, nota)
            return await cliente.post(f"{V2}/{nota}/reconsultar", headers=cabecalho(tenant))

        for _ in range(2):
            antes = len(restrita.pedidos)
            await de_novo()
            assert [metodo for metodo, _ in restrita.pedidos[antes:]] == ["GET"]
            assert len(restrita.eventos) == 1  # sem prova, nada é reenviado
            assert (await _faturas())[0].status is StatusFatura.AUTORIZADA
            if rota == "v2":
                lida = await cliente.get(f"{V2}/{nota}", headers=cabecalho(tenant))
                assert lida.json()["estado"] == "cancelamento_pendente"
                outro = await _cancelar(rota, cliente, tenant, nota, "evento-0002")
                assert outro.status_code == 409, outro.text

        restrita.do_evento = None
        resposta = await de_novo()

        assert resposta.status_code == 200, resposta.text
        assert len(restrita.eventos) == 1
        assert [fatura.status for fatura in await _faturas()] == [StatusFatura.CANCELADA]
        assert (await _documento()).cancelado_em is not None
        if rota == "v2":
            assert resposta.json()["estado"] == "cancelado"

    @pytest.mark.parametrize("rota", ["v1", "v2"])
    async def test_404_com_o_envelope_libera_o_novo_envio(
        self, cliente, tenant, restrita, rota: str
    ) -> None:
        _, nota = await _emitir(rota, cliente, tenant, "cancelar-2")
        restrita.processa, restrita.depois_do_evento = False, httpx.ReadTimeout("sem resposta")
        await _cancelar(rota, cliente, tenant, nota)
        restrita.processa, restrita.depois_do_evento = True, None
        await self._vencer_tudo()
        if rota == "v2":
            lida = await cliente.post(f"{V2}/{nota}/reconsultar", headers=cabecalho(tenant))
            assert lida.json()["estado"] == "autorizado", lida.text

        resposta = await _cancelar(rota, cliente, tenant, nota, "evento-0002")

        assert resposta.status_code in (200, 201), resposta.text
        assert len(restrita.eventos) == 2
        assert [fatura.status for fatura in await _faturas()] == [StatusFatura.CANCELADA]


class TestTentativaAntigaEm101:
    async def _caida(self, cliente, tenant, restrita, *, processou: bool) -> str:
        restrita.processa, restrita.depois = processou, QuedaDoProcesso()
        await derrubada(_emitir("v1", cliente, tenant, "tentativa-antiga"))
        restrita.processa, restrita.depois = True, None
        await _reassinar_como_101()
        await _vencer()
        return str((await _faturas())[0].id)

    @pytest.mark.parametrize("como", ["repeticao", "reconciliar"])
    async def test_a_nota_que_existe_e_gravada(self, cliente, tenant, restrita, como: str) -> None:
        identificador = await self._caida(cliente, tenant, restrita, processou=True)

        if como == "repeticao":
            await emitir(cliente, tenant, "tentativa-antiga", descricao=DESCRICAO)
        else:
            resposta = await cliente.post(
                f"/v1/emissoes/{identificador}/reconciliar", headers=cabecalho(tenant)
            )
            assert resposta.status_code == 200, resposta.text

        assert len(restrita.dps) == 1
        assert [fatura.status for fatura in await _faturas()] == [StatusFatura.AUTORIZADA]
        assert (await _documento()).chave

    async def test_sem_nota_nao_reenvia_e_a_emissao_nova_sai_no_102(
        self, cliente, tenant, restrita
    ) -> None:
        await self._caida(cliente, tenant, restrita, processou=False)

        resposta = await emitir(cliente, tenant, "tentativa-antiga", descricao=DESCRICAO)

        assert resposta.status_code >= 400 and "leiaute 1.01" in resposta.text
        assert len(restrita.dps) == 1
        (fatura,) = await _faturas()
        assert fatura.status is StatusFatura.ERRO and "nada foi reenviado" in (fatura.erro or "")

        nova = await emitir(cliente, tenant, "tentativa-nova", descricao=DESCRICAO)
        assert nova.status_code == 201, nova.text
        assert versao_do_xml(restrita.dps[-1]) is VersaoLeiaute.V1_02

    @pytest.mark.parametrize("como", ["reconciliar", "varredor"])
    async def test_sem_nota_a_reconciliacao_tambem_encerra(
        self, cliente, tenant, restrita, como: str
    ) -> None:
        identificador = await self._caida(cliente, tenant, restrita, processou=False)

        if como == "reconciliar":
            resposta = await cliente.post(
                f"/v1/emissoes/{identificador}/reconciliar", headers=cabecalho(tenant)
            )
            assert resposta.status_code == 200, resposta.text
            assert resposta.json()["status"] == "error"
        else:
            await _varrer(restrita)

        (fatura,) = await _faturas()
        assert fatura.status is StatusFatura.ERRO and "leiaute 1.01" in (fatura.erro or "")
        assert len(restrita.dps) == 1

    async def test_sem_nota_a_reconsulta_do_v2_diz_o_motivo(
        self, cliente, tenant, restrita
    ) -> None:
        restrita.processa, restrita.depois = False, QuedaDoProcesso()
        await derrubada(_emitir("v2", cliente, tenant, "tentativa-antiga"))
        restrita.depois = None
        await _reassinar_como_101()
        await _vencer()

        resposta = await cliente.post(
            f"{V2}/{_referencia('tentativa-antiga')}/reconsultar", headers=cabecalho(tenant)
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["estado"] == "erro_envio"
        assert "leiaute 1.01" in resposta.text and "outra referência" in resposta.text

    async def test_envio_em_curso_nao_e_encerrado(self, cliente, tenant, restrita) -> None:
        """Dentro da reserva a DPS pode estar a caminho: o E2404 de agora ainda não é desfecho."""
        restrita.processa, restrita.depois = False, QuedaDoProcesso()
        await derrubada(_emitir("v1", cliente, tenant, "tentativa-antiga"))
        await _reassinar_como_101()
        (fatura,) = await _faturas()

        await cliente.post(f"/v1/emissoes/{fatura.id}/reconciliar", headers=cabecalho(tenant))

        assert [fatura.status for fatura in await _faturas()] == [StatusFatura.PROCESSANDO]

    @pytest.mark.parametrize("como", ["repeticao", "reconciliar"])
    @pytest.mark.parametrize(
        "consulta",
        [_erro("E2400", "identificador fora do formato"), *OUTROS_404.values()],
        ids=["400", *OUTROS_404],
    )
    async def test_consulta_que_falha_deixa_a_tentativa_em_aberto(
        self, cliente, tenant, restrita, consulta: httpx.Response, como: str
    ) -> None:
        identificador = await self._caida(cliente, tenant, restrita, processou=False)
        restrita.da_consulta = consulta
        if como == "reconciliar":
            await cliente.post(
                f"/v1/emissoes/{identificador}/reconciliar", headers=cabecalho(tenant)
            )

        await emitir(cliente, tenant, "tentativa-antiga", descricao=DESCRICAO)

        assert len(restrita.dps) == 1
        assert [fatura.status for fatura in await _faturas()] == [StatusFatura.PROCESSANDO]


# ---------------------------------------------------------------------------- regra, chave e endereço


class TestRegra:
    @pytest.mark.parametrize("versao", list(VersaoLeiaute))
    def test_versao_no_ambiente(self, versao: VersaoLeiaute) -> None:
        assert versao_no_ambiente(AmbienteFiscal.HOMOLOGACAO, versao) is VersaoLeiaute.V1_02
        assert versao_no_ambiente(AmbienteFiscal.PRODUCAO, versao) is versao

    def test_endereco_da_homologacao(self) -> None:
        registro = enderecos(AmbienteFiscal.HOMOLOGACAO, VersaoLeiaute.V1_02)
        assert registro.sefin == RAIZ
        assert registro.adn == "https://adn.producaorestrita.nfse.gov.br"
        assert registro.prefixo_adn_contribuintes == "/contribuintes"
        assert (AmbienteFiscal.HOMOLOGACAO, VersaoLeiaute.V1_01) not in ENDERECOS

    def test_pagina_oficial_so_rotula_versao_na_coluna_producao(self) -> None:
        """A leitura que faltou: na tabela, quem tem `Ambiente N · v1.0N` ou `/v2` é endereço de produção."""
        dados = _pagina("apis-producao-restrita-e-producao.html")
        cabecalhos = [dados.index(coluna) for coluna in ("SISTEMA", "PRODUÇÃO RESTRITA (")]
        assert cabecalhos == sorted(cabecalhos)
        rotulados = re.findall(r"Ambiente \d · v1\.0\d\D*?(https://[^\s\"<>]+)", dados)
        assert rotulados and not [url for url in rotulados if "producaorestrita" in url]
        restritos = set(
            re.findall(r"https://[a-z]+\.producaorestrita\.nfse\.gov\.br[^\s\"<>]*", dados)
        )
        assert restritos and not [url for url in restritos if "/v2" in url]

    @pytest.mark.parametrize("chave", [CHAVE_101, CHAVE_102])
    def test_chave_de_nota_antiga_cabe_no_evento_102(self, chave: str) -> None:
        pedido = construir_pedido_evento(_cancelamento(chave, VersaoLeiaute.V1_02))
        assert _erros(_schema(VersaoLeiaute.V1_02, "pedRegEvento"), pedido) == []

    def test_chave_que_nao_cabe_e_recusada_antes_da_rede(self) -> None:
        """Vale no `TSChaveNFSe` do 1.01 (letra nas posições 7 a 9) e não no do 1.02: o motor e o XSD concordam."""
        assert perfil(VersaoLeiaute.V1_01).chave_valida(CHAVE_SO_DO_101)
        aceito = construir_pedido_evento(_cancelamento(CHAVE_101, VersaoLeiaute.V1_02))
        trocado = re.sub(
            rb"<chNFSe>.*</chNFSe>", f"<chNFSe>{CHAVE_SO_DO_101}</chNFSe>".encode(), aceito
        )
        (erro,) = _erros(_schema(VersaoLeiaute.V1_02, "pedRegEvento"), trocado)
        assert "chNFSe" in erro
        with pytest.raises(ErroDeEvento, match="chave"):
            construir_pedido_evento(_cancelamento(CHAVE_SO_DO_101, VersaoLeiaute.V1_02))

    async def test_cancelar_nota_com_chave_que_nao_cabe(self, cliente, tenant, restrita) -> None:
        _, identificador = await _emitir("v1", cliente, tenant, "homologacao-chave")
        await _reassinar_como_101()
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(update(FiscalDocument).values(chave=CHAVE_SO_DO_101))
            await sessao.commit()

        resposta = await cliente.post(
            f"/v1/emissoes/{identificador}/cancelamento",
            json={"c_motivo": "1", "x_motivo": MOTIVO},
            headers=cabecalho(tenant),
        )

        assert resposta.status_code == 422 and "chave" in resposta.text
        assert restrita.eventos == []


def _pagina(nome: str) -> str:
    pasta = Path(__file__).resolve().parent.parent / "sources/oficiais/nfse-102-2026-12-31"
    texto = (pasta / nome).read_text(encoding="utf-8")
    # O conteúdo está no JSON do HTML, com `<`, `>` e `/` escapados.
    for escape, sinal in (("\\u002F", "/"), ("\\u003C", "<"), ("\\u003E", ">")):
        texto = texto.replace(escape, sinal)
    return texto


def _cancelamento(chave: str, versao: VersaoLeiaute) -> PedidoCancelamento:
    return PedidoCancelamento(
        chave=chave,
        cnpj_autor=CNPJ,
        c_motivo="1",
        x_motivo=MOTIVO,
        ambiente="2",
        versao=versao,
        dh_evento=datetime(2026, 12, 31, 10, 0, tzinfo=FUSO_BR),
    )


# ---------------------------------------------------------------------------- produção


class TestProducaoNaoMudou:
    """Hash do XML e endereço tirados do motor antes da mudança (`de146ec4`), nas duas preferências."""

    @pytest.mark.parametrize(
        ("preferencia", "chave", "raiz", "hash_da_dps", "hash_do_evento"),
        [
            (
                "1.02",
                CHAVE_102,
                "https://sefin.nfse.gov.br/v2",
                "d14b11e40646c547877fba1634c14e0fe4f35f5f11ce3f73fa870654b99b6e73",
                "c11c644d8ac3aa58a40a1a2bd54a73b31720921f1ee7be823b7bed312a752d27",
            ),
            (
                "1.01",
                CHAVE_101,
                "https://sefin.nfse.gov.br/SefinNacional",
                "d0eea943055d8d9c6c7339dd8529d4b3ed018dd8f02556638e7f5e3f66b0333e",
                "12159cf5b6227fbea258c1a74300136c77f23be639c614d7da6cdcf0a30bdbc5",
            ),
        ],
    )
    def test_xml_e_endereco(
        self, preferencia: str, chave: str, raiz: str, hash_da_dps: str, hash_do_evento: str
    ) -> None:
        quando = datetime(2026, 12, 14, 10, 0, tzinfo=FUSO_BR)
        versao = versao_para_emissao(
            AmbienteFiscal.PRODUCAO, quando, preferencia_producao=preferencia
        )
        dps = dps_para_bytes(_entrada(versao_leiaute=versao))
        evento = construir_pedido_evento(
            PedidoCancelamento(
                chave=chave,
                cnpj_autor=CNPJ,
                c_motivo="1",
                x_motivo=MOTIVO,
                ambiente="1",
                versao=versao,
                dh_evento=quando,
            )
        )
        pedidos: list[tuple[str, bytes]] = []

        def responder(pedido: httpx.Request) -> httpx.Response:
            pedidos.append((str(pedido.url), pedido.content))
            return httpx.Response(500)

        with SefinNacionalClient(
            AmbienteFiscal.PRODUCAO, transport=httpx.MockTransport(responder), versao_leiaute=versao
        ) as cliente:
            for enviar in (
                lambda: cliente.emitir(dps),
                lambda: cliente.registrar_evento(chave, evento),
            ):
                with pytest.raises(ErroSefin):
                    enviar()

        assert [url for url, _ in pedidos] == [f"{raiz}/nfse", f"{raiz}/nfse/{chave}/eventos"]
        enviados = [ungzip_b64(next(iter(json.loads(corpo_).values()))) for _, corpo_ in pedidos]
        assert [hashlib.sha256(xml).hexdigest() for xml in enviados] == [
            hash_da_dps,
            hash_do_evento,
        ]


class TestIdentificadorNaUrl:
    @pytest.mark.parametrize("consulta", ["consultar_dps", "dps_existe"])
    @pytest.mark.parametrize("ambiente", list(AmbienteFiscal))
    def test_42_posicoes_sem_o_literal(self, ambiente: AmbienteFiscal, consulta: str) -> None:
        """Manuais das APIs v2.0 e v2.1, §1.2.1 e §1.2.2: município, tipo, inscrição, série e número."""
        identificador = "3550308" + "2" + CNPJ + "00001" + "0" * 14 + "7"
        assert len(identificador) == 42
        urls: list[str] = []

        def responder(pedido: httpx.Request) -> httpx.Response:
            urls.append(str(pedido.url))
            return SEM_NOTA if pedido.method == "GET" else httpx.Response(404)

        with SefinNacionalClient(
            ambiente,
            transport=httpx.MockTransport(responder),
            versao_leiaute=VersaoLeiaute.V1_02,
        ) as cliente:
            assert not getattr(cliente, consulta)(f"DPS{identificador}")
        assert {url.rsplit("/", 1)[1] for url in urls} == {identificador}


async def test_recuperacao_diz_se_a_ausencia_foi_provada() -> None:
    """`_perguntar_pela_dps`: só o 404 prova; nota achada sem o XML e consulta que falhou, não."""
    duvida = ErroSefin(TipoErroFiscal.AMBIGUO, "caiu")

    class Cliente(SefinMockAdapter):
        consulta: Callable[[], str | None]

        def consultar_dps(self, id_dps: str) -> str | None:
            return self.consulta()

    def falha() -> str | None:
        raise duvida

    cliente = Cliente()
    for consulta, esperado in (
        (lambda: None, (None, True)),
        (falha, (None, False)),
        (lambda: "1" * 50, (None, False)),
    ):
        cliente.consulta = consulta
        assert await servico._perguntar_pela_dps(cliente, "DPS1", duvida) == esperado
