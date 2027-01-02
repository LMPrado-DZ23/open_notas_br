"""Substituição de NFS-e nacional pela rota real: `POST /v1/emissoes/{invoice_id}/substituicao`.

PostgreSQL real e o app inteiro; só a SEFIN é o dublê (`SefinMockAdapter`), um só para o teste inteiro, que faz o que
o Sistema Nacional faz na substituição: gera a substituta e registra sozinho o evento 105102 na nota antiga (Anexo II
v1.02, autor "MEmis"). A DPS enviada é validada no XSD oficial da versão (1.02 em homologação).

O relógio da substituição é fixo (`substituicao._agora`): o prazo de 2 anos (E0050) é contado da `dhProc` fixa do
dublê, e o teste não pode depender da data em que roda.
"""

from __future__ import annotations

import asyncio
import re
import threading
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from app.core.config import Settings, get_settings
from app.danfse.parser import parse_danfse
from app.db.models.enums import AmbienteFiscal, StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant, TenantFiscalConfig
from app.db.session import obter_sessionmaker
from app.nfse import factory, substituicao
from app.nfse.adapter import RespostaEmissao, SefinMockAdapter
from app.nfse.constants import FUSO_BR, NS_NFSE, VersaoLeiaute
from app.nfse.emissao_municipal import ROTA_ABRASF
from app.nfse.errors import ErroSefin, MensagemSefin, TipoErroFiscal
from app.nfse.leiaute import versao_do_xml
from app.nfse.resiliencia import registro_padrao
from lxml import etree
from sqlalchemy import delete, select, update
from sqlalchemy.exc import DBAPIError

from tests.impressos_comum import ler_paginas, marcas
from tests.test_emissoes_ramos import (
    cabecalho,
    configurar,
    criar_tenant,
    emitir,
    enviar_certificado,
)
from tests.test_nfse_leiaute_102 import _erros, _schema

N = f"{{{NS_NFSE}}}"
MOTIVO = "Valor do servico informado errado na nota anterior"
CORPO = {
    "valor": "10.00",
    "descricao": "Servico refeito",
    "codigo_cancelamento": "99",
    "motivo": MOTIVO,
}


def _marcas(pdf: bytes) -> set[str]:
    return {m.texto for pagina in ler_paginas(pdf) for m in marcas(pagina)}


class QuedaDoProcesso(BaseException):
    """Queda do processo no meio da requisição: não é `Exception`, ninguém a trata."""


@pytest.fixture
def sefin(monkeypatch) -> SefinMockAdapter:
    """Um dublê da SEFIN para todas as requisições do teste (a rota cria um por requisição)."""
    duble = SefinMockAdapter(AmbienteFiscal.HOMOLOGACAO)
    for modulo in ("app.api.v1.emissoes", "app.api.v1.emissoes_substituicao"):
        monkeypatch.setattr(f"{modulo}.SefinMockAdapter", lambda *_a, **_k: duble)
    return duble


@pytest.fixture
async def tenant(cliente, app_teste, sessao_db, sefin) -> dict[str, Any]:
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    registro_padrao.resetar()
    dados = await criar_tenant(cliente, "substituicao-nacional")
    await configurar(cliente, dados)
    await enviar_certificado(cliente, dados)
    await sessao_db.execute(
        update(Tenant)
        .where(Tenant.id == uuid.UUID(dados["id"]))
        .values(webhook_url="https://hooks.example.com/notas")
    )
    await sessao_db.commit()
    yield dados
    app_teste.dependency_overrides.clear()


async def _original(cliente, tenant, chave: str = "original-0001", **extra: Any) -> str:
    resposta = await emitir(cliente, tenant, chave, **extra)
    assert resposta.status_code == 201, resposta.text
    return resposta.json()["invoice_id"]


def _substituir(cliente, tenant, invoice_id, chave: str = "subst-0001-aaaa", **corpo: Any):
    return cliente.post(
        f"/v1/emissoes/{invoice_id}/substituicao",
        json={**CORPO, **corpo},
        headers={**cabecalho(tenant), "Idempotency-Key": chave},
    )


async def _fatura(sessao, invoice_id) -> Invoice:
    sessao.expire_all()
    return (
        await sessao.execute(select(Invoice).where(Invoice.id == uuid.UUID(str(invoice_id))))
    ).scalar_one()


async def _documentos(sessao, invoice_id) -> list[FiscalDocument]:
    sessao.expire_all()
    consulta = select(FiscalDocument).where(FiscalDocument.invoice_id == uuid.UUID(str(invoice_id)))
    return list((await sessao.execute(consulta)).scalars())


async def _eventos(sessao, invoice_id) -> list[InvoiceEvent]:
    consulta = (
        select(InvoiceEvent)
        .where(InvoiceEvent.invoice_id == uuid.UUID(str(invoice_id)))
        .order_by(InvoiceEvent.created_at, InvoiceEvent.id)
    )
    return list((await sessao.execute(consulta)).scalars())


def _dps_enviadas(sefin: SefinMockAdapter) -> list[bytes]:
    return [dps for nome, dps in sefin.chamadas if nome == "emitir"]


async def _travada(modelo: Any, linha_id: uuid.UUID) -> bool:
    """`FOR UPDATE NOWAIT` de uma sessão à parte: a linha está travada por outra transação agora?"""
    async with obter_sessionmaker()() as sessao:
        try:
            await sessao.execute(
                select(modelo.id).where(modelo.id == linha_id).with_for_update(nowait=True)
            )
        except DBAPIError:
            return True
        finally:
            await sessao.rollback()
    return False


