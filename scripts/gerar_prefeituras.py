"""Lista as prefeituras com sistema próprio de NFS-e que o motor atende, do dado versionado.

Grava o bloco entre as marcas em `docs/NFSE-MUNICIPAL-ABRASF.md`. As cidades saem de `data/nfse-municipios-abrasf.json`;
"construído" é a própria conferência da emissão sobre o provedor; simulador e prefeitura saem de
`data/nfse-comprovacao-municipal.json`.

    python -m scripts.gerar_prefeituras            # grava
    python -m scripts.gerar_prefeituras --check    # confere, sem gravar
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from app.danfse import localidades
from app.db.models.municipio import EncodingXML, MunicipioNFSe, ProvedorNFSe
from app.nfse.abrasf204.roteamento import (
    CodigoRotaMunicipal,
    ErroRotaMunicipal,
    configuracao_do_registro,
)
from app.nfse.cidade import comprovacoes

RAIZ = Path(__file__).resolve().parent.parent
CADASTRO = RAIZ / "data" / "nfse-municipios-abrasf.json"
DOCUMENTO = RAIZ / "docs" / "NFSE-MUNICIPAL-ABRASF.md"
INICIO = "<!-- prefeituras: gerado por scripts/gerar_prefeituras.py -->"
FIM = "<!-- /prefeituras -->"
_REAL = {"homologacao_real": "homologação real", "producao_real": "produção real"}


def tem_driver(provedor: str) -> bool:
    """A emissão aceita o provedor? Registro sem URL: com driver, a recusa é outra."""
    registro = MunicipioNFSe(
        codigo_ibge="0000000",
        provedor=ProvedorNFSe(provedor),
        encoding=EncodingXML.UTF8,
        homologado=False,
    )
    try:
        configuracao_do_registro(registro, ambiente="homologacao")
    except ErroRotaMunicipal as exc:
        return exc.codigo is not CodigoRotaMunicipal.PROVEDOR_SEM_DRIVER
    raise AssertionError("registro sem URL não pode ser aceito")  # pragma: no cover - invariante


def _sim(valor: object) -> str:
    return "sim" if valor else "não"


def gerar() -> str:
    dados = comprovacoes()
    simulados = dados["simulador"]
    municipais = {
        p["codigo_ibge"]: _REAL[p["nivel"]] for p in dados["cidades"] if p["rota"] == "municipal"
    }
    cadastro = json.loads(CADASTRO.read_text(encoding="utf-8"))["municipios"]
    cidades = sorted(
        ((*localidades.municipio(item["codigo_ibge"]), item) for item in cadastro),
        key=lambda c: (c[1], c[0]),
    )
    linhas = [
        INICIO,
        "",
        "Padrões com driver:",
        "",
        "| Padrão | Construído | Testado no simulador | Provado na prefeitura |",
        "|---|---|---|---|",
    ]
    for padrao in (p.value for p in ProvedorNFSe):
        if not tem_driver(padrao):
            continue
        teste = simulados.get(padrao)
        provas = sorted(
            {
                municipais[item["codigo_ibge"]]
                for *_, item in cidades
                if item["provedor"] == padrao and item["codigo_ibge"] in municipais
            }
        )
        linhas.append(
            f"| `{padrao}` | sim | {f'sim (`{teste}`)' if teste else 'não'} | {', '.join(provas) or 'não'} |"
        )
    linhas += ["", "Prefeituras com sistema próprio que o motor atende:", ""]
    if cidades:
        linhas += [
            "| Cidade | UF | Padrão | Construído | Testado no simulador | Provado na prefeitura |",
            "|---|---|---|---|---|---|",
        ]
        linhas += [
            f"| {nome} | {uf} | `{item['provedor']}` | {_sim(tem_driver(item['provedor']))} "
            f"| {_sim(item['provedor'] in simulados)} | {municipais.get(item['codigo_ibge'], 'não')} |"
            for nome, uf, item in cidades
        ]
    else:
        linhas.append(
            "Nenhuma prefeitura cadastrada em `data/nfse-municipios-abrasf.json`: o motor não atende, hoje, nenhuma "
            "cidade com sistema próprio."
        )
    return "\n".join([*linhas, "", FIM])


def principal(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--check", action="store_true", help="falha se o documento estiver defasado"
    )
    args = parser.parse_args(argv)

    atual = DOCUMENTO.read_text(encoding="utf-8")
    antes, resto = atual.split(INICIO)
    novo = antes + gerar() + resto.split(FIM)[1]
    if not args.check:
        DOCUMENTO.write_text(novo, encoding="utf-8", newline="\n")
        return 0
    if novo != atual:
        print("lista de prefeituras defasada: rode python -m scripts.gerar_prefeituras")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(principal())
