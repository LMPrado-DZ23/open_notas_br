# ADR 0030 — DC-e: pacote de XSD vigente, quem emite e quem responde pela declaração

- **Estado:** aceito
- **Escopo:** `src/notasbr/schemas/dce-1.00/`, `app/dce/`, `/v1/dce`, `/v2/dce/documentos`, DACE, matriz da DC-e
- **Data:** 2026-12-15

## Contexto

A Declaração de Conteúdo eletrônica (DC-e) foi criada pelo Ajuste SINIEF 05/2021 para substituir a declaração de
conteúdo em papel do Protocolo ICMS 32/2001 (Manual DC-e, Visão Geral, §2). Todas as fontes estão no insumo do dono
(`sources/oficiais/insumos-2026-12-03/dce/`, sha256 em `sources/manifest.yaml`, entradas `F-INS-dce-*`) e na página de
serviços baixada em 15/12/2026 (`sources/oficiais/dce-servicos-2026-12-15/`, entrada `F-SVRS-DCE-SERVICOS`):

| Fonte | O que define |
|---|---|
| Manual DC-e, Visão Geral v1.0 (out/2021) | modelos de emissão (§2.2.3), chave (§2.2.4), serviços (§5), evento (§3.1, §5.5), contingência off-line (§7) |
| Anexo I v1.0 | leiaute (grupos A a ZZ) e regras de validação |
| Anexo II v1.0 | DACE (completa e resumida) e QR Code |
| Anexo III v1.10 (out/2023) | credenciamento de fisco, marketplace, emissão própria, transportadora e Correios (ECT) |
| NT 2024.001 v1.40 (dez/2026) | ECT (`tpEmit` 4), `tpEmis` 2, novos campos de informação adicional, regras B02-20, C02-30 (MEI), I06-10 |
| `PL-DCe-v1.00a.zip` | pacote original (2023/abr-2024) |
| `PL-DCe-v1.00a-NT2024.001v1.00.zip` | pacote da NT 2024.001 (arquivos de 04/10/2024) |
| `PL-DCe-100-BT2024.001-SVD-v1.00.zip` | serviço de distribuição (`distDCe`, `distDCeAut`, abr/2026) |
| `svrs-dce-servicos.html` | "Ambiente Nacional da DCe": um único autorizador, hosts `dce.fazenda.pr.gov.br` |

**O modelo é o 99**: Anexo I, campo B04 ("99=Declaração de Conteúdo eletrônica"); `TModDCe` do
`tiposGeralDCe_v1.00.xsd` (enumeração única `99`); NT 2024.001 §3.1, posição 4 da chave.

## Decisão

### 1. Pacote vigente: `PL_DCe_v1.00a_NT2024.001v1.00`

Comparação arquivo a arquivo (Python, sem executar nada do pacote; `tests/test_dce_fontes.py` repete):

- o pacote original (`PL-DCe-v1.00a`) tem `tpEmit` `[0-2]`, o grupo `EmpEmisProp`, `tpEmis` 1/9 nos comentários e não
  conhece a ECT — está superado pela NT 2024.001 v1.00 (set/2024);
- o pacote da NT acrescenta `tpEmit` 3 (transportadora) e 4 (ECT), o grupo `ECT`, `infAdECT`/`obsEmit`/`obsFisco`/
  `obsECT`, o grupo obrigatório `infSolicDCe` e restringe a UF da chave (`TChDFe`); o `TtpEmis` aceita **1 e 2** (a NT
  v1.10 corrigiu o manual, que dizia 9, "conforme está no SCHEMA");
- as versões 1.10 a 1.40 da NT mudam só regras e documentação, sem pacote novo; a v1.40 é a da fonte;
- o pacote **SVD** (distribuição) não tem serviço na página oficial nem seção no manual: fica fora desta entrega
  (célula N/A na matriz).

Vendorização em pasta plana (`src/notasbr/schemas/dce-1.00/`, bytes sem alteração, sha256 em
`data/xsd_manifest.json`), com a pasta `dce/` do pacote para o documento. Uma divergência do próprio pacote: a pasta
`consulta/` tem um `dceTiposBasico_v1.00.xsd` diferente (sem `infSolicDCe`, `tpEmit` `[0-3]`, `cPais` opcional) que
**nenhum** esquema da consulta inclui; ele não é copiado (os demais arquivos repetidos são idênticos byte a byte).

### 2. Quem pode emitir neste motor, e o que muda na chave, na assinatura e na responsabilidade

