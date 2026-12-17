# Teste de mutação

> **Gerado por `python -m scripts.gerar_mutacao` a partir de `docs/mutacao/*.json`. Não edite à mão.**

Roteiro: `scripts/mutacao.py`, sem dependência nova (árvore sintática da biblioteca padrão). Cada mutante troca um
ponto do módulo (comparação, `and`/`or`, `not`, `+`/`-`, `*`/`/`, `True`/`False`, inteiro `n+1`, `return None`,
corpo de `if` vazio) e roda os testes do módulo: se nenhum falha, o mutante sobrevive. O arquivo nunca é reescrito.

Metas (V7 E15): **80%** em cada módulo crítico e **60%** nos demais.

**Critério de crítico:** o módulo decide, sozinho, uma destas coisas, e um erro nele sai num documento fiscal, perde a
prova dele ou abre segredo: (1) quanto se paga; (2) qual documento é: chave de acesso e número; (3) se sai uma vez só:
idempotência; (4) quem assinou; (5) se vale: prova de autorização e situação; (6) quem pode: isolamento e travas de
produção; (7) o que está guardado: cofre, cifra e trilha de auditoria. A lista é `CRITICOS`, no roteiro.

```bash
python -m scripts.mutacao --grupo criticos --limite 60 --paralelo 3 --json docs/mutacao/criticos.json
python -m scripts.mutacao --amostra 150 --paralelo 3 --json docs/mutacao/demais.json
python -m scripts.gerar_mutacao
```

## Críticos

34 alvos, 1090 de 1234 mutantes mortos (88,3% no conjunto). Módulo com mais pontos que o limite foi medido por amostra espalhada pelo arquivo inteiro; `modulo:função` mede só aquela função.

