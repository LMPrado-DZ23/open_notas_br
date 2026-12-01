"""Extrai a tabela NBS oficial (Anexo B da NFS-e) para o formato do pacote.

Fonte: `sources/oficiais/anexo-b-nbs2-v1.01-20260122.xlsx` (CGNFS-e, NBS 2.0 v1.01), registrado em
`sources/manifest.yaml` como `F-ANEXO-B-NBS2` com o `sha256` do arquivo. O JSON gerado guarda o hash da
origem e a versão declarada, para que a tabela continue rastreável.

Lê a aba `LISTA.NBS_v2.0` (código + descrição) sem dependência nova: `xlsx` é um ZIP de XML, e o projeto
não usa `openpyxl` — adicionar dependência para ler uma planilha versionada seria custo sem retorno.

A outra aba (`LISTA.SERV.NAC.`) tem os códigos de tributação nacional (5 dígitos) e **não** é a NBS; fica
para um extrator próprio se o produto precisar validar `cTribNac` por tabela.

Uso::

    python -m scripts.extrair_nbs sources/oficiais/anexo-b-nbs2-v1.01-20260122.xlsx
"""

from __future__ import annotations

import gzip
import hashlib
import json
import sys
import zipfile
from datetime import date
from pathlib import Path
from xml.etree import ElementTree as ET

RAIZ = Path(__file__).resolve().parent.parent
DESTINO = RAIZ / "app" / "tax" / "data" / "nbs.json.gz"

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
ABA = "LISTA.NBS_v2.0"


def _textos_compartilhados(pacote: zipfile.ZipFile) -> list[str]:
    raiz = ET.fromstring(pacote.read("xl/sharedStrings.xml"))
    return [
        "".join(no.text or "" for no in item.iter(f"{NS}t")) for item in raiz.findall(f"{NS}si")
    ]


def _linhas(pacote: zipfile.ZipFile, caminho: str, textos: list[str]) -> list[list[str]]:
    raiz = ET.fromstring(pacote.read(caminho))
    resultado: list[list[str]] = []
    for linha in raiz.iter(f"{NS}row"):
        valores: list[str] = []
        for celula in linha.iter(f"{NS}c"):
            valor = celula.find(f"{NS}v")
            if valor is None:
                valores.append("")
            elif celula.get("t") == "s":
                valores.append(textos[int(valor.text or "0")])
            else:
                valores.append(valor.text or "")
        resultado.append(valores)
    return resultado


def _aba(pacote: zipfile.ZipFile, nome: str) -> str:
    """Resolve o caminho do XML pelo nome visível da aba (não pela ordem dos arquivos)."""
    livro = ET.fromstring(pacote.read("xl/workbook.xml"))
    rels = ET.fromstring(pacote.read("xl/_rels/workbook.xml.rels"))
    mapa = {rel.get("Id"): rel.get("Target") for rel in rels}
    ns_r = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
    for folha in livro.iter(f"{NS}sheet"):
        if folha.get("name") == nome:
            alvo = mapa[folha.attrib[ns_r]]
            return alvo if alvo.startswith("xl/") else f"xl/{alvo}"
    raise SystemExit(f"aba não encontrada no arquivo: {nome}")


def _normalizar(codigo: str) -> str:
    return "".join(ch for ch in codigo if ch.isdigit())


def extrair(origem: Path) -> dict[str, object]:
    with zipfile.ZipFile(origem) as pacote:
        textos = _textos_compartilhados(pacote)
        linhas = _linhas(pacote, _aba(pacote, ABA), textos)

    if not linhas:
        raise SystemExit(f"aba {ABA} vazia em {origem.name}")

    itens: list[dict[str, str]] = []
    for linha in linhas[1:]:  # primeira linha é cabeçalho
        if len(linha) < 2:
            continue
        codigo = _normalizar(linha[0])
        descricao = " ".join(linha[1].split())
        if not codigo or not descricao:
            continue
        itens.append({"codigo": codigo, "descricao": descricao, "formato_origem": linha[0].strip()})

    itens.sort(key=lambda item: (len(item["codigo"]), item["codigo"]))

    return {
        "fonte": "CGNFS-e — Anexo B, NBS 2.0 lista de serviço nacional v1.01 (2026-01-22)",
        "id_manifesto": "F-ANEXO-B-NBS2",
        "arquivo_origem": origem.name,
        "sha256_origem": hashlib.sha256(origem.read_bytes()).hexdigest(),
        "aba": ABA,
        "extraido_em": date.today().isoformat(),
        "gerado_por": "scripts/extrair_nbs.py",
        "aviso": (
            "Dado de referência oficial. O código NBS tem 9 dígitos no DPS (`cNBS`); a planilha traz "
            "formatos com ponto em níveis diferentes, e o código aqui é sempre só dígitos."
        ),
        "total": len(itens),
        "nbs": itens,
    }


def main(argv: list[str] | None = None) -> int:
    argumentos = list(sys.argv[1:] if argv is None else argv)
    if len(argumentos) != 1:
        print("uso: python -m scripts.extrair_nbs <arquivo.xlsx>", file=sys.stderr)
        return 2
    origem = Path(argumentos[0])
    if not origem.is_file():
        print(f"arquivo de origem não encontrado: {origem}", file=sys.stderr)
        return 2

    dados = extrair(origem)
    DESTINO.parent.mkdir(parents=True, exist_ok=True)
    conteudo = json.dumps(dados, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    DESTINO.write_bytes(gzip.compress(conteudo, 9))
    print(
        f"{DESTINO.relative_to(RAIZ)}: {dados['total']} códigos, {DESTINO.stat().st_size // 1024} KB "
        f"| origem {str(dados['sha256_origem'])[:16]}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
