# Posts finais de lançamento

Textos prontos para colar. **Nada aqui foi publicado.** Cada um foi escrito a partir do que o repositório
comprova hoje (2026-11-29, `notasbr 0.4.2` no PyPI).

## Regras que valem para todos

**Pode dizer:** MIT, multi-tenant, 2.527 testes, cobertura de 100% de linha e ramo, XMLDSig, cofre A1 com
AES-256-GCM, 115 XSD oficiais conferidos por SHA-256 no CI, **uma** NFS-e autorizada em Produção Restrita
(25/11/2026), `pip install notasbr` funciona.

**Não pode dizer:** "pronto para produção", "homologado pela SEFAZ", "emite NF-e/NFC-e/CT-e", "substitui
gateway fiscal", "10/10", ou usar CNPJ/cliente/XML real em print.

**Prepare-se para a primeira pergunta:** "emite de verdade?" A resposta honesta é: **NFS-e sim, em
Produção Restrita, uma vez**; NF-e/CT-e/MDF-e geram e validam, mas transmissão depende de credenciamento.

---

## 1. r/brdev

**Título:**

> Fiz um motor open source (MIT) de NFS-e/NF-e/CT-e/MDF-e em Python — e passei mais tempo provando o que
> ele *não* faz

**Corpo:**

Trabalho com emissão fiscal há tempo, e a parte que sempre me incomodou não é gerar XML — é saber se o
que você gerou está certo. Então construí o projeto em volta de evidência.

O que existe hoje (`pip install notasbr`):

- **NFS-e padrão nacional** (DPS → SEFIN/ADN) com mTLS, assinatura XMLDSig e DANFSe local. Uma NFS-e foi
  **autorizada em Produção Restrita** em 25/11/2026, com chave e `cStat` documentados.
- **2.527 testes**, cobertura de **100% de linha e ramo** — piso no CI, não sugestão.
- **Gate de 9 verificações**, incluindo manifesto SHA-256 de **115 XSD oficiais**.
- **Multi-tenant** com `tenant_id` derivado da credencial, isolamento testado em todas as rotas.
- **Cofre de certificado A1** em AES-256-GCM, com `aad` por tenant.
- **NFS-e municipal (ABRASF)** com contrato e roteamento testados, **sem** cliente SOAP municipal — está
  marcado como `[A VALIDAR]`, não como pronto.

O que **não** está pronto, e está escrito no README:

- emissão em produção (depende de credenciamento e certificado do emitente);
- transmissão de NF-e/CT-e/MDF-e (módulo existe e é testado; rota não expõe);
- NFC-e (falta CSC/`idToken`, QR Code e contingência da UF).

Dois achados que valeram o projeto e que passavam nos testes que existiam: `dhEmi` saía com **+3 h de
fuso** (invalidaria toda NF-e) e o `<infAdic>` duplicado. Ambos corrigidos com teste de regressão.

Link: github.com/LMPrado-DZ23/open_notas_br — feedback de quem emite nota de verdade é o que mais ajuda
agora.

---

## 2. r/Python

**Título:**

> An open-source Brazilian fiscal document engine in Python: 100% branch coverage and an evidence-first
> stance

**Corpo:**

Brazilian fiscal documents (NFS-e, NF-E, CT-e, MDF-e) are XML signed with XMLDSig and validated against
official XSDs. This project is a FastAPI service plus a library (`pip install notasbr`) that generates,
signs, validates and audits them.

What might interest this subreddit:

- **XMLDSig with inclusive C14N**: `ElementTree.tostring` rewrites namespaces and breaks the signature.
  The fix was signing over the original bytes — and the test asserts the signature verifies, not that the
  function returned.
- **A CI gate with 9 checks**, including a SHA-256 manifest of 115 official XSD files, so a schema change
  cannot pass silently.
- **100% line and branch coverage** enforced by config (`fail_under = 100`, `branch = true`) — not a
  badge, a gate.
- **Per-tenant AES-256-GCM** for the A1 certificate, with `aad` binding the ciphertext to the tenant.
- **Honest capability states**: every feature is `PASS`, `PARTIAL`, `NOT_TESTED` or `BLOCKED`, with the
  limitation written next to it.

