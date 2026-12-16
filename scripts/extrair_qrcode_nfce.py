"""Extrai do Portal Nacional da NFC-e o endereço do QR Code e da consulta por chave (urlChave) de cada UF.

Fontes (bytes versionados em `sources/oficiais/nfce-qrcode-uf-2026-12-15/`, sha256 em `ORIGEM.md` e em
`sources/manifest.yaml`, conferido antes de ler). Nenhum endereço foi chamado.

- `qrcode-por-uf.html` (https://nfce.encat.org/desenvolvedor/qrcode/): duas tabelas, "Ambiente de Produção" e
  "Ambiente de Homologação", uma linha por UF, com texto livre na célula;
- `consulta-por-chave-por-uf.html` (https://nfce.encat.org/consulte-sua-nota-qr-code-versao-2-0/): três tabelas,
  "HOMOLOGAÇÃO e PRODUÇÃO", "PRODUÇÃO" e "HOMOLOGAÇÃO".

Gera `data/nfce_qrcode_uf.json`, sempre os mesmos bytes para a mesma entrada. Regras, todas explícitas e testadas:

1. **Endereço do QR Code é um token `http://` ou `https://` sem espaço.** Dois tokens colados (SP em homologação)
   são separados no `http`. O rótulo "URL QRCODE NFCe 4.00" seguido de travessão (PR, SE) é removido; o `?` final (o `?p=` vem
   depois) é removido. Cada remoção fica em `anomalias`.
2. **Vigência pelo texto da página**: "até DD/MM/AAAA" vale para o endereço anterior; "a partir de DD/MM/AAAA" vale
   para o endereço seguinte, ou para o anterior quando é o último (GO); "(esta última até ...)" vale para o anterior
   (PB). "(alterado em ...)" fica como nota, sem vigência. Os conectores travessão, "e" e "ou" separam endereços.
3. **Nada é consertado por palpite.** Endereço sem esquema (AM, MA), com espaço no domínio (MA em homologação), com
   parâmetro de exemplo ou truncado (AM), ou qualquer texto fora da gramática acima deixa a linha **não utilizável**,
   com o motivo; o motor segue com a URL do pedido nessa UF e ambiente.
4. **urlChave sai como a página mostra** (o texto da célula, com ou sem esquema); a tabela "HOMOLOGAÇÃO e PRODUÇÃO"
   vale para os dois ambientes. Cada UF tem de aparecer exatamente uma vez por ambiente.
5. **SP tem fonte própria** (página da SEFAZ-SP, `app.nfe.qrcode_uf`): o dado registra a conferência das duas.

Uso::

    python -m scripts.extrair_qrcode_nfce --apply   # grava o JSON
    python -m scripts.extrair_qrcode_nfce --check   # sai 1 se o JSON divergir
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any

from lxml import html

from scripts.extrair_servicos_svrs import ErroExtracao, conferir_ou_gravar, ler_origem, serializar

RAIZ = Path(__file__).resolve().parent.parent
PASTA = "sources/oficiais/nfce-qrcode-uf-2026-12-15"
DESTINO = RAIZ / "data" / "nfce_qrcode_uf.json"
DATA_ACESSO = "2026-12-15"
PRODUCAO, HOMOLOGACAO = "1", "2"

FONTE_QRCODE = {
    "url": "https://nfce.encat.org/desenvolvedor/qrcode/",
    "arquivo": f"{PASTA}/qrcode-por-uf.html",
    "sha256": "807bf7c5c7b638850503d4206bbdaa4ecd4b116a2b753b1a69962c2a3882a84a",
    "data_acesso": DATA_ACESSO,
}
FONTE_CONSULTA = {
    "url": "https://nfce.encat.org/consulte-sua-nota-qr-code-versao-2-0/",
    "arquivo": f"{PASTA}/consulta-por-chave-por-uf.html",
    "sha256": "9e2b3bd19348266cf213196e998df157d078345a858de9fdaeb6b365ec15f11e",
    "data_acesso": DATA_ACESSO,
}

#: Grafia da página que não é a do IBGE; cada uso vira anomalia.
APELIDOS = {"Piaui": "PI"}
ROTULO = "URL QRCODE NFCe 4.00 \u2013"
_DATA = r"(\d{2})/(\d{2})/(\d{4})"
_TOKEN = re.compile(r"https?://\S+?(?=https?://|\s|$)")


def _ufs() -> dict[str, str]:
    dados = json.loads((RAIZ / "data" / "ibge_ufs.json").read_text(encoding="utf-8"))
    return {item["nome"]: item["sigla"] for item in dados}


def _sigla(nome: str, anomalias: list[str]) -> str:
    ufs = _ufs()
    if nome in ufs:
        return ufs[nome]
    if nome in APELIDOS:
        anomalias.append(f"UF escrita '{nome}' na página: lida como {APELIDOS[nome]}")
        return APELIDOS[nome]
    raise ErroExtracao(f"UF desconhecida na página: {nome!r}")


def _texto(no: Any) -> str:
    return re.sub(r"\s+", " ", no.text_content()).strip()


def _data(dia: str, mes: str, ano: str) -> str:
    return date(int(ano), int(mes), int(dia)).isoformat()


def _inutilizavel(texto: str, motivo: str) -> dict[str, Any]:
    return {"utilizavel": False, "motivo": motivo, "texto": texto}


def interpretar_qrcode(texto: str, rotulo_linha: str, anomalias: list[str]) -> dict[str, Any]:
    """A célula do QR Code: endereços com vigência, ou a linha não utilizável com o motivo."""
    resto = texto
    if resto.startswith(ROTULO):
        resto = resto[len(ROTULO) :].strip()
        anomalias.append(f"{rotulo_linha}: rótulo '{ROTULO}' removido")
    tokens = list(_TOKEN.finditer(resto))
    if not tokens:
        motivos = ["sem esquema (http:// ou https://)"]
        if " " in resto:
            motivos.append("com espaço dentro do endereço")
        if "?" in resto:
            motivos.append("com parâmetro de exemplo")
        if "…" in resto:
            motivos.append("truncado")
        return _inutilizavel(
            texto, "endereço " + ", ".join(motivos) + ": não é corrigido por palpite"
        )
    if resto[: tokens[0].start()].strip():
        return _inutilizavel(
            texto, f"texto antes do endereço: {resto[: tokens[0].start()].strip()!r}"
        )
    urls: list[dict[str, Any]] = []
    for token in tokens:
        url = token.group(0)
        if "…" in url or "...." in url:
            return _inutilizavel(texto, f"endereço truncado na página: {url!r}")
        if url.endswith("?"):
            url = url[:-1]
            anomalias.append(f"{rotulo_linha}: '?' final removido de {url}")
        if "?" in url or "#" in url:
            return _inutilizavel(texto, f"endereço com parâmetro de exemplo: {url!r}")
        if re.match(r"^https?://\d+\.\d+\.\d+\.\d+", url):
            anomalias.append(f"{rotulo_linha}: endereço por IP, como publicado: {url}")
        urls.append({"url": url, "desde": None, "ate": None})
    notas: list[str] = []
    pendente_desde: str | None = None
    for posicao, token in enumerate(tokens):
        fim = tokens[posicao + 1].start() if posicao + 1 < len(tokens) else len(resto)
        trecho = resto[token.end() : fim].strip()
        if pendente_desde is not None:
            urls[posicao]["desde"] = pendente_desde
            pendente_desde = None
        while trecho:
            if casou := re.match(rf"^até {_DATA}", trecho):
                urls[posicao]["ate"] = _data(*casou.groups())
            elif casou := re.match(rf"^(?:e )?a partir de {_DATA}", trecho):
                desde = _data(*casou.groups())
                if posicao + 1 < len(tokens):
                    pendente_desde = desde
                else:
                    urls[posicao]["desde"] = desde
            elif casou := re.match(rf"^\(esta última até {_DATA}\)", trecho):
                urls[posicao]["ate"] = _data(*casou.groups())
            elif casou := re.match(rf"^\(alterado em {_DATA}\)", trecho):
                notas.append(casou.group(0))
            elif casou := re.match(r"^(\u2013|e|ou)(?=\s|$)", trecho):
                pass
            else:
                return _inutilizavel(texto, f"texto fora da gramática da página: {trecho!r}")
            trecho = trecho[casou.end() :].strip()
    saida: dict[str, Any] = {"utilizavel": True, "urls": urls, "texto": texto}
    if notas:
        saida["notas"] = notas
    return saida


def extrair_qrcode(dados: bytes, anomalias: list[str]) -> dict[str, dict[str, Any]]:
    arvore = html.fromstring(dados)
    por_uf: dict[str, dict[str, Any]] = {}
    ambientes_vistos: list[str] = []
    for tabela in arvore.xpath("//table"):
        titulo = tabela.xpath("preceding::*[contains(text(), 'URL por UF utilizada QR code')][1]")
        if not titulo:
            raise ErroExtracao("tabela do QR Code sem o título do ambiente")
        nome = _texto(titulo[0])
        ambiente = {
            "URL por UF utilizada QR code: Ambiente de Produção": PRODUCAO,
            "URL por UF utilizada QR code: Ambiente de Homologação": HOMOLOGACAO,
        }.get(nome)
        if ambiente is None or ambiente in ambientes_vistos:
            raise ErroExtracao(f"título de ambiente inesperado ou repetido: {nome!r}")
        ambientes_vistos.append(ambiente)
        for linha in tabela.xpath(".//tr")[1:]:
            celulas = [_texto(c) for c in linha.xpath("./th|./td")]
            if len(celulas) != 2:
                raise ErroExtracao(f"linha do QR Code com {len(celulas)} células: {celulas}")
            sigla = _sigla(celulas[0], anomalias)
            registro = por_uf.setdefault(sigla, {})
            if ambiente in registro:
                raise ErroExtracao(f"{sigla} repetida no ambiente {ambiente}")
            registro[ambiente] = interpretar_qrcode(celulas[1], f"{sigla}/{ambiente}", anomalias)
    if sorted(ambientes_vistos) != [PRODUCAO, HOMOLOGACAO] or len(por_uf) != 27:
        raise ErroExtracao("o QR Code precisa das 27 UF nos dois ambientes")
    return por_uf


def extrair_consulta(dados: bytes, anomalias: list[str]) -> dict[str, dict[str, list[str]]]:
    arvore = html.fromstring(dados)
    por_uf: dict[str, dict[str, list[str]]] = {}
    titulos = {
        "Endereço da Consulta \u2013 HOMOLOGAÇÃO e PRODUÇÃO": (PRODUCAO, HOMOLOGACAO),
        "Endereço da Consulta \u2013 PRODUÇÃO": (PRODUCAO,),
        "Endereço da Consulta \u2013 HOMOLOGAÇÃO": (HOMOLOGACAO,),
    }
    for tabela in arvore.xpath("//table"):
        linhas = tabela.xpath(".//tr")
        cabecalho = [_texto(c) for c in linhas[0].xpath("./th|./td")]
        if len(cabecalho) != 2 or cabecalho[1] not in titulos:
            raise ErroExtracao(f"cabeçalho inesperado na consulta por chave: {cabecalho}")
        ambientes = titulos.pop(cabecalho[1])
        for linha in linhas[1:]:
            celulas = [_texto(c) for c in linha.xpath("./th|./td")]
            if len(celulas) == 3 and celulas[2] == "":
                anomalias.append(f"consulta de {celulas[0]}: célula vazia a mais ignorada")
                celulas = celulas[:2]
            if len(celulas) != 2 or not celulas[1] or " " in celulas[1]:
                raise ErroExtracao(f"linha da consulta por chave fora do formato: {celulas}")
            sigla = _sigla(celulas[0], anomalias)
            for ambiente in ambientes:
                destino = por_uf.setdefault(sigla, {})
                if ambiente in destino:
                    raise ErroExtracao(f"consulta de {sigla} repetida no ambiente {ambiente}")
                destino[ambiente] = [celulas[1]]
    if titulos or len(por_uf) != 27 or any(len(v) != 2 for v in por_uf.values()):
        raise ErroExtracao("a consulta por chave precisa das 27 UF nos dois ambientes")
    return por_uf


def _conferencia_sp(qrcode: dict[str, Any], consulta: dict[str, list[str]]) -> dict[str, Any]:
    """A página da SEFAZ-SP (fonte própria) contra a do Portal Nacional, por ambiente."""
    from app.nfe.qrcode_uf import URLS_SP

    saida: dict[str, Any] = {}
    for ambiente in (PRODUCAO, HOMOLOGACAO):
        nacional_qr = sorted(u["url"] for u in qrcode[ambiente].get("urls", []))
        sp_qr = sorted(URLS_SP["qrcode"][ambiente])
        nacional_consulta = sorted(consulta[ambiente])
        sp_consulta = sorted(URLS_SP["consulta"][ambiente])
        saida[ambiente] = {
            "qrcode_concorda": nacional_qr == sp_qr,
            "consulta_concorda": set(nacional_consulta) <= set(sp_consulta),
            "consulta_portal_nacional": nacional_consulta,
            "consulta_sefaz_sp": sp_consulta,
        }
    return saida


def extrair_de_bytes(qrcode_html: bytes, consulta_html: bytes) -> dict[str, Any]:
    anomalias: list[str] = []
    qrcode = extrair_qrcode(qrcode_html, anomalias)
    consulta = extrair_consulta(consulta_html, anomalias)
    ufs = {
        sigla: {"qrcode": qrcode[sigla], "consulta": consulta[sigla]} for sigla in sorted(qrcode)
    }
    return {
        "fontes": {"qrcode": FONTE_QRCODE, "consulta": FONTE_CONSULTA},
        "ufs": ufs,
        "nao_utilizaveis": sorted(
            f"{sigla}/{ambiente}: {linha['motivo']}"
            for sigla, dado in qrcode.items()
            for ambiente, linha in dado.items()
            if not linha["utilizavel"]
        ),
        "conferencia_sp": _conferencia_sp(qrcode["SP"], consulta["SP"]),
        "anomalias": anomalias,
    }


def gerar() -> dict[Path, bytes]:
    dado = extrair_de_bytes(
        ler_origem(RAIZ / FONTE_QRCODE["arquivo"], FONTE_QRCODE["sha256"]),
        ler_origem(RAIZ / FONTE_CONSULTA["arquivo"], FONTE_CONSULTA["sha256"]),
    )
    return {DESTINO: serializar(dado)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Extrai o endereço do QR Code e da consulta da NFC-e por UF do Portal Nacional da NFC-e."
    )
    grupo = parser.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--apply", action="store_true", help="grava o JSON")
    grupo.add_argument("--check", action="store_true", help="sai 1 se o JSON em disco divergir")
    args = parser.parse_args(argv)
    return conferir_ou_gravar(gerar(), raiz=RAIZ, documento="QR Code da NFC-e", checar=args.check)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
