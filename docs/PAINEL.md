# Painel (vista derivada)

> Gerado por `python -m scripts.gerar_painel` em 2026-12-26. **Não editar à mão.**
> Intenção: `docs/ROADMAP.md` e `docs/DECISOES.md`. Estado: código + testes medidos agora.

## Baseline medida

| Métrica | Valor |
|---|---|
| Rotas | 419 |
| Tabelas ORM | 68 |
| Migrations | 70 (head `0082`) |
| Testes aprovados | ver `docs/ESTADO.md` |
| Municípios no seed | 5571 (IBGE, 27 UFs) |
| Cobertura fiscal universal V7 | 87.79%; 528 células sem recorte por UF/município/ambiente; concluídas/aplicáveis 381/434, 94 N/A oficiais |
| Postgres de teste | porta 55434, db `notasbr` |

## Onde está o resto (e por que não está aqui)

Este painel já teve tabelas de "lacunas", "fatias do plano" e "bloqueios externos" escritas como
**texto literal** dentro do gerador. Congeladas em 27/11, continuaram afirmando coisas que o código
já havia superado — "admin auth por chave estática (ADR 0001)", "contingência ⬜", "NFS-e
multi-prefeitura bloqueado". Um documento que se diz derivado não pode carregar julgamento escrito à
mão: ou mede, ou aponta para quem mede.

| Assunto | Fonte única | Gerador |
|---|---|---|
| Estado por documento/capacidade/UF e dependência | `docs/ESTADO.md` | `scripts.gerar_estado.py` |
| Matriz de três dimensões (implementação, validação, dependência) | `docs/MATRIZ-CAPACIDADES.md` | `scripts.gerar_matriz.py` |
| Requisito → fonte oficial → código → teste → evidência | `docs/RASTREABILIDADE.md` | `scripts.gerar_rastreabilidade.py` |
| Cobertura em três eixos (linha/ramo, funcional, fiscal) | `docs/COBERTURA.md` | `scripts.gerar_cobertura.py` |
| O que depende de decisão ou credencial do proprietário | `docs/DEPENDENCIAS-DO-DONO.md` | manual, por natureza |
| Decisões de arquitetura e escopo | `docs/DECISOES.md` (ADRs) | manual, por natureza |

Todas as quatro primeiras são conferidas no gate (`--check`): se o código mudar e o documento não,
o gate reprova. Este painel entrou na mesma lista em 2026-12-06.
