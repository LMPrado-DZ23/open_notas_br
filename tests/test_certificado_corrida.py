"""Reprodução: dois uploads do mesmo certificado colidem em `uq_tenant_certificates_tenant_fingerprint`.

`registrar` consulta `por_fingerprint` e, se não achar, insere. Sem trava, dois uploads simultâneos do
mesmo A1 não veem a linha um do outro (READ COMMITTED) e tentam inserir a mesma fingerprint: a segunda
espera a transação da primeira e, quando ela commita, viola a constraint — 500 em vez do 409 de
duplicado.

Prova determinística: A insere sem commitar; B tenta o mesmo certificado e fica esperando a trava (o teste
vê a espera, sem `sleep`); A commita e B encontra o duplicado.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from app.certificates import service as certificados
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from sqlalchemy.exc import IntegrityError

from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.trava_controlada import controlar_trava


@pytest.fixture
async def tenant_cert(sessao_db) -> Tenant:
    tenant = Tenant(
        slug=f"cert-{uuid.uuid4().hex[:8]}",
        nome="Cert LTDA",
        api_key_prefix="cert",
        api_key_hash="2" * 16,
    )
    sessao_db.add(tenant)
    await sessao_db.commit()
    return tenant


async def test_uploads_simultaneos_do_mesmo_certificado(tenant_cert, monkeypatch) -> None:
    # Sem relógio: B espera a trava sem prazo, e A só commita depois de ver B esperando.
    trava = controlar_trava(monkeypatch)
    pfx = gerar_pfx()
    senha = SENHA.decode()

    async def registrar(sessao, apelido: str) -> str:
        try:
            await certificados.registrar(
                sessao, tenant_cert.id, apelido=apelido, pfx=pfx, senha=senha
            )
            return "ok"
        except certificados.CertificadoDuplicado:
            return "duplicado"
        except IntegrityError:
            await sessao.rollback()
            return "IntegrityError"

    fabrica = obter_sessionmaker()
    async with fabrica() as a, fabrica() as b:
        primeiro = await registrar(a, "a1-a")  # insere, ainda sem commit

        tarefa_b = asyncio.create_task(registrar(b, "a1-b"))
        await trava.ate_ficar_ocupada(tarefa_b)
        await a.commit()  # libera a trava

        segundo = await tarefa_b
        if segundo == "duplicado":
            await b.rollback()

    assert primeiro == "ok"
    assert segundo == "duplicado", f"o segundo upload não virou 409 de duplicado: {segundo}"
