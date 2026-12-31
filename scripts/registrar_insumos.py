"""Registra no `sources/manifest.yaml` os arquivos de um pacote de insumos, conferindo hash.

O dono entrega pacotes grandes (às vezes 150+ MB, 200 arquivos) com um `MANIFESTO.tsv` ao lado, que traz
caminho, bytes, sha256, tipo, URL e descrição de cada arquivo. Digitar isso à mão no YAML é inviável e, pior,
não verificável.

Este script:

1. **confere** cada arquivo contra o TSV (bytes e sha256). Divergência **aborta** antes de gravar qualquer
   coisa — evidência que não bate não entra no repositório;
2. gera uma entrada de manifesto por arquivo, com id derivado do caminho (idempotente: rodar duas vezes não
   duplica);
3. marca entradas já existentes (mesmo `arquivo`) como preservadas, para não reescrever procedência que tem
   nota manual.

Uso::

    python -m scripts.registrar_insumos sources/insumos-INSUMOS.tsv --base sources/oficiais/insumos-...
    python -m scripts.registrar_insumos sources/insumos-INSUMOS.tsv --check
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import posixpath
import re
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
MANIFESTO = RAIZ / "sources" / "manifest.yaml"
FIM_LISTA = "\nnao_encontrado:"


def _slug(texto: str) -> str:
    limpo = re.sub(r"[^a-z0-9]+", "-", texto.lower()).strip("-")
    return re.sub(r"-{2,}", "-", limpo)


def _id_do_caminho(caminho: str) -> str:
    partes = Path(caminho).parts
    pasta = partes[0] if len(partes) > 1 else "raiz"
    nome = Path(caminho).stem
    return f"F-INS-{_slug(pasta)}-{_slug(nome)}"[:80]


def _ler_tsv(caminho: Path) -> list[dict[str, str]]:
    with caminho.open(encoding="utf-8") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def _sha256(arquivo: Path) -> str:
    digest = hashlib.sha256()
    with arquivo.open("rb") as fh:
        for bloco in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(bloco)
    return digest.hexdigest()


def conferir(linhas: list[dict[str, str]], base: Path) -> list[str]:
    """Devolve a lista de problemas. Vazia = tudo confere."""
    problemas: list[str] = []
    for linha in linhas:
        arquivo = base / linha["arquivo"]
        if not arquivo.is_file():
            problemas.append(f"ausente: {linha['arquivo']}")
            continue
        tamanho = arquivo.stat().st_size
        if tamanho != int(linha["bytes"]):
            problemas.append(f"tamanho: {linha['arquivo']} ({tamanho} != {linha['bytes']})")
            continue
        if _sha256(arquivo) != linha["sha256"]:
            problemas.append(f"sha256: {linha['arquivo']}")
    return problemas


def entradas(linhas: list[dict[str, str]]) -> list[str]:
    blocos: list[str] = []
    for linha in linhas:
        identificador = _id_do_caminho(linha["arquivo"])
        bloco = (
            f"  - id: {identificador}\n"
            f"    requisito: [{linha.get('requisito') or 'REQ-2'}]\n"
            f"    titulo: {_yaml(linha['descricao'][:180])}\n"
            f"    arquivo: {posixpath.normpath('sources/oficiais/insumos-2026-12-03/' + linha['arquivo'])}\n"
            f"    bytes: {linha['bytes']}\n"
            f"    sha256: {linha['sha256']}\n"
            f"    url_arquivo: {_yaml(linha['url'])}\n"
            f'    data_acesso: "{linha["obtido_em"]}"\n'
            f"    tipo: {_yaml(linha.get('tipo', '')[:80])}\n"
            "    status_coleta: coletado\n"
        )
        blocos.append(bloco)
    return blocos


def _yaml(texto: str) -> str:
    """Escapa para YAML de uma linha, preservando o texto legível."""
    substituido = texto.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{substituido}"'


def registrar(linhas: list[dict[str, str]], manifesto: Path = MANIFESTO) -> tuple[int, int]:
    """Acrescenta as entradas que ainda não existem. Devolve (novas, preservadas)."""
    texto = manifesto.read_text(encoding="utf-8")
    existentes = set(re.findall(r"^\s+arquivo:\s*(\S+)$", texto, re.MULTILINE))
    novas = 0
    preservadas = 0
    blocos: list[str] = []
    for bloco in entradas(linhas):
        caminho = re.search(r"^\s+arquivo:\s*(\S+)$", bloco, re.MULTILINE)
        if caminho and caminho.group(1) in existentes:
            preservadas += 1
            continue
        blocos.append(bloco)
        novas += 1
    if not blocos:
        return 0, preservadas

    # Lista `fontes:` já existe; só as entradas novas entram antes de `nao_encontrado:`.
    fim = texto.index(FIM_LISTA)
    texto = texto[:fim] + "".join(blocos) + texto[fim:]
    manifesto.write_text(texto, encoding="utf-8")
    return novas, preservadas


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tsv", help="caminho do MANIFESTO.tsv")
    parser.add_argument("--base", default="sources/oficiais/insumos-2026-12-03")
    parser.add_argument("--check", action="store_true", help="só confere, sem gravar")
    args = parser.parse_args(argv)

    tsv = Path(args.tsv)
    base = RAIZ / args.base
    if not tsv.is_file():
        print(f"manifesto ausente: {tsv}", file=sys.stderr)
        return 2
    linhas = _ler_tsv(tsv)
    problemas = conferir(linhas, base)
    if problemas:
        print(f"{len(problemas)} problema(s); nada foi gravado:", file=sys.stderr)
        for problema in problemas[:20]:
            print(f"  {problema}", file=sys.stderr)
        return 1

    if args.check:
        print(f"{len(linhas)} arquivo(s) conferem com o manifesto")
        return 0

    novas, preservadas = registrar(linhas)
    print(f"registradas: {novas} nova(s) | preservadas: {preservadas} já existente(s)")
    return 0


if __name__ == "__main__":  # pragma: no cover - ponto de entrada
    raise SystemExit(main())
