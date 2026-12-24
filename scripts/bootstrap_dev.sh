#!/usr/bin/env bash
# Bootstrap de desenvolvimento — idempotente.
#
# Faz o que está documentado em CONTRIBUTING.md, na mesma ordem, e para no primeiro
# problema com mensagem útil em vez de seguir com o ambiente pela metade.
#
#   bash scripts/bootstrap_dev.sh            # caminho completo (inclui check_ci)
#   bash scripts/bootstrap_dev.sh --sem-ci   # pula o gate (para quem só quer subir a stack)
#   bash scripts/bootstrap_dev.sh --help
#
# Requisitos: Python 3.12+, Docker com Compose v2, git.
# Testado em Linux, macOS e Git Bash no Windows (MSYS).

set -Eeuo pipefail

VERDE=$'\033[0;32m'; VERMELHO=$'\033[0;31m'; AMARELO=$'\033[0;33m'; AZUL=$'\033[0;34m'; SEM=$'\033[0m'
ok()    { printf '%s  ok %s %s\n'   "$VERDE"   "$SEM" "$*"; }
aviso() { printf '%s  !! %s %s\n'   "$AMARELO" "$SEM" "$*"; }
erro()  { printf '%s  xx %s %s\n'   "$VERMELHO" "$SEM" "$*" >&2; }
passo() { printf '\n%s==>%s %s\n'    "$AZUL"    "$SEM" "$*"; }

PULAR_CI=0
ATUALIZAR_PIP=0
for arg in "$@"; do
  case "$arg" in
    --sem-ci|--skip-ci) PULAR_CI=1 ;;
    --atualizar-pip) ATUALIZAR_PIP=1 ;;
    -h|--help)
      sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *) erro "argumento desconhecido: $arg"; exit 2 ;;
  esac
done

RAIZ="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$RAIZ"

# ---------------------------------------------------------------- 1. pré-requisitos
passo "Conferindo pré-requisitos"

if ! command -v python3 >/dev/null 2>&1 && ! command -v python >/dev/null 2>&1; then
  erro "Python não encontrado. Instale 3.12+ e rode de novo."
  exit 1
fi
PY="$(command -v python3 || command -v python)"
VERSAO_PY="$("$PY" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
if "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)'; then
  ok "Python $VERSAO_PY"
else
  erro "Python $VERSAO_PY é antigo; este projeto exige 3.12+."
  exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
  erro "Docker não encontrado. Sem ele não há PostgreSQL nem Redis de teste."
  exit 1
fi
ok "Docker $(docker --version 2>/dev/null | sed 's/Docker version //;s/,.*//' || echo presente)"

if docker compose version >/dev/null 2>&1; then
  ok "Docker Compose v2"
else
  erro "Docker Compose v2 não encontrado ('docker compose'). O v1 não é suportado."
  exit 1
fi

if ! docker info >/dev/null 2>&1; then
  erro "O daemon do Docker não está respondendo. Inicie o Docker e rode de novo."
  exit 1
fi
ok "daemon do Docker respondendo"

if ! command -v git >/dev/null 2>&1; then
  aviso "git não encontrado — você vai precisar dele para contribuir, mas o ambiente sobe sem."
else
  ok "git $(git --version | sed 's/git version //')"
fi

# ---------------------------------------------------------------- 2. .env
passo "Configuração local"
ENV_NOVO=0
if [ -f .env ]; then
  ok ".env já existe (não sobrescrevo)"
else
  cp .env.example .env
  ENV_NOVO=1
  ok ".env criado a partir de .env.example"
fi

# Chave-mestra: só é gerada em .env RECÉM-CRIADO.
# Gerar em .env existente trocaria a chave que selou os certificados no banco e os
# tornaria ilegíveis (422) — quebra silenciosa que ninguém liga à causa.
if [ "$ENV_NOVO" -eq 0 ] && ! grep -q '^MASTER_ENCRYPTION_KEY=.\+' .env 2>/dev/null; then
  aviso "MASTER_ENCRYPTION_KEY está vazia e o .env já existia — NÃO vou gerar outra."
  aviso "Se o banco já tem certificado, uma chave nova os torna ilegíveis. Defina à mão ou apague .env."
fi

if [ "$ENV_NOVO" -eq 1 ] && ! grep -q '^MASTER_ENCRYPTION_KEY=.\+' .env 2>/dev/null; then
  CHAVE="$("$PY" -c 'import base64, os; print(base64.b64encode(os.urandom(32)).decode())')"
  if grep -q '^MASTER_ENCRYPTION_KEY=' .env; then
    "$PY" - "$CHAVE" <<'PYFIX'
import pathlib, re, sys
p = pathlib.Path(".env")
texto = p.read_text(encoding="utf-8")
p.write_text(
    re.sub(r"^MASTER_ENCRYPTION_KEY=.*$", f"MASTER_ENCRYPTION_KEY={sys.argv[1]}", texto, flags=re.M),
    encoding="utf-8",
)
PYFIX
  else
    printf '\nMASTER_ENCRYPTION_KEY=%s\n' "$CHAVE" >> .env
  fi
  ok "MASTER_ENCRYPTION_KEY gerada (32 bytes aleatórios, base64), gravada só no .env"
