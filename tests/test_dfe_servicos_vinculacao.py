"""Núcleo dos DF-e de serviços: vinculação de pagamento (110300/110301, NT 2026.001 v1.01) e o transporte dos eventos
do emitente, valendo para a NFCom, a NFAg e a NFGás pela rota de cada uma.

- 631 não é aceite: a repetição consulta, e só o `procEvento*` com o evento assinado aqui prova o registro; com a
  prova recuperada, o cancelamento da vinculação funciona;
- nenhuma trava fica aberta durante a rede (reenvio da intenção e consulta depois do 631), provado por uma segunda
  conexão do banco que obtém a trava enquanto a primeira está em voo;
- o que a rota v1 devolve está gravado: uma sessão nova vê o evento e o protocolo no sucesso, a rejeição e a
  intenção na queda;
- queda depois de o autorizador registrar (135): a repetição reenvia o mesmo evento e termina sem afirmar erro;
- o estado do documento vale depois da trava (cancelado por outra requisição enquanto este esperava: 409);
- `nPag` de 1 a 990 (TPagamentoRTC) na v1 e na v2; L11 e vigência recusados antes de gravar o pedido do v2.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from app.core.idempotencia import identificador
from app.db.models.contrato_v2 import EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.session import obter_sessionmaker
from sqlalchemy import select, text, update

from tests.dfe_servicos_comum import DOCUMENTOS, IDS, Doc
from tests.idempotencia_comum import com_chave

PGTO = {
    "nPag": 1,
    "idTransacao": "BOLETO-0001",
    "tpMeioPgto": "15",
    "CNPJReceb": "11222333000181",
    "CNPJBasePSP": "00000000",
}
JUSTIFICATIVA = "erro de faturamento do periodo"

pytestmark = pytest.mark.parametrize("doc", DOCUMENTOS, ids=IDS)


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


async def _eventos(tipo: str | None = None) -> list[NfeEvento]:
    async with obter_sessionmaker()() as outra:
        consulta = select(NfeEvento).order_by(NfeEvento.tipo_evento, NfeEvento.sequencia)
        if tipo is not None:
            consulta = consulta.where(NfeEvento.tipo_evento == tipo)
        return list((await outra.scalars(consulta)).all())


async def _livre(tenant_id: str, chave: str) -> bool:
    """Outra conexão consegue a trava consultiva agora?"""
    async with obter_sessionmaker()() as outra:
        obtida = await outra.scalar(
            text("select pg_try_advisory_xact_lock(:chave)"),
            {"chave": identificador(uuid.UUID(tenant_id), chave)},
        )
        await outra.rollback()
        return bool(obtida)


async def _autorizada(cliente, tenant, transporte_falso, doc: Doc) -> str:
    doc.autorizador(transporte_falso, recepcao=doc.autoriza)
    emitida = await cliente.post(
        f"/v1/{doc.slug}/emitir", json=doc.corpo_v1(), headers=com_chave(tenant["cabecalho"])
    )
    assert emitida.json()["autorizado"] is True, emitida.text
    return emitida.json()["chave"]


def _retorno(doc: Doc, corpo: bytes, **extra) -> bytes:
    return (
        doc.comum.ret_do_evento_enviado(corpo, **extra)
        if doc.slug != "nfcom"
        else _nfcom(doc, corpo, **extra)
    )


def _nfcom(doc: Doc, corpo: bytes, **extra) -> bytes:
    from lxml import etree

    inf = etree.fromstring(corpo).find(f".//{{{doc.ns}}}infEvento")
    assert inf is not None
    return doc.comum.ret_evento(
        inf.findtext(f"{{{doc.ns}}}chNFCom"),
        tpEvento=inf.findtext(f"{{{doc.ns}}}tpEvento"),
        nSeqEvento=inf.findtext(f"{{{doc.ns}}}nSeqEvento"),
        **extra,
    )


async def _vincular(cliente, tenant, doc: Doc, chave: str, pgto: dict | None = None):
    return await cliente.post(
        f"/v1/{doc.slug}/{chave}/vincular-pagamento",
        json={"pgto": pgto or PGTO},
        headers=tenant["cabecalho"],
    )


async def test_631_consulta_na_repeticao_e_a_prova_recuperada_permite_cancelar_a_vinculacao(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    enviados: list[str] = []
    doc.autorizador(
        transporte_falso,
        enviados=enviados,
        evento=lambda corpo: _retorno(doc, corpo, cstat="631", protocolo=None),
    )
    duplicado = await _vincular(cliente, tenant, doc, chave)

    assert duplicado.status_code == 200, duplicado.text
    corpo = duplicado.json()
    assert (corpo["aceito"], corpo["duplicado"], corpo["comprovado"]) == (False, True, False)
    assert enviados == ["evento"], "o 631 da vinculação não afirma nada; a repetição consulta"
    gravado = (await _eventos("110300"))[0]
    assert gravado.cstat == "631" and gravado.protocolo_evento is None

    prova = doc.proc(gravado.xml_evento, chave, tpEvento="110300")
    alheia = prova.replace(
        gravado.xml_evento.split("<SignatureValue>")[1].split("</SignatureValue>")[0],
        "b3V0cmEgYXNzaW5hdHVyYQ==",
    )

    def consulta(eventos: str):
        return lambda corpo: doc.comum.ret_cons_sit(chave, eventos=eventos)

    doc.autorizador(transporte_falso, enviados=enviados, consulta=consulta(alheia))
    ainda = await _vincular(cliente, tenant, doc, chave)
    assert ainda.json()["comprovado"] is False, (
        "o evento de outra origem na mesma sequência não prova este"
    )

    doc.autorizador(transporte_falso, enviados=enviados, consulta=consulta(prova))
    provado = await _vincular(cliente, tenant, doc, chave)

    assert provado.json()["comprovado"] is True, provado.text
    assert enviados == ["evento", "consulta", "consulta"], "a repetição consulta, nunca reenvia"
    registrado = (await _eventos("110300"))[0]
    assert registrado.protocolo_evento == doc.comum.PROTOCOLO_EVENTO

    doc.autorizador(transporte_falso, enviados=enviados, evento=lambda corpo: _retorno(doc, corpo))
    cancelada = await cliente.post(
        f"/v1/{doc.slug}/{chave}/cancelar-vinculacao",
        json={"protocolo_vinculacao": doc.comum.PROTOCOLO_EVENTO},
        headers=tenant["cabecalho"],
    )
    assert cancelada.status_code == 200, cancelada.text
    assert cancelada.json()["comprovado"] is True


@pytest.mark.parametrize("caminho", ["reenvio", "consulta_do_631", "cancelamento_631"])
async def test_nenhuma_trava_fica_aberta_durante_a_rede(
    cliente, sessao_db, transporte_falso, doc, caminho
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    tipo = "110111" if caminho == "cancelamento_631" else "110300"
    trava = f"evento:{doc.slug}:{chave}:{tipo}"
    vistas: list[bool] = []

    async def pedir():
        if tipo == "110111":
            return await cliente.post(
                f"/v1/{doc.slug}/{chave}/cancelar",
                json={"justificativa": JUSTIFICATIVA},
                headers=tenant["cabecalho"],
            )
        return await _vincular(cliente, tenant, doc, chave)

    async def cai(*, url, corpo, timeout_s):
        raise TimeoutError("sem resposta")

    async def duplicado(*, url, corpo, timeout_s):
        if f"consSit{doc.perfil.radical}".encode() in corpo:
            return doc.comum.ret_cons_sit(chave)
        return _retorno(doc, corpo, cstat="631", protocolo=None)

    async def olha(*, url, corpo, timeout_s):
        vistas.append(await _livre(tenant["id"], trava))
        if f"consSit{doc.perfil.radical}".encode() in corpo:
            return doc.comum.ret_cons_sit(chave)
        return _retorno(doc, corpo)

    if caminho == "reenvio":
        transporte_falso["impl"] = cai
        assert (await pedir()).status_code == 504
    else:
        transporte_falso["impl"] = duplicado
        primeira = await pedir()
        assert primeira.json()["duplicado"] is True, primeira.text
    transporte_falso["impl"] = olha

    await pedir()

    assert vistas and all(vistas), f"a trava {trava} estava presa durante a rede: {vistas}"


@pytest.mark.parametrize("desfecho", ["sucesso", "rejeicao", "queda"])
@pytest.mark.parametrize("operacao", ["cancelar", "vincular", "cancelar-vinculacao"])
async def test_o_que_a_rota_devolve_esta_gravado(
    cliente, sessao_db, transporte_falso, doc, operacao, desfecho
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    tipo = {"cancelar": "110111", "vincular": "110300", "cancelar-vinculacao": "110301"}[operacao]
    corpo_pedido: dict = {"justificativa": JUSTIFICATIVA}
    if operacao != "cancelar":
        corpo_pedido = {"pgto": PGTO}
    if operacao == "cancelar-vinculacao":
        doc.autorizador(transporte_falso, evento=lambda corpo: _retorno(doc, corpo))
        assert (await _vincular(cliente, tenant, doc, chave)).json()["comprovado"] is True
        corpo_pedido = {"protocolo_vinculacao": doc.comum.PROTOCOLO_EVENTO}

    def responde(corpo: bytes) -> bytes:
        if desfecho == "queda":
            raise TimeoutError("sem resposta")
        if desfecho == "rejeicao":
            return _retorno(doc, corpo, cstat="220", protocolo=None)
        return _retorno(doc, corpo)

    doc.autorizador(transporte_falso, evento=responde)
    rota = {"vincular": "vincular-pagamento"}.get(operacao, operacao)
    resposta = await cliente.post(
        f"/v1/{doc.slug}/{chave}/{rota}", json=corpo_pedido, headers=tenant["cabecalho"]
    )

    gravado = (await _eventos(tipo))[-1]
    if desfecho == "queda":
        assert resposta.status_code == 504, resposta.text
        assert gravado.xml_evento and gravado.cstat is None, "a intenção fica gravada"
    elif desfecho == "rejeicao":
        assert resposta.json()["cstat"] == "220", resposta.text
        assert (gravado.cstat, gravado.proc_evento) == ("220", None)
    else:
        assert resposta.json()["protocolo"] == doc.comum.PROTOCOLO_EVENTO, resposta.text
        assert gravado.protocolo_evento == doc.comum.PROTOCOLO_EVENTO and gravado.proc_evento


@pytest.mark.parametrize("operacao", ["cancelar", "vincular"])
async def test_queda_depois_do_registro_a_repeticao_termina_sem_afirmar_erro(
    cliente, sessao_db, transporte_falso, doc, operacao
) -> None:
    """O autorizador registrou (135), mas a resposta não chegou: a repetição reenvia o mesmo evento, ouve 631 e
    resolve pela consulta (cancelamento) ou fica sem desfecho até a próxima repetição consultar (vinculação)."""
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    enviados: list[bytes] = []
    registrado: list[bytes] = []

    async def pedir():
        if operacao == "cancelar":
            return await cliente.post(
                f"/v1/{doc.slug}/{chave}/cancelar",
                json={"justificativa": JUSTIFICATIVA},
                headers=tenant["cabecalho"],
            )
        return await _vincular(cliente, tenant, doc, chave)

    async def sefaz(*, url, corpo, timeout_s):
        if f"consSit{doc.perfil.radical}".encode() in corpo:
            proc = doc.proc(
                (await _eventos())[-1].xml_evento,
                chave,
                tpEvento="110111" if operacao == "cancelar" else "110300",
            )
            return doc.comum.ret_cons_sit(chave, cstat="100", eventos=proc)
        enviados.append(corpo)
        if not registrado:
            registrado.append(corpo)
            raise TimeoutError("registrado no autorizador, resposta perdida")
        return _retorno(doc, corpo, cstat="631", protocolo=None)

    transporte_falso["impl"] = sefaz
    assert (await pedir()).status_code == 504

    repetido = await pedir()

    assert repetido.status_code == 200, repetido.text
    assert len(enviados) == 2 and enviados[0] == enviados[1], "reenvia o mesmo evento"
    if operacao == "vincular":
        assert repetido.json()["comprovado"] is False
        repetido = await pedir()
        assert len(enviados) == 2, "depois do 631, a repetição consulta"
    assert repetido.json()["comprovado"] is True, repetido.text


@pytest.mark.parametrize("operacao", ["cancelar", "vincular"])
async def test_estado_do_documento_vale_depois_da_trava(
    cliente, sessao_db, transporte_falso, monkeypatch, doc, operacao
) -> None:
    """Outra requisição cancela o documento enquanto esta espera a trava do evento: o estado relido vale."""
    from app.dfe_servicos import servico, vinculacao

    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    enviados: list[str] = []
    doc.autorizador(transporte_falso, enviados=enviados, evento=lambda corpo: _retorno(doc, corpo))
    modulo = servico if operacao == "cancelar" else vinculacao
    original = modulo.travar

    async def travar_e_cancelar_por_fora(db, tenant_id, nome):
        await original(db, tenant_id, nome)
        async with obter_sessionmaker()() as outra:
            await outra.execute(update(FiscalDocument).values(cancelado_em=datetime.now(UTC)))
            await outra.commit()

    monkeypatch.setattr(modulo, "travar", travar_e_cancelar_por_fora)
    if operacao == "cancelar":
        resposta = await cliente.post(
            f"/v1/{doc.slug}/{chave}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant["cabecalho"],
        )
    else:
        resposta = await _vincular(cliente, tenant, doc, chave)

    assert resposta.status_code == 409, resposta.text
    assert enviados == []


async def test_npag_de_1_a_990(cliente, sessao_db, transporte_falso, doc) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    doc.autorizador(transporte_falso, evento=lambda corpo: _retorno(doc, corpo))

    v1_991 = await _vincular(cliente, tenant, doc, chave, {**PGTO, "nPag": 991})
    v1_990 = await _vincular(cliente, tenant, doc, chave, {**PGTO, "nPag": 990})

    assert v1_991.status_code == 422, v1_991.text
    assert v1_990.status_code == 200 and v1_990.json()["comprovado"] is True, v1_990.text

    corpo = doc.pedido_v2()
    rota = f"/v2/{doc.slug}/documentos"
    await cliente.post(
        rota, json=corpo, headers={**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]}
    )
    dados = {k: str(v) for k, v in PGTO.items()}
    v2_991 = await cliente.post(
        f"{rota}/{corpo['referencia']}/eventos",
        json={
            "tipo": "vinculacao_pagamento",
            "idempotencia": "n" * 32,
            "dados": {**dados, "nPag": "991"},
        },
        headers=tenant["cabecalho"],
    )
    assert v2_991.status_code == 422 and "990" in v2_991.json()["detail"], v2_991.text


@pytest.mark.parametrize("recusa", ["cnpj", "vigencia"])
async def test_v2_recusa_antes_de_gravar_o_pedido(
    cliente, sessao_db, monkeypatch, doc, recusa
) -> None:
    from app.dfe_servicos import vinculacao

    tenant = await doc.tenant(cliente, sessao_db)
    corpo = doc.pedido_v2()
    rota = f"/v2/{doc.slug}/documentos"
    await cliente.post(
        rota, json=corpo, headers={**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]}
    )
    dados = {k: str(v) for k, v in PGTO.items()}
    if recusa == "cnpj":
        dados["CNPJReceb"] = "11222333000180"
    else:

        class Antes(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 4, 5, 12, 0, tzinfo=UTC)

        monkeypatch.setattr(vinculacao, "datetime", Antes)

    resposta = await cliente.post(
        f"{rota}/{corpo['referencia']}/eventos",
        json={"tipo": "vinculacao_pagamento", "idempotencia": "r" * 32, "dados": dados},
        headers=tenant["cabecalho"],
    )

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
    assert {"cnpj": "1001", "vigencia": "06/04/2026"}[recusa] in resposta.json()["detail"]
    async with obter_sessionmaker()() as outra:
        assert (await outra.scalars(select(EventoV2))).all() == []


@pytest.mark.parametrize(
    ("campo", "valor"),
    [
        ("tpMeioPgto", "A1"),
        ("tpMeioPgto", "1"),
        ("CNPJBasePSP", "1234567"),
        ("CNPJBasePSP", "1234567a"),
        ("idTransacao", "x"),
        ("idTransacao", "x" * 36),
        ("idTransacao", " PIX"),
        ("idTransacao", "PIX\n1"),
    ],
)
async def test_v2_recusa_pagamento_fora_do_leiaute_sem_deixar_evento(
    cliente, sessao_db, doc, campo: str, valor: str
) -> None:
    """Revisão do PR #232: o pedido ficava gravado como `situacao_incerta` e a resposta era 500, sem nada ter saído."""
    tenant = await doc.tenant(cliente, sessao_db)
    corpo = doc.pedido_v2()
    rota = f"/v2/{doc.slug}/documentos"
    await cliente.post(
        rota, json=corpo, headers={**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]}
    )
    dados = {k: str(v) for k, v in PGTO.items()} | {campo: valor}

    resposta = await cliente.post(
        f"{rota}/{corpo['referencia']}/eventos",
        json={"tipo": "vinculacao_pagamento", "idempotencia": "l" * 32, "dados": dados},
        headers=tenant["cabecalho"],
    )

    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
    assert f"dados.{campo}" in resposta.json()["detail"]
    async with obter_sessionmaker()() as outra:
        assert (await outra.scalars(select(EventoV2))).all() == []


