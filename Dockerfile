# A imagem roda a mesma versao de Python que o CI testa (3.12). Subir a base exige antes
# passar a suite nessa versao: a imagem ja esteve em 3.15 sem que nenhum teste rodasse nela.
# Fixada por digest (índice multi-arquitetura): a etiqueta muda de conteúdo sem commit nosso. O Dependabot troca o digest.
FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UV_NO_CACHE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    # O `uv sync` instala no Python da imagem, não numa venv.
    UV_PROJECT_ENVIRONMENT=/usr/local \
    # O código acha os dados por `RAIZ / "data"`, com RAIZ = pasta acima de `app/`. `pip install .` também
    # põe uma cópia de `app` no site-packages (sem `data/` ao lado); o `arq` acrescenta o diretório de
    # trabalho ao FIM do sys.path e importaria essa cópia. Com /srv na frente, a cópia de /srv ganha
    # em qualquer entrypoint (uvicorn, arq, alembic, python -m).
    PYTHONPATH=/srv

# curl é usado pelo healthcheck do compose; o resto é biblioteca de runtime.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv

# Dependências primeiro (camada de cache): copia só o manifesto e a trava.
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY ops/uv-requirements.txt ./ops/
COPY src ./src
COPY app ./app

# Só o que está em `uv.lock`, com hash conferido; `--locked` falha se a trava não corresponder ao `pyproject.toml`.
# O segundo `sync` é exato e tira o grupo `construcao`; depois sai o próprio `uv`.
RUN pip install --require-hashes -r ops/uv-requirements.txt \
    && uv sync --locked --inexact --no-editable --extra app --extra otel --group construcao \
    && uv sync --locked --no-editable --extra app --extra otel \
    && pip uninstall --yes uv

COPY alembic.ini ./
COPY alembic ./alembic

# Dados de runtime. O código os lê em caminhos relativos a /srv (`data/...`, `sources/oficiais/lc123/...`):
# sem estas cópias a imagem sobe, mas CT-e com QR Code, Simples Nacional, municípios e a conferência de
# integridade dos XSD falham com FileNotFoundError. `data` entra inteiro (arquivo novo não exige editar
# este arquivo); de `sources/` entram só as tabelas do Simples Nacional, pois `sources/oficiais` passa de
# 200 MiB de PDF. O filtro fino está no `.dockerignore`; `tests/test_imagem_docker.py` confere os dois.
COPY data ./data
COPY sources/oficiais/lc123/simples-*.json ./sources/oficiais/lc123/
# Simples de 2027 em diante (Anexos I a V da Resolução CGSN 196/2026, extraídos): também lido em runtime.
COPY sources/oficiais/simples-completo-2026-12-17/simples-*.json ./sources/oficiais/simples-completo-2026-12-17/
# Pacote oficial das ACs da ICP-Brasil (AC Raiz/ITI): âncoras da conferência do A1 no cofre (ADR 0040). O SHA-512
# é conferido em runtime contra CERTIFICADO_ICP_PACOTE_SHA512; sem o arquivo, envio e uso de certificado falham.
COPY sources/oficiais/insumos-2026-12-04/chatgpt-auditoria/complemento-2/ACcompactado.zip ./sources/oficiais/insumos-2026-12-04/chatgpt-auditoria/complemento-2/
# O contrato publicado, que a API lê na partida e entrega em `/openapi.json`, `/llms.txt` e `/api.md`.
COPY openapi.json llms.txt ./
COPY docs/API.md ./docs/
# Comandos operacionais: `python -m scripts.importar_catalogo`, `scripts.seed_municipios` e a verificação
# de dados da imagem (`scripts.verificar_dados_imagem`, usada pelo CI).
COPY scripts ./scripts

# Executa como usuário sem privilégio.
RUN useradd --create-home --uid 1000 notasbr \
    && chown -R notasbr:notasbr /srv
USER notasbr

# Commit de que a imagem saiu, devolvido em `GET /v2/version` (ONB-002). Vazio quando o build não informa. Fica no fim
# para o commit novo não invalidar a camada das dependências.
ARG GIT_COMMIT=""
ENV GIT_COMMIT=$GIT_COMMIT

EXPOSE 8080

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
