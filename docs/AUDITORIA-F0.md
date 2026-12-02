# Auditoria F0 — o que existe, o que falta e o que muda

> **Data:** 2026-12-02 · **Commit auditado:** `69cf3ba` · **Agente:** DSH
> **Método:** comando e leitura de código, não memória. Cada achado traz `arquivo:linha` ou comando.
> **Escopo:** arquitetura, código, Git, API, banco/migrations, workers, certificados, criptografia,
> authn/authz, multitenancy, adaptadores fiscais, XSD e procedência, regras tributárias, testes, docs,
> dependências, Docker, cliente TS, integrações DZ23/Brizu.

## 1. Medição de partida

| Medida | Valor | Comando |
|---|---|---|
| Testes coletados | 2.677 | `pytest --collect-only -q` |
| Cobertura linha/ramo | 100% (11.512 statements, 2.394 ramos) | `pytest --cov=app --cov=src/notasbr` |
| Gate | 10/10 | `python -m scripts.check_ci` |
| Demo ponta a ponta | 20/20 | `python -m scripts.demo_e2e` |
| Rotas | 68 | `docs/ESTADO.md` |
| Fontes oficiais com sha256 | 17 | `sources/manifest.yaml` |
| Migrations | head `0015` | `alembic heads` |
| Versão publicada | `notasbr 0.6.0` | PyPI |

## 2. Classificação por área

Legenda: **E** existente e utilizável · **I** incompleto · **A** ausente · **D** duplicado ·
**C** incorreto (faz o que não deveria).

### 2.1 Núcleo fiscal

| Área | Classe | Evidência | Comentário |
|---|---|---|---|
| NFS-e nacional (DPS → assinatura → SEFIN → consulta → cancelamento → DANFSe) | **E** | `app/nfse/servico.py`, `docs/REFERENCIAS.md` §15 | Uma autorização real em Produção Restrita (`cStat 100`) |
| NF-e geração + assinatura + XSD | **E** | `app/nfe/gerador.py`, `app/nfe/pedido.py`, `tests/test_nfe_pedido.py` | XML valida no XSD 4.00 versionado |
| NF-e transmissão | **A** | nenhuma rota chama `app/nfe/soap.py`/`transporte.py` | Módulos existem, não ligados a rota |
| NF-e eventos (cancelamento, CC-e, inutilização, manifestação) | **A** | `app/api/v1/nfe.py` só tem `/gerar` | — |
| NF-e DF-e (distribuição) | **A** | — | ADN implementado só para NFS-e |
| CT-e / MDF-e geração + assinatura | **E** | `app/cte/`, `app/mdfe/`, rotas `/v1/transportes/*` | `app/cte/transmissao.py` (32 linhas) e `app/mdfe/transmissao.py` (27) são esqueleto |
| CT-e / MDF-e transmissão e eventos | **A** | idem | — |
| NFC-e | **A** | `app/nfe/base.py` fixa `mod="55"`; `NFCE_NAO_SUPORTADA` no catálogo | Nenhum código de QR/CSC |
| NFS-e municipal (ABRASF) | **A** | sem cliente SOAP municipal | `docs/DOCUMENTOS-FISCAIS.md` registra |
| Reforma tributária (IBS/CBS/IS) no XML | **I** | `app/nfe/reforma.py` recusa por falta de PL com hash | Motor de simulação existe (`/v1/tax/simular`) |
| Tabelas fiscais (NCM/NBS/CEST/cClassTrib/IBGE) | **E** | `app/tax/`, `sources/manifest.yaml` | 15.157 NCM, 1.208 NBS, 1.004 CEST vigentes |
| Motor tributário (CSOSN/ST/DIFAL/IPI/PIS/COFINS) | **A** | — | Só simulação de IBS/CBS |

### 2.2 Plataforma

| Área | Classe | Evidência | Comentário |
|---|---|---|---|
| Multi-tenant por API key | **E** | `app/api/deps.py`, testes de isolamento | `tenant_id` nunca vem do corpo |
| Escopos de chave | **I** | `app/api/v1/tenants.py` | `[]` nega, `null` é legado amplo — risco C2 |
| Idempotência | **E** | `app/core/idempotencia.py`, `tests/test_concorrencia_numeracao.py` | Trava por `(tenant, chave)` e numeração atômica no banco |
| Rate limiting | **I** | `app/core/ratelimit.py` | Verificar fail-open e concorrência multiprocesso (C2) |
| Auth administrativa | **I** | `docs/adr/0001-admin-auth.md` | Token estático por env; dívida declarada |
| Worker / DLQ | **E** | `app/worker/`, `/v1/admin/dlq/*` | Replay com admin |
| Webhooks HMAC | **E** | `app/webhooks/`, `examples/webhook_verificacao.py` | Janela 300 s, tempo constante |
| Migrations | **E** | `alembic/versions/`, teste upgrade→downgrade→upgrade | Head `0015` |
| Cofre A1 (AES-256-GCM) | **E** | `app/certificates/cofre.py` | Chave mestra por env |
| Cliente TypeScript | **I** | `clients/typescript/` | Cobre rotas de integração, não todas as 68 |
| API pública /v1 | **E** | 68 rotas, `openapi.json` gerado | Contrato DZ23 em `docs/integrations/dz23.md` |
| Frontend / painel | **A** | — | F8 |
| SaaS (planos, cobrança, admin master) | **A** | — | F14 |
| Observabilidade (métricas, traces) | **I** | `docs/adr/0003-traces.md` | Sem OpenTelemetry ligado |
| Infra multi-arch, backup/restore, DR | **I** | `Dockerfile`, `docker-compose.yml` | Sem S3, sem ensaio de restore |

