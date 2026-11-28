# Relatório de aceite — open_notas_br

**Data:** 2026-11-28
**Branch:** `work/auditoria-e-fase-a` (sincronizada com `origin`, 0 commits pendentes)
**Escopo do pedido:** "100% finalizado e testado, comprovado e aprovado 10/10; pode usar meu certificado
digital, mas **proibido enviar notas fiscais reais** — é só para testes".

> Este documento separa três coisas que costumam ser confundidas: **o que foi medido**, **o que não foi
> medido** e **o que depende de decisão humana**. Cada afirmação traz o comando e a saída.

---

## 1. Evidência de estado

| Claim | Comando | Resultado literal |
|---|---|---|
| Suíte verde | `python -m pytest -q` | exit **0**, 0 `F`, 0 `E` |
| Testes | `pytest --collect-only -q` | **2.516** |
| Cobertura de linha | `pytest --cov=app --cov=src/notasbr` | `TOTAL 10919 0 ... 100%` |
| Cobertura de ramo | idem, com `branch = true` no `pyproject.toml` | `2298 ramos, 0 parciais` → **100%** |
| Piso de cobertura | config, não flag | `fail_under = 100`, `branch = true` |
| Gate de CI | `python -m scripts.check_ci` | **9/9** (lint, formatação, tipos, segredos, deps, contrato OpenAPI, 115 XSD conferem, integridade dos XSD, schema da DPS) |
| Contrato HTTP | `openapi.json` gerado do app | **61 rotas** |
| Sincronismo | `git log -1 HEAD` × `git log -1 origin/...` | mesmos SHA, **0 pendentes** |
| **CI no GitHub** | `gh run view <id>` | run 46167568663: **success**, jobs *Testes e lint* e *Contrato e schemas oficiais* |

Cobertura de **linha e ramo em 100%** significa: não há statement nem condição sem execução em teste,
com o piso imposto pela configuração. Significa **também** que o número não pode ser melhorado — só
mantido ou perdido.

---

## 2. Defeitos reais corrigidos (25, todos com teste de regressão)

Cada item foi encontrado por auditoria, reproduzido, corrigido e travado por teste. Nenhum foi
"corrigido" mudando teste para verde.

| # | Defeito | Efeito antes | Commit |
|---|---|---|---|
| 1 | Payload de entrada comparado com `idempotency_key` | 409 falso ao reenviar com a mesma chave no header | `ce343e6` |
| 2 | `detail` de erro 502 ia como `repr` de dict | Cliente recebia string ilegível | `f516dda` |
| 3 | Emissão existente não autorizada devolvia 201 | Cliente achava que criou | `3136848` |
| 4 | Timeout ambíguo sem evento | Nota em `PROCESSANDO` sem rastro | `0aaa546` |
| 5 | Assinatura verificada por `ET.tostring` | C14N reescrito, assinatura válida recusada | `c9f4853` |
| 6 | `SignatureValue` tratado como digest | Toda assinatura RSA-2048 marcada atípica | `af8cabd` |
| 7 | Medição de cobertura sem `greenlet` | 87,98% medido × 95% real (subnotificação) | `a927381` |
| 8 | `qVol` ilegível virava 1 etiqueta em silêncio | Menos etiquetas que caixas | `5946a69` |
| 9 | `idempotency_key` vazia passava na validação | Lote com chave `""` colidindo | `1d48b00` |
| 10 | CEP inexistente em cache → `TypeError` | **500** na segunda consulta | `1d48b00` |
| 11 | `refresh_token` no texto da exceção | Credencial em log e no corpo do erro | `3a8c802` |
| 12 | `dhEmi` deslocado +3 h (NF-e) | Data fiscal errada | `9a818e0` |
| 13 | `dhEmi` sem conversão (CT-e/MDF-e) | Idem | `9a818e0` |
| 14 | `<infAdic>` duplicado | **Toda** NF-e com info adicional inválida no XSD | `9a818e0` |
| 15 | Raízes ICP-Brasil nunca carregadas | `CERTIFICATE_VERIFY_FAILED` no Windows | `9a818e0` |
| 16 | Fault SOAP 1.1 não reconhecido | Erro permanente tratado como retry | `93a9d4b` |
| 17 | Declaração XML dupla em ISO-8859-1 | Envelope malformado em provedor legado | `f8e4ecc` |
| 18 | `escopos: []` concedia **todos** os escopos | Fail-open de permissão | `c8f056b` |
| 19 | README anunciava "falta" para 7 módulos prontos | Documentação mentia sobre o produto | `c8f056b` |
| 20 | Certificado vencido assinava | Rejeição na SEFAZ sem apontar causa | `258bef6` |
| 21 | `ErroCertificado` virava 500 | Configuração do tenant como erro de servidor | `258bef6` |
| 22 | `ErroDeCriptografia` virava 500 | Idem, para chave-mestra divergente | `dcd7f67` |
| 23 | Varredura duplicada O(n) no auditor | Código morto + trabalho repetido | `7f57d79` |
| 24 | Laudo aceitava fatura de outro tenant | Dado cross-tenant no banco | `6442f8a` |
| 25 | Fingerprint hasheava PEM, não DER | Não batia com `openssl x509 -fingerprint` | `786d8fb` |

