# Livro de evidências — untangle

| ID | Afirmação | Evidência | Estado |
|---|---|---|---|
| E-01 | O projeto é Python/FastAPI | `repo_probe.py --json`; `app/main.py:160-200` | VERIFIED |
| E-02 | A API v1 tem agregador central | `app/api/v1/router.py:48-88` | VERIFIED |
| E-03 | O runtime de container inicia `app.main:app` | `Dockerfile:26-28` | VERIFIED |
| E-04 | Há worker ARQ separado | `docker-compose.yml:102-105` | VERIFIED |
| E-05 | Consultas CT-e/MDF-e ainda não têm rota observada | `app/api/v1/router.py:85-88` não inclui módulos de consulta; matriz documenta pending | VERIFIED no escopo observado |
| E-06 | Módulos de transporte não são lixo confirmado | existem testes e referências na matriz; não foi comprovada ausência de entrada dinâmica | VERIFIED como “não apagar” |
| E-07 | Inventário de metadados exclui nomes sensíveis e gerados | `repo_inventory.py` -> `INVENTORY_OK files=1194 excluded=4` | VERIFIED |
| E-08 | Suíte local está verde após a limpeza | `& '.venv\\Scripts\\python.exe' -m pytest -q` -> 100%, exit 0 | VERIFIED |
| E-09 | Transmissão real não foi exercitada nesta etapa | escopo do usuário + docs de operação; nenhum comando de envio executado | VERIFIED |
| E-10 | Estado remoto do próximo CI | ainda não consultado após o commit `ff0c407` | UNKNOWN |

Regra: nenhuma remoção será justificada apenas por nome, isolamento ou baixa frequência de importação.
