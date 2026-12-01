#!/bin/sh
# ЛР6: запуск PostgreSQL REPLICA (hot standby) з асинхронною потоковою реплікацією WAL.
#
# Перший запуск (порожній volume):
#   1. чекає на primary;
#   2. створює на primary користувача реплікації і фізичний слот (ідемпотентно);
#   3. клонує primary через pg_basebackup (повна копія + WAL, отриманий під час копіювання);
#   4. прописує primary_conninfo / primary_slot_name і standby.signal → вузол стартує як standby.
# Наступні запуски: просто стартує standby і догоняє primary з місця, де зупинився (слот
# тримає потрібний WAL на primary).
set -eu

PGDATA="${PGDATA:-/var/lib/postgresql/data}"
PRIMARY_HOST="${PRIMARY_HOST:-db}"
PRIMARY_PORT="${PRIMARY_PORT:-5432}"
REPLICATION_USER="${REPLICATION_USER:-replicator}"
REPLICATION_SLOT="${REPLICATION_SLOT:-replica_1}"

until pg_isready -q -h "$PRIMARY_HOST" -p "$PRIMARY_PORT" -U "$POSTGRES_USER"; do
  echo "[replica] waiting for primary at $PRIMARY_HOST:$PRIMARY_PORT ..."
  sleep 1
done

if [ ! -s "$PGDATA/PG_VERSION" ]; then
  echo "[replica] first start: replication user + slot on primary, then pg_basebackup"
  PGPASSWORD="$POSTGRES_PASSWORD" psql -q -v ON_ERROR_STOP=1 -h "$PRIMARY_HOST" -p "$PRIMARY_PORT" -U "$POSTGRES_USER" -d "$POSTGRES_DB" <<SQL
DO \$\$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '$REPLICATION_USER') THEN
    CREATE ROLE $REPLICATION_USER WITH REPLICATION LOGIN PASSWORD '$REPLICATION_PASSWORD';
  END IF;
  IF NOT EXISTS (SELECT FROM pg_replication_slots WHERE slot_name = '$REPLICATION_SLOT') THEN
    PERFORM pg_create_physical_replication_slot('$REPLICATION_SLOT');
  END IF;
END
\$\$;
SQL

  mkdir -p "$PGDATA"
  chown postgres:postgres "$PGDATA"
  chmod 700 "$PGDATA"
  PGPASSWORD="$REPLICATION_PASSWORD" su-exec postgres \
    pg_basebackup -h "$PRIMARY_HOST" -p "$PRIMARY_PORT" -U "$REPLICATION_USER" -D "$PGDATA" -X stream -S "$REPLICATION_SLOT" --checkpoint=fast

  # Куди підключатися за WAL і під яким ім'ям показуватися в pg_stat_replication на primary.
  cat >> "$PGDATA/postgresql.auto.conf" <<CONF
primary_conninfo = 'host=$PRIMARY_HOST port=$PRIMARY_PORT user=$REPLICATION_USER password=$REPLICATION_PASSWORD application_name=$REPLICATION_SLOT'
primary_slot_name = '$REPLICATION_SLOT'
CONF
  touch "$PGDATA/standby.signal"
  chown postgres:postgres "$PGDATA/postgresql.auto.conf" "$PGDATA/standby.signal"
  echo "[replica] base backup done, starting as hot standby"
fi

# hot_standby — дозволити читання на репліці; hot_standby_feedback — не скасовувати довгі читання
# через конфлікти з відтворенням WAL. max_connections має бути ≥ значення на primary.
exec su-exec postgres postgres -c hot_standby=on -c hot_standby_feedback=on "$@"