@pytest.mark.parametrize("operacao", ["cancelar", "vincular"])
async def test_recusa_da_repeticao_sem_resposta_nao_encerra_e_nao_duplica(
    cliente, sessao_db, transporte_falso, doc, operacao
) -> None:
    """Sem resposta (registrado lá); a repetição recebe 108, que não diz se a primeira foi registrada: a linha segue
    pendente, com `desfecho_pendente`. A seguinte ouve 631 e a consulta prova a primeira; o pedido seguinte não
    registra outro evento. Antes, a 108 encerrava a linha e o pedido seguinte saía de novo (na vinculação, em outra
    sequência)."""
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    tipo = "110111" if operacao == "cancelar" else "110300"
    enviados: list[bytes] = []
    respostas = [None, "108", "631"]

    async def pedir():
        if operacao == "cancelar":
            return await cliente.post(
                f"/v1/{doc.slug}/{chave}/cancelar",
                json={"justificativa": JUSTIFICATIVA},
                headers=tenant["cabecalho"],
            )
        return await _vincular(cliente, tenant, doc, chave)

    async def sefaz(*, url, corpo, timeout_s):
        if f"consSit{doc.perfil.radical}".encode() in corpo:
            proc = doc.proc((await _eventos(tipo))[0].xml_evento, chave, tpEvento=tipo)
            return doc.comum.ret_cons_sit(chave, cstat="100", eventos=proc)
        enviados.append(corpo)
        cstat = respostas.pop(0)
        if cstat is None:
            raise TimeoutError("registrado no autorizador, resposta perdida")
        return _retorno(doc, corpo, cstat=cstat, protocolo=None)

    transporte_falso["impl"] = sefaz
    assert (await pedir()).status_code == 504
    duvida = await pedir()
    # A v1 nunca devolve a dúvida com status de sucesso: 504, como a queda (a mesma regra da NF-e e da NF3e).
    assert duvida.status_code == 504, duvida.text
    assert (duvida.json()["desfecho_pendente"], duvida.json()["cstat"]) == (True, "108")
    assert duvida.json()["pode_ter_sido_processada"] is True
    assert f"/v1/{doc.slug}/{chave}/consultar" in duvida.json()["proxima_acao"]
    [pendente] = await _eventos(tipo)
    assert pendente.cstat is None and pendente.reservado_ate is None
    for _ in range(3):
        final = await pedir()
    assert final.json()["comprovado"] is True, final.text
    assert len(enviados) == 3 and respostas == []
    assert [(e.sequencia, e.protocolo_evento is not None) for e in await _eventos(tipo)] == [
        (1, True)
    ]


