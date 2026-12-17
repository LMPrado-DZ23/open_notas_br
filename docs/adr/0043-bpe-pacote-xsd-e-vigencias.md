# ADR 0043 — BP-e: pacote de XSD vigente e sobreposição das notas técnicas

- **Estado:** aceito
- **Escopo:** `src/notasbr/schemas/bpe-1.00/`, `app/bpe/` (pedido, gerador, evento), matriz do BP-e
- **Data:** 2026-12-15

## Contexto

O BP-e (modelo 63) tem um MOC antigo (1.00b, abril de 2019: Visão Geral, Anexo I e Anexo II) e uma sequência de
notas técnicas da reforma tributária que mudam o leiaute sem mudar a versão (`versao="1.00"` em todos os pacotes).
O insumo do dono (`sources/oficiais/insumos-2026-12-03/bpe/`, sha256 em `sources/manifest.yaml`) traz o MOC, oito
NTs e seis pacotes de XSD; a página de serviços e a NT 2026.006 foram baixadas em 15/12/2026
(`sources/oficiais/bpe-servicos-2026-12-15/`). Escolher o pacote errado é rejeição 215 em todo envio.

## As notas técnicas, na ordem em que se sobrepõem

| NT | O que muda no BP-e | Homologação | Produção | Fonte (cronograma) |
|---|---|---|---|---|
| MOC 1.00b | leiaute base, serviços, eventos 110111/110115/110116, QR Code, contingência off-line | 08/2019 | 09/2019 | Visão Geral, "Histórico de Alterações" |
| 2025.001 RTC v1.14a | grupo `imp/IBSCBS` (CST, cClassTrib, gIBSCBS) e `imp/vTotDFe` | julho/2025 | 06/10/2025 (campos validados se informados) | NT, histórico e §1 |
| 2025.002 v1.05 / TA 2025.002 v2.00 | BP-e TA (transporte aéreo), leiaute e serviço próprios | — | — | NT TA (documento inteiro) |
| 2026.001 v1.01 | `pgtoVinc` e eventos 110300/110301 (split payment) | 06/04/2026 | 04/05/2026, sem exigência em 2026 | NT, histórico e §1 |
| 2026.002 v1.01 | IBS/CBS obrigatórios (CRT 3), `ISUFEmit`, regras do CBS | 01/07/2026 | "implementação futura" | NT, histórico e regra 001 |
| 2026.004 v1.02 | `vBPLiq`, `gMultaJuros`, regra do `vTotDFe`, evento 112140 em todos os modais | implantada | 14/12/2026 | NT, histórico |
| 2026.005 SN v1.01 | `emit/tpRegimeIBSCBS`, `gTribSN`; eventos do fisco 412140/412141 | implantada | 14/12/2026 (evento: futura) | NT, histórico |
| 2026.006 v1.00 | eventos 110130 (confirmação do embarque) e 110131 (cancelamento dela) | 02/2027 | 03/2027 | NT, histórico |

Cada NT depois de 2025 traz um pacote cumulativo. A comparação arquivo a arquivo (Python isolado, sem executar nada
do pacote) mostra que o PL NT 2026.005 RTC SN 1.01 contém o PL NT 2026.004 RTC 1.02 inteiro, com `tpRegimeIBSCBS`
a mais em `bpeTiposBasico_v1.00.xsd` e os eventos do fisco `evTributacaoSN`/`evCancTributacaoSN`.

## Decisão

1. **Pacote vigente: PL_BPe_100b NT 2026.005 RTC SN 1.01**, extraído sem alteração de bytes para
   `src/notasbr/schemas/bpe-1.00/` (29 arquivos, sha256 em `data/xsd_manifest.json`, origem em `ORIGEM.md`). As duas
   NTs que ele acumula estão em produção desde 14/12/2026; nenhum pacote anterior é usado.
