"""A ordem única das travas da venda (`app.contrato_v2.venda.ORDEM_DAS_TRAVAS`), conferida pelo que cada transação faz.

Cada trava consultiva (`pg_try_advisory_xact_lock`), cada `SELECT ... FOR UPDATE` das tabelas da ordem, cada gravação do
contador da numeração (que o trava) e cada gravação de pedido de evento é anotada com a conexão que a pediu; o
`COMMIT`/`ROLLBACK` fecha a transação. Dentro de cada transação, a primeira vez que cada trava aparece tem de seguir a ordem, e
o pedido só é gravado com o documento e o registro travados. Um serviço que inverta (a anterior antes da venda, o documento
antes da venda, a trava do evento com o documento na mão) faz o teste falhar.
"""

from __future__ import annotations

import asyncio
import importlib
import time

import pytest
from app.api.v1 import nfce as rotas_nfce
from app.api.v1 import nfe_emissao as rotas_nfe
from app.contingencia import servico as contingencia
from app.contrato_v2 import contingencia as contingencia_v2
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.ratelimit import ArmazenamentoRedis
from app.db.models.contingencia import STATUS_PENDENTE, DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.db.models.numeracao import NumeracaoIdentidade
from app.db.session import obter_engine, obter_sessionmaker
from redis.exceptions import RedisError
from sqlalchemy import event, select, update
from sqlalchemy.util import await_only

from tests.contingencia_v2_comum import (
    cai,
    corpo_em_contingencia,
    emitir,
    epec,
    recusa,
    rodar_worker,
    rota,
)
from tests.contrato_v2_comum import exigir_estado, pedido, referencia, resposta_homologacao
from tests.contrato_v2_transportes_comum import MODELOS as TRANSPORTES
from tests.contrato_v2_transportes_comum import envelhecer
from tests.dfe_servicos_comum import DOCUMENTOS, IDS
from tests.idempotencia_comum import com_chave
from tests.ordem_das_travas_comum import (
    GRAVA_CONTADOR,
    GRAVACAO,
    Gravador,
    com_o_outro_esperando,
    gravador,
)
from tests.test_cancelamento_pendente import (
    JUSTIFICATIVA,
    SIMULADORES,
    _circuitos_limpos,
    _Documento,
    rede,
)
from tests.test_inutilizacao_emissao_corrida import FORMAS, SERIE, cena
from tests.test_nfe_autorizada_com_alerta import sefaz
from tests.test_onb_040_prova_alheia import (
    REPETIVEIS,
    VINCULACAO_NFE,
    _reconsultar,
    fisco,
)
from tests.test_venda_dfe_servicos import _rejeitada
from tests.venda_comum import PEDIDOS, Venda

__all__ = ["_circuitos_limpos", "cena", "fisco", "gravador", "rede", "sefaz"]


def test_o_gravador_acusa_a_inversao() -> None:
    """O próprio conferente: a anterior antes da venda é inversão."""
    gravador = Gravador({"nova"})
    gravador.transacoes = [
        [("referencia_existente", "v2:nfcom:a"), ("venda", "v2cadeia:nfcom:a")],
        [("referencia_nova", "v2:nfcom:nova"), ("venda", "v2cadeia:nfcom:a"), ("documento", "fd")],
        [("documento", "fiscal_documents"), ("linha_do_pedido", GRAVACAO)],
        [("contingencia", "documentos_contingencia"), ("contador", "numeracao_identidade")],
    ]
    assert len(gravador.invertidas()) == 3


async def _substituta(cliente, tenant, doc, gravador, anterior: str):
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
    primeira = referencia()
    gravador.nova.add(primeira)
    a = await vendas.rejeitada(referencia=primeira)
    gravador.conferir_o_contador()
    gravador.nova.clear()
    gravador.transacoes.clear()
    for esperado in (201, 409):
        nova = referencia()
        gravador.nova.add(nova)
        _, resposta = await vendas.emitir(referencia=nova, substitui_referencia=a)
        assert resposta.status_code == esperado, resposta.text
    assert any(nome == "venda" for t in gravador.transacoes for nome, _ in t), gravador.transacoes
    assert any(nome == "documento" for t in gravador.transacoes for nome, _ in t)
    assert gravador.invertidas() == []


