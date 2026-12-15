# Endereços dos web services da NF-e 4.00 (modelo 55) e da NFC-e (modelo 65)

Baixado em 2026-12-15 09:39 -0300, sem certificado, por GET das páginas públicas. **Nenhum endereço de web service foi
chamado.** Os bytes abaixo são os salvos (HTML UTF-8, fim de linha CRLF; `.gitattributes` marca `-text`), e o SHA-256 foi
conferido de novo em 2026-12-15 sobre os arquivos versionados.

| Arquivo | Página | Bytes | SHA-256 |
|---|---|---|---|
| portal-nacional-producao.html | https://www.nfe.fazenda.gov.br/portal/webServices.aspx?tipoConteudo=OUC/YVNWZfo= | 56213 | 22401dd2e7e6fe4dfa71e596d55e016908c941e9b3422b9909f56adfd4c9e6bf |
| portal-nacional-homologacao.html | https://hom.nfe.fazenda.gov.br/portal/webServices.aspx?tipoConteudo=OUC/YVNWZfo= | 56309 | 27159aa6aaefac6f74f00924da99c420d47244d5cebfb1db73463d88843a28f2 |
| svrs-servicos.html | https://dfe-portal.svrs.rs.gov.br/Nfe/Servicos | 104975 | 572c7e1cfb20f1c15c5531831e5c0acb907aa3efc2c8ce22867499140e1e9cc1 |
| svrs-nfce-servicos.html | https://dfe-portal.svrs.rs.gov.br/Nfce/Servicos | 76221 | eb3357174cb9ccecda6ad2d9034c9b6ef1c96b3407be4a66591efbca06d63f3d |

Uso: carga de `NFeRecepcaoEvento` (cancelamento, carta de correção, manifestação, eventos da RTC), por autorizador e
ambiente, e conferência das demais linhas vindas do ACBr; endereços da NFC-e (modelo 65) das UF que a página da NFC-e cobre. Extração por `scripts/extrair_webservices_nfe.py` para
`data/nfe_servicos_oficial.json` e `data/endpoints_nfe_oficial.json`.

## O que cada página contém

- **Portal Nacional (produção e homologação):** listas de UF por autorizador (SVAN, SVRS, SVC-AN, SVC-RS) e uma tabela por
  autorizador: AM, BA, GO, MG, MS, MT, PE, PR, RS, SP, SVAN, SVRS, SVC-AN, SVC-RS e AN (Ambiente Nacional:
  `NFeDistribuicaoDFe` 1.00 e `RecepcaoEvento` 4.00). Várias URL (GO, MT, PR e parte de PE) são publicadas com `?wsdl`.
- **Portal SVRS (`/Nfe/Servicos`):** as tabelas dos 12 autorizadores de UF (sem SVC e AN), produção e homologação, sem
  `?wsdl`, e a nota "para obter o WSDL informe a URL do respectivo serviço concatenado com o parâmetro ?wsdl".
  Não traz a relação UF -> autorizador.

## Limites conhecidos

- **Portal SVRS da NFC-e (`/Nfce/Servicos`, baixada em 2026-12-15):** tabelas de AM, GO, MS, MT, PR, RS, SP e SVRS, produção e
  homologação, com os seis serviços do catálogo (`RecepcaoEvento` inclusive) e `NFeConsultaCadastro` em parte; sem `?wsdl`.
  **Não diz quais UF a SVRS atende**, e a relação UF -> autorizador da NF-e (página nacional) não vale para o modelo 65.
  Por isso só AM, GO, MS, MT, PR, RS e SP têm linha oficial de NFC-e. As outras 20 UF (AC AL AP BA CE DF ES MA MG PA PB PE PI
  RJ RN RO RR SC SE TO) ficam com a linha de terceiro (ACBr), e a fonte que falta é a relação UF -> autorizador da NFC-e (Portal
  da NFC-e / ENCAT). O endereço do 65 não é presumido igual ao do 55 (GO é o único em que coincidem).
- As listas de UF por SVC **diferem entre produção e homologação** (PI: SVC-AN em produção, SVC-RS em homologação), e as
  tabelas SVC-AN e SVC-RS de cada página (autorização, consulta, evento e status) são a fonte das linhas `*SVC` do catálogo,
  por UF e ambiente, cada ambiente com a lista da própria página.
  `data/contingencia_uf.json` vem da página de produção de 2026-12-03 (mesmo conteúdo da de 2026-12-15).
- O Ambiente Nacional de homologação é `hom1.nfe.fazenda.gov.br` (não `hom.nfe.fazenda.gov.br`, que era o valor informado
  antes pelo dono).
- `NfeConsultaCadastro` aparece nas páginas mas não tem valor no enum `ServicoSefaz`: fica no dado extraído, não vira linha.
