# Dependências do dono — o que só você pode fornecer

> Regra (A7): falta de credencial **bloqueia apenas a célula afetada**. O código e os testes do que é
> possível sem ela continuam. Este documento é a lista viva; cada item diz o que destrava, o que fica
> bloqueado enquanto isso e qual fase é afetada.
>
> **Nunca** registre aqui senha, chave privada, CSC ou token — apenas o nome do item e o estado.

## 0. Decisões já tomadas — não são mais dependência

**MFA e RBAC foram aprovados como requisitos obrigatórios** (Adendo F7 do proprietário, 2026-12-04) e saíram desta
lista. A decisão e o escopo estão na **ADR-014** (`docs/DECISOES.md`). A implementação é nossa, sem nova autorização;
o que resta aqui são credenciais e habilitações externas.

## 0.1 O que **não** é dependência sua (revisado em 2026-12-04)

- **Procuração eletrônica da NFS-e**: o Guia oficial v1.4 (seção 11.1.1) documenta a procuração e o uso por API.
  Documentação suficiente existe; o que falta é **implementação**, não insumo. O código numérico `00233` citado por
  você **não aparece** no guia — foi registrado como informação do proprietário e precisa de confirmação em documento
  que o exiba antes de virar constante no código (A4).
- **MFA e RBAC**: requisitos aprovados (ADR-014/015), implementação nossa.
- **NFCom/NF3e**: MOCs e pacotes de schema já estão em `sources/`; a F18 é trabalho de implementação, não bloqueio.

## 1. Credenciais e habilitações

| # | Dependência | O que destrava | O que fica bloqueado | Fase |
|---|---|---|---|---|
| D1 | ~~Certificado A1~~ — **resolvido em 2026-12-04**: há **dois certificados (PF e PJ) na máquina**, disponíveis para teste até o estágio final. **Envio de nota NÃO autorizado.** | testes de assinatura, mTLS e cadeia; todos os estágios **antes** da transmissão | `HOMOLOGATED` (que exige protocolo real) | — |
| D2 | **Credenciamento NF-e/CT-e/MDF-e** na SEFAZ da UF | transmissão real | `HOMOLOGATED` de NF-e (55), CT-e (57), MDF-e (58) | F1, F2, F4, F5 |
| D3 | **CSC / `idToken`** da NFC-e | QR Code e autorização | NFC-e em homologação; geração/Qr Code pode ser implementada e testada com CSC de teste | F3 |
| D4 | **Contrato/credencial municipal** de NFS-e (ABRASF e outros) | driver municipal | NFS-e municipal além do padrão nacional; as três células "NFS-e municipal por padrão" (driver municipal específico: emissão, consulta, cancelamento) ficam `NOT_STARTED` até o dono indicar o município **e** haver padrão documentado dele. Goiânia é aderente ao Emissor Nacional e não ganha driver ABRASF sem confirmação (missão V7, E13) | F9 |
| D5 | **Gateway de cobrança** (escolha comercial) | planos e cobrança | F14 só planeja; nada integra | F14 |
| D29 | **Contrato/credencial da NFS-e de Goiânia** (ABRASF 2.04) | emissão e consulta municipais reais | `HOMOLOGATED` de NFS-e de Goiânia | F9 |
| D30 | **Contrato da API Integra Contador (SERPRO)** (detalhado em D33 a D38, seção 1.2 ao fim deste arquivo) | consulta de procurações por serviço (`PROCURACOES` / `OBTERPROCURACAO41`, documentado em `sources/oficiais/integra-contador-2026-12-13/`) | representação por procuração automatizada; hoje só implementável o que a NFS-e nacional já expõe | F10 |
| D31 | **Swagger oficial da API de contribuintes do ADN** (`https://adn.producaorestrita.nfse.gov.br/contribuintes/docs/index.html`, com o JSON da especificação). O `/docs` só abre com certificado de cliente ICP-Brasil; baixar a documentação **não** transmite documento. Alternativa: documento oficial com o corpo da resposta de `GET /contribuintes/DFe/{NSU}`. Junto, a **documentação oficial da API do DANFSe** (endereço completo de `GET /danfse/{chaveAcesso}`): o manual do ADN v2.1, seção 1.5.2, dá só a rota relativa, e a consulta fica desligada até lá | corpo JSON da distribuição (lote, item, XML compactado, último e maior NSU) e o parâmetro de lote, sem os quais a regra de espera não tem dado | NFS-e tomada em `/v2/recebidos` (célula "NFS-e tomada via ADN"); o que já tem fonte está em `sources/oficiais/adn-distribuicao-2026-12-13/` e no `nao_encontrado` REQ-19 do manifesto | E12 |
| D32 | **Autorização para rodar teste diferencial com biblioteca de terceiro** (aceite E11 (e) da V7: `tributos-br/MotorTributarioNet`, .NET). Seria baixado do repositório público do projeto, rodado só nesta máquina, sem rede nem dado real, contra os mesmos casos do motor (≥ 200 por regime: ICMS, ICMS-ST, FCP, DIFAL, IPI, PIS, COFINS, ISS, IBS e CBS), para comparar valor e base e explicar cada divergência. Pedido em 2026-12-14 (ADR-019); nada foi baixado nem executado | o aceite E11 (e) e uma contraprova de cálculo independente do autor | aceite E11 (e) fica pendente (`AUTORIZACAO_DO_DONO`); as células do motor seguem com a prova atual (conta à mão no docstring e emissão pelo `/v2` no XSD) | E11 |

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
| D6 | **Autorização escrita para `tpAmb=1`**, por emitente e por operação | primeira emissão real em produção | A6: sem isso, a flag fica desligada e a célula não passa de `TESTED_INTEGRATION`. NFS-e nacional: o que ter, decidir e desfazer está em [`NFSE-PRODUCAO-CHECKLIST.md`](NFSE-PRODUCAO-CHECKLIST.md) |
| D7 | **Autorização para publicar no PyPI** | release do pacote `notasbr` | o job pausa no environment `pypi` esperando aprovação |
| D8 | **Proteção de branch no `main`** | impede merge sem check | issue #52; se o nome do check divergir, trava todos os merges |
| D9 | **Pentest externo** (opcional, recomendado) | evidência independente | F16 recomenda; não bloqueia o restante |

