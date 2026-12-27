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
| R190 | Resolução CGSN 190/2026, que dá à R140 a redação de 2027 | `sources/oficiais/simples-completo-2026-12-17/resolucao-cgsn-190-2026-vigente.json` |
| R196 | Resolução CGSN 196/2026, que altera a R140 e a R190 | `.../resolucao-cgsn-196-2026-vigente.json` |
| R191, R195, R198 | Resoluções CGSN 191, 195 e 198/2026 | `.../resolucao-cgsn-19x-2026-vigente.json` |
| ANX | Anexos I a V da R196 (vigentes) e da R190 | `.../anexos/` |
| XII | Anexo XII da R140: sublimites de 2007 a 2020 | `.../anexos/resolucao-cgsn-140-XII.pdf` |
| LC 227 | Lei Complementar 227/2026 | `.../lcp227-2026.htm` |
| MAN | Manual do PGDAS-D de 13/11/2026, válido até o PA 12/2026 | `.../manual-pgdas-d-2018-2026-v20261113.pdf` |
| P&R | Perguntas e Respostas do Simples Nacional | `.../perguntas-e-respostas-simples-nacional.pdf` |
| NOT | Notícias do sublimite de 2025 (Portaria CGSN 49/2024) e de 2026 (Portaria CGSN 54/2025) | `.../noticia-sublimite-2025.html` e `.../noticia-sublimite-2026.html` |
| LC 123 | Texto compilado do Planalto | `sources/oficiais/lc123/lcp123.htm` |
| LC 214 | Texto compilado, com a LC 227/2026; arts. 517 a 519, 542 a 544 | `sources/oficiais/insumos-2026-12-03/lc-214-2025.htm` |

O número depois de `#` é o `idSegmento`. Segmento da R140 com `agendado: true` avisa que a redação muda em
01/01/2027, mas vem sem texto: o texto está na R190, lida com a R196, que revoga parte dela (entre outros, o inciso III
do art. 21) e traz a redação final desses pontos.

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

Sublimites por ano: R$ 1,8 milhão no Acre, Amapá e Roraima em 2018 e 2019, e no Acre e Amapá em 2020, com R$ 3,6
milhões nos demais (XII, e MAN, p. 79); 2025 e 2026, R$ 3,6 milhões em todas as UFs (NOT). De 2021 a 2024 não há fonte
no repositório.

## Regras de 2027 em diante

**Adiamento (2026-12-24).** As regras desta tabela passaram a valer da competência 03/2027 em diante, quando a CBS e o IBS
começam a incidir (`app/tributario/incidencia.py`; comunicado conjunto RFB/CGIBS de 23/12/2026). Em 01 e 02/2027 o DAS sai
pelas regras até 2026, com aviso. O regime de caixa é a exceção: continua encerrado em 12/2026. Motivos e pendências em
`docs/DECISOES.md`, "Adiamento da incidência da CBS, do IBS e do IS para 1º/03/2027".

