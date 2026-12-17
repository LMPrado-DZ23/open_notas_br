# Schemas da NFGás 1.00 — origem e versão

Pacote de liberação oficial da NFGás (modelo 76), **PL_NFGas NT2026.004 RTC 1.02**, o mais recente publicado no
Portal Nacional da NFGás na data da coleta. Decisão de vigência: `docs/adr/0035-nfag-nfgas-pacotes-e-vigencia.md`.

| Campo | Valor |
|---|---|
| Página de origem | https://dfe-portal.svrs.rs.gov.br/NFGAS/Documentos |
| Link do pacote | https://dfe-portal.svrs.rs.gov.br/NFGAS/DownloadArquivoEstatico/?sistema=NFGAS&tipoArquivo=2&nomeArquivo=PL_NFGas_NT2026.004%20RTC_1.02.zip |
| Pacote (sha256) | `8658f8d416213200f28f763a13d6c93e34ccc79d6c2f6fbe5d88e68d8d1ce2c1` |
| Cópia do pacote | `sources/oficiais/nfag-nfgas-nts-2026-12-15/PL_NFGas_NT2026.004-RTC_1.02.zip` |
| Arquivos `.xsd` extraídos | 20, sem nenhuma alteração de bytes |
| Obtido em | 2026-12-15 |
| Integridade | SHA-256 por arquivo em `data/xsd_manifest.json` |

## O que mudou da 1.01 (insumo de 2026-12-03) para a 1.02

Só `nfgasTiposBasico_v1.00.xsd` e `DFeTiposBasicos_v1.00.xsd` (os mesmos dois arquivos da NFAg): o grupo opcional
`gTribSN` (IBS e CBS do Simples Nacional), o tipo `TRegimeIBSCBS` e o padrão do e-mail. Os demais 18 XSD, inclusive
`evVincPgto` e `evCancVincPgto`, são os mesmos bytes do pacote `PL_NFGas_1.00d_NT2026.001 RTC_VincPgto_v1.01a_Corr`.

## O que este pacote NÃO prova

- **Não** foi validado contra uma NFGás autorizada real: nenhuma foi transmitida.
- Não traz WSDL: os endereços estão na página de serviços da SVRS, e o WSDL exige certificado de cliente.
