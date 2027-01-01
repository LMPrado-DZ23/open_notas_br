# Onboarding e operação do serviço hospedado

Para um cliente que vai usar a **instância
operada pela DZ23**. O modo auto-hospedado usa os mesmos passos, trocando "a DZ23" por "o operador".

> Este documento descreve o que **existe** e o que **falta**. Passo sem rota correspondente está
> marcado como lacuna — não como etapa concluída.

## 1. Criação do tenant

`POST /v1/tenants {"slug", "nome"}` → devolve a **API key uma única vez** (o banco guarda só o hash).

- A rota exige o token de bootstrap (`X-Admin-Token`, `ADMIN_API_TOKEN`) ou um `SUPER_ADMIN`.
- Plataforma que cria empresas para os próprios clientes usa a API do consumidor (`/v1/consumidor/tenants`).
- Pessoas e papéis dentro do tenant exigem um provedor de identidade (`OIDC_*`); sem ele, o acesso é só pela chave.
- **Lacuna:** não há exclusão de tenant pela API (só cascata por FK no banco).

## 2. Credenciais de API

| Necessidade | Estado |
|---|---|
| Emitir chave | ✅ `POST /v1/tenants` |
| Rotacionar (substitui a anterior) | ✅ `POST /v1/me/rotacionar-chave`; a nova nunca pode mais que a atual |
| **Revogar sem emitir outra** | ✅ `POST /v1/admin/tenants/{id}/revogar-chave` (`SUPER_ADMIN`; `X-Admin-Key` só fora de produção) — §73 |
| **Expiração** | ✅ `rotacionar-chave` aceita `dias_validade`; autenticação recusa expirada (§73) |
| Emitir outra chave pela plataforma, para tenant que já existe (chave vencida, revogada ou com escopo de menos) | ✅ `POST /v1/admin/tenants/{id}/chave` (operador), com `escopos` e `dias_validade` |
| **Escopos por chave** | ✅ `leitura`, `emissao`, `eventos`, `recebidos` e `producao`; sem lista de escopos a chave não transmite, e `producao` só a plataforma concede |

Recomendação operacional enquanto as lacunas existirem: rotacionar em suspeita de vazamento e tratar
a chave como segredo de nível de tenant (não compartilhar entre sistemas do cliente).

## 3. CNPJ e estabelecimentos

`PUT /v1/me/config-fiscal` grava município, UF, ambiente, série DPS, alíquota e regime.
O CNPJ do emitente vem do **certificado** (extraído do A1 no upload) — não é digitado à mão, o que
evita divergência entre certificado e emitente.

**ME/EPP na NFS-e nacional:** o operador grava (não há rota) `p_tot_trib_sn` em `tenant_fiscal_configs.extra` com a alíquota **nominal** da faixa do
Simples Nacional (FAQ NFS-e v1.5, assunto 20.5), de 0 a 99,99 com até 2 casas. Sem ele, os percentuais aproximados de
tributos saem `0.00` e a nota informa carga tributária zero ao consumidor (Lei 12.741/2012). A resposta avisa com
`TRIBUTOS_APROXIMADOS_NAO_INFORMADOS`. No `/v2`, o percentual vai no pedido
(`documento.valores.trib.totTrib.pTotTribSN_ppm`).

**Regime do prestador na NFS-e retroativa:** informe em `PUT /v1/me/config-fiscal` desde quando vale o regime atual
(`regime_inicio`) e os anteriores (`regimes_anteriores`, com início e fim). Sem isso, a nota com competência de mês
anterior é recusada.

- A configuração fiscal é uma por município, ambiente e CNPJ do prestador. Empresas e estabelecimentos do cliente de uma
  plataforma têm cadastro próprio em `/v1/consumidor/tenants/{tenant_id}/empresas`.
- Antes de configurar, `GET /v1/municipios/{codigo_ibge}` diz por onde a NFS-e da cidade sai e o que já foi provado nela;
  `GET /v1/municipios?abrangencia=todas` lista todas as cidades do IBGE.

## 4. Certificado e credenciais fiscais

| Necessidade | Estado |
|---|---|
| Enviar A1 (`.pfx` + senha) | ✅ `POST /v1/me/certificados` — selado com AES-GCM, `aad = tenant:<id>` |
| Listar / ver saúde (validade) | ✅ `GET /v1/me/certificados`, `GET /v1/me/certificados/saude` |
| Ativar outro certificado | ✅ `POST /v1/me/certificados/{id}/ativar` |
| Substituir | ✅ enviar novo e ativar |
| Remover | ✅ `DELETE /v1/me/certificados/{id}` |
| **Auditoria de uso** (quem usou qual certificado, quando, para qual operação) | ❌ **não existe** |
| **Exclusão segura** | ✅ sobrescreve o envelope antes do `DELETE` (§74) — reduz a superfície, **não** torna irrecuperável (WAL, réplicas e backups antigos) |
| A3 / token / HSM | ❌ não implementado — **não anunciar** |

O certificado é usado **em memória** no momento da chamada (`abrir_em_memoria`) e nunca gravado em
log, métrica ou resposta. Ver `docs/OPERACAO.md` §5 para rotação da chave-mestra.

## 5. Credenciamento — é do contribuinte