### 2.3 Segurança (baseline C1)

| Controle | Classe | Evidência |
|---|---|---|
| Varredura de segredos no CI | **E** | `scripts/verificar_segredos.py`, checagem `segredos` |
| SAST | **A** | nenhum workflow roda análise estática de segurança |
| Auditoria de dependências no CI | **A** | `pip check` no gate; `pip-audit` fora (ADR 0002 exige justificativa) |
| SBOM | **A** | — |
| Parser XML endurecido (sem DTD) | **E** | `app/nfe/*`, testes de `DOCTYPE` |
| Assinatura resistente a XSW | **I** | validação por `Id` + digest; falta teste adversarial de wrapping |
| Autorização por rota (teste) | **I** | coberto em parte por `tests/test_catalogo_erros.py` |
| IDOR entre tenants | **E** | testes de isolamento |
| SSRF (URL de autorizador) | **E** | tabela `webservices_sefaz` + allowlist de host |
| Segredo em log | **I** | sem teste global "nenhum segredo em log" |
| Admin master sem chave privada | **I** | hoje não há admin master (F14); cofre já não expõe PFX |
| Auditoria append-only | **I** | `audit_log` existe; cobertura de ações administrativas parcial |

## 3. Achados que mudam com o novo objetivo

1. **Transmissão deixa de ser escopo negativo.** `docs/ESCOPO-NEGATIVO.md` dizia "autorização em produção
   real fora de escopo" e "transmissão bloqueada por credenciamento". Pelo novo objetivo, transmissão é
   **escopo do produto**; a credencial continua sendo dependência do dono, mas o **código** tem de existir e
   ser testado até `TESTED_INTEGRATION` com transporte falso e respostas reais de leiaute.
2. **Capacidade ausente não é bloqueio externo.** NFC-e, eventos de NF-e, contingência e DF-e estavam
   classificados como `BLOCKED` (que sugeria dependência externa). Na matriz nova são
   `NOT_STARTED` + dependência `NONE`, porque o que falta é **código**, não credencial.
3. **`BLOCKED` deixa de existir como estado de célula.** Passa a haver três dimensões independentes
   (implementação, validação, dependência), por exigência do objetivo.
4. **Cobertura de teste não é cobertura fiscal.** 100% de linha/ramo convive com 21 células sem
   implementação. O relatório passa a separar as três coberturas.

## 4. Riscos conhecidos (C2) e onde serão tratados

| Risco | Evidência | Fase |
|---|---|---|
| Escopos legados amplos (`null` = tudo) | `app/api/v1/tenants.py` | F1 (antes de expor transmissão) |
| Rate limiting fail-open / multiprocesso | `app/core/ratelimit.py` | F1 |
| Concorrência de numeração | resolvida no banco (`UPDATE … RETURNING`), testada | F1 (estender a NF-e/CT-e/MDF-e) |
| Auth administrativa estática | `docs/adr/0001-admin-auth.md` | F7 (substituição definitiva) |
| Ausência de SAST/SBOM/pip-audit no CI | `.github/workflows/ci.yml` | F0 (baseline) e F7 (aprofundado) |

## 5. Duplicações e dívidas documentais

| Item | Situação | Ação |
|---|---|---|
| `docs/ESTADO.md` (matriz atual, 1 dimensão) | gerado por `scripts/gerar_estado.py` | evolui para a matriz de 3 dimensões (B1) |
| `docs/MATRIZ-COBERTURA.md`, `docs/PAINEL.md` | visões parciais do mesmo estado | consolidar; não manter três verdades |
| `docs/auditoria_inicial.md` | histórico de 2026-11 | marcado como histórico; não é fonte de estado |
| `docs/RELATORIO-FINAL.md` | descreve a entrega anterior | passa a histórico |
| `docs/DOCUMENTOS-FISCAIS.md` vs `docs/CATALOGO-FISCAL.md` | sobreposição | definir dono de cada um na F1 |

## 6. O que **não** foi verificado nesta auditoria

- Comportamento sob carga real (só testes de concorrência pontuais) — F15.
- Resistência a XSW com payload adversarial — F7.
- Restore de backup e rollback de deploy — F13.
- Nenhuma chamada a autorizador real foi feita nesta auditoria (A5/A6 respeitados).

## 7. Próximos passos do F0

1. ADR que substitui a ADR-001 (mudança formal de objetivo).
2. `docs/ESCOPO-NEGATIVO.md` revisado.
3. Matriz de três dimensões gerada por script + `docs/RASTREABILIDADE.md`.
4. `docs/SEGURANCA/AMEACAS.md` e SAST/SBOM no CI.
5. `docs/CONTINUIDADE.md` e `docs/DEPENDENCIAS-DO-DONO.md`.
6. Limpeza de artefatos e `.gitignore` (feito neste commit: `pip-*`, `*.log`, `resultado.xml`).