## 3. Fontes oficiais (dependência de pesquisa, não de pessoa)

| # | Fonte | O que destrava | Estado |
|---|---|---|---|
| D10 | ~~Pacote oficial da reforma tributária para NF-e/NFC-e~~ **RESOLVIDO em 2026-12-03**: pacote **010h v1.03** (52.038 B, `bcbf6b27…`) traz `gIBSCBS`, `gIBS`, `gCBS`, `gIBSSN` e `gIBSCBSMono` em `DFeTiposBasicos_v1.00.xsd`; também a NT 2025.002 v1.53 e a LC 214/2025 | F6 | desbloqueado |
| D11 | ~~Manuais de contingência e de NFC-e (QR Code, SVC)~~ **RESOLVIDO em 2026-12-03**: MOC 7.0 completo (visão geral + Anexos I a IV), DANFE NFC-e e QR Code v6.0, contingência offline v2.0, SVC-AN e SVC-RS, manual de contingência, todos com hash no manifesto | F3, F5 | desbloqueado |
| D12 | Contratos/URLs municipais de NFS-e | F9 | depende de D4. No ABRASF 2.04 genérico isto também é o que falta para `HOMOLOGATED` de transmissão, autorização síncrona e assíncrona, consulta, cancelamento e lote (`CONTRATO_MUNICIPAL`); contingência por RPS (prazo e circulação do RPS são do município) e representação em PDF (o manual 2.04 não define leiaute de impressão) esperam o contrato de cada prefeitura |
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
  `FONTE_OFICIAL_INDISPONIVEL`, `CONTRATO_SERPRO` ou `AUTORIZACAO_DO_DONO`.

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
| D27-A | **WSDL oficial do `NFeDistribuicaoDFe`** (ou captura dele feita em máquina com saída liberada) | confirmar namespace, operação, `SOAPAction` e SOAP 1.2 como **contrato oficial** | os hosts do AN (`hom` e `www1`) respondem **403** a cliente automatizado; `www.nfe.fazenda.gov.br` responde 404. Ver `docs/INVESTIGACAO-WSDL-DFE.md` |
| D27-B | — (concluído) cliente SOAP implementado com o contrato corroborado por NFePHP e Zeus DFe.NET | — | `app/nfe/dfe_servico.py`; falta só a confirmação oficial (D27-A) |
| D27-C | — (concluído) testes locais com transporte falso, docZip com teto e controle de NSU | — | `tests/test_nfe_dfe_servico.py`, `tests/test_nfe_dfe.py` |
| D27-D | **certificado A1 ICP-Brasil do emitente** + uma execução autorizada em homologação do AN | validar o contrato de verdade e registrar protocolo | não há A1 no ambiente (inventário de `*.pfx`/`*.p12` só achou CAs de desenvolvimento); homologação exige A6 do dono |
| D28 | — **(resolvido em 2026-12-03)** schema do EPEC (`e110140`) obtido do portal oficial | — | `sources/oficiais/insumos-2026-12-03/schemas-portal/Evento_EPEC_v1.01.zip` (sha256 `b41ad266…`), instalado em `src/notasbr/schemas/nfe-epec-1.00/`; `app/nfe/epec.py` monta, assina e valida no XSD |
|---|---|
| 2026-12-02 | documento criado no F0; D6–D9 separadas de credenciais (são autorizações) |

