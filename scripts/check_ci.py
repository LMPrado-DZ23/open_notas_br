"""Roda localmente o que o CI roda, antes do commit.

Existe por um motivo concreto: o CI ficou vermelho **duas vezes** por verificações que eu
esqueci de rodar (`gh run` nunca consultado; `ruff format --check` nunca executado). O
problema não era o código, era a verificação incompleta. Automatizar é a correção.

Uso:
    python -m scripts.check_ci          # rápido: lint + format + contrato
    python -m scripts.check_ci --tudo   # inclui a suíte completa

Código de saída 0 só quando todas as checagens passam.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Checagem:
    nome: str
    comando: list[str]
    rapida: bool = True


CHECAGENS: tuple[Checagem, ...] = (
    Checagem("lint", [sys.executable, "-m", "ruff", "check", "."]),
    Checagem("formatacao", [sys.executable, "-m", "ruff", "format", "--check", "."]),
    # O mypy existia no `pyproject.toml` desde o início e **nunca** rodava em gate nem em CI:
    # 93 erros acumularam, três deles defeitos de execução (um mandava emissão real para a
    # SEFIN de homologação). Zero erros hoje; entrar no gate é o que impede o retorno.
    Checagem("tipagem", [sys.executable, "-m", "mypy", "app", "src"]),
    # Regra dura do projeto (nunca versionar chave/senha/PEM) não tinha verificação nenhuma:
    # dependia de disciplina. Este scanner varre o índice do git e não ecoa o valor achado.
    Checagem("segredos", [sys.executable, "-m", "scripts.verificar_segredos"]),
    # SAST de Python (ADR 0006): severidade média ou maior reprova. Offline e determinístico, por isso
    # está no gate; `pip-audit` (rede) e SBOM ficam no CI.
    Checagem(
        "SAST (bandit)",
        [sys.executable, "-m", "bandit", "-r", "app", "src", "-ll", "-q"],
    ),
    # Consistência de dependências (ADR 0002). Offline e determinístico; **não** é varredura
    # de CVE — isso exige base de advisories e fica decidido com gatilho no próprio ADR.
    Checagem("dependencias", [sys.executable, "-m", "pip", "check"]),
    Checagem(
        "contrato openapi",
        [sys.executable, "-m", "pytest", "tests/test_openapi_sincronizado.py", "-q"],
    ),
    # Um método por rota pública nos dois SDKs, gerado do contrato: rota nova sem regenerar reprova aqui.
    Checagem(
        "rotas dos SDKs",
        [sys.executable, "-m", "scripts.gerar_sdk_rotas", "--check"],
    ),
    # Emenda 01: requisito ONB atendido precisa de teste que cite o id.
    Checagem("metas de mutação", [sys.executable, "-m", "scripts.gerar_mutacao", "--check"]),
    Checagem("mapa ONB -> teste", [sys.executable, "-m", "scripts.gerar_mapa_onb", "--check"]),
    Checagem("mapa do codigo", [sys.executable, "-m", "scripts.gerar_mapa", "--check"]),
    Checagem(
        "colecao Postman",
        [sys.executable, "-m", "scripts.gerar_postman", "--check"],
    ),
    # Integridade dos XSD: a biblioteca existia em `app/core/schemas.py` e **ninguém a chamava** —
    # nem o app, nem o gate. Schema trocado passava; e o fixture da NFS-e estava adaptado (§82).
    Checagem(
        "integridade dos XSD",
        [sys.executable, "-m", "scripts.gerar_manifesto_xsd", "--check"],
    ),
    Checagem(
        "integridade da tabela CNAE IBGE",
        [sys.executable, "-m", "scripts.check_cnae_manifest"],
    ),
    Checagem(
        "schema da DPS",
        [sys.executable, "-m", "pytest", "tests/test_schema_dps.py", "-q"],
    ),
    # Catálogo de CST/CSOSN é **derivado** do XSD: se o leiaute mudar e o JSON não, o motor tributário passa a
    # aceitar código que não existe (ou a recusar código novo). O gate confere, não confia.
    Checagem(
        "catalogo fiscal",
        [sys.executable, "-m", "scripts.gerar_codigos_fiscais", "--check"],
    ),
    # A página de estado é a fonte única do estado fiscal por documento. Sem `--check` no gate ela
    # envelhece como as tabelas que substituiu — o painel dizia "módulo, sem rota" para CT-e/MDF-e
    # depois de as rotas existirem. Este `--check` também falha se um teste citado for apagado.
    # ONB-001: a página de integração do contrato v2 sai do código (rotas, corpos, estados, avisos e
    # erros); escrita à mão, ela envelhecia a cada rota nova.
    Checagem(
        "pagina de integracao v2",
        [sys.executable, "-m", "scripts.gerar_integracao_v2", "--check"],
    ),
    Checagem(
        "estado do projeto",
        [sys.executable, "-m", "scripts.gerar_estado", "--check"],
    ),
    # Matriz de capacidades com três dimensões (implementação, validação, dependência). O `--check`
    # falha se a página divergir do código **ou** se um teste/evidência citado não existir — foi assim
    # que caminhos de teste inventados apareceram na primeira geração.
    Checagem(
        "matriz de capacidades",
        [sys.executable, "-m", "scripts.gerar_matriz", "--check"],
    ),
    # V7 §10: a Capability API serve `data/capacidades.json`, gerado da matriz; `llms.txt` e `docs/API.md` saem
    # do OpenAPI; o catálogo de rejeições sai dos PDFs oficiais com o hash deles. Cada `--check` reprova o
    # arquivo versionado que divergir da fonte.
    Checagem(
        "capacidades por documento",
        [sys.executable, "-m", "scripts.gerar_capacidades", "--check"],
    ),
    Checagem("llms.txt e docs da API", [sys.executable, "-m", "scripts.gerar_llms", "--check"]),
    # Contrato do servidor MCP (ferramentas, escopos, inputSchema, formato de resposta) versionado em
    # docs/MCP-CONTRATO.json: código e arquivo divergentes reprovam.
    Checagem(
        "contrato do servidor MCP",
        [sys.executable, "-m", "scripts.gerar_contrato_mcp", "--check"],
    ),
    Checagem(
        "catalogo de rejeicoes",
        [sys.executable, "-m", "scripts.extrair_rejeicoes", "--check"],
    ),
    # Tabelas da SVRS (cClassTrib com indicadores, cClass da NFAg, NFGás e NFCom): o JSON de `app/tax/data` sai dos
    # HTML versionados com o sha256 do ORIGEM.md.
    Checagem(
        "tabelas da reforma (SVRS)",
        [sys.executable, "-m", "scripts.extrair_tabelas_rtc", "--check"],
    ),
    Checagem(
        "tabelas do Imposto Seletivo",
        [sys.executable, "-m", "scripts.extrair_imposto_seletivo", "--check"],
    ),
    # CFOP: `app/tax/data/cfop.json` sai da planilha do Portal da NF-e e da página do CONFAZ versionadas.
    Checagem(
        "tabela de CFOP",
        [sys.executable, "-m", "scripts.extrair_cfop", "--check"],
    ),
    # Prefixo GS1 e uTrib por NCM: `app/tax/data/gs1_prefixos.json` e `ncm_utrib.json.gz` saem das planilhas do Portal.
    Checagem(
        "tabelas do Portal da NF-e",
        [sys.executable, "-m", "scripts.extrair_tabelas_nfe", "--check"],
    ),
    # Rastreabilidade (B2): requisito -> fonte oficial -> implementacao -> teste -> evidencia. Reprova
    # requisito obrigatorio sem fonte registrada e caminho citado que nao existe.
    Checagem(
        "rastreabilidade",
        [sys.executable, "-m", "scripts.gerar_rastreabilidade", "--check"],
    ),
    # B3: cobertura em tres eixos (linha/ramo, funcional, fiscal). Reprova se a lista de fluxos do
    # demo_e2e ou as contagens da matriz divergirem do codigo.
    Checagem(
        "cobertura em tres eixos",
        [sys.executable, "-m", "scripts.gerar_cobertura", "--check"],
    ),
    # O painel ficou meses dizendo "61 rotas / 2.541 testes" porque nenhuma checagem olhava para ele:
    # gerado a mao, envelhece calado. O `--check` confere so a estrutura (rotas, tabelas, migrations,
    # seed) — a contagem de testes exigiria rodar a suite inteira, e isso a checagem abaixo ja faz.
    Checagem(
        "painel em dia",
        [sys.executable, "-m", "scripts.gerar_painel", "--check"],
    ),
    # `alembic check` responde "as migrations reproduzem os modelos?". Ficou fora por tempo
    # demais: o drift de defaults e do índice de `frete_credenciais` sobreviveu até a auditoria
    # §24 justamente porque nenhum gate olhava para isso.
    Checagem(
        "migrations reproduzem os modelos",
        [sys.executable, "-m", "alembic", "check"],
        rapida=False,
    ),
    Checagem(
        "suite completa",
        [sys.executable, "-m", "pytest", "--cov=app", "--cov=notasbr", "--cov-report=term-missing"],
        rapida=False,
    ),
)


def rodar(checagens: tuple[Checagem, ...]) -> int:
    falhas: list[str] = []
    for checagem in checagens:
        executavel = shutil.which(checagem.comando[0]) or checagem.comando[0]
        comando = [executavel, *checagem.comando[1:]]
        print(f"[..] {checagem.nome}", flush=True)
        resultado = subprocess.run(comando, check=False)
        if resultado.returncode == 0:
            print(f"[OK] {checagem.nome}", flush=True)
        else:
            print(f"[FALHOU] {checagem.nome}", flush=True)
            falhas.append(checagem.nome)

    if falhas:
        print(f"\n{len(falhas)} checagem(ns) falharam: {', '.join(falhas)}")
        print("Corrija antes de commitar — o CI reprova exatamente estas.")
        return 1
    print("\nTodas as checagens passaram.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tudo",
        action="store_true",
        help="inclui a suíte completa (lento); padrão é só o que quebra antes",
    )
    args = parser.parse_args(argv)
    checagens = CHECAGENS if args.tudo else tuple(c for c in CHECAGENS if c.rapida)
    return rodar(checagens)


if __name__ == "__main__":
    raise SystemExit(main())
