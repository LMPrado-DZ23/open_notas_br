"""Pedidos de evento que se cruzam no fim do envio, no simulador de cada modelo.

O primeiro já voltou da rede quando o segundo chega: é aí que um grava o registro enquanto o outro ainda segura o documento
fiscal. Quem cancelou recebe o desfecho dele, e ninguém recebe erro do banco. E o pedido que uma recusa apaga não derruba
quem ainda o usa."""

from __future__ import annotations

import asyncio
import importlib
import re
from contextlib import contextmanager
from datetime import timedelta

import pytest
from app.certificates.cofre import ErroCertificado
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.retorno_de_evento import conteudo_do_pedido
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice, NfeEvento
from app.db.session import obter_engine, obter_sessionmaker
from app.nfe import evento_servico
from sqlalchemy import event, select, update
from sqlalchemy.util import await_only

from tests.contrato_v2_transportes_comum import MODELOS as TRANSPORTES
from tests.contrato_v2_transportes_comum import gravar
from tests.dfe_servicos_comum import DOCUMENTOS
from tests.test_cancelamento_pendente import (
    JUSTIFICATIVA,
    SIMULADORES,
    _circuitos_limpos,
    _Documento,
    rede,
)
from tests.test_onb_040_prova_alheia import (
    REPETIVEIS,
    VINCULACAO_NFE,
    avisos,
    fisco,
)
from tests.venda_comum import PEDIDOS, Venda

__all__ = ["_circuitos_limpos", "avisos", "fisco", "rede"]

SERVICOS = [doc.slug for doc in DOCUMENTOS]
MODELOS = ["nfe", "nfce", *PEDIDOS, *SERVICOS]
#: Os que têm `POST .../eventos/{idempotencia}/reconsultar`.
COM_RECONSULTA = ["nfe", "nfce", "dce", "nf3e", *TRANSPORTES]
ATRASOS = [0, 0.005, 0.01, 0.015, 0.02, 0.025, 0.03, 0.04]


def e_evento(corpo: bytes) -> bool:
    return b"envEvento" in corpo or b"eventoBPe" in corpo or b"<evento" in corpo


def corpo_do_pedido(numero: int, justificativa: int | None = None) -> dict[str, object]:
    texto = f"{JUSTIFICATIVA['justificativa']} {justificativa or numero}"
    return {
        "tipo": "cancelamento",
        "idempotencia": f"cancelar-000{numero}",
        "dados": {"justificativa": texto},
    }


def pedir(vendas: Venda, referencia: str, numero: int, justificativa: int | None = None):
    return vendas.cliente.post(
        f"/v2/{vendas.modelo}/documentos/{referencia}/eventos",
        json=corpo_do_pedido(numero, justificativa),
        headers=vendas.cab,
    )


def simular(monkeypatch, enviar) -> None:
    """`enviar(original, simulador, pedido)` no lugar do envio de todo simulador."""
    for simulador in SIMULADORES:

        async def trocado(self, *, _original=simulador.enviar, **pedido):
            return await enviar(lambda: _original(self, **pedido), pedido["corpo"])

        monkeypatch.setattr(simulador, "enviar", trocado)


@contextmanager
def devagar_com_o_registro():
    """Quem trava a linha do registro demora a seguir: o outro pedido chega à mesma linha."""

    def segurar(conn, cursor, statement, parameters, context, executemany) -> None:
        texto = statement.lower()
        if "from documentos_v2" in texto and "for update" in texto:
            await_only(asyncio.sleep(0.05))

    motor = obter_engine().sync_engine
    event.listen(motor, "after_cursor_execute", segurar)
    try:
        yield
    finally:
        event.remove(motor, "after_cursor_execute", segurar)


