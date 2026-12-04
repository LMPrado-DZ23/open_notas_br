"""O README não pode mentir sobre o que existe.

Duas checagens baratas que pegam a forma mais comum de documentação apodrecida:

1. **Tabela de códigos de erro**: todo código citado no README existe no catálogo, e todo código do
   catálogo aparece no README. Foi assim que um "11 códigos" ficou defasado quando o catálogo virou 12.
2. **Ponteiro para a fonte de verdade**: o README precisa apontar `docs/ESTADO.md` como o artefato de
   estado, e não `docs/auditoria_inicial.md` (histórico) nem `docs/PAINEL.md` (que aponta para o estado).

Números de teste/cobertura **não** entram aqui de propósito: eles mudam a cada commit e um teste que
compara número vira manutenção diária. O gate já prova o número real; o README carrega um retrato datado.
"""

from __future__ import annotations

import re
from pathlib import Path

from app.core.catalogo_erros import CodigoErro

RAIZ = Path(__file__).resolve().parent.parent
README = RAIZ / "README.md"


def _texto() -> str:
    return README.read_text(encoding="utf-8")


def test_tabela_de_erros_do_readme_bate_com_o_catalogo() -> None:
    citados = set(re.findall(r"^\| `([A-Z][A-Z_]+)` \|", _texto(), re.MULTILINE))
    catalogo = {str(codigo) for codigo in CodigoErro}

    faltando_no_readme = sorted(catalogo - citados)
    inventados_no_readme = sorted(citados - catalogo)

    assert not faltando_no_readme, (
        f"códigos do catálogo ausentes no README: {faltando_no_readme}. "
        "Documente o código novo na tabela de erros."
    )
    assert not inventados_no_readme, (
        f"o README cita código que não existe no catálogo: {inventados_no_readme}"
    )


def test_readme_aponta_o_artefato_de_estado() -> None:
    texto = _texto()
    assert "docs/ESTADO.md" in texto, "o README precisa apontar a página de estado gerada"
    assert "gerar_estado" in texto, "o README precisa dizer como a página é regenerada"


def test_readme_nao_manda_olhar_o_historico_como_estado_atual() -> None:
    """`auditoria_inicial.md` é histórico; citá-lo como fonte de estado manda o leitor para o passado."""
    texto = _texto()
    for linha in texto.splitlines():
        if "auditoria_inicial.md" in linha:
            assert "histórico" in linha, (
                "toda menção a auditoria_inicial.md precisa dizer que é histórico: "
                f"{linha.strip()!r}"
            )


def test_readme_descreve_nfce_local_sem_transmissao() -> None:
    """O README precisa separar geração local de autorização/transmissão."""
    texto = _texto()
    assert "POST /v1/nfce/gerar" in texto
    assert "transmitido=false" in texto
    assert "NFCE_NAO_SUPORTADA" in texto
