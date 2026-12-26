"""Retorno de evento que não diz de qual BP-e nem de qual evento fala não prova o evento (varredura da coordenação).

O `TRetEvento` deixa `chBPe`, `tpEvento` e `nSeqEvento` opcionais: o retorno sem eles (ou com outro valor) é válido no
XSD, com `nProt` de 15 dígitos e o mesmo `tpAmb`. Num aceite (135 ou 631), pela `/v1` e pela `/v2`: a tentativa fica
pendente (504, nada afirmado), e a consulta seguinte, que traz o `procEventoBPe` completo, fecha o evento. A rejeição
pode vir sem os campos e é gravada. Molde: `tests/test_dce_prova_evento.py` (branch claude/dce-1).
"""

from __future__ import annotations

import pytest
from app.bpe import evento
from app.core import servicos_soap
from app.db.models.contrato_v2 import EventoV2
from app.db.models.invoice import NfeEvento
from app.nfe.soap import desenvelopar
from sqlalchemy import select

from tests import bpe_comum as c
from tests import test_bpe_v2 as v2

JUSTIFICATIVA = {"justificativa": "passageiro desistiu da viagem"}
OUTRA_CHAVE = "43261211222333000181630010000000991123456780"
CASOS = [
    pytest.param({"chBPe": None}, id="sem-chBPe"),
    pytest.param({"tpEvento": None}, id="sem-tpEvento"),
    pytest.param({"nSeqEvento": None}, id="sem-nSeqEvento"),
    pytest.param({"chBPe": OUTRA_CHAVE}, id="outra-chBPe"),
    pytest.param({"tpEvento": "110115"}, id="outro-tpEvento"),
    pytest.param({"nSeqEvento": "2"}, id="outro-nSeqEvento"),
    pytest.param({"tp_amb": "1"}, id="outro-tpAmb"),
    pytest.param({"chBPe": None, "cstat": "631", "protocolo": None}, id="631-sem-chBPe"),
    pytest.param({"tpEvento": None, "cstat": "631", "protocolo": None}, id="631-sem-tpEvento"),
]


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_bpe(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


async def _autorizado(cliente, tenant, transporte_falso) -> tuple[str, str]:
    v2._autorizador(transporte_falso, lambda corpo: c.ret_bpe(c.chave_do_envio(corpo)))
    corpo = await v2.TestEventos()._autorizada(cliente, tenant, ambiente="homologacao")
    chave = (
        await cliente.get(f"/v2/bpe/documentos/{corpo['referencia']}", headers=tenant["cabecalho"])
    ).json()["chave"]
    return corpo["referencia"], chave


async def _consulta_completa(cliente, tenant, transporte_falso, sessao_db, chave: str) -> None:
    sessao_db.expire_all()
    assinado = (await sessao_db.scalars(select(NfeEvento))).one().xml_evento.encode()
    retorno = desenvelopar(c.ret_evento(chave), servicos_soap.BPE_RECEPCAO_EVENTO)
    proc = evento.montar_proc(assinado, retorno).decode().split("?>", 1)[1]
    v2._autorizador(
        transporte_falso, lambda _corpo: c.ret_cons_sit(chave, cstat="101", eventos=proc)
    )
    consulta = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])
    assert consulta.json()["cancelado"] is True, consulta.text


async def _cancelar_v1(cliente, tenant, chave: str):
    return await cliente.post(
        f"/v1/bpe/{chave}/eventos",
        json={"tipo": "cancelamento", "dados": JUSTIFICATIVA},
        headers=tenant["cabecalho"],
    )


@pytest.mark.parametrize("retorno", CASOS)
async def test_v1_retorno_sem_prova_do_evento_fica_pendente_e_a_consulta_fecha(
    cliente, tenant, transporte_falso, sessao_db, retorno: dict
) -> None:
    _, chave = await _autorizado(cliente, tenant, transporte_falso)
    v2._autorizador(transporte_falso, lambda _corpo: c.ret_evento(chave, **retorno))

    resposta = await _cancelar_v1(cliente, tenant, chave)

    assert resposta.status_code == 504, resposta.text
    registro = (await sessao_db.scalars(select(NfeEvento))).one()
    assert (registro.cstat, registro.proc_evento, registro.protocolo_evento) == (None, None, None)
    situacao = await cliente.get(f"/v1/bpe/{chave}", headers=tenant["cabecalho"])
    assert situacao.json()["cancelado"] is False

    await _consulta_completa(cliente, tenant, transporte_falso, sessao_db, chave)
    sessao_db.expire_all()
    registro = (await sessao_db.scalars(select(NfeEvento))).one()
    assert registro.protocolo_evento == c.PROTOCOLO_EVENTO and registro.proc_evento
    repetido = await _cancelar_v1(cliente, tenant, chave)
    assert repetido.json()["comprovado"] is True and repetido.json()["duplicado"] is True


