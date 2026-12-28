"""Gera `docs/ESTADO.md`: a página única de estado do projeto.

Regra desta página: **medição ou recusa**. Se a contagem de testes, as rotas ou qualquer evidência
citada não puder ser medida/lida, o gerador aborta em vez de gravar um número plausível. Foi o defeito
que o gerador do painel já corrigiu uma vez (gravou `Testes: 0` quando o regex não casou).

A classificação por capacidade **não** mora mais aqui: ela é gerada em `docs/MATRIZ-CAPACIDADES.md` a
partir de `scripts/matriz.py` (três dimensões). Esta página mede o que o repositório tem e resume a
matriz por documento. O bloco abaixo cobre apenas tabelas fiscais e reforma, que carregam estado simples
(`PASS` / `PARTIAL` / `NOT_TESTED` / `BLOCKED`) e uma referência:

- caminho de teste ou de documento **que precisa existir** — o gerador falha se sumir;
- ou `motivo: ...`, quando o estado é `BLOCKED` / `NOT_TESTED` por falta de fonte, credencial ou código.

Assim, uma promessa antiga não sobrevive: basta o teste ser apagado para a página deixar de ser gerável.

Uso:
    python -m scripts.gerar_estado            # mede e grava docs/ESTADO.md
    python -m scripts.gerar_estado --check    # mede e compara, sem gravar (sai 1 se divergir)
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import date

from scripts import matriz as matriz_capacidades

RAIZ = pathlib.Path(__file__).resolve().parent.parent
DESTINO = RAIZ / "docs" / "ESTADO.md"

PASS = "PASS"
PARTIAL = "PARTIAL"
NOT_TESTED = "NOT_TESTED"
BLOCKED = "BLOCKED"


class ErroDeMedicao(Exception):
    """A medição não produziu número. Abortar é obrigatório: nunca gravar default."""


@dataclass(frozen=True, slots=True)
class Celula:
    """Estado de uma capacidade, com a prova que o sustenta."""

    estado: str
    ref: str

    def __post_init__(self) -> None:
        if self.estado not in (PASS, PARTIAL, NOT_TESTED, BLOCKED):
            raise ErroDeMedicao(f"estado inválido nesta matriz: {self.estado!r}")
        if not self.ref.startswith("motivo:") and not (RAIZ / self.ref).exists():
            raise ErroDeMedicao(f"evidência citada não existe no repositório: {self.ref}")


#: Estado da reforma tributária (IBS/CBS) por documento: é recusa ou permissão de leiaute, não capacidade.
REFORMA: dict[str, Celula] = {
    "NF-e": Celula(PASS, "tests/test_nfe_reforma.py"),
    "NFS-e nacional": Celula(PASS, "tests/test_leiaute_nt009_guard.py"),
    "NFS-e municipal": Celula(BLOCKED, "motivo: sem leiaute municipal com fonte oficial"),
    "NFC-e": Celula(PARTIAL, "tests/test_nfce_gerador.py"),
    "CT-e": Celula(PASS, "tests/test_cte_conteudo.py"),
    "MDF-e": Celula(BLOCKED, "motivo: sem PL de MDF-e com fonte oficial em sources/"),
}


CATALOGO_CCLASSTRIB = RAIZ / "app" / "tax" / "data" / "classificacoes_ibscbs.json"


def _milhar(numero: int) -> str:
    return f"{numero:,}".replace(",", ".")


def procedencia_cclasstrib(caminho: pathlib.Path = CATALOGO_CCLASSTRIB) -> str:
    """Texto da linha do cClassTrib, derivado do JSON — nada escrito à mão.

    Contagens, anos de início, versões encerradas, versão da calculadora, última migração e commit
    saem do arquivo gerado por `scripts/extrair_classificacoes.py`. Regenerar o catálogo sem
    regenerar o ESTADO faz `gerar_estado --check` falhar.
    """
    bruto = json.loads(caminho.read_text(encoding="utf-8"))
    linhas = bruto["classificacoes"]
    origem = bruto["procedencia"]
    anos = sorted({linha["inicio_vigencia"][:4] for linha in linhas})
    anos_texto = anos[0] if len(anos) == 1 else ", ".join(anos[:-1]) + " e " + anos[-1]
    encerradas = sum(1 for linha in linhas if linha.get("fim_vigencia"))
    migracao = origem["ultima_migracao"].split("__", 1)[0]
    return (
        f"{_milhar(bruto['total'])} linhas / {_milhar(bruto['codigos_distintos'])} códigos; "
        f"versões com início em {anos_texto}, {encerradas} com fim de vigência — "
        f"calculadora RTC {origem['versao']} (B0001 + migrações até {migracao}, "
        f"commit `{origem['commit'][:7]}`)"
    )


#: Tabelas fiscais: dado de referência, não capacidade de documento. Cada linha cita o teste que
#: sustenta o carregamento e a procedência registrada em `sources/manifest.yaml`.
TABELAS: dict[str, tuple[Celula, str]] = {
    "NCM (mercadoria)": (
        Celula(PASS, "tests/test_tabelas_fiscais.py"),
        "15.157 códigos — Siscomex, sha `7cfb1e78…`, Resolução Gecex 926/2026",
    ),
    "NBS (serviço)": (
        Celula(PASS, "tests/test_tabelas_fiscais.py"),
        "1.208 códigos — Anexo B NBS 2.0 v1.01, sha `1c07fd27…`",
    ),
    "CEST (substituição tributária)": (
        Celula(PASS, "tests/test_tabelas_fiscais.py"),
        "1.004 distintos / 1.207 linhas — Convênio ICMS 142/2018, sha `ae6540b1…`, revogado marcado",
    ),
    "cClassTrib (IBS/CBS)": (
        Celula(PASS, "tests/test_classificacoes.py"),
        procedencia_cclasstrib(),
    ),
    "Municípios (IBGE)": (
        Celula(PASS, "tests/test_ufs_e_municipios.py"),
        "5.571 municípios, 27 UFs — seed do IBGE",
    ),
}


def _rodar(comando: list[str]) -> str:
    saida = subprocess.run(comando, cwd=RAIZ, capture_output=True, text=True, check=False)
    if saida.returncode != 0:
        raise ErroDeMedicao(f"comando falhou ({saida.returncode}): {' '.join(comando)}")
    return saida.stdout


def medir_testes() -> int:
    """Conta testes coletados, um por linha `arquivo.py: N`. Aborta se a soma for zero."""
    texto = _rodar([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:warnings"])
    total = 0
    for linha in texto.splitlines():
        achado = re.match(r"^(\S+\.py):\s+(\d+)$", linha.strip())
        if achado:
            total += int(achado.group(2))
    if total <= 0:
        raise ErroDeMedicao("nenhum teste contado; abortando em vez de gravar 0")
    return total


def medir_estrutura() -> dict[str, str | int]:
    sys.path.insert(0, str(RAIZ))
    import app.db.models  # noqa: F401 - registra as tabelas
    from app.db.base import Base
    from app.main import criar_app

    from scripts import cadeia_migrations
    from scripts import matriz as matriz_capacidades

    rotas = len(criar_app().openapi()["paths"])
    migrations = sorted(p.name for p in (RAIZ / "alembic" / "versions").glob("*.py"))
    if not rotas or not migrations:
        raise ErroDeMedicao("rotas ou migrations não medidas")
    inventario_concluidas, inventario_aplicaveis, inaplicaveis = (
        matriz_capacidades.progresso_inventario()
    )
    escopo = matriz_capacidades.progresso_escopo()
    pendentes_mapeamento = matriz_capacidades.escopos_pendentes()
    sha = _rodar(["git", "rev-parse", "HEAD"]).strip()
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ErroDeMedicao(f"SHA não medido: {sha!r}")
    return {
        "sha": sha[:7],
        "sha_completo": sha,
        "data": date.today().isoformat(),
        "rotas": rotas,
        "tabelas": len(Base.metadata.tables),
        "migrations": len(migrations),
        "head": cadeia_migrations.ultima(RAIZ),
        "escopo_v7_concluidas": inventario_concluidas,
        "escopo_v7_aplicaveis": inventario_aplicaveis,
        "escopo_v7_na": inaplicaveis,
        "escopo_v7_percentual": f"{escopo[0] / escopo[1]:.2%}",
        "escopo_v7_mapeamento_pendente": pendentes_mapeamento,
    }


def _resumo_por_documento() -> list[str]:
    """Uma linha por documento, contando as três dimensões da matriz de capacidades.

    A contagem é derivada de `scripts/matriz.py`; esta página não classifica nada por conta própria.
    """
    linhas: list[str] = []
    for documento in (*matriz_capacidades.DOCUMENTOS, *matriz_capacidades.DOMINIOS_UNIVERSAIS):
        celulas = [c for c in matriz_capacidades.CELULAS if c.documento == documento]
        implementadas = sum(1 for c in celulas if str(c.implementacao) == "IMPLEMENTED")
        andamento = sum(
            1 for c in celulas if str(c.implementacao) in ("IMPLEMENTATION_PENDING", "IN_PROGRESS")
        )
        nao_iniciadas = sum(1 for c in celulas if str(c.implementacao) == "NOT_STARTED")
        homologadas = sum(1 for c in celulas if str(c.validacao) == "HOMOLOGATED")
        linhas.append(
            f"| **{documento}** | {len(celulas)} | {implementadas} | {andamento} | "
            f"{nao_iniciadas} | {homologadas} |"
        )
    return linhas


def _celula(celula: Celula) -> str:
    if celula.ref.startswith("motivo:"):
        texto = celula.ref[len("motivo:") :].strip()
    else:
        texto = f"`{celula.ref}`"
    return f"**{celula.estado}** — {texto}"


def montar(medicoes: dict[str, str | int], testes: int) -> str:
    resumo = _resumo_por_documento()

    linhas_tabelas = [
        f"| **{nome}** | {_celula(celula)} | {procedencia} |"
        for nome, (celula, procedencia) in TABELAS.items()
    ]

    linhas_reforma = [f"| **{nome}** | {_celula(celula)} |" for nome, celula in REFORMA.items()]

    return f"""# Estado do projeto

