# Schemas da distribuição DF-e do CT-e 1.00 — origem e versão

Pacote oficial de schemas do serviço de distribuição de DF-e de interesse dos atores do CT-e
(`CTeDistribuicaoDFe`), leiaute **1.00**, da NT CT-e 2015.002 v1.00a ("Web Service de Distribuição de DF-e de
Interesse dos Atores do CT-e (PF ou PJ)").

| Campo | Valor |
|---|---|
| Página que lista o pacote (Portal SVRS do CT-e, Documentos) | https://dfe-portal.svrs.rs.gov.br/Cte/Documentos ("NT 2015.002 - Distribuição aos Atores (v1.00a)") |
| Link do pacote | https://dfe-portal.svrs.rs.gov.br/CTE/DownloadArquivoEstatico/?sistema=CTE&tipoArquivo=2&nomeArquivo=PL_CTeDistDFe_100.zip |
| Arquivo baixado | `PL_CTeDistDFe_100.zip` (5.501 bytes, sha256 `f546a5792e2b70af28a825a944a34e0e91a78722d014be021d86318217f3b7b6`), obtido em 2026-12-13 |
| Cópia do pacote e da NT | `sources/oficiais/cte-distdfe-2026-12-13/` (registros no `sources/manifest.yaml`) |
| Arquivos `.xsd` extraídos | 4, **sem alteração de bytes** (vêm com CRLF; `.xsd` é `-text` no `.gitattributes`) |
| Integridade | SHA-256 por arquivo em `data/xsd_manifest.json` |

Arquivos: `distDFeInt_v1.00.xsd` (pedido), `retDistDFeInt_v1.00.xsd` (retorno), `tiposDistDFe_v1.00.xsd` e
`xmldsig-core-schema_v1.01.xsd` (byte a byte igual ao do pacote do MDF-e). O namespace é o do CT-e
(`http://www.portalfiscal.inf.br/cte`); os nomes dos arquivos coincidem com os do MDF-e e da NF-e, então o pacote
fica numa pasta própria.

Diferenças de leiaute que importam: o pedido do CT-e tem `cUFAutor` **obrigatório** (na NF-e é opcional; no MDF-e
não existe) e não tem consulta por chave (só `distNSU` e `consNSU`).

## O que este pacote NÃO prova

- **Não** foi validado contra um retorno real do Ambiente Nacional do CT-e: nenhuma chamada foi feita.
- O conteúdo de cada `docZip` (`cteProc`, `cteOSProc`, `procEventoCTe`) é validado pelos schemas de `cte-4.00`,
  não por estes.
- O envelope SOAP (namespace do WSDL, elemento de operação) não está no pacote nem na NT: o WSDL do Ambiente
  Nacional exige certificado de cliente.
