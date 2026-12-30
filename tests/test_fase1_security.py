"""Testes de credencial e segredo de webhook."""

from __future__ import annotations

from app.core.security import (
    PREFIXO_API_KEY,
    gerar_api_key,
    gerar_segredo_webhook,
    hash_api_key,
)


class TestApiKey:
    def test_formato(self) -> None:
        completa, prefixo, _ = gerar_api_key()
        assert completa.startswith(PREFIXO_API_KEY)
        assert prefixo == completa[: len(PREFIXO_API_KEY) + 8]
        assert prefixo != completa, "prefixo não pode ser a chave inteira"

    def test_hash_corresponde_e_nao_e_reversivel(self) -> None:
        completa, _, hash_ = gerar_api_key()
        assert hash_ == hash_api_key(completa)
        assert completa not in hash_
        assert len(hash_) == 64

    def test_hash_e_deterministico(self) -> None:
        assert hash_api_key("nb_abc") == hash_api_key("nb_abc")

    def test_chaves_distintas(self) -> None:
        chaves = {gerar_api_key()[0] for _ in range(50)}
        assert len(chaves) == 50


class TestWebhook:
    def test_segredo_tem_entropia_suficiente(self) -> None:
        segredo = gerar_segredo_webhook()
        assert len(segredo) == 64
        assert int(segredo, 16) > 0