> Gerado por `python -m scripts.gerar_estado`. **Não editar à mão** — o gate
> reprova (`scripts.gerar_estado --check`) quando este arquivo diverge do que o código mede.

Este é o **único artefato de estado atual** do projeto. `README.md`, `docs/PAINEL.md` e o bloco de
go-live de `docs/ROADMAP.md` apontam para cá.
`docs/auditoria_inicial.md` é **histórico** e não descreve o estado de hoje.

## Medições

| Métrica | Valor |
|---|---|
| Commit | `{medicoes["sha"]}` ({medicoes["sha_completo"]}) |
| Data da medição | {medicoes["data"]} |
| Testes coletados | {testes} |
| Rotas na API | {medicoes["rotas"]} |
| Tabelas ORM | {medicoes["tabelas"]} |
| Migrations | {medicoes["migrations"]} (head `{medicoes["head"]}`) |
| Escopo fiscal universal V7 | {medicoes["escopo_v7_percentual"]}; {medicoes["escopo_v7_mapeamento_pendente"]} células sem recorte por UF/município/ambiente; concluídas/aplicáveis {medicoes["escopo_v7_concluidas"]}/{medicoes["escopo_v7_aplicaveis"]}, {medicoes["escopo_v7_na"]} N/A oficiais |

Cobertura de linha e ramo é piso de configuração (`fail_under = 100`, `branch = true`): o gate reprova
se cair. O número não é medido aqui porque uma segunda execução da suíte dentro do gate custaria minutos
sem mudar a decisão — a verificação de cobertura é a própria suíte.

