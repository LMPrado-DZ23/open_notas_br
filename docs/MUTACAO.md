# Teste de mutação

Roteiro: `scripts/mutacao.py`, sem dependência nova (árvore sintática da biblioteca padrão). Cada mutante troca um
ponto do módulo (comparação, `and`/`or`, `not`, `+`/`-`, `*`/`/`, `True`/`False`, inteiro `n+1`, `return None`,
corpo de `if` vazio). O arquivo nunca é reescrito: o pytest roda em outro processo com o roteiro como plugin, que
importa o módulo mutado no lugar do original. Docstring, anotação, `__all__`, `if TYPE_CHECKING` e
`if __name__ == "__main__"` ficam de fora (mutá-los é sempre equivalente).

Metas (V7 E15): **80%** nos críticos (dinheiro, numeração, idempotência, assinatura, situação fiscal, isolamento,
travas de produção; mapa `CRITICOS` do roteiro, com os testes de cada módulo) e **60%** no resto (mapa `RESTO`).

```bash
python -m scripts.mutacao --modulo app.core.transmissao
python -m scripts.mutacao --grupo criticos --json .cache/mutacao/criticos.json   # horas: máquina livre
```

## Provas (2026-12-15, máquina compartilhada)

| Módulo | Grupo | Mortos / total | Taxa | Sobreviventes |
|---|---|---|---|---|
| `app.core.transmissao` | crítico | 10 / 10 | 100% | nenhum |
| `app.core.idempotencia` | crítico | 12 / 15 | 80% | linha 51 `+` → `-` (prazo da trava no passado: o 409 sai na primeira tentativa ocupada) e linha 72 `<=` → `<` e `0` → `1` (laço de espera). Nenhum teste mede o prazo de 5 s da trava |

A rodada completa dos críticos e do resto **não foi feita**: fica para a máquina livre, junto com a medição oficial da
carga (`docs/CARGA.md`).
