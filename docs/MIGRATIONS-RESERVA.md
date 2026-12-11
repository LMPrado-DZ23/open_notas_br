# Reserva de migrations

> Regra (E4): **uma migration por vez**, com número reservado aqui **antes** de começar, e rebase obrigatório
> se `main` andar. Mexer em `alembic/versions/` dentro de um PR que não reservou a numeração é motivo de
> bloqueio no review — dois PRs com `revision` igual quebram a cadeia.

## Reservas ativas

| Número | Assunto | Branch / PR | Autor | Data |
|---|---|---|---|---|
| `0016` | Numeração de NF-e por `tenant + série + modelo` (trava transacional de emissão) | `feat/f1-numeracao-nfe` | DSH | 2026-12-02 |
| `0017` | Auditoria append-only (`auditoria_eventos`) com trigger que recusa UPDATE/DELETE | `feat/f1-auditoria` | DSH | 2026-12-02 |
| `0018` | Eventos de NF-e (`nfe_eventos`): cancelamento e carta de correção vinculados ao documento | `feat/f2-eventos-transmissao` | DSH | 2026-12-02 |
| `0019` | Inutilizações de numeração (`nfe_inutilizacoes`) com faixa única por emitente/série | `feat/f2-inutilizacao-rota` | DSH | 2026-12-02 |
| `0020` | DF-e recebidos (`dfe_documentos`, único por tenant+NSU) e controle de NSU (`dfe_controle`) | `feat/f19-dfe-persistencia` |
| `0021` | Manifestações do destinatário (`nfe_manifestacoes`), únicas por tenant+chave+tipo+sequência | `feat/f19-manifestacao-rota` |
| `0022` | Eventos RTC da reforma na NF-e (`nfe_eventos_rtc`), únicos por tenant+chave+tipo+sequência | `feat/f6-eventos-rtc-servico` | dsh | 2026-12-04 |
| `0023` | Identidade e RBAC: `usuarios`, `papeis`, `permissoes`, `usuario_papeis`, `sessoes`, `autenticadores_mfa` | `feat/f7-rbac-identidade` | dsh | 2026-12-04 |

## Convenções

- `revision` = quatro dígitos (`0016`), `down_revision` = o head anterior (`0015`).
- Toda migration tem `downgrade()` funcional e teste `upgrade → downgrade → upgrade`
  (`tests/test_migration_roundtrip.py`, no banco dedicado `notasbr_migracoes`).
- Tabela nova: colunas NOT NULL com `server_default` ou preenchidas na mesma migration; nada de default
  "provisório" que fique para sempre.
- Índice/constraint com nome explícito, seguindo a convenção de `alembic` do projeto.
- PR que adiciona migration **regenera** `docs/ESTADO.md` no mesmo PR (o gate compara).

## Histórico

| Data | Mudança |
|---|---|
| 2026-12-02 | arquivo criado; `0016` reservado para a numeração de NF-e |

- **0024** — `procuracoes` (ADR-016, representação por procuração). Reservada e aplicada em 2026-12-04.
- **0025** — `tenant_fiscal_configs.cnpj_prestador` (ADR-016: quem responde ≠ quem assina). 2026-12-04.
- **0035** — `webservices_sefaz`: CHECK `ck_webservices_sefaz_modelo` aceita `67` (endpoints do CT-e OS). Branch `claude/cte-os-67` (PR #166), 2026-12-10.
- **0036** — MDF-e: `fiscal_documents.encerrado_em` (com a data do primeiro encerramento aceito) e `dfe_distribuicao_controle`/`dfe_distribuicao_documentos` (distribuição DF-e por tenant + documento + CNPJ interessado + ambiente). Branch `claude/mdfe-completo` (PR #173), 2026-12-10.
- **0037** — `inutilizacoes_v2` (contrato v2, ONB-042: inutilização idempotente por referência, ligada a `nfe_inutilizacoes`). Branch `worktree-agent-a0a666d3ff71112e9`, 2026-12-10. Renumerada de 0036 para 0037 porque a 0036 ficou com o MDF-e (`0036_mdfe_encerrado_e_distribuicao_dfe`).
- **0038** — `credenciais_nfce` (CSC/idToken selados por tenant+UF+ambiente, ONB-073) e `tenants.producao_modelos` (produção do v2 por modelo, ONB-070/074). Mesma branch, 2026-12-10. Renumerada de 0037 para 0038 junto com a anterior; inclui também as colunas da rotação do segredo de webhook.