@pytest.mark.parametrize("modelo", MODELOS)
async def test_o_segundo_cancelamento_no_fim_do_envio_do_primeiro(
    cliente, tenant_pronto, transporte_falso, monkeypatch, modelo
) -> None:
    vendas = Venda(cliente, tenant_pronto, modelo)
    voltou, envios = asyncio.Event(), []

    async def enviar(original, corpo):
        resposta = await original()
        if e_evento(corpo):
            envios.append(1)
            voltou.set()
        return resposta

    simular(monkeypatch, enviar)

    async def segundo(referencia: str, atraso: float):
        await asyncio.wait_for(voltou.wait(), 30)
        await asyncio.sleep(atraso)
        return await pedir(vendas, referencia, 2)

    async def reconsultar(referencia: str):
        await asyncio.wait_for(voltou.wait(), 30)
        return await cliente.post(
            f"/v2/{modelo}/documentos/{referencia}/reconsultar", headers=vendas.cab
        )

    for atraso in ATRASOS:
        referencia = await vendas.autorizada()
        voltou.clear()
        envios.clear()
        with devagar_com_o_registro():
            primeira, outra, consulta = await asyncio.wait_for(
                asyncio.gather(
                    pedir(vendas, referencia, 1),
                    segundo(referencia, atraso),
                    reconsultar(referencia),
                ),
                60,
            )
        assert primeira.status_code == 201, primeira.text
        assert primeira.json()["estado"] == "registrado", primeira.text
        assert outra.status_code in (201, 409), outra.text
        assert consulta.status_code == 200, consulta.text
        assert len(envios) == 1
        assert (await vendas.ler(referencia))["estado"] == "cancelado"


async def _do_pedido(referencia: str, numero: int) -> list[EventoV2]:
    async with obter_sessionmaker()() as sessao:
        return list(
            await sessao.scalars(
                select(EventoV2)
                .join(DocumentoV2, DocumentoV2.id == EventoV2.documento_id)
                .where(
                    DocumentoV2.referencia == referencia,
                    EventoV2.idempotencia == f"cancelar-000{numero}",
                )
            )
        )


@pytest.mark.parametrize("falha", [CircuitoAberto(1.0), ErroCertificado("o A1 não abriu")])
@pytest.mark.parametrize("modelo", ["bpe", "bpe-tm", "bpe-ta", "dce", *SERVICOS])
async def test_a_recusa_nao_apaga_o_pedido_que_a_repeticao_retomou(
    cliente, tenant_pronto, transporte_falso, monkeypatch, modelo, falha
) -> None:
    """O primeiro envio nem sai (circuito aberto ou certificado) e desfaz o pedido; a repetição dele, no meio, já o retomou e está na rede.
    O pedido é da repetição, que registra o cancelamento."""
    rota = _rota(modelo)
    vendas = Venda(cliente, tenant_pronto, modelo)
    referencia = await vendas.autorizada()
    desfazer = rota.desfazer_tentativa
    na_rede, desfeito = asyncio.Event(), asyncio.Event()
    repeticao: list[asyncio.Task] = []
    envios: list[int] = []

    async def desfazer_depois(*args, **kwargs):
        repeticao.append(asyncio.create_task(pedir(vendas, referencia, 1)))
        await asyncio.wait_for(na_rede.wait(), 30)
        await desfazer(*args, **kwargs)

    async def enviar(original, corpo):
        envios.append(1)
        if len(envios) == 1:
            raise falha
        na_rede.set()
        await asyncio.wait_for(desfeito.wait(), 30)
        return await original()

    monkeypatch.setattr(rota, "desfazer_tentativa", desfazer_depois)
    simular(monkeypatch, enviar)
    primeira = await asyncio.wait_for(pedir(vendas, referencia, 1), 60)
    desfeito.set()
    repetida = await asyncio.wait_for(repeticao[0], 60)
    assert primeira.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO", primeira.text
    assert (repetida.status_code, repetida.json()["estado"]) == (201, "registrado"), repetida.text
    assert [pedido.estado for pedido in await _do_pedido(referencia, 1)] == ["registrado"]
    assert (await vendas.ler(referencia))["estado"] == "cancelado"


