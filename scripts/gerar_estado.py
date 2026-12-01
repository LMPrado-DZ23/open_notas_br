"""Gera `docs/ESTADO.md`: a página única de estado do projeto.

Regra desta página: **medição ou recusa**. Se a contagem de testes, as rotas ou qualquer evidência
citada não puder ser medida/lida, o gerador aborta em vez de gravar um número plausível. Foi o defeito
que o gerador do painel já corrigiu uma vez (gravou `Testes: 0` quando o regex não casou).

A matriz por documento é **dado deste arquivo**, não prosa espalhada em quatro documentos. Cada célula
carrega estado (`PASS` / `PARTIAL` / `NOT_TESTED` / `BLOCKED`) e uma referência:

- caminho de teste ou de documento **que precisa existir** — o gerador falha se sumir;
- ou `motivo: ...`, quando o estado é `BLOCKED` / `NOT_TESTED` por falta de fonte, credencial ou código.

Assim, uma promessa antiga não sobrevive: basta o teste ser apagado para a página deixar de ser gerável.

Uso:
    python -m scripts.gerar_estado            # mede e grava docs/ESTADO.md
    python -m scripts.gerar_estado --check    # mede e compara, sem gravar (sai 1 se divergir)
"""

from __future__ import annotations

import argparse
import pathlib
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import date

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


COLUNAS = (
    "geração",
    "XSD",
    "assinatura",
    "transmissão",
    "consulta",
    "eventos",
    "contingência",
    "PDF",
)

