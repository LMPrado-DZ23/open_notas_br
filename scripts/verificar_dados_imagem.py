"""Exercita as cargas de dados de runtime e falha em qualquer arquivo ausente.

Roda em dois lugares, com o mesmo código:

- **dentro da imagem Docker** (job "Imagem Docker" do CI): `python -m scripts.verificar_dados_imagem`.
  Prova que `data/`, as tabelas do Simples, os catálogos, os municípios do IBGE e o manifesto dos XSD
  chegaram ao container e abrem (um `FileNotFoundError` aqui é o defeito de empacotamento);
- **no teste-guarda** (`tests/test_imagem_docker.py`), com `--json`: o interpretador novo registra todo
  arquivo aberto sob a raiz do repositório e o teste compara com o que o `Dockerfile` copia.

Saída: uma linha por carga (`OK`/`FALHA`). Código de saída 0 só se todas passarem.

`--json` imprime, em vez do texto, `{"raiz": ..., "resultados": [...], "abertos": [...]}`, onde `abertos`
são os caminhos (relativos à raiz, com `/`) que o processo tentou abrir, existentes ou não.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import pkgutil
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent

# O que o interpretador abre e não é dado do projeto: ambiente virtual, caches e controle de versão.
_PASTAS_IGNORADAS = {
    ".venv",
    "venv",
    ".git",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
}


@dataclass(frozen=True, slots=True)
class Resultado:
    nome: str
    ok: bool
    detalhe: str


# --- registro de aberturas ------------------------------------------------------------------------

_abertos: set[str] = set()


def _registrar(evento: str, argumentos: tuple[object, ...]) -> None:
    if evento != "open" or not argumentos:
        return
    caminho = argumentos[0]
    if isinstance(caminho, bytes | str | os.PathLike):
        _abertos.add(os.path.realpath(os.fsdecode(caminho)))


def iniciar_auditoria() -> None:
    sys.addaudithook(_registrar)


def abertos_sob_a_raiz() -> list[str]:
    """Caminhos abertos dentro do repositório, relativos à raiz.

    `.env*` fica de fora de propósito: o `pydantic-settings` procura o arquivo se ele existir, e ele
    **nunca** entra na imagem (segredo) — não é dado de runtime.
    """
    raiz = os.path.realpath(RAIZ)
    achados: set[str] = set()
    for caminho in _abertos:
        try:
            relativo = Path(caminho).relative_to(raiz)
        except ValueError:
            continue
        partes = relativo.parts
        if not partes or _PASTAS_IGNORADAS.intersection(partes) or partes[-1].startswith(".env"):
            continue
        achados.add(relativo.as_posix())
    return sorted(achados)


# --- cargas ---------------------------------------------------------------------------------------


def _carga(modulo: str, funcao: str, *args: object, **kwargs: object) -> Callable[[], object]:
    def chamar() -> object:
        return getattr(importlib.import_module(modulo), funcao)(*args, **kwargs)

    return chamar


def _catalogos_de_endpoints() -> str:
    from scripts.importar_catalogo import carregar

    arquivos = sorted((RAIZ / "data").glob("endpoints_*.json"))
    if not arquivos:
        raise FileNotFoundError("nenhum data/endpoints_*.json na imagem")
    total = 0
    for arquivo in arquivos:
        linhas = carregar(arquivo)
        if not linhas:
            raise ValueError(f"catálogo vazio: {arquivo.name}")
        total += len(linhas)
    return f"{len(arquivos)} catálogos, {total} linhas"


def _municipios_ibge() -> str:
    from scripts.seed_municipios import CACHE_PADRAO, carregar

    # Caminho relativo ao diretório de trabalho, como o operador o usa (`--cache data/ibge_municipios.json`).
    municipios = carregar(CACHE_PADRAO)
    if not municipios:
        raise ValueError("data/ibge_municipios.json vazio")
    return f"{len(municipios)} municípios"


def _integridade_dos_xsd() -> str:
    """O manifesto precisa existir e os XSD instalados precisam conferir com ele.

    Manifesto ausente **não** derruba o boot (`carregar_manifesto` devolve `{}` e a API só avisa), então
    é aqui que a ausência vira falha: sem esta checagem a imagem subiria "sem verificar" em silêncio.
    """
    from app.core.schemas import MANIFESTO_PADRAO, carregar_manifesto, raiz_schemas, verificar

    manifesto = carregar_manifesto(MANIFESTO_PADRAO)
    if not manifesto:
        raise FileNotFoundError(f"manifesto dos XSD ausente ou vazio: {MANIFESTO_PADRAO}")
    divergencias = verificar(raiz_schemas(), manifesto)
    if divergencias:
        resumo = "; ".join(f"{d.caminho} ({d.tipo})" for d in divergencias[:5])
        raise ValueError(f"{len(divergencias)} divergência(s) de integridade: {resumo}")
    return f"{len(manifesto)} arquivos conferidos"


def _boot_da_aplicacao() -> str:
    from app.core.config import get_settings
    from app.main import _verificar_integridade_dos_schemas

    _verificar_integridade_dos_schemas(get_settings())
    return "verificação de integridade do boot executada"


def _tabelas_de_tax() -> str:
    from datetime import date

    from app.tax import cest, cfop, classificacoes, imposto_seletivo, nbs, ncm

    return (
        f"cest={cest.total()} cfop={cfop.total()} nbs={nbs.total()} ncm={ncm.total()} "
        f"classificacoes={len(classificacoes.todas())} "
        f"imposto_seletivo={len(imposto_seletivo.produtos(date(2027, 3, 1)))}"
    )


def _simples() -> str:
    from app.tributario import simples, simples_previa

    anexos = simples._anexos()
    partilhas = simples_previa.partilhas()
    vigencia = simples_previa.vigencia()
    fontes = simples_previa.fontes()
    de_2027 = simples_previa.tabelas_de_2027()
    return (
        f"{len(anexos)} anexos, {len(partilhas)} partilhas, "
        f"vigência {vigencia.inicio}..{vigencia.fim_exclusivo}, {len(fontes)} fontes; "
        f"CGSN 196: {len(de_2027)} vigências desde {de_2027[0].inicio}"
    )


def _qrcode_cte() -> str:
    from app.cte import qrcode

    ufs = qrcode._tabela()["ufs"]
    uf = sorted(ufs)[0]
    ambiente = sorted(ufs[uf])[0]
    return f"{len(ufs)} UFs; {uf}/{ambiente}: {qrcode.url_consulta(uf=uf, ambiente=ambiente)}"


def _qrcode_mdfe() -> str:
    from app.mdfe import qrcode

    return f"1/2: {qrcode.url_consulta(ambiente='1')} {qrcode.url_consulta(ambiente='2')}"


CARGAS: tuple[tuple[str, Callable[[], object]], ...] = (
    ("QR Code do CT-e (data/cte_qrcode_uf.json)", _qrcode_cte),
    ("QR Code do MDF-e (data/mdfe_servicos_svrs.json)", _qrcode_mdfe),
    ("Simples Nacional (sources/oficiais/lc123)", _simples),
    ("catálogos de endpoints (data/endpoints_*.json)", _catalogos_de_endpoints),
    ("municípios IBGE (data/ibge_municipios.json)", _municipios_ibge),
    ("UFs do IBGE (data/ibge_ufs.json)", _carga("app.core.ufs", "sigla_de", "52")),
    ("municípios da NFS-e (data/municipios-nfse.json)", _carga("app.cadastro.municipios", "total")),
    (
        "credenciamento por UF (data/ufs-credenciamento.json)",
        _carga("app.cadastro.credenciamento", "ufs_com_roteiro"),
    ),
    (
        "contingência (data/contingencia_uf.json)",
        _carga("app.contingencia.regras", "svc_da_uf", "55", "GO"),
    ),
    (
        "contingência por ambiente (data/nfe_servicos_oficial.json)",
        _carga("app.contingencia.regras", "svc_da_uf", "55", "PI", "2"),
    ),
    ("códigos fiscais (data/codigos_fiscais.json)", _carga("app.tributario.codigos", "tags")),
    ("tabelas NCM/NBS/CEST/cClassTrib (app/tax/data)", _tabelas_de_tax),
    ("XSD da NFS-e ABRASF 2.04 (validador)", _carga("app.nfse.abrasf204.esquema", "validador")),
    (
        "contrato publicado (openapi.json, llms.txt, docs/API.md)",
        _carga("app.documentacao", "carregar"),
    ),
    ("integridade dos XSD (data/xsd_manifest.json)", _integridade_dos_xsd),
    ("boot: conferência de integridade", _boot_da_aplicacao),
)


def exercitar() -> list[Resultado]:
    """Roda cada carga; `FileNotFoundError` e qualquer outra falha viram `ok=False`, sem abortar as demais."""
    resultados: list[Resultado] = []
    for nome, carga in CARGAS:
        try:
            retorno = carga()
        except FileNotFoundError as erro:
            resultados.append(Resultado(nome, False, f"FileNotFoundError: {erro}"))
        except Exception as erro:
            resultados.append(Resultado(nome, False, f"{type(erro).__name__}: {erro}"))
        else:
            resultados.append(Resultado(nome, True, "" if retorno is None else str(retorno)[:200]))
    return resultados


def importar_tudo() -> list[Resultado]:
    """Importa todos os módulos de `app` e `notasbr`: o import também abre arquivos."""
    falhas: list[Resultado] = []
    for pacote_raiz in ("app", "notasbr"):
        pacote = importlib.import_module(pacote_raiz)
        for info in pkgutil.walk_packages(pacote.__path__, prefix=f"{pacote_raiz}."):
            try:
                importlib.import_module(info.name)
            except Exception as erro:
                falhas.append(
                    Resultado(f"import {info.name}", False, f"{type(erro).__name__}: {erro}")
                )
    return falhas


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument(
        "--json", action="store_true", help="saída em JSON, com os caminhos abertos"
    )
    args = parser.parse_args(argv)

    # Sem `chdir` de propósito: parte dos dados é lida relativa ao diretório de trabalho (o manifesto dos
    # XSD), e a imagem sobe sempre com o WORKDIR certo. Quem chama escolhe o diretório.
    if args.json:
        iniciar_auditoria()
    resultados = importar_tudo() + exercitar()
    if args.json:
        print(
            json.dumps(
                {
                    "raiz": str(RAIZ),
                    "resultados": [asdict(r) for r in resultados],
                    "abertos": abertos_sob_a_raiz(),
                },
                ensure_ascii=False,
            )
        )
    else:
        for resultado in resultados:
            marca = "OK   " if resultado.ok else "FALHA"
            print(f"{marca} {resultado.nome}: {resultado.detalhe}".rstrip(": "))
    return 0 if all(r.ok for r in resultados) else 1


if __name__ == "__main__":
    sys.exit(main())
