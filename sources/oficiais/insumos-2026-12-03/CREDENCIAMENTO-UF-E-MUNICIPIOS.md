# Credenciamento por UF e NFS-e por município — levantamento de 2026-12-03

Pesquisa de claude com 4 pesquisadores em paralelo, só em fontes oficiais. Não houve login nem envio de formulário.
"NÃO CONFIRMADO" quer dizer que só existe fonte privada. "não encontrado" quer dizer que a fonte oficial não foi
achada ou não abriu. **Antes de usar como regra de produto, confira de novo cada célula.**

## Princípio
- **A plataforma não se credencia.** Quem se credencia é a **empresa emitente** (o cliente), por CNPJ, IE e certificado.
- A exceção são **3 UFs que exigem cadastro do SOFTWARE ou do desenvolvedor**:
  - **PR**: cadastro do sistema emissor na Receita Estadual (NPF 063/2012), para NF-e, NFC-e e CT-e;
  - **SC**: NFC-e por PAF-NFC-e homologado por órgão técnico, com desenvolvedor credenciado (Ato DIAT 54/2026 e 56/2026) e AUPD (Ato DIAT 33/2023);
  - **PA**: "Cadastro de Software NFC-e".
  Essas três precisam de uma ação **da DZ23 como software house**.
- **Recusam expressamente** exigência de software: SP (Portaria CAT 162/08), BA, TO e MS.

## Resumo por tipo de credenciamento da NF-e
| Situação | UFs |
|---|---|
| **Automático ou de ofício** (basta IE e certificado; pode depender do CNAE) | AC, AM, BA, ES, MT (obrigados), PI, SP (exceto MEI), TO (CNAE obrigado) |
| **Autoatendimento imediato** (um clique no portal) | MA, MG (SIARE), RO, GO (portal de credenciamento) |
| **Requerimento com análise ou etapas** | CE, DF, MS, PE (10 testes), PR (UPD), RN, RS (até 2 dias úteis) |
| **Não confirmado** | AL, AP, PA, PB, RJ, RR, SC, SE |

Os "10 estados que não precisam de cadastro" correspondem ao grupo automático: em 8 UFs a empresa com IE ativa já
está habilitada. **Ainda assim, homologação, CSC da NFC-e e CT-e costumam pedir uma ação no portal.**

## Tabela completa por UF

### GO (verificado antes, páginas oficiais da Secretaria da Economia)
| UF | NF-e | Homologação | NFC-e/CSC | CT-e/MDF-e | Software | Autorizador | Fontes |
|---|---|---|---|---|---|---|---|
| GO | IE + e-CNPJ + DT-e + credenciamento em https://nfeweb.sefaz.go.gov.br/nfeweb/sites/credenciamento/principal | hipótese: o mesmo credenciamento vale | NFC-e vem junto com a NF-e; CSC em https://nfe.sefaz.go.gov.br/nfeweb/jsp/SelecionarAmbienteCSC.jsf | CT-e exige CNAE de transporte; MDF-e automático para quem emite NF-e/CT-e | não encontrado | SEFAZ-GO | https://goias.gov.br/economia/nf-e-nota-fiscal-eletronica/ |

