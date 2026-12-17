# Schemas da NFCom 1.00 — origem e versão

Pacote de liberação oficial da NFCom (modelo 62), **PL_NFCOM_1.00 NT 2026.005 RTC SN 1.01**, o mais recente
publicado no Portal Nacional da NFCom na data da coleta. É cumulativo: traz o leiaute da NT 2026.004 RTC 1.02
(valor líquido, município do terminal principal, IBS/CBS) e acrescenta os campos do Simples Nacional da
NT 2026.005 (`emit/tpRegimeIBSCBS`, `IBSCBS/gTribSN`) e os eventos do fisco 412140/412141.

| Campo | Valor |
|---|---|
| Página de origem | https://dfe-portal.svrs.rs.gov.br/NFCOM/Documentos |
| Link do pacote | https://dfe-portal.svrs.rs.gov.br/NFCOM/DownloadArquivoEstatico/?sistema=NFCOM&tipoArquivo=2&nomeArquivo=PL_NFCOM_1.00_NT2026.005%20RTC%20SN%201.01.zip |
| Pacote (bytes, sha256) | 42187, `a0452b68f0735c4c6d1419f1a7905b15b6c60f2b92f8bbfe3dfc86457350b755` |
| Cópia do pacote | `sources/oficiais/nfcom-2026-12-13/PL_NFCOM_1.00_NT2026.005-RTC-SN-1.01.zip` |
| Arquivos `.xsd` extraídos | 22, sem nenhuma alteração de bytes (CRLF como publicados) |
| Obtido em | 2026-12-13 |
| Integridade | SHA-256 por arquivo em `data/xsd_manifest.json` |

## Por que este pacote e não o 2026.004 1.01 / 2026.005 1.00 do insumo

O insumo do dono (`MANIFESTO.tsv`, obtido em 2026-12-03 no Portal Nacional da NF-e) traz o PL NT 2026.004 v1.01 e o
PL NT 2026.005 v1.00. O Portal da NFCom publicou depois o NT 2026.004 RTC 1.02 e o NT 2026.005 RTC SN 1.01 (página de
documentos, 02/12/2026). Os 22 arquivos deste pacote só diferem do PL NT 2026.004 RTC 1.02 em
`nfcomTiposBasico_v1.00.xsd` (campos opcionais do Simples) e no evento novo `evTributacaoSN_v1.00.xsd`; os quatro
pacotes ficam em `sources/oficiais/nfcom-2026-12-13/` com sha256 em `sources/manifest.yaml`.

## O que este pacote NÃO prova

- **Não** foi validado contra uma NFCom autorizada real: nenhuma foi transmitida.
- Não traz WSDL: os endereços estão na página de serviços (`nfcom-servicos.html`), e o WSDL exige certificado de
  cliente.