## DZ23 como software house: PR, SC e PA (levantamento de 2026-12-03)

**A plataforma não se credencia.** Quem se credencia é a **empresa emitente**, por CNPJ, IE e certificado. A
exceção são **três UFs que exigem cadastro do SOFTWARE ou do desenvolvedor** — e aí a ação é da **DZ23**:

| UF | Exigência | Base oficial | Efeito se faltar | Quem faz |
|---|---|---|---|---|
| **PR** | **CSRT** da DZ23, guardado no cofre por UF (até 5 por UF) | Boletim SEFAZ-PR nº 005/2026, que remete à NPF 063/2012 | **NF-e do PR é REJEITADA** — obrigatório em produção desde **01/04/2026** | DZ23 |
| **PR** | Cadastro do **sistema emissor** na Receita Estadual (NPF 063/2012), para NF-e, NFC-e e CT-e | NPF 063/2012 | NF-e/NFC-e/CT-e do PR não homologam | DZ23 |
| **SC** | **PAF-NFC-e homologado por órgão técnico** + desenvolvedor credenciado (Ato DIAT 54/2026 e 56/2026) + AUPD (Ato DIAT 33/2023) | Atos DIAT citados | NFC-e de SC não homologa | DZ23 |
| **PA** | **Cadastro de Software NFC-e** na SEFAZ-PA | portal da SEFAZ-PA | NFC-e do PA não homologa | DZ23 |

O que **não** muda: o credenciamento do emitente continua por CNPJ em todas as UFs. Cadastro de software house
**não substitui** o do cliente.

**CSRT — o que é e o que ainda falta decidir**
- o `hashCSRT` é **SHA-1 + base64** sobre o CSRT concatenado com a chave de acesso;
- o CSRT é **segredo da software house**, nunca do cliente: vai no cofre, por UF;
- **SC**: fonte privada diz que o CSRT foi exigido e depois revogado por Ato DIAT — **NÃO CONFIRMADO**, conferir
  antes de implementar;
- **demais UFs**: nenhuma exigência oficial encontrada; CT-e/MDF-e têm `idCSRT`/`hashCSRT` no leiaute "a critério
  da UF" (rejeições CT-e 868 e MDF-e 721).

**`infRespTec` (motor, sem depender do dono além dos dados)**: o grupo vai em **toda** NF-e, NFC-e, CT-e e MDF-e e
**não exige cadastro** — basta informar CNPJ, contato, e-mail e telefone da software house. Falta o dono fornecer
esses dados de contato (D23).

| Código | O que o dono precisa entregar | Destrava |
|---|---|---|
| **D23** | **Dados de contato da DZ23** para `infRespTec` (CNPJ já conhecido; falta nome do contato, e-mail e telefone) | `infRespTec` em todos os modelos |
| **D24** | **CSRT do PR** (pedido pela DZ23 no portal da SEFAZ-PR) | NF-e do PR em produção |
| **D25** | **Homologação PAF-NFC-e em SC** + credenciamento de desenvolvedor e AUPD | NFC-e de SC |
| **D26** | **Cadastro de Software NFC-e no PA** | NFC-e do PA |

