# Habilitar GitHub Discussions

**Isto não se faz por código.** Discussions é configuração do repositório, feita na interface do GitHub.
Este documento existe para o mantenedor executar em dois minutos e para o `README` ter para onde apontar.

## Por que habilitar

Issue serve para **defeito reproduzível** e **proposta com escopo**. Dúvida de uso, "como faço X",
"alguém já integrou com Y" e ideia crua não cabem em issue — e, sem canal, viram issue vaga que ninguém
consegue triar. Discussions separa os dois fluxos.

## Passo a passo (interface do GitHub)

1. Abra `https://github.com/LMPrado-DZ23/open_notas_br`.
2. **Settings** → seção **Features** → marque **Discussions**.
3. Confirme em `https://github.com/LMPrado-DZ23/open_notas_br/discussions`.

## Categorias recomendadas

Crie em **Discussions → categorias** (ícone de lápis). A ordem importa: as três primeiras são as que a
pessoa vê ao abrir.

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
