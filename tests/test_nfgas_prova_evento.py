"""Retorno de evento que não diz de qual NFGas nem de qual evento fala não prova nada (núcleo `dfe_servicos`).

O `TRetEvento` deixa `chNFGas`, `tpEvento` e `nSeqEvento` opcionais (0-1): o retorno sem eles, ou com outro valor, é
válido no XSD. Num **aceite** (135, 134, 136 ou 631) isso não vale como prova: a tentativa fica pendente (504), nada
de cancelamento ou vinculação é afirmado, e a consulta seguinte, que traz o `procEventoNFGas` completo, fecha. A
rejeição pode vir sem os campos: não prova nada e é gravada como rejeição.
"""

from __future__ import annotations

import pytest
from app.db.models.contrato_v2 import EventoV2
from app.db.models.invoice import NfeEvento
from lxml import etree
from sqlalchemy import select

from tests import nfgas_comum as c
from tests import test_nfgas_v2 as v2
from tests.test_nfgas_rotas_v1 import _autorizada, _autorizador
from tests.test_nfgas_vinculacao import PGTO

JUSTIFICATIVA = {"justificativa": "Fatura emitida em duplicidade"}
OUTRA_CHAVE = "43261211222333000181760010000000991101234569"
CASOS = [
    pytest.param({"chNFGas": None}, id="sem-chNFGas"),
    pytest.param({"tpEvento": None}, id="sem-tpEvento"),
    pytest.param({"nSeqEvento": None}, id="sem-nSeqEvento"),
    pytest.param({"chNFGas": OUTRA_CHAVE}, id="outra-chNFGas"),
    pytest.param({"tpEvento": "110301"}, id="outro-tpEvento"),
    pytest.param({"nSeqEvento": "2"}, id="outro-nSeqEvento"),
    pytest.param({"chNFGas": None, "cstat": "631", "protocolo": None}, id="631-sem-chNFGas"),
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
    dados = await c.tenant_nfgas(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


def _proc(
    registro: NfeEvento,
    chave: str,
    *,
    tipo_do_pedido: str | None = None,
    sequencia_do_pedido: str | None = None,
    **campos,
) -> str:
    """`procEventoNFGas` completo: o evento que o emitente assinou mais o retorno do autorizador.

    `tipo_do_pedido` e `sequencia_do_pedido` trocam o `tpEvento` e o `nSeqEvento` do evento assinado (o retorno
    segue `campos`).
    """
    retorno = (
        c.ret_evento(chave, **campos)
        .decode()
        .split("<nfgasResultMsg", 1)[1]
        .split(">", 1)[1]
        .rsplit("</nfgasResultMsg>", 1)[0]
    )
    evento = etree.tostring(etree.fromstring(registro.xml_evento.encode())).decode()
    if tipo_do_pedido is not None:
        evento = evento.replace(
            f"<tpEvento>{registro.tipo_evento}</tpEvento>", f"<tpEvento>{tipo_do_pedido}</tpEvento>"
        )
    if sequencia_do_pedido is not None:
        evento = evento.replace(
            f"<nSeqEvento>{registro.sequencia}</nSeqEvento>",
            f"<nSeqEvento>{sequencia_do_pedido}</nSeqEvento>",
        )
    return f'<procEventoNFGas xmlns="{c.NS}" versao="1.00">{evento}{retorno}</procEventoNFGas>'


async def _consulta_completa(
    cliente, tenant, transporte_falso, sessao_db, chave: str, *, cstat: str = "101", **campos
):
    sessao_db.expire_all()
    registro = (await sessao_db.scalars(select(NfeEvento))).one()
    proc = _proc(registro, chave, **campos)
    _autorizador(
        transporte_falso, consulta=lambda _corpo: c.ret_cons_sit(chave, cstat=cstat, eventos=proc)
    )
    consulta = await cliente.post(f"/v1/nfgas/{chave}/consultar", headers=tenant["cabecalho"])
    assert consulta.status_code == 200, consulta.text
    return consulta


@pytest.mark.parametrize("retorno", CASOS)
async def test_v1_cancelamento_sem_prova_do_evento_fica_pendente_e_a_consulta_fecha(
    cliente, tenant, transporte_falso, sessao_db, retorno: dict
) -> None:
    chave = await _autorizada(cliente, tenant, transporte_falso)
    _autorizador(transporte_falso, evento=lambda _corpo: c.ret_evento(chave, **retorno))

    resposta = await cliente.post(
        f"/v1/nfgas/{chave}/cancelar", json=JUSTIFICATIVA, headers=tenant["cabecalho"]
    )

    assert resposta.status_code == 504, resposta.text
    registro = (await sessao_db.scalars(select(NfeEvento))).one()
    assert (registro.cstat, registro.proc_evento, registro.protocolo_evento) == (None, None, None)
    situacao = await cliente.get(f"/v1/nfgas/{chave}", headers=tenant["cabecalho"])
    assert situacao.json()["cancelado"] is False

    consulta = await _consulta_completa(cliente, tenant, transporte_falso, sessao_db, chave)
    assert consulta.json()["cancelado"] is True
    sessao_db.expire_all()
    registro = (await sessao_db.scalars(select(NfeEvento))).one()
    assert registro.protocolo_evento == c.PROTOCOLO_EVENTO and registro.proc_evento
    repetido = await cliente.post(
        f"/v1/nfgas/{chave}/cancelar", json=JUSTIFICATIVA, headers=tenant["cabecalho"]
    )
    assert repetido.json()["comprovado"] is True and repetido.json()["duplicado"] is True


@pytest.mark.parametrize("retorno", CASOS)
async def test_v1_vinculacao_sem_prova_do_evento_fica_pendente_e_a_consulta_fecha(
    cliente, tenant, transporte_falso, sessao_db, retorno: dict
) -> None:
    chave = await _autorizada(cliente, tenant, transporte_falso)
    retorno = {"tpEvento": "110300", **retorno}
    _autorizador(transporte_falso, evento=lambda _corpo: c.ret_evento(chave, **retorno))

    resposta = await cliente.post(
        f"/v1/nfgas/{chave}/vincular-pagamento", json={"pgto": PGTO}, headers=tenant["cabecalho"]
    )

    assert resposta.status_code == 504, resposta.text
    registro = (await sessao_db.scalars(select(NfeEvento))).one()
    assert (registro.cstat, registro.proc_evento, registro.protocolo_evento) == (None, None, None)

    await _consulta_completa(
        cliente, tenant, transporte_falso, sessao_db, chave, cstat="100", tpEvento="110300"
    )
    sessao_db.expire_all()
    registro = (await sessao_db.scalars(select(NfeEvento))).one()
    assert registro.cstat == "135" and registro.proc_evento is not None


@pytest.mark.parametrize("retorno", CASOS)
async def test_v2_cancelamento_sem_prova_do_evento_fica_incerto_e_a_consulta_fecha(
    cliente, tenant, transporte_falso, sessao_db, retorno: dict
) -> None:
    _autorizador(transporte_falso, recepcao=lambda corpo: c.ret_nfgas(c.chave_do_envio(corpo)))
    corpo = v2.pedido(ambiente="homologacao")
    chave = (await v2._emitir(cliente, tenant, corpo)).json()["chave"]
    referencia = corpo["referencia"]
    _autorizador(transporte_falso, evento=lambda _corpo: c.ret_evento(chave, **retorno))

    resposta = await v2._evento(cliente, tenant, referencia, "cancelamento", v2.JUSTIFICATIVA)

    assert resposta.status_code == 504, resposta.text
    assert (await sessao_db.scalars(select(EventoV2))).one().estado == "situacao_incerta"
    rota = f"/v2/nfgas/documentos/{referencia}"
    documento = (await cliente.get(rota, headers=tenant["cabecalho"])).json()
    assert documento["estado"] == "cancelamento_pendente"

    await _consulta_completa(cliente, tenant, transporte_falso, sessao_db, chave)
    repetido = await v2._evento(cliente, tenant, referencia, "cancelamento", v2.JUSTIFICATIVA)
    assert repetido.json()["estado"] == "registrado", repetido.text
    assert repetido.json()["prova_evento"]["nProt"] == c.PROTOCOLO_EVENTO
    assert (await cliente.get(rota, headers=tenant["cabecalho"])).json()["estado"] == "cancelado"


async def test_rejeicao_sem_os_campos_e_gravada_como_rejeicao(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    chave = await _autorizada(cliente, tenant, transporte_falso)
    _autorizador(
        transporte_falso,
        evento=lambda _corpo: c.ret_evento(
            chave, cstat="1003", protocolo=None, chNFGas=None, tpEvento=None, nSeqEvento=None
        ),
    )

    resposta = await cliente.post(
        f"/v1/nfgas/{chave}/cancelar", json=JUSTIFICATIVA, headers=tenant["cabecalho"]
    )

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["cstat"] == "1003" and resposta.json()["comprovado"] is False
    registro = (await sessao_db.scalars(select(NfeEvento))).one()
    assert registro.cstat == "1003" and registro.proc_evento is None
