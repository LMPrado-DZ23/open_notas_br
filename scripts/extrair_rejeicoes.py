"""Extrai os códigos de rejeição dos Anexos I oficiais (NF-e/NFC-e, CT-e/CT-e OS, MDF-e e DC-e) e do MOC do BP-e para
`data/rejeicoes.json`.

Cada código sai com a mensagem literal do autorizador (`xMotivo`), o arquivo de origem e o SHA-256 dele. O
motor não escreve código, mensagem nem regra: o que não está no PDF oficial não entra.

- **NF-e e NFC-e** (MOC 7.0, Anexo I): a tabela 4.4.2 "Tabela de Códigos de Rejeição", uma linha por código.
- **CT-e e CT-e OS** (MOC 4.00, Anexo I) e **MDF-e** (MOC 3.00b, Anexo I): as tabelas de regras de validação,
  que trazem o identificador da regra, a condição que a dispara, o código e a mensagem. A coluna da mensagem é
  lida pelo layout do PDF, porque o texto corrido embaralha a quebra de linha da célula.
- **BP-e** (MOC 1.00b, Visão Geral, §8.2 "Mensagens de Erro"): tabela código e mensagem. Nem o texto corrido nem o
  layout do `pypdf` a reproduzem (as linhas de continuação das mensagens de duas linhas saem agrupadas no fim da
  página); ela é lida pela **posição** de cada trecho na página: a linha é o `y`, o código está na primeira coluna e
  a mensagem (com a continuação) na segunda. A contagem é conferida com a do layout do `pypdf`.
- **Notas técnicas do CT-e e do MDF-e** (`notas` da fonte): os códigos que elas criaram depois do Anexo I. O
  Anexo prevalece no código que ele já traz; em todos, `notas` diz a nota e a página do PDF.
- **Visão Geral dos MOC do CT-e e do MDF-e** (`geral` da fonte): as regras gerais da recepção (certificado, schema,
  assinatura) e o consumo indevido, nos códigos que nem o Anexo I nem as notas trazem.

Uso::

    python -m scripts.extrair_rejeicoes          # grava data/rejeicoes.json
    python -m scripts.extrair_rejeicoes --check  # falha se o arquivo divergir do que o PDF produz
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

from app.contrato_v2.prova import PARSER_SEGURO
from lxml import etree
from pypdf import PdfReader

RAIZ = Path(__file__).resolve().parent.parent
SAIDA = RAIZ / "data" / "rejeicoes.json"
_BASE = "sources/oficiais/insumos-2026-12-03"

_NTS_CTE = "sources/oficiais/cte-nts-2026-12-15/CTe_Nota_Tecnica"
#: Notas técnicas que criam ou mudam código de rejeição: (nome citado em cada registro, PDF). A primeira que traz o código dá
#: a mensagem e a causa. Por isso, onde duas dão sentidos diferentes ao mesmo número, vem antes a da emissão: 909
#: (complementar do Simples, e não o PAA, que o motor não usa) e, no MDF-e, 524 e 525 (NF-e da carga, e não o encerramento).
NOTAS_CTE: tuple[tuple[str, str], ...] = (
    (
        "NT CT-e 2023.001 v1.03",
        "sources/oficiais/insumos-2026-12-06/cte/notas-tecnicas/CT-e-NT-2023.001-v1.03.pdf",
    ),
    (
        "NT CT-e 2023.002 v1.01",
        f"{_NTS_CTE}_2023_002_v1.01-Evento-de-Insucesso-da-Entrega.pdf",
    ),
    ("NT CT-e 2024.001 v1.04", f"{_NTS_CTE}_2024_001_v1.04.pdf"),
    ("NT CT-e 2026.005 v1.01", f"{_NTS_CTE}_2026_005_SN_v1.01.pdf"),
    ("NT CT-e 2024.002 v1.05", f"{_NTS_CTE}_2024_002_CTeSimplificado_v1.05.pdf"),
    (
        "NT CT-e 2025.001 v1.14b",
        f"{_BASE}/cte/notas-tecnicas/CT-e-NT-CT-e-2025.001-v.1.14b.pdf",
    ),
    (
        "NT CT-e 2026.001 v1.01",
        f"{_BASE}/cte/notas-tecnicas/CT-e-NT-CT-e-NT-2026-001-RTC-v1.01.pdf",
    ),
    ("NT CT-e 2026.002 v1.01", f"{_BASE}/cte/notas-tecnicas/CT-e-NT-CT-e-2026.002-v.1.01.pdf"),
    ("NT CT-e 2026.004 v1.02", f"{_NTS_CTE}_2026_004_v1.02.pdf"),
)
NOTAS_MDFE: tuple[tuple[str, str], ...] = (
    (
        "NT MDF-e 2024.002 v1.01",
        f"{_BASE}/mdfe/notas-tecnicas/MDF-e-NT-MDF-e-NT-2024-002-v1.01.pdf",
    ),
    (
        "NT MDF-e 2024.001 v1.02",
        f"{_BASE}/mdfe/notas-tecnicas/MDF-e-NT-MDF-e-NT-2024-001-v1.02.pdf",
    ),
    (
        "NT MDF-e 2025.001 v1.03",
        f"{_BASE}/mdfe/notas-tecnicas/MDF-e-NT-MDF-e-NT-2025-001-v1.03.pdf",
    ),
    ("NT MDF-e 2026.001 v1.00", f"{_BASE}/mdfe/notas-tecnicas/MDF-e-NT-MDF-e-2026.001-v.1.00.pdf"),
)

FONTES: tuple[dict[str, Any], ...] = (
    {
        "id": "nfe",
        "modelos": ["55", "65"],
        "titulo": "MOC 7.0 NF-e e NFC-e, Anexo I, 4.4.2 Tabela de Códigos de Rejeição",
        "arquivo": f"{_BASE}/nfe/manuais/Anexo-I-Leiaute-e-Regra-de-Validao-NF-e-e-NFC-e.pdf",
    },
    {
        "id": "cte",
        "modelos": ["57", "67"],
        "titulo": "MOC CT-e 4.00, Anexo I, regras de validação",
        "arquivo": f"{_BASE}/cte/manuais/CTe-Anexo-I-Leiaute-RV.pdf",
        "notas": NOTAS_CTE,
        # Regras gerais da recepção (§4.1) e consumo indevido (§8). O resto da Visão Geral é de consulta e de evento.
        "geral": (
            "MOC CT-e 4.00, Visão Geral",
            f"{_BASE}/cte/manuais/CTe-MOC-CT-e-Viso-Geral-Verso-4.0-fevereiro-2023.pdf",
            (31, 35),
            80,
        ),
    },
    {
        "id": "mdfe",
        "modelos": ["58"],
        "titulo": "MOC MDF-e 3.00b, Anexo I, regras de validação",
        "arquivo": f"{_BASE}/mdfe/manuais/MDFe-Anexo-I-Leiaute-RV.pdf",
        "notas": NOTAS_MDFE,
        "geral": (
            "MOC MDF-e 3.00b, Visão Geral",
            f"{_BASE}/mdfe/manuais/MDFe-MOC-MDF-e-Viso-Geral-Verso-3.0b-Agosto-2022.pdf",
            (32, 35),
            69,
        ),
    },
    {
        "id": "bpe",
        "modelos": ["63"],
        "titulo": "MOC BP-e 1.00b, Visão Geral, §8.2 Mensagens de Erro",
        "arquivo": f"{_BASE}/bpe/manuais/MOC-BPe-VisaoGeral-v1.00b.pdf",
    },
    {
        "id": "nfcom",
        "modelos": ["62"],
        "titulo": "MOC NFCom 1.00a, Anexo I, leiaute e regras de validação",
        "arquivo": "sources/oficiais/nfcom-2026-12-13/MOC_NFCOM_Anexo-I_Leiaute-e-Regras-de-Validacao_v1.00a.pdf",
    },
    {
        "id": "nfag",
        "modelos": ["75"],
        "titulo": "MOC NFAg 1.00l, Anexo I, leiaute e regras de validação",
        "arquivo": f"{_BASE}/nfag/manuais/Anexo-I-Leiaute-RV-NFAg-v.1.00l.pdf",
    },
    {
        "id": "nfgas",
        "modelos": ["76"],
        "titulo": "MOC NFGas 1.00g, Anexo I, leiaute e regras de validação",
        "arquivo": f"{_BASE}/nfgas/manuais/Anexo-I-Leiaute-RV-NFGas-v.1.00g.pdf",
    },
    {
        # DC-e: o Anexo I traz as regras da autorização; as da consulta, do status e do evento estão na Visão Geral
        # (§5.2 a §5.5), e a NT 2024.001 v1.40 acrescenta as do ECT, do marketplace e da transportadora. As três
        # entram na mesma fonte, nessa ordem: a primeira ocorrência de um código dá a mensagem (ADR 0030).
        "id": "dce",
        "modelos": ["99"],
        "titulo": "Manual DC-e, Anexo I, Visão Geral (§5) e NT 2024.001 v1.40, regras de validação",
        "arquivo": f"{_BASE}/dce/manuais/Manual-DC-e-Anexo-I-Leiaute-DC-e-e-Regras-de-Validao.pdf",
        "complementos": [
            f"{_BASE}/dce/manuais/Manual-DC-e-Viso-Geral.pdf",
            f"{_BASE}/dce/notas-tecnicas/NT2024.001-v1.40-Alterao-de-Leiaute-e-Correes.pdf",
        ],
    },
    {
        "id": "nfse",
        "modelos": ["nfse-nacional"],
        "titulo": "NFS-e Padrão Nacional, Anexo I (DPS), planilhas RN_RECEP_DPS e RN DPS_NFS-e 1.01",
        "arquivo": "sources/oficiais/anexo-i-dps-nfse-prodrest-v1.01-20261124.xlsx",
    },
)
#: Planilha do Anexo I da NFS-e: aba -> (coluna do código, da mensagem, da condição da regra).
_ABAS_NFSE = {"RN_RECEP_DPS": ("F", "G", "B"), "RN DPS_NFS-e 1.01": ("H", "I", "D")}
_NS_XLSX = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
_NS_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_CODIGO_NFSE = re.compile(r"^E[0-9]{4}$")

_QUEBRA = "=====PAGINA====="
_TABELA_NFE = re.compile(r"^(?P<cod>[0-9]{3}) (?P<msg>.+)$")
_REJEICAO = re.compile(r"^Rejei[çc][ãa]o:?\s*")
_RUIDO_TABELA = ("CÓD", "CÓDIGO", "Nota Fiscal", "MOC", "Página", _QUEBRA)
_LINHA_REGRA = re.compile(
    r"^\s*(?:(?P<id>[A-Z]{1,3}[0-9]{1,4}[a-z]?)\s+)?(?P<desc>.*?)\s{2,}(?:Obrig|Facul)[a-z]*\.?\s+"
    r"(?P<cod>[0-9]{3})\s+[A-Za-z]+\.?\s+Rejei[çc][ãa]o:\s*(?P<msg>.*)$"
)
_REGRA_NOVA = re.compile(r"^\s*[A-Z]{1,3}[0-9]{1,4}[a-z]?\s{2,}\S")
_CABECALHO = re.compile(
    r"^\s*(Projeto|Manifesto Eletr|Conhecimento de Transporte Eletr|Nota Fiscal Eletr|Nota Fiscal de [ÁA]gua|MOC "
    r"|P[aá]gina [0-9])"
)
_RESIDUO = re.compile(r"\s+(?:Descri[çc][ãa]o Erro|AAAA-MM-DD\S*).*$")


def sha256(arquivo: Path) -> str:
    return hashlib.sha256(arquivo.read_bytes()).hexdigest()


def _texto(arquivo: Path, *, layout: bool) -> str:
    paginas = PdfReader(str(arquivo)).pages
    modo = "layout" if layout else "plain"
    return "\n".join(f"{p.extract_text(extraction_mode=modo) or ''}\n{_QUEBRA}" for p in paginas)


def _limpar(mensagem: str) -> str:
    return _RESIDUO.sub("", re.sub(r"\s+", " ", mensagem)).strip()


def _tabela_nfe(texto: str, secao: str, proxima: str, tipo: str) -> list[dict[str, Any]]:
    """Linhas `NNN mensagem` de uma tabela da seção 4.4, com a mensagem quebrada em várias linhas."""
    inicio = texto.rindex(secao)
    fim = texto.index(proxima, inicio)
    itens: list[dict[str, Any]] = []
    for linha in texto[inicio:fim].split("\n")[1:]:
        corrida = linha.strip()
        casou = _TABELA_NFE.match(corrida)
        if casou:
            mensagem = _REJEICAO.sub("", casou["msg"], count=1)
            itens.append(
                {
                    "codigo": casou["cod"],
                    "tipo": tipo,
                    "mensagem": mensagem,
                    "regra": None,
                    "condicao": None,
                }
            )
        elif itens and corrida and not corrida.startswith(_RUIDO_TABELA):
            itens[-1]["mensagem"] += " " + corrida
    return itens


def extrair_tabelas_nfe(texto: str) -> list[dict[str, Any]]:
    """4.4.2 (rejeições), 4.4.1 (resultados do processamento) e 4.4.3 (denegação), nessa ordem de prioridade."""
    return [
        *_tabela_nfe(texto, "4.4.2. Tabela de Códigos de Rejeição", "4.4.3. ", "rejeicao"),
        *_tabela_nfe(texto, "4.4.1. Tabela de Códigos de Resultado", "4.4.2. ", "resultado"),
        *_tabela_nfe(texto, "4.4.3. Tabela de Códigos de Denegação", "OBS.:", "denegacao"),
    ]


def _valor_da_celula(celula: etree._Element, textos: list[str]) -> str | None:
    """Texto da célula: compartilhado (`s`), inline (`inlineStr`) ou número/texto de fórmula; outro tipo falha."""
    tipo = celula.get("t")
    inline = celula.find("m:is", _NS_XLSX)
    if tipo == "inlineStr" and inline is not None:
        return "".join(inline.itertext())
    valor = celula.find("m:v", _NS_XLSX)
    if valor is None and tipo != "inlineStr":
        return None
    if tipo == "s":
        return textos[int(valor.text)]
    if tipo in (None, "n", "str"):
        return valor.text
    raise ValueError(f"célula {celula.get('r')} com tipo {tipo!r} que o extrator não trata")


def extrair_planilha_nfse(arquivo: Path) -> list[dict[str, Any]]:
    """Linhas com código `E####` das abas de regras de negócio do Anexo I da NFS-e."""
    with zipfile.ZipFile(arquivo) as pacote:
        textos = [
            "".join(si.itertext())
            for si in etree.fromstring(pacote.read("xl/sharedStrings.xml"), PARSER_SEGURO).findall(
                "m:si", _NS_XLSX
            )
        ]
        alvos = {
            r.get("Id"): r.get("Target")
            for r in etree.fromstring(pacote.read("xl/_rels/workbook.xml.rels"), PARSER_SEGURO)
        }
        itens: list[dict[str, Any]] = []
        for aba in etree.fromstring(pacote.read("xl/workbook.xml"), PARSER_SEGURO).find(
            "m:sheets", _NS_XLSX
        ):
            if aba.get("name") not in _ABAS_NFSE:
                continue
            coluna_codigo, coluna_mensagem, coluna_regra = _ABAS_NFSE[aba.get("name")]
            planilha = etree.fromstring(
                pacote.read("xl/" + alvos[aba.get(_NS_REL)].removeprefix("/xl/")), PARSER_SEGURO
            )
            for linha in planilha.iter(f"{{{_NS_XLSX['m']}}}row"):
                celulas = {}
                for celula in linha.findall("m:c", _NS_XLSX):
                    valor = _valor_da_celula(celula, textos)
                    if valor is not None:
                        celulas[re.match("[A-Z]+", celula.get("r"))[0]] = valor
                codigo = celulas.get(coluna_codigo, "").strip()
                if _CODIGO_NFSE.match(codigo):
                    itens.append(
                        {
                            "codigo": codigo,
                            "tipo": "rejeicao",
                            "mensagem": celulas.get(coluna_mensagem, ""),
                            "regra": f"{aba.get('name')} #{celulas.get('A', '?')}",
                            "condicao": re.sub(r"\s+", " ", celulas.get(coluna_regra, "")).strip(),
                        }
                    )
    return itens


def _depois_da_quebra(linhas: list[str], inicio: int) -> int | None:
    """Índice da primeira linha de conteúdo da página seguinte, se `inicio` estiver no fim de uma página."""
    k = inicio
    while k < len(linhas) and (not linhas[k].strip() or _CABECALHO.match(linhas[k])):
        k += 1
    if k >= len(linhas) or _QUEBRA not in linhas[k]:
        return None
    k += 1
    while k < len(linhas) and (not linhas[k].strip() or _CABECALHO.match(linhas[k])):
        k += 1
    return k


def extrair_regras(texto: str) -> list[dict[str, Any]]:
    """Linhas de regra com `Rejeição:`; a mensagem e a condição continuam nas linhas seguintes da mesma célula."""
    linhas = texto.split("\n")
    itens: list[dict[str, Any]] = []
    i = 0
    while i < len(linhas):
        casou = _LINHA_REGRA.match(linhas[i])
        if not casou or "Rejeição:" not in linhas[i]:
            i += 1
            continue
        coluna = linhas[i].index("Rejeição:")
        mensagem, condicao = casou["msg"].strip(), casou["desc"].strip()
        aberta = True
        j = i + 1
        while j < len(linhas):
            atual = linhas[j]
            if not atual.strip():
                proxima = _depois_da_quebra(linhas, j)
                if proxima is None:
                    break
                j = proxima
                continue
            if _LINHA_REGRA.match(atual) or _REGRA_NOVA.match(atual) or _QUEBRA in atual:
                break
            trechos = [(m.start(), m.group()) for m in re.finditer(r"\S+(?: \S+)*", atual)]
            esquerda = " ".join(t for p, t in trechos if p < coluna - 6)
            direita = " ".join(t for p, t in trechos if p >= coluna - 6)
            if direita and aberta and not direita.startswith("["):
                mensagem += " " + direita
            elif direita:
                aberta = False
            condicao += " " + esquerda if esquerda else ""
            j += 1
        itens.append(
            {
                "codigo": casou["cod"],
                "tipo": "rejeicao",
                "mensagem": mensagem,
                "regra": casou["id"],
                "condicao": re.sub(r"\s+", " ", condicao).strip(),
            }
        )
        i = max(j, i + 1)
    return itens


#: Código e efeito numa linha de regra de nota técnica: "Obrig. 1083 Rej.", "524. Rej.", "526 Rej;" e, no Anexo I do CT-e,
#: "Rej. 891 Obrig." depois de um ano da condição ("Ano < 2017"), também com vírgula ("Rej. 892 Obrig,").
_CODIGO_NOTA = re.compile(
    r"(?<![0-9])(?<!< )(?P<cod>[0-9]{3,4})[.,;]?\s+Rej\b[.,;]?|Rej\.\s+(?P<trocado>[0-9]{3})\s+Obrig[.,]"
)
_APLICACAO_NOTA = re.compile(r"\s{2,}(?:Obrig|Facult?|Futura)\b[.,]?\s*$")
_REGRA_NOTA = re.compile(r"^\s*(?P<id>[A-Z]{1,3}[0-9]{1,4}[a-z]?)(?=\s{2,}\S)")
#: A mensagem centrada na célula começa até tantas linhas antes ou depois da linha do código.
_ALCANCE_MENSAGEM = 3
#: Espaços que separam as colunas; menos que isso é o espaçamento de um parágrafo justificado.
_VAO_DA_COLUNA = 5
#: Identificador (`G040a`) ou número de ordem (`01`) da regra, que não faz parte da condição.
_ITEM_NOTA = re.compile(r"^(?:[A-Z]{1,3}[0-9]{1,4}[a-z]?|[0-9]{1,3})\s+")


def _colunas_da_nota(linha: str, corte: int) -> tuple[str, str] | None:
    """Texto à esquerda e à direita de `corte`, a posição do código da regra; `None` no fim da célula.

    A célula acaba na linha vazia e no parágrafo que segue a tabela sem linha vazia: nele não há o vão entre as colunas.
    """
    trechos = [
        (m.start(), m.end(), m.group())
        for m in re.finditer(r"\S+(?: \S+)*", linha)
        if m.group() != "."
    ]
    antes = [t for t in trechos if t[0] < corte]
    depois = [t for t in trechos if t[0] >= corte]
    if not trechos or (antes and depois and depois[0][0] - antes[-1][1] < _VAO_DA_COLUNA):
        return None
    return " ".join(t[2] for t in antes), " ".join(t[2] for t in depois)


def extrair_regras_da_nota(texto: str, nota: str) -> list[dict[str, Any]]:
    """Regras de uma nota técnica, com `nota` (nome e página do PDF) em cada uma.

    As notas não têm o leiaute regular do Anexo I: código de 3 ou 4 dígitos, pontuação trocada, `Rejeição:` ausente e
    mensagem centrada na célula, que começa antes ou depois da linha do código. A mensagem é a coluna da direita, da
    linha em que começa até o fim da célula, o complemento `[...]`, o próximo código ou a próxima `Rejeição`.
    """
    itens: list[dict[str, Any]] = []
    for pagina, conteudo in enumerate(texto.split(_QUEBRA), start=1):
        linhas = conteudo.split("\n")
        codigos = {i: m for i, linha in enumerate(linhas) if (m := _CODIGO_NOTA.search(linha))}
        for i, casou in codigos.items():
            codigo = casou["cod"] or casou["trocado"]
            corte = casou.start() + 1
            colunas = [_colunas_da_nota(linha, corte) for linha in linhas]
            colunas[i] = (
                _APLICACAO_NOTA.sub("", linhas[i][: casou.start()]),
                linhas[i][casou.end() :].strip(),
            )
            inicio = i
            if not linhas[i][casou.end() :].strip().startswith("Rejei"):
                candidatos = [
                    j
                    for j in range(max(0, i - _ALCANCE_MENSAGEM), i + _ALCANCE_MENSAGEM)
                    if j not in codigos and (celula := colunas[j]) and celula[1].startswith("Rejei")
                ]
                inicio = min(candidatos, key=lambda j: abs(j - i), default=i)
            mensagem: list[str] = []
            for j, celula in enumerate(colunas[inicio:], start=inicio):
                if celula is None or (j in codigos and j != i):
                    break
                if j > inicio and celula[1].startswith(("Rejei", "[")):
                    break
                mensagem.append(celula[1])
            regra, topo = _REGRA_NOTA.match(linhas[i]), i
            if regra is None and not _ITEM_NOTA.match(linhas[i].strip()):
                # Código no meio ou no fim da célula: o identificador e o começo da condição estão acima.
                for j in range(i - 1, -1, -1):
                    if colunas[j] is None or j in codigos:
                        break
                    if regra := _REGRA_NOTA.match(linhas[j]):
                        topo = j
                        break
            condicao: list[str] = []
            for j, celula in enumerate(colunas[topo:], start=topo):
                if celula is None or (j > i and (j in codigos or _REGRA_NOTA.match(linhas[j]))):
                    break
                condicao.append(celula[0])
            itens.append(
                {
                    "codigo": codigo,
                    "tipo": "rejeicao",
                    "mensagem": _REJEICAO.sub("", _limpar(" ".join(mensagem)), count=1),
                    "regra": regra["id"] if regra else None,
                    "condicao": _ITEM_NOTA.sub("", _limpar(" ".join(condicao)), count=1),
                    "nota": f"{nota}, p. {pagina}",
                }
            )
    return itens


#: Código definido no texto corrido, fora de tabela: o erro "678 (traço) Rejeição: Consumo Indevido", entre aspas curvas.
_CODIGO_NO_TEXTO = re.compile(r"“(?P<cod>[0-9]{3})\s*[\u2013-]\s*Rejeição:\s*(?P<msg>[^”]+)”")


def extrair_geral(
    caminho: str, nota: str, paginas: tuple[int, int], consumo: int
) -> list[dict[str, Any]]:
    """Regras gerais da recepção (§4.1) da Visão Geral, nas `paginas` do PDF, e o consumo indevido (§8), em `consumo`."""
    primeira, ultima = paginas
    texto = _texto(RAIZ / caminho, layout=True).split(_QUEBRA)
    # As outras páginas ficam vazias, para o número da página continuar o do PDF.
    recepcao = _QUEBRA.join(
        t if primeira <= n <= ultima else "" for n, t in enumerate(texto, start=1)
    )
    return [
        *extrair_regras_da_nota(recepcao, nota),
        *(
            {
                "codigo": casou["cod"],
                "tipo": "rejeicao",
                "mensagem": casou["msg"].strip(),
                "regra": None,
                "condicao": None,
                "nota": f"{nota}, p. {consumo}",
            }
            for casou in _CODIGO_NO_TEXTO.finditer(re.sub(r"\s+", " ", texto[consumo - 1]))
        ),
    ]


_INICIO_BPE = "Tabela de códigos de erros e descrições das mensagens de erro específicas do BP-e"
_FIM_BPE = re.compile(r"^8\.3\s")
_CODIGO_BPE = re.compile(r"^[0-9]{3}$")
_CABECALHO_BPE = ("Projeto", "Bilhete de Passagem Eletr", "MOC 1.00b", "Página")
#: Distância máxima, em pontos, entre o `y` do código e o da mensagem da mesma linha da tabela.
_MESMA_LINHA = 2.0


def _linhas_posicionadas(pagina: Any) -> list[list[tuple[float, str]]]:
    """Trechos de texto da página agrupados por linha (`y`), de cima para baixo e da esquerda para a direita."""
    trechos: list[tuple[float, float, str]] = []

    def visitar(texto: str, cm: list[float], tm: list[float], _fd: Any, _fs: Any) -> None:
        if texto.strip():
            trechos.append((tm[5] * cm[3] + cm[5], tm[4] * cm[0] + cm[4], texto))

    pagina.extract_text(visitor_text=visitar)
    linhas: dict[float, list[tuple[float, str]]] = {}
    for y, x, texto in trechos:
        chave = next((k for k in linhas if abs(k - y) < _MESMA_LINHA), y)
        linhas.setdefault(chave, []).append((x, texto))
    return [sorted(linhas[y]) for y in sorted(linhas, reverse=True)]


def extrair_tabela_bpe(arquivo: Path) -> list[dict[str, Any]]:
    """§8.2 do MOC BP-e: `RESULTADO DO PROCESSAMENTO` (tipo resultado) e `MOTIVOS DE NÃO ATENDIMENTO` (rejeição).

    A continuação da mensagem é a linha seguinte só com a segunda coluna; a que começa com `[` é o modelo do
    complemento (`[nProt:...]`) e não entra, como nas regras do CT-e e do MDF-e.
    """
    itens: list[dict[str, Any]] = []
    dentro, tipo, aberta = False, "resultado", False
    for pagina in PdfReader(str(arquivo)).pages:
        for linha in _linhas_posicionadas(pagina):
            texto = "".join(t for _, t in linha).strip()
            if not dentro:
                dentro = texto.startswith(_INICIO_BPE)
                continue
            if _FIM_BPE.match(texto):
                return itens
            if texto.startswith(_CABECALHO_BPE):
                continue
            if "MOTIVOS DE NÃO ATENDIMENTO" in texto:
                tipo = "rejeicao"
                continue
            primeiro = linha[0][1].strip()
            if _CODIGO_BPE.match(primeiro) and len(linha) > 1:
                mensagem = "".join(t for _, t in linha[1:])
                itens.append(
                    {
                        "codigo": primeiro,
                        "tipo": tipo,
                        "mensagem": _REJEICAO.sub("", mensagem.strip(), count=1),
                        "regra": None,
                        "condicao": None,
                    }
                )
                aberta = True
            elif itens and not texto.startswith("CÓDIGO"):
                if texto.startswith("["):
                    aberta = False
                elif aberta:
                    itens[-1]["mensagem"] += " " + texto
    raise ValueError("§8.3 não encontrado depois da tabela de mensagens de erro do BP-e")


def contar_tabela_bpe(arquivo: Path) -> int:
    """Conferência independente: linhas `NNN  texto` do §8.2 no layout do `pypdf` (sem as posições)."""
    texto = _texto(arquivo, layout=True)
    inicio = texto.index(_INICIO_BPE)
    fim = texto.index("8.3  Tratamento de caracteres", inicio)
    return len(re.findall(r"(?m)^\s+[0-9]{3}\s{2,}\S", texto[inicio:fim]))


def _reunir(itens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Um registro por código **de uma fonte**: a primeira ocorrência dá a `mensagem`; `regra` e `condicao` vêm da
    primeira que traz regra (a primeira pura pode não ter, e então o campo primário ficaria vazio com `regras` cheia).

    As outras mensagens ficam em `variantes` e toda regra (identificador e condição) que aponta o código fica em
    `regras`, sem repetir o par. Item de nota técnica (com `nota`) só entra no código que o Anexo I não traz; a nota e a
    página vão para `notas` nos dois casos.
    """
    por_codigo: dict[str, dict[str, Any]] = {}
    do_anexo = {item["codigo"] for item in itens if "nota" not in item}
    notas: dict[str, list[str]] = {}
    for item in itens:
        if "nota" in item:
            citadas = notas.setdefault(item["codigo"], [])
            if item["nota"] not in citadas:
                citadas.append(item["nota"])
            if item["codigo"] in do_anexo:
                continue
        mensagem = _limpar(item["mensagem"])
        atual = por_codigo.setdefault(
            item["codigo"],
            {
                "codigo": item["codigo"],
                "tipo": item["tipo"],
                "mensagem": mensagem,
                "regra": item["regra"],
                "condicao": item["condicao"],
                "regras": [],
                "variantes": [],
            },
        )
        if mensagem != atual["mensagem"] and mensagem not in atual["variantes"]:
            atual["variantes"].append(mensagem)
        if "nota" in item and atual["regra"] is None and mensagem != atual["mensagem"]:
            # A mensagem primária veio de regra sem identificador: a causa dela não é a desta outra.
            continue
        regra = {"regra": item["regra"], "condicao": item["condicao"]}
        if item["regra"] is not None and regra not in atual["regras"]:
            atual["regras"].append(regra)
        if atual["regra"] is None and item["regra"] is not None:
            atual["regra"], atual["condicao"] = item["regra"], item["condicao"]
    return [
        {**por_codigo[codigo], **({"notas": notas[codigo]} if codigo in notas else {})}
        for codigo in sorted(por_codigo)
    ]