| Módulo | Mortos / medidos | Taxa | Código medido | Sobreviventes (linha e troca) |
|---|---|---|---|---|
| `app.nfe.totais` | 57 / 60 (de 85 pontos) | 95,0% | o atual | 73 (`True -> False`), 73 (`True -> False`), 161 (`IsNot -> Is`) |
| `app.tributario.calculo` | 29 / 31 | 93,5% | o atual | 56 (`True -> False`), 56 (`True -> False`) |
| `app.tributario.codigos` | 14 / 16 | 87,5% | o atual | 29 (`1 -> 2`), 55 (`4 -> 5`) |
| `app.tributario.reforma` | 24 / 29 | 82,8% | o atual | 100 (`Lt -> LtE`), 124 (`Lt -> LtE`), 60 (`True -> False`), 100 (`2026 -> 2027`), 124 (`2026 -> 2027`) |
| `app.tributario.regimes` | 52 / 60 (de 547 pontos) | 86,7% | o atual | 704 (`And -> Or`), 1139 (`Lt -> LtE`), 1223 (`Or -> And`), 1580 (`Lt -> LtE`), 320 (`True -> False`), 356 (`True -> False`), 385 (`True -> False`), 587 (`True -> False`) |
| `app.tributario.simples` | 55 / 60 (de 67 pontos) | 91,7% | o atual | 84 (`True -> False`), 84 (`True -> False`), 94 (`True -> False`), 94 (`True -> False`), 123 (`1 -> 2`) |
| `app.tributario.simples_previa` | 50 / 60 (de 139 pontos) | 83,3% | o atual | 564 (`And -> Or`), 126 (`True -> False`), 135 (`True -> False`), 143 (`True -> False`), 158 (`True -> False`), 167 (`True -> False`), 266 (`1 -> 2`), 308 (`1 -> 2`), 449 (`0 -> 1`), 393 (`1 -> 2`) |
| `notasbr.chave` | 57 / 60 (de 97 pontos) | 95,0% | o atual | 119 (`return x -> return None`), 123 (`return x -> return None`), 160 (`True -> False`) |
| `notasbr.cadastros` | 52 / 60 (de 166 pontos) | 86,7% | o atual | 40 (`corpo do if -> pass`), 80 (`corpo do if -> pass`), 105 (`corpo do if -> pass`), 25 (`5 -> 6`), 104 (`return x -> return None`), 118 (`return x -> return None`), 153 (`return x -> return None`), 160 (`4 -> 5`) |
| `app.nfe.numeracao` | 24 / 26 | 92,3% | o atual | 61 (`corpo do if -> pass`), 48 (`0 -> 1`) |
| `app.nfse.servico:_reservar_numero_dps_no_banco` | 6 / 6 | 100,0% | o atual | nenhum |
| `app.nfse.credenciais:reservar_numero_rps` | 8 / 8 | 100,0% | o atual | nenhum |
| `app.core.idempotencia` | 15 / 15 | 100,0% | o atual | nenhum |
| `app.nfe.assinatura` | 9 / 11 | 81,8% | o atual | 108 (`return x -> return None`), 106 (`return x -> return None`) |
| `app.nfse.signer` | 40 / 50 | 80,0% | o atual | 77 (`corpo do if -> pass`), 143 (`return x -> return None`), 160 (`corpo do if -> pass`), 234 (`corpo do if -> pass`), 172 (`return x -> return None`), 229 (`Lt -> LtE`), 229 (`2 -> 3`), 103 (`False -> True`), 168 (`True -> False`), 101 (`1 -> 2`) |
| `app.nfse.abrasf204.assinatura` | 3 / 3 | 100,0% | o atual | nenhum |
| `app.webhooks.assinatura` | 19 / 23 | 82,6% | o atual | 29 (`300 -> 301`), 67 (`corpo do if -> pass`), 97 (`Gt -> GtE`), 69 (`1 -> 2`) |
| `app.webhooks.standard` | 47 / 54 | 87,0% | o atual | 68 (`corpo do if -> pass`), 145 (`Gt -> GtE`), 87 (`0 -> 1`), 194 (`GtE -> Gt`), 170 (`True -> False`), 170 (`True -> False`), 71 (`True -> False`) |
| `app.contrato_v2.prova` | 45 / 50 | 90,0% | o atual | 37 (`return x -> return None`), 28 (`False -> True`), 28 (`True -> False`), 28 (`False -> True`), 28 (`False -> True`) |
| `app.nfe.recibo` | 28 / 33 | 84,8% | o atual | 34 (`True -> False`), 34 (`True -> False`), 49 (`True -> False`), 49 (`True -> False`), 82 (`True -> False`) |
| `app.nfe.servico` | 49 / 60 (de 75 pontos) | 81,7% | o atual | 269 (`corpo do if -> pass`), 269 (`And -> Or`), 55 (`True -> False`), 101 (`True -> False`), 101 (`True -> False`), 176 (`65 -> 66`), 213 (`True -> False`), 98 (`True -> False`), 267 (`10 -> 11`), 270 (`15 -> 16`), 231 (`500 -> 501`) |
| `app.nfe.reconciliacao` | 52 / 60 (de 97 pontos) | 86,7% | o atual | 179 (`corpo do if -> pass`), 78 (`Gt -> GtE`), 63 (`True -> False`), 294 (`Or -> And`), 83 (`True -> False`), 381 (`Or -> And`), 294 (`500 -> 501`), 292 (`10 -> 11`) |
| `app.api.deps` | 40 / 42 | 95,2% | o atual | 41 (`503 -> 504`), 82 (`Or -> And`) |
| `app.core.transmissao` | 15 / 16 | 93,8% | o atual | 53 (`return x -> return None`) |
| `app.core.ambiente` | 4 / 4 | 100,0% | o atual | nenhum |
| `app.core.crypto` | 20 / 24 | 83,3% | o atual | 23 (`12 -> 13`), 31 (`True -> False`), 31 (`True -> False`), 57 (`LtE -> Lt`) |
| `app.core.vault` | 4 / 4 | 100,0% | o atual | nenhum |
| `app.certificates.cofre` | 51 / 60 (de 94 pontos) | 85,0% | o atual | 143 (`corpo do if -> pass`), 296 (`corpo do if -> pass`), 326 (`corpo do if -> pass`), 92 (`NotEq -> Eq`), 104 (`True -> False`), 120 (`False -> True`), 122 (`False -> True`), 176 (`Or -> And`), 177 (`Or -> And`) |
| `app.certificates.conferencia` | 17 / 19 | 89,5% | o atual | 27 (`1024 -> 1025`), 35 (`True -> False`) |
| `app.certificates.icp_brasil` | 51 / 60 (de 83 pontos) | 85,0% | o atual | 42 (`6 -> 7`), 137 (`corpo do if -> pass`), 139 (`corpo do if -> pass`), 88 (`And -> Or`), 130 (`0 -> 1`), 74 (`return x -> return None`), 83 (`return x -> return None`), 113 (`4 -> 5`), 74 (`False -> True`) |
| `app.certificates.revogacao` | 52 / 60 (de 79 pontos) | 86,7% | o atual | 43 (`512 -> 513`), 56 (`True -> False`), 65 (`True -> False`), 119 (`return x -> return None`), 150 (`GtE -> Gt`), 167 (`return x -> return None`), 197 (`Lt -> LtE`), 90 (`Gt -> GtE`) |
| `app.certificates.titular` | 36 / 39 | 92,3% | o atual | 43 (`True -> False`), 52 (`Lt -> LtE`), 52 (`2 -> 3`) |
| `app.core.auditoria` | 11 / 11 | 100,0% | o atual | nenhum |
| `app.core.auditoria_cadeia` | 54 / 60 (de 134 pontos) | 90,0% | o atual | 192 (`0 -> 1`), 196 (`0 -> 1`), 44 (`0 -> 1`), 149 (`16 -> 17`), 168 (`True -> False`), 71 (`True -> False`) |

