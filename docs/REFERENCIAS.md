# Referências verificadas e etiquetas de confiança

Etiquetas usadas em todo o projeto:

- **[CONFIRMADO]** — verificado em arquivo local desta máquina, com caminho:linha.
- **[INFERIDO]** — inferência razoável a partir de padrão observado; não é contrato oficial.
- **[A VALIDAR]** — depende de documentação oficial ou de homologação que não posso executar aqui.

Nada neste documento foi obtido por acesso à internet. As fontes são os 7 pacotes
de referência que o solicitante anexou em `C:\Users\lmpra\Downloads` e a
documentação pública de conhecimento geral, marcada como tal.

## Pacotes de referência analisados

| Pacote | Natureza real observada |
|---|---|
| `OpenAC.Net.NFSe.Nacional-main` | Biblioteca C# (258 arquivos `.cs`, 35 `.xsd`) para o padrão nacional |
| `calculadora-rtc-regime-regular-main` | Aplicação Java (654 `.java`) da calculadora RTC |
| `notaas-danfse-main` | Gerador DANFSe v2 em TypeScript (parser + builder) |
| `rfb-cnpj-master` | Pipeline Python sobre dados abertos da RFB |
| `emissor-nfse-main` | Emissor NFS-e em TypeScript |
| `emissor-em-planilha-main` | Emissor por planilha (Python + React) |
| `nota-aberta-main` | Emissor NFS-e em Python |

---

## 1. NFS-e Nacional — endpoints

Fonte: `OpenAC.Net.NFSe.Nacional-main/src/OpenAC.Net.NFSe.Nacional/Webservice/Nacional/NacionalWebservice.cs`

Os caminhos abaixo são **concatenados a uma URL base que vem de configuração**
(`ServiceInfo[ambiente][TipoUrl]`), não do código. Ou seja: a própria biblioteca de
referência trata a URL base como dado de configuração — o que sustenta a exigência
de isolar base URL e contratos em um adapter.

| Operação | Rota | Etiqueta |
|---|---|---|
| Enviar DPS | `POST {base}/nfse` | [CONFIRMADO] |
| Consultar chave da DPS | `GET {base}/dps/{id}` | [CONFIRMADO] |
| DPS existe | `HEAD {base}/dps/{id}` | [CONFIRMADO] |
| Consultar NFS-e por chave | `GET {base}/NFSe/{chave}/Eventos` | [CONFIRMADO] |
| Enviar evento | `POST {base}/nfse/{chave}/eventos` | [CONFIRMADO] |
| Consultar evento | `GET {base}/nfse/{chave}/eventos/{tipoEvento}/{nSeqEvento}` | [CONFIRMADO] |
| Distribuição por NSU | `GET {base}/DFe/{nsu}` | [CONFIRMADO] |
| DANFSe por chave | `GET {base}/danfse/{chave}` | [CONFIRMADO] quanto à rota existir na lib; ver conflito abaixo |

**Conflito a resolver antes da Fase 4.** O briefing afirma que a API nacional de PDF
foi suspensa e que a geração local do DANFSe é obrigatória. A biblioteca de
referência **ainda implementa** `DownloadDANFSeAsync` chamando `{base}/danfse/{chave}`.
Não é possível decidir, sem acesso à documentação oficial, se a rota está
descontinuada ou se apenas foi desencorajada. Decisão deste projeto: **gerar o
DANFSe localmente** (o briefing é explícito) e **não** depender dessa rota. A rota
fica registrada aqui como [A VALIDAR].

Inconsistência de caixa observada no próprio código de referência:
`{base}/NFSe/{chave}/Eventos` (maiúsculas) para consulta por chave, mas
`{base}/nfse/{chave}/eventos` (minúsculas) para envio de evento. Tratar como
[A VALIDAR] até teste em homologação; o adapter deve permitir ajustar por ambiente.

**URL base:** [A VALIDAR]. Não está no código-fonte analisado — vem de
configuração carregada em runtime. Qualquer valor que eu escrevesse seria invenção.

## 2. DPS — identificador e schemas

Fonte: mesma biblioteca; comentário em `ConsultaChaveDpsAsync`.

O `Id` da DPS tem **45 posições**, exatamente:

```
DPS(3) + município IBGE(7) + tipo de inscrição(1) + CPF/CNPJ(14) + série(5) + número(15)
```

[CONFIRMADO] no código de referência. Consequência de projeto: a NFS-e nacional
**não** usa a chave de 44 dígitos da NF-e/CT-e. O pacote `notasbr` já existente
recusa qualquer chave que não tenha 44 dígitos — comportamento correto, e por isso
NFS-e é um módulo de tipo próprio.

Schemas XSD presentes no pacote (v1.00 e v1.01):

`DPS`, `NFSe`, `evento`, `pedRegEvento`, `tiposComplexos`, `tiposEventos`,
`tiposSimples`, `CNC`, `tiposCnc`, além de `xmldsig-core-schema.xsd` e dos
municipais `ISSNet_v1.01.xsd` / `schema_v101-ISSNet.xsd`.

[CONFIRMADO] quanto à existência dos arquivos. [A VALIDAR] quanto a qual versão
está vigente para emissão hoje — o pacote traz v1.00 e v1.01 lado a lado.

## 3. DANFSe v2.0 — layout

Fonte: `notaas-danfse-main/src/types.ts`.

O cabeçalho do arquivo declara: "Mapeamento 1:1 dos campos da Nota Técnica nº 008 —
SE/CGNFS-e **v1.01 (30/06/2026)**".

| Item | Etiqueta |
|---|---|
| Existência de layout DANFSe v2 com suporte IBS/CBS | [CONFIRMADO] no pacote de referência |
| Versão da NT é **v1.01, 30/06/2026** | [CONFIRMADO] no pacote |
| O briefing cita **v1.02, 14/07/2026** | [A VALIDAR] — divergência não resolvida |
| Documento é organizado em seções (§3 cabeçalho, etc.) | [CONFIRMADO] |

**Divergência declarada, não silenciada:** o briefing pede implementar a NT 008 v1.02
de 14/07/2026; a única referência local implementa v1.01 de 30/06/2026. Vou
implementar contra o contrato que consigo verificar (v1.01) e registrar a versão
como parâmetro explícito no gerador, de modo que a migração para v1.02 seja troca
de template, não reescrita. Precisa de validação humana qual versão vale.

**Atualização de 2026-12-14 (NT 008 v1.03, fonte `F-NFSE-NT008-V1.03`):** a NT 008 está na versão 1.03
(02/12/2026). Conferida contra o gerador e o oráculo: (a) o cabeçalho passa a "DANFSe v2.1" (item 2.4.3) —
ajustado em `app/danfse/render.py`; (b) os campos novos do DANFSe Padrão são os do Simples Nacional
(`regApIBSCBSSN`, `cAtvSN`, bloco 2.1.11 com `vReceitaBrutaSN` e `gTribSN`), ausentes do XSD v1.02 — dependem da
Release 4 (ADR 0017); (c) o DANFSe Especial (seção 3, fatos geradores 99.02 a 99.05) é layout novo que o gerador
oficial fixado no oráculo (`calculadora-rtc-gerador-danfse` tag 1.0.0, 22/10/2026, única tag em 14/12/2026) não
implementa: sem oráculo, fica pendente. Nota 99.0x continua saindo no DANFSe Padrão.

**Atualização de 2026-12-27 (NT 008 v1.03.01, fonte `F-NFSE-NT008-V1.03.01`, de 15/12/2026):** substitui a 1.03. A única mudança de
conteúdo é a fórmula do Total de Ajustes (Deduções/Reduções) do ISSQN: `vAjusteBCISSQN` + `vCalcAjusteBCISSQN` (item 2.4.5,
página 20), aplicada em `app/danfse/parser.py`. O texto acima sobre a 1.03 continua valendo.

### 3.1 Oráculos do DANFSe (2026-12-12)

Dois geradores de terceiros conferem o nosso DANFSe no CI, sobre as mesmas fixtures
sintéticas (`tests/fixtures/danfse_oracle.xml`, leiaute da NT 009, e
`tests/fixtures/danfse_oracle_pre_nt009.xml`, leiaute anterior). As duas **validam no XSD
do próprio leiaute** (`src/notasbr/schemas/nfse-1.01/` e
`sources/oficiais/esquemas-xsd-v1.01-20260209.zip`); o teste confere, e confere também
que cada uma é recusada pelo XSD do outro leiaute.

| Oráculo | Fonte fixada | Licença | Onde roda |
|---|---|---|---|
| `@notaas/danfse-viewer` (TypeScript) | npm `1.0.13`, `tests/danfse_oracle/package-lock.json` | MIT | job `danfse-oracle` |
| Gerador oficial da Receita (Go) | `github.com/ReceitaFederal/calculadora-rtc-gerador-danfse`, commit `8d79e6b2f7fad6375340afcb51c85ed370c64a14` (tag 1.0.0, 22/10/2026) | MIT (Copyright 2026 Receita Federal do Brasil) | job `testes`, Go 1.27.4 |

**Como o oficial roda.** `scripts/oraculo_danfse_oficial.py` busca o commit fixado
(`git fetch --depth 1 <url> <sha>`, confere o HEAD), copia o nosso extrator
(`tests/danfse_oracle_oficial/extrator/main.go`) para dentro do checkout e compila com
`go build -trimpath -mod=readonly`, `GOTOOLCHAIN=local`. O extrator chama o preparador e o
apresentador oficiais (sem rede, sem variável de ambiente; o catálogo de municípios é
embutido) e imprime o `DocumentoDanfse` em JSON — o contrato que o renderizador oficial
desenha — e grava o PDF oficial. Nenhum script do repositório da Receita é executado.
`tests/test_danfse_oraculo_oficial.py` compara campo a campo; só é pulado quando `go` não
existe, e no CI (`CI=true`) reprova se o binário não foi construído.

