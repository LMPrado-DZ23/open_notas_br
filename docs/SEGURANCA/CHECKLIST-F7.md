# Checklist de segurança — F7 (medido, não prometido)

**Data:** 2026-12-03 · **Agente:** dsh · **Escopo:** backend (`app/`), API `/v1`, cofre de certificados, transporte fiscal.
**Referência:** OWASP ASVS 4.0 nível 2, adaptada ao que este produto é (API fiscal multitenant, sem UI própria).

Este documento lista o que **existe com evidência** e o que **não existe** com o motivo. Um checklist que só diz
"OK" é pior que nenhum: o valor está em apontar o que falta e por quê.

---

## 1. Autenticação e autorização

| Controle | Estado | Evidência | Observação |
|---|---|---|---|
| API key por tenant, hash em repouso | **OK** | `app/tenants/service.py`, `tests/test_fase1_tenants.py` | a chave nunca é gravada em claro |
| Escopos de API key (`leitura`, `emissao`) | **OK** | `tests/test_escopos_chave.py`, `tests/test_correcoes_escopos.py` | escopo explícito; chave legada sem lista **não** emite |
| Isolamento entre tenants (IDOR) | **OK** | testes por recurso: `tests/test_contrato_tenant.py`, `tests/test_nfe_dfe_rotas.py`, `tests/test_nfe_manifestacao_rota.py` | toda consulta filtra por `tenant_id`; há teste de dois tenants nos endpoints novos |
| Rotação e revogação de chave | **OK** | `POST /v1/me/rotacionar-chave` | rotação com escopos |
| MFA para operações humanas críticas | **EM IMPLEMENTAÇÃO** | ADR-015 | o motor **não coleta fator**: valida `amr`/`acr` de token de identidade emitido pelo provedor; serviços usam credencial própria |
| RBAC granular no backend | **EM IMPLEMENTAÇÃO** | ADR-014, ADR-015 | 11 perfis iniciais, deny-by-default, autorização só no backend (inclusive workers, filas e storage); `SUPER_ADMIN` e gestão de usuários via API |
| Auth administrativa | **OK (com ressalva)** | ADR-013, `app/api/admin_auth.py`, `app/api/admin_operador.py`, `tests/test_admin_auth.py`, `tests/test_admin_producao.py` | em produção, só `SUPER_ADMIN` pelo token com MFA recente (ADR-014; janela `ADMIN_MFA_JANELA_MINUTOS`, padrão 15) em toda rota de plataforma, que grava ou lê outras empresas; a aplicação não sobe com `ADMIN_API_KEY` nem `ADMIN_BOOTSTRAP_ABERTO=true`; `ADMIN_HABILITADO=false` esconde todas (404, por inventário). Ressalva: o `X-Admin-Token` segue criando a primeira empresa |

## 2. Entrada e parsing

| Controle | Estado | Evidência |
|---|---|---|
| XML sem DTD/entidade externa (XXE) | **OK** | `resolve_entities=False, no_network=True` em todos os parsers (`app/nfe/soap.py`, `app/nfe/dfe.py`, `app/nfe/epec.py`, `app/nfe/manifestacao.py`); DOCTYPE recusado explicitamente |
| Validação de assinatura contra XML Signature Wrapping | **OK** | `app/nfe/assinatura.py` + `tests/test_auditor_assinatura.py` |
| Limite de descompressão (bomba gzip) | **OK** | `app/nfe/dfe.py` — 4 MB de saída / 8 MB de base64; `tests/test_nfe_dfe.py` cobre bomba e truncado |
| Validação de entrada por schema (Pydantic v2) | **OK** | todas as rotas `/v1` |
| Sem SQL dinâmico | **OK** | SQLAlchemy 2.0 com parâmetros; nenhum `text()` com interpolação |
| **SSRF em URL de autorizador** | **PARCIAL** | URL vem **só** de `webservices_sefaz` (tabela) e de `data/endpoints_an.json`; rota não aceita URL do cliente. Falta allowlist por host declarada em código |

## 3. Sessão, transporte e segredos

