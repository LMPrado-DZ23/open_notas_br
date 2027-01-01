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
| Vazamento de chave privada do PFX | cifra AES-256-GCM com `aad` por tenant; PFX nunca sai do cofre em claro por rota; no mTLS, a chave passa pelo disco só cifrada com senha de uso único (`tests/test_cofre_chave_nunca_em_claro.py`) | falta teste "nenhuma rota devolve PFX/chave" | F1 |
| Chave mestra fraca/rotacionável | `scripts/rotacionar_chave_mestra.py` | rotação sem downtime não ensaiada | F7 |
| Segredo em log | revisão manual; sem teste global | falta teste que varra logs de emissão por padrão de segredo | F1 |
| Segredo em commit | `scripts/verificar_segredos.py` no gate | — | — |

### 3.2 XML e assinatura

| Ameaça | Controle atual | Lacuna | Fase |
|---|---|---|---|
| XXE / expansão de entidade | parser recusa `DOCTYPE`; teste dedicado | — | — |
| **XML Signature Wrapping (XSW)** | só o `procNFe` recebido é conferido: `verificar_nfeproc` (`app/nfe/nfeproc_verificacao.py`), com teste de ataque com assinatura real (`tests/test_seguranca_xml_hostil.py::TestXswNfe`) | **média, defesa em profundidade, aberta:** resposta da SEFIN (NFS-e) e documentos do DF-e não têm a assinatura conferida; a confiança é o mTLS | F1 |
| XML malformado derruba o processo | `lxml` com parser endurecido; erros viram 422 | fuzz de XML | F7 |
| Reuso de assinatura em outro documento | digest cobre `infNFe` | teste de reuso | F1 |

### 3.3 Autorização e isolamento

| Ameaça | Controle atual | Lacuna | Fase |
|---|---|---|---|
| IDOR entre tenants | `tenant_id` vem da credencial; testes de isolamento | ampliar para rotas novas | F1+ |
| Escopo amplo demais | `leitura`/`emissao`; `[]` nega | `null` = legado sem restrição (risco C2) | **F1** |
| Admin estático | em produção: `SUPER_ADMIN` pelo token com MFA recente (`ADMIN_MFA_JANELA_MINUTOS`, padrão 15); a aplicação não sobe com `ADMIN_API_KEY` nem com bootstrap aberto (`docs/SEGURANCA/admin-producao.md`, `tests/test_admin_producao.py`) | vínculo `SUPER_ADMIN` inicial só pelo banco; `X-Admin-Token` ainda cria a primeira empresa | F7 |
| Chave de serviço vazada | só os consumidores do serviço e seis rotas, nunca `producao` nem por credencial que ela emita; limite por chave, origem restrita por `ADMIN_SERVICO_ORIGENS`, trilha de recusas com teto e métrica, revogação na hora | restringir a origem em produção | F7 |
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

## 3.1 Fechado na F1 (transmissão de NF-e)

| Ameaça | Controle | Prova |
|---|---|---|
| Repúdio do emitente ("não fui eu que emiti") | Trilha append-only `auditoria_eventos`: um evento por tentativa, com chave, `cStat`, protocolo e prefixo da credencial | `tests/test_auditoria.py::TestAuditoriaDaEmissao` |
| Adulteração da trilha (UPDATE/DELETE, por bug ou SQL direto) | **Trigger no Postgres** recusa `UPDATE` e `DELETE`; não é promessa de código | `tests/test_auditoria.py::TestImutabilidade` |
| Vazamento pela própria auditoria | `detalhe` só aceita lista fechada de campos fiscais; `ator` é o **prefixo** da chave, nunca a chave | `tests/test_auditoria.py::TestDetalhe` |
| SSRF por URL de autorizador | URL vem só de `webservices_sefaz`, por UF/ambiente | `tests/test_nfe_emitir_rota.py::TestRecusas` |
| Emissão por chave legada ampla | Transmissão exige escopo **declarado**; `api_key_escopos is None` → 403 | idem |
| Duplicidade por timeout | Documento commitado antes do envio; falha de transporte fica `ambigua` e o texto manda consultar antes de reenviar | `tests/test_nfe_emissao_servico.py`, `tests/test_auditoria.py` |
| Insistência com a UF fora | Circuito por UF: cinco falhas transitórias abrem; a sexta **não chama** o autorizador | `tests/test_nfe_emitir_rota.py::TestCircuito` |

## 4. Riscos aceitos conscientemente (até a fase indicada)

1. **Auth admin estática** (ADR 0001) — aceita até F7, porque as rotas admin são internas e o risco é de
   operador, não de tenant.
2. **Sem MFA** — F7.
3. **Sem pentest** — F16 recomenda contratação; não bloqueia o código.

## 5. Critérios de saída do F0 para segurança

- [x] Modelo de ameaças escrito.
- [x] SAST no CI e no gate (bandit, ADR 0006).
- [x] SBOM CycloneDX gerado no CI e publicado como artefato.
- [x] Teste de XSW no caminho que confere assinatura de terceiro (`tests/test_seguranca_xml_hostil.py::TestXswNfe`).
- [ ] Relatório separando cobertura de teste × funcional × fiscal (B3).

## 6. Como este documento é usado

- Antes de expor transmissão real (F1): os itens marcados **F1** precisam estar fechados, não só listados.
- Antes do gate F7: cada linha com lacuna precisa de controle ou de aceite explícito do dono.
- A cada fase: acrescentar ameaça nova e marcar o que foi fechado, com o teste que prova.

## Atualização 2026-12-03 — F7 começou

- **Catálogo de erros classificado por origem.** Antes os 13 códigos eram todos `VALIDACAO`, o que fazia o campo
  `origem` não informar nada ao cliente. Agora cada código tem dono: `SEFAZ` (autorizador não respondeu),
  `MUNICIPIO` (município fora do padrão nacional), `INTERNO` (limitação nossa: NFC-e, contingência, endpoint de
  transmissão) e `VALIDACAO` (pedido ou configuração do cliente). A tela consegue dizer **de quem cobrar**.
- **Rate limit segue desligado por padrão.** O módulo é *fail-closed* e testado, mas ligar muda o comportamento de
  todas as rotas; a cota precisa de número medido (F15), não de escolha por conveniência.
- **Checklist completo** em `docs/SEGURANCA/CHECKLIST-F7.md`, com o que existe (com evidência) e o que falta.
  Seis itens em aberto, incluindo MFA, RBAC, auth administrativa e retenção fiscal.

Nada nesta atualização reduz controle existente: nenhuma checagem foi afrouxada e nenhum teste foi removido.

## Atualização 2026-12-04 — cota de emissão (a rota que gasta tem freio)

`POST /v1/nfe/emitir` passa a ter **cota por tenant**: 120 emissões por minuto, janela deslizante, *fail-closed*.
Cada chamada transmite ao autorizador e consome número de série — é a rota onde abuso dói **hoje**. O limite global do
`/v1` continua desligado: ligar em todas as rotas exige cota medida em carga (F15), e escolher número por conveniência
seria trocar um risco por outro.

Por que 120/min: uma empresa emite no máximo algumas centenas de notas por hora; 120/min fica muito acima do uso real e
muito abaixo de um laço acidental. A cota é por tenant, nunca por IP (NAT agrupa empresas distintas).

Falha do storage é **fechada** e devolve `LIMITADOR_INDISPONIVEL` (503, `retryable`), distinto de `COTA_EXCEDIDA`
(429) — o cliente que confunde os dois tenta de novo no momento errado.

Ver `app/core/cota_emissao.py` e `tests/test_cota_emissao.py`.
