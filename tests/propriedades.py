"""Perfis do `hypothesis` para os testes de propriedade e fuzz (`tests/test_propriedade_*.py`).

Dois perfis, escolhidos por `HYPOTHESIS_PROFILE`:

- `ci` (padrão): **determinístico** (`derandomize=True`, a semente sai do próprio teste) e curto. Roda em
  qualquer `pytest` sem configuração, no CI e na máquina de quem desenvolve, e o mesmo commit gera sempre
  os mesmos exemplos: falha que aparece uma vez aparece sempre. Nenhum arquivo `.hypothesis/` é gravado.
- `longo`: manual, aleatório e com muito mais exemplos, para caçar defeito antes de um release:
  `HYPOTHESIS_PROFILE=longo pytest tests/test_propriedade_*.py --no-cov`. O exemplo mínimo que ele achar
  vira teste de regressão explícito (`@example(...)` ou teste comum), não fica só no relatório.

`deadline=None` nos dois: a máquina compartilhada e o CI têm latência variável, e o tempo de um exemplo não é
a propriedade testada (teste que depende do relógio é proibido no projeto).
"""

from __future__ import annotations

import os

from hypothesis import HealthCheck, settings

#: Exemplos por propriedade pura no perfil do CI. Os testes com banco usam `EXEMPLOS_BANCO`.
EXEMPLOS_CI = 60
EXEMPLOS_LONGO = 5000

settings.register_profile(
    "ci",
    max_examples=EXEMPLOS_CI,
    derandomize=True,
    database=None,
    deadline=None,
    print_blob=True,
)
settings.register_profile(
    "longo",
    max_examples=EXEMPLOS_LONGO,
    derandomize=False,
    database=None,
    deadline=None,
    print_blob=True,
)
PERFIL = os.environ.get("HYPOTHESIS_PROFILE", "ci")
settings.load_profile(PERFIL)

#: Testes que falam com o PostgreSQL: cada exemplo abre conexões e transações de verdade. Poucos exemplos no
#: CI (o objetivo é variar o plano de concorrência, não varrer um espaço grande), mais no perfil longo.
EXEMPLOS_BANCO = 5 if PERFIL == "ci" else 200

#: O exemplo de teste com banco reaproveita a fixture do teste (banco limpo, tenant pronto). Cada exemplo
#: isola o próprio estado (tenant, série ou chave novos), então a checagem de fixture por função não se aplica.
BANCO = settings(
    max_examples=EXEMPLOS_BANCO,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