## Como ler o estado

O estado por capacidade vive em **[`docs/MATRIZ-CAPACIDADES.md`](MATRIZ-CAPACIDADES.md)**, gerado por
`scripts/gerar_matriz.py`, com três dimensões independentes por célula: **implementação**, **validação** e
**dependência**. Esta página resume por documento — ela não repete a classificação de cada capacidade, para
não existirem duas verdades.

| Dimensão | Valores |
|---|---|
| Implementação | `NOT_STARTED`, `IMPLEMENTATION_PENDING`, `IN_PROGRESS`, `IMPLEMENTED`, `NOT_APPLICABLE` |
| Validação | `NONE`, `TESTED_LOCAL`, `TESTED_INTEGRATION`, `HOMOLOGATED`, `PRODUCTION_VALIDATED` |
| Dependência | `NONE`, `CERTIFICADO_A1`, `CREDENCIAMENTO`, `CSC`, `CSRT`, `CREDENCIAL_MUNICIPAL`, `CONTRATO_MUNICIPAL`, `CONTRATO_EXTERNO`, `CONTRATO_SERPRO`, `FONTE_OFICIAL_INDISPONIVEL`, `AUTORIZACAO_DO_DONO`, `OUTRA_DEPENDENCIA` |

Regra que a matriz faz valer: **falta de código é `NOT_STARTED` com dependência `NONE`**, nunca bloqueio
externo. `HOMOLOGATED` exige protocolo real; `NOT_APPLICABLE` exige fonte que dispense a capacidade.

