"""Uma venda, uma nota na transmissão posterior: o documento emitido em contingência é conferido de novo quando vai ao
autorizador, pela rota ou pelo worker. A anterior que provou a autorização depois da emissão barra o envio: nada sai, e o
documento continua `em_contingencia` e na fila, porque já circula. Cancelada a outra nota com prova, ele sai."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.contingencia import regularizacao_nfce
from app.contrato_v2 import venda
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.invoice import NfeEvento
from app.db.session import obter_sessionmaker
from sqlalchemy import select, update

from tests import contrato_v2_transportes_comum as transportes
from tests.contingencia_v2_comum import (
    Autoridade,
    cadastrar_endpoints,
    corpo_em_contingencia,
    emitir,
    recusa,
    rodar_worker,
    rota,
)
from tests.contrato_v2_comum import pedido
from tests.test_contrato_v2_transportes import _offline
from tests.test_v2_contingencia_servicos import _circuitos_limpos, autoridade, caso, tenant
from tests.venda_comum import PROVA, barrada, gravar_no_documento, registro_de

__all__ = ["_circuitos_limpos", "autoridade", "caso", "tenant"]


async def _linha() -> DocumentoContingencia:
    async with obter_sessionmaker()() as outra:
        linha = (await outra.scalars(select(DocumentoContingencia))).one()
        assert isinstance(linha, DocumentoContingencia)
        return linha


async def _soltar_a_fila() -> None:
    """O relógio passou: a linha adiada está vencida de novo."""
    async with obter_sessionmaker()() as outra:
        await outra.execute(update(DocumentoContingencia).values(proxima_tentativa=None))
        await outra.commit()


async def _cancelar_com_prova(referencia: str) -> None:
    registro = await registro_de(referencia)
    assert registro is not None and registro.fiscal_document_id is not None
    await gravar_no_documento(referencia, codigo_status="CANCELADA", cancelado_em=datetime.now(UTC))
    async with obter_sessionmaker()() as outra:
        outra.add(
            NfeEvento(
                tenant_id=registro.tenant_id,
                fiscal_document_id=registro.fiscal_document_id,
                tipo_evento="110111",
                sequencia=1,
                proc_evento="<procEvento/>",
            )
        )
        await outra.commit()


async def _barrada_e_depois_liberada(cliente, quem, slug, a, b, implementacao, enviados) -> None:
    """O roteiro: A com prova barra a rota e o worker, sem envio; cancelada A, o worker transmite B."""
    antes = enviados()
    await gravar_no_documento(a, **PROVA)
    barrada(await rota(cliente, quem, slug, b, "/regularizar"), a)
    linha = await _linha()
    assert (linha.status, linha.proxima_tentativa) == ("pendente", None)
    assert (await rodar_worker(implementacao))["adiadas"] == 1
    assert enviados() == antes, "nada pode ir ao autorizador"
    lido = (await rota(cliente, quem, slug, b)).json()
    assert (lido["estado"], lido["contingencia"]["situacao"]) == ("em_contingencia", "pendente")

    await _cancelar_com_prova(a)
    await _soltar_a_fila()
    assert (await rodar_worker(implementacao))["autorizadas"] == 1
    assert (await rota(cliente, quem, slug, b)).json()["estado"] == "autorizado"
    assert enviados() == antes + 1


async def test_nos_servicos(caso, cliente, tenant, autoridade) -> None:
    normal = caso.corpo("1")
    autoridade.envio = autoridade.recusa
    await emitir(cliente, tenant, caso.slug, normal)
    autoridade.envio = autoridade.autoriza
    a = normal["referencia"]
    b = (await emitir(cliente, tenant, caso.slug, caso.corpo(substitui_referencia=a))).json()
    assert b["estado"] == "em_contingencia", b
    await _barrada_e_depois_liberada(
        cliente,
        tenant,
        caso.slug,
        a,
        b["referencia"],
        autoridade,
        lambda: autoridade.quantas("envio"),
    )


@pytest.mark.parametrize("modelo", transportes.MODELOS)
async def test_nos_transportes(modelo, cliente, tenant_pronto, sessao_db, transporte_falso) -> None:
    sefaz = await transportes.preparar(sessao_db, transporte_falso)
    sefaz.cstat = "203"
    normal = transportes.pedido(modelo)
    await transportes.emitir(cliente, tenant_pronto, modelo, normal)
    sefaz.cstat = "100"
    a = normal["referencia"]
    corpo = _offline(modelo, substitui_referencia=a)
    b = (await transportes.emitir(cliente, tenant_pronto, modelo, corpo)).json()
    assert b["estado"] == "em_contingencia", b
    await _barrada_e_depois_liberada(
        cliente,
        tenant_pronto,
        modelo,
        a,
        b["referencia"],
        sefaz,
        lambda: sefaz.envios["documento"],
    )


async def _nfe_em_contingencia(
    cliente, tenant_pronto, sefaz: Autoridade, modelo: str, tp_emis: str
) -> tuple[str, str]:
    """A rejeitada, substituída em contingência. A NFC-e off-line substitui outra off-line: a normal não a barra
    (`test_v2_chave_cedida_contingencia.test_offline_com_outra_chave_sai_depois_de_a_primeira_ser_autorizada`)."""
    if modelo == "nfce":
        normal = corpo_em_contingencia(modelo, tp_emis)
        await emitir(cliente, tenant_pronto, modelo, normal)
        sefaz.envio = recusa("203")
        rejeitada = await rota(cliente, tenant_pronto, modelo, normal["referencia"], "/regularizar")
    else:
        normal = pedido(ambiente="homologacao")
        sefaz.envio = recusa("203")
        rejeitada = await emitir(cliente, tenant_pronto, modelo, normal)
    assert rejeitada.json()["estado"] == "rejeitado", rejeitada.text
    sefaz.envio = Autoridade().envio
    a: str = normal["referencia"]
    corpo = corpo_em_contingencia(modelo, tp_emis, substitui_referencia=a)
    emitida = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert emitida.status_code == 201, emitida.text
    return a, corpo["referencia"]


@pytest.fixture
async def sefaz(tenant_pronto, transporte_falso, sessao_db) -> Autoridade:
    await cadastrar_endpoints(sessao_db)
    dublê = Autoridade()
    transporte_falso["impl"] = dublê
    return dublê


async def test_na_nfe_em_fsda(cliente, tenant_pronto, sefaz) -> None:
    """A FS-DA já circula com o impresso: sai com a primeira autorizada, e a aponta para o cancelamento."""
    a, b = await _nfe_em_contingencia(cliente, tenant_pronto, sefaz, "nfe", "5")
    await gravar_no_documento(a, **PROVA)
    antes = sefaz.quantas("envio")
    enviada = (await rota(cliente, tenant_pronto, "nfe", b, "/regularizar")).json()
    assert (enviada["estado"], enviada["outra_nota_da_venda"]) == ("autorizado", a), enviada
    assert sefaz.quantas("envio") == antes + 1


async def test_o_epec_que_faltou_tambem_e_conferido(cliente, tenant_pronto, sefaz) -> None:
    """O EPEC autoriza a circulação: sem registro ainda, ele não sai com outra nota da venda autorizada."""
    normal = pedido(ambiente="homologacao")
    sefaz.envio = recusa("203")
    await emitir(cliente, tenant_pronto, "nfe", normal)
    a = normal["referencia"]
    registrar = sefaz.evento

    def cai(_corpo: bytes) -> bytes:
        raise TimeoutError("AN sem resposta")

    sefaz.evento = cai
    corpo = corpo_em_contingencia("nfe", "4", substitui_referencia=a)
    assert (await emitir(cliente, tenant_pronto, "nfe", corpo)).status_code == 504
    sefaz.evento = registrar
    await gravar_no_documento(a, **PROVA)
    antes = sefaz.quantas("evento")
    parada = await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/regularizar")
    assert (parada.status_code, parada.json()["referencia"]) == (504, corpo["referencia"])
    assert a in parada.json()["detail"]
    await _soltar_a_fila()
    assert (await rodar_worker(sefaz))["adiadas"] == 1
    assert sefaz.quantas("evento") == antes


async def test_o_epec_da_emissao_barrado_diz_o_motivo(
    cliente, tenant_pronto, sefaz, monkeypatch
) -> None:
    """A prova chega entre o commit da nota em EPEC e o envio do evento: 409 com a referência, e não o 504 da queda."""
    from app.contingencia import nfe as contingencia_nfe

    normal = pedido(ambiente="homologacao")
    sefaz.envio = recusa("203")
    await emitir(cliente, tenant_pronto, "nfe", normal)
    a = normal["referencia"]
    original = contingencia_nfe.conferir_documento_e_soltar

    async def depois_da_prova(*args: Any) -> None:
        await gravar_no_documento(a, **PROVA)
        await original(*args)

    monkeypatch.setattr(contingencia_nfe, "conferir_documento_e_soltar", depois_da_prova)
    corpo = corpo_em_contingencia("nfe", "4", substitui_referencia=a)
    barrada(await emitir(cliente, tenant_pronto, "nfe", corpo), a)
    assert sefaz.quantas("evento") == 0


async def test_na_fila_da_nfce(cliente, tenant_pronto, sefaz) -> None:
    a, b = await _nfe_em_contingencia(cliente, tenant_pronto, sefaz, "nfce", "9")
    antes = sefaz.quantas("envio")
    # A linha é a da primeira, com a data da transmissão dela.
    transmitida = (await _linha()).transmitido_em

    class Transporte:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    async def rodar(horas: int) -> dict[str, int]:
        depois = datetime.now(UTC) + timedelta(hours=horas)
        async with obter_sessionmaker()() as sessao:
            return await regularizacao_nfce.processar_pendentes(
                sessao, transporte_de=lambda _s, _t: Transporte(), relogio=lambda: depois
            )

    await gravar_no_documento(a, **PROVA)
    assert (await rodar(0))["adiadas"] == 1
    linha = await _linha()
    assert linha.status == "pendente" and linha.proxima_tentativa is not None
    assert linha.transmitido_em == transmitida
    assert sefaz.quantas("envio") == antes
    assert (await rota(cliente, tenant_pronto, "nfce", b)).json()["estado"] == "em_contingencia"
    await _cancelar_com_prova(a)
    assert (await rodar(2))["autorizadas"] == 1
    assert sefaz.quantas("envio") == antes + 1


async def test_so_a_tentativa_autorizada_conta_como_a_outra_nota(
    cliente, tenant_pronto, sefaz
) -> None:
    """A que segue em contingência barra a venda, mas não é "a outra nota": não se exige o EPEC por causa dela."""
    a, b = await _nfe_em_contingencia(cliente, tenant_pronto, sefaz, "nfe", "5")
    registro = await registro_de(a)
    assert registro is not None
    async with obter_sessionmaker()() as db:
        assert await venda.outra_autorizada(db, registro) is None
    await gravar_no_documento(b, **PROVA)
    async with obter_sessionmaker()() as db:
        assert await venda.outra_autorizada(db, registro) == b
