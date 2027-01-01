"""A chave cedida à substituta e a tentativa anterior que chega tarde ao autorizador (MOC 7.0 §5.1.6): uma venda, uma
nota; o "não consta" (217) não é definitivo; corridas entre reconsultas e com o envio da substituta. Rota real,
PostgreSQL real e o autorizador dublê de `tests.contingencia_v2_comum`.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta

import pytest
from app.api.v2 import devolucao, documentos
from app.contrato_v2 import venda
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, NfeInutilizacao
from app.db.models.tenant import Tenant
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import obter_sessionmaker
from lxml import etree
from sqlalchemy import func, select, text, update

from tests.contingencia_v2_comum import (
    NS,
    NS_DSIG,
    URL_NORMAL,
    Autoridade,
    avisos,
    cadastrar_endpoints,
    cancelamento,
    chave_de,
    com_webhook,
    corpo_em_contingencia,
    emitir,
    prot_nfe,
    recusa,
    rota,
)
from tests.contrato_v2_comum import _envelope, pedido
from tests.test_v2_contingencia_nfe import (
    CANCELAMENTO,
    _autorizados,
    _cedeu_e_chegou_tarde,
    _corpo_cedente,
    _linha,
)


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def sefaz(tenant_pronto, transporte_falso, sessao_db) -> Autoridade:
    await cadastrar_endpoints(sessao_db)
    autoridade = Autoridade()
    transporte_falso["impl"] = autoridade
    return autoridade


async def _executar(*comandos) -> None:
    """Outra transação, como outra requisição faria no meio desta."""
    async with obter_sessionmaker()() as outra:
        for comando in comandos:
            await outra.execute(comando)
        await outra.commit()


async def _erro_envio(cliente, tenant, sefaz, modelo: str = "nfe", tp_emis: str = "1", **extra):
    """A sai e cai sem resposta, e a reconsulta logo depois recebe 217: `erro_envio`. Devolve o pedido, o lote que
    ainda não chegou (para o teste entregar quando quiser) e o documento lido."""
    atrasado: dict[str, bytes] = {}

    def atrasa(corpo: bytes) -> bytes:
        atrasado.setdefault(chave_de(corpo), corpo)
        raise TimeoutError("a resposta se perdeu e o lote ainda não chegou")

    sefaz.envio = atrasa
    corpo = _corpo_cedente(modelo, tp_emis, **extra)
    assert (await emitir(cliente, tenant, modelo, corpo)).status_code == 504
    lido = (await rota(cliente, tenant, modelo, corpo["referencia"], "/reconsultar")).json()
    assert lido["estado"] == "erro_envio", lido
    return corpo, atrasado, lido


# ---------------------------------------------------------------- ALTO-1: uma venda, uma nota


async def test_depois_da_devolucao_a_venda_nao_aceita_outra_nota(cliente, tenant_pronto, sefaz):
    ref_a, ref_b, _chave = await _cedeu_e_chegou_tarde(cliente, tenant_pronto, sefaz, "nfe", "1")
    assert (await rota(cliente, tenant_pronto, "nfe", ref_b, "/reconsultar")).json()[
        "estado"
    ] == "rejeitado"
    sefaz.envio = Autoridade().envio
    for substituida in (ref_b, ref_a):
        corpo = _corpo_cedente("nfe", "1", substitui_referencia=substituida, natOp="C")
        barrada = await emitir(cliente, tenant_pronto, "nfe", corpo)
        assert barrada.status_code == 409, barrada.text
        assert barrada.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
        assert "autorizad" in barrada.json()["detail"]
        # B está `rejeitado`: quem barra é A, autorizada na mesma venda, e a resposta diz qual.
        assert substituida == ref_a or ref_a in barrada.json()["detail"]
    assert sefaz.quantas("envio") == 2  # A e B; nenhuma outra saiu


async def test_divergencia_aberta_barra_outra_substituta_da_primeira(cliente, tenant_pronto, sefaz):
    ref_a, ref_b, chave = await _cedeu_e_chegou_tarde(cliente, tenant_pronto, sefaz, "nfe", "1")
    sefaz.recebidas[chave] = re.sub(
        rb"<DigestValue>[^<]+</DigestValue>",
        b"<DigestValue>" + b"A" * 27 + b"=</DigestValue>",
        sefaz.recebidas[chave],
        count=1,
    )
    assert (await rota(cliente, tenant_pronto, "nfe", ref_b, "/reconsultar")).status_code == 409
    sefaz.envio = Autoridade().envio
    corpo = _corpo_cedente("nfe", "1", substitui_referencia=ref_a, natOp="C")
    barrada = await emitir(cliente, tenant_pronto, "nfe", corpo)
    assert barrada.status_code == 409 and ref_b in barrada.json()["detail"], barrada.text


# ---------------------------------------------------------------- ALTO-2: o 217 não é definitivo


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_lote_que_chega_depois_do_217_autoriza_na_reconsulta_sem_substituta(
    modelo, cliente, tenant_pronto, sefaz, sessao_db
):
    await com_webhook(cliente, tenant_pronto)
    corpo, atrasado, lido = await _erro_envio(cliente, tenant_pronto, sefaz, modelo)
    consultas = sefaz.quantas("consulta")
    sem_nota = await rota(cliente, tenant_pronto, modelo, corpo["referencia"], "/reconsultar")
    assert sem_nota.json()["estado"] == "erro_envio" and sefaz.quantas("consulta") == consultas + 1
    sefaz.recebidas.update(atrasado)
    autorizada = await rota(cliente, tenant_pronto, modelo, corpo["referencia"], "/reconsultar")
    assert (autorizada.json()["estado"], autorizada.json()["chave"]) == (
        "autorizado",
        lido["chave"],
    )
    assert (await avisos(sessao_db, corpo["referencia"]))[-1] == (
        "documento.estado_alterado",
        "autorizado",
    )


@pytest.mark.parametrize("simulada", [False, True], ids=["real", "simulada"])
async def test_numero_inutilizado_encerra_o_erro_envio_sem_perguntar(
    cliente, tenant_pronto, sefaz, sessao_db, simulada
):
    """A faixa simulada não prova nada da nota de homologação: a pergunta sai, e acha a nota."""
    corpo, atrasado, lido = await _erro_envio(cliente, tenant_pronto, sefaz)
    sessao_db.add(
        NfeInutilizacao(
            tenant_id=await sessao_db.scalar(select(Tenant.id)),
            cuf="52",
            ano="26",
            cnpj=lido["chave"][6:20],
            modelo="55",
            serie=str(lido["serie"]),
            numero_inicial=str(lido["numero"]),
            numero_final=str(lido["numero"]),
            justificativa="numero pulado na emissao",
            cstat="102",
            xml_pedido="<infInut><tpAmb>2</tpAmb></infInut>",
            simulada=simulada,
        )
    )
    await sessao_db.commit()
    sefaz.recebidas.update(atrasado)
    consultas = sefaz.quantas("consulta")
    lida = await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/reconsultar")
    assert lida.json()["estado"] == ("autorizado" if simulada else "erro_envio")
    assert sefaz.quantas("consulta") == consultas + simulada


async def test_substituta_rejeitada_por_outro_motivo_nao_esconde_a_autorizacao_da_primeira(
    cliente, tenant_pronto, sefaz, sessao_db
):
    """B herdou a chave e foi rejeitada por 225; C, irmã com outro número, também. O lote de A chega: a reconsulta de A
    pergunta pela chave que está com B, e a autorização volta a A. B continua rejeitada, sem a chave."""
    await com_webhook(cliente, tenant_pronto)
    corpo, atrasado, lido = await _erro_envio(cliente, tenant_pronto, sefaz)
    sefaz.envio = recusa("225", "Falha no schema")
    ref_a = corpo["referencia"]
    b = _corpo_cedente("nfe", "1", substitui_referencia=ref_a, natOp="SEGUNDA")
    herdeira = (await emitir(cliente, tenant_pronto, "nfe", b)).json()
    assert (herdeira["estado"], herdeira["chave"]) == ("rejeitado", lido["chave"])
    c = _corpo_cedente("nfe", "1", substitui_referencia=ref_a, natOp="TERCEIRA")
    irma = (await emitir(cliente, tenant_pronto, "nfe", c)).json()
    assert irma["estado"] == "rejeitado" and irma["chave"] not in (None, lido["chave"])
    sefaz.recebidas.update(atrasado)

    a = await rota(cliente, tenant_pronto, "nfe", ref_a, "/reconsultar")
    assert (a.json()["estado"], a.json()["chave"]) == ("autorizado", lido["chave"]), a.text
    b_lida = (await rota(cliente, tenant_pronto, "nfe", b["referencia"])).json()
    assert (b_lida["estado"], b_lida["chave"]) == ("rejeitado", None)
    assert b_lida["rejeicao"]["cStat"] == "225"
    assert (await avisos(sessao_db, b["referencia"]))[-1] == (
        "documento.estado_alterado",
        "rejeitado",
    )
    assert len(await avisos(sessao_db, b["referencia"])) == 1


async def test_substituta_pela_svc_com_outra_chave_nao_esconde_a_autorizacao_da_primeira(
    cliente, tenant_pronto, sefaz
):
    """B foi pela SVC (outro `tpEmis`, outra chave) e foi autorizada; o lote de A chega depois. As duas notas existem
    no autorizador, e a reconsulta de A agora diz isso, em vez de `erro_envio`."""
    corpo, atrasado, lido = await _erro_envio(cliente, tenant_pronto, sefaz)
    sefaz.envio = Autoridade().envio
    b = corpo_em_contingencia("nfe", "7", substitui_referencia=corpo["referencia"])
    pela_svc = (await emitir(cliente, tenant_pronto, "nfe", b)).json()
    assert pela_svc["estado"] == "autorizado" and pela_svc["chave"] != lido["chave"]
    sefaz.recebidas.update(atrasado)
    a = (await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/reconsultar")).json()
    assert (a["estado"], a["chave"]) == ("autorizado", lido["chave"])
    # Duas notas reais da mesma venda: cada leitura aponta a outra, e o emitente cancela uma no prazo.
    assert a["outra_nota_da_venda"] == b["referencia"]
    lida_b = (await rota(cliente, tenant_pronto, "nfe", b["referencia"])).json()
    assert lida_b["outra_nota_da_venda"] == corpo["referencia"]
    sefaz.evento = cancelamento
    assert (
        await rota(cliente, tenant_pronto, "nfe", b["referencia"], "/eventos", json=CANCELAMENTO)
    ).json()["estado"] == "registrado"
    depois = (await rota(cliente, tenant_pronto, "nfe", corpo["referencia"])).json()
    assert depois["outra_nota_da_venda"] is None
    # A cancelada também não aponta mais a outra: a venda tem uma nota só.
    lida_b = (await rota(cliente, tenant_pronto, "nfe", b["referencia"])).json()
    assert (lida_b["estado"], lida_b["outra_nota_da_venda"]) == ("cancelado", None)


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
async def test_reconciliacao_da_v1_leva_o_v2_junto(
    modelo, cliente, tenant_pronto, sefaz, sessao_db
):
    await com_webhook(cliente, tenant_pronto)
    corpo, atrasado, lido = await _erro_envio(cliente, tenant_pronto, sefaz, modelo)
    sefaz.recebidas.update(atrasado)
    v1 = await cliente.post(
        f"/v1/{modelo}/{lido['chave']}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
    )
    assert v1.status_code == 200 and v1.json()["autorizada"] is True, v1.text
    v2 = (await rota(cliente, tenant_pronto, modelo, corpo["referencia"])).json()
    assert v2["estado"] == "autorizado"
    assert (await avisos(sessao_db, corpo["referencia"]))[-1] == (
        "documento.estado_alterado",
        "autorizado",
    )
    sefaz.evento = cancelamento
    cancelado = await rota(
        cliente, tenant_pronto, modelo, corpo["referencia"], "/eventos", json=CANCELAMENTO
    )
    assert (cancelado.status_code, cancelado.json()["estado"]) == (201, "registrado"), (
        cancelado.text
    )


async def test_reconsulta_do_v2_acompanha_a_prova_que_outra_rota_gravou(
    cliente, tenant_pronto, sefaz, sessao_db
):
    """O documento ganhou a prova por outra rota e o registro ainda diz `erro_envio`: a reconsulta acompanha sem
    perguntar de novo."""
    await com_webhook(cliente, tenant_pronto)
    corpo, atrasado, lido = await _erro_envio(cliente, tenant_pronto, sefaz)
    sefaz.recebidas.update(atrasado)
    await cliente.post(
        f"/v1/nfe/{lido['chave']}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
    )
    await _executar(
        update(DocumentoV2)
        .where(DocumentoV2.referencia == corpo["referencia"])
        .values(estado="erro_envio")
    )
    consultas = sefaz.quantas("consulta")
    lida = (await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/reconsultar")).json()
    assert lida["estado"] == "autorizado" and sefaz.quantas("consulta") == consultas


async def test_reconciliacao_da_v1_nao_mexe_na_contingencia_que_o_v2_conduz(
    cliente, tenant_pronto, sefaz, sessao_db
):
    """FS-DA em contingência que o autorizador já tem: a v1 grava a prova, e o registro do v2 fica com quem conduz a
    contingência (a leitura dela o sincroniza), sem aviso extra daqui."""
    doc = (await emitir(cliente, tenant_pronto, "nfe", corpo_em_contingencia("nfe", "5"))).json()
    assert doc["estado"] == "em_contingencia"
    xml = await rota(cliente, tenant_pronto, "nfe", doc["referencia"], "/xml")
    sefaz.recebidas[doc["chave"]] = xml.content
    v1 = await cliente.post(
        f"/v1/nfe/{doc['chave']}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
    )
    assert v1.status_code == 200 and v1.json()["autorizada"] is True, v1.text
    gravado = await sessao_db.scalar(
        select(DocumentoV2.estado)
        .where(DocumentoV2.referencia == doc["referencia"])
        .execution_options(populate_existing=True)
    )
    assert gravado == "em_contingencia"


# ---------------------------------------------------------------- MÉDIO-1/2: a substituta ainda na rede


@pytest.mark.parametrize("fim", ["204", "timeout"])
@pytest.mark.parametrize("tp_emis", ["1", "7"])
async def test_devolucao_com_o_envio_da_substituta_na_rede(
    fim, tp_emis, cliente, tenant_pronto, sefaz, sessao_db, transporte_falso
):
    """A chave volta a A enquanto o envio de B está na rede. A resposta atrasada de B não mexe no desfecho gravado
    nem na linha da SVC, que já é de A; o 204 que chega depois não vira 404."""
    await com_webhook(cliente, tenant_pronto)
    corpo, atrasado, lido = await _erro_envio(cliente, tenant_pronto, sefaz, tp_emis=tp_emis)
    sefaz.recebidas.update(atrasado)
    na_rede, solta = asyncio.Event(), asyncio.Event()

    async def segura_o_envio(*, url, corpo, timeout_s):
        if b"<enviNFe" in corpo:
            na_rede.set()
            await solta.wait()
            if fim == "timeout":
                raise TimeoutError("o envio de B ficou sem resposta")
            return recusa("204", "Duplicidade de NF-e")(corpo)
        return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = segura_o_envio
    b = _corpo_cedente("nfe", tp_emis, substitui_referencia=corpo["referencia"], natOp="OUTRA")
    envio = asyncio.create_task(emitir(cliente, tenant_pronto, "nfe", b))
    await asyncio.wait_for(na_rede.wait(), 20)
    a = await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/reconsultar")
    assert (a.json()["estado"], a.json()["chave"]) == ("autorizado", lido["chave"]), a.text
    solta.set()
    resposta = await envio
    if fim == "204":
        assert resposta.status_code == 201 and resposta.json()["estado"] == "rejeitado", (
            resposta.text
        )
    else:
        assert resposta.status_code == 504, resposta.text
    lida = (await rota(cliente, tenant_pronto, "nfe", b["referencia"])).json()
    assert (lida["estado"], lida["chave"]) == ("rejeitado", None)
    assert await avisos(sessao_db, b["referencia"]) == [("documento.estado_alterado", "rejeitado")]
    if tp_emis == "7":
        assert (await _linha(sessao_db)).status == "autorizada"


async def test_reconsultas_simultaneas_respondem_o_estado_gravado(
    cliente, tenant_pronto, sefaz, sessao_db, transporte_falso
):
    await com_webhook(cliente, tenant_pronto)
    ref_a, ref_b, _chave = await _cedeu_e_chegou_tarde(cliente, tenant_pronto, sefaz, "nfe", "1")
    barreira = asyncio.Barrier(3)

    async def juntas(*, url, corpo, timeout_s):
        if b"<consSitNFe" in corpo:
            await asyncio.wait_for(barreira.wait(), 10)
        return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = juntas
    respostas = await asyncio.gather(
        *(rota(cliente, tenant_pronto, "nfe", r, "/reconsultar") for r in (ref_a, ref_b, ref_b))
    )
    assert [r.status_code for r in respostas] == [200, 200, 200], [r.text for r in respostas]
    assert respostas[0].json()["estado"] == "autorizado"
    assert {r.json()["estado"] for r in respostas[1:]} == {"rejeitado"}
    assert (await avisos(sessao_db, ref_b)).count(("documento.estado_alterado", "rejeitado")) == 1


@pytest.mark.parametrize("documento", ["existe", "apagado"])
async def test_chave_que_mudou_de_documento_durante_a_consulta(
    documento, cliente, tenant_pronto, sefaz, sessao_db, transporte_falso
):
    """Outra requisição devolveu a chave enquanto esta perguntava: vale o estado gravado; 404 só sem documento."""
    ref_a, ref_b, chave = await _cedeu_e_chegou_tarde(cliente, tenant_pronto, sefaz, "nfe", "1")
    doc_a, doc_b = [
        await sessao_db.scalar(
            select(DocumentoV2.fiscal_document_id).where(DocumentoV2.referencia == r)
        )
        for r in (ref_a, ref_b)
    ]

    async def outra_resolve(*, url, corpo, timeout_s):
        resposta = await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)
        if b"<consSitNFe" in corpo:
            comandos = [
                update(FiscalDocument).where(FiscalDocument.id == doc_b).values(chave=None),
                update(FiscalDocument).where(FiscalDocument.id == doc_a).values(chave=chave),
            ]
            if documento == "apagado":
                comandos.append(
                    update(DocumentoV2)
                    .where(DocumentoV2.referencia == ref_b)
                    .values(fiscal_document_id=None)
                )
            await _executar(*comandos)
        return resposta

    transporte_falso["impl"] = outra_resolve
    resposta = await rota(cliente, tenant_pronto, "nfe", ref_b, "/reconsultar")
    if documento == "existe":
        assert (resposta.status_code, resposta.json()["estado"]) == (200, "situacao_incerta")
    else:
        assert (resposta.status_code, resposta.json()["codigo"]) == (
            404,
            "DOCUMENTO_NAO_ENCONTRADO",
        )


async def test_devolucao_que_outra_requisicao_fez_antes_da_trava(
    cliente, tenant_pronto, sefaz, sessao_db, monkeypatch
):
    """Entre a resposta da consulta e a trava da venda, outra requisição levou a chave: nada é gravado por esta."""
    ref_a, ref_b, chave = await _cedeu_e_chegou_tarde(cliente, tenant_pronto, sefaz, "nfe", "1")
    doc_a, doc_b = [
        await sessao_db.scalar(
            select(DocumentoV2.fiscal_document_id).where(DocumentoV2.referencia == r)
        )
        for r in (ref_a, ref_b)
    ]
    original = devolucao.travar_cadeia

    async def outra_chega_antes(db, tenant, modelo, referencia):
        await _executar(
            update(FiscalDocument).where(FiscalDocument.id == doc_b).values(chave=None),
            update(FiscalDocument).where(FiscalDocument.id == doc_a).values(chave=chave),
        )
        return await original(db, tenant, modelo, referencia)

    monkeypatch.setattr(devolucao, "travar_cadeia", outra_chega_antes)
    resposta = await rota(cliente, tenant_pronto, "nfe", ref_b, "/reconsultar")
    assert (resposta.status_code, resposta.json()["estado"]) == (200, "situacao_incerta")
    assert await _autorizados(sessao_db) == 0


# ---------------------------------------------------------------- MÉDIO-4: a divergência avisa e deixa trilha


def _xml_estranho(xml: bytes) -> bytes:
    return re.sub(
        rb"<DigestValue>[^<]+</DigestValue>",
        b"<DigestValue>" + b"A" * 27 + b"=</DigestValue>",
        xml,
        count=1,
    )


async def test_divergencia_guarda_o_protocolo_avisa_uma_vez_e_registra_na_trilha(
    cliente, tenant_pronto, sefaz, sessao_db
):
    await com_webhook(cliente, tenant_pronto)
    _ref_a, ref_b, chave = await _cedeu_e_chegou_tarde(cliente, tenant_pronto, sefaz, "nfe", "1")
    sefaz.recebidas[chave] = _xml_estranho(sefaz.recebidas[chave])
    for _ in range(2):
        resposta = await rota(cliente, tenant_pronto, "nfe", ref_b, "/reconsultar")
        assert (
            resposta.status_code == 409
            and "nenhuma tentativa da cadeia" in resposta.json()["detail"]
        )
    b = (await rota(cliente, tenant_pronto, "nfe", ref_b)).json()
    assert b["rejeicao"]["nProt"] and b["rejeicao"]["digVal"] == "A" * 27 + "="
    assert chave in b["rejeicao"]["protNFe"] and "<protNFe" in b["rejeicao"]["protNFe"]
    assert (await avisos(sessao_db, ref_b)).count(
        ("documento.autorizacao_divergente", "situacao_incerta")
    ) == 1
    trilha = await sessao_db.scalar(
        select(func.count())
        .select_from(AuditoriaEvento)
        .where(
            AuditoriaEvento.recurso_id == chave,
            AuditoriaEvento.resultado == "autorizacao_de_outro_xml",
        )
    )
    assert trilha == 2


@pytest.mark.parametrize("falha", ["xml_adulterado", "chave_tomada"])
async def test_quem_assinou_existe_mas_nao_confere(
    falha, cliente, tenant_pronto, sefaz, sessao_db, monkeypatch
):
    """O `digVal` é o do XML de A, mas o `nfeProc` com ele não passa (XML gravado alterado) ou A ganhou outra chave no
    meio: nada é autorizado, e a mensagem diz qual tentativa assinou e por que não serve."""
    ref_a, ref_b, _chave = await _cedeu_e_chegou_tarde(cliente, tenant_pronto, sefaz, "nfe", "1")
    doc_a = await sessao_db.scalar(
        select(DocumentoV2.fiscal_document_id).where(DocumentoV2.referencia == ref_a)
    )
    if falha == "xml_adulterado":
        xml = await sessao_db.scalar(
            select(FiscalDocument.xml_assinado).where(FiscalDocument.id == doc_a)
        )
        await _executar(
            update(FiscalDocument)
            .where(FiscalDocument.id == doc_a)
            .values(
                xml_assinado=re.sub(
                    r"<natOp>[^<]+</natOp>", "<natOp>ADULTERADA</natOp>", xml, count=1
                )
            )
        )
    else:
        original = documentos.travar

        async def chave_tomada(db, tenant_id, recurso):
            if recurso == f"v2:nfe:{ref_a}":
                await _executar(
                    update(FiscalDocument).where(FiscalDocument.id == doc_a).values(chave="X" * 44)
                )
            await original(db, tenant_id, recurso)

        for modulo in (documentos, devolucao):
            monkeypatch.setattr(modulo, "travar", chave_tomada)
    resposta = await rota(cliente, tenant_pronto, "nfe", ref_b, "/reconsultar")
    assert resposta.status_code == 409, resposta.text
    assert f"a tentativa {ref_a} assinou esse XML" in resposta.json()["detail"]
    assert await _autorizados(sessao_db) == 0


async def test_devolucao_registra_a_autorizacao_da_primeira_na_trilha(
    cliente, tenant_pronto, sefaz, sessao_db
):
    _ref_a, ref_b, chave = await _cedeu_e_chegou_tarde(cliente, tenant_pronto, sefaz, "nfe", "1")
    assert (await rota(cliente, tenant_pronto, "nfe", ref_b, "/reconsultar")).status_code == 200
    linhas = (
        await sessao_db.execute(
            select(AuditoriaEvento.resultado, AuditoriaEvento.detalhe).where(
                AuditoriaEvento.recurso_id == chave, AuditoriaEvento.acao == "v2.nfe.reconsultar"
            )
        )
    ).all()
    resultados = {resultado for resultado, _ in linhas}
    assert {"autorizado", "rejeitado"} <= resultados


# ---------------------------------------------------------------- BAIXO-2: protocolo que não prova não é 500


@pytest.mark.parametrize("caso", ["sem_digval", "tpamb"])
async def test_protocolo_que_nao_prova_e_504_e_nada_muda(caso, cliente, tenant_pronto, sefaz):
    _ref_a, ref_b, _chave = await _cedeu_e_chegou_tarde(cliente, tenant_pronto, sefaz, "nfe", "1")
    original = sefaz.consulta

    def adulterada(corpo: bytes) -> bytes:
        resposta = original(corpo)
        if caso == "sem_digval":
            return re.sub(rb"<digVal>[^<]+</digVal>", b"", resposta)
        inicio = resposta.index(b"<infProt")
        return resposta[:inicio] + resposta[inicio:].replace(b"<tpAmb>2<", b"<tpAmb>1<", 1)

    sefaz.consulta = adulterada
    resposta = await rota(cliente, tenant_pronto, "nfe", ref_b, "/reconsultar")
    assert (resposta.status_code, resposta.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
    assert (await rota(cliente, tenant_pronto, "nfe", ref_b)).json()["estado"] == "situacao_incerta"


# ---------------------------------------------------------------- def5: a prova no documento decide a venda


async def _recibo_autoriza(cliente, tenant, sefaz, sessao_db, transporte_falso):
    """A recebe 103 (lote em processamento), passa do prazo e recebe 217: `erro_envio`. O recibo consultado pela v1
    traz a autorização."""
    sessao_db.add(
        WebserviceSefaz(
            uf="GO",
            modelo="55",
            ambiente="2",
            servico=ServicoSefaz.NFE_RET_AUTORIZACAO,
            url=URL_NORMAL,
            versao_soap="1.2",
            versao_layout="4.00",
            fonte_url="https://www.nfe.fazenda.gov.br/portal/webServices.aspx",
            autorizador="GO",
        )
    )
    await sessao_db.commit()
    guardado: dict[str, bytes] = {}

    def lote(corpo: bytes) -> bytes:
        guardado[chave_de(corpo)] = corpo
        return _envelope(
            f'<retEnviNFe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><verAplic>SVRS</verAplic><cStat>103</cStat>'
            "<xMotivo>Lote recebido</xMotivo><cUF>52</cUF><dhRecbto>2026-12-12T10:00:00-03:00</dhRecbto>"
            "<infRec><nRec>521234567890123</nRec><tMed>1</tMed></infRec></retEnviNFe>"
        )

    sefaz.envio = lote
    a = _corpo_cedente("nfe", "1")
    assert (await emitir(cliente, tenant, "nfe", a)).json()["estado"] == "processando"
    await _executar(
        update(DocumentoV2).values(updated_at=datetime.now(UTC) - timedelta(minutes=20))
    )
    assert (await rota(cliente, tenant, "nfe", a["referencia"], "/reconsultar")).json()[
        "estado"
    ] == "erro_envio"
    chave, xml = next(iter(guardado.items()))
    digest = etree.fromstring(xml).findtext(f".//{{{NS_DSIG}}}DigestValue")

    async def com_recibo(*, url, corpo, timeout_s):
        if b"<consReciNFe" in corpo:
            return _envelope(
                f'<retConsReciNFe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><verAplic>GO</verAplic>'
                "<nRec>521234567890123</nRec><cStat>104</cStat><xMotivo>Lote processado</xMotivo><cUF>52</cUF>"
                f"<dhRecbto>2026-12-12T10:00:00-03:00</dhRecbto>{prot_nfe(chave, digest)}</retConsReciNFe>"
            )
        return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = com_recibo
    recibo = await cliente.post(
        "/v1/nfe/recibos/521234567890123?uf=GO", headers=tenant["cabecalho"]
    )
    assert recibo.status_code == 200 and recibo.json()["autorizadas"] == 1, recibo.text
    transporte_falso["impl"] = sefaz
    return a


@pytest.mark.parametrize("tp_emis", ["1", "7"])
async def test_recibo_da_v1_leva_o_v2_junto_e_a_venda_nao_aceita_outra_nota(
    tp_emis, cliente, tenant_pronto, sefaz, sessao_db, transporte_falso
):
    await com_webhook(cliente, tenant_pronto)
    a = await _recibo_autoriza(cliente, tenant_pronto, sefaz, sessao_db, transporte_falso)
    assert (await rota(cliente, tenant_pronto, "nfe", a["referencia"])).json()[
        "estado"
    ] == "autorizado"
    assert (await avisos(sessao_db, a["referencia"]))[-1] == (
        "documento.estado_alterado",
        "autorizado",
    )
    sefaz.envio = Autoridade().envio
    b = _corpo_cedente("nfe", tp_emis, substitui_referencia=a["referencia"], natOp="B")
    barrada = await emitir(cliente, tenant_pronto, "nfe", b)
    assert barrada.status_code == 409 and barrada.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
    assert await _autorizados(sessao_db) == 1


async def test_prova_no_documento_barra_a_venda_mesmo_com_o_registro_atrasado(
    cliente, tenant_pronto, sefaz, sessao_db
):
    """O registro ficou `erro_envio` com a prova já no documento (o que versões anteriores deixavam): quem decide a
    venda é a prova, e a substituta é barrada citando a tentativa autorizada."""
    corpo, atrasado, lido = await _erro_envio(cliente, tenant_pronto, sefaz)
    sefaz.recebidas.update(atrasado)
    await cliente.post(
        f"/v1/nfe/{lido['chave']}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
    )
    await _executar(
        update(DocumentoV2)
        .where(DocumentoV2.referencia == corpo["referencia"])
        .values(estado="erro_envio")
    )
    sefaz.envio = Autoridade().envio
    c = _corpo_cedente("nfe", "7", substitui_referencia=corpo["referencia"], natOp="C")
    barrada = await emitir(cliente, tenant_pronto, "nfe", c)
    assert barrada.status_code == 409 and "está autorizada" in barrada.json()["detail"], (
        barrada.text
    )
    assert await _autorizados(sessao_db) == 1


async def test_substituta_entre_a_prova_e_a_gravacao_do_estado_e_barrada(
    cliente, tenant_pronto, sefaz, sessao_db, monkeypatch
):
    """A reconsulta de A gravou a prova (commit da consulta) e ainda não gravou o estado; B chega nesse meio: a prova
    já basta para barrar."""
    corpo, atrasado, _lido = await _erro_envio(cliente, tenant_pronto, sefaz)
    sefaz.recebidas.update(atrasado)
    sefaz.envio = Autoridade().envio
    original = documentos.fechado_por_outra_requisicao
    respostas = []

    async def b_no_meio(db, registro):
        if not respostas:
            b = _corpo_cedente("nfe", "7", substitui_referencia=corpo["referencia"], natOp="B")
            respostas.append(await emitir(cliente, tenant_pronto, "nfe", b))
        return await original(db, registro)

    monkeypatch.setattr(documentos, "fechado_por_outra_requisicao", b_no_meio)
    a = await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/reconsultar")
    assert a.json()["estado"] == "autorizado"
    assert respostas[0].status_code == 409, respostas[0].text
    assert await _autorizados(sessao_db) == 1


@pytest.mark.parametrize("com_substituta", [True, False])
async def test_divergencia_conhecida_barra_a_venda_e_para_de_perguntar(
    com_substituta, cliente, tenant_pronto, sefaz, sessao_db
):
    corpo, atrasado, _lido = await _erro_envio(cliente, tenant_pronto, sefaz)
    ultima = corpo["referencia"]
    if com_substituta:
        sefaz.envio = recusa("225", "Falha no schema")
        b = _corpo_cedente("nfe", "1", substitui_referencia=ultima, natOp="B")
        assert (await emitir(cliente, tenant_pronto, "nfe", b)).json()["estado"] == "rejeitado"
        ultima = b["referencia"]
    sefaz.recebidas.update({chave: _xml_estranho(xml) for chave, xml in atrasado.items()})
    primeira = await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/reconsultar")
    assert primeira.json()["codigo"] == "AUTORIZACAO_DE_OUTRO_XML"
    consultas = sefaz.quantas("consulta")
    for _ in range(2):
        assert (
            await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/reconsultar")
        ).status_code == 200
    assert sefaz.quantas("consulta") == consultas
    sefaz.envio = Autoridade().envio
    c = _corpo_cedente("nfe", "7", substitui_referencia=ultima, natOp="C")
    barrada = await emitir(cliente, tenant_pronto, "nfe", c)
    assert barrada.status_code == 409 and "autorizada para outro XML" in barrada.json()["detail"], (
        barrada.text
    )


async def test_cancelada_e_outro_ambiente_nao_barram_a_venda(
    cliente, tenant_pronto, sefaz, sessao_db
):
    ref_a, ref_b, _ = await _cedeu_e_chegou_tarde(cliente, tenant_pronto, sefaz, "nfe", "1")
    await rota(cliente, tenant_pronto, "nfe", ref_b, "/reconsultar")
    sefaz.evento = cancelamento
    assert (await rota(cliente, tenant_pronto, "nfe", ref_a, "/eventos", json=CANCELAMENTO)).json()[
        "estado"
    ] == "registrado"
    sefaz.envio = Autoridade().envio
    c = await emitir(
        cliente, tenant_pronto, "nfe", _corpo_cedente("nfe", "1", substitui_referencia=ref_b)
    )
    assert (c.status_code, c.json()["estado"]) == (201, "autorizado"), c.text

    a = pedido(cenario_simulacao="rejeitar")
    assert (await emitir(cliente, tenant_pronto, "nfe", a)).json()["estado"] == "rejeitado"
    b = pedido(substitui_referencia=a["referencia"])
    assert (await emitir(cliente, tenant_pronto, "nfe", b)).json()["estado"] == "autorizado"
    # Como a venda gravada antes de a substituição entre ambientes ser recusada.
    await sessao_db.execute(
        update(DocumentoV2)
        .where(DocumentoV2.referencia == b["referencia"])
        .values(ambiente="homologacao")
    )
    await sessao_db.commit()
    c = pedido(substitui_referencia=a["referencia"])
    resposta = await emitir(cliente, tenant_pronto, "nfe", c)
    assert (resposta.status_code, resposta.json()["estado"]) == (201, "autorizado"), resposta.text


async def test_devolucao_e_envio_da_substituta_com_a_ordem_de_travas_forcada(
    cliente, tenant_pronto, sefaz, sessao_db, transporte_falso, monkeypatch
):
    """A devolução da chave começa com o envio de B na rede. Logo antes de travar as linhas, B volta: o serviço trava o
    documento de B e a emissão para antes de travar o registro. Documento antes do registro nos dois caminhos: a
    devolução espera o documento, a emissão pega o registro, e ninguém recebe 500 (na ordem inversa, deadlock)."""
    corpo, atrasado, _lido = await _erro_envio(cliente, tenant_pronto, sefaz)
    sefaz.recebidas.update(atrasado)
    na_rede, solta, voltou = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def segura(*, url, corpo, timeout_s):
        if b"<enviNFe" in corpo:
            na_rede.set()
            await solta.wait()
            return recusa("204", "Duplicidade de NF-e")(corpo)
        return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = segura
    b = _corpo_cedente("nfe", "1", substitui_referencia=corpo["referencia"], natOp="B")
    envio = asyncio.create_task(emitir(cliente, tenant_pronto, "nfe", b))
    await asyncio.wait_for(na_rede.wait(), 20)

    fechado_original, travar_original = documentos.fechado_por_outra_requisicao, documentos.travar
    travas_de_b = []

    async def emissao_para_com_o_documento_travado(db, registro):
        if registro.referencia == b["referencia"] and not voltou.is_set():
            voltou.set()
            await asyncio.sleep(0.5)  # a devolução segue e trava o que conseguir antes desta
        return await fechado_original(db, registro)

    async def b_volta_no_meio_da_devolucao(db, tenant_id, recurso):
        await travar_original(db, tenant_id, recurso)
        if recurso == f"v2:nfe:{b['referencia']}":
            travas_de_b.append(recurso)
            if (
                len(travas_de_b) == 2
            ):  # a segunda é a da devolução (a primeira abre a reconsulta de B)
                solta.set()
                await asyncio.wait_for(voltou.wait(), 20)

    monkeypatch.setattr(
        documentos, "fechado_por_outra_requisicao", emissao_para_com_o_documento_travado
    )
    for modulo in (documentos, devolucao):
        monkeypatch.setattr(modulo, "travar", b_volta_no_meio_da_devolucao)
    a = await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/reconsultar")
    resposta_b = await envio
    assert len(travas_de_b) == 2 and voltou.is_set()
    assert (a.status_code, a.json()["estado"]) == (200, "autorizado"), a.text
    assert resposta_b.status_code == 201, resposta_b.text
    assert (await rota(cliente, tenant_pronto, "nfe", b["referencia"])).json()[
        "estado"
    ] == "rejeitado"


def test_digest_assinado_le_o_xmldsig_pelo_namespace_com_prefixo_e_atributos() -> None:
    from app.nfe.reconciliacao import digest_assinado

    ds = "http://www.w3.org/2000/09/xmldsig#"
    com_prefixo = (
        f'<NFe xmlns="{NS}"><infNFe Id="NFe1"/><ds-x:Signature xmlns:ds-x="{ds}"><ds-x:SignedInfo>'
        '<ds-x:Reference URI="#NFe1"><ds-x:DigestValue Id="d1">abc=</ds-x:DigestValue></ds-x:Reference>'
        "</ds-x:SignedInfo></ds-x:Signature></NFe>"
    )
    assert digest_assinado(com_prefixo) == "abc="
    # Outro namespace com o mesmo nome local não é a assinatura; sem XML, nada.
    assert digest_assinado(com_prefixo.replace(ds, "urn:outro")) is None
    assert digest_assinado(None) is None


def test_cnf_nao_passa_para_outro_ambiente() -> None:
    """Mesmo emitente, série, número, `tpEmis` e mês: em outro ambiente a sequência é outra, e a chave não passa."""
    from app.api.v2.documentos import _cnf_da_mesma_chave

    from notasbr.chave import ChaveAcesso, montar_chave

    agora = datetime.now(UTC)
    chave = montar_chave(
        c_uf="52",
        aamm=f"{agora.astimezone(documentos.FUSO_BRASILIA):%y%m}",
        cnpj="11222333000181",
        modelo="55",
        serie=1,
        numero=7,
        tp_emis="1",
        c_nf="12345670",
    )
    anterior = FiscalDocument(chave=chave)
    campos = {
        "numero": 7,
        "serie": 1,
        "emitente": "11222333000181",
        "modelo": "55",
        "tp_emis": "1",
        "emissao": agora,
    }
    assert (
        _cnf_da_mesma_chave(anterior, **campos, mesmo_ambiente=True)
        == ChaveAcesso.parse(chave).c_nf
    )
    assert _cnf_da_mesma_chave(anterior, **campos, mesmo_ambiente=False) is None


# ---------------------------------------------------------------- def6: a prova e o registro, as travas, a divergência


@pytest.mark.parametrize("estado", ["situacao_incerta", "processando"])
async def test_prova_da_v1_leva_o_registro_sem_desfecho(
    estado, cliente, tenant_pronto, sefaz, sessao_db
):
    """O registro está sem desfecho (`situacao_incerta`, `processando`) e a v1 grava a prova: ele passa a `autorizado`
    na mesma transação, com aviso, e o cancelamento já é aceito, sem esperar outra reconsulta."""
    await com_webhook(cliente, tenant_pronto)
    sefaz.envio = sefaz.recebe_e_cai
    a = _corpo_cedente("nfe", "1")
    assert (await emitir(cliente, tenant_pronto, "nfe", a)).status_code == 504
    await _executar(update(DocumentoV2).values(estado=estado))
    chave = next(iter(sefaz.recebidas))
    v1 = await cliente.post(
        f"/v1/nfe/{chave}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
    )
    assert v1.json()["autorizada"] is True, v1.text
    assert (await rota(cliente, tenant_pronto, "nfe", a["referencia"])).json()[
        "estado"
    ] == "autorizado"
    assert (await avisos(sessao_db, a["referencia"]))[-1][1] == "autorizado"
    sefaz.evento = cancelamento
    cancelado = await rota(
        cliente, tenant_pronto, "nfe", a["referencia"], "/eventos", json=CANCELAMENTO
    )
    assert cancelado.json()["estado"] == "registrado", cancelado.text


async def test_aviso_da_prova_numera_sobre_o_registro_gravado(
    cliente, tenant_pronto, sefaz, sessao_db, transporte_falso
):
    """Duas reconsultas de A: a primeira para na consulta; a segunda recebe 217 e grava `erro_envio` (aviso 2). O lote
    chega, e a primeira grava a prova: o aviso dela é o 3, numerado sobre o registro relido com trava, não o 2 da
    sessão."""
    await com_webhook(cliente, tenant_pronto)
    atrasado: dict[str, bytes] = {}

    def atrasa(corpo: bytes) -> bytes:
        atrasado.setdefault(chave_de(corpo), corpo)
        raise TimeoutError("a resposta se perdeu")

    sefaz.envio = atrasa
    a = _corpo_cedente("nfe", "1")
    assert (await emitir(cliente, tenant_pronto, "nfe", a)).status_code == 504
    parada, vai, vez = asyncio.Event(), asyncio.Event(), []

    async def impl(*, url, corpo, timeout_s):
        if b"<consSitNFe" in corpo and not vez:
            vez.append(1)
            parada.set()
            await vai.wait()
        return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = impl
    primeira = asyncio.create_task(
        rota(cliente, tenant_pronto, "nfe", a["referencia"], "/reconsultar")
    )
    await asyncio.wait_for(parada.wait(), 20)
    segunda = await rota(cliente, tenant_pronto, "nfe", a["referencia"], "/reconsultar")
    assert segunda.json()["estado"] == "erro_envio"
    sefaz.recebidas.update(atrasado)
    vai.set()
    assert (await primeira).json()["estado"] == "autorizado"
    assert [estado for _tipo, estado in await avisos(sessao_db, a["referencia"])] == [
        "situacao_incerta",
        "erro_envio",
        "autorizado",
    ]


@pytest.mark.parametrize("v1_chega", ["antes-da-trava", "com-a-linha-travada"])
async def test_v1_e_substituta_pela_svc_nao_cruzam_as_travas(
    cliente, tenant_pronto, sefaz, sessao_db, monkeypatch, v1_chega
):
    """A foi pela SVC e terminou em `erro_envio`, com a linha da contingência. B a substitui, e a v1 reconcilia A no meio. A
    linha vem antes do documento nos dois caminhos: sem impasse e sem 500, e uma nota. Quem trava primeiro decide: a v1 que
    chega enquanto B espera o certificado autoriza A, e B é recusada; a que encontra a linha com B a espera, e a chave já
    é de B (404). A reconsulta de B devolve a chave e a nota a A."""
    corpo, atrasado, lido = await _erro_envio(cliente, tenant_pronto, sefaz, tp_emis="7")
    sefaz.recebidas.update(atrasado)
    base = Autoridade().envio
    sefaz.envio = lambda c: (
        recusa("204", "Duplicidade")(c) if chave_de(c) in sefaz.recebidas else base(c)
    )
    pedidos_v1: list[asyncio.Task] = []

    def reconciliar() -> asyncio.Task:
        pedidos_v1.append(
            asyncio.create_task(
                cliente.post(
                    f"/v1/nfe/{lido['chave']}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
                )
            )
        )
        return pedidos_v1[0]

    certificado, conferir = documentos._certificado_ativo, documentos.conferir_venda

    async def depois_da_v1(db, tenant):
        await reconciliar()
        return await certificado(db, tenant)

    async def com_a_v1_esperando(*args, **kwargs):
        await conferir(*args, **kwargs)
        if kwargs.get("travar") and not pedidos_v1:
            v1 = reconciliar()
            async with obter_sessionmaker()() as sessao:
                while not await sessao.scalar(
                    text("SELECT count(*) FROM pg_locks WHERE NOT granted")
                ):
                    assert not v1.done(), v1.result().text
                    await asyncio.sleep(0.01)

    if v1_chega == "antes-da-trava":
        monkeypatch.setattr(documentos, "_certificado_ativo", depois_da_v1)
    else:
        monkeypatch.setattr(documentos, "conferir_venda", com_a_v1_esperando)
    b = _corpo_cedente("nfe", "7", substitui_referencia=corpo["referencia"], natOp="B")
    resposta_b = await emitir(cliente, tenant_pronto, "nfe", b)
    v1 = await pedidos_v1[0]
    monkeypatch.undo()
    if v1_chega == "antes-da-trava":
        assert v1.status_code == 200, v1.text
        assert resposta_b.status_code == 409, resposta_b.text
        assert resposta_b.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
    else:
        assert v1.status_code == 404, v1.text
        assert resposta_b.status_code == 201, resposta_b.text
        await rota(cliente, tenant_pronto, "nfe", b["referencia"], "/reconsultar")
    a = (await rota(cliente, tenant_pronto, "nfe", corpo["referencia"])).json()
    assert (a["estado"], a["chave"]) == ("autorizado", lido["chave"])
    assert await _autorizados(sessao_db) == 1


async def test_rejeicao_depois_da_divergencia_nao_a_apaga(
    cliente, tenant_pronto, sefaz, sessao_db, transporte_falso
):
    """B herdou a chave e está na rede; a reconsulta de A acha a chave autorizada para outro XML (divergência, gravada
    em B). O envio de B volta com 225: a divergência fica, e C pela SVC continua barrada."""
    corpo, atrasado, _lido = await _erro_envio(cliente, tenant_pronto, sefaz)
    na_rede, solta = asyncio.Event(), asyncio.Event()

    async def impl(*, url, corpo, timeout_s):
        if b"<enviNFe" in corpo:
            na_rede.set()
            await solta.wait()
            return recusa("225", "Falha no schema")(corpo)
        return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = impl
    b = _corpo_cedente("nfe", "1", substitui_referencia=corpo["referencia"], natOp="B")
    envio = asyncio.create_task(emitir(cliente, tenant_pronto, "nfe", b))
    await asyncio.wait_for(na_rede.wait(), 20)
    sefaz.recebidas.update({chave: _xml_estranho(xml) for chave, xml in atrasado.items()})
    divergente = await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/reconsultar")
    assert divergente.json()["codigo"] == "AUTORIZACAO_DE_OUTRO_XML", divergente.text
    solta.set()
    rejeitada = (await envio).json()
    assert rejeitada["estado"] == "rejeitado"
    assert rejeitada["rejeicao"]["codigo"] == "AUTORIZACAO_DE_OUTRO_XML"
    assert rejeitada["rejeicao"]["cStat"] == "225"
    transporte_falso["impl"] = sefaz
    sefaz.envio = Autoridade().envio
    c = _corpo_cedente("nfe", "7", substitui_referencia=b["referencia"], natOp="C")
    barrada = await emitir(cliente, tenant_pronto, "nfe", c)
    assert barrada.status_code == 409 and b["referencia"] in barrada.json()["detail"]
    assert await _autorizados(sessao_db) == 0


async def test_reconsulta_da_herdeira_rejeitada_pergunta_e_a_venda_fecha(
    cliente, tenant_pronto, sefaz, sessao_db
):
    """B herdou a chave de A e foi rejeitada; o lote de A chega. Reconsultar B (o integrador segue a última referência)
    pergunta, a autorização volta a A, e C pela SVC é barrada."""
    corpo, atrasado, lido = await _erro_envio(cliente, tenant_pronto, sefaz)
    sefaz.envio = recusa("225", "Falha no schema")
    b = _corpo_cedente("nfe", "1", substitui_referencia=corpo["referencia"], natOp="B")
    herdeira = (await emitir(cliente, tenant_pronto, "nfe", b)).json()
    assert (herdeira["estado"], herdeira["chave"]) == ("rejeitado", lido["chave"])
    sefaz.recebidas.update(atrasado)
    consultas = sefaz.quantas("consulta")
    lida = await rota(cliente, tenant_pronto, "nfe", b["referencia"], "/reconsultar")
    assert sefaz.quantas("consulta") == consultas + 1
    assert (lida.json()["estado"], lida.json()["chave"]) == ("rejeitado", None), lida.text
    a = (await rota(cliente, tenant_pronto, "nfe", corpo["referencia"])).json()
    assert (a["estado"], a["chave"]) == ("autorizado", lido["chave"])
    sefaz.envio = Autoridade().envio
    c = _corpo_cedente("nfe", "7", substitui_referencia=b["referencia"], natOp="C")
    barrada = await emitir(cliente, tenant_pronto, "nfe", c)
    assert barrada.status_code == 409 and corpo["referencia"] in barrada.json()["detail"]
    assert await _autorizados(sessao_db) == 1


async def test_rejeitada_sem_chave_herdada_nao_pergunta(cliente, tenant_pronto, sefaz):
    """Rejeitada que não herdou chave de ninguém (a própria, sem anterior) termina sem perguntar."""
    sefaz.envio = recusa("225", "Falha no schema")
    a = _corpo_cedente("nfe", "1")
    assert (await emitir(cliente, tenant_pronto, "nfe", a)).json()["estado"] == "rejeitado"
    b = _corpo_cedente("nfe", "1", substitui_referencia=a["referencia"], natOp="B")
    assert (await emitir(cliente, tenant_pronto, "nfe", b)).json()["estado"] == "rejeitado"
    consultas = sefaz.quantas("consulta")
    for referencia in (a["referencia"], b["referencia"]):
        lida = await rota(cliente, tenant_pronto, "nfe", referencia, "/reconsultar")
        assert lida.json()["estado"] == "rejeitado"
    assert sefaz.quantas("consulta") == consultas


# ---------------------------------------------------------------- def6 ALTO-1: a prova que chega durante a substituição


#: Cada caminho que grava a substituta na NF-e e na NFC-e do `/v2`: envio normal, SVC (prova no certificado e no status
#: da SVC), EPEC, FS-DA e NFC-e off-line. A simulação usa o caminho do envio normal com o autorizador simulado.
CAMINHOS_DA_SUBSTITUTA = [
    ("nfe", "1", "certificado"),
    ("nfce", "1", "certificado"),
    ("nfe", "7", "certificado"),
    ("nfe", "7", "status_da_svc"),
    ("nfe", "4", "certificado"),
    ("nfe", "5", "certificado"),
    ("nfce", "9", "certificado"),
]


@pytest.mark.parametrize(("modelo", "tp_emis", "onde"), CAMINHOS_DA_SUBSTITUTA)
async def test_prova_gravada_depois_da_checagem_barra_a_substituta_antes_do_envio(
    modelo, tp_emis, onde, cliente, tenant_pronto, sefaz, sessao_db, transporte_falso, monkeypatch
):
    """B já passou pela checagem da venda e espera a rede (certificado; status da SVC) quando a v1 grava a prova de A.
    A cadeia é conferida de novo, com os documentos travados, na transação que grava B, em todo caminho (o envio e a
    contingência que grava antes de transmitir): B não sai, 409, nenhum evento EPEC, e o número reservado volta."""
    corpo, atrasado, lido = await _erro_envio(cliente, tenant_pronto, sefaz, modelo)
    sefaz.recebidas.update(atrasado)
    sefaz.envio = Autoridade().envio

    async def prova_de_a() -> None:
        v1 = await cliente.post(
            f"/v1/{modelo}/{lido['chave']}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
        )
        assert v1.json()["autorizada"] is True, v1.text

    vez: list[int] = []
    if onde == "certificado":
        certificado = documentos._certificado_ativo

        async def com_a_prova(db, tenant):
            if not vez:
                vez.append(1)
                await prova_de_a()
            return await certificado(db, tenant)

        monkeypatch.setattr(documentos, "_certificado_ativo", com_a_prova)
    else:

        async def impl(*, url, corpo, timeout_s):
            if b"<consStatServ" in corpo and not vez:
                vez.append(1)
                await prova_de_a()
            return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

        transporte_falso["impl"] = impl
    envios, eventos = sefaz.quantas("envio"), sefaz.quantas("evento")
    b = _corpo_cedente(modelo, tp_emis, substitui_referencia=corpo["referencia"], natOp="B")
    barrada = await emitir(cliente, tenant_pronto, modelo, b)
    assert vez == [1]
    assert barrada.status_code == 409, barrada.text
    assert barrada.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
    assert corpo["referencia"] in barrada.json()["detail"]
    assert (sefaz.quantas("envio"), sefaz.quantas("evento")) == (envios, eventos)
    assert await _autorizados(sessao_db) == 1
    documentos_de_b = await sessao_db.scalar(
        select(func.count()).select_from(FiscalDocument).where(FiscalDocument.numero != "1")
    )
    assert documentos_de_b == 0
    # O número reservado volta: a próxima nota da série recebe o 2.
    proxima = await emitir(cliente, tenant_pronto, modelo, _corpo_cedente(modelo, "1", natOp="Z"))
    assert proxima.json()["numero"] == 2, proxima.text


async def test_divergencia_guarda_a_rejeicao_anterior(cliente, tenant_pronto, sefaz):
    """B herdou a chave e foi rejeitada (225); o lote de A chega com outro XML na chave. A divergência gravada em B
    acrescenta a autorização alheia sem apagar a rejeição que B já tinha."""
    corpo, atrasado, lido = await _erro_envio(cliente, tenant_pronto, sefaz)
    sefaz.envio = recusa("225", "Falha no schema")
    b = _corpo_cedente("nfe", "1", substitui_referencia=corpo["referencia"], natOp="B")
    assert (await emitir(cliente, tenant_pronto, "nfe", b)).json()["chave"] == lido["chave"]
    sefaz.recebidas.update({chave: _xml_estranho(xml) for chave, xml in atrasado.items()})
    divergente = await rota(cliente, tenant_pronto, "nfe", b["referencia"], "/reconsultar")
    assert divergente.json()["codigo"] == "AUTORIZACAO_DE_OUTRO_XML", divergente.text
    rejeicao = (await rota(cliente, tenant_pronto, "nfe", b["referencia"])).json()["rejeicao"]
    assert (rejeicao["cStat"], rejeicao["codigo"]) == ("225", "AUTORIZACAO_DE_OUTRO_XML")


async def test_devolucao_trava_o_documento_da_dona_antes_do_registro(
    cliente, tenant_pronto, sefaz, sessao_db, monkeypatch
):
    """Outra transação trava o documento de A (a dona) e depois o registro dela, como quem grava a prova. A devolução da
    chave espera o documento de A sem segurar o registro: as duas terminam (na ordem inversa, deadlock e 500)."""
    ref_a, ref_b, chave = await _cedeu_e_chegou_tarde(cliente, tenant_pronto, sefaz, "nfe", "1")
    id_documento_a = await sessao_db.scalar(
        select(DocumentoV2.fiscal_document_id).where(DocumentoV2.referencia == ref_a)
    )
    await sessao_db.rollback()
    documento_preso, terminou = asyncio.Event(), []

    async def quem_grava_a_prova_de_a() -> None:
        async with obter_sessionmaker()() as outra:
            await outra.execute(
                select(FiscalDocument.id)
                .where(FiscalDocument.id == id_documento_a)
                .with_for_update()
            )
            documento_preso.set()
            await asyncio.sleep(0.5)  # a devolução chega ao documento de A e espera
            await outra.execute(
                select(DocumentoV2.id).where(DocumentoV2.referencia == ref_a).with_for_update()
            )
            await outra.commit()
            terminou.append(True)

    travar_original, tarefas = documentos.travar, []

    async def na_trava_da_dona(db, tenant_id, recurso):
        await travar_original(db, tenant_id, recurso)
        if recurso == f"v2:nfe:{ref_a}" and not tarefas:
            tarefas.append(asyncio.create_task(quem_grava_a_prova_de_a()))
            await asyncio.wait_for(documento_preso.wait(), 20)

    for modulo in (documentos, devolucao):
        monkeypatch.setattr(modulo, "travar", na_trava_da_dona)
    b = await rota(cliente, tenant_pronto, "nfe", ref_b, "/reconsultar")
    await asyncio.gather(*tarefas)
    assert terminou == [True]
    assert (b.status_code, b.json()["estado"], b.json()["chave"]) == (200, "rejeitado", None)
    a = (await rota(cliente, tenant_pronto, "nfe", ref_a)).json()
    assert (a["estado"], a["chave"]) == ("autorizado", chave)


async def test_prova_da_v1_espera_o_registro_que_a_emissao_esta_gravando(
    cliente, tenant_pronto, sefaz, sessao_db, monkeypatch
):
    """O envio de A cai sem resposta, e a emissão trava o registro para gravar `situacao_incerta` (aviso 1). No meio, a
    v1 grava a prova: o registro é relido com trava, espera a emissão, e o aviso da prova é o seguinte ao dela."""
    await com_webhook(cliente, tenant_pronto)
    sefaz.envio = sefaz.recebe_e_cai
    fechado_original, tarefas = documentos.fechado_por_outra_requisicao, []

    async def v1_no_meio(db, registro):
        resposta = await fechado_original(db, registro)
        if not tarefas:
            chave = next(iter(sefaz.recebidas))
            tarefas.append(
                asyncio.create_task(
                    cliente.post(
                        f"/v1/nfe/{chave}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
                    )
                )
            )
            await asyncio.sleep(0.5)  # a v1 grava a prova e chega ao registro, travado por esta
        return resposta

    monkeypatch.setattr(documentos, "fechado_por_outra_requisicao", v1_no_meio)
    a = _corpo_cedente("nfe", "1")
    assert (await emitir(cliente, tenant_pronto, "nfe", a)).status_code == 504
    [v1] = await asyncio.gather(*tarefas)
    assert v1.json()["autorizada"] is True, v1.text
    assert [estado for _tipo, estado in await avisos(sessao_db, a["referencia"])] == [
        "situacao_incerta",
        "autorizado",
    ]
    assert (await rota(cliente, tenant_pronto, "nfe", a["referencia"])).json()[
        "estado"
    ] == "autorizado"


async def test_prova_da_v1_leva_a_linha_da_svc_junto(cliente, tenant_pronto, sefaz, sessao_db):
    """A foi pela SVC e terminou em `erro_envio`; a v1 grava a prova. A linha da contingência fecha autorizada na mesma
    transação, com o registro: não fica pendente para a regularização."""
    from tests.test_v2_contingencia_nfe import _linha

    corpo, atrasado, lido = await _erro_envio(cliente, tenant_pronto, sefaz, tp_emis="7")
    assert (await _linha(sessao_db)).status != "autorizada"
    await sessao_db.rollback()
    sefaz.recebidas.update(atrasado)
    v1 = await cliente.post(
        f"/v1/nfe/{lido['chave']}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
    )
    assert v1.json()["autorizada"] is True, v1.text
    assert (await _linha(sessao_db)).status == "autorizada"
    assert (await rota(cliente, tenant_pronto, "nfe", corpo["referencia"])).json()[
        "estado"
    ] == "autorizado"


async def test_a_venda_le_a_prova_no_banco_e_nao_na_sessao(
    cliente, tenant_pronto, sefaz, sessao_db
):
    """A sessão leu o documento de A autorizado; outra transação o cancela. A conferência da venda relê o documento no
    banco: a nota cancelada não barra outra (a lida da sessão barraria)."""
    from app.contrato_v2.modelos import ModeloV2

    a = _corpo_cedente("nfe", "1")
    autorizada = (await emitir(cliente, tenant_pronto, "nfe", a)).json()
    assert autorizada["estado"] == "autorizado"
    tenant = await sessao_db.scalar(select(Tenant))
    documento_a = await sessao_db.scalar(
        select(FiscalDocument).where(FiscalDocument.chave == autorizada["chave"])
    )
    assert documento_a is not None and documento_a.cancelado_em is None
    assert documento_a.codigo_status != "CANCELADA"
    sefaz.evento = cancelamento
    cancelado = await rota(
        cliente, tenant_pronto, "nfe", a["referencia"], "/eventos", json=CANCELAMENTO
    )
    assert cancelado.json()["estado"] == "registrado", cancelado.text
    await venda.conferir_venda(
        sessao_db, tenant, ModeloV2.NFE, a["referencia"], ambiente=a["ambiente"]
    )


async def test_reconferencia_espera_a_prova_que_ainda_nao_teve_commit(
    cliente, tenant_pronto, sefaz, sessao_db, monkeypatch
):
    """A v1 já gravou a prova de A e ainda não fez commit quando B reconfere a venda. A reconferência trava os documentos:
    espera a v1 terminar, vê a prova e recusa B (lida sem trava, B sairia: duas notas)."""
    from app.nfe import reconciliacao

    corpo, atrasado, lido = await _erro_envio(cliente, tenant_pronto, sefaz)
    sefaz.recebidas.update(atrasado)
    sefaz.envio = Autoridade().envio
    gravou, registrar, certificado = (
        asyncio.Event(),
        reconciliacao.registrar_autorizacao,
        documentos._certificado_ativo,
    )
    tarefas: list[asyncio.Task] = []

    async def lenta(sessao, *args, **kwargs):
        await registrar(sessao, *args, **kwargs)
        await sessao.flush()
        gravou.set()
        await asyncio.sleep(2.0)  # a prova está na transação da v1, sem commit

    async def v1_antes(db, tenant):
        if not tarefas:
            tarefas.append(
                asyncio.create_task(
                    cliente.post(
                        f"/v1/nfe/{lido['chave']}/reconciliar?uf=GO",
                        headers=tenant_pronto["cabecalho"],
                    )
                )
            )
            await asyncio.wait_for(gravou.wait(), 10)
            monkeypatch.setattr(reconciliacao, "registrar_autorizacao", registrar)
        return await certificado(db, tenant)

    monkeypatch.setattr(reconciliacao, "registrar_autorizacao", lenta)
    monkeypatch.setattr(documentos, "_certificado_ativo", v1_antes)
    b = _corpo_cedente("nfe", "7", substitui_referencia=corpo["referencia"], natOp="B")
    barrada = await emitir(cliente, tenant_pronto, "nfe", b)
    v1 = await tarefas[0]
    assert v1.json()["autorizada"] is True, v1.text
    assert (barrada.status_code, barrada.json()["codigo"]) == (409, "TENTATIVA_ANTERIOR_NAO_FINAL")
    assert await _autorizados(sessao_db) == 1


async def test_substituta_espera_a_anterior_que_ainda_esta_sendo_criada(
    cliente, tenant_pronto, sefaz, sessao_db, monkeypatch
):
    """B substitui A enquanto a transação que cria A ainda não terminou. A trava da referência anterior faz B esperar A
    (sem ela, B não acha A e recebe 422 "não existe")."""
    certificado, dentro, vai, vez = (
        documentos._certificado_ativo,
        asyncio.Event(),
        asyncio.Event(),
        [],
    )

    async def segura_a(db, tenant):
        if not vez:
            vez.append(1)
            dentro.set()
            await vai.wait()
        return await certificado(db, tenant)

    monkeypatch.setattr(documentos, "_certificado_ativo", segura_a)
    sefaz.envio = recusa("225", "Falha no schema")
    a = _corpo_cedente("nfe", "1")
    b = _corpo_cedente("nfe", "1", substitui_referencia=a["referencia"], natOp="B")
    emissao_a = asyncio.create_task(emitir(cliente, tenant_pronto, "nfe", a))
    await asyncio.wait_for(dentro.wait(), 20)
    emissao_b = asyncio.create_task(emitir(cliente, tenant_pronto, "nfe", b))
    await asyncio.sleep(0.6)  # B chega à trava da referência de A
    vai.set()
    resposta_a, resposta_b = await asyncio.gather(emissao_a, emissao_b)
    assert resposta_a.json()["estado"] == "rejeitado"
    # B achou A: ou a pegou ainda na rede (`processando`, 409) ou já rejeitada (201, com o número dela). Nunca 422.
    if resposta_b.status_code == 409:
        assert resposta_b.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL", resposta_b.text
    else:
        assert resposta_b.status_code == 201, resposta_b.text
        assert resposta_b.json()["numero"] == resposta_a.json()["numero"]


async def test_svc_autorizada_no_envio_guarda_a_transmissao_na_linha(
    cliente, tenant_pronto, sefaz, sessao_db
):
    """NF-e autorizada pela SVC no envio: a linha da contingência registra a transmissão (uma tentativa, cStat 100,
    horário), e não só que está autorizada."""
    from tests.test_v2_contingencia_nfe import _linha

    sefaz.envio = Autoridade().envio
    autorizada = await emitir(cliente, tenant_pronto, "nfe", _corpo_cedente("nfe", "7"))
    assert autorizada.json()["estado"] == "autorizado", autorizada.text
    linha = await _linha(sessao_db)
    assert (linha.status, linha.tentativas, linha.ultimo_cstat) == ("autorizada", 1, "100")
    assert linha.transmitido_em is not None


async def _quem_segue_a_ordem(referencia: str, pegou: asyncio.Event, terminou: list[bool]) -> None:
    """Outra transação na ordem única: a linha da contingência, depois o registro (como quem grava a prova)."""
    from app.db.models.contingencia import DocumentoContingencia

    async with obter_sessionmaker()() as outra:
        pegou.set()
        await outra.execute(select(DocumentoContingencia.id).with_for_update())
        await asyncio.sleep(0.3)
        await outra.execute(
            select(DocumentoV2.id).where(DocumentoV2.referencia == referencia).with_for_update()
        )
        await outra.commit()
        terminou.append(True)


@pytest.mark.parametrize("caminho", ["envio_sem_resposta", "reconsulta_217"])
async def test_linha_da_svc_vem_antes_do_registro_em_quem_a_anota(
    caminho, cliente, tenant_pronto, sefaz, sessao_db, monkeypatch
):
    """A emissão pela SVC que cai sem resposta e a reconsulta que recebe 217 anotam a linha da contingência e o registro.
    Travam a linha antes do registro: outra transação na mesma ordem espera e termina, sem impasse (na ordem inversa,
    deadlock e 500)."""
    if caminho == "reconsulta_217":
        corpo, _atrasado, _lido = await _erro_envio(cliente, tenant_pronto, sefaz, tp_emis="7")
    else:
        corpo = _corpo_cedente("nfe", "7")
        sefaz.envio = sefaz.recebe_e_cai
    fechado, pegou, terminou, tarefas = (
        documentos.fechado_por_outra_requisicao,
        asyncio.Event(),
        [],
        [],
    )

    async def com_o_registro_travado(db, registro):
        resposta = await fechado(db, registro)
        if not tarefas:
            tarefas.append(
                asyncio.create_task(_quem_segue_a_ordem(corpo["referencia"], pegou, terminou))
            )
            await asyncio.wait_for(pegou.wait(), 10)
            await asyncio.sleep(0.5)  # a outra tenta a linha
        return resposta

    monkeypatch.setattr(documentos, "fechado_por_outra_requisicao", com_o_registro_travado)
    if caminho == "reconsulta_217":
        resposta = await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/reconsultar")
        assert resposta.json()["estado"] == "erro_envio", resposta.text
    else:
        resposta = await emitir(cliente, tenant_pronto, "nfe", corpo)
        assert resposta.status_code == 504, resposta.text
    await asyncio.gather(*tarefas)
    assert terminou == [True]


async def test_divergencia_sobrevive_ao_217_seguinte(cliente, tenant_pronto, sefaz):
    """B, sem desfecho, tem a chave autorizada para outro XML (divergência). A consulta seguinte responde 217: a
    divergência continua em `rejeicao` e a venda continua barrada."""
    ref_a, ref_b, chave = await _cedeu_e_chegou_tarde(cliente, tenant_pronto, sefaz, "nfe", "1")
    sefaz.recebidas[chave] = _xml_estranho(sefaz.recebidas[chave])
    assert (await rota(cliente, tenant_pronto, "nfe", ref_b, "/reconsultar")).status_code == 409
    sefaz.recebidas.pop(chave)
    await rota(cliente, tenant_pronto, "nfe", ref_b, "/reconsultar")
    lida = (await rota(cliente, tenant_pronto, "nfe", ref_b)).json()
    assert (lida["rejeicao"] or {}).get("codigo") == "AUTORIZACAO_DE_OUTRO_XML", lida
    sefaz.envio = Autoridade().envio
    c = _corpo_cedente("nfe", "1", substitui_referencia=ref_a, natOp="C")
    assert (await emitir(cliente, tenant_pronto, "nfe", c)).status_code == 409


async def test_reconsulta_217_nao_rebaixa_a_linha_que_outro_caminho_autorizou(
    cliente, tenant_pronto, sefaz, sessao_db, transporte_falso
):
    """A foi pela SVC e terminou em `erro_envio`. Com a consulta na rede, outro caminho fecha a linha como autorizada; a
    resposta é 217. A reconsulta relê a linha com trava e não a rebaixa para rejeitada."""
    from app.db.models.contingencia import DocumentoContingencia

    corpo, _atrasado, _lido = await _erro_envio(cliente, tenant_pronto, sefaz, tp_emis="7")
    vez: list[int] = []

    async def consulta_com_a_linha_fechada(*, url, corpo, timeout_s):
        if b"<consSitNFe" in corpo and not vez:
            vez.append(1)
            await _executar(update(DocumentoContingencia).values(status="autorizada"))
        return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = consulta_com_a_linha_fechada
    await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/reconsultar")
    assert vez == [1]
    from tests.test_v2_contingencia_nfe import _linha

    assert (await _linha(sessao_db)).status == "autorizada"


# ---------------------------------------------------------------- def8: o SOAP Fault no evento da NF-e; a linha da SVC


@pytest.mark.parametrize("tipo", ["carta_correcao", "cancelamento"])
async def test_fault_no_evento_da_nfe_guarda_a_intencao_e_a_reconsulta_decide(
    tipo, cliente, tenant_pronto, sefaz, sessao_db
):
    """O autorizador registra o evento e responde SOAP Fault `soap:Receiver`. A intenção fica (o Fault não prova que o
    evento ficou de fora), o pedido do `/v2` fica sem desfecho, e a reconsulta, que acha o evento na consulta, o
    encerra `registrado`. Na carta de correção, outro texto sai na sequência seguinte, nunca na mesma com outro
    conteúdo."""
    from tests.contingencia_v2_comum import NS, retorno_evento
    from tests.contrato_v2_comum import evento_enviado, situacao
    from tests.test_contingencia_nfe import FAULT

    sefaz.envio = Autoridade().envio
    corpo = _corpo_cedente("nfe", "1")
    chave = (await emitir(cliente, tenant_pronto, "nfe", corpo)).json()["chave"]
    registrados: dict[tuple[str, str], str] = {}

    def autorizador(enviado: bytes) -> bytes:
        raiz = etree.fromstring(enviado)
        chave_evento = (
            raiz.findtext(f".//{{{NS}}}tpEvento"),
            raiz.findtext(f".//{{{NS}}}nSeqEvento"),
        )
        if chave_evento in registrados:
            return retorno_evento(
                chave=chave, tipo=chave_evento[0], cstat="573", motivo="Duplicidade de evento"
            )
        retorno = etree.fromstring(retorno_evento(chave=chave, tipo=chave_evento[0])).find(
            f".//{{{NS}}}retEvento"
        )
        registrados[chave_evento] = evento_enviado(enviado) + etree.tostring(
            retorno, encoding="unicode"
        )
        return FAULT

    sefaz.evento = autorizador
    sefaz.consulta = lambda _corpo: situacao(
        chave, protocolo=prot_nfe(chave, "A" * 27 + "="), eventos=tuple(registrados.values())
    )
    campo = "correcao" if tipo == "carta_correcao" else "justificativa"
    pedido = {
        "tipo": tipo,
        "idempotencia": "evento-0001",
        "dados": {campo: "Texto numero um para o evento fiscal"},
    }
    falhou = await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/eventos", json=pedido)
    assert falhou.json()["pode_ter_sido_processada"] is True, falhou.text
    from app.db.models.invoice import NfeEvento

    [intencao] = (
        await sessao_db.scalars(select(NfeEvento).execution_options(populate_existing=True))
    ).all()
    assert intencao.cstat is None and intencao.reservado_ate is None
    await sessao_db.rollback()
    base = f"/v2/nfe/documentos/{corpo['referencia']}/eventos"
    eventos = (await cliente.get(base, headers=tenant_pronto["cabecalho"])).json()
    assert [e["estado"] for e in eventos] == ["situacao_incerta"]
    decidido = await cliente.post(
        f"{base}/evento-0001/reconsultar", headers=tenant_pronto["cabecalho"]
    )
    assert decidido.json()["estado"] == "registrado", decidido.text
    if tipo == "carta_correcao":
        outra = {
            **pedido,
            "idempotencia": "evento-0002",
            "dados": {campo: "Texto numero dois, bem diferente do outro"},
        }
        await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/eventos", json=outra)
        assert sorted(registrados) == [("110110", "1"), ("110110", "2")]


#: Retorno do envio da NF-e pela SVC com a prova gravada pela v1 no meio, e o que a linha da contingência tem no fim:
#: sempre autorizada, com a tentativa contada (e o cStat, quando a resposta tem um).
RETORNOS_DO_ENVIO = [("normal", "100"), ("queda", None), ("fault", None), ("105", "105")]


@pytest.mark.parametrize(("fim", "cstat"), RETORNOS_DO_ENVIO)
async def test_linha_da_svc_termina_coerente_com_a_prova_em_todo_retorno_do_envio(
    fim, cstat, cliente, tenant_pronto, sefaz, sessao_db, transporte_falso
):
    from tests.contingencia_v2_comum import retorno_nfe
    from tests.test_contingencia_nfe import FAULT
    from tests.test_v2_contingencia_nfe import _linha

    corpo = _corpo_cedente("nfe", "7")
    autoriza = Autoridade().envio

    async def v1(chave: str) -> None:
        resposta = await cliente.post(
            f"/v1/nfe/{chave}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.json()["autorizada"] is True, resposta.text

    async def impl(*, url, corpo, timeout_s):
        if b"<enviNFe" not in corpo:
            return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)
        chave = chave_de(corpo)
        sefaz.recebidas[chave] = corpo
        if fim == "105":
            return retorno_nfe("<cStat>105</cStat><xMotivo>Lote em processamento</xMotivo>")
        await v1(chave)
        if fim == "queda":
            raise TimeoutError("caiu")
        return FAULT if fim == "fault" else autoriza(corpo)

    transporte_falso["impl"] = impl
    await emitir(cliente, tenant_pronto, "nfe", corpo)
    if fim == "105":
        await v1((await rota(cliente, tenant_pronto, "nfe", corpo["referencia"])).json()["chave"])
    lida = (await rota(cliente, tenant_pronto, "nfe", corpo["referencia"])).json()
    assert (lida["estado"], lida["contingencia"]["situacao"]) == ("autorizado", "autorizada")
    linha = await _linha(sessao_db)
    assert (linha.status, linha.tentativas, linha.ultimo_cstat) == ("autorizada", 1, cstat)
    assert linha.transmitido_em is not None


@pytest.mark.parametrize("cstat_epec", ["573", "136"])
async def test_epec_regularizado_guarda_a_transmissao_na_linha(
    cliente, tenant_pronto, sefaz, sessao_db, cstat_epec
):
    """EPEC incerto (573 sem protocolo) ou registrado, depois regularizado: a linha termina autorizada com a tentativa,
    o cStat e o horário da transmissão (a anotação vai ao banco antes de a prova reler a linha)."""
    from tests.contingencia_v2_comum import epec
    from tests.test_v2_contingencia_nfe import _linha

    sefaz.evento = epec(cstat_epec, None if cstat_epec == "573" else "891260000000001")
    corpo = corpo_em_contingencia("nfe", "4")
    await emitir(cliente, tenant_pronto, "nfe", corpo)
    sefaz.envio = Autoridade().envio
    regularizada = await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/regularizar")
    assert regularizada.json()["estado"] == "autorizado", regularizada.text
    linha = await _linha(sessao_db)
    assert (linha.status, linha.tentativas, linha.ultimo_cstat) == ("autorizada", 1, "100")
    assert linha.transmitido_em is not None


# ---------------------------------------------------------------- def8: a venda inteira


@pytest.mark.parametrize("tp_emis", ["1", "5"])
async def test_reconferencia_olha_a_venda_inteira_e_nao_so_a_anterior(
    tp_emis, cliente, tenant_pronto, sefaz, sessao_db, monkeypatch
):
    """Cadeia R, A, B: R em `erro_envio`, A a substitui (pela SVC) e é rejeitada, B substitui A. A prova de R chega
    durante o certificado de B: a reconferência parte da raiz da venda, vê R autorizada e barra B (partindo de A, B
    sairia, e a venda teria duas notas)."""
    raiz, atrasado, lido = await _erro_envio(cliente, tenant_pronto, sefaz)
    sefaz.envio = recusa("225", "Falha no schema")
    a = _corpo_cedente("nfe", "7", substitui_referencia=raiz["referencia"], natOp="A")
    assert (await emitir(cliente, tenant_pronto, "nfe", a)).json()["estado"] == "rejeitado"
    sefaz.recebidas.update(atrasado)
    sefaz.envio = Autoridade().envio
    certificado, vez = documentos._certificado_ativo, []

    async def com_a_prova_da_raiz(db, tenant):
        if not vez:
            vez.append(1)
            v1 = await cliente.post(
                f"/v1/nfe/{lido['chave']}/reconciliar?uf=GO", headers=tenant_pronto["cabecalho"]
            )
            assert v1.json()["autorizada"] is True, v1.text
        return await certificado(db, tenant)

    monkeypatch.setattr(documentos, "_certificado_ativo", com_a_prova_da_raiz)
    b = _corpo_cedente("nfe", tp_emis, substitui_referencia=a["referencia"], natOp="B")
    barrada = await emitir(cliente, tenant_pronto, "nfe", b)
    assert vez == [1]
    assert (barrada.status_code, barrada.json()["codigo"]) == (409, "TENTATIVA_ANTERIOR_NAO_FINAL")
    assert raiz["referencia"] in barrada.json()["detail"]
    assert await _autorizados(sessao_db) == 1


@pytest.mark.parametrize("mais_antiga", [0, 1])
async def test_a_venda_cita_a_tentativa_mais_antiga_que_barra(
    mais_antiga, cliente, tenant_pronto, sefaz, sessao_db
):
    """Duas irmãs sem desfecho barram a venda: o 409 cita a que nasceu primeiro (`created_at`), seja qual for a ordem
    em que as linhas estão gravadas. Relógio fixo e a mesma ordem de gravação nos dois casos: as duas linhas são
    regravadas na mesma sequência (S1, depois S2), e só os horários trocam. Assim a ordem física é a mesma nos dois
    parâmetros e não acompanha a de nascimento, e quem ignorar `created_at` erra um dos dois."""
    sefaz.envio = recusa("225", "Falha no schema")
    raiz = _corpo_cedente("nfe", "1")
    assert (await emitir(cliente, tenant_pronto, "nfe", raiz)).json()["estado"] == "rejeitado"
    irmas = []
    for nome in ("S1", "S2"):
        irma = _corpo_cedente("nfe", "1", substitui_referencia=raiz["referencia"], natOp=nome)
        assert (await emitir(cliente, tenant_pronto, "nfe", irma)).json()["estado"] == "rejeitado"
        irmas.append(irma["referencia"])
    origem = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)
    for posicao, referencia in enumerate(irmas):
        nasceu = origem if posicao == mais_antiga else origem + timedelta(minutes=1)
        await _executar(
            update(DocumentoV2)
            .where(DocumentoV2.referencia == referencia)
            .values(estado="situacao_incerta", created_at=nasceu)
        )
    c = _corpo_cedente("nfe", "1", substitui_referencia=raiz["referencia"], natOp="C")
    barrada = await emitir(cliente, tenant_pronto, "nfe", c)
    assert barrada.status_code == 409, barrada.text
    assert barrada.json()["referencia"] == irmas[mais_antiga], barrada.text


@pytest.mark.parametrize("tp_emis", ["5", "4"])
async def test_contingencia_trava_os_documentos_antes_da_trilha(
    tp_emis, cliente, tenant_pronto, sefaz, sessao_db, transporte_falso, monkeypatch
):
    """O envio de A ainda está vivo depois do prazo de emissão ativa (a reconsulta já o deu por `erro_envio`), e B a
    substitui em contingência. A resposta de A chega quando B vai reconferir a venda: B trava os documentos da cadeia
    antes da cabeça da trilha (ordem única), e as duas terminam sem impasse nem 500."""
    solta, na_rede, primeira = asyncio.Event(), asyncio.Event(), []
    autoriza = Autoridade().envio

    async def impl(*, url, corpo, timeout_s):
        if b"<enviNFe" in corpo and not primeira:
            primeira.append(chave_de(corpo))
            na_rede.set()
            await solta.wait()
            return autoriza(corpo)
        return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    transporte_falso["impl"] = impl
    sefaz.envio = autoriza
    a = _corpo_cedente("nfe", "1")
    envio_a = asyncio.create_task(emitir(cliente, tenant_pronto, "nfe", a))
    await asyncio.wait_for(na_rede.wait(), 20)
    await _executar(
        update(DocumentoV2).values(updated_at=datetime.now(UTC) - timedelta(minutes=11))
    )
    reconsulta = await rota(cliente, tenant_pronto, "nfe", a["referencia"], "/reconsultar")
    assert reconsulta.json()["estado"] == "erro_envio", reconsulta.text
    conferir = venda.conferir_venda

    async def a_volta_na_reconferencia(*args, **kwargs):
        if kwargs.get("travar"):
            solta.set()
            await asyncio.sleep(1.0)
        return await conferir(*args, **kwargs)

    monkeypatch.setattr(venda, "conferir_venda", a_volta_na_reconferencia)
    b = _corpo_cedente("nfe", tp_emis, substitui_referencia=a["referencia"], natOp="B")
    resposta_b = await emitir(cliente, tenant_pronto, "nfe", b)
    solta.set()
    resposta_a = await envio_a
    assert resposta_b.status_code in (201, 409), resposta_b.text
    assert resposta_a.status_code < 500, resposta_a.text


# ---------------------------------------------------------------- onb-fault-emissao


async def test_reconsulta_com_soap_fault_e_502_e_o_estado_fica(cliente, tenant_pronto, sefaz):
    """SOAP Fault na consulta da NF-e: ela só lê; 502, o documento segue sem desfecho (antes, 500)."""
    from tests.test_contingencia_nfe import FAULT

    sefaz.envio = sefaz.recebe_e_cai
    corpo = _corpo_cedente("nfe", "1")
    assert (await emitir(cliente, tenant_pronto, "nfe", corpo)).status_code == 504
    sefaz.consulta = lambda _corpo: FAULT
    resposta = await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/reconsultar")
    assert (resposta.status_code, resposta.json()["codigo"]) == (502, "AUTORIZADOR_RECUSOU")
    lido = (await rota(cliente, tenant_pronto, "nfe", corpo["referencia"])).json()
    assert lido["estado"] == "situacao_incerta"


async def test_carta_573_com_outro_texto_na_sequencia_nao_vira_registrada(
    cliente, tenant_pronto, sefaz, sessao_db
):
    """A sequência 1 da carta de correção já tem outra carta no autorizador (de outro sistema). O pedido deste texto
    recebe 573, e a consulta lista só a outra: não é registro desta. Fica sem desfecho, nunca `registrado`."""
    from tests.contingencia_v2_comum import NS, retorno_evento
    from tests.contrato_v2_comum import evento_enviado, situacao

    sefaz.envio = Autoridade().envio
    corpo = _corpo_cedente("nfe", "1")
    chave = (await emitir(cliente, tenant_pronto, "nfe", corpo)).json()["chave"]
    registrados: dict[tuple[str, str], str] = {}

    def autorizador(enviado: bytes) -> bytes:
        raiz = etree.fromstring(enviado)
        chave_evento = (
            raiz.findtext(f".//{{{NS}}}tpEvento"),
            raiz.findtext(f".//{{{NS}}}nSeqEvento"),
        )
        if chave_evento in registrados:
            return retorno_evento(
                chave=chave, tipo=chave_evento[0], cstat="573", motivo="Duplicidade de evento"
            )
        retorno = etree.fromstring(
            retorno_evento(chave=chave, tipo=chave_evento[0], sequencia=int(chave_evento[1]))
        ).find(f".//{{{NS}}}retEvento")
        registrados[chave_evento] = evento_enviado(enviado) + etree.tostring(
            retorno, encoding="unicode"
        )
        return retorno_evento(chave=chave, tipo=chave_evento[0], sequencia=int(chave_evento[1]))

    sefaz.evento = autorizador
    sefaz.consulta = lambda _corpo: situacao(
        chave, protocolo=prot_nfe(chave, "A" * 27 + "="), eventos=tuple(registrados.values())
    )
    outro_sistema = {
        "tipo": "carta_correcao",
        "idempotencia": "evento-0001",
        "dados": {"correcao": "Texto numero um de outro sistema emissor"},
    }
    primeira = await rota(
        cliente, tenant_pronto, "nfe", corpo["referencia"], "/eventos", json=outro_sistema
    )
    assert primeira.json()["estado"] == "registrado", primeira.text
    # A carta do outro sistema não está no banco: a sequência 1 parece livre aqui.
    from app.db.models.contrato_v2 import EventoV2
    from app.db.models.invoice import NfeEvento
    from sqlalchemy import delete

    await _executar(delete(EventoV2), delete(NfeEvento))
    deste = {
        **outro_sistema,
        "idempotencia": "evento-0002",
        "dados": {"correcao": "Texto numero dois deste emissor"},
    }
    resposta = await rota(
        cliente, tenant_pronto, "nfe", corpo["referencia"], "/eventos", json=deste
    )
    assert resposta.status_code == 504, resposta.text
    assert resposta.json()["pode_ter_sido_processada"] is True
    estados = (
        await cliente.get(
            f"/v2/nfe/documentos/{corpo['referencia']}/eventos", headers=tenant_pronto["cabecalho"]
        )
    ).json()
    assert [e["estado"] for e in estados] == ["situacao_incerta"]
    # A reconsulta acha na sequência 1 a carta do outro sistema, com prova: não é registro deste texto (antes, marcava
    # `registrado` com o XML da outra). O pedido sai livre, e a repetição vai à sequência 2 com o texto dele.
    reconsulta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/eventos/evento-0002/reconsultar",
        headers=tenant_pronto["cabecalho"],
    )
    assert reconsulta.json()["estado"] == "nao_registrado", reconsulta.text
    assert reconsulta.json()["rejeicao"]["cStat"] == "573"
    async with obter_sessionmaker()() as sessao:
        da_outra = (await sessao.scalars(select(NfeEvento))).one()
    assert da_outra.proc_evento and da_outra.ultimo_envio_em is None, "o envio daqui não a data"
    de_novo = await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/eventos", json=deste)
    assert de_novo.json().get("estado") == "registrado", de_novo.text
    assert de_novo.json()["sequencia"] == 2
    xml = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}/eventos/carta_correcao/2/xml",
        headers=tenant_pronto["cabecalho"],
    )
    assert "Texto numero dois deste emissor" in xml.text


async def test_reconsulta_do_evento_com_soap_fault_e_502_e_o_pedido_fica(
    cliente, tenant_pronto, sefaz
):
    """SOAP Fault na consulta do evento da NF-e: ela só lê; 502, o pedido segue sem desfecho (antes, 500)."""
    from tests.test_contingencia_nfe import FAULT

    sefaz.envio = Autoridade().envio
    corpo = _corpo_cedente("nfe", "1")
    assert (await emitir(cliente, tenant_pronto, "nfe", corpo)).status_code == 201

    def cai(_corpo: bytes) -> bytes:
        raise TimeoutError("sem resposta")

    sefaz.evento = cai
    pedido = {
        "tipo": "carta_correcao",
        "idempotencia": "evento-0003",
        "dados": {"correcao": "Texto da carta que ficou sem resposta"},
    }
    caiu = await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/eventos", json=pedido)
    assert caiu.status_code == 504, caiu.text
    sefaz.consulta = lambda _corpo: FAULT
    resposta = await cliente.post(
        f"/v2/nfe/documentos/{corpo['referencia']}/eventos/evento-0003/reconsultar",
        headers=tenant_pronto["cabecalho"],
    )
    assert (resposta.status_code, resposta.json()["codigo"]) == (502, "AUTORIZADOR_RECUSOU")
    estados = (
        await cliente.get(
            f"/v2/nfe/documentos/{corpo['referencia']}/eventos", headers=tenant_pronto["cabecalho"]
        )
    ).json()
    assert [e["estado"] for e in estados] == ["situacao_incerta"]


async def test_rejeicao_tardia_depois_do_217_e_descartada(
    cliente, tenant_pronto, transporte_falso, sefaz
):
    """A reconsulta deu o 217 (`erro_envio`) enquanto o envio ainda estava na rede, e o envio volta com uma rejeição. A
    rejeição não troca o estado que a reconsulta gravou: os dois são substituíveis (`docs/DECISOES.md`)."""
    corpo = _corpo_cedente("nfe", "1")
    durante: dict[str, object] = {}

    async def autorizador(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if b"<enviNFe" in corpo and "reconsulta" not in durante:
            await _executar(
                update(DocumentoV2).values(
                    created_at=datetime.now(UTC) - timedelta(minutes=30),
                    updated_at=datetime.now(UTC) - timedelta(minutes=30),
                )
            )
            reconsulta = await rota(cliente, tenant_pronto, "nfe", referencia, "/reconsultar")
            durante["reconsulta"] = reconsulta.json()["estado"]
            return recusa("225")(corpo)
        return await sefaz(url=url, corpo=corpo, timeout_s=timeout_s)

    referencia = corpo["referencia"]
    transporte_falso["impl"] = autorizador
    await emitir(cliente, tenant_pronto, "nfe", corpo)
    assert durante["reconsulta"] == "erro_envio"
    lido = (await rota(cliente, tenant_pronto, "nfe", referencia)).json()
    assert lido["estado"] == "erro_envio"
    assert lido["rejeicao"]["cStat"] != "225"
