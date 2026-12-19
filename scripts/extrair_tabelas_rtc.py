"""Extrai as tabelas da reforma tributária e de cClass do Portal DF-e SVRS para `app/tax/data/tabelas_rtc_svrs.json`.

Fontes (bytes versionados em `sources/oficiais/rtc-tabelas-svrs-2026-12-15/`, sha256 conferido antes de ler, como no
`ORIGEM.md` e em `sources/manifest.yaml`):

- `cclasstrib.html` (https://dfe-portal.svrs.rs.gov.br/CFF/ClassificacaoTributaria): o JSON completo da variável
  `dadosOriginais`. Por CST, os indicadores de grupo (`IndExigeTrib`, `IndReducaoAliq`, `IndReducaoBc`,
  `IndDiferimento`, `IndMonofasica`, `IndTransferenciaCred`, `IndCredPresIbsZfm`, `IndAjusteCompet`); por cClassTrib,
  `PercRedIbs`/`PercRedCbs`, `IndTribRegular`, `IndEstornoCred`, `TipoDoacao` (0 não permite, 1 exige, 2 exige quando
  tributado: legenda do próprio script da página), `TipoRbSn`, crédito presumido e tributação monofásica
  (`INDICADORES_CCLASSTRIB`), a vigência e um indicador por documento;
- `nfag-cclass.html`, `nfgas-cclass.html`, `nfcom-cclass.html` (`.../<DOC>/tabelacclass`): a tabela de exportação
  (`tabelaParaExportar`): linha de grupo (código de 3 dígitos e os indicadores do grupo: "Sim" ou vazio) e linha de
  item (código de 7 dígitos, descrição e tipo de prestação do serviço); o item herda os indicadores do grupo (os três
  primeiros dígitos). A tabela visual (`tabelaExpansiva-Grupo`) da mesma página é conferida contra a de exportação;
- `credito-presumido.html` (`.../CFF/TabelaCreditoPresumido`): código, descrição, apropriação via DF-e e via evento,
  dedução do valor total, documentos e tributos. O `indDecPag` (declaração de pagamento ao fornecedor) não está na
  página: vem da planilha do IT 2025.002 v1.70 (`CREDPRES_IT`), que tem de dizer o mesmo que a página nas colunas que as
  duas têm ("Apropria via NF?", `ind_gIBSCredPres` e `ind_gCBSCredPres`); divergência aborta a extração.

Concordância com `app/tax/data/classificacoes_ibscbs.json` (tabela da calculadora da Receita): códigos que só uma das
fontes tem e vigências que diferem vão para `concordancia`, **sem escolher** uma das duas; quem consulta
(`app.rtc.tabelas`) só afirma o que as duas fontes dizem igual na data de emissão.

Divergência dentro da própria fonte também é gravada, não corrigida: em `divergencias_da_fonte` (a coluna do grupo 093
da NFAg se chama "Fat Centralizado" na tabela de exportação e "Fat Agregado" na tabela visual; o nome do grupo é
"Faturamento Agregado").

Uso::

    python -m scripts.extrair_tabelas_rtc --apply    # grava o JSON
    python -m scripts.extrair_tabelas_rtc --check    # sai 1 se o JSON versionado divergir das fontes
"""

from __future__ import annotations

import argparse
import hashlib
import html as html_lib
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

RAIZ = Path(__file__).resolve().parent.parent
PASTA = RAIZ / "sources" / "oficiais" / "rtc-tabelas-svrs-2026-12-15"
SAIDA = RAIZ / "app" / "tax" / "data" / "tabelas_rtc_svrs.json"
#: O JSON versionado (o `--check` dos testes troca `SAIDA`; este caminho não muda).
ARQUIVO_VERSIONADO = SAIDA
CALCULADORA = RAIZ / "app" / "tax" / "data" / "classificacoes_ibscbs.json"

CREDPRES_IT = (
    RAIZ
    / "sources"
    / "oficiais"
    / "insumos-2026-12-03"
    / "tabelas-e-informes"
    / "tabelas"
    / "IT-2025.002-v.1.70-cCredPres.xlsx"
)
SHA256_CREDPRES_IT = "5afee01483e532b342700f8c2786f95ba6cf91a4e23ceccfbeb34bf1afef9ee1"

