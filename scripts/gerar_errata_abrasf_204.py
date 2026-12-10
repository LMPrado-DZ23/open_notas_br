"""Gera a cópia de trabalho (errata) do XSD oficial da NFS-e ABRASF 2.04.

**Por que existe.** O arquivo oficial `schema nfse v2-04.xsd` (pacote `schema-nfse-v2-04`, ABRASF,
26/09/2018) declara `minOccurs="1" maxOccurs="1"` no elemento **global** `CompNfse`. A especificação XML
Schema 1.0 não permite `minOccurs`/`maxOccurs` em declaração global (só em partícula local), e o lxml
recusa compilar: ``Element 'xsd:element': The attribute 'minOccurs' is not allowed., line 1356``.

O arquivo oficial **não é editado** (regra do projeto: erratas em overlay). Este script lê os bytes
oficiais de dentro do ZIP versionado em `sources/oficiais/abrasf-nfse-2.04/`, confere o sha256 do ZIP e
do XSD, aplica **uma única substituição exata** e grava a cópia derivada em
`src/notasbr/schemas/abrasf-2.04-errata/`. Qualquer divergência (ZIP trocado, trecho não encontrado ou
encontrado mais de uma vez) aborta em vez de produzir uma errata aproximada.

Diferença exata, e única, entre o oficial e a errata (linhas 1355-1356 do oficial)::

    -  <xsd:element name="CompNfse" type="tcCompNfse" \\r\\n\\t\\tminOccurs="1" maxOccurs="1"/>
    +  <xsd:element name="CompNfse" type="tcCompNfse"/>

Remover os dois atributos não muda o que o XSD aceita: em declaração global eles não têm semântica, e
toda referência a `CompNfse` (`<xsd:element ref="CompNfse" .../>`) já declara a própria cardinalidade.

O pacote oficial **não traz** o `xmldsig-core-schema20020212.xsd` que ele importa. A errata põe ao lado,
com esse nome, os bytes do XMLDSig já versionado em `src/notasbr/schemas/nfse-1.01/xmldsig-core-schema.xsd`
(idêntico ao pacote oficial da NFS-e Nacional de 2026-11-24, conferido por `tests/test_xsd_paridade.py`).

Uso::

    python -m scripts.gerar_errata_abrasf_204 --apply
    python -m scripts.gerar_errata_abrasf_204 --check
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import zipfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
ZIP_OFICIAL = RAIZ / "sources" / "oficiais" / "abrasf-nfse-2.04" / "ABRASF-NFSe-2.04-schemas.zip"
NOME_NO_ZIP = "schema nfse v2-04.xsd"
SHA256_ZIP = "fb072bd0711249211828e977bb6a09163a847c5536687ae454a79438725f349a"
SHA256_XSD_OFICIAL = "3ba59f309ac02d7a4b41712bec75974f201823fa4e31444d27062e4de37673de"

XMLDSIG_ORIGEM = RAIZ / "src" / "notasbr" / "schemas" / "nfse-1.01" / "xmldsig-core-schema.xsd"
SHA256_XMLDSIG = "8c9792a056aedcadfc95bf16f2d7448a35da40df71533e20aea37d0329980c48"

DESTINO = RAIZ / "src" / "notasbr" / "schemas" / "abrasf-2.04-errata"
XSD_ERRATA = DESTINO / "nfse-v2-04-errata.xsd"
XMLDSIG_ERRATA = DESTINO / "xmldsig-core-schema20020212.xsd"

TRECHO_OFICIAL = (
    b'<xsd:element name="CompNfse" type="tcCompNfse" \r\n\t\tminOccurs="1" maxOccurs="1"/>'
)
TRECHO_ERRATA = b'<xsd:element name="CompNfse" type="tcCompNfse"/>'


class ErroErrata(Exception):
    """Fonte oficial diferente da esperada: a errata não é gerada às cegas."""


def _sha256(dados: bytes) -> str:
    return hashlib.sha256(dados).hexdigest()


def xsd_oficial() -> bytes:
    """Bytes do XSD oficial lidos do ZIP versionado, com os dois hashes conferidos."""
    bruto = ZIP_OFICIAL.read_bytes()
    if _sha256(bruto) != SHA256_ZIP:
        raise ErroErrata(f"sha256 do ZIP oficial divergente: {ZIP_OFICIAL}")
    with zipfile.ZipFile(ZIP_OFICIAL) as pacote:
        xsd = pacote.read(NOME_NO_ZIP)
    if _sha256(xsd) != SHA256_XSD_OFICIAL:
        raise ErroErrata(f"sha256 de {NOME_NO_ZIP!r} divergente dentro do ZIP")
    return xsd


def gerar() -> dict[Path, bytes]:
    """Conteúdo esperado de cada arquivo da errata. Determinístico: mesmos bytes de entrada, mesma saída."""
    oficial = xsd_oficial()
    ocorrencias = oficial.count(TRECHO_OFICIAL)
    if ocorrencias != 1:
        raise ErroErrata(
            f"trecho da errata encontrado {ocorrencias} vez(es); esperado exatamente 1"
        )
    xmldsig = XMLDSIG_ORIGEM.read_bytes()
    if _sha256(xmldsig) != SHA256_XMLDSIG:
        raise ErroErrata(f"sha256 do XMLDSig de origem divergente: {XMLDSIG_ORIGEM}")
    return {
        XSD_ERRATA: oficial.replace(TRECHO_OFICIAL, TRECHO_ERRATA),
        XMLDSIG_ERRATA: xmldsig,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gera a errata compilável do XSD ABRASF 2.04.")
    grupo = parser.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--apply", action="store_true", help="grava os arquivos da errata")
    grupo.add_argument("--check", action="store_true", help="sai 1 se a errata em disco divergir")
    args = parser.parse_args(argv)

    esperado = gerar()
    if args.check:
        divergentes = [
            caminho.relative_to(RAIZ).as_posix()
            for caminho, conteudo in esperado.items()
            if not caminho.is_file() or caminho.read_bytes() != conteudo
        ]
        if divergentes:
            print("[FALHOU] errata ABRASF 2.04 diverge do gerado: " + ", ".join(divergentes))
            return 1
        print(f"[OK] errata ABRASF 2.04 confere ({len(esperado)} arquivo(s))")
        return 0

    DESTINO.mkdir(parents=True, exist_ok=True)
    for caminho, conteudo in esperado.items():
        caminho.write_bytes(conteudo)
        print(f"gravado {caminho.relative_to(RAIZ).as_posix()} sha256={_sha256(conteudo)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