O manual prevê cinco emissores (Visão Geral §2.2.3; Anexo III §2; NT 2024.001 `tpEmit`). A chave leva o CNPJ **de quem
assina** (NT 2024.001 §3.1: "CNPJ da SEFAZ, Marketplace, Transportadora, Usuário emitente ou ECT", campos C02, D02,
D09, D13 ou D19), e a assinatura é conferida contra esse CNPJ-base (Anexo I, F03 a F06):

| `tpEmit` | Quem | Grupo D | CNPJ na chave e no certificado | Usuário emitente (`emit`) | Neste motor |
|---|---|---|---|---|---|
| 0 | aplicativo do fisco | `Fisco` | da SEFAZ (F04/F06, rejeições 227/225) | CPF/CNPJ/idOutros | **não**: assinatura só do fisco |
| 1 | marketplace | `Marketplace` (CNPJ, nome, site) | do marketplace (F05, 224) | CPF, CNPJ de não contribuinte ou idOutros | **sim** |
| 2 | emissão própria | nenhum (C02-40, 503) | do próprio usuário emitente (F03, 213) | só CNPJ de não contribuinte (C02a-20, 407) | **sim** |
| 3 | transportadora | `Transportadora` (CNPJ, nome) | da transportadora (F05a, 223) | CPF, CNPJ de não contribuinte ou idOutros | **sim**; habilitação no CCC é do autorizador (D16-20, 266) |
| 4 | Correios (ECT) | `ECT` | da ECT (D19-10, 700) | — | **não**: exclusivo da ECT; o evento só aceita `tpEmit` 0-3 ("3=Transportadora ou ECT"), sem regra de como a ECT o preenche |

Consequências que o motor aplica antes de assinar (409/422 com a regra citada):

- o tenant é **quem assina**: o CNPJ do grupo D (marketplace/transportadora) ou do `emit` (emissão própria) tem de ter o
  mesmo CNPJ-base do certificado ativo do tenant;
- emissão por CPF ou `idOutros` exige marketplace ou transportadora (C02a-20, 407);
- o evento de cancelamento leva `CNPJAutor` = CNPJ da chave (P09-44, 574), o `tpEmit` da DC-e e o identificador do
  usuário emitente igual ao do `emit` (2P07-10 a 2P08a-10, 299), assinado pelo mesmo CNPJ-base (P91);
- **responsabilidade**: o conteúdo é declarado pelo usuário emitente (grupo `infDec`, com os dois textos fixos do Anexo
  I, ZA02/ZA03, que o motor escreve sem aceitar outro texto); o marketplace/transportadora responde pela assinatura e
  pela numeração (a série e o número são da chave do assinante).

### 3. A DC-e não é documento fiscal de venda

Visão Geral §2.2: "com o intuito de documentar operações para as quais o documento fiscal não é exigido"; §2.2.2:
"por pessoa física ou jurídica, não contribuinte, no transporte de bens e mercadorias na hipótese de não ser exigido
documento fiscal"; §2.3.1: "não desobriga a emissão de Nota Fiscal eletrônica [...] e nem os substitui". Regra C02-30
(rejeição 812): CNPJ contribuinte de ICMS é bloqueado; a NT 2024.001 v1.40 abre a exceção do MEI para consumidor final
pessoa física (CPF ou idOutros), com produção em 27/01/2027 e homologação em 06/01/2027.

O motor não tem o cadastro de contribuintes, então pede a **declaração** do enquadramento no pedido
(`emitente.condicao`: `nao_contribuinte` ou `mei_consumidor_final`) e recusa (422 `REGRA_LEIAUTE`, C02-30): a exceção do
MEI com destinatário CNPJ, e com data de emissão anterior à vigência da NT no ambiente. Não há campo de venda no
leiaute (sem preço de venda, CFOP ou tributo), e o texto da declaração é fixo.

### 4. Conflitos entre fontes, e qual vale

1. **`infSolicDCe`**: o XSD vigente o exige (1-1, `xSolic` de 0 a 2000), e o Anexo I (ZB01-10, 229) o reserva ao fisco.
   Vale o XSD, que é a primeira validação do autorizador (D02, 215): o motor escreve `<infSolicDCe><xSolic/></infSolicDCe>`.
   **Pendência**: confirmação do autorizador (SEFAZ-PR, Ambiente Nacional) de que o grupo vazio não gera 229 — só uma
   transmissão real em homologação responde. A matriz registra o risco.
2. **QR Code em contingência**: o Anexo II §3.2.2 põe `&CNPJ=`/`&CPF=`/`&idOutros=` antes do `sign`; o padrão do
   `qrCodDCe` no XSD vigente só aceita `?chDCe=..&tpAmb=..&sign=..`. Vale o XSD (e o identificador do usuário,
   frequentemente um CPF, não vai para a imagem impressa).