| Controle | Estado | Evidência |
|---|---|---|
| TLS obrigatório no autorizador | **OK** | `ClienteSefaz.chamar` recusa URL `http://` (`app/nfe/transporte.py`) |
| mTLS com A1 do tenant | **OK (código)** | `TransporteHTTP(ssl_context=...)`; sem A1 real não há teste de ponta (D27-D) |
| Certificado em cofre cifrado por tenant | **OK** | `app/certificates/cofre.py`, `tests/test_cofre_envelope.py` |
| Varredura de segredos no CI | **OK** | gate, checagem "segredos": 1.070 arquivos por commit |
| SAST (bandit) no CI | **OK** | gate, checagem "SAST" |
| Auditoria de dependências (pip-audit) | **OK** | gate, checagem "dependencias" |
| SBOM na build | **PARCIAL** | gerado no pipeline de imagem (F13), não no gate |

## 4. Abuso e disponibilidade

| Controle | Estado | Evidência |
|---|---|---|
| Rate limit por tenant, janela deslizante | **OK (módulo)** | `app/core/ratelimit.py`, `tests/test_middleware_ratelimit.py` |
| Falha **fechada** quando o storage cai | **OK (módulo)** | `RATE_LIMIT_FAIL_CLOSED`, devolve **503** com `Retry-After` (não 429) |
| Cota na **emissão** (`POST /v1/nfe/emitir`) | **OK** | 120/min por tenant, *fail-closed*: `app/core/cota_emissao.py`, `tests/test_cota_emissao.py` |
| Middleware global **ligado** por padrão | **NÃO** | `rate_limit_habilitado=False`; ligar em todas as rotas exige cota medida em carga (F15) |
| Idempotência em emissão | **OK** | `Idempotency-Key` obrigatória em `POST /v1/nfe/emitir` |
| Circuit breaker por autorizador | **OK** | `app/core/resiliencia.py` |

**Por que o rate limit não está ligado:** ligá-lo por padrão é mudança de comportamento de **todas** as rotas. A
decisão registrada é ligar com cota calibrada (F15 mede vazão) em vez de escolher um número por conveniência. O
módulo está pronto e testado; o que falta é a decisão de cota — e ela pertence à F15, com número medido.

## 5. Dados e LGPD

| Controle | Estado | Observação |
|---|---|---|
| Auditoria append-only de ações | **OK** | `auditoria_eventos`, sem UPDATE/DELETE; `tests/test_auditoria.py` |
| Retenção fiscal pelo prazo legal | **OK** | 5 anos por `CTN art. 173` + Ajuste SINIEF 07/05: `app/core/retencao.py`, `tests/test_retencao.py`, `docs/SEGURANCA/RETENCAO.md` |
| Direitos do titular (LGPD) | **NÃO** | sem rota de exportação/eliminação de dado pessoal |
| Base legal documentada | **NÃO** | depende de decisão jurídica do dono |

## 6. Escopo corrigido (ADR-015, 2026-12-04)

O motor **não** constrói frontend, painel, login, cadastro visual nem telas de MFA. Isso mudou o que a F7 precisa
entregar:

| Antes (ADR-014) | Depois (ADR-015) |
|---|---|
| telas TOTP/WebAuthn no motor | provedor de identidade do consumidor; motor valida `amr`/`acr` e claims |
| painel administrativo | **endpoints** administrativos para os painéis master dos DZ23 |
| billing e assinaturas | fora: limites e cotas expostos por API |

Nada de backend foi removido: RBAC, escopos, auditoria, rate limit, LGPD e retenção continuam obrigatórios.

## 7. Resumo do que a F7 precisa fechar

1. **MFA** e **RBAC** para administração: feito nas rotas de plataforma (`SUPER_ADMIN` + MFA recente); falta o MFA nas demais operações humanas críticas de tenant;
2. substituição da **auth administrativa estática** (ADR-0001): feita em produção; resta o token de bootstrap da primeira empresa;
3. **allowlist de host** do autorizador em código, não só na tabela;
4. **ligar** o rate limit com cota medida (F15);
5. **retenção fiscal** com prazo citado e **LGPD** (exportação/eliminação);
6. SBOM no gate, não só na build de imagem.

Nada aqui foi declarado "pronto" sem evidência, e nada foi escondido: os seis itens acima são a lista de trabalho
restante da F7, não um detalhe.
