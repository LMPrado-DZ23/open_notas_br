# `@opennotasbr/client` — TypeScript

Cliente tipado da API do `open_notas_br`. Cobre **apenas as rotas que existem**.

## Cobertura

Os métodos escritos à mão cobrem as famílias de integração: **NF-e (55)**, **NFC-e (65)**, **CT-e (57) e
MDF-e (58)**, NFS-e nacional, tabelas fiscais e catálogo de erros.

Além deles, `notas.rotas` tem **um método por rota pública do contrato** (211 hoje), gerado do `openapi.json`
por `python -m scripts.gerar_sdk_rotas`, inclusive as rotas por modelo do contrato v2:

```ts
const doc = await notas.rotas.postV2PorModeloDocumentos("nfe", { corpo: pedido, idempotencyKey: "pedido-42" });
const pdf = (await notas.rotas.getV2PorModeloDocumentosPorReferenciaPdf("nfe", "pedido-42")) as ArrayBuffer;
```

O nome é o verbo mais o caminho (`{param}` vira `Por<Param>`). A resposta é o JSON, o texto (XML, Markdown), um
`ArrayBuffer` (PDF) ou `undefined` (204); recusa vira `ErroApi` com o `codigo` estável.

Ficam fora, com motivo em `scripts/gerar_sdk_rotas.py`: `/v1/admin/*` (operação do provedor), `/mcp` (cliente
MCP próprio) e o retorno do OAuth de fretes (chamado pelo navegador).

Verificação: `tests/test_sdk_rotas.py` gera um caso por rota pública a partir do OpenAPI e reprova rota sem método
nos dois SDKs; `tests/test_sdk_typescript_execucao.py` **executa** este pacote no Node (22.18 ou mais novo, sem
compilar): cada método gerado contra um `fetch` gravador e um roteiro real contra o motor local (emitir, consultar,
cancelar, erro e webhook).

## Honestidade de contrato

Nenhum método aqui "sempre lança erro". Se a rota existe, o método existe e faz a chamada; se não
existe, não há método — quem integra descobre lendo o contrato, não em runtime. A contingência (NF-e SVC/EPEC,
NFC-e, MDF-e, CT-e e CT-e OS off-line, CT-e e CT-e OS na SVC) é regularizada pelos métodos de `/v1/contingencia` (`transmitirContingencia`,
`reenviarEpec`, `representacaoContingencia`).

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
    data_competencia: "2026-11-28", // a data do serviço: obrigatória quando o mês não é o corrente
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
| `consultarReciboNfe(recibo, uf, modelo?)` | `POST /v1/nfe/recibos/{recibo}` | desfecho do lote assíncrono (`105`); `modelo` "65" para a NFC-e |
| `danfeNfe(chave)` | `GET /v1/nfe/{chave}/danfe` | PDF do DANFE; só documento autorizado |

## NFCom, NFAg e NFGás

| Método | Rota | Quando usar |
|---|---|---|
| `emitirNfcom(pedido, chave)` | `POST /v1/nfcom/emitir` | transmitir; `Idempotency-Key` obrigatória, a mesma chave devolve o mesmo documento |
| `emitirNfag(pedido, chave)` | `POST /v1/nfag/emitir` | idem |
| `emitirNfgas(pedido, chave)` | `POST /v1/nfgas/emitir` | idem |

A mesma chave com outro corpo é `409 IDEMPOTENCIA_CONFLITO`. Sem desfecho (`504`), consulte a chave de acesso que vem em
`chave` antes de qualquer outra coisa.

## NFS-e: substituição e reconciliação

| Método | Rota | Para quê |
|---|---|---|
| `substituirEmissao(id, corpo, chave)` | `POST /v1/emissoes/{id}/substituicao` | NFS-e nacional: DPS com `subst`; a SEFIN cancela a antiga (105102) ao gerar a substituta. `codigo_cancelamento` "01" a "05" ou "99" (com `motivo`). NFS-e municipal ABRASF 2.04: `SubstituirNfse`, "1" a "5" |
| `reconciliarEmissao(id)` | `POST /v1/emissoes/{id}/reconciliar` | emissão ou substituta em `processing` depois de queda de rede: consulta a DPS, não reenvia |

