# Mapa estrutural — Open Notas BR

repo: `C:\\Users\\lmpra\\Documents\\deepseek-harness\\default-workspace\\open_notas_br`  
commit de referência: `ff0c407`  
branch: `codex/nfce-qr-v3-offline`  
lido em: `2026-12-04`  
pergunta: quais peças do projeto mudam juntas e quais fronteiras, duplicações ou sobras podem ser simplificadas sem alterar o comportamento fiscal?

## Escopo e confiança

- **Escopo:** repositório inteiro, com foco em `app/`, `src/`, `tests/`, `scripts/`, `docs/`, CI e empacotamento.
- **Tamanho:** 1.198 arquivos rastreados; 102.634 linhas escaneadas; 589 arquivos Python e 176 XSD.
- **Confiança:** stack, entrypoint, CI, composição de rotas e arquivos do caminho fiscal foram confirmados; dependências externas, banco real, SEFAZ e arquivos gerados não foram verificados em produção.
- **Amostragem declarada:** `pyproject.toml`, `Dockerfile`, `docker-compose.yml`, `.github/workflows/*`, `app/main.py`, `app/api/v1/router.py`, módulos `app/cte`, `app/mdfe`, `app/transportes`, testes relacionados e documentação de estado. Não foi feita leitura integral dos 1.198 arquivos.

## Stack e execução

| Item | Evidência | Estado |
|---|---|---|
| Runtime | `app/main.py:160-200` cria a aplicação FastAPI | VERIFIED |
| API v1 | `app/api/v1/router.py:48-88` agrega 40 routers | VERIFIED |
| Container | `Dockerfile:26-28` executa `uvicorn app.main:app` | VERIFIED |
| Worker | `docker-compose.yml:102-105` executa `arq app.worker.main.WorkerSettings` | VERIFIED |
| Persistência | `pyproject.toml` declara SQLAlchemy/Alembic/asyncpg; `alembic/` existe | VERIFIED por código, banco real UNKNOWN |
| Testes | `pyproject.toml` define `tests/`; suíte local passou antes deste mapa | VERIFIED |
| CI | `.github/workflows/ci.yml` existe; estado remoto do próximo commit ainda UNKNOWN | PARTIAL |

## Grafo do caminho crítico

```text
HTTP /v1
  -> app/main.py:200 inclui v1_router
  -> app/api/v1/router.py:85-88 inclui transporte
  -> app/api/v1/transportes_transmissao.py e transportes_status.py
  -> app/cte/transmissao.py:30 / app/mdfe/transmissao.py:24
  -> app/transportes/reconciliacao.py:31 guarda a prova local
  -> banco via modelos/sessão em app/db
```

As consultas de situação CT-e/MDF-e possuem módulos de domínio (`app/cte/consulta_situacao.py:64` e `app/mdfe/consulta_situacao.py:46`) e testes locais, mas não há rota de consulta correspondente no agregador observado. Isso é **IMPLEMENTATION_PENDING**, não código morto: a matriz fiscal e os testes documentam a capacidade pendente.

## Hubs e zonas de risco

| Zona | Evidência | Blast radius | Regra de limpeza |
|---|---|---|---|
| Composição da aplicação | `app/main.py:160-204` | toda API, health, métricas e painel | não mover sem teste de boot/OpenAPI |
| Agregador de rotas | `app/api/v1/router.py:48-88` | todos os endpoints v1 | alterações somente em fatias de domínio |
| Tenant/modelos | `app/db/models/tenant.py`, `invoice.py` | isolamento de dados | não tocar sem plano e regressão multi-tenant |
| Certificados/cofre | `app/certificates/cofre.py`, `service.py` | assinatura e segredo | não tocar nesta limpeza estrutural |
| Transporte fiscal | `app/cte`, `app/mdfe`, `app/transportes` | autorização, idempotência e evidências | separar composição de domínio sem mudar rede |

## Estado, escritores e leitores

- A prova local de autorização de CT-e/MDF-e é escrita pela reconciliação em `app/transportes/reconciliacao.py:31` e lida pelos testes de reconciliação; banco real não foi consultado.
- O transporte externo é um efeito de integração e está deliberadamente bloqueado para esta missão; nenhum teste desta etapa deve chamar SEFAZ.
- O checkout contém caches e diretórios temporários ignorados; eles aparecem na varredura física, mas não são candidatos a remoção do código.

## Candidatos estruturais, não remoções automáticas

1. `app/main.py` contém composição, métricas e detalhes de runtime; separar por responsabilidade pode reduzir acoplamento, mas exige caracterização de boot/OpenAPI.
2. `app/api/v1/router.py` é um agregador longo; agrupamento por domínio pode melhorar leitura, mas cada movimento precisa preservar ordem, tags e contrato.
3. `app/cte/transmissao.py`, `app/mdfe/transmissao.py` e consultas de situação são folhas de domínio usadas por testes e capacidades futuras; não são lixo confirmado.
4. `scripts/matriz.py` tem 1.037 linhas e alto churn; é ferramenta de governança, não parte do runtime, e deve ser tratada em fatia própria.

## Não tocar sem plano

- `app/core/*`, `app/db/models/*`, `app/certificates/*`: fronteiras de segurança, segredo e tenant.
- `alembic/versions/*`: migrações e dados persistidos.
- `app/main.py` e `app/api/v1/router.py`: composição global, salvo refatoração com testes de contrato.
- qualquer cliente SOAP/certificado ou endpoint externo: sem envio real à SEFAZ nesta missão.

## Lacunas

- Banco PostgreSQL/Redis de produção e estado remoto do GitHub não foram verificados neste mapa.
- Não foi confirmado código morto; a regra exige ausência de import, entrada dinâmica, configuração, script e CI.
- Não há análise de performance de produção nem teste de carga contra autorizador real.

## Revalidação

`git log --oneline 9a01cd6..HEAD --name-only` e `scripts/check_ci.py` devem ser executados antes de aceitar qualquer refatoração deste mapa.
