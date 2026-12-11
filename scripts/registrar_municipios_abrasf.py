"""Aplica o cadastro versionado de municípios ABRASF 2.04 em `municipios_nfse`.

Fonte única: `data/nfse-municipios-abrasf.json`, versionado. O runtime lê só a tabela
(`app/nfse/abrasf204/roteamento.py`); este script é o único caminho do arquivo até ela — nenhuma rota
escreve município.

Regras, conferidas **antes** de gravar qualquer linha (um erro recusa o arquivo inteiro):

- provedor `abrasf_2_04` e `versao_layout` `2.04` — é o que o driver genérico implementa;
- código IBGE existente em `data/ibge_municipios.json`;
- cada ambiente (`homologacao`, `producao`) com URL `https`, sem host interno, e `fonte_id` registrado
  em `sources/manifest.yaml`; o host da URL tem de ser o host do `url_arquivo` dessa fonte — URL que a
  fonte não documenta não entra;
- pelo menos um ambiente.

`homologado` nunca regride: linha já homologada continua homologada (o arquivo não desfaz emissão real).
Linha existente com encoding diferente de UTF-8 ou namespace diferente do 2.04 **não** é sobrescrita: o
arquivo inteiro é recusado, porque trocar o leiaute de um município registrado por outro provedor em
silêncio quebraria a emissão dele.

Uso:

    python -m scripts.registrar_municipios_abrasf --check     # só valida o arquivo
    python -m scripts.registrar_municipios_abrasf --dry-run   # mostra o que mudaria
    python -m scripts.registrar_municipios_abrasf             # grava
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

RAIZ = Path(__file__).resolve().parent.parent
ARQUIVO_PADRAO = RAIZ / "data" / "nfse-municipios-abrasf.json"
MANIFESTO = RAIZ / "sources" / "manifest.yaml"
MUNICIPIOS_IBGE = RAIZ / "data" / "ibge_municipios.json"
AMBIENTES = ("homologacao", "producao")


class CadastroInvalido(ValueError):
    """O arquivo versionado não passa nas regras; nada é gravado."""


@dataclass(frozen=True, slots=True)
class RegistroAbrasf:
    codigo_ibge: str
    nome: str
    uf: str
    url_homologacao: str | None
    url_producao: str | None
    fonte_url: str
    exige_credencial_municipal: bool
    assina_rps: bool
    assina_lote: bool
    homologado: bool


def _fontes(manifesto: Path) -> dict[str, str]:
    """`id` -> `url_arquivo` de cada fonte do manifesto."""
    dados = yaml.safe_load(manifesto.read_text(encoding="utf-8"))
    return {
        str(fonte["id"]): str(fonte.get("url_arquivo") or "")
        for fonte in dados.get("fontes") or []
        if fonte.get("id")
    }


def _municipios_ibge(arquivo: Path) -> dict[str, dict[str, str]]:
    return {item["codigo_ibge"]: item for item in json.loads(arquivo.read_text(encoding="utf-8"))}


def _url_do_ambiente(
    codigo: str, ambiente: str, bloco: dict[str, Any], fontes: dict[str, str]
) -> tuple[str, str]:
    from app.webhooks.service import ErroWebhook, validar_destino

    url = str(bloco.get("url") or "")
    fonte_id = str(bloco.get("fonte_id") or "")
    if not url.startswith("https://"):
        raise CadastroInvalido(f"{codigo}/{ambiente}: URL precisa ser https")
    try:
        validar_destino(url)
    except ErroWebhook as exc:
        raise CadastroInvalido(f"{codigo}/{ambiente}: URL recusada ({exc})") from exc
    if fonte_id not in fontes:
        raise CadastroInvalido(
            f"{codigo}/{ambiente}: fonte_id {fonte_id!r} não está em sources/manifest.yaml"
        )
    fonte_url = fontes[fonte_id]
    if urlsplit(fonte_url).hostname != urlsplit(url).hostname:
        raise CadastroInvalido(
            f"{codigo}/{ambiente}: o host da URL não é o da fonte {fonte_id} ({fonte_url})"
        )
    return url, fonte_url


def validar(
    dados: dict[str, Any],
    *,
    fontes: dict[str, str],
    ibge: dict[str, dict[str, str]],
) -> list[RegistroAbrasf]:
    """Converte o arquivo em registros, ou levanta `CadastroInvalido` com o primeiro problema."""
    registros: list[RegistroAbrasf] = []
    vistos: set[str] = set()
    for item in dados.get("municipios") or []:
        codigo = str(item.get("codigo_ibge") or "")
        if codigo not in ibge:
            raise CadastroInvalido(f"{codigo!r}: código IBGE fora de data/ibge_municipios.json")
        if codigo in vistos:
            raise CadastroInvalido(f"{codigo}: município repetido no cadastro")
        vistos.add(codigo)
        if item.get("provedor") != "abrasf_2_04" or item.get("versao_layout") != "2.04":
            raise CadastroInvalido(f"{codigo}: só provedor abrasf_2_04 com versao_layout 2.04")
        ambientes = item.get("ambientes") or {}
        desconhecidos = set(ambientes) - set(AMBIENTES)
        if desconhecidos or not ambientes:
            raise CadastroInvalido(f"{codigo}: ambientes devem ser {AMBIENTES}, ao menos um")
        urls = {
            ambiente: _url_do_ambiente(codigo, ambiente, ambientes[ambiente], fontes)
            for ambiente in AMBIENTES
            if ambiente in ambientes
        }
        # A fonte gravada é a de produção quando existe: é a que responde pela nota que vale.
        fonte_url = (urls.get("producao") or urls["homologacao"])[1]
        registros.append(
            RegistroAbrasf(
                codigo_ibge=codigo,
                nome=ibge[codigo]["nome"],
                uf=ibge[codigo]["uf"],
                url_homologacao=urls["homologacao"][0] if "homologacao" in urls else None,
                url_producao=urls["producao"][0] if "producao" in urls else None,
                fonte_url=fonte_url,
                exige_credencial_municipal=bool(item.get("exige_credencial_municipal", False)),
                assina_rps=bool(item.get("assina_rps", True)),
                assina_lote=bool(item.get("assina_lote", True)),
                homologado=bool(item.get("homologado", False)),
            )
        )
    return registros


def carregar(
    arquivo: Path = ARQUIVO_PADRAO,
    *,
    manifesto: Path = MANIFESTO,
    municipios_ibge: Path = MUNICIPIOS_IBGE,
) -> list[RegistroAbrasf]:
    dados = json.loads(arquivo.read_text(encoding="utf-8"))
    return validar(dados, fontes=_fontes(manifesto), ibge=_municipios_ibge(municipios_ibge))


def _exigir_compativel(linha: Any, namespace_204: str) -> None:
    """Recusa sobrescrever encoding/namespace de um município registrado com outro leiaute."""
    encoding = getattr(linha.encoding, "value", linha.encoding)
    if encoding != "UTF-8" or linha.namespace_xml not in (None, namespace_204):
        raise CadastroInvalido(
            f"{linha.codigo_ibge}: já registrado com encoding {encoding!r} e namespace "
            f"{linha.namespace_xml!r}; o arquivo ABRASF 2.04 não sobrescreve outro leiaute"
        )


async def aplicar(registros: list[RegistroAbrasf], *, dry_run: bool) -> dict[str, int]:
    """Upsert por `codigo_ibge` dos campos do provedor. Preserva `homologado` verdadeiro."""
    from app.db.models.municipio import EncodingXML, MunicipioNFSe, ProvedorNFSe
    from app.db.session import obter_sessionmaker
    from app.nfse.abrasf204.esquema import NS_NFSE
    from sqlalchemy import select

    inseridos = atualizados = 0
    async with obter_sessionmaker()() as sessao:
        for registro in registros:
            linha = (
                await sessao.execute(
                    select(MunicipioNFSe).where(MunicipioNFSe.codigo_ibge == registro.codigo_ibge)
                )
            ).scalar_one_or_none()
            if linha is None:
                inseridos += 1
                linha = MunicipioNFSe(codigo_ibge=registro.codigo_ibge, homologado=False)
                sessao.add(linha)
            else:
                _exigir_compativel(linha, NS_NFSE)
                atualizados += 1
            linha.nome = registro.nome
            linha.uf = registro.uf
            linha.provedor = ProvedorNFSe.ABRASF_2_04
            linha.versao_layout = "2.04"
            linha.url_homologacao = registro.url_homologacao
            linha.url_producao = registro.url_producao
            linha.encoding = EncodingXML.UTF8
            linha.exige_credencial_municipal = registro.exige_credencial_municipal
            linha.assina_rps = registro.assina_rps
            linha.assina_lote = registro.assina_lote
            linha.homologado = bool(linha.homologado) or registro.homologado
            linha.fonte_url = registro.fonte_url
        if dry_run:
            await sessao.rollback()
        else:
            await sessao.commit()
    return {"inseridos": inseridos, "atualizados": atualizados}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Aplica o cadastro ABRASF 2.04 em municipios_nfse."
    )
    parser.add_argument("--arquivo", type=Path, default=ARQUIVO_PADRAO)
    parser.add_argument("--check", action="store_true", help="só valida o arquivo")
    parser.add_argument("--dry-run", action="store_true", help="aplica e desfaz, sem gravar")
    args = parser.parse_args(argv)

    try:
        registros = carregar(args.arquivo)
    except CadastroInvalido as exc:
        print(f"erro: {exc}")
        return 2
    print(f"municípios no cadastro ABRASF 2.04: {len(registros)}")
    if args.check:
        return 0
    try:
        resultado = asyncio.run(aplicar(registros, dry_run=args.dry_run))
    except CadastroInvalido as exc:
        print(f"erro: {exc}")
        return 2
    rotulo = " (dry-run, nada gravado)" if args.dry_run else ""
    print(f"inseridos: {resultado['inseridos']} | atualizados: {resultado['atualizados']}{rotulo}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