@pytest.mark.parametrize("operacao", ["cancelar", "vincular"])
async def test_recusa_sem_duvida_anterior_continua_encerrando(
    cliente, sessao_db, transporte_falso, doc, operacao
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    doc.autorizador(
        transporte_falso, evento=lambda corpo: _retorno(doc, corpo, cstat="108", protocolo=None)
    )
    if operacao == "cancelar":
        recusada = await cliente.post(
            f"/v1/{doc.slug}/{chave}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant["cabecalho"],
        )
    else:
        recusada = await _vincular(cliente, tenant, doc, chave)
    assert recusada.status_code == 200, recusada.text
    assert recusada.json()["cstat"] == "108" and recusada.json()["aceito"] is False
    assert [e.cstat for e in await _eventos()] == ["108"]


async def test_circuito_aberto_devolve_o_desfecho_da_linha_recusada(
    cliente, sessao_db, transporte_falso, monkeypatch, doc
) -> None:
    """O cancelamento recusado é reaproveitado pela tentativa seguinte; com o circuito aberto nada sai, e a linha volta
    ao 108 que tinha (`foto_do_desfecho`), em vez de ficar pendente como se algo tivesse ido ao autorizador."""
    from app.core.circuit import CircuitoAberto
    from app.dfe_servicos import servico

    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    doc.autorizador(
        transporte_falso, evento=lambda corpo: _retorno(doc, corpo, cstat="108", protocolo=None)
    )

    async def cancelar():
        return await cliente.post(
            f"/v1/{doc.slug}/{chave}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant["cabecalho"],
        )

    assert (await cancelar()).json()["cstat"] == "108"
    [antes] = await _eventos()

    async def aberto(*args, **kwargs):
        raise CircuitoAberto(30)

    monkeypatch.setattr(servico, "executar", aberto)
    assert (await cancelar()).status_code == 504
    [depois] = await _eventos()
    assert (depois.cstat, depois.motivo, depois.xml_evento, depois.reservado_ate) == (
        "108",
        antes.motivo,
        antes.xml_evento,
        None,
    )


async def test_queda_na_linha_recusada_reaproveitada_fica_pendente(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    """O cancelamento recusado (108) é reaproveitado, e o reenvio cai: algo pode ter saído, então a linha fica pendente,
    e o 108 antigo não volta (só volta quando nada saiu, no circuito aberto)."""
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    doc.autorizador(
        transporte_falso, evento=lambda corpo: _retorno(doc, corpo, cstat="108", protocolo=None)
    )

    async def cancelar():
        return await cliente.post(
            f"/v1/{doc.slug}/{chave}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant["cabecalho"],
        )

    assert (await cancelar()).json()["cstat"] == "108"
    [antes] = await _eventos()

    def cai(corpo: bytes) -> bytes:
        raise TimeoutError("sem resposta")

    doc.autorizador(transporte_falso, evento=cai)
    assert (await cancelar()).status_code == 504
    [depois] = await _eventos()
    assert (depois.cstat, depois.motivo, depois.reservado_ate) == (None, None, None)
    assert antes.cstat == "108"


async def test_v1_a_consulta_solta_o_cancelamento_que_nao_chegou(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    """O cancelamento caiu e não chegou; as repetições só recebem recusa (290), que não decide nada. A saída da v1: a
    consulta que mostra a nota autorizada e sem o cancelamento, fora da janela de evento ativo, solta a tentativa, e o
    pedido seguinte sai de novo. Enquanto isso, outra justificativa recebe 409 com a ação certa. Antes, a linha ficava
    pendente para sempre."""
    from datetime import timedelta

    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)

    async def cancelar(justificativa: str = JUSTIFICATIVA):
        return await cliente.post(
            f"/v1/{doc.slug}/{chave}/cancelar",
            json={"justificativa": justificativa},
            headers=tenant["cabecalho"],
        )

    def cai(corpo: bytes) -> bytes:
        raise TimeoutError("sem resposta e não chegou")

    doc.autorizador(transporte_falso, evento=cai)
    assert (await cancelar()).status_code == 504
    doc.autorizador(
        transporte_falso,
        evento=lambda corpo: _retorno(doc, corpo, cstat="290", protocolo=None),
        consulta=lambda corpo: doc.comum.ret_cons_sit(chave),
    )
    assert (await cancelar()).json()["desfecho_pendente"] is True
    outra = await cancelar("outra justificativa para o cancelamento")
    assert outra.status_code == 409, outra.text
    assert f"/v1/{doc.slug}/{chave}/consultar" in outra.json()["proxima_acao"]
    # Dentro da janela, a consulta não solta nada: o envio pode estar a caminho.
    assert (
        await cliente.post(f"/v1/{doc.slug}/{chave}/consultar", headers=tenant["cabecalho"])
    ).status_code == 200
    assert len(await _eventos("110111")) == 1
    # Linha velha com reenvio recente: o envio de 10 minutos para cá ainda pode chegar, e a linha fica.
    await _executar_sql(update(NfeEvento).values(created_at=datetime.now(UTC) - timedelta(days=1)))
    assert (
        await cliente.post(f"/v1/{doc.slug}/{chave}/consultar", headers=tenant["cabecalho"])
    ).status_code == 200
    assert len(await _eventos("110111")) == 1
    await _executar_sql(
        update(NfeEvento).values(
            created_at=datetime.now(UTC) - timedelta(days=1),
            ultimo_envio_em=datetime.now(UTC) - timedelta(days=1),
        )
    )
    assert (
        await cliente.post(f"/v1/{doc.slug}/{chave}/consultar", headers=tenant["cabecalho"])
    ).status_code == 200
    assert await _eventos("110111") == []
    doc.autorizador(transporte_falso, evento=lambda corpo: _retorno(doc, corpo))
    cancelada = await cancelar("outra justificativa para o cancelamento")
    assert cancelada.json()["comprovado"] is True, cancelada.text


async def _executar_sql(comando) -> None:
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(comando)
        await sessao.commit()


async def test_v1_a_consulta_nao_solta_a_sequencia_listada(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    """A consulta da v1 não solta a intenção velha se a sequência dela está listada, mesmo sem a prova deste evento: não
    está ausente."""
    from datetime import timedelta

    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)

    def cai(corpo: bytes) -> bytes:
        raise TimeoutError("sem resposta")

    doc.autorizador(transporte_falso, evento=cai)
    assert (await _vincular(cliente, tenant, doc, chave)).status_code == 504
    [linha] = await _eventos("110300")
    prova = doc.proc(linha.xml_evento, chave, tpEvento="110300")
    alheia = prova.replace(
        linha.xml_evento.split("<SignatureValue>")[1].split("</SignatureValue>")[0],
        "b3V0cmEgYXNzaW5hdHVyYQ==",
    )
    await _executar_sql(
        update(NfeEvento).values(
            created_at=datetime.now(UTC) - timedelta(days=1),
            ultimo_envio_em=datetime.now(UTC) - timedelta(days=1),
        )
    )
    doc.autorizador(
        transporte_falso, consulta=lambda corpo: doc.comum.ret_cons_sit(chave, eventos=alheia)
    )
    assert (
        await cliente.post(f"/v1/{doc.slug}/{chave}/consultar", headers=tenant["cabecalho"])
    ).status_code == 200
    assert len(await _eventos("110300")) == 1


async def test_duvida_que_nasce_na_rede_segura_a_recusa(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    """No meio da rede, a reserva desta tentativa venceu e outra tentativa a tomou (e enviou o mesmo cancelamento). A
    recusa que esta recebe não decide o envio da outra: a linha segue pendente, com a reserva da outra intacta, e a
    resposta é a dúvida (`Duvida` ligada por `transmitir`)."""
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    da_outra = datetime(2100, 1, 1, tzinfo=UTC)

    async def sefaz(*, url, corpo, timeout_s):
        await _executar_sql(update(NfeEvento).values(reservado_ate=da_outra))
        return _retorno(doc, corpo, cstat="108", protocolo=None)

    transporte_falso["impl"] = sefaz
    resposta = await cliente.post(
        f"/v1/{doc.slug}/{chave}/cancelar",
        json={"justificativa": JUSTIFICATIVA},
        headers=tenant["cabecalho"],
    )
    assert resposta.status_code == 504 and resposta.json()["desfecho_pendente"] is True, (
        resposta.text
    )
    [linha] = await _eventos("110111")
    assert (linha.cstat, linha.reservado_ate) == (None, da_outra)


async def test_a_consulta_descarta_com_o_documento_travado(
    cliente, sessao_db, transporte_falso, doc, monkeypatch
) -> None:
    """O descarte da intenção ausente pela consulta da v1 acontece com o documento travado, de outra conexão: quem envia
    o evento espera. Se `servico.consultar` soltasse o documento antes (commit), o envio leria a linha que o descarte
    apaga (a sonda da fault4 deu `StaleDataError`)."""
    from datetime import timedelta

    from tests.trava_do_documento import vigiar_o_descarte

    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)

    def cai(corpo: bytes) -> bytes:
        raise TimeoutError("não chegou")

    doc.autorizador(transporte_falso, evento=cai)
    assert (await _vincular(cliente, tenant, doc, chave)).status_code == 504
    await _executar_sql(
        update(NfeEvento).values(
            created_at=datetime.now(UTC) - timedelta(days=1),
            ultimo_envio_em=datetime.now(UTC) - timedelta(days=1),
        )
    )
    vistos = vigiar_o_descarte(monkeypatch)
    doc.autorizador(transporte_falso, consulta=lambda corpo: doc.comum.ret_cons_sit(chave))
    assert (
        await cliente.post(f"/v1/{doc.slug}/{chave}/consultar", headers=tenant["cabecalho"])
    ).status_code == 200
    assert vistos == [True]
    assert await _eventos("110300") == []
