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

**Continua aberto.** As rotas do `/v2` têm trilha própria e gravam a chave crua em `detalhe.idempotency_key`: a referência
da emissão (32 letras e dígitos) e a `idempotencia` do evento, que é texto livre de 8 a 64 caracteres e aceita nome e CPF.
O mesmo resumo serve para elas; fica para um lote próprio, porque muda a trilha de todas as rotas.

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
  `host-nao-permitido` (base fora dos hosts oficiais e da lista de espelhos), `sem-certificado`, `certificado-inutilizavel`, `leiaute-sem-endpoint`, `xml-ilegivel`, `sem-chave`, `adn-sem-nfse` ou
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
  (`nfe.manifestacao.nova_sequencia_declarada`). Sem o campo nada sai, e `proxima_acao` diz que ele existe. Prazos, conferidos pelo
  autorizador: conclusiva em 90 dias da autorização, retificação em 30 dias da primeira manifestação e ciência em 10 dias
  (Ajuste SINIEF 07/05, cláusula 15-C, caput, §3º e §4º).
- **Pendência externa `MANIFESTACAO-573-SEM-PROVA`.** Nenhum serviço documentado devolve ao destinatário o protocolo da
  manifestação que ele mesmo registrou. A consulta de situação lista "unicamente os Eventos de Cancelamento, Carta de Correção
  e EPEC" (MOC 7.0, §5.4.3, p. 83; NT 2015.002 v1.41), embora o leiaute aceite qualquer `procEventoNFe` (ER10, p. 82), e a
  distribuição entrega a manifestação ao emitente e a terceiros, não ao destinatário (MOC 7.0, Tabela 5-25). Por isso não há
  consulta aqui. Falta: fonte oficial, ou resposta de homologação, que mostre onde ler esse protocolo.
- **Prova guardada**: `nfe_manifestacoes.proc_evento` (migration 0081), servida em
  `GET /v2/recebidos/{chave}/eventos/{tipo}/{sequencia}/xml`. `registrada_em` passa a ser o `dhRegEvento`. O registro
  anterior continua valendo pelo protocolo, sem XML.
- **O prazo (H03, 596) fica com o autorizador.** Os 90 dias não valem para as operações do Anexo II (cláusula 15-C, §1º),
  que a nota recebida em resumo não identifica, e a retificação tem prazo próprio (§3º). Recusar aqui bloquearia evento
  válido; o 596 volta como `MANIFESTACAO_RECUSADA`, com o motivo dele.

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


## 2026-12-25 — NF-e e NFC-e no `/v2`: cobrança, vinculação de pagamento, valor líquido e Simples no IBS/CBS (ONB-102, ONB-103)

Fontes, todas em `sources/oficiais/`: MOC 7.0 Anexo I; NT 2025.001 v1.03; NT 2026.005 v1.01, NT 2026.006 v1.02 e
NT 2026.008 v1.02 com o PL_010h_v1.03 (`insumos-2026-12-03/nfe/`); NT 2025.002-RTC v1.61 e NT 2026.011-RTC v1.00
(`nfe-rtc-v161-2026-12-14/`); IT 2026.001 v1.01 (tabela de meios de pagamento, p. 3).

- **`cobr` só na NF-e.** A NFC-e é recusada (Y01-10, 760). Conferidas antes de numerar: Y01-20 (905), Y05-10 (901), Y06-10
  (902), Y08-10 (852), Y09-20 (900), Y09-30 (850) e Y10-10 (851), do MOC 7.0 Anexo I, p. 124 e 125; Y09-40 (853) e Y09-50
  (797), da NT 2025.001 v1.03, p. 10. O `vDesc` não é exigido: a NT 2016.002 v1.61 o tirou da Y01-20. O MOC não tem regra
  que obrigue `tPag` 14 (duplicata) quando há `cobr`, e nada disso é recusado.
- **`gPgtoVinc` (grupo YC, NT 2026.006 v1.02, p. 7 e 8)** é opcional e não substitui o `pag`. Recusas: `nPag` repetido
  (YC03-10, 215), `idTransacao` repetido (YC04-20, 215), meio fora de 15, 17, 18, 20, 23 e 24 (YC05-10, 1273) e DV do
  CNPJ do recebedor (YC06-10, 1274).
