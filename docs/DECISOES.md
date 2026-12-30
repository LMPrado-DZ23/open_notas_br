# Decisões de arquitetura (ADRs)

Registro do que foi decidido, quando, por quê e o que foi descartado. O objetivo é
que a próxima pessoa não refaça a discussão — e saiba quando a decisão deixou de
valer.

---

## ADR-001 — v0.1 é auditoria offline, não emissão

**Data:** 2026-11-25
**Estado:** **substituída pela ADR-008** (2026-12-02) — mantida como histórico do porquê

**Contexto.** O repositório começa só com LICENSE. "Notas fiscais" admite dois
produtos muito diferentes: um emissor/transmissor (gera XML, assina, envia à
SEFAZ) ou um conferente (lê XML, aponta inconsistências).

**Decisão.** A v0.1 é conferente: lê NF-e, NFC-e e CT-e e produz relatório de
consistência. Nenhuma chamada de rede.

**Motivo.** Emissão e transmissão não são verificáveis sem certificado digital A1
e credenciamento na SEFAZ. Um emissor escrito sem esses meios seria uma pilha de
código não testável, cuja primeira execução real aconteceria na máquina de outra
pessoa — o pior lugar possível para descobrir erro de assinatura ou de envelope
SOAP. A auditoria offline é 100% testável hoje, resolve dor imediata de quem
recebe XML de terceiro e é o alicerce correto: as mesmas regras servem para
validar o XML que um emissor produzir depois.

**Consequências.**
- Positivo: núcleo sem dependências, testável, publicável de imediato.
- Positivo: a camada de transporte entra depois, ao lado do auditor, sem reescrever regra.
- Negativo: não é possível "emitir uma nota com o notasbr" ainda.
- Negativo: sem documento real, as fixtures são sintéticas — declarado em `ESCOPO.md`.

**Alternativas descartadas.**
- Emissor completo com mocks de SEFAZ: produziria confiança falsa.
- Editor visual de nota fiscal sem integração: escopo muito maior, nenhum ganho de verificação.

---

## ADR-002 — Python com núcleo em stdlib

**Data:** 2026-11-25
**Estado:** aceita

**Contexto.** O pedido deixou a stack a meu critério, com exigência de documentar.

**Decisão.** Python 3.10+, layout `src/`, núcleo **sem dependências externas**.
FastAPI e `signxml` entram como extras opcionais.

**Motivo.** O domínio é dominado por regras sobre árvore XML e aritmética decimal
— nada exige framework. `xml.etree`, `decimal` e `hashlib` da stdlib cobrem o
núcleo. Python é a linguagem em que integrações fiscais acontecem do lado de
quem recebe o XML (ERP, script de conciliação, notebook de conferência), e o
público que mais precisa desta ferramenta é justamente quem não vai montar um
projeto Node para conferir um arquivo.

**Consequências.**
- Positivo: `pip install` leve; roda em qualquer lugar com Python 3.10.
- Positivo: menos superfície de supply chain — argumento relevante para software fiscal.
- Negativo: `ElementTree` é mais lento que `lxml`; irrelevante para arquivos de dezenas de KB.
- Negativo: a verificação criptográfica depende de extra instalado.

**Alternativas descartadas.**
- Node/TypeScript: ecossistema fiscal brasileiro é mais fraco; exigiria dependências para XMLDSig.
- Next.js full-stack: o produto é uma verificação por arquivo, não uma aplicação de tela.

---

## ADR-003 — NFS-e fora da v0.1

**Data:** 2026-11-25
**Estado:** aceita

**Contexto.** O escopo pedido inclui NFS-e.

**Decisão.** NF-e (55), NFC-e (65), CT-e (57) e CT-e OS (67) são auditados. NFS-e
não, e o relatório declara isso em `limitacoes`.

**Motivo.** Não existe um layout de NFS-e: existem centenas de layouts municipais
e um padrão nacional em transição. Uma implementação parcial produziria falso
negativo em escala — exatamente o modo de falha mais perigoso em ferramenta de
conferência. E a chave de 44 dígitos não se aplica: `chave.py` recusa qualquer
outro formato em vez de adivinhar.

**Consequências.**
- Negativo: lacuna explícita no escopo pedido.
- Positivo: nenhuma regra "meia-boca" que aprove documento errado.
- Caminho: ao entrar, será um módulo de tipo próprio (`nfse`), com layout por
  município/versão, não um ajuste nas regras atuais.

---

## ADR-004 — Divergência de composição de `vNF` é informação, não erro

**Data:** 2026-11-25
**Estado:** aceita

**Contexto.** A fórmula de `vNF` (`vProd + frete + seg + outro + II + IPI - desc`
e variantes com ST, FCP, desoneração e IPI na base) muda por nota técnica.

**Decisão.** `TOTAL-COMPOSICAO-001` registra o delta como **informação**, com o
valor calculado e a diferença. Nunca reprova.

**Motivo.** Não tenho certeza suficiente para transformar essa comparação em
veredito para toda operação. Publicar o delta entrega o dado útil para quem
conhece a regra aplicável, sem reprovar documento legítimo. Reprovar legítimo é o
erro que mais rápido destrói confiança em ferramenta de conferência.

**Consequências.**
- Positivo: zero falso positivo nessa dimensão.
- Negativo: exige leitura humana; não protege automaticamente contra erro de total.
- Revisão: quando houver base de casos reais, promover para erro com a fórmula
  correta por versão de layout e por indicador de operação.

---

## ADR-005 — Segurança do parse: recusar `DOCTYPE`

**Data:** 2026-11-25
**Estado:** aceita

**Contexto.** `xml.etree.ElementTree` não resolve entidade externa, mas é exposto
a expansão de entidade interna ("billion laughs"). A alternativa canônica seria
depender de `defusedxml`.

**Decisão.** `parse_seguro` recusa qualquer documento contendo `<!DOCTYPE` ou
`<!ENTITY`, antes do parse. Limite de tamanho de 20 MiB por padrão.

**Motivo.** XML fiscal não usa DTD. Recusar elimina a classe de ataque inteira sem
adicionar dependência ao núcleo, e o comportamento é determinístico e testável —
diferente de confiar em configuração padrão de parser.

**Consequências.**
- Positivo: sem dependência, sem configuração, testado.
- Negativo: um XML legítimo com DTD (improvável no domínio) seria recusado. A
  mensagem de erro explica o motivo e o comando alternativo.

---

## ADR-006 — Relatório expõe CNPJ/CPF sem mascarar

**Data:** 2026-11-25
**Estado:** aceita, com ressalva

**Contexto.** O relatório poderia mascarar documentos para reduzir exposição de PII.

**Decisão.** Emitente e destinatário vêm com CNPJ/CPF completo. O README classifica
o relatório como dado pessoal e o `.gitignore` bloqueia `*.xml`.

**Motivo.** A chave de acesso — que é o identificador central do relatório — **já
contém o CNPJ do emitente** em texto claro. Mascarar o campo `emitente.cnpj`
enquanto `documento.chave` expõe os mesmos 14 dígitos seria teatro de segurança,
não redução de risco. Existe `cadastros.mascarar()` para quem for logar.

**Ressalva.** Isso obriga o consumidor a tratar o JSON como sensível. Se o uso
virar multiusuário ou log centralizado, a decisão precisa ser revista — e aí
mascarar a chave também, não só os campos.

---

## ADR-007 — Falha de regra é erro de auditoria

**Data:** 2026-11-25
**Estado:** aceita

**Decisão.** Exceção dentro de uma regra é capturada e convertida em achado
`MOTOR-001`, severidade **erro**, com o tipo da exceção. A auditoria continua.

**Motivo.** A alternativa (deixar propagar) interrompe o lote; a alternativa
pior (ignorar) produz "aprovado" sem a checagem. Converter em erro mantém o
processo rodando e torna o defeito visível com o nome da regra.

---

## ADR-008 — A plataforma emite e transmite; a ADR-001 está substituída

**Data:** 2026-12-02
**Estado:** aceita — **substitui a ADR-001**
**Substitui:** ADR-001 ("v0.1 é auditoria offline, não emissão")

**Contexto.** A ADR-001 decidiu, em 2026-11-25, que o produto seria um **conferente offline** de XML de
terceiros, porque emitir e transmitir não seria verificável sem certificado A1 e credenciamento. Desde
então o repositório passou de conferente a emissor: NFS-e nacional com autorização real em Produção
Restrita, NF-e/CT-e/MDF-e gerando e assinando XML validado em XSD, cofre de certificados, worker/DLQ,
webhooks assinados, catálogo de erros e idempotência concorrente. A premissa da ADR-001 caiu por dois
motivos: (a) existe certificado do dono e existe um caminho de homologação exercitado; (b) a maior parte
do pipeline é testável sem rede, com XSD oficial, transporte falso e respostas reais de leiaute.

**Decisão.** O produto é uma **plataforma fiscal própria, multiempresa e comercializável**, que gera,
valida, assina, **transmite**, consulta, registra eventos, armazena e administra documentos fiscais
eletrônicos diretamente com os autorizadores oficiais. Transmissão, eventos, contingência, NFC-e, motor
tributário, painel web, SaaS e os documentos de expansão (NFCom, NF3e, BP-e, NFAg, CT-e OS) passam a ser
**escopo**, não escopo negativo. O núcleo de auditoria XML (`src/notasbr`) continua existindo e continua
sendo usado — como validador do XML que a plataforma produz.

**Motivo.** O objetivo do dono mudou de "não depender de intermediário para *conferir*" para "não depender
de intermediário para *emitir*". Manter a ADR-001 vigente faria o planejamento tratar transmissão como
proibida, quando ela é a entrega central. Preservar o que existe é obrigatório, mas preservar uma decisão
que contradiz o objetivo seria usar documentação para impedir o produto.

**Consequências.**
- Positivo: o mapa de fases (F0–F18) passa a ter base documental; transmissão deixa de ser "fora de escopo".
- Positivo: o que já funciona (NFS-e nacional, geração/assinatura, cofre, idempotência) é **reaproveitado**,
  não reescrito.
- Negativo: capacity ausente (NFC-e, eventos, contingência) deixa de poder ser rotulada como "bloqueio
  externo". Falta de código é `NOT_STARTED` com dependência `NONE`.
- Negativo: aumenta a superfície de segurança e a exigência de homologação — tratadas em F7 e F17.
- Invariante mantida: **nenhuma transmissão em produção (`tpAmb=1`) sem autorização escrita do dono**, por
  emitente e por operação (A6). A mudança de escopo não afrouxa essa trava.

**Alternativas descartadas.**
- Manter a ADR-001 e tratar transmissão como "extensão opcional": contradiz o objetivo e faria cada fase
  reabrir a mesma discussão.
- Recomeçar o repositório como emissor do zero: descartaria NFS-e nacional já autorizada, cofre, XSDs,
  idempotência e 2.677 testes — violaria a regra de preservação (A2).
- Emitir só via intermediário: é exatamente a dependência que o projeto existe para eliminar.

---


## ADR-009 — Arredondamento de tributo: 2 casas por leiaute, modo por decisão documentada

**Data:** 2026-12-03 · **Status:** aceita

**Contexto.** O cálculo de tributo precisa fechar no centavo, e "arredondamento" é onde centavo some. Duas
coisas diferentes estavam sendo tratadas como uma:

- **quantas casas** — o leiaute da NF-e 4.00 diz: campos de valor têm 2 decimais. Isso é fonte, não escolha;
- **qual modo** — o leiaute fixa as casas, mas **não** prescreve `ROUND_HALF_UP`, `ROUND_HALF_EVEN` nem
  truncamento. Escolher sem dizer é o pior dos três caminhos.

**Decisão.** Adotamos `ROUND_HALF_UP` (arredondamento comercial) em `app/tributario/calculo.py`, e o resultado
carrega a declaração: `MemoriaDeCalculo` expõe `casas`, `modo`, `fonte_casas` e `fonte_modo`. A alíquota é
**percentual** e a conversão para fração acontece dentro da função — alíquota em fração (0,18) e percentual (18)
é a confusão que produz nota 100× errada.

**Consequências.** (a) quem audita vê o critério no resultado, não no código-fonte; (b) mudar o modo é mudança
de ADR, não de parâmetro escondido; (c) valores já emitidos continuam explicáveis pela memória gravada com eles.

**O que esta ADR não faz.** Não define alíquota. Alíquota é legislação estadual/municipal, por produto e
benefício; enquanto não estiver em `sources/`, o sistema não a inventa (A4).


## ADR-010 — O motor fiscal é embutido no DZ23, API-first (Adendo 2)

**Data:** 2026-12-03 · **Status:** aceita · **Substitui parcialmente:** a leitura de que este produto teria
frontend próprio como entrega primária.

**Contexto.** O DZ23 será um ERP completo (modelo Conta Azul) e precisa de um motor fiscal que rode por trás.
Construir duas interfaces para o mesmo motor — uma do ERP e outra deste repositório — duplicaria tela, cadastro e
manutenção, e criaria duas verdades sobre o mesmo documento fiscal.

**Decisão.** Este repositório é o **motor fiscal**, consumido por API. O DZ23 é dono de telas, clientes,
produtos, vendas, financeiro, cobrança, tela do contador e app. O motor é dono de cofre de certificados, séries
e numeração, motor tributário, geração/assinatura/validação/transmissão, eventos, contingência, notas recebidas,
representações (DANFE/DACTE/DAMDFE/DANFSe), armazenamento fiscal e regras por UF/município.

**Consequências.**
- Positivo: uma interface só, uma verdade só sobre o documento; o esforço vai para o que o ERP consome.
- Positivo: **sem cadastro mestre duplicado** — o DZ23 envia os dados em cada emissão e o motor guarda o
  snapshot fiscal do emitido.
- Negativo: F8, telas da F14, F21 (tela), F22, editor visual da F20 e páginas públicas da F25 **saem da fila do
  motor**; ficam registradas como adiadas, não como dívida técnica.
- Negativo: o motor precisa de contrato estável e testado (SDK TypeScript) porque agora tem **um** consumidor
  crítico e ele não pode quebrar a cada PR.
- F24 (cobrança dos clientes dos nossos clientes) **sai do motor**: vira funcionalidade do DZ23, e o motor expõe
  só o gatilho "pagamento confirmado → emitir".

**Alternativas descartadas.**
- Manter painel próprio como entrega: duplica o que o ERP vai fazer melhor e desvia esforço do backend fiscal.
- Embutir o motor dentro do DZ23 como biblioteca: acoplaria o ciclo fiscal ao ciclo do ERP, e o motor precisa
  sobreviver a mudanças de produto do ERP.


## ADR-011 — FastAPI fixado em versão exata por causa do contrato OpenAPI versionado

**Data:** 2026-12-03 · **Status:** aceita

**Contexto.** O repositório versiona `openapi.json` e o gate compara com o que é gerado. O CI instalou
`fastapi 0.165.1` enquanto o ambiente local tinha `0.165.0`, e **um patch mudou o schema** `HTTPValidationError`
/ `ValidationError`. Resultado: PR verde local e vermelho no CI, com a mensagem "openapi.json divergiu nos
schemas". O código estava certo; a dependência é que não era reproduzível.

**Decisão.** `fastapi` fica em versão **exata** (`==`) no extra `app`. A mesma lógica vale para qualquer
dependência cujo comportamento apareça no contrato versionado.

**Consequências.**
- Positivo: o teste de contrato volta a significar algo — se ele falha, é o nosso código que mudou.
- Positivo: subir versão vira PR explícito, com `openapi.json` regenerado e diff revisado; um patch que quebre
  schema aparece como mudança visível, não como falha intermitente.
- Negativo: atualização deixa de ser automática; correção de segurança exige PR — custo aceito para um contrato
  que o DZ23 consome.

**Alternativas descartadas.**
- Ignorar `components` no teste: enfraqueceria o contrato justamente onde ele protege o cliente.
- Deixar `>=` e regenerar no CI: o arquivo versionado perderia sentido (seria sempre "o que o CI gerou hoje").


## ADR-012 — Webhooks no padrão Standard Webhooks, com o formato próprio em depreciação

**Data:** 2026-12-03 · **Status:** aceita

**Contexto.** O formato de assinatura em uso foi **inventado aqui** (`X-Notasbr-Signature: t=...,v1=<hmac-hex>`,
mensagem `"{t}.{corpo}"`) e estava marcado como `[INFERIDO]` no próprio módulo. Funciona, mas obriga cada
integrador a escrever e manter o próprio verificador — e verificação de assinatura é justamente onde um erro
passa despercebido até alguém forjar um evento.

**Decisão.** Adotamos o **Standard Webhooks**: `webhook-id`/`webhook-timestamp`/`webhook-signature`, mensagem
`"{id}.{timestamp}.{corpo}"`, assinatura `v1,<base64>`, segredo `whsec_<base64>`, tolerância de 300s e rotação
com **janela de 72h** assinando com os dois segredos.

Durante a transição o POST leva **os dois conjuntos de cabeçalhos**, e o legado será removido quando o DZ23
migrar. `docs/WEBHOOKS.md` é o contrato publicado, com exemplo de verificação em Python sem biblioteca.

**Consequências.**
- Positivo: bibliotecas existentes verificam sem código nosso; menos chance de integração insegura.
- Positivo: rotação deixa de derrubar a integração (72h de convivência) e o segredo antigo não fica válido para
  sempre.
- Negativo: dois formatos durante a transição; o legado precisa ser removido com data, não esquecido.
- Invariante: **o segredo continua no cofre**, e o cabeçalho guardado na entrega passa a ser a assinatura do
  padrão — o valor legado não é persistido.

**Alternativas descartadas.**
- Só o formato próprio: mantém o custo de integração e o risco de verificador errado em cada cliente.
- Trocar sem convivência: quebraria o DZ23 no minuto do deploy.

## ADRs da plataforma (`docs/adr/`)

A série acima (ADR-001 a ADR-007) é do **núcleo de auditoria XML** (`src/notasbr`) e usa numeração
`ADR-NNN`. A partir de 2026-11-26 existe uma segunda série, em `docs/adr/`, para decisões da
**plataforma** (API/worker/infra), numerada com quatro dígitos. Conviver com as duas numerações é
deliberado — renumerar ADR aceita reescreveria histórico — mas é preciso saber qual é qual:

| ADR | Título | Data | Estado |
|---|---|---|---|
| [`0001-admin-auth`](adr/0001-admin-auth.md) | Auth mínima de admin para replay de DLQ | 2026-11-26 | aceita e implementada |
| [`0002-dependencias`](adr/0002-dependencias.md) | `pip check` agora; `pip-audit` com gatilho | 2026-11-26 | aceita e implementada |
| [`0005-titularidade-e-representacao`](adr/0005-titularidade-e-representacao.md) | Representação por procuração bloqueada até fonte oficial; titular ≠ contribuinte | 2026-11-27 | aceita |
| [`0003-traces`](adr/0003-traces.md) | Rastreamento OpenTelemetry opcional, por OTLP, desligado por padrão | 2026-11-27, revista 2026-12-17 | aceita |
| [`0006-sast-sbom`](adr/0006-sast-sbom.md) | SAST (bandit) no gate; pip-audit e SBOM no CI | 2026-12-02 | aceita e implementada |
| [`0007-nfce-recibo-local`](adr/0007-nfce-recibo-local.md) | Recibo assíncrono NFC-e como estado local isolado | 2026-12-05 | aceita para a fatia M1-NFCe-6, sem transmissão oficial |
| [`0008-dsh-auditoria-d1-d9`](adr/0008-dsh-auditoria-d1-d9.md) | Auditoria independente DSH D1–D9 | 2026-12-05 | parcialmente aceita |
| [`0009-nfce-cancelamento-ator-origem`](adr/0009-nfce-cancelamento-ator-origem.md) | Proveniência da intenção local de cancelamento NFC-e | 2026-12-05 | aceita para a fatia D5, sem transmissão oficial |
| [`0010-sequencia-eventos-nfe`](adr/0010-sequencia-eventos-nfe.md) | Sequência do XML e serialização dos eventos NF-e | 2026-12-05 | aceita |
| [`0011-inutilizacao-concorrencia`](adr/0011-inutilizacao-concorrencia.md) | Serialização da inutilização de faixa | 2026-12-05 | aceita |
| [`0012-conflito-cancelamento-nfce-409`](adr/0012-conflito-cancelamento-nfce-409.md) | Conflito de justificativa no cancelamento NFC-e | 2026-12-05 | aceita |
| [`0013-parser-xml-fiscal-endurecido`](adr/0013-parser-xml-fiscal-endurecido.md) | Parser XML fiscal endurecido | 2026-12-05 | parcial |
| [`0014-contrato-v2-dz23`](adr/0014-contrato-v2-dz23.md) | Contrato v2 do DZ23: tributos prontos, referência idempotente e estado com prova | 2026-12-10 | aceita (entrega P0: NF-e e NFC-e) |
| [`0015-multiconsumidor`](adr/0015-multiconsumidor.md) | Consumidor acima do tenant, vínculo autorizado e expand-contract; cota, webhook e isolamento por consumidor | 2026-12-13 | aceita (primeira e segunda fatias do E10) |
| [`0016-venda-preflight-responsavel-tecnico`](adr/0016-venda-preflight-responsavel-tecnico.md) | Venda → documento por regra da empresa, preflight por UF/município e infRespTec com CSRT no cofre | 2026-12-13 | aceita (V7 §10.2, §10.3 e §10.10) |
| [`0017-nfse-leiaute-102-transicao`](adr/0017-nfse-leiaute-102-transicao.md) | NFS-e nacional: leiaute 1.02 por envio (endpoints v2 em produção), 1.01 só como escolha explícita na transição; Release 4 pendente de XSD | 2026-12-14 | aceita |
| [`0018-teste-de-propriedade-hypothesis`](adr/0018-teste-de-propriedade-hypothesis.md) | Teste de propriedade e fuzz com `hypothesis` (dev), perfil `ci` determinístico e perfil `longo` manual | 2026-12-15 | aceita |
| [`0025-exportacao-lote-acesso-delegado`](adr/0025-exportacao-lote-acesso-delegado.md) | Exportação de XML em lote e acesso delegado | 2026-12-15 | aceita |
| [`0019-nfcom-substituicao-e-ajuste`](adr/0019-nfcom-substituicao-e-ajuste.md) | NFCom: substituição, ajuste, cancelamento com prova e eventos do Simples Nacional | 2026-12-15 | aceita |
| [`0030-dce-pacote-xsd-emissor-e-responsabilidade`](adr/0030-dce-pacote-xsd-emissor-e-responsabilidade.md) | DC-e: pacote de XSD vigente, quem emite e quem responde pela declaração | 2026-12-15 | aceita |
| [`0035-nfag-nfgas-pacotes-e-vigencia`](adr/0035-nfag-nfgas-pacotes-e-vigencia.md) | NFAg e NFGás: PL NT2026.004 RTC 1.02, regras por data, SVRS para as 27 UFs e núcleo comum dos DF-e da SVRS | 2026-12-15 | aceita e implementada |
| [`0040-cofre-cadeia-icp-brasil-e-revogacao`](adr/0040-cofre-cadeia-icp-brasil-e-revogacao.md) | Cofre do A1: cadeia ICP-Brasil com pacote oficial de hash conferido, revogação por LCR com proteção contra SSRF; indisponibilidade segue com aviso e trilha | 2026-12-15 | aceita (V7 §11) |
| [`0044-simples-nacional-completo`](adr/0044-simples-nacional-completo.md) | Simples Nacional completo: regras com vigência e fonte, receita segregada, arredondamento por tributo e o que segue recusado | 2026-12-17 | aceita (Emenda 03, A0) |
| [`0041-trilha-auditoria-encadeada`](adr/0041-trilha-auditoria-encadeada.md) | Trilha de auditoria encadeada por HMAC por tenant, marco para o legado, dado pessoal fora do HMAC (compromisso com sal) para a eliminação da LGPD | 2026-12-15 | aceita (V7 §11) |
| [`0042-conector-integra-contador`](adr/0042-conector-integra-contador.md) | Conector comum do Integra Contador (Serpro): autenticação, envelope, erros, cofre | 2026-12-13 | aceita; conector e PGDAS-D implementados em 2026-12-15 contra o simulador |
| [`0043-bpe-pacote-xsd-e-vigencias`](adr/0043-bpe-pacote-xsd-e-vigencias.md) | BP-e: pacote de XSD vigente e sobreposição das notas técnicas | 2026-12-15 | aceita |

Regra prática: decisão que muda **como o projeto é construído** (dependência, auth, observabilidade,
ferramenta) vai para `docs/adr/`. Decisão que muda **o que o núcleo afirma sobre um XML** fica aqui,
numerada como `ADR-NNN`.

atualizado por dsh em 2026-12-02

## ADR-013 — Autenticação administrativa substitui a ADR-0001 (2026-12-04)

**Status:** aceita · **Substitui:** ADR-0001 (autenticação administrativa estática) · **Origem:** F7

### Contexto

A ADR-0001 protegia as rotas administrativas com um token estático em variável de ambiente e, **fora de produção**,
deixava a rota aberta com um aviso em log. Isso significava: qualquer ambiente de homologação, demo ou
desenvolvimento esquecido sem `ADMIN_API_TOKEN` aceitava `POST /v1/tenants` de qualquer pessoa — criação de empresa
sem autenticação. Aviso em log não é controle; é registro de que o controle faltou.

### Decisão

Três caminhos, todos explícitos, em `app/api/admin_auth.py`:

| Caminho | Header | Quando vale |
|---|---|---|
| chave de admin | `X-Admin-Key` | `ADMIN_HABILITADO=true` **e** `ADMIN_API_KEY` definida; desligado → **404**, errado → **401** |
| token de bootstrap | `X-Admin-Token` | `ADMIN_API_TOKEN` definida; errado → **403** |
| aberto por flag | — | só com `ADMIN_BOOTSTRAP_ABERTO=true` **e sem** token configurado; cada uso emite aviso |

Sem nenhum deles: **404 em qualquer ambiente**. Não existe mais "fora de produção, passa".

O token de bootstrap **manda sobre a flag**: um ambiente com token configurado não fica aberto porque alguém esqueceu
`ADMIN_BOOTSTRAP_ABERTO=true` ligada.

### Consequências

- testes ligam a flag no `conftest` de forma visível — a decisão está escrita, não escondida;
- 404 quando desligado é intencional: quem não conhece a rota não descobre que ela existe pelo código de erro;
- rotação da chave/ token passa a ser operação de ambiente, como antes; RBAC granular e MFA continuam **pendentes**
  (F7), e estão registrados no checklist.

### Alternativas descartadas

- **manter aberto em dev com aviso** — foi a origem do problema;
- **exigir token em todo ambiente, inclusive teste** — obrigaria segredo em CI, e o ganho sobre a flag explícita é
  nenhum;
- **substituir por chave de API com escopo `admin`** — é o destino, mas exige modelagem de chave administrativa
  (tabela, rotação, auditoria) que pertence à F14; a flag explícita fecha o buraco **hoje**, sem inventar modelo.

## ADR-014 — MFA e RBAC são requisitos obrigatórios do produto (2026-12-04)

**Status:** aceita · **Origem:** Adendo F7 do proprietário · **Substitui a parte de F7 da ADR-013** · **Ajustada pela ADR-015:** MFA interativo não é do motor; o motor valida token e evidência de MFA

### Contexto

A ADR-013 fechou a porta aberta da autenticação administrativa, mas deixou MFA e RBAC como "pendentes de decisão".
O proprietário decidiu: **são requisitos obrigatórios**, não opções. Esta ADR registra a decisão e o desenho que ela
impõe, para que a implementação não invente escopo nem espere nova autorização.

### Decisão

1. **MFA obrigatório** para administradores, gestores fiscais e qualquer usuário com permissão crítica. Fatores:
   TOTP, WebAuthn/passkeys e códigos de recuperação de uso único. **Sem bypass permanente.**
2. **Integrações máquina a máquina não fazem MFA interativo**: usam credencial de serviço com escopo, rotação e
   controles próprios. Aplicar MFA a um robô empurraria o segredo para o código do cliente — pior.
3. **RBAC granular** por tenant, empresa, estabelecimento, usuário, documento, operação, recurso, ambiente e
   integração, com **deny-by-default** e mínimo privilégio. Perfis iniciais: `SUPER_ADMIN`, `TENANT_ADMIN`,
   `FISCAL_MANAGER`, `FISCAL_OPERATOR`, `ACCOUNTANT`, `FINANCE`, `AUDITOR`, `SUPPORT`, `PDV_OPERATOR`,
   `PRIVACY_OFFICER`, `API_SERVICE`, além de perfis personalizados.
4. **Autorização só no backend**, inclusive workers, filas, storage e APIs. Nada de "o frontend esconde o botão".
5. **Identidade individual auditável** substitui o token estático da ADR-0001 nas operações de plataforma
   (reprocessamento, DLQ, administração). A chave de admin sobrevive só como **break-glass** documentado.
6. **Cofre de certificados**: nenhuma interface administrativa exporta chave privada de cliente; operações
   criptográficas separadas da administração; acesso excepcional auditado; KMS/HSM avaliado e registrado.
7. **Retenção e LGPD** passam a usar o motor versionado (`app/fiscal/retencao.py`), com piso legal que configuração
   administrativa **não** reduz, legal hold e revisão fiscal obrigatória quando o prazo não for determinável.

### Consequências

- o modelo de dados ganha usuários, papéis, permissões, autenticadores e sessões — migrations próprias, reservadas;
- toda rota nova precisa de teste de autorização **e** de escalonamento (horizontal e vertical), não só de IDOR;
- o contrato `/v1` com DZ23/Brizu é preservado: as chaves de API continuam valendo, com escopo e migração
  controlada das credenciais legadas — sem criar acesso irrestrito novo;
- MFA e RBAC **não** são considerados concluídos por existir schema ou endpoint: exigem fluxo real e teste.

### Alternativas descartadas

- **MFA opcional por tenant** — transformaria o requisito em sugestão;
- **RBAC em middleware só de rota** — worker e fila ficariam fora do controle, e é justamente onde ninguém olha;
- **migrar tudo de uma vez para usuários** — quebraria o contrato com DZ23/Brizu; a migração é controlada, com as
  chaves legadas mantidas e escopo reduzido ao necessário.

## ADR-015 — O motor é infraestrutura fiscal; frontend e billing saem do escopo (2026-12-04)

**Status:** aceita · **Origem:** correção de escopo do proprietário · **Ajusta:** ADR-014

### Contexto

A ADR-014 tratou MFA e RBAC como requisitos do produto e, no texto, deixou aberta a hipótese de que o motor teria
telas próprias (TOTP/WebAuthn, painel). O proprietário corrigiu o escopo de forma definitiva: **o Open Notas BR é o
motor fiscal centralizado**, não uma plataforma SaaS com frontend. As telas pertencem aos consumidores — DZ23 Core,
DZ23 Barber, DZ23 Beleza, Brizu, outros projetos DZ23 e sistemas externos.

### Decisão

**Fica no escopo (integralmente):** motor fiscal e tributário, backend, banco, API REST, OpenAPI, SDKs, webhooks,
multiempresa/multitenancy, certificados, emissão/transmissão/consulta/eventos, contingência, filas e workers,
segurança, RBAC e autorização granular **no backend**, escopos de API, credenciais máquina a máquina, LGPD, retenção
fiscal, auditoria, infraestrutura (Docker ARM64/AMD64, Coolify), backups e recuperação, monitoramento, testes,
homologação oficial.

**Sai do escopo:** frontend próprio, dashboard, painel administrativo/empresarial web, tela de login, cadastro visual
de usuários, gestão comercial SaaS, billing e assinaturas, onboarding visual e **telas de TOTP/WebAuthn**.

**Consequência para o MFA:** o motor **não coleta fator**. Ele:
- autentica serviços com credencial própria (API key com escopo, rotação e revogação);
- **valida token de identidade** quando a operação é humana: issuer, audience, assinatura, expiração e claims;
- exige **evidência confiável de MFA/reautenticação** (`amr`/`acr` do provedor) para operações humanas críticas: dois
  fatores de tipos diferentes (RFC 8176) ou `acr` cadastrado em `OIDC_ACR_MFA`, sempre com `auth_time` recente;
- nunca aceita cabeçalho arbitrário do frontend como identidade ou tenant;
- registra **quem** (usuário do provedor) e **qual serviço** fez a operação, na auditoria.

**Administração centralizada:** toda função administrativa necessária aos painéis master dos DZ23 existe **por API**
(provisionamento, configuração fiscal, limites e cotas, monitoramento, auditoria). Sem interface gráfica aqui.

### Roadmap

- **F8** (painel web) sai: os **endpoints** que ele exigiria continuam em F12/F14;
- **F14** vira "administração centralizada por API", sem billing/assinaturas;
- **F7** passa a exigir validação de token e evidência de MFA, não telas de fator.

### Alternativas descartadas

- **manter painel mínimo** — duplicaria UI e divergiria do DZ23;
- **MFA no motor com telas próprias** — põe o segredo do usuário em um serviço que não é provedor de identidade;
- **remover administração** — os painéis master precisam administrar o motor; administração fica, por API.

## ADR-016 — Representação por procuração deixa de ser escopo negativo (2026-12-04)

**Status:** aceita · **Revoga a parte da ADR-0005** que excluía representação por procuração

### Contexto

A ADR-0005 excluiu "emitir por terceiro com certificado de outrem" porque não havia fonte oficial que definisse a
titularidade — sem isso, seria risco jurídico, não funcionalidade. O Guia do Emissor Público Nacional NFS-e **v1.4
(24/11/2026)**, seção 11.1.1, agora documenta o contrário:

> "Uma vez concedida a procuração, o procurador poderá atuar em nome do outorgante […] utilizar os serviços da NFS-e
> por meio das integrações via API (emissão e distribuição), conforme previsto na documentação técnica."

Fonte registrada em `sources/manifest.yaml` (`F-NFSE-GUIA-PROCURACAO-1.4`, sha256 conferido).

### Decisão

1. O modelo passa a distinguir **outorgante** (quem responde pelo documento) de **titular do certificado** (quem
   assina). Hoje os dois são o mesmo CNPJ por construção; isso deixa de ser premissa.
2. A representação será implementada por **procuração eletrônica** concedida no Portal de Serviços da RFB. Não
   inventamos fluxo de concessão: o motor **verifica** e **registra** a procuração, e emite no CNPJ do outorgante.
3. **O código `00233` não foi confirmado.** O guia descreve o serviço e o uso por API, mas não exibe o código
   numérico. Ele fica registrado como **informação do proprietário** e **não** vira constante no código enquanto não
   aparecer em documento que o exiba (A4). A implementação não depende dele: usa o serviço da NFS-e já configurado.
4. Até a verificação de procuração existir, emitir em CNPJ diferente do certificado continua **recusado** — a
   permissão nova não abre porta que o controle ainda não fecha.

### Consequências

- `docs/ESCOPO-NEGATIVO.md` atualizado: o item sai da lista de exclusões;
- o modelo de NFS-e ganha outorgante e vínculo de procuração (migration própria, quando implementado);
- auditoria passa a registrar **quem assinou** e **por quem**;
- teste de escalonamento: procuração vencida ou revogada não pode emitir.

### Alternativas descartadas

- **manter a exclusão** — contradiz a documentação oficial que o proprietário enviou;
- **usar `00233` sem confirmação** — violaria A4 e criaria uma constante que ninguém consegue rastrear;
- **liberar por flag** — flag não é verificação de procuração.

## ADR-017 — Cálculo por regime (Lucro Presumido e Lucro Real): o que o motor decide e o que ele pede (2026-12-13)

Status: aceita. Código: `app/tributario/regimes.py`, rota `POST /v1/tributario/regime/calcular` (E11).

### Contexto

A matriz tem 48 células "cálculo tributário" (regime x tributo). A regra A4 proíbe inventar alíquota ou benefício,
e quatro pontos da lei admitem mais de uma leitura ou dependem de dado que só o contribuinte tem. Cada um vira
entrada explícita ou pendência, nunca escolha silenciosa do motor.

### Decisão

1. **Arredondamento**: 2 casas (TDec_1302), empate para o par (ABNT NBR 5891), cada valor sobre a base já
   arredondada. É a regra da conferência do `/v2` (`nbr5891-half-even-v1`); com o `ROUND_HALF_UP` do ADR-009 um
   grupo devolvido pelo cálculo seria recusado pelo próprio `/v2` no empate. O ADR-009 continua valendo para
   `POST /v1/tributario/calcular` (aritmética avulsa).
2. **DIFAL**: o Convênio ICMS 236/2021 (cl. 2ª, §1º) fala em base única; a LC 87/1996 (art. 13, IX, b, e §6º, II,
   redação da LC 190/2022) manda usar a alíquota interna para a base do destino (base dupla). A UF decide pela lei
   dela; o pedido traz `difal.metodo`. Sem método, `pendente`. Na base dupla o FCP do destino entra na alíquota do
   gross-up (Convênio 236/2021, cl. 2ª, §4º). Redução de base no DIFAL fica pendente (Convênio 153/2015 fora das
   fontes). Partilha 100% ao destino (EC 87/2015, ADCT art. 99, V).
3. **PIS/COFINS**: padrões legais por regime (Presumido cumulativo 0,65%/3%; Real não cumulativo 1,65%/7,6%),
   alíquota informada prevalece. No não cumulativo o ICMS da operação sai da base por lei (art. 1º, §3º, XIV). No
   cumulativo a Lei 9.718/1998 não lista essa exclusão; ela vem de decisão judicial sem fonte versionada, então
   `pis_cofins.excluir_icms` é obrigatório (sem ele, `pendente`).
4. **IPI com desconto**: o RIPI (art. 190, §3º) diz que o desconto não se deduz; a validade desse texto não tem
   fonte versionada. Com desconto e sem `ipi.base`, o IPI fica `pendente`.
5. **Simples Nacional e MEI** não passam por esta rota: o Simples tem a prévia do DAS (`/simples/previa`); o MEI
   recolhe valor fixo e é isento de IPI, PIS e COFINS (LC 123/2006, art. 18-A, §3º, V e VI). Erro estável
   `TRIBUTO_NAO_SUPORTADO`.

### Consequências

- 16 células de Lucro Presumido e Lucro Real (ICMS, ICMS-ST, FCP, DIFAL, IPI, PIS, COFINS, ISS) e 5 do Simples
  (parcela no DAS) passam a `IMPLEMENTED` + `TESTED_INTEGRATION`; 5 do MEI ficam `NOT_APPLICABLE` com fonte;
- os grupos devolvidos em `grupos_nfe` são emitidos pelo `/v2` em simulação nos testes, e o XSD 4.00 os aceita;
- percentual de FCP zero não vai para o XML (MOC N18-10 e N23b, regras 880 e 881): a memória mostra o zero.

### Alternativas descartadas

- **escolher base única ou dupla por UF** — exigiria tabela de lei estadual que não está nas fontes;
- **excluir o ICMS da base do cumulativo por padrão** — seria regra sem fonte versionada;
- **deduzir o desconto do IPI** — contradiz o texto do RIPI que está nas fontes.

## ADR-018 — Simples e MEI fora do DAS, FECOP, IBS/CBS/IS por item (2026-12-13)

Status: aceita. Código: `app/tributario/regimes.py`, `app/tributario/reforma.py`, rota
`POST /v1/tributario/regime/calcular` (E11, lote 2). Estende o ADR-017.

### Contexto

Das 48 células regime x tributo, 22 seguiam sem classificação: FECOP nos quatro regimes, ICMS-ST/DIFAL/FCP do
Simples e do MEI, e CBS/IBS/IS nos quatro regimes. A regra continua: sem número de lei, `pendente` com a fonte que
falta; sem incidência por lei, `nao_aplicavel` com o dispositivo.

### Decisão

1. **Simples, ICMS-ST**: fórmula da Resolução CGSN 140/2018, art. 28, §3º — [base x (1 + MVA) x alíquota interna] -
   dedução pela alíquota interna ou interestadual sobre a operação própria (§2º, II). Sem linha de ICMS próprio (vai
   no DAS). Redução de base não está na fórmula: `pendente`. CSOSN 201 ou 202 pelo fato `simples.permite_credito`
   (LC 123/2006, art. 23); o crédito (pCredSN) sai como linha `CREDITO_ICMS_SN`.
2. **Simples, FCP**: só o FCP-ST e o FCP do destino na entrada. O FCP próprio segue o ICMS no DAS e o grupo ICMSSN
   não o tem: pedir FCP sem ST, ou com `fcp.aliquota`, é `PEDIDO_INVALIDO` (`FCP_PROPRIO_DO_SIMPLES_NO_DAS`).
3. **DIFAL do Simples e do MEI**: a norma mantém fora do DAS só o da aquisição de outra UF (art. 5º, XII, h; o MEI
   pelo art. 103, §2º). Nova hipótese `difal.hipotese = entrada_de_outra_uf` (vale para todo regime; no regular, LC
   87/1996, art. 12, XV). A venda do optante a não contribuinte não está no art. 5º, XII: `pendente`. Na entrada, FCP
   do destino com base dupla fica `pendente` (o Convênio 236/2021, cl. 2ª, §4º, é da venda a não contribuinte).
4. **MEI**: ICMS-ST `NOT_APPLICABLE` (art. 103, V: o MEI não é substituto); FCP pedido sozinho é recusa estável (o
   do destino sai com o DIFAL); IBS e CBS `nao_aplicavel` (2026: LC 214/2025, art. 348, III, c; 2027 em diante:
   valor fixo do art. 18-A, §3º, V, d, da LC 123 na redação do art. 517 da LC 214).
5. **FECOP**: é o fundo estadual do ADCT, art. 82 (EC 31/2000), com esse nome no Ceará (LC CE 37/2003 na redação da
   LC CE 76/2009); o leiaute tem um grupo só de fundo de combate à pobreza (NT 2016.002). Fecha pela mesma rota do
   FCP, com teste próprio e as fontes na memória.
6. **IBS e CBS**: alíquotas só onde a LC 214 dá número (2026: IBS 0,1% estadual, art. 343, CBS 0,9%, art. 346;
   2027-2028: IBS 0,05% + 0,05%, art. 344). CBS de 2027-2028 só com a alíquota informada (art. 347); 2029 em diante
   `pendente` (art. 18, §8º). Base do art. 12 menos os tributos da UB16-10 da NT 2025.002 calculados no pedido; o
   não pedido segue o item 9. CST 000 / cClassTrib 000001 pela tabela da IT 2025.002
   v1.71. IBS sem CBS (ou o contrário) é recusa: o grupo gIBSCBS leva os dois. Simples em 2027: regime regular se
   `ibs_cbs.simples_regime_regular` (art. 41, §3º); no DAS, `pendente` até a partilha dos Anexos XVIII a XXII.
7. **IS**: sempre `pendente` (alíquotas de lei ordinária, arts. 419, 421 e 422).
8. **Correção**: `app/tributario/reforma.py` citava o art. 294, III (que é do TEF, futebol) para o IBS de 2029-2032 e
   dizia que 2026 não tinha IBS. Passa a seguir os arts. 343 e 344; de 2029 em diante, recusa declarada.
9. **Dedutível não pedido não é zero** (contraprova do Codex): a LC 214/2025, art. 12, §2º, V, tira da base "o
   montante incidente na operação" do ICMS, do ISS, do PIS e da COFINS, e a UB16-10 subtrai vICMS, vFCP,
   vICMSUFDest, vFCPUFDest, vPIS, vCOFINS e vISSQN. A primeira versão calculava com a base cheia quando um deles
   não era pedido, e só a memória avisava. Agora cada dedutível sem linha no pedido precisa de um destes
   fundamentos, nesta ordem, e a memória registra qual foi usado:
   - **regime**: no Simples, ICMS, FCP próprio, PIS, COFINS e ISS vão no DAS, que incide sobre a receita bruta do
     mês (LC 123/2006, art. 13 e art. 18, §3º): não há montante incidente na operação;
   - **operação**: o item da NF-e tem ICMS ou ISSQN, não os dois (MOC 7.0, Anexo I, grupo U01): com tributo de
     mercadoria pedido o ISS não incide, e com ISS pedido o ICMS, o FCP e o DIFAL não incidem; com ICMS-ST o
     DIFAL não incide (NA01, regra 695); com DIFAL de venda o FCP próprio vai ao destino (N17c, regra 876). São as
     mesmas regras que já recusam essas combinações no pedido;
   - **declaração**: campo opcional `ibs_cbs.nao_incidentes` (ICMS, FCP, DIFAL, PIS, COFINS, ISS; DIFAL cobre o
     FCP do destino). Declarar e pedir o mesmo tributo é `PEDIDO_INVALIDO` (`NAO_INCIDENTE_PEDIDO`).
   Sem fundamento, IBS e CBS ficam `pendente` (`IBS_CBS_DEDUCAO_NAO_INFORMADA`), com a lista do que falta em
   `fonte_faltante`. `versao_regra` passa a `regimes-2026.12-v3`. Alternativa descartada: presumir não incidência
   pela ausência no pedido (é a falha apontada). Ponto aberto: a leitura do Simples (DAS sem montante por
   operação) é do motor sobre o art. 18, §3º; as orientações do CRT 1 virão em NT futura (NT 2025.002,
   cronograma) e podem mudá-la.

### Consequências

- 13 células passam a `IMPLEMENTED` + `TESTED_INTEGRATION`, 3 a `NOT_APPLICABLE` com fonte e 6 a
  `IMPLEMENTATION_PENDING` (Simples x CBS/IBS no DAS; IS nos quatro regimes);
- nova situação `nao_aplicavel` na memória; ela não anula `grupos_nfe` (só `pendente` anula);
- `versao_regra` passa a `regimes-2026.12-v2`.

## ADR-019 — Simples de 2027 (Anexos XVIII a XXII), Convênio 153/2015, grupo ISSQN e IS com a MP 1.399/2026 (2026-12-14)

Status: aceita. Código: `app/tributario/simples_previa.py`, `app/tributario/regimes.py`,
`scripts/extrair_simples_lc214.py`, rotas `POST /v1/tributario/simples/previa` e
`POST /v1/tributario/regime/calcular` (E11, lote 3). Estende o ADR-017 e o ADR-018 e fecha o ponto aberto do Simples
até onde há fonte.

### Contexto

Ficaram do lote 2: Simples x CBS/IBS pendente até a partilha dos Anexos XVIII a XXII; IS pendente nos quatro
regimes; redução de base no DIFAL pendente por falta do Convênio ICMS 153/2015; o grupo ISSQN não saía em
`grupos_nfe` (o item de serviço voltava sem ele, e o `/v2` não emitiria a nota). Pesquisa em fonte oficial em
2026-12-14; tudo o que foi baixado está em `sources/oficiais/motor-tributario-3-2026-12-14/` com sha256 no
manifesto.

### Decisão

1. **Simples de 2027 em diante**: a LC 214/2025 (art. 519 c/c art. 544, III) dá aos Anexos I a V da LC 123 a
   redação dos Anexos XVIII a XXII. O extrator lê o texto compilado versionado, descarta o riscado (a 3ª faixa do
   Anexo XX de 2027-2028 tinha CBS 16,42% na redação original, que somava 100,01; vale 16,41% da LC 227/2026) e
   grava uma tabela de alíquota por vigência (2027-2028; 2029 em diante) e uma partilha por vigência (2027-2028,
   2029, 2030, 2031, 2032 e 2033 em diante). A prévia escolhe a tabela pela competência; conta, arredondamento e
   maior resto não mudam. Célula vazia na 6ª faixa é recusa; ISS acima do teto do ano (5%; 4,5%, 4%, 3,5% e 3% de
   2029 a 2032, lidos da nota (*)) é recusa, como antes. A última tabela não tem data de fim:
   `vigencia_fim_exclusivo` passa a aceitar `null` (só nas competências de 2033 em diante, que antes eram recusa).
2. **Simples por item**: a "NT futura" do CRT 1 saiu (NT 2026.005 v1.01, portal da NF-e, 02/12/2026): grupo
   `gTribSN` do item com `pIBSSN`/`vIBSSN` e `pCBSSN`/`vCBSSN`. O valor parte da receita bruta atribuída ao item
   (`vRBSNitem`), calculada pelo CGIBS e pela RFB por algoritmo não publicado ("usarão os mesmos algoritmos").
   O motor não inventa esse rateio: por item, IBS e CBS do optante no DAS ficam `pendente` com essa fonte
   faltante; o valor do mês sai da prévia. Na matriz, a célula fica `IMPLEMENTED` (parcela no DAS, como ICMS e ISS
   do Simples) com dependência `FONTE_OFICIAL_INDISPONIVEL` e a pesquisa na nota.
3. **Imposto Seletivo**: não há lei ordinária (LC 214, arts. 419, 421 e 422). A Medida Provisória 1.399/2026
   (versionada) fixa as alíquotas de 2027 por fator sobre a TIPI, com efeitos a partir de 2/2/2027 (art. 19). Por
   majorar imposto do art. 153, VIII, só produz efeitos em 2027 se convertida em lei até 31/12/2026 (Constituição,
   art. 62, §2º); em 2026-12-14 estava na comissão mista. E o grupo IS da NF-e segue "Implementação Futura" na NT
   2025.002 v1.53. As quatro células ficam `IMPLEMENTATION_PENDING` com `FONTE_OFICIAL_INDISPONIVEL`; a memória
   cita a MP e o que falta. Reabrir quando houver lei de conversão e NT que ative o grupo IS.
4. **DIFAL com redução (Convênio ICMS 153/2015, CONFAZ, versionado)**: `difal.reducao_base_destino` (percentual da
   lei da UF de destino, informado) reduz a base do destino depois da base única ou dupla (cl. 1ª, §1º), com
   passo e fonte na memória; o grupo ICMSUFDest leva a base reduzida. Ficam pendentes, com a lei da UF como fonte
   faltante: redução na origem (cl. 1ª, §2º não fixa a base da diferença), redução com FCP do destino maior que
   zero (se a redução alcança o adicional do ADCT, art. 82, é lei da UF) e redução no DIFAL da entrada (o convênio
   é da venda a não contribuinte).
5. **Grupo ISSQN**: ISS calculado só vira grupo com `iss.municipio_fato_gerador` (cMunFG),
   `iss.item_lista_servico` (cListServ), `iss.exigibilidade` (indISS) e `iss.incentivo_fiscal` (indIncentivo),
   campos obrigatórios do grupo U01; sem eles, linha `GRUPO_ISSQN` pendente com a lista e `grupos_nfe` nulo. Antes o
   item de serviço voltava com `grupos_nfe` sem ISSQN, que o `/v2` não aceitaria como nota de serviço.
6. **Dívida do lote 2**: `regimes.NAO_INCIDENTES_DECLARAVEIS` é derivado de `_DEDUZIDOS_DA_BASE_IBS_CBS`; o
   `Literal` do modelo HTTP é conferido contra ele por teste (o OpenAPI mantém o enum).
7. **Teste diferencial (aceite E11 e)**: rodar `tributos-br/MotorTributarioNet` ou outra biblioteca de terceiro
   depende de autorização do dono; não foi baixado nem rodado. Pedido em `docs/DEPENDENCIAS-DO-DONO.md` (D32).

`versao_regra` passa a `regimes-2026.12-v4`.

### Consequências

- Simples x CBS e Simples x IBS passam a `IMPLEMENTED` + `TESTED_INTEGRATION` (com a dependência do item); IS
  continua pendente nos quatro regimes, agora com dependência nomeada;
- contrato aditivo: campos opcionais novos em `difal` e `iss`; `vigencia_fim_exclusivo` anulável só onde antes
  havia recusa; item de serviço sem os fatos do grupo deixa de devolver `grupos_nfe` incompleto;
- a imagem Docker leva a tabela extraída (lida em runtime).

### Alternativas descartadas

- **ratear o IBS/CBS do DAS pelo valor do item** para preencher o gTribSN: seria o algoritmo do fisco adivinhado;
- **aplicar a MP 1.399/2026 já**: a eficácia em 2027 depende da conversão, e o leiaute do IS não está ativo;
- **aplicar a redução do destino também ao FCP**: o convênio fala do ICMS; o adicional é da lei da UF.

## ADR-020 — PL 010i v1.02 e NT 2025.002-RTC v1.61: o que muda no contrato v2 (2026-12-14)

Status: aceita. Código: `app/contrato_v2/grupos.py`, `pedido.py`, `regras_rtc.py`, `app/nfe/totais.py`,
`app/nfe/eventos_rtc.py`, `app/danfe/a4.py`. Fontes: `docs/REFERENCIAS.md` §36.

### Contexto

A etapa 1 da NT 2025.002 v1.60 (produção em 14/12/2026) troca o schema da NF-e/NFC-e pelo PL 010i v1.02; as etapas
2 (22/03/2027) e 3 (26/04/2027) só ligam regras de validação. A v1.61 altera regras com aplicação imediata.

### Decisão

1. **Schema**: os XSD de NF-e e de eventos RTC passam a ser os bytes do PL 010i v1.02. Tudo o que o 010h aceitava o
   010i aceita, **exceto** `gTransfCred` sem `competApur`, que o 010i torna obrigatório. A mudança não aditiva é da NT:
   o pedido v2 ganha `gTransfCred.competApur` (opcional no modelo) e a falta volta `422 REGRA_LEIAUTE` com o caminho
   da tag, conferida pelo XSD.
2. **Campos aditivos** no pedido v2: `itens[].nDPI`, `itens[].indBemMovelUsado` (1 a 3), `itens[].vItem_cents`,
   `gIBSCBS.gRedBC`, `gCBS.indTransicao408`, `gEstornoCred.dPerda`, `gCredPresOper.xDecPag` e `total.vNFTot_cents`.
   O marcador `itens[].vItem` (que só devolvia 409) sai: quem o mandava recebe `422 PEDIDO_INVALIDO` (campo
   desconhecido) e passa a usar `vItem_cents`.
3. **Regras com vigência** ficam em `app/contrato_v2/regras_rtc.py` e valem pela **data de emissão** (`dhEmi` no fuso
   do documento, ou hoje em Brasília): homologação e simulação (que responde como homologação) usam a data de teste da NT; produção, a de produção.
4. `vItem` informado é conferido pela VB01-10 e `vNFTot` pela soma dos `vItem` (W60-10), como os demais totais
   (`TOTAL_DIVERGENTE`); a SEFAZ marca a VB01-10 como "implementação futura", o motor confere desde já porque nunca
   aceita total que não fecha.
5. Eventos 211122 e 211134 (NT 2026.011) e as datas do cronograma no próprio montador: antes da data do serviço o
   evento é recusado localmente. A data comparada é a do **relógio do servidor em Brasília**, nunca o `dhEvento` do
   chamador (contraprova Codex): `dhEvento` sem fuso, inválido ou mais de 5 minutos à frente do servidor é recusado.
   A rota envia o 211122 ao AN e os demais eventos da NT 2026.011 à SVRS (seção 2.1), pela tabela de serviços.
   `cOrgaoAutor` é a UF do autor (P20): com `tpAutor` 2 (destinatário), `uf_autor` é obrigatória e, com o emitente
   como autor, recusada (o emitente é da UF da chave); o 211122 exige
   `tipo_autor` (o autor depende do `tpNF`, 2P21-30/40). O `procEventoNFe` é de um evento só (a NT 2026.011, 2.2,
   orienta não compor lote), com o `retEvento` pareado por `chNFe`, `nSeqEvento` e `tpEvento`.
6. A data de vigência das regras do pedido v2 é a do `dhEmi` **convertido para Brasília**
   (`2027-04-26T02:00:00+00:00` ainda é 25/04).
7. **Pagamento** (YA03-10, YA03-20 e YA09-10, alteradas na v1.60 e em produção desde 14/12/2026, página 6): com `vNFTot`
   no XML, pagamentos e troco fecham com ele; sem, com o `vNF`. Pagamento posterior (`tPag` 91) dispensa a YA03-10,
   mesmo junto de outro meio: a exceção 2 não separa esse caso, e o motor não recusa o que a NT não manda recusar.

### Consequências

- XML gerado nos testes passa a ser validado no PL 010i (mesmos arquivos instalados em `src/notasbr/schemas`);
- a partir de 26/04/2027, pedido com `gIBSCBS` sem `vItem_cents`/`vNFTot_cents` é recusado (VB01-05/W60-05);
- `finNFe` 5 e 6 continuam indisponíveis; com eles, as regras da nota de débito (tpNFDebito 09, B25.1-30) ficam como
  pendência nomeada.


## ADR-021 — Contingência do CT-e e do CT-e OS pela NT CT-e 2026.004 v1.02 e o DACTE do off-line (2026-12-15)

Status: aceita. Código: `app/contingencia/regras.py`, `app/contingencia/cte.py`, `app/api/v1/transportes_transmissao.py`,
`app/cte/gerador.py`, `app/danfe/comum.py`, `app/danfe/cte.py`, `app/danfe/cteos.py`, migration `0047`. Fonte:
`sources/oficiais/cte-nt-2026-004-2026-12-14/CTe-NT-2026.004-v1.02.pdf` (sha256 no `sources/manifest.yaml`).

### Contexto

A NT CT-e 2026.004 v1.02 §6 (produção em 14/12/2026) muda as formas de emissão do CT-e e do CT-e OS: o `tpEmis` deixa
de aceitar 5 (FS-DA), o evento EPEC deixa de ser aceito e entra o 2 (Contingência OffLine), com `dhCont`/`xJust`
obrigatórios (G008/G009, H004/H005; rejeições 586 e 587) e prazo de 168 h. O Anexo II do MOC (DACTE) ainda não foi
republicado com a expressão do off-line.

### Decisão

1. CT-e (57) e CT-e OS (67) aceitam off-line (`tpEmis` 2) e SVC (7/8); EPEC (4) e FS-DA (5) ficam `NOT_APPLICABLE`
   com a citação da NT. Este motor nunca registrou EPEC de CT-e, então não há documento a conciliar.
2. O DACTE do off-line, enquanto não tem protocolo, leva a expressão da FS-DA do MOC CT-e 4.00 §11.3.2
   ("DACTE em Contingência - impresso em decorrência de problemas técnicos") e **não** leva "SEM VALOR FISCAL": a
   NT troca "5 (FS-DA)" por "2 (Contingência OffLine)" nas mesmas regras, então o off-line é o sucessor normativo da
   FS-DA, e o documento acompanha a prestação antes da autorização. Homologação continua com a marca de sem valor.
3. A migration `0047` estende o `CHECK` de modelo de `documentos_contingencia` a 57 e 67 (encadeada depois da `0046`).
4. Documento autorizado na SVC é consultado e cancelado na SVC, pelo `tpEmis` da chave (MOC CT-e 4.00 §4.5.6 e §6.2.1): a
   SEFAZ de origem pode estar fora do ar ou ainda não o conhecer. A SVC recusa os demais eventos (N09, rejeição 530), que
   seguem no autorizador normal.

### Consequências

- Célula do DACTE do off-line com a pendência nomeada: confirmar a expressão quando o Anexo II for republicado.
- `tipo_emissao` do pedido de CT-e só aceita 1, 2, 7 e 8: 4 ou 5 voltam 422 de validação antes de qualquer envio, e
  a descrição do campo no OpenAPI cita a NT.

## ADR-022 — XSD do CT-e no pacote NT 2026.005 RTC SN 1.01 (2026-12-15)

Status: aceita. Fonte: `sources/oficiais/cte-nts-2026-12-15/` (pacotes `PL_CTe_400_NT2026.004-RTC_1.02.zip` e
`PL_CTe_400_NT2026.005-RTC-SN_1.01.zip`, NTs 2026.004 v1.02 e 2026.005 SN v1.01; SHA-256 em `ORIGEM.md` da pasta e
em `sources/manifest.yaml`).

### Contexto

O repositório validava o CT-e, o CT-e OS e os eventos com os XSD do pacote NT 2026.005 RTC SN 1.00. O portal SVRS
publicou a 1.01 desse pacote e a 1.02 do pacote da NT 2026.004. A NT 2026.005 SN v1.01 dá os campos e as regras do
Simples como implantados em produção em 14/12/2026 (o evento de tributação do SN segue com implantação futura).

### Decisão

1. O pacote 2026.005 SN 1.01 é cumulativo (traz tudo do 2026.004 1.02) e passa a ser o instalado em
   `src/notasbr/schemas/cte-4.00/`. Mudam `cteTiposBasico` (padrão do `TEmail`), `cteModalDutoviario` (`dRefPgto`),
   `evTributacaoSN` (raiz `evTribSN`) e entra `evEstornoApropCredPres`; o resto é idêntico.
2. A contingência do CT-e (ADR-021) não muda: o `tpEmis` 2 e o `dhCont`/`xJust` são os mesmos nas duas versões.
3. Nenhum código usava `evTributacaoSN` nem o estorno da apropriação; os dois eventos continuam não emitidos.

### Consequências

- E-mail com espaço, ou com domínio de uma letra, passa a ser recusado pelo XSD (antes passava). As bordas do CT-e e
  do CT-e OS alinham o padrão do campo de e-mail no lote do conteúdo do CT-e.
- O manifesto `data/xsd_manifest.json` foi regenerado; `ORIGEM.md` do diretório registra a troca.


## ADR-023 — CT-e 57 sem valor fiscal presumido: pedido completo e erro claro no pedido reduzido (2026-12-15)

Status: aceita. Código: `app/cte/gerador.py`, `app/cte/schemas.py`, `app/cte/comum.py`, `app/cte/ibscbs.py`,
`app/cte/pedido_comum.py`, `app/danfe/cte.py`. Fontes: MOC CT-e 4.00 (Visão Geral item 12; Anexo I item 2.1), NT CT-e
2025.001 v1.14b, 2026.004 v1.02 e 2026.005 SN v1.01, XSD do pacote NT 2026.005 RTC SN 1.01 (ADR-022).

### Contexto

O gerador do CT-e escrevia em todo documento CFOP 5353, natureza fixa, ICMS00 a 12% sobre o frete, CRT 3, `retira` 1,
`indIEToma` 1, início no município do emitente, valor da carga igual ao do frete, peso em kg como "PESO BRUTO",
modal rodoviário, `tpCTe` 0 e `tpServ` 0, e o endereço das partes tinha valor padrão ("RUA A", CEP 74000000). A
emissão (`/v1/transportes/cte/emitir`) usa esse gerador: CT-e de verdade sairia com imposto presumido.

### Decisão

1. Todo valor fiscal vem do pedido (`CTeIn`): tipo do CT-e, CFOP, natureza, modal, tipo de serviço, início e fim,
   `retira`, indicador de IE e papel do tomador, emitente com CRT e endereço, remetente, expedidor, recebedor,
   destinatário e tomador terceiro (`toma4`), valor a receber, componentes, ICMS (todos os grupos do `TImp`, com
   desoneração), partilha com a UF de término, IBS/CBS (`IBSCBS`, `gTribSN`, estorno) e `vTotDFe`, carga com valor e
   quantidades próprios, documentos (NF-e, outros, DC-e), documentos anteriores, CT-e multimodal vinculado,
   observações e autorizados ao XML.
2. O gerador confere as regras locais do Anexo I (cada mensagem cita a rejeição) e as do IBS/CBS; o que depende de
   cadastro, de documento autorizado ou de tabela ausente fica com o autorizador (lista no docstring do gerador e de
   `app/cte/ibscbs.py`).
3. Compatibilidade: o pedido reduzido do contrato anterior **não** é aceito em silêncio. Faltando qualquer campo fiscal,
   ou vindo `peso`/`produto`, o 422 traz uma mensagem só, com a lista do que informar e o que substituiu cada campo
   antigo; campo desconhecido é recusado (`extra="forbid"`). Nada passa a ser presumido para preencher o que falta.
4. O leiaute 4.00 não tem grupo de seguro no CT-e: `vCargaAverb` (`carga.valor_averbacao`) é o que existe. O CT-e
   globalizado foi vedado (NT 2026.004 §9) e não é gerado.
5. Endereço, componente e ICMS passam a ser comuns ao CT-e e ao CT-e OS (`app/cte/comum.py`, `app/cte/pedido_comum.py`);
   o CT-e OS ganha `desoneracao` opcional nos grupos que a têm no XSD.

### Consequências

- `POST /v1/transportes/cte` e `/v1/transportes/cte/emitir` exigem o pedido completo (mudança incompatível, registrada no
  commit `feat(cte)!` e no retrato do contrato `tests/fixtures/openapi-baseline.json`).
- O DACTE imprime o que o XML traz: tomador com IE e endereço, quantidades, RNTRC, outros documentos, documentos
  anteriores, desoneração, partilha, IBS/CBS, total do documento e observações; o golden passa a vir do gerador.
- Tipos e modais (mesma decisão, segundo commit): `tpCTe` 1 (complementar, `infCteComp` com 1 a 10 chaves, sem
  `infCTeNorm`) e 3 (substituição, `infCteSub`) passam a ser gerados com as regras locais 459, 849, 907, 269, 517, 505,
  503, 847 e 510. CT-e Simplificado (`tpCTe` 5/6, documento `cteSimp`) e os modais 02 a 06 recebem 422 com o motivo e
  têm célula própria `NOT_STARTED` na matriz.
- Eventos da prestação (terceiro commit): 610110/610111 (desacordo, tomador, CT-e e CT-e OS), 110160 (multimodal),
  110170 (GTV, CT-e OS), 110180/110181 (comprovante de entrega) e 110190/110191 (insucesso na entrega, NT CT-e
  2023.002 v1.01) têm o `eventoCTe` montado, assinado e validado nos XSD oficiais, com as regras locais
  (`app/cte/eventos_prestacao.py`). Rota, registro com prova e idempotência desses eventos ficam para o lote seguinte;
  quando vierem, o roteamento segue o do cancelamento (a SVC só aceita cancelamento, NT 2026.004 §6, N09). MDF-e
  110116/110117 (ONB-171): XSD presentes, não montados; célula `NOT_STARTED`.
- Fechamento do bloco C (commits seguintes): as rotas desses eventos entram, sobre o registro comum
  (`app/cte/evento_registro.py`), com as recusas locais 679, 889, 869, 870, 865, 871, 864, 866, 920 a 922. Corrige o
  lote anterior: a sequência de 110180/110181/110190/110191 vai a 999 e a duplicidade de NF-e é 861 no comprovante e
  924 no insucesso. O desacordo (610110/610111) é evento do **tomador** sobre o CT-e recebido: mora em
  `eventos_recebido` (migration 0070), vai à SEFAZ autorizadora da UF da chave (a tabela §3.7.1 do MOC põe `SVRS` na
  coluna do meio, o portal, e `SEFAZ Autoriz.` na do local; lido por coordenadas) e é assinado com certificado do
  CNPJ base do tomador. MDF-e: o 110117 do MOC é a **confirmação do serviço** (contratante, `evConfirmaServMDFe`);
  a alteração do pagamento é o 110118. Eventos novos passam por `exigir_producao_habilitada`; cancelamento, carta
  de correção e os eventos antigos do MDF-e seguem só com escopo (mudar isso altera comportamento aceito).
  Códigos das recusas conferidos pelas **coordenadas** do texto no PDF (a extração linear embaralha as colunas):
  889 e 890 da GTV, 864 (facultativa), 861, 871. Cobertura com `--cov=<módulo dotted>` de módulo que o teste não
  importa (ex.: `--cov=app.danfe.cte` num teste de rota) quebra o SQLAlchemy com `'InternalTraversal' object is not
  callable`, sem relação com o código do repositório: use `--cov=app`.

## 2026-12-15 — Eventos de transporte: trava fora da rede, retorno sem prova guardado, 110116 e 110118

- **Trava de produção em todos os eventos** de CT-e, CT-e OS e MDF-e (cancelamento, CC-e, novos). Ela vem depois de
  achar a repetição (que só devolve o gravado) e antes de número, certificado e rede.
- **Nada fica travado durante a rede.** A trava do evento é tomada para ler e gravar a intenção; o commit a solta e ela
  só é retomada **depois** da resposta, com a linha relida (`app/core/retorno_de_evento.py`). Se outra requisição
  resolveu a linha nesse intervalo, o desfecho dela vale e esta responde `IDEMPOTENCIA_EM_ANDAMENTO`. Duas requisições
  iguais em voo podem enviar as duas: a segunda recebe 631, que só vira aceite sobre tentativa pendente nossa.
- **Retorno que o autorizador deu mas não serve de prova** (135/136 com `procEvento` fora do XSD, retorno de outro
  evento, `retEvento` ilegível): não vira aceite, mas o retorno bruto é gravado na linha pendente (`motivo`, `cstat`
  nulo, sem coluna nova nem migração). A resposta segue 504 `AUTORIZADOR_INACESSIVEL` (contrato mantido), com um
  `detail` que diz que o autorizador respondeu. Pendência: o título do catálogo desse código ainda fala em
  "inacessível"; um código próprio (502) exigiria mudar o contrato dos testes e do SDK e fica para decisão do dono.
- **110116 (pagamento da operação)**: o segundo pedido com pagamento diferente do registrado é recusado
  (`EVENTO_NAO_PERMITIDO_NO_ESTADO`, remete ao 110118); o igual devolve o gravado.
- **110118 (alteração do pagamento do serviço)**, MOC MDF-e 3.00b §6.7: autor é o emitente; XSD
  `evAlteracaoPagtoServMDFe_v3.00.xsd` (sem `infViagens`, sem `indAltoDesemp`); regras 749, K05 a K13 (724, 729, 727,
  728, 746, 735 a 738). O MOC não exige o 110116 antes nem o TAC agregado; sequência de 1 a 99 (636). O 739 (F63, da
  emissão) é aplicado por analogia, o §6.7.1 não o lista.
- **XML gravado vazio, nulo ou ilegível** (documento do emitente ou recebido) é `PEDIDO_INVALIDO` (422), nunca 500.

## 2026-12-15 — Reserva da tentativa de evento (sem trava durante a rede)

- Sem a trava durante a rede, duas requisições iguais ao mesmo tempo achariam a mesma linha pendente e as duas
  transmitiriam. Agora, sob a trava e antes da rede, a linha é **reservada** (`reservado_ate = agora + 3 min`, o
  commit grava a reserva), no desenho de `RESERVA_DE_ENTREGA` dos webhooks. Um lugar só:
  `app/core/retorno_de_evento.py`, usado por CT-e, CT-e OS, MDF-e, desacordo e confirmação do contratante.
- Quem acha linha pendente com reserva vigente responde `IDEMPOTENCIA_EM_ANDAMENTO` sem enviar. A reserva é solta
  quando a tentativa termina (resposta, erro de rede ou falha ao gravar o desfecho) e vence sozinha se o processo
  cair: aí o MESMO evento é reenviado e o 631 resolve a dúvida. O prazo é 6 vezes o timeout do transporte (30 s, sem
  nova tentativa).
- Depois da rede a trava volta e a linha é relida: o desfecho gravado por outra requisição nunca é sobrescrito. A única
  troca é a prova (135 com `procEvento` no XSD) no lugar de um 631 sem prova que um reenvio gravou antes.
- Coluna nova `reservado_ate` em `nfe_eventos` e `eventos_recebido`, dentro da 0070 (ainda não integrada).
- O CNPJ do autor não entra na identidade do pedido do contratante: `evConfirmaServMDFe_v3.00.xsd` tem só
  `descEvento` e `nProt` no `detEvento`.

## 2026-12-16 — CT-e Simplificado (tpCTe 5 e 6) e emissão de transporte sem trava durante a rede

Fontes: NT CT-e 2024.002 v1.05 (§2 serviço `CTeRecepcaoSimpV4`, §2.1 `retCTeSimp`/`protCTe`/`cteSimpProc`, §2.3 regras do
grupo G, §3 leiaute), NT CT-e 2026.004 v1.02 (§2 valor líquido e 1054, §6 formas de emissão, §8 IBS/CBS por item e
`IBSCBSTot`, revogação da G101a), NT CT-e 2025.001 v1.14b (§5 e §7) e NT CT-e 2026.005 SN v1.01 (§4, §6, §7); XSD
`cteSimp_v4.00.xsd`, `retCTeSimp_v4.00.xsd`, `procCTeSimp_v4.00.xsd`.

- **Mesmo modelo, outro documento.** O simplificado é CT-e 57: gravado como `cte`, com a chave, a série e o número do
  57 (numeração transacional comum), o mesmo `protCTe`, a mesma consulta e os mesmos eventos. Só a recepção e o gerador
  são próprios (`app/ctesimp/`). Por isso `app/cte/autorizacao.py` lê `retCTe` e `retCTeSimp` e monta/valida o `proc`
  pela raiz do documento (`cteProc` ou `cteSimpProc`): consulta, reconciliação e transmissão da contingência do
  modelo 57 servem aos dois sem cópia. O DACTE (`cte/dacte`) escolhe o extrator pela raiz do XML.
- **Rotas**: `POST /v1/transportes/cte-simplificado` (gera e assina) e `/cte-simplificado/emitir` (fluxo comum
  `_fluxo`). Cancelamento, carta de correção, comprovante e insucesso de entrega são os do CT-e
  (`/v1/transportes/cte/{chave}/...`); o comprovante e o insucesso leem as NF-e de `det/infNFe/chNFe`. A NT não veda
  nenhum evento ao simplificado; a SVC só aceita cancelamento (N09) e só o `tpCTe` 5 (G009, 940).
- **Conferido localmente** (com o código): 247, 732, 586/587/588, 670, 207, 940, 503, 505, 847, 510, 579/580, 712,
  713, 456, 541, 414, 542, 676, 519, 524, 954, 938, 444, 445, 447, 536, 481, 482, 617, 251, 941, 942, 527, 843, 943,
  543, 844, 944, 945, 946 a 950, 650, 675, 1054, as do IBS/CBS por item (NT 2025.001 §5 e NT 2026.005 §4/§6, com
  `[nItem]`), 1055, 360, 365, 531, 699, 700, 715, 828, 836. As de "muito antiga" (943/945/950) comparam com a
  emissão, que vem antes da autorização: só recusam o que o autorizador recusaria. A lista de UF do 617 é a da NT
  2024.002 (11 UFs; a NT 2025.001 §15 ampliou a do CT-e e do CT-e OS sem citar o simplificado).
- **Com o autorizador** (base, cadastro ou tabela ausente): 252, 212, 228, 410/513/114, 209, 614, 230, 231, 203,
  585, 448, 489, 490, 719, 235, 661, 662, 652, 748 a 750, 832, 951 a 953, 539, 204, 218, 834, 563, 738, 742, 955,
  553, 559, 560, 734, 956, 867 e 868. A NT não tem regra de soma `vTPrest = Σ vPrest`: não é conferida.
- `IBSCBSTot` é montado pela soma dos itens (é o que as regras 003 a 014 e 1110 a 1112 exigem). Não montados (sem
  campo no pedido): `gCompraGov`, `gPagAntecipado`, `gMultaJuros`, `fluxo`, `cobr`, `pgtoVinc`, unidades de carga e
  transporte, `infSolicNFF`, `infPAA`. `infRespTec` sai com o contato do tenant; o CSRT do CT-e é "implementação
  futura" (Anexo I itens 393/394, regra 868), e o telefone tem de caber nos 7 a 12 dígitos do CT-e (§3, item 226).
- `infQ/tpMed` é código no simplificado (00 a 15 e 99), não texto livre como no CT-e: o pedido usa o código.
- **DACTE**: a NT não traz modelo próprio; valem as regras gerais do Anexo II (campos do XML, chave em blocos,
  emitente, folhas adicionais, QR Code, homologação) com um quadro por entrega.
- **Nada travado durante a rede na emissão de transporte** (CT-e, CT-e Simplificado, CT-e OS, MDF-e): sob a trava, a
  linha nasce `SEM_CONF` com a marca "transmissão em andamento" e o XML assinado; o commit solta a trava **antes** da
  rede. A repetição que acha a marca vigente (3 min, o prazo da reserva dos eventos, medido no relógio do banco)
  responde 409 `IDEMPOTENCIA_EM_ANDAMENTO` sem enviar; vencida, vale o `SEM_CONF` (504, consultar). Depois da rede a
  trava volta e a linha é relida: prova gravada pela consulta nesse intervalo vale. Nada enviado (SVC fora de
  operação, circuito aberto, SOAP Fault): a reserva é apagada e nada fica gravado, como antes. Sem migração.
  Mudança de comportamento: `100` sem protocolo desta chave passa a deixar o documento `SEM_CONF` (antes nada ficava,
  e a repetição reenviava às cegas); `tests/test_contingencia_cte.py` e `tests/test_transporte_corrida.py` foram
  ajustados para o novo desfecho, com mais asserções.
- Leitura do `cteSimpProc` recebido (`app/recebidos/leitura_cte.py`): feita em 2026-12-23 (ONB-223, abaixo).
- **Gerado e depois emitido** (revisão, vale para CT-e, CT-e Simplificado, CT-e OS e MDF-e): a linha das rotas que só
  geram (`codigo_status` nulo, sem protocolo, sem cancelamento e sem linha de contingência) não é repetição de envio.
  A emissão da mesma chave a transforma na própria reserva (XML assinado agora, ambiente do pedido, marca em voo),
  sem segunda linha e sem novo número; a trava de produção vale antes. Nada enviado: a linha volta a ser a gerada
  (ambiente, XML, número, série e emissão de antes). O off-line também reaproveita a linha gerada. Todo caminho que
  envia grava `codigo_status` (o `cStat` ou `SEM_CONF`); o off-line, que não envia, tem a linha de contingência.
- No CT-e Simplificado o `ide/modal` decide o grupo montado no `infModal` (fonte única); o rodoviário com
  `modal_dados` é recusado, como no CT-e.
- **`Idempotency-Key` nas rotas de transporte** (`POST /v1/transportes/{cte,cte-os,cte-simplificado,mdfe}` e `/emitir`):
  mesmo mecanismo da NF-e (`Invoice` com `(tenant_id, idempotency_key)` único, trava de sessão por chave, sem
  migração; implementação em `app/api/v1/transportes_idempotencia.py`). Antes, `/emitir` já era idempotente pela
  chave de acesso do corpo (mesma chave, um documento, um envio), mas a mesma chave de acesso com **outro corpo**
  devolvia em silêncio o primeiro documento, e as rotas de geração sem número reservavam um número novo por
  chamada. Agora, mesma chave + mesmo corpo devolve o mesmo documento (uma linha, um envio, número não gasto);
  mesma chave + outro corpo, ou em outra rota, é 409 `IDEMPOTENCIA_CONFLITO`. Cabeçalho **opcional** nas rotas que já
  existiam no `main` (cte, cte-os, mdfe; contrato só cresce) e **obrigatório** no CT-e Simplificado (rota nova).
  Tamanho 8 a 120. A chave só fica presa a um documento depois que ele existe: pedido recusado não prende a chave.
- **Coleção Postman** (`scripts/gerar_postman.py`): lê os `parameters` `in: header` de cada operação do OpenAPI, sem
  lista de rotas. Obrigatório entra ligado e com valor que funciona (`Idempotency-Key` = `{{$guid}}`, 36
  caracteres); opcional entra `disabled: true`. Na v2 o cabeçalho tem de ser igual à `referencia` do corpo
  (`IDEMPOTENCIA_CABECALHO_DIVERGENTE`, 32 caracteres `[A-Za-z0-9]`): os dois usam `{{idempotency_key}}`, gravada
  por um script de pré-requisição com o GUID sem hífens.
- **Número preso na v2 (NF-e e NFC-e)**: `CSTAT_NUMERO_PRESO` (`app/contrato_v2/numeracao.py`) passa de 205/206 para
  205/206/**218**/**539**. 218 ("NF-e já está cancelada na base de dados da SEFAZ") diz que o autorizador guardou o
  número. 539 ("Duplicidade de NF-e com diferença na Chave de Acesso", `data/rejeicoes.json`, fonte `nfe`) diz que o
  número é de **outra** nota: a reconsulta da nossa chave responde 217, a tentativa vai a `erro_envio` (substituível),
  mas a marca fica em `rejeicao` (a reconsulta só a troca quando não prende o número: `manter_marca_do_numero`) e o
  número não volta, nem pela substituta nem pela cadeia (`documentos_descartados_da_cadeia` não conta a tentativa
  marcada). O 204 (mesma chave) seguido de 217 continua liberando. Sem coluna nova.
- **Clientes e o tipo da resposta** (defeito antigo do main): `gerar_cte`/`gerar_mdfe` (Python) e `gerarCte`/`gerarMdfe`
  (TypeScript) exigiam/liam PDF, mas `POST /v1/transportes/cte` e `/mdfe` devolvem XML assinado (`application/xml`):
  falhavam sempre, e os testes passavam porque o dublê respondia PDF. Agora devolvem o XML (mesma checagem de
  `gerar_cteos`) e aceitam `idempotency_key` opcional. Guarda sem lista de rotas: `tests/test_cliente_python_tipo_de_resposta.py`
  chama cada método público do cliente Python com um dublê que responde o tipo que o `openapi.json` declara para a rota
  que ele pediu (sucesso) e os outros entre JSON, XML e PDF (`ErroDeRede`); `tests/test_cliente_typescript_tipo_de_resposta.py`
  lê o `.ts` e confere o leitor de cada método (`.json()`, `.text()`, `.arrayBuffer()`) contra o tipo 2xx. Achado
  além: seis métodos Python de lista (`catalogo_erros`, `exportacoes`, `grupos_fiscais`, `municipios_nfse`,
  `servicos_epec_nfce`, `ufs_credenciamento`) deixavam `JSONDecodeError` escapar com corpo que não é JSON; passam por
  `Cliente._decodificar` e levantam `ErroDeRede`.
- **Contingência off-line e `Idempotency-Key`**: `_gravar_em_contingencia` também vincula o documento (novo ou já
  gerado) à fatura da chave antes do commit; antes, a repetição com outro corpo e a mesma chave era aceita e trocava o
  hash.

## 2026-12-17 — `Idempotency-Key` confere o corpo, e a cota vem depois da repetição

- **`Idempotency-Key` confere o corpo e o tipo** (`POST /v1/nfe/emitir`, `POST /v1/nfce/emitir`, integrações DZ23/Brizu e
  lote CSV; `POST /v1/emissoes` passa a conferir também o tipo): a chave repetida com outro corpo, ou usada por outro
  tipo de documento, devolvia o documento do primeiro pedido (`ja_existia`), e a segunda venda ficava sem nota enquanto o
  cliente achava que fora emitida. Agora é 409 `IDEMPOTENCIA_CONFLITO`, sem gravar nem enviar, e a mensagem é fixa (não
  expõe dado do documento). Implementação comum em `app/core/idempotencia_corpo.py` (impressão SHA-256 do pedido
  recebido em `Invoice.payload["hash"]`, sem migração; `conferir`, `conferir_campos`). A impressão é do pedido como veio:
  fora dela ficam o modo de emissão (`tipo_emissao`, `contingencia`, `assinatura_qrcode`, `versao_qrcode`) e o que o
  servidor completa (`url_qrcode`, `url_consulta`, CSC, data de emissão), então a mesma venda refeita em contingência
  (PDV com circuito aberto) segue valendo. Fatura antiga, sem impressão: só o tipo é conferido, o corpo segue como
  antes. A fatura sem documento (circuito aberto, `ERRO`) só é retomada com o mesmo corpo; a da NF-e passa a ser
  marcada `ERRO` no circuito aberto e retomada, como a da NFC-e (antes, a repetição tentava inserir segunda fatura).
- **Cota de emissão depois da repetição** (NF-e e NFC-e): repetir pela `Idempotency-Key` ou recusar o corpo diferente não
  gasta cota nem leva 429; a cota vem antes da produção, do número, do certificado e da rede. Função comum
  `app.core.cota_emissao.exigir_cota`.
- **O mesmo no transporte** (`POST /v1/transportes/{cte,cte-os,cte-simplificado,mdfe}/emitir`): a impressão do corpo é a
  função comum e a cota é contada depois da repetição e antes da produção, do certificado e da rede. A emissão de
  transporte passa a poder responder 429 `COTA_EXCEDIDA` e 503 `LIMITADOR_INDISPONIVEL`; as rotas que só geram não contam.

## 2026-12-17 — Junção da NF3e com o núcleo da NFCom, NFAg e NFGás

- **Numeração por identidade num lugar só:** a NF3e passa a usar `app.dfe_servicos.numeracao` e a tabela
  `numeracao_identidade`. A migration 0049 leva as linhas de `numeracao_nf3e` (0050) com o modelo 66 e retira a tabela
  antiga; a descida as devolve. A recusa da série esgotada, que só a NF3e tinha, vale agora para os quatro documentos.
- **O fluxo da NF3e continua o dela** (`app/nf3e/servico.py`): estados, respostas e reserva da emissão em voo são
  contrato publicado e diferentes dos do núcleo. Passá-la para `app/dfe_servicos` mudaria o contrato; fica como está.
- **Mesma venda refeita em contingência** (NFCom, NFAg e NFGás): o modo de emissão sai da impressão da
  `Idempotency-Key`, como na NF-e, na NFC-e e na NF3e, e a repetição devolve a nota gravada. Se a primeira tentativa
  comprovadamente não chegou ao autorizador (circuito aberto ou SOAP Fault), a off-line segue com a mesma fatura e o
  mesmo número. Sem desfecho, a resposta continua mandando consultar.
- **CNPJ com letras na NFAg e na NFGás não tem data de implantação na fonte.** A NT Conjunta DF-e 2025.001 v1.00 (§1,
  p. 4) diz que abrange "NFe, NFCe, CTe, CTe OS, GTVe, MDFe, BPe, BPe TM, NF3e e NFCom", com homologação em 06/04/2026 e
  produção em 06/07/2026; NFAg e NFGás não estão na lista. Os MOC das duas (NFAg 1.00l e NFGas 1.00g) trazem o cálculo
  do dígito com letras sem cronograma. O motor aceita as letras nelas e não recusa por data: não há data a aplicar.
- **CNPJ com letras na NFCom: aceito, com a data da NT Conjunta.** A NT NFCom 2025.001 RTC v1.14a (§15) mandava não usar
  as letras "até que seja publicada uma Nota Técnica que modifica as validações desses campos". Essa condição está
  cumprida: a NT Conjunta DF-e 2025.001 v1.00 (p. 4) abrange a NFCom, e a NT NFCom 2026.001 v1.01 (p. 6 e 8) já manda
  conferir o CNPJ do recebedor com "validação CNPJ Alfanumérico". Os XSD do pacote (`TCnpj`, `TChDFe`, `Id` e QR Code)
  aceitam as letras. O CNPJ do emitente e o do destinatário com letras são recusados com `CNPJ_ALFANUMERICO_NAO_ACEITO`
  se a emissão (data de Brasília) for anterior a 06/04/2026 em homologação ou a 06/07/2026 em produção, antes de gastar
  número, como na NF3e. O CNPJ do recebedor segue a vigência do próprio evento de vinculação (NT NFCom 2026.001).

## 2026-12-17 — Junção do BP-e, do BP-e TM e do BP-e TA com o núcleo comum

- **Só as funções comuns, sem segunda implementação.** Idempotência do corpo (`app.core.idempotencia_corpo`: impressão da
  rota e do pedido, `conferir`, `marca`), cota de emissão (`exigir_cota`), numeração por identidade
  (`app.dfe_servicos.numeracao`, tabela `numeracao_identidade`, modelo 63), CNPJ e chave (`notasbr.cadastros` e
  `notasbr.chave`, `Cnpj` e `chave_da_rota` de `app.core.identificadores`), cofre, trilha e contingência.
- **Numeração: a tabela `numeracao_bpe` sai.** O BP-e, o TM e o TA dividem a sequência da identidade (tenant, CNPJ do
  emitente, modelo 63, série e ambiente), como já dividiam. A migration 0052 deixou de criar tabela: acrescenta o 63 aos
  três CHECK de modelo (`webservices_sefaz`, `numeracao_identidade` e `documentos_contingencia`), lidos do catálogo, e
  vem depois da 0054. A descida recusa com número reservado ou com BP-e em contingência. Nada a migrar: o BP-e não estava
  no main.
- **Mesma venda refeita em contingência** (`/v1/bpe`, `/v1/bpe-tm` e `/v1/bpe-ta`): o modo de emissão (`contingencia`)
  sai da impressão da `Idempotency-Key`, como na NF-e, na NF3e e na NFCom. A repetição devolve o bilhete gravado (pendente
  de regularização, se foi off-line), sem numerar de novo. Outro corpo, outra variante ou outro documento com a mesma chave
  é `IDEMPOTENCIA_CONFLITO`, com mensagem fixa.
- **CNPJ com letras: aceito da emissão ao cancelamento no BP-e e no TM, com a data da NT Conjunta.** A NT Conjunta DF-e
  2025.001 v1.00 (§1, p. 4) abrange "BPe, BPe TM": o CNPJ de qualquer nível do pedido (emitente, componentes, agência,
  autorizados, cartão) com letra é recusado com `CNPJ_ALFANUMERICO_NAO_ACEITO` se a emissão (data de Brasília) for anterior
  a 06/04/2026 em homologação ou a 06/07/2026 em produção, antes de gastar número e de abrir o certificado. A chave
  carrega as letras nas posições 7 a 20, a consulta aceita a chave em qualquer caixa e o evento sai com o CNPJ do XML.
- **CNPJ com letras no BP-e TA: aceito, sem data de implantação.** O TA não está na lista da NT Conjunta, e a NT BP-e TA
  2025.002 v2.00 (§8.2) traz só o cálculo do dígito verificador, sem cronograma; nenhuma outra fonte versionada o trata
  (as NTs do BP-e, do TM e do TA e o MOC Visão Geral foram lidos). O `TCnpj` do pacote do TA aceita as letras. Como a NFAg
  e a NFGás, o motor as aceita e não recusa por data: não há data a aplicar, e nenhuma foi inventada.
- **Vigia da rede sem trava** (`tests/rede_sem_trava.py`): sem violação no modo padrão nem no sensível. A única falha do
  modo sensível foi de um teste meu, que trocava a auditoria inteira e quebrava também a do certificado.
- **Fatura do BP-e e a varredura da NFS-e:** a fatura nasce `PROCESSANDO` e a varredura de emissões presas só olha fatura
  de NFS-e (`tipo_documento`), como em `5cdf65bf`.
- **O fluxo do BP-e continua o dele** (`app/bpe/servico.py` e as rotas): estados, reserva da emissão em voo, prova do
  `protBPe` de 15 posições e eventos 1101xx são contrato e leiaute diferentes dos do núcleo (`prot*` de 16 posições).
  Migrar para `app/dfe_servicos` mudaria o contrato; o que poderia migrar: reserva e prova de evento, emissão em voo, o
  desfecho `SEM_CONF`/`FAULT`, a reconsulta, o simulador e o parser endurecido.
- **Evento lido pela consulta passa pela mesma conferência da resposta direta** (BP-e, TM e TA; v1, v2, reconsulta e
  regularização da contingência, que usam a mesma função). O `procEventoBPe` que a consulta lista só grava a prova da
  linha pendente se: o retorno é de registro vinculado (135) com `nProt` de 15 dígitos, no XSD, com a chave, o tipo, a
  sequência e o ambiente do bilhete e da linha; **o pedido** (`eventoBPe`) é do mesmo bilhete e do mesmo ambiente; e traz
  o mesmo `detEvento` que enviamos. O que não prova não é gravado e não muda o status: o cancelamento só vale com a prova.
  Antes, só o retorno era conferido: um pedido de outra chave, de outro ambiente ou com outra justificativa, com um
  retorno que dizia o certo, cancelava o bilhete.
- **DABPE com IBS e CBS por fora.** O total impresso segue o MOC BP-e 1.00b (Anexo II §2.2.4: "Valor Total R$" é o
  somatório dos componentes, `vBP`); nenhuma norma versionada (as NTs do BP-e e do TA, e o Anexo II) trata do papel com IBS
  e CBS por fora. Quando `vTotDFe` difere do valor total (de 2027 em diante: `vBP - vDesconto + vIBS + vCBS`, NT
  2026.004 v1.02 §4), o DABPE imprime também **IBS R$**, **CBS R$** e **TOTAL DO DF-E (COM IBS E CBS) R$** com rótulo
  próprio, depois do desconto; em 2026 (`vTotDFe` = `vBP`) nada muda. Quando o Anexo II ganhar a divisão, o rótulo e a
  posição seguem a norma.
- **Evento da consulta (BP-e, TM e TA): fora do leiaute é ignorado com rastro, e a recusa diz só o campo.**
  (a) Um `procEventoBPe` da lista com `nSeqEvento` que não é número, ou fora do `procEventoBPe_v1.00.xsd`, não derruba a
  consulta: é ignorado, com `bpe_evento_da_consulta_ignorado` no log (o motivo, nunca o valor), e os válidos da mesma
  lista seguem. (b) Dois eventos com o mesmo `Id` (tipo, chave e sequência) na lista: o segundo, válido, é gravado; não
  havia defeito. (c) No v2, retorno que não prova o evento mantém o pedido `situacao_incerta` e o mesmo pedido,
  repetido, registra; o estado `nao_registrado` não existe no BP-e e a recusa de verdade (rejeição) segue `rejeitado`; não
  havia defeito. (d) A mensagem da recusa, a linha gravada (`motivo`, que a listagem devolve ao cliente) e a mensagem
  da chave fora da largura nomeiam só o campo que não bateu (chave, ambiente, tipo, sequência, protocolo, cBP...): o
  valor recebido pode ser de outro bilhete, e a chave embute o CNPJ de outro emitente. O retorno bruto deixou de ir para a
  linha: o rastro está no log e na consulta, que traz o `procEventoBPe` completo.

- **Esquemas do núcleo com nome próprio no OpenAPI.** Classe de mesmo nome em dois módulos faz o FastAPI renomear as duas, e
  onze esquemas já publicados (`PisIn`, `CofinsIn`, `EnderecoIn`, `Icms00In` e outros) mudariam de nome no cliente gerado.
  As classes da NFCom, da NFAg, da NFGás e do núcleo levam o documento no nome (`tests/test_dfe_servicos_esquemas.py`).
- **Total impresso com IBS e CBS por fora (2027 em diante).** O Anexo II da NFCom (v1.00) e o da NFAg (v1.02) mandam
  imprimir o `vNF` como total, e a NT 2026.004 v1.02 (§4) passa a somar o IBS e a CBS no `vTotDFe`. Nenhuma NT versionada
  dos três documentos trata do papel. O total do manual continua como está e, só quando os dois diferem, saem também
  "IBS (TOTAL)", "CBS (TOTAL)" e "TOTAL DO DF-E (COM IBS E CBS)". Na NFGás nada muda: o Anexo II (v1.00a) já manda
  imprimir o `vTotDFe`. Uma NT que trate do papel substitui esta regra.
- **Evento lido pela consulta.** Um leitor só (`app.dfe_servicos.servico.prova_listada`) para v1, v2 e notas vindas da
  contingência, com a mesma identidade da resposta direta: chave, tipo, sequência e ambiente no pedido e no retorno,
  registro vinculado e protocolo de 16 dígitos. Os eventos são lidos dentro do invólucro `procEvento*` do XSD da consulta
  (um `xs:any`) ou sem ele; um evento fora do leiaute não impede a leitura dos outros. O que não prova não é gravado nem
  muda o estado
  (`tests/test_dfe_servicos_evento_consultado.py`).

## 2026-12-17 — NF3e: prova do evento numa conferência só, e o total com IBS e CBS no DANF3E

- **Evento lido pela consulta prova como o da resposta direta** (`app.nf3e.evento.conferir_prova`): retorno de registro
  (135, 134 ou 136) com protocolo, e ambiente, chave, tipo e sequência iguais no pedido e no retorno, com ambiente e
  chave os da nota. Antes a consulta conferia só o tipo e o `cStat`, e um evento de outra chave, de outro ambiente ou sem
  `nProt` marcava a nota como cancelada. O que não prova não é gravado nem muda a nota; a consulta segue com o resto e
  registra `nf3e_evento_da_consulta_sem_prova` com o id interno e o campo, sem valor (a chave embute o CNPJ). Um evento
  fora do leiaute deixa de derrubar a consulta inteira.
- **Listado sem prova não é ausente.** No /v2, o evento incerto só vira `nao_registrado` (e pode ir de novo) quando a
  consulta não fala dele.
- **DANF3E: dois totais de 2027 em diante.** O MOC NF3e 1.00a, Anexo II, §2.3 (p. 7) manda `total/vNF` no "Total a Pagar".
  A NT 2026.004 v1.02 §4 criou o `vTotDFe` (`vNF` + IBS + CBS; igual ao `vNF` em 2026) e não trata do DANF3E; as NT
  2024.002 e 2026.001 também não. "Total a pagar" continua o `vNF`, e quando o `vTotDFe` vem no XML e difere, sai ao lado
  "Total do documento com IBS e CBS", com os dois tributos. O Anexo II veda no papel só o que não consta do XML, e as
  posições da Divisão II não são reguladas. Rever quando sair nota ou versão nova do Anexo II.

## 2026-12-17 — Transmissão da contingência e emissão de NFS-e sem trava durante a rede

Mesmo desenho da emissão de transporte e da reserva do evento: a intenção é gravada e confirmada antes da rede; depois
dela, a trava volta e a linha é relida. Sem migration: os campos existentes bastam.

**`POST /v1/contingencia/{chave}/transmitir`** (modelos 55, 57, 58, 62, 63, 65, 66, 67, 75, 76 e 99)

- Antes da rede a linha de `documentos_contingencia` fica `sem_confirmacao`, com o motivo "transmissão em andamento" e
  o prazo em `proxima_tentativa` (3 min). O prazo gravado é a identidade do dono do envio. É a coluna da reserva do worker
  da NFC-e off-line, que agora usa a mesma marca: a rota responde 409 enquanto o worker transmite, e o worker não envia
  nem escreve numa linha que a rota assumiu.
- Repetição com o envio vigente: 409 `IDEMPOTENCIA_EM_ANDAMENTO` (antes esperava a trava).
- **Mudança de comportamento:** linha em `sem_confirmacao` (queda, 204 ou processo que caiu) é consultada pela chave
  antes de reenviar. Autorizada: responde `ja_autorizado`. 217 (não consta): reenvia o mesmo XML. Outra resposta, ou
  nenhuma: 504, nada é reenviado. Sem endpoint de consulta cadastrado: 501. Antes a rota reenviava às cegas e contava
  com a recusa da segunda autorização.
- Nada enviado (circuito aberto, SOAP Fault, A1 que não abre): a linha volta a ser exatamente o que era.
- O EPEC da NF-e responde 409 enquanto a transmissão dela está em voo, porque regrava o estado da linha. A rota do EPEC
  segue a decisão seguinte.
- NFCom, NFAg, NFGás, NF3e, BP-e e DC-e: a mesma rota e a mesma marca, sem linha nem trava na mão durante a rede. Depois de um envio sem
  desfecho, a pergunta vai ao serviço de consulta do próprio modelo, pela reconsulta do documento (que grava a prova). Com
  isso sai o limite que o lote da NF3e declarava.
- BP-e: a situação 101 ou 102 só cancela ou substitui o bilhete quando a resposta prova que é dele. O `retConsSitBPe` não
  traz `chBPe` no nível de cima: a prova é o ambiente da resposta e um dos grupos que trazem a chave
  (`consSitBPeTiposBasico_v1.00.xsd`), combinando com o desfecho. O 101 aceita o `protBPe` da autorização deste bilhete ou
  o `procEventoBPe` do cancelamento dele, vinculado (135), com a chave, o ambiente e o tipo no pedido e no retorno. O 102
  exige o `protBPe` deste bilhete e nenhum cancelamento dele listado: o autorizador não substitui bilhete cancelado (MOC
  §5.3, regra F78, rejeição 451), e a resposta contraditória não muda nada. Sem a prova, o bilhete fica como estava. Vale
  também para a consulta que vem antes de reenviar a contingência, que usa o mesmo leitor.
- A reconsulta v2 da NFCom, NFAg e NFGás solta a trava da referência antes da rede e a retoma antes de gravar.

**Emissão de NFS-e** (nacional e municipal ABRASF; `app/nfse/tentativa.py`)

- Fatura `PROCESSANDO`, número e documento assinado são confirmados antes do envio, no evento `envio_iniciado` (o que a
  substituição e o lote ABRASF já faziam), com o XML em `xml_evento`. Vale para `/v1/emissoes`, `/v2/vendas` (a venda é
  confirmada junto), `/v1/integracoes` e `/v1/lotes`. Recusa local acontece antes desse commit: fatura, chave e número
  continuam livres onde já eram.
- A reserva é de 10 min: cobre o pior caso da SEFIN (envio, consulta da DPS e download, com 15 s de conexão e 90 s de
  leitura cada) e fica abaixo dos 15 min do varredor.
- Repetição com a tentativa em voo: 409 `IDEMPOTENCIA_EM_ANDAMENTO`. Vencida: consulta (DPS ou RPS); achou, conclui; o
  autorizador afirma que não conhece, reenvia o **mesmo** XML; qualquer outra resposta, a fatura segue `processing`.
  "Não conhece" é o 404 da DPS ou, no ABRASF 2.04, só os códigos E4, E89, E91 e E212 de "Erros e Alertas". O E92 ("RPS
  ainda não convertido em NFS-e") não é. A recusa de um reenvio também é conferida por consulta, e
  o E10 ("RPS já informado") vale como dúvida em qualquer posição da lista de erros.
- Na rota municipal, o A1 que não abre para o mTLS é desfecho conhecido: a fatura vai a `error` com o motivo, sem
  consulta e sem prender a repetição. É a única falha local possível depois do commit: leiaute e assinatura falham em
  `preparar_geracao`, antes dele.
- **Mudança de comportamento:** HTTP 500, 502, 503 e 504 e resposta sem o XML na emissão nacional passam a ser desfecho
  desconhecido (consulta; sem a nota, `processing`). Antes viravam `error`, e a nota podia existir. Só o 429
  continua falha sem dúvida: o 503 pode vir de um gateway que já repassou o pedido, e nenhuma fonte diz o contrário.
- **Mudança de comportamento:** na integração e no `/v1/lotes`, recusa ou dúvida da SEFIN fica gravada (antes o rollback
  apagava a fatura e devolvia o número, e o reenvio do parceiro emitia às cegas). Recusada, o mesmo evento emite de novo
  com outro número.
- O `/v1/lotes` confirma linha a linha, sem SAVEPOINT. O relatório só é trocado no fim, porque guarda as linhas a
  processar: lote interrompido roda de novo sem duplicar.
- A reconciliação usa a tentativa mais recente da fatura, o ambiente da própria fatura (antes exigia configuração fiscal
  única, e falhava com mais de um município) e devolve ao documento o XML enviado. O varredor manda para o fim da fila a
  fatura que continua sem desfecho e sobrevive à falha de uma delas.

## 2026-12-17 — Contrato v2 de CT-e, CT-e OS, CT-e Simplificado, MDF-e e NFS-e nacional

Código: `app/api/v2/transportes.py`, `app/api/v2/nfse.py`, `app/contrato_v2/simulador_transporte.py`. Sem migration.

- **Sem segundo fluxo.** A emissão é a de `transportes_transmissao._fluxo` (as rotas v1 abrem a `Idempotency-Key` e chamam
  `transmitir_cte`, `transmitir_cteos`, `transmitir_cte_simplificado` ou `transmitir_mdfe`; o v2 chama as mesmas), os
  eventos são os do registro de eventos, e a consulta foi separada em `destino`, `perguntar` e `aplicar`.
- **A linha fiscal nasce antes do fluxo, como a das rotas que só geram.** Se nada sair (SOAP Fault, circuito aberto), o
  fluxo a devolve ao que era e o número fica nela para a tentativa que a substituir.
- **Estado derivado.** O v2 lê o documento fiscal a cada resposta. Regularização da contingência, cancelamento ou
  reconciliação feitos pela v1 aparecem sem sincronizar; o registro (e o aviso) acompanha na próxima escrita.
- **Número.** Rejeitado volta só por `substitui_referencia` e na mesma série. 218, 539 e 609 prendem o número. 204 seguido
  de 217 o libera (a chave era a nossa), como na NF-e.
- **`rejeitado` só com código do catálogo oficial do modelo.** Código fora dele (por exemplo 215 no CT-e, que não está na
  tabela do MOC) fica `situacao_incerta`: a consulta decide. É a regra da v1 (`rejeicoes.decide_o_documento`).
- **Evento.** `EventoV2` é gravado na transação que confirma a intenção, pelo gancho `ao_reservar`. 631 sem protocolo é
  incerto; a prova pode vir do `procEvento` da consulta da chave, conferida por chave, ambiente, tipo, sequência,
  conteúdo do `detEvento`, `cStat` e XSD. Com 631 gravado o evento nunca vira `nao_registrado`.
- **Eventos da NFS-e nacional com o pedido gravado antes da rede**, também na v1 (`app/nfse/evento_em_voo.py`, o que era só
  do cancelamento, agora comum aos dois; o cancelamento é a série `cancelamento`, cada tipo do catálogo é a série
  `evento_<código>`). A linha `evento_<código>_iniciado` guarda a sequência reservada e o pedido assinado. Simultâneo: 409
  `IDEMPOTENCIA_EM_ANDAMENTO` por até 10 min. Em dúvida, o pedido seguinte consulta aquela sequência; recusa definitiva
  libera. Antes, a queda perdia o evento aceito e dois pedidos iguais saíam os dois.
  - **Mudança de comportamento:** a repetição em dúvida pode achar, na sequência, um evento com outros campos (outro
    `cMotivo`). Ele é gravado com os campos que a SEFIN devolveu, e o pedido novo recebe 409 sem ser enviado.
  - **Evento da NFS-e só com prova** (`evento_em_voo.conferir_prova`), na resposta do envio, na consulta, na reconsulta
    do v2 e no 105102 da substituição, v1 e v2. Campos conferidos, todos obrigatórios em `tiposEventos_v1.01.xsd` e
    `v1.02`: raiz `evento`, `infEvento/@Id` (`TSIdEvento`: chave e tipo), `nSeqEvento`, `infPedReg/chNFSe`, `tpAmb` e o
    grupo `e<código>`; fora do cancelamento, também os campos do pedido.
  - XML que não prova é dúvida, nem sucesso nem recusa: 502 ambíguo na v1 e 504 no v2, a nota não muda, o recebido fica
    em `resposta.xml_recebido` da trilha (nunca em `xml_evento`), e a repetição consulta de novo.
  - A assinatura do evento e o resto do XSD não são conferidos: diferença de forma (espaço, prefixo, zeros na sequência)
    não reprova.
  - O XML de prova é gravado inteiro (antes, cortado em 20.000 caracteres). As colunas são `Text`.
  - **NFS-e municipal:** o retorno do `CancelarNfse` já exigia número, CNPJ e município da nota. A consulta por RPS
    passou a exigir o número dela e que o `NfseCancelamento` seja o da própria nota.
  - No v2, o `EventoV2` é o pedido do cliente e a trilha continua uma só: a reconsulta usa `eventos.reconsultar` sobre a
    linha que o serviço gravou, sem registro próprio.
- **Dados do evento conferidos antes de gravar** (v2, cinco modelos): o que não cabe no leiaute é 422 `PEDIDO_INVALIDO` e não
  deixa `EventoV2` na linha do tempo. CT-e, CT-e OS, Simplificado e MDF-e já assinavam e validavam no XSD antes da
  reserva; faltava recusar caractere de controle, que o XML não aceita e dava 500. A NFS-e passou a validar o
  `pedRegEvento` no XSD da versão da nota (`eventos_tipos.conferir_no_xsd`), no v2 antes de gravar e na v1 antes de
  assinar, no cancelamento e nos demais eventos.
- **Evento v2 de NF-e e NFC-e ligado na intenção:** `evento_servico.registrar` recebe `ao_reservar` (como o CT-e, o MDF-e,
  a NF3e, o núcleo e o BP-e) e o `EventoV2` aponta para a linha do evento antes do commit que a grava. Antes, o vínculo
  só vinha depois do desfecho: numa queda entre os dois, a reconsulta achava o registro pelo texto, e duas cartas de
  mesmo texto trocavam de sequência entre si. A repetição com a mesma `idempotencia` já não reenviava (devolve o
  evento incerto); o teste da queda fica como guarda disso também.
- **Um registro só de modelos com motor próprio no v2:** `documentos.MOTORES_PROPRIOS`, o da NFCom, NFAg, NFGás e NF3e, com
  leiaute e conteúdo fiscal. Um modelo novo entra ali e no próprio router.
- **`cStat` da NFS-e nacional:** a prova aceita 100, 102, 103 e 107, as "situações possíveis" do `TStat`
  (`tiposSimples_v1.01.xsd` e `v1.02`): gerada, de decisão judicial, avulsa e MEI. Todas descrevem nota gerada.
- **NFS-e: "não consta" encerra a fatura.** Depois da janela do envio, o 404 da DPS na reconsulta do v2 marca a fatura
  `error`, para a v1 não reenviar a DPS de uma referência já substituída.
- **Produção do CT-e Simplificado** é a do modelo `cte` (`Modelo.modelo_de_producao`), como na v1.
- **Fora deste lote:** rota municipal ABRASF, substituição da NFS-e e tributos da DPS no pedido (ONB-120, 122, 130 a 133),
  escalas e nomes da ONB-011/012 nestes modelos, séries e status do serviço no v2.
## 2026-12-17 — Cancelamento de NFS-e, EPEC e eventos de NF-e sem trava durante a rede

Continuação da decisão anterior, com o mesmo desenho e sem migration.

**Cancelamento de NFS-e** (nacional e ABRASF; `app/nfse/cancelamento_em_voo.py`)

- O pedido assinado é gravado no evento `cancelamento_iniciado` e confirmado antes do envio. Outro pedido com ele em voo
  (10 min) recebe 409 `IDEMPOTENCIA_EM_ANDAMENTO`.
- Pedido anterior sem desfecho: o seguinte consulta antes (evento de cancelamento no nacional; nota por RPS na ABRASF).
  Achou, grava o cancelamento com a prova. Nota ativa ou evento inexistente, envia. Consulta sem resposta: 502, nada sai.
- **Mudança de comportamento:** HTTP 500, 502, 503 e 504 no cancelamento e na substituição passam a ser dúvida, como na
  emissão. Na substituição, a substituta fica `processing` em vez de `error`.
- Na substituição municipal, o A1 que não abre para o mTLS deixa a substituta em `error`; antes ela ficava em dúvida e
  bloqueava outra substituição da mesma nota.
- **Limite conhecido:** o cancelamento interrompido (processo que caiu, ou resposta que não chegou) só fecha quando o
  pedido é repetido; o varredor não o retoma. Até lá a nota aparece como autorizada, com o evento `cancelamento_iniciado`
  ou `cancelamento_falhou` na trilha. O integrador resolve repetindo `POST /v1/emissoes/{id}/cancelamento` com o mesmo
  corpo: dentro de 10 min do envio interrompido a resposta é 409 `IDEMPOTENCIA_EM_ANDAMENTO`; depois, o motor consulta o
  autorizador e grava o cancelamento com a prova, ou envia se ele não existe. Depois de um 502 de desfecho desconhecido,
  pode repetir na hora.
- **Mudança de comportamento:** o evento que a SEFIN devolve (no registro ou na consulta) só cancela a nota se o `infPedReg`
  dele trouxer a chave, o ambiente e o grupo do cancelamento desta nota. Senão é dúvida, resolvida pela consulta. Nos demais
  eventos da NFS-e nacional, o de outra nota é 502 `ambiguo`, e nada é registrado.

**EPEC** (`POST /v1/contingencia/{chave}/epec` e a emissão com tpEmis 4)

- A linha é marcada em `epec_motivo` e `proxima_tentativa` (3 min), sem mudar o estado: EPEC não é autorização. Outro EPEC
  ou a transmissão da mesma nota recebe 409. Sem resposta, a linha volta ao que era. Depois de uma queda, a repetição
  continua sendo resolvida pelo 573 do autorizador.

**Eventos de NF-e e NFC-e** (110110, 110111 e 110112; `app/nfe/evento_servico.py`)

- A linha de `nfe_eventos` nasce pendente e reservada, com o XML assinado, antes do envio. O mesmo evento em voo é 409; os
  dois cancelamentos dividem a reserva. Cartas de correção diferentes usam sequências diferentes sem esperar.
- Depois de uma queda, a repetição manda o **mesmo** XML assinado, e o 573 busca a prova na consulta de situação. Na carta
  de correção, só vale a prova com o mesmo texto.
- Recusa, lote recusado, SOAP Fault e A1 que não abre não deixam linha: a sequência fica livre, como antes. Recusa de um
  cancelamento depois de outro sem desfecho é conferida na consulta.
- **Mudança de comportamento:** o 155 ("Cancelamento homologado fora de prazo") cancela a nota como o 135, no v1 e no v2,
  com o `cStat` literal na resposta. Antes o v1 respondia 422 com a nota cancelada no autorizador. Exige a prova completa:
  chave, tipo, sequência e ambiente iguais aos enviados, protocolo, data do registro e `procEventoNFe` válido no XSD. Sem
  ela, a situação é consultada; sem a prova também ali, a resposta é `cancelamento_a_confirmar` (v2: `situacao_incerta`)
  e repetir o pedido consulta de novo.
  - Vale para o 110111 e o 110112: MOC 7.0 Visão Geral, §5.9.4, p. 109; NT 2018.004 v1.00, §2.8, p. 11.
  - Na NFC-e, a mesma página do MOC prevê a rejeição 501 para o cancelamento fora do prazo. A rejeição continua rejeição;
    se o autorizador responder 155 com a prova, vale a resposta dele.
  - O 136 não é cancelamento: é o registro sem a NF-e na base (MOC 7.0, §5.8.5, p. 104), e o cancelamento de chave
    inexistente é rejeitado com 494 (regra 2P12-10, p. 107). Se vier, fica a confirmar, e não conta como prova na
    consulta. Nos outros eventos, 136 continua registrado.
- **Mudança de comportamento:** a prova completa vale para todo registro, não só para o 155. O 135 de um retorno sem a chave,
  o tipo, a sequência, o ambiente ou o protocolo deste evento não cancela nem registra: a consulta decide. Sem a prova também
  nela, o cancelamento fica a confirmar e a carta de correção responde 504 com a linha pendente; repetir o pedido resolve.
  O protocolo que vier no 573 não é gravado.
- Na consulta, o evento e o retorno listados têm de falar desta nota, tipo, sequência e ambiente. O que não confere não
  prova e também não conta como evento ausente: no v2 continua `situacao_incerta`, sem liberar outro envio.
- Eventos da reforma e manifestação do destinatário: retorno de outro evento é 504, e nada é gravado. Estes dois ainda
  seguram a trava da chave durante a rede: não têm coluna de reserva, e criá-la pede migration.
- **Limite conhecido:** a inutilização de numeração da NFC-e, inclusive a do retorno da contingência, ainda segura a trava
  durante a rede (`app/nfe/inutilizacao_servico.py`: a trava é tomada antes da chamada e só sai no commit, depois da
  resposta). O vigia estrito a acusa. Fica para outro lote.
- **Mudança de comportamento:** SOAP Fault nos eventos de NF-e e NFC-e, no v1 e no v2, responde 502 `AUTORIZADOR_RECUSOU`
  (antes era erro interno).
- No v2, o evento que não chegou ao autorizador vira `nao_registrado` na reconsulta, e a linha pendente sai.

**Consultas**: a reconsulta v2 (documento e evento) e as consultas municipais soltam a trava antes da rede. O status da SVC
na emissão continua com a fatura e a trava de idempotência presas: soltá-las gravaria a fatura antes de saber se a SVC
opera, ou mudaria a ordem da emissão. Nada é transmitido nesse ponto.

## 2026-12-17 — Junção da DC-e com o núcleo

- **Numeração por identidade num lugar só:** a DC-e usa `app.dfe_servicos.numeracao` e a `numeracao_identidade` com o
  modelo 99 (migration 0055). A tabela `numeracao_dce`, que nunca saiu desta branch, deixa de existir. O CNPJ do
  contador é o de **quem assina** (NT 2024.001 §3.1), que pode não ser o do remetente.
- **CNPJ com letras na DC-e: recusado, sem data.** A NT Conjunta DF-e 2025.001 v1.00 (§1, p. 4) abrange "NFe, NFCe, CTe,
  CTe OS, GTVe, MDFe, BPe, BPe TM, NF3e e NFCom"; a DC-e não está na lista, e nem o Manual DC-e nem a NT 2024.001 v1.40
  falam do CNPJ com letras. O XSD vigente fecha a questão: `TCnpj` é `[0-9]{14}` e `TChDFe` só tem dígitos
  (`tiposGeralDCe_v1.00.xsd`). Diferente da NFAg e da NFGás, cujo XSD aceita as letras. A recusa é 422
  `CNPJ_ALFANUMERICO_NAO_ACEITO`, com o campo e sem o valor, antes de número e certificado. Cai quando sair o
  pacote da DC-e com o CNPJ novo.
- **O fluxo da DC-e continua o dela** (`app/dce/servico.py`), como o da NF3e: o registro do evento não tem `cStat` na
  fonte (ADR 0030, item 4.5), e o leitor do núcleo (`prova_listada`) exige o 135. O da DC-e (`app.dce.evento.prova_listada`)
  confere o mesmo e mais: pedido e retorno com a chave, o tipo, a sequência e o ambiente desta DC-e, o autor da chave e o
  protocolo da autorização gravada no `evCancDCe`. Antes, só o retorno era conferido, e um pedido de outra DC-e dentro do
  `xs:any` da consulta bastava para cancelar.
- **Evento listado que não prova nada** é ignorado com rastro (id interno e o campo, sem o valor), e a consulta segue:
  cada evento é lido como documento à parte, e um fora do leiaute não derruba a resposta nem esconde o válido. No `/v2`,
  listado sem prova não é ausente: o evento continua incerto, e só a consulta sem evento nenhum dá `nao_registrado`.
- **Mesma declaração refeita em contingência:** `contingencia_offline` fica fora da impressão da `Idempotency-Key`, e a
  repetição devolve a DC-e gravada. Com circuito aberto nada fica gravado no `/v1`, e a mesma chave emite off-line. O
  SOAP Fault não libera outra emissão (decisão da revisão do lote: não prova que a DC-e ficou de fora); a consulta decide.

## 2026-12-17 — Texto que o XML 1.0 não aceita é recusado na entrada da API

- **Uma conferência só** (`app/core/texto_limpo.py`), para toda rota: NUL, controles fora de tab, LF e CR, U+FFFE, U+FFFF e
  substituto solto (XML 1.0, §2.2, produção `Char`) são 422 `PEDIDO_INVALIDO`, com o caminho do campo e sem o valor. Vale
  para o corpo JSON (valor e nome de campo, em qualquer profundidade), os parâmetros de caminho e de consulta e os campos
  de formulário, inclusive o nome do arquivo. Antes, NF-e, NFC-e, NF3e, NFCom, NFAg, NFGás e BP-e respondiam 500 no
  meio da geração (CT-e, MDF-e e NFS-e, 422 sem dizer o campo), e o NUL em parâmetro derrubava a instrução no PostgreSQL.
- **Por que dependência da aplicação**, e não middleware nem tipo de campo: o FastAPI já guardou o corpo lido na requisição,
  então nada é lido duas vezes; ela roda antes das dependências da rota (credencial, cota, banco); e alcança os
  dicionários livres, como o `dados` do evento v2, que um tipo de campo não alcança.
- **Corpo que não é JSON segue igual** (fora o 500 do corpo ilegível, abaixo). O CSV do lote confere as próprias linhas: a linha ruim vai recusada ao relatório,
  com a coluna vazia, e as outras seguem.
- **O que o leiaute recusa a mais** (quebra de linha, caractere acima de `ÿ`) continua com o XSD e as regras do documento.
- **Só a rota que declara corpo tem o corpo lido** (`route.body_field`). Na rota sem corpo nada é lido, nem o upload que
  um anônimo mande para forçar leitura e spool em disco. O FastAPI já leria o corpo da rota que o declara; a conferência
  não acrescenta leitura. Caminho e consulta são conferidos sempre.
- **Profundidade do JSON: no máximo 64 níveis** (`PROFUNDIDADE_MAXIMA`), 422 com o campo `corpo`. O `json` do Python estoura
  a pilha alguns milhares de níveis abaixo; nenhum pedido do motor passa de uma dezena. O `/mcp`, que lê o próprio corpo,
  responde ao JSON fundo demais como ao malformado: o erro de JSON do protocolo (-32700), não 500.
- **Corpo que não é texto** (bytes fora de UTF-8) nas rotas com corpo: o 422 de validação de sempre, sem o `input` em
  bytes. Antes, montar a resposta tentava decodificá-lo e dava 500, em qualquer rota.
- **Cabeçalhos ficam como estão**: o NUL é recusado com 400 pelo servidor HTTP antes da aplicação (`uvicorn`, com
  `httptools` e com `h11`); os outros controles chegam só com o `h11`, e nenhum cabeçalho vai a texto de XML.
- **Defesa em profundidade nos geradores.** A entrada recusa o texto, mas o gerador também pode receber dado gravado antes
  desta conferência. A DC-e converte o `ValueError` do `lxml` em erro de leiaute (`app/dce/gerador.py`). O CT-e e o MDF-e
  já convertem `ValueError` em 422 na rota. **Não têm proteção igual**, e ficam para lote próprio: NF-e e NFC-e
  (`app/nfe/gerador.py`), NF3e (`app/nf3e/gerador.py`), NFCom, NFAg e NFGás (`app/dfe_servicos/leiaute.py`), BP-e
  (`app/bpe/gerador.py`) e a DPS da NFS-e (`app/nfse/dps.py`). Os eventos e as consultas montam XML com texto do pedido
  ou com valor já lido de XML.

## 2026-12-17 — CST, cClassTrib e alíquota do IBS/CBS pelas tabelas oficiais na NF-e, NFC-e, CT-e e CT-e Simplificado

Fontes: tabela de CST/cClassTrib e tabela de crédito presumido do Portal DF-e SVRS
(`sources/oficiais/rtc-tabelas-svrs-2026-12-15/`), planilhas do IT 2025.002 (cClassTrib v1.71 e cCredPres v1.70,
`sources/oficiais/insumos-2026-12-03/tabelas-e-informes/tabelas/`), NT 2025.002-RTC v1.61 (seção 7), NT CT-e 2025.001
v1.14b (§5), NT CT-e 2026.004 v1.02 (§3) e NT CT-e 2026.005 SN v1.01 (§6). Código: `app/rtc/nfe.py`,
`app/rtc/regras.py` (`conferir_pelas_tabelas`), `app/cte/ibscbs.py` e `app/cte/ibscbs_pedido.py`.

- **O que passa a ser recusado** (`422 REGRA_LEIAUTE`, com a regra e a rejeição em `detalhes`):

| Assunto | NF-e e NFC-e | CT-e e CT-e Simplificado |
|---|---|---|
| CST e cClassTrib inexistentes na data, incompatíveis entre si ou fora do modelo | 1020, 1023, 1024, 1025 | 311, 312, 313, 388 |
| `gIBSCBS` vedado ou exigido pelo CST | 1021, 1022 | 314, 315 |
| redução exigida, vedada ou com percentual de outro cClassTrib | 1033, 1074, 1079; 1032, 1007, 1028; 1034, 1046, 1063 | 366, 369, 383; 367, 381, 384; 389, 391, 393 |
| diferimento exigido ou vedado | 1030, 1044, 1061; 1029, 1083, 1090 | 319, 324, 328; 368, 382, 385 |
| tributação regular exigida, vedada ou com código inexistente | 1065, 1114, 1066, 1067 | 330, 322, 331, 332 |
| alíquota que não é a do ano e do ambiente | 1026, 1036, 1037 | 316, 321, 326 |
| estorno de crédito | 1172, 1173 | 303, 304 |
| doação | não há regra na NT | 1056, 1057 |
| monofásico, transferência, ajuste de competência | 1151, 1219 e 1220, 1228 e 1229, 1245 e 1246, 1258 e 1259, os 32 dos subgrupos; 1131, 1132; 1169, 1170 | grupos que o leiaute não tem |
| crédito presumido da operação e da ZFM | 1049, 1175, 1055, 1368, 1053, 1054, 1050, 1058, 1324, 1325; 1138, 1134, 1135 | idem |
| cClassTrib só de nota de débito ou de crédito; `gTribCompraGov` sem `gCompraGov` | 1202; 1144 | idem |

- **Antes do certificado, do número e da rede.** No `/v2` a conferência já era antes; no CT-e as regras rodavam dentro
  do gerador, com o certificado aberto e o número reservado (e devolvido no rollback). As rotas de CT-e e de CT-e
  Simplificado conferem agora o pedido antes (na transmissão, depois da repetição, que só devolve o gravado), e o
  gerador repete a conferência. O Simplificado devolve as recusas de todas as entregas juntas, com o `item`.
- **A data é a da emissão, em Brasília** (a do `dhEmi` do XML). O CT-e e o CT-e Simplificado usavam a data no fuso em que
  o pedido veio: 01h UTC de 1º de janeiro contava como o ano novo.
- **IBS zero no CT-e deixa de passar.** Era aceito porque a exceção (tributação regular) dependia da tabela; com ela, só
  o cClassTrib com o indicador leva zero. O IBS de 2027 e 2028 passa a ser conferido mesmo sem a CBS de 2027 em lei.
- **Só regra certa.** Duas fontes que divergem não recusam (`existe_classificacao` e, agora, `existe_cst`): os CST 100,
  300, 500 e 600, que só a calculadora da Receita tem desde 01/01/2027, ficam com o autorizador, também na NFAg, na NFGás
  e na NFCom. Comparadas as v1.53 e v1.61 da NT 2025.002, as regras ligadas têm o mesmo sentido nas duas e já passaram da
  data de produção; as de `indDecPag` (1324 e 1325) entram com as etapas 2 e 3 da v1.60.
- **Com o autorizador**, porque a fonte não resolve: CBS de 2026 em homologação na NF-e (a NT aceita também a de 2027,
  ainda não publicada) e de 2027 em diante; `gIBSCBS` ausente com CRT 2 e 4 na NF-e ("NT futura"); CBS do CRT 2 na NF-e,
  que depende do `tpRegimeIBSCBS`, campo que o pedido não tem; CBS zero no CT-e com emitente em estado que tem ZFM ou ALC
  (as duas NT descrevem a área de formas diferentes); UB13-40 ("implementação futura"); par entre o CST e o cClassTrib da
  tributação regular.
- **`/v2/capacidades`**: `gTransfCred`, `gAjusteCompet` e `gCredPresIBSZFM` saem da lista de grupos e entram em
  `indisponiveis`, com o motivo. O cClassTrib deles só existe em nota de débito ou de crédito (1202), que o motor não
  emite: o pedido era aceito aqui e recusado sempre pelo autorizador. O esquema do pedido não muda.
- **CT-e OS**: não montava o grupo `IBSCBS`; passou a montar no mesmo dia (item seguinte).
- **NF3e e BP-e**: a tabela tem as colunas (`nf3e`, `bpe`, `bpeta`, `bpetm`) e `conferir_pelas_tabelas` as recebe; falta
  cada documento passar os rótulos da norma dele.

## 2026-12-17 — IBS/CBS no CT-e OS, 1055 pelo CNPJ-Base e inscrição do emitente na SUFRAMA

Fontes: `TCTeOS` do `cteTiposBasico_v4.00.xsd`; NT CT-e 2025.001 v1.14b (§5 e §7), NT CT-e 2026.004 v1.02 (§2 a §5), NT
CT-e 2026.005 SN v1.01 (§3, §4 e §6); NT 2025.002-RTC v1.61 (C22, UB66a a UB66e e UB120-20); MOC 7.0, Anexo XI.01.

- **CT-e OS** (`app/cteos/`): o pedido ganha `ibscbs` (o mesmo formato do CT-e 57: `gIBSCBS`, `gTribSN`, estorno e
  doação), `valor_total_dfe`, `valor_liquido` e `emitente.regime_ibscbs`. As contas, as tabelas (coluna `indCTeOS`), 1055,
  360, 365, 531 e as regras do regime são as de `app/cte/ibscbs.py` (`conferir_documento`, agora comum ao 57 e ao 67), e
  as tabelas são conferidas antes do certificado e do número. O valor a receber passa a ter por teto o `vTotDFe`, como
  no 57 (531, NT 2026.004 §5).
- **Opcional, sem data de obrigatoriedade na fonte**: a regra 001 (rejeição 310, grupo não informado) é "Futura" na NT
  2025.001 v1.14b §5 e, quando valer, excetua os CRT 1, 2 e 4. Pedido sem o grupo gera o mesmo XML de antes.
- **DACTE OS**: quadro "IBS E CBS" igual ao do DACTE, só com o grupo no XML. Os dois ganham as linhas do Simples Nacional
  e do estorno. O Anexo II do MOC é anterior à reforma e não traz modelo.
- **1055 compara o CNPJ-Base** no CT-e, no Simplificado e no CT-e OS. A coluna da regra (NT 2026.004 v1.02 §3, p. 9)
  diz: "o CNPJ-Base/CPF do emitente deve ser diferente do CNPJ-Base/CPF do tomador do serviço". O `79ce0903` tinha passado
  a comparar o documento inteiro com base no texto curto da rejeição ("Doação com CNPJ/CPF do emitente igual do tomador do
  serviço"), que omite o "Base". Vale a regra, que é também a da NFAg e da NFGás. CPF que começa como a raiz continua
  aceito.
- **NF-e, `ISUFEmit`**: o `/v2` aceitava `gALCZFMCBS` sem ter onde informar a inscrição do emitente na SUFRAMA, que a
  UB66a-10 exige (1190): toda nota com o grupo seria rejeitada. Entra `emitente.inscricao_suframa` (opcional, `/v1` e
  `/v2`), com 1185 (município fora da ZFM/ALC), 1186 (dígito pelo MOC 7.0, Anexo XI.01), 1190, 1191 (NCM ou área), 1192
  (processo na Suframa) e 1218 (conta, com a tolerância de R$ 0,01 da NT). Passa a valer a exceção 2 da UB120-20 (créditos
  07, 10, 11 e 13).
- **Não montados no CT-e OS**, como no 57: `gCompraGov`, `gALCZFMCBS` e `ISUFEmit`, `gPagAntecipado` e `gMultaJuros`.

## 2026-12-17 — CT-e OS de transporte de valores exige o fim da prestação (H020a, rejeição 380)

Fonte: NT CT-e 2025.001 v1.14b, §14, p. 20: "UF de fim e Município de Fim da prestação devem estar preenchidos". Código:
`app/cteos/grupo_h.py` (`falta_fim_da_prestacao`) e `app/api/v1/transportes_cteos.py`.

- **Vigência**: "Esta regra será aplicada em produção somente a partir de 05/01/2026". Vale a data de emissão em
  Brasília: a emissão de 04/01/2026 ainda passa em produção. Para homologação a NT não dá data; o cronograma (p. 3 e 4)
  traz a mudança na versão 1.00, já implantada, e a regra vale sempre. A rota que só gera é sempre homologação.
- O campo `fim` já existia no pedido e continua opcional no esquema, porque o excesso de bagagem não o exige.
- A recusa é `422 REGRA_LEIAUTE`, antes do certificado, do número e da rede; o gerador repete a conferência.

## 2026-12-17 — Regras do grupo H do CT-e OS conferidas com o pedido

Fontes: MOC CT-e 4.00, Anexo I, item 2.2; NT CT-e 2025.001 v1.14b, §15, p. 20 (UFs da 617); MOC CT-e 4.00, Visão Geral,
item 12 (CFOP); tabela de municípios do IBGE (`data/ibge_municipios.json`). Código: `app/cteos/grupo_h.py`.

| Assunto | Regras | Rejeições |
|---|---|---|
| município do emitente, do tomador, do início e do fim: na UF e na tabela do IBGE | H085, H086, H089, H090, H117 a H120 | 712, 713, 447, 536, 456, 541, 414, 542 |
| CNPJ e CPF do tomador | H087, H088 | 444, 445 |
| IE do tomador pelo `indIEToma` | H091, H092, H093 | 481, 482, 617 |
| CFOP de transporte | H058 | 676 |
| chave do BP-e referenciado | H029 | 891 |

- **Recusa** `422 REGRA_LEIAUTE`, com o campo do pedido e a regra, todas juntas, antes do certificado, do número e da rede.
  O gerador repete as conferências.
- **Uma implementação só**: município, documento e IE do tomador e CFOP estão em `app/cte/comum.py`, usados pelo CT-e 57,
  pelo Simplificado e pelo CT-e OS. As mensagens e as regras dos dois primeiros não mudaram; a lista de UF da 617 do
  Simplificado continua a da NT 2024.002.
- **Só a 676 do CFOP**: a 519 e a 524 (CFOP pela UF de início e fim) não existem no grupo H, então não se aplicam.
- **Fica com o autorizador a 753 (H021, percurso)**: a regra "será aplicada considerando as divisas possíveis", e não há
  tabela oficial de divisas entre UF versionada. Também a 209 e a 448, dígito da IE por UF.
- Sem tomador (só o excesso de bagagem o dispensa), as regras do tomador não são aplicadas.
- O ano da chave do BP-e vai até o maior entre o de hoje e o da emissão: a regra compara com o da autorização.
- **Guardas que a conferência da entrada matou saem do código.** O `dados` do evento v2 de transporte tinha a própria
  recusa de caractere de controle (`_tem_controle` em `app/api/v2/transportes.py`), e a conferência do pedido de evento
  da NFS-e no XSD traduzia o `XMLSyntaxError` do texto que o XML não aceita (`conferir_no_xsd` em
  `app/nfse/eventos_tipos.py`). Os dois só recebem texto do corpo das rotas v1 e v2: o MCP chama essas rotas por dentro,
  o lote CSV só emite NFS-e e nenhum worker ou reconsulta monta esses pedidos com texto gravado. A chave vem da nota
  gravada, o CNPJ do certificado e o resto do pedido é constante ou escapado. Com a recusa na entrada, as guardas
  nunca disparavam. Os testes de rota que provavam a recusa (`test_onb_040_dados_fora_do_leiaute_nao_ficam_na_linha_do_tempo`
  nos dois arquivos, `test_v1_texto_fora_do_leiaute_e_422_sem_envio`) continuam e passam pela conferência da entrada.

## 2026-12-18 — `app/nfe/autorizacao.py` e `app/nfe/retorno.py` saem; o retorno real passa pelo leitor em uso

Nada em `app/` nem em `scripts/` chamava os dois módulos: a emissão e a contingência leem o `retEnviNFe` por
`app.nfe.servico.interpretar_autorizacao`, o recibo por `app.nfe.recibo.interpretar_retorno` e o status por
`ClienteSefaz.chamar` (`RespostaSefaz`). O `retorno.py` só reconhecia o `cStat` 100 (não o 150) e o `autorizacao.py`
consultava o recibo em laço, coisa que o motor não faz. Teste que só prova módulo morto não prova nada do motor.

- **Portados** para `tests/test_nfe_retorno_autorizacao.py`, contra `interpretar_autorizacao`, por não terem equivalente:
  lote 104 sem protocolo não autoriza; denegação (110) sai como desfecho da nota, sem autorização; rejeição com `nProt`
  não prova autorização; retorno sem `cStat` nem protocolo nunca autoriza por omissão.
- **XML real**: `tests/test_retorno_real_sefaz.py` lê `sefaz_go_status_homolog_2026-11-26.xml` (o único XML real de
  retorno versionado) por `ClienteSefaz.chamar`, o caminho do status da v2 e da SVC.
- **Saíram com equivalente**: 104 com protocolo 100 e os campos da prova (`test_nfe_protocolo_resposta.py`,
  `test_nfe_emissao_servico.py`); rejeição no lote e rejeição sem `nProt` (`TestRecusasDoLeiaute`,
  `test_lote104_rejeicao_204_sem_nprot`); 103/105 com recibo (`test_lote103_preserva_recibo`,
  `test_cstat_105_guarda_recibo_e_nao_autoriza`); consulta do recibo (`test_nfe_recibo.py`); Fault definitivo
  (`test_nfe_transporte.py`); DOCTYPE recusado no leitor em uso (`test_xml_seguro.py`, `nfe.soap` e `nfe.recibo`).
- **Saíram por não existir mais o comportamento**: o ciclo `enviar_lote` → `autorizar` → `consultar_recibo` com laço e
  cota (a emissão é síncrona e o recibo é consultado pela rota, um pedido por vez); "elemento não é retorno da SEFAZ" e
  `ler` preservando o XML (o leitor em uso recebe a `RespostaSefaz` já desenvelopada, com o bruto em `xml`); a
  `Situacao` `lote_processado`/`indefinida`, que só existia no módulo apagado.
- **Achado, corrigido no mesmo lote** (seção abaixo): `POST /v1/nfe/recibos/{recibo}` não tratava o SOAP Fault.
- `docs/auditoria_inicial.md` continua citando os dois arquivos: é registro histórico de 26/11 e não muda.

## 2026-12-18 — SOAP Fault na consulta de recibo e de situação da NF-e é recusa do autorizador

`POST /v1/nfe/recibos/{recibo}` e `GET /v1/nfe/{chave}/situacao` passam pela mesma chamada protegida
(`_protegido`, em `app/api/v1/nfe_consulta.py`), que tratava circuito aberto e falha de transporte mas não o
`ErroSefazDefinitivo`: o SOAP Fault da SEFAZ subia como exceção e a rota respondia 500.

- Fault vira `502 AUTORIZADOR_RECUSOU` (`retryable=false`), como no status da SVC, na consulta dos transportes e na
  emissão. Não é repetido (uma chamada só) e nada é gravado no documento: a exceção sai antes da leitura do retorno.
- A resposta leva só o código do Fault (`motivo` "SOAP Fault soap:Sender"); o texto do autorizador fica de fora,
  porque pode repetir o pedido, e a chave consultada carrega o CPF do emitente pessoa física (série 910-969).
  `ErroSefazDefinitivo` ganhou o atributo `codigo` para isso; a mensagem da exceção não mudou.
- Falha transitória (HTTP 5xx, tempo esgotado, conexão) continua `504 AUTORIZADOR_INACESSIVEL`, com
  `retryable=true`.
- Testes pela rota em `tests/test_nfe_recibo.py` (Fault com CPF no texto e 5xx) e `tests/test_nfe_consulta.py`
  (Fault na situação); cinco mutantes do tratamento, cinco mortos.


## 2026-12-18 — O texto do SOAP Fault não segue na cadeia de exceções

Revisão do lote (DeepSeek, procedente): o `raise ErroDeCliente(...) from exc` da consulta de recibo guardava o
`ErroSefazDefinitivo` como causa, e `formatar_excecao` mostra a mensagem das exceções do `app`. Com `exc_info`, o texto
do Fault (que pode repetir a chave com CPF) ia para o log, justamente o que o tratamento dizia suprimir. O mesmo valia
para as outras traduções de Fault, várias com o texto também no `detalhe`.

- `ErroSefazDefinitivo.retirar_texto()` devolve o texto e deixa na exceção só o código do Fault. Toda tradução em
  erro de cliente começa por ele e levanta com `from None`; o texto vai só onde o contrato já o devolvia (`motivo`, a
  rejeição gravada, a anotação da tentativa), nunca no `detalhe`, que é a mensagem do `ErroDeCliente`. O `__context__`
  continua sendo a exceção original, já sem o texto.
- 36 traduções em rotas v1 e v2, contingência, CT-e, MDF-e, DF-e de serviço, BP-e, DC-e e NF3e. Ficam sem
  `retirar_texto` as consultas de status do serviço (o pedido leva só UF e ambiente) e os dois serviços que relançam a
  mesma exceção para a rota traduzir.
- `tests/test_fault_sem_texto.py`: inventário pela árvore sintática (todo `except ErroSefazDefinitivo` tira o texto,
  levanta com `from None`, não usa a exceção depois e não põe o texto no `detalhe`; exceções com motivo), o
  `ErroDeCliente` da consulta de recibo (`__cause__` nulo, `__suppress_context__` verdadeiro, contexto sem o CPF) e o
  log com `exc_info` pelo `FormatadorJSON` sem o CPF. O inventário achou um ponto que gravaria só o código na anotação
  da tentativa de contingência da NF-e; corrigido para gravar o texto, como antes.

## 2026-12-19 — Política única para o SOAP Fault: só o código sai da camada de transporte

Revisão do lote (Codex e DeepSeek, procedente): depois de 18/12, só a consulta de recibo e a de situação da NF-e
devolviam só o código; as outras traduções punham o texto do Fault em `motivo`, em `rejeicao.xMotivo` e na anotação
da tentativa de contingência. A regra do projeto é que a mensagem de erro diz o campo, nunca o valor, e o Fault pode
repetir valores do pedido (a chave com CPF, o destinatário, o passageiro).

- **O `ErroSefazDefinitivo` nasce sem o texto.** `ClienteSefaz` levanta `SOAP Fault <código>` (atributo `codigo`); o
  texto (`Reason/Text`, `faultstring`) só é separado por `extrair_falha` e ninguém o lê. Saiu o
  `retirar_texto()` de 18/12, que ficava sem uso.
- **Resposta e banco levam só o código**: `motivo`, `detalhe`, `rejeicao.xMotivo`, a anotação da tentativa
  (`ultimo_motivo`), `mensagem_status` e a linha do tempo do v2, em todas as 45 traduções de Fault (status do
  serviço inclusive).
- **NFS-e municipal (ABRASF)**: o `ErroSoap` do Fault do provedor passa a `SOAP Fault do provedor (<código>)`; o XML
  de retorno guardado, já mascarado, continua sendo a resposta bruta para auditoria. Nenhum lugar novo guarda o texto.
- Nenhum tratador, log ou retentativa dependia do `__cause__`: `com_retentativa` classifica pelo tipo, e só
  `formatar_excecao` lê a cadeia.
- **Mudança para o cliente da API**: o texto do Fault deixa de aparecer em `motivo` (e em `xMotivo` da rejeição do
  v2). Fica `SOAP Fault soap:Sender` ou `SOAP Fault soap:Receiver`; o `codigo` do erro (`AUTORIZADOR_RECUSOU`) e o
  status (502) não mudam.
- Testes: `tests/test_fault_sem_texto.py` (o texto só é lido em `app/nfe/soap.py`; todo `except ErroSefazDefinitivo`
  usa só a mensagem ou `codigo`; a exceção nasce só com o código, SOAP 1.1 e 1.2), consulta do BP-e e emissão da
  NF-e em SVC pela rota (Fault com CPF fora da resposta e do banco) e o Fault do ABRASF.

## 2026-12-19 — Gates de apoio: o que conta como teste, e quando a medição de mutação se reaproveita

Correção dos achados médios do lote C (ferramental e testes fracos). Decisões que mudam o que um gate aceita:

- **Mapa ONB (`scripts/gerar_mapa_onb.py`).** Requisito `atendido` só conta com teste de verdade: função `test*`
  coletável pelo pytest (módulo ou classe `Test*` sem `__init__`), não pulada (`skip`, `skipif`, `xfail`, `pytestmark`,
  `pytest.skip()` direto no corpo) e com corpo, que traga o id **no nome** (`test_onb_031_...`) ou em **literal de
  texto** do código. Comentário, docstring, cabeçalho de módulo e auxiliar que não é teste não contam. Id inexistente no
  registro continua sendo apontado em qualquer lugar. Consequência: 11 ids que estavam `atendido` só tinham citação em
  docstring ou comentário (010, 011, 012, 015, 072, 111, 210, 220, 221, 222 e 224) e passaram a `parcial`, com a nota
  dizendo isso. Não é regressão de código: é lacuna que o gate antigo escondia. Voltam a `atendido` quando o teste que já
  os cobre passar a citar o id no nome ou em literal.
- **Retomada da mutação (`scripts/mutacao.py`).** O resultado guardado só é reaproveitado com mesmo código do módulo,
  mesmos testes, mesmo grupo (crítico ou não), mesmo `--limite` (sem limite, só se a medição cobriu todos os pontos) e
  o mesmo `scripts/mutacao.py` (SHA-256). Registro antigo, sem `limite` e `versao`, é medido de novo. Falha de conexão
  ou memória repetida em três rodadas só aborta a medição se o controle (o mesmo pytest sem a mutação) também falhar;
  se o controle passa, o mutante é quem a provoca e conta como morto. Baseline que estoura o prazo não é mais dito
  "já falha".
- **Carga multi-instância.** `authorized` sem prova gravada não explica a lacuna do próprio número: fica em
  `lacunas_sem_explicacao`, à vista, em vez de sair como "documento authorized".

## 2026-12-19 — Incidente: teste montou o cliente real da SEFIN; duas travas contra rede real nos testes

**O que aconteceu.** Em 2026-12-18, entre 17h e 21h (horário de Brasília), durante a correção de `GET /v2/pendentes`,
um teste em escrita (`tests/test_v2_pendentes_efetivo.py::test_nfse_incerta_reconciliada_pela_v1_sai_da_lista_e_do_total`)
chamou `app.nfse.servico.reconciliar_pendentes(sessao_db, idade_min=-1)` **sem adaptador**, duas vezes. Sem adaptador o
varredor montava `SefinNacionalClient` direto (`_cliente_da_reconciliacao`), ignorando `NFSE_ADAPTER=mock`, e tentou
**consultar uma DPS** na SEFIN Nacional de homologação com o **certificado sintético** da suíte (AC de teste). Não era
emissão: só a consulta da DPS de uma nota incerta. A tentativa terminou em `ErroSefin` (`reconciliacao_inconclusiva`).
**Não se sabe se a requisição saiu da máquina**: o erro não guarda se a falha foi de DNS, de conexão ou de TLS, e não
havia bloqueio de rede na suíte. O worker não tem o defeito: ele passa `montar_adapter(settings)`, que entrega o dublê.

**Causa.** O cinto de `tests/conftest.py` (`NFSE_ADAPTER=mock`) só valia para quem passava pela fábrica de adaptadores.
Cinco pontos montavam o cliente real direto (`adapter or SefinNacionalClient(...)`): a emissão e a reconciliação
(`app/nfse/servico.py`), a substituição (`app/nfse/substituicao.py`), o cancelamento (`app/nfse/cancelamento.py`) e os
eventos (`app/nfse/eventos.py`). E nada impedia um teste de abrir conexão para fora.

**Decisão: duas travas que se cobrem.**
1. **No código** (`app/core/rede_real.py`): com `ENVIRONMENT=test` ou `NFSE_ADAPTER=mock`, nenhum cliente real de
   autorizador é montado — erro `RedeRealBloqueada` com as chamadas do `app` que pediram o cliente. A recusa fica no
   ponto comum de cada borda: `app.nfse.transport.criar_cliente` (SEFIN Nacional e ADN), `app.nfe.transporte.TransporteHTTP.enviar`
   sem cliente injetado e fora do loopback (SEFAZ, Ambiente Nacional e o webservice municipal ABRASF, que usa o mesmo
   transporte; o mTLS medido contra um servidor em `127.0.0.1` passa) e
   `app.integra_contador.servico.transporte_real` (Serpro). Os cinco pontos da NFS-e passam por
   `app.nfse.factory.cliente_sefin`: o adaptador que veio, o dublê com `mock`, o real só fora disso. Produção não
   muda: `ENVIRONMENT=production` com o adaptador real monta o cliente real.
2. **Na suíte** (`tests/conftest.py::sem_rede_externa`, autouse, sem plugin): socket (`connect`, `connect_ex`,
   `create_connection`), a conexão do laço do asyncio (`create_connection` e `sock_connect`, porque no Windows o laço
   conecta por `ConnectEx`) e o DNS (`getaddrinfo`) só para loopback e os hosts de `TEST_DATABASE_URL`, `DATABASE_URL`
   e `REDIS_URL`. A tentativa ergue `SaidaDeRedeBloqueada` com o destino, e o teste falha no fim mesmo que o código
   engula a exceção.

Provas em `tests/test_rede_bloqueada.py`; o varredor sem adaptador agora usa o dublê configurado.

**Exceções declaradas à trava do código** (fixture `cliente_real_com_rede_trocada`, que libera só a trava do código; a
de rede continua ativa): os testes que conferem a **montagem** do cliente real com os métodos de rede trocados —
`tests/test_nfse_leiaute_102_servico.py::test_timeout_grava_a_versao_e_a_reconciliacao_usa` e
`::test_configuracao_101_vai_de_ponta_a_ponta`, `tests/test_nfse_rede_livre.py::TestRetomada::test_cliente_real_abre_uma_vez_e_e_fechado`,
`tests/test_nfe_transporte_http.py::TestMutualTLS::test_ssl_context_vai_para_verify` e
`tests/test_integra_contador_rotas.py::test_transporte_real_exige_o_e_cnpj_do_contratante`,
`tests/test_cofre_geradores_ramos.py::TestTransporteDaSefin::test_cliente_usa_o_contexto_tls_do_certificado` e
`tests/test_ramos_plataforma.py::TestClienteHttp` (os dois, com `httpx.Client` trocado). Os dois de
`tests/test_nfse_substituicao_nacional.py` que trocavam `SefinNacionalClient` passam a trocá-lo na fábrica.

## 2026-12-19 — A trilha do MCP guarda um resumo da chave de idempotência, nunca o texto

**O defeito.** O servidor MCP grava a trilha antes de a rota validar o pedido e gravava a chave de idempotência como
veio, em `recurso_id` e em `detalhe.idempotency_key`. Duas consequências: uma `pedido.referencia` como "Maria Silva
123.456.789-09" ficava na trilha, que é append-only; e a chave de `emitir_nfse_municipal`, que a rota aceita com até 128
caracteres, estourava `recurso_id` (80) a partir de 81, e a primeira etapa falhava sem devolver o token (provado no
PostgreSQL: `value too long for type character varying(80)`). O `modelo` fora do catálogo entrava do mesmo jeito.

**Decisão.** `recurso_id` leva `h1:` e o HMAC-SHA256 em hexadecimal (67 caracteres, para qualquer entrada) de tenant e
chave (`app.core.auditoria_cadeia.resumo_do_chamador`), em todos os desfechos. `detalhe` deixa de repetir a chave, e o
`modelo` só entra se for um dos que a ferramenta aceita. Sem migration.

- **Por que HMAC e não hash simples.** Há cerca de um bilhão de CPFs válidos: contra um SHA-256 sem segredo, testar todos
  leva segundos, e o resumo valeria pelo CPF. A chave do HMAC deriva da chave-mestra (HKDF, rótulo próprio), que não
  está no banco: só com a cópia do banco não há força bruta.
- **Por que não o sal que a trilha já tem (ADR 0041).** O sal do compromisso fica na mesma linha, ao lado do resumo, e muda
  a cada evento: não segura força bruta de quem tem o banco e impede a correlação.
- **Correlação.** A mesma chave dá o mesmo resumo no tenant; em outro tenant, um resumo sem relação.

**Limites.** Quem tem a chave-mestra ainda consegue testar CPFs, então o resumo é pseudônimo, não dado anônimo, e a
eliminação de dado pessoal da ADR 0041 continua valendo para `recurso_id`. Trocar a chave-mestra interrompe a correlação
com os eventos anteriores. Em desenvolvimento e teste sem chave definida, a chave-mestra é fixa e pública. Quem lê a
própria trilha pode repetir uma chave suspeita e comparar o resumo, mas só dentro do próprio tenant e uma chamada por vez.

**As rotas do `/v2`**, que gravavam a chave crua em `detalhe.idempotency_key`, passaram ao mesmo resumo no lote dos defeitos
ONB (ver a seção dele).

## 2026-12-19 — NFS-e nacional: rejeições do Anexo I e II v1.02 conferidas na fonte

Origem: conferência de leitura que usou como lista as rejeições citadas por um emissor de terceiro. Cada item foi
conferido de novo na planilha oficial antes de mudar código. Fontes, todas em `sources/oficiais/`:
`nfse-nacional-v102-2026-12-14/anexo_i-sefin_adn-dps_nfse-snnfse-v1-02-20261210.xlsx` (aba "RN DPS_NFS-e 1.02"),
`nfse-nacional-v102-2026-12-14/anexo-ii-sefin-adn-pedregevt-evt-snnfse-v1.02-20261208.xlsx` (abas
"RN EVENTO_PED.REG.EVENTO", "RN EVENTOSxEVENTOS" e "TIPO EVENTOS DE NFSe"), `faq-nfse-v1.5-20261123.html` e
`adn-distribuicao-2026-12-13/prod-res-manual-municipios-apis-adn-snnfse-v2-1-20261123.pdf` (seção 1.5). As linhas
citadas são as da planilha.

### `totTrib` da ME/EPP (E0712) — defeito corrigido

- **Regra** (linha 602): para ME/EPP "indTotTrib nunca poderá ser informado". O gerador mandava `indTotTrib` para a
  ME/EPP sem percentual, e a rota **sempre** caía nesse ramo: o serviço de emissão não passava percentual nenhum.
- **O que a ME/EPP informa**: `TCTribTotal` (XSD 1.01 e 1.02) é `xs:choice` obrigatório de `vTotTrib`, `pTotTrib`,
  `indTotTrib` e `pTotTribSN`. A E0712 tira só o `indTotTrib`. O `pTotTribSN` **não é obrigatório**: o XSD dá a escolha
  e a FAQ v1.5, assunto 20.5, o chama de facultativo. Por isso não há 422 por falta dele.
- **Decisão**: ME/EPP sai com `pTotTribSN` quando `tenant_fiscal_configs.extra["p_tot_trib_sn"]` existe (alíquota
  nominal da faixa, FAQ 20.5) e, sem ele, com `pTotTrib` — o mesmo grupo de percentuais por esfera que o não optante já
  usava (E0713, linha 603). O MEI continua com `indTotTrib` (E0710, linha 605). Valor de `p_tot_trib_sn` fora do
  `TSDec2V2` (0 a 99,99, até 2 casas decimais: 99,995 sairia `100.00`) é 422 local (`RegraDpsRecusada`, campo
  `p_tot_trib_sn`), antes do certificado e do número, sem ecoar o valor; vale também na substituição.
- **Percentual zero é informação ao consumidor.** Sem configuração, os percentuais por esfera saem `0.00`, como já
  acontecia com o não optante: a nota declara carga tributária zero. O motor não inventa percentual. A resposta da
  emissão (`EmissaoOut`) não tem canal de avisos, então o efeito e o `p_tot_trib_sn` estão na descrição de
  `simples_nacional` em `PUT /v1/me/config-fiscal` e em `docs/ONBOARDING-HOSPEDADO.md`. **Pendência do dono**: exigir o
  percentual (422) e criar o campo na API, que hoje não existe (só `extra`, como `c_ind_op` e `reg_ap_trib_sn`).
- **As duas fontes se contradizem.** FAQ NFS-e v1.5, de **23/11/2026**, assunto 20.5: para ME/EPP o `pTotTribSN` é
  facultativo "caso o emitente marque indTotTrib = 0". Anexo I v1.02, de **10/12/2026**, linha 602 (E0712): para ME/EPP
  `indTotTrib` "nunca poderá ser informado". Prevalece o Anexo: é a regra que o autorizador executa (efeito "Rej."), é
  posterior à FAQ, e a FAQ é texto de orientação. A E0712 também está no Anexo I v1.01 (24/11/2026,
  linha 595), um dia depois da FAQ: a correção vale para os dois leiautes.

### Exceção do MEI na rota (E0039)

- **Regra** (linha 178): o município emissor tem de estar parametrizado para os emissores nacionais, "exceto quando: 1)
  o emitente da DPS for MEI (opSimpNac = 2) na data de competência da NFS-e; ou 2) [...] ME/EPP [...] a partir de
  01/11/2026". A FAQ v1.5, assunto 5.7, confirma. `app/nfse/roteamento.py` agora manda o MEI para o nacional, com o
  parâmetro municipal confirmado ou não. A regra não traz data de corte para o MEI.
- **Regime na competência**: a E0039 olha o regime "na data de competência". A pendência `REGIME-NA-COMPETENCIA` foi
  fechada com o regime por vigência no cadastro (seção "NFS-e do `/v2` com o conteúdo fiscal no pedido").
- **O que não mudou**: E0037, E0038 e E0016 (linhas 176, 177 e 165) conferem o **convênio** e só dispensam MEI e ME/EPP
  nos códigos 99.02.01, 99.03.01 a 99.03.05, 99.04.01 e 99.05.01 — não é dispensa geral do MEI. Convênio é cadastro do
  Sistema Nacional: a recusa vem da SEFIN, com mensagem oficial e orientação em `app/nfse/errors.py`. A frase da FAQ
  (assunto 1.2) "operações do item 99, sempre liberadas" não está na E0039 para quem não é MEI nem ME/EPP: sem ramo.
- A mensagem oficial da E0039 junta MEI e ME/EPP numa frase só com a data de 01/11/2026; a regra (coluna de regras) as
  separa. Vale a regra.

### Recusas locais da DPS (`ErroRegraDps`, com a regra e o campo, sem o valor)

| Regra | Linha | O que se recusa |
|---|---|---|
| E0010 | 161 | série fora de 1 a 49999 (aplicativo próprio); o limite tem teste |
| E0015 | 164 | competência posterior à data de emissão |
| E0202 | 263 | CNPJ do tomador igual ao do prestador (só CNPJ, como a regra) |
| E0246 | 292 | país `ZZ` no tomador no exterior (observação 2: proibido na DPS enviada à Sefin Nacional) |
| E0247 | 301 | e-mail do tomador sem `@` ou sem domínio com ponto (o "etc." da regra não foi inventado) |
| E0316 | 379 | NBS que não existe na tabela do Anexo B versionada (`app/tax/data/nbs.json.gz`) |
| E0318 | 380 | exportação (tomador ou intermediário no exterior, ou `cPaisPrestacao`) emitida pelo prestador sem NBS |
| E0370 | 401 | os 13 subitens de obra: a biblioteca não monta o grupo `obra` |
| E0390 | 418 | item 12 e subitem 17.10 sem `atvEvento` |
| E0304 | 371 | `cPaisPrestacao = BR`: o XSD aceita, a regra não; sem a recusa, contava como exportação |
| E0529 | 525 | exportação (`tribISSQN = 3`) pelo prestador com prestação no Brasil, quando o ISSQN do serviço é devido no local da prestação, ou no do tomador com endereço no Brasil (cenários 6, 10, 34, 38, 66 e 80) |
| E0590 | 532 | a mesma exportação nos outros seis cenários (2, 30, 58, 62, 72 e 76) sem `cPaisResult` |
| E0532 | 528 | serviço 99.XX.XX sem `tribISSQN = 4` |
| E0850 | 606 | grupo IBS/CBS com competência anterior a 01/01/2026 |

- **E0529 ou E0590, uma por caso**: as duas cobrem os 12 cenários sem se sobrepor, e o que as separa é o local de
  incidência, lido da aba MUN.INCID_INFO.SERV_ISSQN (58 códigos no local da prestação e o 17.05.01 no tomador; um teste
  confere os conjuntos com a planilha). O 11.03.01 está na planilha de incidência como do prestador e na linha 16 da aba
  de regras como do local da prestação: vale a aba de incidência, e o texto da recusa cita as duas regras.
- A rota decide `tribISSQN` sozinha: no 99 ela agora manda 4 (E0532) e sem `pAliq` (E0602, linha 567). Antes mandava
  1, rejeição certa para os fatos geradores 99.03, 99.04 e 99.05 da NT 009.
- Fixtures de teste que usavam o NBS `123456789` (inexistente) passaram a usar códigos da tabela.

### Ficam com a SEFIN (cadastro ou parametrização do Sistema Nacional)

E0025 (CNC, linha 170), E0041 (endereço do CNPJ, linha 179), E0116 e E0119 (CNC, linhas 221 e 222), E0160 (cadastro do
Simples, linha 247), E0190 e E0207 (cadastros CNPJ e CPF, linhas 261 e 267), E0540 (parametrização do município,
linha 531), E0016, E1270, E0037 e E0038 (convênio), E0018, E0020 e E0023 (datas de inscrição no CNPJ, no CPF e no CNC) e
E0855 (IBS/CBS obrigatório, linha 608). Cada uma tem a mensagem oficial e a orientação em
`app/nfse/errors.py` (`REGRAS_REMOTAS`), e teste de que a recusa volta classificada como `REJEICAO` com o código.

**E0310 (código fora da lista nacional) também fica com a SEFIN**: a lista versionada (Anexo I, aba
MUN.INCID_INFO.SERV_ISSQN, igual à do Anexo I v1.01 e à aba LISTA.SERV.NAC. do Anexo B) termina em 99.01.01 e não traz
99.02.01, 99.03.01 a 99.03.05, 99.04.01 e 99.05.01, que o próprio Anexo I cita (E0016, E0037, E0038) e que a NT 009
criou. Recusar localmente com ela reprovaria o que a SEFIN aceita.

### Cancelamento (Anexo II v1.02, aba "RN EVENTO_PED.REG.EVENTO")

- E0822 (prazo, linha 33), E0823 (valor, linha 34), E0824 (sem tomador, linha 35) e E0827 (tributo recolhido, linha
  36) são de nível 3, "conforme parametrização do município". **Não há prazo de 730 dias na fonte**: cada município
  parametriza o seu, e o motor não tem essa parametrização. Ficam com a SEFIN, com mensagem e orientação no catálogo.
- E0840 (linha 40) remete à aba "RN EVENTOSxEVENTOS": na coluna "Cancelamento de NFS-e", as linhas 6 a 14, 18 e 19
  trazem "X" (cancelamento, substituição, análise fiscal e seus desfechos, as quatro confirmações, anulação da rejeição
  e cancelamento por ofício). Evento desses já registrado nesta base recusa o cancelamento com 409, antes do
  certificado e sem pedido gravado. O bloqueio por ofício ("X/V", linha 20) fica com a SEFIN; as rejeições ("V") não
  impedem.

### DANFSe do ADN: pronto e desligado

- **Pendência nomeada (`PENDENCIA_ROTA_DANFSE`): falta a documentação oficial da API do DANFSe.** O manual do ADN v2.1
  (seção 1.5.2) dá só a rota relativa `GET /danfse/{chaveAcesso}`, e a página oficial das APIs
  (`F-ADN-APIS-ENDERECOS-20261213`) não lista essa API. Contrato de API sem fonte versionada não sai ligado.
- **Decisão**: nenhuma chamada sem `NFSE_DANFSE_BASE_URL_HOMOLOGACAO` ou `NFSE_DANFSE_BASE_URL_PRODUCAO`, vazias por
  padrão e só `https`. Uma por ambiente: nota de produção não é consultada no endereço da homologação. Sem a base, o
  certificado nem é aberto e o DANFSe é o gerado aqui. O destino continua passando pela lista de hosts oficiais.
- `X-DANFSe-Origem` diz `propria` ou `adn`. `X-DANFSe-Reserva` diz o motivo da geração própria: `rota-sem-fonte`,
  `host-nao-permitido` (base fora dos hosts oficiais e da lista de espelhos), `sem-certificado`, `certificado-inutilizavel`, `leiaute-sem-endpoint`, `xml-ilegivel`, `sem-chave`, `nota-nao-vigente`, `adn-sem-nfse` ou
  `adn-<tipo do erro>`. Emissão sem XML autorizado, ou com XML que não se lê, é 422 sem consultar o ADN.
- O cliente real nasce em `app/nfse/factory.py` e o dublê vem de `duble_da_nota`, com a nota gravada. O uso do
  certificado é gravado antes da consulta: nada fica travado no banco durante a rede.
- O `GET /v2/nfse/documentos/{referencia}/pdf` continua com a geração própria (o `ETag` dele depende do PDF
  determinístico).

### Pendente por falta de fonte versionada

- **E0234, E0446 e E0454** não constam do Anexo I v1.02 (nem do v1.01): nada a implementar nem a catalogar.
- **Resoluções CGSN 191/2026, 169/2022 e 189/2026** não estão em `sources/`: nenhuma regra delas foi usada.

## 2026-12-19 — A nota sai com a competência pedida, ou não sai

**Defeito (alto).** `POST /v1/emissoes`, o `/v2`, o lote de RPS, a venda, os parceiros e o CSV aceitavam `competencia` de
outro mês, gravavam esse mês na fatura (que decide a rota e a apuração) e emitiam a nota com a data do dia: `dCompet` na
DPS e `Competencia` no RPS. A fatura dizia novembro e o documento, dezembro.

**Fonte.** Anexo I v1.02, aba "LEIAUTE DPS_NFS-e 1.02", linha 114: `dCompet` é "Ano, Mês e Dia (AAAA-MM-DD)", "a data da
prestação do serviço". ABRASF 2.04 (`nfse-v2-04-errata.xsd`): `Competencia` é `xsd:date` obrigatório, sem outra regra.

**Decisão.**

- Campo opcional `data_competencia` (AAAA-MM-DD) nos dois contratos de emissão, no item do lote de RPS, na substituição,
  no serviço da venda, nos eventos DZ23 e Brizu e numa coluna do CSV. É a data que vai no documento.
- Com `competencia` junto, o mês tem de ser o mesmo (422). `competencia` de mês diferente do da emissão (Brasília) sem a
  data é 422, antes do certificado e do número, com o campo a informar. **O motor não inventa o dia.** Mês corrente sem
  data continua como era: o dia da emissão.
- Em `/v1` e `/v2` a recusa vem antes de criar a fatura: a chave de idempotência continua livre. Em parceiro nada é
  gravado, e o mesmo `evento_id` volta com a data. No CSV a linha recusada continua inteira no relatório. Fatura antiga,
  nunca transmitida e sem a data, é completada pelo reenvio; o resto do payload guardado não muda.
- Venda: conferida ao registrar, porque o corpo não muda depois. A emissão adiada (nenhuma regra emite no registro) é
  tratada na seção "Venda adiada: o corpo gravado tem de servir no mês do pagamento", logo abaixo.
- **Sem migration.** A data fica em `Invoice.payload`, já persistido. A retomada e a reconciliação reenviam ou consultam o
  XML assinado, que já a tem. Campo nulo não entra na comparação da repetição: fatura e lote antigos continuam iguais.

**Que data cada ponto usa.**

| Ponto | Data | Fonte ou motivo |
|---|---|---|
| `dCompet` (DPS), `Competencia` (RPS) | competência | leiautes acima |
| `dhEmi`, `DataEmissao` do RPS | emissão | é o instante do documento |
| rota do MEI e da ME/EPP | competência (mês) | E0039, linha 178: "na data de competência"; o corte é 01/11/2026, primeiro dia do mês |
| `cIndOp` (Anexo VII) | competência (era a emissão) | linhas 610 e 611: a calculadora é consultada com a "data de competência" |
| grupo IBS/CBS | competência | E0850, linha 606; E0855, linha 608 |
| alíquota do ISSQN, `opSimpNac` | competência | regime por vigência no cadastro; a SEFIN confere (E0160) |
| versão do leiaute e endpoint | emissão | ADR 0017: depende de quando o serviço passou a receber o 1.02 |
| tabela NBS e grupos da NT 009 | sem data | a NBS 2.0 versionada não tem vigência; a conferência prévia usa a mesma competência da DPS |
| procuração | emissão | a DPS é assinada hoje: pela competência, uma procuração vencida "voltaria a valer" |
| prazo da substituição (730 dias) | emissão | conta da geração da nota original |
| apuração | competência (mês da fatura) | agora é sempre o mês do documento |
| laudo (`calculo_audit.data_emissao`) | emissão | a coluna é a data da emissão; a competência está na fatura ligada ao laudo |
| substituta nacional | a data da substituída | E0059 a E0064, linhas 189 a 194 |
| substituta municipal | a pedida, ou o dia da emissão | o leiaute ABRASF versionado não diz que a competência se mantém |
| mês corrente | Brasília (era UTC) | às 21h do último dia do mês o UTC já está no mês seguinte |

**Regras de `dCompet` do Anexo I v1.02.** Locais: E0015 (linha 164, posterior à emissão) e E0850 (linha 606, IBS/CBS antes
de 01/01/2026). Ficam com a SEFIN, no catálogo: E0016, E1270, E0018, E0020, E0023 e E0025 (linhas 165 a 170: convênio,
CNPJ, CPF e CNC) e E0855 (linha 608): a FAQ v1.5, assunto 15.1, diz que até 31/12/2026 a falta do grupo "não rejeita" e
escalona a data por serviço e regime. A FAQ, assunto 23.1, confirma "competências passadas, nunca futuras". No municipal,
data futura não é recusada pelo motor: o ABRASF versionado não a proíbe.

**Parceiros.** Recusa local que não tinha tratamento próprio (rota, regra da DPS, competência) saía como erro 500 para o
DZ23 e o Brizu, que repetiriam para sempre. Agora é 422 `pedido_recusado`, com o motivo, sem gravar nada.

**Notas já autorizadas com a divergência.** Não foram alteradas. Para achá-las, compare o mês da fatura com o do XML:

```sql
SELECT i.id, i.competencia, substring(d.xml_autorizado from '<(?:[A-Za-z0-9]+:)?(?:dCompet|Competencia)>([0-9-]{10})') AS no_documento
  FROM invoices i JOIN fiscal_documents d ON d.invoice_id = i.id
 WHERE i.tipo_documento = 'nfse' AND i.status = 'authorized'
   AND substring(d.xml_autorizado from '<(?:[A-Za-z0-9]+:)?(?:dCompet|Competencia)>([0-9-]{7})') <> i.competencia;
```

O que o emissor faz na nacional: **a substituição não resolve**, porque a substituta mantém a data de competência (E0059 a
E0064). O caminho é cancelar, no prazo e nas condições do município (E0822), e emitir de novo com `data_competencia`; fora
do prazo, é com a prefeitura. Na municipal, o leiaute não impede a substituta com outra competência; vale a regra do
município. Até lá, a apuração conta a nota no mês da fatura, e não no do documento.

## 2026-12-19 — Corpo de entrada fechado, circuito por endereço e trava nas consultas de produção

Triagem dos achados médios (lista A): M212, M526, M302, M180, M538 e M543.

- **Campo desconhecido é 422 em todo corpo da API** (v1 e v2, aninhados inclusive), com o caminho do campo e sem o
  valor. Os modelos herdam de `app.contrato_v2.tipos.Estrito`; `tests/test_entrada_inventario.py` percorre os corpos das
  rotas e reprova modelo aberto e campo de conteúdo livre sem motivo nomeado. Os `dados` de evento do BP-e, da NF-e/NFC-e
  e da DC-e recusam nome que o tipo não usa. Modelos de resposta continuam abertos.
- **A chave do circuito é a do endereço**: `sefaz:<UF>:<ambiente>:<modelo>:<serviço>`, com `ambiente` e `modelo`
  obrigatórios na assinatura. Homologação fora do ar não abre a produção, nem um modelo o do outro. O CT-e OS divide com
  o CT-e a consulta, o status e o evento, que têm a mesma URL na tabela oficial. Muda o nome em
  `/v1/health/circuitos`, na métrica `opennotas_circuito_estado` e em `servico` do aviso `servico.degradado`.
- **A cota de emissão continua por tenant e consumidor, sem o ambiente**: ela mede a carga que o cliente põe no serviço,
  não a saúde de um endereço; separar dobraria o limite publicado. A janela é de um minuto.
- **Consulta de produção que não parte de um documento do tenant** (status do serviço, distribuição DF-e da NF-e e do
  MDF-e, MDF-e não encerrados) exige o modelo habilitado e o escopo `producao`, como no `/v2`. A consulta de um documento
  segue com o escopo de emissão, agora também em `GET /v1/transportes/consulta`.
- **A mensagem do validador XSD sai sem o valor recusado** (`app.core.erro_seguro.falha_do_xsd`): elemento, regra e linha.
  Pendência: o XSD ABRASF 2.04 da NFS-e municipal (`app/nfse/abrasf204/esquema.py`) ainda cita o valor.
- **Exceção da UB95a-20 e da UB100-10** (NT 2025.002-RTC v1.61): pede NF-e ou NFC-e referenciada no cabeçalho com emissão
  anterior a 2027. O ano sai do `AAMM` da chave; complementar ou devolução sem essa referência é recusada antes do envio.
- **IBS/CBS do item em `app.nfe.reforma`** arredonda o empate para o par (ADR-017), como o contrato v2 confere.

## 2026-12-19 — Achados médios do motor comum: o que mudou e o que ficou como está

**Trilha do certificado (M156, M483).** A falha ao abrir o A1 (envelope ilegível, vencido, cadeia recusada) é gravada em
`certificado_usos` em transação própria: na da requisição, o rollback da resposta de erro a desfazia. O uso com sucesso
na assinatura continua na transação da operação. `registrar_a_parte` confere se a transação de quem chama já segura a
cabeça da cadeia (pela trava de tabela em `pg_locks`); se segura, o evento entra nela, porque a segunda conexão esperaria
por quem espera por ela, e o PostgreSQL não vê esse impasse. Nesse caso o evento cai junto se a operação desfizer; o
aviso `certificado_revogacao_indeterminada` no log fica de todo modo.

**Rotação da chave-mestra e a trilha (M176).** O cálculo do HMAC não mudou. `auditoria_cadeia.verificar` aceita as chaves
anteriores, da mais antiga à mais recente, e cada uma só vale até o primeiro elo da seguinte. O script e a rota
`GET /v1/admin/auditoria/integridade` as leem de `MASTER_ENCRYPTION_KEYS_ANTERIORES`; elas não abrem cofre nem assinam.

**DNS rebinding (M170).** Webhook e LCR conectam no endereço que acabaram de validar (`transporte_de_saida`), com o nome
do destino no `Host` e no SNI. Com proxy de saída no ambiente, quem resolve e conecta é o proxy, e o endereço não é
fixado.

**Decidido não corrigir:**

- **M175, tipos que a forma canônica não distingue** (`"1"` e `1` no `detalhe`). `auditoria.registrar` grava todo valor do
  `detalhe` como texto, e a colisão só existe entre um texto e o valor cujo JSON é esse mesmo texto: a troca não muda o
  que a trilha diz. Corrigir pede uma versão 2 da forma canônica e manter as duas para sempre.
- **M068, `CHECK` em `integra_contador_operacoes.situacao` e `ambiente`.** Só o serviço escreve as colunas, com valores
  fixos no código, e `ambiente` é `Literal` no contrato. A migration seria só para isso.
- **M083, `consulta_municipal` importa `_ambiente` e `_cpf_cnpj` de `emissao_municipal`.** Sem efeito em execução, e é o
  que os módulos de `app/nfse` fazem entre si; renomear mexeria em arquivos de três lotes abertos.

## 2026-12-19 — Rotação da chave-mestra alcança todo segredo selado

**Defeito.** `scripts/rotacionar_chave_mestra.py` tinha a própria lista de tabelas e a própria cópia do contexto (AAD).
Com segredo de webhook configurado pelo serviço, abortava, porque o contexto divergia. Sem ele, terminava com sucesso e
deixava ilegíveis CSC, CSRT, Integra Contador (credencial e token do procurador), webhook do consumidor e segredo de
webhook anterior: a verificação percorria a mesma lista incompleta.

- **Inventário único** em `app/segredos_selados.py`, com o AAD da função que o serviço usa ao selar. Dois testes o
  mantêm completo: um percorre `Base.metadata`, outro as chamadas de selagem em `app/`.
- **Escrita travada** (`SHARE ROW EXCLUSIVE`) durante a rotação. A trava não alcança o serviço que segue no ar com a
  chave antiga e grava depois do commit: para isso a rotação pode rodar de novo, e `--conferir` acusa.
- **`updated_at` não muda**: o CSRT em uso é o último gravado, e re-selar todos ao mesmo tempo trocaria a escolha.
- **Segredo de `POST /v1/tenants` com `webhook_url`** era selado no contexto do tenant, sem o propósito, e a entrega nunca
  o abria. Passa a ser selado no contexto certo; o gravado antes abre quando tem a forma do segredo gerado, e a rotação
  o converte.
- **Quem rodou a versão antiga**: a chave antiga ainda abre o que ficou para trás (`docs/OPERACAO.md` §5.2).

**Lote municipal com A1 que não abre para o mTLS.** Nada saiu: o lote vai a `rejeitado` com "nada foi enviado ao
município" e as faturas a `erro`, e o cliente recebe o erro de certificado. Estado novo pediria migration só para isso. A
mesma `Idempotency-Key` devolve esse lote; o reenvio é com outra chave.

**Mês da chave em CT-e, CT-e OS, CT-e Simplificado e MDF-e** sai do instante em Brasília, como o `dhEmi`. A NF3e grava o
`dhEmi` no fuso recebido e tira o mês dele: os dois concordam, e não mudou.

## 2026-12-19 — Defeitos da conferência dos requisitos ONB

**Nada fiscal é presumido.** Endereço "RUA A, S/N, CENTRO" no MDF-e, `cst` 00, origem 0, operação interna, pagamento em
dinheiro e afins saíam no XML sem que ninguém os declarasse. Passam a ser obrigatórios, com 422 no campo, no v1 e no v2.
`tests/test_padroes_fiscais_inventario.py` percorre os esquemas das rotas e reprova padrão novo que vire conteúdo
fiscal; o que ficou tem fonte no próprio inventário. A NFC-e v1 mantém como constantes o que o Anexo I do MOC 7.0 impõe ao
modelo 65 (regras 706, 715, 716, 717 e 753).

- **Corpo antigo gravado.** A repetição com o corpo que a versão anterior aceitava é 422 no campo que falta; completado, o
  corpo casa com o hash gravado e devolve o mesmo documento. A leitura por `GET` não muda.
- **NFS-e: padrões que continuam.** `tribISSQN`, `tpRetISSQN`, `regEspTrib`, `regApTribSN` e `indFinal` saem com valor
  fixo quando o pedido não os traz. A ONB-120 os leva para o pedido, em outro lote; até lá estão no inventário como
  pendência nomeada. Tomador com documento e sem nome é recusado, em vez de sair "Consumidor não identificado".

**Numeração por identidade (ONB-023).** O contador de NF-e, NFC-e, CT-e, CT-e OS, CT-e Simplificado e MDF-e é por CNPJ,
modelo, série e ambiente (`numeracao_identidade`). O uso de cada identidade sai da chave dos documentos; sem o documento, da
emissão na trilha de auditoria. A migration 0076 tem dois casos por série:

- **sequência somada**: todo número abaixo do contador antigo tem registro. Cada identidade segue do seu maior número mais
  um, e a que não usou a série começa do 1;
- **salto**: falta o registro de algum. Toda identidade conhecida do tenant (documentos, estabelecimento, configuração,
  certificado; na série de CPF, o produtor cadastrado), nos dois ambientes, parte do contador antigo, ou do seu maior número
  mais um, se for maior. Quem aparecer depois parte do mesmo ponto (`numeracao_nfe.piso`).

Saltar é permitido; repetir, não. Comparar só o contador com o maior documento não basta: quem fixa a produção em 5000 e
emite em homologação grava o 5000, e o avanço some da comparação. A faixa inutilizada também não explica os outros CNPJs.
`tests/test_migration_numeracao_identidade.py` prova com históricos sorteados que nenhum número usado volta a sair.

O critério fica em `numeracao_identidade.nota`, e as séries que saltaram se listam por ela (`docs/OPERACAO.md` §4.1).
`numeracao_nfe` fica parada, com um gatilho que recusa a escrita da versão anterior, e serve à descida.

- **O que os dados não mostram.** Número usado em outro sistema **abaixo** do contador antigo, quando todos os números até
  ele têm registro de outra identidade, não deixa sinal. O autorizador recusa a repetição (204 ou 539), e o emitente
  segue com o número explícito do `/v2`. O caso comum é a homologação ter usado a série e a produção, não: toda identidade
  conhecida sem número em produção, numa série cujo contador antigo passou do 1, ganha a linha de produção com a nota
  `0076 produção sem histórico`, que `docs/OPERACAO.md` §4.1 lista para fixar o número de migração antes de emitir. A nota
  não barra a emissão: exigir a fixação seria regra nova, sem fonte.
- **Número explícito.** A versão anterior não gravou que o número veio do pedido, então o documento não diz de quem era o
  espaço abaixo dele: vale o salto.

O `cNF` passa a ser sorteado, porque números iguais de filiais ou ambientes diferentes o repetiriam
(NT 2019.001 v1.70, B03-10, rejeição 897). A exceção é a NF-e refeita com o número da tentativa descartada (MOC 7.0
§5.1.6, e a refeita do EPEC na contingência): ela herda o `cNF` da anterior e sai com a mesma chave, que a anterior
entrega. O sorteio vale para número novo. A chave só passa quando todo campo dela, salvo o `cNF`, sai igual (emitente,
modelo, série, número, `tpEmis` e o mês do `dhEmi`); número explícito diferente deixa a anterior com a dela, e o número
preso por 205, 206, 218 ou 539 continua preso.

- **A anterior chega tarde ao autorizador.** A tentativa dada como não enviada (217) pode chegar depois que a substituta
  herdou a chave: a substituta recebe 204, e a consulta traz o protocolo com o `digVal` do XML da anterior. A reconsulta
  procura na cadeia de `substitui_referencia` quem assinou aquele XML, devolve a chave e a autorização a ela (o `nfeProc`
  verificado contra o XML dela, com prova completa) e encerra a substituta `rejeitado` (204), com aviso de webhook das
  duas. A reconsulta da anterior, que ficou sem chave, pergunta pela substituta. Se ninguém na cadeia assinou aquele XML,
  nada é autorizado: o documento fica como está, a causa e o protocolo recebido vão para `rejeicao`, a trilha registra, o
  primeiro caso avisa (`documento.autorizacao_divergente`), e a resposta é `409 AUTORIZACAO_DE_OUTRO_XML`. A mensagem
  distingue "ninguém assinou" de "a tentativa X assinou, mas o `nfeProc` dela não confere".
- **Uma venda, uma nota, pela prova.** A substituição confere a cadeia inteira de `substitui_referencia` (antecessoras,
  substitutas e irmãs) sob a trava da venda (`v2cadeia:<modelo>:<raiz>`). Quem decide é a fonte da verdade, lida ali: a
  prova de autorização gravada no documento fiscal de cada tentativa, venha de que rota vier, e não o estado do registro.
  Barra outra nota a tentativa autorizada e não cancelada, a sem desfecho e a de chave autorizada para outro XML, no mesmo
  ambiente; a cancelada e a de outro ambiente (simulação contra homologação, por exemplo) não barram. O 409 é `TENTATIVA_ANTERIOR_NAO_FINAL`, com a
  referência de quem barra. Duas substitutas simultâneas da mesma venda: uma sai, a outra recebe 409. Quem grava a prova
  por outra rota (v1, recibo) não toma a trava da venda, e a substituta espera a rede (certificado, status da SVC) depois
  da checagem: por isso a cadeia é conferida de novo na transação que grava a substituta, logo antes do commit que
  antecede o envio, com os documentos travados (`reconferir_venda`, gancho `antes_do_envio` de `app.nfe.servico.emitir`).
  Barrada ali, a transação é desfeita: nada sai, e o número reservado volta.
- **Ordem das travas.** As consultivas primeiro (venda, referências, contingência, número), as de linha depois (linha da
  contingência, contador, documentos fiscais, registros, fatura), em todo caminho (comentário em `travar_cadeia`).
  `reler_com_trava` trava a linha da contingência antes do documento, e quem grava a prova chega por ele: a v1 que
  reconcilia a anterior e a substituta pela SVC, que travou a linha primeiro, não se cruzam.
- **Um ponto grava a prova.** `app.nfe.reconciliacao.registrar_autorizacao` é o único que grava o processado e o protocolo no
  documento fiscal: retorno do envio (SVC inclusive), consulta, reconciliação e recibo da v1, devolução da chave,
  conclusão da prova pela reconsulta e regularização da contingência. Ele leva junto, na mesma transação, o registro do
  `/v2` da NF-e ou NFC-e em qualquer estado sem nota (sem desfecho ou terminado sem nota), relido com trava, com um aviso,
  e a linha da SVC. Os outros modelos gravam a prova nos serviços deles, que têm a leitura do
  `/v2` própria; `tests/test_prova_gravada_inventario.py` lista cada ponto e recusa um novo.
- **O "não consta" não é definitivo.** O 217 que encerra a tentativa em `erro_envio` pode ser desmentido pelo lote que
  ainda estava na fila. A reconsulta de `erro_envio` volta a perguntar, pela chave própria ou, se a cedeu, pela da
  substituta que a tem (sem protocolo, com desfecho ou não), e resolve com a prova. Para de perguntar com o número
  inutilizado ou com a chave já autorizada para outro XML (a divergência gravada, que também barra a venda). A rejeitada
  que herdou a chave de uma anterior em `erro_envio` também pergunta: a nota da anterior pode chegar com essa chave. A
  rejeição que chega depois da divergência não a apaga: as duas ficam em `rejeicao`.
- **Corridas.** A resposta atrasada do envio da substituta, depois da devolução, não mexe no registro nem na linha da SVC
  (`fechado_por_outra_requisicao` reconhece a chave devolvida), e o 204 que chega depois responde o estado gravado em vez
  de 404. Reconsulta que perde a corrida (a chave mudou de documento enquanto ela perguntava) responde o estado gravado; 404
  só quando o documento não existe mais. Protocolo que não prova a chave (sem `digVal`, outro ambiente) é 504
  `AUTORIZADOR_INACESSIVEL`, sem gravar nada, nunca 500.
- **Todo caminho que grava a substituta reconfere a venda.** Inventário dos caminhos de emissão da NF-e e da NFC-e no
  `/v2`: `tpEmis` 1 (normal, e a simulação, que usa o mesmo fluxo com o autorizador simulado), 6 e 7 (SVC) passam por
  `app.nfe.servico.emitir`, gancho `antes_do_envio`; 4 (EPEC), 5 (FS-DA) e 9 (NFC-e off-line) passam por
  `_emitir_sem_autorizacao`, gancho `antes_de_confirmar`, antes do primeiro commit e, no EPEC, antes do evento. Os dois
  chamam `reconferir_venda`. A regularização e o worker transmitem um documento já gravado (não criam tentativa); a v1
  não tem `substitui_referencia`.
- **Limite conhecido: a prova que chega depois do commit da substituta.** Entre o commit de B e a resposta do
  autorizador, a prova de A ainda pode ser gravada (o lote de A estava na fila), e as duas notas existem. A revisão def7
  mediu 19 casos em 120 rodadas de estresse, todos com `outra_nota_da_venda` preenchido nos dois lados. Não se fecha sem
  segurar a trava da venda durante a rede (certificado, status da SVC, envio), que bloquearia a reconsulta e a v1 da
  mesma venda pelo tempo da rede. Na contingência que grava antes de transmitir (FS-DA, off-line), o documento de B já
  existe desde o commit. O integrador que lê `outra_nota_da_venda` preenchido cancela a que não acobertou a operação e
  não emite outra: com a substituta em contingência (4, 5, 9), a anterior, e na NFC-e por substituição (110112,
  referenciando a de contingência, até 168 h, que a UF pode reduzir; MOC 7.0 §3.5, NT 2018.004 §2), só com a anterior
  em `tpEmis` 1, a substituta em `tpEmis` 9 e no máximo 2 h entre as emissões (NT 2018.004 §2.7, regras P12-48 e
  5P31-20, rejeições 920 e 914), senão o cancelamento comum; com as duas emitidas na hora, a que não foi entregue. O campo só aparece com as duas autorizadas: enquanto a substituta está `em_contingencia`, os dois lados vêm
  nulos.
- **Duas notas reais da mesma venda (pendente do dono).** A anterior chega tarde ao autorizador depois de a substituta sair
  com outra chave (pela SVC, por exemplo): o autorizador tem as duas. O serviço mostra as duas autorizadas, não escolhe, e a
  leitura de cada uma traz `outra_nota_da_venda`: o emitente cancela uma dentro do prazo. Se o serviço deve fazer mais (aviso
  próprio, prazo, recusa de qualquer substituição de `erro_envio` com outra chave), a decisão é do dono.

**Inutilização encerrada em AC, BA e SP (ONB-042).** Desde 11/11/2026 (NT 2023.002 v1.02) v1, v2 e MCP recusam antes de
transmitir, com a fonte; `/v2/capacidades` traz a data por UF. Para o número pulado, a NT não prevê outro procedimento: o
pedido de inutilização "não se aplica" nessas UFs (Ajuste SINIEF 07/05, cl. 14ª, §6º, e 19/16, cl. 16ª, §6º). O serviço
deixa de sugerir a inutilização nelas e não inventa substituto.

**Cancelamento sem desfecho (ONB-030 e ONB-040).** Em todo modelo do `/v2` o documento fica `cancelamento_pendente` desde a
gravação do pedido, antes da rede, até um dos dois: a prova do evento (`cancelado`) ou a consulta que conhece o
documento e não lista o cancelamento, com a transmissão já terminada (`autorizado`, e o mesmo pedido pode ir de novo).
Consulta que responde 217 sobre documento autorizado não decide nada. Enquanto pendente, só outro cancelamento é aceito. A
migration 0077 aplica a regra aos pedidos que já estavam sem desfecho.

**Pedido de evento repetido.** O pedido que a consulta provou não registrado (`nao_registrado`) pode ir de novo, e passa pela
mesma conferência do primeiro: com o documento já cancelado por outro caminho, é 409 e nada sai. Se a repetição não chega a
sair (circuito aberto, A1 que não abre a conexão mTLS, recusa local), o pedido volta ao que era, com a ligação ao evento
anterior; só some o pedido criado na própria requisição. Recusa local é a que o serviço faz antes da rede: sem certificado
ativo, trava de produção, estado, leiaute ou texto diferente do pedido sem desfecho (`RECUSAS_ANTES_DA_REDE`); em nenhum
modelo ela deixa o documento `cancelamento_pendente`. O SOAP Fault, na primeira tentativa ou
na repetição, deixa o pedido sem desfecho em todo modelo (regra única do Fault no evento, abaixo).

Quando a consulta prova que o cancelamento não está no autorizador (`nao_registrado`), a intenção que o serviço gravou
antes da rede (sem `cStat`) sai com ele, em todo modelo: outro cancelamento, com outra justificativa, não fica preso ao
texto do primeiro. O mesmo vale para a tentativa que certamente não saiu na NFCom, NFAg, NFGás, BP-e e na vinculação de
pagamento (`retorno_de_evento.nada_saiu`). Quem apaga a intenção é o serviço, e só a que a própria tentativa criou (`nova`,
com a reserva ainda dela e sem desfecho gravado), nunca a de outro pedido que está na rede nem a que a consulta provou no
meio. Desfecho do envio do evento, e o que acontece com a intenção:

  | Desfecho | Intenção | Por quê |
  |---|---|---|
  | Recusa do serviço antes de gravar a intenção | não nasce; nenhum pedido no `/v2` | nada foi gravado nem enviado |
  | Recusa local depois da intenção (`RECUSAS_ANTES_DA_REDE`) | sai | certamente não saiu |
  | A1 que não abre o mTLS | sai | não houve conexão |
  | Circuito aberto | sai | a chamada não foi feita |
  | SOAP Fault | fica, reserva solta | `soap:Receiver` não diz se o evento foi gravado (como na DC-e) |
  | Queda, tempo esgotado, resposta ilegível | fica, reserva solta | pode ter chegado |
  | Rejeição | fica, com o `cStat` | é o desfecho |
  | Registro | fica, com a prova | |
  | Repetição (intenção que já existia), qualquer falha | fica | pode ser de uma tentativa que chegou |
  | Prova gravada pela consulta durante a rede | fica | só sai a linha sem desfecho |

  **Regra única do SOAP Fault no evento (todo modelo, toda camada):** o Fault não prova que o autorizador não registrou
  (`soap:Receiver` acusa o servidor). A intenção fica, a reserva é solta, e nenhuma camada grava desfecho definitivo
  (`rejeitado`, `registrado`, nem apaga o pedido) por causa dele: o pedido fica `situacao_incerta`, o documento
  `cancelamento_pendente` (no cancelamento), e a resposta traz `pode_ter_sido_processada: true`, como na queda. A
  reconsulta decide: achou o evento, `registrado`; não achou, `nao_registrado`, e outro texto pode sair. Isso revoga, para
  eventos, a leitura de "Fault = nada recebido" das seções anteriores (DC-e, NF3e, transporte, NF-e de 2026-12-18).

  Inventário dos pontos que tratam o Fault (`except ErroSefazDefinitivo`, `nada_saiu`, `desistir`, `desfazer_pedido`):

  | Ponto | Operação | No Fault |
  |---|---|---|
  | `app/core/retorno_de_evento.py` (`nada_saiu`, `transmitir`) | evento NFCom, NFAg, NFGás, BP-e, vinculação | intenção fica, reserva solta |
  | `app/dfe_servicos/servico.py` (`enviar_evento`) | idem | relê; a prova da consulta, se houver, vale |
  | `app/dfe_servicos/v2.py`, `app/api/v2/bpe.py`, `app/api/v2/dce.py`, `app/api/v2/nf3e.py` (eventos) | `/v2` | como a queda: `situacao_incerta`, 504 |
  | `app/dce/servico.py`, `app/nf3e/servico.py` (evento) | serviço | intenção fica (só o circuito aberto a apaga) |
  | `app/nfe/evento_servico.py` | evento NF-e e NFC-e | `soltar` (fica); recusa local e A1 apagam |
  | `app/api/v2/documentos.py` (eventos) | `/v2` NF-e e NFC-e | como a queda |
  | `app/cte/evento_registro.py`, `app/mdfe/evento_servico.py`, `app/api/v2/transportes.py` (`_falha_do_evento`) | evento do transporte | como a queda: tentativa pendente, pedido sem desfecho |
  | `app/api/v1/nfe_eventos.py`, `nfce_substituicao.py`, `bpe.py`, `dce.py`, `nf3e.py`, `app/dfe_servicos/v1.py` (eventos) | v1 | 504, pode ter sido registrado, repita o mesmo pedido |
  | `app/nfe/manifestacao_servico.py`, `app/api/v2/recebidos.py`, `app/api/v1/nfe_manifestacao.py` | manifestação do destinatário, `/v2` e v1 | 504, intenção fica sem resposta e a nota, em dúvida (`manifestacao_incerta`); a repetição sai na mesma sequência: 135 registra, 573 diz que já estava |
  | `app/cte/evento_tomador.py` (`app/api/v1/transportes_tomador.py`) | desacordo e cancelamento, v1 | 504, tentativa pendente; o mesmo pedido a retoma na mesma sequência |
  | `app/api/v2/recebidos_eventos.py` | desacordo e cancelamento, `/v2` | 504, pedido `situacao_incerta`; a reconsulta decide. Só o circuito aberto e a sequência de outra origem desfazem o pedido |
  | `app/mdfe/evento_contratante.py` | confirmação do serviço (110117), v1 | como a queda, pelo envio de `app/mdfe/evento_servico.py` |
  | `app/contingencia/nfe.py` (`registrar_epec_da_nfe`) | EPEC | como a queda: linha sem desfecho, a regularização repete |
  | `app/api/v2/nfse.py` (eventos da NFS-e nacional) | REST da SEFIN, sem SOAP Fault | desfaz o pedido só na recusa local e no circuito aberto |
  | consultas e status (`nfe_consulta`, `transportes_consulta`, `transportes_status`, distribuição DF-e, status da SVC) | leitura | 502, nada gravado (não há intenção) |
  | `reconsultar` do `/v2` (documento e evento) | leitura | 502 em BP-e, NFCom, NFAg, NFGás e transporte; 504 na DC-e; **500 em NF-e, NFC-e e NF3e (aberto, `onb-fault-emissao`)** |
  | `app/api/v1/nfe_eventos_rtc.py` (`app/nfe/eventos_rtc_servico.py`) | eventos da reforma (v1) | **500 (aberto, `onb-fault-emissao`)**; a intenção não é gravada |
  | `app/api/v1/nfe_inutilizacao.py` | inutilização (não é evento, mas transmite) | **500 (aberto, `onb-fault-emissao`)** |
  | emissão (`app/api/v2/documentos.py` na SVC, `bpe`, `dce`, `nf3e`, `dfe_servicos` v1 e v2, `nfe_emissao`, `transportes_transmissao`, `contingencia`, `regularizacao_nfce`, `bpe/dce/nf3e servico`) | autorização de documento | **pendência `onb-fault-emissao`**: o Fault ainda vale como "não recebido" (`erro_envio`; o número fica livre, salvo na DC-e e na NF3e, que barram a substituta até a reconsulta) |

  A recusa do serviço antes de gravar a intenção (outro pedido do mesmo texto em voo, por exemplo) não deixa
  pedido nenhum no `/v2`.

  Mutações conferidas na revisão def9: a que volta a reconferência da contingência para depois da trilha (z6) morre em
  `test_contingencia_trava_os_documentos_antes_da_trilha`. A que tira `populate_existing` de `linha_de(travar=True)`
  (x22) segue viva e ninguém achou caso que a distinga: depois do `flush` em `registro_acompanha_prova`, todo chamador ou
  já travou a linha antes na mesma transação ou a lê pela primeira vez ali; fica como defesa.

**NFS-e no `/v2`.** `leiaute.versao` é a do XML da nota (1.01 em homologação), não a do motor. A nota que nasceu no `/v2`
gera só os avisos do `/v2`, também quando a v1 ou o varredor a conclui. Falta de A1 é `CERTIFICADO_AUSENTE`. O aviso nasce em
`app.nfse.servico`, que chama `acompanhar_fatura` de `app.api.v2.nfse` por import tardio: o estado do `/v2` da NFS-e sai de
funções daquele módulo, e mover o conjunto para o serviço é refatoração à parte. A prova
confere a inscrição do prestador na chave (posições 10 a 23). No leiaute 1.01 o XSD não aceita letras nessas posições
(ADR 0017): nota 1.01 de CNPJ alfanumérico não fecha a prova e fica `situacao_incerta`. Só alcança a homologação, porque a
produção está no 1.02.

**Filiais no mesmo município (ONB-071).** A configuração da NFS-e é por prestador, município e ambiente (migration 0078), e
a emissão aceita `prestador_cnpj`. Com mais de uma filial e sem dizer qual, é 422 com os CNPJs: a nota não escolhe. O
certificado da matriz assina pela filial sem procuração, porque a regra E0718 compara só o CNPJ-base, com o mesmo texto
no Anexo I v1.01 e no v1.02 (linha 692 da aba "RN DPS_NFS-e 1.02"); raiz diferente segue pela ADR-016 (2026-12-04, neste
arquivo). A substituta sai pela configuração do prestador da nota original; se a única do município é de outro, é recusada,
na rota nacional e na municipal. A rota municipal ABRASF continua exigindo o A1 do próprio prestador.
`PUT /v1/me/config-fiscal` sem `proximo_numero_dps` deixa a sequência como está: antes a devolvia a 1.

**Manifestação do destinatário (ONB-222).** A decisão inteira está na seção dos documentos recebidos (2026-12-23), com o prazo revisto
na junção dos dois lotes. Deste lote ficam o `prazo_manifestacao`, a recusa local da ciência vencida e a justificativa opcional no
desconhecimento.

**Trilha.** Toda rota grava o resumo de `idempotency_key` (`resumo_do_chamador`), não só o MCP: a troca é em
`auditoria.registrar`. Eventos antigos continuam como foram gravados (a trilha é append-only); quem precisa apagar dado
pessoal deles usa a eliminação da ADR 0041.

**Transporte que nunca saiu.** Processo encerrado entre a reserva e o envio deixava o CT-e em 504 para sempre na v1. Depois
que a reserva vence e a consulta responde 217, o mesmo pedido transmite o **XML gravado**, com a mesma chave: se o primeiro
envio tiver chegado, o autorizador recusa a duplicidade e a consulta traz a prova. Um 217 recebido com a reserva em vigor
não libera nada.

## 2026-12-19 — Contingência pelo `/v2` e os avisos (ONB-043, 050, 060, 104, 112, 180, 191 e 201)

**O que entrou.** NF-e (SVC-AN, SVC-RS, EPEC e FS-DA), NFC-e (off-line), NFCom, NFAg, NFGás e DC-e (off-line), pelos serviços
da v1. O transporte já emitia em contingência pelo `/v2`. O EPEC 110113 do CT-e continua fora (NT CT-e 2026.004 v1.02 §6).

- **FS-DA (`tpEmis` 5) não existia na v1** e entrou nela também (MOC 7.0 Anexo III §2.1.2). A fonte manda observar "o prazo
  limite de transmissão na legislação" e não dá número: `prazo_transmissao` sai nulo. O papel (formulário de segurança) é do
  emitente. O DANFE Simplificado é recusado para EPEC e FS-DA sem autorização (Anexo II §3.11).
- **Nomes no pedido:** `tpEmis`, `dhCont` e `xJust`, as tags do leiaute (ONB-011). Na emissão normal eles não entram no hash:
  as referências já gravadas repetem como antes.
- **Quem entra em contingência é o cliente.** A ONB-T03 (a confirmar) supõe que o serviço troque a forma de emissão
  sozinho. Não troca: depois de uma queda ele não sabe se a nota normal foi recebida, e trocar criaria a segunda nota.
- **A SVC não passa por `em_contingencia`.** A ONB-043 diz que o documento fica nesse estado "até a autoridade normal
  autorizar", o que nunca acontece na SVC: ela autoriza, e a nota não vai à SEFAZ de origem (Anexo III §2.3.1). Vale a fonte.
  Por isso também não há `contingencia.entrou` nem `contingencia.saiu` na SVC.
- **O 217 não encerra a contingência.** O documento off-line já circula. Se o 217 da consulta o levasse a `erro_envio`, a
  venda poderia ser refeita enquanto a regularização transmitia o primeiro. O transporte tinha esse defeito (a queda na
  transmissão posterior virava `situacao_incerta`, e o 217, `erro_envio`) e passou à mesma regra.
- **Contingência depois de queda na normal:** 409 `TENTATIVA_ANTERIOR_NAO_FINAL` até o autorizador responder 217 (ONB-021).
  O MOC deixa emitir a contingência antes e cancelar ou inutilizar a pendente depois; a leitura mais segura é a do contrato.
- **Número.** A contingência não reutiliza o número transmitido em outro `tpEmis` (Anexo IV §5; §3.3.1; Anexo III
  §2.1.3.5). Nos DF-e de serviço e na DC-e o manual só recomenda avançar o número, e vale a mesma regra. A rejeitada na
  regularização é refeita "com a mesma numeração e série" (Anexo IV §5). Na NF-e e na NFC-e a chave também é a mesma (o `cNF`
  sai do número), e a linha de `documentos_contingencia`, com o EPEC, passa ao documento novo.
- **EPEC registrado prende a venda:** a nota refeita é `tpEmis` 4 com a mesma chave; outra forma é 409, porque o EPEC sem a
  nota fica pendente e bloqueia o emitente (§3.3.8). Sem registro confirmado o estado é `situacao_incerta`, sem DANFE; a
  reconsulta lê o protocolo no 124, e o 573 sem protocolo segue para a transmissão (468 se o EPEC não existir).
- **Tentativa substituída não sai mais**, nem pela v1: 409 na transmissão e no EPEC, e fora das filas.
- **Documento simulado** é gravado com `tpAmb` 2, e a transmissão posterior da v1 o mandaria à SEFAZ de homologação. Agora ele
  vai sempre ao simulador, e as filas do worker não o veem.
- **Worker do `/v2`** (`app/contingencia/regularizacao_v2.py`): transmite o que o `/v2` emitiu em contingência, menos a NFC-e,
  que já tinha fila. O documento da v1 continua com quem o emitiu. Sem migration: a consulta usa os índices que existem.
- **Reserva do worker não é envio em voo.** As duas usam `proxima_tentativa`; quem diz que há envio é o motivo (`EM_VOO` ou
  `EPEC_EM_VOO`), que só quem vai à rede grava. O worker só escolhe linha com o prazo vencido, então a marca que ela traga é
  de um processo que caiu: a reserva a apaga (`reservar_para_o_worker`) e mantém `sem_confirmacao`, que obriga a consultar a
  chave antes de reenviar. Sem isso o prazo novo revalidava a marca, e o worker do `/v2` recusava a linha para sempre; na
  NFC-e, a rota respondia 409 durante toda a espera. O envio com prazo no futuro continua intocado.
- **EPEC abandonado é reenviado, sem consulta antes.** O autorizador não registra dois: a mesma chave volta 573 (regra
  3P15-10) e a mesma numeração, 485 (3P12-10 do EPEC, MOC 7.0 Visão Geral), e os dois significam que já há EPEC. Com o
  protocolo do 573, ele é gravado; sem protocolo, nada é afirmado e a nota segue para a transmissão, que o autorizador recusa
  com 468 se ela não tiver EPEC (Anexo I, 2AB08-40). O 485 da NF-e era gravado como recusa e encerrava a venda com o EPEC
  registrado: corrigido.
- **PDF sem prova da NF-e, da NFC-e e do transporte** saía quase vazio no `/v2`, porque o gerador espera o processado e
  recebia o documento puro. Corrigido para todo documento sem autorização.
- **SOAP Fault na emissão da NF-e e da NFC-e pelo `/v2`** era 500; agora é 502 `AUTORIZADOR_RECUSOU`, com `erro_envio`.

**Webhook por 72 h.** Doze tentativas, com a espera gravada em `proxima_tentativa`; a última sai 72 h depois da primeira, e
daí o aviso vai à fila morta. A assinatura não mudou. Um destino que não responde custa um timeout por rodada, porque com
72 h de reenvio a fila de um endpoint morto cresceria e atrasaria a dos outros.

## 2026-12-19 — CT-e, CT-e OS, CT-e Simplificado e MDF-e com as tags e as unidades do contrato (ONB-010 a 012, 140, 150, 160, 170)

**Corpo.** `{referencia, ambiente, calculo, substitui_referencia, cenario_simulacao, dhEmi, emitente, documento}`. `documento`
é o `infCte`/`infMDFe` sem `emit`. O requisito só fixa nome e unidade dos campos; o agrupamento em `emitente` e `documento`
é o que o cliente já monta, e na NF-e os grupos seguem no primeiro nível. Cada campo traz a marca do lugar dele no pedido
v1 (`V1`), e a conversão de unidade é a da NF-e (`app.contrato_v2.pedido._valor`). O fluxo de emissão, os geradores e as
regras do MOC são os mesmos: não há segunda regra de dinheiro.

**Compatibilidade.** O corpo antigo (campos da v1, texto decimal) continua aceito e sai `deprecated` no OpenAPI. É antigo o
pedido que traz campo que só ele tem e não traz `documento` nem `dhEmi`; em qualquer outro caso vale o novo, e os dois
recusam campo desconhecido, então a mistura é 422. O hash da idempotência é o do corpo recebido, antes da conversão: o
documento já gravado responde ao corpo que o criou. A mesma `referencia` no outro formato é conflito, e não repetição, porque
provar que os dois corpos são a mesma coisa pediria converter o gravado, que não é guardado. Por isso todo campo novo no
pedido v1 nasce `None`: um padrão não nulo entraria no hash.

**Onde requisito, cliente e XSD divergem (vale o XSD):**

| Ponto | Requisito ou cliente | XSD ou MOC | O que o serviço faz |
|---|---|---|---|
| `tpCTe` 2 | a ONB-140 pede "anulação" | `TFinCTe` 4.00 só tem 0, 1 e 3 | 422 |
| alíquota do ICMS | `_ppm` tem 4 casas de percentual | `TDec_0302`, 2 casas | aceita o que cabe em 2 casas; `120001` é 422, sem arredondar |
| `vTar` do dutoviário | dinheiro em `_cents` | `TDec_0906Opc`, 6 casas | `vTar_dec` |
| `xFant` em `exped`, `receb`, `dest` e no `toma` do Simplificado | o cliente envia quando o cadastro tem nome fantasia | não existe nesses grupos | 422 |
| `xMun*` no CT-e | o cliente não envia | obrigatório | nome da tabela do IBGE (`data/ibge_municipios.json`) pelo código |
| `cPais` | o cliente envia a sigla do país | 1 a 4 algarismos | 422 |
| endereço do tomador do CT-e OS no exterior | o cliente envia `cPais` | `TEndereco` tem `cPais` e `xPais` | 409: o motor não monta |
| `rodo` e `rodoOS` vazios | o cliente conta com o RNTRC e o TAF do cofre (ONB-073) | obrigatórios | vale o do cofre (decisão de 2026-12-23) |
| `indCarregaPosterior` | o cliente envia no carregamento posterior | F27 dispensa os documentos | montado (decisão de 2026-12-23) |
| `qCTe`, `qNFe`, `IBSCBSTot` | vêm prontos | contagem e soma | o motor soma, confere e escreve; divergência é `TOTAL_DIVERGENTE` |

**Totais do Simplificado.** `vTPrest` e `vTRec` têm de ser a soma das entregas (ONB-013, item 2). A NT CT-e 2024.002 não traz
rejeição para isso, então a conferência vale só no corpo novo; a v1 e o corpo antigo seguem como estavam.

**`_cents` e `_ppm` em texto.** O Pydantic lê `"100.00"` como o inteiro 100, e o pedido em reais de quem migra do corpo
antigo sairia cem vezes menor. No corpo novo, valor que não é inteiro JSON é 422. O tipo comum dos outros modelos passou a
recusar também em 2026-12-23 (abaixo), sem quebrar a repetição de pedido já gravado.

**`verProc`.** O leiaute o define como a versão do aplicativo emissor. O do pedido vai ao XML; sem ele, vai `open-notas-br`.

**`ICMSUFFim` no CT-e OS.** MOC CT-e 4.00, Anexo I, CT-e OS, item 124: prestação interestadual a consumidor final não
contribuinte. Mesma classe, mesma ordem e mesma recusa do CT-e 57 (item 236).

**Unidade da carga do MDF-e.** `cUnid` obrigatório no corpo novo (01 KG, 02 TON). Na v1 e no corpo antigo o campo
`unidade_carga` é opcional, e sem ele continua 01: era o que o motor declarava, e quem já integra envia quilo.

## 2026-12-19 — Trilha à parte com pool próprio, proxy por URL e número de RPS sem uso

**A trilha à parte tem um pool só dela** (`app/db/trilha.py`, `DB_TRILHA_POOL_SIZE`, 5). Toda transmissão grava o uso do
A1 em transação própria com a da requisição aberta. No mesmo pool, com todas as conexões na mão de quem esperava pela
segunda, ninguém andava até os 30 s do `pool_timeout`.

- **Não troca um limite por outro**: a espera tem um sentido só. A requisição espera pela trilha, e a trilha não pede
  conexão às requisições; cada gravação segura a dela por um `INSERT` e o `COMMIT`, então a fila anda. O que ela pode
  esperar de uma requisição é a cabeça da cadeia de auditoria, com teto de 5 s (`lock_timeout`), igual ao do pool.
- **O teto que existe está à vista**: 35 conexões por processo no padrão, contra 30 antes. Uma conexão avulsa por
  gravação (`NullPool`) não teria fila, mas somaria até 30 ao processo e o limite viraria o `max_connections`.
- **Sem conseguir gravar**: `503 TRILHA_INDISPONIVEL`, `retryable`, antes de entregar o certificado: nada é transmitido sem
  registro. Quando o que se registra é uma falha de abertura, o erro original segue e o log
  `certificado_uso_nao_registrado` fica no lugar da linha.

**Proxy de saída decidido por URL.** A fixação do endereço (webhook e LCR) só cai quando o `httpx` mandaria aquela URL por
proxy. A conta usa as funções internas dele (`get_environment_proxies`, `URLPattern`): uma cópia da regra envelheceria. Um
teste compara com o cliente instalado. O `httpx` também lê o registro do Windows, pela mesma `getproxies`.

**Rotação da chave-mestra em `EXCLUSIVE`.** `SHARE ROW EXCLUSIVE` deixava passar o `SELECT ... FOR UPDATE`: quem travava a
linha para gravar depois entrava em impasse com a re-selagem. A leitura comum continua.

**Número de RPS de envio que não saiu fica sem uso.** Vale para a emissão unitária, a substituição e o lote. O manual ABRASF
2.04 (seção 4, p. 7) pede numeração "sequencial crescente"; a tabela oficial de erros recusa o RPS repetido (E10) e não
tem erro para o que falta. Devolver o número só daria certo sem outra reserva no meio, e deixaria o mesmo número em dois RPS
assinados e gravados. O evento `erro_local` traz o RPS e diz que o número não será reutilizado: é onde está a justificativa
da lacuna, se o município a pedir.

**`chave_fora_da_ordem`** na conferência da trilha: o elo confere com uma das chaves informadas, mas depois de outra mais
nova. Continua reprovando, porque pode ser ordem errada ou assinatura com a chave velha. Elo adulterado sai com o motivo da
adulteração, mesmo com a ordem errada.

## 2026-12-19 — Teto no `signxml`: a 5.5.1 não assina com SHA-1

- **O que aconteceu.** A 5.5.1 saiu em 2026-12-19, entre a primeira e a última etapa do CI do main (run 50517483984). As
  oito partes da suíte instalaram a 5.5.0 e passaram; o job final instalou a 5.5.1 e falhou ao coletar os testes.
- **Causa.** A 5.5.1 recusa SHA-1 ao assinar (`_check_signing_algorithms`), sem a liberação por subclasse que a
  `check_deprecated_methods` dava. RSA-SHA1 é o algoritmo fixado no leiaute de NF-e, NFC-e, CT-e, MDF-e e ABRASF 2.04: não
  é escolha do motor. A faixa era `>=3.2`, e uma instalação nova deixaria de assinar qualquer um deles.
- **Decisão.** Faixa `>=3.2,<5.5.1` nos extras `app` e `assinatura`, com teste (`tests/test_dependencia_da_assinatura.py`).
- **Pendências.** (1) O teto impede receber correção futura da biblioteca: a saída é assinar o `SignedInfo` sem depender da
  política dela, ou a SEFAZ aceitar outro algoritmo. (2) As dependências continuam sem versão travada no CI e na imagem, e
  uma publicação no meio da rodada ainda pode dar resultado diferente entre as etapas.

## 2026-12-23 — Vigência do leiaute por dia de transmissão (ONB-013, item 5, e ONB-090) e pacote do MDF-e (ONB-091)

- **Tabela única** em `app/contrato_v2/vigencia.py`: modelo, ambiente, pacote e primeiro dia, com arquivo e página da fonte.
  O teste relê cada data no trecho citado. Data que a fonte não dá não entra: a linha fica com `pendencia` e não recusa nada.
- **Datas.** Produção em 14/12/2026 para o PL 010i (NT 2025.002-RTC v1.61, p. 6) e para CT-e, BP-e, NFCom, NF3e, NFAg e
  NFGás (cronograma da NT de cada pacote, p. 3). O PL 010i em homologação é "Até 07/12/2026", com variação por UF: vale o
  prazo final, único dia em que todas o têm. Na NF3e o "Jan/2027" do cronograma é da linha da v1.00; a v1.02 traz 14/12/2026.
- **Pendências nomeadas.** Homologação dos modelos do SVRS ("Implantada", sem dia); MDF-e 1.04 (`procEmi` 4 do PAA: falta a
  NT MDF-e 2022.002 v1.02, publicada em 25/04/2026); DC-e em produção (a NT traz "-"); início da NFS-e 1.01.
- **Divergência entre o requisito e a fonte, para o dono ver.** A ONB-013, item 5, lida ao pé da letra, pede o XSD vigente na data
  do `dhEmi`. As fontes dizem outra coisa:
  - o cronograma da NT 2025.002-RTC v1.61 (p. 4 a 7) dá a data de **implantação do schema** em cada ambiente, sem ligá-la ao
    `dhEmi`: o serviço valida o que recebe no schema que está no ar;
  - o MOC 7.0, Anexo I (p. 75, rejeição 228) aceita NF-e normal com até 30 dias de emitida, ou outro limite da SEFAZ;
  - o MOC 7.0, Anexo III, §2.3.2 (p. 20) manda refazer a NF-e de contingência rejeitada com a mesma numeração e série, sem alterar a
    data de emissão. Para a NFC-e, o Anexo IV (p. 11) fala só em manter numeração e série.
- **Leitura adotada** (coordenador): o pacote é o do **dia da transmissão**, em Brasília. `LEIAUTE_INDISPONIVEL_NA_DATA` (422, em
  `validar_xsd`) fica para o dia sem pacote instalado; nada é numerado nem enviado. O motivo é não prender nota legítima: pelo
  `dhEmi`, a nota de contingência anterior ao pacote não podia ser refeita, e o EPEC sem a nota bloqueia o emitente. O que o PL 010i
  recusa e o 010h aceitava é só `gTransfCred` sem `competApur` (ADR-020), e a SEFAZ também o recusa hoje.
- **O que segue pelo `dhEmi`**: as regras de validação com vigência própria (`app/contrato_v2/regras_rtc.py`, ADR-020, item 3).
- **Nota off-line** é conferida no XSD do dia em que é gerada e transmitida como foi assinada.
- **`GET /v2/capacidades?data=`** ganha `data` e, por modelo, `leiaute_na_data` com os dois ambientes (`null` sem vigente).
  Não há parâmetro de ambiente: a resposta traz os dois. `leiaute` continua sendo o pacote instalado.
- **NFS-e no `/v2`**: o `leiaute` do documento sai do atributo `versao` do XML (nota ou, sem ela, DPS enviada). Dizia 1.02 sempre,
  inclusive em homologação, que emite 1.01. Sem XML, ilegível ou de versão desconhecida é `null`: não se declara o que não se leu.
- **NFS-e 1.02 em produção começa em 07/12/2026**, pelo cronograma oficial das releases da NT 009. O motor usava 08/12/2026, que é
  só o "Atualizado em" da página de endereços.
- **XSD de CT-e e MDF-e** passam a ser os bytes do ZIP, sem troca de fim de linha, e o MDF-e sobe para o pacote 1.04.

## 2026-12-19 — NFS-e do `/v2` com o conteúdo fiscal no pedido (ONB-010, 014, 120, 122, 123 e 124)

Fontes: XSD `tiposComplexos_v1.02.xsd` e Anexo I v1.02 (aba "RN DPS_NFS-e 1.02"; as linhas citadas são as dela).

**O corpo é o `infDPS`.** `emitente` é o grupo `prest` e `documento`, os outros filhos, com as tags do leiaute e
`_cents`/`_ppm` (`app/contrato_v2/nfse.py`). Série, número, `verAplic`, `tpAmb` e `finNFSe` são do emissor. As alíquotas da
DPS têm 2 casas: `_ppm` que não é múltiplo de 100 é recusado, nunca arredondado.

**O que o pedido não traz não é completado.** Campo obrigatório do leiaute que falta é 422, com o nome dele. Campo opcional
que falta não vai na DPS, mesmo que a configuração fiscal do tenant o tenha (alíquota, IBS/CBS, NBS, código municipal,
inscrição municipal, regime especial). Da configuração saem a série, o número, o ambiente, a adesão do município e o CNPJ
do prestador, que tem de ser o do pedido. Recusar quando a configuração tem um campo a mais foi descartado: o cliente que
omite `pAliq` de propósito (ME/EPP sem retenção) não pode depender de apagar a alíquota usada na apuração.

**Dois corpos, sem mistura.** O anterior, com os campos da v1 e os tributos da configuração, continua aceito, com o mesmo
hash de idempotência, e está marcado `deprecated` no OpenAPI. Campo de um formato no outro é 422.

**`emitente.xNome` e `emitente.end`** são aceitos e não vão na DPS: o leiaute os veda quando o emitente é o prestador
(E0121, linha 225, e E0128, linha 229). Não são dado fiscal nem mudam a nota.

**`totTrib`.** `pTotTribSN_ppm`, `pTotTrib`, `vTotTrib` e `indTotTrib` vêm do pedido. `indTotTrib` de ME/EPP e de não optante é
recusado (E0712 e E0713), e não trocado. Sem `totTrib`, vale o comportamento já documentado (percentuais 0,00; MEI com
`indTotTrib`): recusar é decisão do dono, ainda pendente.

**Regras do conteúdo** (`app/nfse/regras_conteudo.py`, cada uma com a linha). Valem para toda DPS do prestador, inclusive a
da v1, porque são recusa certa da SEFIN. Leituras das fontes:

- E0724 (linha 591) exige `vRetCSLL` em todo `tpRetPisCofins` diferente de 0 e 2. Não há conflito com o domínio do XSD: pela aba
  do leiaute (linhas 352 e 355), `vRetCSLL` é a soma das contribuições retidas (PIS, COFINS e CSLL) que o tipo indica, e
  não só a CSLL. Decidida aqui.
- E0241 (linha 284) exige o tomador com documento e endereço nacional no serviço de incidência no tomador, sem ressalvar a
  exportação, que a aba "EXPORTACAO_EMISSÃO_NFS-e" aceita com o tomador no exterior (cenários 58, 62 e 72). Aplicada só na
  operação tributável.

Também decididas aqui, por dependerem só da DPS: E0223 (linha 270, tomador com endereço no exterior tem NIF ou cNaoNIF),
E0453 (linha 471, percentual de ajuste da base do ISSQN acima de zero), E0462 (linha 476, ajuste por percentual ou valor não
se soma a ajuste por documento dos tipos 2, 5 a 9 e 99), E0465 (linha 479, descrição nos tipos 99 e 199), E0467 (linha 481,
ajuste aplicado até vServ) e E0938 (linha 633, unidade imobiliária nos cIndOp 020101, 020201 e 020301).

E0621/E0628 e E0625/E0631 (linhas 572 a 575) são pares com o convênio ativo e inativo e dizem o mesmo: são decididas aqui
quando não há benefício municipal. Ficam com a SEFIN as que dependem do convênio (E0617, E0619, E0635 e E0640), da
parametrização do município (retenção, tipo do benefício, regime especial admitido), da calculadora do IBS/CBS (E0239,
E0243, E0859, E0860 e E0919), dos cadastros e do valor que ela calcula (E0425 e a parte do ISSQN retido na E0428), e ainda
CEP, códigos IBGE e moeda. E0433, E0434 e E0443 (99.03, produto pelo percentual de copropriedade) não dizem o
arredondamento: também ficam. As citadas aqui pelo código estão em `REGRAS_REMOTAS`, com a mensagem oficial e a orientação,
menos a E0428, que é decidida aqui na parte que não depende do cálculo. A E0653 ficou fora: o Anexo I usa o mesmo código para
o CEP do tomador (linha 290) e para a retenção do ISSQN (linha 562), e a orientação poderia ser a errada.

**Defeitos da DPS montada pela configuração**, todos recusa certa, corrigidos junto:

- `pAliq` ia para o MEI (E0600), para ME/EPP que apura pelo Simples sem retenção (E0625/E0631) e para quem tem regime
  especial (E0604, linha 568). Agora só vai a quem apura o ISSQN fora do Simples (`reg_ap_trib_sn` 2 ou 3), sem regime
  especial.
- A configuração é a de hoje e a competência pode ser da época de MEI: a nota do MEI sai sem `cTribMun` (E0313, linha 376) e
  com `regEspTrib` 0 (E0174, linha 253).
- As regras do conteúdo são conferidas numa prévia da DPS antes da reserva: a recusa não gasta o número. Como toda recusa
  local da v1, a fatura fica confirmada com o evento de erro.
- `indDest` saía 1 ("outro destinatário") com o tomador identificado e sem `dest` (E0910, linha 304). Agora é 0, o próprio
  tomador, como o XSD define.
- `tp_oper` sem compra governamental fora de 17.12 e 10.05 é recusado (E0904).

**Regime na competência.** `tenant_fiscal_configs` ganhou `regime_inicio` (desde quando vale o regime atual) e
`regimes_anteriores` (período, Simples e MEI). Sem `regime_inicio`, o atual só é conhecido no **mês corrente**: a mensagem da
E0160 fala "no mês de competência", e o passado é do tenant dizer. Data sem regime conhecido é 422 com a orientação, na
emissão, no lote do CSV, nos parceiros e na substituição. Quando o regime muda num `PUT` sem `regime_inicio`, a data antiga é
apagada: mantê-la faria o regime novo valer no passado. Vigência que não combina com a já gravada é 422, sem gravar. No
corpo do `/v2`, o cliente declara `opSimpNac` da competência e a nota sai com ele; se o cadastro sabe outro regime para
aquela data, é 422 (E0160). Na rota municipal, o RPS declara o Simples pela configuração: a emissão unitária recusa
competência com regime diferente do atual. O lote de RPS e a substituição municipal ainda declaram o regime de hoje: a
correção é do lote da NFS-e municipal.

**`apurado_pela_autoridade`** é lido de `infNFSe/valores` e `infNFSe/IBSCBS`, nunca da DPS. Valor fora do tipo do leiaute some
do grupo, sem erro e sem mudar o estado.

**Substituição.** `POST /v2/nfse-nacional/documentos/{referencia}/substituicao` cria outro documento, com referência própria,
pelo serviço da v1: competência da substituída, E0059 a E0064, prazo, confirmação do prestador e substituta sem desfecho são
os mesmos. Não é um evento porque quem registra o 105102 é a SEFIN; o XML dele, quando vem, sai pela rota de eventos da
antiga. `substitui_referencia` continua sendo outra coisa: a tentativa nova depois de uma que terminou sem nota.

**Limites do pedido.** Tamanho, ocorrências e faixa de cada campo do pedido são conferidos com o XSD 1.02 por teste
(`tests/test_contrato_v2_nfse_pedido.py`). Um só fica mais estreito: `qtdNCMBemMovel` (`TSNum3Dig` aceita 0) começa em 1,
porque a montagem do grupo da NT 009 já recusava quantidade zero e o pedido não aceita o que a montagem recusa. Domínio e
padrão (CST, `TSDec2V2`, `TSString` sem espaço nas pontas) não estão no modelo: a DPS montada do pedido é validada no XSD da
versão antes do número, e a recusa (`REGRA_LEIAUTE`, regra `XSD`) diz a tag e a faceta, nunca o valor.

**`dhEmi` do pedido.** Vai só no campo e nas regras dele (E0008, E0015). Versão do leiaute, endpoint, estrutura da NT 009 e o
prazo da substituição são do instante real do envio: um `dhEmi` antigo não faz a DPS sair num leiaute que o ambiente não
aceita mais nem perder campo do pedido.

**Substituição que não chegou à SEFIN.** A resposta (`erro_envio`) manda repetir `POST .../{original}/substituicao` com
referência nova. `substitui_referencia` recusa (`TENTATIVA_ANTERIOR_NAO_FINAL`) a tentativa que era uma substituição: a nota
comum no lugar dela deixaria a original autorizada, e seriam duas notas do mesmo serviço.

**Apuração da nota com os tributos do pedido.** O ISS é o `vISSQN` que a SEFIN apurou na NFS-e autorizada, e não a
`aliquota_iss` da configuração, que ignoraria `pAliq`, retenção, benefício e imunidade do pedido. Sem `vISSQN` (o XSD o deixa
opcional), a própria nota autorizada decide: `tribISSQN` diferente de 1 é ISS zero; tributável sem o valor é pendência
`ISS_NAO_APURADO`, e a apuração não fecha. As notas da v1 e as anteriores seguem pela alíquota da configuração.

**Versão do leiaute.** `leiaute.versao` é a da DPS enviada, gravada com a tentativa, inclusive na nota recusada ou incerta. Na junção com a vigência do leiaute (2026-12-23), passou a ser lida do atributo `versao` do XML da nota ou da DPS da última tentativa; sem XML legível, `leiaute` é `null`.

## 2026-12-23 — Regras de plataforma do contrato v2 (ONB-001, 074, 080 e 221)

- **Corpo (ONB-074).** 1 MiB, com o texto literal do requisito. Os bytes recebidos são sempre contados; `Content-Length`
  repetido ou que não é inteiro sem sinal é 400. Emissão do MDF-e (`/v1` e `/v2`): 2 MiB, porque o MOC MDF-e 3.00b
  (Visão Geral, p. 33, `sources/oficiais/insumos-2026-12-03/mdfe/manuais/MOC-MDFe-VisaoGeral-v3.00b.pdf`) aceita mensagem
  de até 2048 KB, e 20.000 chaves no corpo em tags têm 1.143.884 bytes. Rotas de arquivo: A1 (2 MiB), CSV e XML (6 MiB),
  termo do procurador (3 MiB), XML assinado do Integra Contador (o teto do `docZip` mais 1 MiB) e a imagem de entrega do
  CT-e, também pelo evento do `/v2` (15 MiB).
- **NF-e no teto de 1 MiB.** O MOC 7.0 (Visão Geral, regra B01, p. 101, `sources/oficiais/MOC7_Visao_Geral.pdf`) limita o
  XML de dados a 500 KB; quando o JSON chega a 1 MiB, o XML já tem de 1,4 a 1,65 MB. Logo o limite não barra NF-e que a
  fonte aceite. **Ressalva:** esse PDF está marcado "Projeto"; se algum autorizador aceitar mais, as linhas 413 abaixo
  passam a ser barreira real. Medidas da revisão independente de 2026-12-23 (JSON compacto):

  | NF-e, 990 itens | JSON (bytes) | XML | 1 MiB |
  |---|---|---|---|
  | mínimo | 384.896 | 697.442 | passa |
  | com IBS/CBS | 660.116 | ~1,04 MB | passa |
  | mais CEST, cBenef, IPI, vTotTrib | 875.936 | ~1,30 MB | passa |
  | mais ICMS-ST e FCP | 1.083.836 | ~1,54 MB | 413 (cabem 958) |
  | mais `infAdProd` de 232 | 1.328.366 | ~1,79 MB | 413 (cabem 781) |
  | `infAdProd` de 500 e `xProd` de 120 | 1.652.096 | não medido | 413 (cabem 628) |
- **API no loopback.** O compose publica em `127.0.0.1`; `API_HOST_BIND` abre para a rede privada.
- **Limite de consultas pontuais (ONB-221).** NT 2014.002 v1.40 §3.11.4.2
  (`sources/oficiais/insumos-2026-12-03/nfe/notas-tecnicas/NT-2014.002-v.1.40.pdf`): 20 consultas por NSU ou chave por
  hora, senão 656, e "o CNPJ é bloqueado por 1 hora". Um contador só para `consNSU` e `consChNFe`, por CNPJ interessado e
  ambiente **entre tenants** (`dfe_uso_por_interessado`): o limite da SEFAZ é do CNPJ, e dois tenants com o mesmo
  CNPJ dividem a cota, como dividem no Ambiente Nacional. A recusa não diz quem consultou. Janela deslizante de 1 h mais
  2 minutos de folga (o instante é gravado antes da rede, e o AN conta quando recebe). A consulta que falha no transporte
  conta, depois de o certificado abrir. Só a NF-e tem o número; as NT do CT-e e do MDF-e não o trazem.
- **Esperas do 656 e do 137.** Por documento, interessado e ambiente, entre tenants, respeitadas por `/v1` e `/v2`
  (§3.11.4.1 e §3.11.4.2). O 656 barra todo tipo de consulta; o 137 (ou o lote que entrega o último NSU) barra só a
  contínua. Contam de **depois da resposta**, mais os 2 minutos de folga: retomar antes da hora zera o prazo. O 656 e o 137
  são gravados antes de qualquer conferência do lote.
- **Retomada pelo `ultNSU` do 656 (NF-e).** A observação do §3.11.4.1 (p. 15) diz que o 656 de um `distNSU` traz o
  número da última consulta do CNPJ e que quem não conhece o `ultNSU` "pode realizar a consulta a partir deste número".
  O controle adota esse número quando está adiante do que tem e do que foi pedido (nunca volta), em `/v1` e `/v2`,
  registra o intervalo que ficou sem buscar (`intervalos_pulados`, nas respostas e no `GET .../controle`), avisa por
  `recebido.nsu_pulado` e orienta a buscá-lo por `consNSU` (20 por hora e até 90 dias, §3.11.4.2, p. 15). `consNSU`
  respondido encurta o intervalo. O `ultNSU` do 656 também vai na resposta (`ultimo_nsu_do_an`). As NT do MDF-e
  (2015.002 v1.03) e do CT-e (2015.002) não têm essa observação: neles o `ultNSU` do 656/678 não é adotado.
- **NSU inicial é declaração, não fato.** `POST /v2/recebidos/configurar` grava, com trilha a cada troca, o último NSU
  que o cliente diz já ter recebido. A declaração só se encerra com documento que chegue pela **fila** (`distNSU`); o de
  um `consNSU` não diz nada sobre o cursor. Enquanto aberta, o dono pode trocá-la, e, na NF-e, um 656 com `ultNSU` menor
  que o declarado faz a distribuição adotar o do AN, com trilha e aviso `recebido.nsu_corrigido` (um por recuo). É o
  único caso em que o cursor recua. Depois do primeiro documento da fila, 409 `DISTRIBUICAO_JA_CONFIGURADA`.
- **`completo` só com prova, e só no `/v2`.** Exige resposta 137 ou 138 do AN a um `distNSU` do próprio tenant, sem
  lacuna, sem intervalo pulado e sem consulta posterior do mesmo interessado, de quem for. Com a declaração aberta, a
  resposta só prova se o `maxNSU` alcançar o declarado: a NT 2014.002 §3.11.4.1 (p. 14 e 15) lê "não há mais
  documentos" em `ultNSU` igual a `maxNSU`; um 137 com `maxNSU` menor, ou zerado como no Exemplo 2 do `distNSU` (p. 17),
  não diz que o AN tem o que o cliente declarou. O cursor não recua por 137: nada na NT diz que o número dele é ponto de
  retomada. O pedido recusado (429) por consulta que não é a própria espera fica no controle (`barrado_desde`,
  `barrado_motivo`), sem identificar o outro. **O `/v1` da NF-e não afirma `completo`:** o controle dele é um só para os
  dois ambientes e não guarda o que faltou em cada lote.
- **NSU declarado negado pelo AN.** 589 (NT 2014.002 §3.10.2, regra H06) ou `maxNSU` maior que zero e menor que o
  declarado negam o número; o zerado do Exemplo 2 não diz nada. O cursor não recua (só o 656 dá ponto de retomada), mas
  a negativa fica no controle (`nsu_inicial_negado`: `cStat`, texto, maior número informado, desde quando), avisa uma
  vez (`recebido.nsu_negado`), tira o `completo` e deixa o dono declarar outro. Se a fila alcançar o declarado, o trecho
  de 1 até ele entra como intervalo pulado, com motivo `nsu_inicial_negado`: nada dele veio pela distribuição (o último
  NSU recebido pela fila antes da declaração é zero em todo caso em que se pode declarar). Um declarado alto demais que o
  AN nunca chegue a negar não é detectável.
- **"Respondeu" e "comprovou" são campos diferentes.** `ultima_consulta_em` é a última resposta do AN a um `distNSU` do
  tenant, qualquer que seja; a prova do `completo` é guardada à parte.
- **Lote recusado depois do 137.** A rota grava a espera como deste tenant, para a recusa seguinte não parecer alheia.
- **Máquina de estados conferida por sequências geradas.** Depois de sete reprovações por sequência não prevista, a
  declaração e a negativa passaram a ser abertas e fechadas num ponto só (`acertar_declaracao`), e
  `tests/test_onb_distribuicao_sequencias.py` percorre as sequências contra um AN simulado, conferindo invariantes.
  Com isso mudaram quatro regras: a negativa guarda o próprio número e fecha quando o cursor passa dele por qualquer
  via; o 656 não é negativa (§3.11.4.1: consumo indevido); resposta a um pedido superado por nova declaração é
  descartada; o 409 do `configurar` depende de documento gravado vindo da fila, e não do cursor. Intervalos não se
  sobrepõem nem incluem NSU já gravado.
- **`consNSU` e chave não andam o cursor no `/v1`.** O `ultNSU` deles é o NSU pesquisado (NT 2014.002, campo B08), não o
  ponto de continuação da sequência (§3.11.4.1); tratá-lo como cursor pulava tudo o que havia no meio.
- **`docZip` que não se lê conta no lote.** O `NSU` está no elemento, fora do conteúdo compactado: o leitor o devolve em
  `ilegiveis`, a conferência parte do menor NSU **mandado** (§3.5) e ele vira lacuna (`/v2`) ou intervalo com motivo
  (`/v1` da NF-e). `docZip` sem `NSU` numa consulta por NSU recusa o lote. Todo lote recusado desmente a prova anterior:
  o controle deixa de se afirmar `completo`. Vale para todo tenant do mesmo interessado: a hora da resposta a um
  `distNSU` é confirmada assim que ela chega, antes de ser interpretada, e não com o lote.
- **Declarar de novo.** O mesmo número não muda nada. A negativa do AN não se apaga por uma declaração menor: fica
  suspensa e volta a valer quando é declarado um número acima do que o AN pode ter (`nsu_negado_teto`: o `maxNSU` que
  ele informou ou, num 589 sem `maxNSU`, o anterior ao número negado, até ele informar um). O `maxNSU` de um 656 (678 no
  MDF-e) também conta: sem ele, um número acima do que o AN tem passaria pela estimativa.
- **Lote recusado.** Decidido no serviço (`sincronizar` do `/v2` e `consultar` do MDF-e no `/v1`), não nas rotas: tanto
  o lote incoerente quanto a resposta fora do XSD desmentem a prova anterior. O `/v2` **não impõe intervalo** entre
  tentativas: as esperas que existem são as do 656 e do 137, cada uma com motivo próprio no contrato, e criar uma
  terceira é mecanismo novo, que não foi construído; a mensagem de erro manda esperar uma hora. Com `docZip` sem NSU
  repetido pelo AN, a NF-e sai pelo 656 (intervalo pulado, a buscar por `consNSU`); CT-e e MDF-e não têm ponto de
  retomada e ficam parados até o AN mandar um lote legível.
- **Intervalo pulado.** Por documento, interessado e ambiente. Só encurta com o documento daquele NSU gravado ou com 137
  para ele; documento ilegível ou fora do XSD continua no intervalo, com `motivo`.
- **Uma consulta por interessado de cada vez.** A entrada confere esperas e cota e marca a consulta em curso com um
  identificador, confirmada antes da rede; só a dona devolve a vez. Abertura do A1, transmissão e gravação têm um prazo
  só, de 45 s, menor que a marca de 90 s; o limite de 30 s do SOAP vale por operação de rede. Erro, prazo ou
  cancelamento, em qualquer ponto, devolve a vez por uma sessão nova. Consulta cortada depois de o AN processá-la custa o
  lote: o `distNSU` seguinte recebe 656 e o lote vira intervalo pulado. A seguinte espera até 5 s e, sem a vez, recebe
  429 `consulta_em_andamento`.
- **`/v1` em dois ambientes ao mesmo tempo.** A linha de controle é uma só; depois da resposta ela é travada e relida
  antes de gravar.
- **Limites conhecidos deste controle.** A recusa por cota de `consNSU` gasta pelo próprio tenant, ou por consulta dele
  em curso, também é anotada em `barrado_*` (o contador e a vez são do CNPJ, sem dono): erra para o lado de não afirmar,
  e o `distNSU` seguinte limpa. Intervalo que o cliente depois declara ter continua pendente: erra para o lado de não
  afirmar, e só repete `consNSU`. NSU obtido por `consNSU` no `/v1` antes da migration 0083, ou fora dos 1.000 últimos
  obtidos assim, pode entrar num intervalo: também só repete `consNSU`. Um 137 com `ultNSU` à frente do pedido lista como
  lacuna números que o AN não distribui. A mesma resposta abre lacunas no `/v2` do MDF-e e nenhuma no `/v1`; qual vale
  está por conferir na fonte. No `/v1` da NF-e, um buraco no meio do lote aparece só em `lacunas` da resposta. No MDF-e e no CT-e não há recuo automático; a saída de um NSU declarado errado é declarar de novo.
- **Pedido barrado não abre o A1.** O CNPJ e a validade vêm do cadastro do certificado; o PFX só é aberto, e o uso só é
  gravado, com a vez tomada e a consulta indo sair. Se a abertura falhar (vencido, revogado), a vaga contada é devolvida
  e a marca, liberada.
- **Controle diz o motivo.** `GET /v2/recebidos/controle` lista as esperas do interessado, causadas por quem for, sem
  identificar o outro tenant, só para quem tem A1 ativo e válido daquele CNPJ. Os prazos devolvidos são arredondados ao
  segundo.
- **Migration 0083.** Nunca saiu do branch `claude/onb-plataforma`: nenhum banco aplicou as formas anteriores dela. Não há
  contagem de consultas a copiar, porque o esquema anterior a ela não a guardava; as esperas em curso nos controles são copiadas.
- **Limitação aceita até o lote do cursor único: dois tenants com o mesmo CNPJ.** A sequência de NSU é por tenant, mas
  o AN a controla por CNPJ (§3.11.4.1, p. 14 e 15). Um dos dois pode não receber nada pela distribuição. Medido com AN
  simulado, 8 janelas de uma hora:

  | Cenário | Tenant A | Tenant B |
  |---|---|---|
  | B consulta primeiro | 429 nas 8 | 656 na 1ª, documentos nas outras 7 |
  | Alternam quem vai primeiro | documentos em 4, 429 em 4 | 656 em 4, 429 em 4, nenhum documento |
  | A pontual | documentos nas 8 | 429 nas 8 |

  O que se perde fica visível (`completo` falso, `barrado_desde`, intervalos), não é recuperado sozinho, e o `consNSU`
  divide os 20 por hora entre os dois. **Decidido:** retenção compartilhada dos documentos por interessado, em lote
  próprio.
- **Pendente: descarte das linhas por interessado.** `dfe_uso_por_interessado` não tem rotina de descarte; no CPF, a
  linha fica depois de o tenant sair.
- **`AUTORIZADOR_INACESSIVEL`.** O requisito diz "não saiu"; várias rotas v1 e as reconsultas usam o código também sem
  essa certeza. O texto do catálogo só manda repetir com `pode_ter_sido_processada` false.
- **NFS-e de município não aderente no `/v2`.** Deixa de ser 409 `CAPACIDADE_INDISPONIVEL`: 422
  `MUNICIPIO_NAO_ADERENTE` quando há registro ABRASF 2.04 (a v1 emite) e `MUNICIPIO_SEM_DRIVER` sem ele.
- **Sem código novo sem quem o levante.** `LEIAUTE_INDISPONIVEL_NA_DATA` depende da vigência por data (ONB-090),
  `RNTRC_AUSENTE` do cadastro do RNTRC (ONB-073) e `CREDENCIAL_MUNICIPAL_AUSENTE` da rota municipal no `/v2`; a v1
  mantém `NFSE_CREDENCIAL_MUNICIPAL_AUSENTE` (renomear quebra o contrato).
- **Trilha.** `TRILHA_INDISPONIVEL` só quando o banco não grava por estado dele (conexão, recurso, trava, cancelamento);
  SQL errado, restrição violada e erro de código sobem como 500.
- **Mapa ONB.** Teste com `pytest.skip`, `xfail` ou `importorskip` em qualquer ponto não conta.
- **Documentos à mão do DZ23 (ONB-001).** `dz23.md` e `ENTREGA-DZ23.md` perderam as tabelas e descrições de estado; o
  gate recusa código de erro e afirmação de ausência neles.

## 2026-12-25 — DF-e do `/v1` da NF-e por interessado e ambiente (ONB-221)

**Defeito.** `dfe_documentos` era única por `(tenant_id, nsu)` e `dfe_controle` por tenant; o NSU é do interessado e do
ambiente. O `/v1` consulta pelo CNPJ do A1 ativo, então trocar de certificado, ou usar os dois ambientes, fazia o
documento de NSU igual contar como repetido e se perder.

**Decisão: consertar as tabelas do `/v1`, sem unificar com as do `/v2`.** `dfe_documentos` ganha `cnpj` e `ambiente` na
unicidade; `dfe_controle` passa a ter uma linha por par (migration 0088), e o resto do código do `/v1` continua o mesmo.
Passar o `/v1` para as tabelas e a máquina do `/v2` mudaria o contrato dele (validação por XSD, esperas gravadas no
controle, `consChNFe`, que o `/v2` não tem) e exigiria reescrever os testes: mais código e mais mudança. O cursor segue
separado entre `/v1` e `/v2`; cota e esperas já são do interessado (`app.recebidos.uso_do_an`). A retenção de
documentos compartilhada entre tenants do mesmo CNPJ continua no lote próprio.

**Linha antiga.** Identidade desconhecida (`cnpj` e `ambiente` nulos), nunca adivinhada: é listada e não prova nada. A
reentrega com o mesmo XML no mesmo NSU atribui a linha ao par que a recebeu, em vez de gravar outra igual; XML diferente
é outro documento.

**Cursor antigo.** Enquanto nenhum par tem cursor próprio (`nsu` em `cursores`, de um `distNSU` aceito), `GET` e `POST`
mostram o `ultimo_nsu` e o `max_nsu` antigos: um 429, um 656 ou uma consulta por `nsu` ou `chave` não os zeram. Depois
que um par tem cursor, o antigo some para todos: mostrá-lo a outro CNPJ faria o cliente pular documentos dele, o que é
perda; ver zero só repete consulta. Logo, o primeiro `ult_nsu` aceito de um par zera a vista dos outros que ainda não
têm cursor: quem usa dois pares parte, em cada um, do último NSU que ele mesmo guardou.

**Migration.** Cada par com `nsu` anotado em `cursores` ganha a sua linha; par sem `nsu` não ganha. Ela leva o `max_nsu`
antigo (ou o cursor, se maior) e o `barrado_*`. Não se sabe de quem eram, nem com um par só em `cursores` (o controle
era do tenant): todos os pares os recebem, para não afirmar que nada falta; o máximo fica marcado (`max_herdado`) e vale
só até o AN informar o do par num `distNSU`.

**Efeitos aceitos.** Documento antigo não dispensa lacuna até ser reentregue. Com mais de um par, depois da migration um
par pode mostrar lacunas e `barrado_desde` que eram de outro, até o seu primeiro `ult_nsu`. `GET /recebidos` não
identifica o par de cada documento. A pendência de ilegível não consulta `dfe_documentos`.

**Documento sem `NSU`.** A NT 2014.002 v1.40 tornou o retorno do `NSU` facultativo (§3.7, p. 10, consulta por chave) e
o `retDistDFeInt_v1.01.xsd` declara `docZip/@NSU` com `use="optional"`. Na consulta por `chave`, o documento sem `NSU`
(ou com o de 15 zeros) é gravado com `000000000000000`, que quer dizer "sem número": fica fora da unicidade (índice
parcial), do cursor, das lacunas e dos avulsos, e dentro do par a identidade dele é o conteúdo. O XSD é o mesmo para as
três consultas; o que muda é a NT:

* `consNSU`: devolve um único documento, "referente ao NSU informado" (§3.6, p. 9). Sem número (atributo ausente ou 15
  zeros) e sozinho na resposta, ele é gravado com o número **pedido** e fecha a lacuna, sem mover o cursor, desde que o
  `ultNSU` venha zero ou igual ao pedido (campo B08, p. 6: "Último NSU pesquisado"). Com outro `ultNSU`, os 15 zeros
  entram sem número e o atributo ausente recusa o lote (422). Com mais de
  um `docZip` não há como saber qual é o pedido: nada se atribui, e o legível sem número recusa o lote.
* `distNSU`: o lote é de documentos "e seu respectivo NSU" (§3.5, p. 8), e o documento sem o atributo recusa o lote,
  porque gravá-lo deixaria o cursor afirmar uma posição que ninguém informou. A saída: se o AN responder 656 ao pedido
  seguinte, o controle adota o `ultNSU` dele e registra o trecho em `intervalos_pulados`, a buscar com `nsu`; a fila
  segue. Se o AN repetir o mesmo lote em vez do 656, o 422 se repete: quem precisa seguir busca por `nsu` os números
  do trecho e pede a fila com `ult_nsu` depois dele (salto de quem chama, que não fica em `intervalos_pulados`).

**Quinze zeros na fila.** `NSU="000000000000000"` é numérico: no `distNSU` o documento é aceito e gravado sem número, a
fila anda pelo `ultNSU` e o número que faltar aparece em `lacunas`. Um `docZip` **ilegível** com 15 zeros cria o
intervalo pulado `0 a 0`, que nenhuma consulta fecha; já era assim, e a NT não prevê esse número.

**Número já ocupado.** Documento cujo NSU já está gravado no par com **outro** conteúdo entra sem número (15 zeros),
em vez de contar como repetido: um dos dois números pode ter sido deduzido no `consNSU`, e a fila que traz o verdadeiro
não pode perder o documento. O primeiro a chegar fica com o número.

**Leitura pela chave.** `GET /recebidos` ordena por NSU decrescente com teto de 100, e o documento sem número é o último:
o filtro `chave` devolve todos os documentos dela, sem teto (são os de uma nota).
Sem `limite` de propósito: são os documentos de uma nota só, com índice por tenant e chave, e cortar em silêncio
esconderia documento. A ordem não mudou, porque
`GET /controle` lê pela mesma função e precisa do NSU.

**Mesmo documento com e sem número.** Recebido por chave sem `NSU` e depois pela fila (ou o contrário), fica em duas
linhas. Juntá-las exigiria comparar o conteúdo com as linhas numeradas nos dois sentidos, e a identidade do documento
numerado passaria a ser duas; a repetição é visível e não perde nada.

**Lote que não se grava.** 422 `LOTE_DFE_INCONSISTENTE` quando: documento legível sem `NSU` numérico no `distNSU`, ou no
`consNSU` com mais de um `docZip`; `NSU` presente e não numérico na consulta por `chave` (fora do padrão `[0-9]{15}` do XSD); ou dois documentos
diferentes com o mesmo `NSU` (a NT, p. 7, o define como sequencial único por interessado). Nenhum documento do lote é
gravado; a tentativa e a espera ficam. No NSU repetido a saída é buscar por `nsu` os outros NSUs do lote e seguir com
`ult_nsu` igual ao número repetido, que fica sem registro. O ilegível de consulta por `nsu` ou `chave` segue como estava.

**Descida.** Não apaga documento: é recusada quando dois pares têm o mesmo NSU, ou quando um tenant tem mais de um
documento sem `NSU`. Os controles voltam a ser um por tenant,
com o menor `ultimo_nsu` entre os pares que têm cursor.

**MDF-e e CT-e no `/v1`.** O MDF-e já usa `dfe_distribuicao_documentos` e `dfe_distribuicao_controle`, com tenant,
documento, interessado e ambiente na chave. O CT-e não tem distribuição no `/v1`.

## 2026-12-24 — "Uma venda, uma nota" nos outros modelos (desenho; lote próprio)

Hoje a regra da venda inteira vale só na NF-e e na NFC-e (`app.api.v2.documentos`). BP-e (e TM, TA), DC-e, NFCom, NFAg,
NFGás, NF3e, CT-e, CT-e OS, CT-e Simplificado, MDF-e e NFS-e nacional conferem só a tentativa anterior direta: duas
substitutas da mesma anterior saem as duas, e a anterior que chega tarde não barra. O catálogo
(`TENTATIVA_ANTERIOR_NAO_FINAL`) e a descrição de `outra_nota_da_venda` dizem isso. Pendência no mapa ONB:
lote `onb-venda-modelos`.

Desenho, para esse lote:

1. **Módulo comum** `app/contrato_v2/venda.py`: `travar_cadeia`, `_raiz_da_cadeia`, `tentativas_da_cadeia`,
   `situacao_na_venda`, `conferir_venda`, `outra_nota_da_venda`, com um acessor por modelo para a prova. A NF-e e a NFC-e
   passam a ser um caso dele, sem lógica duplicada.
2. **A prova muda por modelo.** Transporte: só o XML é prova (`tem_autorizacao`). Núcleo de serviços: a nota dada por
   cancelada sem prova (`encerrado_sem_prova`) não barra como autorizada. MDF-e encerrado continua autorizado e barra.
   A conferência lê o documento, não `registro.estado`: nesses modelos o registro não acompanha a prova na mesma transação.
3. **Trava da venda na entrada**, em cada modelo (`travar_cadeia` antes da primeira conferência), e não só no gancho:
   sem ela, duas substitutas simultâneas não se enxergam antes do commit. Tomar a trava da referência anterior antes de
   calcular a raiz (a anterior pode estar na transação que a cria).
4. **Reconferência em todo caminho que grava a substituta**, na transação que grava e logo antes do commit (gancho
   `antes_de_confirmar`): o envio e a contingência off-line que grava sem transmitir (NFCom, NFAg, NFGás, DC-e, CT-e,
   MDF-e). Serviços: `app/bpe/servico.py`, `app/dce/servico.py`, `app/dfe_servicos/servico.py`, `app/nf3e/servico.py`,
   a reserva dos transportes (`app/api/v2/transportes.py`, `app/api/v1/transportes_transmissao.py`) e a NFS-e nacional
   (`app/api/v2/nfse.py`, que tem `substitui_referencia` e confere só a anterior direta).
5. **Ordem das travas**: conferir quem grava a prova em cada serviço (todos por `reler_com_trava`) antes de travar vários
   documentos da cadeia.
6. **`outra_nota_da_venda` em todo `_saida`.** A de BP-e e NF3e é síncrona e não recebe a sessão: muda a assinatura e as
   chamadas.
7. **CT-e e MDF-e**: a reconsulta de `erro_envio` volta a perguntar (o 217 não é definitivo), como na NF-e.
8. **Testes por modelo**: duas substitutas em sequência e simultâneas, cadeia A, B, C com a prova tardia de A, prova
   durante o certificado, cancelada e outro ambiente que não barram.

Pendências registradas na revisão def7 (NF-e e NFC-e), sem correção neste lote:

- **Raiz da venda calculada sem a anterior ainda em criação.** Se B substitui A antes de a transação que cria A terminar,
  `_raiz_da_cadeia` não vê A e B trava a venda pela raiz A. Exige que o cliente substitua uma referência antes de receber a
  resposta dela. Tomar a trava da anterior antes da raiz inverte a ordem das consultivas (venda antes da referência) e
  arrisca impasse com a devolução; a correção fica para o lote `onb-venda-modelos`, com a trava na entrada.
- **Resposta tardia do envio descartada.** Se a reconsulta encerra a emissão com 217 depois do prazo de emissão ativa, a
  rejeição que o envio traz depois não é gravada no registro (os dois estados são substituíveis; a prova sempre passa).
- **Pendências do lote `onb-fault-emissao`** (revisão def9, `D:/IA-Workspace/DZ23/evidencias/auditorias/2026-12-24-def9-claude.md`), sem correção neste lote:
  - (a) **ALTO** (parecer, linhas 60 a 78; `app/api/v2/documentos.py:1401` e equivalentes): a emissão com Fault responde
    502 "a nota não foi recebida", sem `pode_ter_sido_processada`, e o registro vai a `erro_envio`. Com a nota registrada
    pelo autorizador e a substituta emitida sem reconsultar: duas notas na NF-e `tpEmis` 5 e 7 e na NFC-e 9 (com
    `outra_nota_da_venda` nos dois lados); em BP-e, CT-e, CT-e Simplificado, CT-e OS, MDF-e, NFCom, NFAg e NFGás, a
    substituta sai com o mesmo número e outra chave, sem aviso. Deve vir antes de liberar produção.
  - (b) Carta de correção (parecer, linhas 82 a 91; `app/api/v2/documentos.py`, fim de `pedir_evento`;
    `app/nfe/evento_servico.py`, ramo `ja_registrado`): o 573 vira `registrado` com o texto errado se a reconsulta
    liberou o pedido antes de o autorizador listar o evento, ou se a carta veio de outro sistema.
  - (c) Duas rotas da v1 respondem 500 no Fault (parecer, linhas 42 a 44 e 93 a 96): `app/api/v1/nfe_eventos_rtc.py:296` e
    `app/api/v1/nfe_inutilizacao.py:176`. Na tabela acima, marcadas como abertas. A da manifestação foi fechada na junção
    com o lote dos recebidos.
  - (d) Reconsulta com Fault responde 500 no `/v2` em NF-e, NFC-e e NF3e (parecer, linhas 46 e 98 a 102;
    `app/api/v2/documentos.py:1773` e `:2219`, `app/api/v2/nf3e.py:440` e `:909`; por leitura, `app/api/v1/nf3e.py:461`).
    A tabela acima diz o que o código faz hoje.
  - (e) Eventos que não são cancelamento em NFCom, NFAg, NFGás e BP-e (parecer, linhas 104 a 109;
    `app/api/v2/documentos.py:637`, `decidir_cancelamentos`): a reconsulta não os decide; o pedido fica `situacao_incerta`
    e a saída é repetir o mesmo pedido.
- **SOAP Fault na emissão (lote `onb-fault-emissao`).** A regra única do Fault vale para eventos. Na autorização do
  documento (tabela acima, última linha), o Fault ainda é lido como "não recebido": o registro vai a `erro_envio` e o
  número pode ser reaproveitado. Se o autorizador tiver autorizado antes do Fault, a substituta com o mesmo número sai
  com a mesma chave (204 e devolução, na NF-e) ou com outra (`outra_nota_da_venda`). Levar a regra à emissão muda o
  número e a substituição de todo modelo e fica para esse lote.
- **Trava da venda durante a rede.** A emissão segura a trava da venda no certificado e no status da SVC (409 depois de 5 s
  para outra substituição da mesma venda). A prova que chega nessa janela é pega pela reconferência.

## 2026-12-23 — Aviso do Pillow sem versão corrigida: risco aceito com prazo

- **O que aconteceu.** O `pip-audit` do main (run 51404768606) reprovou o Pillow 13.0.0 pelo aviso
  `GHSA-rr9w-vmjp-9cg9`, que a base também lista como `CVE-2026-137940`. O commit não tocava no Pillow: o aviso foi
  publicado depois do último CI verde. Não há versão corrigida publicada; a 13.0.0 é a mais nova e as anteriores têm
  outros avisos.
- **O que o aviso diz.** A divisão e o resto inteiros do `ImageMath` não tratam `INT32_MIN` com divisor `-1`, e o processo
  cai. Só é alcançável por quem chama `ImageMath` com imagem de modo `I` vinda de fora.
- **Por que não atinge o motor.** O Pillow entra só como dependência do `reportlab`. O motor não importa `ImageMath`, o
  `reportlab` instalado também não, e a única imagem que o motor desenha é o QR Code que ele mesmo gera. Nenhuma rota
  recebe imagem de cliente.
- **Decisão.** Esse aviso, e só ele, é ignorado no passo do `pip-audit`, pelos dois códigos, porque a ferramenta ora
  o apresenta por um, ora por outro (ADR 0006: registrar o risco com prazo, nunca desligar a checagem).
  `tests/test_auditoria_de_dependencias.py` reprova aviso ignorado que não esteja aqui e qualquer uso de `ImageMath` no
  código.
- **Prazo.** Rever até 2027-01-31 ou quando sair Pillow corrigido, o que vier antes: sobe a versão e a exceção sai.


## 2026-12-24 — Venda adiada: o corpo gravado tem de servir no mês do pagamento

**Defeito (P2, revisão do PR #247).** A venda de serviço que só emite no pagamento guardava `competencia` do mês corrente
sem a data. Se o pagamento vinha no mês seguinte, a emissão recusava (o mês já não era o corrente), o corpo da venda é
imutável e registrar a mesma referência com a data dava conflito de idempotência: a venda ficava sem saída.

**Como o gatilho é resolvido.** O pedido não escolhe o gatilho: as regras do tenant (`PUT /v1/me/regras-documento`) são
avaliadas no registro com o gatilho `venda_registrada` e na confirmação com `pagamento_confirmado`. A venda é adiada quando
nenhuma regra emite no registro.

**Decisão.**

- Venda de serviço adiada com `competencia` e sem `data_competencia`: 422 `PEDIDO_INVALIDO` no registro, campo
  `servico.data_competencia`, com a orientação de informar a data ou omitir `competencia`. Nada é gravado. Se uma regra
  emite no registro, nada muda.
- Sem `competencia` nem data, a nota sai com o dia da emissão em Brasília, no mês em que o pagamento for confirmado.
- Venda adiada gravada antes desta regra (só o mês) e paga em outro mês: `POST /v2/vendas/{referencia}/pagamento-confirmado`
  aceita o corpo opcional `{"data_competencia": "AAAA-MM-DD"}`, do mesmo mês gravado. Sem ele, 422 com `proxima_acao`
  dizendo o que mandar; a venda continua aguardando. A data entra no corpo guardado; a impressão do pedido original não
  muda. No mesmo mês a confirmação dispensa a data, como antes. A data na confirmação só vale para venda de serviço sem
  ela; nas outras, 422.

**Mesmo padrão em outros caminhos (corpo gravado agora, emitido depois).** Só a venda tinha o defeito. O lote CSV emite
cada linha no processamento e, sem a data, a recusa deixa a linha inteira no relatório e a chave livre. DZ23 e Brizu emitem
na hora e o mesmo `evento_id` volta com a data (a fatura nunca transmitida é completada). O lote de RPS, a substituição e
o `/v2/nfse-nacional` emitem na hora. A retomada e a reconciliação reusam o XML assinado, que já tem a competência. O
worker de lote só reidrata as linhas gravadas.
## 2026-12-23 — Versões travadas em `uv.lock` e RSA-SHA1 sem o `signxml`

Fecha as duas pendências de 2026-12-19.

- **Trava.** `uv.lock`, gerado do `pyproject.toml`, com SHA-256 de cada arquivo. CI, imagem e publicação instalam por
  `uv sync --locked`; o `uv` entra com versão e hash (`ops/uv-requirements.txt`). O que constrói o pacote (hatchling) está no
  grupo `construcao` e a construção é sem isolamento, que baixaria a versão do dia. Escolhido no lugar de
  `uv pip compile` porque o Dependabot refaz a resolução inteira da trava; num `requirements.txt` ele troca um pino por vez.
- **Assinatura RSA-SHA1.** A 5.5.1 e a 5.5.2 recusam SHA-1 ao assinar dentro do próprio `sign()`, sem opção pública. A
  montagem passou para `app/core/xmldsig_sha1.py` (`lxml` e `cryptography`), comum aos DF-e e ao ABRASF 2.04 e sem parâmetro
  de algoritmo. Os bytes saem iguais aos que o `signxml` 5.4.0 gerava, menos as quebras de linha do `X509Certificate`
  (abaixo). Não se sobrescreveu função privada da biblioteca: seria depender de um
  detalhe que muda sem aviso. A NFS-e Nacional (SHA-256) continua no `signxml`.
- **`X509Certificate` em uma linha.** O MOC NF-e 7.0 (item 4.2.1.3, p. 51) manda não incluir line-feed no XML, e o exemplo
  da p. 54 traz o certificado corrido. O `signxml` quebrava em linhas de 64 colunas. O `KeyInfo` não entra no digest nem na
  assinatura. Não há no repositório NF-e, CT-e ou MDF-e autorizado por SEFAZ para comparar: conferir em homologação. A NFS-e
  Nacional continua com as quebras, formato que a Produção Restrita aceitou.
- **Verificação.** Toda chamada declara os algoritmos aceitos, sem herdar o padrão da biblioteca. `procNFe` e ASSIN-004: só
  RSA-SHA1, digest SHA-1 e C14N inclusiva, que o XSD de NF-e e CT-e fixa. NFS-e Nacional: só RSA-SHA256 com SHA-256, o que o
  motor assina. Isso é escolha do projeto: o XSD da NFS-e deixa o algoritmo livre, e a função só é usada em teste e
  diagnóstico. Rever antes de conferir NFS-e assinada por terceiro.
- **Validade do certificado na data do documento.** O `signxml` compara com o relógio de hoje, e o A1 vale no máximo um
  ano: nota arquivada saía como "assinatura NÃO confere", e nota autorizada não era gravada se o A1 vencesse antes da
  reconciliação. Vale agora o `dhRecbto` do protocolo ou, sem protocolo, a `dhEmi`. Sem nenhum dos dois legível, vale hoje.
  Fora da validade tem mensagem própria na ASSIN-004 e motivo próprio (`certificado`) em `verificar_nfeproc`. Cadeia e
  revogação continuam fora da conferência, e o protocolo não é assinado pelo emitente: isto não prova quando se assinou.
- **O que a assinatura cobre.** A ASSIN-004 exige que o elemento assinado seja o corpo que as outras regras leem, pelo `Id`.
  Antes, um original escondido em outro ponto do XML bastava para "assinatura íntegra".
- **Mudança de comportamento na auditoria.** A ASSIN-004 herdava o padrão, que recusa SHA-1: acusava toda NF-e e CT-e
  assinada como manda o leiaute, e aceitava SHA-256, que ele não permite. Agora confere a que segue o leiaute, com o
  certificado vigente na data do documento.
- **Faixa do `signxml`.** `>=5.4,<5.6`: os testes de assinatura passam com 5.4.0, 5.5.0, 5.5.1 e 5.5.2. O piso subiu de 3.2
  porque as anteriores não foram provadas.
- **Commit da imagem (ONB-002).** `GET /v2/version` já lia `GIT_COMMIT`, que nada preenchia. O `Dockerfile` ganhou o `ARG`, e a
  CI passa o commit e confere o valor dentro da imagem.
- **Continua sem trava.** As imagens de serviço da CI (PostgreSQL e Redis) e os pacotes `apt` seguem por etiqueta. As que
  montam a nossa imagem (BuildKit e QEMU) vão por digest, atualizado à mão: o Dependabot não as acompanha.
## 2026-12-23 — Conferência do PGDAS-D por receita e qualificação

- **O que mudou.** Cada `receitasAtividade` é uma parcela, com a sua qualificação. As atividades 2 e 5 conferem com ST,
  monofásica e antecipação tributo a tributo. Atividade com retenção ou substituição em que só parte das receitas declara a
  qualificação é recusa: antes o tributo saía do total.
- **`idDeclaracao` (M066).** Só conclui a operação com 17 dígitos. Antes, `null` virava o número "None" numa operação
  concluída, e a consulta por ele nunca acharia a declaração.
- **Tabela, fontes e pendências:** ADR 0044, "Conferência por receita e qualificação".
- **Depois da revisão.** Conferência só com `previa.sublimite_excedido` declarado, e recusa quando RBT12 + receita do PA
  pode passar do sublimite. IPI e ISS simultâneos com o ISS acima do teto é recusa também com o ISS fora do DAS, na
  apuração e na conferência. Número de declaração e de DAS com 17 dígitos na resposta e no índice.

## 2026-12-23 — Documentos recebidos: manifestação com prova, CT-e Simplificado e desacordo no `/v2`

**Manifestação do destinatário (ONB-222).**

- **Duas de cada tipo, e não duas no total.** O requisito diz "até 2 eventos conclusivos". A fonte diz "até duas vezes cada"
  (Ajuste SINIEF 07/05, cláusula 15-C, §2º, redação do Ajuste 43/23), e o exemplo da NT 2020.001 v1.60, item 3.E, tem três
  conclusivas válidas: confirma, desconhece, confirma. Vale a fonte. O terceiro do mesmo tipo é
  `409 EVENTO_NAO_PERMITIDO_NO_ESTADO`, sem transmitir, também na v1.
- **A ciência entra no mesmo limite.** A regra H02 da NT (p. 16, rejeição 594) aparece duas vezes: "= 1" e "no máximo, 2".
  A primeira está riscada no PDF (traço de 0,7 pt sobre o texto, no conteúdo da página), e a que vale não distingue o tipo.
- **Repetir é idempotente só para a manifestação que vale.** Antes, confirmar de novo depois de desconhecer devolvia a
  primeira confirmação e nada saía: o exemplo da própria NT não funcionava. Agora é evento novo. O custo é uma
  retransmissão atrasada do cliente, depois de outra manifestação, voltar a valer; o limite de duas contém o efeito.
- **A intenção é gravada antes da rede**, e a rede não segura a trava, como nos eventos do CT-e. Sem resposta, o mesmo pedido
  sai na mesma sequência, com o mesmo XML enquanto ele puder ser aceito. Com outro certificado, outro autor (a v1 usa o CNPJ do
  certificado, e o `/v2` o do interessado) ou depois de uma recusa, o evento é remontado e reassinado: a duplicidade é por
  chave, tipo e sequência (NT 2020.001 v1.60, 3P15-10), então continua sendo o mesmo evento. Com uma conclusiva na rede, outra é
  `409 IDEMPOTENCIA_EM_ANDAMENTO`. A v1 segue a mesma regra.
- **A ordem é a do último envio que pode ter registrado o evento** (`enviado_em`, gravado antes de cada envio). O 573 e a recusa
  dizem que aquele envio nada registrou, e devolvem a hora anterior. Uma conclusiva sem resposta, ou em 573, depois da última
  registrada põe a nota em dúvida (`manifestacao_incerta`) e tira a vigência da anterior.
- **Custo declarado:** pedir de novo a conclusiva anterior com a posterior em dúvida gasta a segunda sequência do tipo, mesmo que a
  posterior nunca tenha chegado. Não há como saber, e só o novo envio garante que a pedida é a mais recente.
- **A nota mostra o último registro**, relido com trava depois da rede, e não o da chamada que terminou por último. A
  manifestação pela v1 também a acerta.
- **O limite é por ambiente**: homologação não gasta a sequência da produção.
- **Justificativa do desconhecimento é opcional.** O `e210220_v1.00.xsd` traz `xJust` com `minOccurs="0"`, a H01 (595) só a
  cobra do 210240, e o requisito também. Se vier, tem de 15 a 255 caracteres.
- **136 é registro** (NT, 6.3.9): vinha como recusa. **573 não é prova**, mas diz que o evento está registrado naquela
  sequência: a resposta é `situacao_incerta`, e repetir o pedido não envia nada, porque a sequência seguinte seria o mesmo
  evento duas vezes. Só outra conclusiva registrada depois de todos os envios dela libera a segunda. Na v1 o 573 continua
  `ja_estava_registrada`.
- **A recusa que prova a ausência encerra a dúvida.** A NT 2020.001 v1.60 põe a duplicidade (573, regra 3P15-10, p. 15) antes do
  autor divergente (575, 2P21-10, p. 15), da justificativa (595, H01, p. 15), da sequência (594, H02, p. 16), do prazo (596, H03,
  p. 16), da NF-e cancelada ou denegada (650 e 651, H04 e H05, p. 16) e da ciência depois da conclusiva (655, H06, p. 16). Uma dessas
  recusas, na mesma sequência de um envio sem resposta, diz que ele não registrou nada: a intenção some. Qualquer outra (assinatura,
  schema, lote, Fault, serviço parado) mantém a dúvida. H07 (658) e H08 (496) também vêm depois, e ficam de fora: a primeira não vale
  no Ambiente Nacional, e a segunda é da chave, que não muda entre dois envios.
- **Pendência externa `MANIFESTACAO-ORDEM-DAS-VALIDACOES`.** A NT dá a ordem das regras, mas não garante que o autorizador as execute
  nela. Só um teste em homologação confirma.
- **O texto da justificativa não abre sequência.** O autorizador não o olha na duplicidade. Em 573, qualquer texto exige
  `registrar_nova_sequencia`; com um envio sem resposta, outro texto é `409 EVENTO_NAO_PERMITIDO_NO_ESTADO`, e `proxima_acao` manda
  repetir o original. Só depois de uma registrada com prova o texto novo é evento novo.
- **`enviado_em` nunca anda para trás** entre as manifestações da nota: se o relógio recuar, vale a hora da última mais 1 µs.
- **O histórico da v1 traz o `ambiente`** de cada item e aceita o filtro `ambiente`. Não há ambiente do tenant no modelo (ele vem em cada
  pedido), então, sem o filtro, saem os dois.
- **`registrar_nova_sequencia` é a saída do 573.** Quem manifestou no portal ou em outro sistema ficaria sem poder retificar, o
  que a norma permite. O destinatário declara que quer a sequência 2 sabendo que a 1 pode existir. Só vale com o tipo em 573,
  gasta a segunda e última do tipo, e fica na resposta (`nova_sequencia_declarada`) e na trilha
  (`nfe.manifestacao.nova_sequencia_declarada`). Sem o campo nada sai, e `proxima_acao` diz que ele existe. Os prazos
  são os da decisão abaixo.
- **Pendência externa `MANIFESTACAO-573-SEM-PROVA`.** Nenhum serviço documentado devolve ao destinatário o protocolo da
  manifestação que ele mesmo registrou. A consulta de situação lista "unicamente os Eventos de Cancelamento, Carta de Correção
  e EPEC" (MOC 7.0, §5.4.3, p. 83; NT 2015.002 v1.41), embora o leiaute aceite qualquer `procEventoNFe` (ER10, p. 82), e a
  distribuição entrega a manifestação ao emitente e a terceiros, não ao destinatário (MOC 7.0, Tabela 5-25). Por isso não há
  consulta aqui. Falta: fonte oficial, ou resposta de homologação, que mostre onde ler esse protocolo.
- **Prova guardada**: `nfe_manifestacoes.proc_evento` (migration 0081), servida em
  `GET /v2/recebidos/{chave}/eventos/{tipo}/{sequencia}/xml`. `registrada_em` passa a ser o `dhRegEvento`. O registro
  anterior continua valendo pelo protocolo, sem XML.
- **Prazo: o das finais é do autorizador; o da ciência é conferido aqui** (Ajuste SINIEF 07/05, cláusula décima quinta-C).
  - Confirmação, desconhecimento e operação não realizada saem mesmo depois do prazo do caput. O §1º diz que ele "não se aplica às
    situações previstas no Anexo II" (combustíveis e outras), que a nota recebida em resumo não identifica: recusar aqui bloquearia
    manifestação válida. O 596 volta como `MANIFESTACAO_RECUSADA`, com o motivo e a orientação.
  - A retificação também sai: o §3º dá 30 dias da primeira manifestação, a NT 2020.001 v1.60 manda observar os dois prazos sem dizer
    qual prevalece, e o §2º limita a duas de cada tipo (isso o serviço confere).
  - A ciência nova depois de 10 dias da autorização é `409 EVENTO_FORA_DO_PRAZO`, sem transmitir (§4º): o §1º só afasta o prazo do caput.
    O último dia inteiro, em Brasília, ainda vale. Sem a data da autorização (nota que não veio pela distribuição), decide o
    autorizador. A tentativa sem resposta é reenviada mesmo vencida, porque só o reenvio diz se ela já estava registrada.
  - `prazo_manifestacao` é informação: o prazo do caput pela redação vigente na data da autorização (90 dias até 10/12/2020; 180 de
    11/12/2020 a 31/05/2026, Ajuste 44/20; 90 desde 01/06/2026, Ajuste 14/26), com o aviso do Anexo II.
  - **Revisto na junção.** O lote dos defeitos ONB recusava as finais aqui, com `EVENTO_FORA_DO_PRAZO`, depois dos 90 dias e dos 30 da
    retificação, sem considerar o §1º. O campo dele também contava 90 dias para nota autorizada na vigência dos 180.

**CT-e Simplificado recebido (ONB-223).** O `cteSimpProc` é lido e validado no `procCTeSimp_v4.00.xsd`; o valor é o
`total/vTPrest`. Que o Ambiente Nacional o distribua não está em fonte oficial, como no CT-e OS: aceitar evita a lacuna
permanente. Quem já tem a lacuna a fecha pedindo o `nsu` dela em `/v2/recebidos/sincronizar`. A NFS-e tomada continua
bloqueada pela **D31**.

**Desacordo do tomador (ONB-142 e ONB-151).**

- Fica em `POST /v2/recebidos/{chave}/eventos` (`desacordo` 610110 e `cancelamento_desacordo` 610111), porque o autor é o
  tomador e o documento é recebido (MOC CT-e 4.00 §3.7.1, §6.5 e §6.6). O DZ23 lista os dois entre os eventos de `cte` e
  `cteos`: os nomes são os mesmos, a rota não. `GET /v2/capacidades` os declara em `eventos_recebidos`.
- O registro é o da v1 (`app.cte.evento_tomador`), com o tomador do simplificado lido de `infCte/toma`. A `idempotencia`
  fica em `pedidos_evento_recebido` (migration 0082): `eventos_v2` pende de documento emitido.
- A reconsulta usa o `CTeConsulta`, que lista os eventos com protocolo (MOC §4.5, GR09), com a mesma leitura dos
  documentos emitidos, e grava sob a trava de quem envia o evento.
- A recusa de uma nova tentativa (108, por exemplo) não resolve a anterior sem resposta: o evento segue pendente, na mesma
  sequência. Depois do 631 da própria tentativa nada mais é enviado. Vale também na v1.
- O pedido guarda o `detEvento` que enviou e só recebe a prova de evento com esse conteúdo.
- A `idempotencia` não aceita barra: ela vai no caminho da reconsulta.
- A rota pede o escopo `emissao`, como na v1. Aceitar também o escopo `recebidos` depende de `app/api/deps.py`.

## 2026-12-23 — Registro do transportador no cofre e o conteúdo que faltava no CT-e OS e no MDF-e (ONB-073, 150, 170, 172, 173)

**RNTRC, TAF e registro estadual no cofre.** `PUT /v2/transportador/credenciais`, um número por CNPJ e tipo, selado como o CSC
e nunca devolvido. O RNTRC é público na ANTT; o requisito o trata como credencial, e o cliente conta só com o "sim" de
`/v2/capacidades`.

- **O TAF e o registro estadual entram também.** A ONB-073 só nomeia o RNTRC, mas o CT-e OS não tem RNTRC no leiaute, e o
  cliente envia `rodoOS` vazio contando com o cofre.
- **O CNPJ é o inteiro, não a base.** O número é do estabelecimento emitente. Usar o da matriz numa filial seria palpite.
- **Qual vai ao CT-e OS.** Registro estadual na prestação interna e TAF na interestadual (Anexo I, 839 e 840). O registro é de
  um estado: o do cofre só vale na UF do emitente, e fora dela o pedido precisa trazê-lo.
- **MDF-e.** Só para `tpEmit` 1 e 3. Na operação interna o RNTRC é opcional (F108): entra quando há cadastro e não se cobra
  quando não há. A interestadual sem ele era `REGRA_LEIAUTE` e passa a `RNTRC_AUSENTE`.
- **Validade.** O requisito a pede na leitura, e não há fonte em `sources/` para calculá-la: é a data que o dono informa. O
  serviço não recusa por ela; a situação do registro é conferida pelo autorizador (681 a 687).
- **A repetição não muda.** O hash é o do corpo recebido, sem o número do cofre: trocar o cadastro não vira conflito.

**CT-e OS complementar e de substituição.** `infCTeNorm` é escolha do XSD com `infCteComp`, então `descricao_servico` aceita
nulo (o contrato da v1 o mantém obrigatório) e a falta dele é cobrada pela regra 458. Três regras passam a olhar o tipo, como no texto do MOC: 838 (viagem
depois da emissão) só no normal, 650 (limite de valor) só no normal e na substituição, 754 e 798 não no complementar. A
existência, a situação, o tomador e as UFs do documento referenciado ficam com o autorizador.

**`refCTeCanc`.** A H038 (815) só o recusa no transporte de pessoas; o XSD diz "Somente para Transporte de Valores". Vale o mais
restrito: excesso de bagagem também é 422.

**GTV-e.** `infGTVe` é obrigatório no transporte de valores, no normal e na substituição (927), referencia a chave do modelo 64 e
confere os valores (881, 882, 886, 887, 898, 899 e 936). A GTV-e em si continua
sem motor.

**DACTE OS.** O Anexo II, item 4, não prevê a partilha do ICMS. O quadro é o do DACTE, só quando o XML tem o grupo. Todos os
`seg` são impressos; antes saía só o primeiro.

**Carregamento posterior do MDF-e.** MOC 3.00b, F21, F22, F24 e F27 conferidas aqui. A 712 (outro MDF-e sem inclusão há mais de
168 h) é do autorizador. O município de descarga sem documento passou a ser conferido no pedido inteiro, e a recusa diz a
posição dele.

**Prestação parcial de CT-e Simplificado.** NT MDF-e 2024.002: 525, 526 e 527 aqui. A chave não diz o `tpCTe`, então a 524 (só
para CT-e Simplificado) é do autorizador. "Duplicada na prestação parcial" foi lido dentro do mesmo CT-e: a mesma nota em dois
CT-e não é recusada por esta regra.

**UF do MDF-e no corpo antigo.** `emitente.uf`, `uf_inicio` e `uf_fim` aceitavam qualquer par de letras, e a do emitente quebrava
ao compor a chave (500). Agora é 422 com o campo.

**MDF-e não encerrados.** O requisito não nomeia a rota: `GET /v2/mdfe/nao-encerrados`, sobre o mesmo serviço da v1. O simulador
não guarda manifestos e responde 112; a lista de verdade só existe no autorizador.

**Vários A1 por tenant (ONB-072) não entrou.** A escolha pelo CNPJ-base exige que quem pede o certificado diga o emitente, e um
desses pontos é a emissão da NF-e no v2, que outro lote altera agora.

## 2026-12-24 — CT-e OS e MDF-e pelas notas técnicas posteriores ao MOC (ONB-150, 151, 170, 173)

**Causa.** As regras do lote saíram do MOC CT-e 4.00 e do MOC MDF-e 3.00b sem conferir as notas que os alteraram depois. A
varredura cobriu as NT de CT-e e de MDF-e em `sources/oficiais/`, fora as 2015.002 dos dois (distribuição de DF-e). As de BP-e
importam só pela chave da H029 e não mudam a formação dela:

| Nota | O que muda nas regras deste lote | Onde ficou |
|---|---|---|
| CT-e 2023.001 v1.03 | §5: H045a (927) exige `infGTVe`; evento 110170 revogado; 758 revogada. §6: H025 (841) só no normal e na substituição. §2 e §4: inutilização e versão 3.00 (990 e 991) | 927 e a recusa do evento; a 841 já era assim |
| CT-e 2023.002 v1.01 | insucesso na entrega: só modelo 57 | nada |
| CT-e 2024.001 v1.04 | p. 6, CT-e 57: G040a (930), G065a (931) e G071a (932), 6 meses; G161a (933), 12 meses. CT-e OS: H029a (934), H038a (935), H046a (936), 6 meses; H102a (933), 12 meses. p. 4 e 5: FS-DA vedado (928 e 929); `dhCont` e `xJust` só na contingência (937). Também: `vICMSDeson` e `cBenef`; campos vedados na carta de correção | as sete de idade; FS-DA nunca foi aceito; a 937 é da montagem (`conferir_dhcont_xjust`). O resto não muda as regras do lote |
| CT-e 2024.001 v1.10 (IBS/CBS) | substituída no CT-e pela 2025.001 (§1 dela) | nada |
| CT-e 2024.002 v1.05 | CT-e Simplificado: sem regra de CT-e OS. G0021 (943), G028 (945) e G037 (950), 6 meses | já estavam |
| CT-e 2025.001 v1.14b | §11: 739 dispensada para tomador no exterior (autorizador). §12, p. 20: reescreve G161a e H102a (933). §13: GTV-e só com `tpEmis` 1 ou 2. §14: H020a (380). §15: UFs da H093 (617) | a 933, abaixo; a 380 e a 617 já estavam; o motor não emite GTV-e |
| CT-e 2026.001 v1.01 | `pgtoVinc` | fora do lote (ONB-144) |
| CT-e 2026.002 v1.01 | IBS/CBS, ALC e antecipação: grupos que o motor não monta | nada |
| CT-e 2026.004 v1.02 | §6: off-line no lugar de FS-DA e EPEC. §2: `gMultaJuros`, não montado | já estava |
| CT-e 2026.005 v1.01 | §10, p. 12: 909, complementar do Simples só de um mês | 909 no CT-e 57 e no CT-e OS |
| MDF-e 2024.001 v1.02 | F30a (518) e F37a (519), 6 meses; F89c (523), reboque com cavalo mecânico; F45a não se aplica (sem `infMDFeTransp`) | 518 e 519; a 523 já era conferida (`app/mdfe/rodoviario.py`); 521 e 522 dependem da base da SENATRAN |
| MDF-e 2024.002 v1.01 | F36a a F36g | 525 a 527 já estavam |
| MDF-e 2025.001 v1.03 | F55a e F55b; F113a e F113b dependem do cadastro da ANTT | já estava |
| MDF-e 2026.001 v1.00 | CIOT (684) | já estava |

**Evento 110170 (GTV).** Revogado em produção desde 26/06/2023. O XSD `evGTV_v4.00.xsd` ainda vem nos pacotes oficiais, até no da
NT 2026.005, e isso não o restabelece. As duas rotas respondem 422 `EVENTO_REVOGADO`, com a nota e o que o substitui. A
montagem saiu do código. A repetição de um pedido registrado antes continua devolvendo o gravado: no `/v2`, pela idempotência; na
v1, que não a tem, quando as guias são as do último 110170 registrado do documento. Tentativa sem desfecho, na v1, também é
`EVENTO_REVOGADO` e continua legível em `GET /v1/transportes/cte-os/{chave}`. A ONB-151 pede
o evento: esse trecho do requisito está incorreto, como o EPEC na ONB-142.

**909 no CT-e OS: interpretação, conferir em homologação.** O §10 diz "CTe" sem citar o modelo, a nota altera os leiautes dos
dois e o §8 dela separa "CTe e CTeOS" de "CTe Simplificado". Vale também para o 67: recusar aqui custa separar o complementar por
mês; deixar passar custa a rejeição. Se a homologação aceitar meses diferentes no 67, a regra sai dele. É pendência externa na
matriz.

**CT-e Simplificado e as regras 930 a 933 e 909.** Pela letra não se aplicam: as três primeiras pedem `tpCTe` 0 ou 3, e a 933 e a
909, `tpCTe` 1. O Simplificado é 5 ou 6, sem complementar nem multimodal, e tem as suas, 943, 945 e 950.

**Prazo de 24 meses da 933.** A exceção é de modal ferroviário ou aquaviário na NT 2024.001 e de ferroviário ou multimodal na
2025.001. O motor aceita 24 meses nos três: onde as notas divergem, quem recusa é o autorizador. O CT-e OS fica nos 12 porque o
motor só o emite no modal rodoviário, e não por falta do modal no XSD.

**Mesmo CT-e em dois municípios do MDF-e (668).** A F28 (MOC MDF-e 3.00b, Anexo I, p. 8) veda, no transporte interestadual,
"alguma chave de acesso duplicada no MDFe"; só na operação interna a conta é por município. A NT MDF-e 2024.002, que criou a entrega
parcial do Simplificado, não mexe na F28 (p. 3 a 5; a F36c, 526, é da NF-e dentro da prestação parcial). A recusa fica, também para o
Simplificado. Conferir em homologação: a nota pode ter deixado a regra antiga por esquecimento.

**Rejeições das notas no catálogo.** `data/rejeicoes.json` só tinha os Anexos I. Código fora dele não é veredito, e a resposta
deixava o documento em `situacao_incerta`, com a nova tentativa barrada (409) até reconsultar. O extrator agora lê também as
notas; cada registro diz a nota e a página em `notas`, e o Anexo prevalece no código que já traz. `tests/test_rejeicoes_notas_tecnicas.py`
varre as notas, esta lista e as recusas do motor:

- Rejeições das notas, CT-e e CT-e OS: 380, 617, 739, 758, 841, 909, 927, 928, 929, 930, 931, 932, 933, 934, 935, 936, 937, 943, 945, 950, 990, 991.
- Rejeições das notas, MDF-e: 301, 302, 303, 304, 518, 519, 520, 521, 522, 523, 524, 525, 526, 527, 528, 529, 530, 684.

As regras gerais da recepção (certificado, schema, assinatura) e o consumo indevido vêm da Visão Geral dos MOC (CT-e 4.00, p. 31
a 35 e 80; MDF-e 3.00b, p. 32 a 35 e 69), nos códigos que nem o Anexo nem as notas trazem. A varredura do teste lê também os Anexos I
do CT-e (que traz o CT-e OS) e do MDF-e e a Visão Geral do BP-e, e compara a lista e a contagem.

No transporte, 108, 109, 114 (só CT-e) e 678 (serviço paralisado, SVC desabilitada, consumo indevido) são espera: o documento fica
`situacao_incerta`, e a orientação manda reconsultar antes da nova tentativa. 205 e 224
(documento já denegado ou substituído) rejeitam, mas o número não volta. No transporte, 301 a 303 são rejeição: a exportação e a
regularização da contingência os liam como a denegação da NF-e.

Lacunas do catálogo:

- **Sem fonte versionada:** 110, 301 e 302 do CT-e, a denegação, extinta em 26/06/2023 (NT CT-e 2023.001 v1.03, §1, p. 5). A tabela
  deles é de MOC do CT-e anterior ao 4.00 (série 3.00), que não está em `sources/`. Resposta com um deles fica `situacao_incerta`.
- **Com fonte, fora por escopo:** as regras de consulta e de evento da Visão Geral (CT-e, p. 46 a 75; MDF-e, p. 40 a 64). O evento não usa
  este veredito, e entre elas há as que dizem que o documento já existe (638, 639, 631, 216 e 600), a classificar uma a uma.
- **Código que a nota mudou depois do Anexo I:** 203 (NT CT-e 2024.001 v1.04, p. 4), 915 e 916 (NT 2024.002) guardam a mensagem do Anexo;
  `notas` cita as que os trazem em tabela de regra.

**Chave referenciada inválida.** As regras citam ano maior que o atual, mês fora de 1 a 12, CNPJ/CPF e número zerados, UF e forma
de emissão inválidas. A conferência comum olha tudo isso (da forma de emissão, só o zero) e vale também para o CT-e, o Simplificado
e as NF-e da inclusão de DF-e (K10, 709, MOC MDF-e 3.00b, Visão Geral, p. 58).

**CT-e e NF-e do MDF-e.** Chave inválida (601 e 604), antiga (518 e 519) e repetida (668 e 669): na interestadual a repetição
conta no MDF-e inteiro, e na interna, no município de descarga. Quem mandava chave fora disso recebia a rejeição do
autorizador; agora é 422 antes de numerar.

**`cUF` dos não encerrados na simulação.** Fica 43. O MOC MDF-e 3.00b (§4.4.2, ER07) o define como a "UF que atendeu à
solicitação", e não a consultada; quem atende o MDF-e é a SVRS.

## 2026-12-23 — `_cents` só inteiro em todo modelo, papéis da DC-e, IBS/CBS completo na NFCom e DV do destinatário

**`_cents` e `_ppm` só como inteiro JSON** (NF-e, NFC-e, NFCom, NF3e, NFAg, NFGás, BP-e, TM, TA e DC-e, na v1 e no `/v2`).
`"100.00"` virava 100 centavos. A NF3e tinha uma cópia própria do tipo, com o mesmo defeito, e passou ao comum.

- **Repetição de pedido gravado.** A impressão guardada sempre foi a do valor convertido. Nas rotas de emissão, o texto ainda
  é lido como antes só para achar a chave: com pedido gravado e a mesma impressão, volta o documento gravado; sem pedido
  gravado, 422 com cada campo, antes de número, certificado e rede. Recusar logo na validação levaria quem repete a trocar a
  chave e emitir em dobro. Rota sem chave de idempotência recusa direto.
- **Venda** (`/v2/vendas`): vale para `valor_total_cents` e para o corpo da mercadoria. A já registrada com texto continua a emitir
  o que foi registrado; a nova é recusada. O corpo da venda é guardado cru, e a impressão dele muda entre `"10000"` e `10000`:
  na divergência, os dois corpos são comparados com os valores em inteiro, e a mesma venda devolve a gravada nos dois sentidos.
- **Evento do BP-e** (excesso de bagagem, `IBSCBS`): o texto só vale para repetir o evento já gravado.

**Papéis do tenant na DC-e (ONB-181).** O Anexo III v1.10 (§§1.2 a 1.4) diz que "no primeiro momento, não há nenhuma
exigência de cadastro ou credenciamento"; da transportadora pede a habilitação para emitir CT-e no CCC, que só o autorizador
vê (D13-30, rejeição 266). Não há o que consultar: o papel é declaração do operador (`PUT
/v1/admin/tenants/{id}/papeis-dce`), publicada em `papeis` no item `dce` de `/v2/capacidades` e exigida na emissão.

- **Sem declaração**, `papeis` é nulo e a emissão segue como antes: o manual não exige credenciamento, e recusar pararia
  tenant que já emite. O DZ23 lê nulo como credenciamento pendente. Lista vazia recusa todos.
- O nome publicado é `emissao_propria`, o `emissor.tipo` do pedido; o DZ23 aceita também `proprio`.
- O texto do Ajuste SINIEF 05/2021 não está em `sources/`: as regras vêm só do manual.

**IBS/CBS da NFCom pelo módulo comum (ONB-190).** Entram `gRed`, `gDif`, `gDevTrib` e `gEstornoCred`, com as regras 005 a 053
da NT NFCom 2025.001 RTC v1.14a e as da NT 2026.002 v1.01a, §7. Efeitos:

- o cClassTrib 200043 e o 200044 passam a exigir o `gRed` de 60 % (366, 369, 383); antes o motor aceitava a alíquota cheia,
  que o autorizador rejeitaria;
- 410026 exige `gEstornoCred` (304) e doação; 410003 exige `indDoacao` (1057); CST que veda o `gIBSCBS` recusa o grupo (314);
- nenhum cClassTrib da NFCom tem CST com diferimento: hoje o `gDif` é sempre recusado (368, 382, 385), pela tabela;
- regra 006 (315): CST que exige o `gIBSCBS` sem ele é recusado com CRT 3; o pedido da NFCom traz o CRT;
- alíquota efetiva (390, 392, 394): a norma diz "deve ser o resultado de", sem tolerância. A conta que cabe nas quatro casas tem de
  ser exata; a que não cabe é aceita arredondada para cima ou para baixo. Vale também para NFAg e NFGás, que têm a mesma regra;
- `IBSCBSTot` informado com item que só classifica (410, 820) vai ao XML, mesmo zerado; sem nenhum item com `IBSCBS` é recusado
  (348). **Pendência:** a regra 002 do §8 (349) exige o total quando há "ocorrência de IBS/CBS nos itens", e a NT não diz se o item
  que só classifica conta. Sem o total, o motor aceita como antes; confirmar em homologação;
- `gTribCompraGov` e `gALCZFMCBS` são recusados (399, 1021), porque o pedido não tem `gCompraGov` nem `ISUFEmit`.

**DV do CNPJ do destinatário** na NFCom (G22), NFAg (G22) e NFGás (G21), rejeição 422, com letras ou não. O CPF do destinatário
tem regra igual (423) e ainda não é conferido nesses três.

## 2026-12-19 — NFS-e municipal no contrato v2 e capacidades por município

**Por onde a NFS-e sai** (`app/nfse/atendimento.py`). A resposta de `GET /v2/capacidades?municipio=` usa primeiro a decisão da
emissão, quando a configuração fiscal a torna certa, e depois a planilha de adesão versionada. Município sem par na planilha,
ou data anterior ao início de vigência que ela traz, sai `indefinida` com a pendência.

- **`MUNICIPIO_NAO_ADERENTE`** sai na emissão de `/v2/nfse-nacional` com o parâmetro confirmado como não aderente e também, fora de
  produção, quando o parâmetro não foi confirmado e a planilha diz que o município não usa o Emissor Nacional: a SEFIN
  recusaria com E0312. A `/v1/emissoes` não mudou.
- **`MUNICIPIO_SEM_DRIVER`** e **`CREDENCIAL_MUNICIPAL_AUSENTE`** são os nomes do contrato v2 para
  `NFSE_MUNICIPIO_SEM_REGISTRO`, `NFSE_PROVEDOR_MUNICIPAL_SEM_DRIVER` e `NFSE_CREDENCIAL_MUNICIPAL_AUSENTE`, que a v1 mantém.
- **O preflight exigia registro `homologado` também em homologação**, e a emissão não: passou a usar a regra da emissão.
- **Vigência do leiaute por data**: só a DPS nacional tem data na fonte versionada. Nos outros modelos, fora de hoje, a vigência sai
  `desconhecida`. Nenhuma data foi presumida.

**Corpo da NFS-e municipal.** É o da nacional (`app/contrato_v2/nfse.py`), traduzido em `app/contrato_v2/nfse_municipal.py`. Campo
fora de `COMPORTA` é recusado. Leituras que pediram escolha, sempre pela que não põe valor errado no RPS:

- **Item da lista**: os 4 primeiros dígitos do `cTribNac` (`TSCodTribNac`: item, subitem e desdobro). O desdobro não existe no RPS.
- **`cTribMun`** aceita até 20 caracteres (`tsCodigoTributacao`); os 3 dígitos são regra da DPS.
- **PIS e COFINS recusados**: `vPis` e `vCofins` da DPS são o débito de apuração própria, e `ValorPis` e `ValorCofins` do RPS, a
  retenção (manual 2.04, B-18 e B-19). `vRetCP`, `vRetIRRF` e `vRetCSLL` são retenções nos dois.
- **`ValTotTributos`** é a soma de `vTotTrib`. Percentual aproximado é recusado: convertê-lo em valor seria calcular.
- **Isenção** não tem código na DPS (é benefício municipal, `BM`): recusada. **`vAjusteBC`** também: a dedução do RPS tem outra regra.
- **Regime especial** 4 (notário) e 5 (autônomo) da DPS não têm par no `tsRegimeEspecialTributacao`: recusados.
- **`IncentivoFiscal`** é obrigatório no RPS e não existe no corpo: vem da configuração fiscal, e sem ela a emissão é recusada.
- **Nome e endereço do prestador** não existem no RPS: recusados, e não ignorados como na DPS.

**PDF da NFS-e municipal**: o manual 2.04 não define a representação. `409 REPRESENTACAO_BLOQUEADA`, com a pendência
`MODELO_DE_IMPRESSAO_MUNICIPAL`.

**Cancelamento incerto** é decidido pela nota: cancelada, `registrado`; ativa, e com o envio já terminado, `nao_registrado`; sem
nota na resposta, nada se conclui.

**Item de lote sem desfecho** é perguntado pelo lote. O RPS que o município ainda não converteu responde "não existe", e fechar
o documento por isso permitiria uma segunda nota. Lote que ficou sem protocolo e que o município não mostra continua
`situacao_incerta`: nenhuma consulta do 2.04 prova que ele não chegou.

**Número que não virou NFS-e** aparece em `lacunas` da série e fica sem uso: nem a DPS nem o RPS têm inutilização.

## 2026-12-23 — NFS-e municipal: o que a tabela oficial de erros recusa é recusado antes do número

Revisão independente do lote (parecer de 23/12). Fonte: manual ABRASF 2.04 e a tabela oficial de erros e alertas, em
`sources/oficiais/insumos-2026-12-03/nfse-municipal-abrasf/`. O XSD deixa passar, a prefeitura recusa e o número do RPS fica sem
uso; a recusa local não gasta número.

- **Município de incidência (E311).** Obrigatório com exigibilidade 1, 6 ou 7. No contrato v2, `tribMun.cLocIncid`, a tag da
  NFS-e nacional para o mesmo dado (o corpo da DPS não a tem, porque lá a SEFIN calcula). Na v1, `extra.municipio_incidencia`.
  Não é presumido pelo local da prestação: depende do serviço (LC 116/2003, art. 3º). O pedido gravado antes da regra repete
  sem ser recusado: a repetição devolve o gravado, sem montar o RPS de novo.
- **Optante do Simples (E166 e E250).** Declara o regime 5 (MEI) ou 6 (ME/EPP); com regime especial na DPS, é recusado.
- **`xInfComp`** vai para `InformacoesComplementares`, que o manual define como JSON (p. 33 e B-72): texto que não é JSON é
  recusado. O conteúdo do JSON é regra de cada município e não é conferido.
- **Cancelamento 3 e 5** são de uso exclusivo da prefeitura (manual, p. 33): saíram de `MOTIVOS_CANCELAMENTO_MUNICIPAL`, na v1 e
  no v2.
- **Conferências locais**: emissão no futuro (E16), competência depois da emissão (E2), descontos acima do serviço (E176),
  retenção do ISSQN sem exigibilidade 1 (E329), tomador pessoa física retendo ISSQN (E177) ou tributo federal.
- **Preflight e emissão** usam a mesma lista de declarações da configuração (`declaracoes_faltando`).
- **Série com contador do tenant** (CT-e, CT-e OS, MDF-e, NF-e e NFC-e) recusa `cnpj` e `ambiente`: o recorte escondia números
  usados e mostrava lacuna falsa. Ao juntar com a numeração por CNPJ e ambiente (migration 0076), o recorte volta a valer nesses
  modelos, e `recusar_recorte` sai.
- **`CREDENCIAL_MUNICIPAL_AUSENTE` está reservado**: com `CREDENCIAL_SUPORTADA = False`, o município que exige credencial cai
  antes em `NFSE_CREDENCIAL_MUNICIPAL_SEM_MECANISMO`. Ao ligar o mecanismo, `atendimento` precisa conferir a credencial do tenant.
- **Pendência `CHAVE_NFSE_SEM_AMBIENTE`** (anterior ao lote): a chave interna `NFSE-<IBGE>-<número>` não tem o ambiente. Nota 1
  de homologação e nota 1 de produção no mesmo município e tenant colidiriam depois de autorizadas. O v2 não transmite produção;
  resolver antes de habilitá-la.


## 2026-12-24 — Junção do trem 2: NFS-e nacional e municipal no mesmo fluxo, e a rota decidida num ponto só

- **Um fluxo, duas vias.** `app/api/v2/nfse.py` fica com a `Via` da municipal (`aceitar`, `registrar`, `enviar`, `concluir`,
  `reconsultar`) e com o que a nacional já tinha: os dois corpos (`PedidoNfseV2In` e o obsoleto), a substituição
  (`POST /v2/nfse-nacional/documentos/{referencia}/substituicao`), `apurado_pela_autoridade` e o `leiaute` lido do XML. O
  vínculo da substituição traz, nas duas, as referências do v2 do mesmo modelo; a nacional (`VinculoNfseV2Out`) traz
  também as chaves, e a municipal tem modelo próprio sem elas (`VinculoNfseMunicipalV2Out`): a NFS-e ABRASF não tem chave.
- **A rota da NFS-e é decidida num ponto só: `servico.decidir_rota_da_emissao`** (revisão da junção, 2026-12-24, que
  reprovou: o pedido do `/v2/nfse-municipal` podia sair como NFS-e nacional, porque a conferência usava o regime do pedido
  e `servico.emitir` lia o conteúdo só na chave da nacional e decidia pelo cadastro). Emissão unitária (v1 e `/v2`), lote,
  substituição (nacional e municipal) e as conferências do `/v2` (`conferir_municipio`, `_conferir_rota`) chamam a mesma
  função, antes de reservar número, gravar ou transmitir. Regras:
  - o regime é o que o pedido do v2 declara (`emitente.regTrib.opSimpNac`, na chave da nacional ou da municipal:
    `regime_declarado`); sem declaração (v1), o do cadastro na data, e data que o cadastro não cobre é recusada;
  - se o cadastro conhece o regime da data e o pedido declara **outro**, é 422 com `emitente.regTrib.opSimpNac` e o
    regime do cadastro, leve ele à mesma rota ou não (E0160, como a nacional em `pedido_v2.conferir`). Na primeira
    correção a regra era só a da rota, e a segunda revisão (2026-12-25) mostrou o custo: na municipal, até 10/2026,
    pedido 1 com cadastro ME/EPP saía autorizado com `OptanteSimplesNacional` = 2, que muda o ISS. Cadastro que não sabe
    o regime da data mantém a regra: vale o do pedido no `/v2`; a v1, sem declaração, recusa;
  - o pedido de um modelo nunca sai pela rota do outro (`pedida`): o da municipal só pela municipal, o da nacional nunca
    pela municipal. Em `servico.emitir` há ainda uma segunda trava, independente da decisão: pedido municipal sem emissor
    municipal é recusado antes da DPS. É o equivalente da guarda antiga ("o RPS só sai com o regime atual"), que não volta:
    o RPS agora declara o regime da decisão, e não o de hoje.
- **Regime na competência no RPS ABRASF.** `rps_da_fatura`, o lote e a substituição municipal declaram
  `OptanteSimplesNacional` pelo regime da decisão acima. O apoio comum dos testes municipais não declara mais
  `regime_inicio`: cada teste que precisa declara, e `tests/test_nfse_municipal_regime.py` cobre o cadastro sem ele.
- **`exigir_rota` recebe o regime.** As conferências usam o da decisão; o preflight (competência corrente) e o
  `atendimento` de `/v2/capacidades` usam o regime conhecido na data ou, sem ele, o atual: são informação, não emissão.
- **`/v2/capacidades`** soma os dois lotes: filtros `uf`, `municipio`, `ambiente` e `data` (só AAAA-MM-DD), `leiaute` com a
  situação no ambiente e na data, `leiaute_na_data`, contingência, série e status por modelo, `servicos_registrados`,
  `atende_o_municipio`, eventos com a vigência e eventos do recebido.
  - **Uma fonte só para a vigência.** `leiaute.vigencia` lê a mesma tabela de `leiaute_na_data`
    (`app/contrato_v2/vigencia.py`): `vigente` com a fonte em `base` (ou, sem data publicada, a pendência), e
    `desconhecida` só quando a tabela não tem pacote para a data. Antes a municipal dizia "desconhecida" fora de hoje
    enquanto a tabela provava o início. Os campos do contrato ficaram os mesmos.
  - **`servicos.status_servico`** só para quem tem a rota de status (`status_servico.CONSULTAS` ou o router próprio do
    motor), e um teste compara o anunciado com a rota em todos os modelos. A expressão do lote municipal
    (`motor_v2 and codigo`) dava o mesmo valor (a NFS-e não tem `codigo`, e já saía `false`): o achado do Codex não
    procedia; a troca só torna a regra explícita.
- **O RPS do `/v2` usa o regime da decisão.** `emissao_municipal._rps_do_pedido` e `nfse_municipal.rps` recebem o regime
  de `decidir_rota_da_emissao`: não releem o `opSimpNac` nem decidem a rota de novo.
- **Evento de parceiro não traz chave do contrato v2.** O corpo do parceiro entra no `payload` da fatura, onde o v2 guarda
  o pedido (`dps` e `conteudo_v2`, `servico.CHAVES_DO_CONTRATO_V2`): evento com uma delas é 422 antes de criar a fatura
  (antes, `conteudo_v2` virava 500 na emissão).
- **A recusa do lote `/v2` diz o documento.** A conferência do município prefixa a posição e a referência, e põe as duas
  em `detalhes`.
- **Substituição municipal depois da adesão do município** é recusada (422, rota nacional), na v1 também; o cadastro não
  tem a data da adesão (`docs/NFSE-MUNICIPAL-ABRASF.md`).
- **Baixos da revisão, todos corrigidos.** A prova municipal com XML gravado ilegível fica sem prova (`situacao_incerta`), e
  não 500, como a nacional. `docs/integrations/dz23.md` aponta `/v2/nfse-municipal/documentos` para quem recebe
  `MUNICIPIO_NAO_ADERENTE`. A trilha da substituição (`substituir`) e a tradução de `ErroRotaMunicipal` no envio ganharam
  teste. As contagens de travas dos testes de rede livre olham só o banco do teste (`TRAVAS_ADVISORY_DO_BANCO`; a espera
  por linha, pela conexão que espera): outra suíte no mesmo servidor PostgreSQL não derruba o teste.
- **Cadeia de migrations** linear a partir da cabeça do trem: 0082 → 0079 (regime com vigência) → 0084 (papéis da DC-e).

## 2026-12-24 — Adiamento da incidência da CBS, do IBS e do IS para 1º/03/2027

**O fato.** Comunicado conjunto da Receita Federal e do Comitê Gestor do IBS de 23/12/2026, em cumprimento a acordo judicial
homologado no STF com eficácia imediata e sujeito a referendo do Plenário. Fontes em
`sources/oficiais/adiamento-rtc-2026-12-24/`: o comunicado, o Ato Conjunto RFB/CGIBS 27/2026 e o cronograma da Receita.

- Item 1: a CBS, o IBS e o IS incidem e são cobrados a partir de 1º/03/2027.
- Item 2: até 28/02/2027 seguem PIS/Cofins, IPI e IOF-Seguros, no "mesmo regime jurídico".
- Item 3.2: o destaque de CBS e IBS "continuará como teste até 28/02/2027, sem incidência ou recolhimento".
- Perguntas e respostas, "Atenção!": a partir de 01/01/2027 os documentos destacam a CBS a 10,4% e o IBS a 0,1%,
  "aplicando-se eventuais redutores". O Simples sem a opção pelo regime regular não é obrigado a destacar até 28/02/2027.
- Item 5: os atos normativos e técnicos já publicados serão ajustados "nos próximos dias". Ainda não foram.

**Decisão.** Nada do regime novo sai. A data fica em um lugar só, `INICIO_DA_INCIDENCIA` em `app/tributario/incidencia.py`, e o
regime é escolhido pelo fato gerador ou pela competência. Se a data mudar de novo, troca-se a constante e a fonte:
`tests/test_adiamento_incidencia.py` prova que todos os pontos acompanham e reprova a data que não estiver no comunicado.

### A. Determinado pela fonte: mudou

| Ponto | Até 28/02/2027 (ou 02/2027) | De 01/03/2027 (ou 03/2027) em diante | Sustenta |
|---|---|---|---|
| CBS e IBS por item, `app/tributario/regimes.py` (`_ibs_cbs`) | em 01 e 02/2027, destaque de teste com 10,4% e 0,05% + 0,05%, dito na memória | mesmas alíquotas, sem a marca de teste | itens 1 e 3.2; "Atenção!" |
| Optante do Simples e MEI por item, `regimes.py` (`_fora_do_regular`) | `nao_aplicavel` sem a opção; com ela, destaque de teste | no DAS (`IBS_CBS_SN_NO_DAS`), valor fixo do MEI ou regime regular | "Exceção"; Ato 27, art. 1º, § 1º |
| Imposto Seletivo, `regimes.py` (`_is`) | `nao_aplicavel`, sem travar a base da CBS e do IBS | pendente, como antes | item 1; pergunta sobre o IS |
| Tabela e partilha do DAS, `app/tributario/simples_previa.py` (`exigir_vigencia`, `tabela_vigente`) | Anexos da LC 123 com PIS e Cofins | Anexos da Resolução CGSN 196/2026 com CBS e IBS | itens 1 e 2 |
| Prévia do DAS, `simples_previa.py` (`_excesso`, `calcular_previa`) | monofásica tira PIS e Cofins; excesso em trecho à parte | monofásica tira CBS e IBS; excesso junto | item 2 |
| Janela da RBT12, `app/tributario/simples_regras.py` (`janela_da_receita`) | 12 meses anteriores ao mês | 12 meses que antecedem o mês anterior | item 2 (ver a decisão 1) |
| Apuração do DAS, `app/tributario/simples_apuracao.py` (`_abrir_mes`, `apurar_avulsa`) | indústria no Anexo II; campos da reforma recusados | indústria no Anexo I; campos aceitos | item 2 |
| Conferência do PGDAS-D, `app/integra_contador/conferencia_simples.py` (`_valores`) | confere PIS e Cofins | CBS e IBS sem código no PGDAS-D: recusa, como antes | item 2 |
| Padrão de 2027, `app/tax/rtc.py` (`TABELA_ALIQUOTAS`, `padrao`) | simulação com 10,4% e 0,1% e aviso de teste | mesma alíquota; na apuração do tenant, a informada prevalece | "Atenção!" |
| Apuração do tenant, `app/assessment/service.py` (`consolidar`) | em 01 e 02/2027, `total_tributos` 0.00 e aviso, no POST, na lista e no detalhe; o ISS segue | CBS e IBS somados | item 3.2 |

### B. Depende do ajuste dos atos técnicos anunciado no item 5: não mudou

Todos seguem o texto publicado. A matriz tem uma célula por grupo, no domínio "Adiamento da CBS, do IBS e do IS (01 e 02/2027)".

| Ponto | Onde | O que falta saber |
|---|---|---|
| `vTotDFe` soma IBS e CBS desde 01/01/2027 | `app/bpe/pedido.py:633`, `app/bpe/pedido_ta.py:366`, `app/bpe/evento.py:230`, `app/cte/ibscbs.py:592` (CT-e e CT-e OS), `app/ctesimp/gerador.py:453`, `app/nf3e/gerador.py:498`, `app/nfag/pedido.py:854`, `app/nfcom/pedido.py:954`, `app/nfgas/pedido.py:1143` | se o autorizador soma em janeiro e fevereiro, com o tributo só em teste (rejeição 365). Enquanto isso a resposta avisa: `app/tributario/aviso_total_dfe.py` |
| Alíquota da CBS de 2027 no documento | `app/rtc/regras.py:241` | o número que o autorizador confere; por isso o motor não recusa outro, nem os 0,9% de 2026, e não avisa |
| CBS zero obrigatória na ZFM/ALC e exceções por ano | `app/rtc/regras.py:337`, `app/rtc/nfe.py:263`, `app/cte/ibscbs.py:470` | se a regra de 2027 vale já em janeiro |
| Homologação de 2026 aceita as alíquotas de 2027; compra governamental em 2027 e 2028 | `app/rtc/regras.py:248` e `:253` | idem |
| Etapas 2 e 3 da NT 2025.002 e data mínima da perda (UB118a-30) | `app/contrato_v2/regras_rtc.py:57`, `:58` e `:66` | cronograma e data novos |
| Eventos 211122 e 211134, e a venda "anterior a janeiro/2027" | `app/nfe/eventos_rtc.py:95`, `:96` e `:72`; `app/rtc/nfe.py:210` | datas de habilitação e o corte da devolução |
| cClassTrib com vigência desde 01/01/2027 | `app/tax/data/classificacoes_ibscbs.json` (29 linhas), `app/rtc/tabelas.py:125` | tabela republicada |
| Impressos com IBS e CBS por fora | `app/danfe/bpe.py:173`, `app/danfe/nf3e.py:200`, `app/danfe/nfcom.py:130`, `app/danfe/nfag.py:238` e `app/danfe/nfgas.py:288` ("VALOR TOTAL DA FATURA"), `app/danfe/cte.py:497`, `app/danfe/cteos.py:261`, `app/danfe/ctesimp.py:291` | nada próprio: imprimem o que está no XML (decisão 5) |
| Regime de caixa e datas das Resoluções CGSN 190 e 196/2026 | `app/tributario/simples_apuracao.py:85` (`FIM_DO_CAIXA`) | ato do CGSN |

### C. Não afetado

| Ponto | Motivo |
|---|---|
| PIS, Cofins e IPI por item, `regimes.py` (`_pis_cofins`, `_ipi`) | calculados quando pedidos, sem corte de data: já atendem ao item 2 |
| Alíquotas fixadas na lei, `app/tributario/reforma.py` | a lei não mudou: o IBS é por ano e a CBS de 2027 continua sem número nela |
| Sublimite do Simples, `simples_regras.py` (`sublimite_da_uf`) | é do ano-calendário: em 2027, R$ 3,6 milhões nos dois regimes |
| NF-e do Simples sem o grupo IBS/CBS, `app/rtc/nfe.py:387` | o motor só o exige do CRT 3: a dispensa já é respeitada |
| ICMS monofásico da NFGás em 01/03/2027, `app/nfgas/pedido.py:1042` | cronograma próprio da NT 2026.004; a data igual é coincidência |
| Exceção do MEI na DC-e, `app/dce/pedido.py:63` | cronograma da NT 2024.001, sem relação com a incidência |
| Vinculação de pagamento e split payment, `app/dfe_servicos/vinculacao.py`, `app/nf3e/evento.py`, `app/bpe/evento.py:56` | os eventos têm cronograma próprio; o comunicado não o altera |
| DCTFWeb, MIT e demais serviços do Integra Contador | repassam a competência; o item 2 mantém as escriturações atuais |
| NFS-e: grupo `IBSCBS` da DPS | leva só a classificação; os valores vêm da SEFIN |

### Decisões de leitura

1. **O DAS de 01 e 02/2027 sai inteiro pelas regras de 2026.** O comunicado não fala do Simples ao tratar do cálculo, mas diz que o
   PIS/Cofins e o IPI ficam no mesmo regime jurídico. No DAS eles saem da mesma alíquota efetiva dos outros tributos: não dá
   para usar uma janela de receita para eles e outra para o resto. As Resoluções CGSN 190 e 196/2026 ainda dizem 01/01/2027,
   então a resposta leva um aviso para conferir com o PGDAS-D.
2. **O regime de caixa não volta em 01 e 02/2027.** O art. 144-C da Resolução CGSN 140/2018 já manda integrar em 12/2026 o que
   falta receber. Reabrir o caixa sem ato novo mudaria a base duas vezes.
3. **10,4% é a alíquota a destacar, já final.** O comunicado a chama de "alíquota real", então o motor não tira de novo o 0,1 ponto
   do art. 347. Vale para 2027; o comunicado não cita o ato de origem nem fala de 2028. A alíquota informada no cálculo por
   item e na simulação continua prevalecendo.
4. **O número do comunicado é o padrão de 2027, não tabela oficial.** O que o tenant gravou ou gravar em
   `PUT /v1/me/aliquotas-ibscbs/2027` prevalece: o comunicado manda aplicar "eventuais redutores", e a apuração não tem onde
   informá-los. A primeira versão deste lote recusava com 409 e descartava o gravado; a revisão mostrou que uma redução de
   60% saía de 39,90 para 99,75. A precedência da tabela da calculadora (2026) não mudou.
5. **O aviso do total fica na resposta, não no impresso.** O DANFE de cada modelo reproduz o XML autorizado no leiaute do
   Anexo II, e texto que não está no XML poria no documento oficial algo que o autorizador não viu. Quem quiser a observação
   impressa a envia em `infCpl` (ou no campo de observação do modelo), que o impresso já mostra.
6. **O ato que fixa a alíquota de referência da CBS de 2027 é pendência nomeada**: célula própria na matriz e aviso em toda
   resposta que usa os 10,4%. Sai quando a resolução do Senado estiver versionada.

### Contrato

- `POST /v1/tributario/regime/calcular`: CBS de 2027 calculada sem alíquota informada; `versao_regra` `regimes-2026.12-v5`;
  campo novo `avisos`, com a origem dos 10,4%.
- `POST /v1/tributario/simples/previa` e `/apuracao`: `vigencia_fim_exclusivo` das regras de 2026 passa a `2027-03-01`, e a
  `vigencia_inicio` das novas também; `avisos` em 01 e 02/2027, com as duas regras que não voltam a 2026 (caixa e sublimite).
- `POST /v1/tax/simular` e `GET /v1/tax/aliquotas`: 2027 tem o padrão do comunicado; o ano sem referência passa a ser 2028.
- `/v1/apuracoes` (POST, lista e detalhe): campo novo `avisos`. 01 e 02/2027 fecham com `total_tributos` 0.00, sem pendência
  de alíquota, e o aviso diz que PIS/Cofins, IPI e IOF-Seguros seguem devidos fora desse total.
- `fonte_aliquota_ibscbs.origem` ganha o valor `padrao_do_comunicado`: 2027 sem alíquota gravada. `PUT
  /v1/me/aliquotas-ibscbs/2027` continua aceitando, como antes.
- Emissão e consulta de BP-e, CT-e, CT-e OS, CT-e Simplificado, NF3e, NFCom, NFAg e NFGás, na v1 e no v2: campo novo `avisos`
  (`codigo`, `mensagem`, `fonte`). `TOTAL_COM_CBS_IBS_DE_TESTE` sai no documento emitido de 01/01 a 28/02/2027 (data de
  Brasília) em que o `vTotDFe` soma IBS ou CBS maior que zero, e no evento de excesso de bagagem do BP-e na v1. No v2 esse
  evento não tem o que avisar: `dados` só leva texto simples, o grupo `IBSCBS` não cabe nele e o total é o da bagagem. As rotas da v1 que devolvem só o XML trazem o código no
  cabeçalho `X-Aviso`. `GET /v1/transportes/consulta` não traz o aviso: responde o veredito do autorizador, não o documento.
- Os outros modelos do v2 trazem `avisos` vazio.

### Fora do escopo

Temas do comunicado sem código correspondente no motor: crédito de PIS/Cofins de 01 e 02/2027 usado na CBS de março em
diante, Programa Nacional de Conformidade Tributária (Ato Conjunto 5/2026, com prorrogação anunciada), cashback, CNPJ técnico,
PIS/Cofins na importação e os ambientes Beta e Piloto da apuração assistida.

### Limites registrados

- `/v1/tax/simular` recebe só o ano: em 2027 o aviso de destaque de teste é condicional ("se o fato gerador for anterior a").
- Os textos do OpenAPI trazem a data por extenso. `test_o_contrato_publicado_cita_a_data_do_motor` reprova se eles e a
  constante divergirem.

### Cronograma de obrigatoriedade

Atos Conjuntos RFB/CGIBS 4, 7 e 27/2026, todos versionados, pelo cronograma da Receita atualizado em 24/12/2026 às 11h12. É dado para o
integrador: o motor não bloqueia nem força emissão por ele. O item 3.1 do comunicado mantém todas as datas.

| Início | Documentos e operações |
|---|---|
| 03/08/2026 | BP-e (exceto aéreo, urbano, semiurbano e metropolitano), CT-e, CT-e OS, DC-e, GTV-e, MDF-e, NF3e, NF-e, NFC-e, NFS-e Via |
| 01/10/2026 | NFS-e (serviços em geral), NFCom, DIR, DeRE 1ª fase |
| 01/12/2026 | NF-e de não contribuinte do ICMS |
| 15/12/2026 | DeRE, primeira entrega dos eventos periódicos mensais |
| 01/01/2027 | NFS-e (demais fornecimentos), NFGás, NFAg, DeRE (eventos transacionais), Duimp, NF-e de importação, NF-e de combustíveis (monofásica) |
| 15/02/2027 | DeRE, primeira entrega dos eventos D-1121 e D-2102 |
| 01/03/2027 | NFS-e de locações, bens imateriais, condomínios, subitens 16.01, 1.03, 1.05 e 1.09 e plataformas digitais; BP-e semiurbano, metropolitano e aéreo; NF-e ABI; Simples Nacional sem a opção pelo regime regular |

## 2026-12-25 — Recusa da repetição não encerra a tentativa sem resposta (revisão do trem 1)

- **Regra.** Um evento sem resposta (queda ou SOAP Fault) pode estar registrado. Quando o mesmo evento é enviado de novo e o autorizador
  o recusa (108, por exemplo), a recusa fala só do segundo envio. A linha segue pendente (`cstat` nulo), com o XML do primeiro. Gravar a
  recusa encerrava a dúvida: o 631 seguinte era lido como evento de outra origem, e o próximo pedido saía na sequência seguinte, em
  dobro. Vale para os eventos do CT-e, do CT-e OS e da GTV-e, para os do tomador, os do MDF-e, a confirmação do contratante e o
  cancelamento da DC-e.
- **631 da própria tentativa.** Onde repetir o último evento registrado devolve o gravado (carta de correção e eventos da prestação do
  CT-e, alteração do pagamento e confirmação do contratante no MDF-e), o 631 aceito passa a contar como registrado: o pedido idêntico
  seguinte não sai na sequência 2. O 631 de outra origem fica gravado sem XML, e o pedido seguinte sai na próxima sequência. A inclusão
  de condutor e de DF-e segue como era: repetir é incluir de novo.
- **O que não mudou.** O cancelamento do CT-e e os eventos únicos do MDF-e aceitam 631 sempre. Cancelar e encerrar só têm efeito com o
  evento aceito. Recusa sem tentativa anterior pendente continua final.
- **Resposta.** `200` com o `cstat` e o `motivo` da recusa e `desfecho_pendente: true` (campo novo, na v1). No `/v2`, o pedido fica
  `situacao_incerta`, com a recusa em `rejeicao`, sem o aviso `evento.rejeitado`; o documento segue `cancelamento_pendente` até a
  reconsulta.
- **Nada saiu.** Circuito aberto e A1 que não abre a conexão devolvem à linha recusada o desfecho que ela tinha. Sem isso ela ficaria
  pendente por um envio que não houve. No desacordo do `/v2`, o pedido também volta ao que era, ou some se nasceu ali.
- **DC-e.** O 573 sem prova também é dúvida: uma recusa depois dele não a encerra. Só a consulta decide.
- **A consulta que prova a ausência encerra a dúvida.** Com `nao_registrado`, a intenção sem `cStat`, sem prova e sem reserva vigente é
  apagada também no CT-e, no CT-e OS, no MDF-e e na DC-e (`documentos.descartar_intencao_ausente`, a mesma função de NFCom, NFAg,
  NFGás e BP-e). A recusa seguinte do mesmo pedido volta a ser final: `rejeitado`, com o aviso, e o documento `autorizado`. Se outro
  pedido em dúvida, com menos de 10 minutos, aponta para a mesma linha, ou se há reserva vigente, nada se decide: a linha e o pedido
  seguem como estão. Os outros pedidos antigos em dúvida da mesma linha ficam `nao_registrado` junto. Na DC-e isso vale para o 573 sem
  prova: o cancelamento é único, e a consulta diz que ela segue autorizada. A resposta de `nao_registrado` deixa de trazer `sequencia`.
- **O que é prova da ausência.** A consulta que não lista o evento só o prova ausente se nenhum envio dele, por rota nenhuma (`/v1`,
  `/v2` ou worker), começou nos 10 minutos antes de ela sair, ou depois. O pedido do `/v2` não basta: o envio da `/v1` que cai solta a
  reserva e não deixa pedido, e a consulta apagava a linha dele. O instante fica na linha do evento (`ultimo_envio_em`, em `nfe_eventos`
  e `eventos_recebido`), pelo relógio do banco, gravado por `retorno_de_evento.reservar`, por onde todo envio passa, no commit que
  antecede a rede. Quem apaga, marca ou fecha o relê sob a trava, depois da resposta, contra o limite tirado antes da pergunta
  (`limite_da_ausencia` e `enviado_desde`). Vale para a reconsulta de todos os modelos, inclusive NF-e, NFC-e e NF3e, para o
  cancelamento decidido pela consulta do documento (NFCom, NFAg, NFGás e BP-e) e, pela série de passos da nota, para a NFS-e.
- **Linha de versão anterior.** Na 0082, a linha sem prova recebe o instante da migration: não se sabe quando foi o último envio, só que
  não foi depois dela, e a espera de 10 minutos recomeça. Nula (processo da versão anterior ainda no ar durante a troca), vale a data
  de criação, além da data dos pedidos ligados. **Ressalva:** a repetição feita por esse processo antigo, numa linha que já recebeu o
  instante, não o atualiza; por isso ele deve sair do ar antes de a migration completar 10 minutos.
- **Cancelamento decidido pela consulta do documento.** O pedido só fica `nao_registrado` quando a intenção também pode sair. Antes ele
  fechava mesmo com a intenção mantida para outro pedido recente. `dfe_servicos/v2.py` ainda não informa quando a pergunta saiu:
  `decidir_cancelamentos` conta então 3 minutos a mais, seis vezes o que a consulta pode durar.
- **Trilha por recurso.** A consulta do 631 lê a trilha por empresa e chave, sob a trava do evento. A 0082 cria o índice
  `(tenant_id, recurso_id)`: os que havia são por empresa ou por data.
- **Desacordo do `/v2/recebidos`.** A linha não é apagada, porque os pedidos e a lista de eventos dependem dela: fica marcada
  (`motivo` = `retorno_de_evento.AUSENTE`), e a tentativa seguinte a trata como linha recusada. Outra queda reabre a dúvida.
- **Reserva vencida.** Se a reserva venceu e outra tentativa do mesmo evento a tomou, a resposta da primeira é relida sob a trava: a
  recusa dela não encerra a dúvida da outra, nem solta a reserva dela, e o 631 que ela recebe é o do nosso evento (`Duvida`).
- **631 de outra origem gravado antes desta decisão.** Essas linhas guardaram o XML do pedido recusado, e a tabela não as separa do
  631 aceito. Quem separa é a trilha de auditoria, que grava `aceito` na mesma transação: com `aceito: false`, a linha ocupa a
  sequência e não vale como registro (`sem_os_de_outra_origem`). Nenhuma migration altera as linhas. **Ressalva:** se a linha da trilha
  teve os dados eliminados a pedido do titular, ou foi gravada fora do registro comum, não há o que consultar e o 631 com XML segue
  lido como nosso.
- **Pedido incerto numa linha sem XML.** Acontece se o processo cai entre gravar o 631 de outra origem e desfazer o pedido. A reconsulta
  responde `nao_registrado`, sem procurar prova: o autorizador recusou o conteúdo deste pedido.
- **Recusa da manifestação na v1.** `POST /v1/nfe/{chave}/manifestar` passa a responder o mesmo erro do `/v2`: `MANIFESTACAO_RECUSADA`
  (422), com `cstat`, `motivo` e `orientacao`. Antes era `PEDIDO_INVALIDO`, com o código só no texto; o status HTTP não mudou.

## 2026-12-26 — Junção do trem 1 no trem 2

- **Rota municipal pedida no `/v2/nfse-nacional`.** `422 MUNICIPIO_NAO_ADERENTE`, que aponta para `POST
  /v2/nfse-municipal/documentos` (trem 2), não mais para a v1, igual ao preflight do mesmo modelo. O `MUNICIPIO_SEM_DRIVER`
  do trem 1 (ONB-080) passa a sair do modelo municipal e do preflight dele, onde a falta de driver é decidida; no
  nacional ele mandaria o cliente a um lugar diferente do que o preflight manda.
- **Filial no pedido com conteúdo fiscal.** A configuração é a do `emitente.CNPJ` (ONB-071), ou a que não diz o prestador; o
  corpo obsoleto segue com `prestador_cnpj`.
- **Prova da NFS-e nacional** exige a inscrição do prestador da DPS na chave (trem 1). DPS gravada ilegível não tem
  prestador lido, e não há prova, como o XML ilegível da nota. A prova municipal (ABRASF) não tem chave e segue como era.
- **Eventos da NFS-e, nas duas rotas** (cancelamento, manifestação, cancelamento municipal e cancelamento por substituição):
  só a consulta feita depois de todo envio do evento prova a ausência (`limite_da_ausencia` e `_enviado_desde`). No
  municipal, a nota ativa na consulta continua sendo condição. Documento com cancelamento sem desfecho fica
  `cancelamento_pendente`, e a reconsulta do documento reconsulta o evento, também na rota municipal.
- **Aviso único da autorização** (ONB-060/126): `acompanhar_fatura` reconhece a fatura das duas vias do v2.
- **Série.** Com a numeração por emitente e ambiente em todo modelo (trem 1), `cnpj` e `ambiente` escolhem a sequência
  também no transporte e na NF-e; a recusa do recorte, que valia para o contador do tenant, saiu.

## 2026-12-26 — Apuração da NFS-e municipal do `/v2` e filial no municipal (revisão trem2m)

- **ISS da NFS-e municipal do `/v2`** (fatura com `conteudo_v2`): é o `ValorIss` que o município informou na nota
  autorizada (`InfNfse/ValoresNfse`), nunca a `aliquota_iss` do cadastro. Sem `ValorIss` (o XSD o deixa opcional), a
  `ExigibilidadeISS` da declaração dentro da nota decide: não incidência (2), isenção (3), exportação (4) e imunidade
  (5) são ISS zero, porque o manual de orientação ABRASF 2.04 (p. 9) diz que o ISS não é calculado nesses casos
  ("calculado com alíquota zero" nos três últimos). Exigível e suspensa sem o valor, ou valor fora do `tsValor`, são
  `ISS_NAO_APURADO`, com a apuração pendente.
- **Retenção.** `total_iss` continua sendo o ISS das notas, com o retido pelo tomador (`IssRetido`, `tpRetISSQN`), como
  na nacional e na v1. Separar o retido do que o prestador recolhe é decisão pendente do dono.
- **Base.** O desconto incondicionado do pedido municipal passa a ir para `Invoice.valor_desconto` (emissão, lote e
  substituição), e a base do IBS/CBS o desconta; o condicionado não entra (manual ABRASF 2.04, p. 9). O RPS do contrato
  não tem deduções.
- **Quem lê o pedido do `/v2` na fatura:** a apuração passou a reconhecer as duas chaves (`CHAVES_DO_CONTRATO_V2`). Os
  outros usos de `pedido_v2.do_payload` são de propósito só da nacional (montagem da DPS, rota da emissão); a regra de
  regime (`regime_declarado`) e o bloqueio do parceiro (`integracoes`) já liam as duas; o municipal lê o seu conteúdo
  por `nfse_municipal.conteudo_da_fatura`. DANFSe, avisos e substituição não dependem do `payload`.
- **Filial no municipal (ONB-071):** a configuração é a do `emitente.CNPJ` na conferência do município e na emissão. A
  série da NFS-e aceita `cnpj` quando duas configurações do município usam a mesma série.

## 2026-12-26 — Lote de segurança: webhook, chave de API e geração de PDF

- **Prazo do webhook é total.** `WEBHOOK_TIMEOUT_SECONDS` (10 s, de 1 a 60; fora disso vale o limite mais próximo, com aviso na partida, porque
  qualquer número subia antes) cobre resolver o nome, conectar, enviar e receber o
  status. O corpo da resposta não é lido: nada o usa. O número de tentativas não é configurável, porque as 72 horas são
  requisito (ONB-060); `WEBHOOK_MAX_ATTEMPTS` nunca teve efeito e saiu.
- **A tentativa é gravada antes da rede.** Queda ou cancelamento do worker gasta a tentativa, e a última interrompida vai para a
  DLQ sem novo envio. A entrega continua "ao menos uma vez": se o destino recebeu e o worker caiu antes do desfecho, o mesmo
  `webhook-id` sai de novo. A exceção é essa última tentativa, que pode ter sido recebida e aparecer na DLQ.
- **Vagas do worker.** Duas entregas simultâneas por empresa e por destino, em cada processo; a rodada para de pegar avisos aos
  120 s e no máximo 5 das 10 vagas do ARQ são de webhook. O limite é por processo, não global: com N workers, são 2N.
- **Rotação de chave não amplia.** Pela própria chave, a nova tem escopos contidos nos atuais e prazo não maior; o que não é
  pedido é herdado. Vale para a credencial que uma credencial cria para a mesma conta (`limitar_a_credencial`): a chave trocada, o
  vínculo que o tenant autoriza e a credencial que o consumidor emite, que antes limitava os escopos e não o prazo.
  **Exceção declarada:** a empresa que o consumidor cria (`POST /v1/consumidor/tenants`) nasce com chave própria, sem prazo nem
  restrição de escopo. É conta nova, e é assim que o cadastro de clientes funciona.
- **`exportacao` no vínculo** é conferido como `emissao`: a chave de tenant não tem o escopo `exportacao`, e é com `emissao` que
  ela já exporta. Vínculo gravado não é revisto quando a chave muda: revogar é ato à parte.
- **Ampliar é da plataforma:** `POST /v1/admin/tenants/{tenant_id}/chave`. `escopos` e `dias_validade` são obrigatórios, para
  ninguém dar acesso sem limite por esquecimento; `null` diz "sem restrição" ou "sem prazo". O serviço (`emitir_chave`) recebe o
  autor e serve a outra rota de quem esteja acima da chave. A trava da linha decide a corrida com a rotação do tenant: vale a da
  plataforma.
- **Reentrega reabre as 72 horas.** Pedida por uma pessoa, a mesma entrega volta com as tentativas do zero: sem isso, a esgotada
  seria só encerrada de novo. Vale para `/v2/webhooks/entregas/{id}/reprocessar` e para o replay das duas filas de webhook da
  DLQ, que antes só marcava o item da fila `webhook`. O replay recusa o que já foi entregue e o vínculo revogado.
- **O item da DLQ acompanha a entrega.** Reaberta ou entregue, o item pendente dela fecha como `reprocessado` na mesma transação;
  se esgotar de novo, nasce outro. O que o replay recusa sai por `POST /v1/admin/dlq/{item_id}/descartar`, em qualquer fila. O
  motivo é declarado por quem encerra, de uma lista fechada, porque a trilha não se apaga e texto livre poderia levar dado
  pessoal. A tabela de estados inteira está em `tests/test_dlq_tabela_de_estados.py`. Recusa do próprio destino (URL interna,
  segredo ausente ou ilegível) continua sem item na DLQ, com a entrega `failed` e o erro, mas o aviso que já esteve lá e foi
  reaberto ganha item novo.
- **Vínculo revogado é fim pretendido, não falha a resolver.** Ninguém mais pode receber o aviso, então ele não vai nem volta à
  DLQ (ADR 0015), onde só geraria um alerta sem solução. Se a revogação vem depois do replay, a entrega fica `failed` com o motivo, o
  item fica fechado e outro replay responde `409` com esse motivo. Item ainda pendente na hora da revogação, com a entrega parada, só
  sai por descarte.
- **Consumidor suspenso é diferente, porque a suspensão se desfaz.** O aviso que já esteve na DLQ e foi reaberto volta a ela como item
  pendente. Enquanto durar a suspensão, o replay responde `409`; reativado o consumidor, o replay reenvia.
- **PDF em processo, não em thread.** Com NF-e de 2.500 itens (1,7 MB), num protótipo, outra requisição esperou 3.076 ms com a
  geração no laço, 84 ms com thread e 5 ms com processo. Na aplicação completa, o pior `/health/live` foi de 4.153 ms para
  510 ms no PDF que cria o processo, e de 3.453 ms para 6 ms no seguinte. Thread também não se
  interrompe: o prazo por PDF só existe com processo. Custo: um processo por vaga, com os geradores carregados, e alguns
  segundos no primeiro PDF depois de a API subir. O PDF é o mesmo, byte a byte (`tests/test_pdf_fora_do_laco.py`).
- **PDF por empresa.** Cada uma ocupa até `PDF_GERACOES_POR_EMPRESA` vagas (1, e sempre menos que o total) e tem 3 pedidos em
  espera, na fila dela: a vaga que sobra atende as outras. O total segue valendo para todas juntas. Os limites são por
  processo da API, não globais. Com o total em 1 não sobra vaga: as outras esperam a que existe.
- **PDF por consumidor.** As empresas de um mesmo dono somam em `PDF_GERACOES_POR_CONSUMIDOR` vagas (2; menos que o total e não
  menos que por empresa) e 5 pedidos em espera: uma conta sozinha não toma a fila. A fila do processo
  continua finita: sob carga alta, qualquer empresa pode receber `503`. Reservar lugar entre contas fica para depois. O pedido por vínculo conta para o
  dono e para o vinculado que age. Empresa sem consumidor próprio (a do consumidor padrão) conta sozinha.
- **Vagas de PDF: 3 no total, 2 por consumidor e 1 por empresa.** Com 2 no total, os dois limites valeriam 1, e uma conta com
  muitas empresas geraria um PDF por vez em cada processo. Custo medido em Linux: 82 MB por processo gerador, com pico de 99 MB
  numa NF-e de 2.500 itens, ou seja, até cerca de 300 MB por processo da API com as três vagas em uso.
- **Limites de PDF que não combinam não impedem a subida.** O total manda no consumidor (no máximo o total menos 1, e ao menos 1),
  e o consumidor manda na empresa. O que não cabe desce ao maior valor que cabe, com aviso na partida se foi escrito por alguém;
  o padrão se ajusta calado. Zero, negativo ou total acima de 16 continuam impedindo a subida, com o nome da variável.
- **A trilha guarda quem agiu, e o valor de `ator` muda.** Toda ação de plataforma (DLQ, chave, produção, papéis da DC-e, consumidor,
  credencial e criação de empresa) gravava `admin`, mesmo com a pessoa identificada. Agora grava `usuario:<id>`, e `admin` só quando a
  credencial não diz quem é: chave administrativa estática, token de bootstrap e criação de empresa aberta em desenvolvimento.
  Cancelamento, carta de correção e manifestação pedidos com token de pessoa gravavam o prefixo da chave da empresa, que ninguém
  usou; agora gravam a pessoa. O envio de certificado grava a chave que enviou. O autor sai de um lugar só, `Sujeito.ator`.
  Os registros antigos não são reescritos: a trilha é encadeada, e quem consulta ou filtra por `ator` deve aceitar os dois valores.
  Continuam fixos, porque é o motor que age: `worker`, `worker:regularizacao-*`, `sistema` e `sistema:cofre`. A lista fechada está em
  `tests/test_trilha_autor.py`, que reprova rota de plataforma nova sem autor e ator fixo novo.
- **A vaga de PDF volta quando o filho termina**, e não quando quem pediu desiste.
- **`Cache-Control: no-store`** em toda resposta que mostra chave ou segredo (`resposta_com_segredo`, com inventário no teste).
- **O processo do PDF limpa o próprio ambiente** ao começar: ele só desenha e não precisa de chave-mestra nem de senha.
- **`PDF_PRAZO_SEGUNDOS` vai até 90.** A requisição segura a transação enquanto espera, e o banco derruba a ociosa aos 120 s
  (`DB_IDLE_TX_TIMEOUT_MS`): 20 s de espera por vaga mais 90 s cabem.
- **Variável vazia vale o padrão** em número e booleano; valor inválido em variável nova impede a subida com o nome dela e sem repetir o
  valor. Variável que já existia e ganhou faixa (`WEBHOOK_TIMEOUT_SECONDS`) não impede. Em texto, vazio continua sendo valor.
- **`/metrics` fechado por padrão** fora de `development` e `test` (404 sem `METRICAS_TOKEN`). `/health` segue aberto, porque é contrato
  e sonda; a restrição dele é do proxy.
- **Vínculo com consumidor inexistente** responde 404 com texto neutro. O status ainda separa quem existe (201) de quem não existe:
  unificar exigiria mudar o contrato da rota.

- **`ISS_NAO_APURADO` que reconsultar não resolve** (revisão trem2n): no optante do Simples sem retenção, nos regimes
  especiais (microempresa municipal, estimativa, sociedade de profissionais) e na tributação fora do município, o manual
  ABRASF 2.04 (p. 9) diz que a nota não traz o ISS calculado. A pendência diz esses casos e manda apurar o ISS fora da
  apuração; reconsultar só vale para a nota guardada incompleta.
- **Ainda somam como devidos** (lote da apuração, pendente): o ISS com exigibilidade suspensa (6 e 7) que vem com
  `ValorIss`, e o ISS retido pelo tomador. `total_iss` os conta como ISS das notas; separá-los do que o prestador
  recolhe fica para esse lote.

## 2026-12-26 — Impressos: marca de cancelamento, código de barras na medida e DANFSe com descrição

**Defeito (alto).** O PDF de documento cancelado ou substituído saía igual ao do válido, em todo modelo.

- **NFS-e:** marca "CANCELADA" e "SUBSTITUÍDA" pela NT 008 v1.03.01, itens 2.5.1 e 2.5.2 (diagonal, 50 pontos ou mais,
  Arial, cinza K35). A Helvetica do PDF tem as medidas da Arial e não exige arquivo de fonte.
- **Demais modelos: regra do produto.** Nenhum manual em `sources/` (NF-e, NFC-e, CT-e, CT-e OS, MDF-e, BP-e, NFCom, NFAg,
  NFGás, NF3e e DC-e) pede marca de cancelamento. O MOC 7.0 (Anexo II, 3.10.1) e o MOC CT-e 4.00 (Anexo II, 2.21.1)
  admitem marca d'água que "não prejudique a legibilidade dos dados impressos". Todos levam a mesma marca da NFS-e, por
  baixo do conteúdo, em toda folha, e uma por etiqueta de volume; o código de barras e o QR Code têm fundo branco com a
  margem de silêncio. A palavra é a mesma no CT-e e nos outros de nome masculino. Na bobina e na etiqueta o corpo é o
  maior que cabe (o mínimo de 50 pontos é da NFS-e, que é A4).
- **Só marca com prova** (`app/danfe/situacao.py`): cancelamento registrado, no prazo, fora dele, por substituição da
  NFC-e (110112), de ofício na NFS-e, ou entregue pela distribuição de DF-e; no transporte, o `procEvento`, porque o 631
  também grava a data. "SUBSTITUÍDA" vem do evento da NFS-e, do 240140 do Fisco (lido também na consulta do CT-e e do
  CT-e OS), da situação 102 no BP-e ou da substituta autorizada aqui (abaixo). O 110112 do MDF-e é encerramento e não marca.
- **A substituta autorizada aqui já marca a original.** Mesma empresa, mesmo ambiente, mesmo modelo, com prova de
  autorização e `infCteSub/chCte` ou `gSub/ch*` igual à chave. A regra oficial de cada modelo diz que a autorização da
  substituta substitui a original, por evento que o próprio Fisco gera:
  - CT-e, CT-e Simplificado e CT-e OS: MOC CT-e 4.00, Visão Geral, p. 27 (240140, modelos 57 e 67), 3.7.2, p. 28 ("no
    momento da autorização dos documentos") e p. 88 (código 208, "O CTe foi substituído");
  - NFCom: MOC NFCom 1.00a, Anexo I, 2.3, p. 21 ("altera a situação da NFCom para NFCom Substituída");
  - NFAg: MOC NFAg 1.00l, Anexo I, 2.3, p. 24; NFGás: MOC NFGas 1.00g, Anexo I, 2.3, p. 25 (o mesmo texto);
  - NF3e: MOC NF3e 1.00a, Visão Geral, p. 25 (eventos de marcação) e p. 65 (código 208, "A NF3e foi Substituída - Documento
    Inválido - Sem Valor Fiscal").
  A substituta não pode ser cancelada; se ainda assim estiver cancelada aqui, ou uma consulta a disser encerrada, a original sai a
  confirmar. A busca usa
  o índice de expressão da migration 0098, sem coluna nova, e vale para o que já estava gravado. No BP-e a substituição
  (`tpBPe` 3) não é emitida por este motor.
- **Situação incerta sai com "SITUAÇÃO A CONFIRMAR":** pedido de cancelamento sem desfecho, duplicidade (573, 631) sem o
  evento, consulta 101, 102, 151 ou 155 sem a prova gravada, substituição da NFS-e a confirmar. O papel não se diz
  cancelado nem se passa por válido. A alternativa de recusar o PDF deixaria sem impresso quem pode ter nota válida.
- **Consulta que contradiz a nota autorizada.** 101, 102, 151 ou 155 sem o evento não provam o cancelamento: a autorização, o
  protocolo e o estado ficam, e o sinal vai para `resposta_bruta.consulta_encerrada`, com o instante da última consulta que o
  disse. Vale na consulta da NF-e, da NFC-e, do CT-e,
  do CT-e OS e do MDF-e e na reconsulta de evento do `/v2`. No CT-e e no MDF-e a
  resposta traz o protocolo da autorização (100) junto do 101 da consulta, e vale o da consulta: a rota passa a responder
  `cstat` 101 e `autorizada: false`, em vez de 100 ou de recusa. O `/reconsultar` do `/v2` não pergunta por documento `autorizado`,
  então não descobre o cancelamento feito em outro sistema; o contrato diz isso e aponta a consulta do `/v1`.
- **A consulta que lista o cancelamento registrado resolve o estado.** O `procEvento` listado com chave, `tpAmb`, `tpEvento` e
  `nSeqEvento` iguais no pedido e no retorno, `cStat` de registro (135 ou 155 na NF-e e na NFC-e; 135 no CT-e, no CT-e OS e no
  MDF-e) e `nProt` é gravado como o evento pedido aqui, e o documento passa a cancelado, com a fatura e o registro do `/v2`. Valem
  o 110111 e, na NF-e e na NFC-e, o 110112; no MDF-e o 110112 é o encerramento e não cancela. O 240140 do CT-e e do CT-e OS segue
  o mesmo caminho e deixa "SUBSTITUÍDA". Evento que não confere não prova nada: fica só o sinal do 101. A resposta fora do XSD
  não prova evento. No CT-e e no MDF-e, se a sequência tem aqui, sem prova, um pedido de outro teor, o evento gravado é o do autorizador e o
  pedido do `/v2` termina `nao_registrado`; na NF-e e na NFC-e vale a regra que a reconsulta do evento já tinha, em que o evento
  registrado na sequência do pedido é a prova dele.
- **O cancelamento tem de ser o desta autorização.** O 110111 ou 110112 que cita no `detEvento` o `nProt` de outra autorização não prova
  nada, na consulta, na reconsulta do evento e na duplicidade (573); no CT-e, no CT-e OS e no MDF-e também. O 110112 só existe no modelo 65 (NT
  2018.004) e não cancela NF-e. O evento sem `nProt` no `detEvento`, que o leiaute exige, também não prova, e nota sem protocolo gravado
  não cancela por este caminho: cancelar não tem volta.
- **Nota sem resposta e já cancelada no Fisco.** Na NF-e e na NFC-e a consulta 101, 151 ou 155 grava as duas provas de uma vez, a
  autorização e o cancelamento, se a resposta traz o `protNFe` com `cStat` 100 ou 150, conferido com o XML assinado daqui (chave,
  ambiente, `digVal`), e o evento. Sem uma delas nada é gravado: autorizar uma nota que o Fisco diz cancelada, só com o protocolo,
  mandaria ao cliente um aviso de `autorizado` falso. O estado segue `situacao_incerta` e a saída é reconsultar. No transporte a
  regra já existente é outra: 101 com protocolo e sem evento grava a autorização com o sinal.
- **O cancelamento achado pela consulta vai para a trilha.** Ação `documento.cancelado_pela_consulta`, na transação que grava a prova: ator
  (prefixo da chave ou o worker), rota, tipo e sequência do evento e protocolo. Vale para toda rota e fila que consulta NF-e, NFC-e,
  CT-e, CT-e OS e MDF-e.
- **Chave só de leitura pode levar o documento a cancelado, em homologação.** A consulta só grava o que o Fisco prova, e em produção
  ela já exige escopo de emissão. Tirar a marca exige esse escopo sempre (403).
- **O cancelamento de transporte achado por uma consulta chega ao `/v2`.** O registro passa a `cancelado`, com um aviso só, também quando o
  documento já estava autorizado, como na NF-e. A ordem das travas é documento, registro do `/v2`, trilha.
- **Protocolo de outra autorização.** Se a consulta traz `nProt` diferente do gravado, a resposta não fala desta autorização: na
  NF-e e na NFC-e nada dela é gravado, nem o sinal nem o evento, e o log leva só o identificador interno do documento. O CT-e, o
  CT-e OS e o MDF-e já recusavam a resposta. Sem `nProt`, o 101 marca.
- **Um 100 ou 150 posterior, sozinho, não apaga o sinal.** Ele acaba com a prova do evento (o papel passa a
  "CANCELADA" ou "SUBSTITUÍDA") ou com a confirmação do item seguinte. O cancelamento e a substituição não se desfazem: a lista de eventos do MOC CT-e 4.00, Visão
  Geral, 3.7.1 (p. 27 e 28), e o MOC 7.0, 3.4.2 (p. 43), têm evento que desfaz outro (110181, 240131, 610111 e a prorrogação da
  suspensão do ICMS), e nenhum desfaz o 110111 ou o 240140. O 100 que chega depois é resposta mais velha ou de ambiente de
  autorização ainda sem o evento: o MOC 7.0, 3.3.17.2 (p. 41), diz que o compartilhamento entre eles leva tempo. Por isso a data do
  retorno não decide: o `dhRecbto` mais novo pode vir de quem ainda não sabe, e `retConsSitCTe` e `retConsSitMDFe` não têm data no
  XSD. A gravação trava a linha relida depois da rede.
- **Saída da nota válida marcada por engano: confirmação pedida pelo emitente.** Na NF-e e na NFC-e é o
  `POST /v1/{nfe,nfce}/{chave}/reconciliar`, que já existia e recusava a nota autorizada; no CT-e, no CT-e OS e no MDF-e, que não têm
  essa rota, o parâmetro `confirmar` de `GET /v1/transportes/consulta`. O sinal só sai se uma consulta nova responde 100 ou 150, com
  o protocolo gravado, e não lista cancelamento nem substituição, nem mesmo sem prova. A carta de correção e os outros eventos não
  impedem, porque não encerram o documento. Se outra consulta tornou a dizer encerrado enquanto esta esperava a rede, o sinal fica. O
  pedido exige escopo de emissão, não vale sem o sinal (422, sem consultar) e deixa `marca_retirada`, `marca_mantida`, `cancelada` ou
  `substituida` na trilha. As filas internas, que usam o mesmo serviço, não confirmam. Risco que resta: o 100 pode vir de ambiente
  de autorização ainda sem o evento; por isso a confirmação é ato do emitente, e a consulta seguinte que disser 101 marca de novo.
- **Consulta só fala do documento do mesmo ambiente.** `tpAmb` ausente ou diferente do pedido na resposta não grava nada, e a chave
  consultada em outro ambiente não alcança o documento gravado. Vale em NF-e, NFC-e, CT-e, CT-e OS, MDF-e, NFCom, NFAg, NFGás e NF3e;
  o BP-e e a DC-e já conferiam.
- **Cópia antiga.** O PDF não é guardado: sai do XML a cada pedido. A exportação e os webhooks levam XML, não PDF. O `/v1`
  responde `Cache-Control: no-store`; o `/v2`, `no-cache` com `ETag` do conteúdo, que muda com a marca. PDF que o cliente
  já baixou não tem como ser recolhido.
- **`POST /v1/representacoes`** recebe só o XML: marca quando a chave é de documento do próprio tenant, emitido ou
  recebido, no `tpAmb` do XML. Chave que o tenant não tem sai sem marca, e a rota não consulta autorizador. XML de outro
  documento (ou de nenhum) é recusado com 422 em todos os formatos. O PDF é gerado fora do laço de eventos.
- **Número que não é do leiaute.** Os impressos só formatam decimal dentro do maior tamanho dos XSD (15 inteiros e 10 casas, sem
  expoente); o resto sai como veio, até 30 caracteres. Parcela ilegível de uma soma impressa recusa o PDF (422), porque não há
  total a mostrar; no cupom da NFC-e a linha de acréscimos não sai.
- **Etiquetas de documento grande.** `qVol` aceita 15 dígitos, e cada pedido gera até 2.000 etiquetas. `volume_inicial` e
  `quantidade` pedem uma parte, sempre numerada pelo total do documento ("Volume 201/2500"), e o 422 diz os pedidos que faltam. Até
  2.000 volumes, `volumes` continua a valer sobre o XML; acima, o total é o declarado, e um `volumes` menor só limita quantas saem.
- **O que se repete em cada folha tem limite de 400 caracteres por campo** (o maior texto do XSD que cabe no cabeçalho, o endereço, é
  menor). O valor inteiro sai uma vez, no quadro dele. Conteúdo de QR Code que não cabe num QR Code recusa o PDF (422).
- **DANFSe do ADN:** nota que não está vigente sai sempre da geração própria (`X-DANFSe-Reserva: nota-nao-vigente`): não há
  fonte que diga se o PDF do ADN traz a marca.

**Código de barras.** O DANFE saía com menos de 6 cm (MOC 7.0, Anexo II, item 2) e o DACTE e o DAMDFE com menos de 1,5 cm
de altura (MOC CT-e 4.00, 2.17; MOC MDF-e 3.00b, 2.2). O módulo passa a 0,265 mm, entre o mínimo de 0,02 cm e o máximo de
0,03 cm, com dez módulos de silêncio, dentro dos 9 cm da área. Na chave com letras o módulo diminui para caber, sem passar
do mínimo. O teste mede as barras no PDF e decodifica o código com um leitor próprio.

**DANFSe (NT 008 v1.03.01, 2.4.5).** Código sai com a descrição do Anexo I v1.02; data, valor, percentual, CNPJ (inclusive
alfanumérico), CPF, CEP, telefone, código de tributação e NBS, com máscara. Código que o Anexo I não descreve sai como
veio; NIF também.

- **O gerador oficial e o Anexo I divergem** na redação de nove códigos (por exemplo, `cStat` 100: "NFS-e Regular" no gerador,
  "NFS-e Gerada" no Anexo I; `ambGer` 2: "Ambiente de Homologação" no gerador, "Sefin Nacional NFS-e" no Anexo I). Vale o
  Anexo I, que é o "leiaute" a que a NT remete. A lista é `REDACAO_DIFERENTE` em `tests/test_danfse_oraculo_oficial.py`, e
  diferença nova reprova.
- `tpBM` 2 a 4 têm na descrição marcadores de parâmetros do município (`'ppBM'`, `'vInfoBM'`, `'aliqDifBM'`) que o XML não
  traz: a descrição sai sem eles.
- Textos que a própria NT dá valem sobre o Anexo I: a suspensão da exigibilidade (p. 19) e o bloco do ISSQN não sujeito, que leva
  "apenas" a frase da nota 4 (p. 23).
- As reticências depois de 37, 77 ou 167 caracteres são opção para o campo que não comporta o texto (2.1): aqui o texto quebra
  de linha e sai inteiro.
- **PIS e COFINS por competência (2.4.5, nota 7, p. 23; também 2.1.9, p. 10).** A nota manda imprimir PIS, COFINS e "Descrição
  contrib. sociais - retidas" "para as NFS-e emitidas com data de competência até o final do ano-calendário de 2026". Lida na
  página renderizada, sem trecho riscado. O comunicado de 23/12/2026 (item 2) mantém PIS e COFINS devidos até 28/02/2027, e a nota
  não foi ajustada. Leitura adotada: até 31/12/2026 a linha sai sempre; em 01 e 02/2027, só se o XML informa algum dos três campos,
  para não esconder valor devido; de 01/03/2027 em diante não sai. IRRF, contribuição previdenciária e a soma das contribuições
  retidas não têm a nota e continuam. Competência ilegível não suprime nada.
- **Total de Ajustes (Deduções/Reduções) do ISSQN (2.4.5, p. 20).** A versão 1.03.01 (15/12/2026) corrige a fórmula: é
  `vAjusteBCISSQN` + `vCalcAjusteBCISSQN`, sem a parcela do IBS/CBS (`vCalcAjusteBCIBSCBS`), que a 1.03 somava. O motor imprimia só
  uma das duas, a da SEFIN antes da informada. Somar não conta em dobro: o Anexo I v1.02 define `vCalcAjusteBCISSQN` como o
  percentual calculado ou a soma dos documentos, nunca o valor informado, e o `vBC` (E1295; NT 009, p. 8) usa a mesma soma. No leiaute
  anterior à NT 009, que a nota não cita, vale `vCalcDR` ou, sem ele, `vDedRed/vDR`. Nenhuma das parcelas presente: traço (nota 14).
  Parcela ilegível recusa o PDF (422). O DANFSe Especial não tem esse campo, e "Ajustes da base de cálculo" (IBS/CBS) não mudou.
- **Obra e imóvel nas informações complementares (2.4.5, p. 22, e notas 9 e 10, p. 23, lidas na página renderizada).** A obra sai por
  `cObra`, `cCIB`, `CEP` ou `cEndPost`, e o imóvel por `cCIB` ou `CEP` de cada `gUnidImob`, com os rótulos da nota ("Inf. Obra -",
  "Inf. Imóvel -"). "Insc. Imob.:" vem depois dos dois, na ordem que a página 22 dá, com a da obra e as dos imóveis. A nota 9 fala em
  "dados informados no respectivo grupo", e a tabela da página 22 nomeia os campos: vale a tabela, então logradouro, município e os
  valores da locação não saem ali (são quadros do DANFSe Especial, que não é gerado).
- **Pendente por falta de leiaute:** `regApIBSCBSSN`, `cAtvSN`, `gTribSN` e `vReceitaBrutaSN` não existem no XSD v1.02
  (`docs/REFERENCIAS.md` §3).

**Folhas.** O DANFE de um item cabe em uma folha; a primeira linha dos quadros não encosta na borda; quadro de até meia
folha (o do ICMS do DACTE, por exemplo) não se divide, e o maior continua com o título repetido.

## 2026-12-28 — DANFE A4 no modelo do MOC, faixa da simulação e logotipo do emitente

**Modelo.** O DANFE A4 passa ao Anexo III.02 do MOC 7.0, Anexo II (retrato, folhas soltas), conferido item a item na página
renderizada. A versão em paisagem que o motor tinha não seguia o modelo III.04 e nenhuma rota permitia escolhê-la: saiu, em vez
de ser refeita. `tpImp` do XML continua como o cliente informa e não muda o impresso. O "[A VALIDAR]" do rodapé do DANFE A4 sai
porque o impresso foi conferido, e porque o item 3.1 (p. 8) não admite informação que não conste do XML.

**O que o manual não resolve, e como ficou.**

- **Valor que não cabe no campo.** A letra não encolhe abaixo do item 3.7. O valor ocupa até três linhas; o que passa termina em
  "..." e sai inteiro em Informações Complementares, com o nome do quadro e do campo.
- **Retirada e entrega (3.1.4 e 3.1.5)** são quadros facultativos: entram depois do destinatário quando há espaço; sem espaço, vão
  por extenso para as Informações Complementares, que continuam na folha seguinte (3.1.8).
- **Fatura (3.1.6).** Sem cobrança no XML, o quadro leva as formas de pagamento. Só o ISSQN é suprimido, e só quando a nota não tem
  nada dele (3.3.3).
- **Avisos** (homologação, contingência, falta de protocolo, uso não autorizado) têm faixa própria acima do quadro do emitente, em toda
  folha. Na homologação a frase sai também em Informações Complementares, onde o item 3 (p. 8) a pede.
- **Volumes.** Um por linha, até três; os demais saem por extenso.
- **NT 2026.010 v1.10.** Fica o bloco "Total do IBS/CBS/IS" logo depois do cálculo do imposto (4.1). A NT traz também um modelo de
  referência próprio (p. 11), com colunas de IBS/CBS por item e QR Code: os itens 4.2 a 4.10 continuam pendentes, como já estava em
  `docs/REFERENCIAS.md` §36.

**Simulação.** O documento do ambiente `simulacao` perde os avisos em vermelho e leva uma faixa cinza em diagonal, "SEM VALOR FISCAL", no
fundo de toda folha, em todos os impressos do motor. O campo do protocolo sai vazio: o número que o simulador devolve não é do Fisco.

- A faixa é ligada pelo ambiente do pedido **ou** pelo `verAplic` do simulador no XML, e nenhum parâmetro a desliga.
- O texto de homologação não sai na simulação: nenhum autorizador recebeu o documento. Contingência, falta de protocolo, rejeição e
  situação (cancelada, substituída) continuam com os avisos delas; situação e faixa saem em linhas paralelas.
- Na etiqueta de volume, a marca ocupa só a parte abaixo da tarja cinza dos campos, que antes escondia as últimas letras. Vale também
  para a situação (cancelada, substituída).
- Exceção: "NFS-e SEM VALIDADE JURÍDICA" no DANFSe, que a NT 008 v1.03.01 (2.4.3, p. 16) manda imprimir com `tpAmb` 2.

**Logotipo (3.1.3).** Opcional, PNG ou JPEG, até 1 MB e 4 milhões de pixels, conferidos antes de decodificar. A imagem é regravada, sem
metadado, e o arquivo recebido nunca entra no PDF. Roda no processo filho dos impressos. O aviso do Pillow de 2026-12-23 continua sem
alcançar o motor: abrir PNG e JPEG não carrega o `ImageMath`, e `tests/test_danfe_logo.py` prova. O gerador aceita o logotipo; o cadastro
por estabelecimento e a rota ainda não existem, então nenhuma rota recebe imagem de cliente.

## 2026-12-28 — Cupom da NFC-e no modelo do manual 6.0, em 80 mm e 58 mm

Fonte: Manual de Padrões do DANFE NFC-e e QR Code, versão 6.0, itens 3.1.1 a 3.1.8, 3.3 e 3.4.

- A largura é opção do pedido do impresso (`largura=80|58`, padrão 80) nas quatro rotas que geram o cupom e na ferramenta MCP
  `gerar_representacao`. Fora do cupom ela é recusada, em vez de ignorada. O manual exige papel de 56 mm ou mais e margens laterais
  de 2 mm ou mais (3.3): 58 mm cabe, com 5 mm de margem (48 mm impressos); em 80 mm, 4 mm (72 mm).
- O manual não fixa a letra nem a posição das colunas dos itens (3.1.2): código e descrição numa linha, quantidade, unitário e total
  em colunas na de baixo, para o mesmo desenho servir às duas larguras. QR Code centralizado (figura 5), de 28 mm.
- Valor unitário e quantidade saem com as casas do XML, sem arredondar: só caem os zeros à direita.
- Saíram o título "DANFE NFC-e", o rodapé do produto e a frase sobre tributos sem valor: não estão no modelo. O total aproximado
  dos tributos sai quando o XML traz `vTotTrib`.
- Limite: o logotipo (3.1.1, opcional) não é impresso no cupom; nenhuma rota recebe logotipo ainda.
- J24 (58 mm): a biblioteca também recusa largura fora de 80 e 58, e os métodos `pdf_v2` (Python), `pdfV2` e
  `representacaoContingencia` (TypeScript) aceitam `largura`. Nenhum item do manual impede o cupom em 58 mm. O QR Code
  mantém os 28 mm nas duas larguras: com o conteúdo no máximo do XSD (1.000 caracteres) o módulo fica com 1,8 ponto a
  203 dpi e não foi lido na imagem renderizada; até 600 caracteres foi. Falta conferir em impressora térmica.

## 2026-12-28 — DANFSe no modelo do Anexo I da NT 008

Fonte: NT 008 SE/CGNFS-e v1.03.01, itens 2.2 a 2.5 e Anexo I.

- Uma página A4, grade de quatro colunas; texto livre que não cabe termina em reticências (2.4.5) e a linha dos tributos
  aproximados nunca é cortada. Saíram as folhas de continuação, o código de barras, o rodapé e o endereço da consulta impresso: não
  estão no modelo. O endereço continua dentro do QR code.
- Na simulação sai só a faixa "SEM VALOR FISCAL". "NFS-e SEM VALIDADE JURÍDICA" é da nota de teste em produção restrita
  (homologação). O sinal é o ambiente gravado no registro, nunca o XML: no envio de XML avulso decide o `tpAmb`.
- A emissão `/v1` de um documento do contrato v2 é reconhecida pela `idempotency_key` (`v2:{modelo}:{referencia}`); em simulação o
  ADN nem é consultado.
- Logomarca: a assinatura horizontal oficial (manifesto, F-NFSE-LOGOMARCA-20261228), no quadro de 4,00 x 0,85 cm da NT (p. 17),
  sem deformar: a imagem é um pouco mais larga que o quadro e sai com 4,00 x 0,79 cm. Sem o arquivo, sai o nome por extenso.
- Limites: sai Helvetica no lugar de Arial e Microsoft
  Sans Serif; os campos do Simples Nacional (`regApIBSCBSSN`, `cAtvSN`, `gTribSN`, `vReceitaBrutaSN`) não estão nos XSD versionados e
  são lidos pelos caminhos da NT, saindo com traço quando ausentes; a atividade do Simples sai só com o código; o canhoto, opcional
  (nota 13), não sai.

## 2026-12-28 — DAMDFE no modelo do Anexo II do MOC MDF-e 3.00b

Fonte: MOC MDF-e 3.00b, Anexo II, itens 2.1, 2.3, 2.4, 2.5, 2.6.1 e figuras 2.7.1 e 2.7.2.

- A4 em retrato, como nas figuras (o item 2.6.1 admite retrato ou paisagem). O cabeçalho se repete em toda folha, com FL n/N.
- Modal, tipo do transportador, percurso, tara, capacidades e valor da carga não estão na figura: saem abaixo dela (item 2.1).
- Nenhum fundo é preenchido. A marca d'água fica centrada e menor, para não passar sob o código de barras e o QR Code, cujos
  fundos brancos a cortariam.
- Limites: o logotipo do emitente não é impresso.

Modais (revisão impm2). O aéreo, o aquaviário e o ferroviário saíam com o título e os quadros do rodoviário. Cada um segue
agora o seu modelo do Anexo II (2.7.3 a 2.7.8), em `app/danfe/mdfe_modais.py`:

- aéreo: "Aeronave", "Voo" e "Aeródromo";
- aquaviário: a embarcação no cabeçalho, "Dados do Terminal", e quadros para o que o XSD do modal traz além da figura
  (IRIN, tipo, viagem, portos, navegação, MMSI, comboio e unidades vazias), além de "Qtd. MDF-e Ref." quando há `qMDFe`;
- ferroviário: "Informações da composição do trem" e "Informações dos vagões" (série, número, sequência, tonelada útil,
  peso de base de cálculo, peso real e tipo).

O XML de outro emissor nesses modais continua imprimível (a emissão deste motor é só rodoviária). A unidade de transporte
e a de carga saem com o tipo (`tpUnidTransp`, `tpUnidCarga`), e o papel traz o `xCpl` do emitente e o `infAdFisco`.

## 2026-12-28 — Cupom e DANFSe: achados da revisão impm1

- Cupom: "Valor a Pagar" é o `vNFTot` e, sem ele, o `vNF`. Entre a soma dos itens e ele sai uma linha por componente diferente
  de zero (ICMS-ST, FCP-ST, monofásico retido, IPI, IPI devolvido, II, serviços, PIS-ST e COFINS-ST, desonerado deduzido e
  IBS/CBS/IS). O manual 6.0 é anterior a esses componentes: as linhas e os rótulos são acréscimo do projeto, e eles não vão
  para "Acréscimos", que o manual define como frete, seguro e outras. Item com `indTot` 0 sai com "(não soma no total)".
- Cupom: nomes das formas de pagamento do Anexo I do leiaute e do IT 2024.002 v1.11; a 99 sai com o `xPag`. O IT 2024.002 v1.11
  altera a descrição do código 18 sem transcrevê-la: fica "Transferência Bancária".
- DANFSe: só o `xInfComp` é abreviado (NT 008, 2.1.13 e 2.4.5). A descrição do serviço cede linhas aos demais campos. Quando
  nem assim tudo cabe na página única (por exemplo, dezenas de itens de pedido), a última linha avisa que há informações
  fora da folha e manda consultar a nota pela chave.
- DANFSe: conteúdo com no mínimo 7 pt. Com isso um nome todo em caixa alta termina em reticências perto de 60 letras, antes
  das 77 da NT, que não cabem na célula de 10,19 cm nesse corpo. O símbolo do QR Code mede 1,52 cm, sem a borda dentro dele.



## 2026-12-28 — O impresso não leva recado do sistema

- O documento auxiliar mostra a operação, como o real: sem "Impresso gerado do XML", sem "Campos não encontrados" e sem "QR CODE
  não presente". O que falta no XML volta no cabeçalho `X-Representacao-Avisos` da resposta da rota (nomes de campo do motor,
  nunca texto do XML). Vale para o DAMDFE e para cada impresso que passar ao modelo; os demais ainda têm as frases antigas.
\n
## 2026-12-28 — DACTE no modelo do Anexo II (figuras 5.1 e 5.2)

O DACTE era um relatório em A4 paisagem, com rodapé de recados do projeto. Passa a seguir o modelo do MOC CT-e 4.00,
Anexo II: A4 retrato, canhoto na primeira folha, cabeçalho repetido, quadros na ordem da figura e um quadro de
informações específicas para cada modal (`app/danfe/dacte_desenho.py`).

- Campo do modelo sem valor sai em branco; o que falta no XML vai no cabeçalho `X-Representacao-Avisos` da rota.
- A figura rotula os quatro quadros de pessoa como "REMETENTE": saem como remetente, destinatário, expedidor e
  recebedor.
- O que o XML traz e a figura não tem sai em quadro próprio ou no quadro vizinho: indicador de IE do tomador, partilha
  do ICMS, IBS e CBS, ICMS desonerado, outras quantidades e valor para averbação.
- O QR Code (22 mm e margem de 3 mm) fica no alto à direita, acima do caminho da marca d'água.
- Peso em tonelada (`cUnid` 02) sai convertido para quilograma nos quadros em KG; litros, MMBTU e o `tpMed` que não
  é peso bruto, base ou aferido vão às outras quantidades.
- `ObsCont` e `ObsFisco` (`xTexto`) saem nos quadros "Uso exclusivo do emissor" e "Reservado ao Fisco".
- Fora do lugar da figura, por não terem quadro próprio aqui: o texto do CT-e globalizado e o `infAdFisco` saem nas
  observações gerais. `xCaracAd` não está em figura nenhuma e não é impresso. O canhoto do aéreo é o mesmo dos demais.
- Limites: sem o logotipo do emitente; o DACTE em FS-DA (`tpEmis` 5) não leva o segundo código de barras.

## 2026-12-28 — DACTE do CT-e Simplificado sobre o mesmo modelo

A NT CT-e 2024.002 não traz figura própria: o simplificado passa de A4 paisagem com rodapé de recados a A4 retrato,
com o canhoto, o cabeçalho e os quadros do DACTE e um quadro por entrega (`app/danfe/dacte_simp_desenho.py`). O campo
ausente vai no `X-Representacao-Avisos`.

## 2026-12-28 — DACTE OS no modelo do Anexo II (figuras 6.1 e 6.2)

O DACTE OS era um relatório em A4 paisagem. Passa a A4 retrato, na ordem da figura 6.1, com o canhoto, o cabeçalho e os
quadros de componentes e de imposto do DACTE (`app/danfe/dacte_os_desenho.py` sobre `dacte_desenho.py`).

- O que o XML traz e a figura não tem sai quando vem informado: desoneração, total dos tributos, partilha, IBS e CBS,
  TAF e registro estadual do proprietário (este último par também sai quando só um deles vem).
- O campo ausente vai no aviso da resposta da rota, nunca no papel; sem `qrCodCTe` o espaço fica vazio.
- O QR Code sai sem moldura, como nas figuras; o fundo branco dele apagava a borda de cima.
