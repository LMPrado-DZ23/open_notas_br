"""Cota de emissão: a rota que gasta precisa de freio, e o freio precisa ser testado.

O que este arquivo prova:

- o limitador conta de verdade e **bloqueia** ao passar do limite (não é mock que sempre diz ok);
- a cota é **por tenant**: um tenant no limite não afeta outro;
- falha do storage é **fechada** (503 com `Retry-After`), e o código da resposta diz que é limitador, não cota —
  um cliente que confunde os dois tenta de novo no momento errado;
- a rota de emissão devolve **429 `COTA_EXCEDIDA`** e **503 `LIMITADOR_INDISPONIVEL`**, com o código do catálogo,
  não um 500 genérico.
"""

from __future__ import annotations

import pytest
from app.core.cota_emissao import (
    COTA_PADRAO,
    CotaDeEmissaoExcedida,
    EmissaoCota,
    LimitadorIndisponivel,
)
from app.core.ratelimit import ArmazenamentoContagem, ArmazenamentoMemoria, Limitador

from tests.nfe_comum import ITEM_DECLARADO, NOTA_DECLARADA


class StorageQueCai(ArmazenamentoContagem):
    """Simula Redis fora: qualquer operação levanta."""

    async def incrementar(self, chave: str, ttl_s: int) -> int:
        raise ConnectionError("storage fora")

    async def consultar(self, chave: str) -> int:
        raise ConnectionError("storage fora")


class TestLimitador:
    async def test_bloqueia_ao_passar_do_limite(self) -> None:
        cota = EmissaoCota.padrao(limite=2)
        await cota.verificar("tenant-1")
        await cota.verificar("tenant-1")
        with pytest.raises(CotaDeEmissaoExcedida) as erro:
            await cota.verificar("tenant-1")
        assert erro.value.retry_after_s >= 1

    async def test_cota_e_por_tenant(self) -> None:
        """Um tenant no limite não pode travar o outro: a chave tem o tenant no prefixo."""
        cota = EmissaoCota.padrao(limite=1)
        await cota.verificar("tenant-a")
        with pytest.raises(CotaDeEmissaoExcedida):
            await cota.verificar("tenant-a")
        await cota.verificar("tenant-b")  # não levanta

    async def test_storage_fora_falha_fechado(self) -> None:
        cota = EmissaoCota(
            Limitador(StorageQueCai(), limite=10, janela_s=60, prefixo="t:", falha_fechada=True)
        )
        with pytest.raises(LimitadorIndisponivel) as erro:
            await cota.verificar("tenant-1")
        assert erro.value.retry_after_s >= 1

    def test_limite_invalido_recusa_construcao(self) -> None:
        with pytest.raises(ValueError, match="positivo"):
            Limitador(ArmazenamentoMemoria(), limite=0)

    def test_padrao_usa_memoria_e_limite_declarado(self) -> None:
        cota = EmissaoCota.padrao()
        assert isinstance(cota.limitador, Limitador)
        assert COTA_PADRAO is not None


class TestRotaDeEmissao:
    async def test_cota_estourada_vira_429(
        self, cliente, app_teste, tenant_pronto, transporte_falso
    ) -> None:
        from app.api.v1 import nfe_emissao

        cota = EmissaoCota.padrao(limite=1)
        app_teste.dependency_overrides[nfe_emissao.obter_cota] = lambda: cota
        try:
            primeiro = await cliente.post(
                "/v1/nfe/emitir",
                json=_pedido(),
                headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "chave-primeira-1"},
            )
            assert primeiro.status_code in (200, 201), primeiro.text

            segundo = await cliente.post(
                "/v1/nfe/emitir",
                json=_pedido(),
                headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "chave-segunda-2"},
            )
        finally:
            app_teste.dependency_overrides.pop(nfe_emissao.obter_cota, None)

        assert segundo.status_code == 429
        corpo = segundo.json()
        assert corpo["codigo"] == "COTA_EXCEDIDA"
        assert corpo["retryable"] is True
        # O tempo de espera vai no `detalhe`; um cliente que só lê `codigo` sabe que pode repetir.
        assert "tente de novo" in corpo["detail"]

    async def test_limitador_fora_vira_503(
        self, cliente, app_teste, tenant_pronto, transporte_falso
    ) -> None:
        from app.api.v1 import nfe_emissao

        cota = EmissaoCota(
            Limitador(StorageQueCai(), limite=10, janela_s=60, prefixo="t:", falha_fechada=True)
        )
        app_teste.dependency_overrides[nfe_emissao.obter_cota] = lambda: cota
        try:
            resposta = await cliente.post(
                "/v1/nfe/emitir",
                json=_pedido(),
                headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "chave-cota-fora"},
            )
        finally:
            app_teste.dependency_overrides.pop(nfe_emissao.obter_cota, None)

        assert resposta.status_code == 503
        assert resposta.json()["codigo"] == "LIMITADOR_INDISPONIVEL"
        assert "falhar fechada" in resposta.json()["detail"]


def _pedido() -> dict[str, object]:
    """Pedido mínimo aceito pela rota (o transporte é dublê; o que importa aqui é a cota)."""
    return {
        "emitente": {
            "cnpj": "11222333000181",
            "nome": "Emitente Teste",
            "ie": "1234567890",
            "crt": "3",
            "logradouro": "Rua A",
            "numero": "1",
            "bairro": "Centro",
            "municipio": "Goiania",
            "codigo_municipio": "5208707",
            "uf": "GO",
            "cep": "74000000",
        },
        "destinatario": {
            "documento": "11144477735",
            "indicador_ie": "9",
            "nome": "Consumidor Teste",
            "logradouro": "Rua B",
            "numero": "2",
            "bairro": "Centro",
            "municipio": "Goiania",
            "codigo_municipio": "5208707",
            "uf": "GO",
            "cep": "74000000",
        },
        **NOTA_DECLARADA,
        "itens": [
            {
                **ITEM_DECLARADO,
                "codigo": "P1",
                "descricao": "Produto Teste",
                "ncm": "12345678",
                "cfop": "5102",
                "unidade": "UN",
                "quantidade": "1",
                "valor_unitario": "10.00",
            }
        ],
        "serie": 1,
        "ambiente": "2",
    }
