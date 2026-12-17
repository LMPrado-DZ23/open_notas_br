"""Evento lido pela consulta passa pela mesma conferência de identidade da resposta direta (BP-e, TM e TA).

A consulta lista `procEventoBPe` (pedido + retorno). Evento pendente nosso só ganha a prova se o pedido **e** o retorno
dizem a mesma chave, o mesmo tipo, a mesma sequência e o mesmo ambiente, o retorno é de registro (135) com protocolo de
15 dígitos, e o pedido é o que enviamos (o mesmo `detEvento`). O que não prova não é gravado e não muda o status do
bilhete: o cancelamento só vale com a prova. Cada comparação tem um caso que falha sem ela.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

import pytest
from app.bpe import evento
from app.core import servicos_soap
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.nfe.soap import desenvelopar
from lxml import etree
from sqlalchemy import select

from tests import bpe_comum as c
from tests import bpe_variantes as v
from tests.test_bpe_rotas_v1 import JUSTIFICATIVA, _autorizado, _autorizador
from tests.test_bpe_variantes_rotas_v1 import _autorizado as _autorizado_variante

NS = f"{{{c.NS}}}"
VARIANTES = pytest.mark.parametrize("var", ["bpe", "tm", "ta"])
ROTA = {"bpe": "/v1/bpe", "tm": "/v1/bpe-tm", "ta": "/v1/bpe-ta"}
OUTRA_CHAVE = "43261211222333000181630010000000991999999990"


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
    await v.cadastrar_endpoints_variantes(sessao_db)
    return dados


async def _pendente(cliente, tenant, transporte_falso, sessao_db, var) -> tuple[str, bytes]:
    """BP-e autorizado com um cancelamento enviado e sem resposta (a linha fica pendente); devolve a chave e o evento
    assinado que foi à rede."""
    if var == "bpe":
        chave = await _autorizado(cliente, tenant, transporte_falso)
    else:
        chave = await _autorizado_variante(cliente, tenant, transporte_falso, var)

    async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    resposta = await cliente.post(
        f"{ROTA[var]}/{chave}/eventos",
        json={"tipo": "cancelamento", "dados": {"justificativa": JUSTIFICATIVA}},
        headers=tenant["cabecalho"],
    )
    assert resposta.status_code == 504, resposta.text
    sessao_db.expire_all()
    linha = (await sessao_db.scalars(select(NfeEvento))).one()
    assert linha.cstat is None
    return chave, linha.xml_evento.encode()


def _proc(
    assinado: bytes,
    chave: str,
    *,
    pedido: Callable[[etree._Element], None] | None = None,
    **retorno,
) -> str:
    """`procEventoBPe` com o pedido (alterável) e o `retEventoBPe` com os campos dados."""
    raiz = etree.fromstring(assinado)
    if pedido is not None:
        pedido(raiz)
    ret = desenvelopar(c.ret_evento(chave, **retorno), servicos_soap.BPE_RECEPCAO_EVENTO)
    return evento.montar_proc(etree.tostring(raiz), ret).decode().split("?>", 1)[1]


def _troca(tag: str, valor: str) -> Callable[[etree._Element], None]:
    def aplicar(raiz: etree._Element) -> None:
        no = raiz.find(f".//{NS}infEvento/{NS}{tag}")
        assert no is not None
        no.text = valor

    return aplicar


async def _consultar(cliente, tenant, transporte_falso, var, chave, proc: str):
    _autorizador(
        transporte_falso,
        consulta=lambda corpo: c.ret_cons_sit(chave, cstat="100", eventos=proc),
    )
    resposta = await cliente.post(f"{ROTA[var]}/{chave}/consultar", headers=tenant["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    return resposta


async def _estado(sessao_db, chave: str) -> tuple[NfeEvento, FiscalDocument]:
    sessao_db.expire_all()
    linha = (await sessao_db.scalars(select(NfeEvento))).one()
    documento = (
        await sessao_db.scalars(select(FiscalDocument).where(FiscalDocument.chave == chave))
    ).one()
    return linha, documento


@VARIANTES
async def test_evento_que_prova_e_gravado_e_cancela(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    chave, assinado = await _pendente(cliente, tenant, transporte_falso, sessao_db, var)

    resposta = await _consultar(
        cliente, tenant, transporte_falso, var, chave, _proc(assinado, chave)
    )

    linha, documento = await _estado(sessao_db, chave)
    assert linha.cstat == "135" and linha.proc_evento is not None
    assert documento.cancelado_em is not None and resposta.json()["cancelado"] is True


#: (descrição, pedido alterado, campos do retorno): cada um é uma comparação da identidade.
NAO_PROVAM = {
    "retorno de outra chave": (None, {"chBPe": OUTRA_CHAVE}),
    "retorno de outro ambiente": (None, {"tp_amb": "1"}),
    "retorno de outro tipo": (None, {"tpEvento": "110115"}),
    "retorno de outra sequência": (None, {"nSeqEvento": "2"}),
    "retorno sem chave": (None, {"chBPe": None}),
    "retorno sem tipo": (None, {"tpEvento": None}),
    "retorno sem sequência": (None, {"nSeqEvento": None}),
    "retorno sem protocolo": (None, {"protocolo": None}),
    "retorno de rejeição": (None, {"cstat": "220", "protocolo": None}),
    "pedido de outra chave": (_troca("chBPe", OUTRA_CHAVE), {}),
    "pedido de outro ambiente": (_troca("tpAmb", "1"), {}),
    "pedido de outro conteúdo": (_troca("xJust", "justificativa de outro cancelamento"), {}),
}


@VARIANTES
@pytest.mark.parametrize("caso", list(NAO_PROVAM))
async def test_o_que_nao_prova_nao_e_gravado_nem_muda_o_status(
    cliente, tenant, transporte_falso, sessao_db, var, caso
) -> None:
    chave, assinado = await _pendente(cliente, tenant, transporte_falso, sessao_db, var)
    pedido, retorno = NAO_PROVAM[caso]
    if pedido is not None and caso == "pedido de outro conteúdo":
        pedido = _troca_justificativa

    resposta = await _consultar(
        cliente,
        tenant,
        transporte_falso,
        var,
        chave,
        _proc(assinado, chave, pedido=pedido, **retorno),
    )

    linha, documento = await _estado(sessao_db, chave)
    assert linha.cstat is None and linha.proc_evento is None and linha.protocolo_evento is None
    assert documento.cancelado_em is None and documento.codigo_status != "CANCELADA"
    assert resposta.json()["cancelado"] is False and resposta.json()["autorizado"] is True


def _troca_justificativa(raiz: etree._Element) -> None:
    no = raiz.find(f".//{NS}detEvento//{NS}xJust")
    assert no is not None
    no.text = "justificativa de outro cancelamento"


@VARIANTES
async def test_consulta_de_outra_chave_nao_grava_o_evento_de_um_bilhete_com_o_de_outro(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    """O evento é do bilhete que a consulta perguntou: a prova de um evento do mesmo tipo e sequência de outro BP-e não
    entra na linha deste."""
    chave, assinado = await _pendente(cliente, tenant, transporte_falso, sessao_db, var)
    proc_de_outro = _proc(
        assinado,
        OUTRA_CHAVE,
        pedido=_troca("chBPe", OUTRA_CHAVE),
        chBPe=OUTRA_CHAVE,
    )
    await _consultar(cliente, tenant, transporte_falso, var, chave, proc_de_outro)
    linha, documento = await _estado(sessao_db, chave)
    assert linha.proc_evento is None and documento.cancelado_em is None
    assert uuid.UUID(tenant["id"])
