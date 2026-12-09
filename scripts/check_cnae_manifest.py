"""Confere hash e estrutura da tabela de subclasses CNAE do IBGE."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
MANIFESTO = RAIZ / "data/cnae_manifest.json"


def verificar() -> tuple[int, str]:
    manifesto = json.loads(MANIFESTO.read_text(encoding="utf-8-sig"))
    arquivo = RAIZ / "data" / manifesto["arquivo"]
    conteudo = arquivo.read_bytes()
    if len(conteudo) != manifesto["bytes"]:
        raise ValueError("tamanho em bytes da tabela CNAE diverge do manifesto")
    digest = hashlib.sha256(conteudo).hexdigest()
    if digest != manifesto["sha256"]:
        raise ValueError("hash SHA-256 da tabela CNAE diverge do manifesto")
    dados = json.loads(conteudo)
    if not isinstance(dados, list) or len(dados) != manifesto["registros"]:
        raise ValueError("quantidade de subclasses CNAE diverge do manifesto")
    codigos = [item.get("id") for item in dados]
    if any(
        not isinstance(codigo, str) or len(codigo) != 7 or not codigo.isdigit()
        for codigo in codigos
    ):
        raise ValueError(
            "a API CNAE retornou identificador de subclasse fora do padrão de 7 dígitos"
        )
    if len(codigos) != len(set(codigos)):
        raise ValueError("a tabela CNAE contém identificadores duplicados")
    return len(dados), digest


def main() -> int:
    try:
        total, digest = verificar()
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as erro:
        print(f"[FALHOU] {erro}")
        return 1
    print(f"[OK] CNAE IBGE: {total} subclasses; SHA-256 {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
