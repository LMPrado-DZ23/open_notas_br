# Schemas da NF3e 1.00 — origem e versão

Pacote oficial de esquemas XML da Nota Fiscal de Energia Elétrica Eletrônica (NF3e, modelo 66), leiaute
**1.00**, na revisão que acompanha a **NT 2026.004 v1.02** (valor líquido, ICMS previsto no pagamento
antecipado, fim da NF3e de ajuste), obtido do Portal Nacional da NF3e (SVRS).

| Campo | Valor |
|---|---|
| Página de origem | https://dfe-portal.svrs.rs.gov.br/NF3E/Documentos ("Schemas NT 2026.004 RTC v1.02", 02/12/2026) |
| Link do pacote | https://dfe-portal.svrs.rs.gov.br/NF3E/DownloadArquivoEstatico/?sistema=NF3E&tipoArquivo=2&nomeArquivo=PL_NF3E_1.00a_NT2026.004%20RTC_1.02.zip |
| Cópia do pacote | `sources/oficiais/nf3e-2026-12-13/PL_NF3E_1.00a_NT2026.004_RTC_1.02.zip` (sha256 em `sources/manifest.yaml`) |
| Arquivos `.xsd` extraídos | 23, bytes do ZIP sem alteração (inclusive o fim de linha) |
| Obtido em | 2026-12-13 |
| Integridade | SHA-256 por arquivo em `data/xsd_manifest.json` |

## Por que a 1.02 e não a 1.01 que o dono baixou

O pacote v1.01 (`NF3e-PL-NT-2026.004-v.1.01.zip`, Portal NF-e, 04/11/2026) já está em
`sources/oficiais/insumos-2026-12-03/nf3e/esquemas/`, com o sha256 do `MANIFESTO.tsv` do dono. A v1.02 difere dele em dois arquivos: `DFeTiposBasicos_v1.00.xsd` (grupo
`gTribSN`, tipo `TRegimeIBSCBS`) e `nf3eTiposBasico_v1.00.xsd` (padrão do `TEmail`). Os outros 21 são iguais
byte a byte. A NT 2026.004 v1.02 está implantada em homologação e o pacote que a acompanha é o desta pasta.

## O que este pacote NÃO prova

- **Não** foi validado contra uma NF3e autorizada real: nenhuma NF3e foi transmitida.
- Não traz WSDL. O WSDL de cada autorizador exige certificado de cliente (sondagem sem certificado em
  2026-12-13: HTTP 403 na SVRS, aperto de mão recusado em MG e MS).
- Os padrões do XSD usam `\d`; os bytes oficiais não são alterados (errata, se houver, vai em overlay).
