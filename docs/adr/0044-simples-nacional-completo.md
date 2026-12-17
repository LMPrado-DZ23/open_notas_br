# ADR 0044 — Simples Nacional completo: regras, vigência e fonte de cada uma

- **Estado:** aceito
- **Escopo:** `app/tributario/simples_receita.py` (receita segregada), `app/tributario/simples_regras.py` (regras do
  mês), `app/tributario/simples_apuracao.py` (cálculo e memória), `app/tributario/simples_schemas.py` (contrato
  HTTP), `app/tributario/simples_previa.py` (prévia de um anexo), rotas
  `POST /v1/tributario/simples/apuracao` e `POST /v1/tributario/simples/previa`
- **Data:** 2026-12-17
- **Origem:** Emenda 03, etapa A0. Estende o ADR-019 e substitui a recusa do ISS acima do teto que ele mantinha

## Fontes

| Sigla | Documento | Arquivo |
|---|---|---|
| R140 | Resolução CGSN 140/2018 consolidada (alterações até a 198/2026) | `sources/oficiais/motor-tributario-2-2026-12-13/resolucao-cgsn-140-2018-vigente.json` |
| R196 | Resolução CGSN 196/2026 | `sources/oficiais/simples-completo-2026-12-17/resolucao-cgsn-196-2026-vigente.json` |
| MAN | Manual do PGDAS-D de 13/11/2026, válido até o PA 12/2026 | `.../manual-pgdas-d-2018-2026-v20261113.pdf` |
| P&R | Perguntas e Respostas do Simples Nacional | `.../perguntas-e-respostas-simples-nacional.pdf` |
| NOT | Notícia do sublimite de 2026 (Portaria CGSN 54/2025) | `.../noticia-sublimite-2026.html` |
| LC 123 | Texto compilado do Planalto | `sources/oficiais/lc123/lcp123.htm` |
| LC 214 | Texto compilado, com a LC 227/2026; arts. 517 a 519, 542 a 544 | `sources/oficiais/insumos-2026-12-03/lc-214-2025.htm` |

O número depois de `#` é o `idSegmento` da R140. Segmento com `agendado: true` avisa que a redação muda em
01/01/2027, mas **vem sem texto**: o conteúdo novo está na Resolução CGSN 190/2026, que não está versionada. Para
2027 vale então o texto da lei (LC 123 na redação dos arts. 517 a 519 da LC 214), o da R196 e, onde os dois não
bastam, a P&R. O que nenhum deles fecha é recusado citando a Resolução CGSN 190/2026.

## Regras até 12/2026

