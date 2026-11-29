# Brizu — atendimento pago vira NFS-e

O Brizu chama este serviço quando um atendimento é pago. O evento vira NFS-e no tenant dono da chave.

## Pré-requisitos

Idênticos aos do [DZ23](dz23.md): configuração fiscal, certificado para emissão real (dispensável no
mock) e API key com escopo `emissao`.

## Payload — atenção: o campo muda de nome

A única diferença em relação ao DZ23 é o nome do campo de descrição: aqui se chama **`servico`**.

```json
{
  "evento_id": "ag-9876",
  "valor": 90.00,
  "servico": "Corte feminino",
  "competencia": "2026-11",
  "cliente": {"nome": "Ana Souza", "documento": "98765432100"},
  "agendamento_id": "AG-1"
}
```

| Campo | Obrigatório | Regra |
|---|---|---|
| `evento_id` | **sim** | chave de idempotência (guardada como `brizu:{evento_id}`) |
| `valor` | **sim** | maior que zero |
| `servico` | **sim** | **não** é `descricao`; mandar `descricao` aqui dá `422` |
| `competencia` | não | `AAAA-MM`; padrão é o mês corrente |
| `cliente` | não | objeto com `nome`, `documento`, `email` |
| `agendamento_id` | não | referência do agendamento |

## Chamada

```bash
curl -s -X POST -H "X-API-Key: $CHAVE" -H "Content-Type: application/json" \
  -d '{"evento_id":"ag-9876","valor":90.00,"servico":"Corte feminino",'\
'"cliente":{"nome":"Ana Souza","documento":"98765432100"}}' \
  http://localhost:8081/v1/integracoes/brizu/atendimentos
```

Respostas: **`201`** novo, **`200`** já processado (idempotente), **`422`** payload inválido.

## Erros comuns

| Sintoma | Causa |
|---|---|
| `422` de campo obrigatório | usou `descricao` em vez de `servico` — erro mais comum desta rota |
| `422` "valor deve ser maior que zero" | valor zero, negativo ou string com vírgula |
| `200` quando esperava `201` | reenvio do mesmo `evento_id` |
| `403` | chave de leitura; gere uma com escopo `emissao` |

## Por que existem dois conectores tão parecidos

Porque o vocabulário é do parceiro, não do domínio. Normalizar `servico` e `descricao` no mesmo campo
dentro de um `if` faria a regra de cada parceiro desaparecer no meio da emissão. Cada conector traduz o
seu payload e devolve o mesmo `EventoParceiroOut`; a emissão é uma só.

Se o Brizu mudar o contrato, muda um arquivo — `app/integrations/brizu/conector.py` — e o teste dele.
