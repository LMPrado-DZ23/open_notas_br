# Governança

Este documento diz **quem decide o quê** e **como se entra**. Ele é curto de propósito: governança que
não cabe numa página não é lida, e projeto fiscal sem decisão clara é risco para quem depende dele.

## Modelo: BDFL com revisão obrigatória em matéria fiscal

O projeto adota **BDFL** (_Benevolent Dictator For Life_): o mantenedor original tem a palavra final.
**Por que BDFL e não meritocracia plena**: o produto emite documento fiscal com efeito legal. Uma
decisão errada sobre `tpAmb`, leiaute, arredondamento ou assinatura não gera bug de interface — gera
obrigação tributária indevida para o usuário. Em domínio assim, consenso lento ou votação por maioria
pode produzir decisão plausível e errada, e a responsabilidade precisa ter nome.

O BDFL **não** decide sozinho sobre o que a lei já decidiu: leiaute e regra fiscal vêm de fonte oficial
com hash (`sources/manifest.yaml`). Quando a fonte não existe, o item fica `BLOCKED`, não "decidido por
padrão".

## Papéis

| Papel | O que pode fazer | Como se torna |
|---|---|---|
| **Contribuidor** | abrir issue, PR, revisar discussão | qualquer pessoa, após 1 PR aceito |
| **Reviewer** | aprovar PR em área que já contribuiu | 3 PRs aceitos na mesma área + convite do BDFL |
| **Maintainer** | merge, release, triagem, acesso a segredos de CI | decisão do BDFL, com histórico de revisão consistente |
| **BDFL** | palavra final, inclusive em empate técnico | fundador; sucessão declarada em `docs/DECISOES.md` |

Requisito para Reviewer e Maintainer: entender que **evidência vence opinião** neste repositório. Um PR
sem saída de teste não é revisado, por mais sênior que seja quem escreveu.

## Como decisões técnicas são tomadas

| Tipo de decisão | Processo |
|---|---|
| **Regra fiscal, leiaute, algoritmo de assinatura** | **não se decide**: segue fonte oficial com hash. Sem fonte, `BLOCKED` |
| **Arquitetura** (novo módulo, troca de dependência, mudança de contrato) | ADR em `docs/DECISOES.md` + revisão do BDFL. Dependência nova exige justificar custo de manutenção |
| **Correção de bug** | PR com teste que falha antes e passa depois. Revisão de 1 reviewer |
| **Documentação, exemplos, mensagens de erro** | PR direto, revisão de 1 reviewer |
| **Segurança** | canal privado (`SECURITY.md`), não issue pública. Correção pode ir direto pelo BDFL |

Empate entre reviewers: o BDFL decide e **registra o motivo** em `docs/DECISOES.md`. Discordância
técnica registrada não é ruído — é o que permite revisar a decisão depois.

## Processo de release

Versão segue [SemVer](https://semver.org/lang/pt-BR/), e o tipo é derivado dos **Conventional Commits**
já adotados (`feat!` → major, `feat` → minor, `fix`/`docs`/`chore` → patch).

1. O PR entra em `main` com `check_ci` verde (9 verificações).
2. O `release-please` abre/atualiza um PR de release com `CHANGELOG.md` e versão.
3. **O PR de release não recebe CI automático** — PRs abertos com o `GITHUB_TOKEN` não disparam outros
   workflows (desenho do GitHub, para evitar loop). Decisão de 2026-11-29: **não usar PAT**. Quem mergeia
   roda `python -m scripts.check_ci` local e cola a saída no PR antes do merge. O PR de release só muda
   versão, manifesto e changelog — o risco é baixo e o custo de um PAT (segredo a rotacionar) é maior.
   Um push humano no branch do PR de release **também** dispara o CI, e isso pode ser usado quando o
   merge for por outra pessoa.
4. O BDFL revisa o PR de release e faz merge — isso cria a tag e o GitHub Release.
5. Nada é publicado em PyPI sem decisão explícita do BDFL. O job `publish` existe, mas está atrás da
   variável `PUBLICAR_PYPI` e de um environment com reviewer; publicação é por OIDC (Trusted Publishing),
   sem token.

Estados de maturidade de uma capacidade (usados em toda a documentação) são exatamente quatro: `PASS`,
`PARTIAL`, `NOT_TESTED`, `BLOCKED` — com evidência e limitação. **`PASS` exige execução reproduzível**,
não leitura de código.

## Sucessão e continuidade

Se o BDFL ficar indisponível por mais de 90 dias, os Maintainers podem indicar um sucessor, registrando
a decisão em `docs/DECISOES.md`. O código, as fontes oficiais e as evidências estão no repositório
justamente para que a continuidade não dependa de memória de uma pessoa.

## Mudanças neste documento

Alteração de governança é PR com etiqueta `governance`, discutido em issue pública antes, e exige
concordância explícita do BDFL no próprio PR.
