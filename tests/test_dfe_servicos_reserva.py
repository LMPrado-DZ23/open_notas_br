"""Núcleo dos DF-e de serviços: reserva do envio do evento (`app.core.retorno_de_evento`, o mesmo módulo do CT-e e do
MDF-e) e os pontos da revisão do lote, pela rota da NFCom, da NFAg e da NFGás, com PostgreSQL real.

- duas requisições iguais ao mesmo tempo: só uma vai à rede; a outra responde `IDEMPOTENCIA_EM_ANDAMENTO`;
- processo que caiu com a tentativa reservada: a repetição espera o prazo (relógio movido, sem dormir) e então
  reenvia o MESMO evento assinado;
- falha tardia de uma tentativa vencida não solta a reserva da tentativa que a sucedeu;
- queda de rede no cancelamento pelo v2 fica `situacao_incerta` (nunca `rejeitado`) e a repetição reenvia;
- vinculação pendente não é retransmitida depois que o documento foi cancelado; a intenção fica gravada;
- 631 com chave, ambiente, tipo ou sequência de outro evento não é gravado como duplicidade deste;
- XML ilegível ou vazio na linha não derruba a consulta;
- consulta com 101: o cStat do autorizador fica gravado nos dois casos (com e sem a prova do cancelamento);
- duas consultas simultâneas com o mesmo evento do Fisco gravam uma linha e nenhuma dá 500;
- aviso `evento.registrado` do cancelamento sai com o documento já `cancelado` (contrato anterior).
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from app.core import retorno_de_evento
from app.db.models.contrato_v2 import EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.session import obter_sessionmaker
from lxml import etree
from sqlalchemy import select, update

from tests.dfe_servicos_comum import DOCUMENTOS, IDS, Doc
from tests.idempotencia_comum import com_chave

JUSTIFICATIVA = "erro de faturamento do periodo"
PGTO = {
    "nPag": 1,
    "idTransacao": "BOLETO-0001",
    "tpMeioPgto": "15",
    "CNPJReceb": "11222333000181",
    "CNPJBasePSP": "00000000",
}

pytestmark = pytest.mark.parametrize("doc", DOCUMENTOS, ids=IDS)


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


async def _linhas(tipo: str) -> list[NfeEvento]:
    async with obter_sessionmaker()() as outra:
        return list(
            (
                await outra.scalars(
                    select(NfeEvento)
                    .where(NfeEvento.tipo_evento == tipo)
                    .order_by(NfeEvento.sequencia)
                )
            ).all()
        )


async def _autorizada(cliente, tenant, transporte_falso, doc: Doc) -> str:
    doc.autorizador(transporte_falso, recepcao=doc.autoriza)
    emitida = await cliente.post(
        f"/v1/{doc.slug}/emitir", json=doc.corpo_v1(), headers=com_chave(tenant["cabecalho"])
    )
    assert emitida.json()["autorizado"] is True, emitida.text
    return emitida.json()["chave"]


def _retorno(doc: Doc, corpo: bytes, **extra) -> bytes:
    inf = etree.fromstring(corpo).find(f".//{{{doc.ns}}}infEvento")
    assert inf is not None
    return doc.comum.ret_evento(
        inf.findtext(f"{{{doc.ns}}}{doc.perfil.ch}"),
        tpEvento=inf.findtext(f"{{{doc.ns}}}tpEvento"),
        nSeqEvento=inf.findtext(f"{{{doc.ns}}}nSeqEvento"),
        **extra,
    )


def _do_envio(doc: Doc, corpo: bytes) -> bytes:
    no = etree.fromstring(corpo).find(f".//{{{doc.ns}}}{doc.perfil.evento_raiz}")
    assert no is not None
    return etree.tostring(no, method="c14n")


async def _pedir(cliente, tenant, doc: Doc, chave: str, operacao: str):
    if operacao == "cancelar":
        return await cliente.post(
            f"/v1/{doc.slug}/{chave}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant["cabecalho"],
        )
    return await cliente.post(
        f"/v1/{doc.slug}/{chave}/vincular-pagamento",
        json={"pgto": PGTO},
        headers=tenant["cabecalho"],
    )


TIPO = {"cancelar": "110111", "vincular": "110300"}


# ----------------------------------------------------------------------------------------------- reserva


@pytest.mark.parametrize("operacao", ["cancelar", "vincular"])
async def test_duas_iguais_ao_mesmo_tempo_enviam_uma_vez(
    cliente, sessao_db, transporte_falso, doc, operacao
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    enviados: list[bytes] = []
    em_voo = asyncio.Event()
    solta = asyncio.Event()

    async def segura(*, url, corpo, timeout_s):
        enviados.append(corpo)
        if not em_voo.is_set():
            # Só a primeira fica em voo; uma segunda que chegasse à rede responderia na hora (e o teste a conta).
            em_voo.set()
            await solta.wait()
        return _retorno(doc, corpo)

    transporte_falso["impl"] = segura
    primeira = asyncio.create_task(_pedir(cliente, tenant, doc, chave, operacao))
    await em_voo.wait()

    segunda = await _pedir(cliente, tenant, doc, chave, operacao)
    solta.set()
    resposta = await primeira

    assert segunda.status_code == 409, segunda.text
    assert segunda.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    assert resposta.json()["comprovado"] is True, resposta.text
    assert len(enviados) == 1, "só a primeira foi à rede"
    linha = (await _linhas(TIPO[operacao]))[0]
    assert linha.reservado_ate is None and linha.proc_evento


@pytest.mark.parametrize("operacao", ["cancelar", "vincular"])
async def test_processo_que_caiu_libera_depois_do_prazo_e_reenvia_o_mesmo_evento(
    cliente, sessao_db, transporte_falso, monkeypatch, doc, operacao
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    enviados: list[bytes] = []

    def cai(corpo: bytes) -> bytes:
        enviados.append(_do_envio(doc, corpo))
        raise TimeoutError("sem resposta")

    doc.autorizador(transporte_falso, evento=cai)
    assert (await _pedir(cliente, tenant, doc, chave, operacao)).status_code == 504
    # O processo "morre" com a tentativa reservada: a linha pendente fica com a reserva vigente.
    vigente = retorno_de_evento.agora() + retorno_de_evento.RESERVA_DO_EVENTO
    await sessao_db.execute(update(NfeEvento).values(reservado_ate=vigente))
    await sessao_db.commit()

    def registra(corpo: bytes) -> bytes:
        enviados.append(_do_envio(doc, corpo))
        return _retorno(doc, corpo)

    doc.autorizador(transporte_falso, evento=registra)
    em_andamento = await _pedir(cliente, tenant, doc, chave, operacao)
    assert em_andamento.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO", em_andamento.text
    assert len(enviados) == 1

    adiante = retorno_de_evento.agora() + retorno_de_evento.RESERVA_DO_EVENTO + timedelta(seconds=1)
    monkeypatch.setattr(retorno_de_evento, "agora", lambda: adiante)
    repetida = await _pedir(cliente, tenant, doc, chave, operacao)

    assert repetida.json()["comprovado"] is True, repetida.text
    assert len(enviados) == 2 and enviados[0] == enviados[1], "o MESMO evento assinado"


@pytest.mark.parametrize("operacao", ["cancelar", "vincular"])
async def test_falha_tardia_nao_solta_a_reserva_de_outra_tentativa(
    cliente, sessao_db, transporte_falso, monkeypatch, doc, operacao
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    relogio = [retorno_de_evento.agora()]
    monkeypatch.setattr(retorno_de_evento, "agora", lambda: relogio[0])
    segunda_em_voo = asyncio.Event()
    solta_segunda = asyncio.Event()
    vistas: list[object] = []
    chamadas = {"n": 0}

    async def sefaz(*, url, corpo, timeout_s):
        chamadas["n"] += 1
        if chamadas["n"] == 1:
            # A primeira tentativa demora além do prazo; a segunda reserva e vai à rede; só então a primeira falha.
            relogio[0] += retorno_de_evento.RESERVA_DO_EVENTO + timedelta(seconds=1)
            segunda.append(asyncio.create_task(_pedir(cliente, tenant, doc, chave, operacao)))
            await segunda_em_voo.wait()
            raise TimeoutError("resposta perdida")
        if not segunda_em_voo.is_set():
            segunda_em_voo.set()
            await solta_segunda.wait()
        return _retorno(doc, corpo)

    segunda: list[asyncio.Task] = []
    transporte_falso["impl"] = sefaz
    primeira = await _pedir(cliente, tenant, doc, chave, operacao)
    vistas.append((await _linhas(TIPO[operacao]))[0].reservado_ate)
    solta_segunda.set()
    resultado = await segunda[0]

    assert primeira.status_code == 504, primeira.text
    assert vistas[0] is not None, "a falha tardia soltou a reserva da tentativa em voo"
    assert resultado.json()["comprovado"] is True, resultado.text
    assert chamadas["n"] == 2


# ------------------------------------------------------------------------------------- C: queda no v2


async def test_v2_queda_no_cancelamento_fica_incerta_e_a_repeticao_reenvia(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    doc.autorizador(transporte_falso, recepcao=doc.autoriza)
    corpo = doc.pedido_v2(ambiente="homologacao")
    rota = f"/v2/{doc.slug}/documentos"
    emitido = await cliente.post(
        rota, json=corpo, headers={**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]}
    )
    assert emitido.json()["estado"] == "autorizado", emitido.text
    ref = f"{rota}/{corpo['referencia']}"
    pedido = {
        "tipo": "cancelamento",
        "idempotencia": "q" * 32,
        "dados": {"justificativa": JUSTIFICATIVA},
    }
    enviados: list[bytes] = []

    def cai(corpo: bytes) -> bytes:
        enviados.append(_do_envio(doc, corpo))
        raise TimeoutError("sem resposta")

    doc.autorizador(transporte_falso, evento=cai)
    queda = await cliente.post(f"{ref}/eventos", json=pedido, headers=tenant["cabecalho"])
    linha_do_tempo = await cliente.get(f"{ref}/eventos", headers=tenant["cabecalho"])

    assert queda.status_code == 504, queda.text
    assert [e["estado"] for e in linha_do_tempo.json()] == ["situacao_incerta"]

    def registra(corpo: bytes) -> bytes:
        enviados.append(_do_envio(doc, corpo))
        return _retorno(doc, corpo)

    doc.autorizador(transporte_falso, evento=registra)
    repetido = await cliente.post(f"{ref}/eventos", json=pedido, headers=tenant["cabecalho"])

    assert repetido.json()["estado"] == "registrado", repetido.text
    assert len(enviados) == 2 and enviados[0] == enviados[1]


# ---------------------------------------------------------------------- D: vinculação e nota cancelada


async def test_vinculacao_pendente_nao_e_reenviada_depois_do_cancelamento(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    from datetime import UTC, datetime

    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    enviados: list[str] = []

    def cai(corpo: bytes) -> bytes:
        enviados.append("evento")
        raise TimeoutError("sem resposta")

    doc.autorizador(transporte_falso, evento=cai)
    assert (await _pedir(cliente, tenant, doc, chave, "vincular")).status_code == 504
    await sessao_db.execute(update(FiscalDocument).values(cancelado_em=datetime.now(UTC)))
    await sessao_db.commit()

    repetida = await _pedir(cliente, tenant, doc, chave, "vincular")

    assert repetida.status_code == 409 and "L04" in repetida.json()["detail"], repetida.text
    assert enviados == ["evento"], "a intenção pendente não vai de novo à rede"
    intencao = (await _linhas("110300"))[0]
    assert intencao.xml_evento and intencao.cstat is None, "a intenção fica gravada (rastro)"


# ----------------------------------------------------------------------- G: 631 de outro evento


VARIACOES_631 = {
    "outra-chave": {"chave": "43261211222333000181620010000000021012345672"},
    "outro-ambiente": {"tp_amb": "1"},
    "outro-tipo": {"tpEvento": "110300"},
    "outra-sequencia": {"nSeqEvento": "2"},
}


@pytest.mark.parametrize("variacao", list(VARIACOES_631), ids=list(VARIACOES_631))
async def test_631_de_outro_evento_nao_e_gravado_como_duplicidade_deste(
    cliente, sessao_db, transporte_falso, doc, variacao
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    campos = dict(VARIACOES_631[variacao])
    alvo = campos.pop("chave", chave)
    doc.autorizador(
        transporte_falso,
        evento=lambda corpo: doc.comum.ret_evento(alvo, cstat="631", protocolo=None, **campos),
    )

    resposta = await _pedir(cliente, tenant, doc, chave, "cancelar")

    assert resposta.status_code == 504, resposta.text
    linha = (await _linhas("110111"))[0]
    assert linha.cstat is None and linha.reservado_ate is None


# -------------------------------------------------------------------- E: XML ilegível na consulta


@pytest.mark.parametrize("xml", ["", "isto não é XML"], ids=["vazio", "ilegivel"])
async def test_xml_de_evento_ilegivel_nao_derruba_a_consulta(
    cliente, sessao_db, transporte_falso, doc, xml
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    documento = (await sessao_db.scalars(select(FiscalDocument))).one()
    sessao_db.add(
        NfeEvento(
            tenant_id=documento.tenant_id,
            fiscal_document_id=documento.id,
            tipo_evento="110300",
            sequencia=1,
            xml_evento=xml,
        )
    )
    await sessao_db.commit()
    doc.autorizador(transporte_falso, consulta=lambda corpo: doc.comum.ret_cons_sit(chave))

    resposta = await cliente.post(f"/v1/{doc.slug}/{chave}/consultar", headers=tenant["cabecalho"])

    assert resposta.status_code == 200, resposta.text
    # O evento ilegível não é prova de nada: a situação segue a do protocolo gravado e a consulta (100, autorizada).
    corpo = resposta.json()
    assert corpo["cstat"] == "100"
    assert (corpo["autorizado"], corpo["cancelado"], corpo["situacao_incerta"]) == (
        True,
        False,
        False,
    )
    await sessao_db.refresh(documento)
    assert documento.cancelado_em is None and documento.xml_autorizado


# ------------------------------------------------------------------------ F: 101 gravado nos dois


@pytest.mark.parametrize("com_prova", [True, False], ids=["com-prova", "sem-prova"])
async def test_101_da_consulta_fica_gravado_com_e_sem_a_prova(
    cliente, sessao_db, transporte_falso, doc, com_prova
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    doc.autorizador(
        transporte_falso,
        evento=lambda corpo: doc.comum.ret_evento(chave, cstat="631", protocolo=None),
        consulta=lambda corpo: doc.comum.ret_cons_sit(chave),
    )
    await _pedir(cliente, tenant, doc, chave, "cancelar")
    assinado = (await _linhas("110111"))[0].xml_evento
    eventos = doc.proc(assinado, chave) if com_prova else ""
    doc.autorizador(
        transporte_falso,
        consulta=lambda corpo: doc.comum.ret_cons_sit(chave, cstat="101", eventos=eventos),
    )

    corpo = (
        await cliente.post(f"/v1/{doc.slug}/{chave}/consultar", headers=tenant["cabecalho"])
    ).json()

    async with obter_sessionmaker()() as outra:
        gravado = (await outra.scalars(select(FiscalDocument))).one()
    assert gravado.codigo_status == "101"
    assert (corpo["cancelado"], corpo["situacao_incerta"]) == (com_prova, not com_prova)
    assert corpo["cstat"] == "100", "o cstat da resposta é o da prova da autorização"


# ----------------------------------------------------------- H: Fisco em duas consultas simultâneas


async def test_duas_consultas_simultaneas_gravam_o_evento_do_fisco_uma_vez(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)
    proc = doc.proc_do_fisco(tenant["cert_der"], chave, "240170")
    chegaram = {"n": 0}
    as_duas = asyncio.Event()

    async def consulta(*, url, corpo, timeout_s):
        chegaram["n"] += 1
        if chegaram["n"] == 2:
            as_duas.set()
        await as_duas.wait()
        return doc.comum.ret_cons_sit(chave, eventos=proc)

    transporte_falso["impl"] = consulta
    rota = f"/v1/{doc.slug}/{chave}/consultar"
    respostas = await asyncio.gather(
        cliente.post(rota, headers=tenant["cabecalho"]),
        cliente.post(rota, headers=tenant["cabecalho"]),
    )

    assert [r.status_code for r in respostas] == [200, 200], [r.text for r in respostas]
    assert [e.tipo_evento for e in await _linhas("240170")] == ["240170"]


# ----------------------------------------------------------------- K: aviso do evento.registrado


async def test_aviso_de_evento_registrado_sai_com_o_documento_cancelado(
    cliente, sessao_db, transporte_falso, monkeypatch, doc
) -> None:
    from app.api.v2 import documentos
    from app.dfe_servicos import v2

    tenant = await doc.tenant(cliente, sessao_db)
    doc.autorizador(transporte_falso, recepcao=doc.autoriza)
    corpo = doc.pedido_v2(ambiente="homologacao")
    rota = f"/v2/{doc.slug}/documentos"
    await cliente.post(
        rota, json=corpo, headers={**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]}
    )
    avisos: list[tuple[str, str]] = []
    original = v2.avisar

    async def anota(db, tenant_, registro, **extra):
        avisos.append((str(extra.get("tipo_evento", "documento.estado_alterado")), registro.estado))
        await original(db, tenant_, registro, **extra)

    for modulo in (documentos, v2):
        monkeypatch.setattr(modulo, "avisar", anota)
    doc.autorizador(transporte_falso, evento=lambda corpo: _retorno(doc, corpo))

    resposta = await cliente.post(
        f"{rota}/{corpo['referencia']}/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": "k" * 32,
            "dados": {"justificativa": JUSTIFICATIVA},
        },
        headers=tenant["cabecalho"],
    )

    assert resposta.json()["estado"] == "registrado", resposta.text
    assert avisos == [
        ("evento.registrado", "cancelado"),
        ("documento.estado_alterado", "cancelado"),
    ]
    async with obter_sessionmaker()() as outra:
        assert (await outra.scalars(select(EventoV2.estado))).all() == ["registrado"]


# --------------------------------------------------------------- B: reconsulta e estado de outra requisição


@pytest.mark.parametrize("quem", ["v1", "v2"])
async def test_v2_reconsulta_nao_troca_o_cancelado_gravado_por_outra_requisicao(
    cliente, sessao_db, transporte_falso, doc, quem
) -> None:
    """A trava cai durante a rede da reconsulta: o cancelamento da v1 (só o documento) ou da v2 (documento e
    registro) gravado nessa janela vale, porque o estado sai do documento relido com trava."""
    from datetime import UTC, datetime

    from app.db.models.contrato_v2 import DocumentoV2

    tenant = await doc.tenant(cliente, sessao_db)
    doc.autorizador(transporte_falso, recepcao=doc.autoriza)
    corpo = doc.pedido_v2(ambiente="homologacao")
    rota = f"/v2/{doc.slug}/documentos"
    emitido = await cliente.post(
        rota, json=corpo, headers={**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]}
    )
    chave = emitido.json()["chave"]

    async def consulta(*, url, corpo, timeout_s):
        # Enquanto esta reconsulta está na rede, outra requisição cancela o documento (documento e registro).
        async with obter_sessionmaker()() as outra:
            await outra.execute(update(FiscalDocument).values(cancelado_em=datetime.now(UTC)))
            if quem == "v2":
                await outra.execute(update(DocumentoV2).values(estado="cancelado"))
            await outra.commit()
        return doc.comum.ret_cons_sit(chave)

    transporte_falso["impl"] = consulta
    resposta = await cliente.post(
        f"{rota}/{corpo['referencia']}/reconsultar", headers=tenant["cabecalho"]
    )

    assert resposta.json()["estado"] == "cancelado", resposta.text


def test_descricao_de_evento_do_fisco_fora_da_relacao_nao_quebra(doc) -> None:
    assert doc.perfil.descricao_fisco("240140").startswith("Autorizada")
    assert doc.perfil.descricao_fisco("249999") == "evento do Fisco 249999"


async def test_desfecho_sem_prova_de_outra_requisicao_durante_a_rede_vale_e_esta_responde_em_andamento(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    """Outra tentativa gravou a rejeição enquanto esta estava na rede e esta ouviu o 631: nenhuma das duas tem
    prova, a gravada vale e esta responde `IDEMPOTENCIA_EM_ANDAMENTO`, sem sobrescrever."""
    tenant = await doc.tenant(cliente, sessao_db)
    chave = await _autorizada(cliente, tenant, transporte_falso, doc)

    async def outra_rejeita(*, url, corpo, timeout_s):
        async with obter_sessionmaker()() as outra:
            await outra.execute(update(NfeEvento).values(cstat="220", motivo="Rejeicao da outra"))
            await outra.commit()
        return _retorno(doc, corpo, cstat="631", protocolo=None)

    transporte_falso["impl"] = outra_rejeita
    resposta = await _pedir(cliente, tenant, doc, chave, "cancelar")

    assert resposta.status_code == 409, resposta.text
    assert resposta.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    linha = (await _linhas("110111"))[0]
    assert (linha.cstat, linha.motivo) == ("220", "Rejeicao da outra")
