"""A ordem única das travas da venda (`app.contrato_v2.venda.ORDEM_DAS_TRAVAS`), conferida pelo que cada transação faz.

Cada trava consultiva (`pg_try_advisory_xact_lock`), cada `SELECT ... FOR UPDATE` das tabelas da ordem e cada gravação de pedido
de evento é anotada com a conexão que a pediu; o `COMMIT`/`ROLLBACK` fecha a transação. Dentro de cada transação, a primeira vez que
cada trava aparece tem de seguir a ordem, e o pedido só é gravado com o documento e o registro travados. Um serviço que inverta (a
anterior antes da venda, o documento antes da venda, a trava do evento com o documento na mão) faz o teste falhar.
"""

from __future__ import annotations

import asyncio
import importlib
import re
import time
from collections import defaultdict

import pytest
from app.contrato_v2.venda import ORDEM_DAS_TRAVAS
from app.core import idempotencia
from app.db.models.contrato_v2 import DocumentoV2
from app.db.session import obter_engine, obter_sessionmaker
from sqlalchemy import event, select, update
from sqlalchemy.util import await_only

from tests.contrato_v2_comum import referencia
from tests.contrato_v2_transportes_comum import MODELOS as TRANSPORTES
from tests.contrato_v2_transportes_comum import envelhecer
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
    _reconsultar,
    fisco,
)
from tests.test_venda_dfe_servicos import _rejeitada
from tests.venda_comum import PEDIDOS, Venda

__all__ = ["_circuitos_limpos", "fisco", "rede"]

#: As linhas da ordem: tabela -> degrau.
LINHAS = {
    "documentos_contingencia": "contingencia",
    "fiscal_documents": "documento",
    "documentos_v2": "registro",
    "eventos_v2": "linha_do_pedido",
    "invoices": "fatura",
    "auditoria_cadeias": "trilha",
}
GRAVA_PEDIDO = re.compile(r"(insert into|update|delete from) eventos_v2\b")
DEGRAU = {nome: posicao for posicao, nome in enumerate(ORDEM_DAS_TRAVAS)}


GRAVACAO = "gravação do pedido de evento"


class Gravador:
    def __init__(self, nova: set[str]) -> None:
        self.nova = nova
        self.pausado = False
        self.chaves: dict[int, str] = {}
        self.abertas: dict[int, list[tuple[str, str]]] = defaultdict(list)
        self.transacoes: list[list[tuple[str, str]]] = []

    def degrau(self, chave: str) -> str | None:
        if chave.startswith("v2cadeia:"):
            return "venda"
        if chave.startswith("v2ev:"):
            return "pedido_de_evento"
        if chave.startswith("evento:"):
            return "evento"
        if chave.startswith("contingencia:"):
            return "chave_em_contingencia"
        if chave.startswith("v2:"):
            return (
                "referencia_nova"
                if chave.rsplit(":", 1)[1] in self.nova
                else "referencia_existente"
            )
        return None

    def antes(self, conn, cursor, statement, parameters, context, executemany) -> None:
        if self.pausado:
            return
        dono = id(conn.connection.dbapi_connection)
        texto = statement.lower()
        if "pg_try_advisory_xact_lock" in texto:
            valores = parameters.values() if isinstance(parameters, dict) else parameters or ()
            for valor in valores:
                chave = self.chaves.get(valor)
                if chave is not None and (nome := self.degrau(chave)) is not None:
                    self.abertas[dono].append((nome, chave))
        elif "for update" in texto:
            for tabela, nome in LINHAS.items():
                if re.search(rf"\bfrom {tabela}\b", texto):
                    self.abertas[dono].append((nome, tabela))
        elif GRAVA_PEDIDO.match(texto):
            self.abertas[dono].append(("linha_do_pedido", GRAVACAO))

    def fim(self, conn) -> None:
        dono = id(conn.connection.dbapi_connection)
        if self.abertas.get(dono):
            self.transacoes.append(self.abertas.pop(dono))

    async def passar_o_tempo(self) -> None:
        """O relógio do teste grava os pedidos por fora do motor: não é uma transação dele."""
        self.pausado = True
        await envelhecer()
        self.pausado = False

    def invertidas(self) -> list[str]:
        erros = []
        for transacao in self.transacoes:
            vistas: set[str] = set()
            maior = -1
            for nome, chave in transacao:
                if chave in vistas:
                    continue
                if chave == GRAVACAO and not {"fiscal_documents", "documentos_v2"} <= vistas:
                    erros.append(f"pedido gravado sem o documento e o registro: {transacao}")
                vistas.add(chave)
                if DEGRAU[nome] < maior:
                    erros.append(
                        f"{nome} ({chave}) depois de {ORDEM_DAS_TRAVAS[maior]}: {transacao}"
                    )
                maior = max(maior, DEGRAU[nome])
        return erros