elif grep -q '^MASTER_ENCRYPTION_KEY=.\+' .env 2>/dev/null; then
  ok "MASTER_ENCRYPTION_KEY já configurada (preservada)"
fi

# ---------------------------------------------------------------- 3. venv + deps
passo "Ambiente virtual e dependências"
if [ -d .venv ]; then
  ok ".venv já existe (reaproveitando)"
else
  "$PY" -m venv .venv
  ok ".venv criada"
fi

# shellcheck disable=SC1091
if [ -f .venv/bin/activate ]; then
  . .venv/bin/activate
elif [ -f .venv/Scripts/activate ]; then
  . .venv/Scripts/activate
else
  erro "Não achei o activate da venv em .venv/bin nem .venv/Scripts."
  exit 1
fi
ok "venv ativa ($(python -c 'import sys; print(sys.executable)'))"

if [ "$ATUALIZAR_PIP" -eq 1 ]; then
  if python -m pip install --upgrade pip --timeout 10 --retries 0 \
       --disable-pip-version-check --progress-bar off >/dev/null 2>&1; then
    ok "pip atualizado"
  else
    aviso "nao foi possivel atualizar o pip; seguindo com o da venv"
  fi
else
  ok "pip $(python -m pip --version | cut -d' ' -f2) (use --atualizar-pip para tentar atualizar)"
fi

# Instala só se o marcador não existir: reexecutar em ambiente pronto não deve
# reinstalar 200 pacotes.
if python -c 'import fastapi, sqlalchemy, arq, signxml, lxml' >/dev/null 2>&1; then
  ok "dependências já instaladas (pulando pip install)"
else
  # As mesmas versões da CI e da imagem: só o que está em `uv.lock`, com hash (docs/OPERACAO.md, seção 10).
  if ! { python -m pip install --require-hashes -r ops/uv-requirements.txt \
         && UV_PROJECT_ENVIRONMENT="$VIRTUAL_ENV" uv sync --locked --inexact --extra app --extra dev --group construcao; }; then
    erro "Falha ao instalar dependências."
    erro "Se a mensagem for de timeout/conexão: este ambiente não alcança files.pythonhosted.org."
    erro "Teste com: curl -sI https://pypi.org/simple/  (índice) e tente de novo com proxy/rede liberada."
    exit 1
  fi
  ok "dependências instaladas (uv.lock, extras app e dev)"
fi

# ---------------------------------------------------------------- 4. infraestrutura
passo "Subindo PostgreSQL e Redis"
docker compose up -d postgres redis
ok "containers solicitados"

printf '     aguardando o PostgreSQL aceitar conexões'
pronto=0
for _ in $(seq 1 40); do
  if docker compose exec -T postgres pg_isready -U notasbr -d notasbr >/dev/null 2>&1; then
    pronto=1; break
  fi
  printf '.'; sleep 2
done
printf '\n'
if [ "$pronto" -eq 1 ]; then
  ok "PostgreSQL pronto (porta 55434 no host)"
else
  erro "PostgreSQL não ficou pronto em 80s. Veja: docker compose logs postgres"
  exit 1
fi

# ---------------------------------------------------------------- 5. migrations
passo "Aplicando migrações"
export PYTHONPATH="src${PYTHONPATH:+:$PYTHONPATH}:."
alembic upgrade head
ok "banco no head ($(alembic current 2>/dev/null | tail -1 | awk '{print $1}'))"

# ---------------------------------------------------------------- 6. gate
if [ "$PULAR_CI" -eq 1 ]; then
  aviso "check_ci pulado por --sem-ci (rode antes de abrir PR)"
else
  passo "Rodando o gate (9 verificações)"
  if python -m scripts.check_ci; then
    ok "check_ci 9/9"
  else
    erro "check_ci falhou. Corrija antes de commitar — o CI reprova exatamente isso."
    exit 1
  fi
fi

# ---------------------------------------------------------------- 7. próximos passos
passo "Pronto"
cat <<'FIM'

Ambiente de desenvolvimento no ar. Próximos passos:

  # ativar a venv em cada terminal novo
  source .venv/bin/activate          # Windows (Git Bash): source .venv/Scripts/activate

  # subir a API e o worker
  docker compose up -d api worker
  curl -s http://localhost:8081/health | head -c 200

  # suíte e gate
  pytest
  python -m scripts.check_ci

  # emitir em mock, sem certificado e sem rede
  python -m scripts.demo_e2e

Documentação útil:
  CONTRIBUTING.md            como contribuir, estilo e fluxo de PR
  docs/integrations/         um guia por provedor (SEFAZ-GO, Melhor Envio, DZ23, Brizu)
  docs/ROADMAP.md            o que está pronto e o que está bloqueado
  examples/quickstart.ipynb  tutorial executável ponta a ponta

FIM