`obterEmissao(id)` devolve `substituicao` com as duas pontas (`substitui_*`, `substituida_por_*` e `situacao`).

## NFS-e municipal em lote (ABRASF 2.04)

Para município de rota municipal, o lote de RPS é **assíncrono e tudo-ou-nada**: um erro rejeita o lote inteiro
e o município só devolve um protocolo. As notas saem depois, por consulta.

| Método | Rota | Para quê |
|---|---|---|
| `enviarLoteRps(lote, idempotencyKey)` | `POST /v1/nfse/lotes-rps` | `RecepcionarLoteRps`; a mesma chave devolve o lote existente, sem reenviar |
| `obterLoteRps(id)` | `GET /v1/nfse/lotes-rps/{id}` | situação gravada, sem falar com o município |
| `consultarLoteRps(id)` | `POST /v1/nfse/lotes-rps/{id}/consultar` | `ConsultarLoteRps`: uma consulta por chamada; repita enquanto `status` for `enviado` |

Também para município de rota municipal: `substituirEmissao(id, corpo, chave)` (a mesma rota da nacional; para a nota
municipal vira `SubstituirNfse`, com `codigo_cancelamento` "1" a "5") e `consultarNfseMunicipal("prestadas" | "tomadas" | "faixa", filtros)` (`GET /v1/nfse/municipal/...`,
só leitura, sempre como o próprio tenant). `enviarLoteRps` aceita `sincrono: true` (`RecepcionarLoteRpsSincrono`).

Lote `ambiguo` (a recepção não teve resposta legível) nunca é reenviado: `consultarLoteRps` pergunta ao município
por RPS.

## NFC-e (modelo 65)

A NFC-e transmite de verdade. Ela exige duas URLs públicas no pedido (`url_qrcode`, `url_consulta`) e
`tipo_emissao: "9"` pede `assinatura_qrcode` e `contingencia` (`dh_cont`, `justificativa`): a NFC-e sai off-line,
sem transmitir, e vai depois por `transmitirContingencia(chave)` (prazo: fim do 1º dia útil seguinte).

```ts
const nfce = await cliente.emitirNfce(pedidoNfce, "pdv-8842");
if (!nfce.autorizada) {
  // 504 do autorizador: consultar a chave antes de repetir
  await cliente.reconciliarNfce(nfce.chave, "GO");
}
```

| Método | Rota | Quando usar |
|---|---|---|
| `gerarNfce(pedido)` | `POST /v1/nfce/gerar` | XML assinado **sem** transmitir |
| `emitirNfce(pedido, chave)` | `POST /v1/nfce/emitir` | transmitir; a mesma chave devolve o mesmo documento |
| `consultarSituacaoNfce(chave, uf)` | `GET /v1/nfce/{chave}/situacao` | o que a SEFAZ diz (não altera nada) |
| `reconciliarNfce(chave, uf)` | `POST /v1/nfce/{chave}/reconciliar` | resolver documento sem confirmação |
| `enfileirarCancelamentoNfce(chave, justificativa)` | `POST /v1/nfce/{chave}/cancelamento` | registra a **intenção** local |
| `consultarCancelamentoNfce(chave)` | `GET /v1/nfce/{chave}/cancelamento` | estado da intenção |
| `simularCancelamentoNfce(chave, cstat, motivo?)` | `POST /v1/nfce/{chave}/cancelamento/simular` | retorno sintético — **não** é cancelamento fiscal |
| `regularizarNfce(chave, uf)` | `POST /v1/nfce/{chave}/regularizacao` | enfileira regularização de NFC-e offline |
| `consultarRegularizacaoNfce(chave)` | `GET /v1/nfce/{chave}/regularizacao` | estado da fila local |
| `simularRegularizacaoNfce(chave, cstat, motivo?)` | `POST /v1/nfce/{chave}/regularizacao/simular` | retorno sintético |

