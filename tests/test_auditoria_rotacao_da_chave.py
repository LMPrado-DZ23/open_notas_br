"""Trilha escrita por mais de uma chave-mestra: conferida com as anteriores informadas, na ordem em que valeram."""

from __future__ import annotations

import base64
import json

from app.core import auditoria, auditoria_cadeia
from app.core.config import Settings
from scripts import verificar_auditoria
from sqlalchemy import text

ANTIGA, NOVA, OUTRA = (bytes([n]) * 32 for n in (1, 2, 3))


def _conf(chave: bytes, *anteriores: bytes) -> Settings:
    return Settings(
        _env_file=None,
        environment="test",
        master_encryption_key=base64.b64encode(chave).decode(),
        master_encryption_keys_anteriores=" , ".join(
            base64.b64encode(c).decode() for c in anteriores
        ),
    )


async def _eventos(sessao, monkeypatch, chave: bytes, quantos: int) -> None:
    conf = _conf(chave)
    monkeypatch.setattr(auditoria_cadeia, "get_settings", lambda: conf)
    for _ in range(quantos):
        await auditoria.registrar(
            sessao, acao="teste.acao", recurso_tipo="teste", ator="teste", recurso_id="r"
        )
    await sessao.commit()


async def _adulterar(sessao, comando: str) -> None:
    await sessao.execute(text("ALTER TABLE auditoria_eventos DISABLE TRIGGER USER"))
    await sessao.execute(text(comando))
    await sessao.execute(text("ALTER TABLE auditoria_eventos ENABLE TRIGGER USER"))
    await sessao.commit()


async def _quebra(sessao, *anteriores: bytes) -> str | None:
    relatorio = await auditoria_cadeia.verificar(sessao, conf=_conf(NOVA, *anteriores))
    (cadeia,) = relatorio.cadeias
    return cadeia.primeira_quebra and (
        f"{cadeia.primeira_quebra.seq}:{cadeia.primeira_quebra.motivo}"
    )


async def test_trilha_com_rotacao_confere_com_a_chave_anterior(sessao_db, monkeypatch) -> None:
    await _eventos(sessao_db, monkeypatch, ANTIGA, 2)
    await _eventos(sessao_db, monkeypatch, NOVA, 2)
    assert await _quebra(sessao_db) == "1:chave_diferente"
    assert await _quebra(sessao_db, OUTRA) == "1:chave_diferente"
    assert await _quebra(sessao_db, ANTIGA) is None
    assert await _quebra(sessao_db, OUTRA, ANTIGA) is None


async def test_chave_anterior_nao_assina_depois_da_rotacao(sessao_db, monkeypatch) -> None:
    """Quem ficou com a chave velha não acrescenta elo: ela só vale até a primeira assinatura da seguinte."""
    await _eventos(sessao_db, monkeypatch, ANTIGA, 1)
    await _eventos(sessao_db, monkeypatch, NOVA, 1)
    await _eventos(sessao_db, monkeypatch, ANTIGA, 1)
    assert await _quebra(sessao_db, ANTIGA) == "3:chave_fora_da_ordem"


async def test_chaves_informadas_fora_de_ordem_nao_parecem_adulteracao(
    sessao_db, monkeypatch
) -> None:
    for chave in (OUTRA, ANTIGA, NOVA):
        await _eventos(sessao_db, monkeypatch, chave, 1)
    assert await _quebra(sessao_db, OUTRA, ANTIGA) is None
    assert await _quebra(sessao_db, ANTIGA, OUTRA) == "2:chave_fora_da_ordem"
    assert await _quebra(sessao_db, ANTIGA) == "1:chave_diferente"
    # Com a ordem errada, o elo adulterado continua acusando a adulteração, não a ordem.
    await _adulterar(sessao_db, "UPDATE auditoria_eventos SET acao = 'outra' WHERE seq = 2")
    assert await _quebra(sessao_db, ANTIGA, OUTRA) == "2:hash_invalido"
    assert await _quebra(sessao_db, OUTRA, ANTIGA) == "2:hash_invalido"


async def test_alteracao_em_elo_da_chave_anterior_aparece(sessao_db, monkeypatch) -> None:
    await _eventos(sessao_db, monkeypatch, ANTIGA, 2)
    await _eventos(sessao_db, monkeypatch, NOVA, 1)
    await _adulterar(sessao_db, "UPDATE auditoria_eventos SET acao = 'outra' WHERE seq = 2")
    assert await _quebra(sessao_db, ANTIGA) == "2:hash_invalido"


async def test_script_le_as_chaves_anteriores_do_ambiente(sessao_db, monkeypatch, capsys) -> None:
    await _eventos(sessao_db, monkeypatch, ANTIGA, 1)
    await _eventos(sessao_db, monkeypatch, NOVA, 1)
    assert await verificar_auditoria.executar(cadeia_id=None, sessao=sessao_db) == 1
    capsys.readouterr()
    monkeypatch.setattr(auditoria_cadeia, "get_settings", lambda: _conf(NOVA, OUTRA, ANTIGA))
    cadeia = auditoria_cadeia.CADEIA_PLATAFORMA
    assert await verificar_auditoria.executar(cadeia_id=cadeia, sessao=sessao_db) == 0
    saida = capsys.readouterr().out
    assert json.loads(saida)["integra"] is True
    assert not any(base64.b64encode(c).decode() in saida for c in (OUTRA, ANTIGA, NOVA))
