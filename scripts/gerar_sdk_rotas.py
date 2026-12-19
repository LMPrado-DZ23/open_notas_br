"""Gera, a partir do `openapi.json`, um método por rota pública nos dois SDKs (Python e TypeScript).

Por que gerar: os SDKs cobriam à mão só algumas famílias (`/v1/nfe`, `/v1/nfce`, `/v1/transportes`, `/v2/recebidos`),
e toda rota nova ficava sem método até alguém lembrar. Aqui a lista sai do contrato: rota nova no OpenAPI sem
regenerar reprova o `--check` (gate) e o teste `tests/test_sdk_rotas.py`. As rotas por modelo
(`/v2/{modelo}/documentos`...) recebem o modelo como parâmetro, então documento fiscal novo já nasce coberto.

Os métodos escritos à mão continuam sendo a porta recomendada (tipos de pedido e resposta, validação antes de
chamar). Os gerados garantem que nenhuma rota pública fique sem chamada tipada pelo caminho.

Saídas:

- `src/notasbr/rotas.py`: classe `Rotas`, exposta como `Cliente.rotas`;
- `clients/typescript/src/index.ts`: classe `Rotas` entre os marcadores `rotas-geradas`, exposta como
  `ClienteNotas.rotas`. Fica no mesmo arquivo para o SDK rodar direto no Node (remoção de tipos nativa), que não
  resolve `import "./outro.js"` apontando para um `.ts`.

Nome do método: verbo HTTP + segmentos do caminho; `{param}` vira `por_param`. `GET /v2/{modelo}/documentos/{referencia}`
→ `get_v2_por_modelo_documentos_por_referencia` (Python) e `getV2PorModeloDocumentosPorReferencia` (TS).

Uso:

    python -m scripts.gerar_sdk_rotas            # grava os dois arquivos
    python -m scripts.gerar_sdk_rotas --check    # compara sem gravar (sai 1 se divergir)
"""

from __future__ import annotations

import argparse
import json
import keyword
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

RAIZ = Path(__file__).resolve().parents[1]
OPENAPI = RAIZ / "openapi.json"
DESTINO_PY = RAIZ / "src" / "notasbr" / "rotas.py"
DESTINO_TS = RAIZ / "clients" / "typescript" / "src" / "index.ts"
INICIO_TS = "// <rotas-geradas> (python -m scripts.gerar_sdk_rotas; não edite à mão)"
FIM_TS = "// </rotas-geradas>"

#: Rotas fora dos SDKs, cada uma com o motivo. O teste confere que toda exclusão ainda existe no contrato.
EXCLUIDAS: dict[str, str] = {
    "/v1/admin/": "operação do provedor, autenticada por chave ou papel de administrador; não é API do integrador",
    "/mcp": "protocolo MCP (JSON-RPC) com cliente próprio",
    "/v1/fretes/oauth/callback": "retorno do OAuth, chamado pelo navegador vindo do provedor, não pelo integrador",
}

METODOS_HTTP = ("get", "post", "put", "patch", "delete")


def excluida(caminho: str) -> str | None:
    """Motivo da exclusão, ou `None` se a rota é pública e precisa de método."""
    for prefixo, motivo in EXCLUIDAS.items():
        if caminho == prefixo or (prefixo.endswith("/") and caminho.startswith(prefixo)):
            return motivo
    return None


@dataclass(frozen=True, slots=True)
class Operacao:
    metodo: str
    caminho: str
    resumo: str
    parametros_caminho: tuple[str, ...]
    tem_consulta: bool
    corpo: str | None  # "json", "formulario" ou None
    idempotencia: bool

    @property
    def nome_py(self) -> str:
        partes = [self.metodo]
        for segmento in self.caminho.strip("/").split("/"):
            if not segmento:
                continue
            if segmento.startswith("{"):
                partes += ["por", segmento.strip("{}")]
            else:
                partes.append(segmento)
        return re.sub(r"[^0-9a-zA-Z]+", "_", "_".join(partes)).strip("_").lower()

    @property
    def nome_ts(self) -> str:
        primeira, *resto = self.nome_py.split("_")
        return primeira + "".join(p[:1].upper() + p[1:] for p in resto)


