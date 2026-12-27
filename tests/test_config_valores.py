"""O que está escrito no `.env` chega à aplicação do jeito que o operador entende.

`VARIAVEL=` vale como não definida, e valor fora da faixa impede a subida com o nome da variável, como ela está no `.env`.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from app.core.config import Settings, get_settings, reload_settings


@pytest.fixture(autouse=True)
def _sem_cache():
    yield
    get_settings.cache_clear()


#: Todo campo que não é texto: neles o vazio não quer dizer nada.
SEM_TEXTO = sorted(
    nome
    for nome, campo in Settings.model_fields.items()
    if campo.annotation is not str and type(campo.default) is not str and campo.default is not None
)


def test_a_lista_enxerga_os_campos_que_o_compose_repassa() -> None:
    assert {
        "webhook_timeout_seconds",
        "pdf_prazo_segundos",
        "rate_limit_fail_closed",
        "rtc_cbs_aliquota_2026",
    } <= set(SEM_TEXTO)


@pytest.mark.parametrize("nome", SEM_TEXTO)
def test_vazia_vale_o_padrao(monkeypatch, nome: str) -> None:
    for valor in ("", "  "):
        monkeypatch.setenv(nome.upper(), valor)
        assert getattr(Settings(), nome) == Settings.model_fields[nome].default


def test_texto_vazio_continua_vazio(monkeypatch) -> None:
    monkeypatch.setenv("NFSE_ADAPTER", "")
    assert Settings().nfse_adapter == ""


@pytest.mark.parametrize(
    ("nome", "valor"),
    [
        ("WEBHOOK_TIMEOUT_SECONDS", "dez"),
        ("PDF_PRAZO_SEGUNDOS", "91"),
        ("PDF_GERACOES_SIMULTANEAS", "0"),
        ("PDF_GERACOES_POR_EMPRESA", "0"),
        ("PDF_GERACOES_POR_EMPRESA", "2"),
        ("PDF_GERACOES_POR_CONSUMIDOR", "0"),
        ("PDF_GERACOES_POR_CONSUMIDOR", "2"),
    ],
)
def test_fora_da_faixa_a_subida_falha_com_o_nome_da_variavel(monkeypatch, nome, valor) -> None:
    monkeypatch.setenv(nome, valor)

    with pytest.raises(ValueError, match=nome):
        reload_settings()


@pytest.mark.parametrize(
    ("valor", "vale"), [("-5", 1), ("0", 1), ("1", 1), ("60", 60), ("61", 60), ("9999", 60)]
)
def test_prazo_do_webhook_que_ja_subia_continua_subindo(monkeypatch, caplog, valor, vale) -> None:
    """A faixa é nova, a variável não: fora dela vale o limite mais próximo, com aviso."""
    monkeypatch.setenv("WEBHOOK_TIMEOUT_SECONDS", valor)

    assert reload_settings().webhook_timeout_seconds == vale

    avisos = [r.getMessage() for r in caplog.records if "WEBHOOK_TIMEOUT_SECONDS" in r.getMessage()]
    assert avisos == (
        []
        if int(valor) == vale
        else [f"WEBHOOK_TIMEOUT_SECONDS={valor} está fora da faixa de 1 a 60: vale {vale}"]
    )


def test_o_aviso_aparece_na_partida_antes_de_o_log_estar_configurado() -> None:
    partida = subprocess.run(
        [sys.executable, "-c", "from app.core.config import get_settings; get_settings()"],
        env={**os.environ, "WEBHOOK_TIMEOUT_SECONDS": "90"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )

    assert partida.returncode == 0, partida.stderr
    assert "WEBHOOK_TIMEOUT_SECONDS=90" in partida.stderr


def test_o_limite_do_consumidor_nao_fica_abaixo_do_da_empresa(monkeypatch) -> None:
    monkeypatch.setenv("PDF_GERACOES_SIMULTANEAS", "4")
    monkeypatch.setenv("PDF_GERACOES_POR_EMPRESA", "2")
    with pytest.raises(
        ValueError, match=r"PDF_GERACOES_POR_CONSUMIDOR: .*PDF_GERACOES_POR_EMPRESA"
    ):
        reload_settings()

    monkeypatch.setenv("PDF_GERACOES_POR_CONSUMIDOR", "3")
    assert reload_settings().pdf_geracoes_por_consumidor == 3


def test_a_mensagem_diz_todas_as_erradas_e_nao_repete_o_valor(monkeypatch) -> None:
    monkeypatch.setenv("WEBHOOK_TIMEOUT_SECONDS", "valor-colado-errado")
    monkeypatch.setenv("PDF_PRAZO_SEGUNDOS", "0")

    with pytest.raises(ValueError) as erro:
        reload_settings()

    assert "WEBHOOK_TIMEOUT_SECONDS" in str(erro.value) and "PDF_PRAZO_SEGUNDOS" in str(erro.value)
    assert "valor-colado-errado" not in str(erro.value)


def test_uma_vaga_so_tambem_sobe(monkeypatch) -> None:
    """Com uma vaga não há como sobrar outra: o limite por empresa fica só na fila."""
    monkeypatch.setenv("PDF_GERACOES_SIMULTANEAS", "1")

    conf = reload_settings()

    assert (
        conf.pdf_geracoes_simultaneas,
        conf.pdf_geracoes_por_empresa,
        conf.pdf_geracoes_por_consumidor,
    ) == (1, 1, 1)
