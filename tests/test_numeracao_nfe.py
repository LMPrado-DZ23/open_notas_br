"""Numeração de NF-e: sequência por emitente, modelo, série e ambiente, sem duplicar nem pular.

O que estes testes provam:

- a primeira reserva devolve 1 e a seguinte 2 (contrato do contador);
- **dois contextos de banco concorrentes** recebem números distintos — é a razão de existir a tabela;
- séries e modelos diferentes têm sequências independentes (a SEFAZ controla faixa por série/modelo);
- tenants diferentes não compartilham contador;
- a leitura (`proximo`) não reserva;
- argumentos inválidos falham alto em vez de gerar número torto.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from app.db.models.numeracao import NumeracaoIdentidade
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.nfe import numeracao
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

pytestmark = pytest.mark.asyncio

CNPJ = "11222333000181"


async def _tenant(sessao_db) -> uuid.UUID:
    """Tenant real: a FK da tabela de numeração exige linha em `tenants`."""
    slug = f"num-{uuid.uuid4().hex[:8]}"
    tenant = Tenant(
        slug=slug,
        nome=f"Tenant {slug}",
        api_key_prefix=slug[:8],
        api_key_hash=f"hash-{slug}"[:16].ljust(16, "0"),
    )
    sessao_db.add(tenant)
    await sessao_db.flush()
    # Commit: os testes de concorrência reservam em OUTRA conexão, e a FK só vê o tenant depois do commit.
    await sessao_db.commit()
    return tenant.id


async def test_primeira_reserva_e_um_e_a_seguinte_dois(sessao_db) -> None:
    tenant_id = await _tenant(sessao_db)

    primeira = await numeracao.reservar(sessao_db, tenant_id, emitente=CNPJ, ambiente="2")
    segunda = await numeracao.reservar(sessao_db, tenant_id, emitente=CNPJ, ambiente="2")
    await sessao_db.commit()

    assert (primeira, segunda) == (1, 2)


async def test_dois_contextos_de_banco_nao_repetem_numero(sessao_db) -> None:
    """Mutação que derruba: trocar a reserva por `max(numero)+1` — os dois recebem o mesmo número."""
    tenant_id = await _tenant(sessao_db)
    fabrica = obter_sessionmaker()

    async def reservar_em_contexto_proprio() -> int:
        async with fabrica() as sessao:
            numero = await numeracao.reservar(sessao, tenant_id, emitente=CNPJ, ambiente="2")
            await sessao.commit()
            return numero

    primeiro, segundo = await asyncio.gather(
        reservar_em_contexto_proprio(), reservar_em_contexto_proprio()
    )

    assert primeiro != segundo, "dois contextos receberam o mesmo número de NF-e"
    assert {primeiro, segundo} == {1, 2}

    valor = await sessao_db.scalar(
        select(NumeracaoIdentidade.proximo_numero).where(NumeracaoIdentidade.tenant_id == tenant_id)
    )
    assert valor == 3


async def test_serie_e_modelo_tem_sequencias_proprias(sessao_db) -> None:
    tenant_id = await _tenant(sessao_db)

    assert (
        await numeracao.reservar(
            sessao_db, tenant_id, emitente=CNPJ, ambiente="2", serie=1, modelo=55
        )
        == 1
    )
    assert (
        await numeracao.reservar(
            sessao_db, tenant_id, emitente=CNPJ, ambiente="2", serie=2, modelo=55
        )
        == 1
    )
    assert (
        await numeracao.reservar(
            sessao_db, tenant_id, emitente=CNPJ, ambiente="2", serie=1, modelo=65
        )
        == 1
    )
    assert (
        await numeracao.reservar(
            sessao_db, tenant_id, emitente=CNPJ, ambiente="2", serie=1, modelo=55
        )
        == 2
    )
    await sessao_db.commit()


async def test_tenants_nao_compartilham_contador(sessao_db) -> None:
    um = await _tenant(sessao_db)
    outro = await _tenant(sessao_db)

    assert await numeracao.reservar(sessao_db, um, emitente=CNPJ, ambiente="2") == 1
    assert await numeracao.reservar(sessao_db, outro, emitente=CNPJ, ambiente="2") == 1
    assert await numeracao.reservar(sessao_db, um, emitente=CNPJ, ambiente="2") == 2
    await sessao_db.commit()


async def test_proximo_nao_reserva(sessao_db) -> None:
    tenant_id = await _tenant(sessao_db)

    assert await numeracao.proximo(sessao_db, tenant_id, emitente=CNPJ, ambiente="2") == 1
    assert await numeracao.proximo(sessao_db, tenant_id, emitente=CNPJ, ambiente="2") == 1
    assert await numeracao.reservar(sessao_db, tenant_id, emitente=CNPJ, ambiente="2") == 1
    assert await numeracao.proximo(sessao_db, tenant_id, emitente=CNPJ, ambiente="2") == 2
    await sessao_db.commit()


async def test_rollback_devolve_o_numero(sessao_db) -> None:
    """Número reservado por emissão que não aconteceu não pode virar buraco na sequência."""
    tenant_id = await _tenant(sessao_db)

    await numeracao.reservar(sessao_db, tenant_id, emitente=CNPJ, ambiente="2")
    await sessao_db.rollback()
    await sessao_db.execute(
        delete(NumeracaoIdentidade).where(NumeracaoIdentidade.tenant_id == tenant_id)
    )
    await sessao_db.commit()

    assert await numeracao.reservar(sessao_db, tenant_id, emitente=CNPJ, ambiente="2") == 1
    await sessao_db.commit()


@pytest.mark.parametrize(("serie", "modelo"), [(1, 0), (1, 56)])
async def test_parametros_invalidos_falham_alto(sessao_db, serie: int, modelo: int) -> None:
    tenant_id = await _tenant(sessao_db)
    with pytest.raises(IntegrityError):
        await numeracao.reservar(
            sessao_db, tenant_id, emitente=CNPJ, ambiente="2", serie=serie, modelo=modelo
        )


async def test_modelo_da_numeracao_e_o_codigo_do_documento_na_chave() -> None:
    """Códigos do campo `mod` (MOC 7.0, CT-e 4.00 e MDF-e 3.00): trocar um mistura a sequência de dois documentos."""
    assert (
        numeracao.MODELO_NFE,
        numeracao.MODELO_NFCE,
        numeracao.MODELO_CTE,
        numeracao.MODELO_MDFE,
    ) == (55, 65, 57, 58)


async def test_reserva_sem_serie_nem_modelo_e_da_nfe_serie_1(sessao_db) -> None:
    tenant_id = await _tenant(sessao_db)
    await numeracao.reservar(sessao_db, tenant_id, emitente=CNPJ, ambiente="2")
    assert (
        await numeracao.proximo(
            sessao_db, tenant_id, emitente=CNPJ, ambiente="2", serie=1, modelo=55
        )
        == 2
    )
    assert await numeracao.proximo(sessao_db, tenant_id, emitente=CNPJ, ambiente="2") == 2
