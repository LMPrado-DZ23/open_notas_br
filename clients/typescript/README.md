# `@opennotasbr/client` — TypeScript

Cliente tipado da API do `open_notas_br`. Cobre **apenas as rotas que existem**.

## Por que alguns métodos não existem aqui

Não há `emitirNfce`, `cartaCorrecao`, `inutilizar` nem `manifestar` porque **não há endpoint** para eles.
Um método que sempre lança erro só transfere a mentira para o autocomplete: o dev descobre em runtime o
que deveria descobrir lendo o contrato.

O que falta está declarado em [`docs/integrations/dz23.md`](../../docs/integrations/dz23.md), com o código
de erro que o ERP deve tratar **se** a rota existir um dia:

| Pedido | Situação | Código |
|---|---|---|
| NFC-e (modelo 65) | sem rota | `NFCE_NAO_SUPORTADA` |
| Transmitir NF-e/CT-e/MDF-e | sem rota | `TRANSMISSAO_NAO_DISPONIVEL` |
| Contingência | sem rota | `CONTINGENCIA_NAO_SUPORTADA` |
| Emitir por procuração | sem rota | `REPRESENTACAO_BLOQUEADA` |
| NF-e com IBS/CBS | geração recusa | `NFE_REFORMA_SEM_FONTE` |

## Uso

```ts
import { ClienteNotas, ErroApi } from "@opennotasbr/client";

const notas = new ClienteNotas({ baseUrl: "http://localhost:8081", apiKey: process.env.NOTASBR_KEY! });

try {
  await notas.registrarVendaPaga({
    evento_id: "venda-8842",
    valor: 150.0,
    descricao: "Corte + barba",
    competencia: "2026-11",
    cliente: { nome: "Maria Silva", documento: "12345678909" },
  });
} catch (erro) {
  if (erro instanceof ErroApi) {
    // Compare o CÓDIGO, nunca a mensagem: mensagem muda, contrato não.
    if (erro.codigo === "CERTIFICADO_AUSENTE") {
      // orientar o usuário a enviar o A1
    }
    if (erro.retryable) {
      // tentar de novo com backoff
    }
  }
}
```

`ErroApi` carrega `status`, `codigo`, `proximaAcao` e `retryable`. `retryable: false` significa **não
insista** — repetir não vai mudar o resultado.

## Webhook

```ts
import { verificarWebhook } from "@opennotasbr/client/webhook";

app.post("/webhooks/notasbr", (req, res) => {
  const corpo = req.rawBody; // bytes crus, NÃO JSON reserializado
  verificarWebhook(process.env.NOTASBR_WEBHOOK_SECRET!, corpo, req.headers["x-notasbr-signature"] as string);
  res.sendStatus(204);
});
```

Regras que o exemplo respeita:

- assinar/verificar sobre os **bytes crus** — reserializar o JSON muda a mensagem;
- janela de **300 s** (o `t` está dentro da mensagem assinada);
- comparação em **tempo constante** (`timingSafeEqual`).

## NF-e modelo 55

Depois da F1 a NF-e **transmite de verdade**, e o cliente cobre o ciclo completo:

```ts
// 1. transmitir (a chave de idempotência é obrigatória e é o único retry seguro)
const nota = await cliente.emitirNfe(pedido, "pedido-1234");

if (nota.autorizada) {
  // 2. baixar o DANFE do documento autorizado
  const pdf = await cliente.danfeNfe(nota.chave);
} else if (nota.recibo) {
  // 3. lote assíncrono (cStat 105): o desfecho vem pelo recibo
  const lote = await cliente.consultarReciboNfe(nota.recibo, "GO");
}
```

| Método | Rota | Quando usar |
|---|---|---|
| `gerarNfe(pedido)` | `POST /v1/nfe/gerar` | quer o XML assinado **sem** transmitir |
| `emitirNfe(pedido, chave)` | `POST /v1/nfe/emitir` | transmitir; repetir a **mesma** chave devolve o mesmo documento |
| `statusNfe(uf, ambiente?)` | `GET /v1/nfe/status` | saber se a SEFAZ está respondendo (`cStat 107` **não** é autorização) |
| `consultarSituacaoNfe(chave, uf)` | `GET /v1/nfe/{chave}/situacao` | o que a SEFAZ diz sobre a chave (não altera nada) |
| `reconciliarNfe(chave, uf)` | `POST /v1/nfe/{chave}/reconciliar` | resolver documento em `SEM_CONF` **antes** de reenviar |
| `consultarReciboNfe(recibo, uf)` | `POST /v1/nfe/recibos/{recibo}` | desfecho do lote assíncrono (`105`) |
| `danfeNfe(chave)` | `GET /v1/nfe/{chave}/danfe` | PDF do DANFE; só documento autorizado |

### Tratando `AUTORIZADOR_INACESSIVEL` (504)

É o erro mais importante de operar: o envio pode ter chegado. **Não reenvie** — consulte primeiro:

```ts
try {
  return await cliente.emitirNfe(pedido, chave);
} catch (erro) {
  if (erro instanceof ErroApi && erro.codigo === "AUTORIZADOR_INACESSIVEL") {
    // a mesma chave de idempotência devolve o mesmo documento, se ele existir
    return await cliente.reconciliarNfe(chaveDaNota, "GO");
  }
  throw erro;
}
```

O cliente e o catálogo de erros são verificados no CI por `tests/test_cliente_typescript.py`: código novo na
API sem entrada na união `CodigoErro` quebra o build — e erro fora da união vira "desconhecido" no ERP.


## Equivalente em Python

O pacote `notasbr` traz `notasbr.Cliente` com os mesmos métodos e os mesmos códigos de erro, sem dependência
de runtime (transporte via `urllib`):

```python
from notasbr import Cliente, ErroApi

import os

cliente = Cliente("https://api.opennotas.dev", api_key=os.environ["OPENNOTAS_API_KEY"])

nota = cliente.emitir_nfe(pedido, idempotency_key="pedido-1234")
if nota["autorizada"]:
    open("danfe.pdf", "wb").write(cliente.danfe_nfe(nota["chave"]))
elif nota["recibo"]:
    lote = cliente.consultar_recibo(nota["recibo"], "GO")
```

O contrato é o mesmo nos dois SDKs, e ambos são verificados no CI contra o OpenAPI: rota sem método ou
código de erro fora da união quebra o build.


## Instalação local

```bash
cd clients/typescript
npm install
npm run typecheck
```

O pacote não tem dependência de runtime: usa `fetch` global e `node:crypto`.
