# Schemas de CT-e 4.00 — origem e versão

Pacote oficial de esquemas XML do CT-e, versão **4.00**, obtido do Portal do Conhecimento de
Transporte Eletrônico.

| Campo | Valor |
|---|---|
| Página de origem | https://www.cte.fazenda.gov.br/portal/listaConteudo.aspx?tipoConteudo=0xlG1bdBass%3D |
| Link do pacote | https://www.cte.fazenda.gov.br/portal/exibirArquivo.aspx?conteudo=jLXuXo1j17A= |
| Formato | ZIP, `application/zip`, 98.680 bytes |
| Arquivos `.xsd` extraídos | 49 |
| Obtido em | 2026-11-26 |
| Integridade | SHA-256 por arquivo em `data/xsd_manifest.json` |

## Por que estes arquivos existem aqui

O gerador de XML de CT-e precisa validar contra o leiaute oficial antes de assinar e enviar.
Escrever o gerador sem schema produz XML que parece correto e é recusado na primeira
transmissão real, sem indicação clara do motivo.

## O que este pacote NÃO prova

- **Não** foi validado contra um XML autorizado real: nenhum CT-e foi transmitido.
- O pacote cobre CT-e (modelo 57), GTV-e, CT-e OS e CT-e Simplificado. **Não** cobre MDF-e
  (modelo 58), que exige pacote próprio.
- A versão 4.00 é a vigente na data de obtenção; uma NT posterior pode substituir arquivos.

## Fim de linha

Até 2026-12-23 os arquivos estavam aqui com o fim de linha do ZIP trocado por LF (e o `cteTiposBasico_v4.00.xsd`, que no
ZIP usa só CR, sem quebra nenhuma). Como o `.gitattributes` marca `*.xsd -text` (sem normalização no checkout), a troca
não é mais necessária: os 50 arquivos são os bytes do ZIP, e `tests/test_transporte_pacotes_oficiais.py` confere um a um.

## Atualização de 2026-12-15: PL_CTe_400 NT 2026.005 RTC SN 1.01

Pacote `sources/oficiais/cte-nts-2026-12-15/PL_CTe_400_NT2026.005-RTC-SN_1.01.zip` (SVRS, sha256
`e2a29a71…`, origem em `sources/oficiais/cte-nts-2026-12-15/ORIGEM.md`). É o mais novo e cumulativo: contém tudo o
que o `PL_CTe_400_NT2026.004 RTC_1.02` traz. Comparado arquivo a arquivo (fim de linha normalizado) com o que estava
aqui (NT 2026.005 RTC SN 1.00), mudam quatro arquivos:

| Arquivo | Mudança |
|---|---|
| `cteTiposBasico_v4.00.xsd` | `TEmail` passa a `[^\s@]+@[^\s@]+\.[^\s@]{2,}` (sem espaço; domínio de 2+ caracteres) |
| `cteModalDutoviario_v4.00.xsd` | novo `dRefPgto` opcional (data de referência do pagamento, NT 2026.004 §7) |
| `evTributacaoSN_v1.00.xsd` | elemento raiz renomeado de `evTributacaoSN` para `evTribSN` |
| `evEstornoApropCredPres_v4.00.xsd` | novo: estorno da apropriação do crédito presumido (NT 2026.004 v1.02 §11) |

O `PL_CTe_400_NT2024.002_1.05.zip` (CT-e Simplificado) é anterior: os arquivos dele que diferem dos daqui são versões
sem a reforma; o `cteSimp_v4.00.xsd` é idêntico. Decisão em `docs/DECISOES.md`, ADR-022.
