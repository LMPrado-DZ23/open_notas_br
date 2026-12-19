"""RPS reservado para envio que não saiu: o número não volta, o seguinte é usado, e a trilha diz qual ficou sem uso.

Fonte: manual ABRASF 2.04, seção 4 (numeração "sequencial crescente") e tabela de erros (E10 recusa o RPS repetido; não há
erro para número que falta), em `sources/oficiais/insumos-2026-12-03/nfse-municipal-abrasf/`.
"""

from __future__ import annotations

from app.certificates.cofre import ErroCertificado
from app.db.models.enums import StatusFatura
from app.db.models.invoice import Invoice, InvoiceEvent
from app.nfse.emissao_municipal import RPS_SEM_USO
from sqlalchemy import select

from tests.apoio_emissao_municipal import (
    emitir,
    enviar_lote,
    gerar_ok,
    recepcao_ok,
)
from tests.test_nfse_lote_municipal import _config

pytest_plugins = ["tests.apoio_fixtures_municipal"]

FALHA = "o certificado A1 não abre"


async def _sem_uso(sessao) -> list[int]:
    """Os números que a trilha declara sem uso."""
    sessao.expire_all()
    eventos = await sessao.scalars(
        select(InvoiceEvent)
        .where(InvoiceEvent.tipo == "erro_local")
        .order_by(InvoiceEvent.created_at, InvoiceEvent.id)
    )
    achados = []
    for evento in eventos:
        assert evento.mensagem == f"{FALHA}; {RPS_SEM_USO}"
        achados.append(evento.requisicao["rps"]["numero"])
    return sorted(achados)


async def test_emissao_unitaria_repetida_usa_o_numero_seguinte(
    cliente, sessao_db, prestador, transporte
) -> None:
    transporte.respostas["GerarNfse"] = [ErroCertificado(FALHA), gerar_ok(rps=2)]
    assert (await emitir(cliente, prestador, "rps-sem-uso-1")).status_code == 422
    assert await _sem_uso(sessao_db) == [1]
    fatura = (await sessao_db.scalars(select(Invoice))).one()
    assert (fatura.status, fatura.erro) == (StatusFatura.ERRO, FALHA)

    repetida = await emitir(cliente, prestador, "rps-sem-uso-1")

    assert repetida.status_code in (200, 201), repetida.text
    assert transporte.operacoes() == ["GerarNfse", "GerarNfse"]
    assert b"<Numero>2</Numero>" in transporte.envios[1]["corpo"].replace(b"&lt;", b"<").replace(
        b"&gt;", b">"
    )
    assert await _sem_uso(sessao_db) == [1]
    assert (await _config(sessao_db, prestador)).proximo_numero_dps == 3


async def test_lote_seguinte_continua_a_sequencia(
    cliente, sessao_db, prestador, transporte
) -> None:
    transporte.respostas["RecepcionarLoteRps"] = [
        ErroCertificado(FALHA),
        recepcao_ok(numero_lote=3),
    ]
    assert (await enviar_lote(cliente, prestador, "rps-sem-uso-2")).status_code == 422
    assert await _sem_uso(sessao_db) == [1, 2]

    seguinte = await enviar_lote(cliente, prestador, "rps-sem-uso-3")

    assert seguinte.status_code == 201, seguinte.text
    assert [i["rps_numero"] for i in seguinte.json()["itens"]] == [3, 4]
    assert seguinte.json()["numero_lote"] == 3
    assert await _sem_uso(sessao_db) == [1, 2]