Onde isso aparece no produto:
- `data/ufs-credenciamento.json` traz PR, SC e PA com `exige_cadastro_software: true` e o passo a passo que o
  onboarding mostra (com a marca de que a **ação é da DZ23**, não do cliente);
- `app/cadastro/credenciamento.py` expõe `exige_acao_da_software_house` e mantém `ufs_conferidas()` só com GO:
  requisito conhecido **não** é o mesmo que credenciamento confirmado;
- a matriz mantém `CREDENCIAMENTO` como dependência dessas células, e a página de cobertura (F25) não anuncia
  PR, SC ou PA como prontos.

Onde o dono entrega, quando tiver (ADR 0016, sem mudar código):
- **D23**: `PUT /v1/me/responsavel-tecnico` com CNPJ, contato, e-mail e telefone — o grupo passa a sair em toda
  NF-e/NFC-e do tenant (a NFC-e offline do `/v1/nfce/gerar`, o CT-e e o MDF-e ainda não);
- **D24**: `PUT /v1/me/responsavel-tecnico/csrt` com `uf: "PR"`, o `idCSRT` e o CSRT — vai selado para o cofre e
  nunca volta; até 5 por UF;
- **D25/D26**: continuam ação externa; o `GET /v2/preflight` mostra a NFC-e de SC (D25) como `falta` e o PA como
  `pendente_confirmacao_oficial` até a fonte confirmar.

## 1.1 Autorização de uso dos certificados (2026-12-04)

O proprietário informou que há **dois certificados A1 (pessoa física e pessoa jurídica) instalados na máquina** e que
eles podem ser usados **para teste até o estágio final**, com uma condição explícita:

> **Não enviar nenhuma nota. Não estou autorizado a enviar; estou autorizado a testar até o estágio final sem envio.**

O que isso muda e o que **não** muda:

| Item | Antes | Agora |
|---|---|---|
| Assinatura XML, cadeia, validade, mTLS (handshake) | bloqueado por falta de A1 | **testável localmente** |
| Transmissão (NF-e/CT-e/MDF-e/NFS-e), EPEC, manifestação real | bloqueado por A1 | continua **vedado** — agora por **autorização**, não por material |
| Células da matriz | `CERTIFICADO_A1` | **`AUTORIZACAO_DO_DONO`** (o que falta é autorização) |
| `HOMOLOGATED` | — | **inalcançável sem protocolo** — e protocolo exige envio (A5) |

Consequência registrada: nenhuma célula passa a `HOMOLOGATED` por causa do certificado. O certificado remove o
bloqueio de **teste**, não o de **envio**. Relatório e notas seguem dizendo homologação 2/10.

## 1.2 Integra Contador (Serpro): o que só o dono destrava (Emenda 02, 2026-12-13)

Nada foi contratado nem chamado. Fontes oficiais em `sources/oficiais/integra-contador-2026-12-13/`, registradas no
manifesto (`F-IC-*`). Desde 2026-12-15 o conector e o PGDAS-D existem e passam contra o simulador em processo
(`ambiente=simulacao`): as células do PGDAS-D e do conector da matriz estão `IMPLEMENTED · TESTED_INTEGRATION`, ainda
com `CONTRATO_SERPRO`, porque nenhuma chamada real foi feita. No segundo lote entraram, do mesmo jeito, o regime de
apuração, a DEFIS, o preflight de procuração (`OBTERPROCURACAO41`), o Autentica Procurador, o `X-Request-Tag` e o teto
e orçamento por tenant (D37). Os demais serviços com página seguem `NOT_STARTED` com `CONTRATO_SERPRO`; os sem
página, `FONTE_OFICIAL_INDISPONIVEL` com o documento que falta na nota da célula.

Onde o dono entrega, quando tiver (sem mudar código):
- **D33-D35**: `PUT /v1/me/integra-contador/credencial` com o CNPJ do contratante, consumer key e consumer secret
  (seladas no cofre, nunca devolvidas) e o e-CNPJ do contratante ativo em `POST /v1/me/certificados`;
- o operador habilita o modelo `integra-contador` em `PUT /v1/admin/tenants/{id}/producao` e a chave do dono
  ganha o escopo `producao`;
