"""`docs/ESTADO.md` confere com a matriz e com a estrutura medida, a cada execução da suíte.

O `scripts.gerar_estado --check` só rodava no gate local (`scripts/check_ci.py`), e a página envelheceu: a matriz de
capacidades mudava e o resumo por documento do ESTADO continuava o antigo. Este teste roda no CI e compara a parte
que não depende da contagem de testes (essa muda a cada branch e o integrador regenera): rotas, tabelas, migrations,
o progresso do escopo V7 e o resumo por documento, todos tirados de `scripts/matriz.py` e do app neste momento.
"""

from __future__ import annotations

from scripts import gerar_estado

ESTADO = gerar_estado.DESTINO.read_text(encoding="utf-8")


def _linhas_medidas() -> list[str]:
    m = gerar_estado.medir_estrutura()
    gerado = gerar_estado.montar(m, testes=1)
    prefixos = (
        "| Rotas na API |",
        "| Tabelas ORM |",
        "| Migrations |",
        "| Escopo fiscal universal V7 |",
    )
    return [linha for linha in gerado.splitlines() if linha.startswith(prefixos)]


def test_estrutura_e_escopo_conferem() -> None:
    linhas = _linhas_medidas()
    assert len(linhas) == 4
    divergentes = [linha for linha in linhas if linha not in ESTADO]
    assert not divergentes, (
        f"docs/ESTADO.md desatualizado ({divergentes}); rode `python -m scripts.gerar_estado`"
    )


def test_resumo_por_documento_confere_com_a_matriz() -> None:
    divergentes = [linha for linha in gerar_estado._resumo_por_documento() if linha not in ESTADO]
    assert not divergentes, (
        f"resumo da matriz no ESTADO desatualizado: {divergentes}; rode `python -m scripts.gerar_estado`"
    )


def test_indice_de_adr_lista_todas_e_so_as_que_existem() -> None:
    """A09: o índice de `docs/DECISOES.md` não listava as ADRs 0007 a 0014."""
    import re

    pasta = gerar_estado.RAIZ / "docs" / "adr"
    indice = (gerar_estado.RAIZ / "docs" / "DECISOES.md").read_text(encoding="utf-8")
    existentes = {f.name for f in pasta.glob("[0-9][0-9][0-9][0-9]-*.md")}
    listadas = set(re.findall(r"\]\(adr/([0-9]{4}-[^)]+\.md)\)", indice))
    assert existentes - listadas == set(), f"ADR fora do índice: {sorted(existentes - listadas)}"
    assert listadas - existentes == set(), (
        f"índice aponta para ADR inexistente: {sorted(listadas - existentes)}"
    )