def operacoes(contrato: dict[str, Any]) -> list[Operacao]:
    """Operações públicas do contrato, em ordem de caminho e verbo."""
    lista: list[Operacao] = []
    for caminho, itens in sorted(contrato["paths"].items()):
        if excluida(caminho):
            continue
        for metodo in METODOS_HTTP:
            if metodo not in itens:
                continue
            op = itens[metodo]
            parametros = op.get("parameters", [])
            conteudo = (op.get("requestBody") or {}).get("content", {})
            corpo = (
                "formulario"
                if "multipart/form-data" in conteudo
                else ("json" if "application/json" in conteudo else None)
            )
            lista.append(
                Operacao(
                    metodo=metodo,
                    caminho=caminho,
                    resumo=" ".join((op.get("summary") or "").split()),
                    parametros_caminho=tuple(p["name"] for p in parametros if p["in"] == "path"),
                    tem_consulta=any(p["in"] == "query" for p in parametros),
                    corpo=corpo,
                    idempotencia=any(
                        p["in"] == "header" and p["name"].lower() == "idempotency-key"
                        for p in parametros
                    ),
                )
            )
    nomes = [o.nome_py for o in lista]
    repetidos = {n for n in nomes if nomes.count(n) > 1}
    if repetidos:
        raise SystemExit(f"nome de método repetido: {sorted(repetidos)}")
    for op in lista:
        for nome in op.parametros_caminho:
            if not nome.isidentifier() or keyword.iskeyword(nome):
                raise SystemExit(f"parâmetro de caminho sem nome válido: {nome!r} em {op.caminho}")
    return lista


def _doc_py(texto: str) -> str:
    return texto.replace("\\", "\\\\").replace('"""', "'''")


def _doc_ts(texto: str) -> str:
    return texto.replace("*/", "*\\/")


def gerar_py(lista: list[Operacao]) -> str:
    linhas = [
        '"""Um método por rota pública da API (`Cliente.rotas`).',
        "",
        "GERADO por `python -m scripts.gerar_sdk_rotas` a partir do `openapi.json`. Não edite à mão: o `--check` do",
        "gate reprova. Os métodos escritos à mão em `notasbr.cliente` continuam sendo a porta recomendada; estes",
        "garantem que nenhuma rota pública fique sem chamada pelo SDK.",
        "",
        "Cada método devolve o JSON decodificado, `bytes` (PDF, XML, texto) ou `None` (204), e levanta",
        "`notasbr.cliente.ErroApi` com o `codigo` estável do catálogo quando a API recusa.",
        '"""',
        "",
        "from __future__ import annotations",
        "",
        "from collections.abc import Mapping",
        "from typing import Any, Protocol",
        "from urllib.parse import quote",
        "",
        "#: Campo de formulário: texto, ou arquivo como `(nome, conteúdo, tipo)`.",
        "CampoFormulario = str | tuple[str, bytes, str]",
        "",
        "",
        "class Chamar(Protocol):",
        '    """Executa a chamada; implementado por `notasbr.cliente.Cliente`."""',
        "",
        "    def __call__(",
        "        self,",
        "        metodo: str,",
        "        caminho: str,",
        "        *,",
        "        consulta: Mapping[str, Any] | None = None,",
        "        corpo: Any = None,",
        "        formulario: Mapping[str, CampoFormulario] | None = None,",
        "        idempotency_key: str | None = None,",
        "        cabecalhos: Mapping[str, str] | None = None,",
        "    ) -> Any: ...",
        "",
        "",
        "def _p(valor: object) -> str:",
        '    """Parâmetro de caminho codificado: `/`, `?` e `#` não mudam a rota chamada."""',
        '    return quote(str(valor), safe="")',
        "",
        "",
        "class Rotas:",
        f'    """{len(lista)} rotas públicas do contrato, uma por método."""',
        "",
        "    def __init__(self, chamar: Chamar) -> None:",
        "        self._chamar = chamar",
    ]
    for op in lista:
        assinatura = ["self", *(f"{n}: str | int" for n in op.parametros_caminho), "*"]
        argumentos: list[str] = []
        if op.tem_consulta:
            assinatura.append("consulta: Mapping[str, Any] | None = None")
            argumentos.append("consulta=consulta")
        if op.corpo == "json":
            assinatura.append("corpo: Any = None")
            argumentos.append("corpo=corpo")
        elif op.corpo == "formulario":
            assinatura.append("formulario: Mapping[str, CampoFormulario] | None = None")
            argumentos.append("formulario=formulario")
        if op.idempotencia:
            assinatura.append("idempotency_key: str | None = None")
            argumentos.append("idempotency_key=idempotency_key")
        assinatura.append("cabecalhos: Mapping[str, str] | None = None")
        argumentos.append("cabecalhos=cabecalhos")
        caminho = re.sub(r"\{(\w+)\}", r"{_p(\1)}", op.caminho)
        prefixo_f = "f" if op.parametros_caminho else ""
        resumo = f" — {_doc_py(op.resumo)}" if op.resumo else ""
        linhas += [
            "",
            f"    def {op.nome_py}(",
            *(f"        {a}," for a in assinatura),
            "    ) -> Any:",
            f'        """`{op.metodo.upper()} {op.caminho}`{resumo}"""',
            "        return self._chamar(",
            f'            "{op.metodo.upper()}",',
            f'            {prefixo_f}"{caminho}",',
            *(f"            {a}," for a in argumentos),
            "        )",
        ]
    return "\n".join(linhas) + "\n"


