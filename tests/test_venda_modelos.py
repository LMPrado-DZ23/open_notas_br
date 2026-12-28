"""Uma venda, uma nota (lote `onb-venda-modelos`), com o mesmo roteiro em cada modelo do `/v2` fora do núcleo de
serviços (esse está em `test_venda_dfe_servicos.py`), pela rota, com PostgreSQL real e o simulador do modelo.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime

import pytest
from app.contrato_v2 import venda
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.db.session import obter_sessionmaker
from sqlalchemy import select, text, update

from tests.contrato_v2_transportes_comum import MODELOS as TRANSPORTES
from tests.rede_sem_trava import TRAVAS_ADVISORY_DO_BANCO
from tests.venda_comum import (
    PEDIDOS,
    PROVA,
    Venda,
    ao_enviar,
    barrada,
    gravar_no_documento,
    referencias_gravadas,
    registro_de,
)

__all__ = ["ao_enviar"]


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture(params=list(PEDIDOS))
def vendas(request, cliente, tenant_pronto, transporte_falso) -> Venda:
    return Venda(cliente, tenant_pronto, request.param)


def _series(series: tuple[int, int] | None) -> list[dict[str, int]]:
    return [{}, {}] if series is None else [{"serie": serie} for serie in series]


async def test_segunda_substituta_da_mesma_venda_e_recusada_sem_gravar(vendas) -> None:
    a = await vendas.rejeitada()
    b = await vendas.autorizada(substitui_referencia=a)
    _, segunda = await vendas.emitir(substitui_referencia=a)
    barrada(segunda, b)
    assert await referencias_gravadas() == {a, b}


async def test_prova_tardia_da_primeira_tentativa_barra_a_cadeia(vendas) -> None:
    """Cadeia A, B (as duas sem nota) e C: a prova de A chega tarde. C não sai: daria a segunda nota."""
    a = await vendas.rejeitada()
    b = await vendas.rejeitada(substitui_referencia=a)
    await gravar_no_documento(a, **PROVA)
    _, c = await vendas.emitir(substitui_referencia=b)
    barrada(c, a)
    assert await referencias_gravadas() == {a, b}


async def test_irma_sem_nota_nao_barra_e_o_numero_nao_volta_duas_vezes(vendas) -> None:
    a = await vendas.rejeitada()
    b = await vendas.rejeitada(substitui_referencia=a)
    c = await vendas.autorizada(substitui_referencia=a)
    numeros = [(await vendas.ler(referencia))["numero"] for referencia in (a, b, c)]
    assert numeros[0] == numeros[1] != numeros[2]


async def test_cancelada_com_prova_nao_barra_outra_nota(vendas) -> None:
    a = await vendas.rejeitada()
    b = await vendas.autorizada(substitui_referencia=a)
    await vendas.cancelar(b)
    await vendas.autorizada(substitui_referencia=a)


async def test_cancelamento_informado_sem_a_prova_barra(vendas) -> None:
    a = await vendas.rejeitada()
    b = await vendas.autorizada(substitui_referencia=a)
    # O transporte grava a data (recusa 631); os outros, o 101 da consulta. Nenhum dos dois traz o `procEvento`.
    informado = (
        {"cancelado_em": datetime.now(UTC)}
        if vendas.modelo in TRANSPORTES
        else {"codigo_status": "101"}
    )
    await gravar_no_documento(b, **informado)
    _, resposta = await vendas.emitir(substitui_referencia=a)
    barrada(resposta, b)
    assert venda.CANCELAMENTO_SEM_PROVA in resposta.json()["detail"]


async def test_tentativa_de_outro_ambiente_nao_barra(vendas) -> None:
    a = await vendas.rejeitada()
    b = await vendas.autorizada(substitui_referencia=a)
    async with obter_sessionmaker()() as outra:
        await outra.execute(
            update(DocumentoV2).where(DocumentoV2.referencia == b).values(ambiente="homologacao")
        )
        await outra.commit()
    await vendas.autorizada(substitui_referencia=a)


@pytest.mark.parametrize("series", [None, (2, 3)], ids=["mesma-serie", "series-diferentes"])
async def test_duas_substitutas_ao_mesmo_tempo_so_uma_sai(vendas, series, monkeypatch) -> None:
    """Duas conexões: C substitui B e D substitui A, na mesma venda. As travas das referências são outras; a da venda é a
    mesma, e só uma sai. A recusada não grava nada: sem a trava na entrada, só a conferência do envio a pegaria."""
    a = await vendas.rejeitada()
    b = await vendas.rejeitada(substitui_referencia=a)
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
            *(
                vendas.emitir(substitui_referencia=anterior, **serie)
                for anterior, serie in zip((b, a), _series(series), strict=True)
            )
        ),
        60,
    )
    saiu, recusada = sorted(r.status_code for _, r in respostas)
    # A NF3e reaproveita o número da anterior e só o aceita na série dela (422): se esta chega antes, a recusa é essa.
    fora_da_serie = {422} if series is not None and vendas.modelo == "nf3e" else set()
    assert saiu == 201 and recusada in {409} | fora_da_serie, [r.text for _, r in respostas]
    assert len(await referencias_gravadas()) == 3
    (serie,) = [r.json()["serie"] for _, r in respostas if r.status_code == 201]
    assert series is None or serie in series


async def test_prova_gravada_depois_do_commit_barra_antes_do_envio(
    vendas, monkeypatch, ao_enviar
) -> None:
    """A prova de A chega entre o commit que grava a substituta e o envio: nada vai ao autorizador."""
    a = await vendas.rejeitada()
    enviados: list[str] = []

    async def anotar() -> None:
        enviados.append("envio")

    ao_enviar.append(anotar)
    original = venda.conferir_venda
    gravadas_no_envio: list[set[str]] = []

    async def depois_da_prova(*args, **kwargs):
        # Só a conferência do envio passa por aqui (a da entrada é importada por nome em cada rota).
        gravadas_no_envio.append(await referencias_gravadas())
        await asyncio.wait_for(gravar_no_documento(a, **PROVA), 30)
        return await original(*args, **kwargs)

    monkeypatch.setattr(venda, "conferir_venda", depois_da_prova)
    b, resposta = await vendas.emitir(substitui_referencia=a)
    barrada(resposta, a)
    assert enviados == [], "a substituta não pode ir ao autorizador"
    assert gravadas_no_envio == [{a, b}], "conferida depois do commit que a gravou"
    assert (await vendas.ler(b))["estado"] == "erro_envio"
    registro = await registro_de(b)
    async with obter_sessionmaker()() as outra:
        documento = await outra.get(FiscalDocument, registro.fiscal_document_id)
    assert (documento.codigo_status, documento.xml_autorizado) == (None, None)


@pytest.mark.parametrize("vendas", ["bpe"], indirect=True)
async def test_barrada_com_a_propria_prova_ja_gravada_nao_vira_erro_de_envio(
    vendas, monkeypatch
) -> None:
    """Outra rota gravou a nota da própria substituta antes da conferência: a recusa não apaga a prova nem diz "não saiu"."""
    a = await vendas.rejeitada()
    original = venda.conferir_venda

    async def depois_das_provas(*args, **kwargs):
        for referencia in await referencias_gravadas():
            await asyncio.wait_for(gravar_no_documento(referencia, **PROVA), 30)
        return await original(*args, **kwargs)

    monkeypatch.setattr(venda, "conferir_venda", depois_das_provas)
    b, resposta = await vendas.emitir(substitui_referencia=a)
    barrada(resposta, a)
    registro = await registro_de(b)
    assert registro.estado != "erro_envio"
    async with obter_sessionmaker()() as outra:
        documento = await outra.get(FiscalDocument, registro.fiscal_document_id)
    assert documento.xml_autorizado == PROVA["xml_autorizado"]
    assert documento.codigo_status == PROVA["codigo_status"]


@pytest.mark.parametrize("vendas", ["nf3e"], indirect=True)
async def test_reconsultar_a_autorizada_nada_pergunta(vendas, ao_enviar) -> None:
    b = await vendas.autorizada(substitui_referencia=await vendas.rejeitada())
    perguntas: list[str] = []

    async def anotar() -> None:
        perguntas.append("consulta")

    ao_enviar.append(anotar)
    resposta = await vendas.cliente.post(f"/v2/nf3e/documentos/{b}/reconsultar", headers=vendas.cab)
    assert (resposta.status_code, resposta.json()["estado"]) == (200, "autorizado")
    assert perguntas == []


async def test_a_prova_que_esta_sendo_gravada_e_esperada(vendas, monkeypatch, ao_enviar) -> None:
    """Outra conexão já trocou o documento de A e ainda não confirmou: a conferência do envio espera por ela e barra."""
    a = await vendas.rejeitada()
    documento = (await registro_de(a)).fiscal_document_id
    enviados: list[str] = []

    async def anotar() -> None:
        enviados.append("envio")

    ao_enviar.append(anotar)
    original = venda.conferir_venda
    gravacoes: list[asyncio.Task[None]] = []

    async def gravar(travado: asyncio.Event) -> None:
        async with obter_sessionmaker()() as outra:
            await outra.execute(
                update(FiscalDocument).where(FiscalDocument.id == documento).values(**PROVA)
            )
            travado.set()
            await asyncio.sleep(0.5)
            await outra.commit()

    async def no_meio_da_gravacao(*args, **kwargs):
        travado = asyncio.Event()
        gravacoes.append(asyncio.create_task(gravar(travado)))
        await asyncio.wait_for(travado.wait(), 30)
        return await original(*args, **kwargs)

    monkeypatch.setattr(venda, "conferir_venda", no_meio_da_gravacao)
    _, resposta = await asyncio.wait_for(vendas.emitir(substitui_referencia=a), 60)
    await asyncio.gather(*gravacoes)
    barrada(resposta, a)
    assert enviados == []


async def test_nada_fica_travado_durante_o_envio(vendas, ao_enviar) -> None:
    """A conferência trava a cadeia e solta antes da rede: o autorizador lento não segura o documento da anterior."""
    a = await vendas.rejeitada()
    anterior = (await registro_de(a)).fiscal_document_id
    livres: list[int] = []

    async def tentar() -> None:
        async with obter_sessionmaker()() as outra:
            await outra.scalar(
                select(FiscalDocument.id)
                .where(FiscalDocument.id == anterior)
                .with_for_update(nowait=True)
            )
            livres.append(await outra.scalar(text(TRAVAS_ADVISORY_DO_BANCO)))

    ao_enviar.append(tentar)
    await vendas.autorizada(substitui_referencia=a)
    assert livres == [0]


async def test_a_outra_nota_da_venda_aparece_na_saida(vendas) -> None:
    """A anterior que chega tarde depois de a substituta sair: a substituta aponta a outra nota, na leitura."""
    a = await vendas.rejeitada()
    b = await vendas.autorizada(substitui_referencia=a)
    assert (await vendas.ler(b))["outra_nota_da_venda"] is None
    await gravar_no_documento(a, **PROVA)
    assert (await vendas.ler(b))["outra_nota_da_venda"] == a


async def test_documento_novo_sai_com_a_anterior_autorizada(vendas) -> None:
    """Documento fiscal novo não é tentativa da venda: sem `substitui_referencia`, sai com a anterior autorizada."""
    await vendas.autorizada()
    await vendas.autorizada()
