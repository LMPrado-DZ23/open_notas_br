# ADR 0020 — BP-e: pacote de XSD vigente e sobreposição das notas técnicas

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
     não embarque registrado (J07, rejeição 705). O grupo `IBSCBS` e o `vTotDFe` do evento (opcionais no XSD vigente,
     NT 2025.001 RTC) não são montados;
   - vinculação do pagamento **110300** e o cancelamento dela **110301** (NT BP-e 2026.001 v1.01 §3 e §4),
     sequência de 1 a 999 (L02/Q02), aceitos a partir de 06/04/2026 em homologação e 04/05/2026 em produção (dia do
     `dhEvento` em Brasília). A NT diz que não há exigência de uso em 2026; o motor transmite quando pedido.
   Ficam **declarados e recusados** (409, com o motivo) a confirmação do embarque 110130 e seu cancelamento 110131 —
   pendência **"XSD da NT 2026.006"**: o pacote não foi publicado e a vigência começa em 02/2027 (homologação).
   Quando o pacote sair, basta acrescentar os dois XSD e a montagem do `detEvento`; nenhum esquema é escrito à mão.
   O nome `cancelamento_confirmacao_embarque` tem 33 caracteres e o `tipo` do pedido de evento do `/v2` aceita 30:
   ao habilitar o evento, o nome muda (um teste confere os tipos transmitidos).
4. **BP-e TM e BP-e TA ficam fora desta entrega.** São raízes e serviços diferentes (`BPeTM` em `BPeRecepcaoTM`,
   publicado só por MG e SVRS; `BPeTA` em `BPeRecepcaoTA`, só SVRS) e o TA tem manual próprio de 80 páginas (NT TA
   2025.002 v2.00). O pacote vigente já traz os esquemas (`bpeTM_v1.00.xsd`, `bpeTA_v1.00.xsd`) e a NT 2020.002 v1.01
   (BP-e TM) foi baixada em 15/12/2026, então a pendência é só de motor: células da matriz pendentes com esse nome.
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

## Consequências

- Um pacote novo (o da NT 2026.006, ou outro cumulativo) troca a pasta inteira por outra com o mesmo critério:
  bytes do zip, sha256 no manifesto, este ADR atualizado.
- Endpoints e QR Code só das UFs que a página oficial nomeia (MG, MS, MT, PR, SP e RS); endereço da página que não
  confere com o autorizador e o ambiente fica fora do catálogo, registrado como anomalia.