async def test_gravador_nao_derruba_a_consulta_da_prova(
    cliente, tenant_pronto, transporte_falso, monkeypatch, gravador, caplog
) -> None:
    """A recusa consulta a prova com travas compartilhadas, várias num parâmetro só: o gravador as deixa passar, e a
    resposta diz `false` como sem ele."""

    async def fora(self, chave, ttl_s):
        raise RedisError("fora do ar")

    monkeypatch.setattr(ArmazenamentoRedis, "incrementar", fora)
    _, resposta = await Venda(cliente, tenant_pronto, "dce").emitir()
    corpo = resposta.json()
    assert (resposta.status_code, corpo["codigo"]) == (503, "LIMITADOR_INDISPONIVEL")
    assert corpo["pode_ter_sido_processada"] is False, caplog.text
    # A falha de quem esperava a nota diz qual foi a recusa.
    with pytest.raises(AssertionError, match=r"HTTP 503: .*'codigo': 'LIMITADOR_INDISPONIVEL'"):
        exigir_estado(resposta, "rejeitado")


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
    await gravador.passar_o_tempo(envelhecer)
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
        await gravador.passar_o_tempo(envelhecer)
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


# ---------------------------------------------------------------------------- contador da numeração


async def _recusada_em_contingencia(cena, tp_emis: str) -> tuple[str, str, str]:
    """A venda com A rejeitada e B, a substituta em contingência, também recusada. Devolve as duas referências e a chave de
    B."""
    cena.sefaz.envio = recusa("778")
    a = pedido(ambiente="homologacao", serie=SERIE)
    assert (await emitir(cena.cliente, cena.tenant, "nfe", a)).json()["estado"] == "rejeitado"
    cena.sefaz.evento = epec("999")
    b = corpo_em_contingencia("nfe", tp_emis, serie=SERIE, substitui_referencia=a["referencia"])
    feita = await emitir(cena.cliente, cena.tenant, "nfe", b)
    assert feita.status_code == 201, feita.text
    if tp_emis == "5":
        await rota(cena.cliente, cena.tenant, "nfe", b["referencia"], "/regularizar")
    lida = (await rota(cena.cliente, cena.tenant, "nfe", b["referencia"])).json()
    assert lida["estado"] == "rejeitado", lida
    cena.sefaz.envio, cena.sefaz.evento = resposta_homologacao, epec()
    return a["referencia"], b["referencia"], lida["chave"]


def _no_lugar_de(anterior: str, tp_emis: str) -> dict:
    extra = {"serie": SERIE, "substitui_referencia": anterior}
    if tp_emis == "1":
        return pedido(ambiente="homologacao", **extra)
    return corpo_em_contingencia("nfe", tp_emis, **extra)


async def _agir(cena, caminho: str, referencia_b: str, chave: str):
    if caminho.startswith("v1-"):
        return await cena.cliente.post(
            f"/v1/contingencia/{chave}/{caminho[3:]}", headers=cena.tenant["cabecalho"]
        )
    return await rota(cena.cliente, cena.tenant, "nfe", referencia_b, f"/{caminho}")


@pytest.mark.parametrize("forma", FORMAS)
async def test_a_emissao_trava_o_contador_na_ordem(cena, gravador, forma) -> None:
    assert (await cena.emitir(forma)).status_code == 201
    gravador.conferir_o_contador()


@pytest.mark.parametrize("forma", ["v1-nfe-1", "v1-nfce-1"])
@pytest.mark.parametrize("circuito", [False, True], ids=["sem-resposta", "circuito-aberto"])
async def test_a_emissao_que_falha_grava_a_fatura_antes_da_trilha(
    cena, gravador, monkeypatch, forma, circuito
) -> None:
    if circuito:

        async def aberto(*_args, **_kwargs):
            raise CircuitoAberto(30.0)

        for modulo in (rotas_nfe, rotas_nfce):
            monkeypatch.setattr(modulo, "executar", aberto)
    cena.sefaz.envio = cai
    assert (await cena.emitir(forma)).status_code in (503, 504)
    travas = {nome for transacao in gravador.transacoes for nome, _ in transacao}
    assert "trilha" in travas and not (erros := gravador.invertidas()), erros


