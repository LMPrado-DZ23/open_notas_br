"""Guarda do empacotamento: o que o código lê em runtime tem de estar dentro da imagem Docker.

O defeito que motivou este arquivo: o `Dockerfile` copiava só `app/`, `src/` e o Alembic, e o código resolve
dados por `RAIZ / "data" / ...` (`RAIZ` = pasta acima de `app/`). Dentro do container, `data/` e as tabelas do
Simples não existiam: `FileNotFoundError` na geração do QR Code do CT-e, no Simples e na conferência de
integridade dos XSD. Nenhum teste via isso, porque na máquina de desenvolvimento os arquivos estão lá.

Não precisa de Docker. A prova é feita em três frentes que se cruzam:

1. **dinâmica**: um interpretador novo (cache de `lru_cache` vazio) registra, com `sys.addaudithook`, todo
   arquivo aberto sob a raiz do repositório ao importar `app`/`notasbr` e exercitar as cargas preguiçosas;
2. **estática**: lê o código-fonte e procura caminhos de dados do repositório citados como literal;
3. **analisador** de `Dockerfile` + `.dockerignore` (`scripts/imagem_docker.py`) que responde se cada
   arquivo entra na imagem no mesmo caminho relativo ao `WORKDIR`.

Arquivo novo em `data/` não exige mexer em nada: o `Dockerfile` copia o diretório, não arquivo por arquivo.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from scripts.imagem_docker import (
    Imagem,
    copias_do_dockerfile,
    ignorado,
    padroes_do_dockerignore,
)

RAIZ = Path(__file__).resolve().parent.parent

# Referências a arquivo do repositório que existem no código mas **não são leitura em runtime**.
# Cada uma precisa de justificativa; o teste reprova a entrada que deixar de existir (lista velha engana).
NAO_E_LEITURA_DE_RUNTIME = {
    "sources/oficiais/adiamento-rtc-2026-12-24/ato-conjunto-rfb-cgibs-27-2026.pdf": (
        "app/tributario/regimes.py: citação da fonte na memória de cálculo; só os testes abrem o arquivo"
    ),
    "sources/oficiais/adiamento-rtc-2026-12-24/comunicado-conjunto-cgibs-rfb-2026-12-23.html": (
        "app/tributario/incidencia.py: citação da fonte na memória de cálculo; só os testes abrem o arquivo"
    ),
    "sources/oficiais/insumos-2026-12-03/dce/manuais/Manual-DC-e-Viso-Geral.pdf": (
        "app/core/servicos_soap.py: `Fonte.arquivo` dos serviços da DC-e, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/insumos-2026-12-03/legislacao/ctn-l5172-compilado.htm": (
        "app/core/retencao.py: `sha256_ctn()` só é chamado por teste e pelo gate (hash da lei); "
        "app/fiscal/retencao.py: texto de procedência"
    ),
    "sources/oficiais/insumos-2026-12-03/legislacao/ajuste-sinief-07-2005-NFe.htm": (
        "app/core/retencao.py: `ARQUIVO_AJUSTE` é citação de procedência exibida, nunca aberta"
    ),
    "sources/oficiais/insumos-2026-12-03/lc-214-2025.htm": (
        "app/tributario/reforma.py: `sha256_da_lei()` só é chamado por teste e pelo gate"
    ),
    "sources/oficiais/nfe-2027-2026-12-22/resolucao-senado-61-2026.pdf": (
        "app/tributario/reforma.py: `fonte` da CBS de 2027 em `cbs_fixada_por_ato()`, texto de procedência, nunca aberto"
    ),
    "sources/oficiais/insumos-2026-12-04/lgpd-l13709-compilado.htm": (
        "app/fiscal/retencao.py: campo `fonte` da tabela de prazos, texto de procedência, nunca aberto"
    ),
    "sources/oficiais/insumos-2026-12-04/ajuste-sinief-07-2005.htm": (
        "app/fiscal/retencao.py: campo `fonte` da tabela de prazos, texto de procedência, nunca aberto"
    ),
    "sources/oficiais/insumos-2026-12-03/nfe/manuais/MOC-MOC-verso-7.0-NF-e-e-NFC-e.pdf": (
        "app/fiscal/retencao.py: campo `fonte` da tabela de prazos, texto de procedência, nunca aberto"
    ),
    "sources/oficiais/insumos-2026-12-03/bpe/manuais/MOC-BPe-VisaoGeral-v1.00b.pdf": (
        "app/core/servicos_soap.py: `Fonte.arquivo` dos serviços do BP-e, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/bpe-nts-2026-12-15/BPe_NT-2020.002-BPeTM_v1.01.pdf": (
        "app/core/servicos_soap.py: `Fonte.arquivo` da recepção do BP-e TM, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/insumos-2026-12-03/bpe/notas-tecnicas/BP-e-TA-NT-BP-e-TA-NT-2025-002-RTC-v2.00.pdf": (
        "app/core/servicos_soap.py: `Fonte.arquivo` da recepção do BP-e TA, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/nfcom-2026-12-13/MOC_NFCOM_VisaoGeral_v1.00a.pdf": (
        "app/core/servicos_soap.py: `Fonte.arquivo` dos serviços da NFCom, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/insumos-2026-12-03/nfag/manuais/MOC-da-NFAg-Viso-Geral-v.1.00l.pdf": (
        "app/core/servicos_soap.py: `Fonte.arquivo` dos serviços da NFAg, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/insumos-2026-12-03/nfgas/manuais/MOC-da-NFGas-Viso-Geral-v.1.00g.pdf": (
        "app/core/servicos_soap.py: `Fonte.arquivo` dos serviços da NFGás, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/lc123/lcp123.htm": (
        "app/tributario/simples_previa.py: rótulo de procedência de `fontes()`; o hash vem do JSON"
    ),
    "sources/oficiais/motor-tributario-2-2026-12-13/resolucao-cgsn-140-2018-vigente.json": (
        "app/tributario/simples_apuracao.py: `Fonte.arquivo` da memória de cálculo, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/simples-completo-2026-12-17/manual-pgdas-d-2018-2026-v20261113.pdf": (
        "app/tributario/simples_apuracao.py: `Fonte.arquivo` da memória de cálculo, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/simples-completo-2026-12-17/noticia-sublimite-2026.html": (
        "app/tributario/simples_apuracao.py: `Fonte.arquivo` da memória de cálculo, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/simples-completo-2026-12-17/anexos/resolucao-cgsn-140-XII.pdf": (
        "app/tributario/simples_apuracao.py: `Fonte.arquivo` da memória de cálculo, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/simples-completo-2026-12-17/resolucao-cgsn-196-2026-vigente.json": (
        "app/tributario/simples_apuracao.py: `Fonte.arquivo` da memória de cálculo, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/simples-completo-2026-12-17/resolucao-cgsn-190-2026-vigente.json": (
        "app/tributario/simples_apuracao.py: `Fonte.arquivo` da memória de cálculo, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/simples-completo-2026-12-17/lcp227-2026.htm": (
        "app/tributario/simples_apuracao.py: `Fonte.arquivo` da memória de cálculo, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/simples-completo-2026-12-17/noticia-sublimite-2025.html": (
        "app/tributario/simples_apuracao.py: `Fonte.arquivo` da memória de cálculo, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/insumos-2026-12-03/nfe/manuais/Anexo-I-Leiaute-e-Regra-de-Validao-NF-e-e-NFC-e.pdf": (
        "app/tributario/regimes.py: `Fonte.arquivo` da memória de cálculo, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/insumos-2026-12-03/nfe/notas-tecnicas/NT-2015.002-v.1.41.pdf": (
        "app/tributario/regimes.py: `Fonte.arquivo` da memória de cálculo, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/insumos-2026-12-03/nfe/notas-tecnicas/NT-2016.002-v.1.61.pdf": (
        "app/tributario/regimes.py: `Fonte.arquivo` da memória de cálculo, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/insumos-2026-12-03/nfe/notas-tecnicas/NT-2025.002-v1.53.pdf": (
        "app/tributario/regimes.py: `Fonte.arquivo` da memória de cálculo, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/portal-nfe-2026-12-26/cclasstrib-20261223.xlsx": (
        "app/tributario/regimes.py: `Fonte.arquivo` da memória de cálculo, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/lei-15588-2026-12-26/lei-15588.htm": (
        "app/tributario/regimes.py: `Fonte.arquivo` da memória de cálculo, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/portal-nfe-2026-12-26/cbs-aliquotas-20261224.xlsx": (
        "app/tributario/aliquotas_publicadas.py: `Publicacao.arquivo` da memória de cálculo, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/portal-nfe-2026-12-26/cbs-redutor-gov-20261224.xlsx": (
        "app/tributario/aliquotas_publicadas.py: `Publicacao.arquivo` da memória de cálculo, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/confaz-cv142-18-20261201.html": (
        "app/tributario/regimes.py: `Fonte.arquivo` da memória de cálculo, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/insumos-2026-12-03/legislacao/lcp116-2003-lista-servicos-ISS.htm": (
        "app/tributario/regimes.py: `Fonte.arquivo` da memória de cálculo, procedência exibida; só os testes abrem"
    ),
    "sources/oficiais/leva-dfe-2026-12-23/nfe-nt-2025.002-v1.62-rtc-nf-e-ibs-cbs-is-261223-1900.pdf": (
        "app/contrato_v2/vigencia.py: `Fonte.arquivo` da vigência do leiaute, procedência; só os testes abrem"
    ),
    "sources/oficiais/cte-nts-2026-12-15/CTe_Nota_Tecnica_2026_005_SN_v1.01.pdf": (
        "app/contrato_v2/vigencia.py: `Fonte.arquivo` da vigência do leiaute, procedência; só os testes abrem"
    ),
    "sources/oficiais/nfcom-2026-12-13/NT-2026.005-v1.01.pdf": (
        "app/contrato_v2/vigencia.py: `Fonte.arquivo` da vigência do leiaute, procedência; só os testes abrem"
    ),
    "sources/oficiais/insumos-2026-12-04/chatgpt-auditoria/nfse-cronograma-nt009.html": (
        "app/contrato_v2/vigencia.py: `Fonte.arquivo` da vigência do leiaute, procedência; só os testes abrem"
    ),
    "data/fontes/ACBrNFeServicos.ini": (
        "app/core/servicos_soap.py: `Fonte.arquivo` da procedência de uma entrada do registro; só os testes abrem"
    ),
    "docs/INVESTIGACAO-WSDL-DFE.md": (
        "app/core/servicos_soap.py: `Fonte.arquivo` da procedência de uma entrada do registro; só os testes abrem"
    ),
    "docs/auditoria_inicial.md": (
        "app/core/servicos_soap.py: `Fonte.arquivo` da procedência de uma entrada do registro; só os testes abrem"
    ),
}

PASTAS_DE_DADOS = ("data", "sources", "docs", "tests", "examples", "ops", "clients")


@pytest.fixture(scope="module")
def imagem() -> Imagem:
    return Imagem.do_repositorio(RAIZ)


# --- analisador: semântica do .dockerignore e do COPY ---------------------------------------------


def _imagem(dockerfile: str, dockerignore: str = "") -> Imagem:
    return Imagem(dockerfile, dockerignore)


def test_dockerignore_ancora_na_raiz_e_pai_exclui_conteudo() -> None:
    padroes = padroes_do_dockerignore("*.md\ndocs\n**/*.pem\n")
    assert ignorado("LEIA.md", padroes)
    assert not ignorado("pacote/LEIA.md", padroes), "`*.md` só vale na raiz do contexto"
    assert ignorado("docs/a/b.txt", padroes), "padrão que casa o diretório exclui o que está abaixo"
    assert ignorado("a/b/c/cert.pem", padroes), "`**/` atravessa qualquer nível"


def test_dockerignore_negacao_vale_o_ultimo_padrao_que_casa() -> None:
    padroes = padroes_do_dockerignore("sources\n!sources/oficiais/lc123/simples-*.json\n")
    assert ignorado("sources/oficiais/x.pdf", padroes)
    assert not ignorado("sources/oficiais/lc123/simples-vigencia.json", padroes)
    assert ignorado("sources/oficiais/lc123/lcp123.htm", padroes)


def test_copy_resolve_destino_relativo_ao_workdir_e_diretorio_de_fonte() -> None:
    img = _imagem("FROM x\nWORKDIR /srv\nCOPY app ./app\nCOPY pyproject.toml README.md ./\n")
    assert img.caminho_na_imagem("app/main.py") == "/srv/app/main.py"
    assert img.caminho_na_imagem("README.md") == "/srv/README.md"
    assert img.caminho_na_imagem("data/x.json") is None
    assert img.mesmo_lugar("app/main.py")


def test_copy_para_outro_destino_nao_conta_como_mesmo_lugar() -> None:
    """`COPY data ./dados` copia, mas o código procura em `<raiz>/data`: não pode passar."""
    img = _imagem("FROM x\nWORKDIR /srv\nCOPY data ./dados\n")
    assert img.caminho_na_imagem("data/x.json") == "/srv/dados/x.json"
    assert not img.mesmo_lugar("data/x.json")


def test_copy_com_glob_e_continuacao_de_linha() -> None:
    img = _imagem(
        "FROM x\nWORKDIR /srv\nCOPY a.txt \\\n     sources/lc123/simples-*.json \\\n     ./\n"
        "COPY sources/lc123/simples-*.json ./sources/lc123/\n"
    )
    assert img.mesmo_lugar("sources/lc123/simples-vigencia.json")
    assert not img.mesmo_lugar("sources/lc123/lcp123.htm")


def test_copy_de_outro_estagio_nao_traz_arquivo_do_contexto() -> None:
    img = _imagem("FROM x\nWORKDIR /srv\nCOPY --from=builder /opt/data ./data\n")
    assert img.caminho_na_imagem("data/x.json") is None


def test_comentario_no_meio_de_instrucao_continuada_nao_a_corta() -> None:
    img = _imagem("FROM x\nENV A=1 \\\n    # nota\n    B=2\nWORKDIR /srv\nCOPY data ./data\n")
    assert img.mesmo_lugar("data/x.json")


def test_ultimo_estagio_vale() -> None:
    workdir, copias = copias_do_dockerfile("FROM a\nCOPY x ./x\nFROM b\nWORKDIR /app\nCOPY y ./y\n")
    assert workdir == "/app"
    assert [c.fontes for c in copias] == [("y",)]


# --- a imagem do repositório ----------------------------------------------------------------------


def test_arquivo_novo_em_data_entra_sem_editar_o_dockerfile(imagem: Imagem) -> None:
    """Outras frentes acrescentam `data/mdfe_servicos_svrs.json` etc.: o `COPY data` cobre o diretório."""
    assert imagem.mesmo_lugar("data/mdfe_servicos_svrs.json")
    assert imagem.mesmo_lugar("data/endpoints_mdfe_oficial.json")
    assert imagem.mesmo_lugar("data/cte_qrcode_uf.json")


def test_diretorio_que_a_imagem_nao_leva_e_detectado(imagem: Imagem) -> None:
    """O guarda tem de pegar leitura de pasta que a imagem não carrega."""
    assert not imagem.mesmo_lugar("docs/qualquer.json")
    assert not imagem.mesmo_lugar("tests/dados/qualquer.json")
    assert not imagem.mesmo_lugar("sources/oficiais/qualquer.json")


@pytest.mark.parametrize(
    "caminho",
    [
        ".env",
        ".env.local",
        "app/.env",
        "app/certificados/cliente.pfx",
        "data/cliente.p12",
        "data/chave.pem",
        "src/notasbr/privada.key",
        ".git/config",
        ".claude/worktrees/outro/app/main.py",
        "tests/test_x.py",
        "docs/estado.md",
        "app/__pycache__/main.cpython-312.pyc",
        "sources/oficiais/manual.pdf",
        "sources/oficiais/lc123/lcp123.htm",
        "sources/terceiros/dfe-referencias/x.json",
        "sources/oficiais/esquemas-xsd-v1.01-20260209.zip",
    ],
)
def test_imagem_nao_leva_segredo_nem_lixo(imagem: Imagem, caminho: str) -> None:
    assert imagem.caminho_na_imagem(caminho) is None, f"{caminho} não pode entrar na imagem"


@pytest.mark.parametrize(
    "caminho",
    [
        "app/main.py",
        "app/painel/index.html",
        "app/tax/data/ncm.json.gz",
        "app/tax/data/cfop.json",
        "app/tax/data/gs1_prefixos.json",
        "app/tax/data/ncm_utrib.json.gz",
        "src/notasbr/schemas/cte-4.00/cteTiposBasico_v4.00.xsd",
        "alembic/env.py",
        "alembic.ini",
        "data/xsd_manifest.json",
        "data/ibge_municipios.json",
        "data/endpoints_sefaz.json",
        "sources/oficiais/lc123/simples-anexos-I-a-V.json",
        "sources/oficiais/lc123/simples-partilha-anexos-I-a-V.json",
        "sources/oficiais/lc123/simples-vigencia.json",
        "scripts/importar_catalogo.py",
        "pyproject.toml",
    ],
)
def test_imagem_leva_o_que_o_runtime_precisa(imagem: Imagem, caminho: str) -> None:
    assert (RAIZ / caminho).is_file(), f"{caminho} deveria existir no repositório"
    assert imagem.mesmo_lugar(caminho), f"{caminho} precisa entrar na imagem no mesmo caminho"


def test_imagem_nao_carrega_os_pdfs_de_fonte(imagem: Imagem) -> None:
    """`sources/oficiais` passa de 200 MiB; só o subconjunto lido em runtime pode entrar."""
    levados = [
        p.relative_to(RAIZ).as_posix()
        for p in (RAIZ / "sources").rglob("*")
        if p.is_file() and imagem.caminho_na_imagem(p.relative_to(RAIZ).as_posix())
    ]
    pesado = sum((RAIZ / p).stat().st_size for p in levados)
    assert pesado < 5 * 1024 * 1024, f"sources/ na imagem pesa {pesado} bytes: {levados[:10]}"
    assert not [
        p
        for p in levados
        if p.lower().endswith((".pdf", ".zip", ".xlsx")) and p not in ZIPS_LIDOS_EM_RUNTIME
    ]


#: Único ZIP lido em runtime, com o motivo: o pacote oficial das ACs da ICP-Brasil é a âncora da conferência do A1 e
#: tem o SHA-512 conferido **inteiro** contra o `hashsha512.txt` oficial — extraído, perderia a prova (ADR 0040).
ZIPS_LIDOS_EM_RUNTIME = frozenset(
    {"sources/oficiais/insumos-2026-12-04/chatgpt-auditoria/complemento-2/ACcompactado.zip"}
)


# --- guarda estática -------------------------------------------------------------------------------


def _literais_de_caminho(arvore: ast.AST) -> set[str]:
    """Caminhos de dado do repositório citados como literal (`"data/x.json"`) ou encadeados (`/ "data" / "x"`)."""
    achados: set[str] = set()
    padrao = re.compile(rf"(?:{'|'.join(PASTAS_DE_DADOS)})/[\w.\-/]+")

    for no in ast.walk(arvore):
        if isinstance(no, ast.Constant) and isinstance(no.value, str):
            if padrao.fullmatch(no.value):
                achados.add(no.value)
        elif isinstance(no, ast.BinOp) and isinstance(no.op, ast.Div):
            partes: list[str | None] = []
            atual: ast.AST = no
            while isinstance(atual, ast.BinOp) and isinstance(atual.op, ast.Div):
                direita = atual.right
                partes.append(
                    direita.value
                    if isinstance(direita, ast.Constant) and isinstance(direita.value, str)
                    else None
                )
                atual = atual.left
            partes.reverse()
            for inicio, parte in enumerate(partes):
                if parte not in PASTAS_DE_DADOS:
                    continue
                trecho: list[str] = []
                for seguinte in partes[inicio:]:
                    if seguinte is None:
                        break
                    trecho.append(seguinte)
                if len(trecho) > 1:
                    achados.add("/".join(trecho))
    return achados


def _referencias_no_codigo() -> dict[str, set[str]]:
    """`{caminho do dado: {arquivos .py que o citam}}`, só para o que existe no repositório."""
    referencias: dict[str, set[str]] = {}
    for pasta in ("app", "src/notasbr", "alembic"):
        for arquivo in (RAIZ / pasta).rglob("*.py"):
            arvore = ast.parse(arquivo.read_text(encoding="utf-8"))
            for caminho in _literais_de_caminho(arvore):
                if (RAIZ / caminho).is_file():
                    referencias.setdefault(caminho, set()).add(arquivo.relative_to(RAIZ).as_posix())
    return referencias


def test_todo_arquivo_citado_no_codigo_entra_na_imagem(imagem: Imagem) -> None:
    referencias = _referencias_no_codigo()
    fora = {
        caminho: sorted(origens)
        for caminho, origens in referencias.items()
        if caminho not in NAO_E_LEITURA_DE_RUNTIME and not imagem.mesmo_lugar(caminho)
    }
    assert not fora, (
        "o código cita arquivo que a imagem Docker não leva (FileNotFoundError no container): "
        f"{json.dumps(fora, indent=2, ensure_ascii=False)}"
    )


def test_referencia_estatica_cobre_os_dados_conhecidos() -> None:
    """Sem isto o teste acima poderia passar vazio por um erro no extrator."""
    referencias = _referencias_no_codigo()
    for esperado in (
        "data/cte_qrcode_uf.json",
        "data/mdfe_servicos_svrs.json",
        "data/ibge_ufs.json",
        "data/municipios-nfse.json",
        "data/xsd_manifest.json",
        "sources/oficiais/lc123/simples-anexos-I-a-V.json",
    ):
        assert esperado in referencias, f"extrator não achou {esperado}"


def test_lista_de_nao_leitura_nao_tem_entrada_velha() -> None:
    referencias = _referencias_no_codigo()
    velhas = sorted(set(NAO_E_LEITURA_DE_RUNTIME) - set(referencias))
    assert not velhas, f"entradas sem referência no código (remova): {velhas}"


# --- guarda dinâmica -------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def inventario_dinamico() -> dict[str, object]:
    """Interpretador novo: `lru_cache` vazio, então toda carga preguiçosa abre o arquivo de verdade."""
    # Sem `COV_*`: o pytest-cov faria o filho medir cobertura e abrir `.coverage*`, que não é dado de runtime.
    ambiente = {k: v for k, v in os.environ.items() if not k.startswith("COV_")}
    ambiente.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    ambiente.setdefault("ENVIRONMENT", "test")
    processo = subprocess.run(
        [sys.executable, "-m", "scripts.verificar_dados_imagem", "--json"],
        cwd=RAIZ,
        env=ambiente,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    linhas = [linha for linha in processo.stdout.splitlines() if linha.startswith("{")]
    assert linhas, (
        f"sem saída JSON (rc={processo.returncode}):\n{processo.stdout}\n{processo.stderr}"
    )
    dados: dict[str, object] = json.loads(linhas[-1])
    return dados


def test_cargas_de_dados_funcionam_no_repositorio(inventario_dinamico: dict[str, object]) -> None:
    resultados = inventario_dinamico["resultados"]
    assert isinstance(resultados, list)
    assert resultados, "nenhuma carga exercitada"
    falhas = [r for r in resultados if not r["ok"]]
    assert not falhas, json.dumps(falhas, indent=2, ensure_ascii=False)


def test_inventario_dinamico_enxerga_os_dados_de_runtime(
    inventario_dinamico: dict[str, object],
) -> None:
    """O inventário não pode estar cego: precisa registrar a abertura dos dados conhecidos."""
    abertos = inventario_dinamico["abertos"]
    assert isinstance(abertos, list)
    for esperado in (
        "data/cte_qrcode_uf.json",
        "data/mdfe_servicos_svrs.json",
        "data/xsd_manifest.json",
        "data/ibge_municipios.json",
        "sources/oficiais/lc123/simples-anexos-I-a-V.json",
        "sources/oficiais/lc123/simples-partilha-anexos-I-a-V.json",
        "sources/oficiais/lc123/simples-vigencia.json",
    ):
        assert esperado in abertos, f"inventário dinâmico não viu a abertura de {esperado}"


def test_tudo_que_o_runtime_abre_esta_na_imagem(
    inventario_dinamico: dict[str, object], imagem: Imagem
) -> None:
    abertos = inventario_dinamico["abertos"]
    assert isinstance(abertos, list)
    fora = [
        caminho
        for caminho in abertos
        # Procurar o `.env` é do pydantic-settings e já é filtrado; o resto precisa estar na imagem.
        if not imagem.mesmo_lugar(caminho)
    ]
    assert not fora, (
        "o runtime abre arquivo que a imagem Docker não leva (ajuste o Dockerfile/.dockerignore):\n  "
        + "\n  ".join(fora)
    )
