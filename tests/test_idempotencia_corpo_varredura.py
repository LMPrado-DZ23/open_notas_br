"""Varredura das rotas com chave de idempotência: o corpo (e o tipo de documento) é conferido em todas.

A tabela completa está em `pr-idem-corpo.md`. Aqui ficam as provas das rotas que **não** conferiam e passaram a conferir
(integrações DZ23/Brizu, lote CSV, `POST /v1/emissoes` contra chave de outro tipo e a substituição contra chave de NF-e) e
o caso de cada uma que já conferia sem teste nomeado. Rotas reais, PostgreSQL real.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from app.db.models.enums import StatusFatura, TipoDocumento
from app.db.models.invoice import Invoice
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.nfse.resiliencia import registro_padrao
from sqlalchemy import func, select

from tests.test_emissoes_ramos import pronto as pronto_nfse
from tests.test_integracoes import cabecalho, pronto, tenant
from tests.test_lotes import csv_de

__all__ = ["pronto", "pronto_nfse", "tenant"]


@pytest.fixture(autouse=True)
def _circuito_zerado():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


async def _faturas() -> int:
    async with obter_sessionmaker()() as outra:
        return await outra.scalar(select(func.count()).select_from(Invoice))


async def _fatura_de_outro_tipo(sessao_db, chave: str, tipo: TipoDocumento) -> None:
    tenant_ = await sessao_db.scalar(select(Tenant))
    sessao_db.add(
        Invoice(
            tenant_id=tenant_.id,
            idempotency_key=chave,
            tipo_documento=tipo,
            valor_servico="0",
            descricao_servico="outra emissão",
        )
    )
    await sessao_db.commit()


# ------------------------------------------------------------------------------------ integrações


PARCEIROS = {
    "dz23": ("/v1/integracoes/dz23/vendas", {"valor": 50.00, "descricao": "Servico"}),
    "brizu": ("/v1/integracoes/brizu/atendimentos", {"valor": 30.00, "servico": "Corte"}),
}


@pytest.mark.parametrize("parceiro", PARCEIROS)
async def test_integracao_mesmo_evento_com_outro_conteudo_e_conflito(
    cliente, pronto, parceiro: str
) -> None:
    rota, dados = PARCEIROS[parceiro]
    payload = {"evento_id": f"{parceiro}-corpo-1", **dados}
    primeira = await cliente.post(rota, json=payload, headers=cabecalho(pronto))
    assert primeira.status_code == 201, primeira.text

    outro = await cliente.post(rota, json={**payload, "valor": 999.99}, headers=cabecalho(pronto))
    igual = await cliente.post(rota, json=payload, headers=cabecalho(pronto))

    assert outro.status_code == 409 and outro.json()["codigo"] == "IDEMPOTENCIA_CONFLITO", (
        outro.text
    )
    assert primeira.json()["invoice_id"] not in outro.text
    assert igual.status_code == 200 and igual.json()["ja_existia"] is True
    assert await _faturas() == 1


async def test_integracao_com_outro_texto_que_vale_o_mesmo_numero_e_conflito(
    cliente, pronto
) -> None:
    """A descrição "001" não é a descrição "1": o mesmo evento com outro texto é outro pedido."""
    rota = PARCEIROS["dz23"][0]
    payload = {"evento_id": "texto-numerico", "valor": 33.333, "descricao": "1"}
    primeira = await cliente.post(rota, json=payload, headers=cabecalho(pronto))
    assert primeira.status_code == 201, primeira.text

    outro = await cliente.post(
        rota, json={**payload, "descricao": "001"}, headers=cabecalho(pronto)
    )
    igual = await cliente.post(rota, json=payload, headers=cabecalho(pronto))

    assert outro.status_code == 409 and outro.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert igual.status_code == 200 and igual.json()["ja_existia"] is True
    assert await _faturas() == 1


async def test_integracao_evento_de_chave_de_outro_tipo_e_conflito(
    cliente, pronto, sessao_db
) -> None:
    await _fatura_de_outro_tipo(sessao_db, "dz23:evento-de-nfe", TipoDocumento.NFE)

    resposta = await cliente.post(
        PARCEIROS["dz23"][0],
        json={"evento_id": "evento-de-nfe", **PARCEIROS["dz23"][1]},
        headers=cabecalho(pronto),
    )

    assert resposta.status_code == 409 and resposta.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"


# ------------------------------------------------------------------------------------------ lote CSV


async def _lote(cliente, pronto, linha: str) -> dict[str, Any]:
    resposta = await cliente.post(
        "/v1/lotes?processar_agora=true",
        files={"arquivo": ("lote.csv", csv_de(linha), "text/csv")},
        headers=cabecalho(pronto),
    )
    assert resposta.status_code == 200, resposta.text
    return resposta.json()["relatorio"][0]


async def test_lote_linha_com_a_chave_de_outro_pedido_falha_sem_devolver_a_nota_antiga(
    cliente, pronto
) -> None:
    primeira = await _lote(cliente, pronto, "lote-corpo-001,40.00,Corte,,,")
    assert primeira["status"] == "autorizado", primeira

    outro_valor = await _lote(cliente, pronto, "lote-corpo-001,99.00,Corte,,,")
    igual = await _lote(cliente, pronto, "lote-corpo-001,40.00,Corte,,,")

    assert outro_valor["status"] == "falhou", outro_valor
    assert "outro pedido" in outro_valor["erro"] and primeira["chave"] not in outro_valor["erro"]
    assert igual["status"] == "ja_existia"
    assert await _faturas() == 1


async def test_lote_linha_com_chave_de_outro_tipo_falha(cliente, pronto, sessao_db) -> None:
    await _fatura_de_outro_tipo(sessao_db, "lote-corpo-nfe", TipoDocumento.NFE)

    linha = await _lote(cliente, pronto, "lote-corpo-nfe,40.00,Corte,,,")

    assert linha["status"] == "falhou" and "outro pedido" in linha["erro"]


async def test_lote_competencia_informada_diferente_e_outro_pedido(cliente, pronto) -> None:
    assert (await _lote(cliente, pronto, "lote-corpo-002,40.00,Corte,2026-10,,"))["status"] == (
        "autorizado"
    )

    outra = await _lote(cliente, pronto, "lote-corpo-002,40.00,Corte,2026-11,,")

    assert outra["status"] == "falhou"


# -------------------------------------------------------------------------- NFS-e e substituição


async def test_emissao_nfse_com_chave_de_outro_tipo_e_conflito(
    cliente,
    pronto_nfse,
    sessao_db,
) -> None:
    from tests.test_emissoes_ramos import emitir

    await _fatura_de_outro_tipo(sessao_db, "chave-de-nfe-0001", TipoDocumento.NFE)

    resposta = await emitir(cliente, pronto_nfse["tenant"], "chave-de-nfe-0001")

    assert resposta.status_code == 409, resposta.text
    assert resposta.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"


async def test_substituicao_com_chave_de_nfe_e_conflito(cliente, pronto_nfse, sessao_db) -> None:
    await _fatura_de_outro_tipo(sessao_db, "chave-de-nfe-0002", TipoDocumento.NFE)

    resposta = await cliente.post(
        f"/v1/emissoes/{uuid.uuid4()}/substituicao",
        json={"valor": "10.00", "descricao": "Servico de teste", "codigo_cancelamento": "1"},
        headers={**pronto_nfse["cabecalho"], "Idempotency-Key": "chave-de-nfe-0002"},
    )

    assert resposta.status_code == 409, resposta.text
    assert StatusFatura.AUTORIZADA is not None