### AC, AL, AP, AM, BA, CE, DF
| UF | NF-e | Homologação | NFC-e/CSC | CT-e/MDF-e | Software | Autorizador | Fontes |
|---|---|---|---|---|---|---|---|
| AC | Automático (de ofício) para a maioria; requerimento + DAE R$ 12,42 só para não obrigados, produtor rural e MEI | não encontrado | não encontrado | não encontrado | não encontrado | SVRS | https://www.ac.gov.br/servico/credenciamento-de-nf-e |
| AL | NÃO CONFIRMADO (pista: post no Instagram diz que é automático) | não encontrado | NFC-e de ofício (IN SEF 23/2017, com CACEAL ativo); sistema em https://nfce.sefaz.al.gov.br/ | não encontrado | não encontrado | SVRS | http://gcs.sefaz.al.gov.br/sfz-gcs-web/documentos/visualizarDocumento.action?key=TvZE%2Fk53KqM%3D |
| AP | não encontrado | não encontrado | NFC-e: indício de requerimento no SATE (menu "Credenciamento"); CSC no Sefazvirtual | não encontrado | não encontrado | SVRS | https://sefaz.portal.ap.gov.br/pergunta |
| AM | Automático: dispensado desde 09/06/2012, credencia na 1ª transmissão (erro 203 → setor de cadastro) | portal próprio; credenciamento separado não encontrado | NFC-e sem processo; CSC no DT-e https://online.sefaz.am.gov.br/inicioDte.asp | não encontrado | não encontrado | SEFAZ-AM | https://sistemas.sefaz.am.gov.br/nfeweb/portal/avisocredenciamento.html ; https://portalnfce.sefaz.am.gov.br/empresario/como-aderir-a-nfc-e/ |
| BA | Automático: todos os cadastrados estão habilitados (exceções: MEI, produtor rural, substituto tributário, unidade auxiliar) | mesmo acesso | CSC em nfe.sefaz.ba.gov.br (área logada); homologação em hnfe | não encontrado | NÃO exige ("a SEFAZ não credencia… fornecedor") | SEFAZ-BA | https://www.sefaz.ba.gov.br/docs/inspetoria-eletronica/icms/nfe_manual_v19.pdf |
| CE | Requerimento online com certificado: http://nfe.sefaz.ce.gov.br/pages/credenciamento.jsf | credenciamento separado: http://nfeh.sefaz.ce.gov.br/pages/credenciamento.jsf | NFC-e: credenciamento próprio; CSC em https://nfe.sefaz.ce.gov.br/ccc2-web/pages/csc/csc.jsf | CT-e: requerimento, com homologação separada | não encontrado | SVRS | http://nfe.sefaz.ce.gov.br/pages/web_services.jsf |
| DF | Requerimento online por estabelecimento e por tipo de documento (Portaria 387/2019), liberado em até 1 dia | mesma opção | NFC-e: requerimento; CSC na área restrita | CT-e: requerimento, com filtro por atividade | não encontrado | SVRS | https://www.receita.fazenda.df.gov.br/aplicacoes/CartaServicos/servico.cfm?codTipoPessoa=7&codServico=773&codSubCategoria=218 |

### ES, MA, MT, MS, MG, PA, PB
| UF | NF-e | Homologação | NFC-e/CSC | CT-e/MDF-e | Software | Autorizador | Fontes |
|---|---|---|---|---|---|---|---|
| ES | Automático: na abertura da IE, conforme o CNAE, com aviso pelo DT-e | automática junto com a produção | automático; URL do CSC não encontrada | automático por CNAE (CT-e depende de CNAE de transporte); MDF-e não encontrado | não encontrado | SVRS | https://sefaz.es.gov.br/Noticia/novo-sistema-automatiza-e-simplifica-processo-de-credenciamento-de-contribuintes |
| MA | Autoatendimento no SEFAZNET (Credenciamento > modelo 55 > Credenciar), sem análise | NÃO CONFIRMADO | pelo SEFAZNET; URL do CSC não encontrada | CT-e NÃO CONFIRMADO; MDF-e não encontrado | não encontrado | SVAN | https://portal-sgc.sefaz.ma.gov.br/portal/pesquisa?texto=NFC-e |
| MT | De ofício para obrigados; MEI e microprodutor fazem credenciamento voluntário no Sefaz Digital (norma de 2008 revogada; conferir RICMS vigente) | não confirmado | NFC-e de ofício (RICMS art. 346 §1º); URL do CSC não encontrada | CT-e: requerimento pelo contabilista; MDF-e automático para quem emite NF-e/CT-e | não encontrado | SEFAZ-MT | https://www5.sefaz.mt.gov.br/-/obrigatoriedade-e-requisitos |
| MS | Requerimento online: https://www.dfe.ms.gov.br/nfe-credenciamento/ | separado e prévio; produção só depois de 1 autorização, 1 cancelamento e 1 inutilização em homologação | NFC-e: credenciamento próprio; CSC em https://ww2.dfe.ms.gov.br/csc/ | CT-e OS tem credenciamento próprio; CT-e 57 e MDF-e não encontrados | NÃO (aceita sistema próprio) | SEFAZ-MS | https://www.sefaz.ms.gov.br/documentos-fiscais-eletronicos/nfc-e/ |
| MG | Requerimento no SIARE, liberado na hora | separada: homologação imediata, produção 2 h depois, pedida no SIARE | mesmo serviço; o CSC aparece na confirmação | CT-e e CT-e OS por requerimento; MDF-e sem credenciamento específico | não mencionado | SEF-MG | https://www.mg.gov.br/servico/credenciar-junto-sef-como-emissor-de-documentos-fiscais-eletronicos-nf-e-nfc-e-bp-e-ct-e-e-ct-e-os |
| PA | não encontrado (portal fora do ar) | não encontrado | não encontrado | não encontrado | **SIM para NFC-e** ("Cadastro de Software NFC-e" nos tutoriais oficiais) | SVRS | https://antigo.sefa.pa.gov.br/index.php/orientacoes/manual-de-atendimento/1012-tutoriais |
| PB | não confirmado | não encontrado | NFC-e: requerimento no SERvirtual, liberado no mesmo dia; CSC em https://www.sefaz.pb.gov.br/servirtual/documentos-fiscais/nfc-e/gerar-csc | CT-e por formulário; CT-e OS automático; MDF-e automático para quem emite NF-e/CT-e | não encontrado | SVRS | https://www.sefaz.pb.gov.br/servirtual/credenciamento/formulario |

