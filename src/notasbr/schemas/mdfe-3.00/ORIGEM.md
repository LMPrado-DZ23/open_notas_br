# Schemas de MDF-e 3.00 — origem e versão

Pacote oficial de esquemas XML do MDF-e, versão **3.00**, obtido do Portal do Conhecimento
de Transporte Eletrônico (mesma página dos schemas de CT-e).

| Campo | Valor |
|---|---|
| Página de origem | https://www.cte.fazenda.gov.br/portal/listaConteudo.aspx?tipoConteudo=0xlG1bdBass%3D |
| Link do pacote | https://www.cte.fazenda.gov.br/portal/exibirArquivo.aspx?conteudo=KnJNEIBHgBg= |
| Formato | ZIP, `application/zip` |
| Arquivos `.xsd` extraídos | 41 |
| Obtido em | 2026-11-26 (primeira cópia); conteúdo atual: pacote 1.04, abaixo |
| Integridade | SHA-256 por arquivo em `data/xsd_manifest.json` |

## Como este pacote foi localizado

A página lista 69 anexos. Testar cada um por `Content-Type` e depois **abrir o ZIP** foi o que
identificou o pacote certo: os candidatos incluem BP-e, CT-e, MDF-e e outros documentos, e o
nome do arquivo não é revelado pela página. O critério de identificação foi a presença de
`mdfe`/`MDFe` nos nomes dos `.xsd`.

## O que este pacote NÃO prova

- **Não** foi validado contra um MDF-e autorizado real: nenhum foi transmitido.
- Cobre o leiaute 3.00, vigente na data de obtenção; uma NT posterior pode substituir arquivos.
- Não cobre CT-e, que tem pacote próprio em `cte-4.00`.

## Atualização de 2026-12-23: PL_MDFe_300b NT 2025.001 1.04

Os 41 arquivos passam a ser os bytes de
`sources/oficiais/insumos-2026-12-03/mdfe/esquemas/PL-MDFe-300b-NT012025-1.04.zip` (SVRS, sha256 `fc53c880…`,
`F-INS-mdfe-pl-mdfe-300b-nt012025-1-04` em `sources/manifest.yaml`), publicado em 25/04/2026 na página
"Documentos" do MDF-e do SVRS. A página e o nome do ZIP dizem 1.04; a pasta dentro dele chama-se
`PL_MDFe_300b_NT012025_1.05`. Comparado com o que estava aqui (o pacote 1.03), só dois arquivos mudam de conteúdo:

| Arquivo | Mudança |
|---|---|
| `mdfeTiposBasico_v3.00.xsd` | `TProcEmi` aceita também `4` (emissão por Provedor de Assinatura e Autorização, PAA) |
| `mdfeModalRodoviario_v3.00.xsd` | `infContratante/CNPJ` passa de `TCnpjOpc` para `TCnpj` (o CNPJ vazio deixa de ser aceito) |

A data de implantação do 1.04 não está em nenhuma fonte versionada: a pendência está em
`app/contrato_v2/vigencia.py`.

## Fim de linha

Até 2026-12-23 os arquivos estavam aqui com o CRLF do ZIP trocado por LF. Como o `.gitattributes` marca `*.xsd -text`
(sem normalização no checkout), a troca não é mais necessária: os bytes são os do ZIP, e
`tests/test_transporte_pacotes_oficiais.py` confere um a um.