## Demais módulos

345 módulos, 20279 mutantes possíveis: medir todos levaria dias. Foram sorteados 150, com semente fixa, em 109 módulos; cada um rodou contra os testes que mais citam o módulo (até cinco arquivos). Um teste que pegaria o mutante sem citar o módulo não conta, então a taxa é um piso.

**104 de 150 mortos: 69,3%**, intervalo de 95% de 61,5% a 76,2% (meta 60%). É a taxa do conjunto, não de cada módulo.

<details><summary>Sobreviventes da amostra</summary>

| Módulo | Linha | Troca |
|---|---|---|
| `app.api.v1.emissoes` | 656 | `15 -> 16` |
| `app.api.v1.nfce_substituicao` | 185 | `return x -> return None` |
| `app.api.v1.nfce_substituicao` | 221 | `10 -> 11` |
| `app.api.v1.nfe_documentos` | 115 | `1 -> 2` |
| `app.api.v1.nfe_emissao` | 254 | `0 -> 1` |
| `app.api.v1.responsavel_tecnico` | 281 | `Eq -> NotEq` |
| `app.api.v2.documentos` | 916 | `corpo do if -> pass` |
| `app.batches.csv` | 101 | `In -> NotIn` |
| `app.consumidores.schemas` | 193 | `corpo do if -> pass` |
| `app.contingencia.nfce_epec` | 226 | `Or -> And` |
| `app.contingencia.regularizacao_nfce` | 270 | `Add -> Sub` |
| `app.core.errors` | 81 | `False -> True` |
| `app.core.middleware_ratelimit` | 72 | `503 -> 504` |
| `app.cte.comum` | 400 | `True -> False` |
| `app.cte.evento_prestacao` | 125 | `corpo do if -> pass` |
| `app.cte.eventos_prestacao` | 118 | `False -> True` |
| `app.cte.pedido_comum` | 51 | `60 -> 61` |
| `app.cte.schemas` | 521 | `30 -> 31` |
| `app.cteos.schemas` | 115 | `3 -> 4` |
| `app.ctesimp.gerador` | 537 | `And -> Or` |
| `app.danfe.cte` | 271 | `return x -> return None` |
| `app.danfe.cte` | 608 | `corpo do if -> pass` |
| `app.danfe.cteos` | 136 | `Eq -> NotEq` |
| `app.danfe.etiquetas` | 135 | `corpo do if -> pass` |
| `app.danfe.etiquetas` | 344 | `Mult -> Div` |
| `app.danfe.nfce` | 408 | `2 -> 3` |
| `app.danfe.nfe` | 245 | `5 -> 6` |
| `app.danfse.render` | 325 | `False -> True` |
| `app.danfse.render` | 319 | `2 -> 3` |
| `app.exportacao.processamento` | 924 | `return x -> return None` |
| `app.mdfe.evento` | 101 | `True -> False` |
| `app.nfe.inutilizacao_servico` | 97 | `False -> True` |
| `app.nfse.constants` | 214 | `return x -> return None` |
| `app.nfse.dps` | 817 | `corpo do if -> pass` |
| `app.nfse.dps` | 769 | `And -> Or` |
| `app.nfse.drivers_abrasf` | 217 | `return x -> return None` |
| `app.nfse.emissao_municipal` | 879 | `corpo do if -> pass` |
| `app.nfse.eventos` | 206 | `20000 -> 20001` |
| `app.nfse.servico` | 824 | `Is -> IsNot` |
| `app.nfse.servico` | 1038 | `corpo do if -> pass` |
| `app.nfse.substituicao` | 347 | `Gt -> GtE` |
| `app.recebidos.conteudo` | 25 | `False -> True` |
| `app.recebidos.distribuicao` | 228 | `Sub -> Add` |
| `app.tax.integracao_emissao` | 19 | `corpo do if -> pass` |
| `app.worker.main` | 231 | `True -> False` |
| `notasbr.api` | 83 | `Gt -> GtE` |

</details>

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
