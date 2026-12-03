# Dependências do dono — o que só você pode fornecer

> Regra (A7): falta de credencial **bloqueia apenas a célula afetada**. O código e os testes do que é
> possível sem ela continuam. Este documento é a lista viva; cada item diz o que destrava, o que fica
> bloqueado enquanto isso e qual fase é afetada.
>
> **Nunca** registre aqui senha, chave privada, CSC ou token — apenas o nome do item e o estado.

## 1. Credenciais e habilitações

| # | Dependência | O que destrava | O que fica bloqueado | Fase |
|---|---|---|---|---|
| D1 | **Certificado A1 (ICP-Brasil)** do emitente | assinatura e mTLS reais | nenhuma célula `HOMOLOGATED` | F1, F3, F4, F9, F10, F17 |
| D2 | **Credenciamento NF-e/CT-e/MDF-e** na SEFAZ da UF | transmissão real | `HOMOLOGATED` de NF-e (55), CT-e (57), MDF-e (58) | F1, F2, F4, F5 |
| D3 | **CSC / `idToken`** da NFC-e | QR Code e autorização | NFC-e em homologação; geração/Qr Code pode ser implementada e testada com CSC de teste | F3 |
| D4 | **Contrato/credencial municipal** de NFS-e (ABRASF e outros) | driver municipal | NFS-e municipal além do padrão nacional | F9 |
| D5 | **Gateway de cobrança** (escolha comercial) | planos e cobrança | F14 só planeja; nada integra | F14 |


## D2 — Roteiro de Goiás (informado pelo dono em 2026-12-03)

Ordem de execução, do que destrava mais para o que destrava menos:

| Passo | O que fazer | O que destrava |
|---|---|---|
| 1 | **e-CNPJ A1** da empresa emitente (ICP-Brasil, ~1 ano, `.pfx` + senha) | assinatura de qualquer documento |
| 2 | **Credenciamento de NF-e na SEFAZ-GO** para um emitente **com Inscrição Estadual em GO** | NF-e (55) |
| 3 | (mesmo credenciamento) | **NFC-e (65)** e **MDF-e (58)** ficam liberados junto — em GO não há credenciamento separado para esses dois |
| 4 | CNPJ com **CNAE de transporte** | **CT-e (57)**; sem CNAE de transporte o credenciamento de CT-e não se aplica |
| 5 | Homologação da UF, `tpAmb=2` | `HOMOLOGATED` nas células correspondentes |

Duas ressalvas, registradas para não virarem promessa:

- **“NFC-e e MDF-e saem no mesmo credenciamento”** é informação do dono sobre GO. A confirmar no portal da
  SEFAZ-GO antes de declarar `HOMOLOGATED`; até lá a célula fica `TESTED_INTEGRATION`.
- **CT-e depende de CNAE de transporte** — se o CNPJ do dono não tiver, CT-e fica em `TESTED_INTEGRATION` com
  dependência de negócio, não de código. Nada de credenciar em nome de terceiro.

Enquanto o certificado não chega, o compromisso é: **CT-e (57) e MDF-e (58) seguem como escopo obrigatório** e
tudo o que não depende do certificado é implementado e testado até `TESTED_INTEGRATION` — geração, assinatura
(com certificado de teste), validação XSD, eventos, cancelamento, encerramento, DACTE/DAMDFE e persistência.

## 2. Autorizações (não são credenciais, são decisões)

| # | Item | O que destrava | Observação |
|---|---|---|---|
| D6 | **Autorização escrita para `tpAmb=1`**, por emitente e por operação | primeira emissão real em produção | A6: sem isso, a flag fica desligada e a célula não passa de `TESTED_INTEGRATION` |
| D7 | **Autorização para publicar no PyPI** | release do pacote `notasbr` | o job pausa no environment `pypi` esperando aprovação |
| D8 | **Proteção de branch no `main`** | impede merge sem check | issue #52; se o nome do check divergir, trava todos os merges |
| D9 | **Pentest externo** (opcional, recomendado) | evidência independente | F16 recomenda; não bloqueia o restante |

## 3. Fontes oficiais (dependência de pesquisa, não de pessoa)