| Regra | Fonte | Segmento |
|---|---|---|
| Anexos novos por vigência, com CBS e IBS | ANX da R196; LC 214, art. 519 | #2750392 a #2750400 |
| RBT12 e FS12: 12 meses antecedentes ao mês anterior ao PA (PA 01/2027 = 12/2025 a 11/2026) | R190: arts. 21, II, a, e 26, I e II; LC 123, art. 18, §§1º, 1º-A, 5º-K e 24 | #2723457, #2723509, #2723510 |
| Início de atividade: meses 1 e 2 na 1ª faixa; do 3º ao 13º, média dos meses da janela x 12; do 14º em diante, regra geral | R190: art. 22, §§2º e 4º | #2723464 a #2723470 |
| Fator R de 0,28 (Anexo III) nos dois primeiros meses, sem olhar a folha | R190: art. 26, §6º | #2723518 |
| RBT12 na 6ª faixa: ICMS, ISS e IBS pela 5ª | R190: art. 21, IV | #2723461 |
| RBT12 acima de R$ 4,8 milhões: última faixa, com a RBT12 real | R140: art. 22, §5º; R190: inciso I | #1892171, #2723472 |
| Fim do regime de caixa | R190: art. 16 e revogação dos arts. 19 e 20; LC 123, art. 18, §3º | #2723447, #2723714 |
| Revenda e indústria no Anexo I; no II só o produto com IPI mantido | R190: art. 25, §1º, I e II | #2723485, #2723487 |
| Bem material com IBS e CBS e sem ICMS: Anexo I sem o ICMS. Serviço ou bem imaterial sem ISS nem ICMS: Anexo III sem o ISS | LC 227, art. 169; R190: art. 25, §1º, I-A e X | #2723486, #2723493 |
| IPI e ISS simultâneos: regra mantida até 2032; o inciso VI do art. 18, §4º, acaba em 01/01/2033 | LC 227, art. 181, IV, d | |
| Sublimite único de R$ 3,6 milhões para ICMS, ISS e IBS, em todos os estabelecimentos; em 2033, só IBS | R190: arts. 9º e 12; LC 123, art. 13-A; LC 214, arts. 518 e 542, XXXVI, e | #2723432 a #2723446 |
| Excesso do sublimite e do limite: tributado junto, pela mesma alíquota efetiva | R190: art. 24 | #2723475 a #2723482 |
| Exportação: saem ICMS, ISS, IPI, IBS e CBS, conforme o caso | R190: art. 25, §3º | #2723495 |
| Serviço que só um tributo trata como exportação conta no limite de exportação; nos outros, vale a regra de cada um (`exportacao_exceto`) | R190: art. 25, §4º-B | #2723496 |
| ST, antecipação e monofásica também para IBS e CBS | R190: art. 25, §§6º a 8º | #2723498 a #2723505 |
| Imunidade também para IBS e CBS | R190: art. 25, §10-A | #2723507 |
| Cesta básica: isenção ou redução só do ICMS | R190: art. 36 | #2723524 a #2723526 |
| IBS e CBS pelo regime regular: fora do DAS e fora da receita bruta | R190: arts. 22-A, 40-C e 2º, §5º, VIII | #2723473, #2723546, #2723391 |
| Teto do ISS por ano (5%; 4,5%; 4%; 3,5%; 3%), com a diferença nos federais e no IBS | R196: art. 21, III; LC 123, nota (*) dos Anexos III e IV | #2750306 |
| Contratação pela administração pública: receita identificada à parte, sem mudar o valor | R196: art. 25-A | #2750308 |
| Arredondamento: meio centavo para cima; tributo maior que zero que arredonda a zero vale R$ 0,01 | R190: art. 45-A | #2723557 a #2723561 |

### Conferência do que já estava decidido para 2027

O lote nasceu sem a R190, só com a lei e a P&R. Com o texto em mãos:

- **confirmado**: janela, início de atividade, anexos, sublimite, excesso em trecho único, exportação, monofásica,
  regime regular, fim do caixa;
- **corrigido**: o excedente do ISS sem nota na tabela (Anexo V) agora vai também ao IBS;
- **passou de recusa a cálculo**: RBT12 na 6ª faixa e acima do teto, Fator R nos dois primeiros meses, cesta básica e
  IPI com ISS;
- **acrescentado**: as duas atividades só com IBS e CBS, a exportação parcial de serviço e o centavo mínimo.

A R191 (NFS-e nacional obrigatória) e a R195 (DASN-Simei como documento do MEI) não mudam a apuração.

### Anexos da resolução contra os da lei

`scripts/extrair_simples_cgsn196.py` lê os cinco PDF da R196 e grava `simples-anexos-cgsn-196.json`, que o motor passa a
usar de 2027 em diante no lugar da tabela da LC 214. `tests/test_simples_cgsn196.py` compara os dois por inteiro: 10
tabelas de alíquota (receita, alíquota nominal e parcela a deduzir) e 30 de partilha, por faixa, tributo e vigência.