| Regra | Fonte | Segmento ou página |
|---|---|---|
| RBT12: 12 meses anteriores ao PA; RBT12 zero vale R$ 1,00 | R140, art. 21, II e parágrafo único; art. 22, §1º | #1892156, #1892163, #1892165 |
| Interno e externo em bases separadas | R140, arts. 16, §3º, II, e 23 | #1892132, #1892174 |
| Início de atividade: mês 1 = receita x 12; meses 2 a 12 = média dos anteriores x 12; do 13º em diante, regra geral | R140, art. 22, §§2º a 4º; P&R 5.4.1 | #1892166 a #1892170; p. 53-55 |
| RBT12 acima do teto com RBA dentro dele: última faixa, com a RBT12 real | R140, art. 22, §5º; MAN ex. 10 | #1892171 a #1892173; p. 120-122 |
| Fator R: FS12 / RBT12 (interno + externo); >= 0,28 vai ao Anexo III, abaixo ao V | R140, arts. 25, §1º, V, e 26 | #1892224, #1892297 a #1892299 |
| Folha: remuneração do trabalho e pró-labore, 13º na competência da contribuição, CPP e FGTS recolhidos; fora aluguel e lucro distribuído | R140, art. 26, §§1º a 3º | #1892300 a #1892304 |
| Fator R no mês de início: folha e receita do próprio mês; 0,28 só com folha, 0,01 só com receita | R140, art. 26, §6º | #1892312 a #1892315 |
| Fator R depois do início: 0,01 sem folha (com ou sem receita), 0,28 com folha e sem receita | R140, art. 26, §7º | #1892316 a #1892320 |
| Anexo por atividade | R140, art. 25, §1º | #1892201 a #1892257 |
| Exportação: saem Cofins, PIS, IPI, ICMS e ISS | R140, art. 25, §3º; MAN ex. 6 | #1892261; p. 111-113 |
| PIS e Cofins concentrados ou por ST: saem só eles | R140, art. 25, §§6º e 7º | #1892264 a #1892267 |
| ICMS: substituído e antecipação com encerramento sem o percentual; substituto recolhe o próprio no DAS | R140, art. 25, §8º, e art. 28 | #1892268 a #1892272 |
| ISS retido sai; ISS de outro município fica no DAS com o destino informado | R140, art. 25, §9º; LC 123, art. 18, §4º-A, II e V | #1892273 a #1892276 |
| Imunidade: sai só o tributo imune | R140, art. 30 | #1892355 |
| Isenção e redução de ICMS e ISS específicas do Simples; piso de 2% do ISS fora dos subitens 7.02, 7.05 e 16.01 | R140, arts. 31, 32 e 35; MAN 6.6.8, 6.6.9 e ex. 12 | #1892358 a #1892396; p. 30-32, 124-125 |
| Isenção e redução da cesta básica (ICMS) | R140, art. 36; MAN 6.6.10 e 6.6.11 | #1892397 a #1892399; p. 32-33 |
| Valor fixo de ICMS e ISS: ME de até R$ 360 mil no ano anterior, um estabelecimento, fora do ano de início, com tetos | R140, art. 33 | #1892369 a #1892392 |
| Exigibilidade suspensa: valor declarado, fora do DAS. Lançamento de ofício: percentual desconsiderado | MAN 6.6.5 e 6.6.7 | p. 29-30 |
| Limite de R$ 4,8 milhões no interno e outro igual na exportação; em início de atividade, R$ 400 mil por mês | R140, arts. 2º, §§1º a 3º, e 3º | #1891907 a #1891911, #1891932 a #1891939 |
| Sublimite de R$ 3,6 milhões, ou R$ 1,8 milhão na UF que adotou; em início, R$ 300 mil ou R$ 150 mil por mês | R140, arts. 9º, §1º, e 12, §2º | #1892042, #1892043, #1892054 |
| Efeito do excesso: até 20%, ano seguinte; acima, mês seguinte; em início de atividade e acima de 20%, retroage ao início | R140, arts. 2º, §3º, 3º, §2º, e 12, §§1º e 4º | #1891909 a #1891911, #1891934 a #1891936, #1892051 a #1892058 |
| Ano anterior acima do sublimite: ICMS e ISS fora desde janeiro; acima do limite: sem DAS | MAN 8.4.1 e mensagens E0090 a E0092 | p. 79-80, 129 |
| Parcela do mês acima do sublimite ou do limite: fórmulas próprias | R140, art. 24; MAN ex. 8, 9 e 11 | #1892176 a #1892198; p. 114-124 |
| RBT12 na 6ª faixa sem sublimite excedido: ICMS e ISS pela fórmula da 5ª | R140, art. 21, III, b | #1892162 |
| ISS de no máximo 5%, com a diferença nos tributos federais | R140, art. 21, III, a; LC 123, nota (*) dos Anexos III e IV | #1892161 |
| Regime de caixa só na base do mês; limites e alíquota pela competência | R140, arts. 16, 19 e 20; MAN ex. 7 | #1892127, #1892144; p. 113-114 |
| PA 12/2026 no regime de caixa integra o que falta receber | R140, art. 144-C (R196) | #2750689 a #2750691 |

Sublimites por ano: 2018, R$ 1,8 milhão no Acre, Amapá e Roraima e R$ 3,6 milhões nos demais (MAN, p. 79); 2026,
R$ 3,6 milhões em todas as UFs (NOT). De 2019 a 2025 não há fonte no repositório.

## Regras de 2027 em diante

| Regra | Fonte |
|---|---|
| Anexos novos por vigência, com CBS e IBS | LC 214, art. 519 (já no ADR-019) |
| RBT12 e FS12: 12 meses antecedentes ao mês anterior ao PA (PA 01/2027 = 12/2025 a 11/2026) | LC 123, art. 18, §§1º, 1º-A, 5º-K e 24; P&R 5.3.2 |
| Início de atividade: meses 1 e 2 na 1ª faixa; meses 3 a 13 pela média dos meses da janela x 12 | P&R 5.4.2 (p. 55-56) |
| Fim do regime de caixa | LC 123, art. 18, §3º; P&R 5.7 |
| Indústria no Anexo I; no II só o produto com IPI mantido (ADCT, art. 126, III, a) | LC 123, art. 18, §§4º, I e II, e 5º |
| Sublimite único de R$ 3,6 milhões para ICMS, ISS e IBS; em 2033, só IBS | LC 123, art. 13-A; LC 214, arts. 518 e 542, XXXVI, e (revoga os arts. 19 e 20) |
| Excesso até o mês dos efeitos: tributado junto, pela mesma alíquota efetiva | LC 123, art. 18, §§16 a 17-C |
| Exportação: saem ICMS, ISS, IPI, IBS e CBS | LC 123, art. 18, §§14 e 14-A |
| Monofásica e ST também para IBS e CBS | LC 123, art. 18, §4º-A, I |
| IBS e CBS pelo regime regular: fora do DAS | LC 123, art. 13, §9º |
| Teto do ISS por ano (5%; 4,5%; 4%; 3,5%; 3%), com a diferença nos federais e no IBS | LC 123, art. 18, §1º-B, I; nota (*) dos Anexos XX e XXI; R196, art. 21, III |
| Contratação pela administração pública: receita identificada à parte, sem mudar o valor | R196, art. 25-A |

