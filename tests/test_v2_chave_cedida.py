"""A chave cedida à substituta e a tentativa anterior que chega tarde ao autorizador (MOC 7.0 §5.1.6): uma venda, uma
nota; o "não consta" (217) não é definitivo; corridas entre reconsultas e com o envio da substituta. Rota real,
PostgreSQL real e o autorizador dublê de `tests.contingencia_v2_comum`.
"""

from __future__ import annotations

import asyncio
import re

import pytest
from app.api.v2 import documentos
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, NfeInutilizacao
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from sqlalchemy import func, select, update

from tests.contingencia_v2_comum import (
    Autoridade,
    avisos,
    cadastrar_endpoints,
    cancelamento,
    chave_de,
    com_webhook,
    corpo_em_contingencia,
    emitir,
    recusa,
    rota,
)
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
        assert "autorizado" in barrada.json()["detail"]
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


async def test_numero_inutilizado_encerra_o_erro_envio_sem_perguntar(
    cliente, tenant_pronto, sefaz, sessao_db
):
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
        )
    )
    await sessao_db.commit()
    sefaz.recebidas.update(atrasado)
    consultas = sefaz.quantas("consulta")
    lida = await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/reconsultar")
    assert lida.json()["estado"] == "erro_envio" and sefaz.quantas("consulta") == consultas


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
    original = documentos.travar_cadeia

    async def outra_chega_antes(db, tenant, modelo, referencia):
        await _executar(
            update(FiscalDocument).where(FiscalDocument.id == doc_b).values(chave=None),
            update(FiscalDocument).where(FiscalDocument.id == doc_a).values(chave=chave),
        )
        return await original(db, tenant, modelo, referencia)

    monkeypatch.setattr(documentos, "travar_cadeia", outra_chega_antes)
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

        monkeypatch.setattr(documentos, "travar", chave_tomada)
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
