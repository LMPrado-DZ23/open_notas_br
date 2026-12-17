# Schemas da NFAg 1.00 — origem e versão

Pacote de liberação oficial da NFAg (modelo 75), **PL_NFAg NT2026.004 RTC 1.02**, o mais recente publicado no Portal
Nacional da NFAg na data da coleta. Decisão de vigência: `docs/adr/0035-nfag-nfgas-pacotes-e-vigencia.md`.

| Campo | Valor |
|---|---|
| Página de origem | https://dfe-portal.svrs.rs.gov.br/NFAG/Documentos |
| Link do pacote | https://dfe-portal.svrs.rs.gov.br/NFAG/DownloadArquivoEstatico/?sistema=NFAG&tipoArquivo=2&nomeArquivo=PL_NFAg_NT2026.004%20RTC_1.02.zip |
| Pacote (sha256) | `d154d0578e486d0dcdd7435f547106546ed4915264034bd114c10f4c9e0ddcef` |
| Cópia do pacote | `sources/oficiais/nfag-nfgas-nts-2026-12-15/PL_NFAg_NT2026.004-RTC_1.02.zip` |
| Arquivos `.xsd` extraídos | 20, sem nenhuma alteração de bytes |
| Obtido em | 2026-12-15 |
| Integridade | SHA-256 por arquivo em `data/xsd_manifest.json` |

## O que mudou da 1.01 (insumo de 2026-12-03) para a 1.02

Só `nfagTiposBasico_v1.00.xsd` e `DFeTiposBasicos_v1.00.xsd`: o grupo opcional `gTribSN` (IBS e CBS do Simples
Nacional, por item e no total), o tipo `TRegimeIBSCBS` e o padrão do e-mail (`[^\s@]+@[^\s@]+\.[^\s@]{2,}`). Os XSD
dos eventos (`evCancNFAg`, `evVincPgto`, `evCancVincPgto`), da consulta, do status e dos retornos são os mesmos bytes;
`evVincPgto` e `evCancVincPgto` também são idênticos aos do pacote `PL_NFAg_1.00e_NT2026.001 RTC_VincPgto_1.01`.

## O que este pacote NÃO prova

- **Não** foi validado contra uma NFAg autorizada real: nenhuma foi transmitida.
- Não traz WSDL: os endereços estão na página de serviços (`Nfag-Servicos.html`), e o WSDL exige certificado de
  cliente.
