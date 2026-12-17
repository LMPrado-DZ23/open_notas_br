# ADR 0035 — NFAg (75) e NFGás (76): pacote de XSD, regras por data e núcleo comum dos DF-e da SVRS

- **Estado:** aceito
- **Escopo:** `app/dfe_servicos/` (núcleo comum), `app/nfag/`, `app/nfgas/`, `src/notasbr/schemas/nfag-1.00/`,
  `src/notasbr/schemas/nfgas-1.00/`, `data/nfag_servicos_svrs.json`, `data/nfgas_servicos_svrs.json`
- **Data:** 2026-12-15

## Contexto

A NFCom (62), a NF3e (66), a NFAg (75) e a NFGás (76) são DF-e da SVRS com o mesmo desenho nos seus MOC (Visão
Geral, capítulos 3 a 7, 9 e 11): recepção síncrona de uma nota em GZip + Base64, consulta, status, eventos genéricos
com o cancelamento como evento do emitente, protocolo de 16 dígitos, chave de 44 com `cNF` de 7 e `nSiteAutoriz`, QR
Code com `sign` no off-line. A NFCom já tinha motor próprio (`app/nfcom`, branch `claude/nfcom-1`).

Fontes da NFAg e da NFGás no repositório (sha256 em `sources/manifest.yaml`):

| Documento | Arquivo | Vigência (cronograma do próprio documento) |
|---|---|---|
| MOC NFAg 1.00l (Visão Geral, Anexo I) e Anexo II DANFAG v1.02 | `sources/oficiais/insumos-2026-12-03/nfag/manuais/` | em vigor (versão final, agosto de 2026) |
| MOC NFGas 1.00g (Visão Geral, Anexo I) e Anexo II DANFGas v1.00a | `sources/oficiais/insumos-2026-12-03/nfgas/manuais/` | em vigor |
| NT 2026.004 v1.02 (valor líquido; faturamento agregado e agregador na NFAg) | `.../{nfag,nfgas}/notas-tecnicas/NT-2026.004-v1.02.pdf` | em vigor |
| NT 2026.001 v1.01 (vinculação de pagamento, 110300/110301) | `sources/oficiais/nfag-nfgas-nts-2026-12-15/` | homologação 06/04/2026, produção 04/05/2026 |
| NT 2026.002 v1.00 (Reforma Tributária do Consumo) | `sources/oficiais/nfag-nfgas-nts-2026-12-15/` | homologação 03/08/2026, produção 31/08/2026 |
| PL NT2026.004 RTC 1.01 (insumo de 2026-12-03) | `.../{nfag,nfgas}/esquemas/` | superado pelo 1.02 |
| PL NT2026.004 RTC 1.02 | `sources/oficiais/nfag-nfgas-nts-2026-12-15/` | o mais recente do portal em 2026-12-15 |
| PL 1.00e/1.00d NT2026.001 VincPgto 1.01 | `sources/oficiais/nfag-nfgas-nts-2026-12-15/` | base anterior ao 1.02 |

## Decisão

1. **Pacote de XSD vigente: PL NT2026.004 RTC 1.02**, nas duas notas. É o mais recente publicado e é cumulativo: do
   1.01 para o 1.02 mudam só `*TiposBasico_v1.00.xsd` e `DFeTiposBasicos_v1.00.xsd` — o grupo opcional `gTribSN`
   (IBS/CBS do Simples Nacional, por item e no total), o tipo `TRegimeIBSCBS` e o padrão do e-mail
   (`[^\s@]+@[^\s@]+\.[^\s@]{2,}`). Os XSD de eventos, consulta, status e retornos são os mesmos bytes. Os pacotes
   da NT 2026.001 (1.00e da NFAg, 1.00d da NFGás) são de base **anterior** (o da NFAg ainda tem `tpFat` 1 a 3 e
   `ligacao` obrigatória) e não são usados para o documento; os XSD `evVincPgto` e `evCancVincPgto` deles são os
   mesmos bytes do 1.02 (`tests/test_nfag_fontes.py`). Uma única versão de leiaute vale para todas as datas: o
   portal não publica janela de convivência entre o 1.01 e o 1.02, e o 1.02 só acrescenta campos opcionais.
