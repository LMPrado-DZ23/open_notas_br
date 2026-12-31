# Contrato para PDV: NFC-e (modelo 65) do caixa à regularização

Este guia descreve o fluxo completo de um PDV que emite NFC-e por esta API: emitir, perder a rede, emitir em
contingência off-line, imprimir, regularizar, cancelar, cancelar por substituição e repetir pedido sem duplicar.
Toda rota e todo código de erro citados aqui são conferidos contra o OpenAPI e o catálogo por
`tests/test_contrato_pdv_nfce.py`, e cada exemplo JSON marcado com `<!-- exemplo: Modelo -->` é validado pelo
modelo da API do mesmo nome.

Estado: as rotas, a fila de regularização e o cancelamento estão implementados e testados com **transporte
simulado**. Nenhuma chamada foi feita a uma SEFAZ real por este projeto: credenciamento, certificado de produção e
CSC são do contribuinte (`docs/DEPENDENCIAS-DO-DONO.md`, D2 e D3).

## Antes do primeiro cupom

| O quê | Rota | Observação |
|---|---|---|
| Certificado A1 do emitente | `POST /v1/me/certificados` | assina a NFC-e, o evento e o QR Code off-line |
| Endpoints da UF | tabela `webservices_sefaz` | autorização, consulta e evento do modelo 65 |
| CSC (só para QR Code v2) | `PUT /v2/nfce/credenciais/csc` | o v3 (padrão) não usa CSC; o CSC nunca volta em resposta |
| Produção | `PUT /v1/admin/tenants/{tenant_id}/producao` | sem ela, pedido com `ambiente` 1 é `AMBIENTE_PRODUCAO_NAO_HABILITADO` |

### QR Code

`versao_qrcode` escolhe o leiaute (NT 2025.001 v1.03; Manual DANFE NFC-e e QR Code v6.0 §4.3 e §4.4):

- `"3"` (padrão): aceito em todas as UFs desde 02/06/2025 (homologação) e 01/09/2025 (produção); a off-line sai
  sempre em v3, assinada pelo certificado do emitente;
- `"2"`: só na emissão normal, com o CSC da UF e do ambiente lido do cofre. Sem CSC: `CSC_AUSENTE`, antes de
  reservar número.

`url_qrcode` e `url_consulta` são opcionais. Omitidas, o motor usa as da fonte oficial vigente na data de emissão:
o Portal Nacional da NFC-e (27 UFs, com a vigência que a página publica para GO, MG, PB, RJ e RN) e, em SP, a página
da SEFAZ-SP. Informadas, têm de estar na fonte; divergência é `PEDIDO_INVALIDO` antes de reservar número. A
`urlChave` sai como a página mostra. Em AM e MA a linha da página não é URL utilizável (sem esquema, com espaço ou
parâmetro de exemplo): ali vale a URL do pedido, e sem ela o pedido é recusado.

`GET /v2/preflight?modelo=nfce&versao_qrcode=2` confere o CSC; com o v3 (padrão) o item `csc` não se aplica.

## 1. Emitir (rede no ar)

`POST /v1/nfce/emitir`, com `Idempotency-Key` única por venda. Guarde a chave da venda: ela é a identidade do pedido.

<!-- exemplo: PedidoNfceIn -->
```json
{
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja Exemplo",
    "ie": "1234567890",
    "crt": "3",
    "logradouro": "Rua A",
    "numero": "1",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11144477735",
    "nome": "Consumidor",
    "logradouro": "Rua B",
    "numero": "2",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000",
    "indicador_ie": "9"
  },
  "natureza_operacao": "Venda de mercadoria",
  "forma_pagamento": "01",
  "itens": [
    {
      "codigo": "SKU-1",
      "origem": "0",
      "cst": "00",
      "aliquota_icms": "19",
      "valor_icms": "1.90",
      "pis": { "cst": "07" },
      "cofins": { "cst": "07" },
      "descricao": "Produto",
      "ncm": "22030000",
      "cfop": "5102",
      "unidade": "UN",
      "quantidade": "1",
      "valor_unitario": "10.00"
    }
  ],
  "modelo": "65",
  "ambiente": "2",
  "versao_qrcode": "3"
}
```

Resposta 201 (autorizada):

