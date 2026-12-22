# Schemas da NF-e/NFC-e 4.00 — origem e versão

Leiaute da NF-e (modelo 55) e da NFC-e (modelo 65), versão **4.00**. Os pacotes de liberação (PL) do Portal
Nacional da NF-e trazem **só os arquivos alterados**; por isso esta pasta junta arquivos de mais de um pacote.

| Arquivos | Pacote | Fonte no manifesto |
|---|---|---|
| `leiauteNFe_v4.00.xsd`, `DFeTiposBasicos_v1.00.xsd` | **PL 010i v1.03** (publicado em 21/12/2026), baixado em 2026-12-22 | `F-XSD-NFE-PL-010I-V1-03` |
| `nfe_v4.00.xsd`, `tiposBasico_v4.00.xsd`, `xmldsig-core-schema_v1.01.xsd` | byte-idênticos no PL 010i v1.03, no v1.02 e no PL 010h v1.03 | `F-XSD-NFE-PL-010I-V1-03` |
| consulta de situação, status, inutilização, recibo e lote | PL 010d v1.03 | `F-XSD-NFE-PL-010D` |

Integridade: SHA-256 por arquivo em `data/xsd_manifest.json`. Os bytes são os do ZIP, sem normalização de fim
de linha (`.gitattributes` marca `*.xsd -text`).

## O que mudou do PL 010i v1.02 para a v1.03 (lido do diff)

- `IBSCBSTot/vBCIBSCBS` passa a opcional (o motor continua a escrevê-lo);
- `comb/identProd/cIdentProd` aceita até 500 ocorrências.

Todo XML válido na v1.02 continua válido na v1.03. O ZIP da v1.02 fica em `sources/` como histórico.

## O que mudou do PL 010h para o PL 010i (lido do diff, não da NT)

- grupos novos: `emit/gIdentificacaoAdicional`, `emit/gContranotaPR/cIndOpCN`, `dest/cCIBObra`,
  `dest/gIdentificacaoAdicional`, `prod/nDPI`, `comb/identProd`, `gIBSCBS/gRedBC`, `gCBS/indTransicao408`,
  `det/gPagAntecipado/gRefNFe` e `DFeReferenciado/indRefPerda` (que passa a `maxOccurs=99`);
- `indBemMovelUsado` aceita 2 e 3; `tpNFDebito` aceita 09; `gEstornoCred` ganha `dPerda` (tipo `TEstornoCred_NFe`);
  `gCredPresOper` ganha `xDecPag` (enumeração com o texto literal da declaração);
- **`gTransfCred/competApur` é obrigatório**: o único ponto em que um XML válido no 010h deixa de ser válido no 010i
  (ver ADR da troca em `docs/DECISOES.md`).

## O que este pacote NÃO prova

Nenhum XML foi transmitido a ambiente oficial. Validar no XSD prova a forma, não as regras de validação da SEFAZ.
