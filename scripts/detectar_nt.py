"""Detector de publicação técnica nova (V7 §10.8): compara a página "Documentos" do portal SVRS com o manifesto.

Lê **páginas salvas** do portal (nunca a rede) e lista o que cada uma publica em três categorias: Nota Técnica
(seção "Notas Técnicas"), Informe Técnico (seção "Informes Técnicos") e pacote de schemas XSD (todo `.zip`).
Separa o que `sources/manifest.yaml` ainda não tem e registra em `docs/BACKLOG-NT.yaml` com o arquivo publicado,
a versão, a página de origem e o SHA-256 dela. Manuais, tabelas e apresentações em PDF ficam de fora.

Quando uma publicação é "conhecida":

- **NT e Informe**: alguma fonte do manifesto da mesma categoria e do mesmo documento cita o mesmo identificador
  (`AAAA.NNN`) numa versão igual ou maior. Versão maior na página vira item `VERSAO_NOVA` com as versões que o
  repositório tem; identificador que nenhuma fonte cita vira `NOVA`. Das várias versões da mesma publicação na
  página, só a maior conta: as antigas foram substituídas por ela.
- **Pacote de schemas**: o manifesto tem o mesmo arquivo (nome comparado só por letras e dígitos, sem o marcador
  `PL` solto) ou, se o nome do pacote cita uma NT, um pacote do mesmo documento para essa NT em versão igual ou maior.

NF-e e NFC-e são um projeto só (a numeração das NTs é comum). A "Nota Técnica Conjunta" e os informes de grupo
`DFE` valem para todo DF-e: só os conhece uma fonte marcada como DF-e ou sem documento no nome (as de
`tabelas-e-informes`, que vêm do portal da NF-e). Informe de um documento (o de NF3e, por exemplo) tem numeração
própria e não é conhecido por um informe de mesmo número de outro documento.

O que o detector **não** faz, de propósito: não baixa o arquivo, não lê regra de dentro dele, não altera
`sources/manifest.yaml`, `data/` nem `app/`. Todo item nasce `ABERTO` com `regra_ativada: false`; ativar regra é
um lote com fonte baixada, leiaute extraído e teste, decidido por quem lê o backlog.

Uso::

    python -m scripts.detectar_nt PAGINA.html [PAGINA.html ...]              # lista o que é novo
    python -m scripts.detectar_nt PAGINA.html [PAGINA.html ...] --registrar  # grava os itens novos no backlog
"""

from __future__ import annotations

import argparse
import hashlib
import html
import re
import sys
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import yaml

RAIZ = Path(__file__).resolve().parent.parent
MANIFESTO = RAIZ / "sources" / "manifest.yaml"
BACKLOG = RAIZ / "docs" / "BACKLOG-NT.yaml"

NOTA_TECNICA = "NOTA_TECNICA"
INFORME_TECNICO = "INFORME_TECNICO"
SCHEMAS = "SCHEMAS"

#: Grupo do portal -> documento, como as fontes do manifesto o citam.
DOCUMENTOS = {
    "BPE": "BP-e",
    "CTE": "CT-e",
    "DCE": "DC-e",
    "DFE": "DF-e",
    "MDFE": "MDF-e",
    "NF3E": "NF3e",
    "NFAG": "NFAg",
    "NFCE": "NFC-e",
    "NFCOM": "NFCom",
    "NFE": "NF-e",
    "NFGAS": "NFGás",
}
_ROTULOS = {NOTA_TECNICA: "NT", INFORME_TECNICO: "IT", SCHEMAS: "Schemas"}
#: Seção do portal (segundo argumento de `download_arquivo_estatico`) -> categoria.
_SECOES = {"3": NOTA_TECNICA, "16": INFORME_TECNICO}
#: Documentos que compartilham a numeração das NTs (o projeto NF-e publica para os dois modelos).
_MESMO_PROJETO = {"NF-e": {"NF-e", "NFC-e"}, "NFC-e": {"NF-e", "NFC-e"}}
#: Documentos que uma fonte sem documento no nome (portal da NF-e, informes de DF-e) pode conhecer.
_SEM_DOCUMENTO_VALE_PARA = {"DF-e", "NF-e", "NFC-e"}

