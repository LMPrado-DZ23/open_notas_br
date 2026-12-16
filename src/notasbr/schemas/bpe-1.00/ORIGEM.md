# Schemas do BP-e 1.00 — origem e versão

Pacote de liberação oficial do BP-e (modelo 63), **PL_BPe_100b NT 2026.005 RTC SN 1.01**, o mais recente entre os
pacotes do insumo do dono e o que vale em 15/12/2026 (ADR 0042). É cumulativo: traz o leiaute da NT 2026.004 RTC
1.02 (valor líquido `vBPLiq`, grupo `gMultaJuros`, evento de fornecimento não realizado em todos os modais), o grupo
IBSCBS da NT 2025.001 RTC v1.14a, a vinculação de pagamento da NT 2026.001 v1.01 e acrescenta o campo do Simples
Nacional da NT 2026.005 (`emit/tpRegimeIBSCBS`) e os eventos do fisco 412140/412141.

| Campo | Valor |
|---|---|
| Página de origem | https://dfe-portal.svrs.rs.gov.br/Bpe/Documentos |
| Pacote (bytes, sha256) | 50549, `596c4f883cf8a9a763108a29ce5753b3cdee44d0d14cfb7448d5ed8436c94fa2` |
| Cópia do pacote | `sources/oficiais/insumos-2026-12-03/bpe/esquemas/PL-BPe-100b-NT2026.005-RTC-SN-1.01.zip` |
| Registro | `sources/manifest.yaml`, id `F-INS-bpe-pl-bpe-100b-nt2026-005-rtc-sn-1-01` |
| Arquivos `.xsd` extraídos | 29, sem nenhuma alteração de bytes (CRLF como publicados) |
| Obtido em | 2026-12-03 (insumo do dono); extraído em 2026-12-15 com Python isolado (`-I`) |
| Integridade | SHA-256 por arquivo em `data/xsd_manifest.json` |

## Por que este pacote

Os seis pacotes do insumo (`sources/oficiais/insumos-2026-12-03/bpe/esquemas/`) foram comparados arquivo a arquivo.
O PL NT 2026.005 RTC SN 1.01 só difere do PL NT 2026.004 RTC 1.02 em `bpeTiposBasico_v1.00.xsd` (o campo opcional
`tpRegimeIBSCBS`) e nos eventos novos `evTributacaoSN_v1.00.xsd` e `evCancTributacaoSN_v1.00.xsd` (do fisco). As
duas NTs estão em produção desde 14/12/2026. A ordem de sobreposição das NTs e as vigências estão no ADR 0042.

## O que este pacote NÃO prova

- **Não** foi validado contra um BP-e autorizado real: nenhum foi transmitido.
- Não traz WSDL: os endereços estão na página de serviços (`sources/oficiais/bpe-servicos-2026-12-15/`), e o
  WSDL exige certificado de cliente.
- Não traz o esquema dos eventos de confirmação do embarque (110130/110131) da NT 2026.006 v1.00: ele ainda não
  foi publicado.
