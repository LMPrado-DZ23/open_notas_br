"""Emissão de NFS-e: o `c_ind_op` da configuração é conferido no catálogo do Anexo VII antes de tudo.

Antes, a emissão só conferia que o cIndOp tinha 6 dígitos (`dps.py`); código inexistente ou de uma
tabela que já deixou de valer só voltava como rejeição da SEFIN, depois de abrir o certificado,
consumir o número da DPS, montar, assinar e transmitir. Agora a recusa é local, com
`NFSE_CINDOP_INVALIDO` (422) e a `situacao` no corpo — e nada disso acontece.

Os códigos usados aqui não dependem do relógio a partir de 2026-12-07 (data de vigência da tabela nova):

- `100301` — vigente nas duas tabelas, sem fim: a emissão que já passava continua passando;
- `030103` — só existia na tabela antiga, encerrada em 2026-12-06: fora de vigência;
- `000001` — nunca existiu no catálogo (é o formato de um cClassTrib): inexistente.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from app.api.v1 import integracoes
from app.core.catalogo_erros import CATALOGO, CodigoErro, ErroDeCliente
from app.core.config import Settings, get_settings
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import TenantFiscalConfig
from app.nfse import servico as emissao_service
from app.nfse.constants import FUSO_BR
from app.nfse.resiliencia import registro_padrao
from sqlalchemy import select, update

from tests.test_emissoes_ramos import (
    EXTRA_IBS_CBS,
    AdapterFalso,
    cabecalho,
    config_servico,
    configurar,
    criar_tenant,
    emitir,
    enviar_certificado,
    fatura,
    releitura_dublada,
    sessao_do_servico,
    settings_mock,
    tenant_falso,
)
from tests.test_ramos_rotas import _fatura_pendente, _SessaoComAnterior

VIGENTE = "100301"
FORA_DE_VIGENCIA = "030103"
INEXISTENTE = "000001"


@pytest.fixture(autouse=True)
def circuito_zerado():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def pronto(cliente, app_teste):
    """Tenant com configuração fiscal, certificado e dublê da SEFIN ligado."""
    app_teste.dependency_overrides[get_settings] = lambda: Settings(
        environment="test", nfse_adapter="mock"
    )
    tenant = await criar_tenant(cliente, "emissao-cindop")
    await configurar(cliente, tenant)
    await enviar_certificado(cliente, tenant)
    yield {"tenant": tenant, "cabecalho": cabecalho(tenant)}
    app_teste.dependency_overrides.clear()


@pytest.fixture
def servico_dublado(monkeypatch):
    """Certificado, serialização e assinatura dublados; a conferência do cIndOp é a real."""
    from app.webhooks import service as webhook_service

    async def ativo(_sessao, _tenant_id):
        return SimpleNamespace(id=uuid.uuid4())

    async def abrir(_sessao, registro, **_k: Any):
        return SimpleNamespace(cnpj="11222333000181")

    async def sem_webhook(*_a: Any, **_k: Any):
        return None

    monkeypatch.setattr(emissao_service.certificados, "ativo", ativo)
    monkeypatch.setattr(emissao_service.certificados, "abrir_para_uso", abrir)
    monkeypatch.setattr(emissao_service, "dps_para_bytes", lambda entrada: b"<DPS/>")
    monkeypatch.setattr(emissao_service, "assinar_dps", lambda xml, cert: b"<DPS assinada/>")
    monkeypatch.setattr(emissao_service, "extrair_id", lambda xml: "DPS123")
    monkeypatch.setattr(webhook_service, "enfileirar", sem_webhook)
    releitura_dublada(monkeypatch)
    return monkeypatch


def _extra(c_ind_op: str) -> dict[str, str]:
    return {**EXTRA_IBS_CBS, "c_ind_op": c_ind_op}


class TestConferencia:
    def test_vigente_passa_sem_erro(self) -> None:
        emissao_service._conferir_indicador_operacao(
            config_servico(extra=_extra(VIGENTE)), date(2026, 12, 12)
        )

    def test_sem_ibscbs_nao_ha_o_que_conferir(self) -> None:
        emissao_service._conferir_indicador_operacao(config_servico(extra=None), date(2026, 12, 12))

    @pytest.mark.parametrize(
        ("c_ind_op", "quando", "situacao", "trecho"),
        [
            (INEXISTENTE, date(2026, 12, 12), "inexistente", "não existe no catálogo"),
            (
                FORA_DE_VIGENCIA,
                date(2026, 12, 7),
                "fora_de_vigencia",
                "não está em vigência em 2026-12-07",
            ),
            # A tabela nova ainda não valia no último dia da antiga.
            ("010101", date(2026, 12, 6), "fora_de_vigencia", "não está em vigência em 2026-12-06"),
        ],
    )
    def test_recusa_com_situacao_codigo_e_data(
        self, c_ind_op: str, quando: date, situacao: str, trecho: str
    ) -> None:
        with pytest.raises(emissao_service.IndicadorOperacaoRecusado, match=trecho) as erro:
            emissao_service._conferir_indicador_operacao(
                config_servico(extra=_extra(c_ind_op)), quando
            )
        assert erro.value.situacao == situacao
        assert erro.value.c_ind_op == c_ind_op
        assert erro.value.data == quando
        assert isinstance(erro.value, emissao_service.ErroDeEmissao)


class TestDataDaDps:
    def test_dps_sai_com_o_instante_conferido(self) -> None:
        """A data validada e a `dhEmi` da DPS são a mesma, mesmo que a montagem passe da meia-noite."""
        conferido = datetime(2026, 12, 6, 23, 59, 59, tzinfo=FUSO_BR)
        entrada_dps = emissao_service._montar_entrada(
            invoice=fatura(),
            config=config_servico(extra=_extra(FORA_DE_VIGENCIA)),
            numero_dps=1,
            certificado_cnpj="11222333000181",
            settings=settings_mock(),
            agora=conferido,
        )
        assert entrada_dps.dh_emi == conferido


class TestServico:
    async def test_cindop_invalido_recusa_antes_de_certificado_numero_e_assinatura(
        self, servico_dublado
    ) -> None:
        aberturas: list[Any] = []

        async def ativo(_sessao: Any, _tenant_id: Any) -> Any:
            aberturas.append("certificado")
            raise AssertionError("o certificado não pode ser lido com cIndOp inválido")

        servico_dublado.setattr(emissao_service.certificados, "ativo", ativo)
        invoice = fatura()
        sessao = sessao_do_servico(config_servico(extra=_extra(INEXISTENTE)))
        adapter = AdapterFalso()

        with pytest.raises(emissao_service.IndicadorOperacaoRecusado) as erro:
            await emissao_service.emitir(
                sessao, tenant_falso(invoice.tenant_id), invoice, adapter=adapter
            )

        assert erro.value.situacao == "inexistente"
        assert not aberturas, "nada de certificado"
        assert not adapter.emitidos, "nada transmitido"
        assert len(sessao.executadas) == 2, (
            "só documento e configuração: o número não foi reservado"
        )
        assert invoice.status is StatusFatura.PENDENTE

    async def test_cindop_vigente_emite_e_a_dps_leva_o_codigo(self, servico_dublado) -> None:
        entradas: list[Any] = []

        def serializar(entrada: Any) -> bytes:
            entradas.append(entrada)
            return b"<DPS/>"

        servico_dublado.setattr(emissao_service, "dps_para_bytes", serializar)
        invoice = fatura()

        documento = await emissao_service.emitir(
            sessao_do_servico(config_servico(extra=_extra(VIGENTE))),
            tenant_falso(invoice.tenant_id),
            invoice,
            adapter=AdapterFalso(),
        )

        assert documento.chave
        assert invoice.status is StatusFatura.AUTORIZADA
        assert entradas[0].ibscbs.c_ind_op == VIGENTE
        # A DPS sai com a data que foi conferida (dCompet = data de dhEmi).
        assert emissao_service.indicadores_operacao.buscar(
            VIGENTE, quando=entradas[0].dh_emi.date()
        )


class TestHttp:
    async def _configurar_ibscbs(self, sessao_db: Any, c_ind_op: str) -> None:
        await sessao_db.execute(update(TenantFiscalConfig).values(extra=_extra(c_ind_op)))
        await sessao_db.commit()

    @pytest.mark.parametrize(
        ("c_ind_op", "situacao"),
        [(INEXISTENTE, "inexistente"), (FORA_DE_VIGENCIA, "fora_de_vigencia")],
    )
    async def test_recusa_422_do_catalogo_sem_gastar_numero(
        self, cliente, pronto, sessao_db, c_ind_op: str, situacao: str
    ) -> None:
        await self._configurar_ibscbs(sessao_db, c_ind_op)
        antes = (
            await sessao_db.execute(select(TenantFiscalConfig.proximo_numero_dps))
        ).scalar_one()

        resposta = await emitir(cliente, pronto["tenant"], f"cindop-{situacao}")

        assert resposta.status_code == 422, resposta.text
        assert resposta.headers["content-type"].startswith("application/problem+json")
        corpo = resposta.json()
        assert corpo["codigo"] == "NFSE_CINDOP_INVALIDO"
        assert corpo["situacao"] == situacao
        assert corpo["c_ind_op"] == c_ind_op
        assert date.fromisoformat(corpo["data_referencia"])
        assert corpo["retryable"] is False
        assert corpo["proxima_acao"] == CATALOGO[CodigoErro.NFSE_CINDOP_INVALIDO].proxima_acao
        assert c_ind_op in corpo["detail"]

        sessao_db.expire_all()
        depois = (
            await sessao_db.execute(select(TenantFiscalConfig.proximo_numero_dps))
        ).scalar_one()
        assert depois == antes, "a recusa local não consome número de DPS"
        assert (await sessao_db.execute(select(FiscalDocument))).first() is None
        fatura_gravada = (await sessao_db.execute(select(Invoice))).scalar_one()
        assert fatura_gravada.status is StatusFatura.PENDENTE

    async def test_cindop_vigente_continua_emitindo(self, cliente, pronto, sessao_db) -> None:
        await self._configurar_ibscbs(sessao_db, VIGENTE)

        resposta = await emitir(cliente, pronto["tenant"], "cindop-vigente")

        assert resposta.status_code == 201, resposta.text
        documento = (await sessao_db.execute(select(FiscalDocument))).scalar_one()
        assert f"<cIndOp>{VIGENTE}</cIndOp>" in documento.xml_assinado


class TestIntegracaoDeParceiro:
    async def test_recusa_sai_com_o_codigo_do_catalogo_e_desfaz_a_transacao(
        self, monkeypatch
    ) -> None:
        tenant = tenant_falso()
        db = _SessaoComAnterior(_fatura_pendente(tenant.id, competencia="2026-12"))

        async def recusar(*_a: Any, **_k: Any) -> Any:
            raise emissao_service.IndicadorOperacaoRecusado(
                "cIndOp '000001' não existe",
                situacao="inexistente",
                c_ind_op=INEXISTENTE,
                data=date(2026, 12, 12),
            )

        monkeypatch.setattr(integracoes.emissao_service, "emitir", recusar)

        with pytest.raises(ErroDeCliente) as erro:
            await integracoes._processar(
                "dz23",
                {
                    "evento_id": "venda-cindop",
                    "valor": 150.5,
                    "descricao": "Corte + barba",
                    "competencia": "2026-12",
                    "cliente": {"nome": "Ana Silva", "documento": "11144477735"},
                },
                tenant,
                db,  # type: ignore[arg-type]
                settings_mock(),
            )

        assert erro.value.codigo is CodigoErro.NFSE_CINDOP_INVALIDO
        assert erro.value.extras == {
            "situacao": "inexistente",
            "c_ind_op": INEXISTENTE,
            "data_referencia": "2026-12-12",
        }
        assert db.rollbacks == 1 and db.commits == 0