@pytest.mark.parametrize("modelo", ["bpe", "bpe-tm", "bpe-ta", "dce", *SERVICOS])
async def test_a_recusa_espera_a_repeticao_que_ja_leu_o_pedido(
    cliente, tenant_pronto, transporte_falso, monkeypatch, modelo
) -> None:
    """A repetição leu o pedido e ainda não gravou a tentativa dela: a recusa espera pela trava do pedido, e não o apaga."""
    rota = _rota(modelo)
    vendas = Venda(cliente, tenant_pronto, modelo)
    referencia = await vendas.autorizada()
    desfazer = rota.desfazer_tentativa
    leu = asyncio.Event()
    repeticao: list[asyncio.Task] = []
    envios: list[int] = []

    def parar_na_leitura(conn, cursor, statement, parameters, context, executemany) -> None:
        if repeticao and not leu.is_set() and "eventos_v2.idempotencia = " in statement:
            leu.set()
            await_only(asyncio.sleep(0.5))

    async def desfazer_depois(*args, **kwargs):
        repeticao.append(asyncio.create_task(pedir(vendas, referencia, 1)))
        await asyncio.wait_for(leu.wait(), 30)
        await desfazer(*args, **kwargs)

    async def enviar(original, corpo):
        envios.append(1)
        if len(envios) == 1:
            raise CircuitoAberto(1.0)
        return await original()

    monkeypatch.setattr(rota, "desfazer_tentativa", desfazer_depois)
    simular(monkeypatch, enviar)
    motor = obter_engine().sync_engine
    event.listen(motor, "after_cursor_execute", parar_na_leitura)
    try:
        primeira = await asyncio.wait_for(pedir(vendas, referencia, 1), 60)
        repetida = await asyncio.wait_for(repeticao[0], 60)
    finally:
        event.remove(motor, "after_cursor_execute", parar_na_leitura)
    assert primeira.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO", primeira.text
    assert (repetida.status_code, repetida.json()["estado"]) == (201, "registrado"), repetida.text
    assert (await vendas.ler(referencia))["estado"] == "cancelado"


@pytest.mark.parametrize("no_meio", ["registrado", "nao_registrado", "retomado"])
@pytest.mark.parametrize("modelo", MODELOS)
async def test_a_recusa_nao_mexe_no_pedido_que_outra_decidiu_ou_retomou(
    cliente, tenant_pronto, transporte_falso, monkeypatch, modelo, no_meio
) -> None:
    """Nada saiu desta requisição, mas o pedido já não é dela: fica como a outra deixou. A resposta só diz que nada foi
    enviado quando isso vale para o pedido."""
    rota = _rota(modelo)
    vendas = Venda(cliente, tenant_pronto, modelo)
    referencia = await vendas.autorizada()
    desfazer = rota.desfazer_tentativa
    deixado: list[EventoV2] = []

    async def desfazer_depois(*args, **kwargs):
        (pedido,) = await _do_pedido(referencia, 1)
        novo = (
            {"created_at": pedido.created_at + timedelta(seconds=1)}
            if no_meio == "retomado"
            else {"estado": no_meio}
        )
        async with obter_sessionmaker()() as outra:
            await outra.execute(update(EventoV2).where(EventoV2.id == pedido.id).values(**novo))
            await outra.commit()
        deixado.extend(await _do_pedido(referencia, 1))
        await desfazer(*args, **kwargs)

    async def enviar(original, corpo):
        raise CircuitoAberto(1.0)

    monkeypatch.setattr(rota, "desfazer_tentativa", desfazer_depois)
    simular(monkeypatch, enviar)
    recusada = await pedir(vendas, referencia, 1)
    esperado = (504 if no_meio == "nao_registrado" else 409, no_meio == "nao_registrado")
    assert (recusada.status_code, "nada foi enviado" in recusada.text) == esperado, recusada.text
    (antes,), (depois,) = deixado, await _do_pedido(referencia, 1)
    assert (depois.estado, depois.created_at) == (antes.estado, antes.created_at)


