# Arquitetura

Onde está cada arquivo, rota e tabela: [MAPA.md](MAPA.md), gerado do código. Este documento descreve primeiro a
biblioteca de auditoria de XML (`src/notasbr/`); o serviço, com a transmissão aos autorizadores, está em `app/`.

## Princípio condutor

O núcleo não deve exigir instalação pesada para ser útil. Um contador que quer
conferir um XML precisa rodar um comando, não montar um ambiente com FastAPI,
lxml, criptografia e driver de banco. Por isso: **stdlib para o núcleo, extras
opcionais para o resto**. Hoje o núcleo instala com zero dependências.

## Camadas

```
                    ┌──────────────────────────────┐
   XML em disco ──▶ │ xml_util.parse_seguro        │  recusa DTD/ENTITY, limita tamanho
                    └──────────────┬───────────────┘
                                   ▼
                    ┌──────────────────────────────┐
                    │ auditor._detectar            │  raiz → nfe | cte, ou erro claro
                    │ auditor._preparar_contexto   │  extrai chave, versão, emitente
                    └──────────────┬───────────────┘
                                   ▼
                    ┌──────────────────────────────┐
                    │ regras.Contexto + REGRAS      │  cada regra lê e registra achados
                    └──────────────┬───────────────┘
                                   ▼
                    ┌──────────────────────────────┐
                    │ modelos.Relatorio.to_dict()   │  contrato notasbr.relatorio/1
                    └──────────────────────────────┘
                                   │
              ┌────────────────────┼────────────────────┐
              ▼                    ▼                    ▼
          cli.main()           api:app            uso como biblioteca
```

## Módulos

Caminhos relativos a `src/notasbr/`.

| Módulo | Responsabilidade | Depende de |
|---|---|---|
| `versao.py` | versão da ferramenta e do contrato JSON | — |
| `erros.py` | hierarquia de exceções de domínio | — |
| `cadastros.py` | CNPJ/CPF: DV módulo 11, formatação, mascaramento | — |
| `chave.py` | chave de 44 dígitos: layout, DV, decomposição | `cadastros`, `erros` |
| `xml_util.py` | parse seguro, navegação por nome local, `Decimal`, caminhos | `erros` |
| `modelos.py` | `Achado`, `Pulada`, `Resumo`, `Relatorio` | `versao` |
| `regras/base.py` | `Contexto`, registro `@regra`, tolerância monetária | `modelos`, `xml_util` |
| `regras/*.py` | as 37 regras, agrupadas por família | `regras/base` |
| `auditor.py` | orquestra detecção, regras e montagem do relatório | tudo acima |
| `cli.py` | argparse, saída texto/JSON, códigos de saída | `auditor` |
| `api.py` | FastAPI (extra `api`) | `auditor` + FastAPI |

## Decisões estruturais que sustentam o resto

**Navegação por nome local, não por nome qualificado.** NF-e e CT-e usam default
namespace, e há emissor que troca prefixo. `xml_util.navegar` compara o nome local
da tag, então `<ns0:infNFe>` e `<infNFe>` são o mesmo caminho. O namespace do
documento é conferido **uma vez**, pela regra `DOC-NS-001`, em vez de espalhar
verificação de URI por 37 regras.

**`Contexto` separa corpo de raiz.** Quase toda regra lê dentro de `infNFe`/
`infCte`, então `ctx.txt("ide/nNF")` já é relativo ao corpo e o caminho do achado
sai prefixado automaticamente. Mas `Signature` e `protNFe` são **irmãos** do
corpo; para esses existe `ctx.elem_raiz` / `erro_em`, que reportam o caminho real.
Essa distinção nasceu de um bug real: achados de assinatura apareciam como
`infNFe/Signature` antes dessa correção.

**Falha de regra é achado, nunca silêncio.** Cada regra roda dentro de
`try/except`. Uma exceção vira `MOTOR-001` com severidade **erro**. O pior
resultado possível de um bug é um relatório reprovado com explicação — nunca um
"aprovado" por omissão. Há teste cobrindo exatamente isso.

**Regra pulada é registrada.** Quando falta pré-requisito (a assinatura não tem
certificado, a chave é inválida), a regra chama `ctx.pular(...)` em vez de
retornar em silêncio. O consumidor vê `regras_puladas` e sabe o que não foi
avaliado. Regra pulada não conta como satisfeita.

**Severidade calibrada por certeza, não por gravidade percebida.** Onde a regra
oficial varia por nota técnica ou por UF, o achado é `aviso` ou `informacao`, não
`erro`. Reprovar documento legítimo destrói a confiança mais rápido do que deixar
passar um caso de borda. Exemplos deliberados: `CHAVE-AMM-002` (fuso e
contingência), `TOTAL-COMPOSICAO-001` (composição de `vNF`),
`TRIB-CRT-001` (exceções de regime).

## O registro de regras e sua armadilha

`@regra` adiciona a função a `REGRAS` no import do módulo. Um módulo de regra que
não é importado em `regras/__init__.py` **nunca executa** — e o relatório sai
"aprovado" sem aquela checagem. É a falha silenciosa clássica dessa arquitetura.

Mitigação atual: o import explícito em `regras/__init__.py` e o teste
`test_lista_catalogo`, que verifica a presença de regras específicas no catálogo.
Se você adicionar um módulo, adicione o import.

## Fluxo de dados do relatório