O sistema **não** credencia ninguém e **não** substitui o cadastro do contribuinte junto à SEFAZ/ADN.
Sem credenciamento, a transmissão é recusada pelo autorizador, e o código não tenta contornar isso.

- **Não confirmado:** exigências de cadastro da empresa desenvolvedora, responsável técnico ou CSRT
  por UF/documento. Ver `docs/MODOS-DE-OPERACAO.md` §5 e o próximo passo registrado lá.

## 6. Ambiente (teste × produção)

- **NFS-e da `/v1`:** o ambiente (`homologacao` | `producao`) é o da configuração fiscal do tenant.
- **DF-e da `/v1`** (NF-e, NFC-e, transportes e os demais): o pedido diz o `ambiente` (na NF-e e NFC-e, `"1"` produção e
  `"2"` homologação).
- **`/v2`:** o pedido diz `simulacao`, `homologacao` ou `producao`. `simulacao` responde sem autorizador nenhum, só com
  `SIMULACAO_FISCAL_HABILITADA` e fora de `ENVIRONMENT=production`; `producao` é recusado pelo `/v2` até a homologação real.
- **Dublê local da NFS-e:** `NFSE_ADAPTER=mock`, decisão de implantação, recusado com `ENVIRONMENT=production`.

**Produção** nasce desligada, por empresa e por modelo. Ligá-la é ato da pessoa dona:
`docs/runbooks/primeira-emissao-producao.md`.

## 7. Verificação de prontidão antes de emitir

Comece por `GET /v2/preflight` (o que falta para a empresa emitir o documento pretendido). Depois, o operador confere:

1. `GET /health` → `database.ok`, `redis.ok` e `worker.ok` (o worker precisa estar vivo para webhooks);
2. `GET /v1/me/config-fiscal` → município/UF/série/ambiente conferem;
3. `GET /v1/me/certificados/saude` → certificado ativo e dentro da validade;
4. `GET /v1/me/webhook` → endpoint e segredo configurados (o segredo **não** é reexibido);
5. `GET /v1/health/circuitos` → nenhum autorizador aberto.

## 8. Consulta de status, eventos, XML, PDF e histórico

| Necessidade | Rota | Isolamento |
|---|---|---|
| Estado da emissão | `GET /v1/emissoes/{id}` | filtro por tenant ✅ |
| XML/PDF | `.../danfse`, `.../representacao` | ✅ provado por teste (§67) |
| Cancelamento e eventos | `POST /v1/emissoes/{id}/cancelamento`, eventos | ✅ |
| Webhooks entregues | `GET /v1/me/webhook/entregas` | ✅ |
| Apuração e guias | `POST /v1/apuracoes`, `.../guia` | ✅ |
| Laudo de cálculo | `GET /v1/tax/audit` e `GET /v1/tax/audit/{registro_id}` | ✅ |
| **Histórico exportável** (pacote do cliente) | ✅ `GET /v1/me/exportacao` e `POST /v1/exportacoes` | filtro por tenant ✅ |

## 9. Incidentes, expiração e recuperação

| Situação | Procedimento |
|---|---|
| Certificado vencendo | `GET /v1/me/certificados/saude`; substituir antes do vencimento |
| Autorizador fora do ar | circuito aberto → **503 + `Retry-After`**; alerta em `opennotas_circuito_estado` |
| Worker parado | `worker.ok: false` em `/health` e `opennotas_worker_batimento 0` |
| Segredo de webhook ilegível (chave trocada) | entrega marcada como falha com instrução: rotacionar o segredo em `POST /v1/me/webhook` |
| Falha persistente de job | item em DLQ; replay por `POST /v1/admin/dlq/{id}/replay` pelo operador (`SUPER_ADMIN`) |
| Vazamento de chave de API | rotacionar (`/me/rotacionar-chave`) ou revogar todas as chaves sem substituir (`/v1/admin/tenants/{id}/revogar-chave`; com `encerrar_vinculos=true`, também as autorizações a outros consumidores); depois, o operador emite outra (`/v1/admin/tenants/{id}/chave`) |

Detalhe de fail-open × fail-closed e rolagem de chave-mestra: `docs/OPERACAO.md`.

## 10. Backup, portabilidade, exportação e exclusão

| Necessidade | Estado |
|---|---|
| Backup/restore | procedimento em `docs/OPERACAO.md` §2–3 (o dump contém documento fiscal e dado de cliente) |
| Portabilidade | ✅ `GET /v1/me/exportacao` (§76) — metadados por padrão, XML sob demanda e com limite |
| Exclusão de dados do cliente | ⚠️ cascata por FK ao remover o tenant; **não há rota** nem procedimento de exclusão física documentado além do `DELETE` no banco |
| Retenção | ❌ não há expurgo automático; prazo é decisão do operador (não inventar prazo legal) |

## Custos e responsabilidades (transparência)

O **software** não cobra nada: licença MIT, sem limite de emissão e sem telemetria
(`docs/MODOS-DE-OPERACAO.md` §1). No modo hospedado, a DZ23 arca e decide preço sobre **infraestrutura,
operação, suporte e conectividade** — custos reais, não hipotéticos. O cliente arca com certificado,
credenciamento e tributos. Nada disso é gratuito por natureza, e o documento não deve sugerir que seja.
