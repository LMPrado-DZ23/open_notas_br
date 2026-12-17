"""NFGas: resposta atrasada não degrada o que outra requisição gravou, nota cancelada não sai como autorizada e o
`cstat` devolvido ao cliente é sempre o do autorizador (nunca o rótulo interno `SEM_CONF`).

Duas sessões reais no PostgreSQL e transporte simulado: durante a chamada de rede, outra requisição (ou outra
sessão) grava a autorização, o cancelamento ou a prova do evento, e só então a resposta chega a quem esperava.
É o núcleo comum (`app.dfe_servicos`) que é provado aqui, pela NFGas.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.session import obter_sessionmaker
from app.dfe_servicos.autorizacao import montar_proc
from app.nfgas.perfil import PERFIL
from sqlalchemy import select

from tests import nfgas_comum as c
from tests import test_nfgas_v2 as v2
from tests.disputa import GravacaoConcorrente, gravar, remover
from tests.idempotencia_comum import com_chave
from tests.test_nfgas_vinculacao import PGTO

JUSTIFICATIVA = "Fatura emitida em duplicidade"
FAULT = (
    b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body><soap:Fault>'
    b"<soap:Reason><soap:Text>recusado</soap:Text></soap:Reason></soap:Fault></soap:Body></soap:Envelope>"
)
PROC_EVENTO_CONCORRENTE = "<procEventoNFGas>prova gravada pela outra requisicao</procEventoNFGas>"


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


async def _unico(modelo):
    async with obter_sessionmaker()() as outra:
        return (await outra.scalars(select(modelo))).one()


async def _proc_autorizado(documento: FiscalDocument) -> str:
    """`nfgasProc` válido no XSD com o protocolo de teste, como a consulta o gravaria."""
    prot = c.prot_nfgas(documento.chave).replace("<protNFGas ", f'<protNFGas xmlns="{c.NS}" ', 1)
    return montar_proc(PERFIL, documento.xml_assinado.encode(), prot.encode()).decode()


def _sem_resposta():
    raise TimeoutError("sem resposta")


async def _emitir_v1(cliente, tenant):
    return await cliente.post(
        "/v1/nfgas/emitir",
        json={"serie": 1, "dhEmi": c.DH_EMI, "emitente": c.emitente(), "documento": c.documento()},
        headers=com_chave(tenant["cabecalho"]),
    )


# --------------------------------------------------------------------------------------------- /v2


@pytest.mark.parametrize("final", ["autorizado", "cancelado"])
@pytest.mark.parametrize(
    ("desfecho", "status"), [("resposta", 201), ("queda", 504), ("fault", 502)]
)
async def test_v2_emissao_atrasada_nao_muda_o_estado_que_a_reconsulta_fechou(
    cliente, tenant, transporte_falso, desfecho: str, status: int, final: str
) -> None:
    cab = tenant["cabecalho"]
    corpo = v2.pedido(ambiente="homologacao")
    rota = f"/v2/nfgas/documentos/{corpo['referencia']}"

    async def sefaz(*, url, corpo: bytes, timeout_s):
        if b"consSitNFGas" in corpo:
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
        return c.ret_nfgas(chave, cstat="539", com_protocolo=False)

    transporte_falso["impl"] = sefaz
    resposta = await v2._emitir(cliente, tenant, corpo)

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
    corpo = v2.pedido(ambiente="homologacao")

    async def cai(*, url, corpo, timeout_s):
        _sem_resposta()

    transporte_falso["impl"] = cai
    assert (await v2._emitir(cliente, tenant, corpo)).status_code == 504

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
            f"/v2/nfgas/documentos/{corpo['referencia']}/reconsultar", headers=cab
        )

    assert resposta.status_code == 200, resposta.text
    atual = await cliente.get(f"/v2/nfgas/documentos/{corpo['referencia']}", headers=cab)
    assert atual.json()["estado"] == final
    assert atual.json()["rejeicao"] is None


async def test_v2_reconsulta_101_sem_o_evento_nao_devolve_autorizado_nem_cancelado(
    cliente, tenant, transporte_falso
) -> None:
    """Consulta 101 com o `protNFGas` da autorização, sem o evento do cancelamento: a prova da autorização é
    gravada, e o estado é `situacao_incerta` (nem autorizado, nem cancelado)."""
    cab = tenant["cabecalho"]
    corpo = v2.pedido(ambiente="homologacao")

    async def cai(*, url, corpo, timeout_s):
        _sem_resposta()

    transporte_falso["impl"] = cai
    assert (await v2._emitir(cliente, tenant, corpo)).status_code == 504

    async def cancelada(*, url, corpo, timeout_s):
        return c.ret_cons_sit((await _unico(FiscalDocument)).chave, cstat="101")

    transporte_falso["impl"] = cancelada
    resposta = await cliente.post(
        f"/v2/nfgas/documentos/{corpo['referencia']}/reconsultar", headers=cab
    )

    assert resposta.json()["estado"] == "situacao_incerta", resposta.text
    assert resposta.json()["prova"]["nProt"] == c.PROTOCOLO
    # Incerta não aceita cancelamento novo nem volta a `autorizado` numa reconsulta seguinte.
    evento = await v2._evento(
        cliente, tenant, corpo["referencia"], "cancelamento", v2.JUSTIFICATIVA, "c" * 32
    )
    assert evento.status_code == 409 and evento.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"


# --------------------------------------------------------------------------------------------- /v1


@pytest.mark.parametrize("queda", [False, True], ids=["resposta", "queda"])
async def test_v1_emissao_atrasada_nao_troca_a_autorizacao_da_consulta(
    cliente, tenant, transporte_falso, queda: bool
) -> None:
    cab = tenant["cabecalho"]

    async def sefaz(*, url, corpo: bytes, timeout_s):
        if b"consSitNFGas" in corpo:
            return c.ret_cons_sit((await _unico(FiscalDocument)).chave)
        chave = c.chave_do_envio(corpo)
        consulta = await cliente.post(f"/v1/nfgas/{chave}/consultar", headers=cab)
        assert consulta.json()["autorizado"] is True, consulta.text
        if queda:
            _sem_resposta()
        return c.ret_nfgas(chave, cstat="539", com_protocolo=False)

    transporte_falso["impl"] = sefaz
    resposta = await _emitir_v1(cliente, tenant)

    assert resposta.status_code == (504 if queda else 200), resposta.text
    documento = await _unico(FiscalDocument)
    assert (documento.codigo_status, documento.protocolo) == ("100", c.PROTOCOLO)
    atual = (await cliente.get(f"/v1/nfgas/{documento.chave}", headers=cab)).json()
    assert (atual["cstat"], atual["autorizado"], atual["sem_confirmacao"]) == ("100", True, False)


async def test_v1_sem_resposta_nao_devolve_rotulo_interno_no_cstat(
    cliente, tenant, transporte_falso
) -> None:
    async def cai(*, url, corpo, timeout_s):
        _sem_resposta()

    transporte_falso["impl"] = cai
    assert (await _emitir_v1(cliente, tenant)).status_code == 504

    chave = (await _unico(FiscalDocument)).chave
    atual = (await cliente.get(f"/v1/nfgas/{chave}", headers=tenant["cabecalho"])).json()
    assert atual["cstat"] is None
    assert (atual["autorizado"], atual["sem_confirmacao"]) == (False, True)


async def test_v1_cancelamento_atrasado_nao_apaga_a_prova_gravada_pela_consulta(
    cliente, tenant, transporte_falso
) -> None:
    """Repetição do cancelamento: enquanto ela espera o 631, a consulta grava o `procEventoNFGas`."""
    cab = tenant["cabecalho"]

    async def autoriza(*, url, corpo, timeout_s):
        return c.ret_nfgas(c.chave_do_envio(corpo))

    transporte_falso["impl"] = autoriza
    chave = (await _emitir_v1(cliente, tenant)).json()["chave"]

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
            return c.ret_do_evento_enviado(corpo, cstat="631", protocolo=None)

        transporte_falso["impl"] = duplicado
        resposta = await cliente.post(
            f"/v1/nfgas/{chave}/cancelar", json={"justificativa": JUSTIFICATIVA}, headers=cab
        )

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["comprovado"] is True and resposta.json()["cstat"] == "135"
    evento = await _unico(NfeEvento)
    assert (evento.cstat, evento.proc_evento) == ("135", PROC_EVENTO_CONCORRENTE)


@pytest.mark.parametrize("rota", ["vincular-pagamento", "cancelar-vinculacao"])
async def test_v1_vinculacao_atrasada_nao_apaga_a_prova_gravada_pela_consulta(
    cliente, tenant, transporte_falso, rota: str
) -> None:
    """Pedido que espera o retorno de 110300/110301 enquanto outra requisição grava a prova do mesmo evento."""
    cab = tenant["cabecalho"]

    async def autoriza(*, url, corpo, timeout_s):
        if b"eventoNFGas" in corpo:
            return c.ret_do_evento_enviado(corpo)
        return c.ret_nfgas(c.chave_do_envio(corpo))

    transporte_falso["impl"] = autoriza
    chave = (await _emitir_v1(cliente, tenant)).json()["chave"]
    if rota == "cancelar-vinculacao":
        # Há uma vinculação registrada (protocolo do retorno de teste) para o 110301 se apoiar.
        vinculo = await cliente.post(
            f"/v1/nfgas/{chave}/vincular-pagamento", json={"pgto": PGTO}, headers=cab
        )
        assert vinculo.json()["comprovado"] is True
        corpo_pedido = {"protocolo_vinculacao": c.PROTOCOLO_EVENTO}
    else:
        corpo_pedido = {"pgto": PGTO}
    esperado = 2 if rota == "cancelar-vinculacao" else 1

    async with GravacaoConcorrente() as outra:

        async def concorrente(*, url, corpo, timeout_s):
            async with obter_sessionmaker()() as leitura:
                alvo = (
                    await leitura.scalars(select(NfeEvento).where(NfeEvento.proc_evento.is_(None)))
                ).one()
            await outra.segurar(
                alvo.id,
                NfeEvento,
                cstat="135",
                protocolo_evento=c.PROTOCOLO_EVENTO,
                proc_evento=PROC_EVENTO_CONCORRENTE,
            )
            return c.ret_do_evento_enviado(corpo)

        transporte_falso["impl"] = concorrente
        resposta = await cliente.post(f"/v1/nfgas/{chave}/{rota}", json=corpo_pedido, headers=cab)

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["duplicado"] is True and resposta.json()["comprovado"] is True
    async with obter_sessionmaker()() as leitura:
        registros = (await leitura.scalars(select(NfeEvento))).all()
    assert len(registros) == esperado
    assert PROC_EVENTO_CONCORRENTE in {r.proc_evento for r in registros}


async def test_v1_documento_removido_durante_a_consulta_e_nao_encontrado(
    cliente, tenant, transporte_falso
) -> None:
    cab = tenant["cabecalho"]

    async def cai(*, url, corpo, timeout_s):
        _sem_resposta()

    transporte_falso["impl"] = cai
    await _emitir_v1(cliente, tenant)
    documento = await _unico(FiscalDocument)

    async def remove(*, url, corpo, timeout_s):
        await remover(documento.id)
        return c.ret_cons_sit(documento.chave)

    transporte_falso["impl"] = remove
    resposta = await cliente.post(f"/v1/nfgas/{documento.chave}/consultar", headers=cab)

    assert resposta.status_code == 404, resposta.text
    assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"
