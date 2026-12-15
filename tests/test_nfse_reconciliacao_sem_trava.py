"""Reconciliação nacional da NFS-e: a pergunta à SEFIN vem antes, a trava vem depois.

Regra do projeto (`app/db/documento_travado.py`): trava não atravessa a rede. A reconciliação lia a fatura com
`FOR UPDATE` e consultava a DPS e a NFS-e com a linha travada. Agora consulta sem trava e relê a fatura travada para
gravar; duas reconciliações simultâneas podem perguntar as duas, e só a primeira grava.

Contra PostgreSQL real, duas sessões; só a SEFIN é o dublê. A chamada à SEFIN roda em thread (`em_thread`), e a sonda
volta ao loop do teste (`run_coroutine_threadsafe`) para perguntar ao banco, de uma sessão à parte, se a fatura está
travada naquele instante.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from typing import Any

from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.nfse import servico as emissao_service
from app.nfse.adapter import RespostaEmissao
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from tests.test_reconciliacao_emissao import _ambiguo, _preparar, _travar_em_processando

CHAVE_NFSE = "35526000000000000000000000000000000000000000000001"


def _nfse() -> RespostaEmissao:
    return RespostaEmissao(
        chave_acesso=CHAVE_NFSE,
        nfse_xml=b'<NFSe xmlns="http://www.sped.fazenda.gov.br/nfse" versao="1.01"><cStat>100</cStat></NFSe>',
        codigo_status="100",
    )


async def _fatura_travada(invoice_id: uuid.UUID) -> bool:
    """`FOR UPDATE NOWAIT` de uma sessão à parte: a fatura está travada por outra transação agora?"""
    async with obter_sessionmaker()() as sessao:
        try:
            await sessao.execute(
                select(Invoice.id).where(Invoice.id == invoice_id).with_for_update(nowait=True)
            )
        except DBAPIError:
            return True
        finally:
            await sessao.rollback()
    return False


class SefinDuble:
    """SEFIN que acha a DPS. `parar` segura a consulta da DPS até o teste liberar; `sonda` roda durante a rede."""

    def __init__(self, *, parar: bool = False, sonda=None, loop=None) -> None:
        self.parar = parar
        self.sonda = sonda
        self.loop = loop
        self.dentro = threading.Event()
        self.liberar = threading.Event()
        self.achados: list[Any] = []
        self.consultas = 0

    def consultar_dps(self, id_dps: str) -> str:
        self.consultas += 1
        if self.sonda is not None:
            self.achados.append(asyncio.run_coroutine_threadsafe(self.sonda(), self.loop).result())
        if self.parar:
            self.dentro.set()
            assert self.liberar.wait(timeout=30), "o teste não liberou a consulta"
        return CHAVE_NFSE

    def consultar_nfse(self, chave: str) -> RespostaEmissao:
        if self.sonda is not None:
            self.achados.append(asyncio.run_coroutine_threadsafe(self.sonda(), self.loop).result())
        return _nfse()

    def fechar(self) -> None:
        return None


async def _em_processando(cliente, app_teste, sessao_db, monkeypatch) -> tuple[Tenant, uuid.UUID]:
    dados = await _preparar(cliente, app_teste)
    _ambiguo(monkeypatch, acha_dps=False)
    await _travar_em_processando(cliente, dados)
    fatura = await sessao_db.scalar(
        select(Invoice).where(Invoice.tenant_id == uuid.UUID(dados["id"]))
    )
    assert fatura is not None and fatura.status is StatusFatura.PROCESSANDO
    tenant = await sessao_db.get(Tenant, uuid.UUID(dados["id"]))
    assert tenant is not None
    return tenant, fatura.id


async def _reconciliar(
    tenant_id: uuid.UUID, invoice_id: uuid.UUID, sefin: SefinDuble
) -> StatusFatura:
    """Uma reconciliação na própria sessão e transação; devolve o status com que ela terminou."""
    async with obter_sessionmaker()() as sessao:
        tenant = await sessao.get(Tenant, tenant_id)
        assert tenant is not None
        fatura = await emissao_service.reconciliar_emissao(
            sessao, tenant=tenant, invoice_id=invoice_id, adapter=sefin
        )
        status = fatura.status
        await sessao.commit()
        return status


async def test_a_fatura_nao_fica_travada_durante_a_consulta_a_sefin(
    cliente, app_teste, sessao_db, monkeypatch
) -> None:
    tenant, invoice_id = await _em_processando(cliente, app_teste, sessao_db, monkeypatch)
    sefin = SefinDuble(sonda=lambda: _fatura_travada(invoice_id), loop=asyncio.get_running_loop())

    status = await _reconciliar(tenant.id, invoice_id, sefin)

    assert sefin.achados == [False, False], "a fatura estava travada durante a consulta à SEFIN"
    assert status is StatusFatura.AUTORIZADA


async def test_duas_reconciliacoes_simultaneas_gravam_um_documento(
    cliente, app_teste, sessao_db, monkeypatch
) -> None:
    tenant, invoice_id = await _em_processando(cliente, app_teste, sessao_db, monkeypatch)
    lenta = SefinDuble(parar=True)
    rapida = SefinDuble()

    primeira = asyncio.create_task(_reconciliar(tenant.id, invoice_id, lenta))
    while not lenta.dentro.is_set():
        await asyncio.sleep(0.01)
    # Com a primeira parada na rede, a segunda não espera trava nenhuma: pergunta, grava e termina.
    segunda = await _reconciliar(tenant.id, invoice_id, rapida)
    assert segunda is StatusFatura.AUTORIZADA
    lenta.liberar.set()
    atrasada = await primeira

    # A resposta atrasada da primeira encontra a nota gravada e devolve o que está gravado, sem segundo documento.
    assert atrasada is StatusFatura.AUTORIZADA
    assert (lenta.consultas, rapida.consultas) == (1, 1)
    sessao_db.expire_all()
    documentos = (
        (
            await sessao_db.execute(
                select(FiscalDocument).where(FiscalDocument.invoice_id == invoice_id)
            )
        )
        .scalars()
        .all()
    )
    assert len(documentos) == 1
    assert documentos[0].chave == CHAVE_NFSE