<!-- exemplo: NfeEmitidaOut -->
```json
{
  "chave": "52261211222333000181650010000000011000000016",
  "numero": 1,
  "serie": 1,
  "cstat": "100",
  "autorizada": true,
  "protocolo": "152260000000001",
  "motivo": "Autorizado o uso da NF-e"
}
```

`cstat` é sempre o código literal do autorizador; `autorizada` só é `true` com o protocolo gravado.

## 2. A rede caiu

- **504 `AUTORIZADOR_INACESSIVEL`** no envio: a NFC-e pode ter chegado. Não reemita com outra `Idempotency-Key`
  para a mesma tentativa. Repita o **mesmo** pedido com a **mesma** chave: sem desfecho confirmado, a resposta manda
  consultar (`GET /v1/nfce/{chave}/situacao`) e nada é reenviado às cegas.
- **Para não parar o caixa**, emita a venda em contingência off-line com **outra** `Idempotency-Key` e número novo
  (MOC 7.0 Anexo IV §5: é vedado reutilizar o número transmitido em emissão normal). Depois a tentativa normal é
  resolvida pelo passo 6.

## 3. Off-line (tpEmis 9)

O mesmo corpo do passo 1, com `tipo_emissao` `"9"` e o grupo `contingencia` (`dhCont` e `xJust`, Anexo IV §3):

<!-- exemplo: PedidoNfceIn -->
```json
{
  "emitente": {
    "cnpj": "11222333000181",
    "nome": "Loja Exemplo",
    "ie": "1234567890",
    "crt": "3",
    "logradouro": "Rua A",
    "numero": "1",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000"
  },
  "destinatario": {
    "documento": "11144477735",
    "nome": "Consumidor",
    "logradouro": "Rua B",
    "numero": "2",
    "bairro": "Centro",
    "municipio": "Goiania",
    "codigo_municipio": "5208707",
    "uf": "GO",
    "cep": "74000000",
    "indicador_ie": "9"
  },
  "natureza_operacao": "Venda de mercadoria",
  "forma_pagamento": "01",
  "itens": [
    {
      "codigo": "SKU-1",
      "origem": "0",
      "cst": "00",
      "aliquota_icms": "19",
      "valor_icms": "1.90",
      "pis": { "cst": "07" },
      "cofins": { "cst": "07" },
      "descricao": "Produto",
      "ncm": "22030000",
      "cfop": "5102",
      "unidade": "UN",
      "quantidade": "1",
      "valor_unitario": "10.00"
    }
  ],
  "modelo": "65",
  "ambiente": "2",
  "tipo_emissao": "9",
  "contingencia": {
    "dh_cont": "2026-12-15T10:00:00-03:00",
    "justificativa": "SEFAZ sem resposta no PDV"
  }
}
```

A resposta 201 vem com `autorizada` `false`, `cstat` vazio e o bloco `contingencia` com o prazo
(`prazo_transmissao`: fim do primeiro dia útil seguinte, Anexo IV §2 e §3). O QR Code off-line é assinado pelo
motor com o A1 do cofre; o campo `assinatura_qrcode` do pedido é obsoleto e ignorado.

### Autorizada com alerta (`cstat` 120)

Desde 05/10/2026 a SEFAZ pode autorizar a NFC-e com alerta (NT 2026.002 v1.11, §2). `autorizada` é `true` e `cstat` é
`120`: entregue a nota e não a emita de novo. Os alertas estão no `protNFe` do `xml_autorizado` (`cMsg` e `xMsg`, até 5);
no `/v2`, em `avisos`. Se uma versão anterior gravou a nota como rejeitada com `120`, chame
`POST /v1/nfce/{chave}/reconciliar` (ou, na off-line, `POST /v1/nfce/{chave}/regularizacao`): a consulta traz a prova.

## 4. Imprimir

`GET /v1/contingencia/{chave}/representacao` devolve o DANFE NFC-e com "EMITIDA EM CONTINGÊNCIA"; `via=estabelecimento`
imprime a 2ª via do estabelecimento (Anexo IV §4). Depois da autorização, a mesma rota imprime o documento autorizado.

## 5. Regularizar

