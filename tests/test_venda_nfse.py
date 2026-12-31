"""Uma venda, uma nota na NFS-e nacional, com a SEFIN falsa. A prova dela fica na fatura e no documento que nasce com a nota;
a rejeitada não tem documento fiscal. O que vale também para a municipal está em `test_venda_nfse_envio.py` e em
`test_venda_substituicao_fiscal.py`."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from typing import Any

import pytest
from app.contrato_v2 import venda
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.enums import StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.session import obter_sessionmaker
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from tests.test_contrato_v2_nfse import (
    CANCELAR,
    _circuitos_limpos,
    _estrito,
    _rejeicao,
    autorizada,
    emitir,
    ler,
    pedido,
    pedir,
    pronto,
    sefin,
    tenant,
)
from tests.venda_comum import barrada, referencias_gravadas

__all__ = ["_circuitos_limpos", "_estrito", "pronto", "sefin", "tenant"]


async def _rejeitada(cliente, quem, sefin, **extra: Any) -> str:
    sefin.erro, sefin.processa = _rejeicao(), False
    corpo = pedido(**extra)
    resposta = await emitir(cliente, quem, corpo)
    assert resposta.json()["estado"] == "rejeitado", resposta.text
    sefin.erro, sefin.processa = None, True
    referencia: str = corpo["referencia"]
    return referencia


async def _provar(sessao: AsyncSession, referencia: str) -> None:
    """Outra rota grava a nota da tentativa (sem commit): a fatura travada, como `app.nfse.servico` faz, e o documento."""
    fatura = await sessao.scalar(
        select(Invoice)
        .where(Invoice.idempotency_key == f"v2:nfse-nacional:{referencia}")
        .with_for_update()
    )
    assert fatura is not None
    sessao.add(
        FiscalDocument(
            tenant_id=fatura.tenant_id,
            invoice_id=fatura.id,
            tipo_documento=TipoDocumento.NFSE,
            ambiente=fatura.ambiente,
            chave=uuid.uuid4().int.__str__()[:25] * 2,
            xml_autorizado="<prova/>",
        )
    )
    await sessao.flush()


async def _provada(referencia: str) -> None:
    async with obter_sessionmaker()() as outra:
        await _provar(outra, referencia)
        await outra.commit()


async def test_segunda_substituta_da_mesma_venda_e_recusada_sem_gravar(
    cliente, pronto, sefin
) -> None:
    a = await _rejeitada(cliente, pronto, sefin)
    b = (await autorizada(cliente, pronto, substitui_referencia=a))["referencia"]
    barrada(await emitir(cliente, pronto, pedido(substitui_referencia=a)), b)
    assert await referencias_gravadas() == {a, b}


async def test_prova_tardia_da_primeira_tentativa_barra_a_cadeia(cliente, pronto, sefin) -> None:
    a = await _rejeitada(cliente, pronto, sefin)
    b = await _rejeitada(cliente, pronto, sefin, substitui_referencia=a)
    await _provada(a)
    barrada(await emitir(cliente, pronto, pedido(substitui_referencia=b)), a)
    assert await referencias_gravadas() == {a, b}


async def test_irma_sem_nota_nao_barra(cliente, pronto, sefin) -> None:
    a = await _rejeitada(cliente, pronto, sefin)
    await _rejeitada(cliente, pronto, sefin, substitui_referencia=a)
    await autorizada(cliente, pronto, substitui_referencia=a)


async def test_cancelada_com_prova_nao_barra_outra_nota(cliente, pronto, sefin) -> None:
    a = await _rejeitada(cliente, pronto, sefin)
    b = (await autorizada(cliente, pronto, substitui_referencia=a))["referencia"]
    cancelada = await pedir(cliente, pronto, b, "cancelamento", CANCELAR)
    assert cancelada.status_code in (200, 201), cancelada.text
    assert (await ler(cliente, pronto, b)).json()["estado"] == "cancelado"
    await autorizada(cliente, pronto, substitui_referencia=a)


async def test_tentativa_de_outro_ambiente_nao_barra(cliente, pronto, sefin) -> None:
    a = await _rejeitada(cliente, pronto, sefin)
    b = (await autorizada(cliente, pronto, substitui_referencia=a))["referencia"]
    async with obter_sessionmaker()() as outra:
        await outra.execute(
            update(DocumentoV2).where(DocumentoV2.referencia == b).values(ambiente="simulacao")
        )
        await outra.commit()
    await autorizada(cliente, pronto, substitui_referencia=a)


async def test_duas_substitutas_ao_mesmo_tempo_so_uma_sai(
    cliente, pronto, sefin, monkeypatch
) -> None:
    a = await _rejeitada(cliente, pronto, sefin)
    b = await _rejeitada(cliente, pronto, sefin, substitui_referencia=a)
    original = venda.tentativas_da_cadeia
    barreira = asyncio.Barrier(2)

    async def junto(*args, **kwargs):
        lidas = await original(*args, **kwargs)
        with contextlib.suppress(TimeoutError, asyncio.BrokenBarrierError):
            await asyncio.wait_for(barreira.wait(), 2)
        return lidas

    monkeypatch.setattr(venda, "tentativas_da_cadeia", junto)
    respostas = await asyncio.wait_for(
        asyncio.gather(
            emitir(cliente, pronto, pedido(substitui_referencia=b)),
            emitir(cliente, pronto, pedido(substitui_referencia=a)),
        ),
        60,
    )
    assert sorted(r.status_code for r in respostas) == [201, 409], [r.text for r in respostas]
    assert len(await referencias_gravadas()) == 3


@pytest.mark.parametrize("confirmada", [True, False], ids=["gravada", "sendo-gravada"])
async def test_prova_depois_do_commit_barra_antes_do_envio(
    confirmada, cliente, pronto, sefin, monkeypatch
) -> None:
    """A prova de A chega entre o commit que grava a substituta e o envio (já confirmada, ou ainda na transação de quem a
    grava, que a conferência espera): nada vai à SEFIN, e a substituta termina `erro_envio`."""
    a = await _rejeitada(cliente, pronto, sefin)
    enviadas = sefin.chamadas["emitir"]
    original = venda.conferir_venda
    gravadas_no_envio: list[set[str]] = []
    gravacoes: list[asyncio.Task[None]] = []

    async def gravar(travada: asyncio.Event) -> None:
        async with obter_sessionmaker()() as outra:
            await _provar(outra, a)
            if confirmada:
                await outra.commit()
            travada.set()
            await asyncio.sleep(0.5)
            await outra.commit()

    async def no_meio(*args, **kwargs):
        gravadas_no_envio.append(await referencias_gravadas())
        travada = asyncio.Event()
        gravacoes.append(asyncio.create_task(gravar(travada)))
        await asyncio.wait_for(travada.wait(), 30)
        return await original(*args, **kwargs)

    monkeypatch.setattr(venda, "conferir_venda", no_meio)
    nova = pedido(substitui_referencia=a)
    resposta = await asyncio.wait_for(emitir(cliente, pronto, nova), 60)
    await asyncio.gather(*gravacoes)
    barrada(resposta, a)
    assert sefin.chamadas["emitir"] == enviadas
    assert gravadas_no_envio == [{a, nova["referencia"]}], "conferida depois do commit que a gravou"
    assert (await ler(cliente, pronto, nova["referencia"])).json()["estado"] == "erro_envio"
    async with obter_sessionmaker()() as outra:
        fatura = await outra.scalar(
            select(Invoice).where(
                Invoice.idempotency_key == f"v2:nfse-nacional:{nova['referencia']}"
            )
        )
        eventos = set(
            await outra.scalars(
                select(InvoiceEvent.tipo).where(InvoiceEvent.invoice_id == fatura.id)
            )
        )
    assert fatura.status is StatusFatura.ERRO and a in fatura.erro
    assert "erro_local" in eventos


async def test_a_outra_nota_da_venda_aparece_na_saida(cliente, pronto, sefin) -> None:
    a = await _rejeitada(cliente, pronto, sefin)
    b = await autorizada(cliente, pronto, substitui_referencia=a)
    assert b["outra_nota_da_venda"] is None
    await _provada(a)
    assert (await ler(cliente, pronto, b["referencia"])).json()["outra_nota_da_venda"] == a


async def test_documento_novo_sai_com_a_anterior_autorizada(cliente, pronto, sefin) -> None:
    await autorizada(cliente, pronto)
    await autorizada(cliente, pronto)
