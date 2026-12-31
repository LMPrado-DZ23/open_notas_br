"""A importação em lote e a credencial que a pediu: revogada ou limitada no meio, ela para. PostgreSQL real, SEFIN falsa."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.api import deps
from app.consumidores import service as consumidores
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.importacao import Importacao, ImportacaoLinha
from app.db.models.tenant import ChaveDeTenant, Tenant
from app.db.session import obter_sessionmaker
from app.importacao import processamento, servico
from app.tenants import chaves
from app.tenants import service as tenants
from sqlalchemy import func, select, update

from tests.importacao_comum import arquivo, confirmada, confirmar, enviar, nota, previa, worker
from tests.test_contrato_v2_nfse import Sefin, _circuitos_limpos, _estrito, pronto, sefin, tenant

__all__ = ["_circuitos_limpos", "_estrito", "pronto", "sefin", "tenant"]

Cortar = Callable[[], Awaitable[None]]
DE_EMISSAO = ["leitura", "emissao"]


async def _adicional(quem: dict[str, Any], escopos: list[str] = DE_EMISSAO) -> dict[str, Any]:
    async with obter_sessionmaker()() as sessao:
        chave, valor = await chaves.criar(
            sessao,
            uuid.UUID(quem["id"]),
            nome="loja",
            escopos=escopos,
            expira_em=None,
            ator="teste",
        )
        await sessao.commit()
        return {"id": quem["id"], "api_key": valor, "chave_id": chave.id}


async def _mudar_principal(quem: dict[str, Any], **valores: Any) -> None:
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(
            update(Tenant).where(Tenant.id == uuid.UUID(quem["id"])).values(**valores)
        )
        await sessao.commit()


async def _mudar_adicional(quem: dict[str, Any], **valores: Any) -> None:
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(
            update(ChaveDeTenant).where(ChaveDeTenant.id == quem["chave_id"]).values(**valores)
        )
        await sessao.commit()


async def _revogar_adicional(quem: dict[str, Any]) -> None:
    async with obter_sessionmaker()() as sessao:
        await chaves.revogar(sessao, uuid.UUID(quem["id"]), quem["chave_id"], ator="teste")
        await sessao.commit()


async def _revogar_acesso(quem: dict[str, Any], *, outra_chave: bool = False) -> None:
    async with obter_sessionmaker()() as sessao:
        await consumidores.revogar_acesso(
            sessao, uuid.UUID(quem["id"]), ator="operador", encerrar_vinculos=False
        )
        await sessao.commit()
        if outra_chave:
            await tenants.emitir_chave(
                sessao,
                uuid.UUID(quem["id"]),
                ator="operador",
                dias_validade=None,
                escopos=DE_EMISSAO,
            )
            await sessao.commit()


def _uma_vez(cortar: Cortar) -> Cortar:
    feito = False

    async def executar() -> None:
        nonlocal feito
        if not feito:
            feito = True
            await cortar()

    return executar


def _depois_de(monkeypatch, modulo: Any, nome: str, cortar: Cortar) -> None:
    original, cortar = getattr(modulo, nome), _uma_vez(cortar)

    async def executar(*args: Any, **nomeados: Any) -> Any:
        feito = await original(*args, **nomeados)
        await cortar()
        return feito

    monkeypatch.setattr(modulo, nome, executar)


#: Credencial que age, o que acontece com ela no meio e a resposta do pedido.
CORTES: dict[str, tuple[bool, Callable[[dict[str, Any]], Awaitable[None]], int]] = {
    "acesso revogado": (False, _revogar_acesso, 401),
    "principal só de leitura": (
        False,
        lambda quem: _mudar_principal(quem, api_key_escopos=["leitura"]),
        403,
    ),
    "adicional revogada": (True, _revogar_adicional, 401),
    "adicional com o acesso revogado": (True, _revogar_acesso, 401),
    "adicional só de leitura": (
        True,
        lambda quem: _mudar_adicional(quem, escopos=["leitura"]),
        403,
    ),
    "adicional vencida": (
        True,
        lambda quem: _mudar_adicional(quem, expira_em=datetime.now(UTC) - timedelta(seconds=1)),
        401,
    ),
}


async def _quem(pronto: dict[str, Any], adicional: bool) -> dict[str, Any]:
    return await _adicional(pronto) if adicional else pronto


@pytest.mark.parametrize("caso", CORTES)
async def test_corte_durante_a_leitura_do_arquivo_nao_deixa_previa(
    cliente, pronto, sessao_db, monkeypatch, caso
) -> None:
    adicional, cortar, status = CORTES[caso]
    quem = await _quem(pronto, adicional)
    _depois_de(monkeypatch, servico, "_linha_da_previa", lambda: cortar(quem))
    resposta = await enviar(cliente, quem, arquivo(nota(), nota()))
    assert resposta.status_code == status, resposta.text
    assert await sessao_db.scalar(select(func.count()).select_from(Importacao)) == 0
    eventos = select(func.count()).where(AuditoriaEvento.acao == "importacao.previa")
    assert await sessao_db.scalar(eventos) == 0


@pytest.mark.parametrize("caso", CORTES)
async def test_corte_durante_a_confirmacao_nao_poe_linha_na_fila(
    cliente, pronto, sefin: Sefin, sessao_db, monkeypatch, caso
) -> None:
    adicional, cortar, status = CORTES[caso]
    quem = await _quem(pronto, adicional)
    uma = await previa(cliente, quem, nota())
    _depois_de(monkeypatch, deps, "marcar_consumidor", lambda: cortar(quem))
    resposta = await confirmar(cliente, quem, uma)
    assert resposta.status_code == status, resposta.text
    assert await sessao_db.scalar(select(Importacao.estado)) == "previa"
    assert await worker() == 0 and sefin.chamadas["emitir"] == 0


@pytest.mark.parametrize("caso", CORTES)
async def test_corte_no_meio_da_emissao_para_as_linhas_que_faltam(
    cliente, pronto, sefin: Sefin, sessao_db, monkeypatch, caso
) -> None:
    """A linha em curso termina; as outras saem da fila com o motivo, sem uma tentativa cada."""
    adicional, cortar, status = CORTES[caso]
    quem = await _quem(pronto, adicional)
    await confirmada(cliente, quem, nota(), nota(), nota())
    _depois_de(monkeypatch, processamento, "_emitir", lambda: cortar(quem))
    assert await worker() == 2
    assert sefin.chamadas["emitir"] == 1
    linhas = list(await sessao_db.scalars(select(ImportacaoLinha).order_by(ImportacaoLinha.linha)))
    assert [linha.situacao for linha in linhas] == ["enviada", "nao_emitida", "nao_emitida"]
    codigo = "ESCOPO_INSUFICIENTE" if status == 403 else "IMPORTACAO_LINHA_NAO_EMITIDA"
    assert {linha.erros[0]["codigo"] for linha in linhas[1:]} == {codigo}


async def test_chave_nova_depois_do_corte_nao_retoma_a_importacao(
    cliente, pronto, sefin: Sefin, sessao_db
) -> None:
    await confirmada(cliente, pronto, nota())
    await _revogar_acesso(pronto, outra_chave=True)
    assert await worker() == 1 and sefin.chamadas["emitir"] == 0
    linha = await sessao_db.scalar(select(ImportacaoLinha))
    assert linha.situacao == "nao_emitida" and "revogado" in linha.erros[0]["motivo"]


async def _trocar_principal(quem: dict[str, Any], sobreposicao: int) -> None:
    async with obter_sessionmaker()() as sessao:
        await tenants.trocar_pelo_dono(
            sessao,
            uuid.UUID(quem["id"]),
            tenants.TrocaPeloDono(None, None, True, sobreposicao),
            ator="dono",
            expira_da_credencial=None,
        )
        await sessao.commit()


async def _vencer_sobreposicao() -> None:
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(
            update(ChaveDeTenant).values(expira_em=datetime.now(UTC) - timedelta(seconds=1))
        )
        await sessao.commit()


@pytest.mark.parametrize("caso", ["sem sobreposição", "em sobreposição", "vencida", "encerrada"])
async def test_rotacao_de_rotina_nao_para_a_importacao(
    cliente, pronto, sefin: Sefin, sessao_db, caso
) -> None:
    """Trocar a principal não é revogar o acesso: a que está em vigor responde pelas linhas, mesmo depois da sobreposição,
    vencida no prazo ou encerrada por outra troca."""
    await confirmada(cliente, pronto, nota(), nota())
    await _trocar_principal(pronto, 0 if caso == "sem sobreposição" else 900)
    if caso == "vencida":
        await _vencer_sobreposicao()
    elif caso == "encerrada":
        await _trocar_principal(pronto, 0)
        assert await sessao_db.scalar(select(ChaveDeTenant.revogada_em)) is not None
    assert await worker() == 2 and sefin.chamadas["emitir"] == 2


@pytest.mark.parametrize(
    "caso", ["confirmada antes da troca", "confirmada depois", "vencida", "encerrada"]
)
async def test_revogar_a_principal_anterior_para_a_importacao_que_ela_confirmou(
    cliente, pronto, sefin: Sefin, sessao_db, caso
) -> None:
    """A empresa continua com a principal nova, e a revogação pedida vale pela chave que confirmou."""
    uma = await previa(cliente, pronto, nota(), nota())
    if caso == "confirmada depois":
        await _trocar_principal(pronto, 900)
    assert (await confirmar(cliente, pronto, uma)).status_code == 202
    if caso != "confirmada depois":
        await _trocar_principal(pronto, 900)
    if caso == "vencida":
        await _vencer_sobreposicao()
    elif caso == "encerrada":
        await _trocar_principal(pronto, 0)
    anterior = await sessao_db.scalar(select(ChaveDeTenant.id))
    for _ in range(2):  # repetir não grava outro evento
        await _revogar_adicional({**pronto, "chave_id": anterior})
    pedidos = select(func.count()).where(AuditoriaEvento.acao == chaves.ACAO_REVOGAR)
    assert await sessao_db.scalar(pedidos) == 1
    assert await worker() == 1 and sefin.chamadas["emitir"] == 0
    linhas = list(await sessao_db.scalars(select(ImportacaoLinha)))
    assert {linha.situacao for linha in linhas} == {"nao_emitida"}
    assert all("a chave que confirmou" in linha.erros[0]["motivo"] for linha in linhas)


async def test_revogar_outra_chave_nao_para_a_importacao_da_anterior(
    cliente, pronto, sefin: Sefin
) -> None:
    """A sobreposição acabou por outra troca, e a revogação pedida é de uma adicional."""
    await confirmada(cliente, pronto, nota())
    await _trocar_principal(pronto, 900)
    await _trocar_principal(pronto, 0)
    await _revogar_adicional(await _adicional(pronto))
    assert await worker() == 1 and sefin.chamadas["emitir"] == 1


async def test_adicional_emite_com_a_principal_so_de_leitura(
    cliente, pronto, sefin: Sefin, sessao_db
) -> None:
    """Quem responde pela emissão é a chave que confirmou, e não a que enviou o arquivo nem a principal."""
    uma = await previa(cliente, pronto, nota())
    adicional = await _adicional(pronto)
    assert (await confirmar(cliente, adicional, uma)).status_code == 202
    await _mudar_principal(pronto, api_key_escopos=["leitura"])
    assert await worker() == 1 and sefin.chamadas["emitir"] == 1
    assert (
        await sessao_db.scalar(select(Importacao.solicitante))
        == adicional["api_key"][: len(await sessao_db.scalar(select(ChaveDeTenant.prefixo)))]
    )


async def test_adicional_so_de_leitura_nao_envia_nem_confirma(cliente, pronto) -> None:
    uma = await previa(cliente, pronto, nota())
    leitora = await _adicional(pronto, ["leitura"])
    assert (await enviar(cliente, leitora, arquivo(nota()))).status_code == 403
    assert (await confirmar(cliente, leitora, uma)).status_code == 403
