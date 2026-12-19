#!/bin/sh
set -eu

PROJECT_DIR=$(CDPATH= cd "$(dirname "$0")" && pwd)
cd "$PROJECT_DIR"

if ! command -v python3 >/dev/null 2>&1; then
  printf '%s\n' "Python 3 is required. Install Python 3.10 or newer and try again." >&2
  exit 1
fi

if ! python3 -c 'import sys; raise SystemExit(sys.version_info < (3, 10))'; then
  printf '%s\n' "Python 3.10 or newer is required." >&2
  exit 1
fi

PYTHON="$PROJECT_DIR/.venv/bin/python"
if [ ! -x "$PYTHON" ]; then
  printf '%s\n' "Creating the project virtual environment..."
  python3 -m venv .venv
fi

if ! "$PYTHON" -c 'import argon2, boto3, fastapi, uvicorn' >/dev/null 2>&1; then
  printf '%s\n' "Installing project dependencies..."
  "$PYTHON" -m pip install -r requirements.txt
fi

if [ ! -f .env ]; then
  printf '%s\n' "First-time setup: create the password you will use to sign in."
  AUTH_PASSWORD_HASH=$("$PYTHON" -m backend.password_hash)
  SESSION_SECRET=$("$PYTHON" -c 'import secrets; print(secrets.token_urlsafe(48))')

  umask 077
  {
    printf 'APP_ENV=development\n'
    printf "AUTH_PASSWORD_HASH='%s'\n" "$AUTH_PASSWORD_HASH"
    printf "SESSION_SECRET='%s'\n" "$SESSION_SECRET"
  } > .env
  chmod 600 .env
  printf '%s\n' "Saved local settings in the ignored .env file."
fi

unset APP_ENV AUTH_PASSWORD_HASH SESSION_SECRET

# Optional overrides: PORT=8080 ./run.sh, or NO_RELOAD=1 ./run.sh for a lighter process.
PORT=${PORT:-8000}
if [ "$PORT" != "8000" ] && [ -z "${TRUSTED_ORIGINS:-}" ] && ! grep -q '^TRUSTED_ORIGINS=' .env; then
  export TRUSTED_ORIGINS="http://localhost:$PORT,http://127.0.0.1:$PORT"
fi
printf '%s\n' "Starting DISCLOSURE at http://127.0.0.1:$PORT (press Ctrl+C to stop)."
if [ -n "${NO_RELOAD:-}" ]; then
  exec "$PYTHON" -m uvicorn backend.main:app --env-file .env --host 127.0.0.1 --port "$PORT"
fi
exec "$PYTHON" -m uvicorn backend.main:app \
  --env-file .env \
  --reload \
  --reload-dir "$PROJECT_DIR/backend" \
  --reload-dir "$PROJECT_DIR/frontend" \
  --host 127.0.0.1 \
  --port "$PORT"
