"""Uma venda, uma nota quando a tentativa rejeitada volta ao autorizador: a transmissão posterior de novo, o EPEC de novo e
o reenvio pela v1. O registro do `/v2` continua `rejeitado` (ou `erro_envio`) durante a rede; quem diz que o documento pode
estar valendo é o que foi gravado antes do envio, e vale também se o processo cair no meio. Nada sai da máquina."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from app.api.v1 import contingencia as rotas_v1
from app.contrato_v2.venda import REENVIADA_SEM_DESFECHO, situacao_na_venda
from app.core import resiliencia
from app.db.models.contingencia import STATUS_PENDENTE, DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2
from app.db.session import obter_sessionmaker
from sqlalchemy import select, text, update

from tests import contrato_v2_transportes_comum as transportes
from tests.contingencia_v2_comum import (
    Autoridade,
    cadastrar_endpoints,
    cai,
    corpo_em_contingencia,
    emitir,
    epec,
    rota,
)
from tests.contrato_v2_comum import pedido
from tests.venda_comum import barrada, referencias_gravadas, registro_de
from tests.venda_contingencia_comum import MODELOS, Cena, ProcessoCaiu, montar


@pytest.fixture(autouse=True)
def _estrito(rede_sem_trava):
    yield
    assert rede_sem_trava.avisos == {}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


@pytest.fixture(params=MODELOS)
async def cena(request, cliente, sessao_db, transporte_falso, tenant_pronto) -> Cena:
    return await montar(cliente, sessao_db, transporte_falso, tenant_pronto, request.param)


@pytest.fixture
async def sefaz(tenant_pronto, transporte_falso, sessao_db) -> Autoridade:
    await cadastrar_endpoints(sessao_db)
    dublê = Autoridade()
    transporte_falso["impl"] = dublê
    return dublê


async def _reserva_vencida() -> None:
    """O relógio passou do prazo da reserva: nenhum envio daquele processo ainda pode estar na rede."""
    async with obter_sessionmaker()() as outra:
        await outra.execute(
            text(
                "UPDATE documentos_contingencia SET proxima_tentativa = proxima_tentativa "
                "- interval '1 day'"
            )
        )
        await outra.commit()


async def _linha_de(referencia: str) -> DocumentoContingencia:
    registro = await registro_de(referencia)
    assert registro is not None
    async with obter_sessionmaker()() as outra:
        linha = await outra.scalar(
            select(DocumentoContingencia).where(
                DocumentoContingencia.fiscal_document_id == registro.fiscal_document_id
            )
        )
        assert linha is not None
        return linha


async def test_a_rejeitada_em_retransmissao_barra_a_irma(cena) -> None:
    a, b = await cena.irma_rejeitada()
    visto: dict[str, Any] = {}

    async def irma() -> None:
        visto["b"] = await registro_de(b)
        _, visto["resposta"] = await cena.emitir(substitui_referencia=a)

    cena.durante = irma
    antes = cena.envios
    final = (await cena.acao(b, "regularizar")).json()
    assert (visto["b"].estado, final["estado"]) == ("rejeitado", "autorizado")
    barrada(visto["resposta"], b)
    assert cena.envios == antes + 1, "só a retransmissão foi ao autorizador"
    assert await referencias_gravadas() == {a, b}
    _, depois = await cena.emitir(substitui_referencia=a)
    barrada(depois, b)


async def test_a_marca_do_reenvio_e_lida_do_banco_e_nao_da_sessao(
    cliente, sessao_db, transporte_falso, tenant_pronto
) -> None:
    """A requisição pode ter lido a linha antes de esperar pela trava da venda: vale a que o outro processo gravou."""
    cena = await montar(cliente, sessao_db, transporte_falso, tenant_pronto, "nfcom")
    _, b = await cena.irma_rejeitada()
    lida = await _linha_de(b)
    async with obter_sessionmaker()() as db:
        registro = await db.scalar(select(DocumentoV2).where(DocumentoV2.referencia == b))
        na_sessao = await db.get(DocumentoContingencia, lida.id)
        assert registro is not None and na_sessao is not None
        assert await situacao_na_venda(db, registro, ambiente=registro.ambiente) is None
        async with obter_sessionmaker()() as outra:
            await outra.execute(
                update(DocumentoContingencia)
                .where(DocumentoContingencia.id == lida.id)
                .values(status=STATUS_PENDENTE)
            )
            await outra.commit()
        situacao = await situacao_na_venda(db, registro, ambiente=registro.ambiente)
    assert situacao == REENVIADA_SEM_DESFECHO


async def test_a_retransmissao_nao_sai_com_a_irma_na_rede_nem_autorizada(cena) -> None:
    a, b = await cena.irma_rejeitada()
    visto: dict[str, Any] = {}

    async def retransmitir() -> None:
        visto["na_rede"] = await cena.acao(b, "regularizar")

    cena.durante = retransmitir
    antes = cena.envios
    c, resposta = await cena.emitir(substitui_referencia=a)
    assert resposta.json()["estado"] == "autorizado", resposta.text
    barrada(visto["na_rede"], c)
    barrada(await cena.acao(b, "regularizar"), c)
    assert cena.envios == antes + 1, "a barrada não vai ao autorizador"
    lida = await cena.ler(b)
    assert (lida["estado"], lida["contingencia"]["situacao"]) == ("rejeitado", "rejeitada")
    assert lida["rejeicao"]["cStat"]


async def test_a_queda_do_processo_na_retransmissao_continua_barrando_ate_a_prova(cena) -> None:
    """O autorizador recebeu e o processo caiu: a irmã não sai, nem depois de a reserva vencer. A reconsulta acha a prova."""
    a, b = await cena.irma_rejeitada()
    await cena.cair_no_reenvio(b, recebido=True)
    antes = cena.envios
    _, na_reserva = await cena.emitir(substitui_referencia=a)
    barrada(na_reserva, b)
    await _reserva_vencida()
    _, vencida = await cena.emitir(substitui_referencia=a)
    barrada(vencida, b)

    achada = (await cena.acao(b, "reconsultar")).json()
    assert achada["estado"] == "autorizado" and achada["prova"], achada
    _, depois = await cena.emitir(substitui_referencia=a)
    barrada(depois, b)
    assert cena.envios == antes


async def test_a_reconsulta_que_nao_acha_o_reenvio_solta_a_venda(cena) -> None:
    """O processo caiu antes de o autorizador receber: o 217 só vale com a reserva vencida, e devolve a linha à recusa."""
    a, b = await cena.irma_rejeitada()
    recusa = (await cena.ler(b))["rejeicao"]
    if cena.modelo not in ("nfe", "nfce", *transportes.MODELOS):
        cena.autoridade.chave = (await cena.ler(b))["chave"]
    await cena.cair_no_reenvio(b, recebido=False)
    cedo = await cena.acao(b, "reconsultar")
    assert cedo.status_code == 200, cedo.text
    _, resposta = await cena.emitir(substitui_referencia=a)
    barrada(resposta, b)

    await _reserva_vencida()
    lida = (await cena.acao(b, "reconsultar")).json()
    assert (lida["estado"], lida["rejeicao"]) == ("rejeitado", recusa)
    linha = await _linha_de(b)
    assert (linha.status, linha.ultimo_cstat, linha.ultimo_motivo, linha.proxima_tentativa) == (
        "rejeitada",
        recusa["cStat"],
        recusa["xMotivo"],
        None,
    )
    _, nova = await cena.emitir(substitui_referencia=a)
    assert nova.json()["estado"] == "autorizado", nova.text


async def test_a_raiz_retransmitida_enxerga_a_substituta(cena, monkeypatch) -> None:
    """A raiz não substitui ninguém, e mesmo assim é conferida: a substituta entrou entre a marca e a conferência."""
    cena.recusar()
    a, resposta = await cena.emitir(offline=True)
    assert resposta.json()["estado"] == "em_contingencia", resposta.text
    assert (await cena.acao(a, "regularizar")).json()["estado"] == "rejeitado"
    cena.autorizar()
    c = uuid.uuid4().hex
    original = rotas_v1.conferir_documento_e_soltar

    async def depois_da_substituta(*args: Any) -> None:
        registro = await registro_de(a)
        assert registro is not None
        async with obter_sessionmaker()() as outra:
            outra.add(
                DocumentoV2(
                    tenant_id=registro.tenant_id,
                    modelo=registro.modelo,
                    referencia=c,
                    hash_pedido="0" * 64,
                    substitui_referencia=a,
                    ambiente=registro.ambiente,
                    estado="processando",
                    calculo=registro.calculo,
                )
            )
            await outra.commit()
        await original(*args)

    monkeypatch.setattr(rotas_v1, "conferir_documento_e_soltar", depois_da_substituta)
    antes = cena.envios
    barrada(await cena.acao(a, "regularizar"), c)
    assert cena.envios == antes


@pytest.mark.parametrize("modelo", ["nfe", "nfcom", "dce"])
async def test_a_denegada_nao_e_retransmitida(
    modelo, cliente, sessao_db, transporte_falso, tenant_pronto
) -> None:
    """A denegação é definitiva: o número fica com ela, e o mesmo XML não volta ao autorizador."""
    cena = await montar(cliente, sessao_db, transporte_falso, tenant_pronto, modelo)
    ref, _ = await cena.emitir(offline=True)
    cena.recusar("301")
    assert (await cena.acao(ref, "regularizar")).json()["estado"] == "denegado"
    cena.autorizar()
    antes = cena.envios
    recusada = await cena.acao(ref, "regularizar")
    assert recusada.status_code == 409, recusada.text
    assert recusada.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    _, nova = await cena.emitir(substitui_referencia=ref)
    assert nova.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL", nova.text
    assert cena.envios == antes


async def _epec_recusado(cliente, tenant, sefaz) -> str:
    sefaz.evento = epec("142", None)
    corpo = corpo_em_contingencia("nfe", "4")
    emitida = await emitir(cliente, tenant, "nfe", corpo)
    assert emitida.json()["estado"] == "rejeitado", emitida.text
    sefaz.evento = epec()
    ref: str = corpo["referencia"]
    return ref


async def _substituir(cliente, tenant, referencia: str):
    corpo = pedido(ambiente="homologacao", substitui_referencia=referencia)
    return await emitir(cliente, tenant, "nfe", corpo)


async def test_o_epec_recusado_que_volta_a_rede_barra_a_nova_nota(
    cliente, tenant_pronto, sefaz, transporte_falso
) -> None:
    ref = await _epec_recusado(cliente, tenant_pronto, sefaz)
    visto: list[Any] = []

    async def no_meio(**envio: Any) -> bytes:
        if not visto:
            visto.append(None)
            visto[0] = await _substituir(cliente, tenant_pronto, ref)
        return await sefaz(**envio)

    transporte_falso["impl"] = no_meio
    registrado = await rota(cliente, tenant_pronto, "nfe", ref, "/regularizar")
    assert registrado.json()["estado"] == "em_contingencia", registrado.text
    assert visto[0].status_code == 409
    assert visto[0].json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
    assert sefaz.quantas("envio") == 0


async def test_o_epec_recusado_que_volta_sem_resposta_fica_incerto(
    cliente, tenant_pronto, sefaz
) -> None:
    """A segunda resposta se perdeu: o EPEC pode estar registrado, e a recusa anterior deixou de ser o desfecho."""
    ref = await _epec_recusado(cliente, tenant_pronto, sefaz)
    sefaz.evento = cai
    assert (await rota(cliente, tenant_pronto, "nfe", ref, "/regularizar")).status_code == 504
    lida = (await rota(cliente, tenant_pronto, "nfe", ref)).json()
    assert (lida["estado"], lida["contingencia"]["situacao"]) == ("situacao_incerta", "pendente")
    assert lida["contingencia"]["epec"]["cStat"] is None
    assert (await _substituir(cliente, tenant_pronto, ref)).status_code == 409
    sefaz.evento = epec()
    assert (await rota(cliente, tenant_pronto, "nfe", ref, "/regularizar")).json()["estado"] == (
        "em_contingencia"
    )


@pytest.mark.parametrize("registrado", [True, False])
async def test_a_queda_do_processo_no_epec_barra_ate_a_reconsulta(
    registrado, cliente, tenant_pronto, sefaz
) -> None:
    ref = await _epec_recusado(cliente, tenant_pronto, sefaz)
    recusa = (await rota(cliente, tenant_pronto, "nfe", ref)).json()["rejeicao"]

    def morre(_corpo: bytes) -> bytes:
        raise ProcessoCaiu

    sefaz.evento = morre
    with pytest.raises(BaseExceptionGroup):
        await rota(cliente, tenant_pronto, "nfe", ref, "/regularizar")
    assert (await rota(cliente, tenant_pronto, "nfe", ref, "/reconsultar")).status_code == 200
    assert (await _substituir(cliente, tenant_pronto, ref)).status_code == 409
    await _reserva_vencida()
    assert (await _substituir(cliente, tenant_pronto, ref)).status_code == 409

    if registrado:
        sefaz.consulta = sefaz.com_epec
    lida = (await rota(cliente, tenant_pronto, "nfe", ref, "/reconsultar")).json()
    if registrado:
        assert lida["estado"] == "em_contingencia" and lida["contingencia"]["epec"]["nProt"]
        assert (await _substituir(cliente, tenant_pronto, ref)).status_code == 409
        return
    assert (lida["estado"], lida["rejeicao"]) == ("rejeitado", recusa)
    linha = await _linha_de(ref)
    assert (linha.epec_cstat, linha.epec_motivo, linha.proxima_tentativa) == (
        recusa["cStat"],
        recusa["xMotivo"],
        None,
    )
    assert (await _substituir(cliente, tenant_pronto, ref)).json()["estado"] == "autorizado"
