# Melhorias de produto open source

Registro do que foi feito nesta rodada, o que ficou pendente e por quê. Escrito para quem revisa o PR
e para quem assume o projeto depois.

**Branch:** `chore/open-source-readiness` · **Base:** `main` @ `8371040`
**Data:** 2026-11-29

---

## Fase 1 — Governança e comunidade

| Arquivo | Ação |
|---|---|
| `.github/CODE_OF_CONDUCT.md` | **novo** — Contributor Covenant v2.1, em português, com as quatro diretrizes de aplicação |
| `GOVERNANCE.md` | **novo** — modelo BDFL justificado pelo domínio fiscal, papéis, tabela de decisão, SemVer, sucessão |
| `.github/ISSUE_TEMPLATE/config.yml` | **novo** — issue em branco desabilitada; falha de segurança vai para o canal privado |
| `.github/ISSUE_TEMPLATE/bug_report.yml` | melhorado — ambiente, adaptador de SEFIN (mock × real), logs, confirmações |
| `.github/ISSUE_TEMPLATE/feature_request.yml` | melhorado — solução, alternativas, impacto em multi-tenancy e segurança |
| `.github/PULL_REQUEST_TEMPLATE.md` | renomeado (nome canônico) e melhorado — checklist de teste, docs, `check_ci`, compatibilidade |
| `CONTRIBUTING.md` | expandido de 47 para ~200 linhas — setup, gate, estilo, pastas, fluxo de PR, Conventional Commits |
| `SECURITY.md` | melhorado — tabela de versões, prazos de resposta, Advisories, limites reais |
| `README.md` | badges, seção **Production readiness** com riscos, seção Suporte |

## Fase 2 — Prontidão para produção

| Arquivo | Ação |
|---|---|
| `docs/ROADMAP.md` | resumo ✅/🚧/🎯 no topo (6 fases preservadas) + **Dívida técnica declarada** com números medidos |
| `docs/integrations/README.md` | **novo** — pré-requisitos comuns e tabela de erro 401/403/409/422/429/503 |
| `docs/integrations/sefaz-go.md` | **novo** — credenciamento, tabela `webservices_sefaz`, o que está pronto e o que é `BLOCKED` |
| `docs/integrations/melhor-envio.md` | **novo** — OAuth2, cotação, remoção de credencial, erros comuns |
| `docs/integrations/dz23.md` | **novo** — payload real (`evento_id`), idempotência, erros |
| `docs/integrations/brizu.md` | **novo** — payload real (`servico`, não `descricao`), idempotência |

## Fase 3 — CI/CD e release

| Arquivo | Ação |
|---|---|
| `release-please-config.json` | **novo** — release-type python, seções de changelog em português |
| `.release-please-manifest.json` | **novo** — ancorado em `0.2.0`, igual ao `pyproject.toml` |
| `.github/workflows/release-please.yml` | **novo** — com `bootstrap-sha`, para não reescrever o CHANGELOG histórico |
| `.github/dependabot.yml` | **novo** — semanal, agrupado (dev-tools, runtime, actions), pip + actions + docker |
| `pr.yml` | **não criado, de propósito** — `ci.yml` já roda `check_ci` em PR com cache |
| `pyproject.toml` (mypy strict) | **não alterado** — `mypy app --strict` dá **234 erros em 48 arquivos**; plano incremental no ROADMAP |

## Fase 4 — Developer experience

| Arquivo | Ação |
|---|---|
| `scripts/bootstrap_dev.sh` | **novo** — idempotente; pré-requisitos, `.env`, venv, deps, Compose, migrations, `check_ci` |
| `examples/quickstart.ipynb` | **novo** — 18 células; emissão, idempotência, DANFSe, cancelamento, com trava de adaptador |
| `examples/README.md` | **novo** — como rodar, o que foi validado, o que não prova |

## Fase 5 — Comunidade

| Arquivo | Ação |
|---|---|
| `docs/maintainers/enable_discussions.md` | **novo** — passo a passo na interface, categorias, critério de sucesso |
| `docs/maintainers/good_first_issues.md` | **novo** — 10 propostas, **nenhuma aberta** |
| `docs/maintainers/launch_checklist.md` | **novo** — bloqueadores, canais, regras de tom, 3 rascunhos de post |

## Fase 6 — Higiene

| Arquivo | Ação |
|---|---|
| `cov-alvos.txt`, `cov-global-r18b.txt`, `cov-global-verdadeira.txt` | **removidos** — dumps de cobertura versionados por engano |
| `.gitignore` | ampliado — `cov*.txt`, `resultado.xml`, `*.ipynb_checkpoints/`, `pip-build-env-*` |

---

## Correções de fato (não de forma)

Estes não são itens de "arrumação": eram afirmações erradas ou armadilhas reais.

