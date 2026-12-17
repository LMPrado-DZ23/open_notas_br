# syntax=docker/dockerfile:1
# A imagem roda a mesma versao de Python que o CI testa (3.12). Subir a base exige antes
# passar a suite nessa versao: a imagem ja esteve em 3.15 sem que nenhum teste rodasse nela.
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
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

# Dependências primeiro (camada de cache): copia só o manifesto.
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY app ./app

RUN pip install --upgrade pip \
    && pip install ".[app,otel]"

COPY alembic.ini ./
COPY alembic ./alembic

# Dados de runtime. O código os lê em caminhos relativos a /srv (`data/...`, `sources/oficiais/lc123/...`):
# sem estas cópias a imagem sobe, mas CT-e com QR Code, Simples Nacional, municípios e a conferência de
# integridade dos XSD falham com FileNotFoundError. `data` entra inteiro (arquivo novo não exige editar
# este arquivo); de `sources/` entram só as tabelas do Simples Nacional, pois `sources/oficiais` passa de
# 200 MiB de PDF. O filtro fino está no `.dockerignore`; `tests/test_imagem_docker.py` confere os dois.
COPY data ./data
COPY sources/oficiais/lc123/simples-*.json ./sources/oficiais/lc123/
# Simples de 2027 em diante (Anexos XVIII a XXII da LC 214/2025, extraídos): também lido em runtime pela prévia.
COPY sources/oficiais/motor-tributario-3-2026-12-14/simples-*.json ./sources/oficiais/motor-tributario-3-2026-12-14/
# Pacote oficial das ACs da ICP-Brasil (AC Raiz/ITI): âncoras da conferência do A1 no cofre (ADR 0040). O SHA-512
# é conferido em runtime contra CERTIFICADO_ICP_PACOTE_SHA512; sem o arquivo, envio e uso de certificado falham.
COPY sources/oficiais/insumos-2026-12-04/chatgpt-auditoria/complemento-2/ACcompactado.zip ./sources/oficiais/insumos-2026-12-04/chatgpt-auditoria/complemento-2/
# Comandos operacionais: `python -m scripts.importar_catalogo`, `scripts.seed_municipios` e a verificação
# de dados da imagem (`scripts.verificar_dados_imagem`, usada pelo CI).
COPY scripts ./scripts

# Executa como usuário sem privilégio.
RUN useradd --create-home --uid 1000 notasbr \
    && chown -R notasbr:notasbr /srv
USER notasbr

EXPOSE 8080

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
