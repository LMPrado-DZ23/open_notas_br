# Runbook — Restore de backup

## Por que existe

Restaurar errado é pior que não restaurar: certificado e segredo de webhook são selados com a
**chave-mestra**. Banco restaurado em ambiente com outra chave abre envelope ilegível.

## Procedimento

1. Confirmar qual chave-mestra selou aquele banco (`MASTER_ENCRYPTION_KEY` do ambiente de origem).
2. `pg_restore` no banco novo **sem** apontar a API para ele ainda.
3. Subir a API com a chave correta e tentar abrir um certificado (`GET /v1/me/certificados` mostra saúde).
4. Envelope ilegível responde **422 `CRIPTOGRAFIA`** com instrução de recadastrar — não 500. Se vier 500,
   é regressão: abrir issue imediatamente.
5. Só então apontar tráfego.

## Verificação

- Certificado abre e assina (`POST /v1/me/certificados/{id}/saude` ou emissão em ambiente de teste).
- Webhook entrega com o segredo restaurado (HMAC confere no receptor).

## Exercitado em

**Não exercitado ao vivo ainda.** O que existe é teste automatizado do caminho de erro (envelope com
chave-mestra divergente devolve 422 `CRIPTOGRAFIA`) e do certificado vencido; o `pg_dump`/`pg_restore`
com a mesma chave não foi ensaiado nesta sessão.
