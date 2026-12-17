## Leitura dos sobreviventes

**Corrigidos com teste depois da primeira medição** (o mutante mostrou uma regra sem prova):

- serviço com IBS/CBS contado também no `vProd`; PIS-ST, COFINS-ST, desconto e desoneração no `vNF` e no `vItem`; soma do
  ISSQN vinda de fora do motor;
- alíquota do IBS de 2027 como soma da estadual com a municipal; alíquota de 100% como limite; motivo da recusa antes de 2026;
- peso de cada posição no dígito verificador de CNPJ e CPF (os exemplos didáticos têm zeros que escondiam peso errado);
- prazo de 5 s da trava de idempotência, com relógio próprio;
- instante exato em que a AC vence, cache da conferência até o fim da cadeia, permissão 0600 da chave em disco e bordas do
  envelope do cofre;
- apagar um CSRT tira só o `idCSRT` pedido (achado na amostra dos demais);
- só o certificado folha no `KeyInfo` (a SEFIN recusa a cadeia com E0714) e tolerância exata de 300 s do webhook.

**Equivalentes ou sem efeito, deixados como estão:**

- `frozen=True` e `slots=True` de `dataclass` (`True -> False`): mudam a forma do objeto, não o cálculo;
- comparação na fronteira já decidida pela linha anterior, como `ano < 2026` depois de `if ano == 2026: return`;
- `return False -> None` em função booleana usada só em `if`;
- recusa antecipada que a linha seguinte também recusa, com outra mensagem (tamanho da base do CNPJ, por exemplo);
- tamanho de `lru_cache` e corte de mensagem em 500 caracteres.

**`app.nfe.autorizacao` e `app.nfe.retorno` não estão na lista de críticos** porque nada em `app/` os chama: a emissão usa
`app.nfe.servico` e `app.nfe.recibo`. São código sem uso, e o segundo só reconhece o `cStat` 100 (não o 150). Ou saem, ou
são corrigidos antes de alguém os ligar.