## Resumo por documento

| Documento/domínio | Células | Implementadas | Em andamento | Não iniciadas | Homologadas |
|---|---|---|---|---|---|
{chr(10).join(resumo)}

## Tabelas fiscais oficiais

Dado de referência carregado do pacote, com a procedência em `sources/manifest.yaml`. Nenhuma
dessas tabelas é digitada à mão: as três ausentes (NCM, NBS como tabela e CEST) entraram por
script de extração sobre arquivo oficial, com `sha256` da origem gravado no JSON gerado.

| Tabela | Estado e prova | Procedência |
|---|---|---|
{chr(10).join(linhas_tabelas)}

**Limite honesto do CEST:** não existe tabela CEST em formato de máquina publicada pelo governo —
a extração vem do HTML do Convênio ICMS 142/2018, e item marcado `REVOGADO` na origem não conta
como vigente. Quem precisar de CEST por UF para MVA/PMPF continua sem fonte oficial estruturada.

## Reforma tributária (IBS/CBS)

Seção separada do resumo por documento de propósito: o grupo `IBSCBS` não é capacidade do leiaute 4.00 — é
acréscimo da reforma, e o que o repositório prova é apenas que o leiaute presente o **permite**
(`minOccurs="0"`), não que alguma competência o **exija**.

| Documento | Estado |
|---|---|
{chr(10).join(linhas_reforma)}

**NF-e, em detalhe:** os dois níveis estão fechados. As **alíquotas** que a LC 214/2025 fixa em número estão em
`app/tributario/reforma.py` (CBS 0,9% em 2026, art. 346; IBS 0,1% estadual em 2026, art. 343, e 0,05% + 0,05% em
2027 e 2028, art. 344), com recusa declarada onde a lei delega ao Senado (art. 18, §8º). A CBS de 2027 (10,4%) e o
redutor de compras governamentais (39,7%) vêm das tabelas do Portal da NF-e, em `app/tributario/aliquotas_publicadas.py`; o
início da incidência (01/03/2027), do comunicado conjunto RFB/CGIBS de 23/12/2026, em `app/tributario/incidencia.py`. O cálculo por item sai em
`POST /v1/tributario/regime/calcular` (grupo `IBSCBS` com CST 000 e cClassTrib 000001 da IT 2025.002 v1.80). O **grupo XML** é gerado por `app/nfe/reforma.py` e o XML assinado **passa no
`nfe_v4.00.xsd`** — provado em `tests/test_nfe_reforma.py`. O que o motor **não** escolhe é `CST` e `cClassTrib`:
são códigos de tabela da NT 2025.002 e vêm do chamador. O XSD só valida o formato; o motor os confere nas tabelas
oficiais na data de emissão (`app/rtc/nfe.py`, `tests/test_rtc_documentos.py`). O pacote oficial (PL 010h v1.03) está em
`sources/` com sha256.

