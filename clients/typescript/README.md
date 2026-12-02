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

## Instalação local

```bash
cd clients/typescript
npm install
npm run typecheck
```

O pacote não tem dependência de runtime: usa `fetch` global e `node:crypto`.
