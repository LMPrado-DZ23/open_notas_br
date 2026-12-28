"""A venda reemitida em contingência com a chave da primeira, que o autorizador já tinha autorizado (`cStat` 120 gravado
`rejeitado` pela versão anterior): a consulta devolve a chave a quem assinou o XML autorizado, por qualquer rota e pelos
dois workers, e a substituta não sai enquanto a primeira nota não tiver desfecho. Rota real, PostgreSQL real e o
autorizador dublê de `tests.contingencia_v2_comum`.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta

import pytest
from app.api.v2 import devolucao
from app.contingencia import desfecho, regularizacao_nfce
from app.core import auditoria
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from sqlalchemy import func, select, update

from tests.contingencia_v2_comum import (
    Autoridade,
    avisos,
    cai,
    cancelamento,
    chave_de,
    com_webhook,
    corpo_em_contingencia,
    emitir,
    recusa,
    rodar_worker,
    rota,
)
from tests.contrato_v2_comum import situacao
from tests.test_nfe_autorizada_com_alerta import _corpo, _legado, autoriza, consulta_120, sefaz

__all__ = ["sefaz"]

ALERTA = {"cStat": "120", "xMotivo": "Autorizado o uso da NF-e, com alerta"}
OFFLINE, EPEC, FSDA = ("nfce", "9"), ("nfe", "4"), ("nfe", "5")


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


async def _gravar(*comandos) -> None:
    async with obter_sessionmaker()() as outra:
        for comando in comandos:
            await outra.execute(comando)
        await outra.commit()


def _pedido(modelo: str, tp_emis: str, **extra) -> dict:
    return (
        _corpo(modelo, **extra)
        if tp_emis == "1"
        else corpo_em_contingencia(modelo, tp_emis, **extra)
    )


async def _reemitida(
    cliente, tenant, sefaz, sessao_db, modelo: str, de: str, para: str, *, enviada: bool = True
) -> tuple[str, str, str]:
    """A, autorizada com 120 e gravada `rejeitado`; B a substitui (a versão anterior deixava). `enviada`: B foi ao
    autorizador e recebeu 204. Devolve as duas referências e a chave de A."""
    a = _pedido(modelo, de)
    primeira = await _legado(cliente, tenant, sefaz, sessao_db, modelo, a)
    recusada = {"cStat": "999", "xMotivo": "x"}
    await _gravar(
        update(DocumentoV2).values(rejeicao=recusada),
        update(DocumentoContingencia).values(ultimo_cstat="999"),
    )
    b = _pedido(modelo, para, substitui_referencia=a["referencia"], natOp="OUTRA NATUREZA")
    sefaz.envio = recusa("204", "Duplicidade de NF-e")
    segunda = await emitir(cliente, tenant, modelo, b)
    assert segunda.json()["estado"] == "em_contingencia", segunda.text
    if de == para:
        assert segunda.json()["chave"] == primeira["chave"]
    if enviada:
        await rota(cliente, tenant, modelo, b["referencia"], "/regularizar")
    await _gravar(
        update(DocumentoV2).where(DocumentoV2.referencia == a["referencia"]).values(rejeicao=ALERTA)
    )
    consulta_120(sefaz)
    return a["referencia"], b["referencia"], primeira["chave"]


async def _worker(sefaz, modelo: str) -> dict[str, int]:
    """Uma rodada do worker do modelo, com a fila vencida."""
    await _gravar(update(DocumentoContingencia).values(proxima_tentativa=None))
    if modelo == "nfe":
        return await rodar_worker(sefaz)

    class Transporte:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    async with obter_sessionmaker()() as sessao:
        return await regularizacao_nfce.processar_pendentes(
            sessao, transporte_de=lambda _sessao, _tenant: Transporte()
        )


async def _acionar(quem: str, cliente, tenant, sefaz, modelo: str, ref_a, ref_b, chave):
    """Cada caminho que pergunta pela chave da substituta. Devolve a resposta (ou a contagem do worker)."""
    if quem == "worker":
        return await _worker(sefaz, modelo)
    if quem.startswith("v1-"):
        await _gravar(update(DocumentoContingencia).values(proxima_tentativa=None))
        caminho = {
            "v1-reconciliar": f"/v1/{modelo}/{chave}/reconciliar?uf=GO",
            "v1-transmitir": f"/v1/contingencia/{chave}/transmitir",
            "v1-regularizacao": f"/v1/nfce/{chave}/regularizacao?uf=GO",
        }[quem]
        return await cliente.post(caminho, headers=tenant["cabecalho"])
    ref = ref_a if quem == "reconsultar-a" else ref_b
    sufixo = "/regularizar" if quem == "regularizar-b" else "/reconsultar"
    return await rota(cliente, tenant, modelo, ref, sufixo)


async def _conferir_devolvida(cliente, tenant, sefaz, modelo, ref_a, ref_b, chave) -> None:
    """A é a nota da venda, com XML, linha fechada e cancelamento; B terminou sem nota e sem a chave."""
    a = (await rota(cliente, tenant, modelo, ref_a)).json()
    b = (await rota(cliente, tenant, modelo, ref_b)).json()
    assert (a["estado"], a["chave"], a["prova"]["cStat"]) == ("autorizado", chave, "120")
    assert a["contingencia"]["situacao"] == "autorizada"
    assert (b["estado"], b["chave"], b["contingencia"]) == ("rejeitado", None, None)
    assert b["rejeicao"]["cStat"] == "204" and ref_a in b["rejeicao"]["xMotivo"]
    pendentes = await cliente.get("/v2/pendentes", headers=tenant["cabecalho"])
    assert pendentes.json()["itens"] == []
    xml = await rota(cliente, tenant, modelo, ref_a, "/xml")
    assert xml.status_code == 200 and b"<cStat>120</cStat>" in xml.content
    assert b"OUTRA NATUREZA" not in xml.content
    sefaz.evento = cancelamento
    cancelada = await rota(
        cliente,
        tenant,
        modelo,
        ref_a,
        "/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": "cancelar-0001",
            "dados": {"justificativa": "venda desfeita pelo cliente"},
        },
    )
    assert cancelada.json()["estado"] == "registrado", cancelada.text
    assert (await rota(cliente, tenant, modelo, ref_a)).json()["estado"] == "cancelado"


CAMINHOS = [
    *(
        pytest.param(cenario, quem, id=f"{cenario[1]}-{quem}")
        for cenario in (OFFLINE, EPEC, FSDA)
        for quem in (
            "reconsultar-a",
            "reconsultar-b",
            "regularizar-b",
            "worker",
            "v1-reconciliar",
            "v1-transmitir",
        )
    ),
    pytest.param(OFFLINE, "v1-regularizacao", id="9-v1-regularizacao"),
]


@pytest.mark.parametrize(("cenario", "quem"), CAMINHOS)
async def test_a_consulta_devolve_a_chave_a_primeira_em_todo_caminho(
    cliente, tenant_pronto, sefaz, sessao_db, cenario, quem
) -> None:
    modelo, tp_emis = cenario
    await com_webhook(cliente, tenant_pronto)
    ref_a, ref_b, chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, modelo, tp_emis, tp_emis
    )
    envios = sefaz.quantas("envio")

    feito = await _acionar(quem, cliente, tenant_pronto, sefaz, modelo, ref_a, ref_b, chave)

    if quem == "worker":
        assert feito["autorizadas"] == 1 and sum(feito.values()) == 1, feito
    else:
        assert feito.status_code == 200, feito.text
    dados = feito if quem == "worker" else feito.json()
    if quem in ("v1-reconciliar", "v1-regularizacao"):
        assert dados["autorizada"] is True and dados["protocolo"]
    if quem == "v1-reconciliar":
        assert dados["cstat"] == "120" and "OUTRA NATUREZA" not in dados["xml_autorizado"]
    if quem == "v1-transmitir":
        assert dados["autorizado"] is True and dados["contingencia"]["status"] == "autorizada"
    assert sefaz.quantas("envio") == envios
    for ref, estado in ((ref_a, "autorizado"), (ref_b, "rejeitado")):
        meus = await avisos(sessao_db, ref)
        assert [aviso for aviso in meus if aviso[0] == "documento.estado_alterado"][-1][1] == estado
    assert ("contingencia.saiu", "rejeitado") in await avisos(sessao_db, ref_b)
    await _conferir_devolvida(cliente, tenant_pronto, sefaz, modelo, ref_a, ref_b, chave)


@pytest.mark.parametrize("quem", ["worker", "v1-reconciliar"])
async def test_a_trilha_da_devolucao_diz_quem_pediu(
    cliente, tenant_pronto, sefaz, sessao_db, quem
) -> None:
    achados = await _reemitida(cliente, tenant_pronto, sefaz, sessao_db, "nfce", "9", "9")
    await _acionar(quem, cliente, tenant_pronto, sefaz, "nfce", *achados)
    prefixo = await sessao_db.scalar(select(Tenant.api_key_prefix))
    ator = regularizacao_nfce.ATOR if quem == "worker" else prefixo
    trilha = await sessao_db.scalars(
        select(AuditoriaEvento).where(AuditoriaEvento.acao == "v2.nfce.reconsultar")
    )
    eventos = [(e.ator, e.resultado, e.detalhe["cstat"]) for e in trilha if "motivo" in e.detalhe]
    assert sorted(eventos) == [
        (ator, "autorizado", "120"),
        (ator, "rejeitado", "204"),
    ]


async def test_tres_tentativas_a_chave_volta_a_quem_assinou(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """A (120) cedeu a B, recusada por outro motivo, que cedeu a C (204): a nota é a de A."""
    ref_a, ref_b, chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, "nfce", "9", "9", enviada=False
    )
    await _gravar(update(DocumentoV2).values(rejeicao=None))
    sefaz.consulta = lambda corpo: situacao(chave_de(corpo), cstat="217")
    sefaz.envio = recusa("225")
    regularizada = await rota(cliente, tenant_pronto, "nfce", ref_b, "/regularizar")
    assert regularizada.json()["estado"] == "rejeitado", regularizada.text
    c = corpo_em_contingencia("nfce", "9", substitui_referencia=ref_b, natOp="TERCEIRA")
    terceira = await emitir(cliente, tenant_pronto, "nfce", c)
    assert terceira.json()["chave"] == chave, terceira.text
    sefaz.envio = recusa("204", "Duplicidade de NF-e")
    await rota(cliente, tenant_pronto, "nfce", c["referencia"], "/regularizar")
    await _gravar(
        update(DocumentoV2).where(DocumentoV2.referencia == ref_a).values(rejeicao=ALERTA)
    )
    consulta_120(sefaz)

    lida = await rota(cliente, tenant_pronto, "nfce", ref_a, "/reconsultar")

    assert lida.status_code == 200, lida.text
    recusada = (await rota(cliente, tenant_pronto, "nfce", ref_b)).json()
    assert (recusada["estado"], recusada["rejeicao"]["cStat"]) == ("rejeitado", "225")
    await _conferir_devolvida(cliente, tenant_pronto, sefaz, "nfce", ref_a, c["referencia"], chave)


@pytest.mark.parametrize("cenario", [OFFLINE, EPEC], ids=["9", "4"])
@pytest.mark.parametrize("outro", ["reconsultar-a", "v1-transmitir", "v1-reconciliar", "worker"])
async def test_duas_requisicoes_simultaneas_devolvem_uma_vez(
    cliente, tenant_pronto, sefaz, sessao_db, transporte_falso, cenario, outro
) -> None:
    modelo, tp_emis = cenario
    ref_a, ref_b, chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, modelo, tp_emis, tp_emis
    )
    juntas, chamadas = asyncio.Barrier(2), []

    async def juntando(**dados) -> bytes:
        """O dublê, com as duas primeiras consultas na rede ao mesmo tempo."""
        if b"<consSitNFe" in dados["corpo"] and len(chamadas) < 2:
            chamadas.append(1)
            async with asyncio.timeout(20):
                await juntas.wait()
        return await sefaz(**dados)

    transporte_falso["impl"] = juntando
    envios = sefaz.quantas("envio")
    respostas = await asyncio.gather(
        _acionar("reconsultar-b", cliente, tenant_pronto, juntando, modelo, ref_a, ref_b, chave),
        _acionar(outro, cliente, tenant_pronto, juntando, modelo, ref_a, ref_b, chave),
    )
    assert len(chamadas) == 2
    for resposta in respostas:
        assert isinstance(resposta, dict) or resposta.status_code == 200, resposta
    assert sefaz.quantas("envio") == envios
    devolucoes = await sessao_db.scalar(
        select(func.count())
        .select_from(AuditoriaEvento)
        .where(
            AuditoriaEvento.acao == f"v2.{modelo}.reconsultar",
            AuditoriaEvento.detalhe["motivo"].astext.like("chave devolvida%"),
        )
    )
    assert devolucoes == 1
    await _conferir_devolvida(cliente, tenant_pronto, sefaz, modelo, ref_a, ref_b, chave)


@pytest.mark.parametrize("cenario", [OFFLINE, EPEC], ids=["9", "4"])
async def test_queda_no_meio_da_devolucao_nao_grava_metade(
    cliente, tenant_pronto, sefaz, sessao_db, monkeypatch, cenario
) -> None:
    modelo, tp_emis = cenario
    ref_a, ref_b, chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, modelo, tp_emis, tp_emis
    )

    async def foto() -> tuple:
        async with obter_sessionmaker()() as sessao:
            registros = await sessao.execute(
                select(
                    DocumentoV2.referencia,
                    DocumentoV2.estado,
                    FiscalDocument.chave,
                    FiscalDocument.protocolo,
                )
                .join(FiscalDocument, FiscalDocument.id == DocumentoV2.fiscal_document_id)
                .order_by(DocumentoV2.referencia)
            )
            linhas = await sessao.execute(
                select(DocumentoContingencia.fiscal_document_id, DocumentoContingencia.status)
            )
            return tuple(map(tuple, registros)), tuple(map(tuple, linhas))

    antes = await foto()
    original = auditoria.registrar

    async def cai_na_trilha(db, *, resultado, **dados):
        if resultado == "rejeitado":
            raise RuntimeError("o processo caiu no meio da devolução")
        return await original(db, resultado=resultado, **dados)

    monkeypatch.setattr(auditoria, "registrar", cai_na_trilha)
    with pytest.raises(RuntimeError, match="no meio da devolução"):
        await rota(cliente, tenant_pronto, modelo, ref_b, "/reconsultar")
    assert await foto() == antes
    monkeypatch.setattr(auditoria, "registrar", original)

    assert (await rota(cliente, tenant_pronto, modelo, ref_b, "/reconsultar")).status_code == 200
    await _conferir_devolvida(cliente, tenant_pronto, sefaz, modelo, ref_a, ref_b, chave)


async def test_queda_depois_da_devolucao_a_linha_ja_esta_fechada(
    cliente, tenant_pronto, sefaz, sessao_db, monkeypatch
) -> None:
    """O worker que cai entre a devolução e a releitura da linha não deixa nada por fazer."""
    ref_a, ref_b, chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, "nfce", "9", "9"
    )

    async def some(*_args, **_kwargs):
        raise RuntimeError("o worker caiu")

    monkeypatch.setattr(regularizacao_nfce, "_reler", some)
    assert (await _worker(sefaz, "nfce"))["falhas"] == 1
    monkeypatch.undo()
    # No banco, antes de qualquer leitura pela rota, que também acertaria a linha.
    async with obter_sessionmaker()() as sessao:
        assert await sessao.scalar(select(DocumentoContingencia.status)) == "autorizada"
    await _conferir_devolvida(cliente, tenant_pronto, sefaz, "nfce", ref_a, ref_b, chave)


@pytest.mark.parametrize("cenario", [OFFLINE, EPEC], ids=["9", "4"])
async def test_xml_que_ninguem_da_venda_assinou_e_divergencia_e_nada_e_autorizado(
    cliente, tenant_pronto, sefaz, sessao_db, cenario
) -> None:
    modelo, tp_emis = cenario
    await com_webhook(cliente, tenant_pronto)
    _ref_a, ref_b, chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, modelo, tp_emis, tp_emis
    )
    sefaz.recebidas[chave] = re.sub(
        rb"<DigestValue>[^<]+</DigestValue>",
        b"<DigestValue>" + b"A" * 27 + b"=</DigestValue>",
        sefaz.recebidas[chave],
        count=1,
    )
    envios = sefaz.quantas("envio")
    resposta = await rota(cliente, tenant_pronto, modelo, ref_b, "/reconsultar")
    assert (resposta.status_code, resposta.json()["codigo"]) == (409, "AUTORIZACAO_DE_OUTRO_XML")
    transmitir = await cliente.post(
        f"/v1/contingencia/{chave}/transmitir", headers=tenant_pronto["cabecalho"]
    )
    assert transmitir.status_code == 409, transmitir.text
    assert (await _worker(sefaz, modelo))["adiadas"] == 1
    assert sefaz.quantas("envio") == envios
    b = (await rota(cliente, tenant_pronto, modelo, ref_b)).json()
    assert (b["estado"], b["chave"], b["prova"]["nProt"]) == ("em_contingencia", chave, None)
    assert b["rejeicao"]["codigo"] == "AUTORIZACAO_DE_OUTRO_XML"
    divergentes = [
        tipo
        for tipo, _ in await avisos(sessao_db, ref_b)
        if tipo == "documento.autorizacao_divergente"
    ]
    assert len(divergentes) == 1


# --------------------------------------------------------------------- a linha antiga entra na fila dos workers


@pytest.mark.parametrize("cenario", [OFFLINE, EPEC, FSDA], ids=["9", "4", "5"])
@pytest.mark.parametrize("desfecho_da_consulta", ["autorizada", "sem-resposta", "nao-consta"])
async def test_worker_recolhe_a_linha_antiga_com_120(
    cliente, tenant_pronto, sefaz, sessao_db, cenario, desfecho_da_consulta
) -> None:
    modelo, tp_emis = cenario
    corpo = corpo_em_contingencia(modelo, tp_emis)
    antes = await _legado(cliente, tenant_pronto, sefaz, sessao_db, modelo, corpo)
    envios = sefaz.quantas("envio")
    consulta_120(sefaz)
    if desfecho_da_consulta == "sem-resposta":
        sefaz.consulta = cai
    elif desfecho_da_consulta == "nao-consta":
        sefaz.recebidas.clear()

    contagem = await _worker(sefaz, modelo)

    lida = (await rota(cliente, tenant_pronto, modelo, corpo["referencia"])).json()
    if desfecho_da_consulta == "sem-resposta":
        assert contagem["adiadas"] == 1 and sum(contagem.values()) == 1
        assert (lida["estado"], lida["contingencia"]["situacao"]) == (
            "em_contingencia",
            "sem_confirmacao",
        )
        assert sefaz.quantas("envio") == envios
        espera = await sessao_db.scalar(select(DocumentoContingencia.proxima_tentativa))
        assert espera > datetime.now(UTC) + timedelta(seconds=30)
        return
    assert contagem["autorizadas"] == 1 and sum(contagem.values()) == 1
    assert (lida["estado"], lida["chave"]) == ("autorizado", antes["chave"])
    # Não consta: a nota nunca chegou, e é a mesma que sai agora, uma vez.
    assert sefaz.quantas("envio") == envios + (desfecho_da_consulta == "nao-consta")


async def test_worker_nao_recolhe_a_rejeitada_de_verdade(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    for modelo, tp_emis in (OFFLINE, EPEC):
        await _legado(
            cliente, tenant_pronto, sefaz, sessao_db, modelo, corpo_em_contingencia(modelo, tp_emis)
        )
    await _gravar(update(DocumentoContingencia).values(ultimo_cstat="999"))
    for modelo in ("nfce", "nfe"):
        assert sum((await _worker(sefaz, modelo)).values()) == 0


# --------------------------------------------------------------- a substituta espera o desfecho da primeira nota


PENDENTES = [
    pytest.param(modelo, de, para, id=f"{de}-{para}-{modelo}")
    for modelo, de, para in (
        ("nfce", "1", "9"),
        ("nfce", "9", "9"),
        ("nfe", "1", "4"),
        ("nfe", "1", "5"),
        ("nfe", "4", "4"),
    )
]
TRANSMISSOES = ["regularizar-b", "worker", "v1-transmitir"]


async def _chave_de_b(ref_b: str) -> str:
    async with obter_sessionmaker()() as sessao:
        return await sessao.scalar(
            select(FiscalDocument.chave)
            .join(DocumentoV2, DocumentoV2.fiscal_document_id == FiscalDocument.id)
            .where(DocumentoV2.referencia == ref_b)
        )


@pytest.mark.parametrize("quem", TRANSMISSOES)
@pytest.mark.parametrize(("modelo", "de", "para"), PENDENTES)
async def test_substituta_pendente_nao_sai_com_a_primeira_incerta(
    cliente, tenant_pronto, sefaz, sessao_db, modelo, de, para, quem
) -> None:
    ref_a, ref_b, chave_a = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, modelo, de, para, enviada=False
    )
    envios, eventos = sefaz.quantas("envio"), sefaz.quantas("evento")
    sefaz.consulta = lambda corpo: situacao(chave_de(corpo), cstat="656")

    feito = await _acionar(
        quem, cliente, tenant_pronto, sefaz, modelo, ref_a, ref_b, await _chave_de_b(ref_b)
    )

    if quem == "worker":
        assert feito["adiadas"] == 1 and sum(feito.values()) == 1, feito
    else:
        assert (feito.status_code, feito.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
        assert ref_a in feito.json()["detail"]
        # A nota da venda pode estar autorizada: é a primeira.
        assert feito.json()["pode_ter_sido_processada"] is True
    # Perguntou pela primeira, e nada saiu.
    assert [chave for servico, _, chave in sefaz.chamadas if servico == "consulta"] == [chave_a]
    assert (sefaz.quantas("envio"), sefaz.quantas("evento")) == (envios, eventos)
    assert (await rota(cliente, tenant_pronto, modelo, ref_b)).json()["estado"] == "em_contingencia"


@pytest.mark.parametrize("quem", TRANSMISSOES)
@pytest.mark.parametrize(("modelo", "de", "para"), PENDENTES)
async def test_primeira_que_nao_consta_termina_sem_nota_e_a_substituta_sai(
    cliente, tenant_pronto, sefaz, sessao_db, modelo, de, para, quem
) -> None:
    ref_a, ref_b, _chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, modelo, de, para, enviada=False
    )
    sefaz.recebidas.clear()
    sefaz.envio = autoriza()
    chave_b = await _chave_de_b(ref_b)
    await _acionar(quem, cliente, tenant_pronto, sefaz, modelo, ref_a, ref_b, chave_b)
    a = (await rota(cliente, tenant_pronto, modelo, ref_a)).json()
    b = (await rota(cliente, tenant_pronto, modelo, ref_b)).json()
    assert (a["estado"], a["rejeicao"]["cStat"]) == ("erro_envio", "217")
    assert (b["estado"], b["chave"]) == ("autorizado", chave_b)


@pytest.mark.parametrize("quem", TRANSMISSOES)
@pytest.mark.parametrize("cenario", [OFFLINE, EPEC], ids=["9", "4"])
async def test_primeira_autorizada_leva_a_chave_antes_de_a_substituta_sair(
    cliente, tenant_pronto, sefaz, sessao_db, cenario, quem
) -> None:
    modelo, tp_emis = cenario
    ref_a, ref_b, chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, modelo, tp_emis, tp_emis, enviada=False
    )
    envios = sefaz.quantas("envio")
    feito = await _acionar(quem, cliente, tenant_pronto, sefaz, modelo, ref_a, ref_b, chave)
    assert quem == "worker" or feito.status_code == 200, feito.text
    assert sefaz.quantas("envio") == envios
    await _conferir_devolvida(cliente, tenant_pronto, sefaz, modelo, ref_a, ref_b, chave)


async def test_reconsulta_da_substituta_pendente_pergunta_pela_primeira(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    for quem in ("reconsultar-a", "reconsultar-b"):
        sefaz.recebidas.clear()
        ref_a, ref_b, chave = await _reemitida(
            cliente, tenant_pronto, sefaz, sessao_db, "nfce", "9", "9", enviada=False
        )
        await _acionar(quem, cliente, tenant_pronto, sefaz, "nfce", ref_a, ref_b, chave)
        a = (await rota(cliente, tenant_pronto, "nfce", ref_a)).json()
        b = (await rota(cliente, tenant_pronto, "nfce", ref_b)).json()
        assert (a["estado"], b["estado"]) == ("autorizado", "rejeitado")


async def test_offline_com_outra_chave_sai_depois_de_a_primeira_ser_autorizada(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """A off-line já foi entregue ao consumidor e tem de ser transmitida (MOC 7.0 Anexo IV); a primeira, autorizada, sai
    pelo cancelamento por substituição, que exige a substituta autorizada (NT 2018.004)."""
    ref_a, ref_b, chave_a = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, "nfce", "1", "9", enviada=False
    )
    sefaz.envio = autoriza()
    assert (await _worker(sefaz, "nfce"))["autorizadas"] == 1
    ordem = [(servico, chave) for servico, _, chave in sefaz.chamadas][-2:]
    assert ordem == [("consulta", chave_a), ("envio", await _chave_de_b(ref_b))]
    for ref in (ref_a, ref_b):
        lida = (await rota(cliente, tenant_pronto, "nfce", ref)).json()
        assert lida["estado"] == "autorizado"
    sefaz.evento = cancelamento
    chave_b = await _chave_de_b(ref_b)
    evento = {
        "tipo": "cancelamento_substituicao",
        "idempotencia": "substituir-0001",
        "dados": {"justificativa": "emitida em duplicidade", "chave_substituta": chave_b},
    }
    pedido = await rota(cliente, tenant_pronto, "nfce", ref_a, "/eventos", json=evento)
    assert pedido.json()["estado"] == "registrado", pedido.text
    lidas = [(await rota(cliente, tenant_pronto, "nfce", ref)).json() for ref in (ref_a, ref_b)]
    assert [lida["estado"] for lida in lidas] == ["cancelado", "autorizado"]


async def test_documento_so_da_v1_nao_tem_primeira_nota(cliente, tenant_pronto, sefaz) -> None:
    corpo = corpo_em_contingencia("nfce", "9")
    await emitir(cliente, tenant_pronto, "nfce", corpo)
    async with obter_sessionmaker()() as sessao:
        linha = await sessao.scalar(select(DocumentoContingencia))
        await sessao.execute(update(DocumentoV2).values(fiscal_document_id=None))
        autoridade = Autoridade()
        assert not await desfecho.resolver_anterior(
            sessao, linha=linha, transporte=autoridade, ator="x"
        )
    assert autoridade.chamadas == []


@pytest.mark.parametrize("resposta", ["fora-do-leiaute", "de-outra-chave"])
async def test_resposta_que_nao_e_da_primeira_nao_libera_a_substituta(
    cliente, tenant_pronto, sefaz, sessao_db, resposta
) -> None:
    ref_a, ref_b, _chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, "nfce", "1", "9", enviada=False
    )
    envios = sefaz.quantas("envio")
    alheia = "52260111222333000181650010000009991000009990"
    sefaz.consulta = lambda corpo: (
        situacao(alheia, cstat="217")
        if resposta == "de-outra-chave"
        else situacao(chave_de(corpo), cstat="fora")
    )
    feito = await rota(cliente, tenant_pronto, "nfce", ref_b, "/regularizar")
    assert (feito.status_code, feito.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
    assert ref_a in feito.json()["detail"] and sefaz.quantas("envio") == envios


async def test_devolucao_que_outra_requisicao_fez_antes_da_trava(
    cliente, tenant_pronto, sefaz, sessao_db, monkeypatch
) -> None:
    """A chave que saiu do documento sem a autorização da outra gravada não devolve nada: a consulta fica sem desfecho."""
    _ref_a, ref_b, chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, "nfce", "9", "9"
    )
    original = devolucao.travar

    async def some_a_chave(db, tenant_id, recurso: str) -> None:
        if recurso.startswith("contingencia:"):
            await _gravar(
                update(FiscalDocument).where(FiscalDocument.chave == chave).values(chave=None)
            )
        await original(db, tenant_id, recurso)

    monkeypatch.setattr(devolucao, "travar", some_a_chave)
    resposta = await rota(cliente, tenant_pronto, "nfce", ref_b, "/reconsultar")
    assert (resposta.status_code, resposta.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")


async def test_v1_nao_diz_autorizada_quando_a_chave_mudou_de_nota_sem_a_prova(
    cliente, tenant_pronto, sefaz, sessao_db, monkeypatch
) -> None:
    """Entre a consulta e a trava, a chave foi para o documento de A, ainda sem a autorização gravada."""
    ref_a, ref_b, chave = await _reemitida(
        cliente, tenant_pronto, sefaz, sessao_db, "nfce", "9", "9"
    )
    ids = {
        ref: await sessao_db.scalar(
            select(DocumentoV2.fiscal_document_id).where(DocumentoV2.referencia == ref)
        )
        for ref in (ref_a, ref_b)
    }
    await sessao_db.rollback()
    original = devolucao.travar

    async def muda_de_nota(db, tenant_id, recurso: str) -> None:
        if recurso.startswith("contingencia:"):
            await _gravar(
                update(FiscalDocument).where(FiscalDocument.id == ids[ref_b]).values(chave=None),
                update(FiscalDocument).where(FiscalDocument.id == ids[ref_a]).values(chave=chave),
            )
        await original(db, tenant_id, recurso)

    monkeypatch.setattr(devolucao, "travar", muda_de_nota)
    resposta = await cliente.post(
        f"/v1/nfce/{chave}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
    )
    assert (resposta.status_code, resposta.json()["codigo"]) == (404, "DOCUMENTO_NAO_ENCONTRADO")