@pytest.mark.parametrize("retorno", CASOS)
async def test_v2_retorno_sem_prova_do_evento_fica_incerto_e_a_consulta_fecha(
    cliente, tenant, transporte_falso, sessao_db, retorno: dict
) -> None:
    referencia, chave = await _autorizado(cliente, tenant, transporte_falso)
    v2._autorizador(transporte_falso, lambda _corpo: c.ret_evento(chave, **retorno))

    resposta = await v2.TestEventos()._evento(cliente, tenant, referencia)

    assert resposta.status_code == 504, resposta.text
    assert (await sessao_db.scalars(select(EventoV2))).one().estado == "situacao_incerta"
    estado = await cliente.get(f"/v2/bpe/documentos/{referencia}", headers=tenant["cabecalho"])
    assert estado.json()["estado"] == "cancelamento_pendente"

    await _consulta_completa(cliente, tenant, transporte_falso, sessao_db, chave)
    repetido = await v2.TestEventos()._evento(cliente, tenant, referencia)
    assert repetido.json()["estado"] == "registrado", repetido.text
    assert repetido.json()["prova_evento"]["nProt"] == c.PROTOCOLO_EVENTO
    estado = await cliente.get(f"/v2/bpe/documentos/{referencia}", headers=tenant["cabecalho"])
    assert estado.json()["estado"] == "cancelado"


async def test_rejeicao_sem_os_campos_e_gravada(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    _, chave = await _autorizado(cliente, tenant, transporte_falso)
    v2._autorizador(
        transporte_falso,
        lambda _corpo: c.ret_evento(
            chave, cstat="220", protocolo=None, chBPe=None, tpEvento=None, nSeqEvento=None
        ),
    )

    resposta = await _cancelar_v1(cliente, tenant, chave)

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["aceito"] is False and resposta.json()["cstat"] == "220"


@pytest.mark.parametrize(
    "campos",
    [{"chBPe": None}, {"tpEvento": None}, {"nSeqEvento": None}, {"chBPe": OUTRA_CHAVE}],
    ids=["sem-chBPe", "sem-tpEvento", "sem-nSeqEvento", "outra-chBPe"],
)
async def test_consulta_nao_aceita_proc_sem_os_campos(
    cliente, tenant, transporte_falso, sessao_db, campos: dict
) -> None:
    """O `procEventoBPe` da consulta também precisa dizer de qual BP-e e de qual evento fala."""
    _, chave = await _autorizado(cliente, tenant, transporte_falso)

    async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    assert (await _cancelar_v1(cliente, tenant, chave)).status_code == 504
    assinado = (await sessao_db.scalars(select(NfeEvento))).one().xml_evento.encode()
    retorno = desenvelopar(c.ret_evento(chave, **campos), servicos_soap.BPE_RECEPCAO_EVENTO)
    proc = evento.montar_proc(assinado, retorno).decode().split("?>", 1)[1]
    v2._autorizador(transporte_falso, lambda _corpo: c.ret_cons_sit(chave, eventos=proc))

    consulta = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])

    assert consulta.status_code == 200 and consulta.json()["cancelado"] is False
    sessao_db.expire_all()
    assert (await sessao_db.scalars(select(NfeEvento))).one().proc_evento is None


async def test_consulta_com_evento_de_outra_sequencia_grava_so_o_deste(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    """A consulta lista vários `procEventoBPe`: o de outra sequência é pulado, e o desta linha prova o cancelamento."""
    _, chave = await _autorizado(cliente, tenant, transporte_falso)
    v2._autorizador(transporte_falso, lambda _corpo: c.ret_evento(chave, chBPe=None))
    assert (await _cancelar_v1(cliente, tenant, chave)).status_code == 504
    sessao_db.expire_all()
    assinado = (await sessao_db.scalars(select(NfeEvento))).one().xml_evento.encode()
    retorno = desenvelopar(c.ret_evento(chave), servicos_soap.BPE_RECEPCAO_EVENTO)
    proc = evento.montar_proc(assinado, retorno).decode().split("?>", 1)[1]
    outro = proc.replace("<nSeqEvento>1</nSeqEvento>", "<nSeqEvento>2</nSeqEvento>")
    assert outro != proc
    v2._autorizador(
        transporte_falso, lambda _corpo: c.ret_cons_sit(chave, cstat="101", eventos=outro + proc)
    )

    consulta = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])

    assert consulta.json()["cancelado"] is True, consulta.text
    sessao_db.expire_all()
    (gravado,) = (await sessao_db.scalars(select(NfeEvento))).all()
    assert gravado.sequencia == 1 and gravado.proc_evento is not None
