# Escopo negativo — o que continua fora

> **Substitui** a versão de 2026-11 (que excluía transmissão, eventos, contingência, NFC-e, motor
> tributário, painel e SaaS). A mudança está na **[ADR-008](DECISOES.md)**: a plataforma emite e
> transmite. Este documento lista o que **ainda** fica fora — e por quê.
>
> Regra: "fora" só vale por decisão registrada ou por fonte oficial inexistente. **Falta de código não é
> escopo negativo**: é tarefa pendente com dependência `NONE`.

## 1. Fora por decisão de produto

| Item | Motivo | Reabrir exige |
|---|---|---|
| ~~Representação por procuração~~ | **deixou de ser escopo negativo em 2026-12-04**: o Guia do Emissor Público Nacional NFS-e v1.4, seção 11.1.1, confirma a procuração eletrônica e o uso por **API** (emissão e distribuição); o modelo passa a separar **outorgante** de **titular do certificado** | — (implementação nossa; ADR-016) |
| **Emissão fiscal em produção sem autorização escrita** | A6: ação irreversível e de responsabilidade do emitente | autorização do dono por emitente e por operação |
| **Regra fiscal sem fonte oficial com hash** | A4: inventar alíquota/CFOP/CST seria fraude, não funcionalidade | baixar e registrar a fonte em `sources/` |
| **Gateway de cobrança específico** | escolha comercial do dono | decisão do dono (registrada em `DEPENDENCIAS-DO-DONO.md`) |
| **Pentest externo** | contratação | decisão do dono (F16 recomenda) |
| **Frontend, painel web, dashboard, telas de login e de cadastro** | decisão definitiva de 2026-12-04 (ADR-015): o motor é infraestrutura fiscal; as telas são dos sistemas consumidores (DZ23 Core/Barber/Beleza, Brizu, externos) | decisão do dono, com ADR nova |
| **Gestão comercial SaaS, billing e assinaturas próprias** | idem: o motor não cobra do cliente final; expõe limites e cotas por API | decisão do dono |
| **Telas e fluxo interativo de TOTP/WebAuthn** | idem: MFA interativo é do provedor de identidade e do consumidor; o motor **valida** evidência de MFA, não coleta fator | decisão do dono |

## 2. Fora até existir fonte oficial (dependência `FONTE_OFICIAL_INDISPONIVEL`)

| Item | O que falta | Onde será registrado |
|---|---|---|
| IBS/CBS/IS no XML da NF-e | pacote PL oficial com hash em `sources/` | `docs/RASTREABILIDADE.md` (F6) |
| QR Code / CSC da NFC-e | NT vigente por UF e versão | F3 |
| Regras municipais de NFS-e (ABRASF e outros) | contrato, URL e leiaute por município | F9 |
| Documentos de expansão (NFCom 62, NF3e 66, BP-e 63, NFAg, CT-e OS 67) | XSD e MOC oficiais | F18 |

Enquanto a fonte não existe, a capacidade **não** é implementada com regra inventada: a célula da matriz
fica `IMPLEMENTATION_PENDING` (ou `NOT_STARTED`) com dependência `FONTE_OFICIAL_INDISPONIVEL` e a pesquisa
registrada (URLs consultadas, data, resultado).

## 3. Fora até o dono fornecer credencial (dependência externa)

| Item | Credencial | Efeito |
|---|---|---|
| Transmissão NF-e/CT-e/MDF-e em homologação | certificado A1 + credenciamento na UF | código existe; evidência real fica `TESTED_INTEGRATION` até haver protocolo |
| NFC-e | credenciamento/variante de autorização por UF | geração local QR v3 existe; transmissão e regularização não |
| NFS-e municipal | contrato/credencial do município | driver só entra com fonte e teste |
| Cobrança SaaS | gateway escolhido pelo dono | F14 planeja, não integra |
| Primeira emissão em produção | autorização escrita do dono | bloqueio permanente por desenho (A6) |

Regra: **credencial ausente bloqueia somente a célula afetada** — o resto da fase continua (A7).

## 4. O que deixou de ser escopo negativo (antes → depois)

| Capacidade | Antes (2026-11) | Agora |
|---|---|---|
| Transmissão NF-e | "fora de escopo nesta execução" | **escopo** (F1) |
| Eventos NF-e (cancelamento, CC-e, inutilização, manifestação) | fora | **escopo** (F2) |
| DF-e / distribuição | fora | **escopo** (F2) |
| Contingência (SVC/EPEC/offline) | fora | **escopo** (F5) |
| NFC-e (geração, XSD, assinatura, transmissão, CSC) | bloqueada | **escopo** (F3) |
| Motor tributário (CSOSN/ST/DIFAL/IPI/PIS/COFINS) | fora | **escopo** (F11) |
| Painel web | fora | **escopo** (F8) |
| SaaS, planos, admin master | fora | **escopo** (F14) |
| NFCom/NF3e/BP-e/NFAg/CT-e OS | fora | **escopo** (F18), condicionado a fonte oficial |
| NFS-e municipal | fora | **escopo** (F9), condicionado a contrato |

## 5. Ordem sugerida quando uma dependência cair

1. `NFeStatusServico` — chamada mais barata; confirma certificado, URL e envelope juntos.
2. Autorização síncrona com uma nota de teste em homologação.
3. Consulta e recibo do lote assíncrono.
4. Cancelamento; depois CC-e.
5. Contingência — só depois que o caminho normal funciona.
6. Inutilização de numeração.

Contingência sobre caminho normal quebrado esconde o problema em vez de resolvê-lo.

## 3. Insumos coletados em 2026-12-04 (auditoria externa)

| Insumo | O que permite | O que **não** permite |
|---|---|---|
| Guia NFS-e v1.4 §11.1.1 + notícia de representação | implementar representação por procuração (ADR-016) | afirmar o código `00233`: não aparece no guia |
| WSDL e FAQ de Goiânia (ABRASF 2.04, 13 operações) | modelar o driver municipal e testar contra o WSDL local | transmitir sem contrato/credencial (D4/D29) |
| MOCs e pacotes NFCom/NF3e | iniciar a F18 com leiaute oficial | declarar cobertura sem implementação e teste |
| Cadeia ICP-Brasil (sha512 conferido) | validar cadeia em teste | instalar em trust store sem decisão de operação |
| CSRT (PR) e CSC (GO) | documentar o fluxo de obtenção | obter segredo: é emitido ao titular |
| WSDL de produção do DF-e | registrar a pesquisa | qualquer coisa: retornou **403** |