SHA256 = {
    "cclasstrib.html": "cfb2d4078af0569ec466efe510a07a2f54cc28d14f502432e4dd8cc7a664c568",
    "nfag-cclass.html": "bc51cf78229ec6cb0dafe0f5858cce64c65813b0d271d48e44766204526e5ffe",
    "nfgas-cclass.html": "ae2ba9d61a29b081dbe14c2d0f14e3f92dbb17db9a67edb1df7a36255f2cdb63",
    "nfcom-cclass.html": "aead35e0a633551f6544dd8e13dfa23b2b2a174f820393559107bf510686a16c",
    "credito-presumido.html": "771044240e571ccd9e04eb87a868f1948414f032b98e992464470b9932888c8a",
}
INDICADORES_CST = (
    "IndExigeTrib",
    "IndReducaoAliq",
    "IndReducaoBc",
    "IndDiferimento",
    "IndMonofasica",
    "IndTransferenciaCred",
    "IndCredPresIbsZfm",
    "IndAjusteCompet",
)
#: Indicadores booleanos do cClassTrib, com o nome do IT 2025.002 v1.71 que as regras da NT 2025.002 citam:
#: `ind_gTribRegular`, `ind_gEstornoCred`, `ind_gCredPresOper`, `ind_gMonoPadrao` ("Tributação Monofásica Normal" na
#: página), `ind_gMonoReten`, `ind_gMonoRet` e `ind_gpBioDiferenca`. A planilha do IT e a página dizem o mesmo nos 173
#: códigos (conferido em `tests/test_rtc_documentos.py`).
INDICADORES_CCLASSTRIB = (
    "IndTribRegular",
    "IndEstornoCred",
    "IndPermiteCredPres",
    "IndMonoVal",
    "IndMonoRetem",
    "IndMonoRet",
    "IndPbioDiferenca",
)
#: Indicador por documento na tabela de cClassTrib (nome do campo na fonte -> documento do motor).
DOCUMENTOS = {
    "IndNfe": "nfe",
    "IndNfce": "nfce",
    "IndCte": "cte",
    "IndCteos": "cteos",
    "IndBpe": "bpe",
    "IndBpeta": "bpeta",
    "IndBpetm": "bpetm",
    "IndNf3e": "nf3e",
    "IndNfcom": "nfcom",
    "IndNfag": "nfag",
    "IndNfgas": "nfgas",
    "IndNfse": "nfse",
    "IndNfsvia": "nfsvia",
    "IndNfabi": "nfabi",
    "IndDere": "dere",
    "IndDir": "dir",
    "IndDuimp": "duimp",
}
#: Colunas de indicador de grupo de cada tabela de cClass (rótulo da tabela de exportação -> chave do motor).
COLUNAS_CCLASS = {
    "Valor Deduzido": "deducao",
    "CBS zero ZFM/ALC": "cbs_zero",
    "Fat Conjunto": "fat_conjunto",
    "Fat Agregado": "fat_agregado",
    "Fat Centralizado": "fat_agregado",
    "Pré Pago": "pre_pago",
    "Fat Central": "fat_centralizado",
    "COFAT": "cofaturamento",
}


class ErroExtracao(Exception):
    """A fonte saiu do formato esperado: nada é corrigido à mão."""


def ler(nome: str) -> str:
    dados = (PASTA / nome).read_bytes()
    if hashlib.sha256(dados).hexdigest() != SHA256[nome]:
        raise ErroExtracao(f"{nome}: sha256 diferente do ORIGEM.md")
    return dados.decode("utf-8")


def _data(valor: str | None) -> str:
    return (valor or "")[:10]


def _ppm(percentual: float) -> int:
    return round(percentual * 10_000)