@pytest.fixture
def gravador(monkeypatch):
    nova: set[str] = set()
    gravador = Gravador(nova)
    original = idempotencia.identificador

    def anotado(tenant_id, chave):
        valor = original(tenant_id, chave)
        gravador.chaves[valor] = chave
        return valor

    monkeypatch.setattr(idempotencia, "identificador", anotado)
    motor = obter_engine().sync_engine
    event.listen(motor, "before_cursor_execute", gravador.antes)
    event.listen(motor, "commit", gravador.fim)
    event.listen(motor, "rollback", gravador.fim)
    yield gravador
    event.remove(motor, "before_cursor_execute", gravador.antes)
    event.remove(motor, "commit", gravador.fim)
    event.remove(motor, "rollback", gravador.fim)


def test_o_gravador_acusa_a_inversao() -> None:
    """O próprio conferente: a anterior antes da venda é inversão."""
    gravador = Gravador({"nova"})
    gravador.transacoes = [
        [("referencia_existente", "v2:nfcom:a"), ("venda", "v2cadeia:nfcom:a")],
        [("referencia_nova", "v2:nfcom:nova"), ("venda", "v2cadeia:nfcom:a"), ("documento", "fd")],
        [("documento", "fiscal_documents"), ("linha_do_pedido", GRAVACAO)],
    ]
    assert len(gravador.invertidas()) == 2


async def _substituta(cliente, tenant, doc, gravador, anterior: str):
    from tests.idempotencia_comum import com_chave

    corpo = doc.pedido_v2(ambiente="homologacao", substitui_referencia=anterior)
    gravador.nova.add(corpo["referencia"])
    return await cliente.post(
        f"/v2/{doc.slug}/documentos",
        json=corpo,
        headers=com_chave(tenant["cabecalho"], corpo["referencia"]),
    )