1. **`SECURITY.md` mentia sobre rate limit.** Dizia "não há rate limiting por tenant; deve ser feito no
   proxy". O middleware **é** por tenant autenticado (`app/core/middleware_ratelimit.py:1-8`). A limitação
   real é ser **fail-open** quando o Redis cai — agora escrita assim.

2. **Afirmei que o e-mail de segurança estava no `CITATION.cff`.** Não está. Corrigi antes do commit para
   declarar que **não há e-mail publicado**, em vez de deixar um link bonito e falso.

3. **O README tinha números vencidos** (10.919 statements / 2.298 ramos) e duas linhas sobre cobertura.
   Corrigidos para 10.965 / 2.304 e fundidos.

4. **`bootstrap_dev.sh` ia quebrar certificados.** Minha primeira versão gerava `MASTER_ENCRYPTION_KEY`
   em `.env` existente — isso tornaria ilegíveis os certificados já selados no banco (422 sem causa
   aparente). Agora só gera em `.env` recém-criado, e avisa nos outros casos.

5. **O notebook ia falhar em três pontos.** Executá-lo revelou: upload de certificado exige `apelido`;
   cancelamento usa `c_motivo` + `x_motivo` (não `motivo`); e o padrão do repositório é
   `NFSE_ADAPTER=sefin` — sem trava, quem seguisse o tutorial **emitiria contra a SEFIN real**. O notebook
   agora lê `nfse_adapter` do `/health` e recusa continuar se não for `mock`.

6. **`mypy --strict`**: eu ia escrever "avaliado e não adotado". Medi antes: 234 erros. O número está no
   ROADMAP com plano de adoção por módulo.

## Incidente registrado

Durante a validação do notebook, com a API local em `NFSE_ADAPTER=sefin`, **uma tentativa de emissão saiu
para a borda da SEFIN** e voltou `403` (resposta HTML, certificado autoassinado recusado). O erro traz
`pode_ter_sido_processada: False` e `transitorio: False`. **Nenhuma nota foi transmitida** — a recusa
aconteceu na autenticação da borda, antes de qualquer leiaute.

O que mudou por causa disso: a trava de adaptador no notebook, o aviso em `examples/README.md`, e a
recomendação de conferir `nfse_adapter` no `/health` antes de qualquer tutorial. A API local foi
reconfigurada para `mock` e é assim que está agora.

## O que **não** foi possível concluir aqui

| Item | Por quê | O que fazer |
|---|---|---|
| `bash scripts/bootstrap_dev.sh` de ponta a ponta | nesta máquina o `pip` pendura em `Installing build dependencies` (>40 min) e `pip download --no-deps hatchling` também trava: host de wheels inalcançável, embora `pypi.org/simple` responda 200 | rodar numa máquina com PyPI acessível; o script agora tem `--timeout 30 --retries 2` e falha com mensagem em vez de pendurar |
| Notebook aberto no Jupyter | Jupyter não instalado no ambiente | `jupyter notebook examples/quickstart.ipynb`; o **código** das células foi executado como script e passou |
| CI no branch | `ci.yml` dispara em `push` para `main` e em `pull_request` — branch isolada não dispara | o PR draft dispara; `check_ci` local passou 9/9 em todos os commits |
| `mypy --strict` em `app/` | 234 erros em 48 arquivos | plano incremental por módulo, no ROADMAP |
| PyPI publish | exige conta/Trusted Publisher e decisão do mantenedor | documentado em `GOVERNANCE.md`; nenhum job de publicação foi criado |

## Decisões humanas pendentes

1. ~~E-mail de conduta~~ — **resolvido em 2026-11-29** sem inventar endereço: o canal é o GitHub
   Security Advisories, com título `Code of Conduct:`. Alias dedicado (`conduct@…`) entra aqui quando
   existir.
2. ~~E-mail de segurança~~ — **resolvido**: Private vulnerability reporting **habilitado** no repositório
   (`{"enabled": true}`) e Advisories é o canal oficial. Nenhum e-mail pessoal publicado.
3. **Publicar ou não no PyPI** — requer conta e Trusted Publisher.
4. **Divulgar ou não** — os textos em `launch_checklist.md` são rascunho; nada foi publicado.

## Próximos passos recomendados, por prioridade

1. **Revisar e mergear este PR.** Sem isso, o `release-please` não roda e não há release `0.2.0`.
2. **Rodar `bootstrap_dev.sh` numa máquina limpa** — é a única peça que não pude fechar aqui.
3. **Habilitar Discussions** (2 minutos, `docs/maintainers/enable_discussions.md`).
4. **Publicar 5 das 10 good first issues** — começar pelas de documentação.
5. **Só então divulgar**, e com o texto revisado: o projeto não é emissor homologado.