| Célula | Resolução CGSN 196/2026 | LC 214/2025 |
|---|---|---|
| Anexo I, 6ª faixa, alíquota nominal, de 2029 em diante | **18,90%** (Anexo I, p. 1) | **19,00%** (Anexo XVIII) |

As outras células são iguais. Também conferem com o motor a tabela da nota (*) (redistribuição do ISS) e as fórmulas de
ICMS, ISS e IBS acima da 5ª faixa. Duas diferenças de texto não mudam conta: na nota de 2027-2028 a lei diz "tributos
federais" e a resolução "tributos federais e IBS" (as duas tabelas dão parte ao IBS); e a partilha de 2030 dos Anexos
III e IV da resolução não traz data de fim, que a tabela de 2031 encerra.

**Decisão (revista na junção, revisão de 2026-12-18):** a célula não é calculada. Resolução do CGSN não altera lei
complementar, e o motor não escolhe em silêncio um número que diverge da lei; também não troca para 19,00%, porque o
PGDAS-D segue a resolução. Prévia, apuração e conferência do PGDAS-D recusam o Anexo I, 6ª faixa, de 01/2029 em diante
com `SIMPLES_DIVERGENCIA_DE_FONTES` (motivo `SIMPLES_DIVERGENCIA_LEI_RESOLUCAO`), que nomeia as duas fontes e os dois
valores (`simples_regras.recusar_divergencia`, `tests/test_simples_divergencia_2029.py`). A indústria entra junto,
porque de 2027 em diante vai ao Anexo I. A 5ª faixa do Anexo I, a 6ª dos outros anexos e 2027 e 2028 seguem
calculadas.

**Pendência com dependência externa:** divergência LC 214/2025 Anexo XVIII × Res. CGSN 196/2026, Anexo I, 6ª faixa,
2029+; aguarda correção do CGSN ou da lei. A matriz tem a célula `regra do Simples: Anexo I, 6ª faixa, alíquota
nominal` como `IMPLEMENTATION_PENDING` com `FONTE_OFICIAL_INDISPONIVEL`. Parece erro de edição da resolução: nos
Anexos II a V a 6ª faixa sobe 0,1 ponto em 2029, na lei e na resolução, e só o comércio ficou parado; a R190 já trazia o
mesmo número. Quando as duas fontes ficarem iguais, basta versionar o PDF novo, rodar o extrator e tirar a recusa
(`test_a_divergencia_ainda_existe_nas_tabelas_carregadas` avisa).

### Anexo Único da R190

Traz os valores fixos mensais de ICMS, ISS, CBS e IBS do MEI (Anexo XIII da R140) de 2027 a 2033. Não muda nada desta
etapa: o MEI paga valor fixo e não passa pela apuração segregada. Fica versionado para quando o DAS do MEI entrar.

### MEI

A R198 eleva o limite anual do MEI de R$ 81.000,00 para R$ 110.000,00 (art. 100; R$ 9.166,67 por mês no início de
atividade), com efeitos em 01/01/2027 (art. 2º; transição no art. 144-G). Nenhum ponto do motor usa nem afirma esse
limite: o MEI paga valor fixo e não passa por esta apuração. Nenhuma regra nova foi criada.

## Decisões de interpretação

1. **Arredondamento.** O manual calcula com todas as casas e arredonda o valor de **cada tributo** ao centavo; o total
   é a soma (ex. 6: 9.935,02, e não 9.935,00). A apuração segregada faz assim, por parcela e por trecho (abaixo e
   acima do sublimite). A prévia de um anexo mantém o contrato dela: total arredondado e maior resto.
