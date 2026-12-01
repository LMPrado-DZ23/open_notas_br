"""Extrai a tabela NCM oficial (Siscomex) para o formato compacto do pacote.

Fonte: API pública do Portal Único do Comércio Exterior
(`https://portalunico.siscomex.gov.br/classif/api/publico/nomenclatura/download/json`), que publica a
Nomenclatura Comum do Mercosul com descrição, vigência e ato legal de cada código.

Por que um script e não dados digitados à mão: a tabela tem ~15 mil linhas, muda por ato da Gecex e o
arquivo oficial traz a data da última atualização. Com o script, atualizar é rodar de novo sobre o arquivo
novo — e o `sha256` do arquivo de origem fica registrado no JSON gerado.

Uso::

    python -m scripts.extrair_ncm sources/oficiais/ncm-siscomex-AAAAMMDD.json
"""

from __future__ import annotations

import gzip
import hashlib
import json
import sys
from datetime import date
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
DESTINO = RAIZ / "app" / "tax" / "data" / "ncm.json.gz"

URL_OFICIAL = "https://portalunico.siscomex.gov.br/classif/api/publico/nomenclatura/download/json"


def _limpar(texto: str | None) -> str:
    return " ".join((texto or "").split())


def extrair(origem: Path) -> dict[str, object]:
    bruto = json.loads(origem.read_text(encoding="utf-8"))
    nomenclaturas = bruto.get("Nomenclaturas")
    if not isinstance(nomenclaturas, list) or not nomenclaturas:
        raise SystemExit(f"arquivo sem 'Nomenclaturas': {origem}")

    itens: list[dict[str, str]] = []
    for registro in nomenclaturas:
        codigo = _limpar(registro.get("Codigo")).replace(".", "")
        if not codigo:
            continue
        # O ato legal fica no arquivo de origem (em `sources/`, com hash). Aqui só o necessário para
        # validar e descrever: guardar o ato em 15 mil linhas dobraria o pacote sem uso em runtime.
        itens.append(
            {
                "codigo": codigo,
                "descricao": _limpar(registro.get("Descricao")),
                "inicio": _limpar(registro.get("Data_Inicio")),
                "fim": _limpar(registro.get("Data_Fim")),
            }
        )

    # Ordem estável: a tabela é grande e o diff entre versões precisa ser legível.
    itens.sort(key=lambda item: (len(item["codigo"]), item["codigo"]))

    return {
        "fonte": "Siscomex — Portal Único do Comércio Exterior (NCM)",
        "url": URL_OFICIAL,
        "arquivo_origem": origem.name,
        "sha256_origem": hashlib.sha256(origem.read_bytes()).hexdigest(),
        "atualizacao_declarada": _limpar(bruto.get("Data_Ultima_Atualizacao_NCM")),
        "extraido_em": date.today().isoformat(),
        "gerado_por": "scripts/extrair_ncm.py",
        "aviso": (
            "Dado de referência oficial. A tabela é versionada por vigência: use a data da operação "
            "para decidir se o código vale, não apenas a existência do código."
        ),
        "total": len(itens),
        "ncm": itens,
    }


def main(argv: list[str] | None = None) -> int:
    argumentos = list(sys.argv[1:] if argv is None else argv)
    if len(argumentos) != 1:
        print("uso: python -m scripts.extrair_ncm <arquivo.json>", file=sys.stderr)
        return 2
    origem = Path(argumentos[0])
    if not origem.is_file():
        print(f"arquivo de origem não encontrado: {origem}", file=sys.stderr)
        return 2

    dados = extrair(origem)
    DESTINO.parent.mkdir(parents=True, exist_ok=True)
    # Gzip: o JSON compacto tem ~1,9 MB e o gzip sai com ~250 KB, carregado uma vez em memória.
    conteudo = json.dumps(dados, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    DESTINO.write_bytes(gzip.compress(conteudo, 9))
    print(
        f"{DESTINO.relative_to(RAIZ)}: {dados['total']} códigos, {DESTINO.stat().st_size // 1024} KB "
        f"| origem {dados['sha256_origem'][:16]}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
