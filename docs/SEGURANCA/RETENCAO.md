# Retenção de documento fiscal — prazo com fonte citada

**Pergunta:** por quanto tempo o XML/procNFe pode ficar guardado antes de poder ser eliminado?

**Resposta curta:** **5 anos**, contados de forma conservadora. O código (`app/core/retencao.py`) devolve a data
limite e o motivo, e o teste **lê o arquivo oficial** para conferir a letra da lei.

## O encadeamento das fontes

| Fonte | O que diz | Arquivo |
|---|---|---|
| **Ajuste SINIEF 07/05**, cláusula quarta, § 3º, II | a chave identifica a NF-e "pelo **prazo decadencial estabelecido pela legislação tributária**" — o ajuste **não fixa o número** | `sources/oficiais/insumos-2026-12-03/legislacao/ajuste-sinief-07-2005-NFe.htm` |
| **CTN (Lei 5.172/1966), art. 173** | o direito de a Fazenda constituir o crédito extingue-se após **5 (cinco) anos** | `sources/oficiais/insumos-2026-12-03/legislacao/ctn-l5172-compilado.htm` (sha256 `2f28b149…` com fim de linha LF, conferido por `sha256_ctn()`) |
| **CTN, art. 195** | não há disposição que limite o direito da Fazenda de examinar "livros, arquivos, documentos" | idem |

O prazo **não** foi escolhido por costume nem copiado de outro produto: vem do art. 173 e o ajuste remete a ele.

## Por que a contagem é conservadora

Emissão em **2026-05-10** → guarda até **2032-01-01** (2026 + 5 = 2031; o exercício seguinte começa em 2032).

Guardar um exercício a mais custa disco; eliminar um dia antes do prazo é infração. O código escolhe o erro barato,
e diz isso no texto.

## Relação com a LGPD

Dado pessoal em documento fiscal tem **base legal de guarda** (obrigação legal e exercício regular de direito). Um
pedido de eliminação sobre documento dentro do prazo é **recusado**, com o dispositivo na resposta —
`motivo_da_recusa()` devolve a frase pronta. Fora do prazo, a eliminação é possível.

Eliminação **não** é "apagar a linha": o documento fiscal é evidência de autorização (A5) e a trilha de auditoria é
append-only. A política de eliminação de dado pessoal em documento fora do prazo será implementada junto das rotas de
LGPD (F7), e o que ela **não** pode fazer já está definido aqui.

**Trilha de auditoria (ADR 0041).** A trilha é encadeada por HMAC, e o dado pessoal dela (`ator`, `recurso_id`,
`detalhe`) fica **fora** do HMAC: entra só um compromisso com sal aleatório por evento. Fora do prazo acima,
`app/core/auditoria_cadeia.eliminar_dados_pessoais` anula esses campos e o sal sem quebrar a cadeia; dentro do prazo,
recusa com o texto de `motivo_da_recusa`. O banco aceita essa alteração e nenhuma outra. A rota pública continua na F7.

**Importação em lote da NFS-e (`/v2/{modelo}/importacoes`).** As células das linhas não são documento fiscal: são o rascunho do
pedido, com dado do tomador. O arquivo não é guardado, e as células são apagadas pelo worker (prévia sem confirmação em 24 h ou
descartada, na passada seguinte; importação concluída em 168 h). A confirmada conclui em até 168 h de espera, ou antes, se cancelada. A nota emitida segue o prazo de 5 anos. A trilha guarda contagens e SHA-256, nunca o conteúdo.
