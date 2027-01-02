"""Sem A1 ativo, toda rota de NFS-e que assina responde `422 CERTIFICADO_AUSENTE`, com a próxima ação.

O mock não dispensa o certificado: a simulação assina e valida como o autorizador real. No `/v2` o mesmo código é conferido
em `test_contrato_v2.py`, `test_contrato_v2_nfse.py`, `test_contrato_v2_operacoes.py` e `test_vendas.py`.
"""

# ruff: noqa: F811 - as fixtures importadas voltam como nome de argumento
from __future__ import annotations

import uuid
from typing import Any

import pytest
from app.core.catalogo_erros import CodigoErro, definicao
from app.db.models.tenant import TenantCertificate
from app.nfse import servico
from app.nfse.errors import ErroSefin, TipoErroFiscal
from app.nfse.servico import CertificadoAusente
from sqlalchemy import delete

from tests.test_emissoes_ramos import cabecalho
from tests.test_nfse_substituicao_nacional import (  # noqa: F401 - fixtures
    CORPO,
    _original,
    _substituir,
    sefin,
    tenant,
)

CANCELAR = {"c_motivo": "2", "x_motivo": "Servico nao foi prestado ao tomador"}
PEDIDO = {"valor": "90.00", "descricao": "Corte", "ambiente": "homologacao"}
ATENDIMENTO = {"evento_id": "sem-a1-1", "valor": 40.0, "servico": "Corte", "descricao": "Corte"}


async def _sem_certificado(sessao_db, empresa) -> None:
    await sessao_db.execute(
        delete(TenantCertificate).where(TenantCertificate.tenant_id == uuid.UUID(empresa["id"]))
    )
    await sessao_db.commit()


def _conferir(resposta) -> dict[str, Any]:
    assert resposta.status_code == 422, resposta.text
    corpo = resposta.json()
    assert corpo["codigo"] == "CERTIFICADO_AUSENTE", corpo
    assert corpo["proxima_acao"] == definicao(CodigoErro.CERTIFICADO_AUSENTE).proxima_acao
    return corpo


@pytest.mark.parametrize(
    ("rota", "corpo"),
    [
        ("/v1/emissoes", PEDIDO),
        ("/v1/integracoes/brizu/atendimentos", ATENDIMENTO),
    ],
)
async def test_emissao_da_v1(cliente, tenant, sessao_db, sefin, rota, corpo) -> None:
    await _sem_certificado(sessao_db, tenant)

    resposta = await cliente.post(
        rota, json=corpo, headers={**cabecalho(tenant), "Idempotency-Key": "sem-a1-0001"}
    )

    _conferir(resposta)
    assert sefin.chamadas == []


async def test_cancelamento_e_substituicao(cliente, tenant, sessao_db, sefin) -> None:
    invoice_id = await _original(cliente, tenant)
    await _sem_certificado(sessao_db, tenant)
    antes = len(sefin.chamadas)

    cancelamento = await cliente.post(
        f"/v1/emissoes/{invoice_id}/cancelamento", json=CANCELAR, headers=cabecalho(tenant)
    )
    substituicao = await _substituir(cliente, tenant, invoice_id)

    _conferir(cancelamento)
    _conferir(substituicao)
    assert len(sefin.chamadas) == antes


async def test_reconciliacao_e_reenvio_do_atalho(
    cliente, tenant, sessao_db, sefin, monkeypatch
) -> None:
    """A nota ficou sem desfecho e a consulta pede o certificado (transporte real, que o mock não exercita)."""

    def cair(_dps: bytes):
        raise ErroSefin(TipoErroFiscal.AMBIGUO, "caiu")

    def sem_consulta(_id: str):
        raise ErroSefin(TipoErroFiscal.INDISPONIVEL, "fora")

    monkeypatch.setattr(sefin, "emitir", cair)
    monkeypatch.setattr(sefin, "consultar_dps", sem_consulta)
    monkeypatch.setattr("app.nfse.factory.SefinMockAdapter", lambda *_a, **_k: sefin)
    caiu = await cliente.post(
        "/v1/integracoes/brizu/atendimentos", json=ATENDIMENTO, headers=cabecalho(tenant)
    )
    assert caiu.status_code == 504, caiu.text
    invoice_id = caiu.json()["invoice_id"]

    async def sem_a1(*_a: Any, **_k: Any) -> Any:
        raise CertificadoAusente("sem A1 ativo")

    monkeypatch.setattr(servico, "reconciliar_emissao", sem_a1)
    reconciliar = await cliente.post(
        f"/v1/emissoes/{invoice_id}/reconciliar", headers=cabecalho(tenant)
    )
    reenvio = await cliente.post(
        "/v1/integracoes/brizu/atendimentos", json=ATENDIMENTO, headers=cabecalho(tenant)
    )

    corpo = _conferir(reconciliar)
    assert corpo["invoice_id"] == invoice_id and corpo["pode_ter_sido_processada"] is True
    # No atalho, dentro da reserva, a resposta é a de quem repete enquanto o envio espera.
    assert reenvio.status_code == 409 and reenvio.json()["invoice_id"] == invoice_id


def test_certificado_ausente_continua_sendo_erro_de_emissao() -> None:
    """Quem trata `ErroDeEmissao` (lote, worker) continua pegando a falta do A1."""
    from app.nfse.servico import ErroDeEmissao

    assert issubclass(CertificadoAusente, ErroDeEmissao)


async def test_reconciliacao_sem_cadastro_continua_422(cliente, tenant, sefin, monkeypatch) -> None:
    invoice_id = await _original(cliente, tenant)

    async def sem_cadastro(*_a: Any, **_k: Any) -> Any:
        raise servico.ConfiguracaoFiscalAusente("cadastre a configuração")

    monkeypatch.setattr(servico, "reconciliar_emissao", sem_cadastro)

    resposta = await cliente.post(
        f"/v1/emissoes/{invoice_id}/reconciliar", headers=cabecalho(tenant)
    )

    assert resposta.status_code == 422 and "configuração" in resposta.json()["detail"]