@pytest.mark.parametrize("do_documento", [False, True], ids=["evento", "documento"])
@pytest.mark.parametrize("modelo", COM_RECONSULTA)
async def test_a_reconsulta_do_pedido_apagado_no_meio_responde_que_ele_nao_existe(
    cliente, tenant_pronto, transporte_falso, monkeypatch, modelo, do_documento
) -> None:
    """Quem perguntou pelo evento recebe 404; quem perguntou pela nota, que existe, recebe o estado dela."""
    vendas = Venda(cliente, tenant_pronto, modelo)
    referencia = await vendas.autorizada()
    na_rede, desfeito = asyncio.Event(), asyncio.Event()
    reconsulta: list[asyncio.Task] = []

    async def enviar(original, corpo):
        if e_evento(corpo):
            evento = "" if do_documento else "/eventos/cancelar-0001"
            url = f"/v2/{modelo}/documentos/{referencia}{evento}/reconsultar"
            reconsulta.append(asyncio.create_task(cliente.post(url, headers=vendas.cab)))
            await asyncio.wait_for(na_rede.wait(), 30)
            raise CircuitoAberto(1.0)
        na_rede.set()
        await asyncio.wait_for(desfeito.wait(), 30)
        return await original()

    simular(monkeypatch, enviar)
    recusada = await asyncio.wait_for(pedir(vendas, referencia, 1), 60)
    desfeito.set()
    resposta = await asyncio.wait_for(reconsulta[0], 60)
    assert recusada.json()["pode_ter_sido_processada"] is False, recusada.text
    assert await _do_pedido(referencia, 1) == []
    if do_documento:
        assert (resposta.status_code, resposta.json()["estado"]) == (200, "autorizado")
    else:
        assert (resposta.status_code, resposta.json()["codigo"]) == (404, "EVENTO_NAO_ENCONTRADO")
    assert (await vendas.ler(referencia))["estado"] == "autorizado"


async def test_o_pedido_desfeito_nao_encerra_a_reconsulta_dos_outros(
    cliente, tenant_pronto, transporte_falso, monkeypatch
) -> None:
    """Dois cancelamentos sem desfecho: o primeiro sumiu, o segundo ainda é consultado, e o erro dele chega a quem pediu."""
    rota = _rota("dce")
    vendas = Venda(cliente, tenant_pronto, "dce")
    referencia = await vendas.autorizada()
    async with obter_sessionmaker()() as db:
        registro = await db.scalar(select(DocumentoV2).where(DocumentoV2.referencia == referencia))
        registro.estado = "cancelamento_pendente"
        for numero in (1, 2):
            db.add(
                EventoV2(
                    tenant_id=registro.tenant_id,
                    documento_id=registro.id,
                    tipo="cancelamento",
                    idempotencia=f"cancelar-000{numero}",
                    hash_pedido="0" * 64,
                    estado="situacao_incerta",
                    created_at=registro.created_at + timedelta(seconds=numero),
                )
            )
        await db.commit()
    consultados = []

    async def reconsultar(referencia, idempotencia, tenant, db, transporte_real):
        consultados.append((idempotencia, tenant.id))
        await db.scalar(select(EventoV2.id).limit(1))  # a real lê o pedido antes de recusar
        raise ErroDeCliente(
            CodigoErro.EVENTO_NAO_ENCONTRADO
            if len(consultados) == 1
            else CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO
        )

    monkeypatch.setattr(rota, "reconsultar_evento", reconsultar)
    resposta = await cliente.post(
        f"/v2/dce/documentos/{referencia}/reconsultar", headers=vendas.cab
    )
    assert resposta.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO", resposta.text
    assert [idempotencia for idempotencia, _ in consultados] == ["cancelar-0001", "cancelar-0002"]


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_a_recusa_grava_o_pedido_depois_do_documento_e_do_registro(
    cliente, tenant_pronto, transporte_falso, monkeypatch, modelo
) -> None:
    """A reconsulta do evento trava documento, registro e pedido. A recusa do autorizador chega na mesma hora: gravado o
    pedido antes de travar as linhas, os dois se esperariam."""
    vendas = Venda(cliente, tenant_pronto, modelo)
    referencia = await vendas.autorizada()
    na_rede, gravou = asyncio.Event(), asyncio.Event()
    reconsulta: list[asyncio.Task] = []

    async def recusar(*args, **kwargs):
        url = f"/v2/{modelo}/documentos/{referencia}/eventos/cancelar-0001/reconsultar"
        reconsulta.append(asyncio.create_task(cliente.post(url, headers=vendas.cab)))
        await asyncio.wait_for(na_rede.wait(), 30)
        raise evento_servico.EventoRecusado("580", "Rejeicao: recusado")

    async def enviar(original, corpo):
        na_rede.set()
        await asyncio.wait_for(gravou.wait(), 30)
        return await original()

    def parar_na_gravacao(conn, cursor, statement, parameters, context, executemany) -> None:
        if na_rede.is_set() and not gravou.is_set() and statement.startswith("UPDATE eventos_v2"):
            gravou.set()
            await_only(asyncio.sleep(0.5))

    monkeypatch.setattr(evento_servico, "registrar", recusar)
    simular(monkeypatch, enviar)
    motor = obter_engine().sync_engine
    event.listen(motor, "after_cursor_execute", parar_na_gravacao)
    try:
        recusada = await asyncio.wait_for(pedir(vendas, referencia, 1), 60)
        resposta = await asyncio.wait_for(reconsulta[0], 60)
    finally:
        event.remove(motor, "after_cursor_execute", parar_na_gravacao)
    assert recusada.json()["estado"] == "rejeitado", recusada.text
    assert (resposta.status_code, resposta.json()["estado"]) == (200, "rejeitado"), resposta.text
    assert (await vendas.ler(referencia))["estado"] == "autorizado"


