# ADR 0018 — Teste de propriedade e fuzz com `hypothesis`

- **Status**: aceita e implementada
- **Data**: 2026-12-15
- **Contexto**: o gate final da V7 (§13) e o A-c1 pedem teste de propriedade e fuzz. A auditoria de aceites de
  2026-12-15 achou zero uso em `tests/`. Dependência nova só entra com ADR (regra 11, ADR 0002).

## Problema

Os testes do motor são por exemplo: cada um prova o caso que o autor imaginou. Os defeitos caros deste projeto
apareceram fora desses casos (chave com dígito de outro alfabeto, codificação de XML que o parser não lê, cursor
forjado com data fora da faixa do banco). Escrever gerador de entrada à mão em cada teste é código de teste novo
sem redução de caso mínimo, e não deixa a semente reproduzível.

## Opções

1. **`hypothesis`** (MPL-2.0, mantida desde 2013, só Python puro, uma dependência:
   `sortedcontainers`). Gera, reduz ao exemplo mínimo e roda com semente fixa.
2. Gerador próprio com `random`: sem redução, sem perfis, código de teste a manter.
3. Fuzzer de cobertura (`atheris`): exige extensão nativa e não roda no Windows da equipe.

## Decisão

`hypothesis>=6.100,<7` em `[project.optional-dependencies].dev`. Só os testes a usam: nada de `app/` nem de
`src/` importa a biblioteca, e o pacote publicado continua sem ela.

Perfis em `tests/propriedades.py`, escolhidos por `HYPOTHESIS_PROFILE`:

- `ci` (padrão): `derandomize=True` (semente tirada do próprio teste), 60 exemplos por propriedade pura e 5 nos
  testes com banco, sem `.hypothesis/` gravado. O mesmo commit gera sempre os mesmos exemplos.
- `longo`: manual, aleatório, 5.000 exemplos (200 com banco). O exemplo mínimo que ele achar vira `@example` ou
  teste comum; não fica só no relatório.

Alvos (`tests/test_propriedade_*.py`): XML hostil, chave de acesso e DV, dinheiro e totais, numeração e
idempotência sob concorrência, QR Code, CNPJ e CPF, catálogo de rejeições, destino de webhook (SSRF) e cursores.

## Consequências

- O CI roda os testes de propriedade em passo próprio (perfil `ci`) além da suíte com cobertura.
- Saída: se a biblioteca for abandonada ou mudar a licença, os testes viram exemplos fixos (`@example`) e a
  dependência sai. A faixa `<7` segura mudança de API sem PR explícito.
- Defeitos achados na adoção: dígito Unicode aceito em chave e CPF (`notasbr.cadastros`), `ValueError` escapando
  do `parse_seguro` (500 em `/v1/representacoes`) e cursor forjado de `/v1/nfe/documentos` dando 500.
