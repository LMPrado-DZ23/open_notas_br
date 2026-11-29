# Melhor Envio — cotação de frete

Integração **por tenant**: cada lojista autoriza o mesmo aplicativo no Melhor Envio e recebe o próprio
token. Não existe token global — guardar um misturaria etiquetas de lojas diferentes.

## Pré-requisitos

| Item | Detalhe |
|---|---|
| Aplicativo criado no Melhor Envio | você recebe `client_id` e `client_secret` |
| `MELHOR_ENVIO_REDIRECT_URI` cadastrada no aplicativo | precisa ser **idêntica** à configurada aqui; diferença de barra final já quebra o retorno |
| `MELHOR_ENVIO_SANDBOX=true` no início | exercite no sandbox antes de cotar preço de verdade |
| HTTPS em produção | o retorno do OAuth carrega `code` de uso único |

```bash
# .env
MELHOR_ENVIO_CLIENT_ID=...
MELHOR_ENVIO_CLIENT_SECRET=...
MELHOR_ENVIO_REDIRECT_URI=https://seu-dominio/v1/fretes/oauth/callback
MELHOR_ENVIO_SANDBOX=true
```

## Passo a passo

**1. Iniciar a autorização** — devolve a URL do Melhor Envio para abrir no navegador do lojista:

```bash
curl -s -H "X-API-Key: $CHAVE" http://localhost:8081/v1/fretes/oauth/iniciar
```

**2. O lojista autoriza** e é redirecionado para `MELHOR_ENVIO_REDIRECT_URI?code=...`. A rota de callback
troca o `code` por `access_token` + `refresh_token` e guarda cifrado, por tenant.

**3. Conferir o estado:**

```bash
curl -s -H "X-API-Key: $CHAVE" http://localhost:8081/v1/fretes/status
```

**4. Cotar:**

```bash
curl -s -X POST -H "X-API-Key: $CHAVE" -H "Content-Type: application/json" \
  -d '{
    "cep_destino": "74000000",
    "itens": [{
      "peso_kg": 0.5, "altura_cm": 10, "largura_cm": 15,
      "comprimento_cm": 20, "valor": 89.90, "quantidade": 1
    }]
  }' \
  http://localhost:8081/v1/fretes/cotacao
```

**5. Remover a credencial** (lojista que desinstalou o app, ou troca de conta):

```bash
curl -s -X DELETE -H "X-API-Key: $CHAVE" http://localhost:8081/v1/fretes/credencial
```

## Regras que o código já garante

- **Token vale ~30 dias** e é renovado pelo `refresh_token`. Quem chama deve renovar antes da operação e
  persistir o par novo — token vencido é erro operacional evitável, não falha do provedor.
- **Erro de OAuth lista apenas nomes de chave**, nunca o valor do token (`app/frete/oauth.py`).
- **Dimensões e valor são obrigatórios** em cada item: `peso_kg` (até 1000), `altura_cm`, `largura_cm`,
  `comprimento_cm` (até 300), `valor` (≥ 0) e `quantidade` (1–999). Faltando um deles, a resposta é `422`
  antes de chamar o provedor.

## Erros comuns

| Sintoma | Causa |
|---|---|
| `redirect_uri` inválida no provedor | URI do `.env` diferente da cadastrada no aplicativo (barra, http vs https, porta) |
| `401` do Melhor Envio depois de dias | `refresh_token` não foi persistido após a renovação |
| Cotação vazia | CEP sem cobertura da transportadora, ou itens com dimensão fora da faixa |
| `422` citando `valor` ou `comprimento_cm` | campos obrigatórios por item; confira o schema em `/openapi.json` |

## Limitação declarada

A **chamada real** ao Melhor Envio depende das suas credenciais — o projeto não tem conta de teste
pública. O fluxo (iniciar → callback → cotar) é testado com transporte falso; a primeira cotação real
será a sua, e vale tratá-la como operação assistida.
