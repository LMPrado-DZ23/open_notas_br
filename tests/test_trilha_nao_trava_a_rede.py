"""Com a primeira operação parada na rede, a segunda do mesmo tenant audita e conclui.

A trilha encadeada trava a cabeça da cadeia do tenant até o fim da transação (`app.core.auditoria_cadeia.encadear`). Se um
fluxo registra auditoria antes de chamar o autorizador, a prefeitura ou a SEFIN, sem commit no meio, toda operação do
tenant que audita fica na fila esperando a rede: um autorizador lento para a empresa inteira.

Cada caso pára o transporte de verdade (um evento que só é solto no fim) e, enquanto a primeira requisição está lá, abre
**outra conexão** do mesmo tenant, audita e confirma, com prazo curto. Se a primeira segurar a cadeia, o prazo estoura.
O vigia de `tests/rede_sem_trava.py` aponta o ponto da rede e o caminho; aqui se prova o efeito, com duas conexões.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from app.certificates import conferencia
from app.core import auditoria
from app.db.session import obter_sessionmaker
from sqlalchemy import func, select

from tests.consumidor_comum import preparar_emissao_nfse
from tests.nfe_comum import tenant_com_escopo
from tests.test_nfe_emissao_servico import PEDIDO
from tests.test_vendas import REGRA_NFSE, _pagar, _registrar, _regras, venda

PRAZO_S = 10.0


async def _outra_operacao_do_tenant(tenant_id: uuid.UUID) -> None:
    """Outra conexão, mesmo tenant: audita e confirma. Espera só `PRAZO_S`: trava de cadeia não solta antes."""
    async with obter_sessionmaker()() as outra:
        await asyncio.wait_for(
            auditoria.registrar(
                outra,
                acao="teste.outra_operacao",
                recurso_tipo="teste",
                ator="teste",
                tenant_id=tenant_id,
            ),
            PRAZO_S,
        )
        await asyncio.wait_for(outra.commit(), PRAZO_S)


async def _parar_na_rede_e_auditar(
    iniciar: Callable[[], Awaitable[Any]],
    na_rede: Callable[[], Awaitable[None]],
    soltar: Callable[[], None],
    tenant_id: uuid.UUID,
) -> Any:
    """Roda a operação até ela parar na rede, faz a segunda operação do tenant e solta a primeira."""
    primeira = asyncio.create_task(iniciar())
    try:
        await asyncio.wait_for(na_rede(), 30)
        await _outra_operacao_do_tenant(tenant_id)
    finally:
        soltar()
    return await asyncio.wait_for(primeira, 30)


async def _eventos(sessao_db, tenant_id: uuid.UUID, acao: str) -> int:
    from app.db.models.auditoria import AuditoriaEvento

    sessao_db.expire_all()
    return int(
        await sessao_db.scalar(
            select(func.count())
            .select_from(AuditoriaEvento)
            .where(AuditoriaEvento.tenant_id == tenant_id, AuditoriaEvento.acao == acao)
        )
    )


async def test_nfe_parada_na_sefaz_com_conferencia_icp_indeterminada(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    """O cache da conferência ICP venceu: o uso do A1 confere de novo, a LCR está fora do ar (indeterminada) e a trilha
    registra isso. Esse registro não pode ficar com a cadeia travada enquanto a SEFAZ responde."""
    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    conferencia.limpar_cache()
    na_rede, liberar = asyncio.Event(), asyncio.Event()

    async def parado(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        na_rede.set()
        await liberar.wait()
        return transporte_falso["resposta"]

    transporte_falso["impl"] = parado

    resposta = await _parar_na_rede_e_auditar(
        lambda: cliente.post(
            "/v1/nfe/emitir",
            json=PEDIDO,
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "trilha-livre-0001"},
        ),
        na_rede.wait,
        liberar.set,
        tenant_id,
    )

    assert resposta.status_code in (200, 201, 422), resposta.text
    assert await _eventos(sessao_db, tenant_id, "certificado.conferencia_uso") == 1, (
        "o fato não se perde"
    )
    assert await _eventos(sessao_db, tenant_id, "teste.outra_operacao") == 1


async def test_nfse_parada_na_sefin_com_conferencia_icp_indeterminada(
    cliente, sessao_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.nfse.adapter import SefinMockAdapter

    dados = await tenant_com_escopo(cliente)
    cab = dados["cabecalho"]
    tenant_id = uuid.UUID(dados["tenant"]["id"])
    await preparar_emissao_nfse(cliente, cab)
    conferencia.limpar_cache()
    na_rede, liberar = threading.Event(), threading.Event()
    emitir = SefinMockAdapter.emitir

    def parado(self: SefinMockAdapter, *args: Any, **kwargs: Any) -> Any:
        na_rede.set()
        liberar.wait(30)
        return emitir(self, *args, **kwargs)

    monkeypatch.setattr(SefinMockAdapter, "emitir", parado)

    async def esperar() -> None:
        await asyncio.to_thread(na_rede.wait, 30)

    resposta = await _parar_na_rede_e_auditar(
        lambda: cliente.post(
            "/v1/emissoes",
            json={
                "idempotency_key": "trilha-livre-nfse",
                "valor": "85.00",
                "descricao": "Corte de cabelo",
                "tomador_nome": "Cliente Exemplo",
                "tomador_documento": "11144477735",
            },
            headers=cab,
        ),
        esperar,
        liberar.set,
        tenant_id,
    )

    assert resposta.status_code == 201, resposta.text
    assert await _eventos(sessao_db, tenant_id, "certificado.conferencia_uso") == 1
    assert await _eventos(sessao_db, tenant_id, "teste.outra_operacao") == 1


async def test_venda_parada_na_sefin_nao_segura_a_trilha(
    cliente, sessao_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A venda registra `v2.venda.documento` e emite a NFS-e: o evento entra depois da emissão, na mesma transação."""
    from app.nfse.adapter import SefinMockAdapter

    dados = await tenant_com_escopo(cliente)
    cab = dados["cabecalho"]
    tenant_id = uuid.UUID(dados["tenant"]["id"])
    await preparar_emissao_nfse(cliente, cab)
    await _regras(cliente, cab, REGRA_NFSE)
    corpo = venda(natureza="servico", mercadoria=False, nfce=False, servico=True)
    assert (await _registrar(cliente, cab, corpo)).status_code == 201
    na_rede, liberar = threading.Event(), threading.Event()
    emitir = SefinMockAdapter.emitir

    def parado(self: SefinMockAdapter, *args: Any, **kwargs: Any) -> Any:
        na_rede.set()
        liberar.wait(30)
        return emitir(self, *args, **kwargs)

    monkeypatch.setattr(SefinMockAdapter, "emitir", parado)

    async def esperar() -> None:
        await asyncio.to_thread(na_rede.wait, 30)

    resposta = await _parar_na_rede_e_auditar(
        lambda: _pagar(cliente, cab, corpo["referencia"]), esperar, liberar.set, tenant_id
    )

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["documento"]["modelo"] == "nfse"
    assert await _eventos(sessao_db, tenant_id, "v2.venda.documento") == 1
    assert await _eventos(sessao_db, tenant_id, "teste.outra_operacao") == 1