class TestFluxoCompleto:
    async def test_substitui_e_a_sefin_cancela_a_substituida(
        self, cliente, sessao_db, tenant, sefin
    ) -> None:
        original = await _original(cliente, tenant)
        chave_antiga = (await _documentos(sessao_db, original))[0].chave

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert corpo["status"] == StatusFatura.AUTORIZADA.value
        assert corpo["invoice_id"] != original
        assert corpo["chave"] != chave_antiga
        assert corpo["ja_existia"] is False

        # A DPS enviada carrega `subst`, a competência da antiga, e é válida no XSD 1.02.
        dps = _dps_enviadas(sefin)[-1]
        assert versao_do_xml(dps) is VersaoLeiaute.V1_02
        assert _erros(_schema(VersaoLeiaute.V1_02, "DPS"), dps) == []
        inf = etree.fromstring(dps).find(f"{N}infDPS")
        assert inf.findtext(f"{N}subst/{N}chSubstda") == chave_antiga
        assert inf.findtext(f"{N}subst/{N}cMotivo") == "99"
        assert inf.findtext(f"{N}subst/{N}xMotivo") == MOTIVO
        anterior = etree.fromstring(_dps_enviadas(sefin)[0]).find(f"{N}infDPS")
        assert inf.findtext(f"{N}dCompet") == anterior.findtext(f"{N}dCompet")
        # O motor não envia o 105102: quem o registra é a SEFIN.
        assert not [nome for nome, _ in sefin.chamadas if nome == "registrar_evento"]

        antiga = await _fatura(sessao_db, original)
        assert antiga.status is StatusFatura.CANCELADA
        competencia = antiga.competencia
        assert (await _documentos(sessao_db, original))[0].cancelado_em is not None
        evento = (await _eventos(sessao_db, original))[-1]
        assert evento.tipo == "substituicao"
        assert evento.resposta == {"confirmado_por": "evento 105102"}
        assert evento.requisicao == {
            "chave": chave_antiga,
            "chave_substituta": corpo["chave"],
            "substituta_invoice_id": corpo["invoice_id"],
        }
        prova = etree.fromstring(evento.xml_evento.encode())
        assert prova.findtext(f".//{N}e105102/{N}chSubstituta") == corpo["chave"]
        assert prova.findtext(f".//{N}e105102/{N}cMotivo") == "99"

        nova = await _fatura(sessao_db, corpo["invoice_id"])
        assert nova.competencia == competencia
        trilha = [e.tipo for e in await _eventos(sessao_db, nova.id)]
        assert trilha == ["envio_iniciado", "autorizada"]

    async def test_as_duas_pontas_na_consulta_e_os_webhooks(
        self, cliente, sessao_db, tenant, sefin
    ) -> None:
        original = await _original(cliente, tenant)
        corpo = (await _substituir(cliente, tenant, original)).json()
        chave_antiga = (await _documentos(sessao_db, original))[0].chave

        antiga = (await cliente.get(f"/v1/emissoes/{original}", headers=cabecalho(tenant))).json()
        nova = (
            await cliente.get(f"/v1/emissoes/{corpo['invoice_id']}", headers=cabecalho(tenant))
        ).json()

        assert antiga["status"] == StatusFatura.CANCELADA.value
        assert antiga["substituicao"] == {
            "substitui_invoice_id": None,
            "substitui_chave": None,
            "substituida_por_invoice_id": corpo["invoice_id"],
            "substituida_por_chave": corpo["chave"],
            "situacao": "substituida",
        }
        assert nova["substituicao"] == {
            "substitui_invoice_id": original,
            "substitui_chave": chave_antiga,
            "substituida_por_invoice_id": None,
            "substituida_por_chave": None,
            "situacao": "substituida",
        }
        entregas = {
            e.tipo_evento: e.payload
            for e in (await sessao_db.execute(select(WebhookDelivery))).scalars()
            if e.payload.get("invoice_id") != original or e.tipo_evento != "nfse.autorizada"
        }
        assert entregas["nfse.autorizada"]["substitui"] == {
            "invoice_id": original,
            "chave": chave_antiga,
        }
        assert entregas["nfse.substituida"] == {
            "invoice_id": original,
            "chave": chave_antiga,
            "chave_substituta": corpo["chave"],
            "substituta_invoice_id": corpo["invoice_id"],
        }

    async def test_danfse_da_substituta_traz_a_chave_substituida(
        self, cliente, sessao_db, tenant, sefin
    ) -> None:
        original = await _original(cliente, tenant)
        corpo = (await _substituir(cliente, tenant, original)).json()
        chave_antiga = (await _documentos(sessao_db, original))[0].chave

        pdf = await cliente.get(
            f"/v1/emissoes/{corpo['invoice_id']}/danfse", headers=cabecalho(tenant)
        )

        assert pdf.status_code == 200
        assert pdf.headers["content-type"] == "application/pdf"
        xml = (await _documentos(sessao_db, corpo["invoice_id"]))[0].xml_autorizado
        assert f"NFS-e Subst.: {chave_antiga}" in parse_danfse(xml).informacoes_complementares
        assert _marcas(pdf.content) == set()
        antiga = await cliente.get(f"/v1/emissoes/{original}/danfse", headers=cabecalho(tenant))
        assert _marcas(antiga.content) == {"SUBSTITUÍDA"}
        # O motivo da troca vai em `subst/xMotivo`; a descrição do serviço continua a da DPS enviada.
        descricoes = [no.text for no in etree.fromstring(xml.encode()).iter(f"{N}xDescServ")]
        enviada = etree.fromstring(_dps_enviadas(sefin)[-1]).findtext(f".//{N}xDescServ")
        assert set(descricoes) == {enviada} and enviada != MOTIVO

    async def test_consulta_de_quem_nao_participa_de_substituicao(
        self, cliente, sessao_db, tenant, sefin
    ) -> None:
        original = await _original(cliente, tenant)

        corpo = (await cliente.get(f"/v1/emissoes/{original}", headers=cabecalho(tenant))).json()

        assert corpo["substituicao"] is None


class TestIdempotencia:
    async def test_reenvio_identico_devolve_a_substituta_sem_nova_dps(
        self, cliente, tenant, sefin
    ) -> None:
        original = await _original(cliente, tenant)
        primeira = await _substituir(cliente, tenant, original)
        enviadas = len(_dps_enviadas(sefin))

        segunda = await _substituir(cliente, tenant, original)

        assert segunda.status_code == 200, segunda.text
        assert segunda.json()["ja_existia"] is True
        assert segunda.json()["invoice_id"] == primeira.json()["invoice_id"]
        assert len(_dps_enviadas(sefin)) == enviadas

    async def test_reenvio_de_substituicao_recusada_traz_a_data_da_recusa(
        self, cliente, tenant, sefin, monkeypatch
    ) -> None:
        original = await _original(cliente, tenant)

        def recusar(dps_assinada):
            raise ErroSefin(TipoErroFiscal.REJEICAO, "a SEFIN recusou", [MensagemSefin("E1", "x")])

        monkeypatch.setattr(sefin, "emitir", recusar)
        primeira = await _substituir(cliente, tenant, original)
        assert primeira.status_code == 502, primeira.text

        segunda = await _substituir(cliente, tenant, original)

        assert (segunda.status_code, segunda.json()["status"]) == (200, "rejected"), segunda.text
        consulta = await cliente.get(
            f"/v1/emissoes/{segunda.json()['invoice_id']}", headers=cabecalho(tenant)
        )
        assert segunda.json()["recusada_em"] == consulta.json()["recusada_em"] is not None

    @pytest.mark.parametrize("mudanca", [{"valor": "11.00"}, {"codigo_cancelamento": "05"}])
    async def test_mesma_chave_com_outro_corpo_e_409(self, cliente, tenant, sefin, mudanca) -> None:
        original = await _original(cliente, tenant)
        await _substituir(cliente, tenant, original)

        resposta = await _substituir(cliente, tenant, original, **mudanca)

        assert resposta.status_code == 409
        assert "Idempotency-Key" in resposta.text

    async def test_mesma_chave_em_outra_fatura_e_409(self, cliente, tenant, sefin) -> None:
        primeira = await _original(cliente, tenant, "original-0001")
        segunda = await _original(cliente, tenant, "original-0002")
        await _substituir(cliente, tenant, primeira)

        resposta = await _substituir(cliente, tenant, segunda)

        assert resposta.status_code == 409

    async def test_substituida_nao_e_substituida_de_novo(self, cliente, tenant, sefin) -> None:
        original = await _original(cliente, tenant)
        await _substituir(cliente, tenant, original)

        resposta = await _substituir(cliente, tenant, original, chave="subst-0002-bbbb")

        assert resposta.status_code == 409
        assert "E0046" in resposta.text


