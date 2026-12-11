# Schemas da distribuição DF-e do MDF-e 1.00 — origem e versão

Pacote oficial de liberação da distribuição de DF-e de interesse dos atores do MDF-e (`MDFeDistribuicaoDFe`),
leiaute **1.00**, da NT MDF-e 2015.002 v1.03 (Serviço de distribuição de DF-e de interesse dos atores do MDF-e).

| Campo | Valor |
|---|---|
| Link do pacote (Portal SVRS do MDF-e) | https://dfe-portal.svrs.rs.gov.br/MDFE/DownloadArquivoEstatico/?sistema=MDFE&tipoArquivo=2&nomeArquivo=PL_MDFeDistDFe_100.zip |
| Arquivo baixado | `PL-MDFeDistDFe-100.zip` (7.377 bytes, sha256 `2dc8844ca085da8b7ebfab631425a3542b45f75e632af58e95350d2d77ee8725`), obtido em 2026-12-03 |
| Arquivos `.xsd` extraídos | 5, **sem alteração de bytes** (vêm com CRLF; `.xsd` é `-text` no `.gitattributes`) |
| Integridade | SHA-256 por arquivo em `data/xsd_manifest.json` |

Arquivos: `distDFeInt_v1.00.xsd` (pedido), `retDistDFeInt_v1.00.xsd` (retorno), `tiposDistDFe_v1.00.xsd`,
`tiposGeralMDFe_v1.00.xsd` e `xmldsig-core-schema_v1.01.xsd`. Ficam numa pasta própria porque
`tiposGeralMDFe_v1.00.xsd` não é o `tiposGeralMDFe_v3.00.xsd` do leiaute do MDF-e (`mdfe-3.00`).

## O que este pacote NÃO prova

- **Não** foi validado contra um retorno real do Ambiente Nacional do MDF-e: nenhuma chamada foi feita.
- O conteúdo de cada `docZip` (`procMDFe`, `procEventoMDFe`) é validado pelos schemas de `mdfe-3.00`, não por
  estes.