O **worker** transmite sozinho as NFC-e off-line pendentes (`app.contingencia.regularizacao_nfce`): uma por vez, com
reserva por prazo (dois workers não pegam a mesma), espera crescente (1, 5, 15 e 60 min) e, antes de reenviar o que
ficou sem resposta, **consulta a chave**. Vencido o prazo legal, sai uma vez o webhook `contingencia.prazo_vencido`;
a transmissão continua (a autorização sai "fora de prazo", 150, ou 120 se houver alerta). O worker respeita a trava de produção e o escopo
da chave, como as rotas.

O PDV acompanha por `GET /v1/nfce/{chave}/regularizacao` ou `GET /v1/contingencia/{chave}` (e a lista
`GET /v1/contingencia`). Para antecipar, `POST /v1/nfce/{chave}/regularizacao?uf=GO` dá o passo do worker para esta
chave (respeita a reserva e a espera, consulta antes de reenviar; `status` `pending`, `processing`, `rejected` ou
`authorized`). `POST /v1/contingencia/{chave}/transmitir` continua transmitindo na hora (mesma chave, mesmo XML):

<!-- exemplo: TransmissaoContingenciaOut -->
```json
{
  "contingencia": {
    "chave": "52261211222333000181650010000000029000000027",
    "modelo": "65",
    "tp_emis": "9",
    "modalidade": "off-line",
    "autorizador": "normal",
    "status": "autorizada",
    "emitido_em": "2026-12-15T10:00:00-03:00",
    "tentativas": 1
  },
  "cstat": "100",
  "protocolo": "152260000000002",
  "autorizado": true
}
```

`status` da contingência: `pendente`, `sem_confirmacao` (enviada sem desfecho: consultar), `autorizada` ou
`rejeitada` (veredito; a correção é outra NFC-e).

## 6. A tentativa normal que ficou sem resposta

`POST /v1/nfce/{chave}/reconciliar?uf=GO` consulta a chave da tentativa do passo 2:

- **não consta** (217): inutilize o número (`POST /v1/nfe/inutilizacao` com `modelo` `"65"`). Em AC, BA e SP a
  inutilização acabou em 11/11/2026 (NT 2023.002 v1.02): a rota recusa, e o número pulado não pede providência
  (Ajuste SINIEF 19/16, cl. 16ª, §6º);
- **autorizada**: a venda tem duas NFC-e. Cancele a normal **por substituição**, referenciando a off-line
  (NT 2018.004, até 168 h da autorização):

<!-- exemplo: CancelamentoSubstituicaoIn -->
```json
{
  "justificativa": "NFC-e emitida em duplicidade com a de contingencia",
  "chave_substituta": "52261211222333000181650010000000029000000027"
}
```

`POST /v1/nfce/{chave}/cancelamento-substituicao` devolve 201 com o evento 110112 registrado, ou 200 com
`ja_estava_registrado` na repetição.

## 7. Cancelar

`POST /v1/nfce/{chave}/cancelamento` transmite o evento 110111 (até 15/12/2026 esta rota só gravava a intenção
local; o contrato de resposta foi mantido e ganhou os campos do evento):

<!-- exemplo: CancelamentoNfceIn -->
```json
{
  "justificativa": "Consumidor desistiu da compra no caixa"
}
```

<!-- exemplo: CancelamentoNfceOut -->
```json
{
  "chave": "52261211222333000181650010000000011000000016",
  "justificativa": "Consumidor desistiu da compra no caixa",
  "solicitado_por": "nb_live",
  "origem": "api_key",
  "status": "pending",
  "cstat": "135",
  "motivo": "Evento registrado e vinculado a NF-e",
  "simulada": false,
  "autorizada": true,
  "protocolo": "152260000000003",
  "tipo_evento": "110111",
  "sequencia": 1,
  "registrado": true,
  "ja_estava_registrado": false,
  "cancelamento_a_confirmar": false
}
```

- `cancelamento_a_confirmar` `true`: o autorizador respondeu 573 (já consta) e a consulta não trouxe a prova; a nota
  não foi dada como cancelada. Repita o pedido.
- Rejeição: 422 com o `cStat` literal no `detail`. Queda ou SOAP Fault: 504, e repetir o mesmo pedido é seguro.
- Recusa da repetição de um pedido que ficou sem resposta: 504 com `desfecho_pendente: true` e o `cStat` dessa recusa.
  Ela não diz se o primeiro envio foi registrado: o cancelamento segue sem desfecho. Repita o mesmo pedido ou consulte
  a nota; não trate como rejeição.
