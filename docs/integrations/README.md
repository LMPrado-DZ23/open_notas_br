# Integrações reais

Cada guia aqui descreve **o que este software faz hoje** e **o que depende de credencial sua**. A regra
editorial é a mesma do resto do repositório: o que não foi exercitado aparece como `BLOCKED` ou
`[A VALIDAR]`, nunca como "pronto".

## Antes de qualquer uma delas

| Pré-requisito | Onde se aplica | Observação |
|---|---|---|
| **Tenant criado + API key** | todas | a chave vai em `X-API-Key`; o tenant vem dela, nunca do corpo |
| **Configuração fiscal** (`PUT /v1/me/config-fiscal`) | emissão | município, série, `cTribNac`, regime |
| **Certificado A1** (`.pfx` + senha) | emissão real | cifrado em repouso com AES-256-GCM; a senha nunca volta na resposta |
| **`MASTER_ENCRYPTION_KEY`** | todas com certificado | sem ela o cofre não abre; em produção a ausência é erro, não aviso |
| **Ambiente correto** | emissão | `homologacao` (`tpAmb=2`) ou `producao` (`tpAmb=1`) — produção **não** é exercitada por este projeto |

Com `NFSE_ADAPTER=mock` nenhuma chamada sai para a rede: útil para integrar o seu sistema antes de ter
certificado.

## Guias

| Guia | O que cobre | Estado |
|---|---|---|
| [`sefaz-go.md`](sefaz-go.md) | NF-e 4.00 (credenciamento GO), tabela `webservices_sefaz`, o que está pronto e o que falta | transmissão `BLOCKED` |
| [`melhor-envio.md`](melhor-envio.md) | OAuth2 do Melhor Envio, cotação de frete, remoção de credencial | fluxo pronto; chamada real depende do seu app |
| [`dz23.md`](dz23.md) | venda paga do DZ23 vira NFS-e | pronto e idempotente |
| [`brizu.md`](brizu.md) | atendimento pago do Brizu vira NFS-e | pronto e idempotente |
| [`pdv-nfce.md`](pdv-nfce.md) | PDV com NFC-e: emitir, off-line, imprimir, regularizar, cancelar, substituir, repetir | transporte simulado; SEFAZ real `BLOCKED` (D2, D3) |

## Padrão de erro que vale para todas

| HTTP | Significado | O que fazer |
|---|---|---|
| `401` | sem `X-API-Key` ou chave inválida | confira a chave e o tenant |
| `403` | escopo insuficiente | `GET`/`HEAD`/`OPTIONS` exigem `leitura`; o resto exige `emissao` |
| `409` | conflito (reprocesso, duplicidade) | use a mesma `idempotency_key` |
| `422` | dado de entrada ou certificado inválido | a mensagem diz qual campo; certificado vencido traz a data |
| `429` | rate limit do tenant | aguarde; a cota é por tenant, não por IP |
| `503` | autorizador indisponível (circuito aberto) | respeite `Retry-After`; **consulte antes de reenviar** |