**O que se compara.** Valores fiscais, não pixels, e **todo** campo que o oficial
imprime: cabeçalho (município emissor e UF, tipo de ambiente), identificação (chave,
QR code da consulta pública, número, datas, DPS, tipo de emitente), as quatro partes —
prestador, tomador, destinatário e intermediário — com documento, IM, telefone, nome,
município/UF, código IBGE/CEP, endereço e e-mail, e Simples Nacional (opção e regime de
apuração) do prestador; serviço (código nacional e municipal, NBS, local da prestação
por extenso, descrição do código de tributação, descrição); ISSQN (incidência por
extenso, regime especial, imunidade, suspensão e processo, benefício municipal e seu
valor, deduções, base, alíquota aplicada, valor); federais (retenções, PIS/COFINS
próprios e tipo de retenção); IBS/CBS (indicador de operação, localidade de incidência,
base, alíquotas, reduções, alíquotas efetivas, valores por esfera, CBS); totais e
informações complementares (itens rotulados da NT 008 e a linha da Lei 12.741/2012).
Formatação (máscara, `R$`, data `DD/MM/AAAA`) é normalizada antes de comparar o que o
parser leu, e exigida igual à do oficial no texto do nosso PDF. Os
códigos (cStat, ambGer, tpAmb, tpEmit, opSimpNac,
regApTribSN, tribISSQN, regEspTrib, tpImunidade, tpSusp, tpBM, tpRetISSQN,
tpRetPisCofins, finNFSe) são conferidos contra a descrição oficial pela tabela da NT 008, e saem no nosso PDF com a
descrição do Anexo I v1.02 (`app/danfse/apresentacao.py`).
Nome e UF de município saem do código IBGE pela tabela oficial já versionada
(`data/ibge_municipios.json`), como a NT 008 manda ("utilizar a descrição destes
códigos"); o município do cabeçalho é `xLocEmi`. Além de comparar o valor lido, o teste
exige que cada valor comparado **apareça no texto do nosso PDF**. Todo campo do documento
oficial está classificado no teste; campo novo no oficial reprova até ser classificado, e
não há mais lista de campos não impressos.

**Divergências encontradas na primeira execução (todas do nosso gerador, corrigidas com
teste vermelho antes):** o parser lia caminhos que não existem no XSD 1.01.

| Divergência | Correção em `app/danfse/parser.py` |
|---|---|
| Bloco IBS/CBS inteiro vazio ("NÃO INFORMADO") numa nota com IBS/CBS | valores em `infNFSe/IBSCBS/valores` e `totCIBS`; CST/cClassTrib em `DPS/infDPS/IBSCBS/valores/trib` (NT 009) ou `trib/gIBSCBS` (anterior) |
| Endereço do prestador vazio | `emit/enderNac` (o emitente não tem `end`) |
| Base do ISSQN, ISSQN apurado e total de retenções vazios | `infNFSe/valores/vBC`, `vISSQN`, `vTotalRet`; "ISSQN apurado" passa a ser impresso |
| Alíquota vazia quando a DPS não informa `pAliq` | prevalece `infNFSe/valores/pAliqAplic` |
| Líquido + IBS/CBS vazio | `totCIBS/vTotNF` |
| IM e telefone do tomador vazios | `toma/IM`, `toma/fone` |
| `finNFSe` ausente no leiaute anterior à NT 009 | `DPS/infDPS/IBSCBS/finNFSe` |

O mock da SEFIN (`app/nfse/adapter.py`) passou a montar o XML nos mesmos caminhos.

**Divergências que ficam, com motivo (listadas no teste, sem xfail nem skip):**

- **Limitação do oficial (commit fixado):** ele lê `finNFSe`, `CST`/`cClassTrib`, o
  destinatário (`IBSCBS/dest`) e as deduções (`vDedRed/vDR`) só nos caminhos anteriores à
  NT 009, que moveu os três primeiros para `infDPS` e trocou `vDedRed` por `vAjusteBC`. Num
  XML da NT 009 ele imprime vazio ou "-". O teste exige isso nessa fixture (a correção dele
  vira falha aqui), exige que o nosso leia o valor, e compara na fixture do leiaute
  anterior (`LIMITACOES_DO_OFICIAL`).
- **Limitação do oficial nas informações complementares:** `xOutInf` ("Inf. A. T. Mun.")
  fica em `infNFSe/xOutInf` no XSD; o oficial procura em `serv/infoCompl` e nunca mostra.
  `gItemPed` traz até 99 `xItemPed`; o oficial fica só com o último. O nosso imprime os
  dois; o teste item a item exige exatamente essa diferença. O rótulo da obra no oficial é o
  anterior ("Cod. Obra:"); a NT 008 v1.03.01 (página 23, nota 9) pede "Inf. Obra - Cód. Obra:".
- **Escolha nossa:** "Total IBS/CBS" e "Exclusões/Reduções da BC" são somas que o oficial
  calcula; o nosso não recalcula nada (o XML prevalece) e imprime as parcelas.
- **PIS, COFINS e CSLL retidos:** com `tpRetPisCofins = 1`, a NT 008 v1.03.01 (2.4.5, página 20)
  manda somar `vRetCSLL`, `vPis` e `vCofins` em "Contribuições sociais - retidas" e zerar o
  débito de apuração própria; nos demais valores, cada campo sai com o próprio valor. O
  nosso faz como o oficial, e o teste exige o mesmo total. Destinatário igual ao tomador
  também roda, e os dois imprimem só a mensagem da nota 3.
- **Diferença mantida:** com `indTotTrib` (nenhum valor de tributos aproximados) o oficial
  imprime "R$ 0,00"; o nosso imprime traço (NT 008 v1.03.01, nota 14). O teste roda o oficial
  sobre uma variante da fixture e exige a diferença.
- **Não coberto (nem pelo oficial):** endereço no exterior (`endExt`: `xCidade`,
  `cEndPost`), que a NT 008 manda imprimir no lugar de município e CEP; a regra da nota 7
  (PIS/COFINS só até a competência de 2026), que o nosso aplica com a transição de 01 e
  02/2027 (`docs/DECISOES.md`, 2026-12-26). O percentual do Simples (`pTotTribSN`) sai com a frase da nota 12 da v1.03
  ("Alíquota no Simples Nacional: %"), que a v1.02 do oficial não tem.

**NT 008.** O repositório oficial traz `docs/nt-008-se-cgnfse-danfse-20260714-v1-02.pdf` e
cita a v1.02 no código: é evidência de que o gerador oficial segue a v1.02 de 14/07/2026
(a divergência v1.01 × v1.02 da tabela acima continua aberta para o nosso leiaute).

## 4. Reforma Tributária — calculadora RTC

Fonte: `calculadora-rtc-regime-regular-main`.

Estrutura observada: aplicação Java com `TributacaoRegularInput`,
`NfseBaseCalculoInput`, `BaseCalculoUnificadaNfseInput`, `CbsIbsOutput`,
`AliquotasNominaisInput`, `RegimeApuracaoIbsCbsSN`, `GrupoMonofasiaOutput`,
`DiferimentoDomain`, `TributacaoCompraGovernamentalDomain`.

`CbsIbsOutput` expõe: `aliquota`, `baseCalculo`, `quantidade`,
`tributoCalculado`, `tributoDevido`, `grupoReducao`, `tributacaoRegular`,
`compraGovernamental`, `grupoDiferimento`, `grupoMonofasia`.

[CONFIRMADO]: a calculadora recebe base e alíquota como entrada e devolve tributo
calculado/devido — ela **não cria alíquota**. Isso confirma a premissa do briefing
e define o desenho: alíquota é dado de entrada por competência, nunca constante
escondida no código.

[CONFIRMADO]: alíquotas de referência 2026 de CBS 0,9% e IBS 0,1% — **premissa do
briefing**, não verificada em fonte oficial nesta execução. Implementar como
*dado de configuração versionado por competência*, com a origem declarada, para que
mudar a alíquota não exija mudar código.

Portar a lógica Java inteira está fora do escopo da Fase 3: o alvo é a aritmética
do regime regular para NFS-e, com os parâmetros explícitos e testada contra casos
calculados à mão.

## 5. CNPJ — dados abertos

Fonte: `rfb-cnpj-master/src/rfb_cnpj/` (módulos `empresa.py`, `estabelecimento.py`,
`socio.py`, `cnae.py`, `municipio.py`, `natureza.py`, `qualificacao.py`,
`pais.py`, `motivo_cadastral.py`, `dados_simples.py`), mais `download.py` e
`convert.py`.

[CONFIRMADO]: existe um pipeline que baixa e converte os dados abertos da RFB em
base consultável, com tabelas de domínio (CNAE, natureza jurídica, qualificação,
motivo cadastral, país, município). Isso valida o desenho de **fallback local**
para quando a cota da API Serpro acabar.

[CONFIRMADO]: a API Serpro tem cota e limite de requisições — é premissa do
briefing e o pacote de referência existe justamente porque a consulta online não
escala. Cache agressivo não é otimização opcional, é requisito.

[CONFIRMADO]: CNPJ alfanumérico entra em vigor em julho/2026 — premissa do
briefing. Consequência de código: a validação não pode assumir `isdigit()`.
O `notasbr.cadastros` atual usa `\D` (remove não-dígitos) e **rejeitaria** um CNPJ
alfanumérico. Isso é uma dívida técnica registrada, a corrigir na Fase 3.

## 6. O que NÃO foi verificado

- Nenhuma chamada real a SEFIN, ADN, prefeitura ou Serpro foi feita.
- Nenhum certificado A1 real foi usado.
- Não há acesso à documentação oficial da NT 008 nem ao manual do contribuinte.
- Não confirmei qual versão de XSD (v1.00 ou v1.01) está aceita hoje em produção.
- Não confirmei a lista de municípios com `aderenteEmissorNacional = 1`; a premissa
  fica como [A VALIDAR] e o adapter precisa aceitar as duas rotas.


---

## 7. Contrato confirmado da API real (atualização)

Esta seção corrige a seção 1 com dados mais precisos, obtidos de uma segunda
implementação de referência em **Python**: `emissor-em-planilha-main`
(`backend/src/emissor/nfse/constants.py` e `client.py`). É a fonte usada pelo
adapter do serviço. As URLs base **estão no código** dessa implementação, ao
contrário da biblioteca C#.

### 7.1 URLs base — [CONFIRMADO] no arquivo de referência

| Ambiente | SEFIN | ADN |
|---|---|---|
| Produção (`tpAmb=1`) | `https://sefin.nfse.gov.br/SefinNacional` | `https://adn.nfse.gov.br` |
| Homologação / Produção Restrita (`tpAmb=2`) | `https://sefin.producaorestrita.nfse.gov.br/SefinNacional` | `https://adn.producaorestrita.nfse.gov.br` |

Consulta pública de uma NFS-e: `https://www.nfse.gov.br/ConsultaPublica/?tpc=1&chave={chave}`

Namespace do XML: `http://www.sped.fazenda.gov.br/nfse`. Versão do leiaute: `1.01`.

**Autenticação: mTLS com certificado A1.** Não há token, API key nem OAuth. Sem
certificado válido o aperto de mão TLS falha — e isso precisa ser classificado
como erro de autenticação, não como "serviço fora do ar".

### 7.2 Rotas e payloads — [CONFIRMADO] no cliente de referência

| Operação | Chamada | Corpo enviado | Campos lidos na resposta |
|---|---|---|---|
| Emitir NFS-e | `POST {sefin}/nfse` | `{"dpsXmlGZipB64": gzip+b64}` | `chaveAcesso`, `nfseXmlGZipB64`, `idDps`, `dataHoraProcessamento`, `alertas` |
| Consultar DPS | `GET {sefin}/dps/{id}` | — | `chaveAcesso`; **404 = não existe** |
| Consultar NFS-e | `GET {sefin}/nfse/{chave}` | — | idem emissão |
| Registrar evento | `POST {sefin}/nfse/{chave}/eventos` | `{"pedidoRegistroEventoXmlGZipB64": gzip+b64}` | `eventoXmlGZipB64`, `dataHoraProcessamento` |
| Consultar evento | `GET {sefin}/nfse/{chave}/eventos/{tipo}/{nSeq}` | — | `eventoXmlGZipB64`; 404 = não existe |
| Distribuição por NSU | `GET {adn}/contribuintes/DFe/{nsu}?lote=true` | — | `StatusProcessamento`, `LoteDFe[]`, `Alertas`, `Erros` |
| Eventos de uma NFS-e | `GET {adn}/contribuintes/NFSe/{chave}/Eventos` | — | idem |
| Alíquota do município | `GET {adn}/parametrizacao/{municipio}/{servico}/{competencia}/aliquota` | — | alíquota cadastrada |

Itens de `LoteDFe`: `NSU`, `ChaveAcesso`, `TipoDocumento`, `TipoEvento`,
`ArquivoXml` (gzip+b64), `DataHoraGeracao`.

### 7.3 Detalhes operacionais que evitam erro em produção

- **O ADN responde 400/404 com corpo normal.** Quem decide é
  `StatusProcessamento` (`DOCUMENTOS_LOCALIZADOS`, `NENHUM_DOCUMENTO_LOCALIZADO`,
  `REJEICAO`). Tratar HTTP 404 do ADN como "falhou" é bug.
- **Série da DPS por API: 1 a 49999.** Fora da faixa → rejeição **E0010**.
- **Município precisa ter cadastrado o serviço** no Sistema Nacional, senão a DPS
  é recusada com **E0312**. A consulta de alíquota permite prever essa recusa.
- **A Produção Restrita tem cadastro de contribuintes próprio** (CNC), mantido
  por poucas prefeituras. Recusas sobre inscrição municipal, estabelecimento ou
  situação do CNPJ podem ser artefato do ambiente de teste e não ocorrer em
  produção. O sistema anexa esse aviso ao erro, para o usuário não caçar defeito
  inexistente.
- **Timeout depois do envio é ambíguo**, não é falha: a nota pode ter sido
  gerada. A consulta por `GET /dps/{id}` antes de reenviar é obrigatória — sem
  isso, a retentativa gera documento duplicado.
- **Código do serviço na rota de parametrização tem 9 dígitos**
  (`cTribNac` de 6 + `.000`). Com 6 dígitos o ADN responde 400. O formato foi
  descoberto por tentativa, segundo a referência.

### 7.4 Janela de leiaute (NT 009) — o dado mais perigoso de errar

[CONFIRMADO] na referência, citando comunicado do CGNFS-e de 20/10/2026;
[A VALIDAR] contra o comunicado oficial.

| Ambiente | Até 30/11/2026 | A partir de 01/12/2026 |
|---|---|---|
| Produção | leiaute anterior (`v1_01`) | NT 009 (`v1_01_nt009`) |
| Homologação | NT 009 | NT 009 |

A NT 009 acrescenta `finNFSe` em `infDPS`, `CST`/`cClassTrib` em
`IBSCBS/valores/trib` e `vAjusteBC`. Na data desta análise (25/11/2026) a
produção ainda usa o leiaute anterior e a homologação já usa o novo — ou seja,
gerar DPS para homologação sem a NT 009 é recusa garantida.

O adapter expõe `leiaute(ambiente, quando)` para que a escolha seja explícita e
testável em vez de depender do relógio.

### 7.5 O que continua [A VALIDAR]

- Nada disso foi exercitado contra a SEFIN real: não há certificado A1 nem
  credenciamento neste ambiente.
- A rota de parametrização não tem documentação oficial publicada, segundo a
  própria referência.
- A lista de municípios aderentes ao padrão nacional não foi verificada.
- A taxonomia de erros (`E0010`, `E0312`) vem da referência, não do manual.

### 7.6 Assinatura XMLDSig e Id da DPS — [CONFIRMADO] na referência

Fonte: `emissor-em-planilha-main/backend/src/emissor/nfse/signer.py` e `dps_builder.py`.

| Item | Valor | Etiqueta |
|---|---|---|
| Modo | enveloped, sobre o elemento `infDPS` | [CONFIRMADO] |
| Assinatura | RSA-SHA256 | [CONFIRMADO] |
| Digest | SHA-256 | [CONFIRMADO] |
| Canonicalização | **C14N exclusiva** (`xml-exc-c14n`) | [CONFIRMADO] |
| `Reference/@URI` | `#` + `Id` do `infDPS` | [CONFIRMADO] |
| Prefixo de namespace na `Signature` | **proibido** — SEFIN recusa (E1228) | [CONFIRMADO] |

Se a homologação recusar a assinatura, a referência orienta trocar a
canonicalização para C14N 1.0 (`xml-c14n`) **antes** de suspeitar da chave. Está
implementado como parâmetro (`c14n`) no assinador.

Formato do `Id` da DPS (45 posições):

```
DPS + cMun(7) + tpInsc(1) + inscrição(14) + série(5) + nDPS(15)
```

`tpInsc`: 1 = CPF, 2 = CNPJ. Exemplo gerado por este projeto:

```
DPS355030821122233300018100001000000000000001
```

Estrutura de `infDPS`, na ordem em que a SEFIN espera:

`tpAmb`, `dhEmi`, `verAplic`, `serie`, `nDPS`, `dCompet`, `tpEmit`,
[`finNFSe` — só na NT 009], `cLocEmi`, `prest`, [`toma`], [`interm`], `serv`,
`valores`, [`IBSCBS`].

### 7.7 O que a DPS NÃO carrega — correção de premissa

**A DPS não leva alíquotas nem valores de IBS/CBS.** Ela declara apenas
`cIndOp`, `CST`, `cClassTrib`, `indDest` (e o `dest` quando aplicável); a SEFIN
calcula os tributos e devolve os valores em `infNFSe/IBSCBS`.

Consequência de arquitetura: o motor tributário serve para **simulação,
conferência e apuração**, não para preencher o XML enviado. Qualquer tentativa de
enviar `pIBSUF`/`pCBS` na DPS seria rejeitada e, pior, indicaria desenho errado.

---

## 8. Fontes públicas de CNPJ — verificado por chamada real

Diferente do resto deste documento: aqui as fontes foram **exercitadas de verdade**
nesta máquina, em 25/11/2026. Não é leitura de código, é resposta HTTP.

| Fonte | Autenticação | Resultado observado |
|---|---|---|
| `https://brasilapi.com.br/api/cnpj/v1/{cnpj}` | nenhuma | **HTTP 200 em ~0,37 s** |
| `https://minhareceita.org/{cnpj}` | nenhuma | **HTTP 200 em ~0,39 s** |
| Serpro (`gateway.apiserpro.serpro.gov.br`) | token (cota) | não exercitado — [A VALIDAR] |

Campos devolvidos pela BrasilAPI (Petrobras, 33.000.167/0001-01): `razao_social`,
`nome_fantasia`, `descricao_situacao_cadastral`, `uf`, `municipio`,
`codigo_municipio_ibge`, `cnae_fiscal`, `cnae_fiscal_descricao`,
`natureza_juridica`, `data_inicio_atividade`, `opcao_pelo_simples`,
`opcao_pelo_mei`, `email`, `ddd_telefone_1`.

### Achado que muda o desenho: CNPJ alfanumérico

`GET /api/cnpj/v1/12ABC34501DE35` → **HTTP 404** com
`{"message":"CNPJ 12.ABC.345/01DE-35 não encontrado.","type":"not_found"}`.

Ou seja: **as fontes públicas ainda não cobrem CNPJ alfanumérico** (vigente para
novas inscrições desde julho/2026). Consequência obrigatória no código: "não
encontrado" não pode ser apresentado como "CNPJ inválido". O serviço devolve 404
com a explicação de que a fonte pode não cobrir o formato novo.

### Regras de degradação implementadas

- Cache em Redis com TTL de 24 h para acerto e 5 min para "não encontrado".
- Cache fora do ar **não** derruba a consulta: apenas segue sem cache.
- Falha da primeira fonte cai para a próxima; se todas caírem, a resposta é
  `503 transitório`, nunca `500` nem "inválido".
- CNPJ inválido é barrado **antes** de gastar cota de qualquer fonte.

## 9. Motor IBS/CBS — regra confirmada na calculadora oficial

Fonte: `calculadora-rtc-regime-regular-main`, pacote `br.gov.serpro.rtc`,
classe `NfseBaseCalculoInput`.

Parcelas de entrada **[CONFIRMADO]**: `anoFatoGerador`, `valorServico`,
`descontoIncondicional`, `vCalcReeRepRes`, `vCalcDedRedIBSCBS`, `iss`, `pis`,
`cofins`.

Fórmula da base:

```
base = valorServico
     - descontoIncondicional
     - vCalcReeRepRes          (reembolso/repasse já tributado)
     - vCalcDedRedIBSCBS       (dedução/redução: locação de imóveis, saúde)
     - iss - pis - cofins
```

Regras confirmadas no código da calculadora:

| Regra | Evidência |
|---|---|
| `anoFatoGerador` é obrigatório → alíquota depende do ano | campo `@NotNull` |
| MEI: "bases de cálculo não aplicáveis" (E1302) | mensagem no service |
| Base negativa é erro (`BASE-NEGATIVA`) | erro no service |
| Optante com opção pendente: cálculo com ressalva | aviso no service |

### 9.1 Alíquotas de referência — [CONFIRMADO] no estado final do banco da calculadora

Fonte: tabelas `ALIQUOTA_REFERENCIA` e `TRIBUTO` **depois** de aplicar o arquivo-base
`flyway/sql/criacao/B0001__sistema_tributario_completo.sql` e as migrações
`flyway/sql/manutencao/V0002..V0074` (calculadora 1.7.3, commit `0d4b073`, 2026-11-26).
Mapeamento: `TBTO_ID` 2 = CBS, 3 = IBS UF, 4 = IBS Município. Valores do SQL em
pontos percentuais.

| Vigência | CBS | IBS UF | IBS Mun | IBS total |
|---|---|---|---|---|
| 2026-01-01 a 2026-12-31 | 0,90% | 0,10% | 0,00% | 0,10% |

Em 2026 o IBS é integralmente estadual. **Desde 2026-12-24** a tabela tem também 2027 (CBS 10,4%; IBS 0,05% estadual e
0,05% municipal), como padrão. A CBS é a da Tabela de Alíquotas da CBS (`F-PORTAL-NFE-20261224-CBS-ALIQUOTAS`):
a alíquota informada pelo contribuinte prevalece. O ano sem referência passou a ser 2028. **Correção de 2026-12-11:** o produto tinha
também 2027 (CBS 8,40%, IBS 0,05% UF + 0,05% município), lido só do B0001. A migração
`V0053__ajustes_aliquotas.sql` (2026-08-28) apagou todas as vigências de CBS/IBS
posteriores a 2026-12-31 — inclusive essas. A calculadora oficial não tem mais
referência para 2027, e o produto deixou de afirmar uma: 2027 exige alíquota
explícita, pelo mesmo caminho de qualquer ano fora da tabela (`POST /v1/tax/simular` responde 422 `ALIQUOTA_REFERENCIA_AUSENTE`). Na apuração (`POST /v1/apuracoes`), competência sem referência **não fecha**: sai com `status: "pending"`, `total_tributos: null` (nunca 0,00, que seria lido como tributo apurado) e cada fatura em `pendencias` com o código `ALIQUOTA_REFERENCIA_AUSENTE`; o banco amarra total nulo a `pending` (CHECK da migration 0039) e `POST /v1/apuracoes/{id}/guia` recusa com 409 `APURACAO_PENDENTE` para qualquer provedor. A pendência sai quando o contribuinte grava as alíquotas do ano com o ato que as sustenta em `PUT /v1/me/aliquotas-ibscbs/{ano}` (migration 0040, tabela `tenant_aliquotas_ibscbs`, uma por tenant e ano, frações 0..1 com CHECK e `fonte_ato` obrigatório) e reconsolida. A precedência é fixa: a tabela oficial do ano vence sempre — gravar para ano que a tem é recusado com 409 `ALIQUOTA_REFERENCIA_OFICIAL_VIGENTE`, nunca sobreposto em silêncio —; sem oficial vale a informada; sem nenhuma, continua `ALIQUOTA_REFERENCIA_AUSENTE`. A apuração declara de onde veio a alíquota em `fonte_aliquota_ibscbs` (`oficial`, ou `informada_pelo_contribuinte` com `fonte_ato`, credencial e data da gravação), copiado no payload: mudar ou apagar a alíquota depois não altera a apuração gravada, só reconsolidar (e com guia emitida continua o 409 de sempre). O simulador (`POST /v1/tax/simular`) não lê a alíquota do tenant: recebe as alíquotas no corpo e é sem estado de propósito. A emissão da NFS-e não usa o motor (o grupo `IBSCBS` da DPS leva só a classificação; os valores vêm da SEFIN). O mesmo vale para qualquer outra recusa do motor numa fatura (valor de serviço não positivo, alíquota fora de 0..1) e para o resultado que o motor devolve sem exceção mas com `valido=false`: pendência com `CALCULO_TRIBUTARIO_INVALIDO`, porque deixar a fatura fora da soma e fechar seria total subdeclarado. Desconto acima do valor do serviço é checado antes do motor: a base do ISS seria negativa e o ISS da fatura é indeterminado, então a fatura vira pendência `CALCULO_TRIBUTARIO_INVALIDO` (`BASE-NEGATIVA`) e `total_iss` fica nulo (CHECK `ck_tax_assessments_total_iss_pendente`) — somar o ISS negativo reduzia o das outras faturas. Município sem `aliquota_iss` configurada no ambiente da apuração (`PUT /v1/me/config-fiscal`) também deixa o ISS indeterminado: cada fatura vira pendência `ALIQUOTA_ISS_AUSENTE` e `total_iss` e `total_tributos` ficam nulos, sem chamar o motor, porque o ISS entra na base do IBS/CBS — antes a apuração somava ISS 0,00, fechava e calculava o IBS/CBS sobre a base sem o ISS deduzido. Alíquota configurada como zero é valor, não ausência: calcula ISS zero e fecha. Não há migration: os CHECKs da 0039 e da 0040 já amarram total nulo a `pending`; apurações que fecharam com ISS zero por falta de alíquota continuam `closed` até serem reconsolidadas (o payload delas tem `aliquota_iss: null`, o que permite achá-las, mas nenhum dado é reescrito). Apurações gravadas antes dessa mudança que fecharam com tributo zero ou subdeclarado por erro de cálculo continuam `closed` até serem reconsolidadas: a migration 0039 não as reclassifica, porque o payload antigo não distingue o motivo com segurança. A CBS de 2027 em diante
é delegada pela lei à alíquota de referência; o que a lei fixa está em
`app/tributario/reforma.py`. O teste `tests/test_tax_rtc.py` fixa 2026 contra o estado
final documentado aqui.

O cálculo usa a tabela quando o chamador não informa alíquota, e devolve a
repartição. Com alíquota explícita, a repartição fica `None` (não zero): sem
tabela não há como afirmar como o IBS se divide, e chutar zero seria mentira.

**Observação de desenho**: a tabela é dado versionado por ano, com fonte citada.
Acrescentar um ano é uma linha, não uma mudança de lógica.

### 9.2 Pendente

- Catálogo de `cClassTrib` (classificações tributárias do IBS/CBS): existe no SQL
  oficial e ainda **não** foi importado para o produto. Hoje a classificação é
  informada pelo tenant; o catálogo entra como validação e como seletor na UI.
- Regras de `gTribRegular`, `gDif` (diferimento) e monofasia: lidas no código,
  não implementadas — dependem do catálogo acima.

---

## 10. Primeira resposta real da SEFIN (403) — evidência de alcance

Durante a verificação da Fase 4, o container estava com `NFSE_ADAPTER=sefin`
(padrão) e emitiu contra o ambiente de Produção Restrita usando o certificado
**autoassinado de teste**. Resultado:

```
HTTP 403 — "403 - Forbidden: Access is denied."
host: sefin.producaorestrita.nfse.gov.br
```

O que isso **prova**:

- [CONFIRMADO] O host `sefin.producaorestrita.nfse.gov.br` resolve e responde a
  partir desta máquina.
- [CONFIRMADO] A requisição chegou ao serviço (resposta IIS, não timeout).
- [CONFIRMADO] A classificação de erro funcionou: 403 virou
  `tipo=autenticacao`, e não "indisponível" nem "rejeição".

O que isso **não** prova: que o contrato de payload está correto. A recusa ocorre
antes de o corpo ser interpretado — certificado autoassinado não é aceito. O
contrato só será validado com A1 real.

**Correção aplicada por causa disso**: a resposta veio como página HTML de ~3 KB
e estava sendo guardada inteira na mensagem do erro. Agora mensagens são
resumidas a 300 caracteres e HTML vira "resposta HTML do servidor", para não
poluir banco, log e webhook com ruído que esconde o código real.

### 9.3 Catálogo de cClassTrib — [CONFIRMADO] com ressalva de versionamento

Extraído de `CLASSIFICACAO_TRIBUTARIA` pelo script `scripts/extrair_classificacoes.py`
(fica no repo para reprodutibilidade):

```
python -m scripts.extrair_classificacoes <clone-da-calculadora> app/tax/data/classificacoes_ibscbs.json
```

O script **não** lê só o arquivo-base. Ele reconstrói o banco como o Flyway da
calculadora faz, em SQLite em memória: `beforeMigrate.sql`, `B0001`, cada
`flyway/sql/manutencao/V*.sql` em ordem numérica de versão e `afterMigrate.sql`, com
`foreign_keys=ON` (a URL de `flyway/flyway-pro.conf`) e cada script numa transação —
exceto os que mexem em `PRAGMA foreign_keys`, que o Flyway roda fora dela. No fim,
`PRAGMA foreign_key_check` precisa sair vazio, senão o script recusa gravar. O JSON
registra a procedência em `procedencia`: repositório, licença (MIT), commit, versão do
`pom.xml`, quantidade de migrações e a última aplicada.

Resultado com a calculadora 1.7.3 (commit `0d4b073`, até `V0074`): **202 registros,
187 códigos distintos** — a diferença prova o ponto abaixo.

**Correção de 2026-12-11:** até então o catálogo vinha só do B0001 (168 registros, 155
códigos, parado em setembro de 2025). Das 73 migrações, 19 alteram
`CLASSIFICACAO_TRIBUTARIA`. O estado final tem 39 códigos novos, 7 a menos (`000011`
excluído; `200450`, `220004`, `510002`, `810002`, `810003` e `810004` renumerados — por
exemplo `810002` virou `811001`), 72 linhas em comum com código, descrição ou vigência
diferente, e os três primeiros códigos com data-fim (`220001` a `220003`, vigência só em
2026-01-01). Código removido não está no JSON e por isso não vale em data nenhuma.

A data-fim é **inclusiva**: a `V0036` grava `CLTR_FIM_VIGENCIA = '2026-01-01'` para os ids 64, 65 e 66, a tabela da SVRS publica `DthFimVig` 2026-01-01 para os mesmos códigos, e a calculadora consulta `:data BETWEEN CLTR_INICIO_VIGENCIA AND COALESCE(CLTR_FIM_VIGENCIA, :data)` (`ClassificacaoTributariaRepository`). O extrator e a carga recusam duas linhas com o mesmo (código, início), para a escolha por vigência nunca depender de desempate.

**Achado que mudou o modelo de dados:** o catálogo oficial **reusa códigos entre
vigências**. O código `000001` existe duas vezes:

| id | início vigência | descrição |
|---|---|---|
| 1 | 2026-01-01 | Situações tributadas integralmente pelo IBS e CBS. |
| 139 | 2027-01-01 | Primeiro fornecimento a qualquer título de bem |

Consequência obrigatória: deduplicar por código apagaria a versão vigente de uma
competência e faria o sistema validar nota de 2026 contra a classificação de
2027. O catálogo é consultado por `(código, ano)`; sem ano, devolve a versão mais
recente e o comportamento está documentado.

Segunda consequência: no SQL, a versão de 2026 não recebe data-fim quando a de
2027 entra. A substituição é implícita. Modelar isso como intervalo simples
(`inicio <= data <= fim`) faria a versão antiga parecer válida para sempre.
`vigentes_em()` e `buscar(..., quando=)` resolvem escolhendo, por código, a versão mais
recente já iniciada, e **só então** aplicam a data-fim dela: se a versão que substituiu
foi encerrada, o código sai de vigor — a versão anterior não volta a valer.

Ressalva: os dados vêm do SQL da calculadora, não de um endpoint oficial de
catálogo. Se a Receita publicar uma lista canônica diferente, esta deve passar a
ser a fonte.

A reconstrução do banco (ordem das migrações, transação por script, `PRAGMA foreign_key_check`) e a
procedência ficam em `scripts/calculadora_rtc.py`, compartilhadas por `extrair_classificacoes`,
`extrair_indicadores_operacao` e `contraprova_calculadora`.

### 9.4 Catálogo do indicador de operação (`cIndOp`) — [CONFIRMADO] em duas fontes oficiais

Extraído de `INDICADOR_OPERACAO_IBS_CBS` no estado final do banco da calculadora (a tabela não existe no
B0001: nasce na `V0020` e muda de vigência na `V0043`, `V0054`, `V0058`, `V0065` e `V0074`):

```
python -m scripts.extrair_indicadores_operacao <clone-da-calculadora> app/tax/data/indicadores_operacao_ibscbs.json
```

Resultado com a calculadora 1.7.3 (commit `0d4b073`, até `V0074`): **66 linhas, 44 códigos**. São duas
tabelas do Anexo VII com data-fim explícita: a antiga (26 códigos, 2026-01-01 a 2026-12-06) e a nova (40
códigos, desde 2026-12-07). Há código só na antiga (`030103`, `030104`, `050103`, `050104`), código só na
nova (`010101`, `020102`, `020202`...) e código nas duas com outro local de incidência (`030102`: endereço do
tomador na antiga, local da prestação na nova). O extrator e a carga recusam duas linhas com o mesmo
(código, início) e vigências sobrepostas do mesmo código; a consulta é a da calculadora
(`:data BETWEEN IOIC_INICIO_VIGENCIA AND COALESCE(IOIC_FIM_VIGENCIA, :data)`, `IndicadorOperacaoRepository`).

Contraprova: os 40 códigos vigentes desde 2026-12-07 são **exatamente** os 40 do Anexo VII v1.03.00
(`F-ANEXO-VII-INDOp-1.03.00`, já em `sources/`) — teste `TestContraprovaAnexoVii`, que roda no CI. O local de
incidência difere só em notação (`-` no anexo, `NÃO DEFINIDO` na calculadora, em 10 códigos; detalhe entre
parênteses no anexo para `060101`, `070102` e `080101`) e o tipo de operação de `020101` difere em redação.

**Na emissão:** a NFS-e nacional recusa `c_ind_op` inexistente no catálogo ou fora de vigência na data da
DPS (a de `dhEmi`, que também vai em `dCompet`) com **422 `NFSE_CINDOP_INVALIDO`** (`situacao`, `c_ind_op` e
`data_referencia` no corpo), **antes** de abrir o certificado, reservar número, montar e assinar. A rota
municipal ABRASF não leva cIndOp e não é conferida. Antes, só se conferia que o código tinha 6 dígitos.

Ressalvas:

- a data de troca da tabela mudou quatro vezes na calculadora (2026-09-01 → 2026-10-01 na `V0043`/`V0054`
  → 2026-11-03 na `V0058` → 2026-12-01 na `V0065` → 2026-12-07 na `V0074`); o cronograma da NT-009
  recolhido em `sources/` fala em 01/11/2026 na Produção Restrita. Vale o estado final da calculadora;
  versão nova dela exige reextrair;
- o Anexo VII marca 11 dos 40 códigos sem `indNFSe`/`indNFSe Via` (`010104`, `010105`, `010201`, `010202`,
  `090101`, `090102`, `110101`, `110201`, `120101`, `130101`, `130201`). A emissão **não** recusa por isso:
  a calculadora não traz a marca e a regra de negócio que a aplicaria não foi localizada.

### 9.5 Correlação NBS × cIndOp × item da LC 116 — **não** usada para recusar

`CLASSIF_NBS_INDOP_LC` (3.280 linhas: 1.677 da tabela antiga, 1.603 da nova) liga item da LC 116, NBS,
cIndOp e cClassTrib. A calculadora a consulta (`validarCombinacaoExiste`) só para responder "válido ou não"
num endpoint de consulta; não rejeita cálculo por ela. Conferida em 2026-12-12, ela **não é confiável o
bastante para recusar emissão**:

| Medida (data de referência 2026-12-12) | Valor |
|---|---|
| NBS vigentes na tabela `NBS` da calculadora | 1.237 |
| NBS cobertos pela correlação | 731 (59%) |
| cIndOp vigentes / com alguma linha na correlação | 40 / 24 |
| cIndOp vigentes sem nenhuma linha | 16 — inclusive `100302`, `100401`, `100502`, `100601` (destinatário e não onerosos) |
| linhas com `CNIL_IN_PS_ONEROSA = 1` e `CNIL_IN_ADQ_EXTERIOR = 0` | 3.280 de 3.280 |
| linhas com item da LC 116 em 3 níveis (`x.yy.zz`) | 192; as outras 3.088 têm 2 níveis (`x.yy`) |

Recusar pela correlação rejeitaria operação legítima: toda operação não onerosa e toda operação com o
destinatário diferente do tomador (nenhuma linha), 41% das NBS vigentes (sem linha alguma) e, com o
`cTribNac` de 6 dígitos que a DPS carrega, o próprio filtro da calculadora (`formatarCTribNac` gera
`1.01.01`) não casa com as linhas de 2 níveis. O Anexo VIII oficial (`F-ANEXO-VIII-1.02.00`) traz o aviso
de que está em desenvolvimento e sem regras de negócio baseadas nele no Piloto RTC nem em Produção. A
correlação fica de fora do repositório até haver fonte que a torne regra.

### 9.6 Contraprova de NBS, NCM e municípios contra a calculadora (2026-12-12)

```
python -m scripts.contraprova_calculadora <clone-da-calculadora> 2026-12-12
```

O script reconstrói o banco, compara com `app/tax/data/nbs.json.gz` (Anexo B v1.01), `app/tax/data/ncm.json.gz`
(Siscomex, vigente em 01/12/2026) e `data/ibge_municipios.json` (IBGE) e imprime JSON. Não troca fonte. Não
roda no CI (sem a cópia da calculadora); os testes dele usam uma calculadora em miniatura.

Resultado com a calculadora 1.7.3 (commit `0d4b073`), referência 2026-12-12:

| Tabela | Calculadora | Nossa | Só na calculadora | Só na nossa | Vigência diferente | Texto diferente |
|---|---|---|---|---|---|---|
| NBS, todos os níveis | 1.237 | 1.208 | 29 (26 de 3 dígitos + 3 de 9) | 0 | — (Anexo B não versiona) | 59 |
| NBS, 9 dígitos (`cNBS`) | 920 | 917 | 3 | 0 | — | 48 |
| NCM, todos os níveis | 15.162 | 15.157 | 5 | 0 | 2 | 986 |
| NCM, 8 dígitos | 10.521 | 10.516 | 5 | 0 | 2 | 716 |
| Municípios (IBGE) | 5.573 | 5.571 | 2 | 0 | — (IBGE sem vigência) | 6 |

Vigentes na data em um lado e não no outro: NBS 29 só na calculadora (os mesmos 29); NCM 0; municípios 1
(`9999999`). Texto diferente é quase todo pontuação e convenção de redação (vírgula antes de "não
classificados", hífen inicial dos desdobramentos da NCM) e não decide aceite.

Nenhuma divergência é defeito nosso confirmado pela nossa fonte oficial, então **nenhuma tabela mudou**:

- **NBS `104022900`, `104032900` e `109044000`** estão na calculadora e não no Anexo B v1.01 (a planilha
  oficial em `sources/` não os traz; `109044000` aparece também nos anexos da tabela de cClassTrib da SVRS).
  As duas fontes oficiais discordam: relatado, sem mexer. Hoje a emissão não valida NBS contra a tabela.
- **NCM `39139050` e `84129080`**: o início de vigência difere (calculadora 2026-02-01 e 2022-04-01; Siscomex
  2026-10-01 e 2026-02-01, Res. Gecex 926/2026 e 812/2025). A nossa extração confere com o JSON do Siscomex,
  que dá o início da redação vigente, não a primeira aparição do código. Fontes discordam: relatado.
- **NCM extintos em 2026-01-31** (`59039000`, `65061000`, `73063000`, `74061000`, `84129020`) estão na
  calculadora com data-fim e não na nossa tabela, que só traz vigentes: nenhum código extinto é aceito.
- **Municípios:** a calculadora tem `9999999` (EXTERIOR, código de convenção, não município) e `353950910`
  (Ibitiúva, extinto em 2000, com 9 dígitos); a nossa base IBGE não tem os dois, corretamente. Seis nomes
  diferem em grafia (por exemplo, `2104552` "Ribeirãozinho do Maranhão" no IBGE e "Governador Edison Lobão"
  na calculadora); nome não é critério de aceite.

---

## 11. SEFIN/ADN com certificado A1 ICP-Brasil real — o que ficou CONFIRMADO

Em 25/11/2026 este projeto foi exercitado contra a **Produção Restrita (homologação)**
da NFS-e Nacional usando um certificado **A1 ICP-Brasil e-CNPJ real** do solicitante
(emitido pela AC SAFE-ID BRASIL / SERPRO). Nenhuma nota foi emitida: só consultas
de leitura.

O certificado não é versionado, a senha não foi gravada em disco, log ou documento,
e o registro selado foi **removido** do banco de desenvolvimento ao fim do teste.

### 11.1 O que passou a ser [CONFIRMADO]

| Afirmação | Evidência observada |
|---|---|
| mTLS com A1 ICP-Brasil é aceito pela SEFIN | handshake concluído; resposta de aplicação, não erro de TLS |
| Base de homologação `sefin.producaorestrita.nfse.gov.br` | raiz respondeu **HTTP 301** |
| `GET /dps/{id}` existe | **HTTP 404** com corpo JSON de domínio |
| 404 = DPS inexistente | `erro.codigo = E2404` |
| Envelope de erro em JSON | `{"tipoAmbiente", "dataHoraProcessamento", "erro": {"codigo", "descricao"}}` |
| Código `E2404` | "Não foi gerada uma NFS-e com o identificador de DPS informado" |
| `GET {adn}/contribuintes/DFe/{nsu}?lote=true` existe | **HTTP 400** com envelope de domínio |
| Envelope do ADN | `{TipoConsulta, StatusProcessamento, LoteDFe, Alertas, Erros, TipoAmbiente, VersaoAplicativo, DataHoraProcessamento}` |
| `StatusProcessamento` decide o resultado | veio `REJEICAO` com `TipoConsulta: InscricaoCertificado` |
| Nosso parser entende o erro real | `extrair_mensagens` extraiu `E2404` corretamente |

### 11.2 O que o mesmo teste mostrou estar ERRADO

`GET {adn}/parametrizacao/{municipio}/{servico}.000/{competencia}/aliquota`
respondeu **HTTP 404 com página IIS** — ou seja, **rota inexistente**, e não
"não encontrado" de domínio. O caminho documentado no código estava errado.

Consequência aplicada: `SefinNacionalClient.aliquota_municipal` agora declara
`[CONFIRMADO] que este caminho NÃO existe` e recomenda informar a alíquota na
configuração fiscal do tenant em vez de depender da consulta. O caminho correto
segue `[A VALIDAR]` contra o manual do ADN.

### 11.3 O que continua [A VALIDAR]

- Contrato de **emissão** (`POST /nfse`): exige emitir, o que não foi autorizado.
  Nada em `payload` de DPS foi validado pela SEFIN.
- Cancelamento e eventos por chave.
- `HEAD /dps/{id}` — não exercitado.
- Caminho correto da parametrização municipal.

### 11.4 Cofre com certificado real

O fluxo completo do cofre foi exercitado com o A1 real:

| Passo | Resultado |
|---|---|
| upload `POST /v1/me/certificados` | 201, CNPJ extraído do certificado |
| selagem AES-256-GCM | persistida; conteúdo não recuperável sem a chave-mestra |
| `GET /v1/me/certificados/saude` | validade lida, `dias_restantes` calculado |
| `DELETE` | 204, lista vazia |

Um detalhe operacional que o teste revelou: o certificado do solicitante tinha
**44 dias** de validade restante na data. O endpoint de saúde expõe exatamente
isso, que é o dado que evita nota parada por certificado vencido.

### 11.5 Validação estrutural contra o XSD oficial — [CONFIRMADO]

A DPS gerada por este projeto valida contra o **`DPS_v1.01.xsd` oficial**, nas duas
formas:

| Caso | Resultado |
|---|---|
| DPS não assinada | **válida** |
| DPS assinada (com `Signature` dentro de `infDPS`) | **válida** |
| DPS com grupo IBS/CBS | **válida** |
| DPS sem o grupo `valores` (controle negativo) | **recusada** pelo schema |

O controle negativo importa: sem ele, o teste de validação poderia passar sem
validar nada. Um schema que aceita tudo não prova estrutura.

Os XSD ficam versionados em `tests/fixtures/schemas/nfse-1.01/` (216 KB) para que a
validação rode **offline** e seja reproduzível — ver `ORIGEM.md` naquela pasta.

**Limite declarado**: validação de schema prova *forma*. Não prova aceitação pela
SEFIN, que depende de regra de negócio (cadastro do município, serviço, alíquota).
E o XSD 1.01 usa padrão numérico de CNPJ: CNPJ alfanumérico (julho/2026) não é
coberto por esta versão do leiaute — há teste que documenta essa lacuna em vez de
escondê-la.

### 11.6 Rotas restantes — o que o probe confirmou e o que derrubou

| Rota | Resultado real | Veredito |
|---|---|---|
| `HEAD /dps/{id}` | **HTTP 404** | **[CONFIRMADO]** existe e aceita HEAD |
| `GET /nfse/{chave}` | **HTTP 404** + envelope | **[CONFIRMADO]** |
| `GET /nfse/{chave}/eventos` | **HTTP 405** | **[CONFIRMADO] que a premissa do briefing está ERRADA** |
| `GET {adn}/contribuintes/NFSe/{chave}/Eventos` | **HTTP 404** + envelope válido | **[CONFIRMADO]** — e é o que usamos |

#### Os dois códigos de erro reais

`GET /nfse/{chave}` devolveu:

```json
{"tipoAmbiente": 2, "versaoAplicativo": "SefinNacional_1.6.0",
 "dataHoraProcessamento": "...",
 "erro": {"codigo": "E2401", "descricao": "Chave de acesso não encontrada."}}
```

O ADN, para eventos de chave inexistente, devolve **404 com corpo normal**:

```json
{"StatusProcessamento": "NENHUM_DOCUMENTO_LOCALIZADO", "LoteDFe": [], "Alertas": [],
 "Erros": [{"Codigo": "E2240", "Descricao": "Nenhum documento localizado - ..."}],
 "TipoAmbiente": "HOMOLOGACAO", "VersaoAplicativo": "1.0.0.0", ...}
```

Isso confirma a regra que o código já seguia: **no ADN, status HTTP não decide** —
`StatusProcessamento` decide. 404 aqui significa "não existe", não "falhou".

#### Observação que virou restrição de código

O mesmo ambiente reportou `tipoAmbiente: 0` na consulta de DPS e `tipoAmbiente: 2`
na consulta de NFS-e. Como o campo não é consistente entre endpoints, **nenhum
código pode inferir ambiente a partir dele** — há teste fixando essa observação.

#### Sobre `GET /nfse/{chave}/eventos` devolver 405

O briefing listava essa rota como parte do contrato. Ela responde
`405 — The requested resource does not support http method 'GET'`, ou seja: o
caminho existe, mas GET não é suportado. Nossa implementação **já** usava o ADN
(`/contribuintes/NFSe/{chave}/Eventos`), que funciona — o isolamento no adapter
evitou que a premissa errada virasse defeito. Há teste registrando o achado para
que ninguém "conserte" o código de volta para a rota errada.

#### Fixtures com respostas reais

As respostas acima estão versionadas em `tests/fixtures/sefins/` (sem segredo, só
mensagens públicas) e os testes as alimentam nos nossos parsers. Se a SEFIN mudar a
forma — ou se alguém quebrar a compatibilidade do parser — o teste falha antes da
produção.

Um ajuste saiu daí: quando o ADN devolve `REJEICAO` com `Erros: []` (acontece), a
mensagem antes dizia "recusou sem informar motivo". Agora inclui `TipoConsulta`
(ex.: `InscricaoCertificado`), que é a pista real para o operador.

---

## 12. Cancelamento de NFS-e — estrutura tirada do XSD, não de memória

O `pedRegEvento` do leiaute 1.01 foi implementado a partir do XSD oficial
(`tiposEventos_v1.01.xsd`, versionado em `tests/fixtures/schemas/nfse-1.01/`).

### 12.1 Estrutura [CONFIRMADO] pelo schema

```
pedRegEvento
└── infPedReg (Id)
    ├── tpAmb           1 | 2
    ├── verAplic        1..20 caracteres
    ├── dhEvento        TSDateTimeUTC
    ├── CNPJAutor
    ├── chNFSe          50: [0-9]{6}[0-9A-Z]{14}[0-9]{30}
    └── e101101         cancelamento
        ├── xDesc
        ├── cMotivo     1 | 2 | 9
        └── xMotivo     15..255 caracteres
```

O leiaute aceita **16 tipos de evento** (grupos `e101101`, `e105102`, `e202201`,
`e305101`…). Só o cancelamento (`e101101`) está implementado.

### 12.2 Dois erros que o schema pegou e a leitura do campo não pegaria

**1. O `Id` do pedido é `PRE`, com 59 caracteres — não `EVT` com 62.**
O pattern é `PRE[0-9]{8}(1[0-9]{14}|2[0-9A-Z]{14})[0-9]{33}`, `maxLength` 59.
Existe um segundo identificador, `EVT` + chave + tipo + `nPedRegEvento` = 62
(`TSIdEvento`), que pertence ao evento **já registrado**. Usar `EVT` no pedido é
recusado por `maxLength` — e o código pareceria certo, porque a documentação do
tipo `TSIdEvento` descreve exatamente `EVT…`.

**2. `TSDateTimeUTC` não aceita `Z`.**
Apesar do nome, o pattern exige offset numérico com minutos zerados
(`+00:00`, `-03:00`). Emitir `2026-11-25T16:30:00Z` é recusado.

Ambos viraram teste, com **controle negativo**: o teste monta o XML com `EVT` e com
`Z` e verifica que o schema recusa. Sem isso, um teste de validação pode passar sem
validar nada.

### 12.3 [INFERIDO] — o que o XSD não diz

Os significados de `cMotivo` (1, 2, 9) **não estão no schema**. As descrições em
`MOTIVOS_CANCELAMENTO` ("Erro na emissão", "Serviço não prestado", "Outros") vêm do
uso corrente, não de fonte oficial. O enquadramento correto é decisão do
contribuinte com o contador; o código não escolhe por ninguém.

### 12.4 Regras que o serviço aplica

- Só cancela **documento autorizado**: cancelar rascunho tentaria evento para chave
  que não existe na SEFIN.
- O **autor do evento é o CNPJ do certificado ativo**, não o do cadastro. Quem
  assina responde pelo pedido; divergência entre os dois permitiria assinar por
  outra pessoa jurídica.
- Cancelamento repetido devolve **409** com o estado atual.
- A nota cancelada **continua guardada** com o XML autorizado: nota cancelada ainda
  precisa ser demonstrável em fiscalização.

### 12.5 [A VALIDAR]

O `POST` de registro de evento **não foi exercitado** contra a SEFIN (é escrita).
O payload valida contra o XSD, mas aceitação real — códigos de retorno, prazo de
cancelamento, exigência de motivo específico por município — segue não verificado.

---

## 13. Os 16 tipos de evento da NFS-e — catálogo do XSD

Extraído de `tiposEventos_v1.01.xsd`. Todos os 16 validam contra o schema, com
teste parametrizado (um caso por tipo).

| Grupo | Descrição oficial (`xDesc`) — **[CONFIRMADO]** |
|---|---|
| e101101 | Cancelamento de NFS-e |
| e105102 | Cancelamento de NFS-e por Substituição |
| e101103 | Solicitação de Análise Fiscal para Cancelamento de NFS-e |
| e105104 | Cancelamento de NFS-e Deferido por Análise Fiscal |
| e105105 | Cancelamento de NFS-e Indeferido por Análise Fiscal |
| e202201 | Manifestação de NFS-e - Confirmação do Prestador |
| e203202 | Manifestação de NFS-e - Confirmação do Tomador |
| e204203 | Manifestação de NFS-e - Confirmação do Intermediário |
| e205204 | Manifestação de NFS-e - Confirmação Tácita |
| e202205 | Manifestação de NFS-e - Rejeição do Prestador |
| e203206 | Manifestação de NFS-e - Rejeição do Tomador |
| e204207 | Manifestação de NFS-e - Rejeição do Intermediário |
| e205208 | Manifestação de NFS-e - Anulação da Rejeição |
| e305101 | Cancelamento de NFS-e por Ofício |
| e305102 | Bloqueio de NFS-e por Ofício |
| e305103 | Desbloqueio de NFS-e por Ofício |

### 13.1 `xDesc` não é texto livre

Descoberta que só a validação revela: `xDesc` é **enumeração com um valor por tipo
de evento**. Quem monta o XML com descrição própria tem o pedido recusado. O
catálogo emite o texto oficial; o campo saiu da lista de entradas do chamador, e há
teste que recusa `xDesc` vindo de fora.

Isso tornou dispensável a descrição `[INFERIDO]` que este documento registrava
antes: agora a descrição de cada evento é a do leiaute.

### 13.2 Restrições por campo — **[CONFIRMADO]** no XSD

| Tipo | Regra |
|---|---|
| `TSMotivo` | 15 a 255 caracteres |
| `TSCPF` | 11 dígitos |
| `TSChaveNFSe` | `[0-9]{6}[0-9A-Z]{14}[0-9]{30}` |
| `TSNumProcAdmAnaliseFiscalCanc` | 1 a 30 dígitos |
| `TSIdNumEvento` | 8 dígitos + (1+14 dígitos \| 2+14 alfanuméricos) + 33 dígitos |
| `TSCodJustCanc` | 1, 2, 9 |
| `TSCodJustSubst` | 01, 02, 03, 04, 05, 99 |
| `TSCodMotivoRejeicao` | 1, 2, 3, 4, 5, 9 |
| `TSCodJustAnaliseFiscalCanc` | 1, 2, 9 |
| `TSCodJustAnaliseFiscalCancDef` | 1 |
| `TSCodJustAnaliseFiscalCancIndef` | 1, 2 |
| `TSCodigoEventoNFSe` | e101101, e105102, e105104, e105105, e305101 |

### 13.3 O que o catálogo NÃO decide

Qual evento usar em cada situação, e qual motivo escolher. Isso é enquadramento
fiscal: depende do fato e do entendimento do contribuinte com o contador. O código
fornece a estrutura válida e recusa combinação incoerente; não escolhe por ninguém.

`GET /v1/emissoes/eventos/tipos` expõe o catálogo para quem integra, com os campos
obrigatórios de cada tipo.

### 13.4 [A VALIDAR]

Aceitação real de cada evento pela SEFIN. O `POST` de registro não foi exercitado
(é escrita). Também não validei se a SEFIN restringe tipos por perfil de autor
(prestador/tomador/intermediário só podem manifestar o que lhes cabe) — o schema
não expressa essa regra.

---

## 14. Emissão real em Produção Restrita — o que cada rejeição ensinou

Autorizado pelo solicitante, o ciclo de emissão foi exercitado contra
`sefin.producaorestrita.nfse.gov.br` com o A1 ICP-Brasil real. **Nenhuma nota foi
autorizada ainda**, mas cinco rejeições reais revelaram quatro defeitos nossos e um
bloqueio cadastral.

### 14.1 E1229 — declaração XML com aspas simples

`ET.tostring(..., xml_declaration=True)` emite `encoding='UTF-8'` com **aspas
simples**. XML válido, mas o validador da SEFIN procura o literal com aspas duplas
e conclui que o documento não é UTF-8. A declaração passou a ser escrita à mão.

### 14.2 E0714 — o assinador descartava a declaração

`etree.tostring()` **remove** a declaração XML ao re-serializar. O documento
assinado ia sem `<?xml ...?>` e a SEFIN não detectava a codificação.

### 14.3 E0714 — C14N errada

Usávamos exclusive C14N **sem** comentários. O documento válido de referência
(`nfse_valido_com_IBSCBS.xml`, do repositório `calculadora-rtc-regime-regular`) usa
`http://www.w3.org/2001/10/xml-exc-c14n#WithComments` tanto em
`CanonicalizationMethod` quanto no `Transform`.

### 14.4 E0714 — a causa principal: cadeia inteira no `KeyInfo`

**Este foi o erro mais caro de encontrar.** Nosso A1 ICP-Brasil traz **4
certificados** (folha + 3 intermediários) e o assinador colocava todos no
`KeyInfo`. A SEFIN responde `E0714` e não diz que o problema é a cadeia. Com **um
único certificado** (o folha), a assinatura passa a ser validada:

```
cadeia inteira no KeyInfo  → E0714
somente o certificado folha → E0004 (assinatura ACEITA, erro de Id)
```

Corrigido em `assinar()` com `cert=cadeia[:1]`. O documento válido de referência
também traz um único `X509Certificate`.

**Correção de diagnóstico**: eu havia atribuído a alternância E0714/E0008 ao fuso de
`dhEmi`. Estava errado: `E0008` dispara **antes** da verificação de assinatura, então
os casos com E0008 nunca provaram assinatura válida. O que mudava era qual porteira
fechava primeiro.

### 14.5 E0004 — `Id` inconsistente com os campos

O `Id` da DPS tem regra documentada no próprio XSD (`TSIdDPS`):

```
"DPS" + Cód.Mun (7) + Tipo de Inscrição (1) + Inscrição (14, CPF com zeros à
esquerda) + Série (5) + Núm. DPS (15)   →  45 posições
```

Um teste meu alterou `<nDPS>` sem regenerar o `Id` e provocou E0004 — erro de teste,
não de código. Ficou teste garantindo as 45 posições e a coerência com o número.

### 14.6 E0312 — o bloqueio cadastral, não técnico

Com assinatura, `Id`, schema e declaração corretos, a SEFIN passou a recusar só por
regra de negócio:

```
E0312 — O código de tributação nacional informado não está administrado pelo
município de incidência
```

Testado com `cTribNac` 010101, 010201, 010501, 990101 e municípios 3550308 (São
Paulo) e 4205407 (Florianópolis): **todos E0312**.

A explicação mais provável está no próprio dado que a configuração já guardava:
`aderente_emissor_nacional = false` para o município do emitente. Ou seja, **o
município não integra o emissor nacional** — a emissão teria de ir pela integração
municipal, não pela SEFIN.

| Camada | Estado |
|---|---|
| TLS mútuo com A1 ICP-Brasil | **CONFIRMADO** |
| Declaração, C14N, `KeyInfo`, assinatura XMLDSig | **CONFIRMADO** |
| `Id` da DPS (45 posições) | **CONFIRMADO** |
| Schema 1.01 | **CONFIRMADO** |
| Emissão autorizada | **bloqueada por cadastro do município** |

### 14.7 O que isso significa para o produto

O sistema está tecnicamente pronto para emitir; o que falta é o município do
emitente aceitar o padrão nacional. Duas saídas, ambas fora do código:

1. **Migrar a emissão para um município aderente** (mudança de estabelecimento ou
   de município de incidência), ou
2. **Implementar a integração municipal** — que é um adapter por padrão de
   prefeitura, como o projeto já prevê para municípios não aderentes.

O código agora traz `orientacao()` — dica acionável por código de erro — para que
`E0312`, `E0714`, `E0008`, `E1229`, `E2401` e `E2404` não cheguem ao operador sem
explicação.

---

## 15. EMISSÃO AUTORIZADA — o ciclo completo contra a SEFIN real

Em 25/11/2026, com A1 ICP-Brasil real e certificado do solicitante, a Produção
Restrita **autorizou uma NFS-e emitida por este sistema**:

```
POST /v1/emissoes              → 201  status=authorized
chave                          → 520025821122233300018100000000000022611076352769
GET  /v1/emissoes/{id}         → authorized, xml autorizado presente
GET  .../danfse                → 200, PDF de 4.014 bytes
POST .../cancelamento          → 200, status=cancelled, evento aceito pela SEFIN
```

### 15.1 O que descobrimos no caminho (cada código é uma rejeição real)

| Código | Causa | Correção |
|---|---|---|
| E1229 | declaração XML com aspas simples | declarar à mão com aspas duplas |
| E0714 | assinador descartava a declaração | preservar `<?xml ...?>` |
| E0714 | C14N exclusive sem comentários | `xml-exc-c14n#WithComments` |
| E0714 | **cadeia inteira no `KeyInfo`** | só o certificado folha |
| E0004 | `Id` da DPS inconsistente | regra de 45 posições (era erro de teste) |
| E0312 | município errado (usávamos 3550308; a empresa é de GO) | 5200258 |
| E0160 | `opSimpNac=3` mas a empresa é **regime normal** | `opSimpNac=1` |
| E0429 | `pAliq=0.05` lido como 0,05% | converter fração → percentual |
| E0617 | alíquota informada por não optante do Simples | omitir `pAliq` nesse caso |

### 15.2 Dois bugs de unidade que valiam dinheiro

**`pAliq` é percentual.** A alíquota fica guardada como fração (0,05 = 5%) e ia
para o XML como 0,05 — o imposto sairia 100x menor. A SEFIN recusou (E0429) porque
0,05% fica abaixo do mínimo de 2% do ISSQN; sem essa regra, o erro passaria
silencioso e viraria nota com imposto errado.

**`custom_price` × `price`** (frete): o preço do lojista, não o da transportadora, é
o que o cliente final paga.

### 15.3 O bug de configuração que quase produziu nota com município errado

`upsert_config` procura por **(município, ambiente)**. Ao trocar o município, o PUT
criou uma **segunda** configuração em vez de atualizar — e a emissão escolhia a mais
antiga, em silêncio. Resultado: nota com município errado, chave válida e erro só
visível na apuração.

Corrigido: `_config_do_tenant` agora **levanta** `ConfiguracaoFiscalAmbigua` listando
os municípios e exigindo `municipio_ibge` na emissão. Escolher por conta própria
seria pior que falhar.

### 15.4 `opSimpNac` precisa ser verdadeiro

A empresa é **regime normal**. Mandávamos `3` (ME/EPP) porque o cadastro do tenant
dizia `simples_nacional: true` por padrão. A SEFIN recusou com E0160 comparando com
o cadastro real do Simples Nacional.

**A DPS tem de refletir o regime real.** O sistema não adivinha: quem configura o
tenant precisa informar corretamente, e agora a recusa explica isso.

---

## 16. NF-e 4.00 — o que o XSD oficial determinou

### 16.1 Algoritmos de assinatura: **CONFIRMADO** no schema

`xmldsig-core-schema_v1.01.xsd` (o que acompanha o `nfe_v4.00.xsd`) declara os
atributos como `fixed`:

```xml
<attribute name="Algorithm" use="required"
           fixed="http://www.w3.org/TR/2001/REC-xml-c14n-20010315"/>   <!-- C14N inclusiva -->
<attribute name="Algorithm" use="required"
           fixed="http://www.w3.org/2000/09/xmldsig#rsa-sha1"/>        <!-- RSA-SHA1 -->
```

E o `Transform` aceita apenas `enveloped-signature` e a C14N inclusiva.

Consequências:
- **NF-e não aceita SHA-256.** Isso não é escolha do projeto; é o leiaute. A NFS-e,
  ao contrário, usa exclusive C14N com comentários e RSA-SHA256. Os dois assinadores
  são diferentes de propósito.
- O `signxml` recusa SHA-1 por padrão, e a partir da 5.5.1 não assina com ele. A
  assinatura RSA-SHA1 é montada em `app/core/xmldsig_sha1.py`, sem o `signxml`.
  **Limite declarado**: SHA-1 é quebrado para colisão; para assinatura com chave
  privada o risco prático é menor, mas não é zero.
- **Limite: a assinatura é conferida no documento extraído do envelope SOAP.** O
  documento é assinado antes de entrar no envelope. Lido lá dentro, herda a
  declaração `xmlns:soap`, que a C14N inclusiva inclui, e o digest não confere.
  Três testes (`test_nf3e_vinculacao.py`, `test_nfce_inutilizacao_integracao.py`,
  `test_nfe_recebidos_integracao.py`) descartam as declarações do envelope antes de
  conferir. Supõe-se que o autorizador faça o mesmo; **a confirmar em homologação**.
- O `NFe` só valida contra o schema **depois** de assinado: `Signature` é filha
  obrigatória. Testar antes de assinar dá falso negativo.

### 16.2 Cinco defeitos que a validação pegou

| Defeito | Correção |
|---|---|
| `c_dv="0"` como default somava um dígito à chave | chave de 43 + DV módulo 11 |
| `ICMS102` para CSOSN | CSOSN usa `ICMSSN<codigo>` |
| `PISAliq` sem `vBC`/`pPIS`/`vPIS` | ordem e campos do leiaute |
| `ICMTot` | `ICMSTot` |
| `NFe` sem `Signature` | assinar antes de validar |

### 16.3 Risco aberto: procedência e versão do Pacote de Liberação

### ✅ Migrado para PL_010h (fatia F9.2b, parte 1)

Os schemas em `tests/fixtures/schemas/nfe-4.00/` agora são do **PL_010h**, baixados de
`raw.githubusercontent.com/nfephp-org/sped-nfe/master/schemes/PL_010h` (referência
canônica): `nfe_v4.00.xsd`, `leiauteNFe_v4.00.xsd`, `DFeTiposBasicos_v1.00.xsd`,
`tiposBasico_v4.00.xsd`, `xmldsig-core-schema_v1.01.xsd`, `enviNFe_v4.00.xsd`,
`procNFe_v4.00.xsd`, `consStatServ`/`retConsStatServ`, `consReciNFe`/`retConsReciNFe`.

**Verificado por validação**: a NF-e gerada e assinada **valida no PL_010h sem os
grupos IBS/CBS** — eles são opcionais no schema. Emitir IBS/CBS passa a ser requisito
de regra de negócio a partir da vigência da Reforma Tributária, não de estrutura.

Leitura anterior (mantida como histórico): os XSD usados vinham de um repositório de
referência, **não do Portal Nacional**.
O portal distribui Pacotes de Liberação numerados (PL), e há indicativo de duas
linhas relevantes em 2026: **PL_009_V4** (amplamente usado) e **PL_010**, que
acrescenta **IBS/CBS** da Reforma Tributária.

**Confirmado por fonte canônica** (lista de `schemes/` do `nfephp-org/sped-nfe`, a
biblioteca PHP de referência do mercado): existem `PL_009_V4` e a linha **PL_010** em
várias revisões — `PL_010_V1`, `PL_010_V1.21`, `PL_010_V1.30`, `PL_010g` e
**`PL_010h`** (a mais recente no repositório). Ou seja: a linha vigente é **PL_010**,
e o PL_009 é legado.

Consulta ao Portal Nacional deu redirecionamento em excesso (não consegui baixar o ZIP
oficial nesta sessão), então a versão exata publicada pelo governo **não foi
verificada**. O gerador atual **não emite grupo IBS/CBS**.

**Conteúdo de `PL_010h` verificado** na listagem da API do GitHub (fonte canônica):
contém `nfe_v4.00.xsd`, `leiauteNFe_v4.00.xsd`, `DFeTiposBasicos_v1.00.xsd`,
`enviNFe_v4.00.xsd` (o envelope do lote), `consStatServ_v4.00.xsd` (status do
serviço), `consSitNFe_v4.00.xsd`, `consReciNFe_v4.00.xsd` (recibo),
`eventoCancNFe_v1.00.xsd`, `eventoEPEC_v1.00.xsd` e `eventoEPEC_v0.01.xsd`. Ou seja:
o pacote já traz tudo o que F9.3–F9.5 precisam — envelope, status, recibo,
cancelamento e contingência EPEC.

Referências canônicas para a próxima fatia:
- [nfephp-org/sped-nfe](https://github.com/nfephp-org/sped-nfe) — schemas por PL e
  implementação de referência em PHP
- [Projeto ACBr](https://projetoacbr.com.br/) — implementação de referência em
  Delphi/Lazarus, com os webservices por UF

Antes de enviar qualquer NF-e em produção:
1. baixar o PL vigente em Portal Nacional da NF-e → Documentos → Esquemas XML;
2. substituir `tests/fixtures/schemas/nfe-4.00/`;
3. registrar a versão do PL aqui;
4. reavaliar os campos novos (IBS/CBS) e o `enviNFe_v4.00.xsd` do lote.

## 17. Schemas da consulta de situação da NF-e (2026-12-02)

Os schemas de **consulta de situação** (`consSitNFe` / `retConsSitNFe`) não vinham no recorte do repositório:
só havia `consStatServ` (status do serviço) e `consReciNFe` (recibo de lote assíncrono). Sem eles, a consulta
por chave e a reconciliação de `SEM_CONF` ficavam bloqueadas — e inventar o leiaute seria pior que não ter.

Fonte e procedência (verificado por hash, arquivo a arquivo):

| Item | Valor |
|---|---|
| Órgão | Portal Nacional da NF-e (`www.nfe.fazenda.gov.br`) |
| Página | `listaConteudo.aspx?tipoConteudo=BMPFMBoln3w=` (Schemas XML) |
| Pacote | **010d v1.03**, publicado em 10/07/2026, NT 2026.004 v1.01 (CNPJ alfanumérico) |
| ZIP | 67.813 B, sha256 `45ceefe4dfbbfec93958283b650a2f1e1734784f4770d070b9907754de081d9b` |
| Obtido em | 2026-12-02 |

| Arquivo | Bytes | sha256 |
|---|---|---|
| `consSitNFe_v4.00.xsd` | 577 | `44d816a725553a0c53508be919629c9235b42c5d41c358a05be8fdf61945f5c1` |
| `retConsSitNFe_v4.00.xsd` | 611 | `8b7188d6fe9e879ca057bfb68600746c7491d2e092e3dc5121a6cd5aa79272d5` |
| `leiauteConsSitNFe_v4.00.xsd` | 20.523 | `646e3a6bd26720b12a1322d5d25181504d82175c3650e14a1120dfb65895b618` |

Cadeia de `include`: `consSitNFe`/`retConsSitNFe` → `leiauteConsSitNFe` → `tiposBasico` + `xmldsig-core-schema`.
Os dois últimos já estavam no repositório com o **mesmo conteúdo** do pacote; o `xmldsig` do ZIP é CRLF e o
local é LF, então o hash difere só por isso — registrado no manifesto.

**Por que 010d e não 010h:** os pacotes 010e–010h trazem apenas os arquivos alterados por cada NT. O 010d
v1.03 é o mais recente da página que contém o serviço de consulta de situação com os tipos completos.

Os arquivos estão em `sources/oficiais/nfe/` (procedência) e `tests/fixtures/schemas/nfe-4.00/` (uso em
teste), com o hash conferido por `scripts/gerar_manifesto_xsd.py`.

## 18. Eventos da NF-e: envelope oficial e campos pela MOC (2026-12-02)

Os eventos (cancelamento e carta de correção) exigiam dois tipos de fonte, e as duas foram obtidas:

| O que | Fonte | Verificação |
|---|---|---|
| Envelope (`envEvento`, `retEnvEvento`, `procEventoNFe`) | Pacote **010d v1.03**, pasta `Evento/` | ZIP de 67.813 B, sha256 `45ceefe4…` — o mesmo da consulta |
| Campos de cada evento | **MOC 7.0 — Visão Geral** (251 páginas) | PDF de 5.115.102 B, sha256 `cf4d23d4…`; §4.9 e §4.10 |
| *(não obtido)* schema do detalhe | `envEventoCancNFe` / `envCCe` aparecem como `v9.99` no MOC | placeholders — não existe arquivo publicado |

**Cancelamento (110111)** — MOC §4.9.1: `detEvento@versao`, `descEvento` = "Cancelamento", `nProt` (15 ou 17, protocolo
da NF-e cancelada: `TProt` do schema e NT 2025.002-RTC v1.62, §5.1), `xJust` (15 a 255 caracteres).

**Carta de Correção (110110)** — MOC §4.10.1: `detEvento@versao`, `descEvento` = "Carta de Correção" (ou sem
acento), `xCorrecao` (15 a 1000), `xCondUso` com o texto literal do § 1º-A do art. 7º do Convênio S/N de
1970 — nas duas variantes (com e sem acentuação).

Consequência declarada: o envelope `envEvento_v1.00.xsd` usa `xs:any` em `detEvento`, então **ele não valida o
detalhe**. O detalhe é construído a partir da tabela da MOC e testado campo a campo; a validação de forma do
envelope continua sendo feita pelo schema oficial.

## 19. Inutilização de numeração (2026-12-02)

Mesma divisão dos eventos: estrutura pelo schema, campos pela MOC — e aqui os dois vieram de fontes diferentes.

| O que | Fonte | Verificação |
|---|---|---|
| Campos (`xServ`, `cUF`, `ano`, `CNPJ`, `mod`, `serie`, `nNFIni`, `nNFFin`, `xJust` 15–255) | **MOC 7.0 §4.3.1** | PDF com sha256 `cf4d23d4…` |
| `leiauteInutNFe` / `procInutNFe` v4.00 | pacote **010d v1.03** | uma das 26 entradas do ZIP `45ceefe4…` |
| **`inutNFe_v4.00.xsd`** e **`retInutNFe_v4.00.xsd`** | portal da SVRS (`/Schemas/PRNFE/…`), servidos individualmente | 606 B `bdb5b01b…` e 623 B `f088a06d…` |

O 010d **não traz** o elemento global `inutNFe`: ele só existe dentro de `TProcInutNFe`. Validar o pedido no
`leiauteInutNFe` falhava com "no matching global declaration". O arquivo raiz foi baixado do mesmo portal que
publica o MOC e está registrado no manifesto com hash.

`Signature` é obrigatória em `inutNFe` (o schema exige), então a validação acontece **depois** de assinar —
como na NF-e e nos eventos.

## 20. Catálogo de códigos fiscais gerado do XSD (2026-12-03)

O motor tributário (F11) precisa saber **quais CST e CSOSN existem em cada grupo** antes de calcular. A lista
oficial não foi digitada: `data/codigos_fiscais.json` é **gerado** de `leiauteNFe_v4.00.xsd` (pacote 010d) por
`scripts/gerar_codigos_fiscais.py`, com o sha256 do schema gravado no próprio arquivo.

| Tag | Grupos | Entradas |
|---|---|---|
| `CST` | ICMS (00, 02, 10, 15, 20, 30, 40, 51, 53, 60, 61, 70, 90, Part, ST), PIS, COFINS, IPI | 22 grupos |
| `CSOSN` | ICMSSN101/102/201/202/500/900 | 6 grupos |

Total: **110 entradas**. O gate tem a checagem `catalogo fiscal`: se o XSD mudar e o JSON não, o gate reprova
antes de o cálculo aceitar um código que não existe mais.

**O que este catálogo não é**: ele não diz o que cada código significa, nem alíquota, nem quando o grupo se
aplica. Isso vem do MOC/tabelas oficiais e será tratado nas próximas fatias da F11 — inventar significado
seria pior que não ter.

## 21. Cálculo de tributo: o que é fonte e o que é decisão (2026-12-03)

Duas coisas diferentes foram separadas no cálculo:

| Item | Natureza | Onde está |
|---|---|---|
| 2 casas decimais em campo de valor | **fonte** (leiaute NF-e 4.00) | `MemoriaDeCalculo.fonte_casas` |
| Modo de arredondamento (`ROUND_HALF_UP`) | **decisão** (o leiaute não prescreve) | ADR-009 + `MemoriaDeCalculo.fonte_modo` |
| Alíquota | **legislação** (estadual/municipal, por produto e benefício) | **não implementada**: entra como dado do chamador |

**Correção (2026-12-03): o diagnóstico acima estava errado.** A LC 123/2006 **traz** a coluna de dedução; ela se
chama **"Valor a Deduzir (em R$)"**, não "Parcela a Deduzir" — a busca anterior usou o nome errado e concluiu
que faltava. São 5 ocorrências no texto, uma por anexo. A Resolução CGSN 140/2018 não é necessária para isso.

O que foi feito: o HTML da lei entrou em `sources/oficiais/lc123/` (1.644.422 B, sha256 `5f5869f4…`), e os cinco
anexos foram extraídos para `simples-anexos-I-a-V.json` por script que **aborta em qualquer desvio de formato** e
confere a continuidade das faixas 1 a 5 (dedução da faixa seguinte = dedução anterior + teto × diferença de
alíquota). A **6ª faixa não é contínua** nos cinco anexos, e o texto legal é assim: não é erro de extração.

Ressalva de estabilidade: o HTML do Planalto **não é byte-estável** entre downloads (mesmo tamanho, hashes
diferentes: `a0d24496…` e `5f5869f4…`), provavelmente por atributos `data-block-id` aleatórios. O arquivo
guardado e o hash dele são a referência; o artefato operativo é o JSON derivado.

## 22. Distribuição DF-e e manifestação do destinatário (2026-12-03)

Dois pacotes oficiais entraram, com hash conferido (`sources/manifest.yaml`):

| Pacote | Bytes | sha256 | Conteúdo |
|---|---|---|---|
| Distribuição de DF-e **v1.04** (03/07/2026) | 7.199 | `9bd6d478…` | `distDFeInt`, `retDistDFeInt`, `resEvento`, `resNFe`, `tiposDistDFe` v1.01 |
| Evento de **Manifestação do Destinatário v1.01** (30/05/2014) | 12.421 | `05877dd4…` | `envConfRecebto`, `retEnvConfRecebto`, `procConfRecebtoNFe`, `leiauteConfRecebto`, `e210200/210210/210220/210240` |

Instalados em `src/notasbr/schemas/nfe-distdfe-1.01/` e `.../nfe-manifestacao-1.00/`; os 7 XSD principais
compilam com `resolve_entities=False, no_network=True`. O sha256 individual de cada XSD está em
`sources/oficiais/nfe/sha256-xsd-d16.txt` e confere arquivo por arquivo.

Duas particularidades que precisam ficar escritas, porque vão aparecer de novo:

1. **`resNFe_v1.01.xsd` importa `xmldsig-core-schema_v1.01.xsd`, que não vem no pacote v1.04.** A cópia veio do
   pacote 010d (mesmo arquivo, mesmo hash). Sem ela, `resNFe` não compila.
2. **`retEnvConfRecebto_v1.00.xsd` declara UTF-8 e contém bytes Latin-1** (linha 6). É defeito do arquivo
   oficial: **não foi editado**. A carga trata o encoding como Latin-1 e o teste registra isso.

Sobre o Simples, ver a correção na seção 21: a coluna existe na LC 123 e se chama "Valor a Deduzir (em R$)".

## 23. Pacote de insumos de 2026-12-03: 204 arquivos, NF-e no 010h (2026-12-03)

O dono entregou 204 arquivos (157,4 MB) com `MANIFESTO.tsv` (caminho, bytes, sha256, tipo, URL, descrição e data).
Todos foram **conferidos antes de entrar**: 204/204 com bytes e sha256 iguais ao manifesto. O índice bruto está
em `sources/insumos-2026-12-03.tsv`, e cada arquivo tem entrada própria em `sources/manifest.yaml`
(`python -m scripts.registrar_insumos sources/insumos-2026-12-03.tsv --check` revalida).

**NF-e: 010d → 010h.** O pacote `PL_010h_v1.03.zip` (52.038 B, `bcbf6b27…`) atualizou `nfe_v4.00.xsd`,
`xmldsig-core-schema`, `tiposBasico_v1.03` do envelope de evento e trouxe `e110001`, `e110300` e `e412140`.
Achado que evita diagnóstico errado: o `DFeTiposBasicos_v1.00.xsd` instalado **já era** byte-idêntico ao do 010h
(mesmo sha256) e já continha `gIBSCBS`, `gIBS`, `gCBS`, `gIBSSN` e `gIBSCBSMono` — ou seja, a parte da reforma
não mudou de bytes, só de registro. O `leiauteNFe_v4.00.xsd` também não mudou.

**Três XSD oficiais com defeito — não editados, tratados na carga:**

| Arquivo | Defeito | Tratamento |
|---|---|---|
| `resNFe_v1.01.xsd` | importa `xmldsig-core-schema_v1.01.xsd`, ausente no pacote v1.04 | cópia do 010d ao lado (mesmo hash) |
| `retEnvConfRecebto_v1.00.xsd` | declara UTF-8, contém bytes Latin-1 (linha 6) | leitura como Latin-1 na carga |
| `nfse v2-04.xsd` (ABRASF) | usa `minOccurs` em elemento global, proibido pelo padrão | cada driver municipal usa o XSD da própria prefeitura (D4/D12) |

**Cobertura municipal.** `municipios-nfse-resumo.csv` (5.571 municípios) virou `data/municipios-nfse.json` por
script com `--check` no gate. Números medidos: **3.550** atendidos pelo padrão nacional (aderiram ao emissor
nacional) e **2.021** dependentes de driver próprio (F9). A priorização usa população e adesão.

**Credenciamento por UF.** Só **GO** está `CONFERIDO`, com as páginas da SEFAZ-GO citadas no próprio JSON. As
outras 26 UFs ficam `A_CONFIRMAR` e o onboarding mostra passo **genérico** — de propósito: UF sem roteiro
conferido não recebe roteiro inventado.

## 24. Distribuição DF-e: o que o schema diz (2026-12-03)

Três fatos lidos no XSD oficial (`nfe-distdfe-1.01/distDFeInt_v1.01.xsd`), não em manual de terceiro:

1. **o pedido não é assinado.** Não existe `ds:Signature` no `distDFeInt`; a autenticação é o certificado no
   mTLS. Assinar o XML produziria documento inválido.
2. **`NSU` tem 15 dígitos, com zeros à esquerda** (`TNSU` = `[0-9]{15}`). Enviar `"0"` é recusado pelo próprio
   XSD — o valor é `000000000000000`. A validação contra o schema foi quem mostrou isso.
3. **`cUFAutor` é código IBGE** (`TCodUfIBGE`), não sigla; é opcional.

No retorno, `docZip` é **base64 de gzip** — descomprimir é obrigatório. O conteúdo pode ser `resNFe` (resumo),
`procNFe` (nota inteira) ou `resEvento`.

Semântica de `cStat` que muda o comportamento do cliente: **137** = nenhum documento localizado (não é erro),
**138** = documento localizado, **656** = consumo indevido (repetir de imediato piora o bloqueio).

Controle de NSU: guardar `ultNSU` e pedir `distNSU` com ele. **Lacuna** é `ultNSU` salvo < `ultNSU` devolvido sem
todos os NSUs recebidos; fechar lacuna é `consNSU` com o NSU específico. `lacunas()` implementa esse cálculo.

## 25. Manifestação do destinatário: ciência é 210210, não 210200 (2026-12-03)

O **próprio XSD oficial** documenta o mapeamento em `leiauteConfRecebto_v1.00.xsd`, no elemento `tpEvento`:

| `tpEvento` | `descEvento` (literal) | `xJust` |
|---|---|---|
| **210200** | `Confirmacao da Operacao` | não |
| **210210** | `Ciencia da Operacao` | não |
| **210220** | `Desconhecimento da Operacao` | opcional (`minOccurs="0"`) |
| **210240** | `Operacao nao Realizada` | sim |

**Ciência da Operação é 210210**, e não 210200 como boa parte das referências de terceiro repete. Trocar os dois
faz o autorizador registrar outra manifestação, e as duas "funcionam" — ninguém percebe até precisar provar quem
deu ciência. `app/nfe/manifestacao.py` fixa o mapa a partir dos quatro XSD (`e210200` a `e210240`) e há teste que
compara cada texto com a `enumeration` do schema correspondente.

Envelope `envEvento`: `idLote` de 1 a 15 dígitos e **até 20 eventos**. A assinatura é **por evento** (`Signature`
dentro de cada `infEvento`), não do envelope. `cOrgao` usa o código IBGE da UF; o schema manda **90** para o
Ambiente Nacional.

Defeito conhecido do pacote, já registrado na seção 22: `retEnvConfRecebto_v1.00.xsd` declara UTF-8 e contém bytes
Latin-1. Como o motor **não valida retorno** em XSD (valida o pedido), o defeito não bloqueia nada; fica anotado
para quem for usar esse arquivo.

## 26. `NFeDistribuicaoDFe`: o que é oficial, o que é terceiro (2026-12-03)

Investigação completa em `docs/INVESTIGACAO-WSDL-DFE.md`. Resumo do que tem peso probatório diferente:

**Oficial:**
- página do portal NF-e lista, na seção Ambiente Nacional, `NFeDistribuicaoDFe` **1.00** em
  `https://www1.nfe.fazenda.gov.br/NFeDistribuicaoDFe/NFeDistribuicaoDFe.asmx` e `RecepcaoEvento` **4.00** em
  `https://www.nfe.fazenda.gov.br/NFeRecepcaoEvento4/NFeRecepcaoEvento4.asmx` (sha256 `76f9367e…`);
- o `distDFeInt` e o `retDistDFeInt` vêm do **XSD 1.01** já versionado.

**Terceiro, corroborado entre duas implementações independentes:**
- SOAP 1.2, namespace `http://www.portalfiscal.inf.br/nfe/wsdl/NFeDistribuicaoDFe`, operação
  `nfeDistDFeInteresse`, `SOAPAction` = namespace/operação, entrada `nfeDadosMsg` dentro de
  `nfeDistDFeInteresse`, retorno `nfeDistDFeInteresseResult` (NFePHP `c5a9a64a…`, Zeus DFe.NET `41acf9c2…`).

**Fonte lida em 2026-12-15:** endpoint de homologação do AN é `hom1.nfe.fazenda.gov.br` (página oficial de homologação, `sources/oficiais/webservices-nfe-2026-12-15`); o `hom.nfe.fazenda.gov.br` informado pelo dono antes não consta nela e foi trocado.

O **WSDL oficial não foi obtido**: `hom` e `www1` respondem **403** a cliente automatizado (GET e POST, com e sem
cookies/Referer); `www.nfe.fazenda.gov.br` responde 404. O handshake TLS conclui nas duas pontas e o servidor
**não exige certificado de cliente** — o bloqueio é de camada 7, não de mTLS. Também não há A1 ICP-Brasil neste
ambiente para testar mTLS.

Nenhuma dessas referências é **evidência de homologação**: a célula de DF-e segue em `TESTED_LOCAL`.

## 27. Contingência: o que a fonte oficial dá e o que não dá (2026-12-03)

**Oficial, do leiaute** (`leiauteNFe_v4.00.xsd`, `enumeration` de `tpEmis`): 1 Normal; 2 Contingência FS; 3 Regime
Especial NFF (NT 2021.002); 4 Contingência DPEC; 5 Contingência FSDA; 6 Contingência SVC-AN; 7 Contingência SVC-RS;
9 Contingência off-line da NFC-e e da NF-e com DANFE Simplificado Tipo 2. O módulo `app/nfe/contingencia.py` fixa
os códigos e um teste compara o conjunto com o XSD — se o leiaute mudar, o teste quebra.

**Oficial, do portal** (mesma página `76f9367e…` já registrada): seção "Autorizadores em contingência" lista as UFs
por SVC. Extraído do HTML salvo para `data/contingencia_uf.json`:

| SVC | UFs | Quantas |
|---|---|---|
| **SVC-AN** | AC, AL, AP, CE, DF, ES, MG, PA, PB, PI, RJ, RN, RO, RR, RS, SC, SE, SP, TO | 19 |
| **SVC-RS** | AM, BA, GO, MA, MS, MT, PE, PR | 8 |

**Não disponível:** o schema do evento **EPEC** (`e110140`) não está nos pacotes recebidos (que trazem 110001,
110300 e 412140) nem nas varreduras feitas. Sem ele não há campo nem ordem oficiais para emitir EPEC — e inventar
seria pior do que não ter. Registrado como **D28**.

Consequência para a matriz: a célula de contingência da NF-e sai de `NOT_STARTED` para **`IN_PROGRESS`** —
classificação dos modos e roteamento UF → SVC implementados e testados; **emissão em contingência não**. Nenhum
modo além do normal está `disponivel=True`, e o motivo aparece em texto para a tela.

## 28. Reforma tributária: alíquotas que a lei fixa em número (2026-12-03)

**Fonte:** LC 214/2025, texto integral do Planalto, salvo em `sources/oficiais/insumos-2026-12-03/lc-214-2025.htm`
(5.403.993 bytes, sha256 `cfb0dd3c…`).

Uma hipótese minha caiu no caminho: comecei pela **Lei 14.902/2024** e ela trata de tributação de **veículos**
(IPI, pegada de carbono), não das alíquotas de IBS/CBS de transição. O arquivo foi descartado, e a fonte correta é
a LC 214/2025.

| Tributo | Competência | Alíquota | Fundamento |
|---|---|---|---|
| CBS | **2026** | **0,9%** | art. 346 |
| CBS | 2027-2028 | **não fixada na lei** | art. 347: referência reduzida em 0,1 p.p.; 2027: 10,4% na Tabela de Alíquotas da CBS (Resolução do Senado Federal 61/2026: 10,5%), a mesma do comunicado conjunto de 23/12/2026 |
| CBS | 2029+ | **não fixada** | arts. 353 a 359 (2027-2033) e 366/369 (2034-2035) |
| IBS | 2026 | **não fixada** | 2026 é ano de teste da CBS; a lei não fixa IBS |
| IBS | **2027-2028** | **0,10%** (0,05% estadual + 0,05% municipal) | art. 294, III, "a" e art. 344 |
| IBS | **2029** | **0,30%** | art. 294, III, "b" |
| IBS | **2030** | **0,60%** | art. 294, III, "c" |
| IBS | **2031** | **0,90%** | art. 294, III, "d" |
| IBS | **2032** | **1,20%** | art. 294, III, "e" |
| IBS | 2033+ | **não fixada** | art. 294, III, "f": percentual integral por lei específica |

Dois comportamentos que o código adota e o teste tranca:

1. **onde a lei delega, o motor recusa** (`AliquotaNaoFixadaEmLei`, com o artigo no texto do erro). "0,1% por
   analogia" em 2026 é exatamente o erro que o projeto proíbe;
2. **o número é conferido contra o texto salvo**: um teste procura `0,9%` no art. 346 e `0,1%`/`0,3%`/`0,6%`/`0,9%`/`1,2%` no
   art. 294. Transcrição errada quebra no teste, não na nota.

Isto é a **alíquota**, não o grupo XML: emitir NF-e com `IBSCBS` continua bloqueado até o pacote oficial de
schemas da reforma entrar em `sources/` com hash — a recusa de `app/nfe/reforma.py` não foi alterada.

## 29. Pacotes oficiais baixados do portal (2026-12-03)

Os links foram **extraídos do HTML** da página oficial de esquemas
(`listaConteudo.aspx?tipoConteudo=BMPFMBoln3w%3D`), não digitados. Quatro pacotes baixados, validados como ZIP e
registrados em `sources/manifest.yaml` com sha256:

| Pacote | Bytes | sha256 | O que contém |
|---|---|---|---|
| PL 010h v1.03 (13/11/2026) | 52.038 | `bcbf6b27…` | `leiauteNFe`, `nfe_v4.00`, `tiposBasico`, `DFeTiposBasicos` |
| Evento EPEC v1.01 (30/05/2014) | 13.991 | `b41ad266…` | `e110140`, `envEPEC`, `leiauteEPEC`, `procEPEC`, `retEnvEPEC` |
| Eventos RTC NT 2025.002 v1.40 (27/07/2026) | 24.056 | `a4c57ce9…` | `e112110`…`e112150`, `e211xxx`, `e212xxx`, `e412xxx` |
| Distribuição DF-e v1.04 (03/07/2026) | 7.199 | `9bd6d478…` | `distDFeInt`, `retDistDFeInt`, `resNFe`, `resEvento` |

**Achado que muda o diagnóstico da F6:** os quatro XSD de NF-e do pacote 010h são **byte-idênticos** aos que o
repositório já tinha (`leiauteNFe_v4.00.xsd` 357.036 B, mesmo sha256). Ou seja: o leiaute vigente **já está** aqui, e
o que falta para emitir IBS/CBS não é schema — é a regra de vigência e os códigos (`CST`, `cClassTrib`) da NT
2025.002.

**D28 resolvido:** o pacote do EPEC trouxe `e110140_v1.00.xsd` e companhia. `app/nfe/epec.py` monta, assina e valida
o `envEPEC` contra o XSD oficial; a transmissão ao autorizador de contingência continua pendente (endpoint de SVC e
fluxo de entrada/saída), e isso está na matriz, não escondido.

Ordem e hierarquia do EPEC que o XSD impõe (e que não se adivinha): `detEvento` = `descEvento`, `cOrgaoAutor`,
`tpAutor`, `verAplic`, `dhEmi`, `tpNF`, `IE`, `dest`; e `vNF`/`vICMS`/`vST` ficam **dentro de `dest`**, junto de
`UF` e CNPJ/CPF.

## 30. IBS/CBS no XML: o XSD ensinou quatro coisas que a leitura não ensinaria (2026-12-03)

O grupo `IBSCBS` (`TTribNFe`, `minOccurs="0"`) agora é gerado por `app/nfe/reforma.py` e o XML assinado **passa no
`nfe_v4.00.xsd`**. Até chegar lá, a validação recusou quatro vezes — cada recusa corrigiu uma suposição:

| Suposição minha | O que o XSD exigia |
|---|---|
| alíquota com **vírgula** (`0,0500`), "padrão brasileiro" | **ponto** (`0.0500`): `TDec_0302_04RTC` tem `pattern` com `\.` |
| totalizador com `gIBS/vIBSUF` | `gIBS/gIBSUF/vIBSUF` — o total **agrupa por ente**, como o item |
| totalizador com só os valores | `vDif` e `vDevTrib` são **obrigatórios** (zero é o valor, omitir não é) |
| totalizador sem crédito presumido | `vCredPres` e `vCredPresCondSus` **obrigatórios**, mesmo zerados |

Estrutura final do item (`TCIBS_NFe`): `vBC`, `gIBSUF{pIBSUF,vIBSUF}`, `gIBSMun{pIBSMun,vIBSMun}`, `vIBS`,
`gCBS{pCBS,vCBS}`.

**O que o motor não escolhe:** `CST` (`\d{3}`) e `cClassTrib` (`\d{6}`) — o XSD valida o **formato**, não o
significado; são códigos de tabela da NT 2025.002 e vêm do chamador. O motor calcula os valores a partir da base e
das alíquotas, com o arredondamento de sempre (ADR-009).

O teste antigo (`test_nfe_reforma.py`) prendia a **recusa** e foi substituído por `tests/test_nfe_reforma.py`,
que prova o contrário — inclusive a validação no XSD. Manter o teste antigo seria prender o projeto ao passado.

## 31. Eventos RTC (NT 2025.002): cinco eventos do emitente no XML (2026-12-03)

Pacote oficial: `Eventos_RTC_NT2025.002_v1.40.zip` (sha256 `a4c57ce9…`), instalado em
`src/notasbr/schemas/nfe-eventos-rtc-1.00/` (17 XSD) e registrado em `data/xsd_manifest.json`.

Implementados e testados contra o XSD oficial — os cinco do **emitente** (`1121xx`):

| `tpEvento` | `descEvento` (literal) | Campo específico |
|---|---|---|
| 112110 | Informação de efetivo pagamento integral para liberar crédito presumido do adquirente | `indQuitacao` |
| 112120 | Importação em ALC/ZFM não convertida em isenção | `gConsumo{nItem, vIBS, vCBS, gControleEstoque{qtde, unidade}}` |
| 112130 | Perecimento, perda, roubo ou furto durante o transporte contratado pelo fornecedor | `gPerecimento{nItem, …, gControleEstoque{qPerecimento, uPerecimento, vIBS, vCBS}}` |
| 112140 | Fornecimento não realizado com pagamento antecipado | `gItemNaoFornecido{nItem, …, gControleEstoque{qNaoFornecida, uNaoFornecida}}` |
| 112150 | Atualização da Data de Previsão de Entrega | `dPrevEntrega` |

**Quatro coisas que só o XSD ensinou** (cada uma virou correção, não suposição):

1. `descEvento` é **literal com acento**; sem acento o `enumeration` recusa;
2. `gConsumo`, `gPerecimento` e `gItemNaoFornecido` exigem o **atributo `nItem`** (número do item da NF-e);
3. esses grupos exigem `gControleEstoque` com quantidade e unidade — não são opcionais;
4. em `112130`, o controle de estoque exige ainda `vIBS`/`vCBS` de **estorno** de crédito.

**Escopo declarado:** os eventos do adquirente (`2111xx`), das manifestações de transferência de crédito (`2121xx`) e
os do **Fisco** (`4121xx`) **não** são gerados. Os do Fisco não são emitidos por contribuinte; os demais estão em
`EVENTOS_PENDENTES` com o motivo escrito, para ninguém supor cobertura que não existe.

Envelope: cada `e1121xx_v1.00.xsd` declara **só `detEvento`** — validar o `envEvento` contra ele falha sempre. O
`detEvento` é validado no XSD do tipo e o envelope no schema genérico (`nfe-evento-1.00/envEvento_v1.00.xsd`).

## 32. Eventos RTC: rota, serviço e persistência (2026-12-04)

`POST /v1/nfe/{chave}/eventos-rtc` e `GET /v1/nfe/{chave}/eventos-rtc` registram e listam os eventos da reforma.
A URL vem da tabela `webservices_sefaz` (`NFeRecepcaoEvento`) — **sem linha cadastrada, a rota recusa** com
`TRANSMISSAO_NAO_DISPONIVEL` (status 501, origem `INTERNO`) em vez de inventar host.

**Atualização de 2026-12-15 — o catálogo passou a ter o endereço de `NFeRecepcaoEvento`.** Até então
`data/endpoints_nfe_acbr.json` não trazia nenhuma linha do serviço (o conversor grafava a chave do INI errada) e
cancelamento, carta de correção, manifestação e eventos da RTC respondiam 501 em qualquer UF. Agora
`data/endpoints_nfe_oficial.json` traz as 27 UF x 2 ambientes, extraído das páginas oficiais "Relação de Serviços Web"
(Portal Nacional, produção e homologação, e Portal SVRS; `sources/oficiais/webservices-nfe-2026-12-15/`) por
`scripts/extrair_webservices_nfe.py`. O autorizador de cada UF é o da seção da página (10 UF próprias, MA na SVAN, 16
na SVRS). Os eventos da RTC usam a linha de `autorizador = 'SVRS'` (um único endereço por ambiente) e o 211122 usa o
AN. A NF-e autorizada na SVC (`tpEmis` 6/7) é consultada e cancelada na SVC (Anexo III §2.1.3.4 c, f); CC-e fica no normal. A manifestação do destinatário usa a linha `AN` (`cOrgao` 90), não a UF da chave. NFC-e (65): a página oficial da NFC-e
(Portal SVRS) cobre AM, GO, MS, MT, PR, RS e SP, e o evento do 65 sai dela nessas UF; nas outras 20 não há relação UF ->
autorizador oficial da NFC-e e vale a linha de terceiro (ACBr), sem herdar a do 55 nem a SVRS. Testes: `tests/test_nfe_endpoints_oficiais.py` e
`tests/test_nfe_eventos_endpoints_rotas.py`.

Persistência em `nfe_eventos_rtc` (migration **0022**), única por
`tenant + chave + tipo + sequência`. Guarda o **XML assinado** — é a evidência do que foi enviado.

Só grava o que o autorizador aceitou: `135` (registrado) e `573` (já registrado, marcado como tal). Recusa dele vira
**422 com o `cStat`**, não 500: o autorizador respondeu, e responder "volte depois" esconderia o motivo.

`nSeqEvento` é sempre **1** no XML — como na manifestação —, e a unicidade fica com a nossa coluna `sequencia`. Repetir
o mesmo evento é permitido e vira sequência 2, 3…; o schema do evento não tem série própria por chave.

Célula da matriz segue `TESTED_LOCAL`: sem protocolo real gravado, `HOMOLOGATED` seria mentira (A5).

## 33. Inventário mestre externo e complemento 3 (2026-12-04)

O proprietário mantém um **inventário mestre fora do Git**: `C:\Users\lmpra\Documents\deepseek-harness\default-workspace\insumos-open-notas\inventario-mestre`
com `arquivos.csv` (598 arquivos, SHA-256 calculado), `duplicados.csv`, `checklist-consolidado.csv` e snapshots de
evidência. Ele é **consulta**, não fonte de verdade: o que vale é o arquivo registrado aqui em `sources/` com hash.

O complemento 3 trouxe 11 arquivos baixados (conferidos byte a byte) e 3 tentativas registradas como bloqueadas:

| Item | Situação | Uso |
|---|---|---|
| MOC DF-e (oficial) | COLETADO | complementa as NT 2014.001/2014.002 |
| NT 2014.002 **v1.11** (nov/2021) por URL alternativa | COLETADO, **histórico** | o repositório já tem a **v1.40** (jul/2026); a v1.11 **não** substitui |
| NFS-e: documentação do painel, guia v1.4, Anexo V (XLSX), roteiro de procuração | COLETADO | painel e leiaute; o ZIP municipal do inventário deu **404** |
| Centi (OpenAPI/Swagger/doc) | COLETADO, **terceiro** | comparação de mercado; **não** é fonte de regra nem autoriza endpoint |
| `pynfse-nacional` 0.9.5 (sdist) + metadata PyPI | COLETADO, **AGPL-3.0-only** | referência de comportamento; **código não incorporado** |
| SEFIN Swagger/OpenAPI, ZIP municipal, `DFeDistUF` | **BLOQUEADO** (403/404/formato) | registrado para não repetir tentativa |

**Licença:** o `pynfse-nacional` é **AGPL-3.0-only** (confirmado lendo o `LICENSE` dentro do sdist, 57 arquivos). Este
repositório não é AGPL; incorporar código obrigaria a relicenciar tudo. Fica como referência, sem cópia de trecho.

**Versões conferidas:** `NT-2014.002-v.1.40.pdf` (jul/2026) e `NT-2014.001-v.1.41.pdf` (ago/2026) estão em
`sources/oficiais/insumos-2026-12-03/nfe/notas-tecnicas/`; a v1.11 nova é mais antiga que a que já estava aqui.

## 34. NFC-e assíncrona e consulta de recibo local (2026-12-05)

O leiaute oficial do lote assíncrono usa `indSinc=0`; o retorno de processamento expõe `nRec` e deve ser
reconciliado por `consReciNFe`/`retConsReciNFe`. O MOC limita `nRec` a 1–15 dígitos e descreve os estados de
processamento por `cStat` antes da existência de `protNFe`.

Fonte primária: [MOC 7.0 — Visão Geral do CONFAZ, páginas 75–76](https://www.confaz.fazenda.gov.br/legislacao/arquivo-manuais/moc7-visao-geral.pdf#page=75).
Os schemas correspondentes já estão no pacote local `tests/fixtures/schemas/nfe-4.00/`, incluindo
`consReciNFe_v4.00.xsd` e `retConsReciNFe_v4.00.xsd`.

Implementação desta fatia: `PedidoNfceIn.sincrono=false` monta o lote e persiste o recibo somente para retorno
em processamento; `nfce_consultas_recibo` registra fila, tenant, chave, estado e tentativas; as rotas de consulta
e simulação são locais e nunca gravam protocolo ou XML autorizado. O transporte oficial `consReciNFe`, certificado,
homologação e produção continuam explicitamente fora do escopo autorizado.

## 35. NT009 v1.02 — Anexo VI publicado; endpoints e XSD ainda separados (2026-12-08)

O Portal RTC atualmente lista a **NT009 v1.02** e seu **Anexo VI v1.04.02**. O XLSX oficial está
versionado em `sources/oficiais/anexovi-leiautesrn_rtc_ibscbs-v1-04-02-nt009.xlsx` e registrado como
`F-ANEXO-VI-RN-1.04.02` em `sources/manifest.yaml` (297.879 bytes, SHA-256
`5c585d80f6c789bd0180131ae526829ced4a4833d89c7d0c323be8965c319697`). A regra E0237 está na aba
`RN DPS_NFS-e`, linha 357; E0314 na linha 451; E0330 na linha 465.

Fonte oficial do XLSX: <https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/rtc/anexovi-leiautesrn_rtc_ibscbs-v1-04-02-nt009.xlsx>.
Índice RTC: <https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/rtc/rtc>.

O XLSX prova a publicação do leiaute e das regras, **não** prova por si só quais XSD ou URLs operacionais
estão ativos em cada ambiente. O comunicado de 04/12, atualizado em 07/12, anunciou Releases 1–3 em
Produção para 08/12 e endpoints v1.02 novos com convivência temporária dos v1.01; a página de atualizações
consultada em 08/12 ainda listava Release 3 em Produção Restrita em 07/12. Registramos essa diferença como
estado operacional não confirmado e não fizemos chamadas de emissão, consulta, cancelamento ou transmissão.

## 36. NT 2025.002-RTC v1.61, NT 2026.011-RTC v1.00, NT 2026.010 v1.10 e PL 010i v1.02 (2026-12-14)

Fontes em `sources/oficiais/nfe-rtc-v161-2026-12-14/` (manifesto: `F-NFE-NT-2025-002-RTC-V1-61`,
`F-NFE-NT-2026-011-RTC-V1-00`, `F-NFE-NT-2026-010-V1-10`, `F-XSD-NFE-PL-010I-V1-02`), baixadas pelo dono do portal da
NF-e. Nada foi transmitido.

**Schemas.** O PL 010i v1.02 troca `leiauteNFe_v4.00.xsd` e `DFeTiposBasicos_v1.00.xsd` (os outros três da pasta `NFe/`
são byte-idênticos aos do 010h) e os 16 schemas de evento RTC, e traz quatro eventos novos (`e211122`, `e211134`,
`e412150`, `e412154`). Única mudança que invalida XML que o 010h aceitava: `gTransfCred/competApur` obrigatório (ADR-020).

**Diff v1.53 → v1.61 (item da NT → arquivo → teste).**

| Item | Vigência | Código | Teste |
|---|---|---|---|
| campos novos `nDPI`, `indBemMovelUsado` 2/3, `gRedBC`, `indTransicao408`, `competApur`, `dPerda`, `xDecPag` | etapa 1 (14/12/2026) | `app/contrato_v2/grupos.py`, `pedido.py` | `tests/test_nfe_rtc_v161.py` (XML validado no PL 010i) |
| `vItem` (VB01) e `vNFTot` (W60), fórmula VB01-10 e soma W60-10 | já (campos); obrigatórios na etapa 3 | `app/nfe/totais.py` (`valor_item`, `vNFTot`), `pedido.py` | idem |
| `vBCIBSCBS` facultativo (W35-10 removida) | etapa 1 | o motor continua informando o total (soma dos itens), o que o XSD aceita | suíte existente |
| UB16a-10 (1308) | etapa 1 | `app/contrato_v2/regras_rtc.py` | idem |
| UB122a-05 (215, literal do `xDecPag`) | etapa 1 | XSD (enumeração) | idem |
| N11-10 (966) alterada | v1.61, imediata | `regras_rtc.py` | idem |
| W11-10 e W16-10 (exceção do `nDPI`) alteradas | v1.61, imediata | `app/nfe/totais.py` | idem |
| I07-10/20/30, UB16a-20/30, UB16b-10, UB16c-10, UB56a-10/20, UB118a-20/30/40 | etapa 2: 22/02/2027 hom., 22/03/2027 prod. | `regras_rtc.py` | idem, véspera e dia |
| VB01-05 (1137), W60-05 (1004), I17c-10, UB12-05, UB122-20/30/40 | etapa 3: 29/03/2027 hom., 26/04/2027 prod. | `regras_rtc.py` | idem, véspera e dia |

**Pendências nomeadas (sem fonte versionada ou sem grupo montado).** As regras das tabelas de CST, de `cClassTrib` e de
crédito presumido deixaram de ser pendência em 2026-12-17 (`app/rtc/nfe.py`, item 37). Continuam: UB62-10, UB116-40,
UB118a-10; as alíquotas do `gIBSCBSMono`, que dependem da Tabela de Combustíveis do IBS e da CBS, ainda não publicada
(UB89b-10 e UB99b-10 também são "implementação futura"); nota de crédito e de débito (`finNFe` 5/6 seguem
`409 CAPACIDADE_INDISPONIVEL`, então `tpNFDebito` 09 e a B25.1-30/1289 dos tipos 03 e 08 não têm onde ser aplicadas);
grupos ainda não montados: `emit`/`dest` `gIdentificacaoAdicional`, `gContranotaPR`, `cCIBObra` (C24 a C27, E22, E23),
`det/gPagAntecipado` (VD01 a VD03); `comb/identProd`. A v1.61 removeu UB62a-10 e UB63-10, que o motor não aplicava.

**Compra governamental na NF-e (desde 2026-12-26).** `ide/gCompraGov`, `gTribCompraGov` e `ICMSPrevistoPagtoAntecip` são
montados na NF-e 55 pelo `/v2` (`app/nfe/compra_gov.py`, `app/rtc/nfe.py`, `tests/test_nfe_compra_gov.py`): BB01-10,
BB05-10 a BB05-180, B25-80, UB18-20 e UB37-20 (homologação 29/03/2027, produção 26/04/2027), UB56-20 (exceção 6), UB28-10, UB47-10, UB66-10, UB82a-10/20/30 e,
da NT 2026.008 v1.02, NB01-10/20/30. A nota não tem regra que confira o valor de `pRedutor`: o motor usa o informado.
A BB02-10 (1008) e a B34-10 (1140) estão riscadas na v1.61, não existem na v1.62 e não são aplicadas (`docs/DECISOES.md`,
"Regras riscadas").

**NT 2025.002-RTC v1.62 (23/12/2026, imediata; `F-DFE-20261223-NFE-NT-2025-002-V1-62-RTC-NF-E-IBS-CBS-IS-261223-1900`).** Substitui a v1.61, que fica como histórico, e ajusta a NF-e e a NFC-e ao adiamento para 01/03/2027: B25-80, UB18-10, UB37-10,
UB56-20, UB95a-20 e UB100-10. O que muda no motor está em `docs/DECISOES.md` ("NT 2025.002-RTC v1.62").

**Motor tributário (não alterado neste lote).** A v1.60 cria a redução de base dos arts. 406/407 (`gRedBC`) e o
enquadramento do art. 408 (`indTransicao408`, CBS com alíquota zero aceita); o cálculo de `app/tributario/` não produz
esses grupos nem a base reduzida.

**Eventos (NT 2026.011 v1.00).** Substitui a parte de eventos da NT 2025.002. Implementados: 112110 a 112150 (agora
citando a NT nova; o 112110 ganhou a P01-01/1354, produção só em 2028) e os novos 211122 (AN, `cOrgao` 91, autor 1
ou 2, um `gCreditoCBS` por item) e 211134 (autor destinatário, `indAceitacao`), com geração, XSD, envio pelo transporte
falso e `procEventoNFe` (`montar_proc_evento`), recusados antes de 11/01/2027 (homologação) e 18/01/2027 (produção).
Pendentes: 412150 e 412154 (autor Fisco); 112124, 112160, 211114, 211118, 211144, 211154, 211158, 211170, 211180 e
211190 (produção em 05/04/2027, **sem schema** no PL 010i v1.02); 2111xx/2121xx anteriores (sem modelo de dados). A
rota `POST /v1/nfe/{chave}/eventos-rtc` aceita 112110 a 112150, 211122 e 211134 (`tipo_autor`, `uf_autor`,
`ind_aceitacao` e `creditos_cbs` validados na entrada). Destino pela seção 2.1 da NT 2026.011: o 211122 vai à
linha `AN` da tabela de serviços; os demais (112110 a 112150 e 211134, todos na lista da 2.1) à linha com
`autorizador = 'SVRS'`, nunca à UF da chave. Sem a linha (ou com URLs diferentes para a SVRS), recusa com
`TRANSMISSAO_NAO_DISPONIVEL`. O `cOrgao` continua sendo a UF da chave (P08 da parte genérica, seção 2.32:
"Informar o código da UF para este evento"). `uf_autor` só com `tpAutor` 2.

**DANFE (NT 2026.010 v1.10).** O DANFE A4 segue o Anexo III.02 do MOC 7.0 (`app/danfe/a4_desenho.py`). Não havia implementação da v1.00 no DANFE A4. Entrou o bloco "Total do IBS/CBS/IS"
(item 4.1) e o "VALOR TOTAL DA NOTA" pelo `vNFTot` quando informado (4.11, novo na v1.10). Pendentes: campos do
emitente (4.2), colunas de IBS/CBS/IS por item (4.3) com as regras de monofásico Ad Rem e do IS (4.4 e 4.5, novas na
v1.10), quadros facultativos (4.6), QR Code no modelo 55 (4.7) e os valores comerciais transitórios (4.8 a 4.10), que
não estão no XML e a NT não autoriza inventar.

## 37. CST, cClassTrib e crédito presumido nas regras da NF-e e do CT-e (2026-12-17)

**Tabelas.** `app/tax/data/tabelas_rtc_svrs.json` (gerado por `scripts/extrair_tabelas_rtc.py`, `--check` nos testes) tem
coluna para todos os modelos: `nfe` (104 códigos), `nfce` (40), `cte` (12), `cteos` (12), `nf3e` (15), `bpe` (9), `bpeta`
(8) e `bpetm` (3), entre outros. Passaram a ser extraídos `IndPermiteCredPres`, `IndMonoVal`, `IndMonoRetem`, `IndMonoRet`
e `IndPbioDiferenca`; a planilha do IT 2025.002 v1.71 (`F-INS-tabelas-e-informes-tabela-it-2025-002-v-1-71-cclasstrib`),
que usa os nomes que a NT cita (`ind_gCredPresOper`, `ind_gMonoPadrao`, `ind_gMonoReten`, `ind_gMonoRet`,
`ind_gpBioDiferenca`), dá o mesmo valor nos 173 códigos. O `indDecPag` não está na página e vem da planilha do cCredPres
v1.70 (`F-INS-tabelas-e-informes-it-2025-002-v-1-70-ccredpres`); divergência entre ela e a página nas colunas comuns aborta
a extração. O código 620003 tem só `IndMonoDif` ("com diferimento"), sem grupo no leiaute da v1.61: nenhuma regra o usa.

**Desde 2026-12-26** o cClassTrib vem da planilha do IT 2025.002 v1.80 (`F-PORTAL-NFE-20261223-CCLASSTRIB`, 182 códigos: `nfe` 114,
`nfce` 39, `nfcom` 17), com o início de vigência da página da SVRS nos 173 comuns; as contagens acima são as da v1.71.

**Regras ligadas.** A lista com número e rejeição está em `app/rtc/nfe.py` (NT 2025.002-RTC v1.61) e em `app/cte/ibscbs.py`
(NT CT-e 2025.001 v1.14b §5, 2026.004 v1.02 §3 e 2026.005 SN v1.02 §6), com o que fica com o autorizador. Testes:
`tests/test_rtc_documentos.py` e `tests/test_rtc_documentos_cte_rotas.py`.

## 38. NF-e e NFC-e de 2027: NT 2026.008 v1.02, Resolução do Senado 61/2026 e PL 010i v1.03 (2026-12-22)

**Fontes** em `sources/oficiais/nfe-2027-2026-12-22/`: `F-NFE-NT-2026-008-V1-02`, `F-SENADO-RSF-61-2026` e
`F-XSD-NFE-PL-010I-V1-03`. Já estavam no repositório a NT 2025.002-RTC v1.61 e a NT 2026.005 v1.01.

**Schemas.** O PL 010i v1.03 (21/12/2026) troca três arquivos em relação à v1.02: `leiauteNFe_v4.00.xsd` (`cIdentProd` até
500), `DFeTiposBasicos_v1.00.xsd` (`IBSCBSTot/vBCIBSCBS` opcional) e `e110001_v1.00.xsd` (evento 110300 na lista). Nenhum
XML válido na v1.02 deixa de ser válido. O ZIP anterior fica como histórico.

**Regras** (ADR-024): as que têm data estão em `app/nfe/vigencias.py`; as do Simples Nacional, em `app/rtc/simples_nfe.py`.
A UB56-20 (CBS de 2027 em diante) não repete a exceção de ZFM/ALC da UB56-10: na área incentivada, a CBS zero de 2027 pede
o `gALCZFMCBS`.

**Alíquota efetiva do `gTribSN`.** A NT 2026.005 traz os campos, não a conta ("O CGIBS e RFB usarão os mesmos algoritmos").
Os Anexos XVIII a XXII da LC 214/2025 dão a partilha do mês (`POST /v1/tributario/simples/previa`), não a do item. O valor
por item é informado por quem emite; o motor não o confere.

## Tributos aproximados ao consumidor (Lei 12.741/2012)

`sources/oficiais/lei-12741/`, baixadas do Planalto em 01/01/2027 (hash em `sources/manifest.yaml`):

- `l12741.htm`: Lei 12.741/2012, art. 1º (a informação no documento fiscal da venda ao consumidor).
- `d8264.htm`: Decreto 8.264/2014, art. 2º (três resultados, um por ente, em campo próprio ou nas informações
  complementares), art. 8º (facultativo ao MEI) e art. 9º (a ME/EPP pode informar só a alíquota do Simples).
