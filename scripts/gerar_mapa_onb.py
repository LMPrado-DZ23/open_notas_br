"""Mapa ONB -> teste, gerado dos próprios testes, e a lista do que ainda não foi atendido.

A Emenda 01 exige "teste que cita o id": cada requisito ONB-NNN atendido precisa de pelo menos um teste de verdade
que o cite no código: função `test*` coletável pelo pytest, não pulada (`skip`, `skipif`, `xfail`) e com corpo, cujo
nome (`test_onb_031_...`) ou literal de texto traga o id. Menção em comentário, em docstring, no cabeçalho do módulo
ou em auxiliar que não é teste não conta. Este gerador varre `tests/test_*.py`, acha em que testes cada id aparece e
escreve `docs/ONB-TESTES.md`. O `--check` reprova quando:

- um id **atendido** fica sem teste que o cite (o teste foi apagado, pulado ou a citação saiu);
- um teste menciona, em qualquer lugar, id que não existe no registro (erro de digitação vira requisito fantasma);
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
NOME = re.compile(r"(?i)(?<![a-z0-9])onb_(\d{3})(?![0-9])")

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
        ATENDIDO,
        "a NFS-e não tem serviço de status na fonte (409), e a municipal não tem leiaute oficial de impressão (409)",
    ),
    "010": (ATENDIDO, "NF-e, NFC-e, CT-e, CT-e OS, CT-e Simplificado, MDF-e e NFS-e nacional"),
    "011": (ATENDIDO, "NF-e, NFC-e, CT-e, CT-e OS, CT-e Simplificado, MDF-e e NFS-e nacional"),
    "012": (ATENDIDO, "NF-e, NFC-e, CT-e, CT-e OS, CT-e Simplificado, MDF-e e NFS-e nacional"),
    "013": (
        ATENDIDO,
        "NF-e e NFC-e; o XSD é o do dia da transmissão, e não o do `dhEmi` (DECISOES, 2026-12-23)",
    ),
    "014": (ATENDIDO, "NFS-e nacional"),
    "015": (ATENDIDO, "NF-e e NFC-e"),
    "020": (ATENDIDO, "NF-e e NFC-e"),
    "021": (ATENDIDO, "NF-e e NFC-e"),
    "022": (ATENDIDO, "NF-e e NFC-e"),
    "023": (ATENDIDO, "NF-e e NFC-e"),
    "030": (PARCIAL, "`cancelamento_pendente` só no transporte"),
    "031": (ATENDIDO, "modelos 55 e 65"),
    "032": (ATENDIDO, "modelos 55 e 65"),
    "033": (ATENDIDO, "modelos 55 e 65"),
    "040": (PARCIAL, "sem estado `processando` no evento"),
    "041": (PARCIAL, "faltam os eventos dos outros modelos"),
    "042": (PARCIAL, "inutilização no `/v2` sem a data da NT 2023.002"),
    "043": (
        ATENDIDO,
        "EPEC 110113 do CT-e fora: eliminado pela NT CT-e 2026.004 v1.02 §6; quem pede a contingência é o cliente; a do "
        "BP-e e da NF3e, fora da tabela do requisito, segue só no `/v1`",
    ),
    "050": (PARCIAL, "o BP-e TA serve `/protocolo` e `/xml-assinado` em vez de `/xml`"),
    "051": (
        PARCIAL,
        "sem prova, o PDF sai como prévia marcada em vez de 409; `etiqueta` não é nome aceito",
    ),
    "052": (PARCIAL, "estados de contingência e `encerrado` não existem"),
    "060": (PARCIAL, "`servico.degradado` só nasce na emissão de NF-e e NFC-e"),
    "070": (PARCIAL, "produção no `/v2` responde 409 `CAPACIDADE_INDISPONIVEL`"),
    "071": (ATENDIDO, ""),
    "072": (
        PARCIAL,
        "o tenant tem um A1 ativo e a emissão o confere pelo CNPJ-base (422 antes de transmitir); escolher entre vários A1 pelo CNPJ-base não existe",
    ),
    "073": (
        ATENDIDO,
        "CSC, credencial municipal, RNTRC, TAF e registro estadual; a validade do registro é a que o dono informa",
    ),
    "074": (ATENDIDO, ""),
    "080": (
        ATENDIDO,
        "MUNICIPIO_SEM_DRIVER, LEIAUTE_INDISPONIVEL_NA_DATA e RNTRC_AUSENTE no catálogo; os outros códigos já estavam",
    ),
    "090": (
        PARCIAL,
        "só NF-e e NFC-e recusam a transmissão em dia sem leiaute instalado; início sem data em `sources/`: MDF-e 1.04, NFS-e 1.01, "
        "DC-e em produção e os pacotes de 2026 do SVRS em homologação (`app/contrato_v2/vigencia.py`)",
    ),
    "091": (ATENDIDO, ""),
    "100": (PARCIAL, "goldens do conteúdo pronto; falta remessa"),
    "101": (PARCIAL, "goldens do conteúdo pronto; falta remessa"),
    "102": (
        ATENDIDO,
        "NF-e e NFC-e; o evento 110300 e o cancelamento dele (110001) contra a SVRS falsa",
    ),
    "103": (
        ATENDIDO,
        "a falta de `gTribSN`, `cAtivSN` e `tpRegimeIBSCBS` não é recusada: a NT não tem rejeição para ela",
    ),
    "104": (ATENDIDO, "EPEC, SVC-AN, SVC-RS e FS-DA"),
    "105": (FALTA, "CNPJ alfanumérico em emitente, destinatário, chave, DV e certificado"),
    "106": (EXTERNO, "D2"),
    "110": (PARCIAL, ""),
    "111": (ATENDIDO, "NFC-e"),
    "112": (ATENDIDO, "off-line; o EPEC de SP espera a fonte do serviço"),
    "113": (FALTA, "emitente CPF"),
    "114": (FALTA, "data da NT na Capability API"),
    "120": (
        ATENDIDO,
        "sem o grupo `obra` e sem DPS emitida pelo tomador ou pelo intermediário (409 e 422)",
    ),
    "121": (FALTA, "sem motor no `/v2`"),
    "122": (ATENDIDO, ""),
    "123": (ATENDIDO, ""),
    "124": (
        PARCIAL,
        "a resposta diz a versão da DPS enviada; DV da chave 1.02 sem tabela publicada e endpoint 1.02 da Produção Restrita não publicado",
    ),
    "125": (FALTA, "sem motor no `/v2`"),
    "126": (FALTA, "sem motor no `/v2`"),
    "130": (
        EXTERNO,
        "`/v2/nfse-municipal` sobre o driver ABRASF 2.04; faltam manual, XSD e URL oficiais de cada prefeitura",
    ),
    "131": (
        EXTERNO,
        "a ordem é escolha do dono (D4) e pede a documentação oficial de cada prefeitura; a fila sai de "
        "`/v1/cadastro/nfse/municipios`",
    ),
    "132": (
        ATENDIDO,
        "o que o RPS ABRASF 2.04 não comporta é recusado pelo nome do campo; nenhum município real exercitado",
    ),
    "133": (ATENDIDO, ""),
    "140": (
        ATENDIDO,
        "corpo em tags com as unidades; idade das chaves (930 a 933) e 909; `tpCTe` 2 (anulação) não existe no XSD 4.00",
    ),
    "141": (ATENDIDO, "CT-e, CT-e OS e CT-e Simplificado"),
    "142": (
        ATENDIDO,
        "eventos do emitente, SVC e, do tomador, o desacordo em `/v2/recebidos`; o EPEC foi eliminado pela NT CT-e 2026.004 v1.02 §6",
    ),
    "143": (ATENDIDO, "CT-e, CT-e Simplificado e CT-e OS"),
    "144": (FALTA, ""),
    "150": (
        PARCIAL,
        "falta o `pgtoVinc` (ONB-144); a 909 no modelo 67 é interpretação, a conferir em homologação",
    ),
    "151": (
        ATENDIDO,
        "eventos do emitente e, do tomador, o desacordo em `/v2/recebidos`; o 110170 (GTV) foi revogado pela NT CT-e 2023.001 "
        "v1.03 §5 e é recusado",
    ),
    "160": (PARCIAL, "corpo em tags com várias entregas; falta o que a ONB-144 pede (`pgtoVinc`)"),
    "170": (
        ATENDIDO,
        "corpo em tags, unidade da carga no pedido e carregamento posterior",
    ),
    "171": (ATENDIDO, "o prazo de 24 h do cancelamento é conferido pelo autorizador (220)"),
    "172": (ATENDIDO, "a simulação responde sempre `nenhum`"),
    "173": (ATENDIDO, "que o CT-e parcial é do tipo Simplificado (524) só o autorizador confere"),
    "174": (ATENDIDO, ""),
    "180": (ATENDIDO, "DC-e"),
    "181": (ATENDIDO, "DC-e: papéis declarados pelo operador e respeitados na emissão"),
    "190": (ATENDIDO, "NFCom"),
    "191": (ATENDIDO, "NFCom"),
    "200": (EM_CONSTRUCAO, "NFGás"),
    "201": (ATENDIDO, "NFGás"),
    "210": (ATENDIDO, "só o GTV-e segue sem motor; NF3e, NFAg e BP-e já têm"),
    "220": (
        PARCIAL,
        "`modelo=nfse-nacional` responde 501 (depende da ONB-223, NFS-e tomada pelo ADN) e o item não traz `prazo_manifestacao`",
    ),
    "221": (ATENDIDO, "NF-e"),
    "222": (
        ATENDIDO,
        "NF-e; o limite é de 2 eventos de cada tipo (Ajuste SINIEF 07/05, 15-C, §2º), e não 2 no total como diz o requisito. "
        "Sem prova do evento em 573: pendência externa `MANIFESTACAO-573-SEM-PROVA`",
    ),
    "223": (
        PARCIAL,
        "CT-e, CT-e Simplificado e CT-e OS; a NFS-e tomada pelo ADN espera a D31 (corpo de `GET /contribuintes/DFe/{NSU}`)",
    ),
    "224": (ATENDIDO, "NF-e"),
}


PULA = frozenset({"skip", "skipif", "xfail"})


def _marca_que_pula(no: ast.AST) -> bool:
    """`@pytest.mark.skip`, `skipif` e `xfail` (com ou sem chamada): o teste não prova nada."""
    alvo = no.func if isinstance(no, ast.Call) else no
    return isinstance(alvo, ast.Attribute) and alvo.attr in PULA


def _pulado_no_modulo(arvore: ast.Module) -> bool:
    """`pytestmark` com skip/xfail, ou `pytest.skip(..., allow_module_level=True)` direto no módulo."""
    if _pula_ao_entrar(arvore.body):
        return True
    for no in arvore.body:
        if isinstance(no, ast.Assign) and any(
            isinstance(a, ast.Name) and a.id == "pytestmark" for a in no.targets
        ):
            valores = no.value.elts if isinstance(no.value, ast.List | ast.Tuple) else [no.value]
            if any(_marca_que_pula(v) for v in valores):
                return True
    return False


def _pula_ao_entrar(corpo: list[ast.stmt]) -> bool:
    """`pytest.skip(...)`/`pytest.xfail(...)` como instrução direta do corpo: o teste nunca chega a afirmar."""
    return any(
        isinstance(i, ast.Expr)
        and isinstance(i.value, ast.Call)
        and isinstance(i.value.func, ast.Attribute)
        and i.value.func.attr in {"skip", "xfail"}
        for i in corpo
    )


def _docstrings(no: ast.AST) -> set[int]:
    achados: set[int] = set()
    for filho in ast.walk(no):
        if isinstance(filho, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            primeiro = filho.body[0] if filho.body else None
            if (
                isinstance(primeiro, ast.Expr)
                and isinstance(primeiro.value, ast.Constant)
                and isinstance(primeiro.value.value, str)
            ):
                achados.add(id(primeiro.value))
    return achados


def _vazio(funcao: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Só docstring, `pass` e `...`: nada é exercitado."""
    return all(
        isinstance(i, ast.Pass) or (isinstance(i, ast.Expr) and isinstance(i.value, ast.Constant))
        for i in funcao.body
    )


