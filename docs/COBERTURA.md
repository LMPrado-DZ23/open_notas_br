# Cobertura em três eixos

> **Gerado por `python -m scripts.gerar_cobertura`. Não edite à mão.**
> O gate roda `--check`: a lista de fluxos e as contagens fiscais têm de bater com o código e com a
> matriz. A medição de linha/ramo é lida de `.coverage` quando existe.

## Resumo

| Eixo | O que mede | Valor |
|---|---|---|
| Linha/ramo | caminhos de código executados pelos testes | **100%** de linha e ramo — 84431 statements, 18742 ramos (`.coverage`) |
| Funcional | fluxos ponta a ponta exercitados pelo `demo_e2e` (sem rede) | **11 passos**, 18 verificações (20 com `DEMO_WEBHOOK_URL`) |
| Fiscal | células da matriz de capacidades | **554 células**: 421 `IMPLEMENTED`, 8 `IMPLEMENTATION_PENDING`, 25 `NOT_STARTED` |

**Nenhum eixo substitui o outro.** Cobertura de linha em 100% convive com 47 células sem
implementação; um fluxo funcional verde não prova que o autorizador aceita o documento.

## 1. Linha e ramo

Piso de 100% configurado em `pyproject.toml` (`branch = true`, `fail_under = 100`).
Medição: `pytest --cov=app --cov=src/notasbr`.

## 2. Funcional — fluxos do `demo_e2e`

Cada item é um passo executado contra a API real com `NFSE_ADAPTER=mock`, Postgres e Redis reais.
Não é teste unitário: é o caminho completo (tenant → config → certificado → emissão → PDF → webhook).

- 0. API no ar
- 1. Criar tenant
- 2. Configuração fiscal
- 3. Upload do certificado A1 de teste (`scripts/gerar_a1_de_teste`)
- 4. Webhook configurado com segredo
- 5. Emitir NFS-e
- 6. Idempotência (mesma chave de idempotência)
- 7. DANFSe local (PDF)
- 8. Aviso da nota: na fila de entregas, ou recebido e com a assinatura conferida (`DEMO_WEBHOOK_URL` público)
- 9. Apuração da competência
- 10. Guia (MAN/DNA)

## 3. Fiscal — células da matriz

| Dimensão | Valor | Células |
|---|---|---|
| Implementação | `IMPLEMENTED` | 421 |
| Implementação | `IMPLEMENTATION_PENDING` | 8 |
| Implementação | `NOT_STARTED` | 25 |
| Validação | `HOMOLOGATED` | 6 |
| Validação | `TESTED_INTEGRATION` | 402 |
| Validação | `TESTED_LOCAL` | 19 |
| Validação | `NONE` | 127 |

Fonte: [`docs/MATRIZ-CAPACIDADES.md`](MATRIZ-CAPACIDADES.md) (gerada por `scripts/gerar_matriz.py`).

## 4. O que este relatório não prova

- Não prova que o documento é aceito pelo autorizador: isso é `HOMOLOGATED`, com protocolo.
- Não mede qualidade de asserção: um teste pode executar 100% das linhas e afirmar pouco
  (teste de mutação é a resposta, previsto no F0 como meta).
- Não cobre frontend nem infraestrutura: ainda não existem (F8/F13).
