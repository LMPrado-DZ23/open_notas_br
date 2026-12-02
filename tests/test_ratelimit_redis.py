"""Rate limit distribuído: a cota vale para o conjunto de processos, não por processo.

Risco C2 do F0: com o contador em memória, N instâncias da API multiplicam a cota por N — o limite
documentado (60/min) vira 60 x N na prática. Estes testes usam o **Redis real** do ambiente de teste
(serviço do CI e do Compose), e não um dublê, porque o que se prova é justamente o comportamento
compartilhado entre dois objetos independentes — um dublê em memória provaria a si mesmo.

Também se prova a atomicidade do par `INCR` + `PEXPIRE`: em duas chamadas separadas, a morte do processo
entre elas deixa a chave sem TTL e o tenant bloqueado para sempre.
"""

from __future__ import annotations

import uuid

import pytest
from app.core.ratelimit import ArmazenamentoRedis, Limitador
from app.core.redis import obter_redis

PREFIXO = "notasbr:rl:"


def _chave() -> str:
    """Chave **sem** prefixo: o `ArmazenamentoRedis` aplica o prefixo dele."""
    return f"teste:rl:{uuid.uuid4().hex}"


async def _limpar(chave: str) -> None:
    await obter_redis().delete(f"{PREFIXO}{chave}")


class TestArmazenamentoRedis:
    async def test_duas_instancias_compartilham_o_contador(self) -> None:
        """Mutação que derruba: voltar para `ArmazenamentoMemoria` — cada instância contaria 1."""
        chave = _chave()
        a = ArmazenamentoRedis()
        b = ArmazenamentoRedis()
        try:
            assert await a.incrementar(chave, 60) == 1
            assert await b.incrementar(chave, 60) == 2
            assert await a.consultar(chave) == 2
            assert await b.consultar(chave) == 2
        finally:
            await _limpar(chave)

    async def test_janela_e_definida_junto_com_o_incremento(self) -> None:
        """`INCR` e `EXPIRE` no mesmo script: a chave nasce com TTL, não em uma segunda chamada."""
        chave = _chave()
        armazenamento = ArmazenamentoRedis()
        try:
            await armazenamento.incrementar(chave, 60)
            ttl_ms = await obter_redis().pttl(f"{PREFIXO}{chave}")
            assert 0 < ttl_ms <= 60_000, f"TTL inesperado: {ttl_ms}ms"
        finally:
            await _limpar(chave)

    async def test_incremento_seguinte_nao_renova_a_janela(self) -> None:
        """Se cada requisição renovasse o TTL, a janela seria deslizante e a cota nunca fecharia."""
        chave = _chave()
        armazenamento = ArmazenamentoRedis()
        try:
            await armazenamento.incrementar(chave, 60)
            antes = await obter_redis().pttl(f"{PREFIXO}{chave}")
            await armazenamento.incrementar(chave, 60)
            depois = await obter_redis().pttl(f"{PREFIXO}{chave}")
            assert depois <= antes, (antes, depois)
        finally:
            await _limpar(chave)

    async def test_consultar_sem_chave_e_zero(self) -> None:
        assert await ArmazenamentoRedis().consultar(_chave()) == 0


class TestCotaDistribuida:
    async def test_dois_limitadores_compartilham_a_mesma_cota(self) -> None:
        """Dois "processos" (dois limitadores) não dobram a cota."""
        chave = _chave()
        instancia_a = Limitador(ArmazenamentoRedis(), limite=2, janela_s=60)
        instancia_b = Limitador(ArmazenamentoRedis(), limite=2, janela_s=60)
        try:
            assert (await instancia_a.verificar(chave)).permitido is True
            assert (await instancia_b.verificar(chave)).permitido is True
            terceira = await instancia_a.verificar(chave)
            assert terceira.permitido is False
            assert terceira.restante == 0
            assert terceira.retry_after_s == 60
        finally:
            await _limpar(chave)

    async def test_falha_do_storage_fecha_por_padrao(self) -> None:
        """Padrão do `Limitador` é falha fechada (C2). `indisponivel=True` separa de cota estourada."""

        class Quebrado:
            async def incrementar(self, chave: str, ttl_s: int) -> int:
                raise ConnectionError("redis fora")

            async def consultar(self, chave: str) -> int:
                raise ConnectionError("redis fora")

        resultado = await Limitador(Quebrado()).verificar(_chave())
        assert resultado.permitido is False
        assert resultado.indisponivel is True


@pytest.mark.parametrize("limite", [0, -1])
async def test_limite_invalido_e_erro_de_programacao(limite: int) -> None:
    with pytest.raises(ValueError):
        Limitador(ArmazenamentoRedis(), limite=limite)
