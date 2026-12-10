"""Extrai a página oficial "Serviços" do Portal SVRS do CT-e para dado estruturado.

Fonte: `sources/oficiais/svrs-cte-2026-12-10/cte-servicos.html` (https://dfe-portal.svrs.rs.gov.br/cte/Servicos,
obtida em 2026-12-10; sha256 em `sources/manifest.yaml`, conferido aqui antes de ler). É a página que o MOC CT-e
4.00 indica no §4 (c) para as URLs dos web services e no §9.2.1 para as URLs de consulta via QR Code.

Gera dois arquivos, sempre os mesmos bytes para a mesma entrada:

- `data/cte_servicos_svrs.json`: por autorizador (MG, MS, MT, PR, SVSP, SVRS) e ambiente, a URL de QR Code e a
  URL de cada serviço; a relação UF -> autorizador que a página permite afirmar; e as anomalias encontradas.
- `data/endpoints_cte_oficial.json`: linhas do catálogo `webservices_sefaz` (formato de `app.catalogo`) dos
  modelos 57 e 67 para as UFs que a página identifica, com `fonte_url` da página oficial.

Regras, todas explícitas e testadas:

1. **Formato estrito.** Cada tabela do corpo do artigo (`div.artigo__texto`) tem `caption` "<nome> (<siglas>) - Produção|Homologação"; cada linha de
   dado tem exatamente quatro células (vazia, serviço, versão, URL); serviço e versão vêm de listas fechadas.
   Qualquer coisa fora disso aborta a extração com `ErroExtracao` — nada é corrigido à mão.
2. **O caminho da URL identifica o serviço.** O último segmento do caminho (sem `.asmx`) tem de ser um nome de
   serviço conhecido. Quando ele diverge do rótulo da linha, vale a URL — o endpoint responde pelo serviço do
   seu caminho, não pelo texto ao lado —, e a divergência é gravada em `anomalias` (nunca corrigida em
   silêncio). Dois endereços diferentes para o mesmo serviço, depois dessa regra, abortam.
3. **UF -> autorizador só pelo que a página diz.** As siglas entre parênteses do nome do autorizador que são UF
   (MG, MS, MT, PR, SP, RS) ficam ligadas ao autorizador. A página **não** lista as demais UFs atendidas pelas
   SEFAZ Virtuais; elas não entram aqui.

Uso::

    python -m scripts.extrair_servicos_cte_svrs --apply   # grava os dois JSON
    python -m scripts.extrair_servicos_cte_svrs --check   # sai 1 se os JSON em disco divergirem
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

from lxml import html

RAIZ = Path(__file__).resolve().parent.parent
ARQUIVO_ORIGEM = "sources/oficiais/svrs-cte-2026-12-10/cte-servicos.html"
ORIGEM = RAIZ / ARQUIVO_ORIGEM
SHA256_ORIGEM = "7165752d90bcdbb23ab17a569386f77e5eb2c7fadd985d5b13ed3d309edace7a"
URL_PAGINA = "https://dfe-portal.svrs.rs.gov.br/cte/Servicos"
DATA_ACESSO = "2026-12-10"

DESTINO_SERVICOS = RAIZ / "data" / "cte_servicos_svrs.json"
DESTINO_ENDPOINTS = RAIZ / "data" / "endpoints_cte_oficial.json"

AMBIENTES = {"Produção": "1", "Homologação": "2"}
ROTULO_QR = "QR Code"
SERVICOS = (
    "CTeRecepcaoSincV4",
    "CTeRecepcaoGTVeV4",
    "CTeRecepcaoOSV4",
    "CTeConsultaV4",
    "CTeStatusServicoV4",
    "CTeRecepcaoEventoV4",
    "CTeRecepcaoSimpV4",
)
VERSAO_SERVICO = "4.00"
UFS = frozenset(
    [
        "AC",
        "AL",
        "AM",
        "AP",
        "BA",
        "CE",
        "DF",
        "ES",
        "GO",
        "MA",
        "MG",
        "MS",
        "MT",
        "PA",
        "PB",
        "PE",
        "PI",
        "PR",
        "RJ",
        "RN",
        "RO",
        "RR",
        "RS",
        "SC",
        "SE",
        "SP",
        "TO",
    ]
)

#: Serviço da página -> (valor de `ServicoSefaz`, modelos que o usam). GTV-e (64) e CT-e Simplificado não têm
#: emissão neste projeto e ficam só no dado de serviços, sem linha de catálogo.
CATALOGO: dict[str, tuple[str, tuple[str, ...]]] = {
    "CTeRecepcaoSincV4": ("CTeRecepcaoSinc", ("57",)),
    "CTeRecepcaoOSV4": ("CTeRecepcaoOS", ("67",)),
    "CTeConsultaV4": ("CTeConsultaV4", ("57", "67")),
    "CTeStatusServicoV4": ("CTeStatusServico", ("57", "67")),
    "CTeRecepcaoEventoV4": ("CTeRecepcaoEvento", ("57", "67")),
}

RE_CAPTION = re.compile(r"^(?P<nome>.+) \((?P<siglas>[A-Z]{2,4}(?:/[A-Z]{2,4})*)\) - (?P<amb>\S+)$")
RE_URL = re.compile(r"^https?://[^\s]+$")


class ErroExtracao(Exception):
    """A página não está no formato esperado: a extração para, sem corrigir nada."""


def _texto(celula: Any) -> str:
    return " ".join(" ".join(celula.itertext()).split())


def servico_da_url(url: str) -> str:
    """Nome do serviço pelo último segmento do caminho da URL (sem `.asmx`)."""
    caminho = url.split("?", 1)[0].rstrip("/")
    ultimo = caminho.rsplit("/", 1)[-1]
    if ultimo.lower().endswith(".asmx"):
        ultimo = ultimo[: -len(".asmx")]
    for servico in SERVICOS:
        if servico.lower() == ultimo.lower():
            return servico
    raise ErroExtracao(f"URL sem serviço reconhecível no caminho: {url}")


def _tabela(tabela: Any) -> tuple[str, str, str, list[str], dict[str, Any], list[dict[str, str]]]:
    captions = tabela.xpath("./caption")
    if len(captions) != 1:
        raise ErroExtracao("tabela sem caption única")
    caption = _texto(captions[0])
    achado = RE_CAPTION.match(caption)
    if achado is None or achado["amb"] not in AMBIENTES:
        raise ErroExtracao(f"caption fora do formato: {caption!r}")
    siglas = achado["siglas"].split("/")
    autorizador = siglas[-1]
    ambiente = AMBIENTES[achado["amb"]]
    ufs = sorted(sigla for sigla in siglas if sigla in UFS)

    qrcode: str | None = None
    servicos: dict[str, str] = {}
    anomalias: list[dict[str, str]] = []
    for linha in tabela.xpath("./tbody/tr | ./tr"):
        if linha.xpath("./th"):
            continue
        celulas = linha.xpath("./td")
        if len(celulas) != 4:
            raise ErroExtracao(f"{caption}: linha com {len(celulas)} célula(s), esperado 4")
        vazia, rotulo, versao, url = (_texto(celula) for celula in celulas)
        if vazia:
            raise ErroExtracao(f"{caption}: primeira célula deveria ser vazia: {vazia!r}")
        if not RE_URL.match(url):
            raise ErroExtracao(f"{caption}: URL inválida na linha {rotulo!r}: {url!r}")
        if rotulo == ROTULO_QR:
            if versao or qrcode is not None:
                raise ErroExtracao(f"{caption}: linha de QR Code repetida ou com versão")
            qrcode = url
            continue
        if rotulo not in SERVICOS:
            raise ErroExtracao(f"{caption}: serviço desconhecido {rotulo!r}")
        if versao != VERSAO_SERVICO:
            raise ErroExtracao(
                f"{caption}: versão {versao!r} em {rotulo}, esperado {VERSAO_SERVICO}"
            )
        if not url.startswith("https://"):
            raise ErroExtracao(f"{caption}: serviço {rotulo} fora de https: {url}")
        pela_url = servico_da_url(url)
        if pela_url != rotulo:
            anomalias.append(
                {
                    "autorizador": autorizador,
                    "ambiente": ambiente,
                    "rotulo": rotulo,
                    "url": url,
                    "servico_pela_url": pela_url,
                }
            )
        if pela_url in servicos and servicos[pela_url] != url:
            raise ErroExtracao(f"{caption}: duas URLs diferentes para {pela_url}")
        servicos[pela_url] = url
    if qrcode is None:
        raise ErroExtracao(f"{caption}: sem URL de QR Code")
    corpo = {"qrcode": qrcode, "servicos": dict(sorted(servicos.items()))}
    return autorizador, achado["nome"], ambiente, ufs, corpo, anomalias


def extrair_de_bytes(dados: bytes) -> dict[str, Any]:
    """Dado estruturado da página. Determinístico e estrito (ver docstring do módulo)."""
    documento = html.fromstring(dados.decode("utf-8"))
    # Só as tabelas do corpo do artigo: a coluna lateral da página tem outras tabelas (estatísticas).
    tabelas = documento.xpath("//div[contains(@class, 'artigo__texto')]//table")
    if not tabelas:
        raise ErroExtracao("nenhuma tabela de serviços na página")

    autorizadores: dict[str, dict[str, Any]] = {}
    anomalias: list[dict[str, str]] = []
    for tabela in tabelas:
        autorizador, nome, ambiente, ufs, corpo, achadas = _tabela(tabela)
        registro = autorizadores.setdefault(
            autorizador, {"nome": nome, "ufs": ufs, "ambientes": {}}
        )
        if registro["nome"] != nome or registro["ufs"] != ufs:
            raise ErroExtracao(f"autorizador {autorizador} com nomes diferentes nas tabelas")
        if ambiente in registro["ambientes"]:
            raise ErroExtracao(f"autorizador {autorizador} com ambiente {ambiente} repetido")
        registro["ambientes"][ambiente] = corpo
        anomalias.extend(achadas)

    uf_autorizador: dict[str, str] = {}
    for sigla, registro in autorizadores.items():
        if set(registro["ambientes"]) != set(AMBIENTES.values()):
            raise ErroExtracao(f"autorizador {sigla} sem os dois ambientes")
        registro["ambientes"] = dict(sorted(registro["ambientes"].items()))
        for uf in registro["ufs"]:
            if uf in uf_autorizador:
                raise ErroExtracao(f"UF {uf} ligada a dois autorizadores")
            uf_autorizador[uf] = sigla

    return {
        "fonte": {
            "url": URL_PAGINA,
            "arquivo": ARQUIVO_ORIGEM,
            "sha256": SHA256_ORIGEM,
            "data_acesso": DATA_ACESSO,
        },
        "regra_servico": (
            "o último segmento do caminho da URL (sem .asmx) identifica o serviço; divergência com o rótulo "
            "da linha vai para 'anomalias' e vale a URL"
        ),
        "autorizadores": dict(sorted(autorizadores.items())),
        "uf_autorizador": dict(sorted(uf_autorizador.items())),
        "anomalias": anomalias,
    }


def linhas_catalogo(dado: dict[str, Any]) -> list[dict[str, str]]:
    """Linhas de `webservices_sefaz` (modelos 57 e 67) das UFs que a página identifica."""
    linhas: list[dict[str, str]] = []
    for uf, sigla in dado["uf_autorizador"].items():
        for ambiente, corpo in dado["autorizadores"][sigla]["ambientes"].items():
            for servico_pagina, url in corpo["servicos"].items():
                if servico_pagina not in CATALOGO:
                    continue
                servico, modelos = CATALOGO[servico_pagina]
                for modelo in modelos:
                    linhas.append(
                        {
                            "uf": uf,
                            "modelo": modelo,
                            "ambiente": ambiente,
                            "servico": servico,
                            "url": url,
                            "versao_soap": "1.2",
                            "fonte_url": URL_PAGINA,
                            "autorizador": sigla,
                        }
                    )
    return sorted(linhas, key=lambda e: (e["uf"], e["modelo"], e["ambiente"], e["servico"]))


def ler_origem() -> bytes:
    dados = ORIGEM.read_bytes()
    if hashlib.sha256(dados).hexdigest() != SHA256_ORIGEM:
        raise ErroExtracao(f"sha256 da página oficial divergente: {ORIGEM}")
    return dados


def _serializar(conteudo: object) -> bytes:
    return (json.dumps(conteudo, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def gerar() -> dict[Path, bytes]:
    dado = extrair_de_bytes(ler_origem())
    return {
        DESTINO_SERVICOS: _serializar(dado),
        DESTINO_ENDPOINTS: _serializar(linhas_catalogo(dado)),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Extrai os serviços do CT-e da página oficial da SVRS."
    )
    grupo = parser.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--apply", action="store_true", help="grava os JSON")
    grupo.add_argument("--check", action="store_true", help="sai 1 se os JSON em disco divergirem")
    args = parser.parse_args(argv)

    esperado = gerar()
    if args.check:
        divergentes = [
            caminho.relative_to(RAIZ).as_posix()
            for caminho, conteudo in esperado.items()
            if not caminho.is_file() or caminho.read_bytes() != conteudo
        ]
        if divergentes:
            print("[FALHOU] serviços do CT-e divergem do gerado: " + ", ".join(divergentes))
            return 1
        print(f"[OK] serviços do CT-e conferem com a página oficial ({len(esperado)} arquivo(s))")
        return 0

    for caminho, conteudo in esperado.items():
        caminho.write_bytes(conteudo)
        print(f"gravado {caminho.relative_to(RAIZ).as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
