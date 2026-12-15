"""Produção da NFS-e é flag desligada por padrão, por tenant, documento e ambiente (E9, §11 e §14).

Pela API real (Postgres, app inteiro), com o dublê da SEFIN (`NFSE_ADAPTER=mock`) e o dublê do webservice
municipal — nada vai à rede, muito menos a ambiente oficial. O que se prova:

- tenant **sem** habilitação: `POST /v1/emissoes` em produção é recusado com
  `AMBIENTE_PRODUCAO_NAO_HABILITADO` antes de qualquer envio — sem fatura gravada, sem número consumido,
  sem certificado aberto, sem chamada ao autorizador;
- habilitação é **por documento**: `nfse-nacional` não libera a municipal, e vice-versa;
- habilitação sem o escopo `producao` na chave: `ESCOPO_INSUFICIENTE`;
- com as duas: a emissão segue (e cancelamento e evento também são barrados quando a flag é desligada);
- homologação não muda: tenant sem habilitação nenhuma emite como antes.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from app.core.config import Settings, get_settings
from app.db.models.certificado_uso import CertificadoUso
from app.db.models.invoice import Invoice
from app.db.models.tenant import Tenant, TenantFiscalConfig
from app.nfse.adapter import SefinMockAdapter
from sqlalchemy import select

from tests.apoio_emissao_municipal import (
    TransporteMunicipal,
    cancelamento_ok,
    configurar_municipal,
    consulta_sem_nota,
    gerar_ok,
    registrar_municipio,
)
from tests.test_fase2_certificado import SENHA, gerar_pfx

CHAVE_ADMIN = "admin-producao-nfse-0123456789"
MUNICIPIO = "5200258"
ESCOPOS_PRODUCAO = ["leitura", "emissao", "eventos", "producao"]
MOTIVO = "Cliente desistiu do servico antes da execucao"


@pytest.fixture
def ambiente_teste(app_teste):
    """Dublê nacional e rota de admin ligados; o transporte municipal é um dublê com fila de respostas."""
    from app.api.v1 import emissoes

    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test",
        nfse_adapter="mock",
        admin_habilitado=True,
        admin_api_key=CHAVE_ADMIN,
    )
    municipal = TransporteMunicipal(
        GerarNfse=gerar_ok(),
        ConsultarNfsePorRps=consulta_sem_nota(),
        CancelarNfse=cancelamento_ok(),
    )
    app_teste.dependency_overrides[emissoes.obter_transporte_municipal] = lambda: municipal
    yield municipal
    app_teste.dependency_overrides.clear()


@pytest.fixture
def envios_nacionais(monkeypatch) -> list[str]:
    """Registra cada chamada ao dublê da SEFIN: a recusa tem de vir antes de qualquer uma."""
    chamadas: list[str] = []
    for metodo in ("emitir", "registrar_evento"):
        original = getattr(SefinMockAdapter, metodo)

        def espiao(self, *args, _original=original, _nome=metodo, **kwargs):
            chamadas.append(_nome)
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(SefinMockAdapter, metodo, espiao)
    return chamadas


def _cab(tenant: dict[str, Any]) -> dict[str, str]:
    return {"X-API-Key": tenant["api_key"]}


async def _tenant(cliente) -> dict[str, Any]:
    criado = await cliente.post(
        "/v1/tenants", json={"slug": f"prod-{uuid.uuid4().hex[:8]}", "nome": "Prestador"}
    )
    assert criado.status_code == 201, criado.text
    tenant = criado.json()
    certificado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("a1.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=_cab(tenant),
    )
    assert certificado.status_code == 201, certificado.text
    return tenant


async def _configurar_nacional(cliente, sessao, tenant, *, ambiente: str) -> None:
    resposta = await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "municipio_ibge": MUNICIPIO,
            "uf": "GO",
            "ambiente": ambiente,
            "codigo_tributacao_nacional": "010701",
            "serie_dps": "1",
            "aliquota_iss": 0.05,
            "simples_nacional": False,
            "aderente_emissor_nacional": True,
        },
        headers=_cab(tenant),
    )
    assert resposta.status_code == 200, resposta.text
    config = await _config(sessao, tenant)
    # Em produção a rota exige o parâmetro municipal conferido (§77); é ato de operação, sem rota de API.
    config.aderente_confirmado_em = datetime.now(UTC)
    config.aderente_fonte = "https://municipio.test/parametros"
    await sessao.commit()


async def _config(sessao, tenant) -> TenantFiscalConfig:
    sessao.expire_all()
    return (
        await sessao.execute(
            select(TenantFiscalConfig).where(
                TenantFiscalConfig.tenant_id == uuid.UUID(tenant["id"])
            )
        )
    ).scalar_one()


async def _habilitar(cliente, tenant, modelos: list[str]) -> None:
    resposta = await cliente.put(
        f"/v1/admin/tenants/{tenant['id']}/producao",
        json={"modelos": modelos},
        headers={"X-Admin-Key": CHAVE_ADMIN},
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["producao_modelos"] == sorted(modelos)


async def _escopos(sessao, tenant, escopos: list[str] | None) -> None:
    linha = await sessao.get(Tenant, uuid.UUID(tenant["id"]))
    linha.api_key_escopos = escopos
    await sessao.commit()


async def _emitir(cliente, tenant, chave: str, ambiente: str = "producao"):
    return await cliente.post(
        "/v1/emissoes",
        json={"valor": "150.00", "descricao": "Suporte tecnico", "ambiente": ambiente},
        headers={**_cab(tenant), "Idempotency-Key": chave},
    )


async def _nada_consumido(sessao, tenant) -> None:
    sessao.expire_all()
    tenant_id = uuid.UUID(tenant["id"])
    assert (await _config(sessao, tenant)).proximo_numero_dps == 1
    usos = (
        await sessao.execute(
            select(CertificadoUso.operacao).where(CertificadoUso.tenant_id == tenant_id)
        )
    ).scalars()
    assert "emissao" not in list(usos)
    faturas = (await sessao.execute(select(Invoice).where(Invoice.tenant_id == tenant_id))).all()
    assert faturas == []


class TestNacional:
    async def test_sem_habilitacao_recusa_antes_de_qualquer_envio(
        self, cliente, sessao_db, ambiente_teste, envios_nacionais
    ) -> None:
        tenant = await _tenant(cliente)
        await _configurar_nacional(cliente, sessao_db, tenant, ambiente="producao")
        await _escopos(sessao_db, tenant, ESCOPOS_PRODUCAO)

        resposta = await _emitir(cliente, tenant, "prod-nac-0001")

        assert resposta.status_code == 403, resposta.text
        assert resposta.headers["content-type"].startswith("application/problem+json")
        corpo = resposta.json()
        assert corpo["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
        assert "nfse-nacional" in corpo["detail"]
        assert envios_nacionais == []
        await _nada_consumido(sessao_db, tenant)

    async def test_habilitar_a_municipal_nao_libera_a_nacional(
        self, cliente, sessao_db, ambiente_teste, envios_nacionais
    ) -> None:
        tenant = await _tenant(cliente)
        await _configurar_nacional(cliente, sessao_db, tenant, ambiente="producao")
        await _escopos(sessao_db, tenant, ESCOPOS_PRODUCAO)
        await _habilitar(cliente, tenant, ["nfse-municipal", "nfe"])

        resposta = await _emitir(cliente, tenant, "prod-nac-0002")

        assert resposta.status_code == 403, resposta.text
        assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
        assert envios_nacionais == []

    @pytest.mark.parametrize("escopos", [None, ["leitura", "emissao", "eventos"]])
    async def test_habilitado_sem_escopo_producao_na_chave(
        self, cliente, sessao_db, ambiente_teste, envios_nacionais, escopos
    ) -> None:
        tenant = await _tenant(cliente)
        await _configurar_nacional(cliente, sessao_db, tenant, ambiente="producao")
        await _habilitar(cliente, tenant, ["nfse-nacional"])
        await _escopos(sessao_db, tenant, escopos)

        resposta = await _emitir(cliente, tenant, "prod-nac-0003")

        assert resposta.status_code == 403, resposta.text
        assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        assert resposta.json()["escopo_exigido"] == "producao"
        assert envios_nacionais == []
        await _nada_consumido(sessao_db, tenant)

    async def test_habilitado_e_com_escopo_emite_e_desligar_barra_cancelamento_e_evento(
        self, cliente, sessao_db, ambiente_teste, envios_nacionais
    ) -> None:
        tenant = await _tenant(cliente)
        await _configurar_nacional(cliente, sessao_db, tenant, ambiente="producao")
        await _escopos(sessao_db, tenant, ESCOPOS_PRODUCAO)
        await _habilitar(cliente, tenant, ["nfse-nacional"])

        emitida = await _emitir(cliente, tenant, "prod-nac-0004")
        assert emitida.status_code == 201, emitida.text
        assert emitida.json()["documento"]["ambiente"] == "producao"
        assert envios_nacionais == ["emitir"]
        invoice_id = emitida.json()["invoice_id"]

        # A flag é desligada pelo operador: cancelar e registrar evento em produção também é transmitir.
        await _habilitar(cliente, tenant, [])
        cancelado = await cliente.post(
            f"/v1/emissoes/{invoice_id}/cancelamento",
            json={"c_motivo": "1", "x_motivo": MOTIVO},
            headers=_cab(tenant),
        )
        assert cancelado.status_code == 403, cancelado.text
        assert cancelado.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
        evento = await cliente.post(
            f"/v1/emissoes/{invoice_id}/eventos",
            json={"codigo": "202201", "campos": {}},
            headers=_cab(tenant),
        )
        assert evento.status_code == 403, evento.text
        assert evento.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
        assert envios_nacionais == ["emitir"]

        # Religada, o cancelamento segue.
        await _habilitar(cliente, tenant, ["nfse-nacional"])
        cancelado = await cliente.post(
            f"/v1/emissoes/{invoice_id}/cancelamento",
            json={"c_motivo": "1", "x_motivo": MOTIVO},
            headers=_cab(tenant),
        )
        assert cancelado.status_code == 200, cancelado.text
        assert envios_nacionais == ["emitir", "registrar_evento"]

    async def test_homologacao_nao_depende_de_habilitacao(
        self, cliente, sessao_db, ambiente_teste, envios_nacionais
    ) -> None:
        tenant = await _tenant(cliente)
        await _configurar_nacional(cliente, sessao_db, tenant, ambiente="homologacao")

        resposta = await _emitir(cliente, tenant, "homolog-nac-0001", ambiente="homologacao")

        assert resposta.status_code == 201, resposta.text
        assert envios_nacionais == ["emitir"]


class TestMunicipal:
    async def _prestador(self, cliente, sessao_db) -> dict[str, Any]:
        tenant = await _tenant(cliente)
        await configurar_municipal(
            cliente, sessao_db, tenant, codigo="9999961", ambiente="producao"
        )
        await registrar_municipio(sessao_db, "9999961", homologado=True)
        await _escopos(sessao_db, tenant, ESCOPOS_PRODUCAO)
        return tenant

    async def test_sem_habilitacao_recusa_antes_de_qualquer_envio(
        self, cliente, sessao_db, ambiente_teste, envios_nacionais
    ) -> None:
        tenant = await self._prestador(cliente, sessao_db)
        await _habilitar(cliente, tenant, ["nfse-nacional"])  # a outra NFS-e não conta

        resposta = await _emitir(cliente, tenant, "prod-mun-0001")

        assert resposta.status_code == 403, resposta.text
        assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
        assert "nfse-municipal" in resposta.json()["detail"]
        assert ambiente_teste.envios == []
        assert envios_nacionais == []
        await _nada_consumido(sessao_db, tenant)

    async def test_habilitado_emite_e_desligado_nao_cancela(
        self, cliente, sessao_db, ambiente_teste, envios_nacionais
    ) -> None:
        tenant = await self._prestador(cliente, sessao_db)
        await _habilitar(cliente, tenant, ["nfse-municipal"])

        resposta = await _emitir(cliente, tenant, "prod-mun-0002")
        assert resposta.status_code == 201, resposta.text
        assert ambiente_teste.operacoes() == ["GerarNfse"]

        await _habilitar(cliente, tenant, [])
        cancelado = await cliente.post(
            f"/v1/emissoes/{resposta.json()['invoice_id']}/cancelamento",
            json={"c_motivo": "1", "x_motivo": MOTIVO},
            headers=_cab(tenant),
        )
        assert cancelado.status_code == 403, cancelado.text
        assert cancelado.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
        assert ambiente_teste.operacoes() == ["GerarNfse"]
        assert envios_nacionais == []

    async def test_lote_de_rps_em_producao_sem_habilitacao_nao_sai(
        self, cliente, sessao_db, ambiente_teste, envios_nacionais
    ) -> None:
        """O lote ABRASF é emissão municipal: a mesma trava, antes do certificado e do número."""
        tenant = await self._prestador(cliente, sessao_db)
        await _habilitar(cliente, tenant, ["nfse-nacional"])

        resposta = await cliente.post(
            "/v1/nfse/lotes-rps",
            json={
                "ambiente": "producao",
                "itens": [{"valor": "150.00", "descricao": "Suporte tecnico"}],
            },
            headers={**_cab(tenant), "Idempotency-Key": "prod-lote-0001"},
        )

        assert resposta.status_code == 403, resposta.text
        assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
        assert ambiente_teste.envios == []
        await _nada_consumido(sessao_db, tenant)

    async def test_lote_de_rps_em_producao_sem_escopo_producao_nao_sai(
        self, cliente, sessao_db, ambiente_teste, envios_nacionais
    ) -> None:
        tenant = await self._prestador(cliente, sessao_db)
        await _habilitar(cliente, tenant, ["nfse-municipal"])
        await _escopos(sessao_db, tenant, ["leitura", "emissao"])

        resposta = await cliente.post(
            "/v1/nfse/lotes-rps",
            json={
                "ambiente": "producao",
                "itens": [{"valor": "150.00", "descricao": "Suporte tecnico"}],
            },
            headers={**_cab(tenant), "Idempotency-Key": "prod-lote-0002"},
        )

        assert resposta.status_code == 403, resposta.text
        assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        assert ambiente_teste.envios == []

    async def test_substituicao_em_producao_desligada_nao_sai(
        self, cliente, sessao_db, ambiente_teste, envios_nacionais
    ) -> None:
        tenant = await self._prestador(cliente, sessao_db)
        await _habilitar(cliente, tenant, ["nfse-municipal"])
        emitida = await _emitir(cliente, tenant, "prod-mun-subst")
        assert emitida.status_code == 201, emitida.text
        await _habilitar(cliente, tenant, [])

        resposta = await cliente.post(
            f"/v1/emissoes/{emitida.json()['invoice_id']}/substituicao",
            json={"valor": "180.00", "descricao": "Refeito", "codigo_cancelamento": "1"},
            headers={**_cab(tenant), "Idempotency-Key": "prod-subst-0001"},
        )

        assert resposta.status_code == 403, resposta.text
        assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
        assert ambiente_teste.operacoes() == ["GerarNfse"]
        sessao_db.expire_all()
        assert (await _config(sessao_db, tenant)).proximo_numero_dps == 2


async def test_admin_aceita_os_modelos_da_nfse_e_recusa_desconhecido(cliente, ambiente_teste):
    tenant = await _tenant(cliente)
    await _habilitar(cliente, tenant, ["nfse-municipal", "nfse-nacional", "nfe", "nfce"])
    invalido = await cliente.put(
        f"/v1/admin/tenants/{tenant['id']}/producao",
        json={"modelos": ["nfse"]},
        headers={"X-Admin-Key": CHAVE_ADMIN},
    )
    assert invalido.status_code == 422