def _rota(modelo: str):
    modelo = modelo.split("-")[0] if modelo.startswith("bpe") else modelo
    if modelo in ("nfe", "nfce"):
        return importlib.import_module("app.api.v2.documentos")
    if modelo in TRANSPORTES:
        return importlib.import_module("app.api.v2.transportes")
    if modelo in SERVICOS:
        return importlib.import_module("app.dfe_servicos.v2")
    return importlib.import_module(f"app.api.v2.{modelo}")


@pytest.mark.parametrize("modelo", ["bpe", "dce", "nf3e", *TRANSPORTES, *SERVICOS])
async def test_o_evento_de_outro_pedido_vem_com_ja_existia(
    cliente, tenant_pronto, transporte_falso, monkeypatch, modelo
) -> None:
    """O segundo passou da conferência do estado com o primeiro ainda na rede e chega ao serviço depois dele: recebe o
    evento que o primeiro enviou, com a justificativa do primeiro, e a resposta diz isso."""
    vendas = Venda(cliente, tenant_pronto, modelo)
    referencia = await vendas.autorizada()
    primeira = await pedir(vendas, referencia, 1)
    monkeypatch.setattr(_rota(modelo), "evento_cabe", lambda *_: True)
    # Estes recusam a outra justificativa; os demais devolvem o evento registrado.
    compara = modelo == "bpe" or modelo in SERVICOS
    segunda = await pedir(vendas, referencia, 2, 1 if compara else None)
    assert (primeira.status_code, segunda.status_code) == (201, 201), segunda.text
    assert (primeira.json()["ja_existia"], segunda.json()["ja_existia"]) == (False, True)
    assert primeira.json()["prova_evento"] == segunda.json()["prova_evento"]


@pytest.mark.parametrize("modelo", ["bpe", "dce", *SERVICOS])
async def test_o_evento_do_proprio_pedido_nao_vem_com_ja_existia(
    cliente, tenant_pronto, transporte_falso, modelo
) -> None:
    """O processo caiu depois de o serviço gravar a prova e antes de o pedido fechar: a repetição fecha o mesmo pedido."""
    vendas = Venda(cliente, tenant_pronto, modelo)
    referencia = await vendas.autorizada()
    assert (await pedir(vendas, referencia, 1)).status_code == 201
    async with obter_sessionmaker()() as sessao:
        (pedido,) = await _do_pedido(referencia, 1)
        await sessao.execute(
            update(EventoV2).where(EventoV2.id == pedido.id).values(estado="situacao_incerta")
        )
        await sessao.commit()
    repetida = await pedir(vendas, referencia, 1)
    assert (repetida.status_code, repetida.json()["estado"]) == (201, "registrado"), repetida.text
    assert repetida.json()["ja_existia"] is False