@pytest.mark.parametrize("doc", DOCUMENTOS[:1], ids=["nfcom"])
async def test_substituicao_na_nfcom_segue_a_ordem(
    cliente, sessao_db, transporte_falso, doc, gravador
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    a = await _rejeitada(cliente, tenant, doc, transporte_falso)
    gravador.transacoes.clear()
    resposta = await _substituta(cliente, tenant, doc, gravador, a)
    assert resposta.status_code == 201, resposta.text
    assert any(nome == "venda" for t in gravador.transacoes for nome, _ in t), gravador.transacoes
    assert gravador.invertidas() == []
    # A segunda substituta, recusada, também respeita a ordem.
    segunda = await _substituta(cliente, tenant, doc, gravador, a)
    assert segunda.status_code == 409
    assert gravador.invertidas() == []


@pytest.mark.parametrize("modelo", list(PEDIDOS))
async def test_substituicao_e_recusa_seguem_a_ordem_em_cada_modelo(
    cliente, tenant_pronto, transporte_falso, modelo, gravador
) -> None:
    vendas = Venda(cliente, tenant_pronto, modelo)
    a = await vendas.rejeitada()
    gravador.transacoes.clear()
    for esperado in (201, 409):
        nova = referencia()
        gravador.nova.add(nova)
        _, resposta = await vendas.emitir(referencia=nova, substitui_referencia=a)
        assert resposta.status_code == esperado, resposta.text
    assert any(nome == "venda" for t in gravador.transacoes for nome, _ in t), gravador.transacoes
    assert any(nome == "documento" for t in gravador.transacoes for nome, _ in t)
    assert gravador.invertidas() == []


async def _cancelar_duas_vezes(vendas: Venda, gravador) -> None:
    b = await vendas.autorizada()
    gravador.transacoes.clear()
    await vendas.cancelar(b)
    await vendas.cancelar(b)
    travas = {par for t in gravador.transacoes for par in t}
    assert any(nome == "evento" for nome, _ in travas), travas
    assert ("registro", "documentos_v2") in travas, "a linha do registro também é travada"
    assert gravador.invertidas() == []


@pytest.mark.parametrize("modelo", [*PEDIDOS, *(doc.slug for doc in DOCUMENTOS)])
async def test_o_evento_e_a_repeticao_dele_seguem_a_ordem(
    cliente, tenant_pronto, transporte_falso, modelo, gravador
) -> None:
    """O evento é travado antes do documento e do registro: na ordem inversa, o pedido repetido no meio do envio e o
    próprio envio esperavam um pelo outro."""
    await _cancelar_duas_vezes(Venda(cliente, tenant_pronto, modelo), gravador)


@pytest.mark.parametrize(
    ("modelo", "tipo", "dados"),
    [
        *((modelo, tipo, dados) for modelo, (tipo, dados, _) in REPETIVEIS.items()),
        ("nfe", *VINCULACAO_NFE[:2]),
        ("nfce", *VINCULACAO_NFE[:2]),
        *((modelo, "cancelamento", JUSTIFICATIVA) for modelo in ("dce", *REPETIVEIS)),
    ],
    ids=str,
)
async def test_evento_registrado_recusado_e_reconsultado_seguem_a_ordem(
    cliente, tenant_pronto, rede, fisco, gravador, modelo, tipo, dados
) -> None:
    """Carta de correção, vinculação, condutor e cancelamento: o que se recusa, o que fica sem resposta, a reconsulta que não o
    acha, a repetição que o registra e a reconsulta que o acha."""
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    gravador.transacoes.clear()
    fisco.recusa = True
    recusado = await documento.pedir(tipo, dados, "recusado-0001")
    assert recusado.json()["estado"] == "rejeitado", recusado.text
    fisco.recusa = False
    rede.cai = True
    assert (await documento.pedir(tipo, dados, "evento-0001")).status_code == 504
    rede.cai = False
    await _reconsultar(documento, "evento-0001")
    await gravador.passar_o_tempo()
    await _reconsultar(documento, "evento-0001")
    feito = await documento.pedir(tipo, dados, "evento-0001")
    assert feito.json()["estado"] == "registrado", feito.text
    await _reconsultar(documento, "evento-0001")
    if tipo != "cancelamento":
        # O registrado cuja resposta se perdeu, que a consulta encontra.
        fisco.registrado, fisco.falha = _nada, TimeoutError("sem resposta")
        repetivel = REPETIVEIS.get(modelo, VINCULACAO_NFE)
        outros = repetivel[2] if repetivel[0] == tipo else VINCULACAO_NFE[2]
        assert (await documento.pedir(tipo, outros, "evento-0002")).status_code == 504
        await gravador.passar_o_tempo()
        await _reconsultar(documento, "evento-0002")
    feitas = [par for transacao in gravador.transacoes for par in transacao]
    assert ("linha_do_pedido", GRAVACAO) in feitas
    assert ("registro", "documentos_v2") in feitas
    assert gravador.invertidas() == []


async def _nada() -> None:
    """A resposta se perde sem que nada corra no meio."""


@pytest.mark.parametrize("modelo", ["bpe", "bpe-tm", "bpe-ta"])
async def test_o_pedido_repetido_no_meio_do_envio_nao_espera_pelo_primeiro(
    cliente, tenant_pronto, transporte_falso, monkeypatch, modelo
) -> None:
    """A repetição já tem a trava do evento e vai à linha do registro quando o primeiro volta da rede: na ordem inversa os
    dois se esperavam, e o primeiro devolvia 409 com o evento registrado."""
    from app.api.v2 import bpe

    vendas = Venda(cliente, tenant_pronto, modelo)
    referencia_b = await vendas.autorizada()
    original = bpe.travar
    eventos_travados: list[str] = []
    repeticao_travou, tarefas = asyncio.Event(), []

    async def pedir():
        return await cliente.post(
            f"/v2/{modelo}/documentos/{referencia_b}/eventos",
            json={"tipo": "cancelamento", "idempotencia": "cancelar-0001", "dados": JUSTIFICATIVA},
            headers=vendas.cab,
        )

    async def travar(db, tenant_id, chave):
        await original(db, tenant_id, chave)
        if chave.startswith("v2ev:"):
            eventos_travados.append(chave)
            if len(eventos_travados) == 2:
                repeticao_travou.set()
                await asyncio.sleep(1)

    monkeypatch.setattr(bpe, "travar", travar)
    enviar_de_verdade = bpe.SefazSimuladaBPe.enviar

    async def enviar(self, **pedido):
        if not tarefas:
            tarefas.append(asyncio.create_task(pedir()))
            await asyncio.wait_for(repeticao_travou.wait(), 30)
        return await enviar_de_verdade(self, **pedido)

    monkeypatch.setattr(bpe.SefazSimuladaBPe, "enviar", enviar)
    primeira = await asyncio.wait_for(pedir(), 60)
    repetida = await asyncio.wait_for(tarefas[0], 60)
    assert (primeira.status_code, repetida.status_code) == (201, 201), (
        primeira.text,
        repetida.text,
    )
    assert primeira.json()["estado"] == repetida.json()["estado"] == "registrado"
    assert (await vendas.ler(referencia_b))["estado"] == "cancelado"


@pytest.mark.parametrize("modelo", ["nfe", "nfce", *PEDIDOS, *(doc.slug for doc in DOCUMENTOS)])
async def test_dois_cancelamentos_diferentes_ao_mesmo_tempo(
    cliente, tenant_pronto, transporte_falso, monkeypatch, modelo
) -> None:
    """Gravar o pedido de evento já trava a linha do registro (chave estrangeira). Com a trava dela pedida depois, os dois
    pedidos se esperavam: erro do banco ou 5 segundos de espera. Um sai, e o outro responde 409 logo."""
    vendas = Venda(cliente, tenant_pronto, modelo)
    referencia_b = await vendas.autorizada()
    respondeu = asyncio.Event()

    def segurar(conn, cursor, statement, parameters, context, executemany) -> None:
        """Dá tempo de o outro pedido chegar ao mesmo ponto."""
        if statement.lower().startswith("insert into eventos_v2"):
            await_only(asyncio.sleep(0.5))

    def depois_do_outro(enviar_de_verdade):
        async def enviar(self, **pedido):
            await asyncio.wait_for(respondeu.wait(), 30)  # o outro responde com este ainda na rede
            return await enviar_de_verdade(self, **pedido)

        return enviar

    async def pedir(numero: int):
        inicio = time.monotonic()
        try:
            resposta = await cliente.post(
                f"/v2/{modelo}/documentos/{referencia_b}/eventos",
                json={
                    "tipo": "cancelamento",
                    "idempotencia": f"cancelar-000{numero}",
                    "dados": {"justificativa": f"{JUSTIFICATIVA['justificativa']} {numero}"},
                },
                headers=vendas.cab,
            )
        finally:
            respondeu.set()
        return resposta, time.monotonic() - inicio

    for simulador in SIMULADORES:
        monkeypatch.setattr(simulador, "enviar", depois_do_outro(simulador.enviar))
    motor = obter_engine().sync_engine
    event.listen(motor, "after_cursor_execute", segurar)
    try:
        respostas = await asyncio.wait_for(asyncio.gather(pedir(1), pedir(2)), 60)
    finally:
        event.remove(motor, "after_cursor_execute", segurar)
    (aceita, _), (recusada, demora) = sorted(respostas, key=lambda par: par[0].status_code)
    assert (aceita.status_code, recusada.status_code) == (201, 409), recusada.text
    # Nestes, o serviço diz que a pendente tem outra justificativa.
    outra_justificativa = modelo in {doc.slug for doc in DOCUMENTOS}
    esperado = "IDEMPOTENCIA_CONFLITO" if outra_justificativa else "IDEMPOTENCIA_EM_ANDAMENTO"
    assert recusada.json()["codigo"] == esperado, recusada.text
    assert demora < 4, demora
    assert (await vendas.ler(referencia_b))["estado"] == "cancelado"


@pytest.mark.parametrize("modelo", ["nfe", "nfce", *PEDIDOS, *(doc.slug for doc in DOCUMENTOS)])
async def test_o_cancelado_por_outra_requisicao_nao_volta_a_pendente(
    cliente, tenant_pronto, transporte_falso, monkeypatch, modelo
) -> None:
    """A consulta grava o cancelamento entre a leitura do registro e o pedido: o registro é relido com trava, e o estado
    com prova não é trocado por `cancelamento_pendente`."""
    if modelo in TRANSPORTES:
        modulo = "app.api.v2.transportes"
    elif modelo in {doc.slug for doc in DOCUMENTOS}:
        modulo = "app.dfe_servicos.v2"
    else:
        arquivo = {"nfe": "documentos", "nfce": "documentos"}.get(modelo, modelo.split("-")[0])
        modulo = f"app.api.v2.{arquivo}"
    rota = importlib.import_module(modulo)
    vendas = Venda(cliente, tenant_pronto, modelo)
    referencia_b = await vendas.autorizada()
    travar_de_verdade = rota.travar
    do_registro = DocumentoV2.referencia == referencia_b
    consultas: list[str] = []
    na_rede: list[str] = []

    async def travar(db, tenant_id, chave):
        await travar_de_verdade(db, tenant_id, chave)
        if chave.startswith("v2ev:") and not consultas:
            consultas.append(chave)
            async with obter_sessionmaker()() as outra:
                await outra.execute(
                    update(DocumentoV2).where(do_registro).values(estado="cancelado")
                )
                await outra.commit()

    def anotando(enviar_de_verdade):
        async def enviar(self, **pedido):
            async with obter_sessionmaker()() as outra:
                na_rede.append(await outra.scalar(select(DocumentoV2.estado).where(do_registro)))
            return await enviar_de_verdade(self, **pedido)

        return enviar

    monkeypatch.setattr(rota, "travar", travar)
    for simulador in SIMULADORES:
        monkeypatch.setattr(simulador, "enviar", anotando(simulador.enviar))
    resposta = await cliente.post(
        f"/v2/{modelo}/documentos/{referencia_b}/eventos",
        json={"tipo": "cancelamento", "idempotencia": "cancelar-0001", "dados": JUSTIFICATIVA},
        headers=vendas.cab,
    )
    assert consultas, "a trava do pedido de evento não foi tomada"
    assert resposta.status_code == 201, resposta.text
    assert set(na_rede) == {"cancelado"}, na_rede