### PR, PE, PI, RJ, RN, RS
| UF | NF-e | Homologação | NFC-e/CSC | CT-e/MDF-e | Software | Autorizador | Fontes |
|---|---|---|---|---|---|---|---|
| PR | Requerimento no Receita/PR + testes + declaração de conformidade + pedido de uso no UPD (NPF 101/2014, NPF 020/2011) | automática, de ofício | NFC-e: pedido de uso do emissor no Receita/PR; CSC no Portal Receita/PR (NPF 100/2014) | CT-e: homologação de ofício só com CNAE de transporte de carga, produção por requerimento; MDF-e não encontrado | **SIM**: o fornecedor cadastra o sistema na Receita Estadual (NPF 063/2012) | SEFAZ-PR | https://sped.fazenda.pr.gov.br/NFe/Pagina/Regras-de-Credenciamento |
| PE | Requerimento no e-Fisco (código 39); produção só depois de pelo menos 10 notas de teste | pedido separado (código 38), deferido automaticamente | NFC-e: códigos 83/84, deferidos na hora; CSC no e-Fisco (máx. 2 por ambiente) | CT-e: requerimento (códigos 61/62) com 10 testes; MDF-e não encontrado | não encontrado | SEFAZ-PE | https://www.sefaz.pe.gov.br/Servicos/nota-fiscal-eletronica/Paginas/credenciamento-de-contribuintes.aspx |
| PI | Automático por CNAE (carta de serviços); RICMS 2023 ainda fala em credenciamento prévio (divergência) | não encontrado | automática; CSC no SIAT (siatweb.sefaz.pi.gov.br) | CT-e automático por atividade; MDF-e automático para emissor de NF-e/CT-e | não encontrado | SVRS | siatweb.sefaz.pi.gov.br/portal-carta-servico/servico/20 |
| RJ | NÃO CONFIRMADO (portal bloqueou acesso automatizado; fonte privada diz que é de ofício) | NÃO CONFIRMADO | NÃO CONFIRMADO; CSC no Portal DF-e portal.fazenda.rj.gov.br/dfe/ | não encontrado | não encontrado | SVRS | — |
| RN | Requerimento pela UVT (uvt.sefaz.rn.gov.br) | não encontrado | credenciamento NF-e + habilitação especial NFC-e pela UVT | MDF-e exige credenciamento de NF-e ou CT-e; CT-e não confirmado | não exige para NF-e (só para ECF/PAF) | SVRS | https://www.sefaz.rn.gov.br/postagem/nfe-credenciamento/ |
| RS | Requerimento no e-CAC (https://www.sefaz.rs.gov.br/NFE/NFE-CRE.aspx), até 2 dias úteis | separada (testes, emissão simultânea, produção) | CSC no e-CAC (https://www.sefaz.rs.gov.br/NFCE/NFC-TOK-MAN.aspx) | CT-e: requerimento (serviço 1729); MDF-e sem credenciamento (toda IE ativa já emite) | não encontrado | SEFAZ-RS | https://www.fazenda.rs.gov.br/servicos-a-empresas/servicos?servico=1721 |

### RO, RR, SC, SP, SE, TO
| UF | NF-e | Homologação | NFC-e/CSC | CT-e/MDF-e | Software | Autorizador | Fontes |
|---|---|---|---|---|---|---|---|
| RO | Requerimento obrigatório antes de emitir, na Agência Virtual ("Credenciamento Emissor NF-e"), imediato (Dec. 22.721/2018, Anexo XIII, art. 85) | não encontrado | NFC-e: credenciamento próprio na Agência Virtual; URL do CSC não encontrada | CT-e e CT-e OS: requerimento; MDF-e não encontrado | não encontrado | SVRS | https://agenciavirtual.sefin.ro.gov.br/credenciamento-emissor-nf-e+663da114ee982159b74fd430 |
| RR | NÃO CONFIRMADO (fonte privada aponta formulário de credenciamento no site da SEFAZ-RR) | não encontrado | remete ao portal NFC-e da SVRS | remete aos portais da SVRS | não encontrado | SVRS | https://www.sefaz.rr.gov.br |
| SC | Credenciamento exigido (RICMS/SC, Anexo 11); suspenso se não cadastrar o DTEC em 60 dias | não encontrado | NFC-e: credenciamento concedido pelo desenvolvedor do PAF-NFC-e; CSC em tributario.sef.sc.gov.br/tax.NET/Sat.Dfe.NFCe.Web/GestaoDeCscs.aspx | previstos no Anexo 11; forma de obter não confirmada | **SIM para NFC-e**: desenvolvedor credenciado e PAF-NFC-e homologado por OTH (Ato DIAT 54/2026 e 56/2026); AUPD (Ato DIAT 33/2023) | SVRS | https://www.sef.sc.gov.br/saiba-mais/nfc-e-nota-fiscal-de-consumidor-eletronica ; https://legislacao.sef.sc.gov.br/html/regulamentos/icms/ricms_01_11.htm |
| SP | Automático (de ofício), exceto MEI (credenciamento voluntário em nfe.fazenda.sp.gov.br/CredenciamentoVoluntario) | credenciamento SEPARADO: homologacao.nfe.fazenda.sp.gov.br/CredenciamentoVoluntario/ | NFC-e: credenciamento próprio; CSC no menu "Gerenciar Cód Segurança"; NFC-e obrigatória no varejo desde 01/01/2026 | CT-e: requerimento (Portaria CAT 55/2009); MDF-e não encontrado | NÃO (Portaria CAT 162/08, art. 9º, §1º) | SEFAZ-SP | https://portal.fazenda.sp.gov.br/servicos/nfe/Paginas/PaginaGuiaDoUsuario.aspx |
| SE | NÃO CONFIRMADO (fontes privadas: credenciamento prévio, voluntário ou de ofício, RICMS art. 328-B) | não encontrado | NÃO CONFIRMADO | não encontrado | não encontrado | SVRS | portais da SEFAZ-SE fora do ar nas tentativas |
| TO | Automático conforme CNAE obrigado; os demais fazem requerimento (Termo de Credenciamento em apps.sefaz.to.gov.br/tcredpro) | mesmo credenciamento (FAQ item 35) | mesmo Termo; CSC em sefaz.to.gov.br/nfce2/login.jsf | Termo de Credenciamento; CT-e OS exige CNAE específico | NÃO ("não exigência de homologação de hardware ou software") | SVRS | https://www.to.gov.br/sefaz/nf-e/4pt97m1bcq33 |

## Lacunas para conferir de novo (portal fora do ar ou bloqueado)
- **RJ**: tudo. O portal bloqueou acesso automatizado; abrir o Portal DF-e manualmente.
- **SE** e **RR**: credenciamento de NF-e.
- **AL**, **AP** e **PB**: regra de NF-e.
- **PA**: NF-e, CT-e e CSC.
- **SC**: se a AUPD vale para NF-e modelo 55.
- **MT**: a norma de credenciamento de ofício vigente, porque a portaria de 2008 foi revogada.
- Em **PI** a carta de serviços e o RICMS divergem.
- CT-e e MDF-e ficaram em aberto em várias UFs.

## NFS-e por município (planilha oficial gov.br de 24/11/2026)
Arquivo: `nfse-nacional/municipios-aderentes-20261124.xlsx`; resumo em `nfse-nacional/municipios-nfse-resumo.csv`.

| Situação | Municípios | População |
|---|---|---|
| Conveniado e usa o **Emissor Nacional** (uma integração só: a API nacional) | 3.550 | 63,8% |
| Conveniado ao Ambiente Nacional, mas **sem Emissor Nacional** (sistema próprio da prefeitura) | 1.995 | 36,1% |
| Convênio não ativo | 26 | 0,1% |

- **Capitais no Emissor Nacional:** Rio Branco, Manaus, Brasília, Vitória, Goiânia, São Luís, BH, Cuiabá, Recife,
  Curitiba, Rio de Janeiro, Natal, Boa Vista, Porto Alegre, Florianópolis e São Paulo.
- **Capitais com sistema próprio:** Maceió, Macapá, Salvador, Fortaleza, Campo Grande, Belém, João Pessoa,
  Teresina, Porto Velho, Aracaju e Palmas.
- **Prioridade de drivers municipais (F9), pelas maiores populações sem Emissor Nacional:** Fortaleza, Salvador,
  Belém, Guarulhos, Campinas, Maceió, Campo Grande, Teresina, João Pessoa, Duque de Caxias, São Bernardo do Campo,
  Sorocaba, Osasco, Ribeirão Preto, Jaboatão, Feira de Santana, Aracaju, Campos dos Goytacazes, Porto Velho e
  Vila Velha.
- **Hipótese a confirmar por município:** "sem Emissor Nacional" significaria que a emissão é obrigatoriamente
  pelo sistema da prefeitura, que depois compartilha a nota com o ADN.

## Responsável técnico e CSRT (o que é da DZ23 como software house), levantado em 2026-12-03
- **Grupo `infRespTec`** (CNPJ, contato, e-mail e telefone da software house): vai em **toda** NF-e, NFC-e, CT-e e
  MDF-e. Não exige cadastro, só informar. Já era validado em produção desde 03/06/2019 em **AM, MS, PE, PR, SC e TO**
  (NT 2018.005 v1.52, em `nfe/notas-tecnicas/`).
- **CSRT** (Código de Segurança do Responsável Técnico): fica "a critério da UF". **Quem pede é a software house**, na
  página da SEFAZ de cada UF que o exige, com no máximo 5 CSRT válidos por UF. O `hashCSRT` é calculado com SHA-1 e
  base64 sobre o CSRT concatenado com a chave de acesso.
  - **PR: OBRIGATÓRIO na NF-e em produção desde 01/04/2026** (Boletim SEFAZ-PR nº 005/2026,
    http://boletim.fazenda.pr.gov.br/boletins/item/2026/5, que remete à NPF 063/2012). A NT 2018.005 citava
    23/02/2026; vale a data do boletim, que é mais recente. Sem CSRT, a NF-e do PR é **rejeitada**.
  - **SC**: pista em fonte privada de que o CSRT foi exigido e depois revogado por Ato DIAT. **NÃO CONFIRMADO.**
  - **Demais UFs**: nenhuma exigência oficial encontrada. Na NT a validação aparece como "implementação futura".
  - **CT-e e MDF-e**: os leiautes oficiais têm `idCSRT` e `hashCSRT` com rejeições (CT-e 868; MDF-e 721), sempre com a
    observação "implementação a critério da UF". Não foi identificada nenhuma UF que já exija.
- **Para o produto:**
  - implementar `infRespTec` e o cálculo do `hashCSRT` para todos os modelos;
  - guardar o CSRT da DZ23 por UF no cofre (é segredo da software house, nunca do cliente);
  - tratar as rejeições 972 a 978 (NF-e), 868 (CT-e) e 721 (MDF-e).
