"""A trilha de auditoria guarda o resumo da chave de idempotência, nunca o texto: ele pode trazer nome ou CPF.

Pela rota do `/v2`, em todo modelo com simulador, e na gravação, que é o ponto por onde toda rota passa.
"""

from __future__ import annotations

import json
import uuid

import pytest
from app.core import auditoria
from app.core.auditoria_cadeia import resumo_do_chamador, verificar
from app.db.models.auditoria import AuditoriaEvento
from sqlalchemy import select

from tests.test_cancelamento_pendente import PEDIDOS, _Documento

CHAVE = "Maria Silva 111.444.777-35"


@pytest.mark.parametrize("modelo", sorted(PEDIDOS))
async def test_v2_grava_o_resumo_da_referencia_e_da_idempotencia(
    modelo, cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    documento = _Documento(cliente, tenant_pronto, modelo)
    await documento.emitir()
    cancelado = await documento.pedir(idempotencia=CHAVE)
    assert cancelado.status_code == 201, cancelado.text

    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    trilha = list(
        await sessao_db.scalars(
            select(AuditoriaEvento).where(AuditoriaEvento.tenant_id == tenant_id)
        )
    )
    texto = json.dumps([[e.recurso_id, e.detalhe, e.resultado, e.ator] for e in trilha])
    assert "Maria" not in texto and "111.444.777-35" not in texto
    assert documento.referencia not in texto
    gravadas = {(e.detalhe or {}).get("idempotency_key") for e in trilha} - {None}
    # Nem todo modelo audita a chave nas duas operações; o que audita é sempre o resumo.
    assert gravadas and gravadas <= {
        resumo_do_chamador(tenant_id, documento.referencia),
        resumo_do_chamador(tenant_id, CHAVE),
    }


async def test_gravacao_resume_a_chave_e_a_cadeia_confere(sessao_db, tenant_pronto) -> None:
    tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
    for _ in range(2):
        await auditoria.registrar(
            sessao_db,
            acao="teste",
            recurso_tipo="teste",
            ator="teste",
            tenant_id=tenant_id,
            detalhe={"idempotency_key": CHAVE, "chave": "1"},
        )
    sem_chave = await auditoria.registrar(
        sessao_db,
        acao="teste",
        recurso_tipo="teste",
        ator="teste",
        tenant_id=tenant_id,
        detalhe={"chave": "1", "idempotency_key": None},
    )
    await sessao_db.commit()
    assert sem_chave.detalhe == {"chave": "1"}
    resumos = [
        e.detalhe["idempotency_key"]
        for e in await sessao_db.scalars(
            select(AuditoriaEvento).where(AuditoriaEvento.acao == "teste")
        )
        if "idempotency_key" in e.detalhe
    ]
    assert resumos == [resumo_do_chamador(tenant_id, CHAVE)] * 2, "o mesmo pedido se correlaciona"
    assert (await verificar(sessao_db)).integra
