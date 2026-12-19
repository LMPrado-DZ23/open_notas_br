"""Rotação da chave-mestra com cada segredo gravado e lido pelo serviço, no PostgreSQL real."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from app.core import auditoria
from app.core.config import Settings, get_settings, reload_settings
from app.core.crypto import Cofre, aad_do_tenant
from app.db.models.consumidor import Consumidor
from app.db.models.contrato_v2 import CredencialNfce
from app.db.models.frete import FreteCredencial
from app.db.models.responsavel_tecnico import CsrtTenant
from app.db.models.tenant import Tenant, TenantCertificate
from app.db.session import obter_sessionmaker
from app.frete import service as frete
from app.nfe import csc
from app.nfe import responsavel_tecnico_servico as responsavel
from app.segredos_selados import INVENTARIO
from app.webhooks import segredo as webhook
from app.webhooks import service as webhooks
from scripts import rotacionar_chave_mestra as rotacao
from sqlalchemy import select, text, update

from tests.apoio_segredos import b64, gravar_todos, lidos, usar_chave
from tests.test_admin_dlq import criar_tenant
from tests.test_contrato_v2_credenciais import CSC
from tests.test_integra_contador_rotas import CHAVE_ADMIN, configuracao

__all__ = ["configuracao"]

ANTIGA, NOVA, TERCEIRA = (bytes([n]) * 32 for n in (1, 2, 3))


@pytest.fixture(autouse=True)
def chave_antiga(monkeypatch) -> Iterator[None]:
    usar_chave(monkeypatch, ANTIGA)
    yield
    monkeypatch.undo()
    reload_settings()


async def _rotacionar(
    sessao, antiga: bytes = ANTIGA, nova: bytes = NOVA, **extra
) -> rotacao.Resultado:
    resultado = await rotacao.rotacionar(sessao, antiga=antiga, nova=nova, **extra)
    await rotacao.verificar(sessao, nova=nova)
    await sessao.commit()
    return resultado


async def _envelopes() -> dict[str, bytes]:
    """Tudo o que está selado, lido do banco por outra conexão."""
    achados = {}
    async with obter_sessionmaker()() as outra:
        for selado in INVENTARIO:
            for linha in (await outra.scalars(select(selado.modelo))).all():
                for coluna in selado.colunas:
                    if getattr(linha, coluna):
                        achados[f"{selado.tabela}.{coluna}/{linha.id}"] = getattr(linha, coluna)
    return achados


async def test_cada_segredo_do_servico_atravessa_a_rotacao(
    cliente, configuracao, sessao_db, monkeypatch
) -> None:
    segredos = await gravar_todos(cliente, sessao_db)
    todas = {f"{s.tabela}.{c}" for s in INVENTARIO for c in s.colunas}
    assert {s.coluna for s in segredos} == todas - {"tenant_certificates.senha_selada"}
    assert set((await lidos(sessao_db, segredos)).values()) == {"ok"}
    antes = await _envelopes()

    resultado = await _rotacionar(sessao_db)

    depois = await _envelopes()
    assert resultado.total == len(antes) == len(depois)
    assert resultado.ja_na_nova == 0
    assert all(depois[onde] != antes[onde] for onde in antes)
    # Com a chave antiga o serviço não abre mais nada; com a nova, abre tudo.
    assert "ok" not in (await lidos(sessao_db, segredos)).values()
    usar_chave(monkeypatch, NOVA)
    assert await lidos(sessao_db, segredos) == {s.coluna: "ok" for s in segredos}


async def _tenant(sessao) -> Tenant:
    tenant = await criar_tenant(sessao, f"rot-{uuid.uuid4().hex[:8]}")
    await sessao.commit()
    return tenant


async def _gravar_csc(sessao, tenant_id: uuid.UUID, chave: bytes, uf: str = "GO") -> CredencialNfce:
    linha = CredencialNfce(
        tenant_id=tenant_id,
        uf=uf,
        ambiente="2",
        id_token="1",
        csc_selado=Cofre(chave).selar(CSC.encode(), aad=csc.aad(tenant_id, uf, "2")),
    )
    sessao.add(linha)
    await sessao.flush()
    return linha


async def test_webhook_do_cadastro_do_tenant_abre_e_o_selado_antes_tambem(
    sessao_db, monkeypatch
) -> None:
    """`POST /v1/tenants` selava sem o propósito no contexto: a entrega não abria o segredo."""
    tenant = await _tenant(sessao_db)
    valor = b"0123456789abcdef" * 4
    tenant.webhook_secret_selado = Cofre(ANTIGA).selar(valor, aad=aad_do_tenant(tenant.id))
    await sessao_db.commit()
    assert webhooks.obter_segredo(tenant) == valor

    await _rotacionar(sessao_db)
    usar_chave(monkeypatch, NOVA)
    await sessao_db.refresh(tenant)
    # A rotação já deixa no contexto certo.
    assert Cofre(NOVA).abrir(tenant.webhook_secret_selado, aad=webhook.aad(tenant)) == valor
    assert webhooks.obter_segredo(tenant) == valor


async def test_envelope_de_outro_proposito_nao_passa_por_segredo_de_webhook(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    for conteudo in (b"\x00\x00\x00\x03pfx", b"0123456789abcdef" * 4 + b"0"):
        tenant.webhook_secret_selado = Cofre(ANTIGA).selar(conteudo, aad=aad_do_tenant(tenant.id))
        with pytest.raises(rotacao.ErroDeCriptografia):
            webhooks.obter_segredo(tenant)
    consumidor = (await sessao_db.scalars(select(Consumidor))).first()
    consumidor.webhook_secret_selado = Cofre(ANTIGA).selar(
        b"0123456789abcdef" * 4, aad=aad_do_tenant(consumidor.id)
    )
    with pytest.raises(rotacao.ErroDeCriptografia):
        webhooks.obter_segredo(consumidor)
    await sessao_db.rollback()


@pytest.mark.parametrize("selado", INVENTARIO, ids=lambda s: s.tabela)
async def test_uma_linha_ilegivel_aborta_tudo_e_diz_onde(
    cliente, configuracao, sessao_db, monkeypatch, capsys, selado
) -> None:
    await gravar_todos(cliente, sessao_db)
    coluna = selado.colunas[0]
    linha = (
        await sessao_db.scalars(
            select(selado.modelo).where(getattr(selado.modelo, coluna).is_not(None))
        )
    ).first()
    linha_id = linha.id
    estranho = Cofre(b"\x09" * 32).selar(b"conteudo-secreto", aad=selado.aad(linha))
    await sessao_db.execute(
        update(selado.modelo).where(selado.modelo.id == linha_id).values({coluna: estranho})
    )
    await sessao_db.commit()
    antes = await _envelopes()

    monkeypatch.setenv("MASTER_ENCRYPTION_KEY_NOVA", b64(NOVA))
    assert await rotacao.executar() == 1

    erro = capsys.readouterr().err
    assert f"{selado.tabela}.{coluna} id={linha_id}" in erro
    assert "Nada foi gravado" in erro
    for segredo in ("conteudo-secreto", estranho.hex(), repr(estranho), b64(ANTIGA), b64(NOVA)):
        assert segredo not in erro
    assert await _envelopes() == antes


async def test_segredo_com_commit_pendente_e_alcancado(sessao_db) -> None:
    """A escrita que já começou termina primeiro; a rotação espera por ela e a lê."""
    tenant_id = (await _tenant(sessao_db)).id
    fabrica = obter_sessionmaker()
    async with fabrica() as escritora, fabrica() as da_rotacao:
        await _gravar_csc(escritora, tenant_id, ANTIGA)
        tarefa = asyncio.create_task(_rotacionar(da_rotacao))
        await _esperar_trava(sessao_db)
        assert not tarefa.done()
        await escritora.commit()
        resultado = await asyncio.wait_for(tarefa, 30)
    assert resultado.por_tabela["credenciais_nfce"] == 1


async def _esperar_trava(sessao) -> None:
    for _ in range(200):
        espera = await sessao.scalar(
            text(
                "SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
                "WHERE d.datname = current_database() AND NOT l.granted"
            )
        )
        await sessao.commit()
        if espera:
            return
        await asyncio.sleep(0.05)
    pytest.fail("ninguém ficou esperando a trava")


async def test_segredo_gravado_durante_a_rotacao_espera_e_a_segunda_passada_o_alcanca(
    sessao_db, monkeypatch, capsys
) -> None:
    """O serviço que ficou no ar com a chave antiga: a escrita só entra depois, e `--conferir` a acusa."""
    tenant_id = (await _tenant(sessao_db)).id
    fabrica = obter_sessionmaker()

    async def api_com_a_chave_antiga() -> uuid.UUID:
        async with fabrica() as escritora:
            linha = await _gravar_csc(escritora, tenant_id, ANTIGA)
            await escritora.commit()
            return linha.id

    async with fabrica() as da_rotacao:
        primeira = await rotacao.rotacionar(da_rotacao, antiga=ANTIGA, nova=NOVA)
        tarefa = asyncio.create_task(api_com_a_chave_antiga())
        await _esperar_trava(sessao_db)
        assert not tarefa.done(), "a escrita tem de esperar a rotação"
        await rotacao.verificar(da_rotacao, nova=NOVA)
        await da_rotacao.commit()
    linha_id = await asyncio.wait_for(tarefa, 30)
    assert primeira.por_tabela["credenciais_nfce"] == 0

    usar_chave(monkeypatch, NOVA)
    assert await rotacao.executar_conferencia() == 1
    saida = capsys.readouterr()
    assert f"credenciais_nfce.csc_selado id={linha_id}" in saida.err
    assert "1 não" in saida.out

    usar_chave(monkeypatch, ANTIGA)
    monkeypatch.setenv("MASTER_ENCRYPTION_KEY_NOVA", b64(NOVA))
    assert await rotacao.executar() == 0
    usar_chave(monkeypatch, NOVA)
    assert await rotacao.executar_conferencia() == 0
    aberto = await csc.do_cofre(sessao_db, tenant_id=tenant_id, uf="GO", tp_amb="2")
    assert aberto.valor == CSC


async def test_verificacao_le_o_banco_e_nao_a_memoria(sessao_db) -> None:
    """A conferência final é o que impede o commit de um envelope que a chave nova não abre."""
    tenant_id = (await _tenant(sessao_db)).id
    linha = await _gravar_csc(sessao_db, tenant_id, NOVA)
    assert await rotacao.verificar(sessao_db, nova=NOVA) == 1
    await sessao_db.execute(
        text("UPDATE credenciais_nfce SET csc_selado = :envelope"),
        {"envelope": Cofre(ANTIGA).selar(CSC.encode(), aad=csc.aad(tenant_id, "GO", "2"))},
    )
    with pytest.raises(rotacao.EnvelopeIlegivel, match=str(linha.id)):
        await rotacao.verificar(sessao_db, nova=NOVA)


async def test_quem_travou_a_linha_para_gravar_termina_antes_sem_impasse(sessao_db) -> None:
    """`SELECT ... FOR UPDATE` e depois `UPDATE`, como a gravação do CSC e a renovação do frete."""
    tenant_id = (await _tenant(sessao_db)).id
    linha_id = (await _gravar_csc(sessao_db, tenant_id, ANTIGA)).id
    await sessao_db.commit()
    renovado = Cofre(ANTIGA).selar(b"CSC-RENOVADO-0123", aad=csc.aad(tenant_id, "GO", "2"))
    fabrica = obter_sessionmaker()
    async with fabrica() as api, fabrica() as da_rotacao:
        linha = (
            await api.scalars(
                select(CredencialNfce).where(CredencialNfce.id == linha_id).with_for_update()
            )
        ).one()
        tarefa = asyncio.create_task(_rotacionar(da_rotacao))
        await _esperar_trava(sessao_db)
        linha.csc_selado = renovado
        async with asyncio.timeout(20):
            await api.commit()
            resultado = await tarefa
    assert resultado.por_tabela["credenciais_nfce"] == 1
    gravada = await sessao_db.get(CredencialNfce, linha_id, populate_existing=True)
    aberto = Cofre(NOVA).abrir(gravada.csc_selado, aad=csc.aad(tenant_id, "GO", "2"))
    assert aberto == b"CSC-RENOVADO-0123"


async def test_leitura_nao_espera_a_rotacao(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _gravar_csc(sessao_db, tenant.id, ANTIGA)
    await sessao_db.commit()
    async with obter_sessionmaker()() as da_rotacao:
        await rotacao.rotacionar(da_rotacao, antiga=ANTIGA, nova=NOVA)
        async with asyncio.timeout(10):
            lido = await csc.do_cofre(sessao_db, tenant_id=tenant.id, uf="GO", tp_amb="2")
        assert lido.valor == CSC
        await da_rotacao.rollback()


async def test_escrita_que_nao_termina_nao_prende_a_rotacao(sessao_db, monkeypatch, capsys) -> None:
    tenant_id = (await _tenant(sessao_db)).id
    monkeypatch.setattr(rotacao, "ESPERA_DA_TRAVA", "200ms")
    monkeypatch.setenv("MASTER_ENCRYPTION_KEY_NOVA", b64(NOVA))
    async with obter_sessionmaker()() as escritora:
        await _gravar_csc(escritora, tenant_id, ANTIGA)
        async with asyncio.timeout(20):  # bem antes do `statement_timeout`, que também a soltaria
            assert await rotacao.executar() == 1
        await escritora.rollback()
    assert "Pare a API e o worker" in capsys.readouterr().err


async def test_o_que_a_rotacao_antiga_deixou_para_tras_e_recuperado(sessao_db) -> None:
    """Quem rotacionou A -> B -> C com o script antigo tem sobras em A e em B, e o resto em C."""
    tenant = await _tenant(sessao_db)
    for uf, chave in (("GO", ANTIGA), ("SP", NOVA), ("RJ", TERCEIRA)):
        await _gravar_csc(sessao_db, tenant.id, chave, uf)
    await sessao_db.commit()
    with pytest.raises(rotacao.EnvelopeIlegivel):
        await rotacao.rotacionar(sessao_db, antiga=NOVA, nova=TERCEIRA)
    await sessao_db.rollback()

    resultado = await _rotacionar(sessao_db, NOVA, TERCEIRA, anteriores=(ANTIGA, TERCEIRA))

    assert (resultado.total, resultado.ja_na_nova) == (2, 1)
    assert (await rotacao.conferir(sessao_db, chave=TERCEIRA)).abertos == 3


async def test_csrt_em_uso_nao_muda_com_a_rotacao(sessao_db, monkeypatch) -> None:
    """O CSRT em uso é o último gravado (`updated_at`): a re-selagem não é gravação do tenant."""
    tenant_id = (await _tenant(sessao_db)).id
    agora = datetime.now(UTC)
    for id_csrt, idade in (("02", 5), ("01", 1)):
        valor = f"CSRT{id_csrt}ABCDEFGHIJKLMNOP".encode()
        aad = responsavel.aad(tenant_id, "GO", id_csrt)
        sessao_db.add(
            CsrtTenant(
                tenant_id=tenant_id,
                uf="GO",
                id_csrt=id_csrt,
                csrt_selado=Cofre(ANTIGA).selar(valor, aad=aad),
                updated_at=agora - timedelta(days=idade),
            )
        )
    await sessao_db.commit()
    consulta = select(CsrtTenant).execution_options(populate_existing=True)
    antes = {c.id_csrt: c.updated_at for c in await sessao_db.scalars(consulta)}

    await _rotacionar(sessao_db)

    depois = (await sessao_db.scalars(consulta)).all()
    assert {c.id_csrt: c.updated_at for c in depois} == antes
    assert responsavel.em_uso(depois)["GO"].id_csrt == "01"


async def test_frete_revogado_nao_aborta(sessao_db) -> None:
    """`revogar` troca o token por `b""`: não é envelope."""
    tenant_id = (await _tenant(sessao_db)).id
    sessao_db.add(FreteCredencial(tenant_id=tenant_id, access_token_selado=b"", ativo=False))
    await sessao_db.commit()
    resultado = await _rotacionar(sessao_db)
    assert resultado.total == 0


async def test_senha_selada_de_linha_antiga_tambem_rotaciona(sessao_db) -> None:
    tenant_id = (await _tenant(sessao_db)).id
    aad = aad_do_tenant(tenant_id)
    sessao_db.add(
        TenantCertificate(
            tenant_id=tenant_id,
            apelido="antigo",
            fingerprint_sha256="a" * 64,
            pfx_selado=Cofre(ANTIGA).selar(b"pfx", aad=aad),
            senha_selada=Cofre(ANTIGA).selar(b"senha", aad=aad),
            ativo=True,
        )
    )
    await sessao_db.commit()
    await _rotacionar(sessao_db)
    linha = (await sessao_db.scalars(select(TenantCertificate))).one()
    await sessao_db.refresh(linha)
    assert Cofre(NOVA).abrir(linha.senha_selada, aad=aad) == b"senha"


async def test_linha_de_comando(sessao_db, monkeypatch, capsys) -> None:
    await _gravar_csc(sessao_db, (await _tenant(sessao_db)).id, ANTIGA)
    await sessao_db.commit()
    chamadas: list[str] = []

    async def rotacionar() -> int:
        chamadas.append("rotacionar")
        return 0

    async def conferir() -> int:
        chamadas.append("conferir")
        return 1

    monkeypatch.setenv("MASTER_ENCRYPTION_KEY_NOVA", b64(NOVA))
    assert await rotacao.executar() == 0
    saida = capsys.readouterr().out
    assert "credenciais_nfce: 1 campo(s)" in saida and "1 reaberto(s)" in saida
    assert b64(NOVA) not in saida and CSC not in saida

    monkeypatch.setenv("MASTER_ENCRYPTION_KEY", "curta")
    assert await rotacao.executar_conferencia() == 2
    assert "curta" not in capsys.readouterr().err
    monkeypatch.setattr(rotacao, "executar", rotacionar)
    monkeypatch.setattr(rotacao, "executar_conferencia", conferir)
    assert await asyncio.to_thread(rotacao.main, []) == 0
    assert await asyncio.to_thread(rotacao.main, ["--conferir"]) == 1
    assert chamadas == ["rotacionar", "conferir"]


# -- usos derivados da chave-mestra que não são envelope ----------------------------------------------------------------


def test_state_do_frete_em_andamento_deixa_de_valer(monkeypatch) -> None:
    """Assinado com a chave-mestra, vale 15 minutos: depois da rotação o lojista refaz a autorização."""
    tenant_id = uuid.uuid4()
    state = frete.gerar_estado(tenant_id)
    assert frete.ler_estado(state) == tenant_id
    usar_chave(monkeypatch, NOVA, ANTIGA)
    with pytest.raises(frete.EstadoInvalido):
        frete.ler_estado(state)


async def test_endpoint_de_integridade_aceita_a_chave_anterior(
    cliente, configuracao, sessao_db, monkeypatch
) -> None:
    async def auditar() -> None:
        await auditoria.registrar(sessao_db, acao="teste", recurso_tipo="teste", ator="teste")
        await sessao_db.commit()

    async def integra() -> bool:
        resposta = await cliente.get(
            "/v1/admin/auditoria/integridade", headers={"X-Admin-Key": CHAVE_ADMIN}
        )
        assert resposta.status_code == 200, resposta.text
        return bool(resposta.json()["integra"])

    await auditar()
    usar_chave(monkeypatch, NOVA)
    await auditar()
    assert not await integra()
    usar_chave(monkeypatch, NOVA, ANTIGA)
    assert await integra()


async def test_api_com_chave_anterior_malformada_nao_sobe(monkeypatch) -> None:
    from app.main import lifespan
    from fastapi import FastAPI

    conf = Settings(_env_file=None, environment="test", master_encryption_keys_anteriores="curta")
    monkeypatch.setattr("app.main.get_settings", lambda: conf)
    monkeypatch.setattr("app.main.configurar_logging", lambda *a, **k: None)
    with pytest.raises(ValueError, match="MASTER_ENCRYPTION_KEYS_ANTERIORES"):
        async with lifespan(FastAPI()):
            pytest.fail("a aplicação não podia chegar a servir")


def test_chave_anterior_malformada_e_recusada_sem_aparecer() -> None:
    conf = Settings(_env_file=None, environment="test", master_encryption_keys_anteriores="curta")
    with pytest.raises(ValueError, match="MASTER_ENCRYPTION_KEYS_ANTERIORES") as erro:
        conf.master_keys_anteriores()
    assert "curta" not in str(erro.value)
    vazia = Settings(_env_file=None, environment="test", master_encryption_keys_anteriores=" , ")
    assert vazia.master_keys_anteriores() == ()
    assert get_settings().master_keys_anteriores() == ()