#: Matriz por documento. Fonte do estado fiscal do projeto — o resto da documentação aponta para cá.
MATRIZ: dict[str, dict[str, Celula]] = {
    "NFS-e nacional": {
        "geração": Celula(PASS, "tests/test_nfse_dps.py"),
        "XSD": Celula(PASS, "tests/test_leiaute_nt009_guard.py"),
        "assinatura": Celula(PASS, "tests/test_nfse_assinatura_rps.py"),
        "transmissão": Celula(
            PARTIAL,
            "motivo: uma NFS-e autorizada em Produção Restrita (25/11/2026, cStat 100, "
            "docs/REFERENCIAS.md §15); Produção tpAmb=1 nunca exercitada e proibida",
        ),
        "consulta": Celula(PASS, "tests/test_nfse_servico.py"),
        "eventos": Celula(PASS, "tests/test_evento_cancelamento.py"),
        "contingência": Celula(
            BLOCKED, "motivo: o padrão nacional da NFS-e não prevê contingência"
        ),
        "PDF": Celula(PASS, "tests/test_danfse.py"),
    },
    "NFS-e municipal (ABRASF)": {
        "geração": Celula(PASS, "tests/test_nfse_drivers_abrasf.py"),
        "XSD": Celula(BLOCKED, "motivo: não há XSD oficial por município em sources/"),
        "assinatura": Celula(PASS, "tests/test_nfse_driver_assinatura.py"),
        "transmissão": Celula(
            BLOCKED, "motivo: não existe cliente SOAP municipal (transporte falso)"
        ),
        "consulta": Celula(
            BLOCKED, "motivo: sem cliente SOAP municipal e sem contrato por município"
        ),
        "eventos": Celula(BLOCKED, "motivo: depende do cliente SOAP municipal"),
        "contingência": Celula(BLOCKED, "motivo: sem leiaute municipal com fonte oficial"),
        "PDF": Celula(NOT_TESTED, "motivo: DANFSe municipal não tem fonte de layout oficial"),
    },
    "NF-e": {
        "geração": Celula(PASS, "tests/test_nfe_gerador.py"),
        "XSD": Celula(PASS, "tests/test_schemas_integridade.py"),
        "assinatura": Celula(PASS, "tests/test_assinatura_modulos.py"),
        "transmissão": Celula(
            BLOCKED,
            "motivo: credenciamento na SEFAZ da UF; módulo testado e sem rota que transmita",
        ),
        "consulta": Celula(
            PARTIAL,
            "motivo: cStat 107 real medido em GO/ES/SC/TO/MT (REFERENCIAS §31), por script; "
            "a rota /v1/transportes/status cobre apenas CT-e e MDF-e",
        ),
        "eventos": Celula(
            BLOCKED, "motivo: cancelamento/CC-e/inutilização dependem de credenciamento"
        ),
        "contingência": Celula(BLOCKED, "motivo: SVC/EPEC não implementados"),
        "PDF": Celula(PASS, "tests/test_danfe.py"),
    },
    "NFC-e": {
        "geração": Celula(
            BLOCKED, "motivo: app/nfe/gerador.py fixa mod=55; sem QR Code/CSC não há XML válido"
        ),
        "XSD": Celula(BLOCKED, "motivo: mesma razão da geração"),
        "assinatura": Celula(BLOCKED, "motivo: não há XML de NFC-e para assinar"),
        "transmissão": Celula(BLOCKED, "motivo: CSC/idToken é do contribuinte, por UF"),
        "consulta": Celula(BLOCKED, "motivo: depende de CSC por UF"),
        "eventos": Celula(BLOCKED, "motivo: depende de CSC por UF"),
        "contingência": Celula(
            BLOCKED, "motivo: contingência definida pela UF, sem fonte no repositório"
        ),
        "PDF": Celula(PASS, "tests/test_cupom_dacte.py"),
    },
    "CT-e": {
        "geração": Celula(PASS, "tests/test_cte_gerador.py"),
        "XSD": Celula(PASS, "tests/test_cte_schema.py"),
        "assinatura": Celula(PASS, "tests/test_assinatura_modulos.py"),
        "transmissão": Celula(
            BLOCKED,
            "motivo: POST /v1/transportes/cte assina, valida e devolve o XML — não transmite "
            "(docs/integrations/sefaz-go.md)",
        ),
        "consulta": Celula(PASS, "tests/test_rota_transportes_status.py"),
        "eventos": Celula(PARTIAL, "tests/test_cte_evento.py"),
        "contingência": Celula(BLOCKED, "motivo: não implementada"),
        "PDF": Celula(PASS, "tests/test_cupom_dacte.py"),
    },
    "MDF-e": {
        "geração": Celula(PASS, "tests/test_mdfe_gerador.py"),
        "XSD": Celula(PASS, "tests/test_mdfe_schema.py"),
        "assinatura": Celula(PASS, "tests/test_assinatura_modulos.py"),
        "transmissão": Celula(
            BLOCKED,
            "motivo: POST /v1/transportes/mdfe assina, valida e devolve o XML — não transmite "
            "(docs/integrations/sefaz-go.md)",
        ),
        "consulta": Celula(PASS, "tests/test_rota_transportes_status.py"),
        "eventos": Celula(BLOCKED, "motivo: encerramento/eventos dependem de credenciamento"),
        "contingência": Celula(BLOCKED, "motivo: não implementada"),
        "PDF": Celula(PASS, "tests/test_damdfe.py"),
    },
}


#: Reforma tributária (IBS/CBS) por documento. Coluna própria porque não é capacidade do leiaute 4.00:
#: é um grupo novo que o leiaute presente PERMITE e cuja obrigatoriedade não está provada no repositório.
REFORMA: dict[str, Celula] = {
    "NF-e": Celula(BLOCKED, "tests/test_nfe_reforma_sem_fonte.py"),
    "NFS-e nacional": Celula(PASS, "tests/test_leiaute_nt009_guard.py"),
    "NFS-e municipal": Celula(BLOCKED, "motivo: sem leiaute municipal com fonte oficial"),
    "NFC-e": Celula(BLOCKED, "motivo: sem CSC e sem leiaute próprio"),
    "CT-e": Celula(BLOCKED, "motivo: sem PL de CT-e com fonte oficial em sources/"),
    "MDF-e": Celula(BLOCKED, "motivo: sem PL de MDF-e com fonte oficial em sources/"),
}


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
        Celula(PASS, "tests/test_tax_rtc.py"),
        "168 linhas / 155 códigos, vigências 2026 e 2027 — calculadora RTC da Receita",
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

    rotas = len(criar_app().openapi()["paths"])
    migrations = sorted(p.name for p in (RAIZ / "alembic" / "versions").glob("*.py"))
    if not rotas or not migrations:
        raise ErroDeMedicao("rotas ou migrations não medidas")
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
        "head": migrations[-1].split("_")[0],
    }


