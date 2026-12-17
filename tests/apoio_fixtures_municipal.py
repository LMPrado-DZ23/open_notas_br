"""Fixtures da rota municipal ABRASF 2.04 compartilhadas pelos testes de substituição e de consultas.

Importar as fixtures num módulo de teste as registra nele (`from tests.apoio_fixtures_municipal import ...`).
O transporte é o dublê `TransporteMunicipal`; nenhuma prefeitura é chamada.
"""

from __future__ import annotations

import pytest
from app.api.v1 import emissoes
from app.nfse.abrasf204.soap import Operacao
from app.nfse.adapter import SefinMockAdapter

from tests.apoio_abrasf204 import (
    CNPJ_PRESTADOR,
    envelope_soap,
    lista_servicos,
    retorno_substituicao,
)
from tests.apoio_emissao_municipal import (
    TransporteMunicipal,
    configurar_municipal,
    consulta_lote,
    consulta_sem_nota,
    criar_tenant,
    enviar_certificado,
    gerar_ok,
    lote_sincrono_ok,
    recepcao_ok,
    registrar_municipio,
)
from tests.test_fase2_certificado import SENHA, gerar_pfx


@pytest.fixture
def transporte(app_teste):
    duble = TransporteMunicipal(
        GerarNfse=gerar_ok(),
        RecepcionarLoteRps=recepcao_ok(),
        RecepcionarLoteRpsSincrono=lote_sincrono_ok(1, 2),
        ConsultarLoteRps=consulta_lote(2),
        ConsultarNfsePorRps=consulta_sem_nota(),
        SubstituirNfse=envelope_soap(Operacao.SUBSTITUIR_NFSE, retorno_substituicao()),
        ConsultarNfseServicoPrestado=envelope_soap(
            Operacao.CONSULTAR_NFSE_SERVICO_PRESTADO,
            lista_servicos("ConsultarNfseServicoPrestadoResposta", 1),
        ),
        ConsultarNfseServicoTomado=envelope_soap(
            Operacao.CONSULTAR_NFSE_SERVICO_TOMADO,
            # Na consulta de tomadas o consulente (o tenant) é o tomador de cada nota.
            lista_servicos("ConsultarNfseServicoTomadoResposta", 1).replace(
                "<Cpf>12345678909</Cpf>", f"<Cnpj>{CNPJ_PRESTADOR}</Cnpj>"
            ),
        ),
        ConsultarNfsePorFaixa=envelope_soap(
            Operacao.CONSULTAR_NFSE_POR_FAIXA, lista_servicos("ConsultarNfseFaixaResposta", 1)
        ),
    )
    app_teste.dependency_overrides[emissoes.obter_transporte_municipal] = lambda: duble
    yield duble
    app_teste.dependency_overrides.pop(emissoes.obter_transporte_municipal, None)


@pytest.fixture
def sem_nacional(monkeypatch):
    """A rota municipal não pode cair no dublê nacional (`NFSE_ADAPTER=mock` no ambiente de teste)."""

    def proibido(self, *_args, **_kwargs):
        raise AssertionError("a rota municipal chamou o emissor nacional")

    for metodo in ("emitir", "consultar_dps", "consultar_nfse", "registrar_evento"):
        monkeypatch.setattr(SefinMockAdapter, metodo, proibido)


@pytest.fixture
async def prestador(cliente, sessao_db, sem_nacional):
    tenant = await criar_tenant(cliente)
    await configurar_municipal(cliente, sessao_db, tenant)
    await enviar_certificado(cliente, tenant, gerar_pfx(), SENHA)
    await registrar_municipio(sessao_db)
    return tenant
