# Brizu — atendimento pago vira NFS-e

O Brizu chama este serviço quando um atendimento é pago. O evento vira NFS-e no tenant dono da chave. Depois, pelas
rotas de emissão, o Brizu consulta a nota, cancela ou substitui.

**Este guia é executado.** Cada bloco `http` marcado com `<!-- exemplo: ... -->` roda, na ordem, em
`tests/test_guia_brizu.py`, contra o motor com o dublê da SEFIN: se o contrato mudar e o guia não, o teste falha.
Os dados são fictícios.

## Pré-requisitos

Idênticos aos do [DZ23](dz23.md): configuração fiscal, certificado para emissão real (dispensável no
mock) e API key com os escopos `emissao` (pedidos que escrevem) e `leitura` (consultas). Todo pedido leva o cabeçalho
`X-API-Key` (omitido nos blocos abaixo).

## 1. Emitir: o atendimento pago

A única diferença em relação ao DZ23 é o nome do campo de descrição: aqui se chama **`servico`**.

<!-- exemplo: status=201 guarda=invoice_id espera=parceiro:brizu espera=status:authorized -->
```http
POST /v1/integracoes/brizu/atendimentos

{
  "evento_id": "ag-9876",
  "valor": 90.00,
  "servico": "Corte feminino",
  "cliente": {"nome": "Cliente Exemplo", "documento": "11144477735"},
  "agendamento_id": "AG-1"
}
```

| Campo | Obrigatório | Regra |
|---|---|---|
| `evento_id` | **sim** | chave de idempotência (guardada como `brizu:{evento_id}`) |
| `valor` | **sim** | maior que zero |
| `servico` | **sim** | **não** é `descricao`; mandar `descricao` aqui dá `422` |
| `competencia` | não | `AAAA-MM`; padrão é o mês corrente |
| `data_competencia` | só se `competencia` não for o mês corrente | `AAAA-MM-DD`, a data da prestação do serviço: é a competência que vai na nota. Sem ela, mês anterior é `422` e nada é gravado: reenvie o mesmo `evento_id` com a data |
| `cliente` | não | objeto com `nome`, `documento`, `email` |
| `agendamento_id` | não | referência do agendamento |

A resposta traz `invoice_id`, `status` e `chave`. Guarde o `invoice_id`: é ele que as rotas seguintes usam.

O mesmo `evento_id` de novo (webhook repetido, retry de rede) **não** gera segunda nota: devolve a primeira com `200`
e `ja_existia: true`.

<!-- exemplo: status=200 espera=ja_existia:true -->
```http
POST /v1/integracoes/brizu/atendimentos

{
  "evento_id": "ag-9876",
  "valor": 90.00,
  "servico": "Corte feminino",
  "cliente": {"nome": "Cliente Exemplo", "documento": "11144477735"},
  "agendamento_id": "AG-1"
}
```

## 2. Consultar

<!-- exemplo: status=200 espera=status:authorized espera=documento.tem_xml_autorizado:true -->
```http
GET /v1/emissoes/{invoice_id}
```

`status` é `authorized`, `cancelled`, `rejected`, `processing` (sem desfecho do autorizador ainda) ou `error`. O XML
autorizado vem em `xml_autorizado`; o DANFSe em `GET /v1/emissoes/{invoice_id}/danfse`.

<!-- exemplo: status=200 -->
```http
GET /v1/emissoes/{invoice_id}/danfse
```

`processing` depois de queda de rede não se resolve reenviando: peça a reconciliação, que consulta a DPS na SEFIN e
conclui a nota se ela existir (`409` se não há o que reconciliar).

<!-- exemplo: status=409 -->
```http
POST /v1/emissoes/{invoice_id}/reconciliar
```

## 3. Substituir: o atendimento foi cobrado errado