_DOWNLOAD = re.compile(
    r"download_arquivo_estatico\('(?P<grupo>[A-Za-z0-9]+)',\s*(?P<secao>[0-9]+),\s*'(?P<arquivo>[^']+)'\);?\""
    r"[^>]*>(?P<texto>[^<]*)</a>"
)
_IDENTIFICADORES = (
    # NT2026.004, NT_2026.006, 2026_004, NT2018 005, NT2024002
    re.compile(r"(?<![0-9])(?P<ano>20[0-9]{2})[._ -]?(?P<numero>[0-9]{3})(?![0-9])"),
    # NT012025 (pacotes do MDF-e e do BP-e): número antes do ano
    re.compile(r"NT(?P<numero>[0-9]{2})(?P<ano>20[0-9]{2})(?![0-9])", re.IGNORECASE),
    # MDFe_Nota_Tecnica_2022_02: número com dois dígitos
    re.compile(r"(?<![0-9])(?P<ano>20[0-9]{2})_(?P<numero>[0-9]{2})(?![0-9])"),
)
_VERSAO = re.compile(
    r"(?:(?:[vV]|[rR]ev(?:is[aã]o)?|[vV]ers[aã]o)[\s._]*(?P<a>[0-9])[._ ]?(?P<b>[0-9]{1,2})"
    r"|(?<![0-9])(?P<c>[0-9])[._ ](?P<d>[0-9]{1,2}))(?P<sufixo>[a-z](?![a-z]))?(?![0-9])"
)
_FAMILIAS = {
    "BP-e": r"BP-?e",
    "CT-e": r"CT-?e",
    "DC-e": r"DC-?e",
    "DF-e": r"DF-?e",
    "MDF-e": r"MDF-?e",
    "NF3e": r"NF3-?e",
    "NFAg": r"NFAg",
    "NFC-e": r"NFC-?e",
    "NFCom": r"NFCom",
    "NF-e": r"NF-?e(?!-?abi)",
    # NFeABI (bebidas) publica NTs com numeração própria: não é NF-e.
    "NFeABI": r"NF-?e-?ABI",
    "NFGás": r"NFG[aá]s",
}
_FAMILIA = {
    nome: re.compile(rf"(?<![a-z0-9]){padrao}(?![a-z0-9])", re.IGNORECASE)
    for nome, padrao in _FAMILIAS.items()
}
_PL = re.compile(r"(?<![a-z0-9])PL(?![a-z0-9])", re.IGNORECASE)
_E_INFORME = re.compile(r"informe[\s_-]*t[eé]cnico|(?<![a-z])IT[\s_-]*20[0-9]{2}", re.IGNORECASE)
_E_NOTA = re.compile(r"nota[\s_-]*t[eé]cnica|(?<![a-z])NT(?![a-z])|NTCJ", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class NotaTecnica:
    """Uma publicação da página: NT, Informe Técnico ou pacote de schemas."""

    documento: str
    nt: str | None
    titulo: str
    arquivo_publicado: str
    categoria: str = NOTA_TECNICA
    versao: str | None = None


@dataclass(frozen=True, slots=True)
class _Fonte:
    """O que uma fonte do manifesto cita: documentos, categoria e versões por identificador."""

    familias: frozenset[str]
    categoria: str | None
    versoes: dict[str, set[str | None]]
    #: Nomes de pacote (`.zip`) que a fonte cita, já no formato de `_nome_de_pacote`.
    pacotes: frozenset[str]


def _normalizar(texto: str) -> str:
    return re.sub(r"[^a-z0-9]", "", texto.casefold())


def _nome_de_pacote(texto: str) -> str:
    """Nome comparável de pacote: sem o marcador `PL` solto, que o portal põe ou tira do mesmo arquivo."""
    return _normalizar(_PL.sub("", texto))


def _pacotes_citados(fonte: dict[str, Any]) -> frozenset[str]:
    """Nomes `.zip` da fonte: o do `arquivo`, o da `url_arquivo` e os citados no título e na versão declarada.

    No texto livre o nome pode ter espaço (`PL_BPe_100b_NT2026.004 RTC 1.02.zip`): toda sequência de palavras que
    termina em `.zip` entra como candidata, e a comparação é por igualdade, nunca por trecho.
    """
    nomes = {str(fonte.get("arquivo") or "").rsplit("/", 1)[-1]}
    nomes.update(re.split(r"[/?&=]", unquote(str(fonte.get("url_arquivo") or ""))))
    for campo in ("titulo", "versao_declarada"):
        for linha in re.findall(
            r"[^`'\"()\[\]]*?\.zip", str(fonte.get(campo) or ""), re.IGNORECASE
        ):
            palavras = linha.split()
            nomes.update(" ".join(palavras[inicio:]) for inicio in range(len(palavras)))
    return frozenset(_nome_de_pacote(nome) for nome in nomes if nome.casefold().endswith(".zip"))


def _identificador(texto: str) -> re.Match[str] | None:
    achados = [m for padrao in _IDENTIFICADORES if (m := padrao.search(texto))]
    return min(achados, key=lambda m: m.start(), default=None)


def _formatar(achado: re.Match[str]) -> str:
    return f"{achado['ano']}.{int(achado['numero']):03d}"


def _versao(texto: str) -> str | None:
    achado = _VERSAO.search(texto)
    if achado is None:
        return None
    maior = achado["a"] or achado["c"]
    menor = (achado["b"] or achado["d"]).ljust(2, "0")
    return f"{maior}.{menor}{achado['sufixo'] or ''}"


def _ordem(versao: str | None) -> tuple[int, int, str]:
    if versao is None:
        return (-1, -1, "")
    numero, sufixo = versao[:4], versao[4:]
    maior, menor = numero.split(".")
    return (int(maior), int(menor), sufixo)


def _pares(texto: str) -> dict[str, set[str | None]]:
    """Identificador -> versões citadas logo depois dele (até o identificador seguinte)."""
    achados = sorted(
        (m for padrao in _IDENTIFICADORES for m in padrao.finditer(texto)), key=lambda m: m.start()
    )
    pares: dict[str, set[str | None]] = {}
    for posicao, achado in enumerate(achados):
        fim = achados[posicao + 1].start() if posicao + 1 < len(achados) else len(texto)
        pares.setdefault(_formatar(achado), set()).add(_versao(texto[achado.end() : fim]))
    return pares


def _publicacao(grupo: str, secao: str, arquivo: str, titulo: str) -> NotaTecnica | None:
    categoria = SCHEMAS if arquivo.casefold().endswith(".zip") else _SECOES.get(secao)
    if categoria is None:
        return None
    documento = DOCUMENTOS.get(grupo.upper(), grupo.upper())
    origem = arquivo if _identificador(arquivo) else titulo
    achado = _identificador(origem)
    if achado is None:
        if categoria != SCHEMAS:
            return None
        return NotaTecnica(documento, None, titulo, arquivo, categoria, _versao(arquivo))
    return NotaTecnica(
        documento, _formatar(achado), titulo, arquivo, categoria, _versao(origem[achado.end() :])
    )


def notas_da_pagina(pagina: str) -> list[NotaTecnica]:
    """NTs, Informes Técnicos e pacotes de schemas que a página publica, sem repetir o mesmo arquivo."""
    notas: dict[tuple[str, str], NotaTecnica] = {}
    for achado in _DOWNLOAD.finditer(pagina):
        arquivo = html.unescape(achado["arquivo"])
        titulo = " ".join(html.unescape(achado["texto"]).split())
        nota = _publicacao(achado["grupo"], achado["secao"], arquivo, titulo)
        if nota is not None:
            notas.setdefault((nota.documento, arquivo), nota)
    return list(notas.values())


def _fonte(fonte: dict[str, Any]) -> _Fonte:
    arquivo = str(fonte.get("arquivo") or "")
    nome = arquivo.rsplit("/", 1)[-1]
    titulo = str(fonte.get("titulo") or "")
    declarada = str(fonte.get("versao_declarada") or "")
    rotulo = f"{titulo} {arquivo}"
    familias = frozenset(nome for nome, padrao in _FAMILIA.items() if padrao.search(rotulo))
    if nome.casefold().endswith((".zip", ".xsd")):
        categoria: str | None = SCHEMAS
    elif not nome.casefold().endswith(".pdf"):
        categoria = None
    elif _E_INFORME.search(f"{titulo} {nome}"):
        categoria = INFORME_TECNICO
    elif _E_NOTA.search(f"{titulo} {nome}"):
        categoria = NOTA_TECNICA
    else:
        categoria = None
    versoes: dict[str, set[str | None]] = {}
    for parte in (titulo, nome, declarada):
        for identificador, encontradas in _pares(parte).items():
            versoes.setdefault(identificador, set()).update(encontradas)
    return _Fonte(familias, categoria, versoes, _pacotes_citados(fonte))


def _cobre(fonte: _Fonte, documento: str) -> bool:
    if documento == "DF-e":
        return "DF-e" in fonte.familias or not fonte.familias
    if not fonte.familias:
        return documento in _SEM_DOCUMENTO_VALE_PARA
    return bool(fonte.familias & _MESMO_PROJETO.get(documento, {documento}))


def _versoes_conhecidas(nota: NotaTecnica, fontes: list[_Fonte]) -> set[str | None] | None:
    """Versões que o manifesto tem da publicação, ou `None` se nenhuma fonte a cita."""
    if nota.nt is None:
        return None
    versoes: set[str | None] = set()
    citada = False
    for fonte in fontes:
        if (
            fonte.categoria == nota.categoria
            and nota.nt in fonte.versoes
            and _cobre(fonte, nota.documento)
        ):
            citada = True
            versoes |= fonte.versoes[nota.nt]
    return versoes if citada else None


def _mais_recentes(notas: list[NotaTecnica]) -> list[NotaTecnica]:
    """Das versões da mesma publicação (documento, categoria, identificador), fica só a maior."""
    maiores: dict[tuple[str, str, str], NotaTecnica] = {}
    for nota in notas:
        if nota.nt is None:
            continue
        chave = (nota.documento, nota.categoria, nota.nt)
        atual = maiores.get(chave)
        if atual is None or _ordem(nota.versao) > _ordem(atual.versao):
            maiores[chave] = nota
    escolhidas = set(maiores.values())
    return [n for n in notas if n.nt is None or n in escolhidas]


def avaliar(
    notas: list[NotaTecnica], manifesto: dict[str, Any]
) -> list[tuple[NotaTecnica, str, list[str]]]:
    """(publicação, motivo, versões conhecidas) de cada publicação que o manifesto não tem."""
    fontes = [_fonte(f) for f in manifesto["fontes"]]
    resultado: list[tuple[NotaTecnica, str, list[str]]] = []
    for nota in _mais_recentes(notas):
        if nota.categoria == SCHEMAS and any(
            _nome_de_pacote(nota.arquivo_publicado) in f.pacotes for f in fontes
        ):
            continue
        conhecidas = _versoes_conhecidas(nota, fontes)
        if conhecidas is None:
            resultado.append((nota, "NOVA", []))
            continue
        maior = max(conhecidas, key=_ordem)
        if nota.versao is not None and _ordem(nota.versao) > _ordem(maior):
            versoes = sorted((v for v in conhecidas if v is not None), key=_ordem)
            resultado.append((nota, "VERSAO_NOVA", versoes))
    return resultado


def novas(notas: list[NotaTecnica], manifesto: dict[str, Any]) -> list[NotaTecnica]:
    """Publicações que o manifesto não tem: identificador nunca citado ou versão maior que a conhecida."""
    return [nota for nota, _, _ in avaliar(notas, manifesto)]


def _relativo(caminho: Path) -> str:
    try:
        return caminho.resolve().relative_to(RAIZ).as_posix()
    except ValueError:
        return str(caminho)


def itens_de_backlog(
    notas: list[NotaTecnica], pagina: Path, manifesto: dict[str, Any], *, detectado_em: str
) -> list[dict[str, Any]]:
    """Item por publicação nova: arquivo, versão, página de origem e SHA-256 dela. Sempre `ABERTO` e inativo."""
    relativo = _relativo(pagina)
    hash_pagina = hashlib.sha256(pagina.read_bytes()).hexdigest()
    # A página é a fonte do manifesto pelo caminho ou, se foi copiada para outro lugar, pelos mesmos bytes. O
    # caminho vem primeiro: a mesma página pode estar registrada duas vezes (mesmo `arquivo`), uma delas sem
    # `url_pagina`. A `url_pagina` de qualquer entrada vale mais que a `url_arquivo`.
    fontes = manifesto["fontes"]
    candidatas = [f for f in fontes if f.get("arquivo") == relativo] + [
        f for f in fontes if f.get("sha256") == hash_pagina
    ]
    url = next(
        (u for chave in ("url_pagina", "url_arquivo") for f in candidatas if (u := f.get(chave))),
        None,
    )
    return [
        {
            **asdict(nota),
            "motivo": motivo,
            "versoes_conhecidas": conhecidas,
            "pagina": relativo,
            "url_pagina": url,
            "sha256_pagina": hash_pagina,
            "detectado_em": detectado_em,
            "estado": "ABERTO",
            "regra_ativada": False,
            "acao": (
                "avaliar o impacto no leiaute e nas regras; baixar o arquivo e registrá-lo no manifesto antes de "
                "qualquer implementação. O motor não ativa regra sozinho"
            ),
        }
        for nota, motivo, conhecidas in avaliar(notas, manifesto)
    ]


def _chave(item: dict[str, Any]) -> tuple[str, str | None, str]:
    return (item["documento"], item["nt"], item["arquivo_publicado"])


def registrar(itens: list[dict[str, Any]], backlog: Path) -> list[dict[str, Any]]:
    """Acrescenta ao backlog os itens que ainda não estão lá (chave: documento, identificador e arquivo)."""
    existentes: list[dict[str, Any]] = (
        yaml.safe_load(backlog.read_text(encoding="utf-8")) or [] if backlog.is_file() else []
    )
    chaves = {_chave(i) for i in existentes}
    acrescentados = []
    for item in itens:
        if _chave(item) not in chaves:
            chaves.add(_chave(item))
            acrescentados.append(item)
    if acrescentados:
        backlog.write_text(
            yaml.safe_dump([*existentes, *acrescentados], allow_unicode=True, sort_keys=False),
            encoding="utf-8",
            newline="\n",
        )
    return acrescentados


def principal(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("paginas", type=Path, nargs="+", help="páginas salvas do portal (HTML)")
    parser.add_argument("--manifesto", type=Path, default=MANIFESTO)
    parser.add_argument("--backlog", type=Path, default=BACKLOG)
    parser.add_argument(
        "--data", default=date.today().isoformat(), help="data da detecção (AAAA-MM-DD)"
    )
    parser.add_argument("--registrar", action="store_true", help="grava os itens novos no backlog")
    args = parser.parse_args(argv)

    manifesto = yaml.safe_load(args.manifesto.read_text(encoding="utf-8"))
    itens = []
    recusadas = 0
    for pagina in args.paginas:
        try:
            conteudo = pagina.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            conteudo = ""
        if _DOWNLOAD.search(conteudo) is None:
            # Página truncada, de erro ou de outro site: não vira "nada de novo" calado.
            print(f"{pagina}: sem link de download do portal; página recusada", file=sys.stderr)
            recusadas += 1
            continue
        itens.extend(
            itens_de_backlog(notas_da_pagina(conteudo), pagina, manifesto, detectado_em=args.data)
        )
    for item in itens:
        rotulo = " ".join(
            filter(
                None,
                (_ROTULOS[item["categoria"]], item["nt"], item["versao"] and f"v{item['versao']}"),
            )
        )
        print(f"{item['documento']} {rotulo} [{item['motivo']}]: {item['arquivo_publicado']}")
    if args.registrar:
        print(f"{len(registrar(itens, args.backlog))} item(ns) novo(s) no backlog", file=sys.stderr)
    return 1 if recusadas else 0


if __name__ == "__main__":
    raise SystemExit(principal(sys.argv[1:]))