class TestRecusaLocal:
    async def test_motivo_99_sem_descricao(self, cliente, tenant, sefin) -> None:
        original = await _original(cliente, tenant)
        enviadas = len(_dps_enviadas(sefin))

        resposta = await _substituir(cliente, tenant, original, motivo=None)

        assert resposta.status_code == 422
        assert "E0078" in resposta.text
        assert len(_dps_enviadas(sefin)) == enviadas

    async def test_codigo_abrasf_nao_vale_para_a_nota_nacional(
        self, cliente, tenant, sefin
    ) -> None:
        original = await _original(cliente, tenant)

        resposta = await _substituir(cliente, tenant, original, codigo_cancelamento="1")

        assert resposta.status_code == 422
        assert "01, 02, 03, 04, 05 ou 99" in resposta.text

    @pytest.mark.parametrize("codigo", ["06", "00", "100"])
    async def test_codigo_fora_do_contrato(self, cliente, tenant, sefin, codigo) -> None:
        original = await _original(cliente, tenant)

        resposta = await _substituir(cliente, tenant, original, codigo_cancelamento=codigo)

        assert resposta.status_code == 422

    async def test_outra_competencia(self, cliente, tenant, sefin) -> None:
        original = await _original(cliente, tenant)

        resposta = await _substituir(cliente, tenant, original, competencia="2020-01")

        assert resposta.status_code == 422
        assert "competência" in resposta.text

    async def test_emissao_inexistente_ou_de_outro_tenant(self, cliente, tenant, sefin) -> None:
        original = await _original(cliente, tenant)
        outro = await criar_tenant(cliente, "outro-tenant-subst")

        alheia = await _substituir(cliente, outro, original)
        inexistente = await _substituir(cliente, tenant, uuid.uuid4())

        assert alheia.status_code == 404
        assert inexistente.status_code == 404

    async def test_nota_nao_autorizada(self, cliente, sessao_db, tenant, sefin) -> None:
        original = await _original(cliente, tenant)
        await sessao_db.execute(
            update(Invoice)
            .where(Invoice.id == uuid.UUID(original))
            .values(status=StatusFatura.REJEITADA)
        )
        await sessao_db.commit()

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 409
        assert "rejected" in resposta.text

    async def test_fatura_sem_nfse(self, cliente, sessao_db, tenant, sefin) -> None:
        original = await _original(cliente, tenant)
        await sessao_db.execute(
            delete(FiscalDocument).where(FiscalDocument.invoice_id == uuid.UUID(original))
        )
        await sessao_db.commit()

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 409
        assert "não tem NFS-e" in resposta.text

    async def test_nota_municipal_nao_vai_pela_dps_nacional(
        self, cliente, sessao_db, tenant, sefin
    ) -> None:
        original = await _original(cliente, tenant)
        await sessao_db.execute(
            update(FiscalDocument)
            .where(FiscalDocument.invoice_id == uuid.UUID(original))
            .values(resposta_bruta={"rota": ROTA_ABRASF})
        )
        await sessao_db.commit()

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 409
        assert "SubstituirNfse" in resposta.text

    async def test_confirmacao_registrada_impede(self, cliente, sessao_db, tenant, sefin) -> None:
        original = await _original(cliente, tenant)
        fatura = await _fatura(sessao_db, original)
        sessao_db.add(
            InvoiceEvent(tenant_id=fatura.tenant_id, invoice_id=fatura.id, tipo="evento_202201")
        )
        await sessao_db.commit()

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 409
        assert "E0070" in resposta.text

    async def test_rota_municipal_do_contribuinte(self, cliente, sessao_db, tenant, sefin) -> None:
        original = await _original(cliente, tenant)
        await sessao_db.execute(
            update(TenantFiscalConfig)
            .where(TenantFiscalConfig.tenant_id == uuid.UUID(tenant["id"]))
            .values(aderente_emissor_nacional=False, aderente_confirmado_em=datetime.now(UTC))
        )
        await sessao_db.commit()

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 422
        assert "Pendência" in resposta.text

    async def test_sem_certificado(self, cliente, sessao_db, tenant, sefin, monkeypatch) -> None:
        original = await _original(cliente, tenant)

        async def nenhum(*_a, **_k):
            return None

        monkeypatch.setattr("app.nfse.substituicao.certificados.ativo", nenhum)

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 422
        assert "certificado" in resposta.text

    async def test_falha_de_assinatura_nao_grava_nada(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        from app.nfse.signer import ErroAssinatura

        original = await _original(cliente, tenant)

        def falha(*_a, **_k):
            raise ErroAssinatura("certificado sem chave privada")

        monkeypatch.setattr(substituicao, "assinar_dps", falha)

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 422
        assert len((await sessao_db.execute(select(Invoice))).scalars().all()) == 1

    async def test_cindop_fora_do_catalogo(self, cliente, sessao_db, tenant, sefin) -> None:
        original = await _original(cliente, tenant)
        await sessao_db.execute(
            update(TenantFiscalConfig)
            .where(TenantFiscalConfig.tenant_id == uuid.UUID(tenant["id"]))
            .values(extra={"c_ind_op": "999999", "c_nbs": "101011100", "c_class_trib": "000001"})
        )
        await sessao_db.commit()

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "NFSE_CINDOP_INVALIDO"

    async def test_ptottribsn_fora_do_xsd_recusa_antes_do_certificado(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        """A substituta da ME/EPP confere `p_tot_trib_sn` (`TSDec2V2`) como a emissão: antes do certificado."""
        await configurar(cliente, tenant, simples_nacional=True)
        original = await _original(cliente, tenant)
        await sessao_db.execute(
            update(TenantFiscalConfig)
            .where(TenantFiscalConfig.tenant_id == uuid.UUID(tenant["id"]))
            .values(extra={"p_tot_trib_sn": "150"})
        )
        await sessao_db.commit()

        async def sem_certificado(*_a, **_k):
            raise AssertionError("o percentual é conferido antes de abrir o certificado")

        monkeypatch.setattr(substituicao.certificados, "ativo", sem_certificado)

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 422
        assert "p_tot_trib_sn" in resposta.text
        assert "150" not in resposta.text

    async def test_procuracao_ausente(self, cliente, sessao_db, tenant, sefin) -> None:
        original = await _original(cliente, tenant)
        await sessao_db.execute(
            update(TenantFiscalConfig)
            .where(TenantFiscalConfig.tenant_id == uuid.UUID(tenant["id"]))
            .values(cnpj_prestador="64339333000122")
        )
        await sessao_db.commit()

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 409
        assert resposta.headers["X-Codigo-Erro"] == "REPRESENTACAO_BLOQUEADA"

    async def test_outro_prestador_e0042(self, cliente, sessao_db, tenant, sefin) -> None:
        original = await _original(cliente, tenant)
        documento = (await _documentos(sessao_db, original))[0]
        cnpj = etree.fromstring(documento.xml_autorizado.encode()).findtext(
            f".//{N}infDPS/{N}prest/{N}CNPJ"
        )
        documento.xml_autorizado = documento.xml_autorizado.replace(
            f"<prest><CNPJ>{cnpj}</CNPJ>", "<prest><CNPJ>64339333000122</CNPJ>"
        )
        await sessao_db.commit()

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 422
        assert "E0042" in resposta.text

    async def test_nota_sem_dps_legivel(self, cliente, sessao_db, tenant, sefin) -> None:
        original = await _original(cliente, tenant)
        await sessao_db.execute(
            update(FiscalDocument)
            .where(FiscalDocument.invoice_id == uuid.UUID(original))
            .values(xml_autorizado="<quebrado", xml_assinado="")
        )
        await sessao_db.commit()

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 409
        assert "DPS legível" in resposta.text

    async def test_procuracao_vigente_mas_outro_prestador_e0042(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original = await _original(cliente, tenant)
        await sessao_db.execute(
            update(TenantFiscalConfig)
            .where(TenantFiscalConfig.tenant_id == uuid.UUID(tenant["id"]))
            .values(cnpj_prestador="64339333000122")
        )
        await sessao_db.commit()

        async def permite(*_a, **_k):
            return SimpleNamespace(permite=True)

        monkeypatch.setattr(substituicao, "_decidir_procuracao", permite)

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 422
        assert "E0042" in resposta.text

    async def test_nfse_sem_a_dps_dentro_usa_a_dps_assinada(
        self, cliente, sessao_db, tenant, sefin
    ) -> None:
        original = await _original(cliente, tenant)
        await sessao_db.execute(
            update(FiscalDocument)
            .where(FiscalDocument.invoice_id == uuid.UUID(original))
            .values(xml_autorizado=f'<NFSe xmlns="{NS_NFSE}"><infNFSe/></NFSe>')
        )
        await sessao_db.commit()

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 201, resposta.text

    async def test_sem_a_nfse_vale_a_dps_assinada(self, cliente, sessao_db, tenant, sefin) -> None:
        original = await _original(cliente, tenant)
        await sessao_db.execute(
            update(FiscalDocument)
            .where(FiscalDocument.invoice_id == uuid.UUID(original))
            .values(xml_autorizado=None)
        )
        await sessao_db.commit()

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 201, resposta.text


class TestClienteReal:
    async def test_sem_duble_o_cliente_da_sefin_e_aberto_com_o_certificado_e_fechado(
        self, cliente, app_teste, tenant, sefin, monkeypatch
    ) -> None:
        original = await _original(cliente, tenant)
        abertos: list[tuple[Any, ...]] = []

        class ClienteSefin:
            def __init__(self, ambiente, certificado, **opcoes) -> None:
                abertos.append((ambiente, certificado.cnpj, opcoes["versao_leiaute"]))
                self.fechado = False

            def __getattr__(self, nome: str):
                return getattr(sefin, nome)

            def fechar(self) -> None:
                abertos.append(("fechado",))

        monkeypatch.setattr(factory, "SefinNacionalClient", ClienteSefin)
        app_teste.dependency_overrides[get_settings] = lambda: Settings(
            environment="test", nfse_adapter="sefin"
        )

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 201, resposta.text
        assert abertos[0][0] is AmbienteFiscal.HOMOLOGACAO
        assert abertos[0][2] is VersaoLeiaute.V1_02
        assert abertos[-1] == ("fechado",)


class TestPrazo:
    async def test_mais_de_dois_anos_e0050(self, cliente, tenant, sefin, monkeypatch) -> None:
        original = await _original(cliente, tenant)
        emitida = datetime.now(FUSO_BR)
        monkeypatch.setattr(substituicao, "_agora", lambda: emitida + timedelta(days=732))

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 409
        assert "E0050" in resposta.text

    async def test_enquadramento_no_simples_nao_tem_prazo(
        self, cliente, tenant, sefin, monkeypatch
    ) -> None:
        original = await _original(cliente, tenant)
        monkeypatch.setattr(substituicao, "_agora", lambda: datetime(2028, 11, 27, tzinfo=FUSO_BR))

        resposta = await _substituir(
            cliente, tenant, original, codigo_cancelamento="02", motivo=None
        )

        assert resposta.status_code == 201, resposta.text

    async def test_dhproc_ilegivel_conta_da_gravacao(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        """`dhProc` legível dá 732 dias (E0050); ilegível, vale `emitido_em`, cinco dias depois: 727 dias."""
        original = await _original(cliente, tenant)
        emitida = datetime.now(FUSO_BR)
        monkeypatch.setattr(substituicao, "_agora", lambda: emitida + timedelta(days=732))
        documento = (await _documentos(sessao_db, original))[0]
        documento.emitido_em = emitida + timedelta(days=5)
        await sessao_db.commit()
        legivel = await _substituir(cliente, tenant, original, chave="subst-legivel-0001")
        assert legivel.status_code == 409, legivel.text
        assert "E0050" in legivel.text

        documento = (await _documentos(sessao_db, original))[0]
        documento.xml_autorizado, trocas = re.subn(
            "<dhProc>[^<]+</dhProc>", "<dhProc>ontem</dhProc>", documento.xml_autorizado
        )
        assert trocas == 1
        await sessao_db.commit()
        documento = (await _documentos(sessao_db, original))[0]
        assert "<dhProc>ontem</dhProc>" in documento.xml_autorizado

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 201, resposta.text


class TestCamposQueNaoMudam:
    async def test_nao_optante_nao_muda_o_codigo_do_servico_e0059(
        self, cliente, sessao_db, tenant, sefin
    ) -> None:
        original = await _original(cliente, tenant)
        await sessao_db.execute(
            update(TenantFiscalConfig)
            .where(TenantFiscalConfig.tenant_id == uuid.UUID(tenant["id"]))
            .values(codigo_tributacao_nacional="010702")
        )
        await sessao_db.commit()

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 422
        assert "E0059" in resposta.text
        assert "cTribNac" in resposta.text

    @pytest.mark.parametrize(
        ("mudanca", "campo"),
        [({"valor": "12.00"}, "vServ"), ({"tomador_documento": "11144477735"}, "tomador")],
    )
    async def test_simples_nao_muda_valor_nem_tomador_e0063(
        self, cliente, sessao_db, tenant, sefin, mudanca, campo
    ) -> None:
        await configurar(cliente, tenant, simples_nacional=True)
        original = await _original(
            cliente, tenant, tomador_documento="64339333000122", tomador_nome="Cliente PJ"
        )

        resposta = await _substituir(
            cliente,
            tenant,
            original,
            **{"tomador_documento": "64339333000122", "tomador_nome": "Cliente PJ", **mudanca},
        )

        assert resposta.status_code == 422
        assert "E0063" in resposta.text
        assert campo in resposta.text

    async def test_simples_com_o_mesmo_valor_e_tomador_substitui(
        self, cliente, sessao_db, tenant, sefin
    ) -> None:
        await configurar(cliente, tenant, simples_nacional=True)
        original = await _original(
            cliente, tenant, tomador_documento="64339333000122", tomador_nome="Cliente PJ"
        )

        resposta = await _substituir(
            cliente,
            tenant,
            original,
            tomador_documento="64.339.333/0001-22",
            tomador_nome="Cliente PJ",
            descricao="Descricao corrigida",
        )

        assert resposta.status_code == 201, resposta.text


class TestQuedaDeRede:
    @pytest.mark.parametrize(
        "erro",
        [
            ErroSefin(TipoErroFiscal.AMBIGUO, "a conexão caiu antes da resposta"),
            ErroSefin(TipoErroFiscal.INDISPONIVEL, "gateway", http_status=503),
            ErroSefin(TipoErroFiscal.RESPOSTA_INVALIDA, "sem o XML"),
        ],
        ids=["queda", "503", "sem-xml"],
    )
    async def test_desfecho_ambiguo_sem_nota_deixa_a_substituida_autorizada(
        self, erro, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original = await _original(cliente, tenant)
        emitir_real = sefin.emitir

        def processa_e_cai(dps: bytes):
            emitir_real(dps)  # a SEFIN gerou a substituta e cancelou a antiga...
            raise erro

        consultar_real = sefin.consultar_dps
        monkeypatch.setattr(sefin, "emitir", processa_e_cai)
        monkeypatch.setattr(sefin, "consultar_dps", lambda _id: None)  # ...e a consulta não achou

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 502, resposta.text
        assert "pode_ter_sido_processada=True" in resposta.text
        nova = (
            await sessao_db.execute(select(Invoice).where(Invoice.id != uuid.UUID(original)))
        ).scalar_one()
        assert nova.status is StatusFatura.PROCESSANDO
        nova_id = nova.id
        trilha = await _eventos(sessao_db, nova_id)
        assert [e.tipo for e in trilha] == ["envio_iniciado", "timeout_ambiguo"]
        assert trilha[1].requisicao["substitui"]["invoice_id"] == original
        # Nunca cancelada sem substituta.
        assert (await _fatura(sessao_db, original)).status is StatusFatura.AUTORIZADA
        assert (await cliente.get(f"/v1/emissoes/{original}", headers=cabecalho(tenant))).json()[
            "substituicao"
        ]["situacao"] == "aguardando_autorizador"

        # Nem segunda substituta enquanto a primeira não tem desfecho.
        enviadas = len(_dps_enviadas(sefin))
        outra = await _substituir(cliente, tenant, original, chave="subst-0002-bbbb")
        assert outra.status_code == 409
        assert "sem desfecho" in outra.text
        assert len(_dps_enviadas(sefin)) == enviadas

        # A reconciliação acha a DPS e fecha a troca: substituta autorizada, substituída cancelada.
        monkeypatch.setattr(sefin, "consultar_dps", consultar_real)
        reconciliada = await cliente.post(
            f"/v1/emissoes/{nova_id}/reconciliar", headers=cabecalho(tenant)
        )
        assert reconciliada.status_code == 200, reconciliada.text
        assert reconciliada.json()["status"] == StatusFatura.AUTORIZADA.value
        assert reconciliada.json()["substituicao"]["situacao"] == "substituida"
        assert (await _fatura(sessao_db, original)).status is StatusFatura.CANCELADA
        assert [e.tipo for e in await _eventos(sessao_db, original)][-1] == "substituicao"

    async def test_desfecho_ambiguo_recuperado_na_mesma_chamada(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original = await _original(cliente, tenant)
        emitir_real = sefin.emitir

        def processa_e_cai(dps: bytes):
            emitir_real(dps)
            raise ErroSefin(TipoErroFiscal.AMBIGUO, "a conexão caiu antes da resposta")

        monkeypatch.setattr(sefin, "emitir", processa_e_cai)

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 201, resposta.text
        assert (await _fatura(sessao_db, original)).status is StatusFatura.CANCELADA

    async def test_queda_do_processo_no_meio_do_envio(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original = await _original(cliente, tenant)
        emitir_real = sefin.emitir

        def processa_e_morre(dps: bytes):
            emitir_real(dps)
            raise QuedaDoProcesso

        monkeypatch.setattr(sefin, "emitir", processa_e_morre)

        with pytest.raises(BaseException) as queda:
            await _substituir(cliente, tenant, original)
        assert _tem_queda(queda.value)

        # O que foi gravado antes da rede sobreviveu: a substituta PROCESSANDO, a antiga intacta.
        nova = (
            await sessao_db.execute(select(Invoice).where(Invoice.id != uuid.UUID(original)))
        ).scalar_one()
        assert nova.status is StatusFatura.PROCESSANDO
        nova_id = nova.id
        assert (await _fatura(sessao_db, original)).status is StatusFatura.AUTORIZADA

        monkeypatch.setattr(sefin, "emitir", emitir_real)
        reconciliada = await cliente.post(
            f"/v1/emissoes/{nova_id}/reconciliar", headers=cabecalho(tenant)
        )
        assert reconciliada.status_code == 200, reconciliada.text
        assert (await _fatura(sessao_db, original)).status is StatusFatura.CANCELADA
        assert len(await _documentos(sessao_db, nova_id)) == 1

    async def test_recusa_da_sefin_deixa_tentar_de_novo(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original = await _original(cliente, tenant)
        recusa = ErroSefin(
            TipoErroFiscal.REJEICAO,
            "a SEFIN recusou a DPS",
            [MensagemSefin("E0050", "fora do prazo do município")],
        )
        emitir_real = sefin.emitir
        monkeypatch.setattr(sefin, "emitir", lambda _dps: (_ for _ in ()).throw(recusa))

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 502
        assert "E0050" in resposta.text
        nova = (
            await sessao_db.execute(select(Invoice).where(Invoice.id != uuid.UUID(original)))
        ).scalar_one()
        assert nova.status is StatusFatura.REJEITADA
        assert (await _fatura(sessao_db, original)).status is StatusFatura.AUTORIZADA
        assert (await cliente.get(f"/v1/emissoes/{original}", headers=cabecalho(tenant))).json()[
            "substituicao"
        ]["situacao"] == "nao_substituida"

        monkeypatch.setattr(sefin, "emitir", emitir_real)
        de_novo = await _substituir(cliente, tenant, original, chave="subst-0002-bbbb")
        assert de_novo.status_code == 201, de_novo.text


class TestProvaDaTroca:
    async def test_substituida_ja_cancelada_nao_ganha_segundo_evento(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original = await _original(cliente, tenant)
        consultar_real, emitir_real = sefin.consultar_dps, sefin.emitir
        monkeypatch.setattr(sefin, "consultar_dps", lambda _id: None)

        def processa_e_cai(dps: bytes):
            emitir_real(dps)
            raise ErroSefin(TipoErroFiscal.AMBIGUO, "a conexão caiu antes da resposta")

        monkeypatch.setattr(sefin, "emitir", processa_e_cai)
        assert (await _substituir(cliente, tenant, original)).status_code == 502
        nova_id = await _substituta_id(original)
        # Enquanto a substituta esperava, a antiga foi dada como cancelada por outro caminho.
        await sessao_db.execute(
            update(Invoice)
            .where(Invoice.id == uuid.UUID(original))
            .values(status=StatusFatura.CANCELADA)
        )
        await sessao_db.commit()
        monkeypatch.setattr(sefin, "consultar_dps", consultar_real)
        monkeypatch.setattr(sefin, "emitir", emitir_real)

        reconciliada = await cliente.post(
            f"/v1/emissoes/{nova_id}/reconciliar", headers=cabecalho(tenant)
        )

        assert reconciliada.status_code == 200, reconciliada.text
        assert reconciliada.json()["status"] == StatusFatura.AUTORIZADA.value
        tipos = [e.tipo for e in await _eventos(sessao_db, original)]
        assert "substituicao" not in tipos

    async def test_sem_o_evento_vale_a_chave_na_substituta(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original = await _original(cliente, tenant)

        def consulta_falha(*_a, **_k):
            raise ErroSefin(TipoErroFiscal.INDISPONIVEL, "ADN fora")

        monkeypatch.setattr(sefin, "consultar_evento", consulta_falha)

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 201
        evento = (await _eventos(sessao_db, original))[-1]
        assert evento.tipo == "substituicao"
        assert evento.xml_evento is None
        assert evento.resposta == {"confirmado_por": "subst/chSubstda da substituta"}

    async def test_substituta_sem_a_chave_fica_a_confirmar(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original = await _original(cliente, tenant)
        emitir_real = sefin.emitir

        def sem_subst(dps: bytes) -> RespostaEmissao:
            resposta = emitir_real(dps)
            texto = resposta.nfse_xml.decode()
            inicio, fim = texto.index("<subst>"), texto.index("</subst>") + len("</subst>")
            resposta.nfse_xml = (texto[:inicio] + texto[fim:]).encode()
            return resposta

        monkeypatch.setattr(sefin, "emitir", sem_subst)

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 201
        assert (await _fatura(sessao_db, original)).status is StatusFatura.AUTORIZADA
        assert (await _eventos(sessao_db, original))[-1].tipo == "substituicao_a_confirmar"
        consulta = await cliente.get(f"/v1/emissoes/{original}", headers=cabecalho(tenant))
        assert consulta.json()["substituicao"]["situacao"] == "a_confirmar"

    async def test_nfse_ilegivel_tambem_fica_a_confirmar(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original = await _original(cliente, tenant)
        emitir_real = sefin.emitir

        def ilegivel(dps: bytes) -> RespostaEmissao:
            resposta = emitir_real(dps)
            resposta.nfse_xml = b"<NFSe"
            return resposta

        monkeypatch.setattr(sefin, "emitir", ilegivel)

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 201
        assert (await _eventos(sessao_db, original))[-1].tipo == "substituicao_a_confirmar"

    async def test_falha_do_webhook_nao_desfaz_a_troca(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        from app.webhooks import service as webhooks

        original = await _original(cliente, tenant)
        enfileirar_real = webhooks.enfileirar
        pedidos: list[str] = []
        falhas: list[str] = []

        async def falha_na_substituida(sessao, tenant_, *, tipo_evento, **kwargs):
            pedidos.append(tipo_evento)
            if tipo_evento == "nfse.substituida":
                falhas.append(tipo_evento)
                raise RuntimeError("fila fora")
            return await enfileirar_real(sessao, tenant_, tipo_evento=tipo_evento, **kwargs)

        monkeypatch.setattr(webhooks, "enfileirar", falha_na_substituida)

        resposta = await _substituir(cliente, tenant, original)

        # O patch pegou: o serviço pediu o webhook da substituída e a falha aconteceu de fato.
        assert pedidos.count("nfse.substituida") == 1
        assert falhas == ["nfse.substituida"]
        assert resposta.status_code == 201
        assert (await _fatura(sessao_db, original)).status is StatusFatura.CANCELADA
        assert (await _eventos(sessao_db, original))[-1].tipo == "substituicao"


class TestTravaERespostaAtrasada:
    async def test_nenhuma_trava_durante_a_rede(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original = await _original(cliente, tenant)
        loop = asyncio.get_running_loop()
        achados: list[tuple[bool, bool]] = []
        emitir_real = sefin.emitir

        def sonda(dps: bytes) -> RespostaEmissao:
            nova = asyncio.run_coroutine_threadsafe(_substituta_id(original), loop).result()
            achados.append(
                (
                    asyncio.run_coroutine_threadsafe(
                        _travada(Invoice, uuid.UUID(original)), loop
                    ).result(),
                    asyncio.run_coroutine_threadsafe(_travada(Invoice, nova), loop).result(),
                )
            )
            return emitir_real(dps)

        monkeypatch.setattr(sefin, "emitir", sonda)

        resposta = await _substituir(cliente, tenant, original)

        assert resposta.status_code == 201
        assert achados == [(False, False)], "substituída ou substituta travada durante a rede"

    async def test_reconciliacao_durante_a_rede_nao_grava_segundo_documento(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original = await _original(cliente, tenant)
        emitir_real = sefin.emitir
        dentro, liberar = threading.Event(), threading.Event()

        def lenta(dps: bytes) -> RespostaEmissao:
            resposta = emitir_real(dps)
            dentro.set()
            assert liberar.wait(timeout=30)
            return resposta

        monkeypatch.setattr(sefin, "emitir", lenta)
        pedido = asyncio.create_task(_substituir(cliente, tenant, original))
        await _esperar_a_rede(dentro, pedido, liberar)

        # Com a substituição parada na rede, a reconciliação da substituta fecha a troca.
        nova = await _substituta_id(original)
        reconciliada = await cliente.post(
            f"/v1/emissoes/{nova}/reconciliar", headers=cabecalho(tenant)
        )
        assert reconciliada.status_code == 200, reconciliada.text
        liberar.set()
        resposta = await pedido

        assert resposta.status_code == 201, resposta.text
        assert resposta.json()["status"] == StatusFatura.AUTORIZADA.value
        assert len(await _documentos(sessao_db, nova)) == 1
        tipos = [e.tipo for e in await _eventos(sessao_db, original)]
        assert tipos.count("substituicao") == 1

    async def test_duas_substituicoes_simultaneas_geram_uma_substituta(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original = await _original(cliente, tenant)
        emitir_real = sefin.emitir
        dentro, liberar = threading.Event(), threading.Event()

        def lenta(dps: bytes) -> RespostaEmissao:
            dentro.set()
            assert liberar.wait(timeout=30)
            return emitir_real(dps)

        monkeypatch.setattr(sefin, "emitir", lenta)
        primeira = asyncio.create_task(_substituir(cliente, tenant, original))
        await _esperar_a_rede(dentro, primeira, liberar)

        segunda = await _substituir(cliente, tenant, original, chave="subst-0002-bbbb")
        liberar.set()

        assert segunda.status_code == 409, segunda.text
        assert (await primeira).status_code == 201
        assert len(_dps_enviadas(sefin)) == 2  # a emissão original e uma só substituta


async def _esperar_a_rede(
    dentro: threading.Event,
    tarefa: asyncio.Task[Any],
    liberar: threading.Event,
    prazo_s: float = 15.0,
) -> None:
    """Espera a requisição chegar à rede (`dentro`), com prazo: se ela terminar antes ou o prazo vencer, falha."""
    relogio = asyncio.get_running_loop().time
    limite = relogio() + prazo_s
    try:
        while not dentro.is_set():
            assert not tarefa.done(), f"a requisição terminou antes de chegar à rede: {tarefa!r}"
            assert relogio() < limite, f"a requisição não chegou à rede em {prazo_s} s"
            await asyncio.sleep(0.01)
    except AssertionError:
        liberar.set()
        raise


async def _substituta_id(original: str) -> uuid.UUID:
    async with obter_sessionmaker()() as sessao:
        return (
            await sessao.execute(
                select(Invoice.id).where(Invoice.payload["substitui_invoice_id"].astext == original)
            )
        ).scalar_one()


def _tem_queda(erro: BaseException | None, vistos: set[int] | None = None) -> bool:
    vistos = vistos if vistos is not None else set()
    if erro is None or id(erro) in vistos:
        return False
    vistos.add(id(erro))
    return (
        isinstance(erro, QuedaDoProcesso)
        or any(_tem_queda(e, vistos) for e in getattr(erro, "exceptions", ()))
        or _tem_queda(erro.__cause__, vistos)
        or _tem_queda(erro.__context__, vistos)
    )


async def _a_confirmar(cliente, sessao_db, tenant, sefin, monkeypatch) -> tuple[str, str, str]:
    """Substituta autorizada cuja NFS-e volta sem `subst/chSubstda`: a antiga fica `substituicao_a_confirmar`."""
    original = await _original(cliente, tenant)
    emitir_real = sefin.emitir

    def sem_subst(dps: bytes) -> RespostaEmissao:
        resposta = emitir_real(dps)
        texto = resposta.nfse_xml.decode()
        inicio, fim = texto.index("<subst>"), texto.index("</subst>") + len("</subst>")
        resposta.nfse_xml = (texto[:inicio] + texto[fim:]).encode()
        return resposta

    monkeypatch.setattr(sefin, "emitir", sem_subst)
    resposta = await _substituir(cliente, tenant, original)
    assert resposta.status_code == 201, resposta.text
    monkeypatch.setattr(sefin, "emitir", emitir_real)
    assert (await _eventos(sessao_db, original))[-1].tipo == "substituicao_a_confirmar"
    chave_antiga = (await _documentos(sessao_db, original))[0].chave
    return original, resposta.json()["invoice_id"], chave_antiga


class TestTrocaAConfirmar:
    async def test_troca_a_confirmar_bloqueia_outra_substituicao(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original, _, _ = await _a_confirmar(cliente, sessao_db, tenant, sefin, monkeypatch)
        enviadas = len(_dps_enviadas(sefin))

        resposta = await _substituir(cliente, tenant, original, chave="subst-0002-bbbb")

        assert resposta.status_code == 409, resposta.text
        assert "reconcilie a substituta" in resposta.text
        assert len(_dps_enviadas(sefin)) == enviadas

    async def test_dois_pedidos_simultaneos_com_a_troca_a_confirmar(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original, _, _ = await _a_confirmar(cliente, sessao_db, tenant, sefin, monkeypatch)
        enviadas = len(_dps_enviadas(sefin))

        respostas = await asyncio.gather(
            _substituir(cliente, tenant, original, chave="subst-0002-bbbb"),
            _substituir(cliente, tenant, original, chave="subst-0003-cccc"),
        )

        assert [r.status_code for r in respostas] == [409, 409]
        assert len(_dps_enviadas(sefin)) == enviadas

    async def test_reconciliacao_que_confirma_cancela_a_antiga(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original, substituta, _ = await _a_confirmar(cliente, sessao_db, tenant, sefin, monkeypatch)

        reconciliada = await cliente.post(
            f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(tenant)
        )

        assert reconciliada.status_code == 200, reconciliada.text
        assert reconciliada.json()["substituicao"]["situacao"] == "substituida"
        assert (await _fatura(sessao_db, original)).status is StatusFatura.CANCELADA
        evento = (await _eventos(sessao_db, original))[-1]
        assert evento.tipo == "substituicao"
        assert evento.resposta == {"confirmado_por": "evento 105102"}
        de_novo = await _substituir(cliente, tenant, original, chave="subst-0002-bbbb")
        assert de_novo.status_code == 409
        assert "E0046" in de_novo.text

    async def test_evento_que_nao_e_o_da_troca_nao_vira_prova(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        """A NFS-e substituta prova a troca; o evento ilegível da consulta não é gravado nem citado."""
        original, substituta, antiga = await _a_confirmar(
            cliente, sessao_db, tenant, sefin, monkeypatch
        )
        nova = (await _documentos(sessao_db, substituta))[0].chave
        xml = sefin.consultar_nfse(nova).nfse_xml.decode()
        xml = re.sub(r"(<infDPS[^>]*>)", rf"\1<subst><chSubstda>{antiga}</chSubstda></subst>", xml)
        resposta = RespostaEmissao(chave_acesso=nova, nfse_xml=xml.encode())
        monkeypatch.setattr(sefin, "consultar_nfse", lambda _c: resposta)
        monkeypatch.setattr(sefin, "consultar_evento", lambda *_a, **_k: b"<evento")

        reconciliada = await cliente.post(
            f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(tenant)
        )

        assert reconciliada.json()["substituicao"]["situacao"] == "substituida"
        evento = (await _eventos(sessao_db, original))[-1]
        assert evento.resposta == {
            "xml_recebido": "<evento",
            "confirmado_por": "subst/chSubstda da substituta (reconciliação)",
        }
        assert evento.xml_evento is None

    async def test_reconciliacao_que_nega_libera_a_antiga(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original, substituta, chave_antiga = await _a_confirmar(
            cliente, sessao_db, tenant, sefin, monkeypatch
        )
        # A SEFIN não fez a troca: a NFS-e substituta não traz a chave e a antiga não tem o 105102.
        sefin._substituidas.discard(chave_antiga)
        sefin._eventos.pop((chave_antiga, "105102", 1))

        reconciliada = await cliente.post(
            f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(tenant)
        )

        assert reconciliada.status_code == 200, reconciliada.text
        assert (await _fatura(sessao_db, original)).status is StatusFatura.AUTORIZADA
        assert (await _eventos(sessao_db, original))[-1].tipo == "substituicao_nao_ocorreu"
        consulta = await cliente.get(f"/v1/emissoes/{original}", headers=cabecalho(tenant))
        assert consulta.json()["substituicao"]["situacao"] == "nao_substituida"
        # A primeira substituta segue como nota autorizada independente: a SEFIN a devolveu sem `subst/chSubstda`.
        assert (await _fatura(sessao_db, substituta)).status is StatusFatura.AUTORIZADA
        (documento_da_primeira,) = await _documentos(sessao_db, substituta)
        assert "chSubstda" not in documento_da_primeira.xml_autorizado
        assert not [
            e for e in await _eventos(sessao_db, substituta) if e.tipo.startswith("substituicao")
        ]
        negada = (await _eventos(sessao_db, original))[-1]
        assert negada.requisicao["substituta_invoice_id"] == substituta
        liberada = await _substituir(cliente, tenant, original, chave="subst-0002-bbbb")
        assert liberada.status_code == 201, liberada.text
        assert (await _fatura(sessao_db, original)).status is StatusFatura.CANCELADA
        # Só a segunda substituta tomou o lugar da original: duas notas não reivindicam a mesma troca.
        segunda = liberada.json()["invoice_id"]
        assert segunda != substituta
        trocas = [
            e.requisicao["substituta_invoice_id"]
            for e in await _eventos(sessao_db, original)
            if e.tipo == "substituicao"
        ]
        assert trocas == [segunda]
        assert (await _fatura(sessao_db, substituta)).status is StatusFatura.AUTORIZADA

    async def test_reconciliacao_inconclusiva_mantem_o_bloqueio(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original, substituta, _ = await _a_confirmar(cliente, sessao_db, tenant, sefin, monkeypatch)

        def fora(*_a, **_k):
            raise ErroSefin(TipoErroFiscal.INDISPONIVEL, "ADN fora")

        monkeypatch.setattr(sefin, "consultar_evento", fora)

        reconciliada = await cliente.post(
            f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(tenant)
        )

        assert reconciliada.status_code == 200
        assert reconciliada.json()["substituicao"]["situacao"] == "a_confirmar"
        assert (await _fatura(sessao_db, original)).status is StatusFatura.AUTORIZADA
        bloqueada = await _substituir(cliente, tenant, original, chave="subst-0002-bbbb")
        assert bloqueada.status_code == 409

    async def test_resposta_atrasada_da_confirmacao_nao_grava_de_novo(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original, substituta, _ = await _a_confirmar(cliente, sessao_db, tenant, sefin, monkeypatch)
        consultar_real = sefin.consultar_evento
        dentro, liberar = threading.Event(), threading.Event()

        def lenta(*args, **kwargs):
            dentro.set()
            assert liberar.wait(timeout=30)
            return consultar_real(*args, **kwargs)

        monkeypatch.setattr(sefin, "consultar_evento", lenta)
        primeira = asyncio.create_task(
            cliente.post(f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(tenant))
        )
        await _esperar_a_rede(dentro, primeira, liberar)
        monkeypatch.setattr(sefin, "consultar_evento", consultar_real)
        segunda = await cliente.post(
            f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(tenant)
        )
        liberar.set()

        assert segunda.status_code == 200
        assert (await primeira).status_code == 200
        tipos = [e.tipo for e in await _eventos(sessao_db, original)]
        assert tipos.count("substituicao") == 1

    async def test_substituta_ja_resolvida_nao_reconcilia(
        self, cliente, sessao_db, tenant, sefin
    ) -> None:
        original = await _original(cliente, tenant)
        substituta = (await _substituir(cliente, tenant, original)).json()["invoice_id"]

        resposta = await cliente.post(
            f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(tenant)
        )

        assert resposta.status_code == 409

    async def test_negacao_atrasada_nao_grava_de_novo(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original, substituta, chave_antiga = await _a_confirmar(
            cliente, sessao_db, tenant, sefin, monkeypatch
        )
        sefin._substituidas.discard(chave_antiga)
        sefin._eventos.pop((chave_antiga, "105102", 1))
        dentro, liberar = threading.Event(), threading.Event()

        def lenta(*_a, **_k):
            dentro.set()
            assert liberar.wait(timeout=30)

        monkeypatch.setattr(sefin, "consultar_evento", lenta)
        primeira = asyncio.create_task(
            cliente.post(f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(tenant))
        )
        await _esperar_a_rede(dentro, primeira, liberar)
        monkeypatch.setattr(sefin, "consultar_evento", lambda *_a, **_k: None)
        segunda = await cliente.post(
            f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(tenant)
        )
        liberar.set()

        assert segunda.status_code == 200
        assert (await primeira).status_code == 200
        tipos = [e.tipo for e in await _eventos(sessao_db, original)]
        assert tipos.count("substituicao_nao_ocorreu") == 1

    async def test_confirmacao_com_o_cliente_real_fecha_a_conexao(
        self, cliente, app_teste, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original, substituta, _ = await _a_confirmar(cliente, sessao_db, tenant, sefin, monkeypatch)
        abertos: list[str] = []

        class ClienteSefin:
            def __init__(self, ambiente, certificado, **_opcoes) -> None:
                abertos.append("aberto")

            def __getattr__(self, nome: str):
                return getattr(sefin, nome)

            def fechar(self) -> None:
                abertos.append("fechado")

        monkeypatch.setattr(factory, "SefinNacionalClient", ClienteSefin)
        app_teste.dependency_overrides[get_settings] = lambda: Settings(
            environment="test", nfse_adapter="sefin"
        )

        reconciliada = await cliente.post(
            f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(tenant)
        )

        assert reconciliada.status_code == 200, reconciliada.text
        assert abertos == ["aberto", "fechado"]
        assert (await _fatura(sessao_db, original)).status is StatusFatura.CANCELADA


class TestNegativaSoComProva:
    """Só NFS-e válida da substituta sem `subst` **e** consulta de eventos sem o 105102 liberam a antiga."""

    async def _negacao_sem_prova(
        self, cliente, sessao_db, tenant, sefin, monkeypatch, *, nfse, evento
    ):
        original, substituta, chave_antiga = await _a_confirmar(
            cliente, sessao_db, tenant, sefin, monkeypatch
        )
        sefin._substituidas.discard(chave_antiga)
        sefin._eventos.pop((chave_antiga, "105102", 1))
        if nfse is not None:
            chave_substituta = (await _documentos(sessao_db, substituta))[0].chave
            real = sefin.consultar_nfse(chave_substituta)
            xml = nfse(real.nfse_xml.decode(), chave_substituta)
            monkeypatch.setattr(
                sefin,
                "consultar_nfse",
                lambda _c: RespostaEmissao(chave_acesso=chave_substituta, nfse_xml=xml),
            )
        if evento is not None:
            monkeypatch.setattr(sefin, "consultar_evento", lambda *_a, **_k: evento)

        reconciliada = await cliente.post(
            f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(tenant)
        )

        assert reconciliada.status_code == 200, reconciliada.text
        assert reconciliada.json()["substituicao"]["situacao"] == "a_confirmar"
        assert (await _eventos(sessao_db, original))[-1].tipo == "substituicao_a_confirmar"
        bloqueada = await _substituir(cliente, tenant, original, chave="subst-0009-zzzz")
        assert bloqueada.status_code == 409

    @pytest.mark.parametrize(
        "nfse",
        [
            pytest.param(lambda _xml, _c: b"<NFSe", id="xml-ilegivel"),
            pytest.param(lambda _xml, _c: b"", id="vazio"),
            pytest.param(lambda xml, c: xml.replace(c, "9" * 50).encode(), id="outra-chave"),
            pytest.param(
                lambda xml, _c: xml[: xml.index("<DPS ")].encode() + b"</infNFSe></NFSe>",
                id="sem-a-dps",
            ),
        ],
    )
    async def test_nfse_que_nao_prova_nada_nao_libera(
        self, cliente, sessao_db, tenant, sefin, monkeypatch, nfse
    ) -> None:
        await self._negacao_sem_prova(
            cliente, sessao_db, tenant, sefin, monkeypatch, nfse=nfse, evento=None
        )

    @pytest.mark.parametrize(
        "evento",
        [
            pytest.param(b"<evento", id="ilegivel"),
            pytest.param(
                b'<evento xmlns="http://www.sped.fazenda.gov.br/nfse"><infEvento/></evento>',
                id="sem-o-105102",
            ),
        ],
    )
    async def test_evento_que_nao_prova_nada_nao_libera(
        self, cliente, sessao_db, tenant, sefin, monkeypatch, evento
    ) -> None:
        await self._negacao_sem_prova(
            cliente, sessao_db, tenant, sefin, monkeypatch, nfse=None, evento=evento
        )

    async def test_troca_confirmada_fecha_o_vinculo(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original, substituta, _ = await _a_confirmar(cliente, sessao_db, tenant, sefin, monkeypatch)
        primeira = await cliente.post(
            f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(tenant)
        )
        assert primeira.status_code == 200
        consultas = len(sefin.chamadas)

        segunda = await cliente.post(
            f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(tenant)
        )

        assert segunda.status_code == 409
        assert len(sefin.chamadas) == consultas, (
            "reconciliar a troca já confirmada perguntou à SEFIN de novo"
        )
        tipos = [e.tipo for e in await _eventos(sessao_db, original)]
        assert tipos.count("substituicao") == 1

    async def test_antiga_ja_cancelada_tambem_fecha_o_vinculo(
        self, cliente, sessao_db, tenant, sefin, monkeypatch
    ) -> None:
        original, substituta, _ = await _a_confirmar(cliente, sessao_db, tenant, sefin, monkeypatch)
        await sessao_db.execute(
            update(Invoice)
            .where(Invoice.id == uuid.UUID(original))
            .values(status=StatusFatura.CANCELADA)
        )
        await sessao_db.commit()

        primeira = await cliente.post(
            f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(tenant)
        )
        segunda = await cliente.post(
            f"/v1/emissoes/{substituta}/reconciliar", headers=cabecalho(tenant)
        )

        assert primeira.status_code == 200, primeira.text
        assert primeira.json()["substituicao"]["situacao"] == "substituida"
        assert segunda.status_code == 409
        tipos = [e.tipo for e in await _eventos(sessao_db, original)]
        assert tipos.count("substituicao") == 1


class TestVinculoComDuasTentativas:
    """A tentativa A recusada pela SEFIN e a B que vale depois: cada fatura mostra a sua tentativa pelo GET.

    Os eventos da original são de uma substituta só (`substituta_invoice_id`); sem o filtro, A diria "substituida".
    """

    async def _a_recusada(self, cliente, tenant, sefin, monkeypatch) -> tuple[str, str]:
        original = await _original(cliente, tenant)
        recusa = ErroSefin(
            TipoErroFiscal.REJEICAO,
            "a SEFIN recusou a DPS",
            [MensagemSefin("E0050", "fora do prazo do município")],
        )
        emitir_real = sefin.emitir
        monkeypatch.setattr(sefin, "emitir", lambda _dps: (_ for _ in ()).throw(recusa))
        recusada = await _substituir(cliente, tenant, original)
        assert recusada.status_code == 502, recusada.text
        monkeypatch.setattr(sefin, "emitir", emitir_real)
        return original, str(await _substituta_id(original))

    async def _situacoes(self, cliente, tenant, *ids: str) -> list[dict[str, Any]]:
        return [
            (await cliente.get(f"/v1/emissoes/{i}", headers=cabecalho(tenant))).json()[
                "substituicao"
            ]
            for i in ids
        ]

    async def test_a_recusada_e_b_confirmada(self, cliente, sessao_db, tenant, sefin, monkeypatch):
        original, a = await self._a_recusada(cliente, tenant, sefin, monkeypatch)
        b = await _substituir(cliente, tenant, original, chave="subst-0002-bbbb")
        assert b.status_code == 201, b.text
        b = b.json()["invoice_id"]

        vinculo_a, vinculo_b, vinculo_original = await self._situacoes(
            cliente, tenant, a, b, original
        )

        assert (vinculo_a["substitui_invoice_id"], vinculo_a["situacao"]) == (
            original,
            "nao_substituida",
        )
        assert (vinculo_b["substitui_invoice_id"], vinculo_b["situacao"]) == (
            original,
            "substituida",
        )
        assert (vinculo_original["substituida_por_invoice_id"], vinculo_original["situacao"]) == (
            b,
            "substituida",
        )

    async def test_a_recusada_e_b_a_confirmar(self, cliente, sessao_db, tenant, sefin, monkeypatch):
        original, a = await self._a_recusada(cliente, tenant, sefin, monkeypatch)
        emitir_real = sefin.emitir

        def sem_subst(dps: bytes) -> RespostaEmissao:
            resposta = emitir_real(dps)
            texto = resposta.nfse_xml.decode()
            inicio, fim = texto.index("<subst>"), texto.index("</subst>") + len("</subst>")
            resposta.nfse_xml = (texto[:inicio] + texto[fim:]).encode()
            return resposta

        monkeypatch.setattr(sefin, "emitir", sem_subst)
        b = await _substituir(cliente, tenant, original, chave="subst-0002-bbbb")
        assert b.status_code == 201, b.text
        b = b.json()["invoice_id"]

        vinculo_a, vinculo_b, vinculo_original = await self._situacoes(
            cliente, tenant, a, b, original
        )

        assert vinculo_a["situacao"] == "nao_substituida"
        assert vinculo_b["situacao"] == "a_confirmar"
        assert (vinculo_original["substituida_por_invoice_id"], vinculo_original["situacao"]) == (
            b,
            "a_confirmar",
        )


class TestEsperaDaRede:
    async def test_requisicao_que_termina_antes_de_chegar_a_rede_falha_na_hora(self) -> None:
        async def termina() -> str:
            return "409"

        tarefa = asyncio.create_task(termina())
        dentro, liberar = threading.Event(), threading.Event()
        with pytest.raises(AssertionError, match="terminou antes de chegar à rede"):
            await _esperar_a_rede(dentro, tarefa, liberar)
        assert liberar.is_set()

    async def test_requisicao_que_nao_chega_a_rede_no_prazo_falha(self) -> None:
        tarefa = asyncio.create_task(asyncio.sleep(30))
        dentro, liberar = threading.Event(), threading.Event()
        try:
            with pytest.raises(AssertionError, match=r"não chegou à rede em 0\.05 s"):
                await _esperar_a_rede(dentro, tarefa, liberar, prazo_s=0.05)
        finally:
            tarefa.cancel()
        assert liberar.is_set()

    async def test_requisicao_que_chega_a_rede_segue_sem_liberar(self) -> None:
        tarefa = asyncio.create_task(asyncio.sleep(30))
        dentro, liberar = threading.Event(), threading.Event()
        asyncio.get_running_loop().call_later(0.03, dentro.set)
        try:
            await _esperar_a_rede(dentro, tarefa, liberar)
        finally:
            tarefa.cancel()
        assert not liberar.is_set()