2. **Regras por data.** O que o MOC e as NT condicionam a data é conferido pela data de Brasília do documento ou do
   evento, nunca pelo relógio do servidor:
   - `vTotDFe` (NT 2026.004 §4, rejeição 365): em 2026 `vTotDFe = vNF`; a partir de 2027 soma IBS e CBS (ano do
     `dhEmi`);
   - eventos 110300 e 110301 (NT 2026.001 v1.01): aceitos a partir de 06/04/2026 em homologação e 04/05/2026 em
     produção (data do `dhEvento`); antes disso, `409 CAPACIDADE_INDISPONIVEL`. A NT avisa que o uso efetivo (split
     payment) é de 2027 e que em 2026 não há exigência; o serviço aceita o evento já, como o autorizador;
   - IBS/CBS obrigatório no item (NT 2026.002, produção desde 31/08/2026): o pedido exige o grupo `IBSCBS`, como o
     XSD 1.02.
3. **Autorizador: a SVRS para as 27 UFs.** As páginas de serviços da NFAg e da NFGás publicam um único autorizador
   ("SEFAZ Virtual Rio Grande do Sul (SVRS)"), e os dois MOC dizem que a autorização de uso é "pelo ambiente nacional"
   do documento (§2.1.1) e que a forma de emissão e o site "podem indicar ambientes alternativos de autorização do
   Ambiente Nacional" (§2.1.4). A relação UF → SVRS é gravada **separada** da página (`uf_autorizador_fora_da_pagina`,
   com esta fonte), como a do MDF-e. Diferente da NFCom, que tem autorizadores próprios de MG, MS e MT e nenhuma fonte
   para as demais UFs.
4. **Núcleo comum (`app/dfe_servicos`).** O que dois documentos usam de fato sai da NFCom para o núcleo, com um
   `Perfil` (radical das tags, namespace, pasta do XSD, prefixo do `Id`, serviços SOAP e da tabela): XSD, autorização
   e `*Proc`, consulta e status, eventos (cancelamento e vinculação de pagamento), numeração por identidade, QR Code,
   simulador, fluxos com banco (gravar, reler com trava, `fechado`, `anotar_falha`, transmitir, consultar, cancelar com
   a intenção antes do envio) e os fluxos das rotas v1 e v2. A NFCom usa o núcleo sem mudar comportamento (os testes
   dela seguem verdes). O que é do leiaute de cada documento — pedido, gerador, documento auxiliar — fica no pacote
   dele; o que a NFAg e a NFGás têm igual (chave, endereço, destinatário, `IBSCBS`) fica em
   `app/dfe_servicos/leiaute.py` e `app/dfe_servicos/ibscbs.py`.

## Consequências

- Mudança de pacote é um diretório novo em `src/notasbr/schemas/` e a troca de `pasta_xsd` no perfil; o manifesto de
  XSD e `tests/test_nfag_fontes.py` (e o da NFGás) conferem os bytes.
- O `Id` do `inf*` segue o XSD (`NFAG`/`NFGAS` em caixa alta), não o exemplo do MOC (`NFAg`).
- O que não é montado (substituição, faturamento por terceiro/conjunto/agregado/agregador, compra governamental,
  `pgtoVinc` na emissão, retenções, devolução, grupos opcionais do IBS/CBS, responsável técnico) é recusado com `409`
  e listado em `/v2/capacidades`.
- A NF3e (branch `claude/nf3e-1`) pode migrar para o núcleo pelo mesmo caminho da NFCom: perfil, fachadas e rotas que
  delegam (ver o relatório da entrega).
