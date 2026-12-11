#!/bin/sh
set -eu

if [ "${RUN_MIGRATIONS:-true}" = "true" ]; then
  echo "[entrypoint] Running Alembic migrations..."
  alembic upgrade head
fi

if [ "${RUN_DEMO_SEED:-false}" = "true" ]; then
  echo "[entrypoint] Seeding synthetic demo dataset..."
  python -m app.cli seed-demo
elif [ "${RUN_SEED:-false}" = "true" ]; then
  echo "[entrypoint] Seeding baseline bootstrap data..."
  python -m app.cli seed
fi

exec uvicorn app.main:app \
  --host 0.0.0.0 \
  --port "${PORT:-8000}" \
  --workers "${UVICORN_WORKERS:-1}" \
  --proxy-headers \
  --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-127.0.0.1}" \
  --timeout-keep-alive "${UVICORN_KEEP_ALIVE:-65}" \
  --timeout-graceful-shutdown "${UVICORN_GRACEFUL_SHUTDOWN:-30}"
