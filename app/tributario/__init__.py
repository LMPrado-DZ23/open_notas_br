"""Motor tributário: códigos fiscais oficiais e, sobre eles, o cálculo.

Fase F11 em construção. O que existe hoje:

- `codigos`: catálogo de CST/CSOSN extraído do XSD oficial da NF-e, por grupo (`ICMS00`, `PISNT`…), com
  validação que **considera o grupo** — validar só o valor daria falso positivo.
- `calculo`: aritmética de tributo com `Decimal`, duas casas (leiaute) e modo de arredondamento **declarado**
  no resultado (ADR-009). Recebe base e alíquota; devolve memória de cálculo.

O que ainda **não** existe, de propósito: a **tabela de alíquotas**. ICMS é estadual, por produto e benefício, e
o Simples depende da parcela a deduzir da Resolução CGSN 140/2018 (D17). Enquanto a fonte não estiver em
`sources/`, o sistema não inventa alíquota (A4): ela entra como dado do chamador, e a memória diz qual foi.
"""

from .calculo import CENTAVO, CalculoInvalido, MemoriaDeCalculo, Tributo, calcular, somar
from .codigos import CodigoInvalido, codigos, exigir, grupos, tags, total, valido

__all__ = [
    "CENTAVO",
    "CalculoInvalido",
    "CodigoInvalido",
    "MemoriaDeCalculo",
    "Tributo",
    "calcular",
    "codigos",
    "exigir",
    "grupos",
    "somar",
    "tags",
    "total",
    "valido",
]
