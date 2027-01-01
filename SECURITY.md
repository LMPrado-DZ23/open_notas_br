# Política de segurança

## Versões suportadas

O projeto está em desenvolvimento ativo. Só a branch `main` recebe correção de
segurança.

| Versão | Suportada | Observação |
|---|---|---|
| `main` (HEAD) | ✅ | recebe correção |
| `0.6.x` | ✅ | linha atual (0.6.0 no PyPI) |
| `0.5.x` e anteriores | ❌ | sem correção; atualize |
| forks e branches de trabalho | ❌ | sem suporte |

Como o software emite documento fiscal, **não há backport**: a correção sai na linha
atual e quem opera atualiza. Correção de segurança nunca depende de migração de dados.

## Reportando vulnerabilidade

**Não abra issue pública para falha de segurança.**

Use o canal privado do GitHub: *Security* → *Report a vulnerability*
(<https://github.com/LMPrado-DZ23/open_notas_br/security/advisories/new>).

**Não há e-mail de segurança publicado hoje.** O `CITATION.cff` identifica o mantenedor
mas não traz endereço, e inventar um seria pior que declarar a ausência. Enquanto isso,
o Security Advisory é o único canal — ele é privado, notifica o mantenedor e mantém a
discussão junto do repositório. Quando houver e-mail dedicado, ele será publicado aqui
e no `CODE_OF_CONDUCT.md`.

Descreva: o que é possível fazer, o que deveria acontecer, e como reproduzir. Se
envolver dado fiscal real, **não anexe o XML**: descreva a estrutura.

### Prazos que este projeto se compromete a cumprir

| Etapa | Prazo |
|---|---|
| Confirmação de recebimento | **3 dias úteis** |
| Triagem inicial (é ou não vulnerabilidade, gravidade) | **7 dias úteis** |
| Correção de gravidade alta/crítica | **30 dias** a partir da triagem |
| Correção de gravidade média/baixa | próximo release da linha atual |
| Divulgação coordenada | combinada com quem reportou, após a correção |

Estes prazos são do mantenedor atual (ver [`GOVERNANCE.md`](../GOVERNANCE.md)). Se
deixarem de ser cumpridos, o relatório pode ser tornado público — o compromisso vale
nos dois sentidos.

O que **esperamos de quem reporta**: não abrir issue pública, não explorar o achado em
sistema de terceiro e dar um prazo razoável antes de divulgar.

## O que é tratado como segurança aqui

| Área | Compromisso |
|---|---|
| Certificado A1 | Cifrado em repouso com AES-256-GCM; descriptografado só em memória; nunca logado. No mTLS, a chave passa por arquivo temporário cifrada com senha de uso único |
| Segregação de certificado | Envelope selado por tenant (`aad`); certificado de um tenant não abre em outro |
| Chave-mestra | Fora do repositório; em produção a ausência é erro, não aviso |
| API Key | Guardada apenas como hash SHA-256; nunca recuperável; expiração e revogação por carimbo |
| Multi-tenant | Toda consulta filtra por `tenant_id` **derivado da credencial**, nunca do corpo da requisição |
| Webhook | HMAC-SHA256 com janela de 300 s e comparação em tempo constante |
| Idempotência | Chave única por tenant; repetição não gera nota duplicada |
| Rate limit | Por tenant autenticado (hash do prefixo da API key), com fallback para IP sem credencial |
| Métricas | Rótulos sem PII: template de rota, autorizador e resultado — nunca tenant, chave ou CNPJ |

## O que **não** é tratado como segurança (e é limitação declarada)

Limitação declarada não é desculpa: é o que ainda não existe, dito antes de alguém
descobrir por acidente.

- **O XML autorizado vale mais que o PDF.** O PDF é representação; não é assinado.
- **A assinatura não valida cadeia ICP-Brasil nem revogação.** Ela prova integridade
  em relação ao certificado informado, nada além.
- **Escopo de API key é por método HTTP**, não por recurso: `GET`/`HEAD`/`OPTIONS`
  exigem `leitura`, o resto exige `emissao`. Não existe `documentos:ler`.
- **Rate limit é fail-closed por padrão** (`RATE_LIMIT_FAIL_CLOSED=true`): se o storage (Redis) cai,
  a requisição recebe **503** com `Retry-After` e corpo `rate-limit-indisponivel`, distinto do **429** de
  cota estourada. A cota de emissão conta no Redis e também recusa com o Redis fora — emitir passa a
  depender do Redis no ar. `RATE_LIMIT_FAIL_CLOSED=false` reverte o middleware para atender sem cota.
- **Webhook por proxy**: em conexão direta, o destino é validado e a conexão vai ao endereço validado. Se a
  saída passa por proxy (`HTTPS_PROXY`), quem resolve o nome e conecta é ele, e a restrição de destino é do proxy.
- **Confirmação no MCP não prova pessoa**: o token de confirmação volta a quem chamou a ferramenta. Quem mostra a
  ação ao usuário e pede o aceite é o cliente MCP. Chave só com `leitura` não vê as ferramentas de escrita.
- **`/health` é público** e mostra versão, ambiente e estado das dependências; `docs/OPERACAO.md`, seção 11, diz o
  que fechar no proxy.
- **Circuit breaker é compartilhado entre tenants** (por autorizador e operação). É
  intencional: o autorizador é o mesmo, e o estado não carrega dado de cliente.
- **Replay de DLQ não guarda identidade de operador**, só token de admin; a trilha é a
  própria linha da fila (status e tentativas).
- **Não houve pentest.** Os limites acima são autoavaliação por teste.

## Segredos

Nunca grave no repositório. `.gitignore` cobre `*.pfx`, `*.p12`, `.env` e
certificados. Há teste (`tests/test_configuracao_documentada.py`) que falha se
aparecer segredo ou variável não documentada, e o `check_ci` roda um scanner de
segredos sobre o repositório inteiro.

Se você commitou uma credencial por engano: **rotacione primeiro**, depois limpe o
histórico. Limpar sem rotacionar não resolve — o valor já esteve público.
