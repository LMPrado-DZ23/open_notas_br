"""Retorno de evento que não diz de qual DC-e nem de qual evento fala não prova o cancelamento (contraprova do Codex).

O `TRetEvento` deixa `chDCe`, `tpEvento` e `nSeqEvento` opcionais: o retorno sem eles (ou com outro valor) é válido no
XSD, com `nProt` de 16 dígitos e o mesmo `tpAmb`. A duplicidade (573), que não é aceite nem falha do retorno, está em
`test_dce_regras_comuns.py`. Pela `/v1` e pela `/v2`: a tentativa fica pendente (504, nada de
cancelamento afirmado), e a consulta seguinte, que traz o `procEventoDCe` completo, fecha o cancelamento.
"""

from __future__ import annotations

import pytest
from app.db.models.contrato_v2 import EventoV2
from app.db.models.invoice import NfeEvento
from sqlalchemy import select

from tests import dce_comum as c
from tests import test_dce_v2 as v2

JUSTIFICATIVA = {"justificativa": "desistencia do envio pelo remetente"}
OUTRA_CHAVE = "41261211222333000181990010000000991101234569"
CASOS = [
    pytest.param({"chDCe": None}, id="sem-chDCe"),
    pytest.param({"tpEvento": None}, id="sem-tpEvento"),
    pytest.param({"nSeqEvento": None}, id="sem-nSeqEvento"),
    pytest.param({"chDCe": OUTRA_CHAVE}, id="outra-chDCe"),
    pytest.param({"tpEvento": "110112"}, id="outro-tpEvento"),
    pytest.param({"nSeqEvento": "2"}, id="outro-nSeqEvento"),
    pytest.param({"tp_amb": "1"}, id="outro-tpAmb"),
]


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    return await c.tenant_dce(cliente, sessao_db)


async def _autorizada(cliente, tenant, transporte_falso) -> tuple[str, str]:
    v2._autorizador(transporte_falso, lambda corpo: c.ret_dce(c.chave_do_envio(corpo)))
    corpo = await v2.TestEventos()._autorizada(cliente, tenant, ambiente="homologacao")
    chave = (
        await cliente.get(f"/v2/dce/documentos/{corpo['referencia']}", headers=tenant["cabecalho"])
    ).json()["chave"]
    return corpo["referencia"], chave


async def _consulta_completa(cliente, tenant, transporte_falso, sessao_db, chave: str) -> None:
    sessao_db.expire_all()
    xml_evento = (await sessao_db.scalars(select(NfeEvento))).one().xml_evento
    proc = c.proc_evento(xml_evento, chave)
    v2._autorizador(
        transporte_falso, lambda _corpo: c.ret_cons_sit(chave, cstat="101", eventos=proc)
    )
    consulta = await cliente.post(f"/v1/dce/{chave}/consultar", headers=tenant["cabecalho"])
    assert consulta.json()["cancelado"] is True, consulta.text


@pytest.mark.parametrize("retorno", CASOS)
async def test_v1_retorno_sem_prova_do_evento_fica_pendente_e_a_consulta_fecha(
    cliente, tenant, transporte_falso, sessao_db, retorno: dict
) -> None:
    _, chave = await _autorizada(cliente, tenant, transporte_falso)
    v2._autorizador(transporte_falso, lambda _corpo: c.ret_evento(chave, **retorno))

    resposta = await cliente.post(
        f"/v1/dce/{chave}/cancelar", json=JUSTIFICATIVA, headers=tenant["cabecalho"]
    )

    assert resposta.status_code == 504, resposta.text
    assert "cancel" not in resposta.json().get("estado", "")
    registro = (await sessao_db.scalars(select(NfeEvento))).one()
    assert (registro.cstat, registro.proc_evento, registro.protocolo_evento) == (None, None, None)
    situacao = await cliente.get(f"/v1/dce/{chave}", headers=tenant["cabecalho"])
    assert situacao.json()["cancelado"] is False

    await _consulta_completa(cliente, tenant, transporte_falso, sessao_db, chave)
    sessao_db.expire_all()
    registro = (await sessao_db.scalars(select(NfeEvento))).one()
    assert registro.protocolo_evento == c.PROTOCOLO_EVENTO and registro.proc_evento
    repetido = await cliente.post(
        f"/v1/dce/{chave}/cancelar", json=JUSTIFICATIVA, headers=tenant["cabecalho"]
    )
    assert repetido.json()["comprovado"] is True and repetido.json()["duplicado"] is True


@pytest.mark.parametrize("retorno", CASOS)
async def test_v2_retorno_sem_prova_do_evento_fica_incerto_e_a_consulta_fecha(
    cliente, tenant, transporte_falso, sessao_db, retorno: dict
) -> None:
    referencia, chave = await _autorizada(cliente, tenant, transporte_falso)
    v2._autorizador(transporte_falso, lambda _corpo: c.ret_evento(chave, **retorno))

    resposta = await v2.TestEventos()._evento(cliente, tenant, referencia)

    assert resposta.status_code == 504, resposta.text
    assert (await sessao_db.scalars(select(EventoV2))).one().estado == "situacao_incerta"
    estado = await cliente.get(f"/v2/dce/documentos/{referencia}", headers=tenant["cabecalho"])
    assert estado.json()["estado"] == "cancelamento_pendente"

    await _consulta_completa(cliente, tenant, transporte_falso, sessao_db, chave)
    repetido = await v2.TestEventos()._evento(cliente, tenant, referencia)
    assert repetido.json()["estado"] == "registrado", repetido.text
    assert repetido.json()["prova_evento"]["nProt"] == c.PROTOCOLO_EVENTO
    estado = await cliente.get(f"/v2/dce/documentos/{referencia}", headers=tenant["cabecalho"])
    assert estado.json()["estado"] == "cancelado"
