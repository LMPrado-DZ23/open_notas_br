# SEFAZ-GO — NF-e 4.00

**Estado neste projeto:** geração, validação de XSD, assinatura e consulta de status estão exercitados.
**Transmissão de NF-e não é exposta por rota** — o módulo existe e é testado, mas nenhum endpoint o
chama. Sem credenciamento do emitente na SEFAZ-GO, o caminho para em `BLOCKED`.

## Pré-requisitos

| Item | Detalhe |
|---|---|
| **Credenciamento na SEFAZ-GO** | por **emitente** e por **UF**; é ato do contribuinte, não do software. Sem ele, `cStat` de rejeição é o melhor que se obtém |
| **Certificado A1 do emitente** | e-CNPJ; o CNPJ do certificado é o que vira emitente no XML |
| **Inscrição estadual ativa** | coerente com o CNPJ e com a UF do emitente |
| **Tabela `webservices_sefaz` preenchida** | os endpoints **não** são versionados no código (ver abaixo) |

## Por que não há URL no código

Decisão deliberada, documentada em `app/nfe/soap.py:11` e `app/nfe/transporte.py:7`: **nenhuma URL fixa
no código**. O endpoint vem da tabela `webservices_sefaz` (migração `0005`), com a chave
`(uf, ambiente, servico)` e constraint `url LIKE 'https://%'`.

Isso evita o defeito clássico de embutir o endereço de homologação e apontar para produção por acidente.
O custo é que **alguém precisa popular a tabela com as URLs oficiais** — e essa é uma obrigação do
operador, com fonte oficial, não um default do projeto.

```sql
-- exemplo de forma (as URLs reais devem vir da fonte oficial da SEFAZ-GO)
select uf, ambiente, servico, url from webservices_sefaz where uf = 'GO' order by ambiente, servico;
```

Se a tabela estiver vazia para `GO`, a transmissão falha com erro de configuração — de propósito, em vez
de usar um endereço adivinhado.

## O que está pronto

```bash
# 1. status do serviço (não é autorização de nota: cStat 107 significa "serviço em operação")
curl -s -H "X-API-Key: $CHAVE" \
  "http://localhost:8081/v1/transportes/status?documento=nfe&uf=GO&ambiente=homologacao"

# 2. gerar e assinar XML de CT-e/MDF-e (a rota devolve o XML; NÃO transmite)
curl -s -X POST -H "X-API-Key: $CHAVE" -H "Content-Type: application/json" \
  -d @payload-cte.json http://localhost:8081/v1/transportes/cte
```

A rota de transporte deixa isso explícito na própria descrição: **"Isto não transmite."** Ela devolve o
XML assinado e validado contra o XSD, e quem transmite é o cliente.

## O que está `BLOCKED`

| Item | Bloqueio |
|---|---|
| Autorização de NF-e (`NFeAutorizacao4`) | credenciamento + rota que exponha o módulo |
| Recibo e procuração do recibo | depende do item acima |
| Cancelamento, CC-e, inutilização | idem |
| Distribuição DF-e / manifestação | não implementado |

## Erros comuns

| Sintoma | Causa provável |
|---|---|
| `422` com erro de certificado | A1 vencido (a mensagem traz a data) ou `.pfx` sem a chave privada |
| Rejeição `cStat 107` inesperada | na verdade 107 é **sucesso** de status: o serviço está no ar |
| Rejeição de assinatura | C14N e `SignatureValue` estão cobertos por teste; se falhar em produção, o XML foi alterado depois de assinar |
| `503` com `Retry-After` | circuito aberto por indisponibilidade do autorizador. **Consulte a nota antes de reenviar** — timeout é ambíguo por definição |

## Como registrar um provedor homologado

Não declare "homologado" sem resposta registrada. Ao conseguir a primeira autorização real:

1. guarde o XML autorizado e o `cStat` (sem CNPJ no commit — use hash, como em `docs/MATRIZ-COBERTURA.md`);
2. atualize `docs/MATRIZ-COBERTURA.md` na linha de NF-e, citando a data e o ambiente;
3. abra PR com a evidência. Enquanto isso não acontecer, a linha continua `PARTIAL`.
