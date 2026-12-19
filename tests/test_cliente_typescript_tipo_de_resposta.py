"""O cliente TypeScript lê a resposta no formato que o contrato declara (JSON, texto/XML ou binário/PDF).

Leitura estática de `clients/typescript/src/index.ts`, sem Node e sem lista de rotas: cada método da classe que pede
um caminho `/v…` é achado no `openapi.json` (método HTTP + caminho) e o leitor que ele usa na resposta
(`pedir<T>`/`.json()`, `.text()`, `.arrayBuffer()`/`.blob()`) tem de servir ao tipo da resposta 2xx:

- `application/json` → JSON; `application/xml`, `text/*` → texto; `application/pdf`, `application/zip` → binário.
- Rota com mais de um tipo aceita qualquer um deles. Rota sem corpo de resposta (204) não entra.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from app.main import criar_app

RAIZ = Path(__file__).resolve().parent.parent
TS = RAIZ / "clients" / "typescript" / "src" / "index.ts"

LEITOR_DO_TIPO = {
    "application/json": "json",
    "application/xml": "texto",
    "text/xml": "texto",
    "text/plain": "texto",
    "text/markdown": "texto",
    "application/pdf": "binario",
    "application/zip": "binario",
}

CABECA = re.compile(r"^  (?:async\s+)?(?P<nome>[a-zA-Z_]\w*)\s*(?:<[^>]*>)?\(", re.MULTILINE)
CAMINHO = re.compile(r"""(?:baseUrl\}|pedir(?:<[^>(]*>)?\(\s*[`"'])(?P<c>/v[12]/[^`"'?]*)""")


def _metodos(fonte: str) -> list[tuple[str, str]]:
    """(nome, corpo) de cada método de 2 espaços de recuo da classe (o recuo separa dos blocos internos)."""
    inicio = fonte.index("export class ")
    cabecas = [
        m
        for m in CABECA.finditer(fonte, inicio)
        if m.group("nome") not in {"if", "for", "while", "switch"}
    ]
    blocos = []
    for atual, seguinte in zip(cabecas, [*cabecas[1:], None], strict=True):
        fim = seguinte.start() if seguinte else len(fonte)
        blocos.append((atual.group("nome"), fonte[atual.start() : fim]))
    return blocos


def _leitor(corpo: str) -> str:
    if re.search(r"\.(arrayBuffer|blob)\(\)", corpo):
        return "binario"
    if re.search(r"\.text\(\)", corpo):
        return "texto"
    return "json"


def _achar(contrato: dict[str, Any], http: str, caminho: str) -> list[tuple[str, dict[str, Any]]]:
    """Operações do contrato que o caminho do `.ts` pode estar chamando (um `${tipo}` casa várias rotas)."""
    # Sufixo de consulta interpolado (`...controle${sufixo}`) não é segmento de caminho.
    caminho = re.sub(r"(?<!/)\$\{[^}]*\}$", "", caminho)
    sem_interpolacao = re.sub(r"\$\{[^}]*\}", "\x00", caminho)
    padrao = re.compile("^" + re.escape(sem_interpolacao).replace("\x00", "[^/]+") + "$")
    return [
        (modelo_openapi, ops[http.lower()])
        for modelo_openapi, ops in contrato["paths"].items()
        if http.lower() in ops and padrao.match(re.sub(r"\{[^}]*\}", "x", modelo_openapi))
    ]


def _declarados(operacoes: list[tuple[str, dict[str, Any]]]) -> set[str]:
    tipos: set[str] = set()
    for _, operacao in operacoes:
        for status, resposta in operacao["responses"].items():
            if status.startswith("2"):
                tipos |= set((resposta.get("content") or {}).keys())
    return tipos


@pytest.fixture(scope="module")
def contrato() -> dict[str, Any]:
    return criar_app().openapi()


def _analise(contrato: dict[str, Any]) -> tuple[list[str], int, int]:
    fonte = TS.read_text(encoding="utf-8")
    erros: list[str] = []
    conferidos = 0
    sem_rota = 0
    for nome, corpo in _metodos(fonte):
        achado = CAMINHO.search(corpo)
        if achado is None:
            continue
        verbo = re.search(r'method:\s*"(\w+)"', corpo)
        http = verbo.group(1) if verbo else "GET"
        rota = _achar(contrato, http, achado.group("c"))
        if not rota:
            sem_rota += 1
            continue
        declarados = _declarados(rota)
        if not declarados:
            continue
        conferidos += 1
        aceitos = {LEITOR_DO_TIPO[t] for t in declarados}
        lido = _leitor(corpo)
        if lido not in aceitos:
            erros.append(
                f"{nome}() ({http} {rota[0][0]}) lê como {lido}, o contrato declara {sorted(declarados)}"
            )
    return erros, conferidos, sem_rota


def test_cada_metodo_le_a_resposta_no_tipo_que_o_contrato_declara(contrato) -> None:
    erros, conferidos, _ = _analise(contrato)
    assert conferidos > 100, (
        f"a análise do .ts achou só {conferidos} métodos: o leitor de fonte quebrou"
    )
    assert not erros, "\n".join(erros)


def test_todo_metodo_com_caminho_existe_no_contrato(contrato) -> None:
    """Método com caminho que o contrato não tem é mentira de autocomplete (e a conferência acima o pularia)."""
    _, _, sem_rota = _analise(contrato)
    assert sem_rota == 0, (
        f"{sem_rota} método(s) do cliente TS apontam para rota/verbo fora do contrato"
    )
