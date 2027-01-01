# Webhooks — contrato para quem integra

O motor entrega eventos fiscais por HTTP POST assinado. **Verifique a assinatura**: sem isso, qualquer um que
descubra a URL pode forjar "nota autorizada".

## Padrão

Seguimos o **Standard Webhooks** (https://www.standardwebhooks.com). Se você já usa uma biblioteca que verifica
esse padrão, não precisa escrever verificador.

| Cabeçalho | Conteúdo |
|---|---|
| `webhook-id` | identificador único da entrega (use para deduplicar) |
| `webhook-timestamp` | segundos desde 1970, em UTC |
| `webhook-signature` | uma ou mais assinaturas `v1,<base64>`, separadas por **espaço** |
| `webhook-event` | tipo do evento (ex.: `nfe.autorizada`) |

**Mensagem assinada:** `"{webhook-id}.{webhook-timestamp}.{corpo}"` — exatamente os bytes do corpo recebido.

**Chave:** o `segredo` que a API devolve é um texto hexadecimal, e a chave HMAC são os bytes desse texto (não
decodifique o hexadecimal). Biblioteca do padrão pede `whsec_<base64>`: informe `whsec_` seguido do base64 desses bytes.

```
assinatura = base64( HMAC-SHA256( chave, f"{id}.{timestamp}.{corpo}" ) )
```

## Verificação, em ordem

1. leia `webhook-id`, `webhook-timestamp` e `webhook-signature`;
2. **rejeite** se `|agora − timestamp| > 300` segundos — isso é replay, não atraso;
3. calcule a assinatura com o seu segredo e compare com **tempo constante** (não use `==`);
4. **deduplique** por `webhook-id`: a entrega é *at least once*.

Recusar replay é obrigatório: sem a checagem de tempo, um corpo válido capturado pode ser reenviado para sempre,
porque a assinatura continuaria correta.

## Rotação de segredo (janela de 72h)

Quando o segredo é rotacionado, durante **72 horas** o motor assina com o **novo e o antigo** (duas entradas em
`webhook-signature`). Aceite qualquer uma delas nesse período; depois da janela, só o novo vale.

Sem a janela, rotacionar derruba a integração no minuto da troca. Com janela infinita, o segredo vazado continua
válido para sempre. 72h é o meio-termo.

## Respostas e retentativa

| Sua resposta | O que o motor faz |
|---|---|
| `2xx` | entrega concluída |
| `408`, `429`, `5xx` ou sem resposta | retenta com espera crescente (30 s, 2 min, 10 min, 30 min, 1 h, 2 h, 4 h, 8 h, 12 h, 18 h, 26 h) por até **72 horas** da primeira tentativa, depois DLQ |
| outro `4xx` | **não retenta** — a recusa é do pedido, não indisponibilidade; vai para DLQ |

**Reentrega pedida por uma pessoa.** Aviso que falhou volta para a fila por `POST /v2/webhooks/entregas/{id}/reprocessar` (a
empresa) ou pelo replay da DLQ (a administração da plataforma, a única que alcança o aviso do consumidor vinculado). É a mesma
entrega, com o mesmo id e o mesmo corpo, e **as tentativas recomeçam do zero: são outras 72 horas**. Aviso que já chegou não
sai de novo.

Responda rápido: processe depois de responder. A entrega inteira tem **10 segundos** (`WEBHOOK_TIMEOUT_SECONDS`): resolver
o nome, conectar, enviar e receber o seu status. O corpo da resposta não é lido. Passar do prazo é falha transitória. A
tentativa conta a partir do envio: se o motor parar no meio, o aviso volta na espera seguinte. Cada tentativa leva o mesmo
`webhook-id` e o mesmo corpo, com carimbo e assinatura novos. Cada empresa e cada
destino têm no máximo duas entregas ao mesmo tempo por processo. Destino que não responde sai da rodada: os outros avisos dele
esperam a próxima, sem atrasar os dos demais.

## Avisos do contrato `/v2`

O corpo é mínimo (`modelo`, `referencia`, `estado`, `sequencia_aviso`, `ocorrido_em`): reconsulte o documento, nunca mude
estado pelo aviso. `contingencia.entrou` e `contingencia.saiu` acompanham o `documento.estado_alterado` da mudança que leva o
documento a `em_contingencia` ou o tira dele, uma vez por mudança, venha ela da emissão, da rota de regularização, do worker
ou da v1. O documento que a consulta encontra já cancelado no Fisco passa de uma vez a `cancelado`: sai um
`documento.estado_alterado` com `cancelado`, sem o de `autorizado` antes, e, se ele estava em contingência, um
`contingencia.saiu` também com `cancelado`. Não conte com o aviso de `autorizado` para saber que o documento foi autorizado:
o protocolo da autorização está na prova do documento. `documento.autorizacao_divergente` sai uma vez quando a chave do documento aparece autorizada para um XML que
nenhuma tentativa da venda assinou (o `409 AUTORIZACAO_DE_OUTRO_XML` da reconsulta). A lista dos tipos está em
[`integrations/contrato-v2.md`](integrations/contrato-v2.md).

## Avisos da NFS-e (`/v1`)

| `webhook-event` | Fato | Campos |
|---|---|---|
| `nfse.autorizada` | nota autorizada, inclusive a substituta (com `substitui`) | `invoice_id`, `idempotency_key`, `chave`, `valor`, `competencia`, `tipo_documento` |
| `nfse.cancelada` | nota cancelada | `invoice_id`, `idempotency_key`, `chave`, `tipo_documento` |
| `nfse.substituida` | a nota antiga foi substituída; não sai `nfse.cancelada` para ela | `invoice_id` e o vínculo com a substituta |
| `nfse.rejeitada` | recusa do município ou da SEFIN | `invoice_id`, `idempotency_key`, `tipo_documento`, `codigos` |

Nacional e municipal. Cada fato avisa uma vez, na mesma transação que grava o desfecho, também quando ele vem da
reconciliação ou da varredura. A nota emitida pelo `/v2` não repete estes avisos: avisa o `documento.estado_alterado` dela,
mesmo cancelada pela `/v1`. Na substituição, a nota antiga do `/v2` avisa `estado: cancelado`, igual a um cancelamento:
para saber se foi substituída, consulte a nota.

## Aviso de serviço (`servico.degradado`)

O corpo traz `servico` (o circuito), `estado` (`degradado` ou `normalizado`), `sequencia_aviso` e `ocorrido_em`. Sai no
máximo uma mudança por tenant e circuito a cada 15 minutos, por isso o último aviso pode estar atrasado por essa janela
em relação ao serviço; a mudança retida é conferida na primeira chamada ao autorizador depois dela. Vale o aviso de
**maior `sequencia_aviso`**: uma nova tentativa de um aviso antigo pode chegar depois do mais novo. O estado atual se lê
em `GET /v1/health/circuitos`.

## Compatibilidade

Durante a transição, o mesmo POST traz também o cabeçalho legado `X-Notasbr-Signature: t=...,v1=<hmac-hex>`
(mensagem `"{timestamp}.{corpo}"`), que será removido. **Novos integradores devem usar apenas o padrão.** A
decisão e o plano de remoção estão na ADR-012 em `docs/DECISOES.md`.

## Exemplo (Python, sem biblioteca)

```python
import base64, hashlib, hmac, time


def confere(
    segredo: str, corpo: bytes, cabecalho: dict[str, str], agora: int | None = None
) -> bool:
    chave = segredo.encode()
    momento = int(cabecalho["webhook-timestamp"])
    if abs((agora or int(time.time())) - momento) > 300:
        return False
    esperado = base64.b64encode(
        hmac.new(
            chave, f"{cabecalho['webhook-id']}.{momento}.".encode() + corpo, hashlib.sha256
        ).digest()
    ).decode()
    return any(
        hmac.compare_digest(esperado, parte.split(",", 1)[1])
        for parte in cabecalho["webhook-signature"].split(" ")
        if parte.startswith("v1,")
    )
```