- **Evento da NF-e: 110300, e o cancelamento é o 110001.** O 110301 dos outros DF-e não existe na NF-e: a NT 2026.006 v1.02,
  §5 (p. 10), manda usar o evento genérico "Cancelamento de Evento" (NT 2026.011 v1.00, §2.32, p. 52 e 53), com o
  `nSeqEvento` e o protocolo do evento cancelado. Os dois vão à **SVRS**, não à UF da chave (NT 2026.011, §2.1, p. 7, e
  P23-30, 1356); sem a linha da SVRS na tabela de endereços, `TRANSMISSAO_NAO_DISPONIVEL`.
- **Os dois pacotes oficiais divergem sobre o 110001.** O `e110001_v1.00.xsd` do PL_010h_v1.03 lista o 110300 em
  `tpEventoAut`; o do PL 010i e a lista da regra P23-10 (NT 2026.011, 215) não. Vale o do 010h, que é o pacote da NT que
  manda cancelar assim. Os arquivos em `nfe-evento-1.00/` são os bytes desse pacote. Se a SVRS recusar com 215, a recusa
  chega ao cliente como rejeição do evento, e a vinculação continua registrada. Conferir em homologação.
- **136 vale como registro** no 110300 e no 110001: é evento registrado sem vínculo com a NF-e (MOC 7.0, Visão Geral,
  §5.8.5), e a SVRS pode não ter a nota de outra UF. Exige a mesma prova do 135 (chave, tipo, sequência, ambiente,
  protocolo e `procEventoNFe` no XSD).
- **573 não é aceite.** O evento fica em `situacao_incerta` até a reconsulta achar a prova. A consulta usada é a da UF da
  nota (`consSitNFe`), e nenhuma fonte diz que ela lista os eventos da SVRS: pode não achar um evento que existe, e o
  `nao_registrado` deste evento quer dizer "a UF não o lista". Pedir de novo com a mesma `idempotencia` usa a mesma
  sequência e o mesmo `Id`, e o autorizador responde 573 em vez de registrar em dobro.
- **Valor líquido (NT 2026.008 v1.02).** `vUnComLiq` e `vProdLiq` são opcionais. Conferidas: I11c-20 (1279, só `finNFe` 1,
  tolerância de R$ 0,01), 1282 e 1283 (total). Não conferidas, por serem "implementação futura": I11c-10 (1278), VB01-10 e
  VB01-20.
- **Simples no IBS/CBS (NT 2026.005 v1.01).** A tabela CRT x `tpRegimeIBSCBS` x grupos (§2.3, p. 6) é a mesma da NT do
  CT-e, e agora mora em `app/rtc/simples.py`, lida pelos dois. O efeito difere: o CT-e tem rejeição para cada linha (1090 a
  1107); a NF-e não tem nenhuma. Por isso a NF-e recusa só o que a tabela manda **não** informar (e `tpRegimeIBSCBS` fora do
  CRT, §2.1, p. 5; `cAtivSN` fora do Simples, I17d, p. 8; `gTribSN` com CST 620 e MEI com IBSCBS, p. 7). A falta de
  `gTribSN`, `cAtivSN` ou `tpRegimeIBSCBS` passa, porque o autorizador a aceita. CRT 3 sem regime e com `gTribSN` não está
  na tabela: fica com o autorizador.
- **CBS zerada do CRT 2 sem o regime regular, só desde 2027.** A NT da NF-e não dá a data; a do CT-e (2026.005, §6, regra
  06), com a mesma tabela, dá 2027. Emissão de 2026 não é recusada.
- **Totais do Simples.** W59h-10 (1275), W59h-20 (1276), W59i-10 (1277) e W59j-10 (1284) saem como `TOTAL_DIVERGENTE`.
- **Hash de idempotência.** Os campos novos, quando ausentes, não entram no hash: o pedido gravado antes deste lote e
  repetido agora devolve o mesmo documento (`app/contrato_v2/numeracao.py`).
- **Adiamento da CBS/IBS.** Nada aqui escolhe regime: os dois continuam decididos pela data do fato gerador, onde já estavam.


## 2026-12-25 — Frete, seguro e outras despesas por item na NF-e e na NFC-e da v1; base do ICMS e totais

- **Defeito.** `/v1/nfe/emitir`, `/v1/nfe/gerar` e as rotas da NFC-e punham `frete`, `seguro` e `outras_despesas` só no
  `ICMSTot`, sem `vFrete`, `vSeg` ou `vOutro` em item nenhum. Contraria o MOC 7.0, Anexo I, p. 121: W08-10 (535), W09-10
  (536) e W15-10 (604). O XSD não confere soma, e os testes só olhavam o total.
