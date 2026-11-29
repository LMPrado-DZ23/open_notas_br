# Good first issues — 10 propostas

**Nada aqui foi aberto.** Este arquivo é rascunho para o mantenedor revisar, ajustar e publicar com a
etiqueta `good first issue`. Cada proposta é pequena, verificável e **não exige certificado nem
credenciamento**.

Critério para entrar nesta lista: (a) não toca em regra fiscal, (b) o critério de aceite é objetivo,
(c) um revisor consegue decidir em minutos se está certo.

---

## 1. Exemplo de verificação de webhook em Python

**Por que:** quem integra recebe o POST assinado e não sabe como conferir o HMAC sem ler o código do
projeto. Isso trava a adoção no primeiro webhook.

**Onde:** novo arquivo `examples/webhook_verificacao.py`.

**Aceite:** script que recebe `corpo`, `assinatura` e `segredo` e devolve `True`/`False`; usa comparação
em tempo constante; comentário explica a janela de 300 s e por que `hmac.compare_digest` em vez de `==`.
Inclui um teste com assinatura correta e um com assinatura de outro segredo.

---

## 2. Mensagem de 401 com o link da documentação

**Por que:** hoje a resposta é só `{"detail": "header X-API-Key ausente"}`. Quem recebe não sabe para onde
ir.

**Onde:** `app/api/deps.py` — o `HTTPException` de 401.

**Aceite:** o `detail` continua sendo texto claro (não vira dicionário — há teste de contrato) e ganha
uma frase com o caminho: `envie o header X-API-Key (ver docs/integrations/README.md)`. Teste ajustado.

---

## 3. Receita de teste isolado no CONTRIBUTING

**Por que:** a suíte tem 2.527 testes; rodar tudo a cada mudança é desperdício e o contribuidor novo não
sabe que dá para filtrar.

**Onde:** `CONTRIBUTING.md`, seção 2.

**Aceite:** bloco mostrando `pytest tests/test_emissao.py -k cancelamento`, `pytest -x` e o motivo de
ainda rodar `check_ci` inteiro antes do PR.

---

## 4. Tabela de `MOTIVOS_CANCELAMENTO` na documentação

**Por que:** o cancelamento exige `c_motivo` (1, 2 ou 9) e a documentação só cita o campo. Quem integra
descobre o valor certo lendo o código.

**Onde:** `docs/CATALOGO-FISCAL.md` (nova seção) — a fonte é `app/nfse/evento.py`, constante
`MOTIVOS_CANCELAMENTO`.

**Aceite:** tabela com código e descrição, citando o arquivo de origem e o leiaute. **Sem inventar**
descrição: copiar a que está no código e marcar `[CONFIRMADO]` só se houver fonte oficial citada lá.

---

## 5. Exemplo de paginação na documentação

**Por que:** `API_PAGE_SIZE_DEFAULT`/`API_PAGE_SIZE_MAX` existem no `.env.example`, mas nenhum exemplo
mostra `limit`/`offset` em uso.

**Onde:** `docs/integrations/README.md` ou `README.md` (seção Fluxo mínimo).

**Aceite:** um `curl` com `limit` e `offset` e a explicação do que acontece acima do máximo (é limitado,
não rejeitado — confirmar no código antes de escrever).

---

## 6. Documentar o que cada variável de ambiente faz

**Por que:** `.env.example` lista 40+ variáveis com comentário curto. `DB_STATEMENT_TIMEOUT_MS` e
`READINESS_EXIGE_WORKER` não são óbvias para quem opera.

**Onde:** `docs/OPERACAO.md` (nova tabela) — ou uma seção em `README.md`.

**Aceite:** tabela variável → efeito → valor padrão → quando mudar. Há teste
(`tests/test_configuracao_documentada.py`) que exige que toda variável apareça no `.env.example`; manter
passando.

---

## 7. Teste de contrato para `/v1/transportes/status`

**Por que:** a rota aceita `documento`, `uf` e `ambiente`, mas não há teste verificando o que ela faz com
UF inexistente ou documento inválido.

**Onde:** `tests/test_rotas_v1_ramos.py` (ou arquivo novo).

**Aceite:** dois casos — UF não cadastrada devolve erro claro (não 500) e `documento` inválido devolve
422. Sem chamada de rede.

---

## 8. Template de guia de integração municipal

**Por que:** `docs/integrations/` tem os quatro provedores que existem, e falta o formato para o próximo
(municipal/ABRASF), que é o pedido mais provável da comunidade.

**Onde:** `docs/integrations/_template-municipal.md`.

**Aceite:** arquivo com placeholders explícitos (cidade, URL, leiaute, versão ABRASF, evidência) e uma
frase de topo dizendo que **sem fonte oficial com hash o guia não entra**. Nada preenchido por suposição.

---

## 9. FAQ curto no README

**Por que:** as mesmas três perguntas voltam — "preciso de certificado para testar?", "emite em
produção?", "funciona para o meu município?".

**Onde:** `README.md`, seção Suporte.

**Aceite:** três perguntas com resposta de duas linhas, cada uma linkando o documento que aprofunda
(`docs/ESCOPO-NEGATIVO.md`, `docs/MATRIZ-COBERTURA.md`, `README.md#production-readiness`).

---

## 10. Verificar links relativos da documentação

**Por que:** a documentação cresceu (18 arquivos em `docs/` + guias novos). Link quebrado é o defeito
mais barato de introduzir e o mais chato de encontrar.

**Onde:** `scripts/verificar_links_docs.py` (novo) + teste.

**Aceite:** script percorre `*.md`, extrai links relativos e falha listando os que não resolvem; rodar no
`check_ci` é opcional — começar como teste `pytest` é suficiente. Não precisa checar URL externa (rede).

---

## Como publicar

1. Copie o bloco, ajuste para o tom do repositório e abra **uma** issue por item.
2. Etiquetas: `good first issue` + `documentation` ou `tests`.
3. No corpo, cite o arquivo e o critério de aceite — sem isso a issue vira discussão.
4. Se um item for grande demais na prática, divida; "good first issue" que assusta não é good first.
