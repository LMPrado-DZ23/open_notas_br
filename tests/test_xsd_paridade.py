"""Paridade entre o XSD usado pela suíte e o pacote oficial de Produção Restrita.

Fonte de verdade: o **ZIP versionado** (`sources/oficiais/esquemas-xsd-producao-restrita-20261124.zip`,
sha256 no `sources/manifest.yaml`). Ler dele, e não de árvore extraída, evita repetir um erro já
cometido: `sources/oficiais/esq-tmp/` é derivada e pode estar velha — comparar contra ela gerou, em
2026-11-28, a conclusão falsa de que três arquivos divergiam do oficial.

Medido em 2026-11-29 lendo o ZIP: os **10 XSD são idênticos byte a byte** ao fixture
`src/notasbr/schemas/nfse-1.01/`. A procedência histórica declarada em `ORIGEM.md` (cópia via projeto
OpenAC) continua registrada; o que muda é que ela **coincide** com o pacote oficial desta data.

Este teste trava isso: se o fixture ou o pacote mudarem, a falha diz qual arquivo e obriga a revisar
`docs/REQUISITOS-FONTES.md`.
"""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import pytest
from app.core.schemas import raiz_schemas

RAIZ = Path(__file__).resolve().parent.parent
PACOTE = RAIZ / "sources" / "oficiais" / "esquemas-xsd-producao-restrita-20261124.zip"
FIXTURE = raiz_schemas() / "nfse-1.01"

#: Todos os XSD do pacote oficial de 2026-11-24. Idênticos ao fixture na data da medição.
ARQUIVOS = (
    "CNC_v1.00.xsd",
    "DPS_v1.01.xsd",
    "evento_v1.01.xsd",
    "NFSe_v1.01.xsd",
    "pedRegEvento_v1.01.xsd",
    "tiposCnc_v1.00.xsd",
    "tiposComplexos_v1.01.xsd",
    "tiposEventos_v1.01.xsd",
    "tiposSimples_v1.01.xsd",
    "xmldsig-core-schema.xsd",
)


def _sha(conteudo: bytes) -> str:
    return hashlib.sha256(conteudo).hexdigest()


@pytest.fixture(scope="module")
def oficial() -> dict[str, str]:
    """sha256 de cada XSD lido **do ZIP** (fonte versionada), sem extrair nada em disco."""
    if not PACOTE.is_file():
        pytest.fail(f"pacote oficial ausente: {PACOTE.relative_to(RAIZ)}")
    with zipfile.ZipFile(PACOTE) as z:
        return {nome: _sha(z.read(nome)) for nome in z.namelist() if nome.lower().endswith(".xsd")}


class TestParidadeComPacoteOficial:
    def test_pacote_tem_os_arquivos_esperados(self, oficial: dict[str, str]) -> None:
        faltando = set(ARQUIVOS) - set(oficial)
        assert not faltando, "pacote oficial sem: " + ", ".join(sorted(faltando))

    @pytest.mark.parametrize("nome", ARQUIVOS)
    def test_fixture_identico_ao_oficial(self, oficial: dict[str, str], nome: str) -> None:
        local = FIXTURE / nome
        assert local.is_file(), f"fixture ausente: {nome}"
        assert _sha(local.read_bytes()) == oficial[nome], (
            f"{nome} diverge do pacote oficial de 2026-11-24. Se a troca foi intencional, atualize "
            "docs/REQUISITOS-FONTES.md e o sha256 do ZIP em sources/manifest.yaml"
        )

    def test_conjunto_coberto(self, oficial: dict[str, str]) -> None:
        """Nenhum XSD do pacote pode ficar fora da verificação."""
        assert set(oficial) == set(ARQUIVOS), "pacote oficial tem XSD não verificado: " + ", ".join(
            sorted(set(oficial) - set(ARQUIVOS))
        )