def extrair_cclasstrib(texto: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    marca = "var dadosOriginais = "
    inicio = texto.find(marca)
    if inicio < 0:
        raise ErroExtracao("cclasstrib.html: sem dadosOriginais")
    dados, _ = json.JSONDecoder().raw_decode(texto[inicio + len(marca) :])
    csts, classificacoes = [], []
    for cst in dados:
        csts.append(
            {
                "cst": cst["Cst"],
                "nome": cst["NomeCst"],
                "inicio_vigencia": _data(cst["DthIniVig"]),
                "fim_vigencia": _data(cst["DthFimVig"]),
                **{campo: bool(cst[campo]) for campo in INDICADORES_CST},
            }
        )
        for cl in cst["ClassificacoesTributarias"]:
            if cl["Cst"] != cst["Cst"] or cl["CodClassTrib"][:3] != cst["Cst"]:
                raise ErroExtracao(f"cClassTrib {cl['CodClassTrib']} fora do CST {cst['Cst']}")
            if cl["TipoDoacao"] not in (0, 1, 2):
                raise ErroExtracao(f"TipoDoacao desconhecido em {cl['CodClassTrib']}")
            classificacoes.append(
                {
                    "codigo": cl["CodClassTrib"],
                    "cst": cl["Cst"],
                    "nome": cl["NomeReduzido"],
                    "inicio_vigencia": _data(cl["DthIniVig"]),
                    "fim_vigencia": _data(cl["DthFimVig"]),
                    "pRedIBS_ppm": _ppm(cl["PercRedIbs"]),
                    "pRedCBS_ppm": _ppm(cl["PercRedCbs"]),
                    **{campo: bool(cl[campo]) for campo in INDICADORES_CCLASSTRIB},
                    "TipoDoacao": cl["TipoDoacao"],
                    "TipoRbSn": cl["TipoRbSn"],
                    "documentos": sorted(doc for campo, doc in DOCUMENTOS.items() if cl.get(campo)),
                }
            )
    codigos = [c["codigo"] for c in classificacoes]
    if len(set(codigos)) != len(codigos):
        raise ErroExtracao("cClassTrib repetido na tabela da SVRS")
    return csts, classificacoes


def _celulas(linha: str, tag: str = "td") -> list[str]:
    return [
        html_lib.unescape(re.sub(r"<[^>]+>", "", c)).strip()
        for c in re.findall(rf"<{tag}[^>]*>(.*?)</{tag}>", linha, flags=re.S)
    ]


def extrair_cclass(texto: str, nome: str) -> tuple[dict[str, dict[str, Any]], list[str], list[str]]:
    """(itens, rótulos da tabela de exportação, rótulos da tabela visual)."""
    inicio = texto.find('id="tabelaParaExportar"')
    tabela = texto[inicio : texto.find("</table>", inicio)]
    cabecalho = _celulas(tabela[: tabela.find("</thead>")], "th")
    indicadores = cabecalho[2:]
    if cabecalho[:2] != ["Grupo/Código", "Descrição"] or not all(
        c in COLUNAS_CCLASS for c in indicadores
    ):
        raise ErroExtracao(f"{nome}: cabeçalho inesperado {cabecalho}")
    grupos: dict[str, dict[str, bool]] = {}
    itens: dict[str, dict[str, Any]] = {}
    for linha in re.findall(r"<tr>(.*?)</tr>", tabela[tabela.find("<tbody>") :], flags=re.S):
        cel = _celulas(linha)
        if re.fullmatch(r"[0-9]{3}", cel[0]) and len(cel) == len(cabecalho):
            if any(v not in ("", "Sim") for v in cel[2:]):
                raise ErroExtracao(f"{nome}: indicador fora de Sim/vazio no grupo {cel[0]}")
            grupos[cel[0]] = {
                COLUNAS_CCLASS[c]: v == "Sim" for c, v in zip(indicadores, cel[2:], strict=True)
            }
        elif re.fullmatch(r"[0-9]{7}", cel[0]) and len(cel) == 3:
            grupo = cel[0][:3]
            if grupo not in grupos:
                raise ErroExtracao(f"{nome}: item {cel[0]} sem grupo")
            tipo = re.fullmatch(r"([0-3]) - .*", cel[2])
            if tipo is None:
                raise ErroExtracao(f"{nome}: tipo de prestação inesperado em {cel[0]}")
            itens[cel[0]] = {
                "grupo": grupo,
                "descricao": cel[1],
                "tipo_servico": tipo.group(1),
                **grupos[grupo],
            }
        else:
            raise ErroExtracao(f"{nome}: linha inesperada {cel}")
    visual = texto[texto.find('id="tabelaExpansiva-Grupo"') :]
    rotulos_visuais = _celulas(visual[: visual.find("</thead>")], "th")[3:]
    codigos_visuais = set(
        re.findall(r'<td class="text-center" style="white-space: nowrap;">([0-9]{7})</td>', texto)
    )
    if codigos_visuais != set(itens):
        raise ErroExtracao(f"{nome}: a tabela visual e a de exportação têm cClass diferentes")
    return itens, indicadores, rotulos_visuais


def extrair_credito_presumido(texto: str) -> list[dict[str, Any]]:
    cabecalho = _celulas(texto[texto.find('id="mainTable"') : texto.find("</thead>")], "th")
    esperado = [
        "",
        "Código",
        "Descrição",
        "Apropria DFE",
        "Apropria Evento",
        "Deduz Valor Total",
        "NFe",
        "NFCe",
        "CTe",
        "NFSe",
        "Tributos",
    ]
    if cabecalho != esperado:
        raise ErroExtracao(f"credito-presumido.html: cabeçalho inesperado {cabecalho}")
    creditos = []
    for linha in re.findall(r'<tr class="credito-row"(.*?)</tr>', texto, flags=re.S):
        estados = re.findall(r"status-indicator status-(active|inactive)", linha)
        if len(estados) != 7:
            raise ErroExtracao("credito-presumido.html: linha com indicadores incompletos")
        ativo = [e == "active" for e in estados]
        codigo = re.search(r'<span class="credito-code">\s*([0-9]+)\s*</span>', linha)
        assert codigo is not None
        creditos.append(
            {
                "cCredPres": codigo.group(1).zfill(2),
                "apropria_dfe": ativo[0],
                "apropria_evento": ativo[1],
                "deduz_valor_total": ativo[2],
                "documentos": [
                    d for d, a in zip(("nfe", "nfce", "cte", "nfse"), ativo[3:], strict=True) if a
                ],
                "tributos": sorted(set(re.findall(r'class="(ibs|cbs)-tag"', linha))),
            }
        )
    return creditos


def ler_planilha(caminho: Path, sha256: str, aba: str) -> list[dict[str, str]]:
    """Linhas da aba como {coluna da planilha: texto}, só com as células preenchidas."""
    if hashlib.sha256(caminho.read_bytes()).hexdigest() != sha256:
        raise ErroExtracao(f"{caminho.name}: sha256 diferente do sources/manifest.yaml")
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(caminho) as pacote:

        def xml(parte: str) -> ET.Element:
            return ET.fromstring(pacote.read(f"xl/{parte}"))

        textos = [
            "".join(t.text or "" for t in si.iter(f"{ns}t")) for si in xml("sharedStrings.xml")
        ]
        abas = [folha.get("name") for folha in xml("workbook.xml").iter(f"{ns}sheet")]
        if aba not in abas:
            raise ErroExtracao(f"{caminho.name}: sem a aba {aba!r}")
        linhas = []
        for linha in xml(f"worksheets/sheet{abas.index(aba) + 1}.xml").iter(f"{ns}row"):
            valores = {}
            for celula in linha.iter(f"{ns}c"):
                valor = celula.findtext(f"{ns}v")
                if valor is not None:
                    coluna = re.sub(r"\d", "", celula.attrib["r"])
                    valores[coluna] = textos[int(valor)] if celula.get("t") == "s" else valor
            linhas.append(valores)
    return linhas


def extrair_declaracao_de_pagamento(creditos: list[dict[str, Any]]) -> dict[str, bool]:
    """`indDecPag` por cCredPres (planilha do IT), com as colunas comuns conferidas contra a página da SVRS."""
    cabecalho, *linhas = ler_planilha(CREDPRES_IT, SHA256_CREDPRES_IT, "cCredPres")
    colunas = {nome: coluna for coluna, nome in cabecalho.items()}
    it = {linha[colunas["cCredPres"]]: linha for linha in linhas}
    if set(it) != {c["cCredPres"] for c in creditos}:
        raise ErroExtracao("cCredPres: a planilha do IT e a página da SVRS têm códigos diferentes")
    for credito in creditos:
        linha = it[credito["cCredPres"]]
        for nome, na_pagina in (
            ("Apropria via NF?", credito["apropria_dfe"]),
            ("ind_gIBSCredPres", "ibs" in credito["tributos"]),
            ("ind_gCBSCredPres", "cbs" in credito["tributos"]),
        ):
            if (linha.get(colunas[nome]) == "1") is not na_pagina:
                raise ErroExtracao(
                    f"cCredPres {credito['cCredPres']}: {nome} da planilha do IT difere da página da SVRS"
                )
    return {codigo: linha.get(colunas["indDecPag"]) == "1" for codigo, linha in it.items()}


def concordancia(classificacoes: list[dict[str, Any]]) -> dict[str, Any]:
    calculadora: dict[str, list[tuple[str, str]]] = {}
    for c in json.loads(CALCULADORA.read_text(encoding="utf-8"))["classificacoes"]:
        calculadora.setdefault(c["codigo"], []).append((c["inicio_vigencia"], c["fim_vigencia"]))
    svrs = {c["codigo"]: (c["inicio_vigencia"], c["fim_vigencia"]) for c in classificacoes}
    return {
        "so_svrs": sorted(set(svrs) - set(calculadora)),
        "so_calculadora": sorted(set(calculadora) - set(svrs)),
        "vigencia_diferente": [
            {
                "codigo": codigo,
                "svrs": list(svrs[codigo]),
                "calculadora": [list(v) for v in sorted(calculadora[codigo])],
            }
            for codigo in sorted(set(svrs) & set(calculadora))
            if svrs[codigo] not in calculadora[codigo]
        ],
    }


def gerar() -> dict[str, Any]:
    csts, classificacoes = extrair_cclasstrib(ler("cclasstrib.html"))
    cclass: dict[str, Any] = {}
    divergencias: list[str] = []
    for doc in ("nfag", "nfgas", "nfcom"):
        itens, rotulos, visuais = extrair_cclass(ler(f"{doc}-cclass.html"), f"{doc}-cclass.html")
        cclass[doc] = itens
        if rotulos != visuais:
            divergencias.append(
                f"{doc}-cclass.html: colunas da tabela de exportação {rotulos} e da tabela visual {visuais}"
            )
    creditos = extrair_credito_presumido(ler("credito-presumido.html"))
    declaracao = extrair_declaracao_de_pagamento(creditos)
    return {
        "fonte": "Portal DF-e SVRS, sources/oficiais/rtc-tabelas-svrs-2026-12-15 (ORIGEM.md)",
        "gerado_por": "scripts/extrair_tabelas_rtc.py",
        "sha256": SHA256,
        "contagens": {
            "cst": len(csts),
            "cclasstrib": len(classificacoes),
            **{f"cclass_{doc}": len(v) for doc, v in cclass.items()},
        },
        "cst": csts,
        "classificacoes": classificacoes,
        "cclass": cclass,
        "credito_presumido": [{**c, "ind_dec_pag": declaracao[c["cCredPres"]]} for c in creditos],
        "concordancia": concordancia(classificacoes),
        "divergencias_da_fonte": divergencias,
    }


def serializar(dados: dict[str, Any]) -> str:
    return json.dumps(dados, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    grupo = parser.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--apply", action="store_true")
    grupo.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    texto = serializar(gerar())
    if args.apply:
        SAIDA.write_text(texto, encoding="utf-8", newline="\n")
        print(f"gravado {SAIDA.relative_to(RAIZ)}")
        return 0
    atual = SAIDA.read_text(encoding="utf-8") if SAIDA.exists() else ""
    if atual != texto:
        print(f"{SAIDA.relative_to(RAIZ)} diverge das fontes: rode --apply")
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
