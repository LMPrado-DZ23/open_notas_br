# ADR-008 — Auditoria independente DSH D1–D9

**Estado:** parcialmente aceita; correções comprovadas integradas localmente, sem transmissão oficial

**Data:** 2026-12-05

## Contexto

Uma revisão independente apontou nove riscos em tempo fiscal, validação de chave, reconciliação, simulação,
atribuição de ator, asserts, contrato HTTP, constantes duplicadas e testes de fronteira. O DZ23 foi usado
para pareceres isolados. Os agentes não têm autorização para editar o worktree nem para transmitir documentos.

## Decisão

Aplicar primeiro somente os itens comprovados por inspeção e teste local:

- D1: centralizar formatação em `app/core/fiscal.py:dh_emi` para impedir hora UTC rotulada como Brasília;
- D2: separar a leitura da chave da validação do modelo para preservar a mensagem de modelo inválido;
- D4: bloquear simulações fiscais fora do ambiente de teste ou de uma flag explícita desabilitada por padrão;
  além disso, o gate de arranque recusa a flag ligada em `production`;
- D6: trocar `assert` de caminho produtivo por erros explícitos;
- D8: compartilhar os conjuntos de códigos de evento.

D3, D5 e D7 permanecem fatias de projeto porque exigem contrato de assinatura/XSD, identidade de ator e
mudança compatível de resposta HTTP. D9 foi fechado com testes de fronteira antes de qualquer homologação.

## Evidência

- `pytest tests/test_nfe_tempo.py tests/test_nfe_epec.py tests/test_nfe_eventos_rtc.py tests/test_nfe_manifestacao.py tests/test_nfce_consulta_recibo.py tests/test_nfce_cancelamento.py tests/test_nfce_regularizacao.py -q --no-cov` -> 139 passed.
- `python -m scripts.check_ci` -> lint, format, mypy, segredos, Bandit, dependências, OpenAPI, Postman, XSD, DPS, catálogo fiscal, estado, matriz, rastreabilidade e cobertura passaram.
- A suíte completa local atual passou com 4103 testes; os testes de fronteira D9 passaram com 59 casos.
- Uma execução completa anterior, antes do fechamento dos testes adicionais de D9, registrou 4100 testes e 100% de cobertura.

Nenhum certificado real, chamada SEFAZ ou transmissão fiscal foi usado.

## Pareceres DZ23

- Gemini 3.8 Flash confirmou D1 e apontou a duplicação de códigos tratada em D8.
- Gemini 3.8 Flash também identificou as fronteiras mutacionais de QR Code/EPEC para D9; o retorno foi
  parcial por limite de resposta e será convertido em testes somente após conferir o código local.
- Claude Opus 5.5 registrou limites de contexto e não foi usado como prova primária dos itens ausentes.
- OpenAI GPT-5.6 Luna apontou candidatos adicionais, mas sem substituir a rastreabilidade do DSH original.
- DeepSeek Flash foi tentado no revisor do lote, mas retornou `response_invalid: No assistant content`.
- DeepSeek Chat foi corrigido como fallback e entregou uma revisão útil de `app/nfe/reconciliacao.py`,
  confirmando três candidatos: filtro por modelo em `aplicar_recibo`, validação de `protNFe/chNFe` e
  monotonicidade do estado. São achados novos para a próxima fatia, ainda sem patch.
- Qwen foi inicialmente recusado pelo identificador `qwen_token_plan:qwen3.8-max`; o identificador aceito
  `qwen_token_plan:qwen4-max` entregou revisão útil e confirmou a lacuna de ator/origem em `NfceCancelamento`.
- Z.ai foi chamado, mas retornou somente `#`; saída descartada por não conter análise.
- Kimi foi tentado no QA, mas sofreu timeout/rate-limit e foi substituído.

Todos os pareceres foram estáticos; nenhum agente editou ou executou o projeto.

## Adendo D10–D12

A auditoria independente em `C:\Users\lmpra\DZ23-Memoria\60-auditorias\2026-12-05-0718-dsh-open-notas-auditoria.md`
reportou uma segunda família de riscos, reproduzida com patches fornecidos:

- D10: retry de NF-e após timeout não cria nova fatura nem retransmite; retorna 504 com instrução de consulta;
- D11: replay de CT-e/MDF-e consulta o `FiscalDocument` antes do autorizador e devolve a prova existente;
- D12: `SEM_CONF` preserva número, série e XML assinado para reconciliação posterior.

Os patches foram verificados com `git apply --check`, aplicados nesta branch e cobertos por 16 testes focados.
Continuam proibidos certificado real e transmissão fiscal real.

EVIDENCE adicional: `pytest tests/test_nfce_qrcode.py tests/test_nfe_epec.py -q --no-cov --basetemp=C:\\Users\\lmpra\\AppData\\Local\\Temp\\open-notas-d9-final` -> 59 passed.
EVIDENCE adicional: `pytest -q --basetemp=C:\\Users\\lmpra\\AppData\\Local\\Temp\\open-notas-full-final-20261205` -> 4103 passed, 6 warnings, exit 0.