def _celula(celula: Celula) -> str:
    if celula.ref.startswith("motivo:"):
        texto = celula.ref[len("motivo:") :].strip()
    else:
        texto = f"`{celula.ref}`"
    return f"**{celula.estado}** — {texto}"


def montar(medicoes: dict[str, str | int], testes: int) -> str:
    totais = {estado: 0 for estado in (PASS, PARTIAL, NOT_TESTED, BLOCKED)}
    for documento in MATRIZ.values():
        for celula in documento.values():
            totais[celula.estado] += 1

    linhas_tabelas = [
        f"| **{nome}** | {_celula(celula)} | {procedencia} |"
        for nome, (celula, procedencia) in TABELAS.items()
    ]

    linhas_reforma = [f"| **{nome}** | {_celula(celula)} |" for nome, celula in REFORMA.items()]

    linhas_matriz = []
    for nome, colunas in MATRIZ.items():
        celulas = " | ".join(_celula(colunas[coluna]) for coluna in COLUNAS)
        linhas_matriz.append(f"| **{nome}** | {celulas} |")

    return f"""# Estado do projeto

> Gerado por `python -m scripts.gerar_estado`. **Não editar à mão** — o gate
> reprova (`scripts.gerar_estado --check`) quando este arquivo diverge do que o código mede.

Este é o **único artefato de estado atual** do projeto. `README.md`, `docs/PAINEL.md`, o bloco de
go-live de `docs/ROADMAP.md` e os próximos passos de `docs/RELATORIO-FINAL.md` apontam para cá.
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

Cobertura de linha e ramo é piso de configuração (`fail_under = 100`, `branch = true`): o gate reprova
se cair. O número não é medido aqui porque uma segunda execução da suíte dentro do gate custaria minutos
sem mudar a decisão — a verificação de cobertura é a própria suíte.

## Como ler a matriz

| Estado | Significa |
|---|---|
| `PASS` | existe, tem teste que falha se a regra quebrar, e a fonte está no repositório |
| `PARTIAL` | funciona no caminho exercitado, mas falta um pedaço declarado na própria célula |
| `NOT_TESTED` | existe código, não existe prova; a célula diz o que falta |
| `BLOCKED` | depende de fonte oficial, credencial ou leiaute que não está no repositório |

Cada célula cita o teste que a sustenta **ou** o motivo do bloqueio. O gerador confere que o caminho
citado existe: apagar o teste quebra a geração da página, não só a suíte.

## Matriz por documento

| Documento | {(" | ".join(COLUNAS))} |
|---|{"|".join(["---"] * len(COLUNAS))}|
{chr(10).join(linhas_matriz)}

**Totais das {sum(totais.values())} células:** {", ".join(f"{estado} {qtd}" for estado, qtd in totais.items())}.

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

Coluna separada da matriz acima de propósito: o grupo `IBSCBS` não é capacidade do leiaute 4.00 — é
acréscimo da reforma, e o que o repositório prova é apenas que o leiaute presente o **permite**
(`minOccurs="0"`), não que alguma competência o **exija**.

| Documento | Estado |
|---|---|
{chr(10).join(linhas_reforma)}

**NF-e, em detalhe:** emitir com IBS/CBS é recusado por `app/nfe/reforma.py` com mensagem que cita
`tests/fixtures/schemas/nfe-4.00/leiauteNFe_v4.00.xsd:5251` e a falta do pacote oficial do PL em
`sources/manifest.yaml`. Quando o pacote entrar com hash, a recusa vira emissão validada contra o XSD — e
o teste `tests/test_nfe_reforma_sem_fonte.py` passa a exigir o grupo em vez da recusa.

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
| NFC-e | CSC/`idToken` da UF, QR Code e contingência definidos por ela |
| NFS-e municipal | contrato, URL e leiaute oficial do município |
| Representação por procuração | modelo com CNPJ do emitente separado do certificado |
| Guias MAN/DNA/DAS | credenciamento por prefeitura/estado e fonte oficial do layout |
| Contingência (SVC/EPEC e equivalentes) | fonte oficial vigente por documento |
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