2. **Redistribuição do ISS.** Na 5ª faixa vale a tabela da nota (*): (alíquota efetiva - teto) x percentual. Fora
   dela, o excedente do ISS x o mesmo percentual, como no exemplo 8. O Anexo V não tem nota: vale a proporção exata
   dos federais da 5ª faixa e, de 2027 em diante, também do IBS (R196, art. 21, III). Tabela que não soma 100,00 (2029 e 2031 no IV, 2030 no III) tem a diferença centesimal
   levada ao maior percentual dela (LC 123, art. 18, §1º-B, II).
3. **Excedente do ISS quando o ISS não é pago no DAS** (retido, locação, exportação). O art. 21, III, define o
   percentual de cada tributo, já com a transferência; o art. 25 manda desconsiderar só o do ISS. O excedente
   transferido fica nos federais. **Pendente de confirmação com o PGDAS-D.** Pesquisa de 2026-12-19: nem a R140 (com a
   190 e a 196), nem o manual do PGDAS-D v20261113 (o exemplo 8, único com excedente,
   tem o ISS no DAS; o 11 trata de ICMS), nem o Perguntas e Respostas mostram esse caso calculado. Por isso o resultado traz `avisos` na apuração e na
   prévia, e a matriz tem a célula `ISS acima do teto com o ISS fora do DAS`, que não conta como concluída. Exemplo:
   Anexo III, RBT12 3.600.000, ISS retido, 100.000 no mês: 0,86585%, cerca de R$ 865,85, fica nos federais.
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
10. **Piso de 2% do ISS na redução** (R140, art. 31, parágrafo único, segmento #1892361; a 190 e a 196/2026 não o
    alteram): "os benefícios [...] não poderão resultar em percentual menor do que 2% (dois por cento), exceto para os
    serviços a que se referem os subitens 7.02, 7.05 e 16.01". O piso limita o benefício e nunca eleva o percentual:
    `max(reduzido, min(sem redução, 2%))`. De 2029 em diante as tabelas já dão ISS abaixo de 2% sem redução (o IBS
    entra na partilha); ali a redução não se aplica e fica o percentual da tabela. Antes, o piso era incondicional e
    pedir redução aumentava o imposto (P2 do Codex no PR #241: Anexo III, início em 01/2029, R$ 10.000 em 02/2029,
    total de 600,00 para 619,10). Prova: `tests/test_simples_piso_iss.py`, com a propriedade de que a redução nunca
    aumenta o valor devido em 2026 a 2032. De 2033 em diante não há ISS, e a redução dele é qualificação incompatível.
11. **Subitem da LC 116/2003**: "7.02" e "07.02" são o mesmo. A escrita é normalizada em `ParcelaReceita`, e vale na
    rota e no motor; item fora de 1 a 40, ou subitem sem dois dígitos ("16.1" seria 16.01 ou 16.10), é recusa.

## O que continua recusado, e o que falta

| Caso | Falta |
|---|---|
| Sublimite de 2021 a 2024 | Portarias CGSN anuais |
| IPI e ISS simultâneos com ISS acima de 5%, no DAS ou fora dele | regra de como o excedente do ISS do Anexo III se reparte entre os tributos do Anexo II; nem a LC 123, nem a R140 com a R190 e a R196 dizem |
| Empresa excluída pelo limite | não há DAS: é recusa com a data da exclusão, não falta de fonte |

O centavo mínimo do art. 45-A, §2º, olha o tributo no mês inteiro: se a soma dele deu zero e havia montante, o centavo
entra na parcela que mais deve. A prévia não o aplica, porque não é o valor do DAS.

Folha ausente não é recusa do mês: a parcela sujeita ao Fator R fica `pendente`, com motivo, e os totais ficam nulos.

## Junção com o PGDAS-D e com a prévia do main (feita na junção com `claude/texto-limpo`)

A receita segregada foi desenhada para o conector do Integra Contador preencher e conferir, sem importar nada dele.
Na junção:

