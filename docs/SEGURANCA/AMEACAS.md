# Modelo de ameaças — baseline (C1)

> **Versão:** 1 · **Data:** 2026-12-02 · **Fase:** F0 (baseline) · atualizado a cada fase, aprofundado em F7.
> Escopo: API pública `/v1`, worker, cofre de certificados, webhooks, banco, integrações com autorizadores.

## 1. Ativos

| Ativo | Por que importa | Onde vive |
|---|---|---|
| Chave privada do certificado A1 | assina documentos em nome do contribuinte | cofre AES-256-GCM por tenant (`app/certificates/cofre.py`) |
| Chave mestra do cofre | decifra todos os PFX | env (`MASTER_ENCRYPTION_KEY`) |
| API keys de tenant | acesso a emissão e dados | hash no banco; exibida uma vez |
| XML autorizado / procNFe | prova fiscal e dado pessoal (CNPJ, endereço, valores) | `fiscal_documents` |
| Segredo de webhook (HMAC) | autenticidade do evento | banco, por tenant |
| CSC/`idToken` (futuro) | QR Code da NFC-e | cofre (a implementar em F3) |
| Credenciais de admin | replay de DLQ, operações de plataforma | env estática (dívida, ADR 0001) |
| Dados de tenants e tomadores | LGPD | PostgreSQL |

## 2. Atores e superfícies

| Ator | Superfície | Confiança |
|---|---|---|
| Integrador legítimo (DZ23/Brizu/ERP) | `X-API-Key` | autenticado, escopo limitado |
| Tenant malicioso | API multi-tenant | **não confiável** para isolamento |
| Atacante externo | endpoints públicos, webhook receiver | hostil |
| Autorizador oficial | resposta SOAP | não confiável para *conteúdo*, confiável para protocolo |
| Operador/admin | rotas `/v1/admin/*` | autenticado, alto privilégio |
| Dependência de terceiro (pacote) | supply chain | risco a reduzir |

## 3. Ameaças e controles

### 3.1 Criptografia e segredos

| Ameaça | Controle atual | Lacuna | Fase |
|---|---|---|---|
| Vazamento de chave privada do PFX | cifra AES-256-GCM com `aad` por tenant; PFX nunca sai do cofre em claro por rota | falta teste "nenhuma rota devolve PFX/chave" | F1 |
| Chave mestra fraca/rotacionável | `scripts/rotacionar_chave_mestra.py` | rotação sem downtime não ensaiada | F7 |
| Segredo em log | revisão manual; sem teste global | falta teste que varra logs de emissão por padrão de segredo | F1 |
| Segredo em commit | `scripts/verificar_segredos.py` no gate | — | — |

### 3.2 XML e assinatura

| Ameaça | Controle atual | Lacuna | Fase |
|---|---|---|---|
| XXE / expansão de entidade | parser recusa `DOCTYPE`; teste dedicado | — | — |
| **XML Signature Wrapping (XSW)** | `exigir_documento_integro`: uma `Signature`, `Id` único, alvo na posição esperada, e só então valida a criptografia — com teste de ataque (`tests/test_xsw_assinatura.py`) | falta usar em todo caminho que consome XML de terceiro (entra com a rota de transmissão) | F1 |
| XML malformado derruba o processo | `lxml` com parser endurecido; erros viram 422 | fuzz de XML | F7 |
| Reuso de assinatura em outro documento | digest cobre `infNFe` | teste de reuso | F1 |

### 3.3 Autorização e isolamento

| Ameaça | Controle atual | Lacuna | Fase |
|---|---|---|---|
| IDOR entre tenants | `tenant_id` vem da credencial; testes de isolamento | ampliar para rotas novas | F1+ |
| Escopo amplo demais | `leitura`/`emissao`; `[]` nega | `null` = legado sem restrição (risco C2) | **F1** |
| Admin estático | token por env (ADR 0001) | substituir por RBAC+MFA | F7 |
| Enumeração de recursos | 404 vs 403 inconsistente? | padronizar | F7 |

### 3.4 Rede e integrações

| Ameaça | Controle atual | Lacuna | Fase |
|---|---|---|---|
| SSRF para host arbitrário | URLs só da tabela `webservices_sefaz` + allowlist | auditar allowlist no transporte novo | F1 |
| Replay de webhook | HMAC + janela 300 s + tempo constante | rotação de segredo de webhook | F7 |
| Autorizador hostil devolvendo HTML/redirect | cliente SOAP valida status e conteúdo | teste com resposta inesperada | F1 |
| Timeout após envio (duplicidade) | timeout tratado como ambíguo; consulta antes de reenviar | reconcilição de retorno desconhecido em NF-e | F1 |

### 3.5 Disponibilidade e abuso

| Ameaça | Controle atual | Lacuna | Fase |
|---|---|---|---|
| Flood por API key | rate limit com contador no Redis (uma janela para N processos) e falha **fechada** por padrão (503) | falta limite por plano e alerta de abuso | F14 |
| Emissão em massa acidental | idempotência + numeração atômica | limites por plano | F14 |
| Fila travada / DLQ crescendo | worker + DLQ + replay | alerta | F13 |
| Negação por payload gigante | limites de upload | teste de tamanho | F7 |

### 3.6 Supply chain

| Ameaça | Controle atual | Lacuna | Fase |
|---|---|---|---|
| Dependência vulnerável | `pip check` (conflito) + `pip-audit` (CVE) no CI + SBOM CycloneDX | base de advisories é externa; SBOM não é verificado contra o build | F7 |
| Pacote comprometido | versões pinadas | hash de wheels no lock | F7 |
| Build reproduzível | Dockerfile | multi-arch e provenance | F13 |

## 4. Riscos aceitos conscientemente (até a fase indicada)

1. **Auth admin estática** (ADR 0001) — aceita até F7, porque as rotas admin são internas e o risco é de
   operador, não de tenant.
2. **Sem MFA** — F7.
3. **Sem pentest** — F16 recomenda contratação; não bloqueia o código.

## 5. Critérios de saída do F0 para segurança

- [x] Modelo de ameaças escrito.
- [x] SAST no CI e no gate (bandit, ADR 0006).
- [x] SBOM CycloneDX gerado no CI e publicado como artefato.
- [ ] Teste de XSW no caminho de validação de assinatura (pode entrar em F1, mas com issue aberta no F0).
- [ ] Relatório separando cobertura de teste × funcional × fiscal (B3).

## 6. Como este documento é usado

- Antes de expor transmissão real (F1): os itens marcados **F1** precisam estar fechados, não só listados.
- Antes do gate F7: cada linha com lacuna precisa de controle ou de aceite explícito do dono.
- A cada fase: acrescentar ameaça nova e marcar o que foi fechado, com o teste que prova.