1. `parse_seguro` valida tamanho, ausência de DTD e boa formação.
2. `_detectar` mapeia a raiz para `nfe` ou `cte`; raízes conhecidas mas não
   auditáveis (`enviNFe`, `procEventoNFe`) geram mensagem específica.
3. `_preparar_contexto` localiza o corpo, extrai a chave do `Id` (com fallback
   para o protocolo), tenta `ChaveAcesso.parse` e coleta emitente, destinatário,
   valor total e ambiente.
4. As regras do tipo rodam em ordem de registro.
5. `Relatorio.to_dict()` ordena achados por severidade e código e serializa.

## Testes

Os testes da biblioteca são organizados por camada: unidade (chave, cadastros, xml_util), regra a
regra (uma mutação por caso, a partir de fixture autoconsistente), CLI (códigos de
saída e JSON) e API (só roda com o extra instalado).

As fixtures são **sintéticas e geradas por código** (`tests/construir.py`), não
XML gravado em disco. Gerar por código garante que a chave, o `cDV` e os totais
sejam sempre coerentes, e deixa a mutação de um caso explícita.

## Segurança, tenancy e isolamento (verificado em 2026-11-28)

Cada linha é um limite **demonstrado por teste**, com o mecanismo e a limitação declarada. Cobertura de
100% não substitui esta tabela: ela diz que o código executou, não que o limite existe.

| Limite | Mecanismo | Teste que demonstra | Limitação conhecida |
|---|---|---|---|
| tenant vem da **credencial**, nunca do corpo | `app/api/deps.py` `tenant_atual` resolve o tenant pela `X-API-Key`; nenhuma rota aceita `tenant_id` de entrada | testes de rota (401 sem chave; 403 de escopo) | — |
| **escopos** de chave | `deps.py:51`: `GET`/`HEAD`/`OPTIONS` exigem `leitura`, o resto exige `emissao`; `None` = sem restrição (chave legada), `[]` = nenhum | `tests/test_correcoes_escopos.py` (4 casos) | **grosseiro por desenho**: é por método HTTP, não por recurso; não existe `documentos:ler` |
| **IDOR** em documentos, XML/PDF, eventos, apuração, certificados, DLQ, lotes | toda consulta filtra por `tenant_id` da credencial | ~40 testes `*de_outro_tenant*` (404/422 em vez de dado) | — |
| certificado **selado por tenant** | AES-256-GCM com `aad_do_tenant`; envelope de um tenant não abre em outro | `test_cofre_envelope.py`, `test_fase2_certificado.py` | — |
| **rotação / expiração / revogação** de API key | `app/tenants/service.py`: rotação gera nova e limpa revogação; expiração comparada em UTC; revogação por carimbo | `tests/test_chave_expira_revoga.py` | revogação não afeta outro tenant (testado), mas não há histórico de chaves antigas |
| **rate limit** ativo | `app/main.py` registra `MiddlewareRateLimit` com `ArmazenamentoRedis` (IP de quem não autentica); a cota de quem autentica é do **consumidor**, contada depois da autenticação (`app/consumidores/cota.py`, ADR 0015) | `tests/test_ratelimit_instalado.py`, `tests/test_consumidores_cota.py` | fail-closed por padrão (`RATE_LIMIT_FAIL_CLOSED`): Redis fora responde 503; contagem no Redis, uma cota para todas as réplicas |
| **circuit breaker** por autorizador e operação | `app/nfse/resiliencia.py`: chave `sefaz:GO:producao:55:autorizacao`, `municipio:5200258:producao:emitir` — **sem tenant na chave** | `tests/test_resiliencia*.py` | estado é **compartilhado** entre tenants de propósito (o autorizador é o mesmo); sem estado cross-tenant vazando dado |
| **DLQ** e replay | rota `POST /v1/admin/dlq/{id}/replay` com `exigir_admin`; replay duplo e item descartado recusados | `tests/test_dlq.py` (8 testes) | a trilha é a **própria linha** da DLQ (status/tentativas); não há identidade de operador, só token de admin |
| **segredos fora de log** | redação de campos sensíveis no logging | `tests/test_logging_redacao.py` | — |
| **métricas sem PII**, cardinalidade controlada | rótulos são template de rota, autorizador, resultado — **nunca** tenant, chave ou CNPJ | `tests/test_metricas_alertas.py` | — |
| **exportação** isolada | export filtra por tenant | `tests/test_exportacao_tenant.py` | — |
| **runbooks** correspondem ao deploy | `docs/runbooks/` + `ops/observability/` | um ensaio ao vivo (worker parado → alerta → resolvido) | os demais runbooks **não** foram exercitados ao vivo; estão marcados como tal |

### O que esta tabela **não** prova

- **Não houve pentest.** Todos os limites acima são autoavaliação por teste; nenhum foi tentado por
  terceiro.
- **Representação por procuração** não é provada em tempo de execução: o modelo não guarda CNPJ do
  emitente nem vínculo de procurador (`docs/REQUISITOS-FONTES.md`, lacuna estrutural). Emissão por
  representação em produção: `BLOCKED`.
- Concorrência multi-processo não foi testada; idempotência foi verificada com um processo por vez.

## Onde fica a transmissão

No serviço, em `app/`, e não nesta biblioteca: envelope SOAP em `app/nfe/soap.py`, cliente em
`app/nfe/transporte.py`, certificado A1 em `app/certificates/` e os endereços por UF na tabela `webservices_sefaz`.
A biblioteca continua sem conhecer rede.