@pytest.mark.parametrize("forma", ["v1-nfe-4", "v2-nfe-4"])
async def test_o_epec_confere_a_inutilizacao_com_o_contador_travado(
    cena, monkeypatch, forma
) -> None:
    """A nota já foi confirmada quando o EPEC dela sai: a conferência precisa do contador outra vez, na transação da reserva."""
    conferir, livres = contingencia.exigir_fora_de_inutilizacao, []

    async def espiar(sessao, linha, **extra) -> None:
        async with obter_sessionmaker()() as outra:
            soltos = select(NumeracaoIdentidade.id).with_for_update(skip_locked=True)
            livres.extend((await outra.scalars(soltos)).all())
        await conferir(sessao, linha, **extra)
        livres.append("conferida")

    monkeypatch.setattr(contingencia, "exigir_fora_de_inutilizacao", espiar)
    assert (await cena.emitir(forma)).status_code == 201
    assert livres == ["conferida"], "o contador estava solto na conferência"


@pytest.mark.parametrize("doc", DOCUMENTOS, ids=IDS)
async def test_a_emissao_v1_dos_servicos_trava_o_contador_na_ordem(
    cliente, sessao_db, transporte_falso, doc, gravador
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    doc.autorizador(transporte_falso, recepcao=doc.autoriza)
    feita = await cliente.post(
        f"/v1/{doc.slug}/emitir", json=doc.corpo_v1(), headers=com_chave(tenant["cabecalho"])
    )
    assert feita.status_code in (200, 201), feita.text
    gravador.conferir_o_contador()


@pytest.mark.parametrize("nova", ["1", "4", "5"])
async def test_a_substituta_da_venda_em_contingencia_trava_o_contador_na_ordem(
    cena, gravador, nova
) -> None:
    a, _, _ = await _recusada_em_contingencia(cena, "5")
    gravador.transacoes.clear()
    c = _no_lugar_de(a, nova)
    gravador.nova.add(c["referencia"])
    feita = await emitir(cena.cliente, cena.tenant, "nfe", c)
    assert feita.status_code == 201, feita.text
    gravador.conferir_o_contador()


@pytest.mark.parametrize("tp_emis", ["4", "5", "7"])
async def test_a_substituta_que_leva_a_chave_trava_a_linha_antes_do_documento(
    cena, gravador, tp_emis
) -> None:
    """Mesmo `tpEmis` e mesmo número: a anterior cede a chave, e o documento dela é gravado."""
    if tp_emis == "7":
        cena.sefaz.envio = recusa("778")
        b = corpo_em_contingencia("nfe", tp_emis, serie=SERIE)
        feita = await emitir(cena.cliente, cena.tenant, "nfe", b)
        referencia_b, chave = b["referencia"], feita.json()["chave"]
        cena.sefaz.envio = resposta_homologacao
    else:
        _, referencia_b, chave = await _recusada_em_contingencia(cena, tp_emis)
    gravador.transacoes.clear()
    c = _no_lugar_de(referencia_b, tp_emis)
    gravador.nova.add(c["referencia"])
    feita = await emitir(cena.cliente, cena.tenant, "nfe", c)
    assert feita.status_code == 201 and feita.json()["chave"] == chave, feita.text
    gravador.conferir_o_contador()


async def test_a_substituta_rele_a_linha_que_mudou_enquanto_esperava_a_trava(cena) -> None:
    """A sessão já tinha lido a linha recusada; o reenvio a marcou no meio."""
    _, _, chave = await _recusada_em_contingencia(cena, "5")
    da_chave = DocumentoContingencia.chave == chave
    async with obter_sessionmaker()() as sessao, obter_sessionmaker()() as outra:
        lida = (await sessao.scalars(select(DocumentoContingencia).where(da_chave))).one()
        documento = await sessao.get(FiscalDocument, lida.fiscal_document_id)
        assert await contingencia_v2.linha_da_anterior(
            sessao, lida.tenant_id, documento, tp_emis="1"
        )
        await outra.execute(
            update(DocumentoContingencia).where(da_chave).values(status=STATUS_PENDENTE)
        )
        await outra.commit()
        with pytest.raises(ErroDeCliente) as recusa_:
            await contingencia_v2.linha_da_anterior(sessao, lida.tenant_id, documento, tp_emis="1")
    assert recusa_.value.codigo == CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL


@pytest.mark.parametrize("versao", ["v1", "v2"])
async def test_a_inutilizacao_trava_o_contador_na_ordem(cena, gravador, versao) -> None:
    assert (await cena.inutilizar(versao)).status_code in (200, 201)
    gravador.conferir_o_contador()


CAMINHOS = [("5", "v1-transmitir"), ("5", "regularizar"), ("4", "v1-epec"), ("4", "regularizar")]


@pytest.mark.parametrize(("tp_emis", "caminho"), CAMINHOS)
async def test_o_reenvio_da_recusada_trava_o_contador_na_ordem(
    cena, gravador, tp_emis, caminho
) -> None:
    _, b, chave = await _recusada_em_contingencia(cena, tp_emis)
    gravador.transacoes.clear()
    feita = await _agir(cena, caminho, b, chave)
    assert feita.status_code == 200, feita.text
    gravador.conferir_o_contador()


@pytest.mark.parametrize("tp_emis", ["4", "5"])
async def test_o_worker_trava_o_contador_na_ordem(cena, gravador, tp_emis) -> None:
    """A FS-DA sai na primeira rodada; a EPEC sem resposta manda o evento de novo."""
    if tp_emis == "4":
        cena.sefaz.evento = cai
    corpo = corpo_em_contingencia("nfe", tp_emis, serie=SERIE)
    await emitir(cena.cliente, cena.tenant, "nfe", corpo)
    cena.sefaz.evento = epec()
    gravador.transacoes.clear()
    await rodar_worker(cena.sefaz)
    gravador.conferir_o_contador()


async def _substituir_com_o_outro_esperando(cena, corpo: dict, outro):
    """Emite `corpo` e, com o contador já na mão dela, começa `outro`; a emissão só segue quando `outro` espera no banco."""
    return await com_o_outro_esperando(
        emitir(cena.cliente, cena.tenant, "nfe", corpo),
        lambda texto: GRAVA_CONTADOR.match(texto) and "do update" in texto,
        outro,
    )


@pytest.mark.parametrize("nova", ["1", "5"])
@pytest.mark.parametrize(("tp_emis", "caminho"), CAMINHOS)
async def test_o_reenvio_e_a_substituta_ao_mesmo_tempo_nao_se_travam(
    cena, tp_emis, caminho, nova
) -> None:
    """A substituta C, irmã de B, tem o contador e vai pedir a linha de B; o reenvio de B segurava a linha dela e pedia o
    contador: o banco derrubava um dos dois, em 500."""
    a, b, chave = await _recusada_em_contingencia(cena, tp_emis)
    nova_nota, reenvio = await _substituir_com_o_outro_esperando(
        cena, _no_lugar_de(a, nova), lambda: _agir(cena, caminho, b, chave)
    )
    # Uma venda, uma nota: a substituta sai, e o reenvio é recusado com código.
    assert nova_nota.status_code == 201, nova_nota.text
    assert reenvio.status_code == 409, reenvio.text
    assert reenvio.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL", reenvio.text


@pytest.mark.parametrize("tp_emis", ["4", "5"])
async def test_o_worker_e_a_substituta_ao_mesmo_tempo_nao_se_travam(cena, tp_emis) -> None:
    """B volta à fila depois de C conferir a venda: o worker a transmite, e C é recusada com código."""
    a, _, _ = await _recusada_em_contingencia(cena, tp_emis)

    async def worker() -> dict[str, int]:
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(update(DocumentoContingencia).values(status="pendente"))
            await sessao.commit()
        return await rodar_worker(cena.sefaz)

    recusada, contagem = await _substituir_com_o_outro_esperando(cena, _no_lugar_de(a, "1"), worker)
    assert recusada.status_code == 409, recusada.text
    assert recusada.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL", recusada.text
    assert contagem["falhas"] == 0 and contagem["autorizadas"] == (tp_emis == "5"), contagem
