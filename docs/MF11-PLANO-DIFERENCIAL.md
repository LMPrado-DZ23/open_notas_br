# M-F11 — plano de testes diferenciais tributários

## Autoridade e limites

O motor do projeto e a tabela normativa oficial são o objeto e a autoridade da decisão. `tributos-br` (MIT) e
MotorTributarioNet (LGPL, processo separado) são oráculos auxiliares: divergência abre investigação e nunca
autoriza copiar cálculo ou regra. Para IBS/CBS, usar prioritariamente a Calculadora RTC oficial e a legislação
vigente. Não incluir FiscalNet (licença contraditória) nem `fiscal_lib` (imaturidade registrada pelo dono).

## Lotes sintéticos

| Lote | Entradas mínimas | Comparação | Saída/critério |
|---|---|---|---|
| ICMS próprio | CSTs aplicáveis, base, alíquota interna/interestadual, redução e desoneração | Motor × tributos-br × MotorTributarioNet | valores por item e total; casos sem regra fundamentada ficam explicitamente pendentes |
| ICMS-ST | cinco cenários tributários documentados no plano V6, com MVA, redução, pauta/preço e retenção quando aplicáveis | Motor × ambos oráculos | decomposição da base/ST e arredondamento por cenário |
| DIFAL | base única, base dupla e base reduzida; origem/destino e consumidor final | Motor × ambos oráculos | ICMS origem/destino/FECOP isolados; vigência LC 190/2022 documentada |
| FECOP | UFs com fundos e MVA; combinação com ICMS-ST | Motor × tributos-br × MotorTributarioNet | fundo separado da parcela estadual; regras variam por UF e não podem ser generalizadas |
| IPI | CST, enquadramento e base sintéticos | Motor × ambos oráculos | alíquota/base/arredondamento, sem inventar exceção de produto |
| PIS/COFINS | CSTs cumulativos/não cumulativos e bases sintéticas | Motor × ambos oráculos | valores por tributo e regras de arredondamento explícitas |
| CBS/IBS | cenários de transição e campos RTC publicados | Motor × Calculadora RTC oficial; demais apenas diagnóstico | resultado divergente nunca é aceito sem resolução pela norma oficial |

## Regressões e infraestrutura

- Criar casos de fronteira reproduzíveis para rejeições 629/630 por arredondamento, FECOP por UF e DIFAL sob LC
  190/2022; cada resultado deve citar fonte oficial e vigência antes de virar expectativa fixa.
- Fixar versão e integridade de cada oráculo. Manter dependências e processos dos oráculos fora do núcleo de
  produção. Nunca copiar código, tabela derivada ou lógica do projeto LGPL/MIT para `app/`.
- Registrar por caso: identificador sintético, hipótese, fonte normativa, versão/hash do oráculo, resultado de cada
  motor, diferença numérica, regra oficial que resolveu e teste de regressão.
- Fase inicial é apenas unitária/sintética. Integração com autorizador ou uso de certificado fica fora deste plano.

## Bloqueio verificado

Inventário em `app/tributario/` mostra calculadora percentual simples e módulos de Simples/Reforma, mas não comprova
implementação dos cenários completos de ST, DIFAL por UF, FECOP e demais regimes. O próximo passo é mapear as células
M-F11 da matriz V6 para funções e lacunas reais antes de adicionar expectativa diferencial; não simular cobertura.