async def _registrados() -> list[tuple[str, int]]:
    """Cada pedido registrado e a sequência do evento dele, que tem prova e o conteúdo que ele mandou."""
    async with obter_sessionmaker()() as sessao:
        pares = (
            await sessao.execute(
                select(EventoV2, NfeEvento)
                .join(NfeEvento, NfeEvento.id == EventoV2.nfe_evento_id)
                .where(EventoV2.estado == "registrado")
                .order_by(EventoV2.idempotencia)
            )
        ).all()
    assert all(linha.proc_evento and conteudo_do_pedido(pedido, linha) for pedido, linha in pares)
    return [(pedido.idempotencia, linha.sequencia) for pedido, linha in pares]


@pytest.mark.parametrize(
    ("modelo", "tipo", "um", "outro"),
    [
        *((modelo, *caso) for modelo, caso in REPETIVEIS.items()),
        ("nfe", *VINCULACAO_NFE),
        ("nfce", *VINCULACAO_NFE),
    ],
    ids=str,
)
async def test_dois_eventos_diferentes_ao_mesmo_tempo_saem_os_dois_uma_vez_cada(
    cliente, tenant_pronto, rede, fisco, avisos, modelo, tipo, um, outro
) -> None:
    """Duas conexões, dois eventos de conteúdo diferente no mesmo documento. O que chega com o outro na rede pode ouvir "em
    andamento" e repetir; nenhum recebe erro do banco, se perde ou é registrado duas vezes."""
    for _ in range(3):
        documento = _Documento(cliente, tenant_pronto, modelo)
        await documento.emitir()
        await gravar("DELETE FROM eventos_v2")
        await gravar("DELETE FROM nfe_eventos")
        fisco.eventos.clear()
        avisos.clear()

        async def ate_registrar(dados, idempotencia: str) -> None:
            for _ in range(40):
                feito = await documento.pedir(tipo, dados, idempotencia)  # noqa: B023
                if feito.status_code != 409:
                    break
                assert feito.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO", feito.text
                await asyncio.sleep(0.05)
            assert (feito.status_code, feito.json()["estado"]) == (201, "registrado"), feito.text

        with devagar_com_o_registro():
            await asyncio.wait_for(
                asyncio.gather(
                    ate_registrar(um, "evento-0001"), ate_registrar(outro, "evento-0002")
                ),
                60,
            )
        registrados = await _registrados()
        assert [idempotencia for idempotencia, _ in registrados] == ["evento-0001", "evento-0002"]
        assert sorted(sequencia for _, sequencia in registrados) == [1, 2]
        assert len(fisco.eventos) == 2
        assert avisos.count("evento.registrado") == 2


#: Pares (demora da resposta do envio, demora da resposta da consulta), em segundos: quem termina primeiro muda de rodada
#: para rodada. `None`: a do envio só chega depois de terminada a consulta, seja qual for a velocidade da máquina.
CRUZAMENTOS = [(None, 0), (0, 0), (0, 0.02), (0.01, 0), (0.01, 0.03), (0.03, 0.01), (0, 0.06)]