async def test_registrar_a_parte_confirma_mesmo_que_a_operacao_desfaca(
    sessao_db, tenant_id
) -> None:
    """Fato que aconteceu fica na trilha, encadeado e íntegro, ainda que a transação de quem pediu seja desfeita."""
    from app.core import auditoria_cadeia

    evento = await auditoria.registrar_a_parte(
        sessao_db,
        acao="teste.a_parte",
        recurso_tipo="teste",
        ator="teste",
        tenant_id=tenant_id,
        resultado="indeterminada",
    )
    # O evento devolvido segue legível depois do commit da transação própria (elo e campos, sem recarregar).
    assert (evento.acao, evento.resultado, evento.seq) == ("teste.a_parte", "indeterminada", 1)
    assert len(evento.hash) == 64
    await auditoria.registrar(
        sessao_db, acao="teste.na_operacao", recurso_tipo="teste", ator="teste", tenant_id=tenant_id
    )
    await sessao_db.rollback()

    assert await _eventos(sessao_db, tenant_id, "teste.a_parte") == 1
    assert await _eventos(sessao_db, tenant_id, "teste.na_operacao") == 0, (
        "o da operação desfaz junto"
    )
    relatorio = await auditoria_cadeia.verificar(sessao_db, cadeia_id=tenant_id)
    assert all(cadeia.integra for cadeia in relatorio.cadeias)
