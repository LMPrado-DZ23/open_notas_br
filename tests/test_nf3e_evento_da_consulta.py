"""Evento que a consulta da NF3e lista só vale com a prova da resposta direta: pedido e retorno do mesmo evento, desta
chave e deste ambiente, registrado e com protocolo. O que não prova não é gravado nem muda a nota, a consulta segue com o
resto, e fica um rastro sem chave nem CNPJ. PostgreSQL real e autorizador dublê.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from app.db.models.contrato_v2 import EventoV2
from app.db.session import obter_sessionmaker
from app.nf3e import evento as evento_nf3e
from app.nfe.transporte import ErroTransporte
from lxml import etree
from sqlalchemy import update

from tests import test_nf3e_contrato_v2 as v2
from tests.contrato_v2_comum import envelhecer_envios
from tests.nf3e_comum import ret_cons_sit
from tests.test_nf3e_rotas_v1 import (
    JUSTIFICATIVA,
    _autorizada,
    _circuitos_limpos,
    _endpoints,
    _eventos,
    _outra,
    _proc_evento,
    autorizador,
    emissor,
)
from tests.test_nf3e_vinculacao import PAGAMENTO

__all__ = ["_circuitos_limpos", "_endpoints", "autorizador", "emissor"]

RASTRO = "nf3e_evento_da_consulta_sem_prova"


def _no_pedido(proc: str, de: str, para: str) -> str:
    pedido, marca, retorno = proc.partition("<retEventoNF3e")
    assert de in pedido, de
    return pedido.replace(de, para) + marca + retorno


def _no_retorno(proc: str, de: str, para: str) -> str:
    pedido, marca, retorno = proc.partition("<retEventoNF3e")
    assert de in retorno, de
    return pedido + marca + retorno.replace(de, para)


def _nos_dois(proc: str, de: str, para: str) -> str:
    return _no_retorno(_no_pedido(proc, de, para), de, para)


#: caso → (campo que o rastro aponta, adulteração do `procEventoNF3e` que a consulta devolve).
SEM_PROVA = {
    "outra chave nos dois": (
        "chNF3e",
        lambda p, c: _nos_dois(p, f"<chNF3e>{c}<", f"<chNF3e>{_outra(c)}<"),
    ),
    "outro ambiente nos dois": ("tpAmb", lambda p, _c: _nos_dois(p, "<tpAmb>2<", "<tpAmb>1<")),
    "retorno de outra chave": (
        "chNF3e",
        lambda p, c: _no_retorno(p, f"<chNF3e>{c}<", f"<chNF3e>{_outra(c)}<"),
    ),
    "retorno sem chave": ("chNF3e", lambda p, c: _no_retorno(p, f"<chNF3e>{c}</chNF3e>", "")),
    "retorno de outro ambiente": (
        "tpAmb",
        lambda p, _c: _no_retorno(p, "<tpAmb>2<", "<tpAmb>1<"),
    ),
    "retorno de outro tipo": (
        "tpEvento",
        lambda p, _c: _no_retorno(p, "<tpEvento>110111<", "<tpEvento>110300<"),
    ),
    "retorno de outra sequência": (
        "nSeqEvento",
        lambda p, _c: _no_retorno(p, "<nSeqEvento>1<", "<nSeqEvento>2<"),
    ),
    "retorno sem protocolo": (
        "nProt",
        lambda p, _c: _no_retorno(p, "<nProt>1432600000000099</nProt>", ""),
    ),
    "retorno de rejeição": ("cStat", lambda p, _c: _no_retorno(p, "<cStat>135<", "<cStat>218<")),
    "fora do leiaute": ("leiaute", lambda p, _c: _no_retorno(p, "<cStat>135<", "<cStat>x<")),
}


async def _cancelar(cliente, emissor, chave):
    return await cliente.post(
        f"/v1/nf3e/{chave}/cancelar",
        json={"justificativa": JUSTIFICATIVA},
        headers=emissor["cabecalho"],
    )


async def _com_cancelamento_incerto(cliente, emissor, autorizador) -> tuple[str, str]:
    """Nota autorizada com o cancelamento sem resposta: devolve a chave e o `procEventoNF3e` que o provaria."""
    chave = await _autorizada(cliente, emissor)
    autorizador.respostas["evento"] = ErroTransporte("queda")
    assert (await _cancelar(cliente, emissor, chave)).status_code == 504
    (intencao,) = await _eventos()
    return chave, _proc_evento(intencao.xml_evento, chave)


class TestV1:
    @pytest.mark.parametrize("caso", SEM_PROVA)
    async def test_evento_sem_prova_nao_cancela_e_deixa_rastro(
        self, cliente, emissor, autorizador, caplog, caso
    ) -> None:
        campo, adulterar = SEM_PROVA[caso]
        chave, proc = await _com_cancelamento_incerto(cliente, emissor, autorizador)
        falso = adulterar(proc, chave)
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, eventos=falso)
        caplog.set_level(logging.WARNING)

        resposta = await cliente.post(f"/v1/nf3e/{chave}/consultar", headers=emissor["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert (corpo["situacao"], corpo["cancelado_em"]) == ("autorizado", None)
        (gravado,) = await _eventos()
        assert (gravado.cstat, gravado.proc_evento, gravado.protocolo_evento) == (None, None, None)
        (rastro,) = [r for r in caplog.records if r.message == RASTRO]
        assert rastro.campo == campo
        texto = str(vars(rastro))
        assert chave not in texto and _outra(chave) not in texto and chave[6:20] not in texto

    async def test_evento_do_fisco_e_ignorado_sem_rastro(
        self, cliente, emissor, autorizador, caplog
    ) -> None:
        """240150 (autorizado ajuste, Visão Geral) é do Fisco: não é do emitente, nem suspeito."""
        chave, proc = await _com_cancelamento_incerto(cliente, emissor, autorizador)
        do_fisco = _nos_dois(proc, "<tpEvento>110111<", "<tpEvento>240150<")
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, eventos=do_fisco)
        resposta = await cliente.post(f"/v1/nf3e/{chave}/consultar", headers=emissor["cabecalho"])
        assert resposta.json()["situacao"] == "autorizado"
        assert [(e.tipo_evento, e.cstat) for e in await _eventos()] == [("110111", None)]
        assert RASTRO not in {r.message for r in caplog.records}

    async def test_cancelada_segundo_a_consulta_mas_com_evento_alheio_fica_incerta(
        self, cliente, emissor, autorizador
    ) -> None:
        chave, proc = await _com_cancelamento_incerto(cliente, emissor, autorizador)
        alheio = SEM_PROVA["outra chave nos dois"][1](proc, chave)
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, "101", eventos=alheio)
        resposta = await cliente.post(f"/v1/nf3e/{chave}/consultar", headers=emissor["cabecalho"])
        assert resposta.json()["situacao"] == "sem_confirmacao"
        assert resposta.json()["cancelado_em"] is None

    @pytest.mark.parametrize("ruim", ["outra chave nos dois", "fora do leiaute"])
    async def test_a_consulta_segue_com_o_evento_que_prova(
        self, cliente, emissor, autorizador, ruim
    ) -> None:
        chave, proc = await _com_cancelamento_incerto(cliente, emissor, autorizador)
        falso = SEM_PROVA[ruim][1](proc, chave)
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, "101", eventos=falso + proc)
        resposta = await cliente.post(f"/v1/nf3e/{chave}/consultar", headers=emissor["cabecalho"])
        assert resposta.json()["situacao"] == "cancelado", resposta.text
        (gravado,) = await _eventos()
        assert (gravado.cstat, gravado.protocolo_evento) == ("135", "1432600000000099")


class TestV2:
    @pytest.mark.parametrize(
        "caso", ["outra chave nos dois", "retorno sem protocolo", "fora do leiaute"]
    )
    async def test_listado_sem_prova_continua_incerto_e_nao_libera_o_reenvio(
        self, cliente, tenant_pronto, autorizador, caso
    ) -> None:
        """Passada a janela da transmissão, só a ausência do evento na consulta prova que ele não foi registrado."""
        cabecalho = tenant_pronto["cabecalho"]
        corpo = await v2._autorizada(cliente, tenant_pronto)
        autorizador.respostas["evento"] = ErroTransporte("queda")
        evento = v2._evento()
        rota = f"/v2/nf3e/documentos/{corpo['referencia']}"
        assert (
            await cliente.post(f"{rota}/eventos", json=evento, headers=cabecalho)
        ).status_code == 504
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(
                update(EventoV2).values(created_at=datetime.now(UTC) - timedelta(hours=1))
            )
            await envelhecer_envios(sessao)
            await sessao.commit()
        (intencao,) = await _eventos()
        chave = intencao.xml_evento.split("<chNF3e>")[1][:44]
        falso = SEM_PROVA[caso][1](_proc_evento(intencao.xml_evento, chave), chave)
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, eventos=falso)
        reconsultar = f"{rota}/eventos/{evento['idempotencia']}/reconsultar"
        incerto = await cliente.post(reconsultar, headers=cabecalho)
        assert incerto.json()["estado"] == "situacao_incerta", incerto.text
        documento = (await cliente.get(rota, headers=cabecalho)).json()
        assert documento["estado"] == "cancelamento_pendente"

        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c)
        ausente = await cliente.post(reconsultar, headers=cabecalho)
        assert ausente.json()["estado"] == "nao_registrado"

    async def test_vinculacao_do_pagamento_passa_pela_mesma_conferencia(
        self, cliente, tenant_pronto, autorizador
    ) -> None:
        cabecalho = tenant_pronto["cabecalho"]
        corpo = await v2._autorizada(cliente, tenant_pronto)
        autorizador.respostas["evento"] = ErroTransporte("queda")
        pedido = {
            "tipo": "vinculacao_pagamento",
            "idempotencia": uuid4().hex,
            "dados": PAGAMENTO,
        }
        rota = f"/v2/nf3e/documentos/{corpo['referencia']}/eventos"
        assert (await cliente.post(rota, json=pedido, headers=cabecalho)).status_code == 504
        (intencao,) = await _eventos()
        chave = intencao.xml_evento.split("<chNF3e>")[1][:44]
        proc = _proc_evento(intencao.xml_evento, chave).replace(
            "<tpEvento>110111<", "<tpEvento>110300<"
        )
        reconsultar = f"{rota}/{pedido['idempotencia']}/reconsultar"
        for eventos, estado in (
            (_no_retorno(proc, "<nSeqEvento>1<", "<nSeqEvento>2<"), "situacao_incerta"),
            (proc, "registrado"),
        ):
            autorizador.respostas["consulta"] = lambda c, e=eventos: ret_cons_sit(c, eventos=e)
            resposta = await cliente.post(reconsultar, headers=cabecalho)
            assert resposta.json()["estado"] == estado, resposta.text


@pytest.mark.parametrize("trocar_pedido", [False, True], ids=["retorno", "os dois"])
def test_mensagem_da_recusa_nao_leva_chave_nem_cnpj(trocar_pedido: bool) -> None:
    """Na resposta direta o texto chega ao cliente: a chave de outra nota embute o CNPJ de outro emitente."""
    ns, da_nota, alheia = "http://www.portalfiscal.inf.br/nf3e", "1" * 44, "2" * 44

    def lado(tag: str, chave: str) -> etree._Element:
        campos = f"<tpAmb>2</tpAmb><chNF3e>{chave}</chNF3e>"
        return etree.fromstring(f'<{tag} xmlns="{ns}"><infEvento>{campos}</infEvento></{tag}>')

    pedido = lado("eventoNF3e", alheia if trocar_pedido else da_nota)
    with pytest.raises(evento_nf3e.EventoSemProva) as recusa:
        evento_nf3e.conferir_prova(pedido, lado("retEventoNF3e", alheia), chave=da_nota, tp_amb="2")

    assert recusa.value.campo == "chNF3e"
    assert alheia not in str(recusa.value) and da_nota not in str(recusa.value)