@pytest.mark.parametrize(
    ("modelo", "porta", "tipo"),
    [
        (modelo, porta, tipo)
        for modelo in MODELOS
        for porta in ("evento", "documento")
        for tipo in ("cancelamento", "repetivel")
        if (porta == "documento" or modelo in COM_RECONSULTA)
        and (tipo == "cancelamento" or modelo in REPETIVEIS)
    ],
)
async def test_o_envio_e_a_reconsulta_ao_mesmo_tempo_registram_e_avisam_uma_vez(
    cliente, tenant_pronto, rede, fisco, avisos, monkeypatch, modelo, porta, tipo
) -> None:
    """O autorizador já registrou o evento; a resposta dele e a da consulta chegam em qualquer ordem. Um evento, com a
    prova, um aviso, e ninguém recebe erro do banco. Se a consulta termina antes, o envio pode responder que outra
    requisição concluiu o evento, e a repetição o devolve."""
    pedido = (tipo, JUSTIFICATIVA) if tipo == "cancelamento" else REPETIVEIS[modelo][:2]
    na_rede, consultado, demora = asyncio.Event(), asyncio.Event(), [0.0, 0.0]

    async def enviar(original, corpo):
        resposta = await original()
        if e_evento(corpo):
            na_rede.set()
            await (consultado.wait() if demora[0] is None else asyncio.sleep(demora[0]))
        else:
            await asyncio.sleep(demora[1])
        return resposta

    simular(monkeypatch, enviar)
    vendas = Venda(cliente, tenant_pronto, modelo)
    for demora[:] in CRUZAMENTOS:
        documento = _Documento(cliente, tenant_pronto, modelo)
        documento.referencia = await vendas.autorizada()
        await gravar("DELETE FROM eventos_v2")
        await gravar("DELETE FROM nfe_eventos")
        fisco.eventos.clear()
        avisos.clear()
        na_rede.clear()
        consultado.clear()

        async def reconsultar():
            await asyncio.wait_for(na_rede.wait(), 30)
            evento = "/eventos/evento-0001" if porta == "evento" else ""
            try:
                return await cliente.post(
                    f"{documento.rota}{evento}/reconsultar",  # noqa: B023
                    headers=documento.cab,  # noqa: B023
                )
            finally:
                consultado.set()

        feito, lido = await asyncio.wait_for(
            asyncio.gather(documento.pedir(*pedido, "evento-0001"), reconsultar()), 60
        )
        assert lido.status_code == 200, lido.text
        if feito.status_code == 409:
            assert feito.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO", feito.text
            feito = await documento.pedir(*pedido, "evento-0001")
            assert feito.status_code == 200, feito.text
        else:
            assert feito.status_code == 201, feito.text
        assert feito.json()["estado"] == "registrado", feito.text
        assert await _registrados() == [("evento-0001", 1)]
        assert avisos.count("evento.registrado") == 1
        if tipo == "cancelamento":
            assert await documento.estado() == "cancelado"
            assert avisos.count("cancelado") == 1