## O que um `PASS` **não** diz

- **Não diz que a SEFAZ aceita.** Aceitação é homologação: exige credencial, certificado do emitente e
  ambiente do autorizador. O único caso real é o da linha `NFS-e nacional` → transmissão, em Produção
  Restrita, e está registrado como `PARTIAL` porque Produção (`tpAmb=1`) nunca foi exercitada.
- **Não diz que o leiaute é o vigente.** O corte da NT 009 (`leiaute()` em `app/nfse/constants.py`) muda a
  produção em 2026-12-01; os testes de relógio cobrem o corte, não a publicação da SEFAZ.
- **Não diz que existe PDF assinado.** DANFSe/DANFE/DACTE/DAMDFE são representação; não criam obrigação.
- **Não diz que há pentest.** Isolamento entre tenants tem teste; auditoria adversarial externa não houve.

## Bloqueios externos (o que destrava cada um)

| Bloqueio | Destrava com |
|---|---|
| Transmissão de NF-e / CT-e / MDF-e | credenciamento do emitente na SEFAZ da UF |
| NFC-e (transmissão/autorização) | credenciamento/contrato oficial da UF e parâmetros vigentes de QR Code e contingência |
| NFS-e municipal | contrato, URL e leiaute oficial do município |
| Representação por procuração | modelo com CNPJ do emitente separado do certificado |
| Guias MAN/DNA/DAS | credenciamento por prefeitura/estado e fonte oficial do layout |
| Contingência (NF-e SVC/EPEC, NFC-e, CT-e, CT-e OS e MDF-e off-line) | credenciamento na SEFAZ/SVC/AN para homologar |
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gera docs/ESTADO.md medindo o estado real.")
    parser.add_argument("--check", action="store_true", help="compara sem gravar")
    args = parser.parse_args(argv)

    try:
        medicoes = medir_estrutura()
        testes = medir_testes()
        conteudo = montar(medicoes, testes)
    except ErroDeMedicao as exc:
        print(f"erro de medição: {exc}", file=sys.stderr)
        return 2

    if args.check:
        atual = DESTINO.read_text(encoding="utf-8") if DESTINO.is_file() else ""
        if not atual:
            print(
                "docs/ESTADO.md não existe; rode `python -m scripts.gerar_estado`", file=sys.stderr
            )
            return 1

        # Commit e data são bookkeeping: o SHA muda ao commitar a própria página e a data muda à
        # meia-noite, então compará-los faria o gate reprovar sem nenhuma mudança de medição. O que
        # `--check` compara é o conteúdo medido. A integridade do commit registrado é verificada
        # à parte: ele precisa ser ancestral de HEAD (se não for, houve reescrita de histórico e a
        # página deixou de descrever esta árvore).
        padrao = re.compile(r"^\| (Commit|Data da medição) \|.*$", re.MULTILINE)
        if padrao.sub("", atual) != padrao.sub("", conteudo):
            print(
                "estado divergiu do medido — rode `python -m scripts.gerar_estado`",
                file=sys.stderr,
            )
            return 1

        registrado = re.search(r"Commit \| `([0-9a-f]{7,40})`", atual)
        if registrado is None:
            print("não achei o commit registrado na página", file=sys.stderr)
            return 1
        ancestral = subprocess.run(
            ["git", "merge-base", "--is-ancestor", registrado.group(1), "HEAD"],
            cwd=RAIZ,
            check=False,
            capture_output=True,
        )
        if ancestral.returncode != 0:
            print(
                f"o commit registrado ({registrado.group(1)}) não é ancestral de HEAD: "
                "o histórico deste checkout diverge do que a página descreve",
                file=sys.stderr,
            )
            return 1

        print("estado em dia")
        return 0

    DESTINO.parent.mkdir(parents=True, exist_ok=True)
    DESTINO.write_text(conteudo, encoding="utf-8")
    print(f"estado gravado: {DESTINO.relative_to(RAIZ)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