- **Correção, sem rateio.** Os três campos passam a existir no item, e o total é a soma deles. Só no total: com um item, vai
  para ele; com vários, `REGRA_LEIAUTE`. Nos dois lugares e diferentes, `TOTAL_DIVERGENTE`. Zero no total é o mesmo que
  omitido, como já era na impressão da `Idempotency-Key`.
- **A aplicação das três regras é facultativa** ("Facul." na coluna do MOC): uma UF pode ter autorizado nota com o valor só no
  total. O pedido assim, com vários itens, passa a ser recusado também nela. A nota já gravada não muda.
- **`ICMSTot/vBC` saía sempre 0,00**, com os itens mostrando base: rejeição 531 (p. 120, facultativa). Achado pelo teste novo e corrigido: é a
  soma do `vBC` dos itens.
- **Fração de centavo.** `desconto` e `valor_icms` com mais de duas casas eram arredondados no item e somados sem
  arredondar no total. Agora o total soma o que o item mostra.
- **Base do ICMS (CST 00).** O motor escrevia `vBC` = `vProd`. Com acréscimo no item vale a LC 87/1996, art. 13, § 1º, II
  (`sources/oficiais/motor-tributario-2026-12-13/lcp87-1996-compilado.htm`): integram a base o seguro e as demais
  importâncias cobradas (alínea a) e o frete, "caso o transporte seja efetuado pelo próprio remetente ou por sua conta e
  ordem" (alínea b), que é `modFrete` 0 e 3. Nesses itens, `valor_icms` que não é base x alíquota, com um centavo de
  tolerância, é `TRIBUTO_INCONSISTENTE` (N17-10, 528). O motor não calcula o ICMS: confere o informado. Item sem acréscimo não
  mudou, nem na base nem na conferência.
- **Desconto fora da base (regra decidida em 2026-12-26).** A base é `vProd` - `vDesc` + acréscimos. O `vDesc` da nota já reduz o
  `vNF`, logo é incondicional, e a mesma alínea a só manda integrar o **condicionado**; é a conta que o motor tributário já
  fazia (`app/tributario/regimes.py`). Sem campo novo: desconto condicionado não se informa em `desconto`. A conferência do
  `valor_icms` passa a valer também para item só com desconto, e a mensagem mostra a base esperada. Quem informava o ICMS sobre
  o valor bruto recebe 422.
- **PIS e COFINS.** As Leis 10.637/2002 e 10.833/2003 (art. 1º, § 3º, V, a) e 9.718/1998 (art. 3º, § 2º, I), no mesmo diretório,
  excluem o desconto incondicional: o `vBC` do PIS passa a ser `vProd` - `vDesc`. O valor continua zero, porque a v1 sai com
  alíquota zero, e a v1 não escreve o grupo COFINS. **Pendente:** frete, seguro e outras despesas na base do PIS, que não
  entraram; o motor tributário os soma, e a v1 teria de receber a alíquota para isso ter efeito.
- **NFC-e.** A da v1 sai sempre com `indPres` 1, então `modFrete` diferente de 9 é a X02-10 (753, obrigatória, p. 123): agora é
  recusada antes de gastar número, com ou sem frete. Seguro e outras despesas não têm regra que os vede e seguem como na NF-e.
- **`cst` do item (2026-12-26).** A v1 aceitava qualquer texto e emitia sempre `ICMS00`: operação isenta, com ST ou do Simples
  saía como tributada integralmente. Diferente de `00` agora é 422, com o caminho do `/v2`.
- **CRT 1 ou 4 com CST 00: não é recusado na v1.** A regra é a N12-20 (590), **facultativa** no MOC 7.0, Anexo I, p. 99, e na NT
  2024.001 v1.20, p. 12: quem decide é a UF. A v1 não tem CSOSN; optante do Simples deve usar o `/v2`.
- **Valor que o leiaute não comporta (2026-12-26).** Total de `frete`, `seguro` ou `outras_despesas` com mais de duas casas era
  arredondado em silêncio, e `1e40` derrubava o pedido com erro interno. Agora é 422, pelos tipos do XSD 4.00 (`TDec_1302`,
  `TDec_1104v`, `TDec_1110v`).
- **Recusas novas e a `Idempotency-Key`.** As de `cst`, base e casas decimais são feitas ao montar a nota, depois da busca pela
  chave: a repetição de um pedido antigo, que hoje seria recusado, devolve o documento gravado.
- **Teste da classe toda:** `tests/test_nfe_totais_dos_itens.py` soma os itens do XML assinado e compara com cada campo do
  `ICMSTot`, na v1 e no `/v2`, nos dois modelos, com pedidos aleatórios. No `/v2` nada divergiu.