2. **O que vale por data de emissão**, só onde a NT dá a data dentro da vigência deste pacote:
   - `vTotDFe` (NT 2026.004 v1.02 §4, rejeição 365): em 2026 é o `vBP`; a partir de 2027 é
     `vBP - vDesconto + vIBS + vCBS`. O ano é o do `dhEmi` no fuso de Brasília.
   - IBS/CBS: o motor confere a aritmética (`valor = arredonda_par(vBC x alíquota)`, NBR 5891) e as somas; a
     alíquota vem do pedido e **nunca é presumida** (as tabelas de alíquota por ano das NTs 2026.002/2026.004 são
     regra do autorizador, rejeições 316/321/326).
   - Obrigatoriedade do grupo IBSCBS (NT 2026.002 regra 001): só homologação desde 01/07/2026; produção está como
     "implementação futura", então o motor não recusa BP-e sem o grupo.
3. **Eventos.** O registro de eventos (`app/bpe/evento.py`) é uma tabela: tipo, código, raiz do `detEvento`, XSD,
   sequência máxima, fonte e vigência. Entram transmitidos: cancelamento 110111, não embarque 110115 e alteração
   de poltrona 110116 (MOC §7), e fornecimento não realizado 112140 (NT 2026.004 v1.02 §6, produção 14/12/2026).
   Com as NTs baixadas em 15/12/2026 (`sources/oficiais/bpe-nts-2026-12-15/`), entram também:
   - excesso de bagagem **110117** (NT BP-e 2020.001 v1.01 §1; o código também está na documentação do
     `evExcessoBagagem_v1.00.xsd`): `qBagagem` e `vTotBag`, sequência até 99 (J02), recusado antes de enviar quando há
     não embarque registrado (J07, rejeição 705). O grupo `IBSCBS` (`TTribBPe`, com a conta NBR 5891 conferida) e o
     `vTotDFe` do evento (opcionais no XSD, NT 2025.001 RTC) entram quando pedidos: a NT 2026.004 v1.02 §4 dá a fórmula
     (2026: `vTotBag`; de 2027 em diante soma o IBS e a CBS) e o motor a confere pelo ano do `dhEvento`. Só pelo `/v1`:
     o `dados` do `/v2` é plano e não carrega o grupo;
   - vinculação do pagamento **110300** e o cancelamento dela **110301** (NT BP-e 2026.001 v1.01 §3 e §4),
     sequência de 1 a 999 (L02/Q02), aceitos a partir de 06/04/2026 em homologação e 04/05/2026 em produção (dia do
     `dhEvento` em Brasília). A NT diz que não há exigência de uso em 2026; o motor transmite quando pedido.
   Ficam **declarados e recusados** (409, com o motivo) a confirmação do embarque 110130 e seu cancelamento 110131 —
   pendência **"XSD da NT 2026.006"**: o pacote não foi publicado e a vigência começa em 02/2027 (homologação).
   Quando o pacote sair, basta acrescentar os dois XSD e a montagem do `detEvento`; nenhum esquema é escrito à mão.
   O nome `cancelamento_confirmacao_embarque` tem 33 caracteres e o `tipo` do pedido de evento do `/v2` aceita 30:
   ao habilitar o evento, o nome muda (um teste confere os tipos transmitidos).