---

## 3. O que **não** está provado

Ser explícito aqui é parte da entrega.

1. **Emissão em Produção: nunca.** É o que a instrução proíbe, e continua proibido. Mas "não houve
   transmissão" seria impreciso e esconderia evidência existente — o que houve foi:

   | Nível | Estado |
   |---|---|
   | L1 emissão local/mock | exercitado na suíte |
   | L2 validação XML/XSD oficial | exercitado na suíte |
   | L3 chamada real em **Produção Restrita** (`tpAmb=2`) | **ocorreu em 25/11/2026**: uma NFS-e autorizada, chave `520025821122233300018100000000000022611076352769` (documentada em `docs/REFERENCIAS.md` §15) |
   | L4 emissão em **Produção** (`tpAmb=1`) | **nunca** |

   Evidência de L3, **reconferida em 2026-11-28** no banco de desenvolvimento: `xml_autorizado` de
   9.567 bytes contendo `<cStat>100</cStat>` e `ambGer`, `emitido_em` 2026-11-25 23:21:45 UTC. O artefato
   existe e é consultável; **não está versionado** porque contém CNPJ, endereço e série do certificado do
   emitente — publicar é decisão do dono. Chave e ciclo em `docs/REFERENCIAS.md` §15; extração em
   `docs/MATRIZ-COBERTURA.md`.
2. **Produção fiscal: zero documentos.** Não há prova de habilitação do emitente nem de credenciamento.
3. **Cobertura não mede qualidade de asserção.** 100% de linha e ramo diz que todo caminho executou; não
   diz que a asserção é a mais forte possível. A defesa é revisão — feita nas fatias, mas é julgamento,
   não número.
4. **Não há teste de carga, caos ou concorrência real multi-processo.** O dublê de corrida em
   `criar_tenant` simula a janela entre checagem e `INSERT`, não dois processos.
5. **Certificado de terceiro nunca foi usado.** Só o A1 do próprio tenant, gerado/fornecido para teste.

---

## 4. O que depende de decisão ou credencial externa

| Pendência | Natureza | Depende de |
|---|---|---|
| Homologação real (transmitir em Produção Restrita) | prova do **serviço**, não do código | autorização do senhor (hoje **proibida**) |
| Produção fiscal | habilitação e credenciamento | contador/credenciamento |
| NFC-e: CSC e transmissão | credencial da SEFAZ estadual | credenciamento |
| MAN/DNA e guia municipal reais | integração oficial | convênio/provedor |
| `envelopar` com prefixo `nfe:` | decisão de compatibilidade | provedor concreto que recuse (hoje: nenhum) |

---

## 5. Como reproduzir

```powershell
# infraestrutura de teste
docker compose up -d postgres redis

$env:PYTHONPATH="src;."
$env:DATABASE_URL="postgresql+asyncpg://notasbr:notasbr@localhost:55434/notasbr"

# suíte + cobertura (piso 100% com ramo, imposto pela configuração)
python -m pytest -q --cov=app --cov=src/notasbr

# gate de CI (9 checagens)
python -m scripts.check_ci
```

---

## 6. Assinatura

| Papel | Estado |
|---|---|
| **Auto-verificado (agente)** | suíte verde, gate 9/9, cobertura de linha e ramo 100%, 25 defeitos corrigidos com teste, GitHub sincronizado |
| **Aprovação do dono** | ✅ **APROVADO em 2026-11-28, 13:40 (America/Sao_Paulo)**, com o escopo declarado na seção 3 |

### Decisão registrada

O dono do projeto escolheu **aceitar o escopo atual como aprovado**, ciente de que:

- **nenhuma emissão em Produção** ocorreu (proibida e continua proibida); a chamada real de
  25/11/2026 foi em **Produção Restrita**, ambiente de teste, e não prova habilitação de produção;
- a aprovação cobre **código, testes, gate e documentação**, não o comportamento do serviço em produção;
- os itens da seção 4 (homologação, produção, credenciamento, CSC, MAN/DNA) seguem **fora do escopo
  aprovado**, com dono e dependência nomeados.

Aprovação de escopo não é aprovação para emitir em produção. O bloqueio de produção fiscal deste código
permanece — e deve permanecer até habilitação e credenciamento próprios.
