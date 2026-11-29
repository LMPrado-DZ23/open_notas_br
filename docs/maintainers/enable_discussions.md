# Habilitar GitHub Discussions

**Isto não se faz por código.** Discussions é configuração do repositório, feita na interface do GitHub.
Este documento existe para o mantenedor executar em dois minutos e para o `README` ter para onde apontar.

## Por que habilitar

Issue serve para **defeito reproduzível** e **proposta com escopo**. Dúvida de uso, "como faço X",
"alguém já integrou com Y" e ideia crua não cabem em issue — e, sem canal, viram issue vaga que ninguém
consegue triar. Discussions separa os dois fluxos.

## O que já foi feito (2026-11-29, via API)

| Item | Estado |
|---|---|
| Discussions habilitado | ✅ `has_discussions = true` |
| Post de boas-vindas em Announcements | ✅ [discussion #9](https://github.com/LMPrado-DZ23/open_notas_br/discussions/9) |
| Reduzir para 3 categorias | ⛔ **só pela interface** — `deleteDiscussionCategory` não existe na API do GitHub |
| Fixar o post de boas-vindas | ⛔ **só pela interface** — `pinDiscussion` também não existe na API |

Ou seja: o que a API permite está feito; o resto são três cliques.

## O que falta (manual, ~2 minutos)

1. **Remover 3 categorias**: Discussions → ícone de lápis ao lado da categoria → *Delete*. Manter apenas
   **Announcements**, **Q&A** e **Ideas**. Não dá por API — a mutation não existe. Se a interface recusar
   a exclusão, é porque a categoria já tem discussão: mova ou apague a discussão antes.
2. **Fixar o post de boas-vindas**: abrir a discussion #9 → menu `...` → *Pin discussion*.

## Passo a passo (interface do GitHub)

1. Abra `https://github.com/LMPrado-DZ23/open_notas_br`.
2. **Settings** → seção **Features** → marque **Discussions**.
3. Confirme em `https://github.com/LMPrado-DZ23/open_notas_br/discussions`.

## Categorias (as 6 padrão já existem; manter 3)

O GitHub cria 6 categorias por padrão: Announcements, General, Ideas, Polls, Q&A e Show and tell. A ordem
importa: as três que ficam são as que a pessoa vê ao abrir.

| Categoria | Formato | Uso |
|---|---|---|
| **Perguntas e ajuda** | Q&A | dúvida de uso, configuração, integração |
| **Ideias** | Open discussion | proposta antes de virar issue |
| **Mostrar integrações** | Open discussion | quem integrou conta o que fez |
| **Anúncios** | Announcement (só mantenedor) | release, mudança de leiaute |
| **Geral** | Open discussion | resto |

## Depois de habilitar

1. **Fixe** uma discussion de boas-vindas explicando a diferença entre issue, discussion e canal de
   segurança — use `SECURITY.md` como link para o último.
2. Atualize o `.github/ISSUE_TEMPLATE/config.yml`, que hoje aponta para `README.md#suporte`:
   acrescente uma entrada `contact_links` para `/discussions` e remova a menção "quando estiverem
   habilitadas" do `README.md` (seção Suporte).
3. Nada mais muda: o link do README já existe e funciona como instrução.

## Como saber se está funcionando

Critério objetivo, 30 dias depois: **nenhuma issue nova** é dúvida de uso. Se ainda for, o template de
issue está atraindo o que não devia — e o ajuste é no template, não na pessoa.