4. **BP-e TM e BP-e TA** entram como variantes do mesmo modelo 63, com raiz, serviço e regras próprios. Mesma chave
   de acesso e **a mesma numeração** do BP-e normal (a NT TM diz, sob H40: "a base de dados para verificação do BP-e TM
   será a mesma do BP-e normal, portanto uma chave de acesso deste tipo [...] não pode existir para os tipos Normal e
   Substituição"). O que muda em cada uma (fontes: `NT 2020.002 v1.01` em `sources/oficiais/bpe-nts-2026-12-15/` e `NT TA
   2025.002 v2.00` em `sources/oficiais/insumos-2026-12-03/bpe/notas-tecnicas/`):

   | | BP-e TM (transporte metropolitano) | BP-e TA (transporte aéreo) |
   |---|---|---|
   | Quem emite | contribuinte com credenciamento específico para o TM, "portanto, não serão necessariamente os mesmos que já emitem o BP-e normal" (NT TM §1, p. 5); modais 1, 3 e 4 (layout, campo `modal`) | credenciamento específico, modal 2 (NT TA §4.1, p. 26) |
   | O que o documento registra | **viagens agregadas por equipamento contador**: `detBPeTM` (1 a 99) com `det` por trecho (município, contadores, quantidade de passagens, valor, ICMS, componentes) e `total`; sem passageiro, comprador nem agência (layout, campos 42 a 90) | bilhete individual de voo: `infViagem` com voo, companhia, aeroportos IATA, `tpServ` 12 comercial e 13 executivo, `tpAcomodacao` 6 comum e 7 conforto; IBS/CBS obrigatório e **sem ICMS** (layout, campos 96 a 190; XSD `TBPeTA`) |
   | `tpBPe` | 4 (campo 17, `TTipoBPeTM`) | 0 normal ou 3 substituição (campo 16); `tpCompra` 0, 1 (múltiplo) ou 2 (vinculado), campo 17 |
   | Raiz e XSD | `BPeTM` em `bpeTM_v1.00.xsd`; processado `bpeTMProc` em `procBPeTM_v1.00.xsd` | `BPeTA` em `bpeTA_v1.00.xsd`; **o pacote não traz XSD do processado** (ver pendências) |
   | Serviço de recepção | `BPeRecepcaoTM`, método `bpeRecepcaoTM`, síncrono, GZip + Base64, retorno `retBPe` (NT TM §1); página de serviços: só MG e SVRS | `BPeRecepcaoTA`, método `bpeRecepcaoTA`, síncrono, GZip + Base64, retorno `retBPe` (NT TA §4.1); página de serviços: só SVRS |
   | Consulta, status e eventos | os do BP-e normal (`BPeConsulta`, `BPeStatusServico`, `BPeRecepcaoEvento`); a NT TM só altera a recepção, o cancelamento e a vedação de eventos (§2 a §4) | os do BP-e normal (NT TA §4.2, §4.3 e §5) |
   | Eventos permitidos | cancelamento 110111 (prazo de 168 h, J07a, rejeição 704); vinculação 110300 e seu cancelamento 110301 (NT 2026.001 §2: "Aplica-se a BPe, BPeTM e BPeTA") | cancelamento 110111, não embarque 110115, fornecimento não realizado 112140 (NT TA §2.6 e §6); 110300/110301 (NT 2026.001 §2 e a nota do histórico do TA: "devem ser aplicadas as modificações das NTs 2026.001 e 2026.002") |
   | Eventos vedados | não embarque, substituição e excesso de bagagem (I20a, rejeição 703); 112140 (NT 2026.004 §6, J06, rejeição 1083); 110130/110131 ("não aplicável ao BPeTM", NT 2026.006 §2) | 110116 e 110117 não constam da relação do TA (NT TA §2.6) |
   | Documento auxiliar | **não existe**: a NT TM não cita DABPE e o `TBPeTM` não tem `infBPeSupl/qrCodBPe`, que a Divisão X do Anexo II exige | DABPE do Anexo II (NT TA §1.1 remete a ele), com o que o Anexo II regula e o XML do TA traz (ver nota abaixo) |
   | Contingência off-line | prevista: `tpEmis` 1 ou 2 no XSD, regras H05 a H08 e H28 (exceção 2); sem QR Code, logo sem `sign` | prevista: `tpEmis` 1 ou 2, regras F05 a F08, QR Code com `sign` (regras 481, 482 e 496) |

   O que a fonte não resolve fica pendente com nome na matriz: **XSD do processado do BP-e TA** (o `procBPe_v1.00.xsd`
   só aceita `BPe`; nenhum pacote traz `procBPeTA`, então o motor grava o `protBPe` como prova e não inventa a raiz do
   processado); **especificação do evento 112130 (Ajuste do BP-e TA)**, que a NT TA §6.4 marca "PENDENTE DE
   ESPECIFICAÇÃO" e não tem XSD; **XSD da NT 2026.006** para 110130/110131 no TA; **regra do 110116 (alteração de
   poltrona) para `tpBPe` 4**, que a NT TM não menciona; `dhValidade` do TA, que a NT TA não calcula (o cliente informa);
   BP-e TA com `tpCompra` 2, `tpBPe` 3, `gMultaJuros` e `gCompraGov`, e IBS/CBS do TM (`det/IBSCBS` e `IBSCBSTot`),
   recusados com 409 até serem montados. A regra F13 do TA (rejeição 505, UF de início = UF do emitente) aparece no
   corpo da NT, mas o histórico da v1.06 diz "Retirada regra de validação de UF Ini = UF emit": o motor **não** a aplica
   (dúvida de interpretação, relatada). Os limites e tolerâncias do autorizador não são os do contrato: o motor exige
   conta exata (como no BP-e normal), e o teto do `vBP` do TA é o da regra F63 (R$ 9.999.999,99).

   Nota sobre o DABPE do TA: o Anexo II (v1.00b, 2019) regula o conteúdo mínimo; os campos de voo não estão nele, e o
   motor imprime só o que o Anexo II pede e o XML do TA tem (origem e destino pelo município de `ide`, embarque,
   passageiro, valores, chave, protocolo e QR Code), sem inventar rótulo para voo ou aeroporto.
5. **Contingência off-line** (`tpEmis` 2, MOC §12) entra pelo módulo `app/contingencia/`: `dhCont` e `xJust` no
   `ide`, QR Code com `sign` (RSA-SHA1 da chave, §10.2), prazo até o fim do primeiro dia útil seguinte (§12) e
   transmissão posterior com a mesma chave por `/v1/contingencia/{chave}/transmitir`.
6. **Catálogo de rejeições** do BP-e: a tabela do MOC 1.00b §8.2 é extraída pela posição de cada trecho na página
   (`scripts/extrair_rejeicoes.py`, 182 códigos, contagem conferida com o layout do `pypdf`) e servida por
   `/v1/rejeicoes/63/{codigo}`. Sem as posições ela sai desalinhada: no `pdftotext -layout` a 218 aparece com a
   mensagem da 215, e no layout do `pypdf` as continuações das mensagens de duas linhas ficam no fim da página.
7. **Contingência pelo `/v2`**: o contrato v2 não emite em contingência nenhum documento (CT-e, CT-e OS, NF-e e
   NFC-e só têm o `GET /v2/{modelo}/contingencia`, informativo, e a emissão é pela `/v1`); o BP-e fica como está,
   com a contingência off-line pela `/v1/bpe/emitir` e a transmissão posterior pela `/v1/contingencia`.
8. **Idempotência da emissão `/v1`**: `POST /v1/bpe/emitir`, `/v1/bpe-tm/emitir` e `/v1/bpe-ta/emitir` exigem
   `Idempotency-Key` (8 a 120 caracteres), com a mecânica da NF-e (`app.core.idempotencia_corpo`): a fatura da chave
   (`invoices`, por tenant) guarda a impressão da rota da variante e do corpo (o modo de emissão, `contingencia`, fica
   fora dela) em `payload`, e a trava da chave vale até o commit que grava o bilhete "em voo". Mesma
   chave e mesmo corpo devolve o bilhete gravado (`ja_existia`) sem numerar, assinar nem enviar; outro corpo é
   `IDEMPOTENCIA_CONFLITO`; envio em voo vigente é `IDEMPOTENCIA_EM_ANDAMENTO`; `SEM_CONF`, SOAP Fault e duplicidade
   (204/539) mandam consultar a chave; só o bilhete que nunca saiu (circuito aberto) é reenviado, com o mesmo número.
   Falha antes do commit (leiaute, certificado) não grava a fatura, e a chave segue livre.

   **Impedimentos entre eventos** (conferidos antes de enviar, com a regra da fonte): cancelamento com não embarque
   registrado (MOC §7.1, J09, rejeição 504) ou com fornecimento não realizado (NT 2026.004 §6, rejeição 1086); 112140 com
   não embarque (NT 2026.004 §6, J07, rejeição 1084). Valem para as três variantes; antes deste lote o BP-e normal
   não os conferia.

## Consequências

- Um pacote novo (o da NT 2026.006, ou outro cumulativo) troca a pasta inteira por outra com o mesmo critério:
  bytes do zip, sha256 no manifesto, este ADR atualizado.
- Endpoints e QR Code só das UFs que a página oficial nomeia (MG, MS, MT, PR, SP e RS); endereço da página que não
  confere com o autorizador e o ambiente fica fora do catálogo, registrado como anomalia.
