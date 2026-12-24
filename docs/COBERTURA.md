# Cobertura em três eixos

> **Gerado por `python -m scripts.gerar_cobertura`. Não edite à mão.**
> O gate roda `--check`: a lista de fluxos e as contagens fiscais têm de bater com o código e com a
> matriz. A medição de linha/ramo é lida de `.coverage` quando existe.

## Resumo

| Eixo | O que mede | Valor |
|---|---|---|
<<<<<<< HEAD
| Linha/ramo | caminhos de código executados pelos testes | **100%** de linha e ramo — 61856 statements, 13380 ramos (`.coverage`) |
=======
| Linha/ramo | caminhos de código executados pelos testes | **100%** de linha e ramo — 63659 statements, 13556 ramos (`.coverage`) |
>>>>>>> origin/main
| Funcional | fluxos ponta a ponta exercitados pelo `demo_e2e` (sem rede) | **11 passos**, 20 verificações |
| Fiscal | células da matriz de capacidades | **481 células**: 356 `IMPLEMENTED`, 5 `IMPLEMENTATION_PENDING`, 25 `NOT_STARTED` |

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
- 3. Upload do certificado A1 (autoassinado, gerado agora)
- 4. Webhook configurado com segredo
- 5. Emitir NFS-e
- 6. Idempotência (mesma chave de idempotência)
- 7. DANFSe local (PDF)
- 8. Webhook assinado (aguardando o worker)
- 9. Apuração da competência
- 10. Guia (MAN/DNA)

## 3. Fiscal — células da matriz

| Dimensão | Valor | Células |
|---|---|---|
| Implementação | `IMPLEMENTED` | 356 |
| Implementação | `IMPLEMENTATION_PENDING` | 5 |
| Implementação | `NOT_STARTED` | 25 |
| Validação | `HOMOLOGATED` | 6 |
| Validação | `TESTED_INTEGRATION` | 348 |
| Validação | `TESTED_LOCAL` | 7 |
| Validação | `NONE` | 120 |

Fonte: [`docs/MATRIZ-CAPACIDADES.md`](MATRIZ-CAPACIDADES.md) (gerada por `scripts/gerar_matriz.py`).

## 4. O que este relatório não prova

- Não prova que o documento é aceito pelo autorizador: isso é `HOMOLOGATED`, com protocolo.
- Não mede qualidade de asserção: um teste pode executar 100% das linhas e afirmar pouco
  (teste de mutação é a resposta, previsto no F0 como meta).
- Não cobre frontend nem infraestrutura: ainda não existem (F8/F13).
