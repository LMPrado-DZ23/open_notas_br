"""XSD como **dado instalável**: o runtime não pode depender do layout do repositório.

Até a F13 os schemas moravam em `tests/fixtures/schemas`. Funcionava em desenvolvimento e quebrava no
produto: no wheel não existe `tests/`. Este teste prende o contrato em quatro pontos:

1. `raiz_schemas()` resolve **dentro do pacote** `notasbr`, não no repositório;
2. todo `.xsd` que o código cita por nome existe nesse diretório (nome errado só apareceria em produção);
3. o `pyproject.toml` declara os schemas no wheel (`force-include`), mesmo que o hatch já os inclua;
4. nenhum arquivo de `app/` volta a citar `tests/fixtures` como caminho de runtime.
"""

from __future__ import annotations

import re
from pathlib import Path

from app.core.schemas import raiz_schemas

RAIZ = Path(__file__).resolve().parent.parent


class TestRaiz:
    def test_resolve_dentro_do_pacote(self) -> None:
        raiz = raiz_schemas()
        assert raiz.is_dir(), f"diretório de schemas ausente: {raiz}"
        assert (raiz / "nfe-4.00" / "nfe_v4.00.xsd").is_file()
        assert (raiz / "nfe-4.00" / "procNFe_v4.00.xsd").is_file()

    def test_nao_aponta_para_o_repositorio_de_teste(self) -> None:
        raiz = raiz_schemas()
        assert "tests" not in raiz.parts, f"runtime apontando para diretório de teste: {raiz}"
        assert "notasbr" in raiz.parts


class TestNomesCitadosNoCodigo:
    """Todo `.xsd` citado no código tem de existir — nome errado só falharia em produção."""

    def test_todos_os_nomes_citados_existem(self) -> None:
        raiz = raiz_schemas()
        existentes = {caminho.name for caminho in raiz.rglob("*.xsd")}
        citados: set[str] = set()
        for arquivo in (RAIZ / "app").rglob("*.py"):
            texto = arquivo.read_text(encoding="utf-8")
            citados.update(re.findall(r'"([A-Za-z0-9_]+_v[\d.]+\.xsd)"', texto))

        assert citados, "nenhum schema citado no código — o teste perdeu o sentido"
        faltando = citados - existentes
        assert not faltando, f"citados no código e ausentes do pacote: {sorted(faltando)}"


class TestEmpacotamento:
    def test_pyproject_declara_os_schemas_no_wheel(self) -> None:
        texto = (RAIZ / "pyproject.toml").read_text(encoding="utf-8")
        assert "[tool.hatch.build.targets.wheel]" in texto
        assert '"src/notasbr/schemas" = "notasbr/schemas"' in texto, (
            "sem force-include, remover/renomear a árvore tiraria os XSD do wheel silenciosamente"
        )

    def test_app_nao_cita_caminho_de_teste(self) -> None:
        ofensores = [
            str(arquivo.relative_to(RAIZ))
            for arquivo in (RAIZ / "app").rglob("*.py")
            if "tests/fixtures" in arquivo.read_text(encoding="utf-8")
        ]
        assert not ofensores, f"código de runtime citando diretório de teste: {ofensores}"