- **conferência** (`app/integra_contador/conferencia_simples.py`): `ESTRATEGIA` passou de `anexo_inteiro` a
  `segregada_por_atividade`. Cada receita da atividade é uma parcela da apuração (ver "Conferência por receita e
  qualificação"): a tabela `atividades_pgdasd` só traduz o
  catálogo oficial (43 atividades) para a atividade do motor, com a fonte, e `simples_apuracao.apurar_avulsa` faz a
  conta, a mesma de `apurar`. Saem daí o Anexo III sem o ISS (locação de bens móveis e escritório contábil), o III sem
  o ISS e com o ICMS do I (transporte e comunicação) e o II sem o ICMS e com o ISS do III (IPI e ISS), como o manual
  descreve (p. 64 a 67). A retenção do ISS e o ICMS do substituído saem pela própria atividade (art. 25, §8º, I, e
  §9º, II). Não confere, com motivo: exportação (RBT12 própria), receita das atividades 2 e 5
  sem a qualificação, 6ª faixa, ISS acima do teto com o ISS fora do DAS, anexo que não é o da atividade e,
  de 2027 em diante, CBS e IBS, que não têm código no PGDAS-D. `tests/test_integra_contador_atividades.py` tem um
  caso à mão por atividade e a igualdade com `apurar`;
- **prévia**: o main trouxe `sublimite_excedido` (6ª faixa sem a receita acumulada) e a leitura da nota (*) do HTML da
  LC 123 (`tabelas_do_teto_do_iss`). Os dois ficam: `sublimite_excedido=false` passa pela mesma regra da apuração
  (`percentuais_efetivos`, art. 21, III, b, e IV), `true` é recusa que aponta `receita_acumulada_ano`, e informar os
  dois é `SIMPLES_SUBLIMITE_INVALIDO`. A 6ª faixa sem nenhum dos dois é `SIMPLES_SUBLIMITE_NAO_INFORMADO` em qualquer
  ano. A tabela lida do HTML é conferida com `simples_regras.REDISTRIBUICAO_ISS` (2018), número a número;
- **excedente do ISS fora da 5ª faixa**: o main repartia na proporção dos federais da própria faixa (6ª, no caso). O
  exemplo 8 do manual (6ª faixa do Anexo III, `test_simples_exemplos_oficiais.py`) só fecha com os percentuais da nota
  (*), que são a proporção da 5ª faixa, de onde veio o ISS: ficou a regra deste lote, e os dois testes do main (Anexos
  III e V na 6ª faixa) passaram aos valores dela, com a conta no docstring;
- **alíquota efetiva × alíquota aplicada (mudança de significado em relação ao main, a declarar no PR):** no main,
  depois do lote do teto do ISS e da 6ª faixa, `aliquota_efetiva`/`aliquota_efetiva_exata` da prévia eram a soma dos
  percentuais efetivos dos tributos (13,6093625% no Anexo I, 6ª faixa, RBT12 4.000.000). Aqui voltam a ser a alíquota
  efetiva do art. 18, §1º-A (9,55% no mesmo caso), que é o nome da lei. A taxa que multiplica a receita passa a ter
  campo próprio, aditivo: `aliquota_aplicada` (4 casas) e `aliquota_aplicada_exata` na prévia, e os mesmos campos (6
  casas) em cada parcela da apuração. Na prévia o valor vem da fração exata; o campo `_exata` tem 28 algarismos e serve
  para conferência (RBT12 207.000, receita 115,00: o motor dá 5,10; com o campo, 5,09). O passo 4 da memória
  mostra a taxa, a fração e a conta. Na apuração, `valor` soma cada tributo arredondado
  ao centavo (decisão 1) e fica a no máximo meio centavo por tributo e trecho de `receita x aplicada / 100`; no
  exemplo 6 do manual a diferença aparece (9.935,02 contra 9.935,00). Quem lia `aliquota_efetiva` como a taxa da conta
  no main deve ler `aliquota_aplicada`; pela tabela as duas são iguais.

## Conferência por receita e qualificação (2026-12-23)

**Contexto.** A conferência recusava as atividades 2 e 5 (mercadoria "com substituição tributária/tributação
monofásica/antecipação") e montava uma parcela só com o total da atividade. Nas atividades com retenção do ISS ou
substituição do ICMS, uma receita sem `qualificacoesTributarias` passava junto de outra que a declarava, e o tributo de
toda a atividade saía do DAS (achado de revisão).

**Decisão.** Cada item de `receitasAtividade` ("parcela de receita da atividade", página da entrega) é uma parcela da
apuração, com a sua qualificação.

| Atividade | Qualificação (`id`) | Tributos | Fonte |
|---|---|---|---|
| 2 e 5 | substituição tributária (8) | ICMS, PIS, Cofins | MAN 6.6.1 e 6.6.3; R140, art. 25, §6º e §8º, I |
| 2 e 5 | monofásica (9) | PIS, Cofins | MAN 6.6.1 e 6.6.4; R140, art. 25, §6º |
| 2 e 5 | antecipação com encerramento (10) | ICMS | MAN 6.6.1 e 6.6.2; R140, art. 25, §8º, I |
| 2 e 5, junto de uma das três | imunidade (1) | ICMS; IPI só na 5 | MAN 6.6.1 e 6.6.6; R140, art. 30 |
| 2 e 5, junto de uma das três | lançamento de ofício (3) | os da atividade | MAN 6.6.1 e 6.6.7 |
| 12, 15, 18, 21, 24, 27 e 42 | retenção (11) | ISS | descrição da atividade; R140, art. 25, §9º, II |
| 35 e 37 | substituição tributária (8) | ICMS | descrição da atividade; R140, art. 25, §8º, I |

- **2 e 5**: cada receita traz ao menos uma de 8, 9 ou 10 (MAN, p. 26, e `MSG_E0044`); sem nenhuma, a recusa continua
  `SIMPLES_ST_NAO_SUPORTADA`. PIS e Cofins são escolhas separadas no manual, e uma sem a outra é aceita. Combinação fora
  da tabela é `QUALIFICACAO_TRIBUTARIA`.
- **Dois registros para o mesmo tributo na receita**, em qualquer atividade: recusa. A `MSG_ISN_065` proíbe
  qualificações diferentes; a repetição idêntica não tem fonte.
- **Lançamento de ofício (3)**: o manual só o admite com auto de infração e alerta para multa no uso indevido (6.6.7). O
  motor não tem como conferir o auto, e a comparação da Receita parte da mesma qualificação: a descrição do campo avisa.
- **Atividade com retenção ou substituição**: a própria descrição diz a qualificação, e o manual não pede outra escolha;
  por isso vale quando nenhuma receita a repete. Se uma repete e outra não, a declaração se contradiz: recusa.
- **`RECEITAS_NAO_FECHAM`**: a soma das receitas tem de ser o `valorAtividade`, porque a conta sai delas.
- **Arredondamento**: por tributo em cada receita (decisão 1). **Por atividade está provado**: no exemplo de entrada da
  página `entregar_declaracao_mensal_entrada`, atividade 1 (4.000,00) e 10 (6.000,00), a Cofins é 66,53 (20,38 + 46,15; somando
  antes, 66,54) e o PIS, 14,43 (4,42 + 10,01; somando antes, 14,42). **Por receita da mesma atividade é inferência**:
  duas de 100,00 na atividade 1 dão IRPJ 0,58, e não 0,59. Se o PGDAS-D somar antes, a comparação dele recusa
  (`MSG_ISN_035`) e nada é transmitido.
- **Sublimite**: acima dele o ICMS e o ISS mudam de conta no mês (R140, art. 24) ou saem do DAS (art. 12). A receita do
  ano nunca passa de RBT12 + receita do PA; por isso a conferência recusa (`SUBLIMITE_EXCEDIDO`) quando essa soma passa
  do menor sublimite do ano. A UF não vem na declaração: vale R$ 1,8 milhão nos anos em que alguma UF o adotou (2018 a
  2020) ou sem portaria no repositório (2021 a 2024), e R$ 3,6 milhões em 2025 e 2026. A receita do ano anterior e o
  sublimite proporcional do ano de início não saem dessa soma: `previa.sublimite_excedido` é declarado por quem envia,
  e sem ele a recusa é `SUBLIMITE_NAO_INFORMADO`. Calcular o excesso exigiria o histórico, que é a apuração segregada.
- **IPI e ISS com o ISS fora do DAS (42 e exportação)**: com o ISS do Anexo III acima do teto, a apuração e a
  conferência recusam (`SIMPLES_ISS_EXCEDENTE_IPI_E_ISS`), como já faziam com o ISS no DAS. O art. 25, §1º, VII, soma o
  ISS do Anexo III ao Anexo II, e nenhuma fonte diz para onde vai o excedente dele. Antes o valor saía sem aviso.
- **Números de 17 posições**: `numeroDeclaracao` e `numeroDas` (String 17) têm a mesma conferência na resposta e no
  índice. Sem declaração ou sem DAS, o exemplo oficial do índice traz `null`, nunca `{}`: objeto presente sem
  número válido (vazio, nulo, ausente) invalida o índice inteiro, que não serve de prova nem de linha de base. Pular o
  item faria o período parecer sem declaração, e a original sairia por cima dela. O mesmo vale para a operação sem o
  objeto do seu tipo: no exemplo, `Original` e `Retificadora` sempre trazem `indiceDeclaracao`, e `Geração de DAS`,
  `indiceDas`. Tipo que o exemplo não mostra (DAS Avulso, Medida Judicial, Cobrança ou desconhecido) não é recusado por isso.
- **Resposta 200 sem prova de conclusão**: a operação indeterminada guarda a forma dos `dados` (dígito vira 9, letra vira
  A) e o sha256 do corpo. O conteúdo não fica, porque traz PDF com dado pessoal. A rota não o mostra como prova.
- **Pedido repetido**: a entrega já registrada responde pela chave antes da conferência, e o campo novo ausente não
  entra no hash: a chave gravada antes dele continua valendo.

**Pendências com dependência externa.** (1) Confirmar no PGDAS-D o arredondamento de duas receitas da mesma atividade com a mesma
qualificação: o manual não mostra o caso. (2) A lista de qualificações que a `MSG_ISN_032` aceita por atividade e tributo não
está publicada: a tabela acima é a do manual. (3) Isenção, redução e exigibilidade suspensa vêm em listas próprias, com
`valor` de parte da receita, e a página não diz se o valor suspenso entra em `valoresDevidos`: a conferência continua
recusando. (4) Excedente do ISS com o ISS fora do DAS (decisão 3, M648): só o próprio PGDAS-D confirma. (5) `idDeclaracao`
da entrega (M066): a página o descreve como "String", sem tamanho; o exemplo tem os mesmos 17 dígitos de
`numeroDeclaracao`, String (17) nas consultas. O motor só conclui a operação com 17 dígitos; fora disso ela fica
indeterminada e o índice do período decide. Falta a página afirmar que os dois são o mesmo número. (6) Se a API exige o `id` 11 quando nenhuma receita da
atividade com retenção o declara: o domínio o lista e nenhuma página o torna obrigatório. A descrição do campo recomenda
enviá-lo. (7) Se a Receita lista com 0,00 o tributo retirado por qualificação: a conferência omite o zerado, e a regra f
pede lista "exatamente igual". O exemplo da `MSG_ISN_035` calcula seis tributos e não lista IPI nem ISS, que a revenda não
tem; de tributo retirado não há exemplo. Se listar, a comparação recusa.
