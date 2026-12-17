"""Cota de emissão na `/v1` do BP-e, do BP-e TM e do BP-e TA: a mesma da NF-e (`COTA_EXCEDIDA` e `LIMITADOR_INDISPONIVEL`).

A repetição pela `Idempotency-Key` só devolve o gravado: não gasta a cota e não é barrada por ela (um retry legítimo depois
de a cota esgotar continua devolvendo o bilhete). A cota vem antes da produção, do número, do certificado e da rede.
"""

from __future__ import annotations

import pytest
from app.api.v1 import nfe_emissao
from app.core.cota_emissao import EmissaoCota
from app.core.ratelimit import Limitador
from app.db.models.bpe import NumeracaoBPe
from app.db.models.invoice import FiscalDocument, Invoice
from sqlalchemy import func, select

from tests import bpe_comum as c
from tests import bpe_variantes as v
from tests.test_bpe_idempotencia import VARIANTES, _autoriza, _chave, _emitir
from tests.test_cota_emissao import StorageQueCai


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


@pytest.fixture
def com_cota(app_teste):
    def colocar(cota: EmissaoCota) -> None:
        app_teste.dependency_overrides[nfe_emissao.obter_cota] = lambda: cota

    yield colocar
    app_teste.dependency_overrides.pop(nfe_emissao.obter_cota, None)


async def _contagens(sessao_db) -> tuple[int, int, int]:
    sessao_db.expire_all()
    return tuple(  # type: ignore[return-value]
        [
            await sessao_db.scalar(select(func.count()).select_from(tabela))
            for tabela in (FiscalDocument, Invoice, NumeracaoBPe)
        ]
    )


@VARIANTES
async def test_cota_excedida_vira_429_antes_de_numero_certificado_e_rede(
    cliente, tenant, transporte_falso, sessao_db, com_cota, monkeypatch, var
) -> None:
    from app.bpe import servico

    com_cota(EmissaoCota.padrao(limite=1))
    enviados: list[dict] = []
    _autoriza(transporte_falso, enviados)
    primeira = await _emitir(cliente, tenant, var, _chave())
    assert primeira.status_code == 200, primeira.text
    antes = await _contagens(sessao_db)

    abertos: list[str] = []
    original = servico.certificado_do_emitente

    async def espia(*args, **kwargs):
        abertos.append("certificado")
        return await original(*args, **kwargs)

    monkeypatch.setattr(servico, "certificado_do_emitente", espia)
    segunda = await _emitir(cliente, tenant, var, _chave())

    assert segunda.status_code == 429, segunda.text
    assert segunda.json()["codigo"] == "COTA_EXCEDIDA" and segunda.json()["retryable"] is True
    assert "tente de novo" in segunda.json()["detail"]
    assert abertos == [] and len(enviados) == 1 and await _contagens(sessao_db) == antes


@VARIANTES
async def test_limitador_fora_vira_503_falhando_fechado(
    cliente, tenant, transporte_falso, sessao_db, com_cota, var
) -> None:
    com_cota(
        EmissaoCota(
            Limitador(StorageQueCai(), limite=10, janela_s=60, prefixo="t:", falha_fechada=True)
        )
    )
    enviados: list[dict] = []
    _autoriza(transporte_falso, enviados)

    resposta = await _emitir(cliente, tenant, var, _chave())

    assert resposta.status_code == 503
    assert resposta.json()["codigo"] == "LIMITADOR_INDISPONIVEL"
    assert "falhar fechada" in resposta.json()["detail"]
    assert enviados == [] and await _contagens(sessao_db) == (0, 0, 0)


@VARIANTES
async def test_repeticao_nao_gasta_a_cota_nem_e_barrada_por_ela(
    cliente, tenant, transporte_falso, sessao_db, com_cota, var
) -> None:
    com_cota(EmissaoCota.padrao(limite=2))
    enviados: list[dict] = []
    _autoriza(transporte_falso, enviados)
    chave = _chave()

    primeira = await _emitir(cliente, tenant, var, chave)
    repeticoes = [await _emitir(cliente, tenant, var, chave) for _ in range(4)]
    # A cota ainda tem 1: as 4 repetições não gastaram nenhuma.
    segunda = await _emitir(cliente, tenant, var, _chave())
    # Esgotada, a repetição continua devolvendo o bilhete (retry legítimo) e a emissão nova é barrada.
    depois = await _emitir(cliente, tenant, var, chave)
    terceira = await _emitir(cliente, tenant, var, _chave())

    assert primeira.status_code == 200
    assert all(r.status_code == 200 and r.json()["ja_existia"] for r in repeticoes)
    assert segunda.status_code == 200 and segunda.json()["ja_existia"] is False
    assert depois.status_code == 200 and depois.json()["ja_existia"] is True
    assert terceira.status_code == 429 and terceira.json()["codigo"] == "COTA_EXCEDIDA"
    assert len(enviados) == 2 and (await _contagens(sessao_db))[:2] == (2, 2)
