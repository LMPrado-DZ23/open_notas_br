"""Extrai a página oficial "Serviços" do Portal do BP-e para dado estruturado (E17.3).

Fonte: https://dfe-portal.svrs.rs.gov.br/Bpe/Servicos, baixada em 2026-12-15 (bytes em
`sources/oficiais/bpe-servicos-2026-12-15/svrs-bpe-servicos.html`, sha256 em `sources/manifest.yaml`, conferido antes
de ler). É a página que o MOC BP-e 1.00b indica para endereços (§4 c, §13) e QR Code (§10.2, §11.4, regra F110).

O formato é o do portal SVRS dos outros documentos (uma tabela por autorizador e ambiente, linhas de quatro células);
a leitura usa as peças de `scripts.extrair_servicos_svrs`. O que muda é a política para endereço incoerente, porque
esta página tem quatro, e a extração dos outros documentos aborta em qualquer um deles:

1. **URL malformada** (ex.: "https:// www.sefaz.mt.gov.br/...", com espaço) não vira endereço;
2. **caminho de outro serviço** (o rótulo diz BPeStatusServico e a URL termina em BPeConsulta) não vira endereço;
3. **host de outro autorizador ou ambiente**: numa mesma tabela, os serviços respondem no host da maioria estrita
   das URLs válidas; a URL em outro host (MG homologação aponta a consulta para o host de produção; MS homologação,
   para o host de MG) não vira endereço.

Nos três casos a linha vai para `anomalias`, com o motivo, e o serviço fica **sem** endereço naquele autorizador e
ambiente: nada é corrigido nem completado. A tabela da Paraíba só publica QR Code e não diz a sigla: fica em
`somente_qrcode`, sem UF ligada.

Gera `data/bpe_servicos_svrs.json` e `data/endpoints_bpe_oficial.json` (linhas do catálogo `webservices_sefaz`,
modelo 63, os serviços que o motor usa). Uso::

    python -m scripts.extrair_servicos_bpe --apply
    python -m scripts.extrair_servicos_bpe --check
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from typing import Any
from urllib.parse import urlsplit

from lxml import html

from scripts.extrair_servicos_svrs import (
    AMBIENTES,
    RAIZ,
    RE_CAPTION,
    RE_URL,
    UFS,
    ErroExtracao,
    _texto,
    conferir_ou_gravar,
    ler_origem,
    serializar,
)

ARQUIVO = "sources/oficiais/bpe-servicos-2026-12-15/svrs-bpe-servicos.html"
SHA256 = "92f8bdee48adbaefdb77ad86aaa4a47d11f41307c5317aac6f611aa28c6d0d0a"
URL_PAGINA = "https://dfe-portal.svrs.rs.gov.br/Bpe/Servicos"
DATA_ACESSO = "2026-12-15"
DESTINO_SERVICOS = RAIZ / "data" / "bpe_servicos_svrs.json"
DESTINO_ENDPOINTS = RAIZ / "data" / "endpoints_bpe_oficial.json"
VERSAO = "1.00"
#: Serviços da página (lista fechada); TM (só MG e SVRS) e TA (só SVRS) têm linha de catálogo desde o motor das variantes.
SERVICOS = (
    "BPeRecepcao",
    "BPeRecepcaoEvento",
    "BPeConsulta",
    "BPeStatusServico",
    "BPeRecepcaoTM",
    "BPeRecepcaoTA",
)
#: Serviço da página -> valor de `ServicoSefaz` (modelo 63).
CATALOGO = {
    "BPeRecepcao": "BPeRecepcao",
    "BPeRecepcaoEvento": "BPeRecepcaoEvento",
    "BPeConsulta": "BPeConsulta",
    "BPeStatusServico": "BPeStatusServico",
    "BPeRecepcaoTM": "BPeRecepcaoTM",
    "BPeRecepcaoTA": "BPeRecepcaoTA",
}
ROTULOS_QR = frozenset({"QRCode", "QR Code"})
#: Caption de tabela que só publica QR Code: "SEFAZ Paraíba (QR Code) - Produção".
SUFIXO_SO_QR = " (QR Code)"
REGRA = (
    "URL malformada, URL cujo caminho é de outro serviço e URL fora do host da maioria estrita da tabela não viram "
    "endereço: vão para 'anomalias' e o serviço fica sem endereço naquele autorizador e ambiente"
)


def servico_do_caminho(url: str) -> str | None:
    """Serviço pelo último segmento do caminho (sem `.asmx`), sem diferenciar maiúsculas; `None` se nenhum."""
    ultimo = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    if ultimo.lower().endswith(".asmx"):
        ultimo = ultimo[: -len(".asmx")]
    return next((s for s in SERVICOS if s.lower() == ultimo.lower()), None)


def _linhas(tabela: Any, caption: str) -> list[tuple[str, str, str]]:
    linhas = []
    for linha in tabela.xpath("./tbody/tr | ./tr"):
        if linha.xpath("./th"):
            continue
        celulas = linha.xpath("./td")
        if len(celulas) != 4:
            raise ErroExtracao(f"{caption}: linha com {len(celulas)} célula(s), esperado 4")
        vazia, rotulo, versao, url = (_texto(celula) for celula in celulas)
        if vazia:
            raise ErroExtracao(f"{caption}: primeira célula deveria ser vazia: {vazia!r}")
        linhas.append((rotulo, versao, url))
    return linhas


def _tabela(
    tabela: Any,
) -> tuple[str, str, str, list[str], dict[str, Any], list[dict[str, str]]]:
    captions = tabela.xpath("./caption")
    if len(captions) != 1:
        raise ErroExtracao("tabela sem caption única")
    caption = _texto(captions[0])
    nome_amb = caption.rsplit(" - ", 1)
    if len(nome_amb) == 2 and nome_amb[0].endswith(SUFIXO_SO_QR) and nome_amb[1] in AMBIENTES:
        nome, ambiente, autorizador, ufs = (
            nome_amb[0].removesuffix(SUFIXO_SO_QR),
            AMBIENTES[nome_amb[1]],
            "",
            [],
        )
    else:
        achado = RE_CAPTION.match(caption)
        if achado is None or achado["amb"] not in AMBIENTES:
            raise ErroExtracao(f"caption fora do formato: {caption!r}")
        siglas = achado["siglas"].split("/")
        nome, ambiente, autorizador = achado["nome"], AMBIENTES[achado["amb"]], siglas[-1]
        ufs = sorted(sigla for sigla in siglas if sigla in UFS)

    qrcode: str | None = None
    candidatos: dict[str, str] = {}
    anomalias: list[dict[str, str]] = []

    def anomalia(rotulo: str, url: str, motivo: str) -> None:
        anomalias.append(
            {
                "autorizador": autorizador or nome,
                "ambiente": ambiente,
                "rotulo": rotulo,
                "url": url,
                "motivo": motivo,
            }
        )

    for rotulo, versao, url in _linhas(tabela, caption):
        if rotulo in ROTULOS_QR:
            if versao not in ("", VERSAO) or qrcode is not None or not RE_URL.match(url):
                raise ErroExtracao(
                    f"{caption}: linha de QR Code repetida, com versão ou URL inválida"
                )
            qrcode = url
            continue
        if rotulo not in SERVICOS or versao != VERSAO:
            raise ErroExtracao(f"{caption}: serviço {rotulo!r} versão {versao!r} fora da lista")
        if not autorizador:
            raise ErroExtracao(f"{caption}: tabela só de QR Code com serviço {rotulo}")
        if not RE_URL.match(url) or not url.startswith("https://"):
            anomalia(rotulo, url, "URL malformada ou fora de https")
            continue
        if servico_do_caminho(url) != rotulo:
            anomalia(
                rotulo, url, f"o caminho da URL é de {servico_do_caminho(url) or 'nenhum serviço'}"
            )
            continue
        if rotulo in candidatos:
            raise ErroExtracao(f"{caption}: serviço {rotulo} repetido")
        candidatos[rotulo] = url
    if qrcode is None:
        raise ErroExtracao(f"{caption}: sem URL de QR Code")

    servicos: dict[str, str] = {}
    if candidatos:
        contagem = Counter(urlsplit(url).netloc.lower() for url in candidatos.values())
        host, vezes = contagem.most_common(1)[0]
        if vezes * 2 <= len(candidatos):
            raise ErroExtracao(f"{caption}: sem host da maioria estrita entre {dict(contagem)}")
        for rotulo, url in candidatos.items():
            if urlsplit(url).netloc.lower() == host:
                servicos[rotulo] = url
            else:
                anomalia(rotulo, url, f"host diferente do host da tabela ({host})")
    corpo = {"qrcode": qrcode, "servicos": dict(sorted(servicos.items()))}
    return autorizador, nome, ambiente, ufs, corpo, anomalias


def extrair_de_bytes(dados: bytes) -> dict[str, Any]:
    documento = html.fromstring(dados.decode("utf-8"))
    tabelas = documento.xpath("//div[contains(@class, 'artigo__texto')]//table")
    if not tabelas:
        raise ErroExtracao("nenhuma tabela de serviços na página")
    autorizadores: dict[str, dict[str, Any]] = {}
    somente_qrcode: dict[str, dict[str, str]] = {}
    anomalias: list[dict[str, str]] = []
    for tabela in tabelas:
        autorizador, nome, ambiente, ufs, corpo, achadas = _tabela(tabela)
        anomalias.extend(achadas)
        if not autorizador:
            somente_qrcode.setdefault(nome, {})[ambiente] = corpo["qrcode"]
            continue
        registro = autorizadores.setdefault(
            autorizador, {"nome": nome, "ufs": ufs, "ambientes": {}}
        )
        if registro["nome"] != nome or ambiente in registro["ambientes"]:
            raise ErroExtracao(f"autorizador {autorizador} repetido ou com nomes diferentes")
        registro["ambientes"][ambiente] = corpo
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
            "arquivo": ARQUIVO,
            "sha256": SHA256,
            "data_acesso": DATA_ACESSO,
        },
        "regra": REGRA,
        "autorizadores": dict(sorted(autorizadores.items())),
        "uf_autorizador": dict(sorted(uf_autorizador.items())),
        "somente_qrcode": {
            nome: dict(sorted(ambientes.items()))
            for nome, ambientes in sorted(somente_qrcode.items())
        },
        "anomalias": anomalias,
    }


def linhas_catalogo(dado: dict[str, Any]) -> list[dict[str, str]]:
    linhas: list[dict[str, str]] = []
    for uf, sigla in dado["uf_autorizador"].items():
        for ambiente, corpo in dado["autorizadores"][sigla]["ambientes"].items():
            for servico_pagina, url in corpo["servicos"].items():
                if servico_pagina not in CATALOGO:
                    continue
                linhas.append(
                    {
                        "uf": uf,
                        "modelo": "63",
                        "ambiente": ambiente,
                        "servico": CATALOGO[servico_pagina],
                        "url": url,
                        "versao_soap": "1.2",
                        "fonte_url": URL_PAGINA,
                        "autorizador": sigla,
                    }
                )
    return sorted(linhas, key=lambda e: (e["uf"], e["ambiente"], e["servico"]))


def gerar() -> dict[Any, bytes]:
    dado = extrair_de_bytes(ler_origem(RAIZ / ARQUIVO, SHA256))
    return {
        DESTINO_SERVICOS: serializar(dado),
        DESTINO_ENDPOINTS: serializar(linhas_catalogo(dado)),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extrai os serviços da página oficial do BP-e.")
    grupo = parser.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--apply", action="store_true", help="grava os JSON")
    grupo.add_argument("--check", action="store_true", help="sai 1 se os JSON em disco divergirem")
    args = parser.parse_args(argv)
    return conferir_ou_gravar(gerar(), raiz=RAIZ, documento="BP-e", checar=args.check)


if __name__ == "__main__":
    sys.exit(main())
