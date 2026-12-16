"""DC-e: resposta atrasada não degrada o que outra requisição gravou, nota cancelada não sai como autorizada e o
`cstat` devolvido ao cliente é sempre o do autorizador (nunca o rótulo interno `SEM_CONF`).

Duas sessões reais no PostgreSQL e transporte simulado: durante a chamada de rede, outra requisição (ou outra
sessão) grava a autorização, o cancelamento ou a prova do evento, e só então a resposta chega a quem esperava.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.session import obter_sessionmaker
from app.dce.autorizacao import montar_proc
from sqlalchemy import select

from tests import dce_comum as c
from tests.disputa import GravacaoConcorrente, gravar, remover
from tests.test_dce_v2 import _emitir as _emitir_v2
from tests.test_dce_v2 import pedido as pedido_v2

JUSTIFICATIVA = "desistencia do envio pelo remetente"
FAULT = (
    b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
    b"<soap:Reason><soap:Text>recusado</soap:Text></soap:Reason></soap:Fault></soap:Body></soap:Envelope>"
)
PROC_EVENTO_CONCORRENTE = "<procEventoDCe>prova gravada pela outra requisicao</procEventoDCe>"


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    return await c.tenant_dce(cliente, sessao_db)


async def _unico(modelo):
    async with obter_sessionmaker()() as outra:
        return (await outra.scalars(select(modelo))).one()


async def _proc_autorizado(documento: FiscalDocument) -> str:
    """`dceProc` válido no XSD com o protocolo de teste, como a consulta o gravaria."""
    prot = c.prot_dce(documento.chave).replace("<protDCe ", f'<protDCe xmlns="{c.NS}" ', 1)
    return montar_proc(documento.xml_assinado.encode(), prot.encode()).decode()


def _sem_resposta():
    raise TimeoutError("sem resposta")


# --------------------------------------------------------------------------------------------- /v2


@pytest.mark.parametrize("final", ["autorizado", "cancelado"])
@pytest.mark.parametrize(
    ("desfecho", "status"), [("resposta", 201), ("queda", 504), ("fault", 502)]
)
async def test_v2_emissao_atrasada_nao_muda_o_estado_que_a_reconsulta_fechou(
    cliente, tenant, transporte_falso, desfecho: str, status: int, final: str
) -> None:
    cab = tenant["cabecalho"]
    corpo = pedido_v2(ambiente="homologacao")
    rota = f"/v2/dce/documentos/{corpo['referencia']}"

    async def sefaz(*, url, corpo: bytes, timeout_s):
        if b"consSitDCe" in corpo:
            return c.ret_cons_sit((await _unico(FiscalDocument)).chave)
        chave = c.chave_do_envio(corpo)
        reconsulta = await cliente.post(f"{rota}/reconsultar", headers=cab)
        assert reconsulta.json()["estado"] == "autorizado", reconsulta.text
        if final == "cancelado":
            await gravar((await _unico(DocumentoV2)).id, DocumentoV2, estado="cancelado")
        if desfecho == "queda":
            _sem_resposta()
        if desfecho == "fault":
            return FAULT
        return c.ret_dce(chave, cstat="452", com_protocolo=False)

    transporte_falso["impl"] = sefaz
    resposta = await _emitir_v2(cliente, tenant, corpo)

    assert resposta.status_code == status, resposta.text
    atual = (await cliente.get(rota, headers=cab)).json()
    assert atual["estado"] == final
    assert atual["prova"]["nProt"] == c.PROTOCOLO and atual["prova"]["cStat"] == "100"


@pytest.mark.parametrize("final", ["autorizado", "cancelado"])
async def test_v2_reconsulta_atrasada_nao_troca_autorizacao_por_erro_envio(
    cliente, tenant, transporte_falso, final: str
) -> None:
    """A emissão terminou incerta; a autorização chega por outra requisição enquanto a reconsulta ouve um 217."""
    cab = tenant["cabecalho"]
    corpo = pedido_v2(ambiente="homologacao")

    async def cai(*, url, corpo, timeout_s):
        _sem_resposta()

    transporte_falso["impl"] = cai
    assert (await _emitir_v2(cliente, tenant, corpo)).status_code == 504

    async with GravacaoConcorrente() as outra:

        async def nao_consta(*, url, corpo, timeout_s):
            documento = await _unico(FiscalDocument)
            await gravar(
                documento.id,
                xml_autorizado=await _proc_autorizado(documento),
                protocolo=c.PROTOCOLO,
                codigo_status="100",
            )
            await outra.segurar((await _unico(DocumentoV2)).id, DocumentoV2, estado=final)
            return c.ret_cons_sit(documento.chave, cstat="217", com_protocolo=False)

        transporte_falso["impl"] = nao_consta
        resposta = await cliente.post(
            f"/v2/dce/documentos/{corpo['referencia']}/reconsultar", headers=cab
        )

    assert resposta.status_code == 200, resposta.text
    atual = await cliente.get(f"/v2/dce/documentos/{corpo['referencia']}", headers=cab)
    assert atual.json()["estado"] == final
    assert atual.json()["rejeicao"] is None


async def test_v2_reconsulta_de_nota_cancelada_nao_devolve_autorizado(
    cliente, tenant, transporte_falso
) -> None:
    """Consulta 101 com o `protDCe` da autorização: a autorização é gravada, mas sem o evento com prova o estado é
    `situacao_incerta`; com o `procEventoDCe` do cancelamento na consulta, `cancelado`."""
    cab = tenant["cabecalho"]
    corpo = pedido_v2(ambiente="homologacao")

    async def cai(*, url, corpo, timeout_s):
        _sem_resposta()

    transporte_falso["impl"] = cai
    assert (await _emitir_v2(cliente, tenant, corpo)).status_code == 504

    eventos = ""

    async def cancelada(*, url, corpo, timeout_s):
        return c.ret_cons_sit((await _unico(FiscalDocument)).chave, cstat="101", eventos=eventos)

    transporte_falso["impl"] = cancelada
    rota = f"/v2/dce/documentos/{corpo['referencia']}/reconsultar"
    resposta = await cliente.post(rota, headers=cab)
    assert resposta.json()["estado"] == "situacao_incerta", resposta.text
    eventos = c.proc_cancelamento(await _unico(FiscalDocument))
    resposta = await cliente.post(rota, headers=cab)

    assert resposta.json()["estado"] == "cancelado", resposta.text
    assert resposta.json()["prova"]["nProt"] == c.PROTOCOLO
    # Cancelada não aceita outro cancelamento nem volta a `autorizado` numa reconsulta seguinte.
    evento = await cliente.post(
        f"/v2/dce/documentos/{corpo['referencia']}/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": "c" * 32,
            "dados": {"justificativa": JUSTIFICATIVA},
        },
        headers=cab,
    )
    assert evento.status_code == 409 and evento.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"


async def test_v2_cancelamento_rele_o_registro_com_trava_antes_de_gravar(
    cliente, tenant, transporte_falso
) -> None:
    """Aviso gravado por outra requisição durante o envio do evento não se perde (sequência do webhook)."""
    cab = tenant["cabecalho"]
    corpo = pedido_v2(ambiente="homologacao")

    async def autoriza(*, url, corpo, timeout_s):
        return c.ret_dce(c.chave_do_envio(corpo))

    transporte_falso["impl"] = autoriza
    emitida = await _emitir_v2(cliente, tenant, corpo)
    assert emitida.json()["estado"] == "autorizado", emitida.text

    async with GravacaoConcorrente() as outra:

        async def evento(*, url, corpo, timeout_s):
            await outra.segurar((await _unico(DocumentoV2)).id, DocumentoV2, sequencia_aviso=100)
            return c.ret_evento((await _unico(FiscalDocument)).chave)

        transporte_falso["impl"] = evento
        resposta = await cliente.post(
            f"/v2/dce/documentos/{corpo['referencia']}/eventos",
            json={
                "tipo": "cancelamento",
                "idempotencia": "e" * 32,
                "dados": {"justificativa": JUSTIFICATIVA},
            },
            headers=cab,
        )

    assert resposta.status_code == 201, resposta.text
    registro = await _unico(DocumentoV2)
    # Dois avisos (evento registrado e estado alterado) somados ao que a outra requisição gravou.
    assert (registro.estado, registro.sequencia_aviso) == ("cancelado", 102)


# --------------------------------------------------------------------------------------------- /v1


@pytest.mark.parametrize("queda", [False, True], ids=["resposta", "queda"])
async def test_v1_emissao_atrasada_nao_troca_a_autorizacao_da_consulta(
    cliente, tenant, transporte_falso, queda: bool
) -> None:
    cab = tenant["cabecalho"]

    async def sefaz(*, url, corpo: bytes, timeout_s):
        if b"consSitDCe" in corpo:
            return c.ret_cons_sit((await _unico(FiscalDocument)).chave)
        chave = c.chave_do_envio(corpo)
        consulta = await cliente.post(f"/v1/dce/{chave}/consultar", headers=cab)
        assert consulta.json()["autorizado"] is True, consulta.text
        if queda:
            _sem_resposta()
        return c.ret_dce(chave, cstat="452", com_protocolo=False)

    transporte_falso["impl"] = sefaz
    resposta = await cliente.post(
        "/v1/dce/emitir",
        json={"serie": 1, "emissor": c.emissor(), "documento": c.documento()},
        headers=c.com_idempotencia(cab),
    )

    assert resposta.status_code == (504 if queda else 200), resposta.text
    documento = await _unico(FiscalDocument)
    assert (documento.codigo_status, documento.protocolo) == ("100", c.PROTOCOLO)
    atual = (await cliente.get(f"/v1/dce/{documento.chave}", headers=cab)).json()
    assert (atual["cstat"], atual["autorizado"], atual["sem_confirmacao"]) == ("100", True, False)


async def test_v1_sem_resposta_nao_devolve_rotulo_interno_no_cstat(
    cliente, tenant, transporte_falso
) -> None:
    async def cai(*, url, corpo, timeout_s):
        _sem_resposta()

    transporte_falso["impl"] = cai
    resposta = await cliente.post(
        "/v1/dce/emitir",
        json={"serie": 1, "emissor": c.emissor(), "documento": c.documento()},
        headers=c.com_idempotencia(tenant["cabecalho"]),
    )
    assert resposta.status_code == 504

    chave = (await _unico(FiscalDocument)).chave
    atual = (await cliente.get(f"/v1/dce/{chave}", headers=tenant["cabecalho"])).json()
    assert atual["cstat"] is None
    assert (atual["autorizado"], atual["sem_confirmacao"]) == (False, True)


async def test_v1_cancelamento_atrasado_nao_apaga_a_prova_gravada_pela_consulta(
    cliente, tenant, transporte_falso
) -> None:
    """Repetição do cancelamento: enquanto ela espera o 573, a consulta grava o `procEventoDCe`."""
    cab = tenant["cabecalho"]

    async def autoriza(*, url, corpo, timeout_s):
        return c.ret_dce(c.chave_do_envio(corpo))

    transporte_falso["impl"] = autoriza
    emitida = await cliente.post(
        "/v1/dce/emitir",
        json={"serie": 1, "emissor": c.emissor(), "documento": c.documento()},
        headers=c.com_idempotencia(cab),
    )
    chave = emitida.json()["chave"]

    async with GravacaoConcorrente() as outra:

        async def duplicado(*, url, corpo, timeout_s):
            await gravar((await _unico(FiscalDocument)).id, cancelado_em=datetime.now(UTC))
            await outra.segurar(
                (await _unico(NfeEvento)).id,
                NfeEvento,
                cstat="135",
                protocolo_evento=c.PROTOCOLO_EVENTO,
                proc_evento=PROC_EVENTO_CONCORRENTE,
            )
            return c.ret_evento(chave, cstat="573", protocolo=None)

        transporte_falso["impl"] = duplicado
        resposta = await cliente.post(
            f"/v1/dce/{chave}/cancelar", json={"justificativa": JUSTIFICATIVA}, headers=cab
        )

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["comprovado"] is True and resposta.json()["cstat"] == "135"
    evento = await _unico(NfeEvento)
    assert (evento.cstat, evento.proc_evento) == ("135", PROC_EVENTO_CONCORRENTE)


async def test_v1_documento_removido_durante_a_consulta_e_nao_encontrado(
    cliente, tenant, transporte_falso
) -> None:
    cab = tenant["cabecalho"]

    async def cai(*, url, corpo, timeout_s):
        _sem_resposta()

    transporte_falso["impl"] = cai
    await cliente.post(
        "/v1/dce/emitir",
        json={"serie": 1, "emissor": c.emissor(), "documento": c.documento()},
        headers=c.com_idempotencia(cab),
    )
    documento = await _unico(FiscalDocument)

    async def remove(*, url, corpo, timeout_s):
        await remover(documento.id)
        return c.ret_cons_sit(documento.chave)

    transporte_falso["impl"] = remove
    resposta = await cliente.post(f"/v1/dce/{documento.chave}/consultar", headers=cab)

    assert resposta.status_code == 404, resposta.text
    assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"
