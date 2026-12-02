# Continuidade — onde o projeto está e como retomar

> Documento de handoff vivo. **PLANO.md** é intenção; **docs/ESTADO.md** (e a matriz de capacidades) é
> estado medido; este arquivo diz **o que fazer agora**. Atualizar ao fim de cada fase.
>
> Última atualização: **2026-12-02** · Agente: **DSH** · Commit: `69cf3ba` + F0 em curso.

## 1. Fase atual

**F0 — Auditoria inicial, reorientação e fundações.** Em andamento.

| Entregável do F0 | Estado |
|---|---|
| Relatório de auditoria (`docs/AUDITORIA-F0.md`) | ✅ escrito |
| ADR substituindo a ADR-001 (`docs/DECISOES.md` → ADR-008) | ✅ |
| Revisão do escopo negativo (`docs/ESCOPO-NEGATIVO.md`) | ✅ |
| `docs/DEPENDENCIAS-DO-DONO.md` | ✅ |
| `docs/CONTINUIDADE.md` (este) | ✅ |
| Limpeza de artefatos + `.gitignore` | ✅ (`pip-*`, `*.log`, `resultado.xml`) |
| Modelo de ameaças (`docs/SEGURANCA/AMEACAS.md`) | ✅ |
| Matriz de 3 dimensões gerada por script (B1) | ✅ 102 células, gate `--check` |
| `docs/RASTREABILIDADE.md` gerada (B2) | ✅ 15 requisitos, gate `--check` |
| SAST + SBOM no CI (C1) | ⬜ |
| Relatório separando cobertura de teste × funcional × fiscal (B3) | ⬜ |

## 2. Próxima tarefa (ordem exata)

1. **B3 — três coberturas**: relatório separando cobertura de linha/ramo, cobertura funcional (fluxos E2E)
   e cobertura fiscal (células da matriz). Hoje o gate só reporta a primeira.
2. **C1 — SAST e SBOM no CI**: `bandit`/regras S + `cyclonedx-py`; ADR nova porque é ferramenta nova
   (ADR 0002 exige justificativa).
3. **Unificar `docs/ESTADO.md` → matriz**: o ESTADO ainda é uma segunda verdade sobre capacidades;
   `gerar_estado` deve passar a derivar da matriz (ou ser aposentado com redirecionamento).
4. **XSW**: teste adversarial de XML Signature Wrapping no validador de assinatura (pode entrar em F1, mas
   a issue precisa existir antes de expor transmissão).
5. **F0 fecha** com gate verde e a tabela "antes → depois" (já na matriz).

## 3. Comandos do dia a dia

```powershell
# ambiente (Windows, PowerShell)
$env:PYTHONPATH="src;."
$env:DATABASE_URL="postgresql+asyncpg://notasbr:notasbr@localhost:55434/notasbr"

# gate (10 checagens)
& .venv\Scripts\python.exe -m scripts.check_ci

# demonstração ponta a ponta (20 verificações, sem rede)
& .venv\Scripts\python.exe -m scripts.demo_e2e

# suíte completa com cobertura
& .venv\Scripts\python.exe -m pytest -q --cov=app --cov=src/notasbr

# estado (nunca editar à mão)
& .venv\Scripts\python.exe -m scripts.gerar_estado
```

Docker: `docker compose up -d api worker postgres redis`. O serviço `migrate` do Compose usa
`DATABASE_URL` com `localhost` dentro do container e falha — subir o worker com `--no-deps` é o contorno
conhecido e está registrado como dívida.

## 4. Regras que não podem ser esquecidas

- **A6**: nunca `tpAmb=1` nem operação com custo sem autorização escrita do dono, por emitente e operação.
- **A4**: nada de alíquota/CFOP/CST/protocolo inventado; fonte oficial com hash em `sources/`.
- **A5**: autorização só com protocolo real persistido; mock não é evidência.
- **A2**: `/v1` do DZ23/Brizu não quebra; evolução incompatível só em `/v2`.
- Cobertura de linha e ramo permanece **100%**; proibido skip/xfail para passar gate.
- Um assunto por commit; sem force push em `main`; merge só com os dois checks `pass` registrados
  (`gh pr checks <n> --watch`).

## 5. Branches e PRs

- `main` = `69cf3ba` (release 0.6.0 publicada).
- F0 em branch própria (`feat/f0-*`), PR para `main`.
- Nenhum PR aberto no momento da escrita (fora o desta fase).

## 6. Onde está o conhecimento

| Assunto | Documento |
|---|---|
| O que pode e o que não pode | `docs/ESTADO.md` (matriz atual) e, a partir do F0, `docs/MATRIZ-CAPACIDADES.md` |
| Decisões | `docs/DECISOES.md` (ADR-001…008) + `docs/adr/` |
| Dependências do dono | `docs/DEPENDENCIAS-DO-DONO.md` |
| Segurança | `docs/SEGURANCA/AMEACAS.md`, `SECURITY.md` |
| Contrato DZ23 | `docs/integrations/dz23.md`, `docs/ENTREGA-DZ23.md` |
| Operação | `docs/runbooks/primeira-emissao-producao.md` |
| Histórico (não é estado) | `docs/auditoria_inicial.md`, `docs/RELATORIO-FINAL.md` |

## 7. Vault de memória

`C:\Users\lmpra\DZ23-Memoria` — handoffs em `50-handoffs/`, decisões em `10-decisoes/`.
Ao fim de cada fase: escrever handoff com front-matter (`tipo`, `data`, `agente`, `tags`), sem segredos.
