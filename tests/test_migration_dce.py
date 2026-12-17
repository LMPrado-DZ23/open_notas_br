"""Migration 0055 (DC-e): os dois CHECK de modelo ganham o 99 lendo o atual, e voltam; o downgrade recusa com dado.

Banco dedicado, como `tests/test_migration_nfgas.py`. A subida acrescenta o 99 à `numeracao_identidade` e aos
`documentos_contingencia` sem perder o que outro lote pôs lá (o 63 do BP-e, aqui de mentira); a descida tira só o 99;
com número reservado ou DC-e em contingência, ela recusa.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys

from tests.test_migration_contingencia_cte import TENANT, _executar, _limpar, _sql
from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar

CHECKS = {
    "numeracao_identidade": "ck_numeracao_identidade_modelo",
    "documentos_contingencia": "ck_documentos_contingencia_modelo",
}


def _anterior_a_0055() -> str:
    """`down_revision` lido do arquivo: o teste acompanha o reencadeamento na integração."""
    caminho = RAIZ / "alembic" / "versions" / "0055_dce.py"
    especificacao = importlib.util.spec_from_file_location("migracao_0055", caminho)
    assert especificacao is not None and especificacao.loader is not None
    modulo = importlib.util.module_from_spec(especificacao)
    especificacao.loader.exec_module(modulo)
    return str(modulo.down_revision)


def _modelos() -> dict[str, set[str]]:
    return {
        tabela: set(
            re.findall(
                r"\b([0-9]{2})\b",
                str(
                    _rodar(
                        _sql(
                            "select pg_get_constraintdef(oid) from pg_constraint where conname = $1",
                            nome,
                        )
                    )
                ),
            )
        )
        for tabela, nome in CHECKS.items()
    }


def _recusa(anterior: str) -> None:
    recusada = _alembic("downgrade", anterior)
    assert recusada.returncode != 0 and "downgrade da 0055 recusado" in recusada.stderr
    assert all("99" in modelos for modelos in _modelos().values()), "recusado não desfaz nada"


def test_migration_0055_le_os_checks_e_e_reversivel() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    anterior = _anterior_a_0055()
    assert _alembic("upgrade", "head").returncode == 0
    _rodar(_limpar())
    try:
        assert _alembic("downgrade", anterior).returncode == 0
        antes = _modelos()
        assert all("99" not in modelos for modelos in antes.values())
        # Outro lote pôs o 63 no CHECK de contingência antes da 0055.
        lista = ",".join(f"'{m}'" for m in sorted(antes["documentos_contingencia"] | {"63"}))
        _rodar(
            _executar(
                "alter table documentos_contingencia drop constraint ck_documentos_contingencia_modelo; "
                "alter table documentos_contingencia add constraint ck_documentos_contingencia_modelo "
                f"check (modelo in ({lista}))"
            )
        )

        assert _alembic("upgrade", "0055").returncode == 0
        depois = _modelos()
        assert depois["numeracao_identidade"] == antes["numeracao_identidade"] | {"99"}
        assert depois["documentos_contingencia"] == antes["documentos_contingencia"] | {"63", "99"}

        tenant = (
            "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
            f"values ('{TENANT}', 'mig-0055', 'Migração 0055', 'mig0055', 'h-0055'); "
        )
        _rodar(
            _executar(
                tenant
                + "insert into numeracao_identidade (id, tenant_id, cnpj_emitente, modelo, serie, ambiente, "
                f"proximo_numero) values (gen_random_uuid(), '{TENANT}', '11222333000181', 99, 1, '2', 2)"
            )
        )
        _recusa(anterior)
        _rodar(_limpar())
        _rodar(
            _executar(
                tenant
                + "insert into fiscal_documents (id, tenant_id, tipo_documento, ambiente, chave) "
                f"values ('{TENANT}', '{TENANT}', 'dce', 'homologacao', repeat('4', 44)); "
                "insert into documentos_contingencia (id, tenant_id, fiscal_document_id, modelo, chave, tp_emis, "
                "uf, ambiente, autorizador, emitido_em) "
                f"values (gen_random_uuid(), '{TENANT}', '{TENANT}', '99', repeat('4', 44), '2', 'PR', '2', "
                "'normal', now())"
            )
        )
        _recusa(anterior)
        _rodar(_limpar())
        assert _alembic("downgrade", anterior).returncode == 0
        assert _modelos()["documentos_contingencia"] == antes["documentos_contingencia"] | {"63"}
    finally:
        _rodar(_limpar())
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
