"""A trilha do uso do A1 sobrevive ao rollback da requisição e não trava contra quem a chamou (PostgreSQL real)."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from app.certificates import service as certificados
from app.certificates.cofre import selar_pfx
from app.core import auditoria, auditoria_cadeia
from app.core.config import get_settings
from app.core.crypto import ErroDeCriptografia
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.certificado_uso import CertificadoUso
from app.db.models.tenant import TenantCertificate
from app.db.session import obter_sessionmaker
from app.nfe.transporte_tenant import certificado_para_conexao
from sqlalchemy import select, update

from tests.test_admin_dlq import criar_tenant
from tests.test_certificado_usos import _tenant_com_certificado, cabecalho
from tests.test_fase2_certificado import SENHA, gerar_pfx

#: Acima disso é impasse: cada abertura leva milissegundos.
LIMITE_S = 15


async def _usos() -> list[tuple[str, bool, str | None]]:
    async with obter_sessionmaker()() as outra:
        linhas = await outra.execute(
            select(CertificadoUso.operacao, CertificadoUso.sucesso, CertificadoUso.erro_tipo)
        )
        return [tuple(linha) for linha in linhas.all()]


async def _acoes() -> list[str]:
    async with obter_sessionmaker()() as outra:
        return list(await outra.scalars(select(AuditoriaEvento.acao).order_by(AuditoriaEvento.seq)))


async def _registro(sessao, *, pfx_selado: bytes | None = None) -> TenantCertificate:
    tenant = await criar_tenant(sessao, f"trilha-{uuid.uuid4().hex[:8]}")
    registro = TenantCertificate(
        tenant_id=tenant.id,
        apelido="a1",
        cnpj="11222333000181",
        fingerprint_sha256="f" * 64,
        pfx_selado=pfx_selado
        or selar_pfx(
            gerar_pfx(), tenant_id=tenant.id, chave=get_settings().master_key(), senha=SENHA
        ),
        ativo=True,
    )
    sessao.add(registro)
    await sessao.commit()
    return registro


async def _auditar(sessao, tenant_id: uuid.UUID) -> None:
    await auditoria.registrar(
        sessao, acao="teste.antes", recurso_tipo="teste", ator="teste", tenant_id=tenant_id
    )


async def test_falha_ao_abrir_fica_registrada_depois_do_rollback_da_rota(
    cliente, sessao_db
) -> None:
    tenant = await _tenant_com_certificado(cliente, "uso-rollback", "5200258", "GO")
    await sessao_db.execute(update(TenantCertificate).values(pfx_selado=b"envelope-invalido"))
    await sessao_db.commit()

    resposta = await cliente.post(
        "/v1/emissoes",
        json={"idempotency_key": "uso-rb-01", "valor": "10.00", "descricao": "Servico"},
        headers=cabecalho(tenant),
    )

    assert resposta.status_code == 422, resposta.text
    assert await _usos() == [("emissao", False, "ErroDeCriptografia")]


@pytest.mark.parametrize("auditou_antes", [False, True])
async def test_falha_sobrevive_ao_rollback_de_quem_chamou(sessao_db, auditou_antes) -> None:
    registro = await _registro(sessao_db, pfx_selado=b"envelope-invalido")
    if auditou_antes:
        await _auditar(sessao_db, registro.tenant_id)

    async with asyncio.timeout(LIMITE_S):
        with pytest.raises(ErroDeCriptografia):
            await certificados.abrir_para_uso(sessao_db, registro, operacao="assinatura")
    await sessao_db.rollback()

    assert await _usos() == [("assinatura", False, "ErroDeCriptografia")]


async def test_sucesso_continua_na_transacao_de_quem_chamou(sessao_db) -> None:
    registro = await _registro(sessao_db)
    await certificados.abrir_para_uso(sessao_db, registro, operacao="assinatura")
    await sessao_db.rollback()
    assert await _usos() == []
    # A conferência aconteceu: a trilha dela é à parte e fica.
    assert await _acoes() == ["certificado.conferencia_uso"]


@pytest.mark.parametrize("caminho", ["assinatura", "conexao"])
async def test_quem_ja_auditou_abre_o_certificado_sem_impasse(sessao_db, caminho) -> None:
    """A cabeça da cadeia está travada pela transação de quem chama, e a revogação sai indeterminada."""
    registro = await _registro(sessao_db)
    await _auditar(sessao_db, registro.tenant_id)
    assert await auditoria_cadeia.segura_cabeca(sessao_db)

    async with asyncio.timeout(LIMITE_S):
        if caminho == "assinatura":
            await certificados.abrir_para_uso(sessao_db, registro, operacao="assinatura")
        else:
            await certificado_para_conexao(sessao_db, registro.tenant_id)
    await sessao_db.commit()

    assert await _acoes() == ["teste.antes", "certificado.conferencia_uso"]
    assert (await auditoria_cadeia.verificar(sessao_db)).integra


async def test_a_parte_so_usa_a_transacao_de_quem_chama_quando_ela_segura_a_cadeia(
    sessao_db,
) -> None:
    registro = await _registro(sessao_db)
    tenant_id = registro.tenant_id
    assert not await auditoria_cadeia.segura_cabeca(sessao_db)
    assert not sessao_db.in_transaction(), "perguntar não abre transação"
    await sessao_db.execute(select(auditoria_cadeia.AuditoriaCadeia))
    assert not await auditoria_cadeia.segura_cabeca(sessao_db)  # ler a cabeça não a trava

    campos = {"recurso_tipo": "teste", "ator": "teste", "tenant_id": tenant_id}
    await auditoria.registrar_a_parte(sessao_db, acao="teste.fato", **campos)
    await sessao_db.rollback()
    assert await _acoes() == ["teste.fato"]


async def test_uso_na_conexao_sobrevive_ao_rollback(sessao_db) -> None:
    registro = await _registro(sessao_db)
    await certificado_para_conexao(sessao_db, registro.tenant_id, operacao="transmissao")
    await sessao_db.rollback()
    assert await _usos() == [("transmissao", True, None)]
