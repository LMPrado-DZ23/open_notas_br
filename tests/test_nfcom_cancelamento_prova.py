"""NFCom: o cStat 101 da consulta sozinho não prova o cancelamento (mesma régua da NF3e).

Só o `procEventoNFCom` do cancelamento (110111, sequência 1) vinculado (135), desta chave e deste ambiente, marca a
nota cancelada (MOC NFCom 1.00a §4.3.2 e §5.1.7). Sem ele, a nota não é autorizada nem cancelada: a resposta diz
`situacao_incerta` (v1) ou `estado: situacao_incerta` (v2), o cancelamento novo é recusado sem ir à rede, e a
reconsulta que trouxer o evento resolve. Rota real, PostgreSQL real e transporte falso.
"""

from __future__ import annotations

import pytest
from app.core import servicos_soap
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.session import obter_sessionmaker
from app.nfcom import evento
from app.nfe.soap import desenvelopar
from sqlalchemy import delete, select

from tests import nfcom_comum as c
from tests.idempotencia_comum import com_chave
from tests.test_nfcom_v2 import _emitir as emitir_v2
from tests.test_nfcom_v2 import pedido as pedido_v2

JUSTIFICATIVA = "erro de faturamento do periodo"
OUTRA_CHAVE = "43261211222333000181620010000000021012345672"


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_nfcom(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


async def _unico(modelo):
    async with obter_sessionmaker()() as outra:
        return (await outra.scalars(select(modelo))).one()


async def _autorizada_v1(cliente, tenant, transporte_falso) -> str:
    async def autoriza(*, url, corpo, timeout_s):
        return c.ret_nfcom(c.chave_do_envio(corpo))

    transporte_falso["impl"] = autoriza
    emitida = await cliente.post(
        "/v1/nfcom/emitir",
        json={"serie": 1, "emitente": c.emitente(), "documento": c.documento()},
        headers=com_chave(tenant["cabecalho"]),
    )
    return emitida.json()["chave"]


async def _cancelar(cliente, tenant, chave: str):
    return await cliente.post(
        f"/v1/nfcom/{chave}/cancelar",
        json={"justificativa": JUSTIFICATIVA},
        headers=tenant["cabecalho"],
    )


async def _consultar(cliente, tenant, chave: str):
    return await cliente.post(f"/v1/nfcom/{chave}/consultar", headers=tenant["cabecalho"])


def _sefaz(estado: dict, chave: str, enviados: list[str], *, eventos: str = "", cstat: str) -> None:
    """Consulta responde `cstat` com os eventos dados; qualquer evento enviado volta 631 (duplicidade)."""

    async def responder(*, url, corpo, timeout_s):
        if b"consSitNFCom" in corpo:
            enviados.append("consulta")
            return c.ret_cons_sit(chave, cstat=cstat, eventos=eventos)
        enviados.append("evento")
        return c.ret_evento(chave, cstat="631", protocolo=None)

    estado["impl"] = responder


def _proc(assinado: bytes, chave: str, *, pedido: tuple[str, str] | None = None, **retorno) -> str:
    """`procEventoNFCom` do cancelamento assinado aqui, com o retorno dado. `pedido` troca um trecho do
    `eventoNFCom` (a assinatura não é conferida pelo motor: o autorizador é quem a confere)."""
    texto = assinado.decode()
    if pedido is not None:
        assert pedido[0] in texto, pedido
        texto = texto.replace(*pedido)
    ret = desenvelopar(c.ret_evento(chave, **retorno), servicos_soap.NFCOM_RECEPCAO_EVENTO)
    return evento.montar_proc(texto.encode(), ret).decode().split("?>", 1)[1]


async def _com_evento_assinado(cliente, tenant, transporte_falso) -> tuple[str, bytes, list[str]]:
    """NFCom autorizada com um cancelamento que o autorizador respondeu 631 (sem prova): o registro guarda o
    evento assinado aqui, que é o que a consulta listaria quando o cancelamento valer."""
    chave = await _autorizada_v1(cliente, tenant, transporte_falso)
    enviados: list[str] = []
    _sefaz(transporte_falso, chave, enviados, cstat="100")
    assert (await _cancelar(cliente, tenant, chave)).json()["aceito"] is False
    registro = await _unico(NfeEvento)
    assert registro.cstat == "631" and registro.proc_evento is None
    return chave, registro.xml_evento.encode(), enviados


# --------------------------------------------------------------------------------------------- v1


async def test_v1_101_sem_o_evento_deixa_a_nota_incerta_e_o_evento_resolve(
    cliente, tenant, transporte_falso
) -> None:
    chave, assinado, enviados = await _com_evento_assinado(cliente, tenant, transporte_falso)

    _sefaz(transporte_falso, chave, enviados, cstat="101")
    incerta = await _consultar(cliente, tenant, chave)

    assert incerta.status_code == 200, incerta.text
    corpo = incerta.json()
    assert (corpo["cancelado"], corpo["situacao_incerta"], corpo["autorizado"]) == (
        False,
        True,
        False,
    )
    assert corpo["cstat"] == "100"  # o do protocolo gravado: o 101 da consulta não troca a prova
    gravada = await cliente.get(f"/v1/nfcom/{chave}", headers=tenant["cabecalho"])
    assert (gravada.json()["cancelado"], gravada.json()["situacao_incerta"]) == (False, True)
    assert (await _unico(FiscalDocument)).cancelado_em is None

    # O pedido repetido consulta e continua incerto: nunca reenvia o evento.
    antes = list(enviados)
    repetido = await _cancelar(cliente, tenant, chave)
    assert repetido.json()["aceito"] is False
    assert enviados[len(antes) :] == ["consulta"]

    _sefaz(transporte_falso, chave, enviados, cstat="101", eventos=_proc(assinado, chave))
    resolvida = await _consultar(cliente, tenant, chave)

    assert (resolvida.json()["cancelado"], resolvida.json()["situacao_incerta"]) == (True, False)
    assert (await _unico(FiscalDocument)).cancelado_em is not None


async def test_v1_cancelamento_novo_de_nota_incerta_e_recusado_sem_ir_a_rede(
    cliente, tenant, transporte_falso
) -> None:
    chave = await _autorizada_v1(cliente, tenant, transporte_falso)
    enviados: list[str] = []
    _sefaz(transporte_falso, chave, enviados, cstat="101")
    assert (await _consultar(cliente, tenant, chave)).json()["situacao_incerta"] is True
    enviados.clear()

    recusado = await _cancelar(cliente, tenant, chave)

    assert recusado.status_code == 409, recusado.text
    assert recusado.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert "reconsulte" in recusado.json()["detail"]
    assert enviados == []
    assert (await _unico(FiscalDocument)).cancelado_em is None


async def test_v1_cancelamento_feito_por_outro_meio_cria_o_registro_com_a_prova(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    """Sem registro nosso do cancelamento (feito no portal, por exemplo), o evento listado e conferido o cria."""
    chave, assinado, enviados = await _com_evento_assinado(cliente, tenant, transporte_falso)
    await sessao_db.execute(delete(NfeEvento))
    await sessao_db.commit()

    _sefaz(transporte_falso, chave, enviados, cstat="101", eventos=_proc(assinado, chave))
    resposta = await _consultar(cliente, tenant, chave)

    assert resposta.json()["cancelado"] is True, resposta.text
    gravado = await _unico(NfeEvento)
    assert (gravado.tipo_evento, gravado.sequencia, gravado.cstat) == ("110111", 1, "135")
    assert gravado.protocolo_evento == c.PROTOCOLO_EVENTO
    assert "<procEventoNFCom" in (gravado.proc_evento or "")
    assert "<eventoNFCom" in (gravado.xml_evento or "")

    # O pedido de cancelamento agora devolve o evento registrado, sem ir à rede.
    enviados.clear()
    repetido = await _cancelar(cliente, tenant, chave)
    assert (repetido.json()["aceito"], repetido.json()["comprovado"]) == (True, True)
    assert enviados == []


# Cada variação muda UM dado do evento listado: pedido (`pedido`) ou retorno (`retorno`).
VARIACOES = {
    "pedido-de-outra-chave": {
        "pedido": ("<chNFCom>{chave}</chNFCom>", f"<chNFCom>{OUTRA_CHAVE}</chNFCom>")
    },
    "pedido-de-producao": {"pedido": ("<tpAmb>2</tpAmb>", "<tpAmb>1</tpAmb>")},
    "pedido-com-sequencia-2": {
        "pedido": ("<nSeqEvento>1</nSeqEvento>", "<nSeqEvento>2</nSeqEvento>")
    },
    "pedido-de-outro-tipo": {
        "pedido": ("<tpEvento>110111</tpEvento>", "<tpEvento>110300</tpEvento>")
    },
    "retorno-de-outra-chave": {"retorno": {"chNFCom": OUTRA_CHAVE}},
    "retorno-de-producao": {"retorno": {"tp_amb": "1"}},
    "retorno-com-sequencia-2": {"retorno": {"nSeqEvento": "2"}},
    "retorno-de-outro-tipo": {"retorno": {"tpEvento": "110300"}},
    "retorno-136-nao-vinculado": {"retorno": {"cstat": "136"}},
    "retorno-134-outra-situacao": {"retorno": {"cstat": "134"}},
    "retorno-rejeitado": {"retorno": {"cstat": "494", "protocolo": None}},
    "retorno-sem-protocolo": {"retorno": {"protocolo": None}},
}


@pytest.mark.parametrize("variacao", list(VARIACOES), ids=list(VARIACOES))
async def test_v1_evento_de_outra_nota_ambiente_tipo_ou_sequencia_nao_prova(
    cliente, tenant, transporte_falso, sessao_db, variacao
) -> None:
    chave, assinado, enviados = await _com_evento_assinado(cliente, tenant, transporte_falso)
    dado = VARIACOES[variacao]
    pedido = dado.get("pedido")
    if pedido is not None:
        pedido = (pedido[0].format(chave=chave), pedido[1])
    falso = _proc(assinado, chave, pedido=pedido, **dado.get("retorno", {}))

    _sefaz(transporte_falso, chave, enviados, cstat="101", eventos=falso)
    resposta = await _consultar(cliente, tenant, chave)

    assert resposta.status_code == 200, resposta.text
    assert (resposta.json()["cancelado"], resposta.json()["situacao_incerta"]) == (False, True)
    sessao_db.expire_all()
    registro = await _unico(NfeEvento)
    assert registro.proc_evento is None, "o evento de outra nota não vira a prova do nosso registro"
    assert (await _unico(FiscalDocument)).cancelado_em is None


# --------------------------------------------------------------------------------------------- v2


async def _autorizada_v2(cliente, tenant, transporte_falso) -> tuple[dict, str]:
    async def autoriza(*, url, corpo, timeout_s):
        return c.ret_nfcom(c.chave_do_envio(corpo))

    transporte_falso["impl"] = autoriza
    corpo = pedido_v2(ambiente="homologacao")
    assert (await emitir_v2(cliente, tenant, corpo)).json()["estado"] == "autorizado"
    return corpo, (await _unico(FiscalDocument)).chave


async def _reconsultar_v2(cliente, tenant, corpo):
    return await cliente.post(
        f"/v2/nfcom/documentos/{corpo['referencia']}/reconsultar", headers=tenant["cabecalho"]
    )


async def test_v2_autorizada_com_101_sem_o_evento_na_reconsulta_fica_incerta(
    cliente, tenant, transporte_falso
) -> None:
    """Nenhum evento foi pedido: a nota autorizada cuja consulta volta 101 sem o evento deixa de valer como tal."""
    corpo, chave = await _autorizada_v2(cliente, tenant, transporte_falso)
    rota = f"/v2/nfcom/documentos/{corpo['referencia']}"
    antes = await cliente.get(rota, headers=tenant["cabecalho"])
    assert antes.json()["estado"] == "autorizado", antes.text
    assert (await _unico(DocumentoV2)).estado == "autorizado"
    enviados: list[str] = []
    _sefaz(transporte_falso, chave, enviados, cstat="101", eventos="")

    incerta = await _reconsultar_v2(cliente, tenant, corpo)

    assert incerta.status_code == 200, incerta.text
    assert incerta.json()["estado"] == "situacao_incerta", incerta.text
    assert enviados == ["consulta"]
    assert (await _unico(DocumentoV2)).estado == "situacao_incerta"
    assert (await _unico(FiscalDocument)).cancelado_em is None
    lida = await cliente.get(rota, headers=tenant["cabecalho"])
    assert lida.json()["estado"] == "situacao_incerta"


async def test_v2_101_sem_o_evento_deixa_o_estado_incerto_e_o_evento_resolve(
    cliente, tenant, transporte_falso
) -> None:
    corpo, chave = await _autorizada_v2(cliente, tenant, transporte_falso)
    rota = f"/v2/nfcom/documentos/{corpo['referencia']}"
    pedido_evento = {
        "tipo": "cancelamento",
        "idempotencia": "a" * 32,
        "dados": {"justificativa": JUSTIFICATIVA},
    }
    enviados: list[str] = []
    _sefaz(transporte_falso, chave, enviados, cstat="100")
    primeiro = await cliente.post(
        f"{rota}/eventos", json=pedido_evento, headers=tenant["cabecalho"]
    )
    assert primeiro.json()["estado"] == "situacao_incerta", primeiro.text
    assinado = (await _unico(NfeEvento)).xml_evento.encode()

    # Já incerta desde o 631 do evento: a reconsulta que ouve 101 sem o evento mantém o estado incerto. A partida
    # de uma nota autorizada está em `test_v2_autorizada_com_101_sem_o_evento_na_reconsulta_fica_incerta`.
    _sefaz(transporte_falso, chave, enviados, cstat="101")
    incerta = await _reconsultar_v2(cliente, tenant, corpo)
    assert incerta.json()["estado"] == "situacao_incerta", incerta.text
    assert (await _unico(DocumentoV2)).estado == "situacao_incerta"
    lida = await cliente.get(rota, headers=tenant["cabecalho"])
    assert lida.json()["estado"] == "situacao_incerta"

    # Cancelamento novo (outra idempotência) pede NFCom autorizada: incerta não é.
    enviados.clear()
    novo = await cliente.post(
        f"{rota}/eventos",
        json={**pedido_evento, "idempotencia": "b" * 32},
        headers=tenant["cabecalho"],
    )
    assert novo.status_code == 409 and novo.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    assert enviados == []

    # Reconsultas seguintes continuam incertas; a que traz o evento vinculado cancela.
    assert (await _reconsultar_v2(cliente, tenant, corpo)).json()["estado"] == "situacao_incerta"
    _sefaz(transporte_falso, chave, enviados, cstat="101", eventos=_proc(assinado, chave))
    cancelada = await _reconsultar_v2(cliente, tenant, corpo)

    assert cancelada.json()["estado"] == "cancelado", cancelada.text
    assert (await _unico(DocumentoV2)).estado == "cancelado"
    assert (await _unico(FiscalDocument)).cancelado_em is not None


async def test_v2_evento_de_outra_nota_na_reconsulta_nao_cancela(
    cliente, tenant, transporte_falso
) -> None:
    corpo, chave = await _autorizada_v2(cliente, tenant, transporte_falso)
    rota = f"/v2/nfcom/documentos/{corpo['referencia']}"
    enviados: list[str] = []
    _sefaz(transporte_falso, chave, enviados, cstat="100")
    await cliente.post(
        f"{rota}/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": "a" * 32,
            "dados": {"justificativa": JUSTIFICATIVA},
        },
        headers=tenant["cabecalho"],
    )
    assinado = (await _unico(NfeEvento)).xml_evento.encode()
    falso = _proc(assinado, chave, chNFCom=OUTRA_CHAVE)

    _sefaz(transporte_falso, chave, enviados, cstat="101", eventos=falso)
    resposta = await _reconsultar_v2(cliente, tenant, corpo)

    assert resposta.json()["estado"] == "situacao_incerta", resposta.text
    assert (await _unico(FiscalDocument)).cancelado_em is None


# ------------------------------------------------------------------ retorno sem chave, tipo ou sequência


def _sem(campo: str):
    """Resposta do evento 135 sem o campo opcional `campo` do `retEventoNFCom` (válido no XSD, mas sem prova)."""
    import re

    async def responder(*, url, corpo, timeout_s):
        bruto = c.ret_evento(_sem.chave)
        return re.sub(rf"<{campo}>[^<]*</{campo}>".encode(), b"", bruto)

    return responder


@pytest.mark.parametrize("campo", ["chNFCom", "tpEvento", "nSeqEvento"])
async def test_v1_aceite_sem_chave_tipo_ou_sequencia_nao_cancela_e_a_consulta_fecha(
    cliente, tenant, transporte_falso, campo
) -> None:
    chave = await _autorizada_v1(cliente, tenant, transporte_falso)
    _sem.chave = chave
    transporte_falso["impl"] = _sem(campo)

    resposta = await _cancelar(cliente, tenant, chave)

    assert resposta.status_code == 504, resposta.text  # pendente: o desfecho sai da consulta
    assert (await _unico(FiscalDocument)).cancelado_em is None
    registro = await _unico(NfeEvento)
    assert registro.cstat is None and registro.proc_evento is None

    enviados: list[str] = []
    _sefaz(
        transporte_falso,
        chave,
        enviados,
        cstat="101",
        eventos=_proc(registro.xml_evento.encode(), chave),
    )
    fechada = await _consultar(cliente, tenant, chave)
    assert fechada.json()["cancelado"] is True