Substituir emite uma NFS-e nova (a substituta) que **cancela** a antiga no mesmo ato: a DPS sai com o grupo `subst`
e o Sistema Nacional registra sozinho o cancelamento por substituição (evento 105102) na antiga. A substituta tem a
**mesma competência** da antiga. `codigo_cancelamento` é o motivo: `01` desenquadramento do Simples, `02`
enquadramento no Simples, `03`/`04` inclusão/exclusão retroativa de imunidade ou isenção, `05` rejeição pelo tomador,
`99` outros (com `motivo` de 15 a 255 caracteres). A `Idempotency-Key` é obrigatória.

<!-- exemplo: status=201 guarda=substituta_id:invoice_id espera=status:authorized -->
```http
POST /v1/emissoes/{invoice_id}/substituicao
Idempotency-Key: brizu-subst-ag-9876

{
  "valor": 90.00,
  "descricao": "Corte feminino e escova",
  "tomador_documento": "11144477735",
  "tomador_nome": "Cliente Exemplo",
  "codigo_cancelamento": "99",
  "motivo": "Servico prestado diferente do cobrado no agendamento"
}
```

A consulta mostra as duas pontas. A antiga fica `cancelled`, com `substituicao.situacao` `substituida`:

<!-- exemplo: status=200 espera=status:cancelled espera=substituicao.situacao:substituida -->
```http
GET /v1/emissoes/{invoice_id}
```

e a substituta aponta para ela em `substituicao.substitui_invoice_id`:

<!-- exemplo: status=200 espera=substituicao.substitui_invoice_id:{invoice_id} -->
```http
GET /v1/emissoes/{substituta_id}
```

Nota cancelada (inclusive por substituição) não é substituída de novo:

<!-- exemplo: status=409 -->
```http
POST /v1/emissoes/{invoice_id}/substituicao
Idempotency-Key: brizu-subst-ag-9876-b

{
  "valor": 90.00,
  "descricao": "Corte feminino",
  "codigo_cancelamento": "99",
  "motivo": "Segunda tentativa de substituir a mesma nota"
}
```

Os webhooks contam o mesmo: `nfse.autorizada` da substituta (com `substitui`) e `nfse.substituida` da antiga.
Resposta `502` com desfecho ambíguo deixa a substituta em `processing`: **não** repita com outra chave (seria
recusado até haver desfecho); reconcilie a substituta. A antiga nunca é dada como cancelada sem substituta.

## 4. Cancelar: o atendimento não aconteceu

`c_motivo` é `1` (erro na emissão), `2` (serviço não prestado) ou `9` (outros); `x_motivo` tem de 15 a 255
caracteres.

<!-- exemplo: status=200 espera=status:cancelled -->
```http
POST /v1/emissoes/{substituta_id}/cancelamento

{"c_motivo": "2", "x_motivo": "Cliente nao compareceu ao atendimento"}
```

Cancelar de novo é `409`:

<!-- exemplo: status=409 -->
```http
POST /v1/emissoes/{substituta_id}/cancelamento

{"c_motivo": "2", "x_motivo": "Cliente nao compareceu ao atendimento"}
```

## Erros comuns

| Sintoma | Causa |
|---|---|
| `422` de campo obrigatório | usou `descricao` em vez de `servico` — erro mais comum desta rota |
| `422` "valor deve ser maior que zero" | valor zero, negativo ou string com vírgula |
| `200` quando esperava `201` | reenvio do mesmo `evento_id` |
| `403` | chave de leitura; gere uma com escopo `emissao` |
| `409` na substituição | nota já cancelada ou substituída, substituta anterior sem desfecho, ou fora do prazo |
| `422` na substituição | `codigo_cancelamento` fora do domínio, `99` sem `motivo`, outra competência, ou campo que a regra do Anexo I não deixa mudar (E0059 a E0064) |

## Por que existem dois conectores tão parecidos

Porque o vocabulário é do parceiro, não do domínio. Normalizar `servico` e `descricao` no mesmo campo
dentro de um `if` faria a regra de cada parceiro desaparecer no meio da emissão. Cada conector traduz o
seu payload e devolve o mesmo `EventoParceiroOut`; a emissão é uma só.

Se o Brizu mudar o contrato, muda um arquivo — `app/integrations/brizu/conector.py` — e o teste dele.