def _ids_no_codigo(funcao: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Ids no nome (`test_onb_031_x`) ou em literal de texto do código; comentário e docstring não contam."""
    ids = set(NOME.findall(funcao.name))
    ignorar = _docstrings(funcao)
    for no in ast.walk(funcao):
        if isinstance(no, ast.Constant) and isinstance(no.value, str) and id(no) not in ignorar:
            ids.update(ID.findall(no.value))
    return ids


def _visitar(
    no: ast.AST,
    prefixo: str,
    mapa: dict[str, set[str]],
) -> None:
    """Testes coletáveis e não pulados dentro de `no` (classes `Test*` aninhadas incluídas)."""
    for filho in ast.iter_child_nodes(no):
        if isinstance(filho, ast.ClassDef):
            coletavel = filho.name.startswith("Test") and not any(
                isinstance(m, ast.FunctionDef) and m.name == "__init__" for m in filho.body
            )
            if coletavel and not any(_marca_que_pula(d) for d in filho.decorator_list):
                _visitar(filho, f"{prefixo}::{filho.name}", mapa)
        elif (
            isinstance(filho, ast.FunctionDef | ast.AsyncFunctionDef)
            and filho.name.startswith("test")
            and not any(_marca_que_pula(d) for d in filho.decorator_list)
            and not _pula_ao_entrar(filho.body)
            and not _vazio(filho)
        ):
            for numero in _ids_no_codigo(filho):
                mapa[numero].add(f"{prefixo}::{filho.name}")


def citacoes(pasta: Path | None = None) -> dict[str, list[str]]:
    """id -> testes que o citam no código (`arquivo::Classe::funcao`).

    Só conta teste coletável pelo pytest e não pulado, cujo nome ou literal de texto traga o id. Menção em comentário,
    em docstring, no cabeçalho do módulo ou em auxiliar que não é teste não prova requisito nenhum.
    """
    pasta = pasta or RAIZ / "tests"
    mapa: dict[str, set[str]] = defaultdict(set)
    for arquivo in sorted(pasta.glob("test_*.py")):
        arvore = ast.parse(arquivo.read_text(encoding="utf-8"))
        if not _pulado_no_modulo(arvore):
            _visitar(arvore, arquivo.relative_to(RAIZ).as_posix(), mapa)
    return {numero: sorted(testes) for numero, testes in mapa.items()}


def mencoes(pasta: Path | None = None) -> dict[str, list[str]]:
    """id -> arquivos que o mencionam em qualquer lugar (só para achar id que não existe no registro)."""
    pasta = pasta or RAIZ / "tests"
    achados: dict[str, set[str]] = defaultdict(set)
    for arquivo in sorted(pasta.glob("test_*.py")):
        for numero in ID.findall(arquivo.read_text(encoding="utf-8")):
            achados[numero].add(arquivo.relative_to(RAIZ).as_posix())
    return {numero: sorted(arquivos) for numero, arquivos in achados.items()}


def problemas(
    mapa: dict[str, list[str]], mencionados: dict[str, list[str]] | None = None
) -> list[str]:
    lista = [
        f"ONB-{numero} está atendido e nenhum teste o cita"
        for numero, (estado, _) in sorted(ESTADOS.items())
        if estado == ATENDIDO and not mapa.get(numero)
    ]
    todos = {**(mencionados or {}), **mapa}
    lista += [
        f"ONB-{numero} citado em {testes[0]} não existe no registro"
        for numero, testes in sorted(todos.items())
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
    erros = problemas(mapa, mencoes())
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
