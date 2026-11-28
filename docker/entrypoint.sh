#!/bin/sh
# Режими запуску одного й того самого образу:
#   migrate — одноразова задача: міграції + демо-дані, потім вихід (запускається ОДИН раз на розгортання);
#   api     — stateless HTTP-інстанс (запускається скільки завгодно копій).
# Будь-які інші аргументи виконуються як команда (наприклад, `python -m scripts.state_audit`).
set -e

MODE="${1:-api}"

case "$MODE" in
  migrate)
    echo "[migrate] Applying database migrations..."
    alembic upgrade head
    if [ "${SEED_DEMO_DATA:-false}" = "true" ]; then
      echo "[migrate] Seeding demo data..."
      python -m scripts.seed
    fi
    echo "[migrate] Done."
    ;;
  api)
    # Для запуску одного інстансу без окремої migrate-задачі (сумісність з ЛР1).
    if [ "${RUN_MIGRATIONS:-false}" = "true" ]; then
      alembic upgrade head
      [ "${SEED_DEMO_DATA:-false}" = "true" ] && python -m scripts.seed
    fi
    echo "[api] Starting instance ${INSTANCE_ID:-$(hostname)} with ${WEB_CONCURRENCY:-1} worker(s)..."
    exec uvicorn app.main:app --host 0.0.0.0 --port 8000 \
      --workers "${WEB_CONCURRENCY:-1}" --proxy-headers --forwarded-allow-ips="*"
    ;;
  *)
    exec "$@"
    ;;
esac