3. **`tpEmis` da contingência**: 9 no manual, 2 no XSD e na NT v1.10. Vale 2.
4. **`nProt`**: o manual diz 15 posições (P23), o `TProt` do XSD diz 16. Vale o XSD: `nfe_eventos.protocolo_evento` vai
   a 16 posições (migration 0055, como a 0049 da NFCom).
5. **Código de sucesso do evento**: as fontes dão o 155 (cancelamento fora de prazo, §5.5.4) e o 101 da consulta
   (cancelada), mas **não** o código do registro no prazo. O motor não inventa: o registro é provado pelo `nProt` de
   16 dígitos do `retEventoDCe` (R24, que o autorizador só preenche no registro), conferido contra chave, tipo,
   sequência e ambiente. 573 (duplicidade de evento) **não** é aceite: o cancelamento existe no autorizador, mas a prova
   (`procEventoDCe`) vem da consulta. Pela mesma razão, o 101 da consulta sem o evento com prova não cancela a DC-e aqui:
   ela fica sem confirmação, nem autorizada nem cancelada (regra comum a todos os documentos do motor, 2026-12-16).
6. **Duplicidade na autorização** (Anexo I, B06-10 a B06-30: 451, 452 e 453, os equivalentes do 539 e do 204 da NF-e): o
   autorizador guarda uma DC-e com o número pedido. Não é rejeição nem autorização: sem confirmação, com a consulta como
   próxima ação. O número não volta, nem com o 217 da consulta: a DC-e guardada lá pode ter outra chave de acesso.

### 5. Serviços e endereços

Um único autorizador nacional (página oficial: "Ambiente Nacional da DCe", hosts `dce.fazenda.pr.gov.br` e
`homologacao.dce.fazenda.pr.gov.br`). Por isso o endereço não vai para `webservices_sefaz` (catálogo por UF): sai de
`data/dce_servicos.json`, extraído por `scripts/extrair_servicos_dce.py` (com `--check`). Serviços: `DCeAutorizacao`
(síncrona, sem lote, XML puro; o método compactado `DCeAutorizacaoZip` é "a critério da SEFAZ" e não é usado),
`DCeConsulta`, `DCeStatusServico` e `DCeRecepcaoEvento`. O namespace do WSDL não está em fonte nenhuma: segue a forma
dos demais DF-e (`http://www.portalfiscal.inf.br/dce/wsdl/<serviço>`) e fica `nao_confirmado` no registro SOAP, com a
pendência "WSDL da DC-e". O `urlChave` do `infDCeSupl` não é publicado: o motor usa o endereço de consulta da página
(`.../dce/qrcode`) e registra a pendência.

A página não lista as UFs aderentes: o motor aceita a UF do emitente e deixa ao autorizador as rejeições 410 (UF não
atendida) e 315 (antes do início da DC-e na UF).

### 6. Eventos e contingência

- **Evento**: só o cancelamento 110111, sequência 1 (Visão Geral §3.1; regra P15-10, 594). O prazo de 24 h (501) é do
  autorizador, que pode aceitar fora de prazo (155): o motor não recusa localmente.
- **Contingência off-line** (`tpEmis` 2, Visão Geral §7 e §7.1): entra pelo módulo `app/contingencia/` como a dos demais
  modelos: QR Code com `sign` (RSA-SHA1 da chave, Anexo II §3.2.2), DACE com "EMITIDA EM CONTINGÊNCIA" no campo do
  protocolo (Anexo II §2.5.1), prazo até o fim do primeiro dia útil seguinte e transmissão posterior com a mesma chave
  por `/v1/contingencia/{chave}/transmitir`. O leiaute da DC-e não tem `dhCont`/`xJust`. No `/v2` a contingência é
  recusada como nos demais modelos (nenhum grava `em_contingencia`).

## Consequências

- Um pacote novo da DC-e troca a pasta inteira, com sha256 no manifesto e este ADR atualizado.
- ECT, fisco e distribuição (SVD) ficam como células pendentes/N/A na matriz, com a fonte.
- A DC-e é dado pessoal na maioria dos casos (remetente e destinatário pessoas físicas): as rotas da DC-e estão na
  lista de rotas cujo 422 não ecoa o corpo, as mensagens de erro do motor não repetem CPF, nome ou endereço, e a DACE
  mascara o CPF (NT 2024.001 §9: `NNN.***.***-NN`).
