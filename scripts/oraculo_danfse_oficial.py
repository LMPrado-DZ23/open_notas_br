"""Constrói o oráculo oficial do DANFSe: o gerador em Go da Receita Federal, fixado por commit.

Fonte: https://github.com/ReceitaFederal/calculadora-rtc-gerador-danfse (licença MIT), no commit
`SHA` abaixo (tag 1.0.0). O commit é fixo de propósito: oráculo que muda sozinho faz o CI quebrar
por mudança de terceiro, e uma atualização tem de aparecer no diff deste arquivo.

O que o script faz, e só isto:

1. busca o commit fixado (`git fetch --depth 1 <url> <sha>`) para `.cache/danfse-oficial/<sha>/fonte`
   e confere que o HEAD é exatamente esse SHA;
2. copia o nosso extrator (`tests/danfse_oracle_oficial/extrator/main.go`) para dentro do checkout —
   os pacotes `internal/` do gerador só podem ser importados de dentro do próprio módulo;
3. compila com `go build -trimpath -mod=readonly` (o `go.sum` do gerador confere cada dependência).

Nenhum script do repositório da Receita é executado: só o compilador Go roda sobre o código dele.

Uso::

    python -m scripts.oraculo_danfse_oficial           # constrói (ou reaproveita) e imprime o caminho
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess  # nosec B404 - chama git e go com argumentos fixos, sem shell
import sys
from collections.abc import Callable
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]

REPOSITORIO = "https://github.com/ReceitaFederal/calculadora-rtc-gerador-danfse.git"
SHA = "8d79e6b2f7fad6375340afcb51c85ed370c64a14"
"""Commit fixado do gerador oficial (tag 1.0.0, 22/10/2026)."""

EXTRATOR = RAIZ / "tests" / "danfse_oracle_oficial" / "extrator" / "main.go"
CACHE = RAIZ / ".cache" / "danfse-oficial" / SHA
PACOTE = "cmd/open-notas-br-oraculo"


def binario() -> Path:
    """Caminho do executável do oráculo (pode ainda não existir).

    O nome leva o hash do extrator: mudou o `main.go`, o binário antigo não é reaproveitado.
    """
    versao = hashlib.sha256(EXTRATOR.read_bytes()).hexdigest()[:12]
    sufixo = ".exe" if sys.platform == "win32" else ""
    return CACHE / f"danfse-oraculo-{versao}{sufixo}"


def _rodar(*argumentos: str, cwd: Path | None = None) -> str:
    resultado = subprocess.run(  # nosec B603 - argumentos fixos, sem shell
        argumentos, cwd=cwd, check=True, capture_output=True, text=True
    )
    return resultado.stdout.strip()


def _liberar(funcao: Callable[[str], object], alvo: str, _erro: BaseException) -> None:
    """No Windows o git grava os pacotes como somente leitura; o `rmtree` precisa liberar."""
    os.chmod(alvo, stat.S_IRWXU)
    funcao(alvo)


def _checkout(fonte: Path) -> None:
    if fonte.exists():
        shutil.rmtree(fonte, onexc=_liberar)
    fonte.mkdir(parents=True)
    _rodar("git", "init", "--quiet", cwd=fonte)
    _rodar("git", "fetch", "--quiet", "--depth", "1", REPOSITORIO, SHA, cwd=fonte)
    _rodar("git", "checkout", "--quiet", "--detach", "FETCH_HEAD", cwd=fonte)
    head = _rodar("git", "rev-parse", "HEAD", cwd=fonte)
    if head != SHA:
        raise RuntimeError(f"checkout do gerador oficial em {head}, esperado {SHA}")


def construir() -> Path:
    """Busca o commit fixado, compila o extrator dentro dele e devolve o executável."""
    destino = binario()
    if destino.is_file():
        return destino
    fonte = CACHE / "fonte"
    _checkout(fonte)
    pacote = fonte / PACOTE
    pacote.mkdir(parents=True)
    shutil.copyfile(EXTRATOR, pacote / "main.go")
    # GOTOOLCHAIN=local: Go mais antigo que o `go.mod` do gerador falha aqui, em vez de baixar outro.
    ambiente = {
        **os.environ,
        "CGO_ENABLED": "0",
        "GOFLAGS": "-mod=readonly",
        "GOTOOLCHAIN": "local",
    }
    subprocess.run(  # nosec B603 - argumentos fixos, sem shell
        ["go", "build", "-trimpath", "-o", str(destino), f"./{PACOTE}"],
        cwd=fonte,
        env=ambiente,
        check=True,
    )
    return destino


def main() -> int:
    try:
        caminho = construir()
    except (OSError, subprocess.CalledProcessError, RuntimeError) as erro:
        print(f"[FALHOU] oráculo oficial do DANFSe: {erro}")
        # `_rodar` captura a saída do git: sem isto, "SHA não encontrado" e "sem rede" dão a mesma linha.
        detalhe = (getattr(erro, "stderr", None) or "").strip()
        if detalhe:
            print(detalhe)
        return 1
    print(f"[OK] oráculo oficial do DANFSe ({SHA[:12]}): {caminho}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
