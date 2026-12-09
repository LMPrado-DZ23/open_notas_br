# CT-e modelo 57: inutilização não aplicável ao leiaute 4.00

## Decisão

Não implementar pedido de inutilização para CT-e modelo 57 no leiaute 4.00. O MOC CT-e 4.00 registra a eliminação do serviço e a NT CT-e 2023.001 v1.03 documenta sua desativação. A existência de material histórico do serviço não demonstra vigência do leiaute antigo.

Esta conclusão é específica de CT-e modelo 57 e do leiaute 4.00. Não se aplica a NF-e/NFC-e nem afirma que a operação nunca existiu.

## Evidências oficiais preservadas

- MOC CT-e 4.00, fevereiro de 2023: seção de histórico registra “Eliminação do serviço de Inutilização”. Arquivo oficial já versionado em `sources/oficiais/insumos-2026-12-03/cte/manuais/CTe-MOC-CT-e-Viso-Geral-Verso-4.0-fevereiro-2023.pdf`. [Fonte oficial](https://www.cte.fazenda.gov.br/portal/exibirArquivo.aspx?conteudo=0eu1YksSGXM%3D).
- NT CT-e 2023.001 v1.03: texto extraído confirma “Desativação do serviço de inutilização”. SHA-256 `f3afe7d1aea6e4a2d05c20861344180baccce54da0e21f2bbcf2e41f0b032e3b`.
- PL_CTe 4.00 corrigido — NT 2026.001 v1.01: ZIP oficial tem 47 itens e nenhum XSD `inutCTe`. SHA-256 `6d61b6a586f8afc7312761cd7d16450770d194b5eae1a84805431975bd1a3ee4`. [Fonte oficial do arquivo](https://www.cte.fazenda.gov.br/portal/exibirArquivo.aspx?conteudo=2oAI3pZFSWk%3D); [listagem oficial](https://www.cte.fazenda.gov.br/portal/listaConteudo.aspx?tipoConteudo=0xlG1bdBass%3D).
- O pacote 4.00 e a NT foram preservados em `sources/oficiais/insumos-2026-12-06/cte/` e registrados em `sources/manifest.yaml`.

O schema histórico `inutCTe_v2.00.xsd`, associado à NT 2013.013, não substitui um contrato vigente 4.00.

## Verificação reproduzível

`zipfile` listou os 47 itens do pacote oficial; nenhum nome continha `inutCTe`. O hash do ZIP e da NT foi recalculado após a cópia. Nenhum endpoint fiscal, certificado ou transmissão foi usado.
