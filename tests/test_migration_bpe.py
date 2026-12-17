"""Migration 0052 (BP-e): os três CHECK de modelo ganham o 63 lendo o atual, e voltam; o downgrade recusa com dado.

Banco dedicado, como `tests/test_migration_nfgas.py`. O que se prova: a subida acrescenta o 63 ao
`webservices_sefaz`, à `numeracao_identidade` e aos `documentos_contingencia` sem perder o que outro lote pôs lá (o
59 de mentira); a descida tira só o 63 e apaga os endpoints de modelo 63 (catálogo recarregável); com número reservado
do BP-e, ou com BP-e em contingência, a descida recusa e não desfaz nada. O BP-e não tem tabela de numeração própria.
"""

from __future__ import annotations

import re
import subprocess
import sys
import uuid

from tests.test_migration_contingencia_cte import TENANT, _executar, _limpar, _sql
from tests.test_migration_roundtrip import RAIZ, _alembic, _rodar

CHECKS = {
    "webservices_sefaz": "ck_webservices_sefaz_ck_webservices_sefaz_modelo",
    "numeracao_identidade": "ck_numeracao_identidade_modelo",
    "documentos_contingencia": "ck_documentos_contingencia_modelo",
}
CHAVE = "43261211222333000181630010000000011123456785"
DOCUMENTO = uuid.UUID("00000000-0000-0000-0000-000000005202")


def _modelos(nome: str) -> set[str]:
    definicao = _rodar(
        _sql("select pg_get_constraintdef(oid) from pg_constraint where conname = $1", nome)
    )
    return set(re.findall(r"\b([0-9]{2})\b", str(definicao)))


def _ampliar(tabela: str, nome: str, texto: bool, modelos: set[str]) -> None:
    lista = ",".join(f"'{m}'" if texto else m for m in sorted(modelos, key=int))
    _rodar(
        _executar(
            f"alter table {tabela} drop constraint {nome}; "
            f"alter table {tabela} add constraint {nome} check (modelo in ({lista}))"
        )
    )


def test_migration_0052_le_os_checks_e_e_reversivel() -> None:
    preparar = subprocess.run(
        [sys.executable, "-m", "scripts.preparar_banco_migracoes"],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert preparar.returncode == 0, preparar.stderr
    assert _alembic("upgrade", "head").returncode == 0
    _rodar(_limpar())
    try:
        assert _alembic("downgrade", "0054").returncode == 0
        antes = {tabela: _modelos(nome) for tabela, nome in CHECKS.items()}
        assert all("63" not in modelos for modelos in antes.values())
        assert not _rodar(_sql("select to_regclass('numeracao_bpe') is not null"))
        # Outro lote pôs o 59 nos CHECK de endpoints e de contingência antes da 0052.
        for tabela in ("webservices_sefaz", "documentos_contingencia"):
            _ampliar(tabela, CHECKS[tabela], True, antes[tabela] | {"59"})

        assert _alembic("upgrade", "0052").returncode == 0
        depois = {tabela: _modelos(nome) for tabela, nome in CHECKS.items()}
        assert depois["webservices_sefaz"] == antes["webservices_sefaz"] | {"59", "63"}
        assert depois["numeracao_identidade"] == antes["numeracao_identidade"] | {"63"}
        assert depois["documentos_contingencia"] == antes["documentos_contingencia"] | {"59", "63"}

        _rodar(
            _executar(
                "insert into webservices_sefaz (uf, ambiente, servico, url, versao_soap, fonte_url, modelo) "
                "values ('RS', '2', 'BPeRecepcao', 'https://a.test/ws', '1.2', 'https://fonte.test', '63'); "
                "insert into tenants (id, slug, nome, api_key_prefix, api_key_hash) "
                f"values ('{TENANT}', 'mig-0052', 'Migração 0052', 'mig0052', 'h-0052'); "
                "insert into numeracao_identidade (id, tenant_id, cnpj_emitente, modelo, serie, ambiente, "
                f"proximo_numero) values (gen_random_uuid(), '{TENANT}', '11222333000181', 63, 1, '2', 2)"
            )
        )
        com_numero = _alembic("downgrade", "0054")
        assert com_numero.returncode != 0 and "downgrade da 0052 recusado" in com_numero.stderr
        assert "63" in _modelos(CHECKS["webservices_sefaz"]), "a recusa não desfaz nada"

        _rodar(_executar("delete from numeracao_identidade where modelo = 63"))
        _rodar(
            _executar(
                "insert into fiscal_documents (id, tenant_id, tipo_documento, ambiente, chave) "
                f"values ('{DOCUMENTO}', '{TENANT}', 'bpe', 'homologacao', '{CHAVE}'); "
                "insert into documentos_contingencia (id, tenant_id, fiscal_document_id, modelo, chave, tp_emis, "
                "uf, ambiente, autorizador, emitido_em) values (gen_random_uuid(), "
                f"'{TENANT}', '{DOCUMENTO}', '63', '{CHAVE}', '2', 'RS', '2', 'normal', now())"
            )
        )
        em_contingencia = _alembic("downgrade", "0054")
        assert (
            em_contingencia.returncode != 0
            and "downgrade da 0052 recusado" in em_contingencia.stderr
        )

        _rodar(_limpar())
        limpa = _alembic("downgrade", "0054")
        assert limpa.returncode == 0, limpa.stderr
        assert _rodar(_sql("select count(*) from webservices_sefaz where modelo = '63'")) == 0
        assert _modelos(CHECKS["webservices_sefaz"]) == antes["webservices_sefaz"] | {"59"}
        assert _modelos(CHECKS["documentos_contingencia"]) == antes["documentos_contingencia"] | {
            "59"
        }
    finally:
        _rodar(_limpar())
        _rodar(_executar("delete from webservices_sefaz where uf = 'RS' and modelo = '63'"))
        for tabela in ("webservices_sefaz", "documentos_contingencia"):
            atuais = _modelos(CHECKS[tabela])
            if "59" in atuais:
                _ampliar(tabela, CHECKS[tabela], True, atuais - {"59"})
        final = _alembic("upgrade", "head")
        assert final.returncode == 0, final.stderr