What it does not do: emit in production. One NFS-e was authorized in the restricted production
environment; NF-E/CT-e/MDF-e generate and validate but transmission needs taxpayer accreditation.

MIT. github.com/LMPrado-DZ23/open_notas_br

---

## 3. Show HN

**Título:**

> Show HN: Open-source fiscal engine for Brazilian invoices (NFS-e/NF-e)

**Comentário do autor** (é o que a comunidade lê):

> The project emits NFS-e (Brazil's national service invoice standard) and generates/validates NF-e,
> CT-e and MDF-e. What makes it different is not the feature list — it's what it refuses to claim.
>
> Every capability carries one of four states, with evidence: `PASS`, `PARTIAL`, `NOT_TESTED`,
> `BLOCKED`. "Validates against XSD" is checked against the official package whose hash is in the
> manifest. When I compared test fixtures against the official schema, I published a wrong conclusion —
> I had compared against an extracted directory that was stale. I fixed it and wrote a test that reads
> the ZIP directly, so the mistake cannot repeat.
>
> Technical bits that may be interesting: XMLDSig with inclusive C14N (namespace rewriting by
> `ElementTree.tostring` breaks signatures; the fix was signing the original bytes), an A1 certificate
> vault with AES-GCM and per-tenant `aad`, and a CI gate that verifies 115 official XSDs by SHA-256.
>
> What it does **not** do: emit in production. That requires per-state taxpayer accreditation, and
> pretending otherwise would be the exact failure mode this project is built to avoid.
>
> `pip install notasbr` — MIT.

---

## 4. LinkedIn

**Corpo:**

Não é "mais um emissor de nota". É um motor open source (MIT) que trata documento fiscal como documento.

- 100% de cobertura de linha **e** ramo, como piso de CI — não como enfeite.
- 115 XSD oficiais conferidos por SHA-256 a cada commit.
- Certificado A1 selado por tenant, com AES-256-GCM.
- Multi-tenant com `tenant_id` vindo da credencial, nunca do corpo da requisição.

E uma regra editorial dura: o que não foi testado aparece como não testado. Cada capacidade tem um de
quatro estados — `PASS`, `PARTIAL`, `NOT_TESTED`, `BLOCKED` — com a limitação escrita ao lado.

O que ele **não** faz, e está no README: emitir em produção. Uma NFS-e foi autorizada em Produção
Restrita; o resto depende de credenciamento do emitente e, para NF-e/CT-e/MDF-e, de credenciamento na
SEFAZ da UF.

Para quem integra nota fiscal e quer contribuir — há issues marcadas como `good first issue` que não
exigem certificado nenhum: github.com/LMPrado-DZ23/open_notas_br

---

## 5. Newsletters (submissão)

**PyCoder's Weekly / Python Weekly — texto de submissão:**

> Title: notasbr — Brazilian fiscal documents (NFS-e/NF-e/CT-e/MDF-e) in Python
>
> URL: https://github.com/LMPrado-DZ23/open_notas_br
>
> A FastAPI service and a library for generating, signing (XMLDSig), validating (115 official XSDs,
> SHA-256 at CI) and auditing Brazilian fiscal documents. Enforces 100% line and branch coverage as a
> config gate. Multi-tenant with a per-tenant AES-256-GCM certificate vault. MIT.
>
> Note for readers: it does not emit in production — the README states exactly which documents are
> `PASS`, `PARTIAL`, `BLOCKED`.

---

## Ordem e cadência

Uma por vez, com **24–48 h** entre elas. Responder **toda** issue e discussion nas primeiras 72 h vale
mais que o alcance do primeiro post.

1. r/brdev (público que sente o problema)
2. r/Python (público técnico)
3. Show HN (alcance internacional; postar uma vez)
4. LinkedIn (rede profissional)
5. Newsletters (submissão; sem garantia de publicação)

## O que monitorar depois

- Issue de "não instala" → é o sinal mais importante; corrigir rápido e agradecer publicamente.
- Pergunta de "emite em produção?" → responder com o link da matriz de cobertura, nunca com "sim".
- PR de contribuidor externo → aplicar `GOVERNANCE.md` e responder em 48 h.