- **D37**: `PUT /v1/me/integra-contador/limites` com a janela (dia ou mês), o teto de requisições, o orçamento em
  centavos e o percentual do aviso; sem isso, produção não faz nenhuma chamada. O consumo da janela está em
  `GET /v1/integra-contador/consumo`;
- **D36**: procuração no e-CAC por contribuinte (o motor confere antes de cada serviço) ou, para procurador, o termo
  de autorização assinado em `POST /v1/integra-contador/procuradores/termo`;
- **D38**: só com a autorização escrita, o operador liga `INTEGRA_CONTADOR_TRANSMISSAO_HABILITADA=true`.

| # | Dependência | Fonte oficial | O que destrava | O que fica bloqueado |
|---|---|---|---|---|
| D33 | **Contratar o Integra Contador na Loja Serpro e aceitar o contrato** (e-CNPJ do contratante, fluxo online "Quero contratar"). Cobrança pós-paga por consumo, sem taxa de instalação, cancelamento a qualquer momento | `F-IC-COMO-CONTRATAR`, `F-IC-LOJA-PRODUTO` | acesso à Área do Cliente com as chaves em até 10 minutos | todo o domínio; o texto do contrato não é público antes do aceite (`nao_encontrado`) |
| D34 | **Confirmar a gratuidade do PGDAS-D** (informada pelo dono, jan/2027): comprovante oficial (comunicado, ofício ou tabela de preços nova) ou aceitar o preço da tabela vigente | `F-IC-LOJA-PRODUTO`, `F-IC-FAQ`, `F-IC-CODIGOS-RETORNO`; `nao_encontrado` EMENDA-02 | decidir se as leituras do PGDAS-D entram no custo por requisição | estimativa de custo da conferência prévia × Receita |
| D35 | **Consumer key e consumer secret** do contrato (Área do Cliente, `cliente.serpro.gov.br`) e **e-CNPJ A1 do contratante** (o mesmo da contratação; a autenticação confere o CNPJ do certificado com o do pedido) | `F-IC-DOC-PAGINAS-20261213` (guia rápido), `F-IC-FAQ` (erro 403 ICGERENCIADOR-016) | token Bearer e jwt_token; vão para o cofre do tenant, nunca para Git, log ou subagente | qualquer chamada real |
| D36 | **Procuração eletrônica no e-CAC**, por contribuinte e por serviço (códigos na tabela Serviços x Procuração: PGDAS-D e DEFIS 00146, DCTFWeb 00103, Caixa Postal 00006, DTE 00050, Pagamentos 00004, SITFIS 00002, Regime 00060, parcelamentos 00076, 00188 e outros) quando o autor do pedido não é o próprio contribuinte; ou termo de autorização XML assinado pelo procurador (Autentica Procurador) | `F-IC-SERVICOS-X-PROCURACOES`, `F-IC-DOC-PAGINAS-20261213` (Autentica Procurador) | acesso a dados de terceiros; sem ela o retorno é 403, que a Loja cobra | atender cliente por procuração |
| D37 | **Aprovação do gasto por requisição**, com teto e janela, antes de qualquer chamada cobrada: Consulta de R$ 0,24 a R$ 0,06, Emissão de R$ 0,32 a R$ 0,08, Declaração de R$ 0,40 a R$ 0,12 por requisição, conforme a faixa de consumo; 200, 202 e 403 são cobrados, `/Apoiar` e `/Monitorar` não | `F-IC-LOJA-PRODUTO`, `F-IC-CODIGOS-RETORNO`, `F-IC-FAQ` | primeira chamada real | teste real, preflight por procuração e leitura em lote |
| D38 | **Autorização escrita para transmitir declaração** (PGDAS-D, DEFIS, DASN-SIMEI, regime de apuração, DCTFWeb, MIT), por CNPJ e ambiente: é ato oficial perante a Receita e a Emenda 02 só a libera depois de leitura e guia provadas | Emenda 02 §1 item 4 e §2 item 6; catálogo (`F-IC-CATALOGO`, tipo Declarar) | células de transmissão | transmissão |

Notas que valem para qualquer chamada futura (da documentação oficial, `F-IC-TIMEOUT`): o `504` é estado
indeterminado (a Receita pode ter concluído); não reenviar transmissão sem consultar antes.

O desenho do conector está em `docs/adr/0042-conector-integra-contador.md`.