def montar() -> dict[str, Any]:
    fontes: list[dict[str, Any]] = []
    rejeicoes: list[dict[str, Any]] = []
    for fonte in FONTES:
        arquivo = RAIZ / fonte["arquivo"]
        if fonte["id"] == "nfe":
            itens = extrair_tabelas_nfe(_texto(arquivo, layout=False))
        elif fonte["id"] == "nfse":
            itens = extrair_planilha_nfse(arquivo)
        elif fonte["id"] == "bpe":
            itens = extrair_tabela_bpe(arquivo)
            if len(itens) != contar_tabela_bpe(arquivo):
                raise ValueError("a tabela do §8.2 do BP-e não confere com a contagem do layout")
        else:
            itens = extrair_regras(_texto(arquivo, layout=True))
        complementos = [RAIZ / caminho for caminho in fonte.get("complementos", ())]
        for complemento in complementos:
            itens += extrair_regras(_texto(complemento, layout=True))
        if "notas" in fonte:
            # As linhas do Anexo I que fogem do leiaute regular, com a leitura tolerante das notas.
            lidos = {item["codigo"] for item in itens}
            itens += [
                {chave: valor for chave, valor in item.items() if chave != "nota"}
                for item in extrair_regras_da_nota(_texto(arquivo, layout=True), "Anexo I")
                if item["codigo"] not in lidos
            ]
        for nota, caminho in fonte.get("notas", ()):
            itens += extrair_regras_da_nota(_texto(RAIZ / caminho, layout=True), nota)
        if "geral" in fonte:
            nota, caminho, *trechos = fonte["geral"]
            lidos = {item["codigo"] for item in itens}
            itens += [i for i in extrair_geral(caminho, nota, *trechos) if i["codigo"] not in lidos]
        registro = {**fonte, "sha256": sha256(arquivo)}
        if "geral" in fonte:
            registro["geral"] = {"nota": nota, "arquivo": caminho, "sha256": sha256(RAIZ / caminho)}
        if "notas" in fonte:
            registro["notas"] = [
                {"nota": nota, "arquivo": caminho, "sha256": sha256(RAIZ / caminho)}
                for nota, caminho in fonte["notas"]
            ]
        if complementos:
            registro["complementos"] = [
                {"arquivo": caminho.relative_to(RAIZ).as_posix(), "sha256": sha256(caminho)}
                for caminho in complementos
            ]
        fontes.append(registro)
        rejeicoes.extend({"fonte": fonte["id"], **item} for item in _reunir(itens))
    return {
        "gerado_por": "scripts/extrair_rejeicoes.py",
        "aviso": (
            "Códigos e mensagens literais dos Anexos I oficiais e das notas técnicas que os alteram. O motor não acrescenta código: o que não "
            "está nas fontes abaixo não consta. A orientação (ação e se repetir adianta) é do motor e vem "
            "de app.rejeicoes, não deste arquivo."
        ),
        "fontes": fontes,
        "rejeicoes": rejeicoes,
    }


def principal(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--check", action="store_true", help="falha se data/rejeicoes.json divergir"
    )
    args = parser.parse_args(argv)
    conteudo = json.dumps(montar(), ensure_ascii=False, indent=2) + "\n"
    if args.check:
        if not SAIDA.is_file() or SAIDA.read_text(encoding="utf-8") != conteudo:
            print(
                "data/rejeicoes.json defasado: rode python -m scripts.extrair_rejeicoes",
                file=sys.stderr,
            )
            return 1
        return 0
    SAIDA.write_text(conteudo, encoding="utf-8", newline="\n")
    print(f"{SAIDA.name} gravado")
    return 0


if __name__ == "__main__":
    raise SystemExit(principal(sys.argv[1:]))
