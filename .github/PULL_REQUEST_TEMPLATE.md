## O que muda

<!-- Uma frase. Se precisar de duas, o PR está grande. -->

## Por que

## Etiqueta de confiança

- [ ] `[CONFIRMADO]` contra fonte oficial (cite no código)
- [ ] `[INFERIDO]` (explique de onde veio)
- [ ] `[A VALIDAR]` — isolado em adapter/dublê, não na lógica principal

## Checklist

- [ ] Adicionei ou atualizei **teste** que falha sem esta mudança
- [ ] Atualizei a **documentação** afetada (`README.md`, `docs/`, docstring)
- [ ] Rodei **`python -m scripts.check_ci`** e as 9 verificações passaram
- [ ] **Não quebrei compatibilidade** da API pública (ou descrevi a quebra abaixo)
- [ ] Se toquei em regra fiscal, citei a **fonte oficial** (norte, manual, XSD) e o hash
- [ ] Se adicionei dependência, registrei a decisão em `docs/DECISOES.md`
- [ ] Não incluí certificado, chave, token ou dado pessoal de terceiro

## Verificação

```
ruff check . && pytest
```

<!-- Cole a saída real. "Deve funcionar" não é verificação. -->

## Compatibilidade (preencha se houver quebra)

<!-- Endpoint removido, campo renomeado, resposta que muda de status: diga qual e quem afeta. -->
