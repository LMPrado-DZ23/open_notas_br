"""O lote e a substituição deixam o mesmo rastro que a emissão unitária (`POST /v1/emissoes`).

Laudo do cálculo (`calculo_audit`, mesma entrada e mesmo hash para o mesmo serviço) e métrica de emissão por
nota e desfecho (`registro.emissoes()`). Sem isto, uma nota que sai pelo lote ficaria fora da auditoria fiscal e
dos alertas de emissão.
"""

from __future__ import annotations

import uuid

import pytest
from app.core.metrics import registro
from app.db.models.tax import CalculoAudit
from app.nfse.abrasf204.driver import ErroTransporteAbrasf
from sqlalchemy import select

from tests.apoio_emissao_municipal import (
    cabecalho,
    consulta_lote,
    emitir,
    enviar_lote,
    gerar_recusado,
    lote_com_erro,
    lote_processado,
    lote_sincrono_ok,
    recepcao_recusada,
)

pytest_plugins = ["tests.apoio_fixtures_municipal"]

NACIONAL = "NACIONAL"
SERVICO = {"valor": "1500.00", "descricao": "Suporte técnico em informática"}


@pytest.fixture(autouse=True)
def metricas_limpas():
    registro.limpar()
    yield
    registro.limpar()


async def _laudos(sessao, invoice_ids) -> list[tuple[str, uuid.UUID, str | None]]:
    """(hash da entrada, tenant, trace) de cada laudo das faturas."""
    ids = [uuid.UUID(str(i)) for i in invoice_ids]
    linhas = await sessao.execute(
        select(CalculoAudit.hash_entrada, CalculoAudit.tenant_id, CalculoAudit.trace_id)
        .where(CalculoAudit.invoice_id.in_(ids))
        .execution_options(populate_existing=True)
    )
    return [tuple(linha) for linha in linhas]


class TestLaudo:
    async def test_cada_nota_do_lote_tem_o_laudo_igual_ao_da_emissao_unitaria(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        unitaria = (await emitir(cliente, prestador, "paridade-unit-1")).json()["invoice_id"]
        transporte.respostas["RecepcionarLoteRpsSincrono"] = [lote_sincrono_ok(2)]
        lote = await cliente.post(
            "/v1/nfse/lotes-rps",
            json={"sincrono": True, "itens": [SERVICO]},
            headers={**cabecalho(prestador), "Idempotency-Key": "paridade-lote-1"},
        )
        do_lote = lote.json()["itens"][0]["invoice_id"]

        (laudo_unitario,) = await _laudos(sessao_db, [unitaria])
        (laudo_lote,) = await _laudos(sessao_db, [do_lote])

        assert laudo_lote[:2] == laudo_unitario[:2]
        assert laudo_lote[2] == do_lote

    async def test_todo_item_do_lote_tem_laudo_e_a_recusa_local_nao_deixa_nenhum(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        corpo = (await enviar_lote(cliente, prestador, "paridade-lote-2", itens=3)).json()
        assert len(await _laudos(sessao_db, [i["invoice_id"] for i in corpo["itens"]])) == 3

        invalido = await cliente.post(
            "/v1/nfse/lotes-rps",
            json={
                "itens": [
                    SERVICO,
                    {**SERVICO, "tomador_documento": "123456789", "tomador_nome": "X"},
                ]
            },
            headers={**cabecalho(prestador), "Idempotency-Key": "paridade-lote-3"},
        )
        assert invalido.status_code == 422
        sessao_db.expire_all()
        assert len((await sessao_db.execute(select(CalculoAudit))).scalars().all()) == 3


class TestMetrica:
    async def test_emissao_unitaria_autorizada_e_rejeitada(
        self, cliente, prestador, transporte
    ) -> None:
        await emitir(cliente, prestador, "metrica-unit-1")
        transporte.respostas["GerarNfse"] = [gerar_recusado("E1")]
        await emitir(cliente, prestador, "metrica-unit-2")

        assert registro.emissoes() == {(NACIONAL, "autorizada"): 1, (NACIONAL, "rejeicao"): 1}

    async def test_lote_assincrono_conta_cada_nota_quando_o_desfecho_chega(
        self, cliente, prestador, transporte
    ) -> None:
        lote_id = (await enviar_lote(cliente, prestador, "metrica-lote-1")).json()["id"]
        assert registro.emissoes() == {}, "protocolo recebido ainda não é desfecho"

        transporte.respostas["ConsultarLoteRps"] = [consulta_lote(2), lote_processado(1, 2)]
        await cliente.post(f"/v1/nfse/lotes-rps/{lote_id}/consultar", headers=cabecalho(prestador))
        assert registro.emissoes() == {}
        await cliente.post(f"/v1/nfse/lotes-rps/{lote_id}/consultar", headers=cabecalho(prestador))
        assert registro.emissoes() == {(NACIONAL, "autorizada"): 2}

        await cliente.post(f"/v1/nfse/lotes-rps/{lote_id}/consultar", headers=cabecalho(prestador))
        assert registro.emissoes() == {(NACIONAL, "autorizada"): 2}, "não conta duas vezes"

    async def test_lote_rejeitado_na_consulta_na_recepcao_e_sincrono(
        self, cliente, prestador, transporte
    ) -> None:
        lote_id = (await enviar_lote(cliente, prestador, "metrica-rej-1")).json()["id"]
        transporte.respostas["ConsultarLoteRps"] = [lote_com_erro((1, "E50"))]
        await cliente.post(f"/v1/nfse/lotes-rps/{lote_id}/consultar", headers=cabecalho(prestador))
        assert registro.emissoes() == {(NACIONAL, "rejeicao"): 2}

        transporte.respostas["RecepcionarLoteRps"] = [recepcao_recusada("E10")]
        await enviar_lote(cliente, prestador, "metrica-rej-2", itens=3)
        assert registro.emissoes() == {(NACIONAL, "rejeicao"): 5}

    async def test_lote_ambiguo_e_recusa_local(self, cliente, prestador, transporte) -> None:
        transporte.respostas["RecepcionarLoteRps"] = [ErroTransporteAbrasf("caiu")]
        await enviar_lote(cliente, prestador, "metrica-amb-1")
        assert registro.emissoes() == {(NACIONAL, "ambigua"): 2}

        local = await cliente.post(
            "/v1/nfse/lotes-rps",
            json={"itens": [{**SERVICO, "tomador_documento": "123456789", "tomador_nome": "X"}]},
            headers={**cabecalho(prestador), "Idempotency-Key": "metrica-loc-1"},
        )
        assert local.status_code == 422
        assert registro.emissoes() == {(NACIONAL, "ambigua"): 2, (NACIONAL, "local"): 1}

    async def test_substituicao_conta_a_nota_nova(self, cliente, prestador, transporte) -> None:
        invoice_id = (await emitir(cliente, prestador, "metrica-sub-0")).json()["invoice_id"]
        corpo = {**SERVICO, "codigo_cancelamento": "1"}
        sub = await cliente.post(
            f"/v1/emissoes/{invoice_id}/substituicao",
            json=corpo,
            headers={**cabecalho(prestador), "Idempotency-Key": "metrica-sub-1"},
        )
        assert sub.status_code == 201
        assert registro.emissoes() == {(NACIONAL, "autorizada"): 2}
