"""Repetição simultânea, queda no meio e disputa pelo mesmo evento, nos eventos da NF-e com leiaute próprio.

Um pedido (`idempotencia`) tem no máximo uma sequência viva no autorizador. O dublê daqui registra como o autorizador: a mesma
chave, tipo e sequência duas vezes é 573, e o segundo insucesso ou comprovante sem cancelar o primeiro é 825. O banco é o
PostgreSQL de verdade, com requisições simultâneas de verdade.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from app.api.v2 import documentos
from app.core import idempotencia
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.session import obter_engine, obter_sessionmaker
from app.nfe import evento_servico
from sqlalchemy import event, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.util import await_only

from tests import test_contrato_v2_ator_interessado as ator
from tests import test_contrato_v2_comprovante_entrega as comprovante
from tests import test_contrato_v2_econf as econf
from tests import test_contrato_v2_insucesso_entrega as insucesso
from tests import test_contrato_v2_prorrogacao as prorrogacao
from tests.contrato_v2_comum import evento_enviado, referencia
from tests.test_contrato_v2_ator_interessado import nacional
from tests.test_contrato_v2_econf import (
    _circuitos_limpos,
    _pedir,
    _proc,
    _reconsultar,
    _rede_sem_trava_estrita,
    _tag,
    enderecos,
    sefaz,
)
from tests.test_contrato_v2_prorrogacao import ufs

__all__ = [
    "_circuitos_limpos",
    "_rede_sem_trava_estrita",
    "enderecos",
    "nacional",
    "sefaz",
    "ufs",
]


#: Tipo → o corpo do pedido, dada a chave da nota.
PEDIDOS = {
    "conciliacao_financeira": lambda chave: econf._econf(),
    "insucesso_entrega": insucesso._insucesso,
    "comprovante_entrega": comprovante._comprovante,
    "ator_interessado": lambda chave: ator._ator(),
    "prorrogacao_1_prazo": lambda chave: prorrogacao._prorrogar("1"),
    "prorrogacao_2_prazo": lambda chave: prorrogacao._prorrogar("2"),
}
#: Cancelamento → o evento que ele cancela e o corpo, dado o protocolo dele.
CANCELAMENTOS = {
    "cancelamento_conciliacao": ("conciliacao_financeira", econf._cancelar),
    "cancelamento_insucesso": ("insucesso_entrega", insucesso._cancelar),
    "cancelamento_comprovante": ("comprovante_entrega", comprovante._cancelar),
    "cancelamento_prorrogacao_1": (
        "prorrogacao_1_prazo",
        lambda protocolo: prorrogacao._cancelar("1", protocolo),
    ),
    "cancelamento_prorrogacao_2": (
        "prorrogacao_2_prazo",
        lambda protocolo: prorrogacao._cancelar("2", protocolo),
    ),
}
TIPOS = [*PEDIDOS, *CANCELAMENTOS]
ATRASOS = (0, 0, 0.02, 0.05, 0.1, 0.15, 0.2, 0.3)


@pytest.fixture
def autorizador(sefaz, transporte_falso):
    """O dublê com memória: `registrados` conta cada (chave, tipo, sequência) aceito."""
    sefaz.registrados = Counter()
    sefaz.latencia = 0.0

    async def responder(*, url, corpo, timeout_s):
        if b"<envEvento" not in corpo:
            return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)
        enviado = evento_enviado(corpo)
        chave, tipo = _tag(enviado, "chNFe"), _tag(enviado, "tpEvento")
        alvo = (chave, tipo, int(_tag(enviado, "nSeqEvento")))
        ativos = sum(1 for c, t, _ in sefaz.registrados if (c, t) == (chave, tipo)) - sum(
            1 for c, t, _ in sefaz.registrados if (c, t) == (chave, str(int(tipo) + 1))
        )
        if not sefaz.respostas:
            if alvo in sefaz.registrados:
                sefaz.respostas = ["573"]
            elif tipo in {"110130", "110192"} and ativos:
                sefaz.respostas = ["825"]
        previsto = sefaz.respostas[0] if sefaz.respostas else "135"
        if previsto == "135":
            sefaz.registrados[alvo] += 1
        resposta = await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)
        await asyncio.sleep(sefaz.latencia)
        return resposta

    transporte_falso["impl"] = responder
    return sefaz


async def _nota(cliente, tenant) -> tuple[str, str]:
    """NF-e de São Paulo, que recebe todos os eventos."""
    return await prorrogacao._remessa(cliente, tenant)


async def _preparar(cliente, tenant, tipo: str, nota: tuple[str, str]) -> dict:
    """O corpo do pedido de `tipo`; no cancelamento, depois de registrar o evento a cancelar."""
    ref, chave = nota
    if tipo in PEDIDOS:
        return PEDIDOS[tipo](chave)
    cancelado, montar = CANCELAMENTOS[tipo]
    original = await _pedir(cliente, tenant, ref, PEDIDOS[cancelado](chave))
    assert original.json()["estado"] == "registrado", original.text
    return montar(original.json()["prova_evento"]["nProt"])


async def _avisos(sessao_db) -> tuple[int, int]:
    """Quantos avisos saíram e quantos eventos registrados a trilha tem."""
    avisos = await sessao_db.scalar(select(func.sum(DocumentoV2.sequencia_aviso)))
    trilha = await sessao_db.scalar(
        select(func.count())
        .select_from(AuditoriaEvento)
        .where(
            AuditoriaEvento.acao.in_(("v2.nfe.evento", "v2.nfe.evento.reconsultar")),
            AuditoriaEvento.resultado == "registrado",
        )
    )
    await sessao_db.rollback()
    return avisos, trilha


def _a_mais(antes: tuple[int, int], agora: tuple[int, int]) -> tuple[int, int]:
    return agora[0] - antes[0], agora[1] - antes[1]


async def _linhas(sessao_db, tipo_evento: str) -> list[tuple]:
    linhas = (
        await sessao_db.execute(
            select(NfeEvento.sequencia, NfeEvento.cstat, NfeEvento.protocolo_evento)
            .where(NfeEvento.tipo_evento == tipo_evento)
            .order_by(NfeEvento.sequencia)
        )
    ).all()
    await sessao_db.rollback()
    return [tuple(linha) for linha in linhas]


def _conferir_fechado(resposta, sequencia: int) -> str:
    """A repetição depois de tudo: o mesmo evento, com o protocolo."""
    saida = resposta.json()
    assert resposta.status_code == 200, resposta.text
    assert (saida["estado"], saida["sequencia"], saida["rejeicao"]) == (
        "registrado",
        sequencia,
        None,
    )
    assert saida["prova_evento"]["nProt"]
    return saida["prova_evento"]["nProt"]


def _manda_repetir(resposta) -> None:
    saida = resposta.json()
    assert (resposta.status_code, saida["codigo"]) == (409, "IDEMPOTENCIA_EM_ANDAMENTO")
    assert saida["retryable"] is True
    assert "repita a mesma requisição" in saida["proxima_acao"]


# ------------------------------------------------------------------ o mesmo pedido, ao mesmo tempo


@pytest.mark.parametrize("tipo", TIPOS)
@pytest.mark.parametrize("latencia", [0.0, 0.15])
async def test_oito_pares_simultaneos_registram_um_evento_cada(
    cliente, tenant_pronto, nacional, autorizador, sessao_db, tipo, latencia
) -> None:
    for atraso in ATRASOS:
        nota = await _nota(cliente, tenant_pronto)
        corpo = await _preparar(cliente, tenant_pronto, tipo, nota)
        autorizador.registrados.clear()
        if tipo not in PEDIDOS:
            autorizador.registrados[(nota[1], "de-antes", 1)] = 1
        antes = sum(autorizador.registrados.values())
        autorizador.latencia = latencia

        async def segundo(ref=nota[0], corpo=corpo, atraso=atraso):
            await asyncio.sleep(atraso)
            return await _pedir(cliente, tenant_pronto, ref, corpo)

        par = await asyncio.gather(_pedir(cliente, tenant_pronto, nota[0], corpo), segundo())
        assert sum(autorizador.registrados.values()) - antes == 1, (atraso, autorizador.registrados)
        for resposta in par:
            saida = resposta.json()
            assert (resposta.status_code, saida.get("estado"), saida.get("codigo")) in {
                (201, "registrado", None),
                (200, "registrado", None),
                (409, None, "IDEMPOTENCIA_EM_ANDAMENTO"),
            }, (atraso, resposta.text)
        assert any(resposta.status_code < 300 for resposta in par)
        autorizador.latencia = 0.0
        _conferir_fechado(await _pedir(cliente, tenant_pronto, nota[0], corpo), 1)
        assert sum(autorizador.registrados.values()) - antes == 1


async def test_rajada_de_repeticoes_e_reconsultas_nao_trava_nem_duplica(
    cliente, tenant_pronto, nacional, autorizador, sessao_db
) -> None:
    """Quatro repetições e duas reconsultas juntas, com o desfecho sendo gravado: as travas têm uma ordem só."""
    ref, _ = await _nota(cliente, tenant_pronto)
    antes = await _avisos(sessao_db)
    for rodada, atraso in enumerate(ATRASOS, start=1):
        corpo = econf._econf()

        async def repetir(vez: int, pedir=_pedir, corpo=corpo, atraso=atraso):
            await asyncio.sleep(atraso * vez / 3)
            return await pedir(cliente, tenant_pronto, ref, corpo)

        respostas = await asyncio.gather(
            *(repetir(vez) for vez in range(4)),
            *(repetir(vez, _reconsultar) for vez in (1, 3)),
        )
        assert {r.status_code for r in respostas} <= {200, 201, 404, 409}, [
            r.text for r in respostas
        ]
        _conferir_fechado(await _pedir(cliente, tenant_pronto, ref, corpo), rodada)
        assert sum(autorizador.registrados.values()) == rodada
    assert _a_mais(antes, await _avisos(sessao_db)) == (len(ATRASOS), len(ATRASOS))


@pytest.mark.parametrize("tipo", TIPOS)
async def test_a_repeticao_com_a_primeira_na_rede_nao_abre_outra_sequencia(
    cliente, tenant_pronto, nacional, autorizador, transporte_falso, sessao_db, monkeypatch, tipo
) -> None:
    """A segunda requisição leu o pedido com a primeira na rede, e a primeira termina antes de a segunda reservar."""
    ref, chave = await _nota(cliente, tenant_pronto)
    corpo = await _preparar(cliente, tenant_pronto, tipo, (ref, chave))
    antes = sum(autorizador.registrados.values())
    na_rede, solta = asyncio.Event(), asyncio.Event()
    responder = transporte_falso["impl"]

    async def lenta(**kwargs):
        if not na_rede.is_set():
            na_rede.set()
            await solta.wait()
        return await responder(**kwargs)

    transporte_falso["impl"] = lenta
    primeira = asyncio.create_task(_pedir(cliente, tenant_pronto, ref, corpo))
    await na_rede.wait()
    original = documentos._certificado_ativo

    async def abre_o_certificado(db, tenant):
        certificado = await original(db, tenant)
        solta.set()
        await primeira
        return certificado

    with monkeypatch.context() as troca:
        troca.setattr(documentos, "_certificado_ativo", abre_o_certificado)
        repetida = await _pedir(cliente, tenant_pronto, ref, corpo)
    solta.set()
    assert (await primeira).json()["estado"] == "registrado"
    assert (repetida.status_code, repetida.json()["codigo"]) == (409, "IDEMPOTENCIA_EM_ANDAMENTO")
    _manda_repetir(repetida)
    assert sum(autorizador.registrados.values()) - antes == 1


async def test_a_espera_esgotada_pela_trava_manda_repetir(
    cliente, tenant_pronto, nacional, autorizador, sessao_db, monkeypatch
) -> None:
    ref, _ = await _nota(cliente, tenant_pronto)
    corpo = econf._econf()
    registro = await sessao_db.scalar(select(DocumentoV2).where(DocumentoV2.referencia == ref))
    await idempotencia.travar(
        sessao_db, registro.tenant_id, f"v2ev:{registro.id}:{corpo['idempotencia']}"
    )
    monkeypatch.setattr(idempotencia, "ESPERA_MAXIMA_S", 0.0)
    _manda_repetir(await _pedir(cliente, tenant_pronto, ref, corpo))
    await sessao_db.rollback()
    assert (await _pedir(cliente, tenant_pronto, ref, corpo)).json()["estado"] == "registrado"


# ------------------------------------------------------------------ queda e repetição entre os dois commits


@pytest.mark.parametrize("tipo", TIPOS)
async def test_a_queda_depois_da_prova_fecha_na_repeticao_sem_rede(
    cliente, tenant_pronto, nacional, autorizador, sessao_db, monkeypatch, tipo
) -> None:
    ref, chave = await _nota(cliente, tenant_pronto)
    corpo = await _preparar(cliente, tenant_pronto, tipo, (ref, chave))
    avisos = await _avisos(sessao_db)

    async def cai(*args, **kwargs):
        raise RuntimeError("o processo caiu entre os dois commits")

    with monkeypatch.context() as troca:
        troca.setattr(documentos, "reler_com_trava", cai)
        with pytest.raises(RuntimeError, match="entre os dois commits"):
            await _pedir(cliente, tenant_pronto, ref, corpo)
    enviados = len(autorizador.eventos)
    tipo_evento = _tag(autorizador.eventos[-1][1], "tpEvento")
    linhas = await _linhas(sessao_db, tipo_evento)
    assert [linha[:2] for linha in linhas] == [(1, "135")]
    estado = await sessao_db.scalar(
        select(EventoV2.estado).where(EventoV2.idempotencia == corpo["idempotencia"])
    )
    await sessao_db.rollback()
    assert estado == "situacao_incerta"

    repetida = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert _conferir_fechado(repetida, 1) == linhas[0][2]
    assert repetida.json()["ja_existia"] is True
    _conferir_fechado(await _pedir(cliente, tenant_pronto, ref, corpo), 1)
    assert len(autorizador.eventos) == enviados
    assert await _linhas(sessao_db, tipo_evento) == linhas
    assert _a_mais(avisos, await _avisos(sessao_db)) == (1, 1)


@pytest.mark.parametrize("tipo", TIPOS)
async def test_a_queda_antes_de_cada_commit_nao_perde_nem_duplica(
    cliente, tenant_pronto, nacional, autorizador, sessao_db, monkeypatch, tipo
) -> None:
    """O processo morre antes do 1º commit, do 2º e assim por diante: a repetição sempre chega a um evento só, na sequência 1."""
    original = AsyncSession.commit
    quedas: list[int] = []
    while True:
        ref, chave = await _nota(cliente, tenant_pronto)
        corpo = await _preparar(cliente, tenant_pronto, tipo, (ref, chave))
        antes, avisos = sum(autorizador.registrados.values()), await _avisos(sessao_db)
        feitos, morto, antes_do = 0, False, len(quedas)

        async def commit(sessao, *, antes_do=antes_do):
            nonlocal feitos, morto
            if morto or feitos == antes_do:
                # Morto, o processo não grava mais nada, nem o que o tratamento do erro tentaria.
                morto = True
                raise RuntimeError("o processo morreu")
            feitos += 1
            await original(sessao)

        with monkeypatch.context() as troca:
            troca.setattr(AsyncSession, "commit", commit)
            with contextlib.suppress(Exception):
                resposta = await _pedir(cliente, tenant_pronto, ref, corpo)
        if not morto:
            assert resposta.json()["estado"] == "registrado", resposta.text
            break
        # A reserva da tentativa morta vence, e a consulta da nota lista o que foi registrado.
        await sessao_db.execute(
            update(NfeEvento)
            .where(NfeEvento.reservado_ate.is_not(None))
            .values(reservado_ate=datetime.now(UTC) - timedelta(seconds=1))
        )
        await sessao_db.commit()
        registrou = sum(autorizador.registrados.values()) - antes
        quedas.append(registrou)
        autorizador.listados = (_proc(autorizador.eventos[-1][1]),) if registrou else ()
        repetida = await _pedir(cliente, tenant_pronto, ref, corpo)
        assert (repetida.json().get("estado"), repetida.json().get("sequencia")) == (
            "registrado",
            1,
        ), (quedas, repetida.text)
        _conferir_fechado(await _pedir(cliente, tenant_pronto, ref, corpo), 1)
        assert sum(autorizador.registrados.values()) - antes == 1
        assert _a_mais(avisos, await _avisos(sessao_db)) == (1, 1)
    # Duas antes da rede (a segunda é a da reserva) e duas depois (a da prova e a do pedido fechado).
    assert quedas == [0, 0, 1, 1]


async def test_a_queda_depois_da_prova_fecha_na_reconsulta_sem_rede(
    cliente, tenant_pronto, nacional, autorizador, sessao_db, monkeypatch
) -> None:
    ref, _ = await _nota(cliente, tenant_pronto)
    corpo = econf._econf()
    avisos = await _avisos(sessao_db)

    async def cai(*args, **kwargs):
        raise RuntimeError("caiu")

    with monkeypatch.context() as troca:
        troca.setattr(documentos, "reler_com_trava", cai)
        with pytest.raises(RuntimeError, match="caiu"):
            await _pedir(cliente, tenant_pronto, ref, corpo)
    consultas = len(autorizador.consultas)
    fechada = await _reconsultar(cliente, tenant_pronto, ref, corpo)
    assert fechada.json()["estado"] == "registrado", fechada.text
    _conferir_fechado(await _pedir(cliente, tenant_pronto, ref, corpo), 1)
    assert (len(autorizador.eventos), len(autorizador.consultas)) == (1, consultas)
    assert _a_mais(avisos, await _avisos(sessao_db)) == (1, 1)


async def test_a_queda_depois_da_recusa_deixa_o_pedido_livre_na_mesma_sequencia(
    cliente, tenant_pronto, nacional, autorizador, monkeypatch
) -> None:
    ref, _ = await _nota(cliente, tenant_pronto)
    corpo = econf._econf()

    async def cai(*args, **kwargs):
        raise RuntimeError("caiu")

    autorizador.respostas = ["594"]
    with monkeypatch.context() as troca:
        troca.setattr(documentos, "reler_com_trava", cai)
        with pytest.raises(RuntimeError, match="caiu"):
            await _pedir(cliente, tenant_pronto, ref, corpo)
    repetida = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (repetida.json()["estado"], repetida.json()["sequencia"]) == ("registrado", 1)


@pytest.mark.parametrize(
    ("primeira", "segunda", "final"),
    [
        ("135", None, (201, "registrado")),
        ("594", None, (201, "registrado")),
        (TimeoutError("sem resposta"), None, (201, "registrado")),
        ("594", "594", (201, "rejeitado")),
    ],
)
async def test_a_repeticao_que_chega_entre_os_dois_commits(
    cliente,
    tenant_pronto,
    nacional,
    autorizador,
    sessao_db,
    monkeypatch,
    primeira,
    segunda,
    final,
) -> None:
    """A repetição decide o pedido, e a primeira requisição não escreve por cima do que ela gravou."""
    ref, _ = await _nota(cliente, tenant_pronto)
    corpo = econf._econf()
    avisos = await _avisos(sessao_db)
    original = evento_servico.registrar
    no_meio = []

    async def registrar(*args, **kwargs):
        try:
            return await original(*args, **kwargs)
        finally:
            if not no_meio:
                no_meio.append(None)
                autorizador.respostas = [segunda] if segunda else []
                no_meio[0] = await _pedir(cliente, tenant_pronto, ref, corpo)

    monkeypatch.setattr(evento_servico, "registrar", registrar)
    autorizador.respostas = [primeira]
    resposta = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (resposta.status_code, resposta.json()["estado"]) == final, resposta.text
    assert no_meio[0].json()["estado"] == final[1]
    assert sum(autorizador.registrados.values()) == (0 if segunda else 1)
    assert _a_mais(avisos, await _avisos(sessao_db)) == (1, 0 if segunda else 1)


@pytest.mark.parametrize("desfecho", ["594", TimeoutError("sem resposta")])
async def test_a_repeticao_ainda_na_rede_responde_em_andamento_a_primeira(
    cliente, tenant_pronto, nacional, autorizador, transporte_falso, monkeypatch, desfecho
) -> None:
    ref, _ = await _nota(cliente, tenant_pronto)
    corpo = econf._econf()
    original = evento_servico.registrar
    responder = transporte_falso["impl"]
    na_rede, solta = asyncio.Event(), asyncio.Event()
    repeticao, na_sessao = [], []

    async def lenta(**kwargs):
        na_rede.set()
        await solta.wait()
        return await responder(**kwargs)

    async def registrar(*args, **kwargs):
        try:
            return await original(*args, **kwargs)
        finally:
            if not repeticao:
                # A sessão da primeira segura a linha como ela a deixou, antes da nova reserva.
                na_sessao.extend(args[0].identity_map.values())
                transporte_falso["impl"] = lenta
                repeticao.append(asyncio.create_task(_pedir(cliente, tenant_pronto, ref, corpo)))
                await na_rede.wait()

    monkeypatch.setattr(evento_servico, "registrar", registrar)
    autorizador.respostas = [desfecho]
    primeira = await _pedir(cliente, tenant_pronto, ref, corpo)
    solta.set()
    assert (primeira.status_code, primeira.json()["codigo"]) == (409, "IDEMPOTENCIA_EM_ANDAMENTO")
    assert (await repeticao[0]).json()["estado"] == "registrado"
    assert sum(autorizador.registrados.values()) == 1


@pytest.mark.parametrize("tipo", ["conciliacao_financeira", "cancelamento_insucesso"])
async def test_resposta_ilegivel_fica_sem_desfecho_e_a_repeticao_reenvia_o_mesmo(
    cliente, tenant_pronto, nacional, autorizador, transporte_falso, tipo
) -> None:
    ref, chave = await _nota(cliente, tenant_pronto)
    corpo = await _preparar(cliente, tenant_pronto, tipo, (ref, chave))
    responder = transporte_falso["impl"]

    async def ilegivel(**kwargs):
        return (await responder(**kwargs)).replace(b"retEnvEvento", b"retOutro")

    transporte_falso["impl"] = ilegivel
    resposta = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (resposta.status_code, resposta.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
    assert resposta.json()["pode_ter_sido_processada"] is True
    transporte_falso["impl"] = responder
    enviado, enviados = autorizador.eventos[-1][1], len(autorizador.eventos)
    autorizador.listados = (_proc(enviado),)
    repetida = await _pedir(cliente, tenant_pronto, ref, corpo)
    assert (repetida.status_code, len(autorizador.eventos)) == (201, enviados + 1), repetida.text
    assert repetida.json()["prova_evento"]["nProt"]
    assert (repetida.json()["estado"], repetida.json()["sequencia"]) == ("registrado", 1)
    assert autorizador.eventos[-1][1] == enviado


# ------------------------------------------------------------------ dois pedidos para o mesmo cancelamento


@pytest.mark.parametrize("tipo", CANCELAMENTOS)
async def test_dois_cancelamentos_do_mesmo_evento_guardam_a_prova_do_que_foi_registrado(
    cliente, tenant_pronto, nacional, autorizador, sessao_db, monkeypatch, tipo
) -> None:
    """O segundo conferiu que ninguém tinha cancelado, e o primeiro registrou antes de ele pegar a trava."""
    ref, chave = await _nota(cliente, tenant_pronto)
    um = await _preparar(cliente, tenant_pronto, tipo, (ref, chave))
    outro = {**um, "idempotencia": referencia()}
    original = documentos._certificado_ativo
    feito = []

    async def abre_o_certificado(db, tenant):
        certificado = await original(db, tenant)
        if not feito:
            feito.append(None)
            feito[0] = await _pedir(cliente, tenant_pronto, ref, outro)
        return certificado

    monkeypatch.setattr(documentos, "_certificado_ativo", abre_o_certificado)
    resposta = await _pedir(cliente, tenant_pronto, ref, um)
    enviados = len(autorizador.eventos)
    tipo_evento = _tag(autorizador.eventos[-1][1], "tpEvento")
    protocolo = feito[0].json()["prova_evento"]["nProt"]
    assert (resposta.status_code, resposta.json()["codigo"]) == (
        409,
        "EVENTO_NAO_PERMITIDO_NO_ESTADO",
    )
    assert "já foi cancelado" in resposta.json()["detail"]
    assert await _linhas(sessao_db, tipo_evento) == [(1, "135", protocolo)]
    assert _conferir_fechado(await _pedir(cliente, tenant_pronto, ref, outro), 1) == protocolo
    assert len(autorizador.eventos) == enviados
    # O pedido recusado não ficou gravado: a `idempotencia` dele continua livre.
    lista = await cliente.get(
        f"/v2/nfe/documentos/{ref}/eventos", headers=tenant_pronto["cabecalho"]
    )
    assert um["idempotencia"] not in {item["idempotencia"] for item in lista.json()}


@pytest.mark.parametrize("tipo", CANCELAMENTOS)
async def test_oito_disputas_pelo_mesmo_cancelamento_registram_um(
    cliente, tenant_pronto, nacional, autorizador, sessao_db, tipo
) -> None:
    for atraso in ATRASOS:
        nota = await _nota(cliente, tenant_pronto)
        um = await _preparar(cliente, tenant_pronto, tipo, nota)
        outro = {**um, "idempotencia": referencia()}

        async def depois(ref=nota[0], corpo=outro, atraso=atraso):
            await asyncio.sleep(atraso)
            return await _pedir(cliente, tenant_pronto, ref, corpo)

        par = await asyncio.gather(_pedir(cliente, tenant_pronto, nota[0], um), depois())
        assert sorted(r.status_code for r in par) == [201, 409], [r.text for r in par]
    tipo_evento = _tag(autorizador.eventos[-1][1], "tpEvento")
    linhas = await _linhas(sessao_db, tipo_evento)
    assert len(linhas) == len(ATRASOS)
    assert all(cstat == "135" and protocolo for _, cstat, protocolo in linhas)


async def test_pedido_incerto_fecha_com_a_prova_que_outro_pedido_trouxe(
    cliente, tenant_pronto, nacional, autorizador, sessao_db, monkeypatch
) -> None:
    """Os dois cancelamentos dividem a linha. O primeiro ficou sem resposta, e a prova chega pelo segundo: antes da repetição
    ou no meio dela."""
    ref, chave = await _nota(cliente, tenant_pronto)
    um = await _preparar(cliente, tenant_pronto, "cancelamento_conciliacao", (ref, chave))
    outro = {**um, "idempotencia": referencia()}
    autorizador.respostas = [TimeoutError("sem resposta")]
    assert (await _pedir(cliente, tenant_pronto, ref, um)).status_code == 504
    original = documentos._certificado_ativo
    feito = []

    async def abre_o_certificado(db, tenant):
        certificado = await original(db, tenant)
        if not feito:
            feito.append(None)
            feito[0] = await _pedir(cliente, tenant_pronto, ref, outro)
        return certificado

    monkeypatch.setattr(documentos, "_certificado_ativo", abre_o_certificado)
    repetida = await _pedir(cliente, tenant_pronto, ref, um)
    assert feito[0].json()["estado"] == "registrado", feito[0].text
    assert _conferir_fechado(repetida, 1) == feito[0].json()["prova_evento"]["nProt"]


def _com_protocolos(tipo: str) -> tuple[dict, dict]:
    """Dois cancelamentos do mesmo evento de outro sistema, com protocolos diferentes: o motor não sabe qual é o certo."""
    _, montar = CANCELAMENTOS[tipo]
    corpos = montar("343260000000071"), montar("343260000000072")
    for corpo in corpos:
        corpo["dados"]["nSeqEvento"] = 1
    return corpos


async def _no_evento(cliente, tenant, ref: str, corpo: dict) -> dict:
    lista = await cliente.get(f"/v2/nfe/documentos/{ref}/eventos", headers=tenant["cabecalho"])
    return next(e for e in lista.json() if e["idempotencia"] == corpo["idempotencia"])


@pytest.mark.parametrize("fechar", [_pedir, _reconsultar])
@pytest.mark.parametrize("tipo", CANCELAMENTOS)
async def test_cancelamento_com_outro_protocolo_nao_recebe_a_prova_alheia(
    cliente, tenant_pronto, nacional, autorizador, tipo, fechar
) -> None:
    ref, _ = await _nota(cliente, tenant_pronto)
    errado, certo = _com_protocolos(tipo)
    autorizador.respostas = [TimeoutError("sem resposta")]
    assert (await _pedir(cliente, tenant_pronto, ref, errado)).status_code == 504
    registrado = await _pedir(cliente, tenant_pronto, ref, certo)
    assert (registrado.json()["estado"], registrado.json()["sequencia"]) == ("registrado", 1)
    enviados = len(autorizador.eventos)

    na_lista = await _no_evento(cliente, tenant_pronto, ref, errado)
    assert (na_lista["estado"], na_lista["prova_evento"]["nProt"]) == ("situacao_incerta", None)
    resposta = await fechar(cliente, tenant_pronto, ref, errado)
    if fechar is _pedir:
        assert (resposta.status_code, resposta.json()["codigo"]) == (
            409,
            "EVENTO_NAO_PERMITIDO_NO_ESTADO",
        ), resposta.text
    na_lista = await _no_evento(cliente, tenant_pronto, ref, errado)
    assert (na_lista["estado"], na_lista["prova_evento"]["nProt"]) == ("nao_registrado", None)
    assert na_lista["rejeicao"]["cStat"] == "573"
    repetido = await _pedir(cliente, tenant_pronto, ref, errado)
    assert repetido.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO", repetido.text
    protocolo = _conferir_fechado(await _pedir(cliente, tenant_pronto, ref, certo), 1)
    assert protocolo == registrado.json()["prova_evento"]["nProt"]
    assert len(autorizador.eventos) == enviados
    assert sum(autorizador.registrados.values()) == 1


@pytest.mark.parametrize("registrado", [0, 1])
@pytest.mark.parametrize("tipo", CANCELAMENTOS)
async def test_os_dois_sem_resposta_e_a_consulta_diz_de_quem_e_o_registro(
    cliente, tenant_pronto, nacional, autorizador, tipo, registrado
) -> None:
    """A linha é uma só para os dois, e o registrado pode ser o de qualquer um."""
    ref, _ = await _nota(cliente, tenant_pronto)
    corpos = _com_protocolos(tipo)
    for corpo in corpos:
        autorizador.respostas = [TimeoutError("sem resposta")]
        assert (await _pedir(cliente, tenant_pronto, ref, corpo)).status_code == 504
    autorizador.listados = (_proc(autorizador.eventos[registrado][1]),)
    dono = await _reconsultar(cliente, tenant_pronto, ref, corpos[registrado])
    assert dono.json()["estado"] == "registrado", dono.text
    alheio = await _reconsultar(cliente, tenant_pronto, ref, corpos[1 - registrado])
    assert (alheio.json()["estado"], alheio.json()["prova_evento"]["nProt"]) == (
        "nao_registrado",
        None,
    ), alheio.text


async def test_a_prova_alheia_que_chega_no_meio_da_repeticao_nao_fecha_o_pedido(
    cliente, tenant_pronto, nacional, autorizador, monkeypatch
) -> None:
    ref, _ = await _nota(cliente, tenant_pronto)
    errado, certo = _com_protocolos("cancelamento_prorrogacao_1")
    autorizador.respostas = [TimeoutError("sem resposta")]
    assert (await _pedir(cliente, tenant_pronto, ref, errado)).status_code == 504
    original = documentos._certificado_ativo
    feito = []

    async def abre_o_certificado(db, tenant):
        certificado = await original(db, tenant)
        if not feito:
            feito.append(None)
            feito[0] = await _pedir(cliente, tenant_pronto, ref, certo)
        return certificado

    monkeypatch.setattr(documentos, "_certificado_ativo", abre_o_certificado)
    repetido = await _pedir(cliente, tenant_pronto, ref, errado)
    assert feito[0].json()["estado"] == "registrado", feito[0].text
    assert repetido.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO", repetido.text
    assert sum(autorizador.registrados.values()) == 1


async def test_pedido_livre_nao_toma_a_prova_de_outro(
    cliente, tenant_pronto, nacional, autorizador, sessao_db, monkeypatch
) -> None:
    """O pedido voltou a ficar livre (`nao_registrado`), e outro cancela o mesmo evento enquanto ele espera a trava."""
    ref, chave = await _nota(cliente, tenant_pronto)
    um = await _preparar(cliente, tenant_pronto, "cancelamento_conciliacao", (ref, chave))
    autorizador.respostas = [TimeoutError("sem resposta")]
    assert (await _pedir(cliente, tenant_pronto, ref, um)).status_code == 504
    await sessao_db.execute(
        update(EventoV2)
        .where(EventoV2.idempotencia == um["idempotencia"])
        .values(estado="nao_registrado", nfe_evento_id=None)
    )
    await sessao_db.commit()
    original = documentos._certificado_ativo
    feito = []

    async def abre_o_certificado(db, tenant):
        certificado = await original(db, tenant)
        if not feito:
            feito.append(None)
            feito[0] = await _pedir(
                cliente, tenant_pronto, ref, {**um, "idempotencia": referencia()}
            )
        return certificado

    monkeypatch.setattr(documentos, "_certificado_ativo", abre_o_certificado)
    enviados = len(autorizador.eventos)
    repetida = await _pedir(cliente, tenant_pronto, ref, um)
    assert feito[0].json()["estado"] == "registrado", feito[0].text
    assert (repetida.status_code, repetida.json()["codigo"]) == (
        409,
        "EVENTO_NAO_PERMITIDO_NO_ESTADO",
    )
    assert len(autorizador.eventos) == enviados + 1


async def test_a_recusa_da_repeticao_some_quando_o_registro_chega(
    cliente, tenant_pronto, nacional, autorizador
) -> None:
    ref, _ = await _nota(cliente, tenant_pronto)
    corpo = econf._econf()
    autorizador.respostas = [TimeoutError("sem resposta"), "594"]
    for _ in range(2):
        assert (await _pedir(cliente, tenant_pronto, ref, corpo)).status_code == 504
    assert (await _pedir(cliente, tenant_pronto, ref, corpo)).status_code == 201
    _conferir_fechado(await _pedir(cliente, tenant_pronto, ref, corpo), 1)


@pytest.mark.parametrize(
    ("fechar", "com_prova_local"), [(_pedir, True), (_reconsultar, True), (_reconsultar, False)]
)
async def test_dois_pedidos_fechados_ao_mesmo_tempo_avisam_duas_vezes(
    cliente, tenant_pronto, nacional, autorizador, sessao_db, monkeypatch, fechar, com_prova_local
) -> None:
    """O número do aviso é da nota: quem fecha um pedido trava a nota antes de avisar. Os tipos são dois porque os pedidos do
    mesmo tipo já esperam um pelo outro."""
    ref, chave = await _nota(cliente, tenant_pronto)
    corpos = [PEDIDOS[tipo](chave) for tipo in ("conciliacao_financeira", "insucesso_entrega")]

    async def cai(*args, **kwargs):
        raise RuntimeError("caiu")

    if com_prova_local:
        with monkeypatch.context() as troca:
            troca.setattr(documentos, "reler_com_trava", cai)
            for corpo in corpos:
                with pytest.raises(RuntimeError, match="caiu"):
                    await _pedir(cliente, tenant_pronto, ref, corpo)
    else:
        for corpo in corpos:
            autorizador.respostas = [TimeoutError("sem resposta")]
            assert (await _pedir(cliente, tenant_pronto, ref, corpo)).status_code == 504
        autorizador.listados = tuple(_proc(evento) for _, evento in autorizador.eventos)
    avisos = await _avisos(sessao_db)
    original, juntos = documentos.avisar, asyncio.Barrier(2)

    async def avisar(*args, **kwargs):
        with contextlib.suppress(TimeoutError, asyncio.BrokenBarrierError):
            await asyncio.wait_for(juntos.wait(), 1)
        await original(*args, **kwargs)

    monkeypatch.setattr(documentos, "avisar", avisar)
    fechados = await asyncio.gather(
        *(fechar(cliente, tenant_pronto, ref, corpo) for corpo in corpos)
    )
    assert [r.json()["estado"] for r in fechados] == ["registrado"] * 2
    assert _a_mais(avisos, await _avisos(sessao_db)) == (2, 2)


@pytest.mark.parametrize("tipo", ["cancelamento", "carta_correcao", *PEDIDOS])
async def test_dois_pedidos_diferentes_ao_mesmo_tempo_nao_se_esperam(
    cliente, tenant_pronto, nacional, autorizador, tipo
) -> None:
    """Gravar o pedido já trava a linha do registro, pela chave estrangeira. Uma trava exclusiva dela pedida depois faria um
    pedido esperar pelo outro."""
    ref, chave = await _nota(cliente, tenant_pronto)
    texto = {"cancelamento": "justificativa", "carta_correcao": "correcao"}.get(tipo)

    def corpo(numero: int) -> dict:
        if texto is None:
            return PEDIDOS[tipo](chave)
        dados = {texto: f"Texto de teste com tamanho suficiente {numero}"}
        return {"tipo": tipo, "idempotencia": referencia(), "dados": dados}

    def segurar(conn, cursor, statement, parameters, context, executemany) -> None:
        """Dá tempo de o outro pedido chegar ao mesmo ponto."""
        if statement.lower().startswith("insert into eventos_v2"):
            await_only(asyncio.sleep(0.5))

    motor = obter_engine().sync_engine
    event.listen(motor, "after_cursor_execute", segurar)
    inicio = time.monotonic()
    try:
        respostas = await asyncio.gather(
            *(_pedir(cliente, tenant_pronto, ref, corpo(numero)) for numero in (1, 2))
        )
    finally:
        event.remove(motor, "after_cursor_execute", segurar)
    assert time.monotonic() - inicio < 4
    assert respostas[0].status_code in {201, 409}, respostas[0].text
    assert respostas[1].status_code in {201, 409}, respostas[1].text
    assert "registrado" in {resposta.json().get("estado") for resposta in respostas}


async def test_o_limite_da_prorrogacao_vale_para_pedidos_simultaneos_de_tipos_diferentes(
    cliente, tenant_pronto, nacional, autorizador, sessao_db
) -> None:
    """Com 98 eventos na nota só cabe mais um, e os quatro tipos dividem a trava que conta."""
    ref, chave = await _nota(cliente, tenant_pronto)
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    sessao_db.add_all(
        NfeEvento(
            tenant_id=documento.tenant_id,
            fiscal_document_id=documento.id,
            tipo_evento="111500",
            sequencia=sequencia,
            cstat="135",
            protocolo_evento=f"{sequencia:015d}",
        )
        for sequencia in range(1, 99)
    )
    await sessao_db.commit()

    def segurar(conn, cursor, statement, parameters, context, executemany) -> None:
        if statement.lower().startswith("insert into nfe_eventos"):
            await_only(asyncio.sleep(0.5))

    motor = obter_engine().sync_engine
    event.listen(motor, "after_cursor_execute", segurar)
    try:
        respostas = await asyncio.gather(
            *(_pedir(cliente, tenant_pronto, ref, prorrogacao._prorrogar(prazo)) for prazo in "12")
        )
    finally:
        event.remove(motor, "after_cursor_execute", segurar)
    assert sorted(r.status_code for r in respostas) == [201, 422], [r.text for r in respostas]
    assert sum(autorizador.registrados.values()) == 1


async def test_a_reconsulta_da_prorrogacao_espera_a_trava_de_quem_envia(
    cliente, tenant_pronto, nacional, autorizador, sessao_db, monkeypatch
) -> None:
    ref, chave = await _nota(cliente, tenant_pronto)
    corpo = prorrogacao._prorrogar("1")
    autorizador.respostas = [TimeoutError("sem resposta")]
    assert (await _pedir(cliente, tenant_pronto, ref, corpo)).status_code == 504
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    # A de outro tipo da prorrogação é a mesma.
    trava = evento_servico.trava_do_evento(chave, "111503")
    await idempotencia.travar(sessao_db, documento.tenant_id, trava)
    monkeypatch.setattr(idempotencia, "ESPERA_MAXIMA_S", 0.0)
    _manda_repetir(await _reconsultar(cliente, tenant_pronto, ref, corpo))
    await sessao_db.rollback()
    assert (await _reconsultar(cliente, tenant_pronto, ref, corpo)).status_code == 200


@pytest.mark.parametrize("tipo", CANCELAMENTOS)
async def test_pedido_sem_o_conteudo_guardado_nao_mostra_a_prova_alheia(
    cliente, tenant_pronto, nacional, autorizador, tipo
) -> None:
    """O pedido anterior à coluna `detalhe_sha256` vale pela ligação com a linha; só o protocolo cancelado diz se a
    prova é dele."""
    ref, _ = await _nota(cliente, tenant_pronto)
    errado, certo = _com_protocolos(tipo)
    autorizador.respostas = [TimeoutError("sem resposta")]
    assert (await _pedir(cliente, tenant_pronto, ref, errado)).status_code == 504
    assert (await _pedir(cliente, tenant_pronto, ref, certo)).json()["estado"] == "registrado"
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(
            update(EventoV2)
            .where(EventoV2.idempotencia == errado["idempotencia"])
            .values(detalhe_sha256=None)
        )
        await sessao.commit()

    na_lista = await _no_evento(cliente, tenant_pronto, ref, errado)
    assert (na_lista["estado"], na_lista["sequencia"]) == ("situacao_incerta", None)
    assert na_lista["prova_evento"]["nProt"] is None
