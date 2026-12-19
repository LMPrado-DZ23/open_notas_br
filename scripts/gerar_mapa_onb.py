"""Mapa ONB -> teste, gerado dos próprios testes, e a lista do que ainda não foi atendido.

A Emenda 01 exige "teste que cita o id": cada requisito ONB-NNN atendido precisa de pelo menos um teste cujo código
(nome, docstring, comentário ou corpo) cite o id. Este gerador varre `tests/test_*.py`, acha em que testes cada id
aparece e escreve `docs/ONB-TESTES.md`. O `--check` reprova quando:

- um id **atendido** fica sem teste que o cite (o teste foi apagado ou a citação saiu);
- um teste cita id que não existe no registro (erro de digitação vira requisito fantasma);
- a página versionada diverge do que foi gerado.

O registro `ESTADOS` abaixo é a conferência dos ONB contra o código (auditoria de aceites de 2026-12-15 do
coordenador, `auditoria-aceites-2026-12-15.md`, seção ONB-NNN), sobre a lista de requisitos do DZ23
(`open-notas-br-requisitos-dz23.md`, 81 ids, sha256 `a72076f6cb340349...`). Mudou o código, muda o estado aqui, no
mesmo commit; a página e o gate seguem sozinhos.

Uso:

    python -m scripts.gerar_mapa_onb            # grava docs/ONB-TESTES.md
    python -m scripts.gerar_mapa_onb --check    # compara e confere, sem gravar
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from collections import defaultdict
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
DESTINO = RAIZ / "docs" / "ONB-TESTES.md"
ID = re.compile(r"\bONB-(\d{3})\b")

ATENDIDO = "atendido"
PARCIAL = "parcial"
FALTA = "falta"
EXTERNO = "externo"
EM_CONSTRUCAO = "em_construcao"

#: id -> (estado, o que falta ou observação). Só `atendido` exige teste; os outros entram na lista de pendências.
ESTADOS: dict[str, tuple[str, str]] = {
    "001": (
        PARCIAL,
        "`docs/integrations/dz23.md` e `docs/ENTREGA-DZ23.md` continuam escritos à mão, sem gate",
    ),
    "002": (ATENDIDO, ""),
    "003": (
        PARCIAL,
        "`/v2/capacidades` sem `uf`, `municipio` e `data`; NFS-e, CT-e e MDF-e respondem 501",
    ),
    "010": (ATENDIDO, "NF-e e NFC-e"),
    "011": (ATENDIDO, "NF-e e NFC-e"),
    "012": (ATENDIDO, "NF-e e NFC-e"),
    "013": (ATENDIDO, "NF-e e NFC-e"),
    "014": (FALTA, "é da NFS-e, que não tem motor no `/v2`"),
    "015": (ATENDIDO, "NF-e e NFC-e"),
    "020": (ATENDIDO, "NF-e e NFC-e"),
    "021": (ATENDIDO, "NF-e e NFC-e"),
    "022": (ATENDIDO, "NF-e e NFC-e"),
    "023": (ATENDIDO, "NF-e e NFC-e"),
    "030": (PARCIAL, "`em_contingencia`, `cancelamento_pendente` e `encerrado` nunca são gravados"),
    "031": (ATENDIDO, "modelos 55 e 65"),
    "032": (ATENDIDO, "modelos 55 e 65"),
    "033": (ATENDIDO, "modelos 55 e 65"),
    "040": (PARCIAL, "sem estado `processando` no evento"),
    "041": (PARCIAL, "faltam os eventos dos outros modelos"),
    "042": (PARCIAL, "inutilização no `/v2` sem a data da NT 2023.002"),
    "043": (FALTA, "contingência só no `/v1`; `contingencia_transmitida: False` fixo no `/v2`"),
    "050": (PARCIAL, "estados de contingência e `encerrado` não existem"),
    "051": (PARCIAL, "estados de contingência e `encerrado` não existem"),
    "052": (PARCIAL, "estados de contingência e `encerrado` não existem"),
    "060": (PARCIAL, "faltam os avisos `contingencia.entrou` e `contingencia.saiu`"),
    "070": (PARCIAL, "produção no `/v2` responde 409 `CAPACIDADE_INDISPONIVEL`"),
    "071": (ATENDIDO, ""),
    "072": (ATENDIDO, ""),
    "073": (PARCIAL, "o CSC nunca é usado; não há RNTRC no cofre"),
    "074": (ATENDIDO, ""),
    "080": (
        PARCIAL,
        "faltam `LEIAUTE_INDISPONIVEL_NA_DATA`, `CSC_AUSENTE`, `RNTRC_AUSENTE`, `MUNICIPIO_SEM_DRIVER`",
    ),
    "090": (PARCIAL, "não há `?data=`"),
    "091": (PARCIAL, "o pacote declarado é `PL_010h`"),
    "100": (PARCIAL, "goldens do conteúdo pronto; falta remessa"),
    "101": (PARCIAL, "goldens do conteúdo pronto; falta remessa"),
    "102": (PARCIAL, "goldens do conteúdo pronto; falta remessa"),
    "103": (PARCIAL, "goldens do conteúdo pronto; falta remessa"),
    "104": (PARCIAL, "EPEC e SVC pelo `/v2` faltam"),
    "105": (FALTA, "CNPJ alfanumérico em emitente, destinatário, chave, DV e certificado"),
    "106": (EXTERNO, "D2"),
    "110": (PARCIAL, ""),
    "111": (ATENDIDO, ""),
    "112": (FALTA, "contingência da NFC-e pelo `/v2`"),
    "113": (FALTA, "emitente CPF"),
    "114": (FALTA, "data da NT na Capability API"),
    **{f"{n}": (FALTA, "sem motor no `/v2`") for n in range(120, 127)},
    **{f"{n}": (FALTA, "") for n in range(130, 134)},
    "140": (PARCIAL, "só no `/v1`, com ICMS fixo no gerador do CT-e"),
    "141": (PARCIAL, "só no `/v1`"),
    "142": (FALTA, "comprovante de entrega 110180/181 e multimodal 110160"),
    "143": (PARCIAL, "só no `/v1`"),
    "144": (FALTA, ""),
    "150": (PARCIAL, "só no `/v1`"),
    "151": (FALTA, "GTV 110170"),
    "160": (FALTA, "CT-e Simplificado"),
    "170": (PARCIAL, "só no `/v1`"),
    "171": (PARCIAL, "falta o 110116"),
    "172": (PARCIAL, "só no `/v1`"),
    "173": (PARCIAL, "falta o MDF-e com CT-e Simplificado"),
    "174": (PARCIAL, "só no `/v1`"),
    "180": (EM_CONSTRUCAO, "DC-e"),
    "181": (EM_CONSTRUCAO, "DC-e"),
    "190": (PARCIAL, "NFCom não integrada"),
    "191": (PARCIAL, "eventos do Fisco 2401xx"),
    "200": (EM_CONSTRUCAO, "NFAg"),
    "201": (EM_CONSTRUCAO, "NFGás"),
    "210": (ATENDIDO, ""),
    "220": (ATENDIDO, "sem a NFS-e tomada"),
    "221": (ATENDIDO, ""),
    "222": (ATENDIDO, ""),
    "223": (PARCIAL, "sem a NFS-e tomada pelo ADN"),
    "224": (ATENDIDO, ""),
}


def _visitar(
    no: ast.AST,
    prefixo: str,
    linhas: list[str],
    mapa: dict[str, set[str]],
    cobertas: set[int],
) -> None:
    """Testes dentro de `no` (classes aninhadas incluídas): cada id citado nas linhas do teste vai para ele."""
    for filho in ast.iter_child_nodes(no):
        if isinstance(filho, ast.ClassDef):
            _visitar(filho, f"{prefixo}::{filho.name}", linhas, mapa, cobertas)
        elif isinstance(filho, ast.FunctionDef | ast.AsyncFunctionDef) and filho.name.startswith(
            "test"
        ):
            inicio = min([filho.lineno, *(d.lineno for d in filho.decorator_list)])
            trecho = range(inicio - 1, filho.end_lineno or filho.lineno)
            cobertas.update(trecho)
            for numero in ID.findall("\n".join(linhas[i] for i in trecho)):
                mapa[numero].add(f"{prefixo}::{filho.name}")


def citacoes(pasta: Path | None = None) -> dict[str, list[str]]:
    """id -> testes que o citam (`arquivo::Classe::funcao`); citação fora de função conta para o módulo."""
    pasta = pasta or RAIZ / "tests"
    mapa: dict[str, set[str]] = defaultdict(set)
    for arquivo in sorted(pasta.glob("test_*.py")):
        texto = arquivo.read_text(encoding="utf-8")
        linhas = texto.splitlines()
        relativo = arquivo.relative_to(RAIZ).as_posix()
        cobertas: set[int] = set()
        _visitar(ast.parse(texto), relativo, linhas, mapa, cobertas)
        for i, linha in enumerate(linhas):
            if i not in cobertas:
                for numero in ID.findall(linha):
                    mapa[numero].add(relativo)
    return {numero: sorted(testes) for numero, testes in mapa.items()}


def problemas(mapa: dict[str, list[str]]) -> list[str]:
    lista = [
        f"ONB-{numero} está atendido e nenhum teste o cita"
        for numero, (estado, _) in sorted(ESTADOS.items())
        if estado == ATENDIDO and not mapa.get(numero)
    ]
    lista += [
        f"ONB-{numero} citado em {testes[0]} não existe no registro"
        for numero, testes in sorted(mapa.items())
        if numero not in ESTADOS
    ]
    return lista


def gerar(mapa: dict[str, list[str]]) -> str:
    contagem = {
        e: sum(1 for v, _ in ESTADOS.values() if v == e)
        for e in (ATENDIDO, PARCIAL, FALTA, EXTERNO, EM_CONSTRUCAO)
    }
    linhas = [
        "# Requisitos ONB do DZ23 e os testes que os citam",
        "",
        "> Gerado por `python -m scripts.gerar_mapa_onb`. Não editar à mão: o `--check` reprova id atendido sem teste,",
        "> citação de id inexistente e esta página desatualizada.",
        "",
        f"{len(ESTADOS)} requisitos: {contagem[ATENDIDO]} atendidos, {contagem[PARCIAL]} parciais, "
        f"{contagem[FALTA]} faltando, {contagem[EM_CONSTRUCAO]} em construção e {contagem[EXTERNO]} externos.",
        f"{sum(1 for n in ESTADOS if mapa.get(n))} ids citados por algum teste.",
        "",
        "## Mapa",
        "",
        "| ONB | Estado | Testes que citam | Observação ou o que falta |",
        "|---|---|---|---|",
    ]
    for numero, (estado, nota) in sorted(ESTADOS.items()):
        testes = "<br>".join(f"`{t}`" for t in mapa.get(numero, [])) or "—"
        linhas.append(f"| ONB-{numero} | {estado} | {testes} | {nota or '—'} |")
    linhas += ["", "## Não atendidos", ""]
    for numero, (estado, nota) in sorted(ESTADOS.items()):
        if estado != ATENDIDO:
            linhas.append(f"- ONB-{numero} ({estado}){': ' + nota if nota else ''}")
    return "\n".join(linhas) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    mapa = citacoes()
    erros = problemas(mapa)
    for erro in erros:
        print(erro)
    conteudo = gerar(mapa)
    if args.check:
        atual = DESTINO.read_text(encoding="utf-8") if DESTINO.exists() else ""
        if atual != conteudo:
            print("docs/ONB-TESTES.md desatualizado: rode `python -m scripts.gerar_mapa_onb`")
            return 1
        if not erros:
            print(f"mapa ONB em dia ({len(ESTADOS)} requisitos)")
        return 1 if erros else 0
    DESTINO.write_text(conteudo, encoding="utf-8", newline="\n")
    print(f"gravado {DESTINO.relative_to(RAIZ)}")
    return 1 if erros else 0


if __name__ == "__main__":
    sys.exit(main())