- NFC-e já cancelada por substituição: 409 `EVENTO_NAO_PERMITIDO_NO_ESTADO`.

Pagamento recebido depois da emissão (crediário) não se corrige na nota: registra-se por
`POST /v2/{modelo}/documentos/{referencia}/eventos` com `tipo` `conciliacao_financeira`. O corpo, o exemplo e o que fazer
sem resposta estão em `contrato-v2.md`, "Pagamento depois da emissão (ECONF)".

## 8. Repetir pedido

| Situação | O que fazer | O que a API garante |
|---|---|---|
| resposta perdida na emissão | repetir com a mesma `Idempotency-Key` | devolve o documento gravado (`ja_existia`); nada é reenviado |
| desfecho não confirmado | repetir manda consultar | nunca reemite às cegas |
| cancelamento repetido | repetir o mesmo corpo | devolve o evento gravado (`ja_estava_registrado`), sem rede |
| outra justificativa para a mesma nota | não repita com texto diferente | 409 `CANCELAMENTO_NFCE_CONFLITO` |
| repetição recusada depois de um envio sem resposta | repetir o mesmo pedido ou consultar | 504 com `desfecho_pendente`: o cancelamento segue sem desfecho, nunca dado por recusado |
| transmissão da off-line repetida | `POST /v1/contingencia/{chave}/transmitir` | mesma chave: o autorizador não autoriza duas vezes |

## Erros que o PDV precisa tratar

Corpo de erro (RFC 9457, `application/problem+json`), com `codigo` estável:

| `codigo` | HTTP | O que significa no caixa |
|---|---|---|
| `AUTORIZADOR_INACESSIVEL` | 504 | rede, SEFAZ fora ou SOAP Fault. Com `pode_ter_sido_processada: true` a nota pode ter sido autorizada: repita o mesmo pedido (mesma `Idempotency-Key`). Se emitir off-line para não parar o caixa, a tentativa normal ainda pode sair autorizada: resolva-a pelo passo 6 (cancelamento por substituição), ou a venda fica com duas notas. O campo fala da nota, e só é `false` com prova de que nada foi enviado (recusa do motor antes de qualquer envio). Na consulta e no `reconciliar` sem resposta ele é `true`: a consulta só lê e pode ser repetida; não emita de novo até ela responder |
| `IDEMPOTENCIA_EM_ANDAMENTO` | 409 | a mesma `Idempotency-Key` ainda está sendo processada: espere e repita |
| `PEDIDO_INVALIDO` | 422 | corpo fora do contrato (inclui QR Code fora do registry da UF) |
| `REGRA_LEIAUTE` | 422 | o XML montado não passou no XSD oficial: nada saiu |
| `CSC_AUSENTE` | 422 | QR Code v2 sem CSC no cofre: grave o CSC ou use v3 |
| `CERTIFICADO_AUSENTE` | 422 | sem A1 ativo |
| `AMBIENTE_PRODUCAO_NAO_HABILITADO` | 403 | produção não habilitada para o tenant e o modelo |
| `TRANSMISSAO_NAO_DISPONIVEL` | 501 | sem endpoint oficial da UF |
| `AUTORIZADOR_RECUSOU` | 502 | SOAP Fault na consulta: nada gravado, repita a consulta. Na emissão e no evento (cancelamento, cancelamento por substituição) o Fault não prova que nada foi recebido: é 504 com `pode_ter_sido_processada`, a nota ou o pedido ficam sem desfecho e o número fica preso; consulte ou repita o mesmo pedido, nunca emita outra nota para a mesma venda antes da consulta |
| `DOCUMENTO_NAO_ENCONTRADO` | 404 | chave inexistente para este tenant |
| `EVENTO_NAO_PERMITIDO_NO_ESTADO` | 409 | nota já cancelada por outro evento |
| `CANCELAMENTO_NFCE_CONFLITO` | 409 | outra justificativa já pedida para a mesma nota |
| `COTA_EXCEDIDA` | 429 | cota de emissão: tente depois do `Retry-After` |
