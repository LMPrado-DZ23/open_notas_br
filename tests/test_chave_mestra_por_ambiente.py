"""A chave pública de desenvolvimento só vale em `development` e `test` (A03 da fila histórica).

Em qualquer outro ambiente (`staging`, `production`) a API e o worker não sobem sem `MASTER_ENCRYPTION_KEY` própria:
selar certificado A1 com uma chave que está no repositório é o mesmo que não selar.
"""

from __future__ import annotations

import base64
import hashlib
from typing import Any

import pytest
from app.core.config import Settings
from app.worker import main as worker
from fastapi import FastAPI

CHAVE_PUBLICA_DE_DESENVOLVIMENTO = hashlib.sha256(
    b"open_notas_br:chave-de-desenvolvimento:nao-use-em-producao"
).digest()
CHAVE = base64.b64encode(b"k" * 32).decode()


@pytest.mark.parametrize("ambiente", ["development", "test"])
def test_desenvolvimento_e_teste_seguem_com_a_chave_publica(ambiente: Any) -> None:
    conf = Settings(environment=ambiente, master_encryption_key="")
    assert conf.master_key() == CHAVE_PUBLICA_DE_DESENVOLVIMENTO


@pytest.mark.parametrize("ambiente", ["staging", "production"])
def test_fora_de_desenvolvimento_sem_chave_recusa(ambiente: Any) -> None:
    conf = Settings(environment=ambiente, master_encryption_key="   ")
    with pytest.raises(ValueError, match="MASTER_ENCRYPTION_KEY é obrigatória"):
        conf.master_key()


def test_staging_com_chave_propria_usa_a_chave() -> None:
    assert Settings(environment="staging", master_encryption_key=CHAVE).master_key() == b"k" * 32


async def test_api_de_staging_sem_chave_nao_sobe(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.main import lifespan

    conf = Settings(environment="staging", nfse_adapter="mock", master_encryption_key="")
    monkeypatch.setattr("app.main.get_settings", lambda: conf)
    monkeypatch.setattr("app.main.configurar_logging", lambda *a, **k: None)
    with pytest.raises(ValueError, match="MASTER_ENCRYPTION_KEY"):
        async with lifespan(FastAPI()):
            pytest.fail("a aplicação não podia chegar a servir")


async def test_worker_de_staging_sem_chave_nao_sobe(monkeypatch: pytest.MonkeyPatch) -> None:
    conf = Settings(environment="staging", nfse_adapter="mock", master_encryption_key="")
    monkeypatch.setattr(worker, "get_settings", lambda: conf)
    monkeypatch.setattr(worker, "configurar_logging", lambda *a, **k: None)
    with pytest.raises(ValueError, match="MASTER_ENCRYPTION_KEY"):
        await worker.ao_iniciar({})


async def test_worker_de_staging_com_chave_sobe(monkeypatch: pytest.MonkeyPatch) -> None:
    conf = Settings(environment="staging", nfse_adapter="mock", master_encryption_key=CHAVE)
    monkeypatch.setattr(worker, "get_settings", lambda: conf)
    monkeypatch.setattr(worker, "configurar_logging", lambda *a, **k: None)
    await worker.ao_iniciar({})