## Decisões de interpretação

1. **Arredondamento.** O manual calcula com todas as casas e arredonda o valor de **cada tributo** ao centavo; o total
   é a soma (ex. 6: 9.935,02, e não 9.935,00). A apuração segregada faz assim, por parcela e por trecho (abaixo e
   acima do sublimite). A prévia de um anexo mantém o contrato dela: total arredondado e maior resto.
2. **Redistribuição do ISS.** Na 5ª faixa vale a tabela da nota (*): (alíquota efetiva - teto) x percentual. Fora
   dela, o excedente do ISS x o mesmo percentual, como no exemplo 8. O Anexo V não tem nota: vale a proporção exata
   dos federais da 5ª faixa. Tabela que não soma 100,00 (2029 e 2031 no IV, 2030 no III) tem a diferença centesimal
   levada ao maior percentual dela (LC 123, art. 18, §1º-B, II).
3. **Excedente do ISS quando o ISS não é pago no DAS** (retido, locação, exportação). O art. 21, III, define o
   percentual de cada tributo, já com a transferência; o art. 25 manda desconsiderar só o do ISS. O excedente
   transferido fica nos federais. A conferir com o PGDAS-D na junção.
4. **Sublimite do ano anterior.** A receita do ano anterior é comparada com o sublimite da UF no ano do PA (R140, art.
   12, §5º, e MAN 8.4.1). Por isso 2026 não depende do sublimite de 2025.
5. **Caixa com excesso.** A razão do art. 24, §§2º e 4º, sai da receita de competência, que é a dos limites (art. 19,
   parágrafo único), e se aplica à receita recebida.
6. **Fator R.** Compara a fração exata com 0,28. O PGDAS-D trunca em duas casas desde 04/2018: o anexo é o mesmo.
7. **Receita líquida.** Cancelamento, devolução e desconto incondicional já vêm deduzidos por quem envia (R140, arts.
   2º, II, 17 e 18).
8. **Sem gravação.** A rota calcula e não persiste: não há tabela, migration nem dado a isolar. `/v1/apuracoes`, que
   consolida NFS-e gravada, não muda; juntar as duas é da base da apuração (etapa A1).
9. **Ordem**: a qualificação se confere contra os tributos da atividade; o impedimento do sublimite vem depois.

## O que continua recusado, e o que falta

| Caso | Falta |
|---|---|
| ICMS ou ISS com sublimite de 2019 e 2020 | Anexo XII da R140 (anexo em PDF, fora do JSON) |
| Sublimite de 2021 a 2025 | Portarias CGSN anuais |
| 2027+: RBT12 na 6ª faixa com ICMS, ISS ou IBS ainda no DAS; RBT12 acima de R$ 4,8 milhões | Resolução CGSN 190/2026 (arts. 21, 22 e 24) |
| 2027+: Fator R nos dois primeiros meses de atividade | Resolução CGSN 190/2026 (art. 26, §§4º e 6º) |
| 2027+: cesta básica | Resolução CGSN 190/2026 (art. 36) |
| 2027+: atividade com IPI e ISS simultâneos | LC 227/2026 (altera o art. 18, §4º, VI, da LC 123) |
| IPI e ISS simultâneos com ISS acima de 5% | regra da redistribuição entre os tributos do Anexo II |
| Empresa excluída pelo limite | não há DAS: é recusa com a data da exclusão, não falta de fonte |

Folha ausente não é recusa do mês: a parcela sujeita ao Fator R fica `pendente`, com motivo, e os totais ficam nulos.

## Junção com o PGDAS-D (não feita neste lote)

A receita segregada foi desenhada para o conector do Integra Contador (branch `claude/integra-contador-fontes`)
preencher e conferir, sem importar nada dele:

- estabelecimento, atividade, mercado e qualificação por tributo seguem os grupos do manual (6.5 e 6.6); cada
  combinação corresponde a um `idAtividade` do serviço;
- o conector monta a `Apuracao` a partir da declaração e compara `total_por_tributo` com o declarado, tributo a
  tributo;
- **cuidado na junção**: a conferência de hoje soma por anexo e liga `substituicao_tributaria` se qualquer atividade
  do grupo tiver ST. Isso era inofensivo porque a prévia recusava; agora ela calcula e tiraria o ICMS de toda a
  receita do anexo. O conector precisa passar à apuração segregada antes de usar esse parâmetro.