| # | Fonte | O que destrava | Estado |
|---|---|---|---|
| D10 | ~~Pacote oficial da reforma tributária para NF-e/NFC-e~~ **RESOLVIDO em 2026-12-03**: pacote **010h v1.03** (52.038 B, `bcbf6b27…`) traz `gIBSCBS`, `gIBS`, `gCBS`, `gIBSSN` e `gIBSCBSMono` em `DFeTiposBasicos_v1.00.xsd`; também a NT 2025.002 v1.53 e a LC 214/2025 | F6 | desbloqueado |
| D11 | ~~Manuais de contingência e de NFC-e (QR Code, SVC)~~ **RESOLVIDO em 2026-12-03**: MOC 7.0 completo (visão geral + Anexos I a IV), DANFE NFC-e e QR Code v6.0, contingência offline v2.0, SVC-AN e SVC-RS, manual de contingência, todos com hash no manifesto | F3, F5 | desbloqueado |
| D12 | Contratos/URLs municipais de NFS-e | F9 | depende de D4 |
| D13 | XSD/MOC de NFCom, NF3e, BP-e, NFAg, CT-e OS | F18 | pesquisa por documento |
| D17 | ~~Tabela do Simples com valor a deduzir~~ **RESOLVIDO em 2026-12-03** — o diagnóstico anterior estava **errado**: a LC 123/2006 traz a coluna, com o nome **"Valor a Deduzir (em R$)"** (5 ocorrências, uma por anexo). A busca anterior procurou "Parcela a Deduzir", que não existe no texto legal. Arquivos e hashes em `sources/manifest.yaml` | F11 | desbloqueado |
| D16 | ~~Pacote oficial de distribuição DF-e e manifestação~~ **RESOLVIDO em 2026-12-03**: pacote DF-e v1.04 (7.199 B, `9bd6d478…`) e evento de Manifestação v1.01 (12.421 B, `05877dd4…`), ambos do Portal Nacional da NF-e; XSDs instalados e compilando | F2 (DF-e e manifestação) | desbloqueado |
| D15 | ~~XSD/MOC dos eventos de NF-e (cancelamento e CC-e)~~ **RESOLVIDO em 2026-12-02**: pacote 010d traz o envelope de evento e a MOC 7.0 (§4.9/§4.10) documenta os campos; ambos em `sources/oficiais/` com sha256 | F2 (eventos) | desbloqueado — implementação segue |
| D14 | ~~Pacote de schemas NF-e com `consSitNFe`/`retConsSitNFe`~~ **RESOLVIDO em 2026-12-02**: o dono baixou o pacote oficial **010d v1.03** (ZIP `exibirArquivo.aspx?conteudo=%20pBOYTXBtbk=`, 67.813 B, sha256 `45ceefe4…`) e entregou os três XSD (`consSitNFe`, `retConsSitNFe`, `leiauteConsSitNFe`); hashes conferem e os arquivos estão em `sources/oficiais/nfe/` e nas fixtures | consulta por chave e reconciliação (F1/F2) | desbloqueado — implementação segue em PR próprio |

## 4. Como cada dependência é registrada na matriz

Toda célula afetada aparece com:

- **Implementação**: `IMPLEMENTED` (quando o código existe e testa com transporte falso) — credencial não
  muda isso;
- **Validação**: no máximo `TESTED_INTEGRATION` enquanto não houver protocolo real;
- **Dependência**: `CERTIFICADO_A1`, `CREDENCIAMENTO`, `CSC`, `CONTRATO_MUNICIPAL`,
  `FONTE_OFICIAL_INDISPONIVEL` ou `AUTORIZACAO_DO_DONO`.

`HOMOLOGATED` só com protocolo real e caminho da evidência. `PRODUCTION_VALIDATED` só com emissão em
produção **autorizada por escrito**.

## 5. O que o dono NÃO precisa fazer

- Não precisa rodar comando: toda a verificação local é do agente (`check_ci`, `demo_e2e`, suíte).
- Não precisa fornecer XML autorizado nem dado pessoal: as fixtures são sintéticas e os XSDs oficiais.
- Não precisa decidir arquitetura: decisões vão para ADR e são apresentadas com trade-off.

## 6. Histórico

| Data | Mudança |
| D18 | **Lista final de conectores** de F20 (Hotmart, Kiwify, Eduzz, Shopify, WooCommerce, Stripe, Mercado Pago, Asaas…) e **contas de teste** em cada plataforma | F20 inteira | a lista define o trabalho; sem conta de teste o conector fica em `TESTED_LOCAL` |
| D19 | **Provedor de cobrança** (F24) e **provedor de autopreenchimento CNPJ/CEP** (F8) | F24 e parte de F8 | escolha comercial; nenhum dado de cartão será guardado por nós, por desenho |
| D20 | **Tecnologia e contas de loja** do app (F22) | F22 | PWA sobre o painel já é possível sem decisão; app nativo depende disso |
| D21 | **Contrato com AC** para revenda de certificado digital (F14) | só a revenda | sem contrato, a funcionalidade não existe e não será anunciada |
| D22 | **Suporte humano e onboarding fiscal** (operação, não código) | atendimento ao cliente | pode ser combinado com F21 (contador) mas não substitui |
|---|---|
| 2026-12-02 | documento criado no F0; D6–D9 separadas de credenciais (são autorizações) |

## Ações da DZ23 como software house em PR, SC e PA (dono, 2026-12-03)

Estados que exigem cadastro/homologação do **software emissor** (não só do emitente). Enquanto não forem feitos,
NF-e desses estados fica em `TESTED_INTEGRATION`, nunca `HOMOLOGATED` — e o onboarding avisa o cliente.

| UF | O que a SEFAZ exige da software house | Quem faz | Efeito se faltar |
|---|---|---|---|
| **PR** | cadastro/homologação do software emissor no portal da SEFAZ-PR, com acompanhamento de versão | dono | transmissão de NF-e do PR não homologa |
| **SC** | cadastro do software no sistema da SEFAZ-SC (credenciamento de emissor por software) | dono | idem |
| **PA** | cadastro do software emissor na SEFAZ-PA | dono | idem |

O que **não** muda: o credenciamento do **emitente** continua sendo por CNPJ. O cadastro da software house é
requisito adicional desses três estados, não substitui o do cliente.

Onde isso aparece no produto:
- `data/ufs-credenciamento.json` (campo `exige_cadastro_software`) e `app/cadastro/credenciamento.py` mostram o
  passo no onboarding (F14);
- a matriz marca `CREDENCIAMENTO` como dependência dessas células, com nota citando este bloco;
- a página pública de cobertura (F25) não anuncia PR, SC ou PA como prontos enquanto o cadastro não existir.
