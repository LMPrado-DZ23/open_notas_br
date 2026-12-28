"""Uma venda, uma nota no envio da NFS-e, nacional e municipal: a venda é conferida dentro do serviço que transmite, com a
tentativa já gravada e antes da rede. Vale para a emissão do `/v2`, para a repetição da chave pela v1, para a linha do
lote e da integração e para a retomada do mesmo XML. Autoridades falsas; nada sai da máquina."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from typing import Any

import pytest
from app.contrato_v2 import venda
from app.core import resiliencia
from app.core.catalogo_erros import ErroDeCliente
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.enums import StatusFatura
from app.db.models.invoice import Invoice, InvoiceEvent
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.nfse.emissao_municipal import RPS_SEM_USO
from app.nfse.servico import encerrar_sem_envio
from sqlalchemy import delete, select, update

from tests.test_integracoes import cabecalho as cabecalho_do_tenant
from tests.test_integracoes import pronto
from tests.venda_comum import barrada, referencias_gravadas
from tests.venda_nfse_comum import (
    autorizada,
    cena_municipal,
    cena_nacional,
    fatura_de,
    nfse,
    normal,
    pelo_servico,
    provar,
    sefin,
    sem_resposta,
    tenant,
)

__all__ = ["cena_municipal", "cena_nacional", "nfse", "normal", "pronto", "sefin", "tenant"]


@pytest.fixture(autouse=True)
def _estrito(rede_sem_trava):
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()
    assert rede_sem_trava.avisos == {}


async def _motivo_do_erro_local(fatura: Invoice) -> str:
    async with obter_sessionmaker()() as outra:
        mensagem = await outra.scalar(
            select(InvoiceEvent.mensagem).where(
                InvoiceEvent.invoice_id == fatura.id, InvoiceEvent.tipo == "erro_local"
            )
        )
    assert mensagem is not None
    return str(mensagem)


async def test_segunda_substituta_da_mesma_venda_e_recusada_sem_gravar(nfse) -> None:
    a = await nfse.rejeitada()
    b = await autorizada(nfse, substitui_referencia=a)
    _, segunda = await nfse.emitir(substitui_referencia=a)
    barrada(segunda, b)
    assert await referencias_gravadas() == {a, b}


async def test_irma_sem_nota_nao_barra(nfse) -> None:
    a = await nfse.rejeitada()
    await nfse.rejeitada(substitui_referencia=a)
    await autorizada(nfse, substitui_referencia=a)


async def test_duas_substitutas_ao_mesmo_tempo_so_uma_sai(nfse, monkeypatch) -> None:
    a = await nfse.rejeitada()
    b = await nfse.rejeitada(substitui_referencia=a)
    original = venda.tentativas_da_cadeia
    barreira = asyncio.Barrier(2)

    async def junto(*args, **kwargs):
        lidas = await original(*args, **kwargs)
        with contextlib.suppress(TimeoutError, asyncio.BrokenBarrierError):
            await asyncio.wait_for(barreira.wait(), 2)
        return lidas

    monkeypatch.setattr(venda, "tentativas_da_cadeia", junto)
    enviadas = nfse.enviadas()
    respostas = await asyncio.wait_for(
        asyncio.gather(
            nfse.emitir(substitui_referencia=b),
            nfse.emitir(substitui_referencia=a),
        ),
        60,
    )
    assert sorted(r.status_code for _, r in respostas) == [201, 409], [r.text for _, r in respostas]
    assert nfse.enviadas() == enviadas + 1


async def test_prova_depois_do_commit_barra_antes_do_envio(nfse, monkeypatch) -> None:
    a = await nfse.rejeitada()
    enviadas = nfse.enviadas()
    original = venda.conferir_venda
    gravadas_no_envio: list[set[str]] = []

    async def no_meio(*args, **kwargs):
        gravadas_no_envio.append(await referencias_gravadas())
        await provar(nfse.modelo, a)
        return await original(*args, **kwargs)

    # A primeira conferência é a da entrada, antes do commit: a prova chega na segunda.
    conferir_na_entrada = venda.conferir_venda

    async def da_entrada(*args, **kwargs):
        monkeypatch.setattr(venda, "conferir_venda", no_meio)
        return await conferir_na_entrada(*args, **kwargs)

    monkeypatch.setattr("app.api.v2.nfse.conferir_venda", da_entrada)
    b, resposta = await nfse.emitir(substitui_referencia=a)
    barrada(resposta, a)
    assert nfse.enviadas() == enviadas
    assert gravadas_no_envio == [{a, b}], "conferida depois do commit que gravou a substituta"
    assert (await nfse.ler(b))["estado"] == "erro_envio"
    fatura = await fatura_de(nfse.modelo, b)
    assert fatura.status is StatusFatura.ERRO and a in (fatura.erro or "")
    assert (RPS_SEM_USO in await _motivo_do_erro_local(fatura)) is (nfse.modelo == "nfse-municipal")


async def test_a_retomada_do_mesmo_xml_confere_a_venda(nfse) -> None:
    """B caiu sem resposta, e a autoridade diz que não a conhece. Com a prova de A na mesma venda, o XML de B não vai de
    novo; sem ela, vai."""
    a = await nfse.rejeitada()
    b = await sem_resposta(nfse, substitui_referencia=a)
    enviadas = nfse.enviadas()
    await provar(nfse.modelo, a)
    with pytest.raises(ErroDeCliente) as recusa:
        await pelo_servico(nfse, b)
    assert a in str(recusa.value)
    assert nfse.enviadas() == enviadas
    assert (await fatura_de(nfse.modelo, b)).status is StatusFatura.ERRO
    assert (await nfse.ler(b))["estado"] == "erro_envio"


async def test_a_retomada_sai_quando_a_venda_nao_tem_outra(nfse) -> None:
    a = await nfse.rejeitada()
    b = await sem_resposta(nfse, substitui_referencia=a)
    documento = await pelo_servico(nfse, b)
    assert documento.xml_autorizado
    lida = await nfse.ler(b)
    assert (lida["estado"], lida["outra_nota_da_venda"]) == ("autorizado", None)


async def test_a_raiz_reemitida_fora_do_v2_confere_a_venda(nfse) -> None:
    """A foi recusada e B, que a substitui, está autorizada. A fatura de A mandada de novo pelo serviço (a linha do lote com
    a mesma chave) daria a segunda nota: a raiz da cadeia também é conferida."""
    a = await nfse.rejeitada()
    b = await autorizada(nfse, substitui_referencia=a)
    enviadas = nfse.enviadas()
    with pytest.raises(ErroDeCliente) as recusa:
        await pelo_servico(nfse, a)
    assert b in str(recusa.value)
    assert nfse.enviadas() == enviadas
    assert (await fatura_de(nfse.modelo, a)).status is StatusFatura.ERRO


async def test_a_repeticao_da_chave_pela_v1_confere_a_venda(cena_nacional, sessao_db) -> None:
    """`POST /v1/emissoes` com a `Idempotency-Key` da tentativa retoma a fatura dela: a resposta é o 409 da venda."""
    a = await cena_nacional.rejeitada()
    b = await sem_resposta(cena_nacional, substitui_referencia=a)
    corpo: dict[str, Any] = {"valor": "10.00", "descricao": "Serviço", "ambiente": "homologacao"}
    chave = f"v2:nfse-nacional:{b}"

    async def pela_v1():
        return await cena_nacional.cliente.post(
            "/v1/emissoes",
            json=corpo,
            headers={**cabecalho_do_tenant(cena_nacional.quem), "Idempotency-Key": chave},
        )

    divergente = await pela_v1()
    assert divergente.status_code == 409 and "corpo diferente" in divergente.text
    # O corpo antigo do `/v2` guarda na fatura o mesmo pedido que a v1 aceita: aí a repetição chega à retomada.
    from app.api.v1.emissoes import EmissaoIn, _payload_comparavel

    guardado = _payload_comparavel(EmissaoIn.model_validate(corpo).model_dump(mode="json"))
    await sessao_db.execute(
        update(Invoice).where(Invoice.idempotency_key == chave).values(payload=guardado)
    )
    await sessao_db.commit()
    await provar("nfse-nacional", a)
    enviadas = cena_nacional.enviadas()
    barrada(await pela_v1(), a)
    assert cena_nacional.enviadas() == enviadas


@pytest.mark.parametrize("chave", ["v2:nfse-nacional:nunca-gravada", "nfse-nacional:{b}"])
async def test_a_chave_da_v1_que_imita_a_do_v2_nao_tem_venda(chave, cena_nacional) -> None:
    """A chave é do cliente da v1: parecida com a do `/v2`, não põe a fatura na venda de ninguém."""
    a = await cena_nacional.rejeitada()
    b = await cena_nacional.rejeitada(substitui_referencia=a)
    await provar("nfse-nacional", a)
    async with obter_sessionmaker()() as sessao:
        quem = (await sessao.scalars(select(Tenant))).one()
        fatura = Invoice(tenant_id=quem.id, idempotency_key=chave.format(b=b), payload=None)
        await venda.conferir_fatura_e_soltar(sessao, quem, fatura)


async def test_a_retomada_da_substituicao_fiscal_nao_e_barrada(nfse) -> None:
    """A substituta fiscal troca uma nota da venda: reenviada, não soma outra, mesmo com a prova tardia de A."""
    a = await nfse.rejeitada()
    f = await nfse.substituir(await autorizada(nfse, substitui_referencia=a))
    await provar(nfse.modelo, a)
    fatura = await fatura_de(nfse.modelo, f)
    async with obter_sessionmaker()() as sessao:
        quem = await sessao.get_one(Tenant, fatura.tenant_id)
        await venda.conferir_fatura_e_soltar(sessao, quem, fatura)


async def test_sem_envio_gravado_quem_diz_se_a_tentativa_terminou_e_o_registro(nfse) -> None:
    """A fatura pendente é a do lote que ainda vai sair, e a tentativa que não chegou a ter fatura nada enviou."""
    a = await nfse.rejeitada()
    fatura = await fatura_de(nfse.modelo, a)
    async with obter_sessionmaker()() as sessao:
        registro = (await sessao.scalars(select(DocumentoV2))).one()

        async def situacao(estado: str) -> str | None:
            registro.estado = estado
            return await venda.situacao_na_venda(sessao, registro, ambiente=registro.ambiente)

        daquela = Invoice.id == fatura.id
        for mudanca in (
            update(Invoice).where(daquela).values(status=StatusFatura.PENDENTE),
            delete(Invoice).where(daquela),
        ):
            await sessao.execute(mudanca)
            assert await situacao("rejeitado") is None
            assert await situacao("processando") == "está em processando"


async def test_a_barrada_nao_toca_a_fatura_que_outra_requisicao_concluiu(nfse) -> None:
    a = await autorizada(nfse)
    fatura = await fatura_de(nfse.modelo, a)
    async with obter_sessionmaker()() as sessao:
        quem = await sessao.get_one(Tenant, fatura.tenant_id)
        await encerrar_sem_envio(sessao, quem, fatura.id, uuid.uuid4(), "barrada", requisicao={})
    depois = await fatura_de(nfse.modelo, a)
    assert (depois.status, depois.erro) == (StatusFatura.AUTORIZADA, None)


async def test_a_tentativa_sem_desfecho_nao_e_a_outra_nota(nfse) -> None:
    """Ela barra uma nota nova, mas não há duas notas: `outra_nota_da_venda` só aponta a que está autorizada."""
    a = await nfse.rejeitada()
    b = await autorizada(nfse, substitui_referencia=a)
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(
            update(Invoice)
            .where(Invoice.idempotency_key == f"v2:{nfse.modelo}:{a}")
            .values(status=StatusFatura.PROCESSANDO)
        )
        await sessao.commit()
    assert (await nfse.ler(b))["outra_nota_da_venda"] is None