`CancelamentoNfce` e `RegularizacaoNfce` carregam `simulada` e `autorizada`: os dois campos existem
para impedir que simulação seja lida como autorização.

As demais respostas sobre um documento trazem `simulada: true` quando ele foi emitido em simulação pelo `/v2`; no documento real o campo não vem.

## CT-e (57) e MDF-e (58)

| Método | Rota | Quando usar |
|---|---|---|
| `gerarCte(pedido, idempotencyKey?)` | `POST /v1/transportes/cte` | XML do CT-e assinado, sem transmitir |
| `gerarMdfe(pedido, idempotencyKey?)` | `POST /v1/transportes/mdfe` | XML do MDF-e assinado, sem transmitir |
| `emitirCte(pedido)` | `POST /v1/transportes/cte/emitir` | transmitir o CT-e (`CTeTransmissaoIn`) |
| `emitirMdfe(pedido)` | `POST /v1/transportes/mdfe/emitir` | transmitir o MDF-e (`MDFeTransmissaoIn`) |
| `gerarCteOs(pedido)` | `POST /v1/transportes/cte-os` | XML do CT-e OS (modelo 67) assinado, sem transmitir (`CTeOSIn`) |
| `emitirCteOs(pedido)` | `POST /v1/transportes/cte-os/emitir` | transmitir o CT-e OS (`CTeOSTransmissaoIn`) |
| `cancelarCte(chave, justificativa, ambiente?)` | `POST /v1/transportes/cte/{chave}/cancelar` | cancelamento do CT-e |
| `cartaCorrecaoCte(chave, correcoes, ambiente?)` | `POST /v1/transportes/cte/{chave}/carta-correcao` | correções do CT-e |
| `cancelarMdfe(chave, justificativa)` | `POST /v1/transportes/mdfe/{chave}/cancelar` | cancelamento do MDF-e (110111) |
| `encerrarMdfe(chave, municipioIbge, dataEncerramento?)` | `POST /v1/transportes/mdfe/{chave}/encerrar` | encerramento do MDF-e (110112) |
| `incluirCondutorMdfe(chave, nome, cpf)` | `POST /v1/transportes/mdfe/{chave}/condutores` | inclusão de condutor (110114) |
| `incluirDfeMdfe(chave, pedido)` | `POST /v1/transportes/mdfe/{chave}/dfe` | inclusão de DF-e (110115) |
| `statusTransporte(documento, uf, ambiente?)` | `GET /v1/transportes/status` | situação do serviço por UF |
| `naoEncerradosMdfe(uf, ambiente?, cnpj?)` | `GET /v1/transportes/mdfe/nao-encerrados` | MDF-e do emitente ainda não encerrados (`MDFeConsNaoEnc`) |
| `consultarDistribuicaoMdfe(pedido)` | `POST /v1/transportes/mdfe/distribuicao/consultar` | um lote da distribuição DF-e do MDF-e (`distNSU`, ou `consNSU` com `nsu`) |
| `recebidosDistribuicaoMdfe(filtro?)` | `GET /v1/transportes/mdfe/distribuicao/recebidos` | MDF-e e eventos recebidos por distribuição |
| `controleDistribuicaoMdfe(ambiente?)` | `GET /v1/transportes/mdfe/distribuicao/controle` | último NSU, lacunas e espera por interessado e ambiente |

O corpo de `emitirCte`/`emitirMdfe`/`gerarCte`/`gerarMdfe` é o schema do OpenAPI
(`CTeTransmissaoIn`, `MDFeTransmissaoIn`, `CTeIn`, `MDFeIn`). Ele fica como objeto, sem duplicar aqui
dezenas de campos que mudam com o leiaute.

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
