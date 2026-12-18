# Schemas da DC-e 1.00 — origem e versão

Pacote de liberação oficial da Declaração de Conteúdo eletrônica (modelo 99), **PL_DCe_v1.00a NT 2024.001 v1.00**, o
que acompanha a Nota Técnica 2024.001 (ECT, transportadora, `tpEmis` 2, novos campos de informação adicional). As
versões 1.10 a 1.40 da NT mudam regras e documentação, sem pacote novo. Escolha e conflitos: ADR 0030.

| Campo | Valor |
|---|---|
| Link do pacote | https://dfe-portal.svrs.rs.gov.br/DCE/DownloadArquivoEstatico/?sistema=DCE&tipoArquivo=2&nomeArquivo=PL_DCe_v1.00a_NT2024.001v1.00.zip |
| Pacote (bytes, sha256) | 35717, `9530d6c15f44de07cf4acc18566196a381f11051b59af3c2e36e3c8473701a6a` |
| Cópia do pacote | `sources/oficiais/insumos-2026-12-03/dce/esquemas/PL-DCe-v1.00a-NT2024.001v1.00.zip` |
| Arquivos `.xsd` copiados | 17, sem nenhuma alteração de bytes |
| Obtido em | 2026-12-03 (insumo do dono, `sources/manifest.yaml`, `F-INS-dce-pl-dce-v1-00a-nt2024-001v1-00`) |
| Integridade | SHA-256 por arquivo em `data/xsd_manifest.json` |

## Como a pasta plana foi montada

O pacote tem três pastas (`dce/`, `evento/`, `consulta/`), cada uma com cópia de `tiposGeralDCe_v1.00.xsd` e de
`xmldsig-core-schema_v1.01.xsd` — idênticas byte a byte. Foram copiados: os 6 arquivos de `dce/`, os 5 próprios de
`evento/` e os 6 próprios de `consulta/`.

**Não** foi copiado `consulta/dceTiposBasico_v1.00.xsd`: difere do de `dce/` (sem `infSolicDCe`, `tpEmit` `[0-3]`,
`cPais` opcional no destinatário) e nenhum esquema da consulta o inclui. O documento vale pelo de `dce/`.

## O que este pacote NÃO prova

- **Não** foi validado contra uma DC-e autorizada real: nenhuma foi transmitida.
- Não traz WSDL: os endereços estão na página de serviços (`sources/oficiais/dce-servicos-2026-12-15/`), e o WSDL
  exige certificado de cliente.
- O grupo `infSolicDCe` é obrigatório aqui e reservado ao fisco no Anexo I (ZB01-10): ver ADR 0030, item 4.1.
