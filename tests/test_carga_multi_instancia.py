"""Versão curta da carga multi-instância (`scripts/carga_multi_instancia.py`).

Duas instâncias da API e dois workers ARQ, em processos próprios, no PostgreSQL e no Redis de teste, com a NFS-e pelo
autorizador simulado (`NFSE_ADAPTER=mock`). Poucas emissões: o objetivo aqui é provar que o roteiro funciona e que as
garantias valem entre processos (nenhum número repetido, nenhuma lacuna sem explicação, um documento por chave de
idempotência repetida em outra instância, cada aviso entregue uma vez). Os números de latência da versão curta não
são medição de capacidade; a medição oficial é a versão longa, manual, publicada em `docs/CARGA.md`.
"""

from __future__ import annotations

import pytest
from scripts import carga_multi_instancia as carga


def test_percentis_em_milissegundos() -> None:
    assert carga.percentis([]) == {"n": 0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0}
    assert carga.percentis([0.5]) == {"n": 1, "p50_ms": 500.0, "p95_ms": 500.0, "p99_ms": 500.0}
    medidos = carga.percentis([i / 1000 for i in range(1, 101)])
    assert medidos["n"] == 100
    assert medidos["p50_ms"] == pytest.approx(50.5, abs=0.1)
    assert medidos["p95_ms"] == pytest.approx(95.05, abs=0.1)
    assert medidos["p99_ms"] == pytest.approx(99.01, abs=0.1)


@pytest.mark.parametrize(
    ("ambiente", "motivo"),
    [
        ({"NFSE_ADAPTER": "sefin"}, "NFSE_ADAPTER=mock"),
        ({"ENVIRONMENT": "production"}, "production"),
        (
            {"TEST_DATABASE_URL": "postgresql+asyncpg://u:s@banco.remoto:5432/x"},
            "TEST_DATABASE_URL",
        ),
        ({"REDIS_URL": "redis://10.0.0.5:6379/0"}, "REDIS_URL"),
    ],
)
def test_recusa_ambiente_que_poderia_sair_da_maquina(ambiente: dict[str, str], motivo: str) -> None:
    base = {
        "NFSE_ADAPTER": "mock",
        "ENVIRONMENT": "test",
        "TEST_DATABASE_URL": "postgresql+asyncpg://u:s@127.0.0.1:5432/x",
        "REDIS_URL": "redis://localhost:6379/0",
    }
    carga.recusar_ambiente_inseguro(base)
    with pytest.raises(SystemExit, match=motivo):
        carga.recusar_ambiente_inseguro({**base, **ambiente})


async def test_carga_curta_com_duas_instancias_e_dois_workers(banco_limpo: str) -> None:
    resultado = await carga.executar(
        carga.Parametros(
            apps=2,
            workers=2,
            emissoes=10,
            concorrencia=4,
            empresas=2,
            repeticao=0.3,
            espera_webhook_s=90,
        )
    )

    assert resultado["erros"] == {}, resultado
    assert resultado["documentos"] == 10, resultado
    assert resultado["duplicados"] == [], resultado
    assert resultado["lacunas_sem_explicacao"] == [], resultado
    assert resultado["chaves_com_mais_de_um_documento"] == 0, resultado
    assert resultado["avisos_sem_chegar"] == [], resultado
    assert resultado["entregas_repetidas"] == 0, resultado
    assert sum(n["autorizadas"] for n in resultado["numeros"].values()) == 10, resultado
    for operacao in ("emissao", "consulta", "webhook"):
        assert resultado["latencia"][operacao]["n"] >= 10, operacao
    relatorio = carga.relatorio_markdown(resultado)
    assert "| emissao | " in relatorio and "Números duplicados: 0" in relatorio