def gerar_ts(lista: list[Operacao]) -> str:
    linhas = [
        INICIO_TS,
        "",
        "/** Opções de uma chamada por `ClienteNotas.rotas`. Só preencha o que a rota aceita. */",
        "export interface OpcoesRota {",
        "  /** Parâmetros de consulta; `undefined` e `null` ficam de fora. */",
        "  consulta?: Record<string, string | number | boolean | null | undefined>;",
        "  /** Corpo JSON. */",
        "  corpo?: unknown;",
        "  /** Corpo `multipart/form-data` (upload de certificado, XML de lote ou de representação). */",
        "  formulario?: Record<string, string | Blob>;",
        "  /** `Idempotency-Key`: repetir a mesma chave é o único retry seguro de emissão. */",
        "  idempotencyKey?: string;",
        "  cabecalhos?: Record<string, string>;",
        "}",
        "",
        "/** Executa a chamada; implementado por `ClienteNotas`. */",
        "export type ChamarRota = (metodo: string, caminho: string, opcoes: OpcoesRota) => Promise<unknown>;",
        "",
        "/**",
        f" * {len(lista)} rotas públicas do contrato, uma por método. GERADO a partir do `openapi.json`.",
        " *",
        " * Devolve o JSON decodificado, o texto (XML, Markdown), um `ArrayBuffer` (PDF) ou `undefined` (204), e",
        " * lança `ErroApi` com o `codigo` estável quando a API recusa.",
        " */",
        "export class Rotas {",
        "  readonly #chamar: ChamarRota;",
        "",
        "  constructor(chamar: ChamarRota) {",
        "    this.#chamar = chamar;",
        "  }",
    ]
    for op in lista:
        parametros = [
            *(f"{n}: string | number" for n in op.parametros_caminho),
            "opcoes: OpcoesRota = {}",
        ]
        caminho = re.sub(r"\{(\w+)\}", r"${encodeURIComponent(\1)}", op.caminho)
        resumo = f" — {_doc_ts(op.resumo)}" if op.resumo else ""
        linhas += [
            "",
            f"  /** `{op.metodo.upper()} {op.caminho}`{resumo} */",
            f"  {op.nome_ts}({', '.join(parametros)}): Promise<unknown> {{",
            f'    return this.#chamar("{op.metodo.upper()}", `{caminho}`, opcoes);',
            "  }",
        ]
    linhas += ["}", "", FIM_TS]
    return "\n".join(linhas)


def aplicar_ts(fonte: str, regiao: str) -> str:
    inicio = fonte.find(INICIO_TS)
    fim = fonte.find(FIM_TS)
    if inicio < 0 or fim < inicio:
        raise SystemExit(f"marcadores {INICIO_TS!r} e {FIM_TS!r} não encontrados em {DESTINO_TS}")
    return fonte[:inicio] + regiao + fonte[fim + len(FIM_TS) :]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compara sem gravar")
    args = parser.parse_args(argv)

    lista = operacoes(json.loads(OPENAPI.read_text(encoding="utf-8")))
    saidas = {
        DESTINO_PY: gerar_py(lista),
        DESTINO_TS: aplicar_ts(DESTINO_TS.read_text(encoding="utf-8"), gerar_ts(lista)),
    }
    divergentes = [
        destino
        for destino, conteudo in saidas.items()
        if not destino.exists() or destino.read_text(encoding="utf-8") != conteudo
    ]
    if args.check:
        if divergentes:
            nomes = ", ".join(str(d.relative_to(RAIZ)) for d in divergentes)
            print(
                f"rotas dos SDKs desatualizadas: {nomes}. Rode `python -m scripts.gerar_sdk_rotas`."
            )
            return 1
        print(f"rotas dos SDKs em dia ({len(lista)} operações públicas).")
        return 0
    for destino in divergentes:
        destino.write_text(saidas[destino], encoding="utf-8", newline="\n")
    print(f"{len(lista)} operações públicas; {len(divergentes)} arquivo(s) gravado(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