@pytest.mark.parametrize("resposta_do_envio", ["registrado", "recusado"])
@pytest.mark.parametrize(
    "pedido", [("cancelamento", None), VINCULACAO_NFE[:2]], ids=["cancelamento", "vinculacao"]
)
@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_a_resposta_que_chega_depois_da_reconsulta_nao_regrava_o_pedido(
    cliente, tenant_pronto, rede, fisco, avisos, monkeypatch, modelo, pedido, resposta_do_envio
) -> None:
    """A reconsulta registrou o evento e avisou enquanto a resposta do envio vinha: seja ela qual for, vale o registro."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    avisos.clear()
    original, reconsultas = fisco.responde, []

    async def responde(corpo: bytes, resposta: bytes) -> bytes:
        resposta = await original(corpo, resposta)
        if not e_evento(corpo) or reconsultas:
            return resposta
        reconsultas.append(1)
        lido = await cliente.post(
            f"{documento.rota}/eventos/evento-0001/reconsultar", headers=documento.cab
        )
        assert lido.status_code == 200 and lido.json()["estado"] == "registrado", lido.text
        if resposta_do_envio == "recusado":
            resposta = re.sub(rb"<nProt>\d+</nProt>", b"", resposta)
            resposta = resposta.replace(b"<cStat>135<", b"<cStat>999<")
        return resposta

    monkeypatch.setattr(fisco, "responde", responde)
    feito = await documento.pedir(*pedido, "evento-0001")
    if pedido[0] == "vinculacao_pagamento":
        # Aqui a linha já concluída encerra o envio, e a repetição devolve o que a reconsulta gravou.
        assert feito.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO", feito.text
        feito = await documento.pedir(*pedido, "evento-0001")
    assert feito.is_success and feito.json()["estado"] == "registrado", feito.text
    assert await _registrados() == [("evento-0001", 1)]
    assert [aviso for aviso in avisos if aviso.startswith("evento.")] == ["evento.registrado"]


@pytest.mark.parametrize(
    "pedido", [("cancelamento", None), VINCULACAO_NFE[:2]], ids=["cancelamento", "vinculacao"]
)
@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_o_certificado_que_nao_abre_deixa_a_idempotencia_livre(
    cliente, tenant_pronto, transporte_falso, monkeypatch, modelo, pedido
) -> None:
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    falhas = [ErroCertificado("o A1 não abriu")]

    async def enviar(original, corpo):
        if falhas:
            raise falhas.pop()
        return await original()

    simular(monkeypatch, enviar)
    recusado = await documento.pedir(*pedido, "evento-0001")
    assert recusado.status_code >= 400 and "estado" not in recusado.json(), recusado.text
    assert await documento.estado() == "autorizado"
    feito = await documento.pedir(*pedido, "evento-0001")
    assert (feito.status_code, feito.json()["estado"]) == (201, "registrado"), feito.text


@pytest.mark.parametrize(
    ("modelo", "porta"),
    [(modelo, "documento") for modelo in MODELOS]
    + [(modelo, "evento") for modelo in COM_RECONSULTA],
)
async def test_a_resposta_perdida_depois_da_reconsulta_nao_avisa_o_cancelamento_de_novo(
    cliente, tenant_pronto, rede, fisco, avisos, modelo, porta
) -> None:
    """A reconsulta trouxe a prova, gravou e avisou; o envio, sem a resposta dele, relê o documento já cancelado. O 504 segue
    dizendo que o evento pode ter sido registrado, a repetição o devolve, e a fatura fica fechada."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    documento.referencia = await Venda(cliente, tenant_pronto, modelo).autorizada()
    async with obter_sessionmaker()() as sessao:
        nota = await sessao.scalar(
            select(FiscalDocument)
            .join(DocumentoV2, DocumentoV2.fiscal_document_id == FiscalDocument.id)
            .where(DocumentoV2.referencia == documento.referencia)
        )
        fatura = Invoice(
            tenant_id=nota.tenant_id,
            idempotency_key=f"fatura-{documento.referencia}",
            status=StatusFatura.AUTORIZADA,
            tipo_documento=nota.tipo_documento,
            valor_servico=1,
            descricao_servico="Venda",
        )
        sessao.add(fatura)
        await sessao.flush()
        nota.invoice_id = fatura.id
        await sessao.commit()
    avisos.clear()
    evento = "/eventos/evento-0001" if porta == "evento" else ""

    async def reconsultar() -> None:
        lido = await cliente.post(f"{documento.rota}{evento}/reconsultar", headers=documento.cab)
        assert lido.status_code == 200, lido.text

    fisco.registrado, fisco.falha = reconsultar, TimeoutError("sem resposta")
    perdido = await documento.pedir(idempotencia="evento-0001")
    if perdido.is_success:
        # NFCom, NFAg e NFGás: a linha que a reconsulta fechou já responde o envio.
        assert perdido.json()["estado"] == "registrado", perdido.text
    else:
        assert perdido.json()["pode_ter_sido_processada"] is True, perdido.text
    assert await documento.estado() == "cancelado"
    repetido = await documento.pedir(idempotencia="evento-0001")
    assert repetido.is_success and repetido.json()["estado"] == "registrado", repetido.text
    assert (avisos.count("cancelado"), avisos.count("evento.registrado")) == (1, 1)
    async with obter_sessionmaker()() as sessao:
        situacao = await sessao.scalar(select(Invoice.status).where(Invoice.id == fatura.id))
    # Bilhete e transporte não têm fatura: a daqui fica como estava.
    sem_fatura = modelo in TRANSPORTES or modelo.startswith("bpe")
    assert situacao is (StatusFatura.AUTORIZADA if sem_fatura else StatusFatura.CANCELADA)
