# open_notas_br

[![CI](https://github.com/LMPrado-DZ23/open_notas_br/actions/workflows/ci.yml/badge.svg)](https://github.com/LMPrado-DZ23/open_notas_br/actions/workflows/ci.yml)
[![Licença: MIT](https://img.shields.io/badge/licen%C3%A7a-MIT-blue.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![API REST](https://img.shields.io/badge/API-REST-brightgreen.svg)](openapi.json)
[![Cobertura 100%25](https://img.shields.io/badge/cobertura-100%25%20linha%20e%20ramo-brightgreen.svg)](https://github.com/LMPrado-DZ23/open_notas_br/commit/6f4b236)
[![Versão](https://img.shields.io/github/v/release/LMPrado-DZ23/open_notas_br?label=vers%C3%A3o&color=blue)](CHANGELOG.md)
[![PyPI](https://img.shields.io/pypi/v/notasbr?label=PyPI)](https://pypi.org/project/notasbr/)

**Motor e microserviço open source de documentos fiscais brasileiros** — NFS-e
(padrão nacional), NF-e, CT-e, MDF-e e NFCom (modelo 62, `/v1/nfcom` e `/v2/nfcom/documentos`). Emissão multi-tenant por API REST, auditoria de
XML, geração local de DANFSe/DANFE/DACTE/DAMDFE/DANFE-COM e etiquetas de volume, apuração com
guias plugáveis, fila de trabalho e webhook assinado.

> **BP-e (modelo 63)** por `/v1/bpe` e `/v2/bpe/documentos`: geração, XSD do PL NT 2026.005 RTC SN 1.01, assinatura,
> recepção síncrona, consulta, status, eventos (110111, 110115, 110116, 110117, 110300, 110301, 112140), contingência
> off-line e DABPE (ADR 0043). As variantes têm rota própria: **BP-e TM** (transporte metropolitano) em `/v1/bpe-tm` e
> `/v2/bpe-tm/documentos`, e **BP-e TA** (transporte aéreo) em `/v1/bpe-ta` e `/v2/bpe-ta/documentos`, com a mesma
> chave e numeração do BP-e normal e serviço de recepção próprio (`BPeRecepcaoTM`, só MG e SVRS; `BPeRecepcaoTA`, só
> SVRS). O TM não tem documento auxiliar; o TA não tem XSD de processado (a prova é o `protBPe`). Os eventos 110130 e
> 110131 (NT 2026.006), o 112130 (ajuste do TA) e o que o ADR 0043 §4 lista como pendente ainda não; nada foi transmitido
> a autorizador real. A emissão `/v1/<rota>/emitir` do BP-e, do TM e do TA exige `Idempotency-Key` (8 a 120
> caracteres, como a NF-e): a mesma chave com o mesmo corpo devolve o mesmo bilhete (`ja_existia`), com outro corpo é
> `IDEMPOTENCIA_CONFLITO`, e depois de uma queda manda consultar a chave antes de repetir.

> **NFC-e é gerada localmente** por `POST /v1/nfce/gerar` (`mod="65"`), com QR Code v3 e assinatura XML.
> A rota devolve `transmitido=false`: não autoriza nem transmite a nota. A rota NF-e continua recusando
> `modelo: "65"` com `422 NFCE_NAO_SUPORTADA` para preservar contratos separados.
> O estado completo, documento por documento, está em [`docs/ESTADO.md`](docs/ESTADO.md).

> **DC-e (Declaração de Conteúdo eletrônica, modelo 99)** em `/v1/dce` e `/v2/dce/documentos`, com DACE. Serve só para
> o transporte de bens por quem **não é contribuinte do ICMS**, quando o documento fiscal não é exigido (Ajuste SINIEF
> 05/2021): não é documento de venda e não substitui NF-e/NFC-e. O pedido declara o enquadramento do remetente
> (`emit.condicao`), e o motor recusa o que a regra C02-30 proíbe. Emitem marketplace, transportadora e o próprio
> remetente com CNPJ (emissão própria). `POST /v1/dce/emitir` exige `Idempotency-Key`. Provado só com transporte
> falso: nenhuma DC-e foi transmitida nem homologada, e a produção é desligada por tenant; decisões e fontes no [ADR 0030](docs/adr/0030-dce-pacote-xsd-emissor-e-responsabilidade.md).

> Feito para plugar em qualquer ERP, CRM, e-commerce ou plataforma de serviços.
> Integração nativa com **[DZ23](https://dz23.com.br)** e **[Brizu](https://brizu.com.br)**;
> qualquer sistema terceiro usa a mesma API com `X-API-Key`.

**Palavras-chave:** NFS-e, NF-e, NFC-e, CT-e, MDF-e, nota fiscal eletrônica, SEFIN,
SEFAZ, DANFSe, DANFE, DACTE, DAMDFE, Reforma Tributária, IBS, CBS, certificado
digital A1, assinatura XMLDSig, Melhor Envio, etiqueta de envio, Python, FastAPI,
multi-tenant, open source, Brasil.

> ### Estado do projeto
>
> As medidas não são copiadas para cá, porque envelhecem a cada commit. [`docs/ESTADO.md`](docs/ESTADO.md) mede o
> que o repositório tem (testes, rotas, tabelas, migrations) e resume a matriz por documento; é regenerado com
> `python -m scripts.gerar_estado`. O estado **por capacidade**, em três dimensões (implementação, validação,
> dependência), é [`docs/MATRIZ-CAPACIDADES.md`](docs/MATRIZ-CAPACIDADES.md), e a rastreabilidade requisito →
> fonte → teste é [`docs/RASTREABILIDADE.md`](docs/RASTREABILIDADE.md). Para conferir na sua máquina: o gate é
> `python -m scripts.check_ci` e a demonstração ponta a ponta, sem rede, é `python -m scripts.demo_e2e`.

> ### ✅ Emissão real validada contra a SEFIN
>
> Uma NFS-e foi **autorizada pela Produção Restrita** com este código, assinada com
> certificado ICP-Brasil A1 real, e depois **cancelada** — ciclo completo:
> emitir → consultar → DANFSe → cancelar. Ver
> [`docs/REFERENCIAS.md` §15](docs/REFERENCIAS.md), que lista as nove rejeições
> reais que levaram até lá e o que cada uma ensinou.


## Autopreenchimento no checkout

Duas consultas públicas, gratuitas e com cache, para o formulário se preencher
sozinho antes de emitir:

```bash
# CEP -> endereço completo, com o código IBGE que a nota exige
curl "$API/v1/cep/01001-000" -H "X-API-Key: $CHAVE"
# {"cep":"01001000","logradouro":"Praça da Sé","bairro":"Sé",
#  "municipio":"São Paulo","uf":"SP","codigo_ibge":"3550308","fonte":"viacep"}

# CNPJ -> razão social, município e IBGE
curl "$API/v1/cnpj/11222333000181" -H "X-API-Key: $CHAVE"  # troque pelo CNPJ a consultar
# {"razao_social":"...","municipio":"AGUAS LINDAS DE GOIAS","codigo_municipio_ibge":"5200258"}
```

| Recurso | Comportamento |
|---|---|
| Fonte do CEP | ViaCEP (primária) → BrasilAPI (reserva) |
| Cache | acerto 30 dias; "não encontrado" 5 min |
| Serviço público fora do ar | 503 pedindo preenchimento manual — o checkout não quebra |
| CEP inexistente | 404 (distinto de 503: fonte fora do ar não é CEP inválido) |

O `codigo_ibge` do CEP é o elo com a emissão: é o `municipio_ibge` que a DPS
precisa. Sem ele o fluxo obrigaria a digitar o código IBGE à mão.

## Frete automático pelo carrinho

`app/frete/` traz OAuth2 do Melhor Envio e cotação por CEP com lista de produtos
(peso, dimensões, valor segurado). O modelo comercial é **frete cotado e pago pelo
cliente final**: cotar é somente leitura; comprar a etiqueta usa o saldo do lojista.

### O frete é cobrado à parte, não compõe a NFS-e

Decisão de modelagem, igual ao padrão de e-commerce:

- **O frete é uma cobrança do pedido**, não do serviço. O cliente paga produto +
  frete no checkout; o lojista compra a etiqueta com o saldo do Melhor Envio.
- **A NFS-e continua sendo só o serviço.** Embutir frete no valor do serviço
  tributaria a entrega como serviço — e a base do ISS ficaria maior do que o
  serviço prestado.
- Em NF-e (mercadoria), o frete aparece no grupo `transp`/`modFrete`, nunca como
  item da nota. São coisas diferentes e o código as mantém separadas.

Por isso `POST /v1/fretes/cotacao` é **somente leitura**: cota e devolve preço e
prazo. Não existe compra automática — comprar gasta dinheiro da loja e só faz
sentido depois do pagamento.

### Rotas

| Rota | O que faz |
|---|---|
| `GET /v1/fretes/oauth/iniciar` | devolve a URL de autorização do Melhor Envio |
| `GET /v1/fretes/oauth/callback` | troca o `code` e guarda o token **cifrado** |
| `GET /v1/fretes/status` | autorizado? expira quando? |
| `POST /v1/fretes/cotacao` | cota o carrinho pelo CEP do cliente |
| `DELETE /v1/fretes/credencial` | revoga os tokens do tenant |

O `state` do OAuth é **assinado** (HMAC com a chave-mestra) e carrega o tenant:
um `state` forjado, de outra loja ou com mais de 15 minutos é recusado. O token é
selado com AES-256-GCM e `aad` do tenant — o blob de uma loja não abre em outra.

> **[A VALIDAR]** As rotas existem e estão testadas com transporte simulado, mas a
> chamada **real** ao Melhor Envio depende de o lojista autorizar o aplicativo.
> Até lá, `POST /fretes/cotacao` responde 409 explicando o próximo passo.


## Instalar

```bash
pip install notasbr            # biblioteca de XML + serviço (app/)
```

O pacote publica **código**, não um serviço rodando: para subir a API, worker e banco, use o Compose
abaixo. Ele existe para quem quer a biblioteca de auditoria/geração de XML em outro projeto, ou quer
fixar uma versão em vez de instalar do repositório.

> **`pip install notasbr` não emite em produção.** Emissão real depende de certificado A1 do emitente,
> de configuração fiscal e — no caso de NF-e/CT-e/MDF-e — de credenciamento na SEFAZ da UF. Veja
> [Production readiness](#production-readiness-o-que-pode-e-o-que-não-pode-ir-a-produção).

## Subir em um comando

```bash
cp .env.example .env      # opcional em dev; obrigatório em produção
docker compose up --build
```

Serviços: `api` (FastAPI), `worker` (ARQ), `postgres` 16, `redis` 7, mais o
serviço one-shot `migrate` que aplica as migrações antes da API e do worker
subirem.

```bash
curl http://localhost:8081/health
```

```json
{"status":"ok","versao":"0.3.0","ambiente":"development","uptime_segundos":7.531,
 "verificacoes":{"database":{"ok":true,"detalhe":null},"redis":{"ok":true,"detalhe":null}}}
```

Portas no host (configuráveis, escolhidas fora das padrão para não colidir com
outros projetos locais): API `8081`, PostgreSQL `55434`, Redis `56379`.

## Fluxo mínimo: tenant → credencial → configuração fiscal

```bash
# 1) cria o tenant e recebe a API key UMA única vez
curl -X POST http://localhost:8081/v1/tenants \
  -H "Content-Type: application/json" \
  -d '{"slug":"barbearia-centro","nome":"Barbearia Centro LTDA"}'

# 2) usa a chave para ver o próprio tenant
curl http://localhost:8081/v1/me -H "X-API-Key: nb_..."

# 3) configura o município de emissão
curl -X PUT http://localhost:8081/v1/me/config-fiscal \
  -H "Content-Type: application/json" -H "X-API-Key: nb_..." \
  -d '{"municipio_ibge":"3550308","uf":"SP","simples_nacional":true,"regime_tributario": 1,"aderente_emissor_nacional":true}'
```

A API key aparece **apenas** na resposta de criação/rotação: o servidor guarda só
o SHA-256. Perdeu a chave, rotaciona.

## Arquitetura

```
                       ┌──────────────────────────────────────────┐
   parceiro / ERP ───▶ │  API FastAPI  (app/api)                  │
   X-API-Key           │  ├── /health, /health/live, /version     │
                       │  └── /v1/*, /v2/*, /mcp                  │
                       └───────────────┬──────────────────────────┘
                                       │  tenant_id vem SÓ da credencial
                       ┌───────────────▼──────────────────────────┐
                       │  Domínio                                 │
                       │  um pacote por documento fiscal ·        │
                       │  contrato_v2 · contingencia · danfe ·    │
                       │  tenants · certificates · webhooks ...   │
                       └───────────────┬──────────────────────────┘
                                       │
        ┌──────────────────────────────┼──────────────────────────────┐
        ▼                              ▼                              ▼
  PostgreSQL 16                  Redis + ARQ                    Adapters
  (JSONB, multi-tenant)          (fila, cache, batimento)        SEFIN/ADN,
                                                                prefeitura, Serpro
                                                                ([A VALIDAR])
```

Decisões estruturais que sustentam o resto estão em
[docs/ARQUITETURA.md](docs/ARQUITETURA.md); as decisões com trade-off estão em
[docs/DECISOES.md](docs/DECISOES.md).

### Estrutura de diretórios

```
open_notas_br/
├── app/            # o serviço: API (/v1, /v2 e /mcp), um pacote por documento fiscal, banco e worker
├── src/notasbr/    # auditoria de XML, SDK Python e os XSD oficiais
├── clients/        # SDK TypeScript
├── alembic/        # migrations
├── data/           # tabelas e endereços lidos em execução
├── sources/        # fontes oficiais baixadas, com hash
├── scripts/        # geradores e gates
├── tests/          # suíte
└── docs/           # arquitetura, decisões, operação e o mapa do código
```

Onde está cada coisa (módulos, rotas, tabelas, testes e onde mexer por documento fiscal):
[docs/MAPA.md](docs/MAPA.md), gerado do código e conferido no CI.

`src/notasbr` é a biblioteca de **auditoria** de NF-e/NFC-e/CT-e herdada da
versão anterior do projeto. Ela continua sem dependências e é usada para conferir
o XML que o motor gerar ou receber. O serviço é o extra `app`.

## Stack e por quê

| Escolha | Por quê | Trade-off aceito |
|---|---|---|
| **Python 3.12 + FastAPI** | tipagem, OpenAPI nativo, asyncio | menos performático que Go em pico extremo; irrelevante para emissão fiscal |
| **PostgreSQL 16** | JSONB para payload fiscal, constraint real, transação confiável | exige serviço extra no compose |
| **SQLAlchemy 2.1 async + Alembic** | migração versionada e reversível | mais cerimônia que SQL puro |
| **ARQ** em vez de Celery | já é asyncio ponta a ponta; mesmo loop e mesma conexão Redis | ecossistema menor que Celery |
| **AES-256-GCM (`cryptography`)** | AEAD: confidencialidade + detecção de adulteração no mesmo passo | gestão de chave-mestra é responsabilidade do operador |
| **ReportLab** para os documentos auxiliares | PDF desenhado com medidas exatas, sem biblioteca nativa | cada quadro é posicionado em código |
| **Docker + compose** | ambiente reproduzível com um comando | requer Docker |

## Segurança

- **Nenhum segredo no repositório.** `.gitignore` bloqueia `.env`, `*.pfx`,
  `*.p12`, `*.pem`, `*.key`, `*.crt`. O `.env.example` traz só placeholders.
- **Chave-mestra obrigatória em produção.** Sem `MASTER_ENCRYPTION_KEY` e com
  `ENVIRONMENT=production`, a aplicação **não sobe**. Em desenvolvimento, gera
  chave efêmera em memória e avisa no log.
- **Certificado A1 nunca em claro.** Serializado com AES-256-GCM, com `aad`
  amarrado ao `tenant_id` — um envelope não pode ser movido de uma conta para
  outra. Descriptografia só em memória (Fase 2).
- **API key só como hash.** SHA-256 de 256 bits de entropia real, comparado em
  tempo constante.
- **Multi-tenant estrito.** `tenant_id` vem exclusivamente da credencial; nenhuma
  rota aceita `tenant_id` do corpo. Há teste dedicado a vazamento entre tenants.
- **XML com DTD é recusado** pela biblioteca de auditoria (defesa contra expansão
  de entidade).


## Integração com DZ23 e Brizu

Os dois parceiros têm rota dedicada, porque o payload de cada um é diferente. O
conector traduz; o serviço fiscal é o mesmo (mesmo certificado, mesma
idempotência, mesmo registro).

**Idempotência entre sistemas**: a `idempotency_key` é `dz23:<evento_id>` ou
`brizu:<evento_id>`. Reenvio do mesmo evento devolve **200** com a nota existente,
não cria segunda nota. O prefixo evita colisão entre parceiros que usem o mesmo
identificador.

### DZ23 — venda/fatura paga

```bash
curl -X POST http://127.0.0.1:8081/v1/integracoes/dz23/vendas \
  -H "X-API-Key: <chave do tenant>" \
  -H "Content-Type: application/json" \
  -d '{
    "evento_id": "venda-1234",
    "valor": 150.00,
    "descricao": "Corte + barba",
    "competencia": "2026-11",
    "data_competencia": "2026-11-28",
    "cliente": {"nome": "Ana Silva", "documento": "11144477735"},
    "pedido_id": "PED-77"
  }'
```

| Campo | Obrigatório | Uso |
|---|---|---|
| `evento_id` | sim | vira `idempotency_key` |
| `valor` | sim | aceita número ou `"R$ 1.234,56"` |
| `descricao` | sim | descrição do serviço na nota |
| `competencia` | não | `AAAA-MM`; padrão é o mês corrente |
| `data_competencia` | só se `competencia` não for o mês corrente | `AAAA-MM-DD`, a data da prestação do serviço: é a competência que vai na nota. Sem ela, mês anterior é `422` e nada é gravado: reenvie o mesmo `evento_id` com a data |
| `cliente` | não | `nome`, `documento`, `email` viram tomador |
| `pedido_id` | não | guardado como `referencia_externa` |

### Brizu — atendimento/agendamento pago

Mesmo contrato, com `servico` no lugar de `descricao` e `agendamento_id` no lugar
de `pedido_id` — é o vocabulário da plataforma.

```bash
curl -X POST http://127.0.0.1:8081/v1/integracoes/brizu/atendimentos \
  -H "X-API-Key: <chave do tenant>" \
  -H "Content-Type: application/json" \
  -d '{"evento_id": "ag-9876", "valor": 90.00, "servico": "Escova"}'
```

### Respostas

| Código | Significado |
|---|---|
| `201` | nota autorizada |
| `200` | evento já processado; devolve a nota existente |
| `422` | payload inválido **ou** tenant sem config fiscal/certificado |

A distinção importa: `422` com `{"codigo": "CERTIFICADO_AUSENTE"}` significa que o parceiro **não deve
retentar** — falta cadastro do lado do tenant. Configuração fiscal ausente mantém
`{"motivo": "tenant_sem_pre_requisito"}` por compatibilidade. Qualquer retentativa com o mesmo
`evento_id` é segura (e `409 IDEMPOTENCIA_EM_ANDAMENTO` pede retentar depois).

### Webhook de volta

Configurado em `POST /v1/me/webhook`. Assinatura
`X-Notasbr-Signature: t=<timestamp>,v1=<hmac>` sobre `"<timestamp>.<corpo>"`.
Verificação de referência em `scripts/receptor_webhook.py` e exemplo executável em
[`examples/webhook_verificacao.py`](examples/webhook_verificacao.py) (`--self-test` mostra quatro rejeições).
Validar o timestamp é obrigatório — janela de **300 s** —, senão um corpo capturado pode ser reenviado.
O mesmo contrato existe em TypeScript em [`clients/typescript/src/webhook.ts`](clients/typescript/src/webhook.ts).

Documento recebido pela distribuição DF-e (`POST /v2/recebidos/sincronizar`, NF-e, MDF-e e CT-e) gera **um** aviso
`recebido.novo` por documento novo — nunca por atualização da mesma chave, NSU repetido ou reprocessamento — com
corpo mínimo (`chave`, `modelo`, `direcao`, `ambiente`, `interessado`, `tipo`, `ocorrido_em`), sem XML nem
emitente: o resto se lê em `GET /v2/recebidos/{chave}`. No CT-e (`modelo=cte`, `CTeDistribuicaoDFe` do
Ambiente Nacional, NT CT-e 2015.002 v1.00a) o pedido leva `uf_autor` (sigla; o leiaute exige `cUFAutor`), e o
CT-e OS (modelo 67) que vier na mesma distribuição entra como `cte`, com DACTE OS em `/pdf`.

## Quando a API diz "não" (erros com código estável)

Toda recusa de cliente carrega `application/problem+json` com `codigo`, `detail`, `proxima_acao` e
`retryable`. O ERP compara **código**, nunca mensagem: `retryable: false` significa **não insista**.

| Código | HTTP | Quando |
|---|---|---|
| `ESCOPO_INSUFICIENTE` | 403 | chave sem `leitura`/`emissao` para o método |
| `CERTIFICADO_AUSENTE` | 422 | tenant sem A1 ativo |
| `CSC_AUSENTE` | 422 | NFC-e com QR Code v2 sem o CSC da UF e do ambiente no cofre |
| `RNTRC_AUSENTE` | 422 | CT-e, CT-e Simplificado ou MDF-e que exige o RNTRC do emitente, sem ele no pedido nem no cofre |
| `DOCUMENTO_DE_SIMULACAO` | 409 | consulta ao autorizador, ou troca por documento real, de documento emitido em simulação; nada foi enviado |
| `EVENTO_REVOGADO` | 422 | evento que uma nota técnica revogou (110170, informações da GTV); `detail` cita a nota e o que o substitui |
| `TAF_AUSENTE` | 422 | CT-e OS que exige o TAF ou o registro estadual, sem ele no pedido nem no cofre |
| `CERTIFICADO_VENCIDO` | 422 | A1 fora da validade |
| `CERTIFICADO_AMBIGUO` | 409 | mais de um A1 ativo no tenant; ative só um em `POST /v1/me/certificados/{id}/ativar` |
| `CERTIFICADO_CADEIA_INVALIDA` | 422 | A1 fora da cadeia ICP-Brasil, AC vencida, uso da chave inadequado, sem CNPJ no SAN ou chave de outro certificado (ADR 0040) |
| `CERTIFICADO_REVOGADO` | 422 | A1 ou AC da cadeia na LCR do emissor (ADR 0040) |
| `MUNICIPIO_NAO_ADERENTE` | 422 | município fora do padrão nacional |
| `MUNICIPIO_SEM_DRIVER` | 422 | contrato v2: o município emite por sistema próprio e o motor não tem driver para ele |
| `CREDENCIAL_MUNICIPAL_AUSENTE` | 422 | contrato v2: o município exige credencial de webservice e o tenant não tem uma ativa |
| `CORPO_GRANDE_DEMAIS` | 413 | corpo acima de 1 MiB (rotas de arquivo têm teto próprio) |
| `NFCE_NAO_SUPORTADA` | 422 | pedido de modelo 65 |
| `NFE_REFORMA_SEM_FONTE` | 422 | NF-e com `incluir_ibscbs` (falta PL oficial) |
| `PEDIDO_INVALIDO` | 422 | dado inválido no pedido de NF-e |
| `EMITENTE_CPF_NAO_SUPORTADO` | 422 | operação que a NT 2018.001 v1.10 não prevê para o emitente pessoa física: inutilização (6.1), EPEC (13.1) e SVC (2.4.4); `fonte` no corpo |
| `EMITENTE_CPF_NAO_CADASTRADO` | 422 | `emitente.cpf` numa série sem cadastro em `PUT /v1/me/produtores-rurais/{serie}` (920 a 969) ou cadastrada para outro CPF, UF ou IE; nada é numerado |
| `SERIE_DO_PRODUTOR_EM_USO` | 409 | `PUT` que troca CPF, UF ou IE, ou `DELETE`, em série do produtor rural que já teve número reservado ou documento; o vínculo fica e o novo emitente vai para outra série |
| `CERTIFICADO_CPF_DIVERGENTE` | 422 | o certificado ativo não é o e-CPF do emitente pessoa física (NT 2018.001 v1.10, F03A, rejeição 227) |
| `SIMULACAO_FISCAL_DESABILITADA` | 403 | retorno fiscal sintético desabilitado no ambiente |
| `TRANSMISSAO_NAO_DISPONIVEL` | 501 | pedido de transmissão (não há rota) |
| `REPRESENTACAO_BLOQUEADA` | 409 | procuração / certificado de terceiro (ADR 0005) |
| `CONTINGENCIA_NAO_SUPORTADA` | 501 | modalidade sem rota (CT-e/CT-e OS; FS/FS-DA da NF-e) — SVC, EPEC e off-line de NF-e, NFC-e e MDF-e estão em `/v1/nfe/emitir`, `/v1/nfce/emitir`, `/v1/transportes/mdfe/emitir` e `/v1/contingencia` |
| `EVENTO_SEQUENCIA_EM_USO` | 409 | evento de MDF-e ou carta de correção de CT-e OS: o autorizador acusou duplicidade numa sequência que este sistema não consegue provar que é do pedido; nada foi registrado por ele |
| `IDEMPOTENCIA_EM_ANDAMENTO` | 409 | mesma chave em processamento — `retryable: true` |
| `AUTORIZADOR_INACESSIVEL` | 504 | sem resposta do autorizador; repita a mesma chave só com `pode_ter_sido_processada: false`, senão consulte antes |
| `DOCUMENTO_NAO_ENCONTRADO` | 404 | chave de outro tenant ou inexistente |
| `CANCELAMENTO_NFCE_CONFLITO` | 409 | já existe cancelamento NFC-e para a chave com justificativa diferente |
| `COTA_EXCEDIDA` | 429 | cota de emissão do tenant excedida — `retryable: true`, respeitar `Retry-After` |
| `TRILHA_INDISPONIVEL` | 503 | não deu para registrar o uso do certificado; nada foi assinado nem enviado — `retryable: true` |
| `GERADOR_DE_PDF_OCUPADO` | 503 | as vagas de geração de PDF estão tomadas; o documento não mudou — `retryable: true`, respeitar `Retry-After` |
| `CALCULO_OCUPADO` | 503 | já há cálculos de tributos de muitos itens em andamento; nada foi gravado — `retryable: true`, respeitar `Retry-After` |
| `PRODUCAO_SERIA_PERDIDA` | 409 | troca de chave: a atual emite em produção e a nova não emitiria; nada foi trocado. Repita com `confirmar_perda_de_producao: true` |
| `SUSPENSO_PELA_PLATAFORMA` | 409 | a plataforma suspendeu este consumidor, e só ela o reativa; nada mudou |
| `CONSUMIDOR_NAO_ADOTAVEL` | 409 | há na lista consumidor de outro serviço, ou o padrão do motor (`recusados`); nenhum foi adotado |
| `CREDENCIAL_JA_EM_USO` | 409 | o pedido já foi atendido e a credencial dele não se repõe; nada mudou. Se ela se perdeu, repita com outra `Idempotency-Key` |
| `LIMITADOR_INDISPONIVEL` | 503 | não foi possível contar a cota; política *fail-closed* — `retryable: true` |
| `SIMPLES_NAO_SUPORTADO` | 422 | prévia do Simples sem regra implementada (teto, sublimite excedido na 6ª faixa, 6ª faixa e ISS acima do teto a partir de 2027, fator R, sublimite estadual, ST, monofásico); `motivo` e `fonte_faltante` no corpo. Até 2026 o ISS acima de 5% e a 6ª faixa com sublimite não excedido (`sublimite_excedido: false`) são calculados (Resolução CGSN 140/2018, art. 21, III) |
| `TRIBUTO_NAO_SUPORTADO` | 422 | `POST /v1/tributario/regime/calcular` com tributo que o regime recolhe no DAS: Simples Nacional com ICMS, IPI, PIS, COFINS ou ISS (use a prévia do DAS); MEI com tributo do valor fixo (LC 123/2006, art. 18-A, §3º), com ICMS-ST (Res. CGSN 140/2018, art. 103, V) ou FCP fora do DIFAL; `motivo` e `fonte_faltante` no corpo |
| `SIMPLES_DIVERGENCIA_DE_FONTES` | 422 | Simples na célula em que a lei e a resolução do CGSN divergem: Anexo I, 6ª faixa, de 2029 em diante (19,00% na LC 214/2025, Anexo XVIII; 18,90% na Resolução CGSN 196/2026). Vale na prévia, na apuração e na conferência do PGDAS-D; `fonte_faltante` nomeia as duas fontes; o cálculo volta quando ficarem iguais |
| `SIMPLES_SEM_TABELA_VIGENTE` | 422 | prévia do Simples para competência anterior a 2018-01 |
| `ALIQUOTA_REFERENCIA_AUSENTE` | 422 | `POST /v1/tax/simular` para ano sem alíquota publicada (hoje, só 2026 e 2027 têm) e sem `aliquota_cbs`/`aliquota_ibs` informadas; na apuração, o mesmo código marca cada fatura em `pendencias` quando o ano não tem alíquota oficial nem informada em `PUT /v1/me/aliquotas-ibscbs/{ano}` |
| `ALIQUOTA_ISS_AUSENTE` | 422 | apuração: o município do tenant não tem `aliquota_iss` configurada no ambiente da apuração (`PUT /v1/me/config-fiscal`); o ISS da fatura é indeterminado e o IBS/CBS, que tem o ISS na base, não é calculado — marca cada fatura em `pendencias`, deixa a apuração `pending` com `total_iss: null` e `total_tributos: null`. Alíquota configurada como zero não é ausência: calcula ISS zero e fecha |
| `CALCULO_TRIBUTARIO_INVALIDO` | 422 | apuração: o motor de IBS/CBS recusou a entrada de uma fatura (valor de serviço não positivo, alíquota fora de 0..1, só uma das duas alíquotas) ou o desconto supera o valor do serviço (base negativa: ISS indeterminado e `total_iss: null`); marca a fatura em `pendencias` e deixa a apuração `pending` |
| `ISS_NAO_APURADO` | 422 | apuração: a NFS-e emitida com os tributos do pedido não traz o `vISSQN` apurado pela SEFIN e é tributável; o ISS da fatura fica indeterminado e ela vai para `pendencias` |
| `APURACAO_PENDENTE` | 409 | `POST /v1/apuracoes/{id}/guia` para apuração `pending` (fatura cujo tributo não foi calculado: `ALIQUOTA_REFERENCIA_AUSENTE`, `ALIQUOTA_ISS_AUSENTE` ou `CALCULO_TRIBUTARIO_INVALIDO`); nenhuma guia sai dela, para nenhum provedor — `pendencias` no corpo, `retryable: false` |
| `ALIQUOTA_REFERENCIA_OFICIAL_VIGENTE` | 409 | `PUT /v1/me/aliquotas-ibscbs/{ano}` para ano que tem alíquota de referência oficial (hoje, 2026): a tabela oficial vence e nada é gravado — `ano` no corpo, `retryable: false` |
| `ALIQUOTA_INFORMADA_NAO_ENCONTRADA` | 404 | `GET`/`DELETE /v1/me/aliquotas-ibscbs/{ano}` sem alíquota informada pelo tenant para o ano — `ano` no corpo |
| `AMBIENTE_PRODUCAO_NAO_HABILITADO` | 403 | contrato v2 (`/v2`): o tenant não tem produção habilitada para este modelo |
| `AUTORIZADOR_TIMEOUT` | 504 | contrato v2 (`/v2`): o pedido saiu e o autorizador não respondeu: o documento pode ter sido processado |
| `LOTE_DFE_INCONSISTENTE` | 422 | distribuição DF-e: o lote devolvido não confere com o pedido (NSU fora do intervalo ou da ordem, `docZip` da NF-e sem NSU, ou mais NSUs faltando do que um lote comporta, NT 2014.002 §3.5); nada do lote é gravado — `retryable: false`; não repetir em seguida (arrisca o 656), esperar uma hora. No CT-e e no MDF-e, `docZip` sem NSU falha no XSD e sai `504 AUTORIZADOR_INACESSIVEL`, com `Retry-After` de uma hora |
| `DISTRIBUICAO_JA_CONFIGURADA` | 409 | `POST /v2/recebidos/configurar`: o NSU inicial só pode ser informado ou corrigido antes do primeiro documento da fila; depois, siga com `POST /v2/recebidos/sincronizar` e busque NSU anterior um a um, com `nsu` |
| `DISTRIBUICAO_EM_ESPERA` | 429 | distribuição DF-e do MDF-e, da NF-e e do CT-e (`POST /v2/recebidos/sincronizar`): o autorizador mandou esperar (uma hora sem documentos novos, NT MDF-e 2015.002 §3.5, NT 2014.002 §3.5 e NT CT-e 2015.002 §2.5; consumo indevido 678 no MDF-e e 656 na NF-e e no CT-e) e a espera está gravada no banco; recusado sem chamar o autorizador — `retryable: true`, repetir depois de `proxima_consulta_em` (no corpo) |
| `RECEBIDO_SEM_XML_COMPLETO` | 409 | `GET /v2/recebidos/{chave}/xml` e `/pdf` quando só o resumo (`resNFe`) chegou: manifeste ciência e sincronize de novo; nunca sai PDF em branco |
| `DOCUMENTO_RECEBIDO_NAO_ENCONTRADO` | 404 | desacordo do tomador (`POST /v1/transportes/cte/{chave}/desacordo`, CT-e OS) e confirmação do serviço do contratante (`POST /v1/transportes/mdfe/{chave}/confirmacao-servico`): a chave não consta entre os documentos recebidos (distribuição DF-e) do tenant; sincronize e confira a chave |
| `MANIFESTACAO_RECUSADA` | 422 | `POST /v2/recebidos/{chave}/manifestacao`: o Ambiente Nacional recusou a manifestação — `cstat` e `motivo` dele no corpo, `retryable: false` |
| `AUTORIZADOR_RECUSOU` | 502 | `POST /v2/recebidos/sincronizar`: o autorizador respondeu e recusou o pedido (SOAP Fault); nada é gravado nem o NSU anda — `motivo` no corpo, `retryable: false`, não repita o mesmo pedido; também nos eventos do CT-e OS (`/v1/transportes/cte-os/{chave}/cancelar` e `/carta-correcao`), onde a tentativa fica gravada sem aceite; e no MDF-e: emissão (`/v1/transportes/mdfe/emitir`, nada gravado), eventos (`/v1/transportes/mdfe/{chave}/cancelar`, `/encerrar`, `/condutores` e `/dfe`, a tentativa fica gravada sem aceite), não encerrados e distribuição DF-e (`/v1/transportes/mdfe/nao-encerrados` e `/mdfe/distribuicao/consultar`, nada gravado nem o NSU anda). Falha de transporte continua 504 `AUTORIZADOR_INACESSIVEL`, como o SOAP Fault em `POST /v2/recebidos/{chave}/manifestacao` (não prova que ela ficou de fora: repita a mesma) |
| `AUTORIZACAO_DE_OUTRO_XML` | 409 | `POST /v2/{nfe,nfce}/documentos/{referencia}/reconsultar`: o autorizador tem a chave autorizada para um XML que nenhuma tentativa da cadeia de substituição assinou; nada é gravado como autorizado, a causa e o protocolo vão para `rejeicao`, a venda não aceita outra nota e a reconsulta para de perguntar |
| `CAPACIDADE_INDISPONIVEL` | 409 | contrato v2 (`/v2`): o modelo tem esta capacidade na fonte oficial, mas o serviço ainda não a faz |
| `CERTIFICADO_CNPJ_BASE_DIVERGENTE` | 422 | contrato v2 (`/v2`): as 8 primeiras posições do CNPJ do certificado diferem das do emitente (MOC 7.0, Anexo I, regra 213); também nas consultas do MDF-e (não encerrados e distribuição DF-e) com `cnpj` de outra base, e nos eventos do CT-e OS (`/v1/transportes/cte-os/{chave}/*`) com certificado ativo de outra base (MOC CT-e 4.00 §6.2 e §6.4) |
| `CNPJ_ALFANUMERICO_NAO_ACEITO` | 422 | o leiaute oficial vigente da operação ainda só aceita CNPJ e chave numéricos: distribuição DF-e do CT-e e do MDF-e (distDFeInt v1.00), manifestação do destinatário da NF-e (PL_EventoManDest_v1.01), EPEC (Evento EPEC v1.01) e emissão de MDF-e de emitente alfanumérico (`infMDFe/@Id` ainda `MDFe[0-9]{44}` no PL_MDFe_300b_NT012025_1.05); também CT-e e CT-e OS com data de emissão anterior à implantação no ambiente (NT 2025.001: homologação 06/04/2026, produção 06/07/2026; na NF-e/NFC-e a mesma recusa sai como `PEDIDO_INVALIDO`); o `detail` diz o leiaute. O CNPJ alfanumérico não está errado (NT Conjunta DF-e 2025.001) |
| `DOCUMENTO_SEM_XML_AUTORIZADO` | 409 | contrato v2 (`/v2`): o documento não tem XML com prova da autoridade |
| `NFSE_ROTA_INDEFINIDA` | 422 | NFS-e municipal (ABRASF 2.04): a rota nacional/municipal não pôde ser decidida para o município |
| `NFSE_MUNICIPIO_SEM_REGISTRO` | 422 | NFS-e de rota municipal (não aderente ao Emissor Nacional) e o município não está em `municipios_nfse`; nada foi enviado — `pendencia` no corpo |
| `NFSE_PROVEDOR_MUNICIPAL_SEM_DRIVER` | 422 | município registrado com provedor sem driver (só o ABRASF 2.04 genérico existe) |
| `NFSE_REGISTRO_MUNICIPAL_INCOMPLETO` | 422 | registro do município sem URL de webservice utilizável para o ambiente |
| `NFSE_REGISTRO_MUNICIPAL_INCOMPATIVEL` | 422 | versão, encoding ou namespace do registro diferente do ABRASF 2.04 |
| `NFSE_MUNICIPIO_NAO_HOMOLOGADO` | 422 | produção pedida para município ainda não homologado no registro |
| `NFSE_CREDENCIAL_MUNICIPAL_AUSENTE` | 422 | município exige credencial de webservice e o tenant não tem uma ativa |
| `NFSE_CREDENCIAL_MUNICIPAL_SEM_MECANISMO` | 422 | município exige credencial de webservice e o padrão 2.04 não define como enviá-la; nada foi enviado |
| `NFSE_CINDOP_INVALIDO` | 422 | NFS-e nacional com `c_ind_op` da configuração fora do catálogo do indicador de operação (Anexo VII, extraído da calculadora oficial) ou fora de vigência na data da DPS; `situacao` (`inexistente` \| `fora_de_vigencia`), `c_ind_op` e `data_referencia` no corpo; nada foi assinado nem enviado e o número da DPS não foi consumido |
| `ENTREGA_NAO_ENCONTRADA` | 404 | contrato v2 (`/v2`): não há entrega de webhook com este identificador para este tenant |
| `VENDA_NAO_ENCONTRADA` | 404 | venda → documento (`/v2/vendas`): não há venda com esta referência para este tenant; registre-a em `POST /v2/vendas` |
| `CSRT_LIMITE_DA_UF` | 409 | responsável técnico: a UF já tem 5 CSRT gravados (NT 2018.005 §2.2); apague um revogado antes de gravar o sexto |
| `LOGO_FORMATO_NAO_ACEITO` | 422 | logotipo do emitente: o arquivo não é PNG nem JPEG; a logo anterior continua valendo |
| `LOGO_GRANDE_DEMAIS` | 422 | logotipo do emitente: arquivo acima de 1 MiB; a logo anterior continua valendo |
| `LOGO_PIXELS_DEMAIS` | 422 | logotipo do emitente: imagem acima de 4.000.000 de pixels; a logo anterior continua valendo |
| `LOGO_ILEGIVEL` | 422 | logotipo do emitente: base64 inválido, imagem incompleta ou JPEG com mais de 32 varreduras; a logo anterior continua valendo |
| `LOGO_OCUPADO` | 503 | logotipos demais sendo processados (no processo, ou da empresa); nada mudou — `retryable: true`, respeitar `Retry-After` |
| `EVENTO_FORA_DO_PRAZO` | 409 | contrato v2 (`/v2`): o prazo da fonte oficial para este evento venceu |
| `EVENTO_INEXISTENTE_NO_MODELO` | 422 | contrato v2 (`/v2`): a fonte oficial não define este evento para o modelo |
| `EVENTO_NAO_ENCONTRADO` | 404 | contrato v2 (`/v2`): não há pedido de evento com esta idempotência na referência deste tenant |
| `EVENTO_NAO_PERMITIDO_NO_ESTADO` | 409 | contrato v2 (`/v2`): o estado atual do documento não admite este evento; também em `/v1/transportes/mdfe/{chave}/*`: MDF-e encerrado não recebe cancelamento nem inclusão (MOC MDF-e 3.00b, rejeição 609), recusado sem chamar o autorizador; e em `/v1/transportes/cte-os/{chave}/*`: CT-e OS sem autorização, cancelado (rejeição 218) ou, no cancelamento, com carta de correção registrada (MOC CT-e 4.00 §6.2.1 O14, rejeição 523), também sem chamar o autorizador |
| `IDEMPOTENCIA_CABECALHO_DIVERGENTE` | 422 | contrato v2 (`/v2`): o cabeçalho Idempotency-Key precisa ser igual à `referencia` do corpo |
| `IDEMPOTENCIA_CONFLITO` | 409 | contrato v2 (`/v2`): a mesma referência já existe com corpo diferente; nada foi alterado |
| `NUMERO_EM_USO` | 409 | contrato v2 (`/v2`): o número explícito (regularização/migração) já tem documento na série ou está numa faixa inutilizada |
| `MODELO_SEM_MOTOR` | 501 | contrato v2 (`/v2`): este modelo ainda não é emitido pelo contrato v2 |
| `LEIAUTE_INDISPONIVEL_NA_DATA` | 422 | NF-e e NFC-e: não há leiaute instalado para o dia da transmissão no ambiente (o `dhEmi` não conta); nada é numerado nem enviado, e `detalhes` traz `vigente_desde` e a fonte |
| `REGRA_LEIAUTE` | 422 | contrato v2 (`/v2`): o pedido viola uma regra do leiaute que dá para conferir sem a autoridade; também nas rotas v1 de NF-e/NFC-e, CT-e, CT-e OS e MDF-e (geração e emissão) quando o XSD do documento ou do modal recusa o XML montado (nos eventos do CT-e OS, o XSD do evento), ou quando uma regra do MOC do MDF-e conferível localmente é violada (modal rodoviário, tipo de emitente × CT-e/NF-e, tipo de transportador, seguro, produto predominante, contratante e CIOT — MOC 3.00b Anexo I e NT 2024.001, 2025.001 e 2026.001) — `detalhes[].regra` diz qual; nada é gravado nem transmitido e o número reservado não é consumido |
| `TENTATIVA_ANTERIOR_NAO_FINAL` | 409 | contrato v2 (`/v2`): `substitui_referencia` só vale para documento rejeitado ou com erro de envio |
| `TOTAL_DIVERGENTE` | 422 | contrato v2 (`/v2`): um total do pedido não é a soma exata dos itens |
| `TRIBUTO_INCONSISTENTE` | 422 | contrato v2 (`/v2`): um valor de tributo não é base x alíquota arredondado pela ABNT NBR 5891 (empate para o par) |
| `INTEGRA_CONTADOR_CREDENCIAL_AUSENTE` | 422 | Integra Contador (`/v1/integra-contador`): o tenant não tem a credencial do contrato do Integra Contador configurada; nada foi enviado |
| `INTEGRA_CONTADOR_CREDENCIAL_INVALIDA` | 502 | Integra Contador (`/v1/integra-contador`): o Serpro recusou a autenticação do contratante; nada foi enviado ao serviço |
| `INTEGRA_CONTADOR_CREDENCIAL_ILEGIVEL` | 422 | Integra Contador (`/v1/integra-contador`): a credencial selada deste tenant não abre com a chave-mestra atual (chave trocada, banco restaurado de outro ambiente ou registro adulterado); nada foi enviado |
| `INTEGRA_CONTADOR_ENTRADA_INVALIDA` | 422 | Integra Contador (`/v1/integra-contador`): o gateway recusou o pedido (400 ou 404); nada mudou na Receita |
| `INTEGRA_CONTADOR_ACESSO_NEGADO` | 502 | Integra Contador (`/v1/integra-contador`): o gerenciador do Integra Contador negou o acesso (403); a requisição é cobrada |
| `INTEGRA_CONTADOR_PROCURACAO_AUSENTE` | 502 | Integra Contador (`/v1/integra-contador`): o autor do pedido não tem procuração do contribuinte no e-CAC para o serviço, ou falta o termo de autorização do procurador (403, cobrado) |
| `INTEGRA_CONTADOR_RECUSA_SERPRO` | 422 | Integra Contador (`/v1/integra-contador`): o serviço recusou o pedido com mensagem de negócio; nada foi gravado na Receita |
| `INTEGRA_CONTADOR_INACESSIVEL` | 503 | Integra Contador (`/v1/integra-contador`): o Integra Contador não respondeu ou respondeu erro transitório; nada mudou na Receita |
| `INTEGRA_CONTADOR_RESULTADO_INDETERMINADO` | 504 | Integra Contador (`/v1/integra-contador`): a declaração ou a guia foi enviada e a resposta se perdeu (504, 5xx, 429 ou queda): a Receita pode ter concluído |
| `INTEGRA_CONTADOR_TRANSMISSAO_DESLIGADA` | 403 | Integra Contador (`/v1/integra-contador`): a transmissão de declaração e a emissão de guia ou documento em produção estão desligadas nesta instalação (padrão) |
| `INTEGRA_CONTADOR_CONFIRMACAO_AUSENTE` | 422 | Integra Contador (`/v1/integra-contador`): declarar é ato oficial perante a Receita e exige confirmação explícita; nada foi enviado |
| `INTEGRA_CONTADOR_CIENCIA_NAO_CONFIRMADA` | 422 | Integra Contador (`/v1/integra-contador`): abrir uma mensagem da Caixa Postal registra a ciência da intimação na Receita (art. 23, § 2º, III, do Decreto 70.235/1972) e abre prazo para o contribuinte; nada foi enviado |
| `INTEGRA_CONTADOR_SERVICO_SEM_CATALOGO` | 422 | Integra Contador (`/v1/integra-contador`): o serviço tem página de especificação, mas o Catálogo de Serviços oficial baixado não o lista: tipo de caminho e procuração não são confirmados e o motor não os deduz; nada foi enviado |
| `INTEGRA_CONTADOR_OPERACAO_EM_ABERTO` | 409 | Integra Contador (`/v1/integra-contador`): há operação do mesmo contribuinte e período ainda sem desfecho; nada foi enviado |
| `INTEGRA_CONTADOR_OPERACAO_NAO_ENCONTRADA` | 404 | Integra Contador (`/v1/integra-contador`): não há operação com este identificador para este tenant |
| `INTEGRA_CONTADOR_TIPO_DECLARACAO_DIVERGENTE` | 409 | Integra Contador (`/v1/integra-contador`): o tipo pedido (original ou retificadora) não confere com o que a Receita já tem para o período; nada foi enviado |
| `INTEGRA_CONTADOR_CONTRATANTE_DIVERGENTE` | 422 | Integra Contador (`/v1/integra-contador`): o certificado A1 ativo não é do CNPJ do contratante cadastrado; o Serpro recusaria (ICGERENCIADOR-016) e cobraria |
| `INTEGRA_CONTADOR_CONFERENCIA_NAO_SUPORTADA` | 422 | Integra Contador (`/v1/integra-contador`): a prévia do Simples não cobre esta declaração com fonte oficial; nada foi enviado |
| `INTEGRA_CONTADOR_LIMITE_NAO_CONFIGURADO` | 403 | Integra Contador (`/v1/integra-contador`): em produção cada requisição é cobrada pelo Serpro e o dono ainda não definiu teto e orçamento (D37); nada foi enviado |
| `INTEGRA_CONTADOR_LIMITE_EXCEDIDO` | 429 | Integra Contador (`/v1/integra-contador`): o pedido passaria do teto de requisições ou do orçamento da janela definidos pelo dono; nada foi enviado |
| `INTEGRA_CONTADOR_PROCURADOR_SEM_TERMO` | 422 | Integra Contador (`/v1/integra-contador`): o pedido é em nome de um procurador que não tem termo de autorização válido neste tenant; o Serpro recusaria com 403 cobrado, então nada foi enviado |
| `INTEGRA_CONTADOR_TERMO_INVALIDO` | 422 | Integra Contador (`/v1/integra-contador`): o termo precisa ser o XML assinado em base64, com raiz termoDeAutorizacao (Autentica Procurador, mensagens 019 e 020); nada foi enviado |
| `EXPORTACAO_NAO_ENCONTRADA` | 404 | exportação em lote (`/v1/exportacoes`): não há exportação com este identificador para esta credencial |
| `REVOGACAO_SIMULTANEA` | 409 | chaves da empresa: a plataforma revogou o acesso enquanto o pedido de chave esperava; nada foi criado nem trocado |
| `CHAVES_LIMITE` | 409 | chaves da empresa: já há o máximo de chaves em vigor (`CHAVES_ATIVAS_POR_EMPRESA`); nada foi criado nem trocado |
| `EXPORTACAO_LIMITE` | 429 | exportação em lote: o tenant já tem o máximo de exportações em andamento; nada foi criado |
| `EXPORTACAO_NAO_CONCLUIDA` | 409 | exportação em lote: o ZIP não está pronto (pendente, em processamento, falhou ou foi cancelada) |
| `EXPORTACAO_EXPIRADA` | 410 | exportação em lote: o ZIP passou do prazo e foi apagado; o XML fiscal continua guardado |
| `EXPORTACAO_FORA_DA_DELEGACAO` | 403 | exportação em lote: o pedido inclui documento, direção ou período que o tenant não concedeu a este acesso |
| `IMPORTACAO_NAO_ENCONTRADA` | 404 | importação em lote da NFS-e (`/v2/{modelo}/importacoes`): não há importação com este identificador, neste modelo, para esta credencial |
| `IMPORTACAO_ARQUIVO_INVALIDO` | 422 | importação em lote: extensão, codificação, separador, cabeçalho, coluna ou quantidade de linhas fora do contrato; nada foi gravado |
| `IMPORTACAO_LIMITE` | 429 | importação em lote: o tenant já tem o máximo de prévias e importações abertas |
| `IMPORTACAO_FILA_CHEIA` | 429 | importação em lote: envios de arquivo demais ao mesmo tempo, no processo ou desta empresa; o arquivo não foi lido. Repita depois de `Retry-After` |
| `IMPORTACAO_ENVIO_LENTO` | 408 | importação em lote: o arquivo não chegou inteiro em 30 s; ele não foi lido e nada foi criado. Envie de novo por uma conexão mais rápida ou divida o arquivo |
| `IMPORTACAO_ENVIO_ILEGIVEL` | 400 | importação em lote: o corpo não é um `multipart/form-data` legível (`boundary` ausente, `charset` não aceito); nada foi criado. Corrija o `Content-Type` |
| `IMPORTACAO_EXPIRADA` | 410 | importação em lote: a prévia venceu sem confirmação ou foi descartada, ou o conteúdo das linhas passou do prazo de guarda |
| `IMPORTACAO_JA_CONFIRMADA` | 409 | importação em lote: a prévia já foi confirmada; a confirmação vale uma vez só |
| `IMPORTACAO_HASH_DIVERGENTE` | 409 | importação em lote: o `hash_previa` citado não é o da prévia; na linha, o pedido mudou desde a prévia |
| `IMPORTACAO_SEM_LINHA_VALIDA` | 422 | importação em lote: a prévia não tem linha válida para emitir |
| `IMPORTACAO_LINHA_NAO_EMITIDA` | 409 | situação da linha, não resposta HTTP: ela não foi emitida depois da confirmação (acesso perdido, falha repetida, cancelamento ou fim do prazo de espera); veja `motivo` |

O catálogo vive em [`app/core/catalogo_erros.py`](app/core/catalogo_erros.py) e tem teste por código
(`tests/test_catalogo_erros.py`). Capacidade sem rota **não** ganhou endpoint só para devolver erro:
aparece como pendência em [`docs/MATRIZ-CAPACIDADES.md`](docs/MATRIZ-CAPACIDADES.md).

## Production readiness: o que pode e o que não pode ir a produção

> Estado atual, célula por célula (documento × capacidade, com o teste ou o motivo do bloqueio):
> **[`docs/ESTADO.md`](docs/ESTADO.md)** — artefato gerado e verificado no gate.

Esta seção existe para não haver dúvida sobre o que está pronto.

### Limites do que está provado

- **Cobertura é de linha e de ramo**, ambas em 100% medidas no CI. O que ela não mede é a força da
  asserção — um teste que executa o caminho e afirma pouco continua contando.
- **Ambientes exercitados, sem ambiguidade:**

  | Nível | O que significa | Estado |
  |---|---|---|
  | L1 emissão local / mock | `NFSE_ADAPTER=mock`, sem rede | ✅ exercitado na suíte |
  | L2 validação XML/XSD | geração + assinatura conferidas contra o XSD oficial | ✅ exercitado na suíte |
  | L3 chamada real em **Produção Restrita** (`tpAmb=2`) | uma NFS-e **autorizada** pela SEFIN em 25/11/2026, chave em `docs/REFERENCIAS.md` §15 | ✅ ocorreu uma vez, com A1 do solicitante |
  | L4 emissão em **Produção** (`tpAmb=1`) | habilitação e credenciamento em produção | ❌ **nunca** |

- A nota de L3 tem **evidência verificada fora do repositório**: o `xml_autorizado` (9.567 bytes, com
  `<cStat>100</cStat>`) está no banco de desenvolvimento, reconferido em 2026-11-28. O XML **não é
  versionado** porque carrega CNPJ, endereço e série do certificado do emitente — publicar é decisão do
  dono. A chave e o ciclo estão em `docs/REFERENCIAS.md` §15; o comando de extração está em
  `docs/MATRIZ-COBERTURA.md`.
- **`escopos: []` nega tudo** e `null` (omitido) mantém a chave legada sem restrição, de propósito. O
  fail-open que existia na rota de rotação foi fechado em `app/api/v1/tenants.py` e tem teste HTTP dos
  dois casos (`tests/test_catalogo_erros.py`, `tests/test_correcoes_escopos.py`).

### Pronto e verificado

| Área | Evidência |
|---|---|
| `docker compose up` sobe API, worker, PostgreSQL e Redis | 4 containers `healthy`, `/health` 200 |
| Suíte de testes passando (contagem em [`docs/ESTADO.md`](docs/ESTADO.md)) | `pytest -q` |
| Cobertura de **linha e ramo em 100%**, medida no CI (Linux) | `pytest --cov=app --cov=src/notasbr --cov-report=term-missing`; `branch = true` e `fail_under = 100` no `pyproject.toml` |
| Fluxo fim-a-fim mockado | `python -m scripts.demo_e2e` |
| Cofre A1 AES-256-GCM, assinatura XMLDSig | testes de cifra/decifra e validação de assinatura |
| Webhook HMAC-SHA256 com retry/backoff | receptor real recebeu e validou a assinatura |
| Idempotência em emissão, lote e parceiros | reenvio devolve 200 com a nota existente |
| Configuração documentada sem divergir do código | teste compara `.env.example` com `Settings` |
| Gate de CI completo (lint, formatação, tipos, segredos, deps, contrato OpenAPI, XSD, DPS, **estado**) | `python -m scripts.check_ci` |
| Erro de cliente com **código estável** no corpo | `app/core/catalogo_erros.py`, `tests/test_catalogo_erros.py` |
| Consulta das tabelas oficiais (NCM, NBS, CEST, CFOP) com procedência | `GET /v1/tabelas/*`, `tests/test_rotas_tabelas.py` |
| NF-e de pedido até **XML assinado** (sem transmitir) | `POST /v1/nfe/gerar`, validado no XSD 4.00 em `tests/test_nfe_pedido.py` |
| Idempotência concorrente provada com dois contextos de banco | `tests/test_concorrencia_numeracao.py` |
| Cliente TypeScript só das rotas existentes | `clients/typescript/`, `tsc --noEmit` |

### Quais riscos você assume ao adotar hoje

Adotar hoje é razoável para **emitir em Produção Restrita** e para rodar em cenário controlado. Não é
razoável esperar que este software substitua, sem trabalho seu, um gateway fiscal pago. Riscos concretos:

| Risco | O que significa na prática |
|---|---|
| **Nenhuma emissão em Produção foi feita** | o caminho existe e assina, mas ninguém o exercitou contra a SEFAZ de produção. A primeira emissão real será a primeira — trate-a como operação assistida |
| **Credenciamento é seu, por emitente e por UF** | NF-e/CT-e/MDF-e exigem credenciamento na SEFAZ da UF; sem ele, transmissão é `BLOCKED` |
| **NFC-e não emite** | geração fixa `mod="55"`; falta CSC/`idToken`, QR Code e contingência definidos pela UF |
| **NFS-e municipal é `[A VALIDAR]`** | a rota ABRASF 2.04 está ligada à emissão, mas o cadastro de municípios está vazio (nenhum endpoint confirmado em fonte oficial) e nenhuma prefeitura foi exercitada: hoje o município não aderente recusa com `NFSE_MUNICIPIO_SEM_REGISTRO` ([detalhes](docs/NFSE-MUNICIPAL-ABRASF.md)) |
| **Sem pentest e sem carga concorrente** | isolamento e idempotência têm teste, mas foram verificados com um processo por vez |
| **Representação por procuração é `BLOCKED`** | o modelo não guarda CNPJ do emitente nem vínculo de procurador; não libere emissão por representação |

### Como contribuir para fechar essas lacunas

O que mais ajuda, em ordem de impacto — nenhum item exige certificado seu:

1. **Documentação de integração real** (`docs/integrations/`): quem já credenciou NF-e/CT-e/MDF-e na sua
   UF pode descrever o passo a passo que funcionou.
2. **Fixture de XSD de outra UF** e teste de layout: amplia cobertura sem tocar em regra fiscal.
3. **Amostra anonimizada** de XML rejeitado com o código de erro: vira caso de teste.
4. **Relato de operação** — o que quebrou no seu deploy, tempo de subida, dificuldade de configuração.
5. **Revisão de documentação** apontando frase que promete mais do que o código entrega.

Antes de abrir PR, veja [`CONTRIBUTING.md`](CONTRIBUTING.md); para o que já foi decidido como fora de
escopo, [`docs/ESCOPO-NEGATIVO.md`](docs/ESCOPO-NEGATIVO.md).

### Produção restrita (homologação) — exige A1 real

O que foi **executado de fato**, com A1 ICP-Brasil e certificado do solicitante (25/11/2026), está em
[`docs/REFERENCIAS.md` §15](docs/REFERENCIAS.md): NFS-e **autorizada** pela Produção Restrita, com
consulta, DANFSe e cancelamento aceito.

| Item | Estado medido |
|---|---|
| Emissão na SEFIN | ✅ **real, autorizada** em Produção Restrita (§15); mTLS e `GET /dps/{id}` confirmados (§11) |
| `cStat` do documento | ✅ persistido (`codigo_status = 100`) desde §78 — antes só existia dentro do XML. `protocolo` fica nulo **de propósito**: a NFS-e Nacional não emite número de protocolo |
| Cancelamento e eventos | ✅ evento aceito pela SEFIN na nota de 25/11 (§15) |
| DANFSe | ✅ PDF gerado (4.014 bytes) na nota autorizada; leiaute conferido contra NT 008 v1.02; cabeçalho v2.1 da NT 008 v1.03.01 |
| Produção fiscal | ❌ **nunca**. Produção Restrita é ambiente de teste; não é prova de produção |

> **Produção Restrita ≠ produção.** Uma nota autorizada em homologação prova o contrato e a assinatura,
> não a habilitação do emitente nem o credenciamento em produção. A emissão em produção segue bloqueada
> pelo preflight de rota (§77 da auditoria) e pela ausência de credenciamento.

### Representação de NF-e (pronta)

`POST /v1/representacoes?formato=...` recebe o XML **já autorizado** e devolve o
PDF, sem gravar nada. Formatos: `danfe`, `danfe_simplificado`, `etiquetas`
(NF-e), `cupom` (NFC-e), `dacte` (CT-e), `damdfe` (MDF-e) e `danfse` (NFS-e). Serve para quem emite a NF-e
no próprio ERP e usa o serviço só para o documento auxiliar e a logística.

As etiquetas de volume seguem as imagens de referência: `Volume i/n`,
`Peso (kg)`, `Nota fiscal`, `Coleta`, código de barras Code128
(`<prefixo><nota>V<volume>`, ex. `EMPRE0000123V1`), `DESTINATÁRIO` e `REMETENTE`.
`transp/vol/qVol` é quantidade de volumes: um grupo com `qVol=2` gera duas
etiquetas.

### Não pronto

| Item | Situação |
|---|---|
| Emissão de NF-e | **geração e assinatura por rota**: `POST /v1/nfe/gerar` devolve XML assinado que valida no XSD 4.00 versionado. **Transmissão não existe** — exige credenciamento do emitente na UF |
| NF-e com IBS/CBS | **`BLOCKED`** com código `NFE_REFORMA_SEM_FONTE`: o leiaute permite o grupo (`minOccurs=0`), mas falta o PL oficial de vigência com hash em `sources/` |
| Emissão de NFC-e | representação (cupom, QR local) pronta; **sem CSC e sem transmissão** |
| Emissão de CT-e / CT-e OS / MDF-e | **geração, assinatura e validação contra o XSD oficial** (`POST /v1/transportes/cte`, `/cte-os` e `/mdfe`, sem transmitir); **transmissão implementada** (`POST /v1/transportes/cte/emitir`, `/cte-os/emitir` e `/mdfe/emitir`), com consulta por chave (`GET /v1/transportes/consulta`) e eventos (CT-e e CT-e OS: cancelamento e carta de correção; MDF-e: cancelamento, encerramento, inclusão de condutor e de DF-e). Tudo provado só com transporte falso na suíte: **nenhum documento foi transmitido nem homologado** em autorizador real — falta credenciamento (D2) e autorização escrita do dono. Contingência do MDF-e (off-line, tpEmis 2) existe; a do CT-e e do CT-e OS ainda não |
| Emissão de NF3e (modelo 66) | **geração, assinatura, XSD 1.00 (NT 2026.004 v1.02), transmissão, consulta, cancelamento e DANF3E** por `POST /v1/nf3e/emitir`, `/v1/nf3e/{chave}` (`/xml`, `/pdf`, `/consultar`, `/cancelar`) e pelo contrato `/v2/nf3e/documentos` (inclusive `simulacao`); numeração por tenant + CNPJ + série + ambiente, e `Idempotency-Key` obrigatória no `/v1` (repetida devolve a NF3e gravada). Provado só com transporte falso: **nenhuma NF3e foi transmitida nem homologada**. Produção desligada por tenant; endpoints e QR Code só das UFs publicadas no Portal NF3e (MG, MT e RS emitem; MS e PR sem QR Code publicado). Contingência off-line (`tipo_emissao` 2, regularizada por `/v1/contingencia`) e eventos de vinculação de pagamento (110300/110301, NT 2026.001, pelo `/v2`) também. Fora: NF3e normal com ajuste (descontinuada), retenções, ICMS-ST e valor líquido |
| NFP-e | **fora de escopo** — não há padrão nacional publicado (ver `docs/DOCUMENTOS-FISCAIS.md`) |
| Etiquetas de volume por volume | **pronto** (`formato=etiquetas`) |
| MAN/DNA, DAS e guia municipal reais | provedores são determinísticos, sem integração oficial |
| Catálogo `cClassTrib` como validação de entrada | importado; ainda não bloqueia valor inválido na emissão |

Pedir representação de documento não implementado devolve **422 com a lista do que
existe** — nunca PDF incompleto.

## Detalhes por fase

**Pronto e verificado nesta máquina**

- `docker compose up` sobe os 4 serviços, com `migrate` aplicando as migrações antes.
- `/health` retorna 200 com banco e Redis reais (e 503 quando algum cai — testado).
- Migrações Alembic sem drift (`alembic check`).
- Multi-tenant com API key, rotação, isolamento e configuração fiscal por município.
- Worker ARQ com batimento e healthcheck próprio.
- `openapi.json` gerado do app e conferido no gate.

**Caminho real da emissão (Fases 2–4 implementadas; transmissão pendente de credenciamento)**

O fluxo completo funciona: **tenant → configuração fiscal → upload do A1 →
DPS montada → assinada → enviada → XML autorizado persistido**.

| Peça | Estado |
|---|---|
| URLs base por ambiente (SEFIN e ADN) | implementadas, com allowlist de host |
| `POST /nfse` com `dpsXmlGZipB64` | implementado |
| `GET /dps/{id}`, `GET /nfse/{chave}` | implementados, 404 = "não existe" |
| `POST/GET /nfse/{chave}/eventos` | implementados |
| ADN: distribuição por NSU e eventos | implementados |
| mTLS com certificado A1 | implementado (`ssl`; a chave passa pelo disco só cifrada, com senha de uso único) |
| Cofre A1: abrir PFX, validade, CNPJ, fingerprint | implementado e testado |
| Selagem do PFX com AES-256-GCM + `aad` por tenant | implementado e testado |
| `POST /v1/me/certificados` (upload, listar, ativar, remover, saúde) | implementado |
| DPS 1.02 (homologação e produção) e 1.01 (só produção, por escolha explícita; ADR 0017) | implementado; nenhum documento 1.02 transmitido até agora |
| Assinatura XMLDSig (RSA-SHA256, C14N exclusiva, sem prefixo) | implementado e testado |
| `POST /v1/emissoes` idempotente | implementado |
| Timeout de emissão tratado como **ambíguo** (consulta antes de reenviar) | implementado |
| CNPJ alfanumérico (IN RFB 2.229/2024, NT Conjunta DF-e 2025.001) | implementado em NF-e, NFC-e, CT-e, CT-e OS, MDF-e e NFS-e (nacional e municipal): chave com letras em toda rota `{chave}`, DV por ASCII-48, vigência por ambiente, código de barras CODE-128 C/A; distribuição DF-e do CT-e/MDF-e, manifestação, EPEC e emissão de MDF-e de emitente alfanumérico recusam com `CNPJ_ALFANUMERICO_NAO_ACEITO` (leiaute ainda numérico). Uma função só: `notasbr.cadastros` e `notasbr.chave` |
| Consulta de CNPJ com cache Redis e cadeia de fontes (404 ≠ 503) | **implementado**: `GET /v1/cnpj/{cnpj}`, `app/cnpj/service.py` |
| Simulação IBS/CBS (RTC) com alíquotas por ano e catálogo `cClassTrib` | **implementado**: `POST /v1/tax/simular`, `GET /v1/tax/aliquotas`, `GET /v1/tax/classificacoes` |
| Tabelas da reforma por data | **implementado**: `GET /v1/tabelas/cclasstrib/{codigo}` (IT 2025.002 v1.80) e, do Imposto Seletivo (IT 2026.004 v1.00 e Lei 15.588/2026), `GET /v1/tabelas/imposto-seletivo/classificacoes`, `/classificacoes/{codigo}`, `/ncm/{ncm}` e `/conferencia`. A tabela vale desde 02/02/2027 e o imposto só incide e se destaca desde 01/03/2027 (`incide` na resposta). Não calcula o imposto |
| DANFSe e documentos auxiliares (DANFE, cupom, DACTE, DAMDFE, etiquetas) | **implementado**: `POST /v1/representacoes` |
| Apuração (SIMPLE/Presumido, guia) | **implementado**: `GET /v1/apuracoes`, `GET /v1/apuracoes/{id}/guia`. IBS/CBS pela tabela oficial do ano; sem ela (hoje, fora de 2026), pela alíquota que o contribuinte grava com o ato que a sustenta em `PUT/GET/DELETE /v1/me/aliquotas-ibscbs/{ano}`; em 2027 sem nada gravado, pela CBS de 10,4% da Tabela de Alíquotas da CBS e pelo IBS de 0,1%; em 01 e 02/2027 a CBS e o IBS são zero — a origem sai em `fonte_aliquota_ibscbs`. Fatura cujo IBS/CBS não pôde ser calculado (ano sem alíquota oficial nem informada, ou outra recusa do motor) deixa a apuração `pending` com `total_tributos: null` e a causa por fatura em `pendencias`; desconto acima do valor deixa também `total_iss: null`; município sem `aliquota_iss` configurada marca cada fatura com `ALIQUOTA_ISS_AUSENTE` e deixa `total_iss` e `total_tributos` nulos (alíquota configurada como zero calcula e fecha); guia recusada com `APURACAO_PENDENTE` |
| Avisos na resposta | `avisos` (`codigo`, `mensagem`, `fonte`) nas respostas em JSON de BP-e, CT-e, CT-e OS, CT-e Simplificado, NF3e, NFCom, NFAg, NFGás, NF-e, NFC-e e NFS-e nacional; nas rotas da v1 que devolvem só o XML gerado, o código sai no cabeçalho `X-Aviso`. `CBS_ZERO_SEM_REGRA` (NFAg e NFGás, de 01/01/2027 em diante) e `SIMPLES_SEM_GTRIBSN` (NFCom e BP-e): o autorizador pode rejeitar o documento. `SIMPLES_REGRA_ADIADA` (NFCom, BP-e e CT-e, em produção até 28/02/2027): o documento sai, mas será rejeitado a partir de 01/03/2027. `TOTAL_COM_CBS_IBS_DE_TESTE` (NF-e, NFC-e e NFS-e nacional, de 01/01 a 28/02/2027): o total soma IBS ou CBS que ainda não são cobrados |
| Autorização com alerta (`cStat` 120) | **implementado** na NF-e e na NFC-e, `/v1` e `/v2` (NT 2026.002 v1.11, §2): é autorização como o 100 e o 150. No `/v2`, cada alerta da SEFAZ vem em `avisos` como `ALERTA_SEFAZ_<cMsg>`; na `/v1`, no `xml_autorizado`. Nenhuma transmissão real foi feita |
| Aviso de compra governamental | `COMPRA_GOV_FORA_DO_ART_473` em `avisos` da emissão da NF-e em `/v2`: a alíquota do IBS ou da CBS contraria o art. 473 da LC 214/2025 e nenhuma regra da nota técnica a recusa; a nota é aceita, e o aviso diz qual ente deveria estar zerado |
| Tributos do item por regime | **implementado**: `POST /v1/tributario/regime/calcular` — Presumido e Real: ICMS, ICMS-ST, FCP (FECOP), DIFAL (base única ou dupla, informada; venda a não contribuinte ou entrada de outra UF), IPI, PIS, COFINS, ISS, IBS e CBS (LC 214/2025: 2026 e IBS de 2027-2028 pela lei, CBS de 2027 pela Tabela de Alíquotas da CBS (Resolução do Senado Federal 61/2026) ou informada, CBS de 2028 informada; até 28/02/2027 é destaque de teste); Simples: ICMS-ST do substituto (Res. CGSN 140/2018, art. 28), FCP-ST, DIFAL da entrada, IBS/CBS (não aplicável até 28/02/2027 sem a opção pelo regime regular); MEI: DIFAL da entrada com FCP do destino. Memória (base, alíquota, redução, valor, fundamento, passos, versão da regra e fontes com sha256) e os grupos do item no formato do `/v2`. Alíquota de UF, MVA, TIPI e alíquota municipal entram pelo pedido; faltando, o tributo volta `pendente` com `fonte_faltante`, nunca zero; o que a lei afasta volta `nao_aplicavel`. IS não aplicável antes de 01/03/2027 e pendente depois (cálculo não implementado; alíquotas e classificação nas tabelas do Imposto Seletivo). Decisões em `docs/DECISOES.md` (ADR-017 e ADR-018) |
| Tributos da venda inteira | **implementado**: `POST /v1/tributario/venda/calcular` — a loja manda os itens com a classificação que já tem (NCM, CFOP, CSOSN ou CST) e recebe `emitente`, `itens`, `total` e `calculo` para o pedido da NF-e ou da NFC-e em `/v2`, com frete e desconto rateados, o total a pagar e a memória. CRT 1 a 4, 2026 e 2027. Dado que falta volta `pendente` com o campo; código que não cabe, `recusado` com a regra |
| Tributos da devolução | **implementado**: `POST /v1/tributario/devolucao/calcular` — devolução de venda ou ao fornecedor, total ou em partes, pelos valores da nota original. A soma das partes fecha a nota no centavo. Quem chama informa o que já voltou. No Simples, o ICMS da compra sai em `infCpl` ou, se a loja escolher, nos campos do CSOSN 900 |
| Lotes assíncronos via CSV | **implementado**: `POST /v1/lotes`, `GET /v1/lotes/{id}` |
| Lote de RPS da NFS-e municipal (ABRASF 2.04, tudo-ou-nada) | **implementado** contra transporte falso: `POST /v1/nfse/lotes-rps`, `GET /v1/nfse/lotes-rps/{id}`, `POST /v1/nfse/lotes-rps/{id}/consultar`; nenhuma prefeitura exercitada ([detalhes](docs/NFSE-MUNICIPAL-ABRASF.md)) |
| Webhooks assinados (HMAC-SHA256) com retry, backoff e DLQ | **implementado**: `/v1/me/webhook` |
| Conectores de parceiros (DZ23, Brizu) | **implementado**: `/v1/integracoes/*` |

### Experimente agora, sem certificado real

Com `NFSE_ADAPTER=mock` a SEFIN é substituída por um dublê determinístico; todo o
resto — assinatura, DPS, idempotência, persistência — roda de verdade. Por isso **o certificado A1 continua exigido**:
para a simulação, gere um de teste com o CNPJ da empresa e faça a instalação confiar na raiz dele.

```bash
python -m scripts.gerar_a1_de_teste --cnpj 11222333000181
export CERTIFICADO_RAIZES_SINTETICAS_PEM="$(cat a1-de-teste/raiz.pem)"
NFSE_ADAPTER=mock docker compose up -d --build
```

```bash
# 1) tenant
TENANT=$(curl -s -X POST localhost:8081/v1/tenants \
  -H "Content-Type: application/json" \
  -d '{"slug":"minha-barbearia","nome":"Minha Barbearia LTDA"}')
KEY=$(echo "$TENANT" | python -c "import json,sys; print(json.load(sys.stdin)['api_key'])")

# 2) configuração fiscal do município
curl -s -X PUT localhost:8081/v1/me/config-fiscal \
  -H "Content-Type: application/json" -H "X-API-Key: $KEY" \
  -d '{"municipio_ibge":"3550308","uf":"SP","ambiente":"homologacao",
       "codigo_tributacao_nacional":"010701","serie_dps":"1","aliquota_iss":0.05,"simples_nacional":true,"regime_tributario": 1}'

# 3) certificado A1 (o de teste gerado acima; a senha está em a1-de-teste/senha.txt)
curl -s -X POST localhost:8081/v1/me/certificados \
  -H "X-API-Key: $KEY" \
  -F "arquivo=@a1-de-teste/11222333000181.pfx" -F "senha=$(cat a1-de-teste/senha.txt)" -F "apelido=a1-de-teste"

# 4) emitir
curl -s -X POST localhost:8081/v1/emissoes \
  -H "Content-Type: application/json" -H "X-API-Key: $KEY" \
  -d '{"idempotency_key":"venda-0001","valor":"85.00",
       "descricao":"Corte de cabelo masculino",
       "tomador_nome":"Cliente","tomador_documento":"11144477735"}'
```

Resposta (dublê; a chave real tem 50 dígitos e vem da SEFIN):

```json
{"invoice_id":"...","status":"authorized","ja_existia":false,
 "chave":"67180625606939268291970514058092113782995512000000",
 "documento":{"tem_xml_autorizado":true}}
```

Repetir o `POST` com a mesma `idempotency_key` devolve **200** com
`ja_existia: true` e a mesma chave — sem nota duplicada.

Para valer de verdade, troque para `NFSE_ADAPTER=sefin`, use um A1 real e comece
por **homologação** (`ambiente: "homologacao"`).

**Depende de validação humana antes de qualquer produção**

- **Nada foi exercitado contra a SEFIN em produção** (`tpAmb=1`): não há credenciamento. Em Produção
  Restrita houve **uma** autorização real em 25/11/2026 (`docs/REFERENCIAS.md` §15); fora dela, o
  contrato está implementado e não homologado.
- **Versão do leiaute:** a produção usa o leiaute anterior até 30/11/2026 e passa
  à NT 009 em 01/12/2026; desde 08/12/2026, 20h, emite o leiaute **1.02** nos endpoints v2
  (`NFSE_VERSAO_LEIAUTE_PRODUCAO=1.01` volta aos antigos enquanto o portal os mantiver).
  A homologação (Produção Restrita) trabalha sempre no **1.02**, nos endereços de sempre. Em produção os eventos
  seguem a versão da nota (ADR 0017).
  A Release 4 (Simples Nacional, 24/12/2026) depende do XSD que ainda não foi publicado.
- **Lista de municípios com `aderenteEmissorNacional = 1`** não verificada.
- **Cota e contrato da API Serpro** não exercitados.
- **MDF-e** tem rota de geração/assinatura (`POST /v1/transportes/mdfe`) e de emissão (`/mdfe/emitir`); **etiquetas de volume** prontas; **NFP-e** fora do escopo.
- **Mudança não aditiva no MDF-e:** o pedido de `POST /v1/transportes/mdfe` e `/mdfe/emitir` passou a exigir
  `modal_rodoviario` (veículo de tração com placa, tara, tipo de rodado e de carroceria e de 1 a 10 condutores;
  opcionais: `antt`, `reboques`, `codigo_agendamento_porto`, `lacres`). Sem ele o MDF-e saía com `<rodo/>` vazio,
  que o XSD oficial do modal e o autorizador recusam; pedido antigo agora recebe 422.
- **Mudança não aditiva no MDF-e (tipo de emitente):** o pedido passou a exigir `tipo_emitente` (`ide/tpEmit`: 1
  prestador de serviço de transporte, 2 transportador de carga própria, 3 prestador que emitirá CT-e
  globalizado), antes fixo em 1 — com NF-e, combinação que o autorizador recusa (MOC 3.00b, F14, rejeição 638).
  Quem relacionava NF-e da própria carga manda `tipo_emitente: "2"`; a transportadora manda `"1"` com as chaves
  em `descargas[].chaves_cte`. Grupos novos, opcionais no XSD e exigidos pelo MOC conforme o tipo:
  `tipo_transportador` (com proprietário do veículo de tração, F18 a F20), `ufs_percurso`, `seguros` (tipo 1 e 3,
  F91 a F93), `produto_predominante` (F54; na carga lotação também lotação, NCM e pagamento — F55, NT 2025.001
  F55a/F55b), contratante ou responsável pelo CIOT/vale-pedágio (F94) e CIOT (NT 2026.001, rejeição 684). Também
  passaram a recusar com `REGRA_LEIAUTE`: cavalo mecânico (`tipo_rodado` 03) sem reboque (NT 2024.001, F89c). Os
  totalizadores `qCTe`/`qNFe` saem contados (F51). O DAMDFE lê `ide/modal` (o campo saía vazio) e imprime os
  veículos com RNTRC e o vale-pedágio da figura 2.7.1 do Anexo II; seguro e produto predominante não constam
  da figura e não são impressos.

### Para emitir de verdade, você precisa de

1. **CNPJ ativo** com credenciamento no Sistema Nacional (para NFS-e nacional).
2. **Certificado digital A1** (`.pfx`/`.p12`) e a senha.
3. **Inscrição municipal** e o **código de tributação nacional** do serviço
   cadastrados no município — sem isso a SEFIN recusa com `E0312`.
4. **Município aderente** ao padrão nacional; se não for, a emissão é pelo
   webservice da prefeitura, que é outro adapter.

Comece apontando `ENVIRONMENT` e `SEFIN_*_BASE_URL` para **homologação**. Emitir
em produção com o primeiro teste é o caminho mais curto para uma nota real
errada.

## Desenvolvimento

```bash
pip install -e ".[app,dev,assinatura]"
docker compose up -d postgres redis
python -m pytest                  # os testes de integração exigem o banco acima
python -m ruff check .
python -m ruff format --check .
python -m alembic upgrade head    # DATABASE_URL no ambiente
python -m alembic check           # falha se modelo e migração divergirem
```

Os testes de integração criam o banco `notasbr_test`, aplicam a migração real e
truncam as tabelas entre casos. Sem PostgreSQL acessível, eles são **pulados com
motivo** — nunca aprovados silenciosamente.

## Documentação

Guias de integração real, um por provedor: [`docs/integrations/`](docs/integrations/) —
[SEFAZ-GO](docs/integrations/sefaz-go.md), [Melhor Envio](docs/integrations/melhor-envio.md),
[DZ23](docs/integrations/dz23.md) e [Brizu](docs/integrations/brizu.md).

Para quem vai integrar agora:

- [**Entrega para o DZ23**](docs/ENTREGA-DZ23.md) — o que chamar hoje, o que responde erro estável e o
  que depende de credencial do dono.
- [Cliente TypeScript](clients/typescript/) — tipos e métodos **só** das rotas que existem.
- [Verificação de webhook](examples/webhook_verificacao.py) — HMAC, janela de 300 s, `--self-test`.
- [Runbook da primeira emissão em produção](docs/runbooks/primeira-emissao-producao.md) — checklist do dono.
- [Teste da NFS-e nacional 1.02](docs/runbooks/teste-producao-restrita.md) — ensaio com o certificado do dono, sem envio.


- [Escopo e limites](docs/ESCOPO.md)
- [Documentos fiscais e etiquetas](docs/DOCUMENTOS-FISCAIS.md)
- [NFS-e municipal pelo ABRASF 2.04](docs/NFSE-MUNICIPAL-ABRASF.md) — quando a rota é municipal, o que configurar, cadastro versionado de municípios e o que não é suportado
- [Arquitetura](docs/ARQUITETURA.md)
- [Decisões (ADRs)](docs/DECISOES.md)
- [Referências e etiquetas de confiança](docs/REFERENCIAS.md)
- [Roadmap das fases](docs/ROADMAP.md)
- [Matriz de cobertura fiscal](docs/MATRIZ-COBERTURA.md) — o que existe por documento e qual
  prova sustenta (teste × chamada real × bloqueado). Leia antes de acreditar em qualquer tabela.
- [Coleção Postman](docs/postman_collection.json) — gerada do contrato; python -m scripts.gerar_postman --check reprova se divergir.
- [Modos de operação](docs/MODOS-DE-OPERACAO.md) — auto-hospedado x serviço hospedado, sem paywall nem chamada obrigatória ao mantenedor.
- [Onboarding do serviço hospedado](docs/ONBOARDING-HOSPEDADO.md) — passo a passo com as lacunas reais (escopos, expiração, auditoria de uso).
- [Operação](docs/OPERACAO.md) — backup, restore, migrations e rollback, rotação de chave e
  resposta a incidente, com o modo de falha de cada componente (fail-open × fail-closed).

## Etiquetas de confiança

Toda referência a endpoint oficial, schema, código de erro ou regra
governamental carrega uma das marcas:

- **[CONFIRMADO]** — verificado em arquivo local, com caminho.
- **[INFERIDO]** — inferência a partir de padrão observado.
- **[A VALIDAR]** — depende de documentação/homologação que não posso executar aqui.

Trecho **[A VALIDAR]** sempre vive atrás de um adapter substituível, com interface
explícita. Nenhuma lacuna é preenchida com suposição silenciosa.

## Suporte

- **Dúvida de uso, ideia ou "como faço X"** → use as
  [Discussions](https://github.com/LMPrado-DZ23/open_notas_br/discussions) (Q&A ou Ideas). Issue é para
  defeito reproduzível e proposta com escopo.
- **Bug** → template de bug, com ambiente, adaptador de SEFIN e logs sem dado pessoal.
- **Vulnerabilidade** → **nunca** em issue pública; use [`SECURITY.md`](SECURITY.md).
- **Antes de perguntar** → `docs/` tem arquitetura, matriz de cobertura por documento, roadmap e runbooks.

Este é um projeto mantido por uma pessoa: resposta em dias, não em horas. Issue sem informação de
ambiente e adaptador costuma ficar sem resposta — não por má vontade, por falta de dado para reproduzir.

## Licença

MIT. Veja [LICENSE](LICENSE).

## Estado fiscal verificado

Medido por comando, não por memória. A fonte de verdade é [`docs/ESTADO.md`](docs/ESTADO.md) — gerada por
`python -m scripts.gerar_estado` e conferida no gate (`--check`). `docs/auditoria_inicial.md` é histórico.

| Documento | Geração | Assinatura | Transmissão | Consulta/Eventos | PDF |
|---|---|---|---|---|---|
| **NFS-e** | ✅ | ✅ | ✅ **real** (SEFIN homologação) | ✅ **real** | ✅ |
| NF-e | ✅ | ✅ | ❌ credenciamento | ✅ **status real** (GO, ES, SC, TO) | ✅ |
| NFC-e | ❌ | ❌ | ❌ | ❌ | ✅ |
| CT-e | ✅ | ✅ | ❌ credenciamento | ✅ **status real** (SVRS) | ✅ |
| MDF-e | ✅ | ✅ | ❌ credenciamento | ✅ **status real** (SVRS) | ✅ |

**O que isso significa na prática**: só a NFS-e emite de verdade hoje. A NF-e tem toda a
pilha construída e testada com transporte falso — o que prova que o pedido é montado
corretamente, **não** que a SEFAZ o aceita.

**Bloqueios externos** para mudar isso: credenciamento NF-e em Goiás, OAuth do Melhor
Envio, e `pip-audit` (exige ADR).
