"""Testes de apuração e guias.

O ponto que mais importa: apuração soma **apenas documento autorizado**. Nota
rejeitada ou em erro não gera obrigação — se somasse, o contribuinte pagaria
tributo sobre nota que não existe.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

import pytest
from app.assessment import service as apuracao_service
from app.assessment.providers import (
    DadosApuracao,
    ErroDeGuia,
    ProvedorDas,
    ProvedorManDna,
    obter_provedor,
)
from app.core.config import Settings, get_settings
from app.db.models.enums import AmbienteFiscal, StatusFatura
from sqlalchemy import select

from tests.test_fase2_certificado import SENHA, gerar_pfx

COMPETENCIA = "2026-11"


@pytest.fixture
async def tenant(cliente) -> dict[str, Any]:
    resposta = await cliente.post(
        "/v1/tenants", json={"slug": "emissor-apuracao", "nome": "Apuração LTDA"}
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


def cabecalho(tenant: dict[str, Any]) -> dict[str, str]:
    return {"X-API-Key": tenant["api_key"]}


@pytest.fixture
def adapter_mock(app_teste):
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    yield
    app_teste.dependency_overrides.clear()


async def preparar(cliente, tenant: dict[str, Any]) -> None:
    """Configura fiscal e envia certificado para permitir emitir."""
    await cliente.put(
        "/v1/me/config-fiscal",
        json={
            "municipio_ibge": "3550308",
            "uf": "SP",
            "ambiente": "homologacao",
            "codigo_tributacao_nacional": "010701",
            "serie_dps": "1",
            "aliquota_iss": 0.05,
        },
        headers=cabecalho(tenant),
    )
    resposta = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1"},
        headers=cabecalho(tenant),
    )
    assert resposta.status_code == 201, resposta.text


async def emitir(cliente, tenant: dict[str, Any], chave: str, valor: str) -> dict[str, Any]:
    resposta = await cliente.post(
        "/v1/emissoes",
        json={
            "idempotency_key": chave,
            "valor": valor,
            "descricao": "Serviço prestado",
            "competencia": COMPETENCIA,
        },
        headers=cabecalho(tenant),
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


class TestConsolidacao:
    async def test_soma_documentos_autorizados(self, cliente, tenant, adapter_mock) -> None:
        await preparar(cliente, tenant)
        await emitir(cliente, tenant, "apuracao-ap-1", "100.00")
        await emitir(cliente, tenant, "apuracao-ap-2", "50.00")

        resposta = await cliente.post(
            "/v1/apuracoes",
            json={"competencia": COMPETENCIA},
            headers=cabecalho(tenant),
        )
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()

        assert corpo["quantidade_documentos"] == 2
        assert corpo["total_servicos"] == "150.00"
        # ISS 5% sobre 150
        assert corpo["total_iss"] == "7.50"
        assert corpo["status"] == "closed"
        # 2026 tem alíquota de referência (CBS 0,90% + IBS 0,10%), arredondada por fatura:
        # base 95,00 -> 0,86 + 0,10; base 47,50 -> 0,43 + 0,05. Total 1,44.
        assert corpo["total_tributos"] == "1.44"
        assert corpo["pendencias"] == []

    async def test_nao_soma_fatura_rejeitada(
        self, cliente, tenant, adapter_mock, sessao_db
    ) -> None:
        await preparar(cliente, tenant)
        await emitir(cliente, tenant, "apuracao-ap-ok", "100.00")

        # Simula uma fatura que falhou: não pode entrar na apuração.
        from app.db.models.invoice import Invoice

        resultado = await sessao_db.execute(
            select(Invoice).where(Invoice.idempotency_key == "apuracao-ap-ok")
        )
        fatura = resultado.scalar_one()
        rejeitada = Invoice(
            tenant_id=fatura.tenant_id,
            idempotency_key="ap-rejeitada",
            status=StatusFatura.REJEITADA,
            valor_servico="999.00",
            descricao_servico="não autorizada",
            competencia=COMPETENCIA,
        )
        sessao_db.add(rejeitada)
        await sessao_db.commit()

        resposta = await cliente.post(
            "/v1/apuracoes",
            json={"competencia": COMPETENCIA},
            headers=cabecalho(tenant),
        )
        corpo = resposta.json()
        assert corpo["quantidade_documentos"] == 1
        assert corpo["total_servicos"] == "100.00"

    async def test_reconsolidar_atualiza_e_nao_duplica(self, cliente, tenant, adapter_mock) -> None:
        await preparar(cliente, tenant)
        await emitir(cliente, tenant, "ap-unica", "100.00")

        primeira = await cliente.post(
            "/v1/apuracoes", json={"competencia": COMPETENCIA}, headers=cabecalho(tenant)
        )
        segunda = await cliente.post(
            "/v1/apuracoes", json={"competencia": COMPETENCIA}, headers=cabecalho(tenant)
        )

        assert primeira.json()["id"] == segunda.json()["id"]

        listagem = await cliente.get("/v1/apuracoes", headers=cabecalho(tenant))
        assert len(listagem.json()) == 1

    async def test_reconsolidar_com_guia_emitida_da_409(
        self, cliente, tenant, adapter_mock, sessao_db
    ) -> None:
        """D22: reconsolidar com guia viva deixaria a guia sem lastro. O dono decidiu recusar."""
        from app.assessment import service
        from app.assessment.service import ApuracaoComGuia
        from app.db.models.ops import TaxAssessment
        from sqlalchemy import update

        await preparar(cliente, tenant)
        await emitir(cliente, tenant, "ap-guia-0001", "100.00")
        primeira = await cliente.post(
            "/v1/apuracoes", json={"competencia": COMPETENCIA}, headers=cabecalho(tenant)
        )
        assert primeira.status_code == 200, primeira.text
        apuracao_id = primeira.json()["id"]

        await sessao_db.execute(
            update(TaxAssessment)
            .where(TaxAssessment.id == uuid.UUID(apuracao_id))
            .values(guia_numero="000123456789")
        )
        await sessao_db.commit()

        with pytest.raises(ApuracaoComGuia):
            await service.consolidar(
                sessao_db,
                uuid.UUID(tenant["id"]),
                COMPETENCIA,
                ambiente=AmbienteFiscal.HOMOLOGACAO,
            )
        await sessao_db.rollback()

    async def test_rota_traduz_apuracao_com_guia_em_409(self, cliente, tenant, monkeypatch) -> None:
        from app.api.v1 import apuracoes as rota
        from app.assessment.service import ApuracaoComGuia

        async def recusa(*_a, **_k):
            raise ApuracaoComGuia("a apuração já tem guia emitida (000123)")

        monkeypatch.setattr(rota.service, "consolidar", recusa)

        resposta = await cliente.post(
            "/v1/apuracoes", json={"competencia": COMPETENCIA}, headers=cabecalho(tenant)
        )
        assert resposta.status_code == 409, resposta.text

    async def test_competencia_invalida_da_422(self, cliente, tenant) -> None:
        resposta = await cliente.post(
            "/v1/apuracoes", json={"competencia": "2026-13"}, headers=cabecalho(tenant)
        )
        assert resposta.status_code == 422

    async def test_competencia_vazia_nao_quebra(self, cliente, tenant) -> None:
        resposta = await cliente.post(
            "/v1/apuracoes", json={"competencia": "2026-05"}, headers=cabecalho(tenant)
        )
        assert resposta.status_code == 200
        assert resposta.json()["quantidade_documentos"] == 0
        assert resposta.json()["total_servicos"] == "0.00"


class TestGuia:
    async def test_guia_man(self, cliente, tenant, adapter_mock) -> None:
        await preparar(cliente, tenant)
        await emitir(cliente, tenant, "apuracao-guia-1", "200.00")
        criada = await cliente.post(
            "/v1/apuracoes",
            json={"competencia": COMPETENCIA, "provedor": "man"},
            headers=cabecalho(tenant),
        )
        apuracao_id = criada.json()["id"]

        guia = await cliente.post(f"/v1/apuracoes/{apuracao_id}/guia", headers=cabecalho(tenant))
        assert guia.status_code == 200, guia.text
        corpo = guia.json()
        assert corpo["provedor"] == "man"
        assert corpo["numero"].startswith("DNA")
        assert corpo["valor"] == "10.00"
        assert corpo["linha_digitavel"]

        detalhe = await cliente.get(f"/v1/apuracoes/{apuracao_id}", headers=cabecalho(tenant))
        assert detalhe.json()["guia_numero"] == corpo["numero"]

    async def test_guia_das(self, cliente, tenant, adapter_mock) -> None:
        await preparar(cliente, tenant)
        await emitir(cliente, tenant, "apuracao-guia-das", "100.00")
        criada = await cliente.post(
            "/v1/apuracoes",
            json={"competencia": COMPETENCIA, "provedor": "das"},
            headers=cabecalho(tenant),
        )
        guia = await cliente.post(
            f"/v1/apuracoes/{criada.json()['id']}/guia", headers=cabecalho(tenant)
        )
        assert guia.status_code == 200
        assert guia.json()["numero"].startswith("DAS")

    async def test_guia_municipal_se_recusa(self, cliente, tenant, adapter_mock) -> None:
        await preparar(cliente, tenant)
        await emitir(cliente, tenant, "apuracao-guia-mun", "100.00")
        criada = await cliente.post(
            "/v1/apuracoes",
            json={"competencia": COMPETENCIA, "provedor": "municipal"},
            headers=cabecalho(tenant),
        )
        resposta = await cliente.post(
            f"/v1/apuracoes/{criada.json()['id']}/guia", headers=cabecalho(tenant)
        )
        assert resposta.status_code == 422
        assert "município" in resposta.json()["detail"].lower()

        detalhe = await cliente.get(
            f"/v1/apuracoes/{criada.json()['id']}", headers=cabecalho(tenant)
        )
        assert detalhe.json()["status"] == "failed"


class TestApuracaoPendente:
    """Competência sem alíquota de referência de IBS/CBS (hoje, 2027): pendência, não fechamento."""

    async def _consolidar_2027(self, cliente, tenant, provedor: str) -> dict[str, Any]:
        await preparar(cliente, tenant)
        resposta = await cliente.post(
            "/v1/emissoes",
            json={
                "idempotency_key": f"apuracao-2027-{provedor}",
                "valor": "1000.00",
                "descricao": "Serviço prestado",
                "competencia": "2027-01",
            },
            headers=cabecalho(tenant),
        )
        assert resposta.status_code == 201, resposta.text
        consolidada = await cliente.post(
            "/v1/apuracoes",
            json={"competencia": "2027-01", "provedor": provedor},
            headers=cabecalho(tenant),
        )
        assert consolidada.status_code == 200, consolidada.text
        return consolidada.json()

    async def test_consolida_como_pendente_sem_total_de_tributos(
        self, cliente, tenant, adapter_mock
    ) -> None:
        corpo = await self._consolidar_2027(cliente, tenant, "man")

        assert corpo["status"] == "pending"
        assert corpo["total_tributos"] is None
        assert corpo["total_iss"] == "50.00"
        assert corpo["quantidade_documentos"] == 1
        [pendencia] = corpo["pendencias"]
        assert pendencia["codigo"] == "ALIQUOTA_REFERENCIA_AUSENTE"
        assert "2027" in pendencia["detalhe"]
        uuid.UUID(pendencia["fatura_id"])

        listagem = await cliente.get("/v1/apuracoes", headers=cabecalho(tenant))
        [item] = listagem.json()
        assert (item["status"], item["total_tributos"]) == ("pending", None)
        assert item["pendencias"] == corpo["pendencias"]

        detalhe = await cliente.get(f"/v1/apuracoes/{corpo['id']}", headers=cabecalho(tenant))
        assert detalhe.json()["payload"]["pendencias"] == corpo["pendencias"]

    @pytest.mark.parametrize("provedor", ["man", "das", "municipal"])
    async def test_guia_de_apuracao_pendente_e_recusada(
        self, cliente, tenant, adapter_mock, provedor: str
    ) -> None:
        from app.core.catalogo_erros import CATALOGO, CodigoErro

        corpo = await self._consolidar_2027(cliente, tenant, provedor)

        resposta = await cliente.post(
            f"/v1/apuracoes/{corpo['id']}/guia", headers=cabecalho(tenant)
        )

        assert resposta.status_code == 409, resposta.text
        assert resposta.headers["content-type"].startswith("application/problem+json")
        erro = resposta.json()
        assert erro["codigo"] == "APURACAO_PENDENTE"
        assert erro["retryable"] is False
        assert erro["proxima_acao"] == CATALOGO[CodigoErro.APURACAO_PENDENTE].proxima_acao
        assert erro["pendencias"] == corpo["pendencias"]

        depois = await cliente.get(f"/v1/apuracoes/{corpo['id']}", headers=cabecalho(tenant))
        assert depois.json()["status"] == "pending", "recusa não pode virar FALHOU nem ABERTA"
        assert depois.json()["guia_numero"] is None
        assert depois.json()["linha_digitavel"] is None

    @pytest.mark.parametrize("com_fatura_boa", [False, True])
    async def test_base_negativa_fica_pendente_e_recusa_guia(
        self, cliente, tenant, adapter_mock, sessao_db, com_fatura_boa: bool
    ) -> None:
        """Desconto acima do valor: o motor real devolve `valido=False` e zero, sem exceção."""
        from app.db.models.invoice import Invoice
        from sqlalchemy import update

        await preparar(cliente, tenant)
        await emitir(cliente, tenant, "apuracao-base-negativa", "100.00")
        if com_fatura_boa:
            await emitir(cliente, tenant, "apuracao-base-boa", "100.00")
        await sessao_db.execute(
            update(Invoice)
            .where(Invoice.idempotency_key == "apuracao-base-negativa")
            .values(valor_desconto=Decimal("130.00"))
        )
        await sessao_db.commit()

        consolidada = await cliente.post(
            "/v1/apuracoes",
            json={"competencia": COMPETENCIA, "provedor": "das"},
            headers=cabecalho(tenant),
        )
        assert consolidada.status_code == 200, consolidada.text
        corpo = consolidada.json()
        assert (corpo["status"], corpo["total_tributos"]) == ("pending", None)
        # ISS indeterminado: nulo, nunca a soma com o ISS negativo (-1,50) nem só o da fatura boa (5,00).
        assert corpo["total_iss"] is None
        [pendencia] = corpo["pendencias"]
        assert pendencia["codigo"] == "CALCULO_TRIBUTARIO_INVALIDO"
        assert pendencia["detalhe"].startswith("BASE-NEGATIVA:")

        guia = await cliente.post(f"/v1/apuracoes/{corpo['id']}/guia", headers=cabecalho(tenant))
        assert guia.status_code == 409, guia.text
        assert guia.json()["codigo"] == "APURACAO_PENDENTE"

    async def test_erro_generico_de_calculo_em_2026_tambem_fica_pendente(
        self, cliente, tenant, adapter_mock, monkeypatch
    ) -> None:
        """Fatura boa + fatura com erro de cálculo que não é falta de referência: nada de total."""
        from app.tax import rtc

        await preparar(cliente, tenant)
        await emitir(cliente, tenant, "apuracao-erro-boa", "100.00")
        await emitir(cliente, tenant, "apuracao-erro-ruim", "250.00")

        def calcular(base, *, ano_fato_gerador):
            if base.valor_servico == Decimal("250.00"):
                raise rtc.ErroCalculoTributario("alíquota de IBS fora da faixa 0..1: 1.5")
            return rtc.calcular_ibscbs(base, ano_fato_gerador=ano_fato_gerador)

        monkeypatch.setattr(apuracao_service, "calcular_ibscbs", calcular)

        consolidada = await cliente.post(
            "/v1/apuracoes",
            json={"competencia": COMPETENCIA, "provedor": "das"},
            headers=cabecalho(tenant),
        )
        assert consolidada.status_code == 200, consolidada.text
        corpo = consolidada.json()
        assert (corpo["status"], corpo["total_tributos"]) == ("pending", None)
        [pendencia] = corpo["pendencias"]
        assert pendencia["codigo"] == "CALCULO_TRIBUTARIO_INVALIDO"
        assert "fora da faixa" in pendencia["detalhe"]

        guia = await cliente.post(f"/v1/apuracoes/{corpo['id']}/guia", headers=cabecalho(tenant))
        assert guia.status_code == 409, guia.text
        assert guia.json()["codigo"] == "APURACAO_PENDENTE"
        assert guia.json()["pendencias"] == corpo["pendencias"]


class TestProvedores:
    def test_man_exige_iss_positivo(self) -> None:
        dados = DadosApuracao(
            tenant_id="t",
            competencia=COMPETENCIA,
            total_servicos=__import__("decimal").Decimal("100"),
            total_iss=__import__("decimal").Decimal("0"),
            total_tributos=__import__("decimal").Decimal("1"),
            quantidade_documentos=1,
        )
        with pytest.raises(ErroDeGuia, match="ISS"):
            ProvedorManDna().gerar(dados)

    def test_das_exige_tributo_positivo(self) -> None:
        from decimal import Decimal

        dados = DadosApuracao(
            tenant_id="t",
            competencia=COMPETENCIA,
            total_servicos=Decimal("100"),
            total_iss=Decimal("5"),
            total_tributos=Decimal("0"),
            quantidade_documentos=1,
        )
        with pytest.raises(ErroDeGuia, match="tributos"):
            ProvedorDas().gerar(dados)

    def test_determinismo_da_guia(self) -> None:
        from decimal import Decimal

        dados = DadosApuracao(
            tenant_id="11111111-1111-1111-1111-111111111111",
            competencia=COMPETENCIA,
            total_servicos=Decimal("100"),
            total_iss=Decimal("5"),
            total_tributos=Decimal("1"),
            quantidade_documentos=1,
        )
        primeira = ProvedorManDna().gerar(dados)
        segunda = ProvedorManDna().gerar(dados)
        assert primeira.numero == segunda.numero
        assert primeira.linha_digitavel == segunda.linha_digitavel

    def test_provedor_desconhecido(self) -> None:
        with pytest.raises(Exception, match="não existe provedor"):
            obter_provedor("inexistente")  # type: ignore[arg-type]


class TestIsolamento:
    async def test_apuracao_de_outro_tenant_invisivel(self, cliente, tenant, adapter_mock) -> None:
        await preparar(cliente, tenant)
        await emitir(cliente, tenant, "apuracao-iso-1", "100.00")
        criada = await cliente.post(
            "/v1/apuracoes", json={"competencia": COMPETENCIA}, headers=cabecalho(tenant)
        )
        apuracao_id = criada.json()["id"]

        outro = await cliente.post(
            "/v1/tenants", json={"slug": "outro-apuracao", "nome": "Outro LTDA"}
        )
        consulta = await cliente.get(
            f"/v1/apuracoes/{apuracao_id}", headers=cabecalho(outro.json())
        )
        assert consulta.status_code == 404


class TestServico:
    async def test_competencia_do_mes(self) -> None:
        from datetime import date

        assert apuracao_service.competencia_de(date(2026, 3, 15)) == "2026-03"

    async def test_valida_competencia(self) -> None:
        assert apuracao_service.validar_competencia("2026-11") == "2026-11"
        with pytest.raises(apuracao_service.CompetenciaInvalida):
            apuracao_service.validar_competencia("26-11")
