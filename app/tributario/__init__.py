"""Motor tributário: códigos fiscais oficiais e, sobre eles, o cálculo.

Fase F11 em construção. O que existe hoje:

- `codigos`: catálogo de CST/CSOSN extraído do XSD oficial da NF-e, por grupo (`ICMS00`, `PISNT`…), com
  validação que **considera o grupo** — validar só o valor daria falso positivo.

O que ainda **não** existe, de propósito: alíquota. Alíquota de ICMS é estadual e muda por produto e por
benefício; inventar uma tabela seria pior que não ter. Enquanto a fonte não estiver registrada em `sources/`,
o cálculo devolve erro estável em vez de número chutado (A4).
"""

from .codigos import CodigoInvalido, codigos, exigir, grupos, tags, total, valido

__all__ = [
    "CodigoInvalido",
    "codigos",
    "exigir",
    "grupos",
    "tags",
    "total",
    "valido",
]
